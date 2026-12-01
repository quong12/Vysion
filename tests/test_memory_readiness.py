import json
from contextlib import closing

import httpx
import pytest

from app.conversation.store import initialize_conversations
from app.memory.candidates import complete_job
from app.memory.jobs import claim_next_job, connect_existing
from app.memory.preview import preview_message_extraction
from app.memory.review import get_candidate_review, get_approved_memories
from test_local_mvp import HEADERS, client_for, inventory, new_conversation
from test_memory_retractions import messages, say
from test_preference_timeline import memories, value_source


FAVORITE = "Quel est mon animal préféré ?"
TASTE = "quel animal je prefere?"


def test_reported_sequence_confirms_two_properties_after_restart(tmp_path):
    path = tmp_path / "sequence.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        fox, _ = say(client, a, "Je préfère les renards.")
        value_source(say(client, b, TASTE)[-1], "renard", a, fox)
        nuance = say(client, b, FAVORITE)[-1]
        value_source(nuance, "renard", a, fox)
        assert "Est-ce aussi ton animal préféré ?" in nuance["content"]

        cat, _ = say(client, a, "je ne préfère plus les renard mais les chats")[-2:]
        bear, _ = say(client, a, "finalement les ours")[-2:]
        dog, _ = say(client, b, "Mon animal favori est le chien.")[-2:]
        rows = {row["value"]: row for row in memories(client)}
        assert {value: row["status"] for value, row in rows.items()} == {
            "renard": "historical", "chat": "historical", "ours": "current", "chien": "current",
        }
        assert all(row["period_start"] is None for row in rows.values())
        assert rows["chat"]["superseded_by"] == rows["ours"]["id"]
        assert rows["ours"]["observed_at"] == bear["created_at"]
        assert get_candidate_review(path, rows["ours"]["id"])["source_content"] == bear["content"]

    with client_for(path, inventory) as client:
        c = new_conversation(client)
        value_source(say(client, c, TASTE)[-1], "ours", a, bear)
        value_source(say(client, c, "Et avant ?")[-1], "chat", a, cat)
        value_source(say(client, c, "Je préfère quel animal ?")[-1], "ours", a, bear)
        value_source(say(client, c, "Mes gouts en matiere d'animaux ?")[-1], "ours", a, bear)
        value_source(say(client, c, "Quel est mon animal favori ?")[-1], "chien", b, dog)
        response = say(client, c, "Quel est mon animal préféré en 2020 ?")[-1]
        assert "pas de déclaration datée" in response["content"]
        assert "source_message_id" not in response


def test_confirmed_test_batch_is_atomic_and_excludes_only_selected_preferences(tmp_path):
    path = tmp_path / "test-cleanup.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        fox, _ = say(client, a, "Je préfère les renards.")
        say(client, a, "Désormais je préfère les chats.")
        say(client, a, "Finalement je préfère les ours.")
        favorite, _ = say(client, b, "Mon animal préféré est le chien.")
        rows = {row["value"]: row for row in memories(client)}
        ids = [rows[value]["id"] for value in ("renard", "chat")]

        endpoint = "/api/memories/retract-tests"
        assert client.post(endpoint, headers=HEADERS, json={"candidate_ids": ids, "confirmed": False}).status_code == 422
        assert client.post(endpoint, headers=HEADERS, json={"candidate_ids": [ids[0], 999], "confirmed": True}).status_code == 409
        assert memories(client) == list(rows.values())

        with closing(connect_existing(path)) as conn, conn:
            conn.execute(f"""
                CREATE TRIGGER fail_test_retraction BEFORE UPDATE OF retraction_reason ON memory_candidates
                WHEN NEW.id = {ids[1]} BEGIN SELECT RAISE(ABORT, 'test'); END
            """)
        result = client.post(endpoint, headers=HEADERS, json={"candidate_ids": ids, "confirmed": True})
        assert result.status_code == 503
        assert memories(client) == list(rows.values())
        with closing(connect_existing(path)) as conn, conn:
            conn.execute("DROP TRIGGER fail_test_retraction")
        result = client.post(endpoint, headers=HEADERS, json={"candidate_ids": ids, "confirmed": True})
        assert result.json() == {"status": "retracted", "candidate_ids": ids}
        assert client.post(endpoint, headers=HEADERS, json={"candidate_ids": ids, "confirmed": True}).status_code == 409
        assert messages(client, a)[0]["memory_retracted"]
        assert messages(client, a)[0]["content"] == fox["content"]
        assert {row["value"] for row in memories(client)} == {"chien", "ours"}
        with pytest.raises(LookupError):
            get_approved_memories(path, ids)

    with client_for(path, inventory) as restarted:
        retired = restarted.get("/api/memories?retracted=true").json()["memories"]
        assert [(row["value"], row["status"], row["retraction_reason"]) for row in retired] == [
            ("renard", "retracted", "test"), ("chat", "retracted", "test"),
        ]
        assert retired[0]["source_message_id"] == fox["id"]
        b_answer = say(restarted, b, "Quels animaux je préférais avant ?")[-1]
        assert "pas d’ancienne préférence" in b_answer["content"]
        assert "source_message_id" not in b_answer
        value_source(say(restarted, b, FAVORITE)[-1], "chien", b, favorite)
        pending, reply = say(restarted, b, "Je préfère les renars.")[-2:]
        assert "a été retiré" in reply["content"] and "preference_options" in pending
        assert "renard" not in {row["value"] for row in memories(restarted)}
        assert restarted.delete(f"/api/conversations/{a}", headers=HEADERS).status_code == 200
        assert restarted.get("/api/memories?retracted=true").json()["memories"] == []
        assert {row["value"] for row in memories(restarted)} == {"chien"}


def test_test_retraction_covers_corroborations_and_keeps_an_independent_period(tmp_path):
    path = tmp_path / "corroboration.sqlite3"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, "En 2018, mon animal préféré était le renard.")
        first, _ = say(client, a, "Mon animal préféré est le renard.")[-2:]
        second, _ = say(client, b, "Mon animal préféré est le renard.")
        current = next(row for row in memories(client) if row["status"] == "current")
        assert current["source_message_id"] == second["id"]
        result = client.post("/api/memories/retract-tests", headers=HEADERS, json={
            "candidate_ids": [current["id"]], "confirmed": True,
        })
        assert result.status_code == 200
        assert {row["source_message_id"] for row in client.get("/api/memories?retracted=true").json()["memories"]} == {
            first["id"], second["id"],
        }
        assert messages(client, a)[2]["memory_retracted"]
        assert "renard" in say(client, b, "Quel était mon animal préféré en 2018 ?")[-1]["content"]
        assert "pas de préférence actuelle" in say(client, b, FAVORITE)[-1]["content"]


def test_preference_conflict_blocks_fallback_and_anaphoric_removal_can_use_nuance(tmp_path):
    with client_for(tmp_path / "conflict.sqlite3", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, "Mon animal préféré est le chien.")
        say(client, a, "Je préfère les renards.")
        say(client, a, "Je préfère les chats.")
        assert "contradictoires" in say(client, b, TASTE)[-1]["content"]
        new = say(client, a, "Désormais, j'ai une preference pour les chats.")[-2]
        value_source(say(client, b, TASTE)[-1], "chat", a, new)
        assert "supprimé cette préférence" in say(client, b, "Oublie cette information.")[-1]["content"]
        assert "chien" in say(client, b, TASTE)[-1]["content"]
        assert "chat" not in {row["value"] for row in memories(client) if row["status"] == "current"}


def test_memory_ui_exposes_selection_confirmation_and_withdrawn_view(tmp_path):
    with client_for(tmp_path / "ui.sqlite3", inventory) as client:
        page = client.get("/").text
        script = client.get("/static/chat.js").text
        assert 'id="show-withdrawn"' in page and 'id="retract-tests"' in page
        assert "confirmMemorySelection(" in script
        assert "post('/memories/retract-tests', {candidate_ids: ids, confirmed: true})" in script
        assert "Mettre à jour" in script and "Déclarée le" in script


def test_anaphoric_removal_directly_after_spontaneous_capture(tmp_path):
    with client_for(tmp_path / "anaphora.sqlite3", inventory) as client:
        a = new_conversation(client)
        source, confirmed = say(client, a, "J'ai une préférence pour les chats.")
        value_source(confirmed, "chat", a, source)
        assert "supprimé cette préférence" in say(client, a, "Retire cette information.")[-1]["content"]
        assert memories(client) == []
        assert messages(client, a)[0]["memory_retracted"]


def test_pending_extractor_cannot_restore_test_clause(tmp_path):
    path = tmp_path / "partially-withdrawn.sqlite3"
    initialize_conversations(db_path=path, enable_extraction=True)
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        text = "Avant je préférais les renards mais maintenant je préfère les chats."
        source, _ = say(client, a, text)
        job = claim_next_job(path, model="fictif")
        report = preview_message_extraction(
            db_path=path, conversation_id=a, source_message_id=source["id"], model="fictif",
            responder=lambda *_: json.dumps({"quotes": [text]}),
        )
        assert report["candidates"]
        old, current = memories(client)
        response = client.post("/api/memories/retract-tests", headers=HEADERS, json={
            "candidate_ids": [old["id"]], "confirmed": True,
        })
        assert response.status_code == 200
        assert complete_job(path, job, report) == 0
        assert memories(client) == [current]
        value_source(say(client, b, TASTE)[-1], "chat", a, source)
        assert "pas d’ancienne préférence" in say(client, b, "Et avant ?")[-1]["content"]


@pytest.mark.parametrize("model_reply", [
    "Ta préférence figure maintenant dans ton profil.",
    '**Double Numérique** : ✅ **Enregistré** : *"Mon animal préféré est l’ours"* (référence : demande actuelle).',
    "D’accord ! ✅ **Mémorisé.**",
    "**Enregistré** : « Mon animal préféré est l’ours. »",
])
def test_fake_model_confirmation_cannot_write_memory(tmp_path, model_reply):
    def fake(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {
                "content": model_reply,
            }})
        return inventory(request)

    with client_for(tmp_path / "fake-confirmation.sqlite3", fake) as client:
        a = new_conversation(client)
        request, reply = say(client, a, "Et si je préférais les chats dans une histoire ?")
        assert request["memory_events"] == []
        assert reply["content"] == model_reply and reply["reply_kind"] == "model"
        assert "source_message_id" not in reply
        assert memories(client) == []


def test_standalone_past_participle_is_not_a_memory_confirmation(tmp_path):
    def fake(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "Enregistré."}})
        return inventory(request)

    with client_for(tmp_path / "participle.sqlite3", fake) as client:
        conversation = new_conversation(client)
        answer = say(client, conversation, "Quel est le participe passé du verbe enregistrer ?")[-1]
        assert answer["content"] == "Enregistré."
        assert memories(client) == []


def test_generation_gets_only_the_active_source_for_the_requested_property(tmp_path):
    received = []

    def fake(request):
        if request.url.path == "/api/chat":
            received.append(json.loads(request.content)["messages"][-1]["content"])
            return httpx.Response(200, json={"message": {"content": "Un conte dans une forêt d’automne."}})
        return inventory(request)

    with client_for(tmp_path / "context.sqlite3", fake) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, "Mon animal favori est le chien.")
        say(client, a, "Je préfère les renards.")
        current, _ = say(client, a, "Désormais je préfère les chats.")[-2:]
        reply = say(client, b, "Propose une histoire en lien avec mes goûts en matière d’animaux.")[-1]
        [memory] = json.loads(received[0])["souvenirs_approuves"]
        assert (memory["content"], memory["source_message_id"], memory["status"]) == (
            current["content"], current["id"], "current",
        )
        assert reply["source_message_id"] == current["id"]
        assert "supprimé cette préférence" in say(client, a, "Oublie mon animal favori.")[-1]["content"]
        assert {row["value"] for row in memories(client)} == {"renard", "chat"}


def test_follow_up_keeps_favorite_history_when_only_favorites_are_recorded(tmp_path):
    with client_for(tmp_path / "favorite-follow-up.sqlite3", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        old, _ = say(client, a, "Mon animal favori est le chien.")
        current, _ = say(client, a, "Désormais, mon animal favori est le chat.")[-2:]
        value_source(say(client, b, TASTE)[-1], "chat", a, current)
        value_source(say(client, b, "Et avant ?")[-1], "chien", a, old)


def test_reported_bear_sequence_is_persisted_without_model_confirmation(tmp_path):
    path = tmp_path / "confirmed-bear.sqlite3"
    with client_for(path, inventory) as client:
        conversation = new_conversation(client)
        say(client, conversation, "mon animal préféré est le renard")
        say(client, conversation, "finalement je préfère le chat")
        taste_source, taste_reply = say(client, conversation, "enfaite je préfère les ours")[-2:]
        value_source(taste_reply, "ours", conversation, taste_source)
        favorite_source, favorite_reply = say(client, conversation, "finalement mon animal préférè est l'ours")[-2:]
        value_source(favorite_reply, "ours", conversation, favorite_source)
        same = say(client, conversation, 'oui mémorise "mon animal préféré est l\'ours"')[-1]
        assert "déjà enregistré" in same["content"]
        assert same["source_message_id"] == favorite_source["id"]
        assert {(row["value"], row["general"], row["status"]) for row in memories(client)} == {
            ("renard", False, "historical"), ("chat", True, "uncertain"),
            ("ours", True, "current"), ("ours", False, "current"),
        }

    with client_for(path, inventory) as restarted:
        other = new_conversation(restarted)
        value_source(say(restarted, other, TASTE)[-1], "ours", conversation, taste_source)
        value_source(say(restarted, other, FAVORITE)[-1], "ours", conversation, favorite_source)


@pytest.mark.parametrize("command", [
    'oui mémorise "mon animal préféré est l\'ours"',
    "Oui, mémorise « mon animal préféré est l'ours » !",
    "Mémorise que mon animal préféré est l'ours.",
])
def test_explicit_memory_command_keeps_the_user_quote(tmp_path, command):
    path = tmp_path / "explicit-command.sqlite3"
    with client_for(path, inventory) as client:
        conversation = new_conversation(client)
        source, reply = say(client, conversation, command)
        assert "J’ai enregistré localement" in reply["content"]
        value_source(reply, "ours", conversation, source)
        [memory] = memories(client)
        assert memory["content"].rstrip(".") == "mon animal préféré est l'ours"
        assert get_candidate_review(path, memory["id"])["source_content"] == command


@pytest.mark.parametrize("statement", [
    "son animal préféré est l'ours",
    "mon animal préféré est l'ours ?",
    "si je préférais les ours",
])
def test_unsupported_memory_command_is_refused_without_asking_the_model(tmp_path, statement):
    with client_for(tmp_path / "unsupported-command.sqlite3", inventory) as client:
        conversation = new_conversation(client)
        reply = say(client, conversation, f'Oui, memorise « {statement} »')[-1]
        assert "Aucun souvenir n’a été enregistré" in reply["content"]
        assert "source_message_id" not in reply
        assert memories(client) == []
