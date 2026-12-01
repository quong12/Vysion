# Fictional memory demo

All inputs on this page are fictional. Use the temporary database from the [quick start](../README.md#quick-start). These steps use the French UI.

## Confirm and recall a sourced memory

1. Open [http://127.0.0.1:8765](http://127.0.0.1:8765) and select `ministral-3:8b`. Click **Nouvelle conversation** and send `J'ai déménagé à Lyon en 2022`.
2. Open **Mémoire personnelle**, then click **Analyser le prochain message**. Check for **En attente de validation**, the Lyon value, the year 2022, and the citation from the submitted message. Follow **Voir le message source** to inspect the proof. Click **Confirmer** and check for **Enregistré**.
3. Click **Nouvelle conversation** and ask `Où ai-je déménagé en 2022 ?`. Inspect **Déclaration fournie au modèle** and follow the link back to the first conversation. Compare the model’s answer with that evidence.
4. Stop the process with `Ctrl+C`. Run the same launcher command with the same `$demoDb`. Ask the question in a new conversation and check the source link again.
5. In **Mémoire personnelle**, choose **Retirer de la mémoire** on the Lyon card. Ask again from a new conversation and verify that the retracted assertion is no longer supplied in the model context. The original conversation still contains the source message.

Each analysis click processes one queued turn. If you enter extra messages between steps, the queue can contain earlier turns. A model may refuse, misclassify, or return incomplete output. Use the reported diagnostic if the expected card is missing.

## Check attribution and rejection

Use a new fictional conversation for each input and inspect the proposals after its queued turn is processed.

| Example input | Check |
| --- | --- |
| `Mon frère a déménagé à Bordeaux en 2020.` | No personal candidate for the third-person move. |
| `Si j'avais déménagé à Toulouse en 2021, j'aurais pris le train.` | No personal candidate for the hypothetical move. |
| `Je joue de la guitare depuis 2021.` | If a sourced proposal appears, choose **Ne pas retenir** and verify **Écarté**. |

A manual V0.14.1 smoke test observed these outcomes for inputs of these kinds. The automated [contextual tests](../tests/test_v014_autobiographie.py) verify the contract with simulated generation. Exact wording and model behavior can vary between runs.

## Run a model-free demo

After installing the Python dependencies, run the simulated review workflow. It uses its own temporary SQLite database and prints fictional source evidence, a later recall, and `revoked_after_source_edit: true`.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.simulate_memory_review
```

## Measure local generation

The [generation script](../scripts/benchmark_local.py) sends one fixed fictional prompt directly to the standard local Ollama server on `127.0.0.1:11434`. Start Ollama with cloud access disabled, install `ministral-3:8b`, and check `ollama ps` for the model’s residency before running the script.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 scripts/benchmark_local.py
```

| Single unloaded-model run | Observed value |
| --- | ---: |
| End-to-end client latency | 17.381 s |
| Model loading | 11.970 s |
| Generated tokens | 114 |
| Generation throughput | 26.879 tokens/s |

Windows laptop with an RTX 4060 Laptop GPU (8 GB VRAM), Ollama 0.40.19 and `ministral-3:8b` (`Q4_K_M`). The script used a 4,096-token context and a 128-token output cap. The Ollama model list showed it was unloaded before the request. This is one generation sample. The app’s chat and extraction use different context budgets. Warm-run latency and peak VRAM were not measured. Repeated prompts can benefit from caching.


## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No model in the selector | Confirm `ollama list` contains `ministral-3:8b` exactly. Check that Ollama is on `PATH` and supports the status and model metadata the launcher needs. Click **Actualiser** after startup. |
| Ollama rejects an extraction or a card never appears | Read the status in **Mémoire personnelle**. A truncated, invalid, or unsupported structured response can stop the job. Use **Réessayer l’analyse** when offered. Check the `ollama-local.log` alongside the temporary database for startup issues. |
| The chat will not start | Use `http://127.0.0.1:8765` exactly. Close another Double Numérique instance if it is using the port. Use `--no-browser` if you want to open the address yourself. |
| SQLite rejects FTS5 or secure-delete | Check `python -c "import sqlite3; print(sqlite3.sqlite_version)"` in the same environment. Use a Python 3.13 distribution with SQLite 3.42+ and FTS5 enabled. |
| The launcher requests migration | Use a fresh `$demoDb` for the demo. To migrate an existing database, follow the [private backup and copy procedure](guide-fr.md#migrer-une-copie-de-lancienne-base-windows). |

## Record a portfolio GIF

Start with a fresh demo database. Capture the chat pane only, from submitting the fictional Lyon message through opening its source link after confirmation. Review the finished recording for account names, local paths, notifications, and unrelated conversations before saving it in [`assets/`](../assets/README.md).
