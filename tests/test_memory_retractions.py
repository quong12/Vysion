import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from app.conversation.service import send_message
from app.conversation.store import add_message, create_conversation, initialize_conversations
from app.local_web import CHAT_URL, create_app
from app.memory import database
from app.evaluation.extraction import find_source_spans
from app.memory.candidates import complete_job, insert_candidate
from app.memory.jobs import claim_next_job, connect_existing, fail_job
from app.memory.preferences import record_preference
from app.memory.preview import preview_message_extraction
from app.memory.review import approve_candidate, get_approved_memories, list_candidate_reviews, ReviewConflictError
from app.memory.search import search_memories
from app.memory.sources import content_digest, read_source_message
from app.memory.worker import process_next_job
from test_local_mvp import HEADERS, client_for, inventory, new_conversation, send


FOX = "Mon animal préféré est le renard, retiens-le."
ASK = "Quel est mon animal préféré ?"
COLOR = "Ma couleur préférée est le bleu."
CORRECTIONS = [
    "C’était juste pour tester, ce n’est pas mon animal préféré.",
    "Tu t’es trompé : je n’ai pas pour animal préféré le renard, c’était un test ; oublie cette information.",
    "Ce que tu as retenu sur les renards est faux, retire-le de ta mémoire.",
]
FORGET = "oublie cette information et supprime la de ta mémoire"
REMOVED = "J’ai supprimé cette préférence de ma mémoire active."
UNKNOWN = "Je n’ai pas de préférence actuelle enregistrée pour « animal préféré »."


def messages(client, conversation):
    return client.get(f"/api/conversations/{conversation}").raise_for_status().json()["messages"]


def say(client, conversation, text):
    return send(client, conversation, text).raise_for_status().json()["messages"]


def test_reported_forget_command_keeps_source_and_persists_after_restart(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        source, _ = say(client, a, FOX)
        past_reply = say(client, b, "quel est mon animal préféré?")[-1]
        assert past_reply["content"] == "D’après ta dernière déclaration, ton animal préféré est « renard »."
        assert (past_reply["source_conversation_id"], past_reply["source_message_id"]) == (a, source["id"])
        [memory] = client.get("/api/memories").json()["memories"]
        with closing(connect_existing(path, read_only=True)) as conn:
            attribution = conn.execute(
                "SELECT memory_candidate_ids FROM conversation_messages WHERE id = ?", (past_reply["id"],),
            ).fetchone()
            assert json.loads(attribution["memory_candidate_ids"]) == [memory["id"]]

    with client_for(path, inventory) as client:
        assert say(client, b, FORGET)[-1]["content"].startswith(REMOVED)
        assert client.get("/api/memories").json() == {"memories": []}
        reply = say(client, b, "quel est mon animal préféré ?")[-1]
        assert reply["content"] == UNKNOWN
        assert "source_message_id" not in reply
        assert say(client, new_conversation(client), ASK)[-1]["content"] == UNKNOWN
        archived = messages(client, a)[0]
        assert archived["content"] == source["content"] == FOX and archived["memory_retracted"]
        assert messages(client, b)[1] == {**past_reply, "memory_retracted": 1}

    with client_for(path, inventory) as restarted:
        assert say(restarted, b, ASK)[-1]["content"] == UNKNOWN
        assert say(restarted, new_conversation(restarted), ASK)[-1]["content"] == UNKNOWN
        assert restarted.get("/api/memories").json() == {"memories": []}


@pytest.mark.parametrize("correction", [
    "oublie ça", "retire cette information", "supprime-la", "c'était juste un test",
    "oublie cette information et supprime-la de ta mémoire",
    "supprime cette information de ta mémoire stp", "non, c'est faux", "le renard était juste un test",
])
def test_contextual_correction_only_withdraws_the_sourced_preference(tmp_path, correction):
    with client_for(tmp_path / "chat.sqlite3", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        say(client, a, COLOR)
        say(client, b, ASK)
        assert say(client, b, correction)[-1]["content"].startswith(REMOVED)
        assert [memory["value"] for memory in client.get("/api/memories").json()["memories"]] == ["bleu"]


def test_contextual_correction_of_an_archived_reply_leaves_new_memory_active(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        past_reply = say(client, b, ASK)[-1]
        [fox] = client.get("/api/memories").json()["memories"]
        client.post(f"/api/memories/{fox['id']}/retract", headers=HEADERS).raise_for_status()
        say(client, a, "Mon animal préféré est le loup.")
        before = client.get("/api/memories").json()

    with client_for(path, inventory) as client:
        assert messages(client, b)[-1] == {**past_reply, "memory_retracted": 1}
        assert say(client, b, "supprime-la")[-1]["content"] == "Ce souvenir a déjà été retiré de la mémoire active."
        assert client.get("/api/memories").json() == before
        with closing(connect_existing(path, read_only=True)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM memory_retractions").fetchone()[0] == 1


def test_existing_source_link_resolves_after_schema_migration(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        say(client, b, ASK)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("ALTER TABLE conversation_messages DROP COLUMN memory_candidate_ids")

    with client_for(path, inventory) as client:
        assert say(client, b, FORGET)[-1]["content"].startswith(REMOVED)
        assert say(client, b, ASK)[-1]["content"] == UNKNOWN


def test_forget_after_unsourced_discussion_does_not_guess_even_with_one_memory(tmp_path):
    def ollama(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "Le renard apparaît dans cette fable."}})
        return inventory(request)

    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        say(client, b, ASK)
        say(client, b, "Parle-moi d’une fable.")
        assert "Quel souvenir" in say(client, b, "supprime cette information")[-1]["content"]
        assert [memory["value"] for memory in client.get("/api/memories").json()["memories"]] == ["renard"]


def test_forget_after_reply_using_multiple_memories_requests_clarification(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        say(client, a, COLOR)
        before = client.get("/api/memories").json()
        color = next(memory for memory in before["memories"] if memory["value"] == "bleu")
        send_message(
            b, "Propose-moi un dessin sur le thème de mon animal préféré.", "fictif",
            db_path=path, responder=lambda *_: "Dessine un renard bleu.",
            approved_memory_ids=[color["id"]], capture_preferences=True,
        )
        assert messages(client, b)[-1]["source_message_id"]
        assert "Quel souvenir" in say(client, b, FORGET)[-1]["content"]
        assert client.get("/api/memories").json() == before


def test_stale_reference_does_not_withdraw_a_new_declaration_of_the_same_value(tmp_path):
    with client_for(tmp_path / "chat.sqlite3", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        say(client, b, ASK)
        source, _ = say(client, a, "Mon animal préféré est le renard.")[-2:]
        assert "Quel souvenir" in say(client, b, FORGET)[-1]["content"]
        [memory] = client.get("/api/memories").json()["memories"]
        assert memory["source_message_id"] == source["id"]


@pytest.mark.parametrize("correction", CORRECTIONS)
def test_retract_across_four_conversations_and_restart(tmp_path, correction):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b, c, d = [new_conversation(client) for _ in range(4)]
        source, _ = say(client, a, FOX)
        say(client, a, COLOR)
        assert say(client, b, ASK)[-1]["source_message_id"] == source["id"]
        user, reply = say(client, c, correction)
        assert reply["content"].startswith(REMOVED)
        assert "source_message_id" not in reply
        unknown = say(client, d, ASK)[-1]
        assert "Je n’ai pas de préférence actuelle" in unknown["content"]
        assert "renard" not in unknown["content"]
        assert "source_message_id" not in unknown
        past = messages(client, b)[-1]
        assert past["memory_retracted"] and past["source_message_id"] == source["id"]
        assert messages(client, a)[0]["content"] == FOX
        assert [memory["value"] for memory in client.get("/api/memories").json()["memories"]] == ["bleu"]

    with client_for(path, inventory) as reopened:
        assert say(reopened, new_conversation(reopened), ASK)[-1]["content"] == unknown["content"]
        removed, unaffected = list_candidate_reviews(path, source_conversation_id=a)
        assert removed["review_status"] == "retracted"
        assert removed["source_message_id"] == source["id"]
        assert removed["correction_message_id"] == user["id"]
        assert removed["retracted_at"]
        assert unaffected["review_status"] == "approved"
        with pytest.raises(LookupError, match="approuvé"):
            get_approved_memories(path, [removed["id"]])


def test_generic_correction_cannot_choose_between_active_memories(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        say(client, a, FOX)
        say(client, a, COLOR)
        before = client.get("/api/memories").json()
        assert "Quel souvenir" in say(client, a, "Tu te trompes.")[-1]["content"]
        assert client.get("/api/memories").json() == before
        say(client, a, "Oublie mon animal préféré.")
        assert [memory["value"] for memory in client.get("/api/memories").json()["memories"]] == ["bleu"]


def test_correction_with_explicit_replacement_keeps_only_new_provenance(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        correction, reply = say(
            client, b, "Tu t’es trompé : le renard n’est pas mon animal préféré ; mon animal préféré est le loup.",
        )
        assert reply["content"].startswith(REMOVED) and "loup" in reply["content"]
        assert reply["source_message_id"] == correction["id"]
        [memory] = client.get("/api/memories").json()["memories"]
        assert memory["value"] == "loup"
        assert memory["content"] == "mon animal préféré est le loup."
        assert say(client, new_conversation(client), ASK)[-1]["source_message_id"] == correction["id"]
        assert list_candidate_reviews(path, source_conversation_id=a)[0]["review_status"] == "retracted"
        assert get_approved_memories(path, [memory["id"]])[0]["content"] == memory["content"]


def test_retract_blocks_running_and_retried_jobs_rereads_review_and_fts(tmp_path, monkeypatch):
    path = tmp_path / "chat.sqlite3"
    monkeypatch.setattr(database, "DB_PATH", path)
    initialize_conversations(db_path=path, enable_extraction=True)
    model = "fictif"
    with client_for(path, inventory) as client:
        a, b, c = [new_conversation(client) for _ in range(3)]
        # Une ancienne occurrence attend déjà dans la file et possède une version relue.
        old_id = add_message(a, "user", FOX, db_path=path)
        responder = lambda *_: json.dumps({"quotes": [FOX]})
        assert process_next_job(db_path=path, model=model, responder=responder)["candidate_count"] == 1
        [old_review] = list_candidate_reviews(path, source_conversation_id=a)
        approve_candidate(path, old_review["id"], expected_revision=0)

        source, _ = say(client, b, FOX)
        running = claim_next_job(path, model=model)
        assert running.message_id == source["id"]
        report = preview_message_extraction(
            db_path=path, conversation_id=b, source_message_id=source["id"], model=model, responder=responder,
        )
        assert report["candidates"]

        retry_id = add_message(a, "user", FOX, db_path=path)
        retry = claim_next_job(path, model=model)
        assert retry.message_id == retry_id
        assert fail_job(path, retry, error_code="extraction_failed") == "pending"
        database.add_memory("Une randonnée en montagne.", "fixture")
        assert search_memories("montagne")

        say(client, c, ASK)
        assert say(client, c, FORGET)[-1]["content"].startswith(REMOVED)
        assert complete_job(path, running, report) == 0

    def no_model(*args):
        pytest.fail("La source rétractée ne doit pas être envoyée à l’extracteur.")

    def recall_without_extraction(context, _model):
        assert context[-1]["content"] == ASK
        return json.dumps({"quotes": []})

    with client_for(path, inventory) as client:
        retried = process_next_job(db_path=path, model=model, responder=no_model)
        assert retried == {"job_id": retry.id, "status": "done", "candidate_count": 0}
        assert process_next_job(db_path=path, model=model, responder=recall_without_extraction)["candidate_count"] == 0
        assert process_next_job(db_path=path, model=model, responder=no_model)["candidate_count"] == 0
        assert preview_message_extraction(
            db_path=path, conversation_id=a, source_message_id=old_id, model=model, responder=no_model,
        )["candidates"] == []
        assert client.get("/api/memories").json() == {"memories": []}
        review = list_candidate_reviews(path, source_conversation_id=a)[0]
        assert review["review_status"] == "retracted"
        with pytest.raises(ReviewConflictError):
            approve_candidate(path, review["id"], expected_revision=review["revision"])
        with pytest.raises(LookupError):
            get_approved_memories(path, [review["id"]])
        assert search_memories("renard") == []
        assert search_memories("montagne")
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM memories_fts WHERE memories_fts MATCH 'renard'").fetchone() == (0,)


@pytest.mark.parametrize("text", [
    "Dans mon roman, mon animal préféré est le loup.",
    "Mon animal préféré est le loup, c’était juste pour tester.",
    "Lina dit : « mon animal préféré est le loup ».",
    "Je ne déteste pas les renards.",
    "Si je disais « oublie mon animal préféré », que répondrais-tu ?",
    "« Tu te trompes : le renard n’est pas mon animal préféré » est une citation fictive.",
    "Le loup n’est pas mon animal préféré.",
])
def test_fiction_third_parties_and_mismatching_negation_preserve_existing_fact(tmp_path, text):
    def ollama(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "D’accord."}})
        return inventory(request)

    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        conversation = new_conversation(client)
        say(client, conversation, FOX)
        say(client, conversation, text)
        [memory] = client.get("/api/memories").json()["memories"]
        assert memory["value"] == "renard"


@pytest.mark.parametrize("failure_point", ["retraction", "confirmation"])
def test_sqlite_failure_rolls_back_retraction_and_message(tmp_path, failure_point):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, c = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        before = say(client, c, ASK)
        trigger = (
            "BEFORE INSERT ON memory_retractions"
            if failure_point == "retraction" else
            "BEFORE INSERT ON conversation_messages "
            "WHEN NEW.role = 'assistant' AND NEW.content LIKE '%supprimé cette préférence%'"
        )
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(f"""
                CREATE TRIGGER simulate_failure {trigger}
                BEGIN SELECT RAISE(ABORT, 'test: write failure'); END
            """)
        response = send(client, c, FORGET)
        assert response.status_code == 503
        assert "L’écriture locale n’a pas pu être confirmée" in response.json()["detail"]
        assert messages(client, c) == before
        assert "renard" in say(client, a, ASK)[-1]["content"]
        assert list_candidate_reviews(path, source_conversation_id=a)[0]["review_status"] == "approved"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("DROP TRIGGER simulate_failure")
        assert say(client, c, FORGET)[-1]["content"].startswith(REMOVED)


def test_retracted_turns_stay_out_of_model_context_and_model_cannot_confirm(tmp_path):
    def ollama(request):
        if request.url.path != "/api/chat":
            return inventory(request)
        payload = json.loads(request.content)
        assert "renard" not in json.dumps(payload["messages"])
        return httpx.Response(200, json={"message": {"content": "L’information a été supprimée."}})

    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        a = new_conversation(client)
        say(client, a, FOX)
        say(client, a, ASK)
        say(client, a, CORRECTIONS[1])
        request, answer = say(client, a, "Propose-moi un dessin sur le thème de mon animal préféré.")[-2:]
        assert request["memory_events"] == []
        assert answer["content"] == "L’information a été supprimée." and answer["reply_kind"] == "model"
        assert "source_message_id" not in answer


def test_management_is_available_without_ollama_and_rejects_stale_target(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, FOX)
        [fox] = client.get("/api/memories").json()["memories"]
        say(client, a, "Finalement, mon animal préféré est le loup.")
        quoted = say(client, b, ASK)[-1]
    with TestClient(create_app(path, None), base_url=CHAT_URL) as client:
        page = client.get("/").text
        assert 'id="memory-dialog"' in page and 'id="confirm-retract"' in page
        script = client.get("/static/chat.js").raise_for_status().text
        assert "ui['confirm-retract'].addEventListener('click'" in script
        assert "await post(`/memories/${id}/retract`, {})" in script
        historical_endpoint = f"/api/memories/{fox['id']}/retract"
        assert client.post(historical_endpoint, headers=HEADERS).status_code == 200
        assert client.post(historical_endpoint, headers=HEADERS).status_code == 409
        [wolf] = client.get("/api/memories").json()["memories"]
        assert wolf["value"] == "loup"
        endpoint = f"/api/memories/{wolf['id']}/retract"
        assert client.post(endpoint).status_code == 403
        assert client.post(endpoint, headers=HEADERS).json() == {"status": "retracted"}
        assert client.post(endpoint, headers=HEADERS).status_code == 409
        assert client.get("/api/memories").json() == {"memories": []}
        assert any(message.get("memory_retracted") for message in messages(client, a))
        assert messages(client, b)[-1] == {**quoted, "memory_retracted": 1}

    with client_for(path, inventory) as client:
        assert say(client, b, ASK)[-1]["content"] == UNKNOWN


def test_service_withdraws_without_generation_and_direct_replay_is_ignored(tmp_path):
    path = tmp_path / "chat.sqlite3"
    create_app(path, None)
    conversation = create_conversation(db_path=path)

    def no_model(*args):
        pytest.fail("Une correction explicite ne doit pas utiliser le modèle.")

    def say_locally(text):
        return send_message(
            conversation, text, "fictif", db_path=path, responder=no_model, capture_preferences=True,
        )

    assert "enregistré" in say_locally(FOX)
    with closing(connect_existing(path, read_only=True)) as conn:
        source_id = conn.execute("SELECT id FROM conversation_messages WHERE content = ?", (FOX,)).fetchone()[0]
    assert say_locally(CORRECTIONS[1]).startswith(REMOVED)
    with closing(connect_existing(path)) as conn, conn:
        assert record_preference(conn, source_id) == (None, None)
    assert "Je n’ai pas de préférence actuelle" in say_locally(ASK)


def seed_legacy_preference(conn, source_id, topic, *, retracted=False):
    source = read_source_message(conn, source_id)
    text = source["content"]
    job = conn.execute("""
        INSERT INTO memory_extraction_jobs (
            message_id, conversation_id, pipeline_version, status, attempts, extractor_model, extractor_version
        ) VALUES (?, ?, '0.10', 'done', 1, 'regle-preference-fr', '1')
    """, (source_id, source["conversation_id"])).lastrowid
    conn.execute("UPDATE memory_candidates SET current_preference_key = NULL WHERE current_preference_key = ?", (topic,))
    candidate_id = insert_candidate(conn, (
        job, source_id, source["conversation_id"], source["role"], source["created_at"],
        content_digest(text), text, json.dumps(find_source_spans(text, text)),
        "regle-preference-fr", "1", "0.10", source["created_at"],
    ), current_preference_key=topic).lastrowid
    approve = conn.execute("""
        INSERT INTO memory_candidate_reviews (candidate_id, revision, status, reviewed_at)
        VALUES (?, 1, 'approved', ?)
    """, (candidate_id, source["created_at"]))
    assert approve.rowcount == 1
    if retracted:
        conn.execute("INSERT INTO memory_retractions (source_message_id, retracted_at) VALUES (?, ?)",
                     (source_id, source["created_at"]))
        conn.execute("UPDATE memory_candidates SET current_preference_key = NULL WHERE id = ?", (candidate_id,))
    return candidate_id


def test_migrates_existing_v010_negative_preference(tmp_path):
    path = tmp_path / "chat.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        positive_id = add_message(a, "user", FOX, db_path=path)
        negative = "Mon animal préféré n’est pas le renard."
        negative_id = add_message(b, "user", negative, db_path=path)
        with closing(connect_existing(path)) as conn, conn:
            seed_legacy_preference(conn, positive_id, "animal préféré")
            seed_legacy_preference(conn, negative_id, "animal préféré")

    with client_for(path, inventory, migrate_preferences=True) as client:
        [old] = list_candidate_reviews(path, source_conversation_id=a)
        assert old["review_status"] == "retracted"
        assert old["correction_message_id"] == negative_id
        assert messages(client, b)[0]["content"] == negative
        assert client.get("/api/memories").json() == {"memories": []}
        assert "Je n’ai pas de préférence actuelle" in say(client, b, ASK)[-1]["content"]
