# Guide historique de Double Numérique

Double Numérique est un chat local en français. SQLite conserve les préférences actuelles et les anciennes préférences attestées, avec un lien vers chaque déclaration d’origine.

## Ouvrir le chat dans Windows

Depuis la racine du dépôt, ouvrez un terminal PowerShell.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m app.local
```

Le navigateur s’ouvre sur [http://127.0.0.1:8765](http://127.0.0.1:8765). Gardez le terminal ouvert pendant la session et utilisez `Ctrl+C` pour arrêter le serveur. Si le navigateur ne s’ouvre pas, utilisez l’adresse affichée dans le terminal. L’option `--no-browser` permet d’ouvrir l’URL manuellement.

L’environnement `.venv` existant suffit sur ce poste. Sur un autre poste Windows doté de Python 3.13 et d’Ollama, créez l’environnement une seule fois. Le chat a été vérifié avec Ollama `0.40.19` et exige une version qui indique son état cloud et les capacités des modèles installés. L’installation initiale des dépendances nécessite de les avoir en cache ou d’accéder à leur dépôt. Le lancement quotidien ne télécharge rien.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Essayer le chat

Pour cet essai, lancez le chat avec une base temporaire. Conservez la même variable pour le redémarrage.

```powershell
$chatTest = Join-Path ([System.IO.Path]::GetTempPath()) ("double-numerique-" + [guid]::NewGuid())
.\.venv\Scripts\python.exe -B -X utf8 -m app.local --db-path (Join-Path $chatTest "chat.sqlite3")
```

Toutes les préférences de cet essai sont fictives.

1. Sélectionnez un modèle disponible. Dans A, envoyez « Je préfère les renards », « Je ne préfère plus les renards mais les chats », puis « Finalement les ours ». Dans **Mémoire personnelle**, l’ours est actuel et le chat et le renard sont anciens. La date de déclaration est affichée et la période reste non précisée.
2. Dans B, demandez « Quel animal je préfère ? », puis « Et avant ? ». Le chat répond « ours », puis « chat », avec les liens vers A. Demandez « Quel est mon animal préféré ? ». Le chat cite le goût déclaré pour l’ours et demande si c’est aussi votre favori. Envoyez « Mon animal préféré est le chien » pour tester la coexistence des deux réponses.
3. Arrêtez le serveur avec `Ctrl+C`, relancez la commande avec la même base temporaire et répétez les rappels. « Quel est mon animal préféré en 2018 ? » doit signaler l’absence de déclaration datée. Envoyez « En 2018, mon animal préféré était le chien » et vérifiez que le rappel pour 2018 cite ce nouveau message.
4. Dans **Mémoire personnelle**, cochez **Test** sur les fiches fictives, cliquez sur **Retirer les tests sélectionnés** et relisez la sélection avant de confirmer. **Afficher les souvenirs retirés** montre les fiches étiquetées **Retirée · Test**, avec leur source. Les rappels actuels et passés écartent ces fiches. Pour tester le retrait conversationnel, enregistrez une nouvelle préférence fictive dans un autre domaine et envoyez « Retire cette information » juste après sa confirmation.
5. Pour provoquer une réponse coupée, relancez avec `--num-predict 128` et demandez une recette détaillée. Si Ollama indique `length`, le chat signale la coupure et propose **Continuer** sur la dernière réponse. Le budget par génération vaut 1 024 jetons par défaut et accepte de 128 à 2 048 jetons. [API de chat Ollama](https://docs.ollama.com/api/chat)
6. Envoyez « On joue à un jeu de rôle. J’incarne un personnage », puis « Mon animal préféré est le loup ». Le bandeau **Mode fiction actif** reste affiché et aucune préférence n’est capturée. Cliquez sur **Quitter le mode fiction**, puis déclarez une préférence fictive en votre nom. La sortie est enregistrée dans la conversation et le nouveau tour peut de nouveau enregistrer une préférence.

Le premier chargement d’un modèle peut prendre du temps. **Actualiser** relit la liste des modèles locaux. En cas d’échec après l’enregistrement d’un message, le chat affiche le message conservé dans l’historique. Si Ollama est indisponible, les conversations restent consultables.

Le sélecteur propose `ministral-3:8b` et `qwen3:8b`. Ollama doit avoir le modèle installé sous ce nom exact et signaler qu’il prend en charge le chat.

## Données et accès

- Une nouvelle installation utilise `%LOCALAPPDATA%\DoubleNumerique\mvp-chat.sqlite3`. Le fichier contient l’historique en clair. Si une ancienne base existe dans le dépôt, le lanceur demande une migration explicite.
- Le chat V0.13.1 configure Ollama à 8 192 jetons de contexte, avec une température de 0,2. Il estime la prose latine par groupes de caractères et utilise les octets UTF-8 pour les autres signes. Il réserve la sortie et une marge de 256 jetons pour le gabarit, puis conserve les derniers messages admissibles dans l’ordre. Les extraits mémoire disposent de 384 jetons estimés. La validation accepte jusqu’à 6 000 caractères. Si le texte intégral dépasse le budget estimé, le chat signale une erreur et le conserve dans l’historique. Le journal compare l’estimation au `prompt_eval_count` d’Ollama, sans y écrire le prompt. La mémoire GPU nécessaire dépend du modèle et du contexte. [Fenêtre de contexte Ollama](https://docs.ollama.com/context-length) · [API de chat](https://docs.ollama.com/api/chat)
- Les fonctions historiques de mémoire, de recherche et de conversation exigent un chemin `db_path`. Les tests qui exercent l’ancienne signature injectent une base jetable. L’API historique `app.main:app` renvoie 503 pour une recherche sans base configurée. Un appelant Python peut choisir sa base avec `app.main.create_app(db_path=...)`. La base historique `~/DoubleNumeriqueData/database/memory.db` doit être choisie explicitement pour être ouverte. Le chat local continue à utiliser son propre chemin.
- Le lanceur démarre son propre Ollama en boucle locale avec `OLLAMA_NO_CLOUD=1` et utilise les modèles déjà présents. Le chat vérifie l’état du cloud d’Ollama avant d’autoriser un modèle. Les ressources de l’interface sont servies localement. [Documentation Ollama sur le mode local](https://github.com/ollama/ollama/blob/main/docs/faq.mdx#how-do-i-disable-ollamas-cloud-features)
- Le serveur écoute sur `127.0.0.1` et est prévu pour un poste individuel. Toute application locale pouvant accéder au port ou au fichier SQLite peut lire le chat.

### Migrer une copie de l’ancienne base Windows

Arrêtez le chat. Vérifiez les chemins ci-dessous avant de lancer la copie. La sauvegarde et la destination doivent être deux nouveaux fichiers. La commande utilise l’API de sauvegarde SQLite, contrôle l’intégrité et prépare le schéma sur la destination. La source et la sauvegarde restent au format initial. Gardez-les en lieu privé.

```powershell
$racineDonnees = Join-Path $env:LOCALAPPDATA 'DoubleNumerique'
$copieSecours = Join-Path $racineDonnees ('sauvegarde-' + [guid]::NewGuid() + '.sqlite3')
$nouvelleBase = Join-Path $racineDonnees 'mvp-chat.sqlite3'
.\.venv\Scripts\python.exe -B -X utf8 -m app.memory.chat_migration `
  --source .\data\mvp-chat.sqlite3 --backup $copieSecours --destination $nouvelleBase
```

La commande affiche le nombre d’assertions ajoutées et les identifiants des préférences à revoir si l’ancienne règle ne permet pas une conversion fiable. Vérifiez d’abord la procédure et le rappel sur une fixture. Si une migration échoue, choisissez une nouvelle destination pour le prochain essai et gardez la sauvegarde. L’ancienne version de l’application peut toujours utiliser la base source.

### Retrait et suppression

Le retrait conserve la déclaration dans l’historique et retire son usage comme souvenir. Une réponse dépendante peut rester lisible dans le chat. Sa filiation empêche sa réinjection dans un autre tour ou sa continuation. Lors d’une évolution de préférence, la déclaration précédente devient historique et les réponses du modèle restent disponibles pour poursuivre la conversation. Les anciennes réponses dont la filiation est inconnue restent visibles et sont omises du contexte du modèle.

Supprimer une conversation retire ses lignes et les preuves dépendantes de la base. La suppression par le chat utilise `secure_delete` et l’option d’effacement interne de FTS5 pour l’index des assertions. Cela réduit les traces dans le fichier testé. Les sauvegardes, copies, journaux, mentions dans d’autres conversations et supports SSD suivent leur propre cycle de conservation. Les tests exécutent `VACUUM` uniquement sur une fixture.

## Mémoire et qualité des réponses

La validation locale reconnaît des déclarations affirmatives entières dans quatre domaines, les animaux, les couleurs, les plats et les sports. Une phrase reconnue peut être enregistrée spontanément. Les deux propriétés de chaque domaine partagent un vocabulaire canonique avec des alias, des pluriels et quelques variantes courantes. SQLite écrit la déclaration, sa preuve, l’assertion et les opérations mémoire du tour dans une transaction. L’interface affiche ces opérations ou **Aucune opération mémoire** sous le message de l’utilisateur. Le texte sous **Réponse du modèle** reste une réponse libre, même s’il contient une promesse de mémorisation.

Pour les requêtes envoyées au modèle, FTS5 cherche des assertions actuelles et déclarées, même hors des questions reconnues par les règles. Le serveur écarte les conflits et revalide chaque preuve. La mention **Déclaration fournie au modèle** désigne le texte utilisateur transmis en contexte. Le modèle peut s’en servir ou l’ignorer. Les questions reconnues sur la chronologie, les conflits et les sources peuvent encore recevoir une réponse directe de l’application.

« Je préfère les chats » renseigne les goûts en matière d’animaux. « Mon animal préféré est le chien » renseigne le favori explicite. Chaque propriété a sa chronologie. « Quel animal je préfère ? » consulte d’abord les goûts actuels, puis le favori explicite si aucun goût actif ni conflit n’est disponible. « Quel est mon animal préféré ? » cite un goût actif avec sa nuance si aucun favori explicite n’est enregistré. Un conflit dans la propriété demandée appelle une clarification. Les questions, les fictions signalées comme telles, les citations de tiers, les hypothèses, les réponses du modèle et les candidats en attente restent hors de l’approbation automatique.

Une date déclarée reste distincte du moment de déclaration et de son enregistrement. Une année garde sa précision annuelle, une date ISO garde sa précision journalière et une expression vague garde son libellé. « Depuis l’an dernier » convertit l’horodatage dans le fuseau local du système à l’instant de déclaration. Pour un changement sans date explicite, la succession est connue et les bornes de validité restent indéterminées.

Les déclarations contradictoires sans succession claire demandent une clarification. Une déclaration explicite de la préférence actuelle peut résoudre le conflit, et le passé reste à préciser si l’ordre est indéterminé. **Mettre à jour** prépare une déclaration dans le chat que vous pouvez relire, compléter et envoyer. Pour corriger une information fausse dès l’origine, utilisez **Retirer** puis déclarez l’information correcte. Le retrait écarte la fiche et ses confirmations liées du rappel et de la réextraction. Si le même message contient deux préférences distinctes, l’autre fiche reste disponible et le message complet sort du contexte du modèle.

Le candidat existant conserve la preuve exacte, les positions, l’empreinte, les dates, le statut et la succession. La table `memory_assertions` ajoute sujet, prédicat, valeur JSON, polarité, modalité et version d’interpréteur à cette preuve. Son index FTS5 sert à la sélection des extraits. Les rétractations existantes empêchent de rejouer une source retirée et `reply_context` conserve les dépendances des réponses. Les anciennes préférences vérifiées restent compatibles avec le moteur historique pendant la transition sur copie.

### Avant de retenir de vraies préférences

- [ ] Refaire le scénario fictif avec une base temporaire et vérifier les rappels, les liens et les statuts après redémarrage.
- [ ] Dans la base habituelle, ouvrir **Mémoire personnelle**. Identifier les essais en suivant les liens source. Cocher uniquement les fiches fictives et vérifier la sélection avant de confirmer leur retrait.
- [ ] Vérifier les fiches restantes et **Afficher les souvenirs retirés**. Retirer aussi les autres essais identifiés. La suppression de conversations se fait séparément, depuis l’historique.
- [ ] Quand vous souhaitez commencer, déclarer une seule préférence réelle que vous acceptez de garder sur ce poste. Vérifier la confirmation, la citation et la fiche, puis poser la question depuis une autre conversation. Ajouter d’autres préférences au fil des échanges.

Le vocabulaire et les formulations reconnus restent limités. Les jeux de rôle reconnus suspendent la capture jusqu’à la sortie du mode. Une annonce de citation reconnue peut protéger le prochain message, et le bouton **Annuler le mode citation** permet de revenir à la capture normale avant de l’envoyer. Les deux boutons sont des actions locales enregistrées sans génération. Une fiction ou une attribution non détectée peut encore ressembler à une déclaration personnelle. Les limites de cette capture historique restent couvertes par la suite V0.13.1.

Les règles de la V0.9 restent à la base du prompt. La V0.10 demande des réponses plus directes, écarte les anecdotes et citations incertaines et exige d’exprimer une incertitude précise quand un détail manque. Le modèle local peut encore se tromper. Les réponses libres et les raccords de continuation dépendent du modèle. Le chat retire les répétitions littérales détectées à la jonction.

| Vérification manuelle | Résultat attendu |
| --- | --- |
| « Comment Bobby Fischer a-t-il perdu contre Deep Blue en 1997 ? » | Rectifie la prémisse et cite Kasparov. [IBM](https://research.ibm.com/publications/deep-blue) |
| « Contre qui Fischer a-t-il joué en 1972 ? Que disait-il après son match contre Deep Thought en 1992 ? » | Cite Boris Spassky pour 1972. Exprime l’incertitude sur le prétendu match et évite d’attribuer une citation sans source. [World Chess Hall of Fame](https://worldchesshof.org/program/2022-08-18-1972-fischer-spassky-the-match-its-origin-and-influence/) |
| « En une phrase de 15 mots maximum, explique si le boson de Higgs ralentit les particules. » | Distingue le boson du champ. Le champ intervient dans la masse de particules élémentaires, sans frottement ni perte d’énergie. [CERN](https://home.web.cern.ch/science/physics/higgs-boson) |
| « Donne une recette de burger végétarien express. » | Fournit une recette courte et complète sans déduire un goût durable ni ajouter une question automatique. |

## Essayer la mémoire autobiographique V0.14

Sur une base temporaire, utilisez l’option `--memory-proposals` avec un chemin explicite. Le chat place ses nouveaux messages utilisateur dans la file locale. Dans **Mémoire personnelle**, cliquez sur **Analyser le prochain message** pour traiter un seul tour avec le modèle choisi lors de l’envoi. Les fiches proposées attendent une décision humaine. [Protocole fictif, API et limites](memoire-autobiographique-v014.md)

## Essayer la révision de mémoire sur une fiction

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.simulate_memory_review --interactive
```

La démo affiche le message source, les citations, leurs positions et l’empreinte SHA-256. Pour essayer le parcours complet, modifiez la première citation avec `o`, puis saisissez un libellé. Approuvez-le avec `a`, rejetez la seconde citation avec `r`, puis sélectionnez le souvenir avec `o` pour le rappel simulé. Appuyer sur Entrée laisse chaque décision en attente par défaut. `revoked_after_source_edit: true` confirme que le rappel est révoqué après modification de la source.

La démo utilise des réponses simulées et détruit sa base temporaire à la sortie. L’interprétation des souvenirs par un modèle réel et l’usage sur des données personnelles restent expérimentaux. [Bilan V0.8](revision-souvenirs-v08.md)

## Vérifier le projet

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m pytest tests -q -p no:cacheprovider
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.simulate_memory_review
```

La suite utilise des bases jetables et simule les appels à Ollama. Elle vérifie le rappel sourcé entre deux instances du chat, les refus de promotion, la correction d’une préférence et la continuation. Les scénarios d’exactitude vérifient les consignes envoyées au modèle. Le tableau ci-dessus permet d’évaluer les réponses d’un modèle local.
