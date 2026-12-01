"""Interface HTTP du chat local, indépendante de l’API mémoire historique."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi import Path as RoutePath
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.conversation.context import ContextBudgetError
from app.conversation.service import ContinuationConflictError, continue_message, send_message
from app.conversation.store import (
    conversation_exists,
    create_conversation,
    delete_conversation,
    get_messages,
    initialize_conversations,
    list_conversations,
    reset_memory_scope,
)
from app.local_ollama import LocalOllama, OllamaUnavailable
from app.memory.contextual_memory import (
    contextual_jobs, contextual_memories, initialize_contextual_schema, review_contextual,
)
from app.memory.preferences import (
    list_preferences, migrate_legacy_preferences, pending_memory_scope, retract_preference, retract_preferences,
)
from app.memory.review import ReviewConflictError, initialize_review
from app.memory.sources import SourceChangedError
from app.memory.worker import initialize_worker, process_contextual_job

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
CHAT_HOST = "127.0.0.1"
CHAT_PORT = 8765
CHAT_AUTHORITY = f"{CHAT_HOST}:{CHAT_PORT}"
CHAT_URL = f"http://{CHAT_AUTHORITY}"
CHAT_MODELS = ("ministral-3:8b", "qwen3:8b")
ConversationId = Annotated[int, RoutePath(ge=1, le=2**63 - 1)]


class ChatModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Annotated[str, StringConstraints(min_length=1, max_length=300)]


class ChatMessage(ChatModel):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)]


class ChatContinuation(ChatModel):
    offset: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


class ProcessMemoryProposal(ChatModel):
    retry_job_id: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)] | None = None


class TestMemoryRetraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_ids: Annotated[list[Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]], Field(min_length=1)]
    confirmed: Annotated[bool, Field(strict=True)]


class MemoryDecision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: Annotated[int, Field(ge=0, le=2**63 - 1)]
    decision: Literal["confirm", "reject", "retract"]


def create_app(
    db_path: Path, ollama: LocalOllama | None, *, migrate_preferences: bool = False,
    memory_proposals: bool = False,
) -> FastAPI:
    initialize_conversations(db_path=db_path)
    initialize_worker(db_path, enqueue_user_messages=False)
    initialize_review(db_path)
    if memory_proposals:
        initialize_contextual_schema(db_path)
    if migrate_preferences:
        migrate_legacy_preferences(db_path)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    generation = Lock()
    app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.headers.get("host") != CHAT_AUTHORITY or origin not in (None, CHAT_URL):
            return JSONResponse({"detail": "Accès réservé à l’adresse locale du chat."}, status_code=403)
        if request.method in ("POST", "DELETE") and request.headers.get("x-double-numerique") != "chat":
            return JSONResponse({"detail": "Requête de chat invalide."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    def require_conversation(conversation_id: int) -> None:
        if not conversation_exists(conversation_id, db_path=db_path):
            raise HTTPException(404, "Conversation introuvable.")

    def models() -> list[str]:
        if ollama is None:
            raise HTTPException(503, "Ollama est indisponible. Vérifiez le terminal puis relancez le chat.")
        try:
            installed = ollama.list_models()
        except OllamaUnavailable as error:
            raise HTTPException(503, str(error)) from error
        return [model for model in CHAT_MODELS if model in installed]

    @contextmanager
    def exclusive_chat():
        if not generation.acquire(blocking=False):
            raise HTTPException(409, "Une réponse est déjà en cours. Réessayez ensuite.")
        try:
            yield
        finally:
            generation.release()

    @contextmanager
    def generate_with(conversation_id: int, model: str):
        with exclusive_chat():
            require_conversation(conversation_id)
            if model not in models():
                raise HTTPException(422, "Choisissez un modèle disponible dans le sélecteur du chat.")
            yield ollama.respond_with_metadata

    @app.get("/")
    def index():
        return FileResponse(FRONTEND / "index.html")

    @app.get("/api/models")
    def installed_models():
        available = models()
        return {"choices": [{"name": model, "available": model in available} for model in CHAT_MODELS]}

    @app.get("/api/memories")
    def personal_memories(retracted: bool = False):
        return {"memories": list_preferences(db_path, retracted=retracted)}


    @app.get("/api/memory-proposals")
    def proposal_list(before: Annotated[int | None, Field(ge=1, le=2**63 - 1)] = None):
        return {"enabled": memory_proposals, "memories": contextual_memories(db_path, before=before),
                "jobs": contextual_jobs(db_path) if memory_proposals else []}

    @app.post("/api/memory-proposals/process")
    def process_proposals(selection: ProcessMemoryProposal):
        if not memory_proposals:
            raise HTTPException(409, "L’analyse contextuelle est désactivée.")
        with exclusive_chat():
            if selection.model not in models():
                raise HTTPException(422, "Choisissez le modèle utilisé pour envoyer le message.")
            try:
                result = process_contextual_job(
                    db_path=db_path, model=selection.model, responder=ollama.respond_for_extraction,
                    retry_job_id=selection.retry_job_id,
                )
            except sqlite3.Error as error:
                raise HTTPException(503, "La file d’analyse n’a pas pu être mise à jour dans SQLite.") from error
        return {"result": result}

    @app.post("/api/memory-proposals/{candidate_id}/review")
    def decide_proposal(candidate_id: ConversationId, decision: MemoryDecision):
        with exclusive_chat():
            try:
                return review_contextual(db_path, candidate_id, decision.revision, decision.decision)
            except LookupError as error:
                raise HTTPException(404, str(error)) from error
            except (ReviewConflictError, SourceChangedError) as error:
                raise HTTPException(409, str(error)) from error
            except sqlite3.Error as error:
                raise HTTPException(503, "La décision n’a pas pu être confirmée dans SQLite.") from error

    @app.post("/api/memories/retract-tests")
    def retract_test_memories(selection: TestMemoryRetraction):
        if not selection.confirmed:
            raise HTTPException(422, "Confirme que les souvenirs sélectionnés étaient des tests.")
        with exclusive_chat():
            try:
                ids = retract_preferences(db_path, selection.candidate_ids, reason="test")
            except ReviewConflictError as error:
                raise HTTPException(409, str(error)) from error
            except sqlite3.Error as error:
                raise HTTPException(503, "Le retrait n’a pas pu être confirmé dans SQLite.") from error
        return {"status": "retracted", "candidate_ids": ids}

    @app.post("/api/memories/{candidate_id}/retract")
    def retract_memory(candidate_id: ConversationId):
        with exclusive_chat():
            try:
                retract_preference(db_path, candidate_id)
            except ReviewConflictError as error:
                raise HTTPException(409, str(error)) from error
            except sqlite3.Error as error:
                raise HTTPException(503, "Le retrait n’a pas pu être confirmé dans SQLite.") from error
        return {"status": "retracted"}

    @app.get("/api/conversations")
    def conversations():
        return {"conversations": list_conversations(db_path=db_path)}

    @app.post("/api/conversations", status_code=201)
    def new_conversation():
        return {"id": create_conversation(db_path=db_path)}

    @app.get("/api/conversations/{conversation_id}")
    def history(conversation_id: ConversationId):
        require_conversation(conversation_id)
        messages = get_messages(conversation_id, db_path=db_path)
        scope = pending_memory_scope(
            (message["content"], message.get("memory_scope"))
            for message in reversed(messages) if message["role"] == "user"
        )
        result = {"messages": messages}
        if scope != "personal":
            result["memory_scope"] = scope
        return result

    @app.post("/api/conversations/{conversation_id}/memory-scope/reset")
    def leave_memory_scope(conversation_id: ConversationId):
        with exclusive_chat():
            require_conversation(conversation_id)
            try:
                reset_memory_scope(conversation_id, db_path=db_path)
            except sqlite3.Error as error:
                raise HTTPException(503, "La sortie du mode n’a pas pu être confirmée dans SQLite.") from error
            return history(conversation_id)

    @app.delete("/api/conversations/{conversation_id}")
    def remove_conversation(conversation_id: ConversationId):
        with exclusive_chat():
            try:
                deleted = delete_conversation(conversation_id, db_path=db_path)
            except sqlite3.Error as error:
                raise HTTPException(503, "La suppression n’a pas pu être confirmée dans SQLite.") from error
            if not deleted:
                raise HTTPException(404, "Conversation introuvable.")
        return {"status": "deleted"}

    @app.post("/api/conversations/{conversation_id}/messages")
    def chat(conversation_id: ConversationId, message: ChatMessage):
        with generate_with(conversation_id, message.model) as responder:
            try:
                send_message(
                    conversation_id, message.content, message.model, db_path=db_path,
                    responder=responder, capture_preferences=True, num_predict=ollama.num_predict,
                    contextual_extraction=memory_proposals,
                )
            except ReviewConflictError as error:
                raise HTTPException(409, str(error)) from error
            except ContextBudgetError as error:
                raise HTTPException(422, str(error)) from error
            except (OllamaUnavailable, ValueError) as error:
                raise HTTPException(502, "Le message a été conservé. Ollama n’a pas fourni de réponse.") from error
            except sqlite3.Error as error:
                raise HTTPException(503, "L’écriture locale n’a pas pu être confirmée. Vérifiez l’historique.") from error
            return history(conversation_id)

    @app.post("/api/conversations/{conversation_id}/messages/{message_id}/continue")
    def continue_chat(conversation_id: ConversationId, message_id: ConversationId, message: ChatContinuation):
        with generate_with(conversation_id, message.model) as responder:
            try:
                continue_message(
                    conversation_id, message_id, message.offset, message.model, db_path=db_path, responder=responder,
                    num_predict=ollama.num_predict, contextual_extraction=memory_proposals,
                )
            except ContinuationConflictError as error:
                raise HTTPException(409, str(error)) from error
            except ContextBudgetError as error:
                raise HTTPException(422, str(error)) from error
            except (OllamaUnavailable, ValueError) as error:
                raise HTTPException(502, "La suite n’a pas pu être générée. La réponse initiale est conservée.") from error
            except sqlite3.Error as error:
                raise HTTPException(503, "L’écriture de la suite n’a pas pu être confirmée.") from error
            return history(conversation_id)

    return app
