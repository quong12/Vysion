
# Mémoire autobiographique V0.14.1

## Essai fictif avec Ministral

Depuis le dépôt, utilisez le modèle déjà installé et une nouvelle base temporaire. Gardez la variable PowerShell pour le redémarrage.

```powershell
$dn014Test = Join-Path ([System.IO.Path]::GetTempPath()) ('dn014-' + [guid]::NewGuid())
$dn014Db = Join-Path $dn014Test 'chat.sqlite3'
.\.venv\Scripts\python.exe -B -X utf8 -m app.local --db-path $dn014Db --memory-proposals
```

1. Sélectionnez **ministral-3:8b**. Dans une conversation A, envoyez « J'ai déménagé à Lyon en 2022 ». Le chat doit reconnaître le témoignage brièvement. Envoyez « Je veux que tu retiennes dans ta mémoire cette information ». Le chat doit vous diriger vers **Mémoire personnelle**.
2. Cliquez sur **Analyser le prochain message**. Relisez « Lyon », l’année 2022 et la citation du premier message. La fiche apparaît **En attente de validation**. Cliquez sur **Confirmer** et vérifiez le statut **Enregistré**.
3. Dans une conversation B, demandez « Où ai-je déménagé en 2022 ? ». Vérifiez le lien vers A. Arrêtez le chat avec Ctrl+C, relancez-le avec le même chemin et répétez la question.
4. Sur la fiche confirmée, cliquez sur **Corriger**, complétez le message préparé par « C’était en 2021, pas 2022. » et envoyez-le. Traitez les tours en attente jusqu’à cette correction. Vérifiez le référent et la citation, puis confirmez. La version 2022 doit apparaître comme retirée et garder sa source. Redemandez le lieu et l’année. Retirez ensuite la fiche 2021 et vérifiez qu’un nouveau tour ne reçoit plus ce souvenir.
5. Dans une nouvelle conversation, annoncez que vous allez rapporter un texto ou jouer un personnage, puis envoyez une déclaration fictive en deux messages. Traitez les tours dans l’ordre et vérifiez l’absence de fiche personnelle. Essayez une sortie reformulée, puis utilisez le bouton de sortie si le bandeau persiste.

Si une étape échoue, relevez le statut et le code de diagnostic dans la réponse de l’API. Un essai fictif avec Ministral et Ollama 0.40.19 a reproduit le rejet V0.14 sur une fin de citation incorrecte malgré un JSON complet. Cette sortie ramenait aussi l’expression « en 2022 » au 1er janvier et classait la ville comme donnée sensible. Les tests automatisés V0.14.1 vérifient le nouveau contrat avec un faux Ollama.

## Parcours et stockage

- L’option explicite place les nouveaux tours dans la file SQLite. Une demande de retenir « cette information » donne les étapes de la revue et laisse le message qui contient le fait dans la file. Chaque clic lance au plus une analyse avec le modèle du tour. Le chat répond avant l’extraction. **Réessayer l’analyse** reprend la tâche d’origine en cas d’échec admissible, avec un maximum de deux tentatives et un bail de 300 secondes. SQLite conserve un code de diagnostic fixe.
- L’extraction utilise le format JSON contraint, la température 0, un contexte de 8 192 jetons et une sortie maximale de 2 048 jetons. Elle reçoit le tour, jusqu’à quatre messages utilisateur antérieurs, leur cadre et les référents utiles. Python vérifie le lot, exige une citation unique et exacte du message cible, calcule ses positions Unicode et résout une date à partir de l’expression citée. Toute sortie tronquée ou invalide annule le lot. Un bloc Markdown entièrement constitué d’un unique JSON est accepté après les mêmes vérifications.
- La revue confirme, écarte ou retire une fiche avec une révision vérifiée dans SQLite. **Corriger** prépare un message dans le chat et conserve la nouvelle preuve. Si l’ancien fait était exact à l’époque, la relation de succession le rend historique. Une contradiction confirmée écarte les deux versions du rappel jusqu’à résolution. Une correction rétroactive retire la version erronée.
- Le contexte du rappel reprend les valeurs normalisées approuvées et leurs références. Un petit profil tient dans le budget mémoire de 768 jetons du parcours V0.14. La sélection d’un profil plus grand utilise FTS5 avec les termes du prédicat, de la valeur et de la citation. Les dates approximatives et inconnues gardent leur précision. Le chat conserve le prompt d’honnêteté et les traces de filiation. Le texte du modèle reste libre. Les cartes et les reçus de revue reflètent le résultat du commit.
- Le retrait exclut les assertions correspondantes déjà présentes, les copies textuelles repérées avant le retrait et les réponses qui en dépendent. Les nouveaux messages peuvent proposer à nouveau un fait après revue. Une paraphrase dont l’application n’a jamais détecté le lien peut subsister dans l’historique. Les assertions historiques contextuelles restent consultables dans la revue. Le rappel temporel des anciennes préférences continue d’utiliser le moteur historique.

## API locale

| Méthode et chemin | Effet |
| --- | --- |
| **GET** /api/memory-proposals | Fiches vérifiées et état de la file. Le paramètre before permet de lire les fiches plus anciennes. |
| **POST** /api/memory-proposals/process | Traite un tour du modèle indiqué par model. Le champ facultatif retry_job_id reprend une tâche en échec. Renvoie le statut, un diagnostic éventuel et le nombre de propositions à valider. |
| **POST** /api/memory-proposals/{id}/review | Applique decision (confirm, reject ou retract) à la revision indiquée. Renvoie le statut committé ou un conflit si la fiche a changé. |

Les écritures utilisent l’en-tête local X-Double-Numerique avec la valeur chat.

## Évaluation de la V0.13.1 et de la V0.14

Depuis le dépôt, rejouez les tests avec l’environnement Python existant. Le conftest redirige SQLite vers des bases temporaires et interdit les transports HTTP réels. Les tests de chat injectent un faux Ollama.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m pytest tests/test_v0131_stabilisation.py -q -rx
.\.venv\Scripts\python.exe -B -X utf8 -m pytest tests/test_v014_autobiographie.py -q -s
```

| Limites strictes V0.13.1 | Nombre | Couverture utile de la V0.14 |
| --- | ---: | --- |
| Formulations et domaines hors de la grammaire | 9 | Propositions contextuelles et revue. Mesurer la diversité linguistique réelle. |
| Souvenirs autobiographiques | 2 | Fiches génériques, preuve, rappel inter-conversation et redémarrage simulés. |
| Questions paraphrasées | 6 | Profil compact et rappel injecté. Mesurer la sélection et la réponse du modèle réel en profil large. |
| Annonces de fiction, de tiers ou de traduction | 6 | Cadre contextuel et confirmation humaine. Mesurer les erreurs de classification du modèle. |
| Sortie de fiction reformulée | 1 | Sortie proposée par l’interprète et bouton local comme autre point d’entrée. |
| Citation sur plusieurs messages | 1 | Cadre persistant simulé et test du bouton de sortie. |

Les 25 xfails restent stricts sur l’ancien parcours synchrone. Le corpus simulé compte 11 cas, dont deux déclarations attendues. Il calcule la précision et le rappel du filtrage avec des sorties prédéfinies. Les métriques du modèle réel exigent un corpus annoté distinct, des paraphrases, des ambiguïtés et une mesure des fausses attributions. Le seuil d’acceptation doit tenir compte des faux positifs sur les citations et les données sensibles.

## Sauvegarde avant toute migration

Arrêtez le chat, gardez la base personnelle actuelle privée et prenez un instantané avec l’API de sauvegarde SQLite. Contrôlez son intégrité et restaurez une seconde copie dans un dossier de travail séparé. Utilisez le mode V0.14 sur cette seconde copie seulement après avoir validé le parcours fictif et accepté l’essai. Consultez la [procédure de migration historique](guide-fr.md#migrer-une-copie-de-lancienne-base-windows). L’activation V0.14 ne requalifie pas les anciens messages.
