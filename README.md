<p align="center"><img src="docs/banner.webp" alt="failwire: when one model fails, the wire holds" width="100%"></p>
<p align="center"><img src="docs/demo-split.gif" alt="failwire demo — two providers down, zero failed requests" width="100%"></p>

# failwire

[![Release](https://img.shields.io/github/v/release/montana-guy/failwire)](https://github.com/montana-guy/failwire/releases/tag/v0.1.0)

One local AI endpoint, many providers. If one is rate-limited, out of credit, or down,
failwire moves your request to the next one automatically. A live dashboard shows what
answered, what failed, tokens used, and estimated cost.

- **Zero installs**: pure Python standard library (3.10+).
- **OpenAI-compatible**: point any tool that takes an OpenAI base URL at `http://127.0.0.1:4141/v1`.
- **Free tier included**: a local Ollama model works with no API key.
- **Your keys stay in environment variables**, never in the config file.
- **No subscription scraping**: failwire uses API keys and local models only. It never reads your
  Claude, ChatGPT, or other app logins.

## Quick start

```powershell
copy failwire.config.example.json failwire.config.json
$env:DEEPSEEK_API_KEY = "sk-..."   # optional; providers without a key are skipped
python -m failwire
```

Open http://127.0.0.1:4141 for the dashboard.

## Picking a model

Send any of these as `"model"`:

| Value | Meaning |
|---|---|
| `auto` | First healthy provider in config order |
| `pool:cheap` / `pool:smart` | First healthy provider with that `tier` |
| `deepseek-chat` (any listed model) | Only providers that list that model |

## Failover rules

| Upstream reply | What failwire does |
|---|---|
| 429 rate limit | Cool down for `Retry-After` (or 60 s), try next |
| 401 / 402 / 403 | Bad key or no credit: cool down 1 h, try next |
| 5xx or unreachable | Cool down 30 s, try next |
| Other 4xx (bad request) | Return the error to you; no failover |

Once a provider starts answering (including streams), failwire sticks with it.

## Config fields

`name`, `base_url`, `model` are required. Optional: `models` (extra names it serves),
`tier`, `key_env` (env var holding the key), `price_per_mtok` (`{"input": .., "output": ..}`
USD per million tokens, for the cost column), `disabled`.

Set `"access_token_env"` at the top level to require a bearer token from clients. failwire
refuses to listen beyond localhost without one.

## Tests

```powershell
python -m unittest discover -s tests -t .
```
