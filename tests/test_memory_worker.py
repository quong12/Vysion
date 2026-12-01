"""File et stockage transactionnels, exclusivement sur des données fictives."""

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from threading import Barrier

import pytest

from app.conversation.store import add_message, create_conversation
from app.evaluation.extraction import EXTRACTOR_VERSION
from app.memory import candidates, database, jobs, worker
from app.memory.candidates import complete_job, get_candidates
from app.memory.jobs import LostClaimError, claim_next_job, fail_job, get_jobs
from app.memory.preview import SourceChangedError, preview_message_extraction
from scripts import simulate_memory_jobs


TEXT = "🦊 Je préfère le thé. Je préfère le thé."
QUOTE = "Je préfère le thé."
MODEL = "modele-fictif"


def execute(path, statement, parameters=(), *, foreign_keys=True):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
        return conn.execute(statement, parameters).fetchall()


def fake_responder(messages, model):
    assert model == MODEL
    assert messages[-1] == {"role": "user", "content": TEXT}
    return json.dumps({"quotes": [QUOTE, QUOTE, "Citation inventée."]})


def unexpected_call(*args):
    pytest.fail("Aucun appel modèle attendu.")


@pytest.fixture
def queued_db():
    conversation_id = create_conversation()
    worker.initialize_worker(database.DB_PATH)
    message_id = add_message(conversation_id, "user", TEXT)
    add_message(conversation_id, "assistant", "Réponse fictive.")
    return database.DB_PATH, conversation_id, message_id


@pytest.fixture
def clock(monkeypatch):
    value = [10000.0]
    monkeypatch.setattr(jobs, "time", lambda: value[0])
    return value


def run_one(stored, responder=fake_responder, **options):
    return worker.process_next_job(db_path=stored[0], model=MODEL, responder=responder, **options)


def preview(stored, responder=fake_responder):
    path, conversation_id, message_id = stored
    return preview_message_extraction(
        db_path=path, conversation_id=conversation_id, source_message_id=message_id,
        model=MODEL, responder=responder,
    )


def test_worker_persists_unverified_candidates_separately_and_is_idempotent(queued_db):
    path, conversation_id, message_id = queued_db
    result = run_one(queued_db)
    assert result == {"job_id": 1, "status": "done", "candidate_count": 1}
    assert run_one(queued_db, unexpected_call) is None
    [candidate] = get_candidates(path)
    assert candidate["content"] == QUOTE
    assert candidate["status"] == "unverified"
    assert candidate["memory_type"] == "declaration"
    assert candidate["source_message_id"] == message_id
    assert candidate["source_conversation_id"] == conversation_id
    assert candidate["source_role"] == "user"
    assert candidate["extractor_model"] == MODEL
    assert candidate["extractor_version"] == EXTRACTOR_VERSION
    assert candidate["pipeline_version"] == jobs.PIPELINE_VERSION
    assert candidate["source_content_sha256"] == hashlib.sha256(TEXT.encode("utf-8")).hexdigest()
    assert candidate["source_spans"] == [
        {"start": TEXT.index(QUOTE), "end": TEXT.index(QUOTE) + len(QUOTE)},
        {"start": TEXT.rindex(QUOTE), "end": TEXT.rindex(QUOTE) + len(QUOTE)},
    ]
    assert candidate["extracted_at"]
    assert candidate["source_created_at"]
    [job] = get_jobs(path)
    assert job["attempts"] == 1
    assert job["claim_token"] is job["lease_expires_at"] is job["last_error"] is None
    assert execute(path, "SELECT COUNT(*) FROM memories") == [(0,)]
    assert execute(path, "SELECT COUNT(*) FROM conversation_messages") == [(2,)]


@pytest.mark.parametrize("quotes", [[], ["Citation inventée."]])
def test_valid_empty_extraction_finishes_without_candidate(queued_db, quotes):
    result = run_one(queued_db, lambda *_: json.dumps({"quotes": quotes}))
    assert result["status"] == "done"
    assert result["candidate_count"] == 0
    assert get_candidates(queued_db[0]) == []


def test_same_quote_from_distinct_messages_keeps_both_sources(queued_db):
    path, conversation_id, message_id = queued_db
    second_id = add_message(conversation_id, "user", TEXT)
    results = worker.process_pending_jobs(db_path=path, model=MODEL, responder=fake_responder)
    assert [result["status"] for result in results] == ["done", "done"]
    assert {row["source_message_id"] for row in get_candidates(path)} == {message_id, second_id}


def test_database_deduplicates_repeated_candidate_even_if_report_contains_duplicates(queued_db):
    path = queued_db[0]
    claim = claim_next_job(path, model=MODEL)
    report = preview(queued_db)
    report["candidates"] *= 2
    assert complete_job(path, claim, report) == 1
    assert len(get_candidates(path)) == 1
    with pytest.raises(LostClaimError):
        complete_job(path, claim, report)


def test_candidate_table_rejects_promotion(queued_db):
    run_one(queued_db)
    with pytest.raises(sqlite3.IntegrityError):
        execute(queued_db[0], "UPDATE memory_candidates SET status = 'supported'")
    assert get_candidates(queued_db[0])[0]["status"] == "unverified"


@pytest.mark.parametrize("bad_output", ["pas du JSON", '{"quotes": [123]}', '{"quotes": [], "status": "supported"}'])
def test_invalid_output_has_limited_retries_and_never_becomes_empty_success(queued_db, bad_output):
    calls = []

    def failing_responder(*args):
        calls.append(1)
        return bad_output

    results = worker.process_pending_jobs(db_path=queued_db[0], model=MODEL, responder=failing_responder)
    assert [item["status"] for item in results] == ["pending", "pending", "failed"]
    assert len(calls) == 3
    [job] = get_jobs(queued_db[0])
    assert job["attempts"] == job["max_attempts"] == 3
    assert job["last_error"] == "extraction_failed"
    assert get_candidates(queued_db[0]) == []
    assert run_one(queued_db, unexpected_call) is None


def test_transient_failure_survives_reinitialization_and_then_succeeds(queued_db):
    path = queued_db[0]

    def timeout(*args):
        raise TimeoutError("Texte sensible fictif qui ne doit pas être journalisé")

    assert run_one(queued_db, timeout)["status"] == "pending"
    assert get_jobs(path)[0]["last_error"] == "extraction_failed"
    worker.initialize_worker(path)
    assert get_jobs(path)[0]["attempts"] == 1
    assert run_one(queued_db)["status"] == "done"
    assert get_jobs(path)[0]["attempts"] == 2
    assert get_jobs(path)[0]["last_error"] is None


def test_batch_limit_counts_attempts_and_does_not_loop_forever(queued_db):
    results = worker.process_pending_jobs(
        db_path=queued_db[0], model=MODEL, responder=lambda *_: "bad JSON", limit=2,
    )
    assert len(results) == 2
    assert get_jobs(queued_db[0])[0]["status"] == "pending"
    assert get_jobs(queued_db[0])[0]["attempts"] == 2


@pytest.mark.parametrize("count", [1, 8])
def test_concurrent_claims_are_atomic(queued_db, count):
    path, conversation_id, _ = queued_db
    for _ in range(count - 1):
        add_message(conversation_id, "user", TEXT)
    barrier = Barrier(8)

    def claim_once(_):
        barrier.wait(timeout=10)
        return claim_next_job(path, model=MODEL)

    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = [claim for claim in pool.map(claim_once, range(8)) if claim is not None]
    assert len(claims) == count
    assert len({claim.id for claim in claims}) == count
    assert all(job["attempts"] == 1 for job in get_jobs(path))


def test_expired_claim_can_be_reclaimed_but_stale_worker_cannot_write_or_fail(queued_db, clock):
    path = queued_db[0]
    old = claim_next_job(path, model=MODEL, lease_seconds=10)
    report = preview(queued_db)
    assert claim_next_job(path, model=MODEL) is None
    clock[0] += 10
    current = claim_next_job(path, model=MODEL)
    assert current.id == old.id
    assert current.attempts == 2
    assert current.claim_token != old.claim_token
    with pytest.raises(LostClaimError):
        complete_job(path, old, report)
    with pytest.raises(LostClaimError):
        fail_job(path, old, error_code="extraction_failed")
    assert get_jobs(path)[0]["claim_token"] == current.claim_token
    assert complete_job(path, current, report) == 1


def test_expired_unreclaimed_worker_also_cannot_commit(queued_db, clock):
    path = queued_db[0]
    claim = claim_next_job(path, model=MODEL, lease_seconds=10)
    report = preview(queued_db)
    clock[0] += 10
    with pytest.raises(LostClaimError):
        complete_job(path, claim, report)
    assert get_candidates(path) == []


def test_lease_expiring_during_insertion_rolls_back(queued_db, clock, monkeypatch):
    path = queued_db[0]
    claim = claim_next_job(path, model=MODEL, lease_seconds=10)
    report = preview(queued_db)
    original = candidates._candidate_values

    def delayed_values(*args):
        values = original(*args)
        clock[0] += 10
        return values

    monkeypatch.setattr(candidates, "_candidate_values", delayed_values)
    with pytest.raises(LostClaimError):
        complete_job(path, claim, report)
    assert get_candidates(path) == []
    assert get_jobs(path)[0]["status"] == "running"


def test_repeated_crashes_exhaust_persisted_attempt_budget(queued_db, clock):
    path = queued_db[0]
    for attempt in range(1, 4):
        claim = claim_next_job(path, model=MODEL, lease_seconds=10)
        assert claim.attempts == attempt
        clock[0] += 10
        worker.initialize_worker(path)
    assert claim_next_job(path, model=MODEL) is None
    [job] = get_jobs(path)
    assert job["status"] == "failed"
    assert job["attempts"] == 3
    assert job["last_error"] == "lease_expired"


def test_process_interruption_leaves_a_recoverable_claim(queued_db, clock):
    def interrupted(*args):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_one(queued_db, interrupted, lease_seconds=10)
    assert get_jobs(queued_db[0])[0]["status"] == "running"
    clock[0] += 10
    assert run_one(queued_db)["status"] == "done"


def test_retry_does_not_silently_switch_model_or_extractor_version(queued_db, monkeypatch):
    path = queued_db[0]
    claim = claim_next_job(path, model=MODEL)
    fail_job(path, claim, error_code="extraction_failed")
    assert claim_next_job(path, model="autre-modele") is None
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "EXTRACTOR_VERSION", "future-version")
        assert claim_next_job(path, model=MODEL) is None
    assert claim_next_job(path, model=MODEL).attempts == 2


def test_unknown_pipeline_is_not_claimed(queued_db):
    execute(queued_db[0], "UPDATE memory_extraction_jobs SET pipeline_version = 'future'")
    assert run_one(queued_db, unexpected_call) is None


@pytest.mark.parametrize(("field", "value"), [
    ("content", "Je préfère le café."), ("role", "assistant"),
    ("created_at", "2000-01-01T00:00:00+00:00"), ("conversation_id", 999999),
])
@pytest.mark.parametrize("quotes", [[QUOTE], []])
def test_source_change_after_preview_is_rejected_in_commit_transaction(queued_db, field, value, quotes):
    path, _, message_id = queued_db
    claim = claim_next_job(path, model=MODEL)
    report = preview(queued_db, lambda *_: json.dumps({"quotes": quotes}))
    execute(path, f"UPDATE conversation_messages SET {field} = ? WHERE id = ?", (value, message_id), foreign_keys=False)
    with pytest.raises(SourceChangedError):
        complete_job(path, claim, report)
    assert get_candidates(path) == []
    assert get_jobs(path)[0]["status"] == "running"


@pytest.mark.parametrize("table", ["conversation_messages", "conversations"])
def test_disappearing_source_or_parent_after_preview_is_rejected(queued_db, table):
    path, conversation_id, message_id = queued_db
    claim = claim_next_job(path, model=MODEL)
    report = preview(queued_db)
    identifier = message_id if table == "conversation_messages" else conversation_id
    execute(path, f"DELETE FROM {table} WHERE id = ?", (identifier,), foreign_keys=False)
    with pytest.raises(SourceChangedError):
        complete_job(path, claim, report)
    assert get_candidates(path) == []


def test_valid_other_source_cannot_be_substituted_for_claim(queued_db):
    path, conversation_id, _ = queued_db
    second_id = add_message(conversation_id, "user", TEXT)
    claim = claim_next_job(path, model=MODEL)
    report = preview((path, conversation_id, second_id))
    with pytest.raises(SourceChangedError):
        complete_job(path, claim, report)
    assert get_candidates(path) == []


@pytest.mark.parametrize("problem", ["assistant", "conversation", "orphan", "missing"])
def test_invalid_source_is_rejected_without_calling_model(queued_db, problem):
    path, conversation_id, message_id = queued_db
    if problem == "assistant":
        execute(path, "UPDATE conversation_messages SET role = 'assistant' WHERE id = ?", (message_id,))
    elif problem == "conversation":
        other_id = create_conversation()
        execute(path, "UPDATE memory_extraction_jobs SET conversation_id = ?", (other_id,))
    elif problem == "orphan":
        execute(path, "DELETE FROM conversations WHERE id = ?", (conversation_id,), foreign_keys=False)
    else:
        execute(path, "DELETE FROM conversation_messages WHERE id = ?", (message_id,), foreign_keys=False)
    assert run_one(queued_db, unexpected_call)["status"] == "pending"
    assert get_candidates(path) == []


def test_source_can_change_during_model_call_without_holding_write_lock(queued_db):
    path, _, message_id = queued_db

    def changing_responder(*args):
        execute(path, "UPDATE conversation_messages SET content = 'Autre déclaration fictive.' WHERE id = ?", (message_id,))
        return fake_responder(*args)

    assert run_one(queued_db, changing_responder)["status"] == "pending"
    assert get_jobs(path)[0]["last_error"] == "source_changed"
    assert get_candidates(path) == []
    assert run_one(queued_db, lambda *_: '{"quotes": ["Autre déclaration fictive."]}')["status"] == "done"
    assert get_candidates(path)[0]["content"] == "Autre déclaration fictive."


def test_deleted_job_during_model_call_returns_lost_without_recreation(queued_db):
    path, _, message_id = queued_db

    def deleting_responder(*args):
        execute(path, "DELETE FROM conversation_messages WHERE id = ?", (message_id,))
        return fake_responder(*args)

    assert run_one(queued_db, deleting_responder)["status"] == "lost"
    assert get_jobs(path) == get_candidates(path) == []


@pytest.mark.parametrize(("key", "value"), [
    ("content", "Citation inventée."), ("source_spans", [{"start": 0, "end": 1}]),
    ("source_message_id", 999999), ("source_conversation_id", 999999),
    ("source_role", "assistant"), ("source_content_sha256", "faux-hash"),
    ("extractor_model", "autre-modele"), ("extractor_version", "future"),
    ("status", "supported"), ("memory_type", "hypothesis"),
])
def test_invalid_candidate_rolls_back_entire_batch(queued_db, key, value):
    path = queued_db[0]
    claim = claim_next_job(path, model=MODEL)
    report = preview(queued_db)
    second = deepcopy(report["candidates"][0])
    second[key] = value
    report["candidates"].append(second)
    with pytest.raises(ValueError):
        complete_job(path, claim, report)
    assert get_candidates(path) == []
    assert get_jobs(path)[0]["status"] == "running"


def test_database_failure_rolls_back_candidates_and_done_transition(queued_db):
    path = queued_db[0]
    execute(path, """
        CREATE TRIGGER reject_job_completion BEFORE UPDATE OF status ON memory_extraction_jobs
        WHEN NEW.status = 'done'
        BEGIN SELECT RAISE(ABORT, 'simulated failure'); END
    """)
    assert run_one(queued_db)["status"] == "pending"
    assert get_candidates(path) == []
    execute(path, "DROP TRIGGER reject_job_completion")
    assert run_one(queued_db)["status"] == "done"
    assert len(get_candidates(path)) == 1


@pytest.mark.parametrize("change", ["content", "role", "created_at", "conversation_id", "delete"])
def test_changed_or_deleted_source_invalidates_stored_candidates(queued_db, change):
    path, _, message_id = queued_db
    run_one(queued_db)
    if change == "delete":
        execute(path, "DELETE FROM conversation_messages WHERE id = ?", (message_id,))
        assert get_jobs(path) == []
    else:
        value = {"content": "Autre contenu", "role": "assistant", "created_at": "autre-date",
                 "conversation_id": create_conversation()}[change]
        execute(path, f"UPDATE conversation_messages SET {change} = ? WHERE id = ?", (value, message_id))
    assert get_candidates(path) == []


def test_noop_source_update_keeps_candidates(queued_db):
    run_one(queued_db)
    execute(queued_db[0], "UPDATE conversation_messages SET content = content")
    assert len(get_candidates(queued_db[0])) == 1


def test_migration_preserves_legacy_jobs_without_backfill_or_reset():
    conversation_id = create_conversation()
    path = database.DB_PATH
    identifiers = [add_message(conversation_id, "user", f"Déclaration fictive {i}.") for i in range(5)]
    execute(path, """
        CREATE TABLE memory_extraction_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL REFERENCES conversation_messages(id) ON DELETE CASCADE,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id),
            pipeline_version TEXT NOT NULL DEFAULT '0.6',
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(message_id, pipeline_version)
        )
    """)
    for i, status in enumerate(["pending", "running", "done", "failed"]):
        execute(path, "INSERT INTO memory_extraction_jobs (message_id, conversation_id, status, attempts) VALUES (?, ?, ?, ?)",
                (identifiers[i], conversation_id, status, i))
    before = execute(path, "SELECT * FROM memory_extraction_jobs ORDER BY id")
    worker.initialize_worker(path)
    worker.initialize_worker(path)
    assert execute(path, "SELECT id, message_id, conversation_id, pipeline_version, status, attempts, last_error, created_at FROM memory_extraction_jobs ORDER BY id") == before
    assert len(get_jobs(path)) == 4  # Le cinquième message n'est pas importé.
    assert all(job["max_attempts"] == 3 for job in get_jobs(path))
    with pytest.raises(sqlite3.IntegrityError):
        execute(path, "INSERT INTO memory_extraction_jobs (message_id, conversation_id) VALUES (?, ?)", (identifiers[0], conversation_id))
    first = claim_next_job(path, model=MODEL)
    assert first.message_id == identifiers[0]
    second = claim_next_job(path, model=MODEL)
    assert second.message_id == identifiers[1]
    assert second.attempts == 2  # Ancien 'running' sans bail récupéré.
    assert get_jobs(path)[2]["status"] == "done"
    assert get_jobs(path)[3]["status"] == "failed"
    add_message(conversation_id, "user", TEXT)
    assert len(get_jobs(path)) == 5


def test_enqueue_is_rolled_back_with_source_message(queued_db):
    path, conversation_id, _ = queued_db
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO conversation_messages (conversation_id, role, content, created_at) VALUES (?, 'user', 'Fictif', 'date')", (conversation_id,))
        assert conn.execute("SELECT COUNT(*) FROM memory_extraction_jobs").fetchone()[0] == 2
        conn.rollback()
    assert len(get_jobs(path)) == 1


@pytest.mark.parametrize("operation", [worker.initialize_worker, lambda p: claim_next_job(p, model=MODEL), get_candidates])
def test_missing_database_is_never_created(tmp_path, operation):
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        operation(missing)
    assert not missing.exists()


def test_empty_database_cannot_be_initialized_as_a_worker(tmp_path):
    path = tmp_path / "empty.db"
    with closing(sqlite3.connect(path)):
        pass
    with pytest.raises(ValueError, match="messages"):
        worker.initialize_worker(path)
    assert execute(path, "SELECT name FROM sqlite_master WHERE type = 'table'") == []


def test_missing_responder_rejected_before_claiming(queued_db):
    with pytest.raises(ValueError, match="responder"):
        run_one(queued_db, None)
    assert get_jobs(queued_db[0])[0]["attempts"] == 0


@pytest.mark.parametrize("duration", [0, -1, True, float("nan"), float("inf"), "10"])
def test_invalid_lease_does_not_consume_a_job(queued_db, duration):
    with pytest.raises(ValueError):
        claim_next_job(queued_db[0], model=MODEL, lease_seconds=duration)
    assert get_jobs(queued_db[0])[0]["attempts"] == 0


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_invalid_batch_limit_does_not_consume_a_job(queued_db, limit):
    with pytest.raises(ValueError):
        worker.process_pending_jobs(db_path=queued_db[0], model=MODEL, responder=unexpected_call, limit=limit)
    assert get_jobs(queued_db[0])[0]["attempts"] == 0


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_source_verification_and_insertion_hold_the_same_write_transaction(queued_db, monkeypatch, journal_mode):
    path, _, message_id = queued_db
    execute(path, f"PRAGMA journal_mode = {journal_mode}")
    original = candidates.verify_source_message
    checks = []

    def verify_with_competing_writer(conn, expected):
        source = original(conn, expected)
        # Une autre connexion tente de modifier la source précisément entre
        # sa vérification et l'insertion. Aucun sleep ni synchronisation fragile.
        with closing(sqlite3.connect(path, timeout=0)) as other, other:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("UPDATE conversation_messages SET content = 'Source modifiée' WHERE id = ?", (message_id,))
        checks.append(1)
        return source

    monkeypatch.setattr(candidates, "verify_source_message", verify_with_competing_writer)
    assert run_one(queued_db)["status"] == "done"
    assert checks == [1]
    assert len(get_candidates(path)) == 1
    execute(path, "UPDATE conversation_messages SET content = 'Source modifiée' WHERE id = ?", (message_id,))
    assert get_candidates(path) == []


def test_worker_losing_lease_does_not_overwrite_new_workers_success(queued_db, clock):
    def slow_responder(*args):
        clock[0] += 10
        assert run_one(queued_db)["status"] == "done"
        return fake_responder(*args)

    assert run_one(queued_db, slow_responder, lease_seconds=10)["status"] == "lost"
    assert get_jobs(queued_db[0])[0]["status"] == "done"
    assert get_jobs(queued_db[0])[0]["attempts"] == 2
    assert len(get_candidates(queued_db[0])) == 1


def test_queue_demo_uses_temporary_database_and_restores_configuration(capsys):
    configured = database.DB_PATH
    assert simulate_memory_jobs.main() == 0
    assert database.DB_PATH == configured
    assert not configured.exists()
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "simulation"
    assert [result["status"] for result in report["results"]] == ["pending", "done"]
    assert report["jobs"][0]["attempts"] == 2
    assert len(report["candidates"]) == 1
    assert report["candidates"][0]["status"] == "unverified"
    assert report["stored_memories"] == 0
