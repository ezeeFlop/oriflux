# Sauvegardes Zeus et validation de restauration

Zeus pilote les sauvegardes de production. Ne pas ajouter une deuxième programmation S3 dans Oriflux. Les sidecars existants produisent les sauvegardes locales/MinIO ; ils ne constituent pas, à eux seuls, une preuve de copie hors serveur.

Avant une mise à jour, vérifier dans Zeus la dernière sauvegarde réussie, son emplacement externe, sa taille et le dernier exercice de restauration. Ne jamais remplacer les volumes actifs pour tester un backup. Le test PostgreSQL isolé de Zeus reste le contrôle de référence des dumps de production. L’exercice local ci-dessous valide la compatibilité du schéma applicatif et la capacité d’export/import, pas l’état d’une copie externe Zeus.

## Exercice local

Avec `deploy/docker-compose.yml` démarré :

```sh
python3 deploy/verify-restore.py --project oriflux-dev
```

Le script refuse tout autre fichier Compose que celui de développement du dépôt. Il exporte PostgreSQL et toutes les tables applicatives ClickHouse, restaure dans deux conteneurs temporaires isolés, compare les nombres de lignes et la révision Alembic, puis supprime uniquement ces conteneurs et ses fichiers temporaires. Aucun appel réseau externe, aucune modification des données sources. Les secrets utilisés sont exclusivement ceux de la stack de développement.

## Restauration de production

1. Sélectionner les sauvegardes PostgreSQL et ClickHouse correspondantes depuis Zeus et garder leur horodatage/checksum. Préserver la clé Fernet et les secrets JWT/OAuth séparément dans le gestionnaire de secrets.
2. Restaurer dans des volumes isolés avec les mêmes versions PostgreSQL/ClickHouse. Désactiver les envois email/webhook, l’ingestion externe et les tâches planifiées de cette instance.
3. Vérifier la révision Alembic, les organisations/projets/clefs (empreintes), les tables `events`, `api_minutely`, `daily_rollups`, `subscription_history`, `subscription_state_v2`, et des requêtes agrégées par organisation. Vérifier les règles et leur registre de livraison pour ne pas rejouer les anciens envois.
4. Comparer les comptages et montants par devise avec la sauvegarde, puis tester l’isolation entre deux organisations, les autorisations et la connexion au dashboard. Mesurer et consigner RPO/RTO.
5. Basculer uniquement avec une fenêtre de maintenance et le script de déploiement. Préserver l’ancienne instance pour retour arrière ; ne pas lancer un downgrade de schéma destructif sur la base active.

## Tampons d’ingestion

Redis AOF `everysec` conserve un risque accepté d’environ une seconde sur panne brutale. Les messages acceptés ne sont plus supprimés par un trim automatique. Une saturation renvoie 503/Retry-After ; les enregistrements invalides vont en quarantaine.

```sh
docker compose exec workers python -m oriflux.workers.dead_letters oriflux:events
docker compose exec workers python -m oriflux.workers.dead_letters oriflux:api_metrics
# Après correction de la cause, un seul message explicitement choisi :
docker compose exec workers python -m oriflux.workers.dead_letters oriflux:events --replay-id ID
```

L’inspection affiche des compteurs et IDs, jamais les payloads. Surveiller ces compteurs et la mémoire Redis dans Zeus. Les SDK restent best effort : ils bornent leur mémoire et ne bloquent pas le produit instrumenté ; un échec réseau côté SDK n’est pas une garantie de livraison. Au plafond de cardinalité, les métriques sont conservées dans des buckets d’overflow par classe HTTP, sans IP ni consommateur ; la précision par endpoint/géographie est perdue.
