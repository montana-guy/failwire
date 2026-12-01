"""Run with: python -m failwire [path/to/failwire.config.json]"""
import os
import sys

from .config import ConfigError, load_config
from .server import build_server


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "failwire.config.json"
    try:
        cfg = load_config(path)
    except ConfigError as e:
        sys.exit(f"failwire: {e}")
    if cfg["host"] not in ("127.0.0.1", "localhost", "::1") and not cfg["access_token"]:
        sys.exit("failwire: refusing to listen beyond localhost without access_token_env set.")
    data = os.path.join(os.path.dirname(os.path.abspath(path)), "data", "usage.json")
    httpd = build_server(cfg, data)
    print(f"failwire listening on http://{cfg['host']}:{cfg['port']}  (dashboard at /)")
    for p in httpd.pool.status():
        state = "off (no key set)" if p["disabled"] else "ready"
        print(f"  [{p['tier']:>5}] {p['name']:<14} {p['model']:<28} {state}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
