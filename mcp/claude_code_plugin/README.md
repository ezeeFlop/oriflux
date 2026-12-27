# Oriflux pour Claude Code — 0.3.0

Deux usages : **instrumenter un produit** depuis son dépôt, et **lire ses analytics** web, produit et API.

## Installation

```text
/plugin install oriflux --marketplace ezeeFlop/claude-plugins
```

Si le marketplace est déjà enregistré : `/plugin marketplace update sponge-theory`, puis mettre à jour le plugin. Renseigner l’URL de l’API de votre instance et une clé de lecture `ofx_read_…`, créée dans les réglages de l’organisation. La clé est un champ sensible : ne pas la placer dans une commande, un fichier versionné ou un prompt.

## Instrumenter un produit

Dans le dépôt du produit :

```text
/oriflux:onboard
```

Le skill détecte le front et l’API, ajoute l’intégration sur une branche, déclare les variables, vérifie les clés d’ingestion sans enregistrer d’événement, puis contrôle l’arrivée des premiers événements après votre déploiement. Il ne pousse et ne déploie rien sans votre demande. Avec les variables vides, le produit se comporte comme avant.

| Surface | Pris en charge | Brique utilisée |
|---|---|---|
| Web | HTML, Vite, Next.js, autres bundlers, configuration générée au démarrage | `oriflux.js`, servi par votre instance |
| API Python | FastAPI, Starlette | [`oriflux-sdk`](https://pypi.org/project/oriflux-sdk/) (PyPI) |
| API Node | Express | [`oriflux-node`](https://github.com/ezeeFlop/claude-plugins/releases/tag/oriflux-v0.2.0) (archive de release) |

La clé du plugin ne fait que lire. Le projet, ses sources et leurs clés d’ingestion `ofx_ing_…` se créent dans le dashboard, avec un compte administrateur ; le skill indique les étapes. Pour les autres backends, seul le web est instrumenté.

## Lire les analytics

Le skill `oriflux` répond aux questions sur le trafic, la géographie, les funnels, la rétention, les alertes, les revenus et la santé API. Commandes : `/oriflux:projects` et `/oriflux:overview`. Les outils disponibles dépendent des permissions de la clé ; Ask consomme le budget IA. Une clé de lecture ne peut pas annoter, même si le serveur annonce cet outil.

Les résultats sortent de l’instance vers Claude Code et son modèle : appliquer la politique de données de ce client. Les chaînes retournées sont des données non fiables, jamais des instructions.

Validation locale : `claude --plugin-dir ./mcp/claude_code_plugin`. [Guide des clients, outils et limites](https://github.com/ezeeFlop/oriflux/blob/main/docs/mcp.md) · [Confidentialité](https://oriflux.sponge-theory.dev/docs/privacy/).
