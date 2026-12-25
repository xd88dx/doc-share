#!/usr/bin/env python3
# docshare: shared TXT/Markdown documents for sequential agent handoff.
#   GET  /<key>/<path>              read file + ETag "v<N>"
#   PUT  /<key>/<path>              create (201 + url) or full replacement
#                                        with If-Match (409 on conflict)
#   POST /<key>/<path>/append       append a section (optional)
#   POST /<key>/<path>/trash        move file to trash (soft delete)
#   GET  /<key>/<path>/versions     version history (JSON)
#   GET  /<key>/view/<path>              human-readable page; .html/.htm
#                                        render as a full static page
#   GET  /healthz                        health check
# <path> is a root file name or one project directory + file name
# (e.g. anomaly-box/README.md); no deeper nesting. No index page, no
# file or directory list. Every write backs up the previous version
# and bumps the version. The 8-char key in the URL is the only gate.
import hashlib
import hmac
import html
import json
import os
import re
import shutil
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DOCSHARE_DATA", os.path.join(BASE, "data"))
KEY = os.environ.get("DOCSHARE_KEY", "")
PORT = int(os.environ.get("DOCSHARE_PORT", "26519"))
MAX_BYTES = 2 * 1024 * 1024
MAX_FILES = 200
LOCK = threading.Lock()
SHANGHAI = timezone(timedelta(hours=8))
EXTS = ("md", "txt", "json", "jsonc", "yaml", "yml", "toml", "ini", "cfg",
        "conf", "csv", "tsv", "log", "xml", "sql", "sh", "py", "js", "ts",
        "css", "html", "htm")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}\.(?:%s)$"
                     % "|".join(EXTS), re.IGNORECASE)
DIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
RESERVED_DIRS = ("view",)  # /<key>/view/<path> is the preview route
CONTENT_TYPES = {
    "md": "text/markdown", "json": "application/json",
    "jsonc": "application/json", "yaml": "application/yaml",
    "yml": "application/yaml", "toml": "application/toml",
    "csv": "text/csv", "tsv": "text/tab-separated-values",
    "xml": "application/xml", "css": "text/css",
    "js": "text/javascript",
    # Raw html is served as plain text; it only renders as a page on the
    # browser/view path below, never on a programmatic read.
}
HTML_EXTS = ("html", "htm")
# Rendered pages run in an opaque origin: inline/external CSS and JS work,
# but page script cannot read or write other files in the space, and the
# key-bearing URL is not leaked to external resources via Referer.
HTML_CSP = ("sandbox allow-scripts allow-forms allow-modals allow-popups "
            "allow-popups-to-escape-sandbox allow-downloads "
            "allow-top-navigation-by-user-activation")


def ext_of(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""



def now():
    return datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S +08:00")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Doc:
    """One versioned document: current file + meta + version backups."""

    def __init__(self, name, doc_path, meta_path, versions_dir):
        self.name = name
        self.doc = doc_path
        self.meta_path = meta_path
        self.versions = versions_dir

    def exists(self):
        return os.path.exists(self.doc) and os.path.exists(self.meta_path)

    def load_meta(self):
        try:
            with open(self.meta_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def save_meta(self, meta):
        atomic_write(self.meta_path,
                     json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))

    def read(self):
        meta = self.load_meta()
        with open(self.doc, "rb") as f:
            return f.read(), meta

    def _record(self, meta, data, agent, action):
        atomic_write(os.path.join(self.versions, "v%06d.md" % meta["version"]), data)
        atomic_write(self.doc, data)
        meta["updated_at"] = now()
        meta["last_agent"] = agent
        meta["history"] = (meta.get("history") or [])[-199:] + [{
            "version": meta["version"], "at": now(), "agent": agent,
            "action": action, "bytes": len(data), "sha256": sha256(data),
        }]
        self.save_meta(meta)
        return meta

    def create(self, data, agent, action="create"):
        meta = {"version": 1, "history": []}
        return self._record(meta, data, agent, action)

    def write(self, data, agent, action):
        meta = self.load_meta()
        meta["version"] += 1
        return self._record(meta, data, agent, action)



def file_doc(name):
    return Doc(name,
               os.path.join(DATA, "files", name),
               os.path.join(DATA, "files-meta", name + ".json"),
               os.path.join(DATA, "file-versions", name))


def valid_name(name):
    """Root file name, or one project directory + file name."""
    parts = name.split("/")
    if len(parts) == 1:
        return bool(NAME_RE.match(parts[0])) and ".." not in parts[0]
    if len(parts) == 2:
        directory, filename = parts
        return (bool(DIR_RE.match(directory)) and ".." not in directory
                and directory.lower() not in RESERVED_DIRS
                and bool(NAME_RE.match(filename)) and ".." not in filename)
    return False



def list_files():
    names = []
    files_dir = os.path.join(DATA, "files")
    if os.path.isdir(files_dir):
        for root, _dirs, filenames in os.walk(files_dir):
            for filename in filenames:
                rel = os.path.relpath(os.path.join(root, filename), files_dir)
                rel = rel.replace(os.sep, "/")
                if valid_name(rel):
                    names.append(rel)
    return sorted(names)


def parse_version(value):
    if not value:
        return None
    m = re.search(r"v?(\d+)", value)
    return int(m.group(1)) if m else None


def clean_agent(value):
    value = value or "agent"
    try:  # headers arrive latin-1 decoded; recover UTF-8 agent names
        value = value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    value = re.sub(r"[^\w\- ]", "", value, flags=re.UNICODE).strip()
    return (value or "agent")[:64]


def _inline(text):
    text = html.escape(text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
                  r'<a href="\2" rel="noopener noreferrer">\1</a>', text)
    return text


def render_markdown(text):
    out, in_code, in_list = [], False, None
    for line in text.splitlines():
        if line.strip().startswith("```"):
            if in_list:
                out.append("</%s>" % in_list); in_list = None
            out.append("</code></pre>" if in_code else "<pre><code>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line) + "\n")
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        li = re.match(r"^\s*[-*]\s+(.*)$", line)
        ol = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if li or ol:
            kind = "ul" if li else "ol"
            if in_list != kind:
                if in_list:
                    out.append("</%s>" % in_list)
                out.append("<%s>" % kind); in_list = kind
            out.append("<li>%s</li>" % _inline((li or ol).group(1)))
            continue
        if in_list:
            out.append("</%s>" % in_list); in_list = None
        if m:
            level = len(m.group(1))
            out.append("<h%d>%s</h%d>" % (level, _inline(m.group(2)), level))
        elif re.match(r"^\s*(-{3,}|\*{3,})\s*$", line):
            out.append("<hr>")
        elif line.startswith("> "):
            out.append("<blockquote>%s</blockquote>" % _inline(line[2:]))
        elif line.strip():
            out.append("<p>%s</p>" % _inline(line))
    if in_list:
        out.append("</%s>" % in_list)
    if in_code:
        out.append("</code></pre>")
    return '<div class="md">%s</div>' % "\n".join(out)


def _highlight_json(text):
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except Exception:
        pass
    esc = html.escape(text)
    esc = re.sub(r'(&quot;(?:[^&]|&(?!quot;))*?&quot;)(\s*:)',
                 r'<span class="k">\1</span>\2', esc)
    esc = re.sub(r':\s*(&quot;(?:[^&]|&(?!quot;))*?&quot;)',
                 r': <span class="s">\1</span>', esc)
    esc = re.sub(r':\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)',
                 r': <span class="n">\1</span>', esc)
    esc = re.sub(r':\s*(true|false|null)\b', r': <span class="b">\1</span>', esc)
    return esc


def _highlight_kv(text):
    lines = []
    for line in text.splitlines():
        esc = html.escape(line)
        if re.match(r"\s*(#|//|;)", line):
            esc = '<span class="c">%s</span>' % esc
        else:
            esc = re.sub(r"^(\s*-?\s*)([A-Za-z0-9_.\-&quot;']+)(\s*[:=])",
                         r'\1<span class="k">\2</span>\3', esc)
            esc = re.sub(r"([:=]\s*)(&quot;.*?&quot;|'.*?')",
                         r'\1<span class="s">\2</span>', esc)
        lines.append(esc)
    return "\n".join(lines)


def render_preview(name, data, meta, raw_url, versions_url):
    text = data.decode("utf-8", "replace")
    ext = ext_of(name)
    if ext == "md":
        body = render_markdown(text)
    elif ext in ("json", "jsonc"):
        body = '<pre class="code">%s</pre>' % _highlight_json(text)
    elif ext in ("yaml", "yml", "toml", "ini", "cfg", "conf"):
        body = '<pre class="code">%s</pre>' % _highlight_kv(text)
    else:
        body = '<pre class="code">%s</pre>' % html.escape(text)
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>%s · v%d</title><style>"
        ":root{color-scheme:light dark}"
        "body{font-family:system-ui,-apple-system,sans-serif;max-width:900px;"
        "margin:0 auto;padding:20px 16px 48px;line-height:1.65}"
        "header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:baseline;"
        "border-bottom:1px solid #8884;padding-bottom:12px;margin-bottom:20px}"
        "header b{font-size:18px}header small{opacity:.65}"
        "header nav{margin-left:auto;display:flex;gap:14px;font-size:14px}"
        "a{color:#2563eb}@media(prefers-color-scheme:dark){a{color:#7aa7ff}}"
        "pre.code{background:#8881;border:1px solid #8883;border-radius:10px;"
        "padding:16px;overflow:auto;font:13.5px/1.6 ui-monospace,Menlo,Consolas,monospace}"
        ".k{color:#b45309}.s{color:#15803d}.n{color:#2563eb}.b{color:#9333ea}"
        ".c{opacity:.55;font-style:italic}"
        "@media(prefers-color-scheme:dark){.k{color:#fbbf24}.s{color:#4ade80}"
        ".n{color:#93c5fd}.b{color:#c084fc}}"
        ".md h1{font-size:26px}.md h2{font-size:21px}.md h3{font-size:17px}"
        ".md code{background:#8882;padding:1px 5px;border-radius:5px;"
        "font:13.5px ui-monospace,Menlo,Consolas,monospace}"
        ".md pre{background:#8881;border:1px solid #8883;border-radius:10px;"
        "padding:16px;overflow:auto}.md pre code{background:none;padding:0}"
        ".md blockquote{border-left:3px solid #8886;margin-left:0;"
        "padding-left:14px;opacity:.85}"
        "</style></head><body><header><b>%s</b>"
        "<small>v%d · 更新于 %s · 最后写入 %s</small>"
        "<nav><a href=\"%s\">原文</a><a href=\"%s\">版本历史</a></nav></header>"
        "%s</body></html>"
    ) % (html.escape(name), meta["version"], html.escape(name),
         meta["version"], html.escape(str(meta.get("updated_at", ""))),
         html.escape(str(meta.get("last_agent", ""))),
         html.escape(raw_url), html.escape(versions_url), body)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "docshare"

    def log_message(self, *args):
        pass  # silent by design, no log files

    # -- helpers ---------------------------------------------------------
    def send_body(self, code, body, content_type, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # Early rejections (400/403) respond before the request body is
        # read; leftover bytes would corrupt the next request on a
        # reused keep-alive connection, so close it instead.
        try:
            unread = int(self.headers.get("Content-Length") or 0) > 0
        except ValueError:
            unread = True
        if (unread or self.headers.get("Transfer-Encoding")) \
                and not getattr(self, "_body_consumed", False):
            self.send_header("Connection", "close")
            self.close_connection = True
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, code, obj, extra=None):
        self.send_body(code, json.dumps(obj, ensure_ascii=False),
                       "application/json; charset=utf-8", extra)

    def not_found(self):
        return self.send_json(404, {"ok": False, "error": "not found"})

    def base_url(self):
        host = self.headers.get("Host") or ("127.0.0.1:%d" % PORT)
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip()
        if proto not in ("http", "https"):
            try:  # Cloudflare Tunnel sends Cf-Visitor: {"scheme":"https"}
                proto = json.loads(self.headers.get("Cf-Visitor") or "{}").get("scheme", "")
            except Exception:
                proto = ""
        if proto not in ("http", "https"):
            proto = "http"
        return "%s://%s" % (proto, host)

    def file_urls(self, name):
        return (self.base_url() + "/" + KEY + "/" + name,
                self.base_url() + "/" + KEY + "/view/" + name)

    def route(self):
        parsed = urlparse(self.path)
        parts = [unquote(p) for p in parsed.path.split("/") if p]
        return parsed, parts

    def authorized(self, parts):
        return bool(KEY) and len(parts) >= 1 and hmac.compare_digest(parts[0], KEY)

    def doc_for(self, name):
        return file_doc(name)

    def cross_origin_write(self):
        """True for browser writes from another (or an opaque) origin.

        API clients send no Origin and are unaffected. A rendered HTML
        page runs in an opaque origin (Origin: null), so its script and
        forms cannot append to, trash, or replace files in the space.
        """
        origin = self.headers.get("Origin")
        if not origin:
            return False
        return urlparse(origin).netloc != (self.headers.get("Host") or "")

    def resolve(self, parts):
        """Return (doc, action) or (None, None). action: raw|view|versions|append|trash

        All routes sit behind the key prefix: /<key>/<path>,
        /<key>/<path>/versions|append|trash, /<key>/view/<path>, where
        <path> is a root file or <dir>/<file> (one directory level).
        No index page, no file or directory list.
        """
        if not self.authorized(parts):
            return None, None
        rest = parts[1:]
        if rest and rest[0] == "view":
            name = "/".join(rest[1:])
            if valid_name(name):
                return self.doc_for(name), "view"
            return None, "badname"
        if rest and rest[-1] in ("versions", "append", "trash") \
                and len(rest) in (2, 3):
            name = "/".join(rest[:-1])
            if valid_name(name):
                return self.doc_for(name), rest[-1]
            return None, "badname"
        name = "/".join(rest)
        if valid_name(name):
            return self.doc_for(name), "raw"
        return None, "badname" if rest else None

    def read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            self.send_json(411, {"ok": False, "error": "Content-Length required"})
            return None
        try:
            length = int(length)
        except ValueError:
            self.send_json(400, {"ok": False, "error": "bad Content-Length"})
            return None
        if length > MAX_BYTES:
            self.send_json(413, {"ok": False, "error": "document too large",
                                 "max_bytes": MAX_BYTES})
            return None
        data = self.rfile.read(length)
        self._body_consumed = True
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            self.send_json(400, {"ok": False, "error": "body must be UTF-8 text"})
            return None
        if not text.strip():
            self.send_json(400, {"ok": False, "error": "empty document rejected"})
            return None
        return data

    def doc_headers(self, data, meta):
        return {"ETag": '"v%d"' % meta["version"],
                "X-Doc-Version": str(meta["version"]),
                "X-Doc-Sha256": sha256(data)}

    def write_result(self, code, doc, data, meta, created=False):
        url, view_url = self.file_urls(doc.name)
        return self.send_json(code, {
            "ok": True, "name": doc.name, "created": created,
            "version": meta["version"], "bytes": len(data),
            "sha256": sha256(data), "url": url, "view_url": view_url},
            {"ETag": '"v%d"' % meta["version"]})

    # -- GET -------------------------------------------------------------
    def do_GET(self):
        self._body_consumed = False
        parsed, parts = self.route()
        if parsed.path == "/healthz":
            return self.send_body(200, "ok\n", "text/plain; charset=utf-8")
        with LOCK:
            doc, action = self.resolve(parts)
            if action is None or action == "badname":
                return self.not_found()
            if not doc.exists():
                return self.send_json(404, {
                    "ok": False, "error": "file not found", "name": doc.name,
                    "hint": "PUT to this URL to create it"})
            data, meta = doc.read()
        headers = self.doc_headers(data, meta)
        if action == "raw":
            query = parse_qs(parsed.query)
            accept = self.headers.get("Accept") or ""
            # Browser navigation (Accept starts with text/html) gets the
            # preview page; API clients (curl, agents) get the raw text.
            if query.get("view") == ["1"] or (
                    query.get("raw") != ["1"]
                    and accept.lstrip().lower().startswith("text/html")):
                action = "view"
        if action == "raw":
            ctype = CONTENT_TYPES.get(ext_of(doc.name), "text/plain")
            return self.send_body(200, data, ctype + "; charset=utf-8", headers)
        if action == "versions":
            url, view_url = self.file_urls(doc.name)
            return self.send_json(200, {
                "ok": True, "name": doc.name, "url": url, "view_url": view_url,
                "version": meta["version"],
                "updated_at": meta.get("updated_at"),
                "last_agent": meta.get("last_agent"),
                "history": meta.get("history") or []}, headers)
        if action == "view":
            headers = dict(headers, **{"Referrer-Policy": "no-referrer"})
            if ext_of(doc.name) in HTML_EXTS:
                # Full static page, exactly as authored. Source stays
                # available at ?raw=1 and on programmatic reads.
                headers["Content-Security-Policy"] = HTML_CSP
                headers["X-Content-Type-Options"] = "nosniff"
                return self.send_body(200, data,
                                      "text/html; charset=utf-8", headers)
            url, _ = self.file_urls(doc.name)
            page = render_preview(doc.name, data, meta, url + "?raw=1", url + "/versions")
            return self.send_body(200, page, "text/html; charset=utf-8", headers)
        return self.not_found()

    do_HEAD = do_GET

    def do_DELETE(self):
        self._body_consumed = False
        # No permanent-delete API: trashing is the only removal path, and
        # trash contents can only be purged/restored server-side.
        return self.not_found()

    # -- PUT: create or full replacement ---------------------------------
    def do_PUT(self):
        self._body_consumed = False
        if self.cross_origin_write():
            return self.send_json(403, {"ok": False,
                                        "error": "cross-origin write rejected"})
        parsed, parts = self.route()
        with LOCK:
            doc, action = self.resolve(parts)
        if doc is None or action != "raw":
            return self.send_json(400, {
                "ok": False, "error": "PUT target must be /<key>/<name>.<ext> "
                "or /<key>/<dir>/<name>.<ext> (one directory level) "
                "with ext in " + "/".join(EXTS) +
                " (letters, digits, . _ -; file max 80 chars, dir max 40)"})
        data = self.read_body()
        if data is None:
            return
        base = parse_version(self.headers.get("If-Match")
                             or self.headers.get("X-Base-Version"))
        create_only = (self.headers.get("If-None-Match") or "").strip() == "*"
        agent = clean_agent(self.headers.get("X-Agent"))
        with LOCK:
            if not doc.exists():
                if len(list_files()) >= MAX_FILES:
                    return self.send_json(507, {"ok": False,
                                                "error": "too many files"})
                if base is not None:
                    return self.send_json(409, {
                        "ok": False, "error": "file does not exist yet",
                        "hint": "PUT without If-Match to create it"})
                meta = doc.create(data, agent)
                return self.write_result(201, doc, data, meta, created=True)
            _, meta = doc.read()
            current = meta["version"]
            if create_only:
                return self.send_json(409, {
                    "ok": False, "error": "file already exists",
                    "name": doc.name, "version": current,
                    "url": self.file_urls(doc.name)[0],
                    "hint": "choose another name, or GET then PUT with If-Match"})
            if base is None:
                return self.send_json(428, {
                    "ok": False, "error": "If-Match version required",
                    "version": current,
                    "hint": 'GET the document, edit the full text, then PUT '
                            'with If-Match: "v%d"' % current})
            if base != current:
                return self.send_json(409, {
                    "ok": False, "error": "version conflict",
                    "version": current,
                    "hint": "re-GET the latest document, merge, retry; "
                            "do not force overwrite"})
            meta = doc.write(data, agent, "replace")
        return self.write_result(200, doc, data, meta)

    def do_trash(self, doc):
        """Move a file (with meta and version backups) into data/trash/."""
        agent = clean_agent(self.headers.get("X-Agent"))
        base = parse_version(self.headers.get("If-Match")
                             or self.headers.get("X-Base-Version"))
        with LOCK:
            if not doc.exists():
                return self.send_json(404, {
                    "ok": False, "error": "file not found", "name": doc.name})
            _, meta = doc.read()
            if base is not None and base != meta["version"]:
                return self.send_json(409, {
                    "ok": False, "error": "version conflict",
                    "version": meta["version"],
                    "hint": "re-GET the latest document before trashing"})
            stamp = datetime.now(SHANGHAI).strftime("%Y%m%d-%H%M%S")
            flat = doc.name.replace("/", "--")
            trash_id = "%s.%s.v%d" % (flat, stamp, meta["version"])
            dest = os.path.join(DATA, "trash", trash_id)
            n = 2
            while os.path.exists(dest):
                dest = os.path.join(DATA, "trash", "%s-%d" % (trash_id, n))
                trash_id = "%s.%s.v%d-%d" % (flat, stamp, meta["version"], n)
                n += 1
            os.makedirs(dest)
            shutil.move(doc.doc, os.path.join(dest, os.path.basename(doc.name)))
            shutil.move(doc.meta_path, os.path.join(dest, "meta.json"))
            if os.path.isdir(doc.versions):
                shutil.move(doc.versions, os.path.join(dest, "versions"))
            if "/" in doc.name:  # drop the project dir once it is empty
                for path in (doc.doc, doc.meta_path, doc.versions):
                    try:
                        os.rmdir(os.path.dirname(path))
                    except OSError:
                        pass
            atomic_write(os.path.join(dest, "trash.json"), json.dumps({
                "name": doc.name, "version": meta["version"],
                "trashed_at": now(), "trashed_by": agent,
                "trash_id": trash_id}, ensure_ascii=False).encode("utf-8"))
        return self.send_json(200, {
            "ok": True, "name": doc.name, "trashed": True,
            "trash_id": trash_id, "version": meta["version"]})

    # -- POST: append / trash ----------------------------------------------
    def do_POST(self):
        self._body_consumed = False
        if self.cross_origin_write():
            return self.send_json(403, {"ok": False,
                                        "error": "cross-origin write rejected"})
        parsed, parts = self.route()
        with LOCK:
            doc, action = self.resolve(parts)
        if doc is not None and action == "trash":
            return self.do_trash(doc)
        if doc is None or action != "append":
            return self.not_found()
        data = self.read_body()
        if data is None:
            return
        query = parse_qs(parsed.query)
        agent = clean_agent((query.get("agent") or [None])[0]
                            or self.headers.get("X-Agent"))
        section = ("\n\n## %s · %s\n\n" % (agent, now())).encode("utf-8") \
            + data.rstrip() + b"\n"
        with LOCK:
            if not doc.exists():
                return self.send_json(404, {
                    "ok": False, "error": "file not found", "name": doc.name,
                    "hint": "PUT to the file URL to create it first"})
            current, _ = doc.read()
            meta = doc.write(current.rstrip() + section, agent, "append")
            new_data, _ = doc.read()
        return self.write_result(200, doc, new_data, meta)


def main():
    if not KEY:
        raise SystemExit("DOCSHARE_KEY missing")
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
