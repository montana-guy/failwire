import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from failwire.config import ConfigError, load_config
from failwire.pool import Pool
from failwire.server import build_server
from failwire.usage import extract_usage


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def fake_upstream(status, body=None, stream=False):
    """Start a fake OpenAI-style server. Returns (server, url, hits list)."""
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            hits.append({"body": req, "auth": self.headers.get("Authorization")})
            if stream:
                data = ('data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                        'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":2}}\n\n'
                        'data: [DONE]\n\n').encode()
                ctype = "text/event-stream"
            else:
                data = json.dumps(body or {
                    "choices": [{"message": {"content": "hello"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }).encode()
                ctype = "application/json"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1", hits


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.pool = Pool([
            {"name": "a", "tier": "cheap", "base_url": "x", "model": "m-a"},
            {"name": "b", "tier": "smart", "base_url": "x", "model": "m-b", "models": ["m-b", "m-b2"]},
            {"name": "c", "tier": "cheap", "base_url": "x", "model": "m-c", "disabled": True},
        ], clock=self.clock)

    def names(self, requested):
        return [p["name"] for p in self.pool.candidates(requested)]

    def test_routing(self):
        self.assertEqual(self.names("auto"), ["a", "b"])
        self.assertEqual(self.names("pool:cheap"), ["a"])
        self.assertEqual(self.names("m-b2"), ["b"])
        self.assertEqual(self.names("nope"), [])

    def test_cooldown_and_recovery(self):
        a = self.pool.providers[0]
        self.assertTrue(self.pool.record_failure(a, 429, retry_after=10))
        self.assertEqual(self.names("auto"), ["b"])
        self.clock.t += 11
        self.assertEqual(self.names("auto"), ["a", "b"])

    def test_bad_request_does_not_fail_over(self):
        self.assertFalse(self.pool.record_failure(self.pool.providers[0], 400))

    def test_all_cooling_returns_soonest(self):
        a, b = self.pool.providers[:2]
        self.pool.record_failure(a, 402)  # 1 hour
        self.pool.record_failure(b, 500)  # 30 s
        self.assertEqual(self.names("auto"), ["b"])


class ConfigTests(unittest.TestCase):
    def write(self, cfg):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f)
        self.addCleanup(os.remove, path)
        return path

    def test_missing_key_disables_provider(self):
        path = self.write({"providers": [
            {"name": "d", "base_url": "https://x/v1/", "model": "m", "key_env": "NOPE_KEY"}]})
        p = load_config(path, env={})["providers"][0]
        self.assertTrue(p["disabled"])
        self.assertEqual(p["base_url"], "https://x/v1")
        p = load_config(path, env={"NOPE_KEY": "k"})["providers"][0]
        self.assertFalse(p["disabled"])

    def test_rejects_bad_config(self):
        with self.assertRaises(ConfigError):
            load_config(self.write({"providers": []}))
        with self.assertRaises(ConfigError):
            load_config(self.write({"providers": [{"name": "x", "base_url": "ftp://x", "model": "m"}]}))

    def test_example_config_loads(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cfg = load_config(os.path.join(root, "failwire.config.example.json"), env={})
        self.assertFalse(cfg["providers"][0]["disabled"])  # ollama needs no key


class UsageTests(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(extract_usage('{"usage":{"prompt_tokens":4,"completion_tokens":6}}'), (4, 6))
        self.assertEqual(extract_usage("no usage here"), (0, 0))
        nested = ('{"usage":{"prompt_tokens":21,"prompt_tokens_details":{"cached_tokens":0},'
                  '"completion_tokens":7,"total_tokens":28}}')
        self.assertEqual(extract_usage(nested), (21, 7))


class GatewayTests(unittest.TestCase):
    def start(self, providers, token=None):
        tmp = tempfile.mkdtemp()
        cfg = {"host": "127.0.0.1", "port": 0, "access_token": token, "providers": providers}
        gw = build_server(cfg, os.path.join(tmp, "usage.json"))
        threading.Thread(target=gw.serve_forever, daemon=True).start()
        self.addCleanup(gw.server_close)
        self.addCleanup(gw.shutdown)
        return gw, f"http://127.0.0.1:{gw.server_address[1]}"

    def upstream(self, *args, **kw):
        srv, url, hits = fake_upstream(*args, **kw)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return url, hits

    def post(self, base, body, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(base + "/v1/chat/completions", json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    MSG = {"messages": [{"role": "user", "content": "hi"}]}

    def test_fails_over_on_429_and_tracks_usage(self):
        bad, bad_hits = self.upstream(429)
        good, good_hits = self.upstream(200)
        gw, base = self.start([
            {"name": "first", "base_url": bad, "model": "x", "api_key": "k1"},
            {"name": "second", "base_url": good, "model": "y", "api_key": "k2"},
        ])
        status, headers, text = self.post(base, self.MSG)
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Failwire-Provider"], "second")
        self.assertIn("hello", text)
        self.assertEqual(good_hits[0]["body"]["model"], "y")
        self.assertEqual(good_hits[0]["auth"], "Bearer k2")
        # first is now cooling, so the next call skips it entirely
        self.post(base, self.MSG)
        self.assertEqual(len(bad_hits), 1)
        u = gw.usage.summary()["providers"]
        self.assertEqual(u["second"]["prompt_tokens"], 20)
        self.assertEqual(u["first"]["failures"], 1)

    def test_bad_request_passes_through(self):
        url, _ = self.upstream(400, body={"error": {"message": "bad"}})
        other, other_hits = self.upstream(200)
        _, base = self.start([{"name": "a", "base_url": url, "model": "x"},
                              {"name": "b", "base_url": other, "model": "y"}])
        status, _, text = self.post(base, self.MSG)
        self.assertEqual(status, 400)
        self.assertIn("bad", text)
        self.assertEqual(other_hits, [])

    def test_all_fail_gives_503(self):
        url, _ = self.upstream(500)
        _, base = self.start([{"name": "a", "base_url": url, "model": "x"},
                              {"name": "dead", "base_url": "http://127.0.0.1:1/v1", "model": "z"}])
        status, _, text = self.post(base, self.MSG)
        self.assertEqual(status, 503)
        self.assertIn("a (HTTP 500)", text)
        self.assertIn("dead (unreachable)", text)

    def test_streaming(self):
        url, hits = self.upstream(200, stream=True)
        gw, base = self.start([{"name": "s", "base_url": url, "model": "x"}])
        status, _, text = self.post(base, dict(self.MSG, stream=True))
        self.assertEqual(status, 200)
        self.assertIn("[DONE]", text)
        self.assertTrue(hits[0]["body"]["stream_options"]["include_usage"])
        self.assertEqual(gw.usage.summary()["providers"]["s"]["completion_tokens"], 2)

    def test_access_token(self):
        url, _ = self.upstream(200)
        _, base = self.start([{"name": "a", "base_url": url, "model": "x"}], token="secret")
        self.assertEqual(self.post(base, self.MSG)[0], 401)
        self.assertEqual(self.post(base, self.MSG, token="secret")[0], 200)

    def test_dashboard_and_status(self):
        _, base = self.start([{"name": "a", "base_url": "http://x/v1", "model": "x"}])
        with urllib.request.urlopen(base + "/") as r:
            self.assertIn(b"failwire", r.read())
        with urllib.request.urlopen(base + "/api/status") as r:
            self.assertEqual(json.load(r)["providers"][0]["name"], "a")


if __name__ == "__main__":
    unittest.main()
