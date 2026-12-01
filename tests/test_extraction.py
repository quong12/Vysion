
import json
import pytest

from app.evaluation.extraction import extract_declarations


def test_extracts_real_memory():

    def fake_model(messages, model):
        assert model == "modele-test"

        return json.dumps({
            "quotes": [
                "Mon animal préféré est le renard."
            ]
        })

    result = extract_declarations(
        user_text="Mon animal préféré est le renard.",
        source_message_id=42,
        model="modele-test",
        responder=fake_model,
    )

    assert len(result) == 1
    assert result[0]["content"] == (
        "Mon animal préféré est le renard."
    )
    assert result[0]["source_message_id"] == 42
    assert result[0]["status"] == "unverified"


def test_rejects_invented_memory():

    def hallucinating_model(messages, model):
        return json.dumps({
            "quotes": [
                "Mon animal préféré est le raton laveur."
            ]
        })

    result = extract_declarations(
        user_text="Mon animal préféré est le renard.",
        source_message_id=43,
        model="modele-test",
        responder=hallucinating_model,
    )

    assert result == []


def test_no_personal_memory():

    def fake_model(messages, model):
        return json.dumps({"quotes": []})

    result = extract_declarations(
        user_text="Explique-moi le boson de Higgs.",
        source_message_id=44,
        model="modele-test",
        responder=fake_model,
    )

    assert result == []


def test_invalid_model_output():

    def broken_model(messages, model):
        return "Je pense que tu aimes les renards."

    with pytest.raises(ValueError):
        extract_declarations(
            user_text="Mon animal préféré est le renard.",
            source_message_id=45,
            model="modele-test",
            responder=broken_model,
        )
