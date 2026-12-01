"""V0.11 sur SQLite jetable et transport Ollama fictif."""

import json
from datetime import timedelta, timezone
import sqlite3
from contextlib import closing

import httpx
import pytest

from app.conversation import store
from app.local_web import create_app
from app.memory import database
from app.memory.candidates import complete_job
from app.memory.jobs import claim_next_job, connect_existing
from app.memory.preference_language import parse_claims
from app.memory.preview import preview_message_extraction
from app.memory.review import list_candidate_reviews
from app.memory.search import search_memories
from test_local_mvp import HEADERS, client_for, inventory, new_conversation, send
from test_memory_retractions import messages, say, seed_legacy_preference


DOG = "Mon animal préféré est le chien."
CAT = "Finalement, mon animal préféré est le chat."
NOW = "Quel est mon animal préféré actuellement ?"
BEFORE = "Quel était mon animal préféré avant ?"
IN_2018 = "Quel est mon animal préféré en 2018 ?"
FOX = "Mon animal préféré est le renard."


def memories(client):
    return client.get("/api/memories").raise_for_status().json()["memories"]


def value_source(reply, value, conversation, source):
    assert f"« {value} »" in reply["content"]
    assert (reply["source_conversation_id"], reply["source_message_id"]) == (conversation, source["id"])


@pytest.mark.parametrize("original", [DOG, "À une époque, mon animal préféré était le chien"])
def test_change_across_conversations_with_sources_and_restart(tmp_path, original):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        dog, _ = say(client, a, original)
        cat, _ = say(client, b, CAT)
    with client_for(path, inventory) as client:
        c = new_conversation(client)
        value_source(say(client, c, NOW)[-1], "chat", b, cat)
        value_source(say(client, c, "Et avant ?")[-1], "chien", a, dog)
        unknown = say(client, c, IN_2018)[-1]
        assert "pas de déclaration datée" in unknown["content"] and "source_message_id" not in unknown
        timeline = say(client, c, "Comment mes goûts ont changé ?")[-1]
        assert "« chien »" in timeline["content"] and "« chat » actuellement" in timeline["content"]
        assert [source["source_message_id"] for source in timeline["memory_sources"]] == [dog["id"], cat["id"]]
        old, current = memories(client)
        assert (old["status"], current["status"]) == ("historical", "current")
        assert old["period_start"] is None and current["period_start"] is None
        assert old["observed_at"] == dog["created_at"] and old["recorded_at"]
        assert old["superseded_by"] == (current["id"] if original == DOG else None)


def test_false_fox_retracts_previously_historical_value_and_stale_reply(tmp_path):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a, b, c, d = [new_conversation(client) for _ in range(4)]
        fox, _ = say(client, a, FOX)
        say(client, b, CAT)
        value_source(say(client, c, BEFORE)[-1], "renard", a, fox)
        say(client, d, "Le renard n’a jamais été mon préféré, c’était un test, retire cette information")
        assert say(client, c, "Oublie cette information")[-1]["content"] == "Ce souvenir a déjà été retiré de la mémoire active."
    with client_for(path, inventory) as client:
        e = new_conversation(client)
        assert "pas d’ancienne préférence" in say(client, e, BEFORE)[-1]["content"]
        assert "« chat »" in say(client, e, NOW)[-1]["content"]
        assert [(m["value"], m["status"]) for m in memories(client)] == [("chat", "current")]
        [review] = list_candidate_reviews(path, source_conversation_id=a)
        assert review["review_status"] == review["temporal_status"] == "retracted"
        assert messages(client, a)[0]["memory_retracted"]


def test_undated_conflict_requests_clarification_without_inventing_history(tmp_path):
    with client_for(tmp_path / "timeline.sqlite", inventory) as client:
        a, b, c = [new_conversation(client) for _ in range(3)]
        dog, _ = say(client, a, DOG)
        cat, clash = say(client, b, "Mon animal préféré est le chat.")
        assert "contradictoires" in clash["content"]
        answer = say(client, c, NOW)[-1]
        assert "Quelle est ta préférence actuelle ?" in answer["content"]
        assert [source["source_message_id"] for source in answer["memory_sources"]] == [dog["id"], cat["id"]]
        assert {memory["status"] for memory in memories(client)} == {"conflicted"}
        assert "pas d’ancienne préférence" in say(client, c, BEFORE)[-1]["content"]
        confirmed = say(client, c, "Maintenant, c’est le chat.")[-2]
        value_source(say(client, c, NOW)[-1], "chat", c, confirmed)
        assert "pas d’ancienne préférence" in say(client, c, BEFORE)[-1]["content"]


def test_retroactive_year_and_day_keep_their_declared_precision(tmp_path):
    with client_for(tmp_path / "timeline.sqlite", inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        current, _ = say(client, a, "Mon animal préféré est le chat.")
        dog = say(client, a, "En 2018, mon animal préféré était le chien.")[-2]
        wolf = say(client, a, "Mon animal préféré était le loup le 2016-03-21.")[-2]
        value_source(say(client, b, NOW)[-1], "chat", a, current)
        value_source(say(client, b, IN_2018)[-1], "chien", a, dog)
        value_source(say(client, b, "En 2018, quel était mon animal préféré ?")[-1], "chien", a, dog)
        value_source(say(client, b, "Quel est mon animal préféré le 2016-03-21 ?")[-1], "loup", a, wolf)
        for date in ("le 2018-01-01", "le 2016-03-22", "en 2017"):
            assert "pas de déclaration datée" in say(client, b, f"Quel est mon animal préféré {date} ?")[-1]["content"]
        assert "invalide" in say(client, b, "Quel est mon animal préféré le 2018-02-30 ?")[-1]["content"]
        date_memory = next(memory for memory in memories(client) if memory["value"] == "chien")
        assert (date_memory["period_start"], date_memory["period_precision"]) == ("2018", "year")


def test_dated_alternatives_require_clarification_only_if_their_periods_overlap(tmp_path):
    with client_for(tmp_path / "timeline.sqlite", inventory) as client:
        a = new_conversation(client)
        say(client, a, "Le 2018-01-12, mon animal préféré était le chien.")
        say(client, a, "Le 2018-06-30, mon animal préféré était le chat.")
        assert "clarification" not in say(client, a, IN_2018)[-1]["content"]
        assert not any(memory["period_disputed"] for memory in memories(client))
        say(client, a, "En 2018, mon animal préféré était le loup.")
        answer = say(client, a, IN_2018)[-1]
        assert "clarification" in answer["content"] and len(answer["memory_sources"]) == 3
        assert all(memory["period_disputed"] for memory in memories(client))


def test_relative_has_fixed_anchor_and_retroactive_overlap_stays_disputed(tmp_path, monkeypatch):
    path = tmp_path / "timeline.sqlite"
    from app.memory import preference_language, preferences

    observed = "2025-12-31T23:20:00+00:00"
    to_local_date = preference_language.observation_date

    def paris_date(timestamp):
        return to_local_date(timestamp, timezone(timedelta(hours=1)))

    monkeypatch.setattr(preference_language, "observation_date", paris_date)
    monkeypatch.setattr(preferences, "observation_date", paris_date)
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        monkeypatch.setattr(store, "now", lambda: observed)
        source, _ = say(client, a, "Depuis l’an dernier, mon animal préféré est le chien.")
        say(client, a, "Depuis 2018, mon animal préféré est le chat.")
        assert "contradictoires" in say(client, a, NOW)[-1]["content"]
        [dog, cat] = memories(client)
        assert (dog["observed_at"], dog["period_start"], dog["period_precision"]) == (observed, "2025", "year")
        assert dog["recorded_at"].endswith("+00:00")
        assert cat["period_start"] == "2018"
    monkeypatch.setattr(store, "now", lambda: "2030-06-09T17:30:00+02:00")
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        assert "clarification" in say(client, a, "Quel est mon animal préféré en 2025 ?")[-1]["content"]
        assert "pas de déclaration datée" in say(client, a, "Quel est mon animal préféré en 2028 ?")[-1]["content"]
        assert next(m for m in memories(client) if m["source_message_id"] == source["id"])["period_start"] == "2025"


def test_source_deletion_does_not_revive_previous_value_or_leave_a_source_link(tmp_path):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a, b, c = [new_conversation(client) for _ in range(3)]
        dog, _ = say(client, a, DOG)
        say(client, b, CAT)
        combined = say(client, c, "Comment mes goûts ont changé ?")[-1]
        assert client.delete(f"/api/conversations/{b}", headers=HEADERS).json() == {"status": "deleted"}
    with client_for(path, inventory) as client:
        saved = next(m for m in messages(client, c) if m["id"] == combined["id"])
        assert saved["memory_retracted"] and [s["source_message_id"] for s in saved["memory_sources"]] == [dog["id"]]
        assert "pas de préférence actuelle" in say(client, c, NOW)[-1]["content"]
        value_source(say(client, c, BEFORE)[-1], "chien", a, dog)
        assert memories(client)[0]["superseded_by"] is None
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE conversation_messages SET content = 'Source modifiée.' WHERE id = ?", (dog["id"],))
        assert "pas d’ancienne préférence" in say(client, c, BEFORE)[-1]["content"]
        assert memories(client) == []


def test_one_clause_retraction_preserves_other_clause_and_blocks_running_job(tmp_path):
    path = tmp_path / "timeline.sqlite"
    store.initialize_conversations(db_path=path, enable_extraction=True)
    text = "J’aimais les chiens, désormais je préfère les chats."
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        source, _ = say(client, a, text)
        job = claim_next_job(path, model="fictif")
        report = preview_message_extraction(
            db_path=path, conversation_id=a, source_message_id=source["id"], model="fictif",
            responder=lambda *_: json.dumps({"quotes": [text]}),
        )
        assert report["candidates"]
        old, current = memories(client)
        assert (old["status"], current["status"]) == ("historical", "current")
        assert not old["favorite_attested"] and "goût déclaré" in say(client, b, "Comment mes goûts ont changé ?")[-1]["content"]
        value_source(say(client, b, "Quels animaux je préfère ?")[-1], "chat", a, source)
        assert client.post(f"/api/memories/{old['id']}/retract", headers=HEADERS).status_code == 200
        assert complete_job(path, job, report) == 0
        assert not messages(client, b)[-1].get("memory_retracted")
        assert "pas d’ancienne préférence" in say(client, b, "Quels animaux je préférais ?")[-1]["content"]
        value_source(say(client, b, "Quels animaux je préfère ?")[-1], "chat", a, source)
        [past_review, present_review] = list_candidate_reviews(path, source_conversation_id=a)
        assert (past_review["review_status"], present_review["review_status"]) == ("retracted", "approved")


def test_failed_change_keeps_previous_value_current(tmp_path, monkeypatch):
    from app.memory import preferences

    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        dog, _ = say(client, a, DOG)

        def failed_review(*args):
            raise sqlite3.OperationalError("test: approval failure")

        monkeypatch.setattr(preferences, "write_review", failed_review)
        assert send(client, b, CAT).status_code == 503
        assert messages(client, b) == []
        assert [(memory["value"], memory["status"]) for memory in memories(client)] == [("chien", "current")]
        value_source(say(client, b, NOW)[-1], "chien", a, dog)


def test_legacy_migration_is_additive_and_never_reinstates_a_retraction(tmp_path, monkeypatch):
    path = tmp_path / "timeline.sqlite"
    monkeypatch.setattr(database, "DB_PATH", path)
    create_app(path, None)
    a = store.create_conversation(db_path=path)
    fox = store.add_message(a, "user", FOX, db_path=path)
    dog = store.add_message(a, "user", DOG, db_path=path)
    database.add_memory("Signal de recherche locale", "fixture")
    assert search_memories("signal")
    with closing(connect_existing(path)) as conn, conn:
        fox_candidate = seed_legacy_preference(conn, fox, "animal préféré", retracted=True)
        dog_candidate = seed_legacy_preference(conn, dog, "animal préféré")
        conn.execute("DROP INDEX idx_memory_candidates_timeline")
        for column in (
            "preference_topic", "temporal_status", "period_kind", "period_text", "period_start", "period_precision",
            "superseded_by", "temporal_retracted_at", "temporal_correction_id",
        ):
            conn.execute(f"ALTER TABLE memory_candidates DROP COLUMN {column}")
        conn.execute("DROP TABLE memory_partial_retractions")
    for _ in range(2):
        with client_for(path, inventory, migrate_preferences=True) as client:
            [active] = memories(client)
            assert active["id"] == dog_candidate and active["source_message_id"] == dog
            assert active["status"] == "current" and active["period_start"] is None
            fox_review, dog_review = list_candidate_reviews(path, source_conversation_id=a)
            assert fox_review["id"] == fox_candidate and fox_review["review_status"] == "retracted"
            assert dog_review["id"] == dog_candidate and dog_review["revision"] == 1
            assert [m["id"] for m in messages(client, a)] == [fox, dog]
            assert "pas d’ancienne préférence" in say(client, new_conversation(client), BEFORE)[-1]["content"]
    assert search_memories("signal") and search_memories("renard") == []


def test_only_current_evidence_reaches_model_in_free_chat(tmp_path):
    seen = []

    def ollama(request):
        if request.url.path == "/api/chat":
            seen.append(json.loads(request.content)["messages"])
            return httpx.Response(200, json={"message": {"content": "Une idée de dessin."}})
        return inventory(request)

    with client_for(tmp_path / "timeline.sqlite", ollama) as client:
        a = new_conversation(client)
        say(client, a, DOG)
        say(client, a, CAT)
        say(client, a, BEFORE)
        say(client, a, "Propose un dessin sur le thème de mon animal préféré.")
    [prompt] = seen
    assert "chien" not in json.dumps(prompt, ensure_ascii=False)
    [current] = json.loads(prompt[-1]["content"])["souvenirs_approuves"]
    assert current["content"] == CAT and current["status"] == "current"


@pytest.mark.parametrize("text", [
    "Si je préférais les chiens, que ferais-tu ?",
    "Dans mon roman, désormais je préfère les chats.",
    "« À une époque, mon animal préféré était le chien », dit Lina.",
    "Est-ce que je préfère maintenant les chats ?",
    "Je ne préfère pas les chiens.",
    "Mon animal préféré était le chien le 2018-02-30.",
    "En 2035, mon animal préféré sera le chat.",
    "Mon animal préféré était le loup, c’était un test.",
])
def test_grammar_only_captures_supported_affirmations(text):
    assert parse_claims(text, "2026-11-29T13:00:00+01:00") == ()


def test_relative_without_reliable_reference_keeps_the_phrase_without_a_date():
    [claim] = parse_claims("Depuis l’an dernier, mon animal préféré est le chien.", "2026-11-29T15:10:00")
    assert (claim.period_kind, claim.period_text, claim.period_start) == ("since", "depuis l'an dernier", None)


NOTE_CHANGE = "Finalement, mon animal préféré est le chat, note le"
EDIT_CHANGE = "change le souvenir du chien en chat"
PAIRED_CHANGE = "mon animal préféré était le chien mais finalement c'est le chat, modifie le souvenir"


def preference_reviews(path, *conversations):
    return [review for conversation_id in conversations
            for review in list_candidate_reviews(path, source_conversation_id=conversation_id)]


@pytest.mark.parametrize(("text", "values"), [
    (NOTE_CHANGE, [("chat", "present")]),
    (PAIRED_CHANGE, [("chien", "past"), ("chat", "present")]),
    ("mon animal préféré était le chien mais maintenant c'est le chat", [("chien", "past"), ("chat", "present")]),
])
def test_change_declarations_use_literal_evidence_without_validity_dates(text, values):
    claims = parse_claims(text, "2026-11-29T13:00:00+01:00")
    assert [(claim.value, claim.tense) for claim in claims] == values
    assert all(claim.quote in text and claim.period_start is None for claim in claims)
    assert claims[-1].transition


def test_change_command_is_not_a_declaration():
    from app.memory.preference_language import parse_change

    assert parse_claims(EDIT_CHANGE, "2026-11-29T13:00:00+01:00") == ()
    change = parse_change(EDIT_CHANGE)
    assert (change.old_value, change.claim.value, change.claim.quote) == ("chien", "chat", "chat")


@pytest.mark.parametrize(("text", "seed_dog"), [
    (NOTE_CHANGE, True),
    (EDIT_CHANGE, True),
    (PAIRED_CHANGE, True),
    (PAIRED_CHANGE, False),
])
def test_reported_changes_commit_sourced_preferences_and_deduplicate(tmp_path, text, seed_dog):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        before = say(client, a, DOG)[0] if seed_dog else None
        source, reply = say(client, b, text)
        before = before or source
        assert "J’ai enregistré" in reply["content"] and "« chat »" in reply["content"]
        assert reply["source_message_id"] == source["id"]
        assert {ref["source_message_id"] for ref in reply["memory_sources"]} == {before["id"], source["id"]}

        timeline = memories(client)
        reviews = preference_reviews(path, a, b)
        for reformulation in (NOTE_CHANGE, EDIT_CHANGE, PAIRED_CHANGE):
            duplicate = say(client, b, reformulation)[-1]
            assert "déjà enregistré" in duplicate["content"]
            assert duplicate["source_message_id"] == source["id"]
        assert memories(client) == timeline
        assert preference_reviews(path, a, b) == reviews
        old, current = timeline
        assert old["status"] == "historical" and old["superseded_by"] == current["id"]
        assert current["status"] == "current"
        assert old["observed_at"] == before["created_at"] and current["observed_at"] == source["created_at"]
        assert old["period_start"] is None and current["period_start"] is None

    with client_for(path, inventory) as reopened:
        c, d = new_conversation(reopened), new_conversation(reopened)
        value_source(say(reopened, c, "quel est mon animal préféré maintenant ?")[-1], "chat", b, source)
        value_source(say(reopened, d, "et avant ?")[-1], "chien", a if seed_dog else b, before)
        assert "pas de déclaration datée" in say(reopened, d, IN_2018)[-1]["content"]


def test_note_command_stores_an_explicit_preference_but_cannot_guess_a_missing_reference(tmp_path):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        _, no_target = say(client, a, "Note le.")
        assert "Aucun souvenir n’a été enregistré" in no_target["content"]
        assert memories(client) == []
        source, reply = say(client, a, NOTE_CHANGE)[-2:]
        assert "J’ai enregistré" in reply["content"]
        [current] = memories(client)
        assert (current["value"], current["status"], current["source_message_id"]) == ("chat", "current", source["id"])


def test_command_does_not_create_or_replace_without_matching_current_memory(tmp_path):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        _, absent = say(client, a, EDIT_CHANGE)
        assert "Aucun souvenir n’a été modifié" in absent["content"]
        assert "source_message_id" not in absent
        assert preference_reviews(path, a) == []
        say(client, a, DOG)
        say(client, a, "Oublie le chien.")
        assert "Aucun souvenir n’a été modifié" in say(client, a, EDIT_CHANGE)[-1]["content"]
        assert memories(client) == []
        [dog] = preference_reviews(path, a)
        assert dog["temporal_status"] == "retracted"


@pytest.mark.parametrize("text", [NOTE_CHANGE, EDIT_CHANGE, PAIRED_CHANGE])
def test_change_is_rolled_back_when_confirmation_cannot_be_written(tmp_path, text):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a, b = new_conversation(client), new_conversation(client)
        say(client, a, DOG)
        original = memories(client)
        with closing(connect_existing(path)) as conn, conn:
            conn.execute(f"""
                CREATE TRIGGER deny_change_confirmation BEFORE INSERT ON conversation_messages
                WHEN NEW.role = 'assistant' AND NEW.conversation_id = {b}
                BEGIN SELECT RAISE(ABORT, 'confirmation refusée'); END
            """)
        response = send(client, b, text)
        assert response.status_code == 503
        assert "L’écriture locale n’a pas pu être confirmée" in response.json()["detail"]
        assert messages(client, b) == []
        assert memories(client) == original
        assert len(preference_reviews(path, a, b)) == 1


@pytest.mark.parametrize("text", [
    "Mon frère a dit : change le souvenir du chien en chat.",
    "« Finalement, je préfère les chats, note le »",
    "Dans mon roman, mon animal préféré était le chien mais finalement c'est le chat, modifie le souvenir",
    "Si mon animal préféré était le chien mais maintenant c'est le chat, peux-tu m'expliquer ?",
    "Ne change pas le souvenir du chien en chat.",
    "Mon animal préféré était le chien mais finalement ce n'est pas le chat, modifie le souvenir",
])
def test_non_assertions_cannot_modify_a_preference(tmp_path, text):
    assert parse_claims(text, "2026-11-29T13:00:00+01:00") == ()

    def fake_ollama(request):
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "**Souvenir mis à jour**. Confirme ensuite dans une fenêtre."}})
        return inventory(request)

    path = tmp_path / "timeline.sqlite"
    with client_for(path, fake_ollama) as client:
        a = new_conversation(client)
        say(client, a, DOG)
        request, reply = say(client, a, text)[-2:]
        assert request["memory_events"] == []
        if reply["reply_kind"] == "model":
            assert reply["content"] == "**Souvenir mis à jour**. Confirme ensuite dans une fenêtre."
        assert [(item["value"], item["status"]) for item in memories(client)] == [("chien", "current")]


def test_refuted_history_stays_retracted_and_leaves_the_current_value(tmp_path):
    path = tmp_path / "timeline.sqlite"
    with client_for(path, inventory) as client:
        a = new_conversation(client)
        say(client, a, "mon animal préféré était le renard mais maintenant c'est le chat")
        say(client, a, "renard n'a jamais été favori, c'était un test")
        assert "pas d’ancienne préférence" in say(client, a, BEFORE)[-1]["content"]
        assert "« chat »" in say(client, a, NOW)[-1]["content"]
    with client_for(path, inventory) as reopened:
        assert [(item["value"], item["status"]) for item in memories(reopened)] == [("chat", "current")]
        assert {review["temporal_status"] for review in preference_reviews(path, a)} == {"current", "retracted"}
