"""Rappel sourcé des préférences, sans génération ni inférence de dates."""

import re
from dataclasses import dataclass

from app.memory.preference_language import (
    DATE_TOKEN, FAVORITES_BY_TASTE, GENERAL_PREFERENCES, PAST_MARKER, TOPICS,
    Preference, _normalize, covers_date, date_token, disputed_periods,
)
from app.memory.preferences import CONFLICT_REPLY, preference_timeline, recall_topic


@dataclass(frozen=True)
class Recall:
    topic: Preference | None = None
    scope: str = "current"
    one_word: bool = False
    when: str | None = None
    flexible: bool = False


def _parse_request(text: str) -> Recall | None:
    text = _normalize(text).rstrip(" ?!.")
    text = re.sub(r"^et(?:,? )", "", text)
    if re.fullmatch(
        r"comment (?:mes goûts|mes préférences) ont (?:changé|évolué)|"
        r"(?:l'évolution|l'historique) de mes (?:goûts|préférences)", text,
    ):
        return Recall(scope="evolution")
    dated = re.search(rf"(?:^|[ ,])(?:en|le) ({DATE_TOKEN})$", text)
    if dated:
        scope = "date"
        question = text[:dated.start()].rstrip(" ,")
    else:
        modifier = re.search(rf"(?:^|[ ,])({PAST_MARKER}|actuellement|maintenant|aujourd'hui)$", text)
        question = text[:modifier.start()].rstrip(" ,") if modifier else text
        scope = "before" if modifier and re.fullmatch(PAST_MARKER, modifier[1]) else "current"
    leading_date = re.match(rf"^(?:en|le) ({DATE_TOKEN})\s*,\s*", question)
    if leading_date and not dated:
        dated = leading_date
        scope = "date"
        question = question[dated.end():]
    leading_past = re.match(rf"^({PAST_MARKER})\s*,\s*", question)
    if leading_past and scope == "current":
        scope = "before"
        question = question[leading_past.end():]
    if not question and (dated or modifier):
        return Recall(scope=scope, when=dated[1] if dated else None)
    past_form = re.match(r"^quel(?:le)? était ", question)
    if past_form:
        question = question.replace(" était ", " est ", 1)
        if scope == "current":
            scope = "before"
    direct = recall_topic(question)
    if direct:
        topic, one_word, flexible = direct
        if scope == "current" and topic.general and re.search(r"\b(?:pr[ée]f[ée]rais|aimais)\b", question):
            scope = "before"
        return Recall(topic, scope, one_word, dated[1] if dated else None, flexible)
    return None


def _previous_request(history):
    for message in reversed(history):
        if message["role"] != "user":
            continue
        request = _parse_request(message["content"])
        if request is None or request.scope == "evolution":
            return None
        if request.topic:
            return request
    return None


def _previous_memories(memories, history):
    if len(history) <= 1:
        return history
    active = next((memory for memory in memories if memory["status"] == "current"), None)
    if active:
        # Parcourir les confirmations successives de la même valeur jusqu'au
        # changement attesté, sans confondre ordre des messages et date vécue.
        following_id = active["id"]
        while following_id:
            previous = [memory for memory in history if memory["superseded_by"] == following_id]
            if previous:
                return previous
            following_id = next((
                memory["id"] for memory in memories
                if memory["status"] == "corroborated" and memory["superseded_by"] == following_id
            ), None)
    if all(memory["period_kind"] == "at" and memory["period_start"] for memory in history):
        latest_year = max(memory["period_start"][:4] for memory in history)
        recent = [memory for memory in history if memory["period_start"][:4] == latest_year]
        if all(memory["period_precision"] == "day" for memory in recent):
            latest_day = max(memory["period_start"] for memory in recent)
            return [memory for memory in recent if memory["period_start"] == latest_day]
        return recent
    return history


def _description(memory):
    value = memory["value"]
    period = memory["period_text"] or "période non précisée"
    if memory["status"] == "current":
        return f"« {value} » actuellement ({period})"
    if not memory["favorite_attested"]:
        return f"« {value} » ({period}, goût déclaré)"
    return f"« {value} » ({period})"


def _current_answer(topic, current, disputed, related, request):
    if disputed:
        return CONFLICT_REPLY, current + disputed
    if not current:
        related_disputes = [memory for memory in related if memory["status"] == "conflicted"]
        related_current = [memory for memory in related if memory["status"] == "current"]
        if related_disputes:
            label = (FAVORITES_BY_TASTE if topic.general else GENERAL_PREFERENCES)[topic].label
            return f"J’ai des déclarations contradictoires pour « {label} ». Peux-tu préciser ta préférence ?", (
                related_current + related_disputes
            )
        if related_current:
            value = related_current[0]["value"]
            if topic.general:
                favorite = FAVORITES_BY_TASTE[topic]
                if request.one_word:
                    return value, related_current
                return f"D’après ta dernière déclaration, {favorite.user_label} est « {value} ».", related_current
            return (
                f"Je n’ai pas de préférence actuelle enregistrée comme favori. "
                f"Tu as indiqué préférer « {value} » dans tes {GENERAL_PREFERENCES[topic].label}. "
                f"Est-ce aussi {topic.user_label} ?",
                related_current,
            )
        return f"Je n’ai pas de préférence actuelle enregistrée pour « {topic.label} ».", []
    value = current[0]["value"]
    if request.one_word:
        return value, current
    if topic.general:
        return f"D’après ta dernière déclaration, ta préférence est « {value} » dans tes {topic.label}.", current
    return f"D’après ta dernière déclaration, {topic.user_label} est « {value} ».", current


def answer_preference(db_path, text, prior_messages):
    request = _parse_request(text)
    if request is None:
        return None, []
    topic = request.topic
    flexible = request.flexible
    if topic is None and request.scope != "evolution":
        previous = _previous_request(prior_messages)
        if previous:
            topic, flexible = previous.topic, previous.flexible
    related_topic = None
    if flexible:
        related_topic = FAVORITES_BY_TASTE.get(topic)
    elif request.scope == "current":
        related_topic = GENERAL_PREFERENCES.get(topic)
    memories = preference_timeline(db_path, None if related_topic else topic)
    related = []
    if related_topic:
        related = [memory for memory in memories if memory["topic"] == related_topic.label]
        memories = [memory for memory in memories if memory["topic"] == topic.label]
        if request.scope in ("before", "date") and not any(
            memory["status"] in ("current", "historical", "conflicted") for memory in memories
        ):
            topic, memories = related_topic, related
    if topic is None and request.scope != "evolution":
        if request.scope != "before" or any(message["role"] == "user" for message in prior_messages):
            return "De quelle préférence parles-tu ?", []
        topics = {memory["topic"] for memory in memories if memory["status"] in ("current", "historical", "conflicted")}
        if len(topics) != 1:
            return "De quelle préférence parles-tu ?", []
        topic = next(item for item in TOPICS if item.label in topics)
        memories = [memory for memory in memories if memory["topic"] == topic.label]
    history = [memory for memory in memories if memory["status"] == "historical"]
    current = [memory for memory in memories if memory["status"] == "current"]
    disputed = [memory for memory in memories if memory["status"] == "conflicted"]

    if request.scope == "current":
        return _current_answer(topic, current, disputed, related, request)

    if request.scope == "before":
        previous = _previous_memories(memories, history)
        if not previous:
            return f"Je n’ai pas d’ancienne préférence attestée pour « {topic.label} ».", []
        favorites = [memory for memory in previous if memory["favorite_attested"]]
        if favorites:
            previous = favorites
        if len(previous) == 1:
            if topic.general:
                return f"Avant, tu avais indiqué pour tes {topic.label} {_description(previous[0])}.", previous
            if not previous[0]["favorite_attested"]:
                return f"Avant, tu avais dit aimer cette valeur, sans préciser de favori : « {previous[0]['value']} ».", previous
            return f"Avant, tu avais indiqué pour « {topic.label} » {_description(previous[0])}.", previous
        values = ", ".join(_description(memory) for memory in previous)
        return f"Pour « {topic.label} », j’ai ces anciennes déclarations sans ordre certain entre elles : {values}.", previous

    if request.scope == "date":
        bounds = date_token(request.when)
        if bounds is None:
            return "Cette date est invalide. Indique une année ou une date au format AAAA-MM-JJ.", []
        evidence = [
            memory for memory in memories
            if memory["status"] != "uncertain" and covers_date(memory, *bounds)
        ]
        if not evidence:
            if topic.general:
                return f"Je n’ai pas de déclaration datée sur tes {topic.label} pour {request.when}.", []
            return f"Je n’ai pas de déclaration datée qui établit {topic.user_label} pour {request.when}.", []
        if len({memory["value"] for memory in evidence}) == 1 and any(
            memory["status"] in ("current", "historical", "corroborated") for memory in evidence
        ):
            memory = next(memory for memory in reversed(evidence)
                          if memory["status"] in ("current", "historical", "corroborated"))
            return f"Pour {request.when}, ta déclaration sur « {topic.label} » indique {_description(memory)}.", [memory]
        values = ", ".join(_description(memory) for memory in evidence)
        if not disputed_periods(evidence) and all(memory["status"] in ("historical", "corroborated", "current")
                                                  for memory in evidence):
            return f"Pour {request.when}, tes déclarations indiquent plusieurs préférences à des dates différentes : {values}.", evidence
        return f"Les déclarations datées demandent une clarification pour {request.when} : {values}. Quelle période correspond à chaque valeur ?", evidence

    topics_in_conflict = {memory["topic"] for memory in disputed}
    established = [memory for memory in current if memory["topic"] not in topics_in_conflict]
    if not history and not established and not disputed:
        return "Je n’ai pas de préférence datée ou actuelle à retracer.", []
    lines = []
    # Les dates de déclaration ne servent pas à ordonner les périodes vécues.
    # Les dates explicites sont affichées avant les périodes sans date.
    history.sort(key=lambda memory: (memory["period_start"] is None, memory["period_start"] or ""))
    for label in dict.fromkeys(memory["topic"] for memory in history + current + disputed):
        past = [_description(memory) for memory in history if memory["topic"] == label]
        present = [_description(memory) for memory in established if memory["topic"] == label]
        details = [f"passé · {', '.join(past)}"] if past else []
        details.extend(present)
        if label in topics_in_conflict:
            details.append("préférence actuelle à clarifier")
        lines.append(f"• {label} — {' / '.join(details)}")
    return "\n".join(lines), history + current + disputed
