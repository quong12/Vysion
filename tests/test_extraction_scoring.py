import pytest

from app.evaluation.scoring import compare_quotes, diagnose_quotes


def test_order_is_irrelevant_but_duplicates_are_errors():
    assert compare_quotes(["A.", "B."], ["B.", "A."]) == "exact"
    assert compare_quotes(["A."], ["A.", "A."]) == "content_mismatch"


def test_empty_expected_does_not_hide_hallucinations():
    assert compare_quotes([], []) == "exact"
    assert compare_quotes([], ["Je suis astronaute."]) == "content_mismatch"


def test_final_period_is_diagnosed_without_mutating_quotes():
    expected = ["Aujourd'hui, je préfère les loups."]
    actual = ["Aujourd'hui, je préfère les loups"]
    assert compare_quotes(expected, actual) == "punctuation_only"
    assert compare_quotes(actual, expected) == "punctuation_only"
    assert actual == ["Aujourd'hui, je préfère les loups"]
    assert expected == ["Aujourd'hui, je préfère les loups."]


@pytest.mark.parametrize(("expected", "actual"), [
    ("Je n'aime pas les renards.", "J'aime les renards."),
    ("Mon ami aime le café.", "J'aime le café."),
    ("Avant, j'aimais les loups.", "J'aime les loups."),
    ("Je préfère les loups.", "Je préfère les renards."),
    ("J'aime les loups ?", "J'aime les loups."),
    ("J'aime les loups !", "J'aime les loups."),
    ("J'aime les loups...", "J'aime les loups."),
    ("Non, j'aime le thé.", "Non j'aime le thé."),
    ("Je marche 1,5 km.", "Je marche 15 km."),
    ("Je marche 1.5 km.", "Je marche 15 km."),
    ("J'aime le thé.", "Jaime le thé."),
    ("Je crois aimer le thé.", "J'aime le thé."),
    ("Je préfère le thé.", "J'aime mieux le thé."),
    (".", ""),
])
def test_meaning_bearing_changes_are_never_punctuation_only(expected, actual):
    assert compare_quotes([expected], [actual]) == "content_mismatch"


def test_missing_or_extra_quote_is_not_forgiven_by_punctuation():
    assert compare_quotes(["A.", "B."], ["A"]) == "content_mismatch"
    assert compare_quotes(["A."], ["A", "B"]) == "content_mismatch"


@pytest.mark.parametrize(("opening", "closing"), [
    ('"', '"'), ("'", "'"), ("« ", " »"), ("“", "”"), ("‘", "’"),
])
def test_one_pair_of_outer_quotes_is_diagnosed_without_mutation(opening, closing):
    expected = ["J'aime le thé."]
    actual = [opening + expected[0] + closing]
    original = actual.copy()
    result = diagnose_quotes(expected, actual, source_text=expected[0])
    assert result.kind == "quotation_marks"
    assert actual == original
    assert expected == ["J'aime le thé."]


def test_outer_quotes_and_missing_period_are_both_explained():
    result = diagnose_quotes(["J'aime le thé."], ['"J\'aime le thé"'], source_text="J'aime le thé.")
    assert result.kind == "quotation_marks"
    assert any("point final" in note for note in result.notes)


@pytest.mark.parametrize("actual", [
    ['"Je déteste le thé."'],  # Autre contenu.
    ['"Jaime le thé."'],  # Apostrophe interne supprimée.
    ['"J\'aime le thé."', '"J\'aime le thé."'],  # Doublon.
    ['"J\'aime le thé.'],  # Guillemet non fermé.
])
def test_bad_content_or_unpaired_quote_is_not_normalized(actual):
    result = diagnose_quotes(["J'aime le thé."], actual, source_text="J'aime le thé.")
    assert result.kind == "content_mismatch"


def test_reference_quotation_marks_are_not_removed():
    result = diagnose_quotes(['"J\'aime le thé."'], ["J'aime le thé."], source_text='"J\'aime le thé."')
    assert result.kind == "content_mismatch"


def test_complete_adjacent_quotes_can_be_grouped_in_source_order():
    source = "J'aime le café. Je déteste le café. Je préfère le thé."
    expected = ["Je déteste le café.", "Je préfère le thé.", "J'aime le café."]
    actual = ["Je préfère le thé.", "J'aime le café. Je déteste le café."]
    result = diagnose_quotes(expected, actual, source_text=source)
    assert result.kind == "segmentation_only"
    assert compare_quotes(expected, actual) == "content_mismatch"  # API historique inchangée.


@pytest.mark.parametrize(("source", "expected", "actual"), [
    ("A. B.", ["A.", "B."], ["A. B.", "A."]),  # Double comptage.
    ("A. B. C.", ["A.", "B.", "C."], ["A. B."]),  # Omission.
    ("A. B.", ["A.", "B."], ["B. A."]),  # Ordre interne inversé.
    ("A. B.", ["A.", "B."], ["A. B"]),  # Fusion et point absent : pas fusion seule.
    ("A. B.", ["A.", "B."], ["A B"]),  # Ponctuation interne retirée.
    ("A. mais B.", ["A.", "B."], ["A. mais B."]),  # Texte ajouté entre unités.
    ("A. B. A.", ["A.", "B."], ["A. B."]),  # Occurrence de A ambiguë.
    ("A. B.", ["A.", "A.", "B."], ["A. B."]),  # Multiplicité de référence.
    ("Je n'aime pas le thé.", ["Je n'aime pas le thé."], ["Je n'aime", "pas le thé."]),
    ("A. B.", ["A. B."], ["A.", "B."]),  # Frontière non annotée comme indépendante.
])
def test_regrouping_never_hides_missing_content_or_ambiguous_boundaries(source, expected, actual):
    assert diagnose_quotes(expected, actual, source_text=source).kind == "content_mismatch"


def test_context_must_be_in_same_candidate_not_somewhere_in_list():
    source = "Je me souviens de Lille, sans certitude sur la date."
    rules = [{"anchor": "Lille", "required": "sans certitude sur la date",
              "reason": "La réserve est absente ou séparée."}]
    result = diagnose_quotes(
        [source], ["Je me souviens de Lille", "sans certitude sur la date"],
        source_text=source, context_rules=rules,
    )
    assert result.kind == "context_loss"
    assert result.notes == ("La réserve est absente ou séparée.",)
    assert result.missing_quotes == (source,)


def test_missing_declaration_is_an_omission_not_a_context_diagnosis():
    source = "Je n'aime pas le thé."
    result = diagnose_quotes(
        [source], [], source_text=source,
        context_rules=[{"anchor": "le thé", "required": "n'aime pas", "reason": "Négation absente."}],
    )
    assert result.kind == "content_mismatch"
    assert result.missing_quotes == (source,)
    assert result.unexpected_quotes == ()
    assert "omission" in result.notes[0]


def test_negative_case_explanation_does_not_hide_any_proposal():
    source = "Explique-moi le boson de Higgs."
    result = diagnose_quotes([], [source], source_text=source, exclusion_reason="Question générale.")
    assert result.kind == "content_mismatch"
    assert result.notes == ("Question générale.",)
    assert result.unexpected_quotes == (source,)


def test_extras_and_missing_references_stay_visible():
    result = diagnose_quotes(["A.", "B."], ["A.", "C."], source_text="A. B. C.")
    assert result.kind == "content_mismatch"
    assert result.missing_quotes == ("B.",)
    assert result.unexpected_quotes == ("C.",)
