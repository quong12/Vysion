from pathlib import Path
from tempfile import TemporaryDirectory

from app.memory.database import (
    add_memory,
    get_memories
)

def main():
    with TemporaryDirectory(prefix="doublenumerique-memory-") as directory:
        path = Path(directory) / "fiction.db"
        memory_id = add_memory(
            content="Ceci est mon premier souvenir fictif.", source="test_manuel", db_path=path,
        )

        print(f"Souvenir enregistré : {memory_id}")

        print("\nSouvenirs présents :")
        for memory in get_memories(db_path=path):
            print(f"[{memory['id']}] {memory['content']}")
            print(f"Source : {memory['source']}")
            print(f"Confidentialité : {memory['privacy']}")


if __name__ == "__main__":
    main()
