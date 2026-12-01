
import sqlite3

import pytest

from app.memory import database
from app.conversation.store import (
    create_conversation,
    add_message,
    get_messages,
)


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        database,
        "DB_PATH",
        tmp_path / "conversations_test.db"
    )


def test_conversation_history(isolated_db):
    conversation_id = create_conversation()

    add_message(
        conversation_id,
        "user",
        "Je préfère travailler seul."
    )

    add_message(
        conversation_id,
        "assistant",
        "Pourquoi préfères-tu travailler seul ?"
    )

    messages = get_messages(conversation_id)

    assert len(messages) == 2
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == "Je préfère travailler seul."
    assert messages[1]["role"] == "assistant"


def test_invalid_conversation(isolated_db):
    with pytest.raises(sqlite3.IntegrityError):
        add_message(
            999999,
            "user",
            "Message de test"
        )


def test_empty_message_rejected(isolated_db):
    conversation_id = create_conversation()

    with pytest.raises(ValueError):
        add_message(conversation_id, "user", "   ")
