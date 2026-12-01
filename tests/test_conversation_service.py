
import pytest

from app.memory import database
from app.conversation.store import (
    create_conversation,
    get_messages
)
from app.conversation import service


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        database,
        "DB_PATH",
        tmp_path / "test_service.db"
    )


def test_conversation_with_ai(isolated_db, monkeypatch):
    conversation_id = create_conversation()

    def fake_response(messages, model):
        assert model == "modele-test"
        assert messages[-1]["content"] == "Salut !"

        return "Salut ! Parle-moi de toi."

    monkeypatch.setattr(
        service,
        "generate_response",
        fake_response
    )

    answer = service.send_message(
        conversation_id,
        "Salut !",
        "modele-test"
    )

    assert answer == "Salut ! Parle-moi de toi."

    history = get_messages(conversation_id)

    assert len(history) == 2
    assert history[0]["role"] == "user"
    assert history[1]["role"] == "assistant"


def test_conversation_remembers_history(
    isolated_db, monkeypatch
):
    conversation_id = create_conversation()

    received_contexts = []

    def fake_response(messages, model):
        received_contexts.append(messages)
        return "Réponse fictive"

    monkeypatch.setattr(
        service,
        "generate_response",
        fake_response
    )

    service.send_message(
        conversation_id,
        "Je préfère travailler seul.",
        "modele-test"
    )

    service.send_message(
        conversation_id,
        "Tu te souviens de ma préférence ?",
        "modele-test"
    )

    second_context = received_contexts[1]

    assert any(
        m["content"] == "Je préfère travailler seul."
        for m in second_context
    )


def test_failed_ai_keeps_user_message(
    isolated_db, monkeypatch
):
    conversation_id = create_conversation()

    def failing_response(messages, model):
        raise RuntimeError("Ollama indisponible")

    monkeypatch.setattr(
        service,
        "generate_response",
        failing_response
    )

    with pytest.raises(RuntimeError):
        service.send_message(
            conversation_id,
            "Mon message important",
            "modele-test"
        )

    history = get_messages(conversation_id)

    assert len(history) == 1
    assert history[0]["role"] == "user"
