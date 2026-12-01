
import pytest

from app.memory import database
from app.memory.jobs import initialize_jobs, get_jobs
from app.conversation.store import (
    initialize_conversations,
    create_conversation,
    add_message,
)


@pytest.fixture
def sandbox_db(tmp_path, monkeypatch):
    path = tmp_path / "memory_jobs_test.db"

    monkeypatch.setattr(database, "DB_PATH", path)

    initialize_conversations()
    initialize_jobs(path)

    return path


def test_user_message_creates_job(sandbox_db):
    conversation_id = create_conversation()

    message_id = add_message(
        conversation_id,
        "user",
        "Mon animal préféré est le renard."
    )

    jobs = get_jobs(sandbox_db)

    assert len(jobs) == 1
    assert jobs[0]["message_id"] == message_id
    assert jobs[0]["conversation_id"] == conversation_id
    assert jobs[0]["status"] == "pending"
    assert jobs[0]["attempts"] == 0


def test_assistant_message_creates_no_job(sandbox_db):
    conversation_id = create_conversation()

    add_message(
        conversation_id,
        "assistant",
        "Pourquoi aimes-tu les renards ?"
    )

    assert get_jobs(sandbox_db) == []


def test_two_user_messages_create_two_jobs(sandbox_db):
    conversation_id = create_conversation()

    add_message(
        conversation_id,
        "user",
        "J'adore les renards."
    )

    add_message(
        conversation_id,
        "assistant",
        "Depuis quand ?"
    )

    add_message(
        conversation_id,
        "user",
        "Depuis mon enfance."
    )

    jobs = get_jobs(sandbox_db)

    assert len(jobs) == 2
    assert jobs[0]["message_id"] != jobs[1]["message_id"]


def test_initialization_is_repeatable(sandbox_db):
    conversation_id = create_conversation()

    add_message(
        conversation_id,
        "user",
        "Je préfère travailler seul."
    )

    initialize_jobs(sandbox_db)
    initialize_jobs(sandbox_db)

    assert len(get_jobs(sandbox_db)) == 1


def test_missing_database_is_rejected(tmp_path):
    missing = tmp_path / "missing.db"

    with pytest.raises(FileNotFoundError):
        initialize_jobs(missing)

    assert not missing.exists()
