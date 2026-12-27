---
name: onboard
description: Instrument a product with Oriflux analytics from its own repository — detect the web front end and the API backend, add the opt-in oriflux.js loader and the oriflux-sdk or oriflux-node middleware, wire the environment variables, check the ingest keys, then verify the first events. Use when the user wants to add, install, integrate or onboard Oriflux in a product, site or API. Not for reading analytics (use the oriflux skill).
argument-hint: "[product name or repository path]"
---

# Onboard a product into Oriflux

Goal: the product in the current repository (or in `$ARGUMENTS`) sends its web and API analytics to Oriflux, on a branch the user can review.

## Rules

- **Opt-in.** Every edit is gated on an environment variable. With the `ORIFLUX_*` variables empty, the product behaves exactly as before.
- **No secret in the conversation or in git.** Never ask the user to paste a key, never print one, never commit the API key. Write variable names only. The web key ends up in the page source, so it is public by design; the API key is not and must never reach browser code.
- **Work on a branch.** Never push, merge, deploy or edit production settings unless the user asks for it.
- **Stop and ask** when the entry point is ambiguous or the stack is not covered by the references. Do not improvise an Oriflux client.
- **Only the public API entry.** With several services, instrument the client-facing one, not internal workers.

## 1. Detect

Read the repository before asking anything. Establish:

1. **Web front end**: static or server-rendered HTML, Vite, Next.js, another bundler, or config generated at container start. See [references/web.md](references/web.md).
2. **API backend**: FastAPI, Starlette or Express. See [references/backend.md](references/backend.md). Anything else: instrument the web side only and tell the user the API side is not covered.
3. **Where variables are declared**: compose or stack file, `.env.example`, Dockerfile, hosting settings, a settings class.
4. **A Content-Security-Policy**, in code, in a meta tag or in the proxy configuration.
5. **An existing Oriflux integration** (`grep -rIl -i oriflux`, excluding dependencies). If there is one, repair or complete it instead of adding a second.

Tell the user in a few lines what you found and what you will change.

## 2. Prepare the Oriflux side

The Oriflux instance configured in this plugin is `${user_config.base_url}`.

**Ingest endpoint.** `GET ${user_config.base_url}/api/v1/config` returns `ingest_path`, without authentication. An absolute URL is the endpoint. A relative path must be resolved against the public dashboard URL: confirm that URL with the user. The hosted instance uses `https://in.oriflux.sponge-theory.dev`. Call the result `<ingest>` below.

**Project and keys.** Call `list_projects` to see whether the project exists. This plugin's key only reads: it cannot create a project or a key. Ask the user to do it in the dashboard, signed in as an administrator:

1. Organization settings → Projects: create the project.
2. Add one source per surface: type **web** for the site, type **api** for the backend.
3. On each source, issue an ingest key (`ofx_ing_…`). It is shown once: store it directly in the product's secret store or git-ignored env file.

On a self-hosted instance, the operator can instead run `python -m oriflux.add_product <slug> "<Name>"` in the `api` container. It adds the project to the instance's bootstrap organization and prints both keys once. The `ORIFLUX_ENDPOINT` it prints is the hosted one: replace it with `<ingest>`.

You do not need the keys to write the code. Continue while the user creates them.

## 3. Instrument

Create a branch such as `oriflux-instrumentation`, then follow the reference that matches each surface. Use these names everywhere:

| Variable | Read by | Value |
|---|---|---|
| `ORIFLUX_API_KEY` | backend, at runtime | key of the **api** source, secret |
| `ORIFLUX_WEB_KEY` | front end, with the framework's public prefix when it needs one | key of the **web** source, public |
| `ORIFLUX_ENDPOINT` | both | `<ingest>` |

Declare them, empty, where the project already declares its variables (`.env.example`, compose or stack file, Dockerfile build arguments), using the syntax already in that file. If a Content-Security-Policy exists, add the `<ingest>` origin to `script-src` and `connect-src`; otherwise the browser blocks the script silently.

## 4. Check before handing over

1. Run the product's own build, lint and tests.
2. Check the off state: with the variables empty, nothing loads and no import of the SDK is attempted.
3. When the keys are in a git-ignored env file, check them without recording any event. The script prints statuses, never keys:

   ```sh
   bash "${CLAUDE_SKILL_DIR}/scripts/check-keys.sh" path/to/.env
   ```

   Without an argument it reads the three variables from the environment. If the keys only live in a remote secret store, give the user the command to run there, or skip this step and say so.
4. Commit on the branch. Check that no `ofx_` value is in the diff.

## 5. Hand over

Report: the surfaces instrumented, the files changed, the branch, what was checked and what was not. Then list what the user has to do:

- set the variables in production;
- rebuild every image that contains the front end if its variable is read at **build time** (Vite, Next.js), because a runtime variable does not reach the built JavaScript;
- rebuild the backend image, since it has a new dependency;
- deploy, then open the site once and call the API.

## 6. Verify the first events

After the deployment, and only then:

1. `list_projects` for the project id.
2. `query_metrics` over the last 60 minutes, filtered on `project_id`: `pageviews` for the web, `api_requests` for the backend. The SDKs send one batch per minute, so wait two minutes after the first API call.
3. If the read key does not cover the project or the operation, ask the user to look at the project's Live view instead.

Report the numbers returned. Do not declare success without at least one event per instrumented surface. If nothing arrives:

| Symptom | Likely cause |
|---|---|
| The script is not in the page | empty variable at build time, or image not rebuilt |
| Script blocked in the console | Content-Security-Policy, or an ad blocker |
| Response `{"tracked": false}` | the browser sends DNT or GPC: expected, try another browser |
| 401 | key mistyped or revoked |
| 403 on `/api/v1/api-metrics` | web key used on the backend |
| 429 | rate limit or monthly quota reached |
| Every API call under `/__unmatched__` | the framework does not expose its route template, see the backend reference |
| All API callers in one country | the proxy chain hides the caller address, see the backend reference |
