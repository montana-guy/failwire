"""Provider pool: picks the next healthy provider and tracks cooldowns."""
import time

COOLDOWN = {
    "rate_limit": 60,      # 429 without Retry-After
    "quota": 60 * 60,      # 401/402/403: bad key or out of credit
    "server": 30,          # 5xx or network error
}


class Pool:
    def __init__(self, providers, clock=time.time):
        self.clock = clock
        self.providers = []
        for p in providers:
            p = dict(p)
            p.setdefault("tier", "smart")
            p.setdefault("models", [p["model"]])
            p["cooldown_until"] = 0.0
            p["last_error"] = None
            self.providers.append(p)

    def candidates(self, requested):
        """Providers that can serve `requested`, in priority order, healthy only."""
        now = self.clock()

        def matches(p):
            if p.get("disabled"):
                return False
            if not requested or requested == "auto":
                return True
            if requested.startswith("pool:"):
                return p["tier"] == requested[5:]
            return requested in p["models"]

        found = [p for p in self.providers if matches(p)]
        healthy = [p for p in found if p["cooldown_until"] <= now]
        if not healthy and found:
            # Everything is cooling down: try the one that recovers soonest.
            return [min(found, key=lambda p: p["cooldown_until"])]
        return healthy

    @staticmethod
    def upstream_model(provider, requested):
        return requested if requested in provider["models"] else provider["model"]

    def record_failure(self, provider, status, retry_after=None, message=""):
        """Put the provider on cooldown. Returns True if the caller should fail over."""
        if status == 429:
            secs = retry_after or COOLDOWN["rate_limit"]
        elif status in (401, 402, 403):
            secs = COOLDOWN["quota"]
        elif not status or status >= 500:
            secs = COOLDOWN["server"]
        else:
            return False  # other 4xx: the request itself is bad
        provider["cooldown_until"] = self.clock() + secs
        provider["last_error"] = f"{status or 'network'}: {str(message)[:200]}"
        return True

    @staticmethod
    def record_success(provider):
        provider["cooldown_until"] = 0.0
        provider["last_error"] = None

    def status(self):
        now = self.clock()
        return [
            {
                "name": p["name"],
                "tier": p["tier"],
                "model": p["model"],
                "disabled": bool(p.get("disabled")),
                "healthy": p["cooldown_until"] <= now,
                "cooldown_sec": max(0, int(p["cooldown_until"] - now + 0.999)),
                "last_error": p["last_error"],
            }
            for p in self.providers
        ]
