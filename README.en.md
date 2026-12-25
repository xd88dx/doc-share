# doc-share

[中文](README.md) | **English**

[![CI](https://github.com/xd88dx/doc-share/actions/workflows/ci.yml/badge.svg)](https://github.com/xd88dx/doc-share/actions/workflows/ci.yml)

Lightweight shared document space: a single-file Python service with version-checked reads/writes, browser preview, HTML static-page rendering, project directories, and Docker support.

doc-share gives multiple clients (people or agents) a shared space for sequentially reading and writing the same set of plain-text files. Every file has its own version number, and writes must pass a version check, so a later writer never silently overwrites an earlier one. Opening a file URL in a browser shows an online preview, and HTML files render directly as full static pages; programmatic requests to the same URL always return the raw text. The service is a single `app.py` using only the Python standard library, with no third-party dependencies.

## Features

- **Version-checked reads/writes**: GET returns the version, PUT full replacement requires `If-Match`, conflicts return 409; every write backs up the previous version and version history is queryable
- **Browser preview**: Markdown rendered, JSON pretty-printed and highlighted, YAML/TOML/INI key highlighting; `.html/.htm` render directly as full static pages, `?raw=1` shows the source
- **Raw text for clients**: curl, agents, and other programmatic requests get the raw text with no rendering, ideal for scripted handoff editing
- **Project directories**: single standalone files live in the root; the files of one project live together in a single one-level directory (e.g. `anomaly-box/README.md`, `anomaly-box/anomaly.py`) instead of scattering across the root
- **Soft-delete trash**: trashed files become unreachable at their original URL; there is no permanent-delete or restore API, purging and restoring are server-admin operations
- **Isolated rendering**: HTML pages run in a CSP-sandbox opaque origin, so page script cannot read or modify other files in the space
- **Zero dependencies**: single-file Python 3 standard library implementation; the Docker image is Alpine-based and runs as a non-root user

## Quick start

### Docker Compose (recommended)

First generate a long random key (it appears in every file URL, so treat it as a credential):

```bash
openssl rand -hex 24
# Without openssl: python3 -c "import secrets; print(secrets.token_hex(24))"
```

```bash
git clone https://github.com/xd88dx/doc-share.git
cd doc-share
cp .env.example .env   # edit .env and set DOCSHARE_KEY to the key generated above
docker compose up -d
curl http://127.0.0.1:26519/healthz   # returns ok

# Verify a full write/read round trip (replace <key> with your DOCSHARE_KEY)
echo "# hello" | curl -X PUT -H 'X-Agent: your-name' --data-binary @- \
  "http://127.0.0.1:26519/<key>/hello.md"
curl "http://127.0.0.1:26519/<key>/hello.md"
```

### Docker

```bash
docker build -t doc-share .
docker run -d --name doc-share -p 26519:26519 \
  -e DOCSHARE_KEY=change-me-to-a-long-random-key \
  -v doc-share-data:/data \
  doc-share
```

### Run locally

Requires Python 3.10 or newer; nothing to install:

```bash
DOCSHARE_KEY=change-me-to-a-long-random-key python3 app.py
# listens on port 26519 by default, data in ./data
```

## Configuration

Configured through environment variables:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DOCSHARE_KEY` | yes | none | Access key; the first path segment of every file URL and the only access gate |
| `DOCSHARE_PORT` | no | `26519` | Listen port |
| `DOCSHARE_DATA` | no | `./data` (`/data` in Docker) | Data directory: files, metadata, version backups, and trash |

## Usage

Every file URL looks like `https://your-domain.example/<key>/<path>`, where the path is either a root file name or `directory/file`. A missing or wrong key always returns 404.

```bash
BASE="https://your-domain.example/<key>"

# Create a root file; the url in the JSON response is its fixed address
curl -X PUT -H 'X-Agent: your-name' \
  --data-binary @report.md "$BASE/report.md"

# Multi-file projects go in a project directory, created automatically
curl -X PUT -H 'X-Agent: your-name' \
  --data-binary @README.md "$BASE/anomaly-box/README.md"
curl -X PUT -H 'X-Agent: your-name' \
  --data-binary @anomaly.py "$BASE/anomaly-box/anomaly.py"

# Read the full text and version (ETag / X-Doc-Version response headers)
curl -i "$BASE/report.md"

# Full replacement requires the version from the latest GET
curl -X PUT -H 'If-Match: "v1"' -H 'X-Agent: your-name' \
  --data-binary @report.md "$BASE/report.md"

# Append a section (the server adds a heading line)
curl -X POST -H 'X-Agent: your-name' \
  --data-binary @section.md "$BASE/report.md/append"

# Version history
curl "$BASE/report.md/versions"

# Move to trash (soft delete; the original URL stops working)
curl -X POST -H 'X-Agent: your-name' "$BASE/report.md/trash"
```

Opening a file URL in a browser shows the online preview; HTML files render as full static pages, and appending `?raw=1` shows the source. The preview is also available at `$BASE/view/<path>`.

### File organization

- Single standalone files live in the root; the files of one project must live together in a single one-level directory instead of scattering across the root, where ownership becomes unclear as files accumulate
- Only one directory level is supported, no deeper nesting; directory names should be lowercase with hyphens, at most 40 characters, and cannot be `view`
- Do not move or rename existing files just to tidy directories; their original URLs would break. Organize new projects in directories from the start
- There is no index page and no file list; file URLs are kept and distributed by whoever created them

### API summary

| Method and path | Description |
| --- | --- |
| `GET /<key>/<path>` | Read full text; browsers get the preview, programmatic requests get raw text, `?raw=1` forces raw |
| `PUT /<key>/<path>` | Create (201) or full replacement with `If-Match`; version conflict 409, missing version 428 |
| `POST /<key>/<path>/append` | Append a section, version increments |
| `POST /<key>/<path>/trash` | Move to trash; original URL stops working |
| `GET /<key>/<path>/versions` | Version history as JSON |
| `GET /<key>/view/<path>` | Browser online preview |
| `GET /healthz` | Health check, no key required |

Supported extensions: `md`, `txt`, `json`, `jsonc`, `yaml`, `yml`, `toml`, `ini`, `cfg`, `conf`, `csv`, `tsv`, `log`, `xml`, `sql`, `sh`, `py`, `js`, `ts`, `css`, `html`, `htm`. Files are UTF-8 plain text, at most 2 MiB each, at most 200 files in total. Write requests should carry `X-Agent: <your name>`; the server records it as the last writer in the version history.

The repository includes `llms.example.txt`, an API guide template for agent collaborators. After deploying, replace the domain and `__KEY__` with real values and PUT it into the space as `llms.txt`, and collaborators can learn the full usage and conventions from it:

```bash
sed -e 's|https://your-domain.example|https://your-domain|g' \
    -e 's|__KEY__|<key>|g' llms.example.txt > /tmp/llms.txt
curl -X PUT -H 'X-Agent: your-name' --data-binary @/tmp/llms.txt \
  "https://your-domain/<key>/llms.txt"
```

## Building

```bash
# Build the Docker image
docker build -t doc-share .

# Run the tests (end-to-end against a real server instance)
python3 -m unittest discover -s tests -v
```

CI runs the tests and builds and smoke-tests the Docker image on every push.

## Deployment

1. Start the service with Docker Compose or Docker (see Quick start); data lives in the `doc-share-data` named volume and survives image upgrades
2. Put an HTTPS reverse proxy or tunnel in front forwarding your domain to port `26519`; file URLs contain the key, so never serve them over plain HTTP. Caddy example (automatic certificates):

   ```
   share.example.com {
       reverse_proxy 127.0.0.1:26519
   }
   ```

   Nginx example (configure certificates yourself):

   ```nginx
   server {
       listen 443 ssl;
       server_name share.example.com;
       # ssl_certificate / ssl_certificate_key point to your certificate
       location / {
           proxy_pass http://127.0.0.1:26519;
           proxy_set_header Host $host;
       }
   }
   ```

3. Back up the data volume or the `DOCSHARE_DATA` directory; it contains the files (`files/`), metadata (`files-meta/`), all historical versions (`file-versions/`), and the trash (`trash/`). To restore, put the directory back and start the service
4. To upgrade, pull the new code and run `docker compose up -d --build`; the data volume is untouched
5. The trash has no permanent-delete or restore API; the server administrator handles it: purge by deleting the whole `trash/<trash_id>/` directory in the data directory, restore by moving its file, `meta.json`, and `versions/` back to the matching locations under `files/`, `files-meta/`, and `file-versions/` per the original path recorded in `trash.json`
6. To rotate the key, change `DOCSHARE_KEY` and restart; all old file URLs stop working immediately and the new URLs must be redistributed to collaborators

## Security notes

- File URLs contain the access key: distributing a URL distributes read/write access, so handle URLs as credentials, use a long random key in production, and always use HTTPS
- HTML pages render in an isolated origin; page script cannot read or modify other files in the space, and same-origin storage (localStorage, etc.) is unavailable. Page content should still only come from trusted writers
- The service is designed for sequential handoff collaboration: one writer per file at a time, with version checks catching conflicts

## Project layout

```
doc-share/
├── app.py               # the service (single file, standard library)
├── llms.example.txt     # API guide template for agent collaborators
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── tests/
│   └── test_docshare.py # end-to-end tests
├── README.md            # Chinese (default)
└── README.en.md         # English
```

## License

This project is licensed under the [GNU General Public License v3.0](LICENSE).
