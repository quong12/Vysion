"""Migration explicite d'une base de chat vers une nouvelle copie V0.13."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from app.memory.jobs import connect_existing

CHAT_SCHEMA_VERSION = 13


def _snapshot(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb"):
        pass
    with closing(connect_existing(source, read_only=True)) as original, closing(sqlite3.connect(target)) as copy:
        original.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("La copie SQLite ne passe pas le contrôle d’intégrité.")


def validate_chat_version(path: Path) -> bool:
    with closing(connect_existing(path, read_only=True)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0] == CHAT_SCHEMA_VERSION


def mark_chat_version(path: Path) -> None:
    with closing(connect_existing(path)) as conn, conn:
        conn.execute(f"PRAGMA user_version = {CHAT_SCHEMA_VERSION}")


def migrate_chat_copy(source: Path, backup: Path, destination: Path) -> tuple[int, list[int]]:
    from app.local_web import create_app
    from app.memory.preferences import backfill_assertions

    source, backup, destination = map(Path.resolve, (source, backup, destination))
    if len({source, backup, destination}) != 3 or backup.exists() or destination.exists():
        raise FileExistsError("La sauvegarde et la destination doivent être deux nouveaux fichiers distincts.")
    if not source.is_file():
        raise FileNotFoundError(source)
    _snapshot(source, backup)
    _snapshot(backup, destination)
    create_app(destination, None, migrate_preferences=True)
    result = backfill_assertions(destination)
    with closing(connect_existing(destination, read_only=True)) as conn:
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.DatabaseError("La copie migrée contient des références invalides.")
    mark_chat_version(destination)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    count, unresolved = migrate_chat_copy(args.source, args.backup, args.destination)
    print(f"Assertions structurées ajoutées : {count}")
    if unresolved:
        print("Préférences conservées dans le moteur historique, à vérifier :", *unresolved)


if __name__ == "__main__":
    main()
