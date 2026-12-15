# Vysion

Vysion is a privacy-first local LLM assistant with source-grounded, versioned personal memory.

**[Watch the 24-second demo](https://drive.google.com/file/d/1-KGS1_VLtxNrVxAgMLKksRTd1mb1bMGF/view)**

[Quick start](#quick-start) · [Fictional demo](docs/demo.md) · [Architecture](docs/architecture.md) · [Privacy](docs/privacy.md) · [Tests](#tests) · [Français](README.fr.md)

## What it does

Chat with an Ollama model in a local browser UI. In the opt-in memory workflow, you choose when to analyze a message, review the exact quote behind each proposed memory, and decide what the assistant can recall across conversations and restarts. Confirmed memories live in SQLite and link back to the original message. The interface and example conversations are in French.

The [written walkthrough](docs/demo.md) walks through the actual interface, from an example move to Lyon through confirmation, recall and retraction.

## Why this is more than an LLM wrapper

- **Evidence before approval.** The model proposes structured JSON. Python validates the schema, checks that the quote occurs exactly once in the target user message, and derives its offsets and date precision from the source. A valid candidate stays pending until you confirm it.
- **Versioned records.** The memory store distinguishes an actual change over time, a retroactive correction, and an unresolved contradiction. It keeps declared dates separate from message and storage timestamps. A year stays a year.
- **Recall with provenance.** Retrieval uses verified, approved assertions. It includes a compact profile when it fits and uses SQLite FTS5 for larger profiles. Retraction removes affected records and known dependent replies from future model context. Source links show what the application supplied to the model. The generated answer can still be wrong.

```mermaid
flowchart LR
    UI["Browser UI · frontend/"] <--> API["Local FastAPI · app/local_web.py"]
    API --> Chat["Conversation service · app/conversation/service.py"]
    Chat <--> Ollama["Loopback Ollama · app/local_ollama.py"]
    Chat --> DB[("SQLite · conversations, memory and lineage")]
    API -->|Analyze one queued message| Worker["Extraction and validation · app/memory/worker.py"]
    Worker <--> Ollama
    Worker --> DB
    API -->|Review decision| Memory["Review and recall · app/memory/contextual_memory.py"]
    Memory <--> DB
    Memory -->|Verified assertions via compact profile or FTS5| Chat
```

## Quick start

From the repository root on Windows, use PowerShell with Python 3.13 on `PATH` and a build of SQLite with FTS5 and FTS5 secure-delete support. Install and start Ollama before pulling the model. The launcher requires Ollama to report its cloud status and model capabilities. See [Ollama installation and local configuration](https://docs.ollama.com/faq).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull ministral-3:8b
$demoDb = Join-Path ([System.IO.Path]::GetTempPath()) ('double-numerique-' + [guid]::NewGuid() + '/chat.sqlite3')
.\.venv\Scripts\python.exe -B -X utf8 -m app.local --db-path $demoDb --memory-proposals
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765), choose `ministral-3:8b`, and follow the [fictional demo](docs/demo.md). Keep `$demoDb` for the restart step. The server opens its own local Ollama process and uses the installed model. The [demo guide](docs/demo.md#troubleshooting) covers setup failures.

## Tests

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider
```

Windows reference run with Python 3.13: **575 passed, 25 strict xfailed**. The [test fixture](tests/conftest.py) uses temporary SQLite databases and blocks real HTTP transport. The [contextual memory suite](tests/test_v014_autobiographie.py) exercises evidence validation, confirmation, correction, and recall with a simulated Ollama. The 25 strict expected failures document limitations of the [older preference path](tests/test_v0131_stabilisation.py). The [GitHub Actions workflow](.github/workflows/tests.yml) is configured to run the suite on Windows and Ubuntu without downloading models.

## Evaluation and limits

A manual V0.14.1 smoke test with `ministral-3:8b` used fictional inputs. The move to Lyon in 2022 was proposed with a source, confirmed in SQLite, and recalled from another conversation and after restart. A third-person statement about Bordeaux and a hypothetical move to Toulouse yielded no personal candidate. A guitar-playing statement was proposed and rejected.

These observations cover a handful of examples. The confidence shown on a proposal is the model’s self-estimate. Extraction accuracy has yet to be measured on an annotated dataset. A separate [local generation run](docs/demo.md#measure-local-generation) recorded 17.381 s end to end for one request with the model initially unloaded. Free-form answers and recall phrasing remain model-dependent. The project uses no vector database or fine-tuning.

Next steps are to measure extraction precision, recall and false attribution on an annotated fictional dataset and repeat the generation measurements with controlled cold and warm runs.

## Privacy and licensing

The chat and its inference process bind to loopback. SQLite stores messages and memory records in plaintext. Keep demo databases, backups, logs and captures outside the repository. See the [storage and deletion details](docs/privacy.md).

Vysion is released under the [MIT License](LICENSE). Ollama and the models are obtained separately under their own terms.
