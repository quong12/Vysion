"""Valeurs interprétées, au-dessus des preuves et révisions SQLite existantes."""

import json
import re
from contextlib import closing

from app.memory.jobs import connect_existing
from app.memory.review import _decode_review, _verify_provenance
from app.memory.sources import SourceChangedError


def initialize_assertions(conn):
    # Le candidat conserve la preuve, les dates, la succession et le cycle de vie.
    # Une assertion ajoute uniquement le contenu sémantique indépendant du parseur.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_assertions (
            candidate_id INTEGER PRIMARY KEY REFERENCES memory_candidates(id) ON DELETE CASCADE,
            subject TEXT NOT NULL,
            predicate TEXT NOT NULL,
            object_json TEXT NOT NULL CHECK (json_valid(object_json)),
            polarity INTEGER NOT NULL CHECK (polarity IN (-1, 1)),
            modality TEXT NOT NULL CHECK (modality IN ('declared', 'reported', 'fiction', 'hypothetical', 'inferred')),
            interpreter_version TEXT NOT NULL,
            search_text TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_assertions_fts
        USING fts5(search_text, tokenize='unicode61 remove_diacritics 2')
    """)
    # FTS5 dispose de son propre effacement interne depuis SQLite 3.42.
    conn.execute("INSERT INTO memory_assertions_fts(memory_assertions_fts, rank) VALUES ('secure-delete', 1)")
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS index_memory_assertion AFTER INSERT ON memory_assertions
        BEGIN
            INSERT INTO memory_assertions_fts(rowid, search_text) VALUES (new.candidate_id, new.search_text);
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS unindex_memory_assertion AFTER DELETE ON memory_assertions
        BEGIN
            DELETE FROM memory_assertions_fts WHERE rowid = old.candidate_id;
        END
    """)


def save_preference_assertion(conn, candidate_id, claim, version):
    from app.memory.preference_language import DOMAIN_ALIASES, FAVORITES_BY_TASTE

    favorite = FAVORITES_BY_TASTE.get(claim.topic, claim.topic)
    terms = " ".join(DOMAIN_ALIASES[favorite])
    conn.execute("""
        INSERT INTO memory_assertions (candidate_id, subject, predicate, object_json, polarity, modality,
                                       interpreter_version, search_text)
        VALUES (?, 'self', ?, ?, 1, 'declared', ?, ?)
        ON CONFLICT(candidate_id) DO NOTHING
    """, (
        candidate_id, claim.topic.label,
        json.dumps({"value": claim.value, "favorite_attested": claim.favorite_attested}, ensure_ascii=False),
        version, f"memoirepersonnelle {terms} {claim.topic.label} {claim.value}",
    ))


STOPWORDS = frozenset("""
    a au aux ai as c ce ces cet cette d de des dis du elle en est et il j je l la le les
    leur lui m ma me mes moi mon n ne nos notre on ou par pas peux plus pour qu quand que quel quelle
    quels quelles qui rappelle s sa sans se ses si suis sur t ta te tes toi ton tu un une vos vous y
    aime aimes adore adorais adoré adorais aimais favori favorite favoris favorits préféré préférée
    préférés préfère préfères préférer préférences préférence goût goûts plutot plutôt plaît plaisait
    souviens souvenir remembers remember connais sais choisi choisir donne suggère prenais plaît
""".split())


def assertion_search_query(text: str) -> str:
    terms = dict.fromkeys(word for word in re.findall(r"[^\W_]+", text.casefold())
                          if len(word) >= 3 and word not in STOPWORDS)
    return " OR ".join(f'"{term}"' for term in list(terms)[:32])


def search_assertions(db_path, text: str, *, predicate: str | None = None, fallback: str | None = None, whole_profile: bool = False) -> list[dict]:
    """Retourne seulement les assertions personnelles actuelles avec preuve vérifiée."""
    from app.memory.review import REVIEW_QUERY

    query = assertion_search_query(text)
    if re.fullmatch(
        r"(?:que sais[- ]tu (?:sur|de) moi|qu'est-ce que tu sais (?:sur|de) moi|"
        r"quels? souvenirs? as[- ]tu (?:sur|de) moi)[ ?!.]*",
        text.casefold().replace("’", "'").strip(),
    ):
        query = "memoirepersonnelle"
    with closing(connect_existing(db_path, read_only=True)) as conn, conn:
        conn.execute("BEGIN")
        eligible = """
            JOIN memory_assertions AS a ON a.candidate_id = c.id
            {join}
            WHERE {match} a.subject = 'self' AND a.modality = 'declared'
              AND c.pipeline_version <> '0.14' AND (? IS NULL OR a.predicate IN (?, ?))
              AND c.temporal_status = 'current' AND r.status = 'approved' AND r.edited_content IS NULL
              AND revoked.source_message_id IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM memory_candidates AS conflict
                  LEFT JOIN memory_retractions AS withdrawal ON withdrawal.source_message_id = conflict.source_message_id
                  WHERE conflict.preference_topic = c.preference_topic AND conflict.temporal_status = 'conflicted'
                    AND withdrawal.source_message_id IS NULL
              )
        """
        rows = []
        if whole_profile:
            rows = conn.execute(REVIEW_QUERY + eligible.format(join="", match="") + " ORDER BY c.id DESC LIMIT 5",
                                (None, None, None)).fetchall()
        if not whole_profile or len(rows) >= 5:
            if not query:
                return []
            rows = conn.execute(
                REVIEW_QUERY + eligible.format(
                    join="JOIN memory_assertions_fts ON memory_assertions_fts.rowid = a.candidate_id",
                    match="memory_assertions_fts MATCH ? AND",
                ) + " ORDER BY a.predicate IS ? DESC, bm25(memory_assertions_fts), c.id DESC LIMIT 6",
                (query, predicate, predicate, fallback, predicate),
            ).fetchall()
        if not whole_profile and predicate and any(row["preference_topic"] == predicate for row in rows):
            rows = [row for row in rows if row["preference_topic"] == predicate]
        hits = []
        for row in rows:
            try:
                review = _decode_review(row)
                _verify_provenance(conn, review)
            except SourceChangedError:
                continue
            hits.append({
                "id": review["id"], "content": review["content"],
                "source_message_id": review["source_message_id"], "status": "current",
                "modality": "declared", "declared_at": review["source_created_at"],
                "period": review["period_text"], "period_start": review["period_start"],
                "period_precision": review["period_precision"],
            })
        return hits
