# oriflux-sdk

API analytics middleware for [Oriflux](https://sponge-theory.ai) — zero
dependencies, MIT-licensed, < 1 ms per request.

```bash
pip install oriflux-sdk
```

```python
from oriflux_sdk import OrifluxMiddleware

app.add_middleware(OrifluxMiddleware, api_key="ofx_ing_…")  # FastAPI / Starlette / any ASGI
```

That's the whole integration. The middleware aggregates client-side in 60 s
windows (Apitally pattern): request counts, error counts, latency histograms
and payload sizes keyed by templated endpoint, method, status code, consumer
and caller IP — the IP is what lets Oriflux resolve caller geography at
ingestion (then discard it; it is never stored). Cardinality is capped at
~2 000 keys per window with an explicit overflow bucket.

**Your API is never impacted**: recording is in-memory dict arithmetic,
flushing happens on a daemon thread with a 3 s timeout, failures are dropped
(never retried, never raised), and a circuit breaker pauses flushing entirely
while Oriflux is unreachable.

## Options

| Option | Default | Purpose |
|---|---|---|
| `api_key` | — (required) | the source's ingest key |
| `endpoint` | `https://in.oriflux.sponge-theory.dev` | self-hosted / first-party proxy target |
| `consumer` | `None` | `callable(scope) -> str` to attribute traffic to an API consumer |
| `flush_interval_s` | `60` | aggregation window |
| `max_keys` | `2000` | cardinality cap per window |

## Cardinality and delivery limits

The normal aggregation window is capped (default 2,000 keys, maximum 3,995). New dimensions beyond the cap collapse into at most five HTTP status-class buckets under `/__overflow__`, method `OTHER`, without caller IP or consumer. Counts, byte totals and latency histograms are retained; endpoint and geography detail is intentionally lost. Unmatched routes use `/__unmatched__` rather than attacker-controlled URL paths. Delivery remains best effort with bounded memory and short timeouts: network failures may lose a window without blocking the instrumented application.
