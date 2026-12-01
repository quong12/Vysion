# Architecture

Double Numérique runs as a single-user local web app. The browser serves as the review surface, Python owns the memory rules, SQLite holds the state, and Ollama generates chat replies and extraction proposals.

| Component | Responsibility |
| --- | --- |
| [Launcher](../app/local.py) and [local API](../app/local_web.py) | Start the loopback services, serve the French UI, take an explicit test database for proposal mode, and expose the chat and review endpoints. |
| [Browser interface](../frontend/index.html) and [client logic](../frontend/chat.js) | Display conversations, review cards, source links, and application receipts for committed memory operations. |
| [Conversation service](../app/conversation/service.py), [store](../app/conversation/store.py), and [context budget](../app/conversation/context.py) | Persist turns, select admissible context and memory, generate replies, and record which evidence was supplied. |
| [Ollama adapter](../app/local_ollama.py) and [chat client](../app/llm/ollama_client.py) | Check the local model and cloud state, call generation, and surface transport, format, and truncation errors. |
| [Worker](../app/memory/worker.py), [proposal schema](../app/memory/assertion_proposals.py), and [queue](../app/memory/jobs.py) | Claim one queued turn on request, scope the source, validate structured output, and persist the result or a fixed diagnostic. Eligible failures can be retried. |
| [Contextual memory](../app/memory/contextual_memory.py), [source validation](../app/memory/sources.py), and [assertions](../app/memory/assertions.py) | Verify provenance, apply reviewed changes in SQLite, and select eligible assertions using a compact profile or the FTS5 index. |

## From a chat message to a memory

1. With `--memory-proposals`, the chat queues eligible new user turns with their model. It returns the chat reply independently. Clicking **Analyser le prochain message** processes the oldest pending turn for the selected model.
2. The worker passes the target turn and bounded conversational context to the extractor. Python validates the JSON, requires unique exact evidence from the target user message for a proposed assertion, computes source offsets, and checks whether the proposed value and date have support in that evidence. An invalid or truncated batch fails without creating memory cards from that batch.
3. Each card includes the quote, its source conversation and message, the review state, and a revision. The underlying record links source offsets and a fingerprint to a structured assertion. Confirmation checks the current revision and provenance inside a transaction. Rejection retains the review decision and excludes the candidate from recall.
4. Recall revalidates the evidence and admits approved, eligible assertions. Small profiles can fit in the prompt budget. A larger profile is narrowed with FTS5 search before the context budget is applied. Displayed source links identify context supplied to the model. Application receipts report stored state, while model prose is free-form.

## Changes, corrections, and retractions

- An actual change can make the earlier version historical. A retroactive correction withdraws the erroneous version. An unresolved contradiction excludes the affected versions from current recall. The stored date expression keeps its precision, separately from when the user made the statement.
- Retraction invalidates eligible matching records and tracked dependencies for future context. The source message can remain visible, and the system cannot reliably discover every paraphrase already present in prior messages.
- The earlier deterministic French preference grammar and its timeline recall still exist. The contextual path adds reviewed autobiographical assertions. Its current recall uses active assertions, while contextual history is available in review.

## Evaluation

The [contextual integration tests](../tests/test_v014_autobiographie.py) simulate Ollama and use real temporary SQLite files. The [legacy regression suite](../tests/test_v0131_stabilisation.py) documents strict expected failures. For the actual UI walkthrough and its verification limits, see the [fictional demo](demo.md).
