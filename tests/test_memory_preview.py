import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from app.conversation.store import add_message, create_conversation
from app.memory import database
from app.memory.preview import SourceChangedError, preview_message_extraction
from scripts import simulate_memory


TEXT = "🦊 Je préfère le thé."
QUOTE = "Je préfère le thé."


@pytest.fixture
def stored_message():
    # DB_PATH est isolé pour chaque test par conftest.py.
    conversation_id = create_conversation()
    message_id = add_message(conversation_id, "user", TEXT)
    database.add_memory("Souvenir fictif déjà présent", "test")
    return database.DB_PATH, conversation_id, message_id


def fake_responder(messages, model):
    assert model == "modele-fictif"
    assert messages[-1] == {"role": "user", "content": TEXT}
    return json.dumps({"quotes": [QUOTE]})


def unexpected_call(*args, **kwargs):
    pytest.fail("Le modèle ne doit pas être appelé pour une source invalide.")


def preview(stored, responder=fake_responder):
    path, conversation_id, message_id = stored
    return preview_message_extraction(
        db_path=path, conversation_id=conversation_id,
        source_message_id=message_id, model="modele-fictif", responder=responder,
    )


def test_preview_anchors_candidates_to_stored_source_without_writing(stored_message):
    path, conversation_id, message_id = stored_message
    before = path.read_bytes()
    report = preview(stored_message)
    assert path.read_bytes() == before
    assert report["mode"] == "simulation"
    assert report["source"]["content"] == TEXT
    assert report["source"]["role"] == "user"
    assert report["proposed_quotes"] == [QUOTE]
    assert report["rejected_quotes"] == []
    digest = hashlib.sha256(TEXT.encode("utf-8")).hexdigest()
    assert report["source"]["content_sha256"] == digest
    candidate = report["candidates"][0]
    assert candidate["source_message_id"] == message_id
    assert candidate["source_conversation_id"] == conversation_id
    assert candidate["source_role"] == "user"
    assert candidate["source_created_at"] == report["source"]["created_at"]
    assert candidate["source_content_sha256"] == digest
    assert candidate["extracted_at"] == report["extracted_at"]
    assert candidate["extractor_model"] == "modele-fictif"
    assert candidate["status"] == "unverified"
    for span in candidate["source_spans"]:
        assert TEXT[span["start"]:span["end"]] == QUOTE


def test_assistant_message_is_rejected_before_extraction(stored_message):
    path, conversation_id, _ = stored_message
    assistant_id = add_message(conversation_id, "assistant", TEXT)
    with pytest.raises(ValueError, match="utilisateur"):
        preview((path, conversation_id, assistant_id), unexpected_call)


def test_wrong_conversation_is_rejected_before_extraction(stored_message):
    path, _, message_id = stored_message
    other_id = create_conversation()
    with pytest.raises(ValueError, match="conversation"):
        preview((path, other_id, message_id), unexpected_call)


def test_missing_message_is_rejected_before_extraction(stored_message):
    path, conversation_id, _ = stored_message
    with pytest.raises(LookupError, match="introuvable"):
        preview((path, conversation_id, 999999), unexpected_call)


def test_orphan_message_is_rejected_before_extraction(stored_message):
    path, conversation_id, _ = stored_message
    # Simule une base endommagée où la conversation parente a disparu.
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
    with pytest.raises(LookupError, match="introuvable"):
        preview(stored_message, unexpected_call)


@pytest.mark.parametrize("field", ["conversation_id", "source_message_id"])
@pytest.mark.parametrize("identifier", [True, 0, -1, 1.5, "1"])
def test_invalid_identifiers_are_rejected_before_opening_database(tmp_path, field, identifier):
    missing_db = tmp_path / "missing.db"
    identifiers = {"conversation_id": 1, "source_message_id": 1, field: identifier}
    with pytest.raises(ValueError, match="Identifiants"):
        preview_message_extraction(
            db_path=missing_db, model="modele-fictif", responder=unexpected_call, **identifiers,
        )
    assert not missing_db.exists()


def test_missing_database_is_never_created(tmp_path):
    missing_db = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        preview((missing_db, 1, 1), unexpected_call)
    assert not missing_db.exists()


def test_incompatible_database_is_not_initialized_or_migrated(tmp_path):
    path = tmp_path / "empty.db"
    with closing(sqlite3.connect(path)):
        pass
    before = path.read_bytes()
    with pytest.raises(sqlite3.OperationalError):
        preview((path, 1, 1), unexpected_call)
    assert path.read_bytes() == before


def test_responder_is_required_instead_of_implicitly_calling_ollama(stored_message):
    path, _, _ = stored_message
    before = path.read_bytes()
    with pytest.raises(ValueError, match="responder"):
        preview(stored_message, responder=None)
    assert path.read_bytes() == before


@pytest.mark.parametrize(("field", "value"), [
    ("content", "Je préfère le café."),
    ("role", "assistant"),
    ("created_at", "2000-01-01T00:00:00+00:00"),
    ("conversation_id", 999999),
])
def test_source_change_during_extraction_invalidates_entire_preview(stored_message, field, value):
    path, _, message_id = stored_message

    def changing_responder(messages, model):
        # Le nom de colonne vient uniquement de la liste fixe ci-dessus.
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(f"UPDATE conversation_messages SET {field} = ? WHERE id = ?", (value, message_id))
        return fake_responder(messages, model)

    with pytest.raises(SourceChangedError):
        preview(stored_message, changing_responder)


def test_deleted_source_invalidates_entire_preview(stored_message):
    path, _, message_id = stored_message

    def deleting_responder(messages, model):
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("DELETE FROM conversation_messages WHERE id = ?", (message_id,))
        return fake_responder(messages, model)

    with pytest.raises(SourceChangedError, match="indisponible"):
        preview(stored_message, deleting_responder)


@pytest.mark.parametrize("failure", ["JSON invalide", TimeoutError("Modèle indisponible")])
def test_failed_responder_preserves_database(stored_message, failure):
    path, _, _ = stored_message
    before = path.read_bytes()

    def failing_responder(messages, model):
        if isinstance(failure, Exception):
            raise failure
        return failure

    with pytest.raises(type(failure) if isinstance(failure, Exception) else ValueError):
        preview(stored_message, failing_responder)
    assert path.read_bytes() == before


def test_hallucinations_remain_visible_and_rejected(stored_message):
    report = preview(stored_message, lambda messages, model: '{"quotes": ["Je vis à Oslo."]}')
    assert report["candidates"] == []
    assert report["proposed_quotes"] == report["rejected_quotes"] == ["Je vis à Oslo."]


def test_repeated_preview_does_not_duplicate_messages_or_memories(stored_message):
    path, _, _ = stored_message
    before = path.read_bytes()
    preview(stored_message)
    preview(stored_message)
    assert path.read_bytes() == before
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0] == 1


def test_demo_uses_temporary_storage_and_restores_configuration(capsys):
    configured_db = database.DB_PATH
    assert simulate_memory.main() == 0
    assert database.DB_PATH == configured_db
    assert not configured_db.exists()
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "simulation"
    assert report["stored_memories"] == 0
    assert report["source"]["role"] == "user"
    assert report["candidates"][0]["content"] == simulate_memory.DEMO_TEXT
    assert report["candidates"][0]["status"] == "unverified"
