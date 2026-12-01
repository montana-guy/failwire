"""Loads failwire.config.json. API keys come from environment variables, never the file."""
import json
import os


class ConfigError(Exception):
    pass


def load_config(path, env=None):
    env = os.environ if env is None else env
    if not os.path.exists(path):
        raise ConfigError(f"No config at {path}. Copy failwire.config.example.json to failwire.config.json.")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    providers = cfg.get("providers")
    if not isinstance(providers, list) or not providers:
        raise ConfigError('Config needs a non-empty "providers" list.')
    out = []
    for i, p in enumerate(providers):
        for field in ("name", "base_url", "model"):
            if not p.get(field):
                raise ConfigError(f'providers[{i}] is missing "{field}".')
        if not p["base_url"].startswith(("http://", "https://")):
            raise ConfigError(f"providers[{i}].base_url must start with http:// or https://")
        p = dict(p)
        p["base_url"] = p["base_url"].rstrip("/")
        key_env = p.get("key_env")
        p["api_key"] = env.get(key_env) if key_env else None
        # A provider whose key isn't set is skipped, not fatal.
        p["disabled"] = bool(p.get("disabled")) or bool(key_env and not p["api_key"])
        out.append(p)
    token_env = cfg.get("access_token_env")
    return {
        "host": cfg.get("host", "127.0.0.1"),
        "port": int(cfg.get("port", 4141)),
        "access_token": env.get(token_env) if token_env else None,
        "providers": out,
    }
