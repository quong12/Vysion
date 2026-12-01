
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query

from app.memory.database import DatabasePathRequired
from app.memory.search import search_memories


def create_app(*, db_path: str | Path | None = None) -> FastAPI:
    app = FastAPI(title="Double Numerique", version="0.2.0", docs_url="/docs")

    @app.get("/health")
    def health():
        return {"status": "ok", "project": "Double Numerique"}

    @app.get("/memories/search")
    def search(
        q: str = Query(min_length=1, max_length=200),
        limit: int = Query(default=10, ge=1, le=50),
    ):
        try:
            results = search_memories(q, limit=limit, db_path=db_path)
        except DatabasePathRequired as error:
            raise HTTPException(503, str(error)) from error
        return {"query": q, "count": len(results), "results": results}

    return app


app = create_app()
