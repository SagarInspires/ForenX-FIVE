"""HTTP API and static workbench, bound to loopback by default."""
import argparse
import base64
import hmac
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import re
from pathlib import Path
import threading
from urllib.parse import parse_qs, quote, urlsplit
import webbrowser

import cv2 as cv

from forensic import integrations, processing
from forensic.accounts import Accounts, SESSION_SECONDS
from forensic.store import MAX_BYTES, Store


ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": ("index.html", "text/html"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
    "/styles.css": ("styles.css", "text/css"),
    "/login": ("login.html", "text/html"),
    "/login.js": ("login.js", "text/javascript"),
}
WORK = threading.BoundedSemaphore(2)


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, payload, content_type, disposition=None, status=200, content_range=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if status == 401 and not getattr(self.server, "accounts", None):
            self.send_header("WWW-Authenticate", 'Basic realm="ForenX FIVE", charset="UTF-8"')
        if getattr(self, "session_cookie", None):
            self.send_header("Set-Cookie", self.session_cookie)
        if getattr(self, "redirect_to", None):
            self.send_header("Location", self.redirect_to)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' blob:")
        if content_range:
            self.send_header("Content-Range", content_range)
        if content_type.startswith("video/"):
            self.send_header("Accept-Ranges", "bytes")
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        self.wfile.write(payload)

    def media(self, data, content_type):
        range_header = self.headers.get("Range")
        if not range_header:
            self.send_bytes(data, content_type)
            return
        interval = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
        size = len(data)
        if interval and any(interval.groups()):
            start, end = interval.groups()
            low = int(start) if start else max(0, size - int(end))
            high = min(size - 1, int(end)) if start and end else size - 1
            if 0 <= low <= high < size:
                self.send_bytes(data[low:high + 1], content_type, status=206,
                                content_range=f"bytes {low}-{high}/{size}")
                return
        self.send_bytes(b"", content_type, status=416, content_range=f"bytes */{size}")

    def json(self, data, status=200, disposition=None):
        self.send_bytes(json.dumps(data, indent=2, allow_nan=False).encode(), "application/json; charset=utf-8",
                        disposition, status)

    def session_token(self):
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            session = cookies.get("forenx_session")
            return session.value if session else ""
        except CookieError:
            return ""

    def account_action(self, accounts, path):
        if self.headers.get("X-Workbench") != "1":
            self.json({"error": "Missing workbench request header."}, 403)
            return
        if path == "/api/auth/logout":
            accounts.signout(self.session_token())
            token, age = "", 0
        else:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 4096:
                raise ValueError("Invalid account request.")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Invalid account request.")
            token = accounts.authenticate(data, signup=path == "/api/auth/signup")
            age = SESSION_SECONDS
        self.session_cookie = f"forenx_session={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict"
        if getattr(self.server, "public_host", None):
            self.session_cookie += "; Secure"
        self.json({"ok": True})

    def dispatch(self, post=False):
        port = self.server.server_port
        url = urlsplit(self.path)
        if not post and url.path == "/healthz":
            self.json({"status": "ok"})
            return
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}", getattr(self.server, "public_host", None))
        if self.headers.get("Host", "").lower() not in hosts:
            self.json({"error": "Open the workbench using its configured address."}, 403)
            return
        path = url.path
        accounts = getattr(self.server, "accounts", None)
        credentials = getattr(self.server, "credentials", None)
        operator = getattr(self.server, "operator", None)
        db = self.server.store
        if accounts:
            if post and path in ("/api/auth/login", "/api/auth/signup", "/api/auth/logout"):
                self.account_action(accounts, path)
                return
            user = accounts.user(self.session_token())
            if not post and path == "/api/auth/session":
                self.json({"email": user["email"] if user else None,
                           "temporaryStorage": getattr(self.server, "temporary_storage", False)})
                return
            if not user and path not in ("/login", "/login.js", "/styles.css"):
                if not post and path == "/":
                    self.redirect_to = "/login"
                    self.send_bytes(b"", "text/plain", status=303)
                else:
                    self.json({"error": "Sign in to ForenX FIVE."}, 401)
                return
            if user:
                operator = user["email"]
                if path not in STATIC:
                    db = accounts.store(user)
        elif credentials:
            prefix, _, token = self.headers.get("Authorization", "").partition(" ")
            if prefix.lower() != "basic" or not hmac.compare_digest(token.encode(), credentials):
                self.json({"error": "Sign in to ForenX FIVE."}, 401)
                return
        parts = path.strip("/").split("/")
        if not post and path == "/api/auth/session":
            self.json({"email": None})
            return
        if post:
            if self.headers.get("X-Workbench") != "1":
                self.json({"error": "Missing workbench request header."}, 403)
                return
            cap = MAX_BYTES if path in ("/api/cases", "/api/evidence/upload") else 64 * 1024
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > cap:
                self.json({"error": "Request is empty or exceeds the size limit."}, 413)
                return
            if path in ("/api/cases", "/api/evidence/upload"):
                query = parse_qs(url.query)
                filename = query.get("name", ["evidence"])[0]
                investigation = query.get("investigation", [None])[0]
                modified = int(query["modified"][0]) if "modified" in query else None
                with WORK:
                    self.json(db.upload(filename, self.rfile.read(length), investigation, modified, operator), 201)
                return
            if path == "/api/investigations" or (len(parts) == 4 and parts[:2] == ["api", "investigations"] and parts[3] in ("archive", "access")):
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict):
                    raise ValueError("Request must be a JSON object.")
                if path == "/api/investigations":
                    self.json(db.create_case(request), 201)
                elif parts[3] == "archive":
                    self.json(db.archive_case(parts[2], request.get("archived")))
                else:
                    self.json(db.touch_case(parts[2]))
                return
            if len(parts) == 4 and parts[:2] == ["api", "cases"] and parts[3] in ("operations", "preview"):
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict):
                    raise ValueError("Request must be a JSON object.")
                with WORK:
                    if parts[3] == "preview":
                        self.send_bytes(db.process(parts[2], request, preview=True), "image/png")
                    else:
                        self.json(db.process(parts[2], request, operator=operator), 201)
                return
        elif path in STATIC:
            name, mime = STATIC[path]
            self.send_bytes((ROOT / "web" / name).read_bytes(), mime + "; charset=utf-8")
            return
        elif path == "/api/config":
            self.json({"tools": processing.TOOLS, "models": integrations.models(),
                       "ocr": integrations.tesseract() is not None})
            return
        elif path == "/api/investigations":
            self.json(db.investigations())
            return
        elif path == "/api/cases":
            self.json(db.list_cases())
            return
        elif parts[:2] == ["api", "cases"] and len(parts) >= 3:
            case = parts[2]
            if len(parts) == 3:
                self.json(db.get(case))
                return
            if len(parts) == 4 and parts[3] == "verify":
                self.json(db.verify(case, parse_qs(url.query).get("head", [None])[0]))
                return
            if len(parts) == 4 and parts[3] == "audit":
                self.json(db.get(case), disposition='attachment; filename="forensic-audit.json"')
                return
            if len(parts) == 4 and parts[3] == "report":
                data = db.get(case)
                heading = escape(data["name"])
                rows = []
                for record in data["versions"]:
                    kind = record["kind"]
                    label = escape(processing.TOOLS.get(kind, (kind.replace("_", " ").title(),))[0])
                    metadata = escape(json.dumps(record["meta"], indent=2, ensure_ascii=False))
                    view = ""
                    if record["has_image"]:
                        url = f"/api/cases/{data['id']}/image/{record['id']}"
                        view = f'<p><a href="{url}">Open recorded image</a></p>'
                    rows.append(f'<article><h2>{label}</h2><p>{record["created"]} ? {record["id"]}'
                                f' ? Parent {record["parent"] or "none"}</p>{view}<pre>{metadata}</pre></article>')
                head = data["ledger"][-1]["digest"] if data["ledger"] else "Unavailable"
                report = ('<!doctype html><html lang="en"><meta charset="utf-8">'
                          '<title>ForenX FIVE Case Report</title><style>body{max-width:850px;margin:2rem auto;padding:0 1rem;'
                          'font:15px system-ui} pre{white-space:pre-wrap;overflow-wrap:anywhere}'
                          'article{border-top:1px solid #aaa;break-inside:avoid}</style>'
                          f'<h1>Evidence processing report</h1><p>{heading}</p>'
                          f'<p>Case {data["id"]} ? Imported {data["created"]}</p>'
                          f'<p>Source SHA-256 {data["sha256"]}</p><p>Audit head {head}</p>{"".join(rows)}</html>')
                self.send_bytes(report.encode(), "text/html; charset=utf-8")
                return
            if len(parts) == 4 and parts[3] == "source":
                data, name = db.blob(case)
                self.send_bytes(data, "application/octet-stream", "attachment; filename*=UTF-8''" + quote(name, safe=""))
                return
            if len(parts) == 4 and parts[3] == "play":
                if db.get(case)["media"] != "video":
                    raise ValueError("Playback is available for video evidence.")
                data, name = db.blob(case)
                mime = mimetypes.guess_type(name)[0] or "video/mp4"
                self.media(data, mime)
                return
            if len(parts) == 5 and parts[3] == "video":
                download = url.query == "download"
                data = db.video_output(case, parts[4], download)
                if download:
                    self.send_bytes(data, "video/webm", f'attachment; filename="stabilized-{parts[4]}.webm"')
                else:
                    self.media(data, "video/webm")
                return
            if len(parts) == 5 and parts[3] == "image":
                if url.query == "download":
                    data, name, checksum = db.export(case, parts[4])
                    name = checksum[:12] + "-" + name
                else:
                    data, name = db.blob(case, parts[4])
                disposition = f'attachment; filename="enhancement-{name}"' if url.query == "download" else None
                self.send_bytes(data, "image/png", disposition)
                return
        raise KeyError("Endpoint not found.")

    def serve_request(self, post=False):
        try:
            self.dispatch(post)
        except ConnectionError:
            return
        except KeyError as error:
            self.json({"error": error.args[0]}, 404)
        except PermissionError as error:
            self.json({"error": str(error)}, 403)
        except BlockingIOError as error:
            self.json({"error": str(error)}, 429)
        except (ValueError, cv.error) as error:
            self.json({"error": str(error)}, 400)
        except Exception:
            self.log_error("Unexpected request failure")
            import traceback
            traceback.print_exc()
            self.json({"error": "Internal workbench error. Check the server terminal."}, 500)

    def do_GET(self):
        self.serve_request()

    def do_POST(self):
        self.serve_request(post=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default=os.environ.get("FORENX_BIND", "127.0.0.1"))
    parser.add_argument("--port", default=os.environ.get("PORT", 8765), type=int)
    parser.add_argument("--data", type=Path,
                        default=os.environ.get("FORENX_DATA", ROOT / "cases" / "evidence.sqlite3"))
    parser.add_argument("--open", action="store_true", help="open workbench in your browser")
    args = parser.parse_args()
    password = os.environ.get("FORENX_PASSWORD")
    enable_accounts = os.environ.get("FORENX_ACCOUNTS") == "1"
    database_url = os.environ.get("FORENX_DATABASE_URL")
    if database_url and not enable_accounts:
        parser.error("FORENX_DATABASE_URL requires FORENX_ACCOUNTS=1.")
    public_host = (os.environ.get("FORENX_PUBLIC_HOST") or os.environ.get("RENDER_EXTERNAL_HOSTNAME") or "").lower()
    hosted = args.bind != "127.0.0.1" or bool(public_host)
    if (hosted or enable_accounts) and (not password or len(password) < 16):
        parser.error("Hosted and account modes require FORENX_PASSWORD with at least 16 characters.")
    if hosted and not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", public_host):
        parser.error("Hosted deployments require a valid FORENX_PUBLIC_HOST or RENDER_EXTERNAL_HOSTNAME.")
    with ThreadingHTTPServer((args.bind, args.port), Handler) as server:
        server.accounts = Accounts(args.data.parent / "accounts", password, database_url) if enable_accounts else None
        server.store = None if enable_accounts else Store(args.data)
        server.public_host = public_host
        server.temporary_storage = (hosted and not database_url
                                    and os.environ.get("FORENX_PERSISTENT_STORAGE") != "1")
        if password and not enable_accounts:
            operator = os.environ.get("FORENX_OPERATOR", "examiner")
            if ":" in operator or not operator.strip() or len(operator) > 120:
                parser.error("FORENX_OPERATOR must contain 1 to 120 characters without a colon.")
            server.credentials = base64.b64encode(f"{operator}:{password}".encode())
            server.operator = operator
        address = f"https://{public_host}" if public_host else f"http://127.0.0.1:{server.server_port}"
        print(f"ForenX FIVE running at {address}", flush=True)
        if args.open:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
