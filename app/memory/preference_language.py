"""Grammaire locale des déclarations de préférence et de leurs périodes."""

import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime, tzinfo


@dataclass(frozen=True)
class Preference:
    label: str
    possessive: str
    question: str
    values: frozenset[str]
    general: bool = False

    @property
    def user_label(self) -> str:
        return f"{'ta' if self.possessive == 'ma' else 'ton'} {self.label}"


PREFERENCES = (
    Preference("animal préféré", "mon", "quel", frozenset(
        "renard loup chat chien panda tigre lion éléphant lapin cheval chouette hibou dauphin "
        "loutre écureuil ours tortue orque corbeau hérisson pingouin manchot".split()
    ) | {"raton laveur", "panda roux"}),
    Preference("couleur préférée", "ma", "quelle", frozenset(
        "rouge bleu vert jaune violet rose orange noir blanc gris beige turquoise mauve indigo".split()
    )),
    Preference("plat préféré", "mon", "quel", frozenset(
        {"pizza", "burger", "lasagnes", "raclette", "couscous", "ramen", "sushis", "tartiflette", "paella"}
    )),
    Preference("sport préféré", "mon", "quel", frozenset(
        {"football", "basketball", "tennis", "natation", "rugby", "vélo", "escalade", "badminton", "volley"}
    )),
)
GENERAL_PREFERENCES = {
    favorite: Preference(f"goûts en matière {subject}", "", "quels", favorite.values, general=True)
    for favorite, subject in zip(PREFERENCES, ("d'animaux", "de couleurs", "de plats", "de sports"))
}
GENERAL_NOUNS = dict(zip(GENERAL_PREFERENCES.values(), ("animaux", "couleurs", "plats", "sports")))
TOPICS = (*PREFERENCES, *GENERAL_PREFERENCES.values())
FAVORITES_BY_TASTE = {taste: favorite for favorite, taste in GENERAL_PREFERENCES.items()}
# Les deux propriétés partagent le vocabulaire de leur domaine, chacune garde son historique.
DOMAIN_ALIASES = dict(zip(PREFERENCES, (
    ("animal", "animaux", "animale"),
    ("couleur", "couleurs"),
    ("plat", "plats", "mets"),
    ("sport", "sports", "activité sportive", "activités sportives"),
)))
ARTICLE = r"(?:le |la |les |l')?"
_REMEMBER_VERB = r"(?:retiens|m[ée]morise|note)"
_REMEMBER_PRONOUN = r"(?:(?:[ \t]+|-)(?:le|la))"
REMEMBER_SUFFIX = (
    rf"(?:[ \t]*[,;.!][ \t]*{_REMEMBER_VERB}{_REMEMBER_PRONOUN}?"
    rf"|[ \t]+{_REMEMBER_VERB}{_REMEMBER_PRONOUN})"
)
REMEMBER = rf"(?:{REMEMBER_SUFFIX})?[.!]?"
REMEMBER_COMMAND = re.compile(
    r"^(?:oui(?:\s*[,.:]\s*|\s+))?"
    r"(?:retiens\b|m[ée]morise\b|souviens-toi\b|n['’]oublie pas\b|note(?=\s+(?:que|le|la)\b))",
    re.IGNORECASE,
)
MEMORY_REFERENCE_REQUEST = re.compile(
    r"(?:s'il te plaît[, ]+)?(?:(?:je (?:veux|voudrais|souhaite) que tu|peux-tu|pourrais-tu|tu peux)\s+)?"
    r"(?:retiens|retiennes?|retenir|m[ée]morise(?:s|r)?|garde(?:s|r)?|note(?:s|r)?|souviens-toi)\s+"
    r"(?:(?:dans (?:ta|la) m[ée]moire|en m[ée]moire|de)\s+)?"
    r"(?:ça|cela|ceci|cette (?:information|d[ée]claration)|ce (?:fait|que je viens de te dire))"
    r"(?:\s+(?:en m[ée]moire|dans (?:ta|la) m[ée]moire))?(?:\s*,?\s+s'il te plaît)?[.!? ]*",
    re.IGNORECASE,
)


def is_memory_reference_request(text: str) -> bool:
    """Reconnaît une demande autonome de retenir un fait formulé ailleurs."""
    return MEMORY_REFERENCE_REQUEST.fullmatch(" ".join(text.replace("’", "'").split())) is not None


QUOTED_STATEMENT = re.compile(r'(?:"([^"]+)"|«([^»]+)»|“([^”]+)”)\s*[.!]?')


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).casefold().translate(str.maketrans("’‐‑", "'--"))
    return re.sub(r" +([?!.,;:])", r"\1", " ".join(text.split()))


def parse_declaration(text: str) -> tuple[Preference, str, bool] | None:
    """Reconnaît le message entier et une valeur connue, sans interpréter d'extraits."""
    if "\n" in text.strip() or "\r" in text.strip():
        return None
    text = _normalize(text)
    for item in PREFERENCES:
        subject = f"{item.possessive} {item.label}"
        value_pattern = "|".join(map(re.escape, sorted(item.values)))
        value = rf"{ARTICLE}(?P<value>{value_pattern})"
        for pattern in (
            rf"{subject}(?: est|,? c'est) (?:désormais |maintenant )?{value}",
            rf"{value} est {subject}",
        ):
            match = re.fullmatch(rf"(?:en fait, )?{pattern}{REMEMBER}", text)
            if match:
                return item, match["value"], False
        for pattern in (
            rf"{subject} n'est (?:plus|pas) {value}",
            rf"{value} n'est (?:plus|pas) {subject}",
        ):
            match = re.fullmatch(pattern + r"[.!]?", text)
            if match:
                return item, match["value"], True
    return None


@dataclass(frozen=True)
class Claim:
    topic: Preference
    value: str
    quote: str
    tense: str = "present"
    transition: bool = False
    period_text: str | None = None
    period_kind: str | None = None
    period_start: str | None = None
    period_precision: str | None = None
    favorite_attested: bool = True
    contrasted_value: str | None = None
    previous_was_preferred: bool = False
    revision: bool = False


@dataclass(frozen=True)
class Change:
    old_value: str
    claim: Claim


DATE_TOKEN = r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{4})"
PAST_MARKER = r"(?:à une époque|à l'époque|autrefois|auparavant|avant)"
PRESENT_MARKER = r"(?:maintenant|d[ée]sormais|[àa] pr[ée]sent|dor[ée]navant|finalement)"
REVISION_PREFIX = r"^en ?faite?(?:,\s*|\s+)"
PERIOD = rf"(?:en [0-9]{{4}}|le {DATE_TOKEN}|depuis (?:l'an dernier|{DATE_TOKEN})|{PAST_MARKER})"
VARIANTS = {"cheval": "chevaux", "hibou": "hiboux", "corbeau": "corbeaux",
            "raton laveur": "ratons laveurs", "panda roux": "pandas roux"}
VALUE_ALIASES = {"renard": ("renar", "renars"), "ours": ("our",), "football": ("foot",)}


UPDATE_COMMAND = (
    r"(?:change|modifie|remplace|mets [àa] jour) "
    r"(?:(?:le|ce|mon) souvenir|cette (?:information|pr[ée]f[ée]rence)|(?:la|ma|ta) m[ée]moire)"
)
UPDATE_PREFIX = re.compile(
    rf"^{UPDATE_COMMAND} pour (?:noter|indiquer|retenir|m[ée]moriser|enregistrer) que "
)
UPDATE_SUFFIX = rf"(?:\s*[,;.!]\s*|\s+){UPDATE_COMMAND}[.!]?$"
LEGACY_UPDATE_SUFFIX = r"\s*[,;.!]\s*(?:change|modifie|mets à jour) (?:le|ce) souvenir[.!]?$"
CONFIRM_PREFIX = re.compile(r"^je confirme\s*[:,]\s*", re.IGNORECASE)
CHANGE_COMMAND = re.compile(
    r"(?:change|modifie|remplace) (?:le|mon) souvenir (?:du |de la |des |de l['’]|de |sur )"
    r"(?P<old>[\w -]+?) (?:en|par) (?P<quote>(?:(?:le|la|les) |l['’])?(?P<new>[\w -]+?))[.!]?",
    re.IGNORECASE,
)
PREFER_VERB = r"pr[ée]f[èeé]re"
COMPARATIVE = rf"je {PREFER_VERB}"
OLD_VALUE = rf"{ARTICLE}(?P<old>[\w -]+?)"
NEW_VALUE = rf"{ARTICLE}(?P<new>[\w -]+?)"
NO_LONGER_PREFERRED = re.compile(
    rf"je (?:ne )?{PREFER_VERB} plus {OLD_VALUE},? mais "
    rf"(?:{PRESENT_MARKER},? )?(?:{COMPARATIVE} (?:{PRESENT_MARKER},? )?)?{NEW_VALUE}{REMEMBER}"
)
CONTRASTED_PREFERENCE = re.compile(
    rf"{COMPARATIVE} (?:{PRESENT_MARKER},? )?{NEW_VALUE},? "
    rf"(?:et non(?: pas)?|(?:et|mais) pas) {OLD_VALUE}{REMEMBER}"
)


def _variants(topic: Preference) -> dict[str, str]:
    return {
        form: value
        for value in sorted(topic.values)
        for form in (
            value,
            VARIANTS.get(value, value if value.endswith("s") else value + "s"),
            *VALUE_ALIASES.get(value, ()),
        )
    }


def _accent_pattern(text: str) -> str:
    return "".join(
        f"[{char}{plain}]" if char != plain else re.escape(char)
        for char in text
        for plain in (unicodedata.normalize("NFD", char)[0],)
    )


def normalized_value(topic: Preference, value: str) -> str | None:
    return next((canonical for form, canonical in _variants(topic).items()
                 if re.fullmatch(_accent_pattern(form), value)), None)


def favorite_subject(topic: Preference) -> str:
    noun = _accent_pattern(topic.label.split()[0])
    adjective = r"(?:pr[ée]f[ée]r[éeè]e?|favori(?:te)?)"
    return rf"{topic.possessive} {noun} {adjective}"


def _parse_contrast(quote: str) -> Claim | None:
    """Repère la préférence actuelle et la valeur écartée dans le même domaine."""
    text = _normalize(quote)
    prefix = UPDATE_PREFIX.match(text)
    if prefix:
        text = text[prefix.end():]
    past = NO_LONGER_PREFERRED.fullmatch(text)
    match = past or CONTRASTED_PREFERENCE.fullmatch(text)
    if match is None:
        return None
    choices = []
    for topic in GENERAL_PREFERENCES.values():
        old = normalized_value(topic, match["old"])
        new = normalized_value(topic, match["new"])
        if old and new and old != new:
            choices.append(Claim(
                topic, new, quote, transition=True, favorite_attested=False,
                contrasted_value=old, previous_was_preferred=bool(past),
            ))
    return choices[0] if len(choices) == 1 else None


def parse_change(text: str) -> Change | None:
    match = CHANGE_COMMAND.fullmatch(text.strip())
    if not match:
        return None
    old, new = (_normalize(match[key]) for key in ("old", "new"))
    choices = []
    for topic in PREFERENCES:
        variants = _variants(topic)
        if old in variants and new in variants and variants[old] != variants[new]:
            choices.append(Change(variants[old], Claim(
                topic, variants[new], match["quote"], transition=True,
            )))
    return choices[0] if len(choices) == 1 else None


def observation_date(timestamp: str, local_zone: tzinfo | None = None) -> date | None:
    try:
        instant = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    return instant.astimezone(local_zone).date() if instant.utcoffset() is not None else None


def date_token(text: str) -> tuple[str, str] | None:
    try:
        if len(text) == 4:
            date(int(text), 1, 1)
            return text, "year"
        return date.fromisoformat(text).isoformat(), "day"
    except ValueError:
        return None


def _period(phrase: str | None, observed_at: str) -> dict | None:
    if phrase is None:
        return {}
    if re.fullmatch(PAST_MARKER, phrase):
        return {"period_text": phrase, "period_kind": "vague"}
    observed = observation_date(observed_at)
    token = re.search(DATE_TOKEN, phrase)
    bounds = date_token(token[0]) if token else None
    if token is not None and bounds is None:
        return None
    if phrase == "depuis l'an dernier" and observed is not None and observed.year > 1:
        bounds = (f"{observed.year - 1:04d}", "year")
    start, precision = bounds or (None, None)
    if start and observed:
        reference = observed.isoformat() if precision == "day" else f"{observed.year:04d}"
        if start > reference:
            return None
    return {
        "period_text": phrase, "period_kind": "since" if phrase.startswith("depuis ") else "at",
        "period_start": start, "period_precision": precision,
    }


def _parse_claim(
    quote: str, observed_at: str, *, paired_past: bool = False, antecedent: Preference | None = None,
    legacy: bool = False,
) -> Claim | None:
    text = _normalize(quote)
    if not legacy:
        text = re.sub(rf"{REMEMBER_SUFFIX}[.!]?$", "", text).rstrip()
    text, had_revision_prefix = re.subn(r"^en fait(?:,\s*|\s+)" if legacy else REVISION_PREFIX, "", text)
    marker = re.match(rf"^({PRESENT_MARKER})\s*[,:\s]\s*", text)
    if marker:
        text = text[marker.end():]
    leading = re.match(rf"^({PERIOD})\s*[,:\s]\s*", text)
    phrase = leading[1] if leading else None
    if leading:
        text = text[leading.end():]
    trailing = re.search(rf"(?:,? )({PERIOD})[.!]?$", text) if not phrase else None
    if trailing:
        phrase = trailing[1]
        text = text[:trailing.start()]
    end_marker = re.search(rf"(?:,? )({PRESENT_MARKER})[.!]?$", text)
    if end_marker:
        text = text[:end_marker.start()]
    verbs = r"est|c'est" if legacy else rf"est|c'est|{COMPARATIVE}"
    embedded = re.search(rf"\b({verbs})(?:,\s*|\s+)({PRESENT_MARKER})(?:,\s*|\s+)", text)
    if embedded:
        text = text[:embedded.start()] + embedded[1] + " " + text[embedded.end():]
    transition = bool(marker or end_marker or embedded)
    revision = bool(had_revision_prefix and not legacy and not transition)
    period = _period(phrase, observed_at)
    if period is None:
        return None

    declaration = parse_declaration(text)
    if declaration and not declaration[2]:
        if transition and period.get("period_kind") in ("at", "vague"):
            return None
        topic, value, _ = declaration
        tense = "past" if period.get("period_kind") in ("at", "vague") else "present"
        return Claim(topic, value, quote, tense, transition, revision=revision and tense == "present", **period)

    matches = []
    for topic in PREFERENCES:
        variants = _variants(topic)
        pattern_for = re.escape if legacy else _accent_pattern
        values = "|".join(map(pattern_for, sorted(variants)))
        value = rf"{ARTICLE}(?P<value>{values})"
        subject = pattern_for(f"{topic.possessive} {topic.label}") if legacy else favorite_subject(topic)
        patterns = [
            (rf"{subject} [ée]tait {value}", "past", topic, True),
            (rf"{value} [ée]tait {subject}", "past", topic, True),
        ]
        has_past_period = period.get("period_kind") in ("at", "vague")
        general = topic if legacy else GENERAL_PREFERENCES[topic]
        if not legacy or paired_past or has_past_period:
            patterns.append((rf"je pr[ée]f[ée]rais {value}", "past", general, legacy))
        if paired_past:
            patterns.append((rf"j'aimais (?:bien )?{value}", "past", general, False))
        if not legacy or transition or period.get("period_kind") in ("since", "at"):
            tense = "past" if has_past_period else "present"
            patterns.append((rf"{COMPARATIVE} {value}", tense, general, legacy))
            if not legacy:
                patterns.append((rf"j'ai une pr[ée]f[ée]rence pour {value}", tense, general, False))
                patterns.append((rf"pour mes {_accent_pattern(general.label)},? {COMPARATIVE} {value}", tense, general, False))
                patterns.append((rf"pour {subject},? {COMPARATIVE} {value}", tense, topic, True))
        if not legacy:
            tense = "past" if has_past_period else "present"
            patterns.extend([
                (rf"{subject}(?: est|,? c'est) {value}", tense, topic, True),
                (rf"{value}(?: est|,? c'est) {subject}", tense, topic, True),
            ])
        if transition and not has_past_period and antecedent in (topic, general):
            copula = r"c'est " if legacy else r"(?:c'est )?"
            patterns.append((rf"{copula}{value}", "present", antecedent, not antecedent.general))
        for pattern, tense, scope, favorite in patterns:
            match = re.fullmatch(rf"(?:{pattern}){REMEMBER}", text)
            if match and not (tense == "past" and (transition or period.get("period_kind") == "since")):
                canonical = variants.get(match["value"]) or normalized_value(topic, match["value"])
                claim = Claim(
                    scope, canonical, quote, tense, transition, favorite_attested=favorite,
                    revision=revision and tense == "present", **period,
                )
                if claim not in matches:
                    matches.append(claim)
    return matches[0] if len(matches) == 1 else None


def parse_claims(
    text: str, observed_at: str, *, antecedent: Preference | None = None, legacy: bool = False,
) -> tuple[Claim, ...]:
    """Seules des propositions affirmatives couvrant le message entier sont acceptées."""
    text = text.strip()
    if "\n" in text or "\r" in text:
        return ()
    if not legacy:
        text = CONFIRM_PREFIX.sub("", text)
        if command := REMEMBER_COMMAND.match(text):
            text = text[command.end():].lstrip(" \t,:")
            text = re.sub(r"^que\s+", "", text, flags=re.IGNORECASE)
            if quoted := QUOTED_STATEMENT.fullmatch(text):
                text = next(part.strip() for part in quoted.groups() if part is not None)
    paired = re.sub(LEGACY_UPDATE_SUFFIX if legacy else UPDATE_SUFFIX, "", text, flags=re.IGNORECASE)
    join = "" if legacy else r"|\s+"
    separator = rf"(?:[,;.!]\s*(?:mais\s+)?|\s+mais\s+{join})(?={PRESENT_MARKER}\b)"
    for split in re.finditer(separator, paired, re.IGNORECASE):
        previous = _parse_claim(paired[:split.start()].strip(), observed_at, paired_past=True, legacy=legacy)
        if previous is None or previous.tense != "past":
            continue
        current = _parse_claim(paired[split.end():].strip(), observed_at, antecedent=previous.topic, legacy=legacy)
        if current and current.tense == "present" and (
            previous.topic == current.topic and previous.value != current.value and current.transition
        ):
            return previous, current
    contrast = _parse_contrast(paired) if not legacy else None
    claim = contrast or _parse_claim(text if legacy else paired, observed_at, antecedent=antecedent, legacy=legacy)
    return (claim,) if claim else ()


def audit_legacy_claims(text: str, observed_at: str) -> tuple[Claim, ...]:
    """Relit les citations V0.11 qui assimilaient parfois goûts et favoris."""
    original = parse_claims(text, observed_at, legacy=True)
    revised = {claim.quote: claim for claim in parse_claims(text, observed_at)}
    audited = []
    for claim in original:
        current = revised.get(claim.quote) or _parse_claim(
            claim.quote, observed_at, paired_past=claim.tense == "past",
        )
        audited.append(current or claim)
    return tuple(audited)


def proposal_for_claim(claim: Claim) -> dict[str, str]:
    value = claim.value
    if value[0] in "aeiouéè":
        value = f"l'{value}"
    elif value in {"chouette", "loutre", "tortue", "pizza", "raclette", "tartiflette", "paella", "natation"}:
        value = f"la {value}"
    elif value in {"lasagnes", "sushis"}:
        value = f"les {value}"
    else:
        value = f"le {value}"
    period = f"{claim.period_text}, " if claim.period_text else ""
    prefix = "en fait, " if claim.revision else ""
    if claim.transition:
        prefix = "désormais, "
    if claim.topic.general:
        body = f"je préfère {value}."
    else:
        subject = f"{claim.topic.possessive} {claim.topic.label}"
        body = f"{subject} est {value}."
    return {"label": f"{claim.topic.label} · {claim.value}", "message": (prefix + period + body).capitalize()}


def preference_options(text: str, observed_at: str) -> list[dict[str, str]]:
    """Propose uniquement des reformulations dont chaque choix est reconnu."""
    if "\n" in text.strip() or "\r" in text.strip():
        return []
    text = re.sub(UPDATE_SUFFIX, "", _normalize(text), flags=re.IGNORECASE)
    choices = [
        claim for topic in TOPICS
        if (claim := _parse_claim(text, observed_at, antecedent=topic)) is not None and claim.tense == "present"
    ]
    if choices:
        return [proposal_for_claim(claim) for claim in choices]

    # Chaque alternative doit être une valeur entière du même domaine.
    head = re.fullmatch(r"(?P<first>.+?)\s+ou\s+(?P<rest>.+)", text)
    if not head:
        return []
    first = _parse_claim(head["first"], observed_at)
    if first is None or first.tense != "present":
        return []
    choices = [first]
    for alternative in re.split(r"\s+ou\s+", head["rest"]):
        match = re.fullmatch(rf"{ARTICLE}(?P<value>[\w -]+?){REMEMBER}", alternative)
        value = normalized_value(first.topic, match["value"]) if match else None
        if value is None or len(choices) >= 5:
            return []
        if value not in {claim.value for claim in choices}:
            choices.append(replace(first, value=value, quote=alternative))
    return [proposal_for_claim(claim) for claim in choices] if len(choices) > 1 else []


def covers_date(memory: dict, requested: str, precision: str) -> bool:
    start = memory["period_start"]
    if start is None or not (memory["favorite_attested"] or memory["general"]):
        return False
    if memory["period_kind"] == "at":
        return start[:4] == requested if precision == "year" else start == requested
    if memory["period_kind"] != "since":
        return False
    observed = observation_date(memory["observed_at"])
    if observed is None:
        return False
    if precision == "year":
        return start[:4] <= requested <= f"{observed.year:04d}"
    if memory["period_precision"] == "year":
        return start < requested[:4] and requested <= observed.isoformat()
    return start <= requested <= observed.isoformat()


def _evidence_bounds(memory: dict) -> tuple[str, str] | None:
    """Bornes de comparaison internes, à la précision de la déclaration."""
    start = memory["period_start"]
    if start is None or not (memory["favorite_attested"] or memory["general"]):
        return None
    first = f"{start}-01-01" if memory["period_precision"] == "year" else start
    if memory["period_kind"] == "at":
        last = f"{start}-12-31" if memory["period_precision"] == "year" else start
    else:
        observed = observation_date(memory["observed_at"])
        if observed is None:
            return None
        last = observed.isoformat()
    return first, last


def disputed_periods(memories: list[dict]) -> set[int]:
    dated = [(memory, _evidence_bounds(memory)) for memory in memories]
    disputable = [(memory, bounds) for memory, bounds in dated if bounds is not None]
    conflicting_ids = set()
    for index, (memory, (first, last)) in enumerate(disputable):
        for other, (other_first, other_last) in disputable[index + 1:]:
            if (memory["topic"] == other["topic"] and memory["value"] != other["value"]
                    and max(first, other_first) <= min(last, other_last)):
                conflicting_ids.update((memory["id"], other["id"]))
    return conflicting_ids
