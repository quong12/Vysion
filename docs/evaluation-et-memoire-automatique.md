# Évaluation des extractions et prochaine étape

Cette étape renforce le banc d'essai. Elle n'active aucun enregistrement
automatique et ne lit aucune conversation personnelle. Le corpus est fictif.

## 1. Comprendre les nouveaux résultats

Le comparateur évalue les **propositions du modèle avant filtrage**. Sinon,
une citation inventée rejetée par le filtre pouvait devenir une liste vide
et faire réussir à tort un scénario qui attendait justement une liste vide.

| Résultat | Interprétation |
| --- | --- |
| EXACT | Mêmes citations, avec les mêmes doublons, indépendamment de l'ordre. |
| POINT FINAL UNIQUEMENT | Seul un point final simple diffère après une lettre ou un chiffre. |
| GUILLEMETS AUTOUR DES CITATIONS | Une paire de guillemets entoure les citations ; une éventuelle différence de point final est aussi signalée. |
| REGROUPEMENT DE CITATIONS COMPLÈTES | Plusieurs citations de référence complètes et adjacentes sont regroupées, sans perte de texte. |
| CONTEXTE ABSENT OU SÉPARÉ | Un contexte annoté dans le corpus manque dans le même candidat : négation, correction, temporalité ou réserve. |
| ÉCART DE CONTENU / SÉLECTION | Citation manquante, supplémentaire, reformulée ou différente ; à examiner. |
| ERREUR TECHNIQUE / FORMAT | Échec d'appel ou JSON ne respectant pas le format demandé. |

Exemple : `Aujourd'hui, je préfère les loups.` et la même phrase sans le point
ont un diagnostic distinct, sans augmenter le score exact. Les points de
suspension, points d'interrogation, virgules, décimales, apostrophes, négations,
majuscules et espaces du contenu ne sont pas normalisés. Le diagnostic ne juge pas le sens
de toutes les paraphrases et ne garantit jamais qu'une mémoire est vraie.

Le diagnostic des guillemets enlève seulement une paire extérieure équilibrée
pour comparer les listes, ainsi que les espaces juste à l'intérieur de cette
paire. Les apostrophes internes restent intactes. Cela ne corrige jamais les
propositions : les guillemets absents de la source entraînent toujours un rejet.
Une modification du contenu, une citation supplémentaire ou un doublon empêche
de classer l'ensemble comme une simple différence de guillemets.

Le regroupement est reconnu seulement si chaque citation de référence apparaît
une seule fois dans la source et si les unités complètes sont voisines, séparées
uniquement par des espaces. Chaque unité doit être couverte exactement une fois.
Il n'y a pas de découpe automatique aux points ni de fusion arbitraire de tous
les fragments. Les changements combinés non reconnus restent à examiner.

Exemples issus des sorties partagées sur le corpus fictif :

- `J'aime le café. Je déteste le café.` dans un seul candidat : regroupement
  des deux citations complètes, sans augmenter le score exact.
- `je n'ai jamais vécu à Lyon` : la négation est présente mais le préambule
  de correction manque ; le diagnostic indique cette perte précise.
- Le souvenir de Lille et `sans certitude sur la date` dans deux candidats :
  la réserve est détachée, même si tous les mots utiles figurent dans la liste.
- La demande sur le boson de Higgs et l'hypothèse psychologique : sélection
  hors du périmètre des déclarations, avec une explication annotée dans le corpus.

Les règles `context_rules` associent une expression repère (`anchor`) au contexte
qui doit rester dans le même candidat (`required`). Elles ne diagnostiquent pas
arbitrairement une omission complète comme une perte de contexte. Ce sont des
annotations propres aux exemples, pas un détecteur sémantique général. Le rapport
liste aussi les références non retrouvées intégralement et les propositions sans
correspondance exacte ; une paraphrase correcte peut figurer dans ces listes.

Le rapport affiche la version du diagnostic (`0.5`). Les catégories sont
exclusives : leur somme, avec les erreurs, donne le nombre de scénarios. Les
citations rejetées sont comptées séparément. Aucun diagnostic de présentation
n'augmente le score exact ni ne promeut un candidat en mémoire vérifiée.

La validation de provenance reste indépendante : une citation doit être un
extrait exact du texte original. Ajouter un point absent de la source reste
rejeté, même si le comparateur ne relève qu'une différence de point final.
Une citation rejetée apparaît dans le rapport au lieu d'être masquée.
Les clés JSON supplémentaires et les éléments autres que des chaînes sont
désormais des erreurs de format, pas des extractions vides réussies.

Les 20 scénarios couvrent notamment la négation, les changements d'avis,
les contradictions, les citations imbriquées, les textes à traduire,
les hypothèses, les questions et les consignes injectées dans le texte.
Leurs attentes suivent une convention de citations complètes : elles mesurent
la fidélité à cette convention, pas une compréhension universelle du français.

## 2. Lancer les vérifications dans VS Code

À la racine du dépôt, dans PowerShell :

```powershell
.\.venv\Scripts\python.exe -m pytest tests -v
```

Les tests simulent les réponses des modèles. Une fixture commune redirige le
stockage vers une base temporaire propre à chaque test et bloque le transport
HTTP réel ; les tests API utilisent le client en mémoire. Ils vérifient le
programme, pas les performances réelles de Qwen ou Ministral.
Les tests de régression rejouent aussi dix sorties visibles dans les captures,
avec des réponses simulées : ce ne sont pas de nouvelles mesures des modèles.

Pour refaire d'abord les quatre scénarios initiaux, exécuter séparément :

```powershell
.\.venv\Scripts\python.exe -m scripts.compare_models ministral-3:8b --limit 4
.\.venv\Scripts\python.exe -m scripts.compare_models qwen3:8b --limit 4
```

Supprimer `--limit 4` pour exécuter les 20 scénarios. Ces commandes sollicitent
réellement Ollama et le matériel, contrairement à pytest. Comparer des séries
de même taille. La durée inclut le chargement éventuel du modèle ; une seule
série ne suffit pas à établir un classement de vitesse.

Pour conserver le détail d'un prochain essai, on peut ajouter
`| Tee-Object -FilePath .\qwen-evaluation.txt` à la commande Qwen
(et choisir un autre nom pour Ministral). Le fichier permet de lire tous les
écarts sans devoir multiplier les captures d'écran.

## 3. Provenance disponible maintenant

`extract_declarations` conserve son API : une liste de candidats. La nouvelle
fonction `extract_declarations_with_report` expose aussi les propositions
initiales et les citations rejetées. Rien n'est écrit dans SQLite.

Chaque candidat contient la citation originale, `source_message_id`,
`source_spans`, `extractor_model`, `extractor_version`, `memory_type` et `status`.
Les positions sont des indices Python Unicode `[start:end]`, pas des octets
ni des positions JavaScript UTF-16. Toutes les occurrences exactes sont gardées
si le passage se répète : on ne choisit pas arbitrairement le premier locuteur.

**Limite actuelle :** le filtre peut accepter les mots exacts d'un ami comme
candidat, ou une sous-phrase privée de sa négation. Les tests adverses démontrent
que le benchmark signale ces erreurs, pas que le filtre comprend le contexte.
Les consignes renforcées du prompt ne constituent pas une garantie. Le statut
reste `unverified`. L'extracteur seul ne vérifie pas l'identifiant en base ;
la prévisualisation décrite ci-dessous effectue cette vérification.

## 4. Simulation depuis un message enregistré

Une première étape est maintenant disponible, sans traitement automatique :

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.simulate_memory
```

Cette commande crée une base temporaire, y archive une conversation fictive avec
le store existant, puis appelle `preview_message_extraction` avec une réponse
simulée. Le rapport JSON contient un candidat `unverified` avec la réserve sur
la date conservée, et `stored_memories: 0`. Le dossier temporaire est supprimé
à la fin. Aucun modèle réel ni aucune base personnelle ne sont utilisés.

La fonction dans `app/memory/preview.py` exige un chemin de base et un responder
explicites, sans valeur par défaut vers le stockage personnel ou Ollama. Elle :

1. ouvre une base existante en lecture seule, sans créer ni migrer le schéma ;
2. vérifie le message, sa conversation parente et le rôle `user` ;
3. extrait depuis le contenu stocké et contrôle les citations exactes ;
4. relit la source après l'analyse et refuse le rapport si elle a changé ou disparu ;
5. retourne les propositions, rejets et candidats sans aucune écriture.

La provenance comprend la conversation, le message, le rôle, la date du message,
l'empreinte SHA-256 du contenu original UTF-8, les positions des citations,
le modèle, la version de l'extracteur et la date d'extraction UTC.

L'empreinte est un outil de contrôle d'intégrité, pas un chiffrement. Le rapport
contient le texte source et doit rester local s'il porte plus tard sur des
données privées. Les tests et la démonstration n'utilisent que des données fictives.
Cette relecture n'est pas une garantie transactionnelle pour une future écriture :
le stockage futur devra revérifier la source dans sa propre transaction.

## 5. Plan pour le traitement automatique — à implémenter ensuite

1. **Commencer en simulation, désactivée par défaut.** Traiter uniquement des
   conversations fictives nouvellement créées. Aucun retraitement implicite
   de l'historique et aucun appel à `add_memory` dans cette première étape.
2. **Déclencher après l'archivage d'un message utilisateur.** Récupérer l'identifiant
   retourné par `add_message`, puis charger la source par cet identifiant.
   Vérifier son existence, la conversation et le rôle `user` dans le code.
   Les réponses de l'assistant ne deviennent jamais des déclarations utilisateur.
3. **Prévoir une file durable et idempotente.** Insérer le travail dans la même
   transaction que le message. Utiliser une clé unique comprenant le message,
   son empreinte, la version de l'extracteur et la version effective du modèle.
   Une panne d'Ollama conserve le message et le travail à réessayer avec une
   limite de tentatives ; elle ne bloque pas la réponse conversationnelle.
4. **Conserver les preuves dans une table de candidats séparée.** Prévoir des
   clés étrangères vers message/conversation, le rôle source, la citation,
   ses positions, l'empreinte du texte, la date d'extraction, le modèle précis,
   la version du prompt/schéma et les résultats des contrôles. Les identifiants
   et statuts sont calculés par le code, jamais choisis par le modèle.
5. **Contrôler le contexte avant toute utilisation.** Revérifier chaque extrait
   contre la source inchangée, puis son locuteur, sa négation, ses réserves et
   sa temporalité. Une occurrence ambiguë ou une attribution incertaine reste
   en attente de révision. Les interprétations restent des hypothèses distinctes.
   La présence textuelle ou l'accord de deux modèles ne suffit pas à promouvoir
   automatiquement un candidat en fait établi.
6. **Préserver les évolutions et corrections.** Garder les déclarations sources
   et leurs dates ; proposer des liens `evolution` ou `contradicts` sans écraser
   l'ancien souvenir. Les désaccords non résolus restent explicites.
7. **Séparer candidature et mémoire utilisée.** Avant de brancher ce traitement,
   modifier explicitement la récupération destinée au contexte conversationnel
   pour exclure les candidats en attente. La recherche actuelle ne constitue
   pas ce filtre. Prévoir suppression des candidats/travaux liés lorsqu'une
   source est supprimée, et invalidation si son empreinte change.

Avant d'activer un traitement sur des données réelles : tester sur bases
temporaires les reprises après panne, les doubles déclenchements, les sources
absentes/modifiées, les messages assistant, les conflits et la suppression.
Évaluer aussi les vrais modèles sur le corpus difficile. Une réussite sur ces
20 exemples reste un contrôle limité, pas une preuve générale de fiabilité.

La prévisualisation par identifiant est réalisée. La prochaine étape peut se
limiter à une file persistante de travaux et une table séparée de candidats,
sur une base fictive : doubles déclenchements, reprises après panne et invalidation
des sources seront à tester avant de brancher le flux conversationnel.
