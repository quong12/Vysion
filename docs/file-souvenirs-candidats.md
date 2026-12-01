# File persistante de souvenirs candidats

Cette étape complète la file V0.6 existante. L'installation et le traitement
exigent un chemin de base explicite. Rien n'est lancé au démarrage du serveur,
aucun historique n'est importé et aucun accès implicite à Ollama n'est ajouté.

Le raccordement expérimental au service conversationnel est décrit dans
[le guide V0.7](conversation-extraction-v07.md). Il ajoute un chemin de base et
un responder explicites ainsi qu'un opt-in d'installation, avec une démonstration
complète sur SQLite temporaire. Les contrats et versions de la file ci-dessous
restent inchangés ; le traitement demeure un appel séparé.

## Répartition des responsabilités

- `app/memory/jobs.py` conserve le déclencheur d'insertion des messages utilisateur
  et ajoute une migration additive, la réservation atomique et les reprises.
- `app/memory/sources.py` partage la lecture et le contrôle des sources avec
  `preview.py`, dont l'API de prévisualisation reste compatible et sans écriture.
- `app/evaluation/extraction.py` conserve le filtre de citations exactes ; le
  calcul des positions Unicode est partagé avec le contrôle avant stockage.
- `app/memory/candidates.py` installe la table séparée, contrôle les preuves et
  termine la tâche dans la même transaction que l'insertion des candidats.
- `app/memory/worker.py` orchestre une tentative ou un lot fini avec un responder
  fourni explicitement. L'appel d'extraction se déroule hors du verrou SQLite.

## Cycle d'une tâche

Après `initialize_worker(db_path)`, chaque nouveau message utilisateur crée
une tâche dans la transaction du message, via le déclencheur existant. Les
messages assistant et les messages archivés avant l'installation sont ignorés.
La clé existante `(message_id, pipeline_version)` est préservée.

`claim_next_job` prend un verrou `BEGIN IMMEDIATE`, récupère les baux expirés,
choisit une tâche compatible et incrémente ses tentatives avant de valider la
réservation. Deux connexions ne peuvent pas réserver la même tentative.
Le bail dure 300 secondes par défaut et peut être ajusté avec `lease_seconds`.
Il n'y a pas de renouvellement automatique : une extraction trop lente perd
son droit d'écriture et pourra être reprise après expiration.

Chaque réservation possède un jeton unique. La finalisation et la remise en
attente exigent le jeton courant et un bail encore valide. Une ancienne
tentative ne peut donc pas terminer ni faire échouer la tâche reprise.

Les trois tentatives maximales sont persistées dans `max_attempts` ; les crashes
comptent aussi. Une erreur rend la tâche `pending`, puis `failed` à épuisement.
Une tâche abandonnée à la dernière tentative devient `failed` lors de la
prochaine récupération. Les anciennes tâches `running` sans bail sont reprises
par le même mécanisme. Les tâches déjà `done` ou `failed` ne sont pas réinitialisées.

Les reprises d'erreur sont immédiates, sans temporisation croissante. Un lot
est borné par `limit` (100 tentatives par défaut, reprises comprises). Aucun
service de polling en arrière-plan n'est installé à cette étape.

Le modèle et la version de l'extracteur sont fixés à la première réservation.
Un worker incompatible les laisse en attente. Seule la version de pipeline
`0.6` est traitée. Le nom fourni du modèle est enregistré ; ce n'est pas une
résolution automatique du digest d'un modèle Ollama.

## Contrôles et déduplication

Avant l'écriture, la transaction vérifie la réservation puis relit le message
et sa conversation parente. Elle compare identifiants, rôle utilisateur,
contenu intégral, date et empreinte SHA-256 avec la source analysée. Ce contrôle
s'applique aussi à une extraction vide. Les citations et toutes leurs positions
Unicode doivent correspondre exactement au texte source. Une erreur annule
tout le lot et laisse la tentative être gérée par le worker.

Les candidats et le passage à `done` sont validés ensemble. Une panne pendant
l'insertion ou le changement de statut ne laisse pas de résultat partiel.
La contrainte unique de la table associe message, empreinte, modèle, version
d'extracteur, version de pipeline et citation. Les répétitions exactes sont
dédupliquées ; une même citation dans deux messages conserve deux provenances.

La table `memory_candidates` impose `status = 'unverified'`. Elle est distincte
de `memories` et n'est utilisée ni par la recherche existante ni par le contexte
conversationnel. L'ancrage textuel ne prouve pas le sens, l'attribution au locuteur,
la conservation d'une négation ou la vérité d'une déclaration.

La suppression du message supprime tâches et candidats via les clés étrangères
sur les connexions qui les activent, comme les stores et le worker du projet.
Une modification du contenu, du rôle, de la conversation ou de la date supprime
les candidats périmés par déclencheur. Elle ne recrée pas automatiquement une
tâche déjà terminée : une politique de réanalyse des messages édités reste à
définir. Aucune promotion automatique en souvenir vérifié n'est fournie.

Les erreurs de traitement stockées sont des codes fixes (`extraction_failed`,
`source_changed`, `source_missing`, `lease_expired`, `attempt_limit`) ; le texte
des exceptions et des réponses erronées n'est pas copié dans la file.

## Démonstration et vérifications dans VS Code

Depuis la racine du projet, avec le terminal PowerShell :

```powershell
.\.venv\Scripts\python.exe -B -m pytest tests -q -p no:cacheprovider
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.simulate_memory_jobs
```

La démonstration crée une base temporaire, simule un timeout puis une réponse
contenant deux fois la même citation. Le résultat attendu est une tâche `done`
après deux tentatives, un seul candidat `unverified` et `stored_memories: 0`.
Le dossier temporaire est supprimé à la fin et `DB_PATH` est restauré.

Les tests utilisent la fixture existante qui isole les bases et bloque les
transports HTTP réels. Ils couvrent aussi la migration de l'ancien schéma, la
concurrence, les réservations expirées, les interruptions, le rollback complet,
les changements de source entre prévisualisation et enregistrement, l'exclusion
des sources invalides et l'invalidation après stockage. Le verrou de vérification
est testé avec un écrivain concurrent en modes SQLite DELETE et WAL.
