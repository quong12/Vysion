# DoubleNumerique V0.8 — révision des souvenirs candidats

Un opérateur local peut relire une déclaration avec son message d’origine, corriger son libellé, puis l’approuver ou la rejeter. Une conversation ultérieure peut recevoir le souvenir approuvé quand son identifiant est sélectionné pour cet échange. Le scénario V0.8 utilise une base SQLite temporaire et des répondeurs simulés.

## Parcours local

1. Sur la base fictive créée pour l’exercice, installer la file V0.7 avec `initialize_conversations(db_path=path, enable_extraction=True)`. Créer une conversation, appeler `send_message(..., db_path=path, responder=...)`, puis appeler `process_next_job(db_path=path, model=..., responder=...)` explicitement.
2. Appeler `initialize_review(path)` une fois. L’installation est additive et accepte les candidats déjà enregistrés par V0.7. Elle n’analyse aucun message.
3. Consulter `list_candidate_reviews(path, source_conversation_id=...)` pour voir les citations et leur état. Ouvrir `get_candidate_review(path, candidate_id)` pour relire le message complet, les positions de la citation, l’empreinte SHA-256 et les métadonnées d’extraction.
4. Utiliser la révision affichée comme `expected_revision` dans `edit_candidate`, `approve_candidate` ou `reject_candidate`. Le candidat commence à la révision `0` avec l’état `pending`. Une édition crée un brouillon et renvoie une nouvelle révision. L’approbation exige cette nouvelle révision pour valider le brouillon. Après un conflit, relire le candidat avant de décider.
5. Lire le souvenir avec `get_approved_memories(path, [candidate_id])` ou appeler `send_message(..., db_path=path, responder=..., approved_memory_ids=[candidate_id])` depuis une autre conversation de cette même base. Depuis la [V0.9](comportement-v09.md), le texte approuvé et sa référence de provenance sont transmis dans les données JSON du message `user` courant. Une sélection avec un identifiant absent, rejeté, en attente ou devenu invalide fait échouer l’envoi avant l’archivage du nouveau message.

La citation extraite et ses positions restent distinctes du texte révisé. L’approbation peut porter sur la citation d’origine ou sur le brouillon. Le rejet retire le brouillon et conserve la citation et l’état tant que la source est valide. L’édition puis la décision sont des actions distinctes. Une décision concurrente ou une écriture avec une ancienne révision échoue sans remplacer la décision déjà enregistrée.

## Provenance et accès

La lecture détaillée, chaque décision et le rappel vérifient l’identifiant de la conversation source, le rôle utilisateur, la date, l’empreinte du message et toutes les positions exactes de la citation. L’écriture de la décision et sa vérification se font dans la même transaction SQLite. Les validations portent sur la provenance textuelle. La relecture humaine doit encore vérifier le sens, le locuteur, les négations et les incertitudes.

Une modification du texte, du rôle, de la date ou de la conversation du message, ainsi que la suppression du message ou de sa conversation, retire le candidat et sa révision. Ce retrait empêche les rappels ultérieurs, même si le texte initial est ensuite rétabli. Il ne programme aucune nouvelle extraction. Les réponses déjà archivées et les échanges déjà transmis au répondeur restent dans leur historique. SQLite fournit un instantané lors d’un rappel, et une modification ultérieure ne rappelle pas un contexte déjà lu pour un envoi en cours.

Les opérations V0.8 exigent un chemin SQLite explicite. La lecture détaillée expose le message source complet à l’appelant local autorisé à lire cette base. L’accès repose sur les permissions du fichier et la confiance accordée à l’appelant Python. Le code ne gère ni comptes, ni vérification de l’identité du relecteur, ni autorisations entre conversations d’une même base. Le JSON préserve les limites du texte transmis, sans garantir comment un modèle réel l’interprétera.

Les approbations sont stockées dans `memory_candidate_reviews`. La recherche HTTP existante `GET /memories/search` consulte l’index de `memories` et ne fournit actuellement aucun contrôle d’accès par identité ou conversation. La V0.8 garde donc ses opérations de lecture et de révision locales. Elle n’ouvre aucun endpoint, ne déclenche aucun rappel implicite et n’active ni extraction ni mise en mémoire sur des données personnelles.

## Reproduire dans le terminal PowerShell de VS Code

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.simulate_memory_review
.\.venv\Scripts\python.exe -B -m pytest tests -q -p no:cacheprovider
```

La démo n’accepte aucun chemin en argument. Elle extrait deux citations du récit fictif de la serre de Nacre, édite et approuve l’une, rejette l’autre, puis rappelle le texte révisé dans une conversation distincte. Après modification de la source, le résultat `revoked_after_source_edit` vaut `true`. La base temporaire est détruite à la sortie. Aucun appel à Ollama n’est effectué.

La référence V0.7 au commit `3819e89` compte 254 tests réussis. La suite V0.8 compte 270 tests réussis. Les 16 nouveaux cas couvrent l’installation additive, la consultation, les conflits de révision, la concurrence, le rejet, les contrôles de provenance, les retraits après modification et suppression, le rappel opt-in et le nettoyage de la démonstration. L’avertissement Starlette/httpx était déjà présent en V0.7.

## Examiner et publier après validation

```powershell
git status --short --branch
git diff --check
git diff
git add -- app/conversation/service.py app/memory/jobs.py app/memory/review.py docs/revision-souvenirs-v08.md scripts/simulate_memory_review.py tests/test_memory_review.py
git diff --cached --check
git diff --cached --stat
git diff --cached
```

Une fois le diff indexé approuvé, les commandes de publication sont les suivantes.

```powershell
git commit -m "V0.8 - Revision locale des souvenirs candidats"
git push origin main
git status --short --branch
```
