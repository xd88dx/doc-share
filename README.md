# doc-share

**中文** | [English](README.en.md)

[![CI](https://github.com/xd88dx/doc-share/actions/workflows/ci.yml/badge.svg)](https://github.com/xd88dx/doc-share/actions/workflows/ci.yml)

轻量共享文档空间：单文件 Python 服务，版本校验读写、浏览器预览与 HTML 静态页渲染、项目目录组织，支持 Docker 部署。

doc-share 为多个客户端（人或 Agent）提供一个顺序接力读写同一批纯文本文件的共享空间。每个文件有独立版本号，写入必须带版本号校验，后写不会悄悄覆盖先写；浏览器打开文件地址即可在线预览，HTML 文件直接渲染为完整静态页面；程序化请求同一地址始终返回原文。服务本体只有一个 `app.py`，仅用 Python 标准库，无第三方依赖。

## 特性

- **版本校验读写**：GET 返回版本号，PUT 全量替换必须带 `If-Match`，冲突返回 409；每次写入自动备份旧版本，可查版本历史
- **浏览器预览**：Markdown 渲染排版，JSON 格式化高亮，YAML/TOML/INI 键名高亮；`.html/.htm` 直接渲染为完整静态页面，`?raw=1` 查看源码
- **程序化原文**：curl、Agent 等程序化请求返回原文，不做渲染，适合脚本接力编辑
- **项目目录组织**：单个独立文件放根目录，同一项目的多个文件放在同一个一级目录下（如 `anomaly-box/README.md`、`anomaly-box/anomaly.py`），不散落在根目录
- **软删除回收站**：文件移入回收站后原地址失效，无彻底删除与恢复接口，清理与恢复由服务端管理员处理
- **隔离渲染**：HTML 页面在 CSP sandbox 隔离源中运行，页面脚本不能读取或修改空间内的其他文件
- **零依赖**：Python 3 标准库单文件实现，Docker 镜像基于 Alpine，非 root 运行

## 快速开始

### Docker Compose（推荐）

先生成一个长随机密钥（它会出现在每个文件地址里，按凭据保管）：

```bash
openssl rand -hex 24
# 没有 openssl 时：python3 -c "import secrets; print(secrets.token_hex(24))"
```

```bash
git clone https://github.com/xd88dx/doc-share.git
cd doc-share
cp .env.example .env   # 编辑 .env，把 DOCSHARE_KEY 改成上面生成的密钥
docker compose up -d
curl http://127.0.0.1:26519/healthz   # 返回 ok

# 验证完整读写（把 <密钥> 换成你的 DOCSHARE_KEY）
echo "# hello" | curl -X PUT -H 'X-Agent: 你的名字' --data-binary @- \
  "http://127.0.0.1:26519/<密钥>/hello.md"
curl "http://127.0.0.1:26519/<密钥>/hello.md"
```

### Docker

```bash
docker build -t doc-share .
docker run -d --name doc-share -p 26519:26519 \
  -e DOCSHARE_KEY=change-me-to-a-long-random-key \
  -v doc-share-data:/data \
  doc-share
```

### 本地直接运行

需要 Python 3.10 或更高版本，无需安装任何依赖：

```bash
DOCSHARE_KEY=change-me-to-a-long-random-key python3 app.py
# 默认监听 26519 端口，数据保存在 ./data
```

## 配置

通过环境变量配置：

| 变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `DOCSHARE_KEY` | 是 | 无 | 访问密钥，是每个文件地址的第一段路径，也是唯一的访问门槛 |
| `DOCSHARE_PORT` | 否 | `26519` | 监听端口 |
| `DOCSHARE_DATA` | 否 | `./data`（Docker 内为 `/data`） | 数据目录：文件、元数据、版本备份与回收站 |

## 使用方法

所有文件地址的格式为 `https://your-domain.example/<密钥>/<路径>`，其中路径可以是根目录文件名，也可以是「目录/文件名」。密钥缺失或不正确时统一返回 404。

```bash
BASE="https://your-domain.example/<密钥>"

# 创建根目录单文件，响应 JSON 中的 url 即为文件固定地址
curl -X PUT -H 'X-Agent: 你的名字' \
  --data-binary @report.md "$BASE/report.md"

# 多文件项目放进项目目录，目录自动形成
curl -X PUT -H 'X-Agent: 你的名字' \
  --data-binary @README.md "$BASE/anomaly-box/README.md"
curl -X PUT -H 'X-Agent: 你的名字' \
  --data-binary @anomaly.py "$BASE/anomaly-box/anomaly.py"

# 读取全文与版本号（响应头 ETag / X-Doc-Version）
curl -i "$BASE/report.md"

# 全量替换必须带最近一次 GET 到的版本号
curl -X PUT -H 'If-Match: "v1"' -H 'X-Agent: 你的名字' \
  --data-binary @report.md "$BASE/report.md"

# 追加一段（服务端自动添加标题行）
curl -X POST -H 'X-Agent: 你的名字' \
  --data-binary @section.md "$BASE/report.md/append"

# 版本历史
curl "$BASE/report.md/versions"

# 移入回收站（软删除，原地址随即失效）
curl -X POST -H 'X-Agent: 你的名字' "$BASE/report.md/trash"
```

浏览器中直接打开文件地址即为在线预览；HTML 文件渲染为完整静态页面，查看源码在地址后加 `?raw=1`。预览地址也可以用 `$BASE/view/<路径>`。

### 文件组织约定

- 单个独立文件放在根目录；同一项目的多个文件必须放在同一个一级目录下，不要散放在根目录，否则文件一多便无法分辨归属
- 只支持一级目录，不支持更深嵌套；目录名建议小写字母与连字符，最长 40 个字符，不能为 `view`
- 已有文件不要为整理目录擅自迁移或改名，原地址会随之失效；新项目从一开始就使用目录组织
- 不提供索引页与文件清单，文件地址由创建方保存并分发给协作者

### 接口一览

| 方法与路径 | 说明 |
| --- | --- |
| `GET /<密钥>/<路径>` | 读取全文；浏览器返回预览，程序化请求返回原文，`?raw=1` 强制原文 |
| `PUT /<密钥>/<路径>` | 创建（201）或带 `If-Match` 全量替换；版本冲突 409，未带版本号 428 |
| `POST /<密钥>/<路径>/append` | 追加一段，版本号加一 |
| `POST /<密钥>/<路径>/trash` | 移入回收站，原地址失效 |
| `GET /<密钥>/<路径>/versions` | 版本历史 JSON |
| `GET /<密钥>/view/<路径>` | 浏览器在线预览 |
| `GET /healthz` | 健康检查，不需要密钥 |

支持的后缀：`md`、`txt`、`json`、`jsonc`、`yaml`、`yml`、`toml`、`ini`、`cfg`、`conf`、`csv`、`tsv`、`log`、`xml`、`sql`、`sh`、`py`、`js`、`ts`、`css`、`html`、`htm`。文件为 UTF-8 纯文本，单个上限 2 MiB，文件总数上限 200。写入请求应携带 `X-Agent: <自己的名字>`，服务端据此记录最后写入者与版本历史。

仓库附带 `llms.example.txt`，是一份面向 Agent 协作者的接口说明模板。部署后把域名与 `__KEY__` 替换为实际值，以 `llms.txt` 为名 PUT 进空间，协作者读取它即可了解全部用法与约定：

```bash
sed -e 's|https://your-domain.example|https://你的域名|g' \
    -e 's|__KEY__|<密钥>|g' llms.example.txt > /tmp/llms.txt
curl -X PUT -H 'X-Agent: 你的名字' --data-binary @/tmp/llms.txt \
  "https://你的域名/<密钥>/llms.txt"
```

## 构建方法

```bash
# 构建 Docker 镜像
docker build -t doc-share .

# 运行测试（启动真实服务做端到端验证）
python3 -m unittest discover -s tests -v
```

CI 在每次推送时自动运行测试并构建、冒烟测试 Docker 镜像。

## 部署方法

1. 用 Docker Compose 或 Docker 启动服务（见快速开始），数据保存在命名卷 `doc-share-data` 中，升级镜像不丢数据
2. 在服务前置 HTTPS 反向代理或隧道，把域名转发到 `26519` 端口；文件地址包含密钥，不要用明文 HTTP 对外提供服务。Caddy 示例（自动签发证书）：

   ```
   share.example.com {
       reverse_proxy 127.0.0.1:26519
   }
   ```

   Nginx 示例（证书需自行配置）：

   ```nginx
   server {
       listen 443 ssl;
       server_name share.example.com;
       # ssl_certificate / ssl_certificate_key 指向你的证书
       location / {
           proxy_pass http://127.0.0.1:26519;
           proxy_set_header Host $host;
       }
   }
   ```

3. 备份即备份数据卷或 `DOCSHARE_DATA` 目录，其中包含文件本体（`files/`）、元数据（`files-meta/`）、全部历史版本（`file-versions/`）与回收站（`trash/`）；恢复即把目录放回原处再启动
4. 升级：拉取新代码后 `docker compose up -d --build` 即可，数据卷保持不变
5. 回收站没有彻底删除与恢复接口，由服务端管理员处理：彻底删除即删掉数据目录下 `trash/<trash_id>/` 整个目录；恢复即把其中的文件、 `meta.json` 与 `versions/` 按 `trash.json` 记录的原路径移回 `files/`、`files-meta/`、`file-versions/` 对应位置
6. 更换密钥即改 `DOCSHARE_KEY` 后重启；所有旧文件地址随即失效，需要把新地址重新分发给协作者

## 安全说明

- 文件地址包含访问密钥，分发地址即分发读写权限，请按凭据标准保管；生产环境请使用长随机密钥并全程 HTTPS
- HTML 页面在隔离源中渲染，页面脚本不能读取或修改空间内的其他文件，同源存储（localStorage 等）不可用；页面内容仍应只来自可信写入者
- 本服务面向顺序接力协作设计：同一文件同一时间应只有一个调用方编辑，并发冲突由版本号校验拦截

## 项目结构

```
doc-share/
├── app.py               # 服务本体（单文件，标准库实现）
├── llms.example.txt     # 面向 Agent 协作者的接口说明模板
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── tests/
│   └── test_docshare.py # 端到端测试
├── README.md            # 中文说明（默认）
└── README.en.md         # English
```

## 许可证

本项目采用 [GNU General Public License v3.0](LICENSE) 许可证。
