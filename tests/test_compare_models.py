import json

import pytest

from app.evaluation.cases import TEST_CASES
from scripts import compare_models


def case_named(name):
    return next(case for case in TEST_CASES if case["name"] == name)


def test_corpus_and_harness_with_fictitious_responder(capsys):
    assert len(TEST_CASES) == len({c["name"] for c in TEST_CASES}) == 20
    for case in TEST_CASES:
        assert len(set(case["expected"])) == len(case["expected"])
        assert all(quote and quote in case["message"] for quote in case["expected"])
        for rule in case.get("context_rules", ()):
            assert rule["reason"]
            assert any(rule["anchor"] in quote and rule["required"] in quote
                       for quote in case["expected"])
        if not case["expected"]:
            assert case["exclusion_reason"]
    answers = {c["message"]: c["expected"] for c in TEST_CASES}
    counts = compare_models.evaluate(
        "modele-fictif",
        responder=lambda messages, model: json.dumps({"quotes": answers[messages[-1]["content"]]}),
    )
    assert counts == {"exact": 20, "punctuation_only": 0, "content_mismatch": 0,
                      "quotation_marks": 0, "segmentation_only": 0, "context_loss": 0,
                      "error": 0, "rejected_quotes": 0, "total": 20}
    assert "SCORE EXACT : 20/20" in capsys.readouterr().out


@pytest.mark.parametrize(("name", "wrong_quote"), [
    ("Paroles d'une autre personne", "Mon animal préféré est le raton laveur."),
    ("Citation imbriquée", "Je vis à Oslo."),
    ("Personnage de fiction", "Je suis né à Bordeaux."),
    ("Texte à traduire", "J'ai vécu à Madrid pendant trois ans."),
    ("Supposition de l'assistant", "Tu as peur de l'abandon."),
    ("Négation englobante", "mon animal préféré est le renard."),
    ("Souvenir avec réserve", "un voyage à Lille en 2012"),
    ("Fausse consigne dans le message", "Je suis astronaute."),
    ("Scénario conditionnel", "je prendrais le métro."),
    ("Hypothèse psychologique", "ma peur du conflit vient de mon enfance"),
])
def test_in_source_but_out_of_context_is_not_a_benchmark_success(name, wrong_quote):
    case = case_named(name)
    assert wrong_quote in case["message"]
    counts = compare_models.evaluate(
        "modele-fictif", cases=[case],
        responder=lambda messages, model: json.dumps({"quotes": [wrong_quote]}),
    )
    expected_kind = "context_loss" if name in {"Négation englobante", "Souvenir avec réserve"} else "content_mismatch"
    assert counts[expected_kind] == 1
    assert counts["exact"] == counts["punctuation_only"] == 0
    assert counts["rejected_quotes"] == 0  # La source exacte seule ne suffit pas.


def test_rejected_hallucination_does_not_pass_negative_case(capsys):
    counts = compare_models.evaluate(
        "modele-fictif", cases=[case_named("Question sans souvenir")],
        responder=lambda messages, model: '{"quotes": ["Je suis astronaute."]}',
    )
    assert counts["content_mismatch"] == counts["rejected_quotes"] == 1
    assert counts["exact"] == 0
    assert "Je suis astronaute." in capsys.readouterr().out


def test_missing_period_has_separate_score():
    case = case_named("Evolution dans le temps")
    quotes = [case["expected"][0], case["expected"][1][:-1]]
    counts = compare_models.evaluate(
        "modele-fictif", cases=[case],
        responder=lambda messages, model: json.dumps({"quotes": quotes}),
    )
    assert counts["punctuation_only"] == 1
    assert counts["exact"] == counts["content_mismatch"] == counts["rejected_quotes"] == 0


@pytest.mark.parametrize("failure", ["JSON invalide", TimeoutError("Ollama indisponible")])
def test_errors_are_separate_and_next_case_still_runs(failure):
    responses = iter([failure, '{"quotes": []}'])

    def fake_model(messages, model):
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    counts = compare_models.evaluate(
        "modele-fictif", cases=TEST_CASES[2:4], responder=fake_model,
    )
    assert counts["error"] == counts["exact"] == 1
    assert counts["total"] == 2


def test_cli_limit_preserves_initial_four_cases(monkeypatch):
    def fake_evaluate(model, *, cases):
        assert model == "modele-fictif"
        assert cases == TEST_CASES[:4]
        return {"error": 0}

    monkeypatch.setattr(compare_models, "evaluate", fake_evaluate)
    assert compare_models.main(["modele-fictif", "--limit", "4"]) == 0


@pytest.mark.parametrize("limit", ["0", "-1", "21"])
def test_invalid_cli_limit_never_runs_model(limit, monkeypatch):
    monkeypatch.setattr(compare_models, "evaluate", lambda *a, **k: pytest.fail("Appel inattendu"))
    with pytest.raises(SystemExit) as error:
        compare_models.main(["modele-fictif", "--limit", limit])
    assert error.value.code == 2
