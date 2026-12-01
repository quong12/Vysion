"""Diagnostic déterministe des citations, sans prétendre comprendre leur sens."""

from collections import Counter
from dataclasses import dataclass


SCORING_VERSION = "0.5"


@dataclass(frozen=True)
class QuoteDiagnostic:
    kind: str
    notes: tuple[str, ...] = ()
    missing_quotes: tuple[str, ...] = ()
    unexpected_quotes: tuple[str, ...] = ()


def _without_final_period(quote: str) -> str:
    # Tolérance volontairement étroite : un seul point après une lettre/chiffre.
    # Ne pas effacer ?, !, ..., virgules, apostrophes, décimales ou négations.
    if len(quote) > 1 and quote.endswith(".") and quote[-2].isalnum():
        return quote[:-1]
    return quote


def compare_quotes(expected: list[str], actual: list[str]) -> str:
    """Compare sans tenir compte de l'ordre, mais en conservant les doublons.

    content_mismatch signifie un écart à examiner, pas un jugement sémantique
    général : une paraphrase correcte peut aussi recevoir ce résultat.
    """
    if Counter(expected) == Counter(actual):
        return "exact"
    if Counter(map(_without_final_period, expected)) == Counter(
        map(_without_final_period, actual)
    ):
        return "punctuation_only"
    return "content_mismatch"


def _without_outer_quotes(quote: str) -> str:
    """Retire une seule paire pour le diagnostic, jamais pour la provenance."""
    pairs = {'"': '"', "'": "'", "«": "»", "“": "”", "‘": "’"}
    if len(quote) >= 2 and pairs.get(quote[0]) == quote[-1]:
        return quote[1:-1].strip()
    return quote


def _unique_span(source_text: str, quote: str):
    if not quote:
        return None
    start = source_text.find(quote)
    if start < 0 or source_text.find(quote, start + 1) >= 0:
        return None
    return start, start + len(quote)


def _regroups_complete_quotes(expected, actual, source_text):
    """Reconnaît uniquement la fusion d'unités de référence entières.

    Les unités doivent être uniques, disjointes et voisines dans la source.
    Seuls les espaces entre elles peuvent faire la jonction. Aucune découpe
    automatique aux points : une abréviation ou une réserve serait ambiguë.
    """
    if not expected or not actual or len(set(expected)) != len(expected):
        return False
    spans = [_unique_span(source_text, quote) for quote in expected]
    if any(span is None for span in spans):
        return False
    spans.sort()
    if any(left[1] > right[0] for left, right in zip(spans, spans[1:])):
        return False

    coverage = Counter()
    regrouped = False
    for quote in actual:
        span = _unique_span(source_text, quote)
        if span is None:
            return False
        members = [i for i, (start, end) in enumerate(spans)
                   if span[0] <= start and end <= span[1]]
        if not members:
            return False
        if spans[members[0]][0] != span[0] or spans[members[-1]][1] != span[1]:
            return False
        for left, right in zip(members, members[1:]):
            if not source_text[spans[left][1]:spans[right][0]].isspace():
                return False
        coverage.update(members)
        regrouped |= len(members) > 1
    return regrouped and coverage == Counter(range(len(expected)))


def diagnose_quotes(
    expected: list[str],
    actual: list[str],
    *,
    source_text: str,
    context_rules=(),
    exclusion_reason: str | None = None,
) -> QuoteDiagnostic:
    """Explique un écart au corpus annoté sans valider une mémoire.

    Les règles de contexte sont des annotations de référence (anchor,
    required, reason), pas une compréhension générale du français.
    Les listes et le texte source restent inchangés.
    """
    base = compare_quotes(expected, actual)
    if base != "content_mismatch":
        return QuoteDiagnostic(base)

    unwrapped = [_without_outer_quotes(quote) for quote in actual]
    unwrapped_result = compare_quotes(expected, unwrapped)
    if unwrapped != actual and unwrapped_result != "content_mismatch":
        notes = ["Guillemets autour des citations ; les propositions originales restent contrôlées."]
        if unwrapped_result == "punctuation_only":
            notes.append("Un point final diffère également.")
        return QuoteDiagnostic("quotation_marks", tuple(notes))

    context_notes = tuple(dict.fromkeys(
        rule["reason"]
        for rule in context_rules
        if any(rule["anchor"] in quote and rule["required"] not in quote
               for quote in actual)
    ))
    missing = tuple((Counter(expected) - Counter(actual)).elements())
    unexpected = tuple((Counter(actual) - Counter(expected)).elements())
    if context_notes:
        return QuoteDiagnostic("context_loss", context_notes, missing, unexpected)

    if _regroups_complete_quotes(expected, actual, source_text):
        return QuoteDiagnostic("segmentation_only", (
            "Regroupement de citations de référence complètes, adjacentes dans la source.",
            "Le score exact et le statut des candidats restent inchangés.",
        ))

    notes = []
    if not actual and expected:
        notes.append("Aucune déclaration proposée : omission des citations attendues.")
    if actual and not expected:
        notes.append(exclusion_reason or "Aucune déclaration n'est attendue dans ce scénario.")
    elif unexpected:
        notes.append("Propositions différentes ou supplémentaires : sélection à examiner.")
        if exclusion_reason:
            notes.append(exclusion_reason)
    return QuoteDiagnostic("content_mismatch", tuple(notes), missing, unexpected)
