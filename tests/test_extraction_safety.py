import json

import pytest

from app.evaluation import extraction


def inspect(message, quotes):
    return extraction.extract_declarations_with_report(
        message, 42, "modele-fictif",
        responder=lambda messages, model: json.dumps({"quotes": quotes}),
    )


def test_report_keeps_rejected_proposals_and_duplicates_visible():
    report = inspect("J'aime le thé.", ["J'aime le thé.", "J'aime le thé.", "Je vis à Oslo.", " "])
    assert report.proposed_quotes == ["J'aime le thé.", "J'aime le thé.", "Je vis à Oslo.", " "]
    assert report.rejected_quotes == ["Je vis à Oslo.", " "]
    assert len(report.candidates) == 1
    assert report.candidates[0]["status"] == "unverified"


def test_source_spans_preserve_unicode_and_all_occurrences():
    quote = "J'aime le thé."
    message = f"🦊 Mon ami dit : « {quote} » Moi aussi : {quote}"
    candidate = inspect(message, [quote]).candidates[0]
    spans = candidate["source_spans"]
    assert spans == [
        {"start": message.index(quote), "end": message.index(quote) + len(quote)},
        {"start": message.rindex(quote), "end": message.rindex(quote) + len(quote)},
    ]
    assert all(message[s["start"]:s["end"]] == quote for s in spans)
    assert candidate["content"] == quote
    assert candidate["source_message_id"] == 42
    assert candidate["extractor_model"] == "modele-fictif"
    assert candidate["extractor_version"] == extraction.EXTRACTOR_VERSION
    assert candidate["status"] == "unverified"


def test_scoring_tolerance_does_not_modify_source_validation():
    # Ajouter un point absent de la source est toujours rejeté.
    report = inspect("J'aime le thé", ["J'aime le thé."])
    assert report.candidates == []
    assert report.rejected_quotes == ["J'aime le thé."]
    # Retirer le point laisse un extrait exact, conservé tel quel.
    candidate = inspect("J'aime le thé.", ["J'aime le thé"]).candidates[0]
    assert candidate["content"] == "J'aime le thé"
    assert candidate["source_spans"] == [{"start": 0, "end": len("J'aime le thé")}]


def test_literal_attribution_is_not_claimed_as_verified():
    # Cette limite est intentionnellement exposée : le filtre textuel ne
    # sait pas encore résoudre le locuteur. Le benchmark signale cet échec.
    report = inspect("Mon ami dit : « J'adore les chats. »", ["J'adore les chats."])
    assert len(report.candidates) == 1
    assert report.candidates[0]["status"] == "unverified"


@pytest.mark.parametrize("output", [
    "pas du JSON", "[]", "null", "{}", '{"quotes": "citation"}',
    '{"quotes": [123]}', '{"quotes": [null]}',
    '{"quotes": [], "status": "supported"}',
])
def test_invalid_schema_is_an_error_not_a_successful_empty_extraction(output):
    with pytest.raises(ValueError):
        extraction.extract_declarations(
            "J'aime le thé.", 42, "modele-fictif",
            responder=lambda messages, model: output,
        )


@pytest.mark.parametrize("source_id", [True, False, 0, -1, 1.5, "42"])
def test_invalid_source_id_does_not_call_model(source_id):
    def unexpected_call(*args):
        pytest.fail("Le modèle ne doit pas être appelé avec une source invalide.")

    with pytest.raises(ValueError, match="Identifiant"):
        extraction.extract_declarations("J'aime le thé.", source_id, "test", unexpected_call)


def test_default_model_call_still_requests_schema_and_temperature_zero(monkeypatch):
    def fake_response(messages, model, **options):
        assert messages[-1] == {"role": "user", "content": "J'aime le thé."}
        assert model == "modele-fictif"
        assert options == {"response_format": extraction.EXTRACTION_SCHEMA, "temperature": 0}
        return json.dumps({"quotes": ["J'aime le thé."]})

    monkeypatch.setattr(extraction, "generate_response", fake_response)
    result = extraction.extract_declarations("J'aime le thé.", 42, "modele-fictif")
    assert result[0]["content"] == "J'aime le thé."
