
import argparse
from pathlib import Path

from app.memory.search import search_memories

def main():
    parser = argparse.ArgumentParser(description="Recherche dans une base SQLite choisie explicitement.")
    parser.add_argument("--db", type=Path, required=True, help="Chemin d’une base SQLite existante.")
    options = parser.parse_args()
    if not options.db.is_file():
        parser.error("Le fichier SQLite indiqué est introuvable.")
    query = input("Rechercher dans les souvenirs : ")

    results = search_memories(query, db_path=options.db)

    print(f"\n{len(results)} souvenir(s) trouvé(s).\n")

    for memory in results:
        print(f"Souvenir #{memory['id']}")
        print(f"Contenu : {memory['content']}")
        print(f"Source : {memory['source']}")
        print(f"Date : {memory['event_date']}")
        print(f"Statut : {memory['status']}")
        print("-" * 40)


if __name__ == "__main__":
    main()
