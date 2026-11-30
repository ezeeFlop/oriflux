# Oriflux — deployment

Two files matter here:

| File | Purpose |
|---|---|
| `docker-compose.yml` | **Dev** stack (`docker compose up --build -d`) — ClickHouse + PG16 + Redis + the three services on localhost:8100/8101/8102 |
| `docker-stack.yml` | **Production** Swarm stack (`oriflux`) for the Sponge Theory cluster, deployed via Portainer |

`deploy-portainer.sh` builds the single multi-arch image (amd64 + arm64), pushes it
to `registry.sponge-theory.dev/oriflux-api`, and triggers the Portainer stack
webhook (cliphaven/neokanban pattern).

## First deployment (one-time, manual)

1. **Data directories** — on the `/data` share (visible from the NODE==2 host):

   ```bash
   mkdir -p /data/oriflux/prod/{clickhouse,postgres,redis,minio,backups,geoip,ch-conf}
   cp deploy/ch-conf/trim-syslogs.xml /data/oriflux/prod/ch-conf/   # mounted read-only into ClickHouse
   ```

2. **Push the image**:

   ```bash
   ./deploy-portainer.sh --no-deploy
   ```

3. **Create the stack in Portainer** — name it exactly `oriflux` (Swarm prefixes
   service names with the stack name; `oriflux` yields the canonical
   `oriflux_{ingest,api,workers,clickhouse,…}` service names). Paste
   `docker-stack.yml` and set the required env vars:

   | Var | Value |
   |---|---|
   | `ORIFLUX_JWT_SECRET` | generate (`openssl rand -hex 32`) — dashboard JWT signing |
   | `CLICKHOUSE_PASSWORD` | generate |
   | `POSTGRES_PASSWORD` | generate |
   | `MINIO_SECRET_KEY` | generate |
   | `ORIFLUX_GOOGLE_CLIENT_ID` | Google OAuth client id (dashboard login; optional until web ships) |
   | `MAXMIND_LICENSE_KEY` | optional — only with `ORIFLUX_GEOIP_PROVIDER=maxmind`; the default provider (DB-IP Lite) is keyless and fills `/data/oriflux/prod/geoip` with zero configuration |
   | `OPS_WEBHOOK_URL` | Slack/ntfy webhook for backup-failure alerts (optional but wanted from day 1) |

   Then seed tenancy (idempotent; prints the API keys **once** — store them):

   ```bash
   docker exec $(docker ps -q -f name=oriflux_api) python -m oriflux.bootstrap
   ```

4. **Webhook** — `PORTAINER_WEBHOOK` lives in the gitignored `deploy/.env`
   (never in git: public repo); `deploy-portainer.sh` sources it. Deploys are
   just `./deploy-portainer.sh`.

   The webhook only **re-pulls the images** and restarts the services. It does
   **not** re-read `docker-stack.yml`: any change to resources, commands,
   healthchecks or env in the yml needs *Pull and redeploy* of the stack in
   the Portainer UI (or the equivalent `docker service update` on a manager).
   Learned the hard way on 2026-08-23 (Redis limit bump in #84 was merged and
   "deployed" but not applied).

   **The Swarm nodes have NO registry credentials — only Portainer does.**
   `docker service update --image .../oriflux-api:latest` from a manager
   therefore fails with `No such image` on every node and takes the service
   to 0/1 (caused a ~2 min ingest+api outage on 2026-08-27). Pulling a new
   image is Portainer's job, always: push, then fire the webhook, then check
   the digest actually moved before doing anything else.

   `docker service update --env-add ...` (no `--image`) is safe *only* while
   the task stays on a node that already holds the image — Portainer pulls
   onto the nodes it schedules, not the whole cluster. Apply it one service
   at a time and roll back on anything other than `1/1`.

5. **Ingress — NPM (Nginx Proxy Manager)** is the head of line for this stack.
   NPM sits on the external `webfacing` overlay network, so it reaches the
   services by their Swarm DNS names. Three Proxy Hosts:

   | Domain | Forward (Scheme=http) | Port | Options |
   |---|---|---|---|
   | `oriflux.sponge-theory.dev` | `oriflux_landing` | `80` | landing + `/docs` *[Décision 2026-07-12 : la racine = landing]* — Block Common Exploits, SSL Let's Encrypt + Force SSL |
   | `app.oriflux.sponge-theory.dev` | `oriflux_web` | `80` | dashboard — Websockets ON, Block Common Exploits, SSL Let's Encrypt + Force SSL |
   | `in.oriflux.sponge-theory.dev` | `oriflux_ingest` | `8000` | same (NPM's default headers pass `X-Forwarded-For`, which ingest requires for geo/rate-limiting) |
   | `api.oriflux.sponge-theory.dev` | `oriflux_api` | `8000` | same, **plus** Advanced → `proxy_buffering off;` (MCP streamable HTTP at `/mcp`) |

   ⚠ URL-structure migration (lot #67): `oriflux.sponge-theory.dev` used to
   forward to `oriflux_web`. When re-pasting the stack, (1) repoint the root
   proxy host to `oriflux_landing`, (2) create the `app.` proxy host for
   `oriflux_web`, (3) add `https://app.oriflux.sponge-theory.dev` to the
   Google OAuth client's authorized JavaScript origins — otherwise dashboard
   sign-in breaks.

   The dashboard only needs its own domain (its nginx proxies `/api` to the api
   service internally); `in.` is for oriflux.js + SDKs, `api.` for REST/MCP
   consumers. All hosts already resolve via the `*.sponge-theory.dev`
   wildcard. The Traefik labels in the stack yml are inert while NPM fronts it —
   kept for a possible Traefik switch. The PRD's `in.oriflux.sponge-theory.ai`
   has no DNS records yet; once the `.ai` zone exists, add the domains to the
   same proxy hosts. The final product domain stays an open (deferred)
   decision — everything is a variable (`LANDING_HOST`, `WEB_HOST`,
   `PUBLIC_*` build args), so the switch is config-only.

## Post-deploy verification

```bash
# health
curl -s https://in.oriflux.sponge-theory.dev/healthz
curl -s https://api.oriflux.sponge-theory.dev/healthz
curl -s https://oriflux.sponge-theory.dev/healthz        # landing (+ /docs/)
curl -s https://app.oriflux.sponge-theory.dev/healthz    # dashboard (after the app.* proxy host exists)

# walking-skeleton demo end-to-end (keys printed by the bootstrap step)
curl -s -X POST https://in.oriflux.sponge-theory.dev/api/v1/events \
  -H "Authorization: Bearer ofx_ing_…" -H 'Content-Type: application/json' \
  -d '{"type":"pageview","url":"https://sponge-theory.ai/prod-check"}'
sleep 3
curl -s -X POST https://api.oriflux.sponge-theory.dev/api/v1/query \
  -H "Authorization: Bearer ofx_read_…" -H 'Content-Type: application/json' \
  -d "{\"metric\":\"pageviews\",\"period\":{\"start\":\"$(date -u -v-1d +%FT%TZ)\",\"end\":\"$(date -u -v+1d +%FT%TZ)\"}}"
```

**ClickHouse restart / durability check** (acceptance): note the pageviews count,
`docker service update --force oriflux_clickhouse`, wait healthy, re-run the query —
the count must be identical (data lives in `/data/oriflux/prod/clickhouse`).

## Backups

- **ClickHouse** — `oriflux_clickhouse-backup` runs `clickhouse-backup create_remote`
  daily to the in-stack MinIO (`oriflux-backups` bucket, path `clickhouse/`,
  14 remote backups kept). Restore: `clickhouse-backup restore_remote <name>`.
- **PostgreSQL** — `oriflux_postgres-backup` runs a daily `pg_dump -Fc` to
  `/data/oriflux/prod/backups`, 14-day retention.
- **Failure alerting** (Rayonne audit lesson) — both sidecars POST
  `{"text": "[oriflux] … backup FAILED …"}` to `OPS_WEBHOOK_URL` on failure and
  log `[…] FAILED` as fallback.

**Deliberate-failure drill** (acceptance): set a wrong `CLICKHOUSE_PASSWORD` on the
`clickhouse-backup` service only (`docker service update --env-add
CLICKHOUSE_PASSWORD=wrong oriflux_clickhouse-backup`), `docker service update
--env-add BACKUP_INTERVAL_ONCE=1` isn't needed — just watch the next cycle or
`docker service scale oriflux_clickhouse-backup=0 && … =1` to force an immediate run;
the webhook must receive the FAILED message. Revert the env afterwards. Same drill
works on `postgres-backup` with a wrong `POSTGRES_PASSWORD`.

## Footprint (NFR §11)

Resource limits in the stack cap the non-ClickHouse footprint at
3 × 0.5 vCPU / 512 MB (services) + Redis 512 MB + PG 512 MB + MinIO 512 MB +
sidecars 384 MB — under the 2 vCPU / 4 GB target at rest (reservations are far
lower; limits are ceilings). ClickHouse is capped separately at 1.5 vCPU / 2 GB.

## Exports (issue #30)

- **On demand** — `POST /api/v1/export` with the same typed body as `/api/v1/query`
  (read key or dashboard JWT) returns CSV; `?limit=` caps rows (hard max 100 000).
- **Scheduled** — rows in `export_schedules` (org-scoped, saved registry query +
  trailing window) are dumped daily by the workers to the in-stack MinIO bucket
  `oriflux-exports` under `<org>/<name>/<date>.csv`. Requires
  `ORIFLUX_MINIO_URL/ACCESS_KEY/SECRET_KEY` (wired in the stack yml).
- **BI tools (Metabase/Superset)** — create a read-only ClickHouse user once:

  ```sql
  CREATE USER oriflux_ro IDENTIFIED BY '<password>' SETTINGS readonly = 1;
  GRANT SELECT ON oriflux.* TO oriflux_ro;
  ```

  and point the BI connector at `oriflux_clickhouse:8123` on the stack network
  (or add a published port scoped to your LAN if the tool runs outside the swarm).

## Mise à jour de durcissement 0.2.0

La définition de stack reste appliquée par l’opérateur dans Portainer. Le déploiement des images passe ensuite exclusivement par `./deploy/deploy-portainer.sh`.

- Remplacer la définition par `deploy/docker-stack.yml`, conserver les variables/secrets de la stack. API et ingest doivent utiliser `--no-proxy-headers`.
- Exception : remplacer `ORIFLUX_JWT_SECRET` si sa longueur est inférieure à 32 octets. Générer une nouvelle valeur avec `openssl rand -hex 32` et la saisir directement dans Portainer ; ne jamais la coller dans un ticket ou un prompt. Cette rotation invalide les sessions existantes. Le précontrôle bloque une clé trop courte.
- `ORIFLUX_TRUSTED_PROXY_HOSTS` cible les tâches nginx/NPM déjà vérifiées sur le cluster : `tasks.oriflux_web.oriflux_oriflux,tasks.oriflux_web.webfacing,tasks.proxy-ssl_app.webfacing`. La résolution suit les changements d’IP toutes les cinq secondes. `ORIFLUX_TRUSTED_PROXY_CIDRS` reste vide sauf proxy supplémentaire explicitement connu. Ne pas autoriser tout le réseau partagé ni `0.0.0.0/0`.
- `ingest`, `api` et `web` tournent en `endpoint_mode: dnsrr`. Derrière une VIP Swarm, IPVS remplace la source par l’endpoint de load-balancing du nœud (`lb-webfacing`), qui n’est pas un proxy de confiance : l’IP client était perdue (géo/ASN vides, visiteurs sous-comptés, du 15/10 au 30/11/2026). Ne jamais ajouter cette adresse aux proxys de confiance : elle couvre tous les conteneurs du réseau partagé.
- Le script vérifie cette configuration en lecture via `ORIFLUX_DEPLOY_SSH` (défaut `spt-node3`) avant de construire/pousser. Il échoue sur webhook refusé ou absence de convergence. API, ingest, workers, web et landing portent le même identifiant de build, vérifié après rollout. Les secrets du webhook et de l’annotation ne sont pas passés dans les arguments des processus.
- Pour reprendre uniquement les contrôles : `BUILD_ID=<identifiant attendu> ./deploy/deploy-portainer.sh --verify-only`. Aucun push ni webhook dans ce mode. Les workers sont contrôlés sur leur nœud courant ; le script utilise l’accès `sudo -n docker` existant si l’accès direct au socket est refusé.
- À la migration depuis les buffers XACK-only, le batcher retire automatiquement l’ancien historique acquitté. La frontière est calculée atomiquement : strictement avant le plus ancien message pending, ou avant le dernier livré si aucun n’est pending. Il refuse ce nettoyage si un autre groupe de consommation existe ; aucun message pending/non livré n’est supprimé pour faire de la place.
- Les migrations `e016audit` et `e017delivery` sont additives. Conserver les sauvegardes Zeus ; ne pas lancer de downgrade destructif en production. Les anciens événements d’alerte sont marqués livrés pour éviter un renvoi historique. Les canaux réussis ne sont pas réessayés quand un autre échoue ; une panne après acquittement distant et avant commit local peut encore produire un doublon (livraison au moins une fois).
- Les diagnostics IA tournent sur la file de fond et s’affichent après l’alerte ; l’envoi urgent reste indépendant. Deux processus Celery séparent les alertes des tâches longues, avec limites de durée et heartbeat.
- Les anciennes automatisations d’annotation doivent recevoir une clé `ofx_ann_…` ; l’ingestion n’autorise plus cette écriture. Renouveler les clés agents avec projet, opérations minimales et expiration. Les anciens tokens du navigateur sont supprimés ; une reconnexion peut être nécessaire.
- Le worker de fond initialise/réconcilie les archives au démarrage après migration, puis quotidiennement. Le recalcul est aussi disponible via `python -m oriflux.workers.rollups`. Seules les quatre métriques additives documentées sont archivées. Le passé déjà expiré n’est pas reconstructible sans sauvegarde.
- Rejouer l’historique de facturation fournisseur pour initialiser les revenus/MRR ; les anciennes lignes ne sont pas converties automatiquement. Un abonnement supprimé prévaut sur un autre événement à la même seconde. Des changements non terminaux contradictoires à la même seconde échouent explicitement plutôt que de produire un montant arbitraire : réconcilier l’historique auprès du fournisseur. Le dernier état par valeur/distinction terminale est conservé, avec historique cinq ans.
- Les sauvegardes externes restent sous Zeus. Voir [restauration et quarantaine](restore-drill.md). Aucune destination S3 parallèle n’est ajoutée.
- Nginx des images web/landing passe à 1.30.6, version stable corrigée le 14 octobre 2026 ([avis officiels](https://nginx.org/en/security_advisories.html)).
