# Web front end

`oriflux.js` is served by the ingest service at `<ingest>/v1/oriflux.js`. It sets no cookie and no browser storage, records page views (including `history.pushState` and back/forward navigation) and Web Vitals, and never breaks the page if Oriflux is down. It derives the endpoint from its own URL, so `data-key` is the only required attribute.

Pick **one** pattern. Load the script once per page.

## Static or server-rendered HTML

In the shared `<head>`, rendered only when the key is set:

```html
<script defer src="<ingest>/v1/oriflux.js" data-key="WEB_KEY"></script>
```

Inject the key with the template engine or the site's configuration. For a purely static site without any build step, the web key may be written in the page, with the user's agreement: visitors can read it anyway.

## Vite

In the entry file (`src/main.tsx`, `src/main.ts`), before the application mounts:

```ts
const orifluxKey = import.meta.env.VITE_ORIFLUX_WEB_KEY
if (orifluxKey) {
  const endpoint = import.meta.env.VITE_ORIFLUX_ENDPOINT || '<ingest>'
  const script = document.createElement('script')
  script.defer = true
  script.src = `${endpoint}/v1/oriflux.js`
  script.setAttribute('data-key', orifluxKey)
  document.head.appendChild(script)
}
```

## Next.js

In the root layout (`app/layout.tsx`). With the Pages Router, put the same element in `pages/_app.tsx`:

```tsx
import Script from 'next/script'

const orifluxKey = process.env.NEXT_PUBLIC_ORIFLUX_WEB_KEY
const orifluxEndpoint = process.env.NEXT_PUBLIC_ORIFLUX_ENDPOINT || '<ingest>'

// inside <body>, after {children}
{orifluxKey && (
  <Script src={`${orifluxEndpoint}/v1/oriflux.js`} strategy="afterInteractive" data-key={orifluxKey} />
)}
```

## Other bundlers

Same loader as Vite, with the framework's own mechanism for public variables (`PUBLIC_*` in Astro and SvelteKit, for example). Check that mechanism in the project or its documentation; do not guess the prefix.

## Configuration generated at container start

If the backend or the entrypoint writes a `config.js` loaded by the page, append the loader there when `ORIFLUX_WEB_KEY` is set. Serialize the values with a JSON encoder, never by string concatenation. This pattern reads the key at runtime: no rebuild is needed to change it.

## Build-time variables

`VITE_*` and `NEXT_PUBLIC_*` are inlined when the front end is **built**. If it is built in a Dockerfile, declare them before the build step and pass them as build arguments:

```dockerfile
ARG VITE_ORIFLUX_WEB_KEY=""
ARG VITE_ORIFLUX_ENDPOINT=""
ENV VITE_ORIFLUX_WEB_KEY=$VITE_ORIFLUX_WEB_KEY VITE_ORIFLUX_ENDPOINT=$VITE_ORIFLUX_ENDPOINT
```

Follow the way existing public variables are passed, including in the CI workflow. Only the web key goes there, never `ORIFLUX_API_KEY`.

## First-party proxy

Do not relay `/v1/oriflux.js` and `/api/v1/events` through the product's own domain by default. Oriflux accepts `X-Forwarded-For` only from proxies its operator trusts; through any other relay, all visitors share the relay's address, which breaks geography and unique visitors. Use it only if the operator of the Oriflux instance has added the relay to `ORIFLUX_TRUSTED_PROXY_CIDRS`.

## Product events (only if the user wants them)

```ts
window.oriflux?.track('signup_completed', { plan: 'pro' })
window.oriflux?.identify('u_8f3a…')
```

- Event names match `^[a-z][a-z0-9_]{0,63}$`. `pageview`, `mrr_snapshot`, `revenue_*` and `vital_*` are reserved.
- Properties: 32 keys and 4 KB at most. No personal data in names, properties or URL paths.
- `identify` takes a pseudonymous id, 128 characters at most, never an email or a phone number. Call it after sign-in, on each page load: nothing is stored in the browser. Multi-day funnels and retention only work for identified users.
- The script loads asynchronously, so keep the `?.`. In TypeScript, declare `oriflux` on `Window`.

Suggest a handful of events tied to the product's key steps, and let the user choose.

## Consent

The script sets no cookie, but that alone does not settle whether consent is required. That assessment belongs to the site's operator; do not remove or change a consent banner as part of this work.
