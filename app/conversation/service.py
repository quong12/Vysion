import json
import re
from collections.abc import Sequence
from pathlib import Path

from app.conversation.behavior import CONTEXTUAL_SYSTEM_PROMPT, SYSTEM_PROMPT
from app.conversation.context import ContextBudgetError, MEMORY_BUDGET, estimate_tokens, fit_context
from app.conversation.store import (
    add_chat_turn,
    add_message,
    extend_answer,
    get_messages,
)
from app.llm.ollama_client import ChatReply, generate_response
from app.memory.assertions import search_assertions
from app.memory.contextual_memory import recall_contextual
from app.memory.preference_language import (
    FAVORITES_BY_TASTE, GENERAL_PREFERENCES, REMEMBER_COMMAND, REMEMBER_SUFFIX, UPDATE_COMMAND,
    is_memory_reference_request,
)
from app.memory.preference_recall import answer_preference
from app.memory.preferences import related_topic
from app.memory.review import get_approved_memories


MAX_CONTEXT_MESSAGES = 20
CONTINUATION_TAIL = 4000
UPDATE_REQUEST = re.compile(rf"(?:^|[,.;!]\s*){UPDATE_COMMAND}\b", re.IGNORECASE)
MEMORY_REQUEST = re.compile(
    rf"{REMEMBER_COMMAND.pattern}|{REMEMBER_SUFFIX}[.! ]*$",
    re.IGNORECASE,
)


class ContinuationConflictError(RuntimeError):
    """La réponse a changé ou ne peut plus être prolongée."""


def _eligible(message, *, local_chat):
    return not (
        message.get("memory_retracted") or message.get("memory_correction")
        or message.get("memory_excluded_from_context") or message.get("preference_options")
        or (local_chat and message["role"] == "assistant" and not message.get("reply_kind"))
    )


def _encode_turn(content, memories, events=None, *, reason=None):
    turn = {"demande_actuelle": content, "souvenirs_approuves": memories}
    if events is not None:
        turn["operations_memoire"] = events
        turn["rappel_memoire"] = "sources_fournies" if memories else "aucune_source_fournie"
        if reason:
            turn["motif_rappel"] = reason
    return json.dumps(turn, ensure_ascii=False, separators=(",", ":"))


def _messages_for_model(
    history, request, approved, *, num_predict=None, memory_budget=MEMORY_BUDGET, contextual_extraction=False,
):
    system = {"role": "system", "content": CONTEXTUAL_SYSTEM_PROMPT if contextual_extraction else SYSTEM_PROMPT}
    local_chat = num_predict is not None
    previous = [
        (message, {"role": message["role"], "content": message["content"]})
        for message in history[-MAX_CONTEXT_MESSAGES:] if message["id"] < request["id"]
        and _eligible(message, local_chat=local_chat)
    ]
    selected = list(dict(approved).items())
    content = request["content"]
    if local_chat:
        selected = []
        used = 0
        for item in dict(approved).items():
            cost = estimate_tokens(json.dumps(item[1], ensure_ascii=False, separators=(",", ":"))) + 1
            if used + cost <= memory_budget:
                selected.append(item)
                used += cost
        while True:
            reason = None
            if not selected:
                if request["memory_scope"] != "personal":
                    reason = "cadre_non_personnel"
                else:
                    reason = "budget_memoire" if approved else "aucune_assertion_active_pertinente"
            turn = _encode_turn(content, [data for _, data in selected], request["memory_events"], reason=reason)
            try:
                messages, included = fit_context(system, [{"role": "user", "content": turn}], previous, num_predict)
                return messages, [*included, request], selected
            except ContextBudgetError:
                if not selected:
                    raise
                selected.pop()

    if approved:
        content = _encode_turn(content, [data for _, data in approved])
    return [system, *(message for _, message in previous), {"role": "user", "content": content}], [
        *(item for item, _ in previous), request,
    ], selected


def _lineage(included, injected=()):
    sources, candidates = set(), set(injected)
    for message in included:
        if message["role"] == "user":
            sources.add(message["id"])
        if message.get("source_message_id"):
            sources.add(message["source_message_id"])
        candidates.update(message.get("memory_candidate_ids", ()))
        context = message.get("reply_context", {})
        sources.update(context.get("source_message_ids", ()))
        candidates.update(context.get("candidate_ids", ()))
    return {"source_message_ids": sorted(sources), "candidate_ids": sorted(candidates)}


def _generate(responder, messages, model) -> ChatReply:
    answer = responder(messages, model)
    if isinstance(answer, str):
        answer = ChatReply(answer)
    if not isinstance(answer, ChatReply) or not answer.content.strip():
        raise ValueError("Réponse IA vide ou invalide.")
    return answer


def send_message(
    conversation_id: int,
    user_text: str,
    model: str,
    *,
    db_path: str | Path | None = None,
    responder=None,
    approved_memory_ids: Sequence[int] = (),
    capture_preferences: bool = False,
    contextual_extraction: bool = False,
    num_predict: int = 1024,
) -> str:
    """Archive et répond ; ne traite jamais les tâches d'extraction.

    Le parcours explicite exige à la fois une base existante et un responder.
    Les anciens appels sur fixtures exigent une base de test configurée.
    La file doit avoir été activée séparément avec
    initialize_conversations(db_path=..., enable_extraction=True).
    Les souvenirs sont fournis uniquement pour les identifiants choisis
    et avec ce même parcours explicite. Le chat local peut aussi activer les
    déclarations déterministes avec capture_preferences.
    """

    if not isinstance(user_text, str) or not user_text.strip():
        raise ValueError("Le message ne peut pas être vide.")

    if not isinstance(model, str) or not model.strip():
        raise ValueError("Modèle Ollama obligatoire.")

    storage_options = {}
    reply = generate_response
    if contextual_extraction and not capture_preferences:
        raise ValueError("L’extraction contextuelle exige le parcours du chat local.")
    if capture_preferences and db_path is None:
        raise ValueError("La mémoire du chat exige une base explicite.")
    if db_path is not None or responder is not None:
        if db_path is None or not callable(responder):
            raise ValueError("Le parcours explicite exige db_path et un responder callable.")
        storage_options["db_path"] = Path(db_path).resolve(strict=True)
        reply = responder

    approved_context = []
    if approved_memory_ids:
        if db_path is None:
            raise ValueError("Les souvenirs approuvés exigent db_path et un responder explicites.")
        memories = get_approved_memories(storage_options["db_path"], approved_memory_ids)
        approved_context = [
            (memory["id"], {"content": memory["content"], "source_message_id": memory["source_message_id"]})
            for memory in memories
        ]

    if capture_preferences:
        user_message_id, answer = add_chat_turn(
            conversation_id, user_text, extraction_model=model if contextual_extraction else None, **storage_options,
        )
        if answer is not None:
            return answer
    else:
        user_message_id = add_message(conversation_id, "user", user_text, **storage_options)

    history = get_messages(conversation_id, **storage_options)
    current = next(message for message in history if message["id"] == user_message_id)
    memory_budget = MEMORY_BUDGET
    if capture_preferences:
        personal = current["memory_scope"] == "personal"
        prior = [message for message in history if message["id"] < user_message_id
                 and _eligible(message, local_chat=True)]
        answer, memories = answer_preference(db_path, user_text, prior) if personal else (None, [])
        if contextual_extraction and personal and is_memory_reference_request(user_text):
            memories = []
            answer = (
                "Aucun souvenir n’a été enregistré par cette demande. Dans Mémoire personnelle, clique sur "
                "« Analyser le prochain message » pour analyser le message qui contient l’information, "
                "puis confirme la proposition si elle est exacte."
            )
        elif contextual_extraction and not memories:
            answer = None
        request = user_text.strip().replace("’", "'")
        if not contextual_extraction and answer is None and UPDATE_REQUEST.search(request):
            answer = (
                "Je n’ai pas pu déterminer quelle préférence modifier. "
                "Indique la préférence concernée et la nouvelle valeur."
            )
        if not contextual_extraction and answer is None and MEMORY_REQUEST.search(request):
            answer = (
                "Aucun souvenir n’a été enregistré. Je n’ai pas pu identifier une préférence personnelle "
                "assez précise. Nomme ton favori ou indique clairement ce que tu préfères."
            )
        if answer is not None:
            add_message(
                conversation_id, "assistant", answer,
                source_message_id=memories[0]["source_message_id"] if memories else None,
                memory_candidate_ids=[memory["id"] for memory in memories], reply_kind="application",
                **storage_options,
            )
            return answer

        if personal:
            contextual = recall_contextual(db_path, user_text)
            if contextual or contextual_extraction:
                memory_budget = 768
            approved_context.extend(contextual)
            topic = related_topic(user_text)
            fallback = FAVORITES_BY_TASTE.get(topic) or GENERAL_PREFERENCES.get(topic)
            for memory in search_assertions(
                db_path, user_text, predicate=topic.label if topic else None, fallback=fallback.label if fallback else None,
                whole_profile=contextual_extraction,
            ):
                candidate_id = memory.pop("id")
                approved_context.append((candidate_id, memory))

    messages, included, injected = _messages_for_model(
        history, current, approved_context, num_predict=num_predict if capture_preferences else None,
        memory_budget=memory_budget, contextual_extraction=contextual_extraction,
    )
    answer = _generate(reply, messages, model)
    ids = [candidate_id for candidate_id, _ in injected]
    lineage = _lineage(included, ids)
    lineage["injected_candidate_ids"] = ids
    add_message(
        conversation_id, "assistant", answer.content,
        done_reason=answer.done_reason, eval_count=answer.eval_count,
        source_message_id=injected[0][1]["source_message_id"] if injected and capture_preferences else None,
        memory_candidate_ids=ids, reply_context=lineage, reply_kind="model",
        **storage_options,
    )
    return answer.content


def _merge_continuation(original: str, new: str) -> str:
    if len(new.strip()) >= 8 and new.strip() in original:
        return original
    # Enlever le plus long chevauchement littéral à la jonction.
    limit = min(len(original), len(new), CONTINUATION_TAIL)
    for size in range(limit, 3, -1):
        if original.endswith(new[:size]) and (
            size >= 8
            or (size < len(new) and new[:size].isalpha() and new[size].isalpha())
        ):
            return original + new[size:]
    if original[-1] in ".!?;:" and new[0].isalnum():
        return original + " " + new
    return original + new


def continue_message(
    conversation_id, message_id, offset, model, *, db_path, responder, num_predict=1024, contextual_extraction=False,
) -> None:
    history = get_messages(conversation_id, db_path=db_path)
    if not history:
        raise ContinuationConflictError("Aucune réponse à continuer.")
    original = history[-1]
    if (
        original["id"] != message_id
        or original["role"] != "assistant"
        or original.get("reply_kind") != "model"
        or original.get("memory_retracted")
        or original.get("memory_correction")
        or original.get("memory_excluded_from_context")
        or original.get("done_reason") != "length"
        or len(original["content"]) != offset
    ):
        raise ContinuationConflictError("Cette réponse a changé ou sa continuation n’est plus disponible.")
    system = {"role": "system", "content": CONTEXTUAL_SYSTEM_PROMPT if contextual_extraction else SYSTEM_PROMPT}
    instruction = {"role": "user", "content": _encode_turn(
        "La limite de génération a coupé la réponse précédente. Reprends au point de coupure. "
        "Écris seulement la suite, sans introduction ni répétition. Termine un mot coupé sans en répéter "
        "le début et conserve l’espace ou le saut de ligne nécessaire à la jonction.", [], [],
    )}
    tail = original["content"][-CONTINUATION_TAIL:]
    previous = [
        (message, {"role": message["role"], "content": message["content"]})
        for message in history[-MAX_CONTEXT_MESSAGES:-1] if _eligible(message, local_chat=True)
    ]
    while True:
        try:
            messages, included = fit_context(
                system, [{"role": "assistant", "content": tail}, instruction], previous, num_predict,
            )
            break
        except ContextBudgetError:
            if len(tail) <= 1:
                raise
            tail = tail[len(tail) // 2:]
    answer = _generate(responder, messages, model)
    merged = _merge_continuation(original["content"], answer.content)
    if merged == original["content"]:
        raise ValueError("Ollama n’a pas produit de suite exploitable.")
    eval_count = answer.eval_count
    if eval_count is not None:
        eval_count += original.get("eval_count", 0)
    lineage = _lineage([*included, original])
    lineage["injected_candidate_ids"] = original["reply_context"]["injected_candidate_ids"]
    if not extend_answer(
        db_path, conversation_id, original, merged, done_reason=answer.done_reason,
        eval_count=eval_count, reply_context=lineage,
    ):
        raise ContinuationConflictError("Cette réponse a changé pendant la génération.")
