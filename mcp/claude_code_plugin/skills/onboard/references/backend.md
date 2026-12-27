# API backend

Both SDKs aggregate in memory for 60 seconds and send one batch in the background, with a short timeout and a circuit breaker. If Oriflux is down, the batch is lost and the product is not affected.

## FastAPI and Starlette

Dependency, in the file the deployed image really installs (`pyproject.toml` and its lock file, or `requirements.txt`): `oriflux-sdk>=0.2.0` (PyPI, Python 3.10 or later, no dependencies).

Add the middleware **after** the other `add_middleware` calls, so that it also counts the responses they produce:

```python
import os

oriflux_key = os.getenv("ORIFLUX_API_KEY", "")
if oriflux_key:
    from oriflux_sdk import OrifluxMiddleware

    app.add_middleware(
        OrifluxMiddleware,
        api_key=oriflux_key,
        endpoint=os.getenv("ORIFLUX_ENDPOINT") or "<ingest>",
    )
```

- If the project has a settings class, declare both values there instead of calling `os.getenv`.
- If the application is built in a function (`create_app()`), put the block inside it, outside any branch that depends on the edition or the environment.
- Pass `endpoint` explicitly: the SDK does not read `ORIFLUX_ENDPOINT` by itself.
- FastAPI gives the route template (`/items/{item_id}`). Plain Starlette routes without parameters, and other ASGI frameworks, are grouped under `/__unmatched__`: volumes, errors and latency stay right, the endpoint detail is lost. Tell the user before instrumenting such an application.

## Express

`oriflux-node` 0.2.0 is distributed as a release archive, not on the npm registry:

```sh
npm install https://github.com/ezeeFlop/claude-plugins/releases/download/oriflux-v0.2.0/oriflux-node-0.2.0.tgz
```

Use the project's package manager and commit its lock file. Register the middleware **before** the routes:

```ts
import { orifluxMiddleware } from 'oriflux-node'

if (process.env.ORIFLUX_API_KEY) {
  app.use(
    orifluxMiddleware({
      apiKey: process.env.ORIFLUX_API_KEY,
      endpoint: process.env.ORIFLUX_ENDPOINT || '<ingest>',
    }),
  )
}
```

- The package is an ES module. In a CommonJS project, `require()` needs Node 20.19, 22.12 or later; otherwise load it with `await import('oriflux-node')`.
- NestJS on its default Express adapter uses the same `app.use(...)`, in `main.ts`, but this has not been tested: say so, and check that route templates appear in step 6. Fastify is not supported.

## Caller address

The caller's address gives the API geography; Oriflux resolves it to a country and network, then discards it.

- **Python**: the SDK takes the **last** `X-Forwarded-For` entry, the one added by the nearest proxy. With a CDN in front of that proxy, it sees the CDN. Nothing to configure in the product; tell the user the geography will be approximate.
- **Express**: the SDK uses `req.ip`. Behind a proxy, `trust proxy` must be set to the real number of proxies or to their addresses. Do not set it to `true`, and do not change an existing value without asking: it also affects rate limiting and access control.

## Consumers (optional)

To split traffic by API client, pass `consumer`: a function that returns a pseudonymous identifier (tenant id, API key id). Never return the key itself, an email or a name.

```python
app.add_middleware(OrifluxMiddleware, api_key=oriflux_key, consumer=lambda scope: scope.get("state", {}).get("tenant_id", ""))
```

## Variables

In a compose or stack file, on the backend service, in the syntax of the file:

```yaml
ORIFLUX_API_KEY: ${ORIFLUX_API_KEY:-}
ORIFLUX_ENDPOINT: ${ORIFLUX_ENDPOINT:-}
```
