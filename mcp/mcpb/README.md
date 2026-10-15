# Oriflux Desktop 0.2.0

[Télécharger le bundle 0.2.0 et son checksum](https://github.com/ezeeFlop/claude-plugins/releases/tag/oriflux-v0.2.0).

Extension locale MCPB : stdio vers le serveur Streamable HTTP `/mcp`, avec le SDK officiel `@modelcontextprotocol/sdk`. Accepte uniquement une clé de lecture, masque `annotate`, refuse les redirections et les URL non HTTPS hors boucle locale. Aucun secret dans les arguments d’un sous-processus.

URL et clé sont fournis par les champs `user_config` du client ; la clé est marquée `sensitive`. Les résultats sont partagés avec le client agent/modèle sélectionné. Voir [les droits, les limites et les autres clients](../../docs/mcp.md).

## Construire et vérifier

Node ≥ 22.13, npm, Python 3 :

```sh
npm ci --ignore-scripts
npm test
./build-mcpb.sh
shasum -a 256 -c oriflux-0.2.0.mcpb.sha256
```

Le lockfile est versionné. Le manifeste est validé avec le schéma officiel MCPB v0.3 vendorié (licence jointe). `pack.py` produit une archive déterministe avec dépendances de production et SBOM. Aucun téléchargement `npx` non épinglé pendant l’empaquetage. Installer l’archive dans les extensions locales de Claude Desktop et renseigner l’URL de base (sans `/mcp`) et la clé. Le protocole et le paquet sont validés ; l’installation graphique doit être vérifiée avec la version Desktop cible. Les mises à jour nécessitent de réinstaller l’archive.
