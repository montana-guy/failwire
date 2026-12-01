"""OpenAI-compatible gateway that fails over across a pool of providers."""
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .pool import Pool
from .usage import Usage, extract_usage

DASHBOARD = os.path.join(os.path.dirname(__file__), "dashboard.html")
MAX_BODY = 20 * 1024 * 1024
TIMEOUT = 300


def _retry_after(headers):
    try:
        return int(headers.get("Retry-After"))
    except (TypeError, ValueError):
        return None


def make_handler(cfg, pool, usage):
    class Handler(BaseHTTPRequestHandler):
        server_version = "failwire"

        def log_message(self, fmt, *args):  # quieter console
            pass

        # ---- helpers -------------------------------------------------
        def _json(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _error(self, code, message, kind="failwire_error"):
            self._json(code, {"error": {"message": message, "type": kind}})

        def _authorized(self):
            token = cfg.get("access_token")
            if not token:
                return True
            got = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            return hmac.compare_digest(got.encode(), token.encode())

        # ---- routes --------------------------------------------------
        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(DASHBOARD, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/status":
                self._json(200, {"providers": pool.status(), "usage": usage.summary()})
            elif self.path == "/v1/models":
                if not self._authorized():
                    return self._error(401, "Missing or wrong access token.", "auth_error")
                names = ["auto"] + sorted({f"pool:{p['tier']}" for p in pool.providers})
                for p in pool.providers:
                    names += [m for m in p["models"] if m not in names]
                self._json(200, {"object": "list",
                                 "data": [{"id": n, "object": "model", "owned_by": "failwire"} for n in names]})
            else:
                self._error(404, "Not found.")

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                return self._error(404, "Only /v1/chat/completions is supported.")
            if not self._authorized():
                return self._error(401, "Missing or wrong access token.", "auth_error")
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return self._error(400, "Request body missing or too large.")
            try:
                body = json.loads(self.rfile.read(length))
                assert isinstance(body, dict) and isinstance(body.get("messages"), list)
            except (ValueError, AssertionError):
                return self._error(400, 'Body must be JSON with a "messages" list.')

            requested = body.get("model") or "auto"
            tried = []
            for provider in pool.candidates(requested):
                result = self._forward(provider, requested, body)
                tried.append(f"{provider['name']} ({result})")
                if result == "done":
                    return
            if not tried:
                return self._error(404, f'No enabled provider serves model "{requested}".')
            self._error(503, "Every provider failed: " + "; ".join(tried), "pool_exhausted")

        # ---- proxying ------------------------------------------------
        def _forward(self, provider, requested, body):
            """Returns "done" once a response was sent to the client, else a failure reason."""
            model = Pool.upstream_model(provider, requested)
            payload = dict(body, model=model)
            if payload.get("stream"):
                payload.setdefault("stream_options", {"include_usage": True})
            headers = {"Content-Type": "application/json"}
            if provider.get("api_key"):
                headers["Authorization"] = f"Bearer {provider['api_key']}"
            req = urllib.request.Request(provider["base_url"] + "/chat/completions",
                                         data=json.dumps(payload).encode(), headers=headers, method="POST")
            start = time.monotonic()
            try:
                resp = urllib.request.urlopen(req, timeout=TIMEOUT)
            except urllib.error.HTTPError as e:
                with e:
                    detail = e.read().decode("utf-8", "replace")
                ms = int((time.monotonic() - start) * 1000)
                usage.record(provider, model, False, ms)
                if pool.record_failure(provider, e.code, _retry_after(e.headers), detail):
                    return f"HTTP {e.code}"
                # Request problem: pass the upstream error straight back.
                self.send_response(e.code)
                self.send_header("Content-Type", e.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(detail.encode())))
                self.end_headers()
                self.wfile.write(detail.encode())
                return "done"
            except (urllib.error.URLError, OSError) as e:
                usage.record(provider, model, False, int((time.monotonic() - start) * 1000))
                pool.record_failure(provider, None, None, e)
                return "unreachable"

            # Upstream accepted: from here on we commit to this provider.
            pool.record_success(provider)
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
            self.send_header("X-Failwire-Provider", provider["name"])
            self.send_header("Connection", "close")
            self.end_headers()
            tail = ""
            try:
                with resp:
                    while chunk := resp.read1(16384) if hasattr(resp, "read1") else resp.read(16384):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        tail = (tail + chunk.decode("utf-8", "replace"))[-8192:]
            except OSError:
                pass  # client hung up mid-stream
            pt, ct = extract_usage(tail)
            usage.record(provider, model, True, int((time.monotonic() - start) * 1000), pt, ct)
            self.close_connection = True
            return "done"

    return Handler


def build_server(cfg, usage_path=None):
    pool = Pool(cfg["providers"])
    usage = Usage(usage_path)
    httpd = ThreadingHTTPServer((cfg["host"], cfg["port"]), make_handler(cfg, pool, usage))
    httpd.pool, httpd.usage = pool, usage
    return httpd
