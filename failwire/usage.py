"""Usage and cost tracking, persisted to a JSON file."""
import json
import os
import re
import threading
from datetime import datetime, timezone

_PROMPT_RE = re.compile(r'"prompt_tokens"\s*:\s*(\d+)')
_COMPLETION_RE = re.compile(r'"completion_tokens"\s*:\s*(\d+)')


def extract_usage(text):
    """Pull token counts out of a JSON body or the tail of an SSE stream.

    Uses the last count after the last "usage" key, so nested objects such as
    prompt_tokens_details don't break it.
    """
    text = text or ""
    at = text.rfind('"usage"')
    if at < 0:
        return 0, 0
    tail = text[at:]
    p = _PROMPT_RE.findall(tail)
    c = _COMPLETION_RE.findall(tail)
    return (int(p[0]) if p else 0), (int(c[0]) if c else 0)


class Usage:
    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.data = {"providers": {}, "recent": []}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except (OSError, ValueError):
                pass

    def record(self, provider, model, ok, ms, prompt_tokens=0, completion_tokens=0):
        with self.lock:
            s = self.data["providers"].setdefault(provider["name"], {
                "requests": 0, "failures": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "cost_usd": 0.0,
            })
            s["requests"] += 1
            if not ok:
                s["failures"] += 1
            s["prompt_tokens"] += prompt_tokens
            s["completion_tokens"] += completion_tokens
            price = provider.get("price_per_mtok") or {}
            s["cost_usd"] += (prompt_tokens * price.get("input", 0)
                              + completion_tokens * price.get("output", 0)) / 1e6
            self.data["recent"].insert(0, {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "provider": provider["name"], "model": model, "ok": ok, "ms": ms,
                "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
            })
            del self.data["recent"][50:]
            self._save()

    def _save(self):
        if not self.path:
            return
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    def summary(self):
        with self.lock:
            return json.loads(json.dumps(self.data))
