"""Déclarations auto-validées par une règle locale, avec la révision existante."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from app.conversation.store import now
from app.evaluation.extraction import find_source_spans
from app.memory.assertions import save_preference_assertion
from app.memory.candidates import insert_candidate
from app.memory.jobs import connect_existing
from app.memory.preference_language import (
    ARTICLE, CONFIRM_PREFIX, DOMAIN_ALIASES, GENERAL_NOUNS, GENERAL_PREFERENCES, PREFERENCES,
    REMEMBER_COMMAND, REMEMBER_SUFFIX, TOPICS,
    Claim, Preference, _accent_pattern, _normalize, audit_legacy_claims, disputed_periods, favorite_subject,
    normalized_value, observation_date, parse_change, parse_claims, parse_declaration, preference_options, proposal_for_claim,
)
from app.memory.review import (
    REVIEW_QUERY, ReviewConflictError, _decode_review, _verify_provenance, write_review,
)
from app.memory.sources import SourceChangedError, content_digest, read_source_message


RULE = "regle-preference-fr"
RULE_VERSION = "1"
PIPELINE = "0.12"
PREVIOUS_PIPELINE = "0.11"
LEGACY_PIPELINE = "0.10"

FICTION_START = re.compile(
    r"\b(?:jeu de r[oô]le|role[ -]?play|jouons (?:un|à)|on joue (?:un|à)|"
    r"je joue (?:le rôle|un personnage)|je vais jouer|"
    r"je vais (?:incarner|faire semblant)|faisons semblant)\b"
)
FICTION_INLINE = re.compile(r"\bdans (?:cette fiction|mon roman|cette histoire|ce scénario)\b")
FICTION_END = re.compile(
    r"^(?:fin (?:du|de) (?:jeu de r[oô]le|role[ -]?play|la fiction)|"
    r"hors (?:jeu de r[oô]le|role[ -]?play)|retour (?:à la réalité|au réel)|"
    r"je (?:parle|reparle) (?:en mon nom|de moi))\b"
)
REPORTED_START = re.compile(
    r"\b(?:je (?:vais |te |vous )*(?:recopier|citer|rapporter|retranscrire)|"
    r"voici (?:ce (?:que|qu')|(?:les|ses) paroles|une citation)|"
    r"je (?:cite|recopie|rapporte)|m'a (?:dit|écrit|envoyé))\b"
)


def pending_memory_scope(previous):
    """Cadre du prochain message, à partir des messages utilisateur du plus récent au plus ancien."""
    reported = False
    for index, (content, scope) in enumerate(previous):
        if scope is not None:
            if scope == "fiction":
                return "fiction"
            reported = index == 0 and scope == "reported_next"
            break
        context = _normalize(content)
        if index == 0 and REPORTED_START.search(context):
            reported = True
        if FICTION_END.search(context):
            break
        if FICTION_START.search(context):
            return "fiction"
    return "reported_next" if reported else "personal"


def memory_scope(conn, source):
    text = _normalize(source["content"])
    if FICTION_END.search(text):
        return "personal"
    if FICTION_START.search(text):
        return "fiction"
    previous = conn.execute("""
        SELECT content, memory_scope FROM conversation_messages
        WHERE conversation_id = ? AND role = 'user' AND id < ?
        ORDER BY id DESC
    """, (source["conversation_id"], source["id"]))
    pending = pending_memory_scope(previous)
    if pending == "fiction":
        return "fiction"
    if REPORTED_START.search(text):
        return "reported_next" if text.endswith(":") or text.startswith("je vais ") else "reported"
    if FICTION_INLINE.search(text):
        return "fiction_turn"
    if re.match(r"""^(?:si |et si |supposons|imaginons|[«"“]|ne (?:change|modifie|remplace) pas\b)""", text):
        # Une commande encadrant une citation est analysée séparément par la règle.
        return "hypothetical"
    return "reported" if pending == "reported_next" else "personal"


@dataclass(frozen=True)
class Correction:
    topic: Preference | None = None
    value: str | None = None
    replacement: tuple[Preference, str, str] | None = None
    erase_history: bool = False
    requires_reference: bool = False
    explicit_reference: bool = False


ERROR_PREFIX = r"(?:tu t'es trompé|tu te trompes|en fait|petite correction)"
TEST = r"c'[ée]tait (?:(?:juste|seulement) )?(?:un test|pour (?:te )?tester|fictif|inventé)"
DENIED_TASTE = r"je n'ai jamais aim[ée]"
TEST_SEPARATOR = rf"(?:\s*[,;:.!]\s*| (?={DENIED_TASTE} ))"
FORGET = r"(?:oublie|retire|supprime|rétracte)"
GENERIC_TARGET = r"(?:ça|cela|cette information|ce souvenir|cette préférence)"
REFERENCE_COMMAND = rf"{FORGET}(?:[- ](?:le|la)| {GENERIC_TARGET})(?: de ta mémoire)?"
WITHDRAWAL_REPLY = "J’ai supprimé cette préférence de ma mémoire active. Le message d’origine reste dans l’historique."
ALREADY_WITHDRAWN_REPLY = "Ce souvenir a déjà été retiré de la mémoire active."
CLARIFY_REPLY = (
    "Je n’ai pas pu identifier un seul souvenir actif. Quel souvenir veux-tu retirer ? Précise la préférence ou sa valeur, "
    "ou choisis le souvenir dans « Mémoire personnelle »."
)


def parse_correction(text: str) -> Correction | None:
    """Reconnaît des demandes directes dont la cible peut être vérifiée localement."""
    if "\n" in text.strip() or "\r" in text.strip():
        return None

    # Isoler uniquement une nouvelle déclaration affirmative et entière.
    replacement = None
    parts = re.split(r";\s*|[.!]\s+|,?\s+mais\s+", text, flags=re.IGNORECASE)
    if len(parts) > 1:
        quote = parts[-1].strip()
        declaration = parse_declaration(quote)
        if declaration and not declaration[2]:
            replacement = (*declaration[:2], quote)
            text = text[:text.rfind(quote)]

    text = _normalize(text).strip(" .!;:,")
    if re.fullmatch(
        r"(?:efface|supprime|effacer|supprimer) (?:toutes? (?:les )?traces?(?: de .+)?"
        r"|(?:mon |l')historique(?: de .+)?|le message(?: source| d'origine)?)",
        text,
    ):
        return Correction(erase_history=True)

    text = re.sub(rf"^{ERROR_PREFIX}\s*[,;:.!]\s*", "", text).strip()
    test_context = bool(re.match(rf"^{TEST}(?:{TEST_SEPARATOR}|$)", text))
    text = re.sub(rf"^{TEST}{TEST_SEPARATOR}", "", text)
    text, explicit_suffix = re.subn(rf"\s*[,;:.!]\s*{REFERENCE_COMMAND}$", "", text)
    test_suffix = re.search(rf"\s*[,;:.!]\s*{TEST}$", text)
    if test_suffix:
        test_context = True
        text = text[:test_suffix.start()]
    text = text.strip(" .!;:,")
    if test_context:
        denied = re.fullmatch(rf"{DENIED_TASTE} {ARTICLE}(?P<value>[\w -]+)", text)
        if denied and any(normalized_value(topic, denied["value"]) for topic in PREFERENCES):
            return Correction(value=denied["value"], replacement=replacement)
    if re.match(rf"^{FORGET}\b", text):
        text = re.sub(r"(?:\s*,\s*|\s+)(?:stp|svp|s'il te plaît|s'il vous plaît)$", "", text)

    declaration = parse_declaration(text)
    if declaration and declaration[2]:
        return Correction(declaration[0], declaration[1], replacement)

    for topic in PREFERENCES:
        subject = favorite_subject(topic)
        values = "|".join(map(re.escape, sorted(topic.values)))
        favorite = rf"{subject}|{topic.possessive} préféré[e]?"
        if test_context:
            favorite += r"|favori(?:te)?"
        never = re.fullmatch(rf"{ARTICLE}(?P<value>{values}) n'a jamais été (?:{favorite})", text)
        if never:
            return Correction(topic, never["value"], replacement)
        match = re.fullmatch(
            rf"je n'ai (?:pas|plus) pour {topic.label} {ARTICLE}(?P<value>{values})",
            text,
        )
        if match:
            return Correction(topic, match["value"], replacement)
        if re.fullmatch(rf"{FORGET} {subject}(?: de ta mémoire)?", text) or (
            test_context and re.fullmatch(rf"ce n'est (?:pas|plus) {subject}", text)
        ):
            return Correction(topic, replacement=replacement)

    explicit_reference = re.fullmatch(rf"{REFERENCE_COMMAND}(?: et {REFERENCE_COMMAND})?", text)
    if explicit_reference or re.fullmatch(
        rf"{ERROR_PREFIX}|{TEST}"
        rf"|(?:non(?:,\s*| ))?c'est faux|ce (?:souvenir|que tu as retenu) est faux"
        rf"|ce n'est (?:pas|plus) (?:mon|ma) [\w ]+",
        text,
    ):
        return Correction(
            replacement=replacement, requires_reference=True, explicit_reference=bool(explicit_reference or explicit_suffix),
        )

    named_test = re.fullmatch(rf"{ARTICLE}(?P<value>[\w -]+?) était (?:(?:juste|seulement) )?un test", text)
    if named_test and any(named_test["value"] in topic.values for topic in PREFERENCES):
        return Correction(value=named_test["value"], replacement=replacement, requires_reference=True)

    value_match = re.fullmatch(
        rf"(?:ce que tu as (?:retenu|mémorisé|enregistré) sur {ARTICLE}(?P<false_value>[\w -]+?)"
        rf" est (?:faux|inexact|incorrect)|{FORGET} (?:le souvenir (?:sur|du|de) )?"
        rf"{ARTICLE}(?P<forgotten_value>[\w -]+?)(?: de ta mémoire)?)",
        text,
    )
    if value_match:
        value = value_match["false_value"] or value_match["forgotten_value"]
        if value not in {"ça", "cela", "cette information", "ce souvenir", "cette préférence"}:
            return Correction(value=value, replacement=replacement)

    return None


def recall_topic(text: str) -> tuple[Preference, bool, bool] | None:
    """Propriété demandée, réponse courte, repli possible sur le favori explicite."""
    text = _normalize(text).rstrip(" ?!.")
    one_word = False
    short_request = re.search(r"(?:[,;?.! ]+)\s*(?:r[ée]ponds )?en un mot$", text)
    if short_request:
        text = text[:short_request.start()]
        one_word = True
    text = re.sub(r" d[ée]j[àa]$", "", text)
    for item in PREFERENCES:
        subject = favorite_subject(item)
        taste = GENERAL_PREFERENCES[item]
        domain = "|".join(map(_accent_pattern, DOMAIN_ALIASES[item]))
        tastes = f"mes {_accent_pattern(taste.label)}"
        noun = GENERAL_NOUNS[taste]
        if re.fullmatch(
            rf"(?:quels sont |rappelle-moi )?{tastes}|"
            rf"(?:quels|quelles) sont mes pr[ée]f[ée]rences (?:en mati[èe]re )?"
            rf"(?:d'|de |pour les ){noun}", text,
        ):
            return taste, one_word, False
        verb = r"(?:pr[ée]f[èeé]re|pr[ée]f[ée]rais|aimais)"
        question = rf"(?P<which>quel(?:le)?s?) (?:{domain})"
        match = re.fullmatch(rf"{question} (?:(?:est-ce )?que )?je {verb}", text)
        if not match:
            match = re.fullmatch(rf"je {verb} {question}", text)
        if match:
            flexible = not match["which"].endswith("s")
            return taste, one_word, flexible
        if re.fullmatch(
            rf"(?:(?:tu sais|sais-tu|tu te rappelles) )?{item.question} est {subject}|"
            rf"c'est quoi {subject}|{subject}|"
            rf"(?:tu te souviens de|te souviens-tu de|tu te rappelles(?: de)?) {subject}|"
            rf"(?:dis-moi|rappelle-moi) {subject}",
            text,
        ):
            return item, one_word, False
    return None


def related_topic(text: str) -> Preference | None:
    text = _normalize(text)
    request = re.fullmatch(
        r"(?:propose|suggère|donne|recommande|imagine|écris)[\w\s'’-]+"
        r"(?:en lien avec|à partir de|sur le thème de) (?P<subject>[\w ']+)[.?!]?",
        text,
    )
    if request is None:
        return None
    for item in PREFERENCES:
        if re.fullmatch(favorite_subject(item), request["subject"]):
            return item
        taste = GENERAL_PREFERENCES[item]
        if re.fullmatch(rf"mes {_accent_pattern(taste.label)}", request["subject"]):
            return taste
    return None


def _antecedent(conn, source):
    from app.memory.preference_recall import _parse_request

    previous = conn.execute("""
        SELECT role, content, created_at, id, memory_candidate_ids FROM conversation_messages
        WHERE conversation_id = ? AND id < ? ORDER BY id DESC LIMIT 2
    """, (source["conversation_id"], source["id"])).fetchall()
    if len(previous) != 2 or [row["role"] for row in previous] != ["assistant", "user"]:
        return None
    request = previous[1]
    if conn.execute("""
        SELECT 1 FROM memory_retractions WHERE ? IN (source_message_id, correction_message_id)
        UNION ALL SELECT 1 FROM memory_partial_retractions WHERE source_message_id = ?
        UNION ALL SELECT 1 FROM memory_candidates WHERE temporal_correction_id = ?
    """, (request["id"],) * 3).fetchone():
        return None
    if request["memory_candidate_ids"]:
        latest = json.loads(request["memory_candidate_ids"])[-1]
        return next((
            topic for memory in _read_timeline(conn)
            if memory["id"] == latest and memory["status"] == "current"
            for topic in TOPICS if topic.label == memory["topic"]
        ), None)
    recalled = _parse_request(request["content"])
    if recalled and recalled.topic:
        return recalled.topic
    claims = parse_claims(request["content"], request["created_at"])
    return claims[-1].topic if claims else None


def _claim_for_review(conn, review):
    source = _verify_provenance(conn, review)
    timestamp = review["source_created_at"]
    if review["pipeline_version"] == PIPELINE:
        # Pour une ellipse déjà validée, la propriété choisie est persistée.
        # Relire cette source ne dépend plus de l'état courant de l'ancien échange.
        topic = next((item for item in TOPICS if item.label == review["preference_topic"]), None)
        claims = parse_claims(source, timestamp, antecedent=topic)
    elif review["pipeline_version"] == PREVIOUS_PIPELINE:
        claims = audit_legacy_claims(source, timestamp)
    else:
        claims = parse_claims(source, timestamp, legacy=True)
    if not claims:
        change = parse_change(source)
        if change and change.claim.quote == review["content"]:
            claim = change.claim
            general = GENERAL_PREFERENCES[claim.topic]
            return replace(claim, topic=general, favorite_attested=False) if general.label == review["preference_topic"] else claim
        correction = parse_correction(source)
        if correction and correction.replacement:
            topic, value, quote = correction.replacement
            claims = (Claim(topic, value, quote),)
    return next((claim for claim in claims if claim.quote == review["content"]), None)


def _stored_claim(conn, review):
    stored = conn.execute("""
        SELECT object_json, predicate FROM memory_assertions WHERE candidate_id = ?
    """, (review["id"],)).fetchone()
    if stored is None:
        return _claim_for_review(conn, review)
    _verify_provenance(conn, review)
    topic = next((item for item in TOPICS if item.label == stored["predicate"]), None)
    if topic is None:
        return None
    data = json.loads(stored["object_json"])
    return Claim(topic, data["value"], review["content"], favorite_attested=data["favorite_attested"])


def _read_timeline(conn, topic=None, *, retracted=False):
    rows = conn.execute(REVIEW_QUERY + """
        WHERE c.preference_topic IS NOT NULL AND (? IS NULL OR c.preference_topic = ?)
          AND c.extractor_model = ? AND c.extractor_version = ?
          AND c.pipeline_version IN (?, ?, ?) AND r.status = 'approved' AND r.edited_content IS NULL
          AND (c.temporal_status = 'retracted' OR revoked.source_message_id IS NOT NULL) = ?
        ORDER BY c.source_message_id, c.id
    """, (topic, topic, RULE, RULE_VERSION, LEGACY_PIPELINE, PREVIOUS_PIPELINE, PIPELINE, retracted))
    memories = []
    for row in rows:
        try:
            review = _decode_review(row)
            claim = _stored_claim(conn, review)
        except SourceChangedError:
            continue
        if claim is None or (not retracted and claim.topic.label != review["preference_topic"]):
            continue
        memories.append({
            "id": review["id"], "topic": claim.topic.label, "value": claim.value,
            "content": review["content"], "source_message_id": review["source_message_id"],
            "source_conversation_id": review["source_conversation_id"],
            "observed_at": review["source_created_at"], "recorded_at": review["extracted_at"],
            "status": "retracted" if retracted else review["temporal_status"],
            "period_kind": review["period_kind"], "period_text": review["period_text"],
            "period_start": review["period_start"], "period_precision": review["period_precision"],
            "superseded_by": review["superseded_by"], "favorite_attested": claim.favorite_attested,
            "general": claim.topic.general,
            **({"retraction_reason": review["retraction_reason"], "retracted_at": review["retracted_at"]} if retracted else {}),
        })
    return memories


def recall_preference(db_path: str | Path, item: Preference) -> dict | None:
    memories = preference_timeline(db_path, item)
    if any(memory["status"] == "conflicted" for memory in memories):
        return None
    return next((memory for memory in memories if memory["status"] == "current"), None)


def preference_timeline(db_path: str | Path, item: Preference | None = None) -> list[dict]:
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        return _read_timeline(conn, item.label if item else None)


def list_preferences(db_path: str | Path, *, retracted=False) -> list[dict]:
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        memories = _read_timeline(conn, retracted=retracted)
    conflicts = {memory["topic"] for memory in memories if memory["status"] == "conflicted"}
    contested_periods = disputed_periods(memories)
    return [
        {
            **memory,
            "status": "conflicted" if memory["status"] == "current" and memory["topic"] in conflicts else memory["status"],
            "period_disputed": memory["id"] in contested_periods,
        }
        for memory in memories if memory["status"] != "corroborated"
    ]


def _mark_sources_retracted(conn, source_ids, correction_id):
    conn.executemany("""
        INSERT INTO memory_retractions (source_message_id, correction_message_id, retracted_at)
        VALUES (?, ?, ?) ON CONFLICT(source_message_id) DO NOTHING
    """, ((source_id, correction_id, now()) for source_id in source_ids))
    conn.execute("""
        UPDATE memory_candidates SET current_preference_key = NULL
        WHERE current_preference_key IS NOT NULL AND source_message_id IN (
            SELECT source_message_id FROM memory_retractions
        )
    """)


def _plain_duplicates(conn, topic, value, through_id):
    """Inclut les répétitions sans période encore absentes de la mémoire structurée."""
    for row in conn.execute("""
        SELECT id, content FROM conversation_messages AS m
        WHERE role = 'user' AND id <= ? AND NOT EXISTS (
            SELECT 1 FROM memory_candidates
            WHERE source_message_id = m.id AND preference_topic IS NOT NULL
              AND (temporal_status <> 'corroborated' OR period_kind IS NOT NULL)
        )
    """, (through_id,)):
        if parse_declaration(row["content"]) == (topic, value, False):
            yield row["id"]


def _retract_memory(conn, memory, *, correction_id=None, include_duplicates=False, reason=None):
    source_id = memory["source_message_id"]
    if include_duplicates and memory["status"] == "current" and memory["period_kind"] is None:
        topic = next(item for item in TOPICS if item.label == memory["topic"])
        _mark_sources_retracted(conn, list(_plain_duplicates(conn, topic, memory["value"], correction_id - 1)), correction_id)
    siblings = conn.execute("""
        SELECT 1 FROM memory_candidates
        WHERE source_message_id = ? AND preference_topic IS NOT NULL AND id <> ?
    """, (source_id, memory["id"])).fetchone()
    if siblings:
        conn.execute("INSERT OR IGNORE INTO memory_partial_retractions VALUES (?)", (source_id,))
    else:
        _mark_sources_retracted(conn, (source_id,), correction_id)
    conn.execute("""
        UPDATE memory_candidates SET temporal_status = 'retracted', current_preference_key = NULL,
            temporal_retracted_at = ?, temporal_correction_id = ?, retraction_reason = ?
        WHERE id = ?
    """, (now(), correction_id, reason, memory["id"]))


def _retract_attestations(conn, memory, timeline, *, correction_id=None, reason=None):
    """Un retrait couvre aussi les confirmations successives de la même entrée."""
    linked_ids = {memory["id"]}
    for related in reversed(timeline):
        if (related["status"] == "corroborated" and related["topic"] == memory["topic"]
                and related["value"] == memory["value"] and related["superseded_by"] in linked_ids):
            linked_ids.add(related["id"])
            _retract_memory(conn, related, correction_id=correction_id, reason=reason)
    _retract_memory(conn, memory, correction_id=correction_id, include_duplicates=correction_id is not None, reason=reason)


def retract_preference(db_path: str | Path, candidate_id: int) -> None:
    retract_preferences(db_path, [candidate_id])


def retract_preferences(db_path: str | Path, candidate_ids: list[int], *, reason=None) -> list[int]:
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        timeline = _read_timeline(conn)
        available = {memory["id"]: memory for memory in timeline if memory["status"] != "corroborated"}
        ids = list(dict.fromkeys(candidate_ids))
        if not ids or any(candidate_id not in available for candidate_id in ids):
            raise ReviewConflictError("Un souvenir a changé ou a déjà été retiré. Actualise la liste.")
        for candidate_id in ids:
            _retract_attestations(conn, available[candidate_id], timeline, reason=reason)
        return ids


def migrate_legacy_preferences(db_path: str | Path) -> None:
    """Conserve les identifiants et les décisions de V0.10 sans relire tout le dialogue."""
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(REVIEW_QUERY + """
            WHERE c.extractor_model = ? AND c.extractor_version = ? AND c.pipeline_version = ?
              AND c.current_preference_key IS NOT NULL AND c.preference_topic IS NULL
              AND r.status = 'approved' AND r.edited_content IS NULL AND revoked.source_message_id IS NULL
        """, (RULE, RULE_VERSION, LEGACY_PIPELINE)).fetchall()
        for row in rows:
            try:
                review = _decode_review(row)
                source = _verify_provenance(conn, review)
            except SourceChangedError:
                continue
            declaration = parse_declaration(review["content"])
            if declaration is None or declaration[0].label != review["current_preference_key"]:
                continue
            topic, value, negative = declaration
            if negative and source.strip() == review["content"]:
                message_id = review["source_message_id"]
                earlier = list(_plain_duplicates(conn, topic, value, message_id - 1))
                _mark_sources_retracted(conn, earlier, message_id)
                conn.execute("UPDATE memory_candidates SET current_preference_key = NULL WHERE id = ?", (review["id"],))
            elif not negative and _claim_for_review(conn, review):
                conn.execute("""
                    UPDATE memory_candidates SET preference_topic = ?, temporal_status = 'current' WHERE id = ?
                """, (topic.label, review["id"]))
        for row in conn.execute(REVIEW_QUERY + """
            WHERE c.extractor_model = ? AND c.extractor_version = ? AND c.pipeline_version = ?
              AND c.preference_topic IS NOT NULL AND c.temporal_status <> 'retracted'
              AND r.status = 'approved' AND r.edited_content IS NULL AND revoked.source_message_id IS NULL
        """, (RULE, RULE_VERSION, PREVIOUS_PIPELINE)).fetchall():
            try:
                review = _decode_review(row)
                claim = _claim_for_review(conn, review)
            except SourceChangedError:
                continue
            if claim and claim.topic.general and claim.topic.label != review["preference_topic"]:
                conn.execute("""
                    UPDATE memory_candidates SET preference_topic = ?, temporal_status = 'uncertain',
                        current_preference_key = NULL, superseded_by = NULL WHERE id = ?
                """, (claim.topic.label, review["id"]))


def backfill_assertions(db_path: str | Path) -> tuple[int, list[int]]:
    """Matérialise les valeurs interprétables sur une copie explicitement choisie."""
    unresolved = []
    count = 0
    with closing(connect_existing(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in conn.execute(REVIEW_QUERY + """
            LEFT JOIN memory_assertions AS a ON a.candidate_id = c.id
            WHERE c.preference_topic IS NOT NULL AND r.status = 'approved' AND r.edited_content IS NULL
              AND a.candidate_id IS NULL AND c.extractor_model = ? AND c.extractor_version = ?
              AND c.pipeline_version IN (?, ?, ?) ORDER BY c.id
        """, (RULE, RULE_VERSION, LEGACY_PIPELINE, PREVIOUS_PIPELINE, PIPELINE)):
            try:
                review = _decode_review(row)
                claim = _claim_for_review(conn, review)
            except SourceChangedError:
                claim = None
            if not claim or claim.topic.label != row["preference_topic"]:
                unresolved.append(row["id"])
                continue
            save_preference_assertion(conn, row["id"], claim, f"{RULE}:{RULE_VERSION}:{row['pipeline_version']}")
            count += 1
    return count, unresolved


def _save_preference(conn, source, claim, status):
    recorded_at = now()
    conn.execute("""
        INSERT INTO memory_extraction_jobs (
            message_id, conversation_id, pipeline_version, status, attempts,
            extractor_model, extractor_version, created_at
        ) VALUES (?, ?, ?, 'done', 1, ?, ?, ?)
        ON CONFLICT (message_id, pipeline_version) DO NOTHING
    """, (source["id"], source["conversation_id"], PIPELINE, RULE, RULE_VERSION, recorded_at))
    job = conn.execute("""
        SELECT id FROM memory_extraction_jobs WHERE message_id = ? AND pipeline_version = ?
    """, (source["id"], PIPELINE)).fetchone()
    candidate = insert_candidate(conn, (
        job["id"], source["id"], source["conversation_id"], source["role"], source["created_at"],
        content_digest(source["content"]), claim.quote, json.dumps(find_source_spans(source["content"], claim.quote)),
        RULE, RULE_VERSION, PIPELINE, recorded_at,
    ))
    if candidate.rowcount != 1:
        raise ReviewConflictError("La source n’est plus disponible pour la mémoire active.")
    candidate_id = candidate.lastrowid
    write_review(conn, candidate_id, 0, "approved")
    conn.execute("""
        UPDATE memory_candidates SET preference_topic = ?, temporal_status = ?, current_preference_key = ?,
            period_kind = ?, period_text = ?, period_start = ?, period_precision = ?
        WHERE id = ?
    """, (claim.topic.label, status, claim.topic.label if status == "current" else None,
          claim.period_kind, claim.period_text, claim.period_start, claim.period_precision, candidate_id))
    if PIPELINE not in (LEGACY_PIPELINE, PREVIOUS_PIPELINE):
        save_preference_assertion(conn, candidate_id, claim, f"{RULE}:{RULE_VERSION}:{PIPELINE}")
    return candidate_id


def _referenced_preference(conn, source, correction):
    previous = conn.execute("""
        SELECT role, content, source_message_id, memory_candidate_ids
        FROM conversation_messages
        WHERE conversation_id = ? AND id < ?
        ORDER BY id DESC LIMIT 2
    """, (source["conversation_id"], source["id"])).fetchall()
    if len(previous) != 2:
        return None
    answer, request = previous
    source_id = answer["source_message_id"]
    if answer["role"] != "assistant" or source_id is None or request["role"] != "user":
        return None
    if request["memory_candidate_ids"] is not None and not correction.explicit_reference:
        return None
    candidate_id = None
    recalled = None
    if answer["memory_candidate_ids"] is None:
        recalled = recall_topic(request["content"])
        if recalled is None:
            return None
    else:
        candidate_ids = json.loads(answer["memory_candidate_ids"])
        if not isinstance(candidate_ids, list) or len(candidate_ids) != 1 or type(candidate_ids[0]) is not int:
            return None
        candidate_id = candidate_ids[0]

    references = conn.execute(REVIEW_QUERY + """
        WHERE c.source_message_id = ? AND c.extractor_model = ? AND c.extractor_version = ?
          AND c.pipeline_version IN (?, ?, ?) AND r.status = 'approved' AND (? IS NULL OR c.id = ?)
        LIMIT 2
    """, (source_id, RULE, RULE_VERSION, LEGACY_PIPELINE, PREVIOUS_PIPELINE, PIPELINE, candidate_id, candidate_id)).fetchall()
    if len(references) != 1:
        return None
    try:
        reference = _decode_review(references[0])
        claim = _stored_claim(conn, reference)
    except SourceChangedError:
        return None
    if claim is None or (recalled and recalled[0] != claim.topic and not (
        recalled[2] and GENERAL_PREFERENCES.get(claim.topic) == recalled[0]
    )) or (
        correction.value is not None and normalized_value(claim.topic, correction.value) != claim.value
    ):
        return None
    return reference


def _record_correction(conn, source, correction):
    if correction.erase_history:
        return "Cette commande n’a effacé aucune donnée. Le retrait de la mémoire active conserve l’historique.", None
    reference = None
    if correction.requires_reference:
        reference = _referenced_preference(conn, source, correction)
        if reference is None:
            return CLARIFY_REPLY, None
        if reference["review_status"] == "retracted":
            return ALREADY_WITHDRAWN_REPLY, None

    candidates = _read_timeline(conn, correction.topic.label if correction.topic else None)
    matches = [
        memory for memory in candidates
        if memory["status"] != "corroborated"
        and (correction.value is not None or reference is not None or memory["status"] in ("current", "conflicted"))
        and (
            correction.value is None or correction.value == memory["value"]
            or any(topic.label == memory["topic"] and normalized_value(topic, correction.value) == memory["value"]
                   for topic in TOPICS)
        )
        and (reference is None or memory["id"] == reference["id"])
    ]
    if len(matches) > 1 or (correction.requires_reference and not matches):
        return CLARIFY_REPLY, None
    if not matches:
        return (
            "Je n’ai trouvé aucune préférence active correspondant à ta demande. "
            "Aucune préférence enregistrée n’a été modifiée.", None,
        )

    memory = matches[0]
    if correction.replacement:
        topic, value, quote = correction.replacement
        if topic.label != memory["topic"] or value == memory["value"]:
            return CLARIFY_REPLY, None
    _retract_attestations(conn, memory, candidates, correction_id=source["id"])
    if correction.replacement:
        recorded = _record_claims(conn, source, (Claim(topic, value, quote),))
        source_id = _link_claims(conn, source["id"], recorded)
        if recorded.status == "current":
            return f"{WITHDRAWAL_REPLY} J’ai enregistré « {value} » comme {topic.user_label}.", source_id
        return f"{WITHDRAWAL_REPLY} {CONFLICT_REPLY}", source_id
    return WITHDRAWAL_REPLY, None


CONFLICT_REPLY = (
    "J’ai des déclarations contradictoires pour cette préférence. "
    "Quelle est ta préférence actuelle ? Si ta préférence a changé, précise aussi ce que tu préférais avant."
)


def _retroactive_overlap(current, claim):
    if claim.period_kind != "since":
        return False
    observed = observation_date(current["observed_at"])
    if observed is None or claim.period_start is None:
        return True
    boundary = observed.isoformat() if claim.period_precision == "day" else f"{observed.year:04d}"
    return claim.period_start <= boundary


@dataclass(frozen=True)
class RecordedClaims:
    candidate_id: int
    status: str
    previous_id: int | None = None
    already_recorded: bool = False
    added_history: bool = False


def _same_preference(memory, claim):
    return memory["value"] == claim.value and all(
        memory[key] == getattr(claim, key)
        for key in ("period_kind", "period_start", "period_precision")
    ) and (memory["favorite_attested"] or not claim.favorite_attested)


def _record_claims(conn, source, claims, *, memories=None, replaces_current=False):
    claim = claims[-1]
    topic = claim.topic
    if memories is None:
        memories = _read_timeline(conn, topic.label)
    previous = claims[0] if len(claims) == 2 else None
    current = next((memory for memory in memories if memory["status"] == "current"), None)
    disputed = [memory for memory in memories if memory["status"] == "conflicted"]
    expected_previous = previous.value if previous else claim.contrasted_value
    replaces_preference = claim.transition or claim.revision

    if claim.tense == "past":
        status = "historical"
    elif (disputed and not replaces_preference) or (
        current and current["value"] != claim.value and (
            not (replaces_preference or claim.period_kind == "since") or _retroactive_overlap(current, claim)
            or (expected_previous is not None and current["value"] != expected_previous)
        )
    ):
        status = "conflicted"
    else:
        status = "current"

    text = source["content"].strip()
    explicit_reminder = REMEMBER_COMMAND.match(text) or re.search(rf"{REMEMBER_SUFFIX}[.!]?$", text, re.IGNORECASE)
    # Une commande répétée réutilise sa source. Une déclaration seule peut apporter une nouvelle attestation.
    can_reuse = status != "current" or (not disputed and (claim.topic.general or replaces_preference or explicit_reminder))
    for memory in memories if can_reuse else ():
        if (memory["status"] != status or not _same_preference(memory, claim)
                or (not claim.topic.general and memory["source_conversation_id"] != source["conversation_id"])):
            continue
        if previous is None or status != "current":
            return RecordedClaims(memory["id"], status, already_recorded=True)
        matching_past = next((
            old for old in memories if old["status"] == "historical" and old["superseded_by"] == memory["id"]
            and old["value"] == previous.value
            and (old["favorite_attested"] or not previous.favorite_attested)
            and (previous.period_kind is None or _same_preference(old, previous))
        ), None)
        if matching_past:
            return RecordedClaims(memory["id"], status, matching_past["id"], already_recorded=True)
        if claim.topic.general:
            previous_id = _save_preference(conn, source, previous, "historical")
            conn.execute("UPDATE memory_candidates SET superseded_by = ? WHERE id = ?", (memory["id"], previous_id))
            return RecordedClaims(memory["id"], status, previous_id, added_history=True)

    if status != "current":
        return RecordedClaims(_save_preference(conn, source, claim, status), status)

    previous_id = None
    reuse_current = previous and current and current["value"] == previous.value and (
        previous.period_kind is None or _same_preference(current, previous)
    ) and (not disputed or previous.favorite_attested or topic.general)
    if previous:
        previous_id = current["id"] if reuse_current else _save_preference(conn, source, previous, "historical")
    if disputed:
        conn.execute("""
            UPDATE memory_candidates SET temporal_status = 'uncertain'
            WHERE preference_topic = ? AND temporal_status = 'conflicted'
        """, (topic.label,))
    if current:
        if reuse_current or replaces_current:
            retired_status = "historical"
        elif current["value"] == claim.value or (
            previous and previous.favorite_attested and current["value"] == previous.value
        ):
            retired_status = "corroborated"
        elif claim.contrasted_value is not None:
            # « Ne préfère plus » confirme une préférence passée déjà attestée.
            # Une simple opposition ne précise pas si le souvenir était vrai auparavant.
            retired_status = "historical" if claim.previous_was_preferred else "uncertain"
        elif not claim.revision and not disputed and (previous is None or current["value"] == previous.value):
            retired_status = "historical"
        else:
            retired_status = "uncertain"
        conn.execute("""
            UPDATE memory_candidates SET temporal_status = ?, current_preference_key = NULL WHERE id = ?
        """, (retired_status, current["id"]))
        if retired_status == "historical" and previous_id is None:
            previous_id = current["id"]

    candidate_id = _save_preference(conn, source, claim, "current")
    conn.execute("UPDATE memory_candidates SET superseded_by = ? WHERE id IN (?, ?)",
                 (candidate_id, current["id"] if current else None, previous_id))
    return RecordedClaims(candidate_id, "current", previous_id)


def _resolve_change(conn, source, change, memories):
    claim = change.claim
    current = next((memory for memory in memories if memory["status"] == "current"), None)
    if not current:
        return None
    if current["value"] == change.old_value:
        # La demande identifie l'ancienne préférence en vigueur, même après une contradiction.
        return _record_claims(conn, source, (claim,), memories=memories, replaces_current=True)
    if current["value"] == claim.value and not any(memory["status"] == "conflicted" for memory in memories):
        for old in memories:
            if (old["status"] == "historical" and old["value"] == change.old_value
                    and old["superseded_by"] == current["id"]):
                return RecordedClaims(current["id"], "current", old["id"], already_recorded=True)
    return None


def _link_claims(conn, message_id, recorded):
    ids = [recorded.candidate_id]
    if recorded.previous_id is not None:
        ids.insert(0, recorded.previous_id)
    conn.execute("UPDATE conversation_messages SET memory_candidate_ids = ? WHERE id = ?",
                 (json.dumps(ids), message_id))
    return conn.execute("SELECT source_message_id FROM memory_candidates WHERE id = ?",
                        (recorded.candidate_id,)).fetchone()["source_message_id"]


def _offer_confirmation(conn, source, message, options):
    conn.execute("UPDATE conversation_messages SET preference_options = ? WHERE id = ?",
                 (json.dumps(options, ensure_ascii=False), source["id"]))
    return f"{message} Choisis une proposition, puis vérifie et envoie le texte.", None


def _was_retracted(conn, claim, *, tests_only=False):
    for row in conn.execute(REVIEW_QUERY + """
        WHERE c.extractor_model = ? AND c.extractor_version = ? AND c.pipeline_version IN (?, ?, ?)
          AND c.preference_topic IS NOT NULL
          AND (c.temporal_status = 'retracted' OR revoked.source_message_id IS NOT NULL)
          AND (? = 0 OR c.retraction_reason = 'test')
    """, (RULE, RULE_VERSION, LEGACY_PIPELINE, PREVIOUS_PIPELINE, PIPELINE, tests_only)):
        review = _decode_review(row)
        try:
            old = _stored_claim(conn, review)
        except SourceChangedError:
            continue
        if old is not None and old.topic == claim.topic and old.value == claim.value:
            return True
    return False


def _matching_changes(conn, change):
    favorite = change.claim.topic
    general = GENERAL_PREFERENCES[favorite]
    matches = []
    for topic in (favorite, general):
        memories = _read_timeline(conn, topic.label)
        current = next((memory for memory in memories if memory["status"] == "current"), None)
        if current is None:
            continue
        if current["value"] == change.old_value or (
            current["value"] == change.claim.value
            and not any(memory["status"] == "conflicted" for memory in memories)
            and any(old["status"] == "historical" and old["value"] == change.old_value
                    and old["superseded_by"] == current["id"] for old in memories)
        ):
            scoped = replace(change, claim=replace(
                change.claim, topic=topic, favorite_attested=not topic.general,
            ))
            matches.append((scoped, memories))
    return matches


def record_preference(conn: sqlite3.Connection, message_id: int, *, scope=None) -> tuple[str | None, int | None]:
    """Enregistre et révise les déclarations dans la transaction du message."""
    source = read_source_message(conn, message_id)
    if source["role"] != "user" or conn.execute("""
        SELECT 1 FROM memory_retractions WHERE source_message_id = ?
        UNION ALL SELECT 1 FROM memory_partial_retractions WHERE source_message_id = ?
        UNION ALL SELECT 1 FROM memory_candidates WHERE source_message_id = ? AND preference_topic IS NOT NULL
        UNION ALL SELECT 1 FROM conversation_messages WHERE id = ? AND memory_candidate_ids IS NOT NULL
    """, (message_id,) * 4).fetchone():
        return None, None
    text = source["content"]
    if (scope or memory_scope(conn, source)) != "personal":
        return None, None
    correction = parse_correction(text)
    if correction:
        return _record_correction(conn, source, correction)
    change = parse_change(text)
    if change:
        matches = _matching_changes(conn, change)
        if not matches:
            return (
                f"Aucun souvenir actif ne correspond à « {change.old_value} » pour ce remplacement. "
                "Aucun souvenir n’a été modifié.",
                None,
            )
        if len(matches) > 1:
            return _offer_confirmation(
                conn, source, "Plusieurs préférences correspondent. Laquelle veux-tu modifier ?",
                [proposal_for_claim(match.claim) for match, _ in matches],
            )
        change, memories = matches[0]
        recorded = _resolve_change(conn, source, change, memories)
        claims = (change.claim,)
    else:
        timestamp = source["created_at"]
        claims = parse_claims(text, timestamp) or parse_claims(text, timestamp, antecedent=_antecedent(conn, source))
        if not claims:
            options = preference_options(text, timestamp)
            if options:
                return _offer_confirmation(
                    conn, source, "Je n’ai pas pu déterminer à quelle valeur ou à quelle préférence tu fais référence.",
                    options,
                )
            return None, None
        withdrawn = [claim for claim in claims if _was_retracted(conn, claim, tests_only=claim.tense != "past")]
        if withdrawn and not CONFIRM_PREFIX.match(text.strip()):
            options = [{"label": "Confirmer cette nouvelle déclaration", "message": f"Je confirme : {text.strip()}"}]
            if len(claims) == 2 and claims[-1] not in withdrawn:
                options.append({
                    **proposal_for_claim(claims[-1]), "label": "Enregistrer uniquement la préférence actuelle",
                })
            return _offer_confirmation(
                conn, source, "Un souvenir correspondant à cette préférence a été retiré. "
                "Confirme qu’il s’agit d’une nouvelle déclaration.", options,
            )
        recorded = _record_claims(conn, source, claims)

    source_id = _link_claims(conn, message_id, recorded)
    if recorded.status == "conflicted":
        if claims[-1].contrasted_value is not None and claims[-1].transition:
            return (
                f"Le souvenir actif ne correspond pas à « {claims[-1].contrasted_value} ». "
                "Dis-moi ce que tu préfères désormais pour résoudre cette contradiction.",
                source_id,
            )
        return CONFLICT_REPLY, source_id
    topic, value = claims[-1].topic, claims[-1].value
    if recorded.added_history:
        return (
            f"J’ai enregistré « {claims[0].value} » parmi tes anciens goûts. "
            f"Ta préférence actuelle pour « {value} » était déjà enregistrée.", source_id,
        )
    if recorded.already_recorded:
        if recorded.status == "historical":
            return f"« {value} » figure déjà parmi tes anciennes préférences.", source_id
        if topic.general:
            return f"Ta préférence pour « {value} » est déjà enregistrée dans tes goûts.", source_id
        return f"« {value} » est déjà enregistré comme {topic.user_label}.", source_id
    if topic.general and recorded.status == "current":
        history = " Ta préférence précédente figure dans l’historique." if recorded.previous_id is not None else ""
        return f"J’ai enregistré localement ta préférence pour « {value} » dans tes {topic.label}.{history}", source_id
    if recorded.previous_id is not None:
        return (
            f"J’ai enregistré « {value} » comme {topic.user_label}. "
            "Ta préférence précédente figure dans l’historique.",
            source_id,
        )
    if recorded.status == "historical":
        period = claims[-1].period_text or "période non précisée"
        return f"J’ai enregistré « {value} » comme ancienne préférence pour « {topic.label} » ({period}).", source_id
    return f"J’ai enregistré localement « {value} » comme {topic.user_label}.", source_id
