# DoubleNumerique V0.7 — conversation et extraction explicite

## Résultat et périmètre

Le service conversationnel existant peut maintenant travailler avec une base
SQLite et un responder explicitement fournis, sans modifier `database.DB_PATH`.
La simulation traverse le vrai service et la vraie file V0.6 :

1. Le service archive le message utilisateur fictif.
2. Le déclencheur V0.6 crée sa tâche `pending` dans la même transaction.
3. Le responder conversationnel répond ; le service archive la réponse.
4. L'appelant demande ensuite une tentative d'extraction. Une panne simulée
   laisse la tâche en attente, sans retirer ni modifier la réponse.
5. Un second appel explicite réussit et stocke un seul candidat `unverified`.
6. Un troisième appel ne trouve plus de travail et n'appelle pas l'extracteur.

La citation proposée deux fois est dédupliquée, une citation inventée est
rejetée, et `memories` reste vide. Les deux responders sont simulés et distincts.
Les modèles réels et les données personnelles ne sont pas utilisés.

## Contrats et opt-in

Les signatures existantes restent utilisables : `send_message(id, texte, modèle)`
conserve son comportement historique avec la configuration globale et Ollama.
Ce parcours historique n'est pas exécuté par la nouvelle démonstration.

Le nouveau parcours `send_message(..., db_path=chemin, responder=fonction)` exige
les **deux** dépendances. Un chemin sans responder, un responder sans chemin ou
un responder non callable est refusé avant toute écriture. La base doit déjà
exister. Le service retourne toujours la réponse sous forme de chaîne et garde
au maximum les 20 derniers messages dans le contexte, précédés du prompt système.
Un échec du responder conversationnel conserve le message utilisateur et son job,
et propage l'erreur comme auparavant.

Les fonctions du store acceptent un argument nommé `db_path`. La création
explicite du schéma peut créer le fichier et son dossier parent. Elle passe ce
chemin à `initialize_database(db_path=...)`, sans détourner la variable globale.

L'installation de la file exige cet opt-in :

```python
initialize_conversations(db_path=chemin_temporaire, enable_extraction=True)
```

Par défaut, `enable_extraction=False` n'installe pas la file. L'option accepte
uniquement un booléen ; `True` exige un chemin explicite. Elle appelle
`initialize_worker` pour **installer le schéma**, sans lancer de worker.

Cette installation est persistante et s'applique à tous les futurs messages
utilisateur de la base choisie. Elle ne relit pas les messages antérieurs, ne
réinitialise pas les tâches et ne crée pas de tâche pour les réponses assistant.
Un appel ultérieur avec `False` ne supprime pas un déclencheur déjà installé.
Ce n'est pas un bouton de suspension ou une préférence par conversation.
Une future activation sur des données réelles devra choisir explicitement la
base et définir sa propre politique de consentement et de désactivation.

Le traitement reste un appel séparé à `process_next_job(db_path=..., model=...,
responder=...)`. Il traite la prochaine tâche compatible de la base, selon le
contrat V0.6 ; il n'est pas limité à la conversation qui vient de répondre.
Il n'existe ni polling, ni thread de fond, ni démarrage automatique via l'API.

Les modules `jobs.py`, `worker.py`, `candidates.py`, `sources.py`, `preview.py` et
`evaluation/extraction.py` ne sont pas modifiés. `PIPELINE_VERSION` reste `0.6`
et `EXTRACTOR_VERSION` reste `0.4` : V0.7 désigne le raccordement conversationnel,
pas un nouvel algorithme ni une nouvelle identité des tâches.

## Preuves et limites

Les candidats conservent les contrôles existants : message et conversation,
rôle utilisateur, date source, SHA-256 du contenu UTF-8, citations exactes et
positions Unicode, modèle, versions, date d'extraction et statut `unverified`.
La source est revérifiée avant la finalisation transactionnelle. Une source
modifiée pendant l'analyse ne produit pas de candidat ; une source supprimée
invalide le travail. La déduplication conserve des provenances distinctes pour
une même citation présente dans deux messages.

Les candidats restent dans `memory_candidates`, hors du contexte conversationnel
et de la table `memories`. Aucun souvenir n'est promu automatiquement.
Les erreurs d'extraction utilisent des codes fixes, sans conserver le texte des
exceptions. Les reprises sont explicites et limitées par le budget V0.6.

L'extraction ne retarde pas la réponse car le service ne l'appelle jamais.
Les accès SQLite et le responder conversationnel restent synchrones : une panne
du stockage ou du responder peut encore faire échouer l'envoi. En particulier,
si le déclencheur ne peut pas créer la tâche, la transaction du message est
annulée ; il n'y a pas de message enregistré sans tâche sur une base activée.
Cette version n'ajoute ni délai garanti ni reprise automatique de l'envoi.

La provenance textuelle ne prouve pas la vérité, le locuteur ou le sens d'une
négation. La qualité d'un véritable modèle et l'usage sur des conversations
personnelles ne sont pas validés par ces tests simulés. Une édition après
extraction supprime les candidats périmés mais ne relance pas automatiquement
une tâche terminée, conformément à V0.6.

## Vérifications et démonstration reproductible

Depuis PowerShell, à la racine du dépôt :

```powershell
.\.venv\Scripts\python.exe -B -m pytest tests -q -p no:cacheprovider
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.simulate_conversation_extraction
```

La démo n'accepte aucun chemin de base en argument. Elle crée un dossier
temporaire, renvoie son rapport JSON puis détruit ce dossier. Elle ne modifie
jamais `DB_PATH` et ne sollicite pas Ollama.

Valeurs attendues dans le rapport :

- `version: "0.7"`, deux messages et une réponse conversationnelle fictive ;
- avant le traitement : une tâche `pending`, `attempts: 0` ;
- après la panne : `last_error: "extraction_failed"` ;
- `results` : `pending`, puis `done` ; `idle_result: null` ;
- tâche finale : `done`, `attempts: 2` ;
- un candidat `unverified`, avec sa citation et toute sa provenance ;
- `stored_memories: 0`.

Résultat vérifié le 22 novembre 2026 : **254 tests réussis**, contre 222 au
départ, soit 32 nouveaux cas. Un avertissement Starlette/httpx déjà présent en
V0.6 subsiste. Les tests emploient des bases temporaires et les transports HTTP
réels sont bloqués par la fixture commune. Les nouveaux tests interdisent aussi
les appels aux fonctions Ollama et les connexions au chemin global configuré.

Les cas ajoutés couvrent le parcours complet, l'opt-in, l'absence d'import de
l'historique, les erreurs de configuration, les réponses invalides, la reprise
et l'épuisement des tentatives, la modification/suppression de source, la
déduplication, l'atomicité message/job et l'exclusion des candidats du contexte.
Deux conversations sur deux bases sont aussi exécutées avec leurs responders
qui se chevauchent, afin de vérifier l'absence de redirection globale du stockage.
Le nettoyage de la base de démonstration est testé.

## Fichiers et sauvegarde Git

Sept fichiers composent cette étape :

- `app/conversation/service.py` : injection du chemin et du responder ;
- `app/conversation/store.py` : chemin explicite et opt-in d'installation ;
- `app/memory/database.py` : initialisation sur le chemin choisi ;
- `scripts/simulate_conversation_extraction.py` : démonstration V0.7 ;
- `tests/test_conversation_extraction.py` : 32 nouveaux cas ;
- `docs/conversation-extraction-v07.md` : présent bilan et mode d'emploi ;
- `docs/file-souvenirs-candidats.md` : renvoi vers le parcours V0.7.

Point de départ confirmé : `b3a0f21`, Git propre. Aucun commit ni push n'est
effectué par Codex. Pour examiner puis sauvegarder manuellement les sept fichiers :

```powershell
git status --short
git diff --check
git diff --stat
git diff
git add app/conversation/service.py app/conversation/store.py app/memory/database.py
git add scripts/simulate_conversation_extraction.py tests/test_conversation_extraction.py
git add docs/conversation-extraction-v07.md docs/file-souvenirs-candidats.md
git diff --cached --check
git diff --cached --stat
git diff --cached
```

Après lecture et validation du diff indexé, la commande de commit est :

```powershell
git commit -m "V0.7 - Conversation et extraction explicite sur base temporaire"
git status --short
```

La liste explicite évite d'inclure des notes, données ou journaux locaux.
