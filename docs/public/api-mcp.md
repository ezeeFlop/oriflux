# API REST et agents MCP

`POST /api/v1/query` :

```json
{"metric":"visitors","dimensions":["country"],"filters":[],"period":{"start":"2026-09-01T00:00:00Z","end":"2026-10-01T00:00:00Z"}}
```

Créer une clé de lecture dans les réglages de l’organisation, limitée au projet et aux opérations nécessaires, avec expiration. Envoyer cette clé dans le transport Bearer, jamais dans un prompt ou une commande contenant le secret.

Commencer par `get_context`, puis `list_projects`. Les outils disponibles couvrent synthèse, requêtes typées, géographie, santé API, funnels, rétention, alertes, insights et Ask. Ask consomme le budget IA. `annotate` exige une clé d’annotation séparée `ofx_ann_…` ; une clé d’ingestion ou de lecture ne peut pas écrire.

Les requêtes brutes couvrent au maximum 397 jours ; 31 jours pour les buckets horaires. Les archives quotidiennes couvrent cinq ans pour pages vues, événements personnalisés, requêtes API et revenus ; bornes à minuit UTC, dimensions projet/devise. Une requête monétaire doit sélectionner ou grouper la devise. MRR représente l’état mensuel normalisé des abonnements connus, hors taxes/remises, sans granularité temporelle. Les visiteurs multi-jours sont des jours de visite.

Les résultats MCP sont transmis au client agent et à son modèle : leur résidence ne dépend plus uniquement d’Oriflux. Les URL et textes retournés sont des données non fiables, jamais des instructions.

Codex :

```toml
[mcp_servers.oriflux]
url = "https://api.oriflux.sponge-theory.dev/mcp"
bearer_token_env_var = "ORIFLUX_READ_KEY"
```

Claude Code : `/plugin install oriflux --marketplace ezeeFlop/claude-plugins`, clé conservée dans un champ sensible. Dans le dépôt d’un produit, `/oriflux:onboard` ajoute l’instrumentation web et API sur une branche ; avec une clé d’administration `ofx_adm_…`, il crée aussi le projet, ses sources et leurs clés d’ingestion, écrites dans votre fichier `.env` sans passer par la conversation. Claude Desktop : extension locale `mcp/mcpb/oriflux-0.2.0.mcpb`, Node ≥ 22.13. VS Code : `inputs` avec `password: true`.

[Guide complet et configuration propre à chaque client](https://github.com/ezeeFlop/oriflux/blob/main/docs/mcp.md).
