# Privacy and storage

Use Double Numérique as a single-user application on a trusted device. The launcher binds the browser server and its Ollama process to `127.0.0.1`, starts Ollama with `OLLAMA_NO_CLOUD=1`, and checks that Ollama reports cloud access disabled before using a model. The UI assets are served locally. Installing dependencies and downloading model weights require network access during setup.

## What stays on disk

- The SQLite database stores chat history, memory evidence, review decisions, and reply dependencies in plaintext. SQLite sidecar files and copies may also contain chat data. Use operating-system account permissions and device encryption when protection at rest is required.
- Without `--db-path`, the Windows launcher uses `%LOCALAPPDATA%/DoubleNumerique/mvp-chat.sqlite3`. The separate historical search API requires an explicit configured database. The fictional demo uses a new file under the system temporary directory. Temporary paths still persist on disk after exit.
- The launcher writes `ollama-local.log` next to the selected database and disables request debugging. Keep service logs, backups, and screenshots private. The network checks and fixed request header provide browser-side safeguards. Any local process with sufficient file or loopback access can still read data.

## Retraction and deletion

Retraction removes an assertion and its known dependencies from reuse in prompts. It preserves the original message in the transcript. Unlinked copies or paraphrases can remain. Deleting a conversation removes its rows and dependent evidence from the active database. SQLite secure deletion reduces recoverable traces in that database. Backups, logs, sidecar files, and storage media have their own retention behavior.

For a reviewable demo or screenshot, use the [fictional walkthrough](demo.md) with a fresh temporary database.
