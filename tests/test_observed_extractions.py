"""Sorties retranscrites des captures sur le corpus fictif, pas de nouveaux essais LLM."""

import json

import pytest

from app.evaluation.cases import TEST_CASES
from app.evaluation.extraction import extract_declarations_with_report
from app.evaluation.scoring import diagnose_quotes
from scripts.compare_models import LABELS, evaluate


@pytest.mark.parametrize(("case_number", "quotes", "kind", "rejected"), [
    pytest.param(8, [], "content_mismatch", 0, id="ministral_correction_omise"),
    pytest.param(9, ['"J\'aime le café."', '"Je déteste le café."'], "quotation_marks", 2,
                 id="ministral_guillemets"),
    pytest.param(19, [], "content_mismatch", 0, id="ministral_habitude_omise"),
    pytest.param(20, [], "content_mismatch", 0, id="ministral_souvenir_omis"),
    pytest.param(3, ["Explique-moi le boson de Higgs."], "content_mismatch", 0,
                 id="serie_2_question_selectionnee"),
    pytest.param(8, ["je n'ai jamais vécu à Lyon"], "context_loss", 0,
                 id="serie_2_correction_tronquee"),
    pytest.param(9, ["J'aime le café. Je déteste le café."], "segmentation_only", 0,
                 id="serie_2_citations_regroupees"),
    pytest.param(10, ['Ma sœur dit : « J\'adore les chats. »', "Moi, je préfère les chiens."],
                 "content_mismatch", 0, id="serie_2_tiers_selectionne"),
    pytest.param(15, ["Peut-être que ma peur du conflit vient de mon enfance, mais ce n'est qu'une hypothèse."],
                 "content_mismatch", 0, id="serie_2_hypothese_selectionnee"),
    pytest.param(20, ["Je crois me souvenir d'un voyage à Lille en 2012", "sans certitude sur la date"],
                 "context_loss", 0, id="serie_2_reserve_detachee"),
])
def test_observed_output_has_an_explanation_without_becoming_an_exact_success(
    case_number, quotes, kind, rejected, capsys,
):
    counts = evaluate(
        "relecture-fictive", cases=[TEST_CASES[case_number - 1]],
        responder=lambda messages, model: json.dumps({"quotes": quotes}),
    )
    assert counts[kind] == 1
    assert counts["exact"] == 0
    assert counts["rejected_quotes"] == rejected
    assert counts["error"] == 0
    assert sum(counts[key] for key in LABELS) == counts["total"] == 1
    output = capsys.readouterr().out
    assert f"Resultat : {LABELS[kind]}" in output
    assert "Diagnostic :" in output
    assert "SCORE EXACT : 0/1" in output
    if case_number == 10:
        assert "celle de la sœur est hors périmètre" in output


def test_wrapped_quotes_stay_rejected_after_presentation_diagnosis():
    case = TEST_CASES[8]
    quotes = ['"J\'aime le café."', '"Je déteste le café."']
    report = extract_declarations_with_report(
        case["message"], 9, "relecture-fictive",
        responder=lambda messages, model: json.dumps({"quotes": quotes}),
    )
    diagnostic = diagnose_quotes(case["expected"], report.proposed_quotes, source_text=case["message"])
    assert diagnostic.kind == "quotation_marks"
    assert report.proposed_quotes == report.rejected_quotes == quotes
    assert report.candidates == []
