"""Estimation du contexte pour les modèles de chat locaux."""

import re

NUM_CTX = 8192
TEMPERATURE = 0.2
TEMPLATE_RESERVE = 256
MEMORY_BUDGET = 384
LATIN_WORD = re.compile(r" ?[A-Za-zÀ-ÖØ-öø-ÿ]+")
TOKEN_CHUNKS = re.compile(rf"{LATIN_WORD.pattern}| +|[^ ]")


class ContextBudgetError(ValueError):
    """Le tour prioritaire ne tient pas dans la fenêtre configurée."""


def estimate_tokens(text: str) -> int:
    """Estime la prose latine et garde un repli par octet pour les autres signes."""
    tokens = 0
    for match in TOKEN_CHUNKS.finditer(text):
        chunk = match.group()
        size = len(chunk.encode("utf-8"))
        if LATIN_WORD.fullmatch(chunk):
            # Les longues suites sans séparation peuvent être du code ou des identifiants.
            width = 2 if len(chunk) > 24 else 3
            tokens += (size + width - 1) // width
        else:
            tokens += size
    return tokens


def message_cost(message: dict) -> int:
    return estimate_tokens(message["content"]) + 16


def fit_context(system, required, optional, num_predict):
    budget = NUM_CTX - num_predict - TEMPLATE_RESERVE
    remaining = budget - message_cost(system) - sum(message_cost(message) for message in required)
    if remaining < 0:
        raise ContextBudgetError("Le message dépasse le budget de contexte local. Raccourcis-le ou réduis --num-predict.")
    selected = []
    for item, message in reversed(optional):
        cost = message_cost(message)
        if cost > remaining:
            break
        selected.append((item, message))
        remaining -= cost
    selected.reverse()
    return [system, *(message for _, message in selected), *required], [item for item, _ in selected]
