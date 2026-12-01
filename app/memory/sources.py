"""Lecture et vérification des sources sur une connexion choisie par l'appelant."""

import hashlib
import sqlite3


class SourceChangedError(RuntimeError):
    """La source n'est plus celle qui a été transmise à l'extracteur."""


def content_digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def read_source_message(conn: sqlite3.Connection, source_message_id: int) -> dict:
    row = conn.execute("""
        SELECT m.id, m.conversation_id, m.role, m.content, m.created_at
        FROM conversation_messages AS m
        JOIN conversations AS c ON c.id = m.conversation_id
        WHERE m.id = ?
    """, (source_message_id,)).fetchone()
    if row is None:
        raise LookupError("Message source ou conversation introuvable.")
    return dict(zip(("id", "conversation_id", "role", "content", "created_at"), row))


def verify_source_message(conn: sqlite3.Connection, expected: dict) -> dict:
    """Relecture dans la transaction d'écriture, même pour zéro candidat."""
    try:
        current = read_source_message(conn, expected["id"])
    except LookupError as error:
        raise SourceChangedError("La source est devenue indisponible.") from error
    current["content_sha256"] = content_digest(current["content"])
    if current != expected or current["role"] != "user":
        raise SourceChangedError("La source a changé avant l'enregistrement.")
    return current
