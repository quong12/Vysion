"""Parcours V0.7 sur bases temporaires, sans configuration globale ni réseau."""

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest

from app.conversation import service
from app.conversation.store import (
    add_message, create_conversation, get_messages, initialize_conversations,
)
from app.evaluation import extraction
from app.llm import ollama_client
from app.memory import database
from app.memory.candidates import get_candidates
from app.memory.jobs import PIPELINE_VERSION, get_jobs
from app.memory.worker import process_next_job
from scripts import simulate_conversation_extraction as demo


TEXT = "🦊 Je préfère le thé. Je préfère le thé."
QUOTE = "Je préfère le thé."
ANSWER = "Réponse fictive de la conversation."


def unexpected_call(*args, **kwargs):
    pytest.fail("Aucun accès implicite à Ollama, au stockage global ou au worker.")


@pytest.fixture(autouse=True)
def explicit_dependencies_only(monkeypatch):
    # Ces pièges restent actifs même si le worker capture les exceptions usuelles.
    for module in (service, extraction, ollama_client):
        monkeypatch.setattr(module, "generate_response", unexpected_call)
    configured = database.DB_PATH
    original_connect = sqlite3.connect

    def guarded_connect(path, *args, **kwargs):
        if str(path) == str(configured) or str(path).startswith(configured.as_uri()):
            unexpected_call()
        return original_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    yield
    assert database.DB_PATH == configured
    assert not configured.exists()


@pytest.fixture
def sandbox(tmp_path):
    path = tmp_path / "conversation.db"
    initialize_conversations(db_path=path, enable_extraction=True)
    return path, create_conversation(db_path=path)


def send(sandbox, text=TEXT, responder=lambda *_: ANSWER):
    path, conversation_id = sandbox
    return service.send_message(
        conversation_id, text, "conversation-fictive", db_path=path, responder=responder,
    )


def process(path, responder=lambda *_: json.dumps({"quotes": [QUOTE, QUOTE, "Inventé."]})):
    return process_next_job(db_path=path, model="extracteur-fictif", responder=responder)


def execute(path, sql, parameters=()):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        return conn.execute(sql, parameters).fetchall()


def test_full_conversation_then_explicit_extraction_with_provenance(sandbox):
    path, conversation_id = sandbox

    def reply(messages, model):
        assert model == "conversation-fictive"
        assert messages == [
            {"role": "system", "content": service.SYSTEM_PROMPT},
            {"role": "user", "content": TEXT},
        ]
        # Une autre connexion voit déjà le message et son job avant la réponse.
        [source] = get_messages(conversation_id, db_path=path)
        [job] = get_jobs(path)
        assert job["message_id"] == source["id"]
        assert job["conversation_id"] == conversation_id
        assert job["status"] == "pending" and job["attempts"] == 0
        assert get_candidates(path) == []
        return ANSWER

    assert send(sandbox, responder=reply) == ANSWER
    history = get_messages(conversation_id, db_path=path)
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert len(get_jobs(path)) == 1
    assert get_jobs(path)[0]["attempts"] == 0

    def extract(messages, model):
        assert model == "extracteur-fictif"
        assert messages == [
            {"role": "system", "content": extraction.EXTRACTION_PROMPT},
            {"role": "user", "content": TEXT},
        ]
        assert get_messages(conversation_id, db_path=path)[-1]["content"] == ANSWER
        return json.dumps({"quotes": [QUOTE, QUOTE, "Inventé."]})

    assert process(path, extract)["candidate_count"] == 1
    [candidate] = get_candidates(path)
    [job] = get_jobs(path)
    assert job["status"] == "done"
    assert candidate["job_id"] == job["id"]
    assert candidate["content"] == QUOTE
    assert candidate["source_message_id"] == history[0]["id"]
    assert candidate["source_conversation_id"] == conversation_id
    assert candidate["source_created_at"] == history[0]["created_at"]
    assert candidate["source_role"] == "user"
    assert candidate["source_content_sha256"] == hashlib.sha256(TEXT.encode("utf-8")).hexdigest()
    assert candidate["source_spans"] == [
        {"start": TEXT.index(QUOTE), "end": TEXT.index(QUOTE) + len(QUOTE)},
        {"start": TEXT.rindex(QUOTE), "end": TEXT.rindex(QUOTE) + len(QUOTE)},
    ]
    assert candidate["extractor_model"] == "extracteur-fictif"
    assert candidate["extractor_version"] == extraction.EXTRACTOR_VERSION
    assert candidate["pipeline_version"] == PIPELINE_VERSION == "0.6"
    assert candidate["status"] == "unverified"
    assert candidate["memory_type"] == "declaration"
    assert candidate["extracted_at"]
    assert execute(path, "SELECT COUNT(*) FROM memories") == [(0,)]
    assert process(path, unexpected_call) is None
    assert get_candidates(path) == [candidate]


def test_queue_disabled_by_default(tmp_path):
    path = tmp_path / "disabled.db"
    conversation_id = create_conversation(db_path=path)
    assert send((path, conversation_id)) == ANSWER
    assert execute(path, "SELECT name FROM sqlite_master WHERE name LIKE 'memory_extraction%' OR name = 'memory_candidates'") == []
    assert len(get_messages(conversation_id, db_path=path)) == 2


def test_opt_in_is_explicit_persistent_repeatable_and_does_not_backfill(tmp_path):
    path = tmp_path / "opt-in.db"
    conversation_id = create_conversation(db_path=path)
    send((path, conversation_id), "Message avant activation.")
    initialize_conversations(db_path=path, enable_extraction=True)
    assert get_jobs(path) == []
    send((path, conversation_id))
    before = get_jobs(path)
    initialize_conversations(db_path=path, enable_extraction=True)
    initialize_conversations(db_path=path)  # False ne désinstalle pas la file.
    assert get_jobs(path) == before
    send((path, conversation_id))
    assert len(get_jobs(path)) == 2
    assert [job["attempts"] for job in get_jobs(path)] == [0, 0]


def test_opt_in_without_path_is_rejected_before_access():
    with pytest.raises(ValueError, match="chemin explicite"):
        initialize_conversations(enable_extraction=True)


@pytest.mark.parametrize("value", [None, 1, "true", []])
def test_opt_in_requires_a_boolean_without_creating_storage(tmp_path, value):
    path = tmp_path / "invalid.db"
    with pytest.raises(ValueError, match="booléen"):
        initialize_conversations(db_path=path, enable_extraction=value)
    assert not path.exists()


@pytest.mark.parametrize("options", ["path_only", "responder_only", "invalid_responder"])
def test_explicit_send_never_falls_back_to_global_dependencies(sandbox, options):
    path, conversation_id = sandbox
    kwargs = {
        "path_only": {"db_path": path},
        "responder_only": {"responder": lambda *_: ANSWER},
        "invalid_responder": {"db_path": path, "responder": False},
    }[options]
    with pytest.raises(ValueError, match="parcours explicite"):
        service.send_message(conversation_id, TEXT, "modèle", **kwargs)
    assert get_messages(conversation_id, db_path=path) == []
    assert get_jobs(path) == []


def test_explicit_send_does_not_create_a_missing_database(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        service.send_message(1, TEXT, "modèle", db_path=path, responder=unexpected_call)
    assert not path.exists()


@pytest.mark.parametrize("text,model", [(" ", "modèle"), (None, "modèle"), (TEXT, ""), (TEXT, None)])
def test_invalid_input_creates_neither_message_nor_job(sandbox, text, model):
    path, conversation_id = sandbox
    with pytest.raises(ValueError):
        service.send_message(conversation_id, text, model, db_path=path, responder=unexpected_call)
    assert get_jobs(path) == []
    assert get_messages(conversation_id, db_path=path) == []


@pytest.mark.parametrize("answer", [None, "", "  ", 42])
def test_invalid_answer_keeps_user_and_pending_job_without_assistant(sandbox, answer):
    path, conversation_id = sandbox
    with pytest.raises(ValueError, match="Réponse IA"):
        send(sandbox, responder=lambda *_: answer)
    assert [m["role"] for m in get_messages(conversation_id, db_path=path)] == ["user"]
    assert get_jobs(path)[0]["status"] == "pending"
    assert get_jobs(path)[0]["attempts"] == 0


def test_conversation_responder_failure_keeps_recoverable_job(sandbox):
    path, conversation_id = sandbox

    def unavailable(*_):
        raise RuntimeError("Conversation fictivement indisponible")

    with pytest.raises(RuntimeError):
        send(sandbox, responder=unavailable)
    assert len(get_messages(conversation_id, db_path=path)) == 1
    assert get_jobs(path)[0]["attempts"] == 0
    assert process(path)["status"] == "done"


@pytest.mark.parametrize("failure", ["timeout", "invalid_json"])
def test_extraction_failure_does_not_block_following_conversation_and_can_retry(sandbox, failure):
    path, conversation_id = sandbox
    assert send(sandbox) == ANSWER

    def broken(*_):
        if failure == "timeout":
            raise TimeoutError("Contenu fictif à ne pas journaliser")
        return "Contenu fictif à ne pas journaliser"

    assert process(path, broken)["status"] == "pending"
    assert get_jobs(path)[0]["last_error"] == "extraction_failed"
    assert get_candidates(path) == []
    assert send(sandbox, "La discussion continue.") == ANSWER
    assert [m["role"] for m in get_messages(conversation_id, db_path=path)] == ["user", "assistant"] * 2
    assert [job["attempts"] for job in get_jobs(path)] == [1, 0]
    # Réinitialiser simule la reprise par un nouvel appelant, sans remise à zéro.
    initialize_conversations(db_path=path, enable_extraction=True)
    assert process(path)["status"] == "done"
    assert get_jobs(path)[0]["attempts"] == 2
    assert get_jobs(path)[0]["last_error"] is None
    assert get_jobs(path)[1]["status"] == "pending"
    assert execute(path, "SELECT COUNT(*) FROM memories") == [(0,)]


def test_exhausted_extraction_does_not_block_new_conversation(sandbox):
    path, _ = sandbox
    send(sandbox)
    assert [process(path, lambda *_: "bad JSON")["status"] for _ in range(3)] == ["pending", "pending", "failed"]
    assert send(sandbox) == ANSWER
    assert process(path)["status"] == "done"
    assert [job["status"] for job in get_jobs(path)] == ["failed", "done"]


@pytest.mark.parametrize("mutation", ["content", "delete"])
def test_source_changed_during_explicit_extraction_cannot_create_candidate(sandbox, mutation):
    path, conversation_id = sandbox
    send(sandbox)
    message_id = get_messages(conversation_id, db_path=path)[0]["id"]

    def changed(*_):
        if mutation == "delete":
            execute(path, "DELETE FROM conversation_messages WHERE id = ?", (message_id,))
        else:
            execute(path, "UPDATE conversation_messages SET content = 'Source modifiée.' WHERE id = ?", (message_id,))
        return json.dumps({"quotes": [QUOTE]})

    assert process(path, changed)["status"] == ("lost" if mutation == "delete" else "pending")
    assert get_candidates(path) == []
    assert get_messages(conversation_id, db_path=path)[-1]["content"] == ANSWER
    if mutation == "content":
        assert get_jobs(path)[0]["last_error"] == "source_changed"


def test_same_quote_in_two_messages_retains_distinct_provenance(sandbox):
    path, conversation_id = sandbox
    send(sandbox)
    send(sandbox)
    assert process(path)["candidate_count"] == 1
    assert process(path)["candidate_count"] == 1
    user_ids = {m["id"] for m in get_messages(conversation_id, db_path=path) if m["role"] == "user"}
    assert {c["source_message_id"] for c in get_candidates(path)} == user_ids
    assert process(path, unexpected_call) is None


def test_explicit_databases_remain_isolated_during_overlapping_responses(tmp_path):
    paths = [tmp_path / "first.db", tmp_path / "second.db"]
    sandboxes = []
    for path in paths:
        initialize_conversations(db_path=path, enable_extraction=True)
        sandboxes.append((path, create_conversation(db_path=path)))
    barrier = Barrier(2)

    def chat(index):
        def reply(messages, model):
            barrier.wait(timeout=10)
            assert messages[-1]["content"] == f"Source fictive {index}."
            return f"Réponse fictive {index}."
        return send(sandboxes[index], f"Source fictive {index}.", reply)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(chat, range(2))) == ["Réponse fictive 0.", "Réponse fictive 1."]
    for index, (path, conversation_id) in enumerate(sandboxes):
        assert [m["content"] for m in get_messages(conversation_id, db_path=path)] == [f"Source fictive {index}.", f"Réponse fictive {index}."]
        assert get_jobs(path)[0]["attempts"] == 0
        assert process(path, lambda messages, _: json.dumps({"quotes": [messages[-1]["content"]]}))["status"] == "done"
        assert get_candidates(path)[0]["content"] == f"Source fictive {index}."
    assert all(len(get_jobs(path)) == len(get_candidates(path)) == 1 for path in paths)


def test_candidate_and_other_conversation_never_enter_bounded_context(sandbox):
    path, conversation_id = sandbox
    send(sandbox)
    process(path)
    # Un marqueur réservé au candidat rend détectable son éventuelle injection.
    execute(path, "UPDATE memory_candidates SET content = 'MARQUEUR_CANDIDAT'")
    other_id = create_conversation(db_path=path)
    add_message(other_id, "user", "MARQUEUR_AUTRE_CONVERSATION", db_path=path)
    for i in range(25):
        add_message(conversation_id, "assistant", f"Historique fictif {i}", db_path=path)

    def reply(messages, model):
        history = get_messages(conversation_id, db_path=path)[-service.MAX_CONTEXT_MESSAGES:]
        assert messages == [{"role": "system", "content": service.SYSTEM_PROMPT}] + [
            {"role": m["role"], "content": m["content"]} for m in history
        ]
        assert len(messages) == service.MAX_CONTEXT_MESSAGES + 1
        assert "MARQUEUR" not in json.dumps(messages)
        return ANSWER

    assert send(sandbox, "Message récent.", reply) == ANSWER
    assert len(get_messages(conversation_id, db_path=path)) == 29


def test_atomic_message_and_enqueue_failure_roll_back_together(sandbox):
    path, conversation_id = sandbox
    execute(path, """
        CREATE TRIGGER reject_job BEFORE INSERT ON memory_extraction_jobs
        BEGIN SELECT RAISE(ABORT, 'Panne fictive du stockage'); END
    """)
    with pytest.raises(sqlite3.IntegrityError):
        send(sandbox, responder=unexpected_call)
    assert get_messages(conversation_id, db_path=path) == []
    assert get_jobs(path) == []


def test_invalid_conversation_cannot_enqueue_or_call_responder(sandbox):
    path, _ = sandbox
    with pytest.raises(sqlite3.IntegrityError):
        send((path, 99999), responder=unexpected_call)
    assert get_jobs(path) == []


def test_demo_uses_disposable_storage_and_reports_verified_outcome(monkeypatch, capsys):
    paths = []
    initialize = demo.initialize_conversations

    def capture_path(**kwargs):
        paths.append(Path(kwargs["db_path"]))
        return initialize(**kwargs)

    monkeypatch.setattr(demo, "initialize_conversations", capture_path)
    assert demo.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert paths and not paths[0].parent.exists()
    assert report["mode"] == "simulation" and report["version"] == "0.7"
    assert report["steps"] == ["message_and_job_committed", "conversation_response", "explicit_extraction_failure", "explicit_extraction_retry"]
    assert report["answer"] == demo.DEMO_ANSWER
    assert [m["role"] for m in report["messages"]] == ["user", "assistant"]
    assert report["jobs_before_processing"][0]["attempts"] == 0
    assert report["jobs_after_failure"][0]["last_error"] == "extraction_failed"
    assert [r["status"] for r in report["results"]] == ["pending", "done"]
    assert report["idle_result"] is None
    assert report["jobs"][0]["attempts"] == 2
    assert len(report["candidates"]) == 1
    assert report["candidates"][0]["status"] == "unverified"
    assert report["stored_memories"] == 0
