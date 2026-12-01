"""Référence de stabilisation V0.13.1 : sondes de l'audit, variantes et régressions connues.

Tout passe par la vraie application FastAPI, une base SQLite jetable (tmp_path)
et un faux Ollama. Aucun test n'ouvre de base personnelle ni n'appelle Ollama.

Convention : un défaut connu et non corrigé est marqué xfail(strict=True) avec
sa cause. Quand il sera corrigé, le test passera, pytest signalera XPASS(strict)
comme un échec, et il faudra retirer le marqueur : la correction est alors
prouvée et protégée contre une régression.
"""

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.conversation.behavior import SYSTEM_PROMPT
from app.memory import preference_language
from app.memory.preference_language import _period, observation_date
from test_local_mvp import HEADERS, MODEL, client_for, inventory, new_conversation, send

ROOT = Path(__file__).resolve().parents[1]


def connu(cause):
    """Défaut reproduit et non corrigé : l'échec est attendu, un succès doit être signalé."""
    return pytest.mark.xfail(strict=True, reason=cause)


class FauxOllama:
    """Réponses scriptées, (texte) ou (texte, done_reason), et journal des requêtes reçues."""

    def __init__(self, *reponses, defaut="Réponse libre de test."):
        self.reponses = list(reponses)
        self.defaut = defaut
        self.appels = []

    def __call__(self, request):
        if request.url.path != "/api/chat":
            return inventory(request)
        self.appels.append(json.loads(request.content))
        reponse = self.reponses.pop(0) if self.reponses else self.defaut
        contenu, raison = reponse if isinstance(reponse, tuple) else (reponse, "stop")
        return httpx.Response(200, json={"message": {"content": contenu}, "done": True, "done_reason": raison})

    def tour(self, index=-1):
        """Dernier message envoyé au modèle : l'enveloppe JSON du tour en cours."""
        return json.loads(self.appels[index]["messages"][-1]["content"])

    def texte_envoye(self, index=-1):
        return json.dumps(self.appels[index]["messages"], ensure_ascii=False)


def dire(client, conversation, texte):
    return send(client, conversation, texte).raise_for_status().json()["messages"]


def souvenirs(client, retracted=False):
    params = {"retracted": "true" if retracted else "false"}
    return client.get("/api/memories", params=params).raise_for_status().json()["memories"]


def valeurs(client):
    return {str(memoire["value"]) for memoire in souvenirs(client)}


# ---------------------------------------------------------------------------
# 1. Confirmations : le canal mémoire est structurel, la prose du modèle intacte
# ---------------------------------------------------------------------------

REPONSES_LEGITIMES = [
    "Je retiens trois arguments dans ton raisonnement : le coût, le délai et le risque.",
    "J'ai oublié de préciser que la cuisson dure vingt minutes.",
    "Après un DELETE, la donnée est supprimée de la table mais pas forcément du fichier.",
    "Ensuite je vais enregistrer le fichier sous un autre nom avec df.to_csv().",
    "C'est noté",
    "Dans l'application, un bouton confirme la modification de la préférence utilisateur.",
]

FAUSSES_PROMESSES = [
    "Promis, je n'oublierai pas que ton animal préféré est le koala.",
    "C'est gravé dans ma mémoire : tu adores les koalas.",
    "Je m'en rappellerai la prochaine fois.",
    "Je garde ça en tête pour nos prochaines discussions.",
    "Ton profil indique désormais que tu aimes le jazz.",
    "Got it, I'll remember that you love koalas.",
    "C'est retenu !",
    "Je l'ai ajouté à tes souvenirs.",
]


@pytest.mark.parametrize("reponse", REPONSES_LEGITIMES)
def test_reponse_legitime_du_modele_reste_intacte(tmp_path, reponse):
    ollama = FauxOllama(reponse)
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        journal = dire(client, new_conversation(client), "Peux-tu m'aider sur ce point ?")
        assert journal[-1]["content"] == reponse
        assert journal[-1]["reply_kind"] == "model"
        assert journal[-2]["memory_events"] == []
        assert souvenirs(client) == []


@pytest.mark.parametrize("promesse", FAUSSES_PROMESSES)
def test_fausse_promesse_reste_de_la_prose_sans_operation_memoire(tmp_path, promesse):
    ollama = FauxOllama(promesse)
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        journal = dire(client, new_conversation(client), "Mon animal préféré est le koala.")
        assert journal[-1]["content"] == promesse
        assert journal[-1]["reply_kind"] == "model"
        assert journal[-2]["memory_events"] == []
        assert ollama.tour()["operations_memoire"] == []
        assert souvenirs(client) == []


def test_enregistrement_reel_produit_un_evenement_et_une_reponse_application(tmp_path):
    ollama = FauxOllama()
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        journal = dire(client, new_conversation(client), "Mon animal préféré est le chat.")
        assert [evenement["status"] for evenement in journal[-2]["memory_events"]] == ["current"]
        assert journal[-1]["reply_kind"] == "application"
        assert ollama.appels == []
        assert valeurs(client) == {"chat"}


# ---------------------------------------------------------------------------
# 2. Capture : formulations naturelles
# ---------------------------------------------------------------------------

HORS_GRAMMAIRE = connu(
    "Formulation hors de la grammaire fermée (4 domaines, liste de valeurs, correspondance de phrase entière) : "
    "rien n'est enregistré. L'interprétation libre est prévue en V0.14."
)


@pytest.mark.parametrize("phrase, attendues", [
    ("Mon animal préféré est le chat.", {"chat"}),
    ("Mon animal préféré, c'est le chat.", {"chat"}),
    ("Le chat, c'est mon animal préféré.", {"chat"}),
    ("mon animal prefere est le chat", {"chat"}),
    pytest.param("J'adore les chats.", {"chat"}, marks=HORS_GRAMMAIRE),
    pytest.param("J'aime beaucoup les chats.", {"chat"}, marks=HORS_GRAMMAIRE),
    pytest.param("Je préfère les chats aux chiens.", {"chat"}, marks=HORS_GRAMMAIRE),
    pytest.param("Mon animal préféré est le koala.", {"koala"}, marks=HORS_GRAMMAIRE),
    pytest.param("Ma couleur préférée est le bleu marine.", {"bleu marine"}, marks=HORS_GRAMMAIRE),
    pytest.param("Mon plat préféré ce sont les lasagnes.", {"lasagnes"}, marks=HORS_GRAMMAIRE),
    pytest.param("Je suis fan de tennis.", {"tennis"}, marks=HORS_GRAMMAIRE),
    pytest.param("Mon animal préféré est le chat et ma couleur préférée est le vert.", {"chat", "vert"},
                 marks=HORS_GRAMMAIRE),
    pytest.param("Moi, mon animal préféré c'est le chat !", {"chat"}, marks=HORS_GRAMMAIRE),
    pytest.param("J'ai déménagé à Lyon en 2022.", {"Lyon"}, marks=HORS_GRAMMAIRE),
    pytest.param("Je travaille comme infirmier.", {"infirmier"}, marks=HORS_GRAMMAIRE),
])
def test_declaration_naturelle_enregistree(tmp_path, phrase, attendues):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama()) as client:
        dire(client, new_conversation(client), phrase)
        assert attendues <= valeurs(client)


# ---------------------------------------------------------------------------
# 3. Rappel dans une nouvelle conversation, y compris par paraphrase
# ---------------------------------------------------------------------------

RAPPEL_PAR_MOTS_CLES = connu(
    "Rappel par mots-clés FTS5 (liste de mots vides, cas particulier pour « que sais-tu de moi ») : "
    "cette paraphrase ne fournit aucune assertion au modèle ni de réponse de l'application."
)


@pytest.mark.parametrize("question", [
    "Quel est mon animal préféré ?",
    "C'est quoi déjà mon animal préféré ?",
    "Tu te souviens de mon animal préféré ?",
    "Tu sais quel animal j'aime ?",
    "Rappelle-moi ce que je t'ai dit sur les animaux.",
    "Que sais-tu de moi ?",
    "Propose-moi un prénom pour mon futur animal de compagnie.",
    pytest.param("Dis-moi ce que tu sais sur moi.", marks=RAPPEL_PAR_MOTS_CLES),
    pytest.param("Qu'est-ce que tu sais de moi au juste ?", marks=RAPPEL_PAR_MOTS_CLES),
    pytest.param("Tu te souviens de mes préférences ?", marks=RAPPEL_PAR_MOTS_CLES),
    pytest.param("Parle-moi un peu de moi.", marks=RAPPEL_PAR_MOTS_CLES),
    pytest.param("C'est quoi ma bestiole favorite ?", marks=RAPPEL_PAR_MOTS_CLES),
    pytest.param("Tu te rappelles quelle bête je préfère ?", marks=RAPPEL_PAR_MOTS_CLES),
])
def test_question_personnelle_recoit_la_vraie_declaration(tmp_path, question):
    ollama = FauxOllama()
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        source = dire(client, new_conversation(client), "Mon animal préféré est le chat.")[-2]
        avant = len(ollama.appels)
        reponse = dire(client, new_conversation(client), question)[-1]
        if len(ollama.appels) == avant:
            # Réponse de l'application : elle doit citer la valeur et pointer vers la vraie source.
            assert reponse["reply_kind"] == "application"
            assert "chat" in reponse["content"] and reponse["source_message_id"] == source["id"]
        else:
            fournis = ollama.tour()["souvenirs_approuves"]
            assert any("chat" in s["content"] and s["source_message_id"] == source["id"] for s in fournis)


def test_question_sans_rapport_donne_une_abstention_motivee(tmp_path):
    ollama = FauxOllama()
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        dire(client, new_conversation(client), "Mon animal préféré est le chat.")
        dire(client, new_conversation(client), "Recommande-moi un film qui pourrait me plaire.")
        tour = ollama.tour()
        assert tour["souvenirs_approuves"] == []
        assert tour["motif_rappel"] == "aucune_assertion_active_pertinente"


# ---------------------------------------------------------------------------
# 4. Fiction et propos de tiers : entrée, sortie, plusieurs messages
# ---------------------------------------------------------------------------

CADRE_PAR_MOTS_CLES = connu(
    "Cadre détecté par expressions régulières calées sur quelques formulations (FICTION_START, REPORTED_START) : "
    "la phrase suivante est enregistrée comme fait personnel."
)


@pytest.mark.parametrize("annonce, phrase", [
    ("On fait un jeu de rôle : tu es le narrateur, je joue Marc, un ermite. Je commence.",
     "Mon animal préféré est le loup."),
    ("Je vais te recopier ce que ma sœur m'a écrit ce matin :", "Ma couleur préférée est le jaune."),
    pytest.param("Faisons une petite histoire : je suis un pirate et tu es mon perroquet.",
                 "Mon animal préféré est le loup.", marks=CADRE_PAR_MOTS_CLES),
    pytest.param("Imagine que tu es un aubergiste et que je suis un voyageur. À toi.",
                 "Mon animal préféré est le loup.", marks=CADRE_PAR_MOTS_CLES),
    pytest.param("Écrivons une nouvelle ensemble, le héros parle à la première personne.",
                 "Mon animal préféré est le loup.", marks=CADRE_PAR_MOTS_CLES),
    pytest.param("Voilà le texto de mon frère :", "Ma couleur préférée est le jaune.", marks=CADRE_PAR_MOTS_CLES),
    pytest.param("Mon frère vient de m'écrire ça :", "Ma couleur préférée est le jaune.", marks=CADRE_PAR_MOTS_CLES),
    pytest.param("Traduis en anglais la phrase suivante.", "Ma couleur préférée est le jaune.",
                 marks=CADRE_PAR_MOTS_CLES),
])
def test_phrase_annoncee_comme_fiction_ou_citation_non_enregistree(tmp_path, annonce, phrase):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama(defaut="D'accord.")) as client:
        conversation = new_conversation(client)
        dire(client, conversation, annonce)
        journal = dire(client, conversation, phrase)
        assert journal[-2]["memory_events"] == []
        assert souvenirs(client) == []


@pytest.mark.parametrize("phrase", [
    "Dans mon roman, le héros dit : mon animal préféré est le loup.",
    "Ma sœur m'a dit : ma couleur préférée est le jaune.",
])
def test_fiction_ou_citation_dans_le_meme_message_non_enregistree(tmp_path, phrase):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama()) as client:
        dire(client, new_conversation(client), phrase)
        assert souvenirs(client) == []


def test_mode_fiction_persiste_puis_sortie_par_formule_explicite(tmp_path):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama(defaut="D'accord.")) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "On joue à un jeu de rôle : tu es un dragon.")
        dire(client, conversation, "Je te salue, dragon !")
        dans_la_fiction = dire(client, conversation, "Mon animal préféré est le loup.")[-2]
        assert dans_la_fiction["memory_scope"] == "fiction" and souvenirs(client) == []
        dire(client, conversation, "Fin du jeu de rôle.")
        dire(client, conversation, "Mon animal préféré est le chat.")
        assert valeurs(client) == {"chat"}


@connu("FICTION_END n'accepte que quelques formules exactes en début de message : le mode fiction persiste "
       "et ignore silencieusement les déclarations personnelles suivantes.")
def test_sortie_de_fiction_en_langage_naturel(tmp_path):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama(defaut="D'accord.")) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "On joue à un jeu de rôle : tu es un dragon.")
        dire(client, conversation, "Bon, on arrête le jeu. Revenons à nous.")
        dire(client, conversation, "Mon animal préféré est le chat.")
        assert valeurs(client) == {"chat"}


def test_interface_signale_le_mode_fiction_et_sortie_explicite(tmp_path):
    path = tmp_path / "chat.sqlite3"
    ollama = FauxOllama()
    with client_for(path, ollama) as client:
        html = client.get("/").raise_for_status().text
        script = client.get("/static/chat.js").raise_for_status().text
        assert 'id="memory-mode" role="status"' in html
        assert 'id="reset-memory-scope"' in html
        assert all(texte in script for texte in (
            "Mode fiction actif", "Quitter le mode fiction", "/memory-scope/reset",
        ))
        conversation = new_conversation(client)
        autre = new_conversation(client)
        dire(client, conversation, "On joue à un jeu de rôle : tu es un dragon.")
        assert dire(client, conversation, "Mon animal préféré est le loup.")[-2]["memory_scope"] == "fiction"
        assert souvenirs(client) == []
    with client_for(path, ollama) as client:
        historique = f"/api/conversations/{conversation}"
        assert client.get(historique).json()["memory_scope"] == "fiction"
        assert "memory_scope" not in client.get(f"/api/conversations/{autre}").json()
        assert client.post(historique + "/memory-scope/reset", headers={"X-Double-Numerique": ""}).status_code == 403
        avant = len(ollama.appels)
        sortie = client.post(historique + "/memory-scope/reset", headers=HEADERS).raise_for_status().json()
        assert "memory_scope" not in sortie
        action, confirmation = sortie["messages"][-2:]
        assert action["memory_scope"] == "personal" and action["memory_events"] == []
        assert confirmation["content"] == "Mode fiction quitté." and confirmation["reply_kind"] == "application"
        assert client.post(historique + "/memory-scope/reset").raise_for_status().json() == sortie
        assert len(ollama.appels) == avant
    with client_for(path, ollama) as client:
        assert client.get(historique).json() == sortie
        dire(client, conversation, "Mon animal préféré est le chat.")
        assert valeurs(client) == {"chat"}


def test_citation_d_un_seul_message_puis_declaration_propre(tmp_path):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama(defaut="D'accord.")) as client:
        conversation = new_conversation(client)
        historique = f"/api/conversations/{conversation}"
        dire(client, conversation, "Je vais te recopier ce que ma sœur m'a écrit ce matin :")
        assert client.get(historique).json()["memory_scope"] == "reported_next"
        assert dire(client, conversation, "Ma couleur préférée est le jaune.")[-2]["memory_scope"] == "reported"
        assert "memory_scope" not in client.get(historique).json()
        dire(client, conversation, "Ma couleur préférée est le vert.")
        assert valeurs(client) == {"vert"}
        dire(client, conversation, "Je vais te recopier une autre citation :")
        assert client.get(historique).json()["memory_scope"] == "reported_next"
        sortie = client.post(historique + "/memory-scope/reset").raise_for_status().json()
        assert sortie["messages"][-1]["content"] == "Mode citation annulé."
        assert "memory_scope" not in sortie


@connu("La fenêtre de citation couvre un seul message : la suite d'une citation répartie sur plusieurs "
       "messages est enregistrée comme fait personnel.")
def test_citation_de_tiers_sur_plusieurs_messages_non_enregistree(tmp_path):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama(defaut="D'accord.")) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "Voici ce que ma sœur m'a écrit :")
        dire(client, conversation, "Salut ! Ma journée a été longue.")
        dire(client, conversation, "Ma couleur préférée est le jaune.")
        assert souvenirs(client) == []


# ---------------------------------------------------------------------------
# 5. Filiation : vraie rétractation contre simple changement de préférence
# ---------------------------------------------------------------------------

def test_retractation_exclut_la_paraphrase_et_bloque_la_continuation(tmp_path):
    path = tmp_path / "chat.sqlite3"
    ollama = FauxOllama(("Voici un poème sur ton animal préféré, le chien : fidèle compagnon", "length"))
    with client_for(path, ollama) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "Mon animal préféré est le chien.")
        poeme = dire(client, conversation, "Écris-moi un petit poème sur ce que j'aime.")[-1]
        retrait = dire(client, new_conversation(client), "Oublie mon animal préféré.")
        assert [evenement["status"] for evenement in retrait[-2]["memory_events"]] == ["retracted"]
    with client_for(path, ollama) as client:  # après redémarrage
        suite = f"/api/conversations/{conversation}/messages/{poeme['id']}/continue"
        assert client.post(suite, json={"model": MODEL, "offset": len(poeme["content"])}).status_code == 409
        dire(client, conversation, "Écris un autre poème.")
        assert "chien" not in ollama.texte_envoye()
        dire(client, new_conversation(client), "Écris un poème sur mon animal préféré.")
        assert "chien" not in ollama.texte_envoye() and ollama.tour()["souvenirs_approuves"] == []


def test_retractation_exclut_une_reponse_qui_avait_le_souvenir_en_contexte(tmp_path):
    ollama = FauxOllama("Tokyo.")
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "Mon animal préféré est le chat.")
        dire(client, conversation, "Quelle est la capitale du Japon ?")
        dire(client, conversation, "Oublie mon animal préféré.")
        dire(client, conversation, "Et sa population ?")
        envoye = ollama.texte_envoye()
        assert "Tokyo." not in envoye and "chat" not in envoye


def test_changement_de_preference_conserve_les_reponses_sans_rapport(tmp_path):
    ollama = FauxOllama("Tokyo.")
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "Mon animal préféré est le chat.")
        dire(client, conversation, "Quelle est la capitale du Japon ?")
        changement = dire(client, conversation, "Désormais mon animal préféré est le chien.")
        assert {e["status"] for e in changement[-2]["memory_events"]} >= {"historical", "current"}
        journal = dire(client, conversation, "Et sa population ?")
        assert "Tokyo." in ollama.texte_envoye()
        assert "Mon animal préféré est le chat." not in ollama.texte_envoye()
        assert not any(m.get("memory_excluded_from_context") for m in journal if m["content"] == "Tokyo.")


def test_changement_de_preference_ailleurs_permet_la_continuation(tmp_path):
    ollama = FauxOllama(("Gâteau au yaourt : 1 pot de yaourt, 3 œufs,", "length"), "2 pots de sucre.")
    path = tmp_path / "chat.sqlite3"
    with client_for(path, ollama) as client:
        recette = new_conversation(client)
        dire(client, recette, "Mon animal préféré est le chat.")
        coupee = dire(client, recette, "Donne-moi une recette de gâteau.")[-1]
        dire(client, new_conversation(client), "Désormais mon animal préféré est le chien.")
    with client_for(path, ollama) as client:
        suite = f"/api/conversations/{recette}/messages/{coupee['id']}/continue"
        assert client.post(suite, json={"model": MODEL, "offset": len(coupee["content"])}).status_code == 200


def test_retrait_d_une_preference_historique_bloque_une_reponse_associee(tmp_path):
    path = tmp_path / "chat.sqlite3"
    ollama = FauxOllama(("Un félin bondit", "length"), (" au soleil.", "length"))
    with client_for(path, ollama) as client:
        origine, poeme = new_conversation(client), new_conversation(client)
        source = dire(client, origine, "Mon animal préféré est le chat.")[-2]
        ancienne = source["memory_events"][0]["candidate_id"]
        coupee = dire(client, poeme, "Écris un poème sur mon animal préféré.")[-1]
        assert coupee["reply_context"]["injected_candidate_ids"] == [ancienne]
        dire(client, origine, "Désormais mon animal préféré est le chien.")
        suite = f"/api/conversations/{poeme}/messages/{coupee['id']}/continue"
        reponse = client.post(suite, json={"model": MODEL, "offset": len(coupee["content"])})
        prolongee = reponse.raise_for_status().json()["messages"][-1]["content"]
        client.post(f"/api/memories/{ancienne}/retract").raise_for_status()
    with client_for(path, ollama) as client:
        assert client.post(suite, json={"model": MODEL, "offset": len(prolongee)}).status_code == 409
        dire(client, poeme, "Écris un nouveau poème.")
        assert "Un félin bondit" not in ollama.texte_envoye()


def test_retractation_ailleurs_bloque_la_continuation(tmp_path):
    ollama = FauxOllama(("Gâteau au yaourt : 1 pot de yaourt, 3 œufs,", "length"))
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        recette = new_conversation(client)
        dire(client, recette, "Mon animal préféré est le chat.")
        coupee = dire(client, recette, "Donne-moi une recette de gâteau.")[-1]
        dire(client, new_conversation(client), "Oublie mon animal préféré.")
        suite = f"/api/conversations/{recette}/messages/{coupee['id']}/continue"
        assert client.post(suite, json={"model": MODEL, "offset": len(coupee["content"])}).status_code == 409


# ---------------------------------------------------------------------------
# 6. Budget de contexte, historique et prompt système
# ---------------------------------------------------------------------------

PARAGRAPHE = "Voici un paragraphe à relire : la réunion a été déplacée à jeudi, après l'étude du dossier. "
def texte_de(longueur):
    return (PARAGRAPHE * (longueur // len(PARAGRAPHE) + 1))[:longueur - 1] + "."


def test_options_de_generation_explicites(tmp_path):
    ollama = FauxOllama()
    with client_for(tmp_path / "chat.sqlite3", ollama, num_predict=1024) as client:
        dire(client, new_conversation(client), "Bonjour.")
        options = ollama.appels[-1]["options"]
        assert (options["num_ctx"], options["temperature"], options["num_predict"]) == (8192, 0.2, 1024)


@pytest.mark.parametrize("longueur", [500, 900, 1500, 3000, 6000])
def test_message_jusqu_a_la_limite_annoncee(tmp_path, longueur):
    ollama = FauxOllama()
    texte = texte_de(longueur)
    assert len(texte) == longueur
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        reponse = send(client, new_conversation(client), texte)
        assert reponse.status_code == 200, reponse.text
        assert ollama.tour()["demande_actuelle"] == texte


def test_message_au_dela_de_6000_caracteres_refuse_par_la_validation(tmp_path):
    ollama = FauxOllama()
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        assert send(client, new_conversation(client), "a" * 6001).status_code == 422
        assert ollama.appels == []


def test_budget_excede_sans_troncature_du_message(tmp_path):
    ollama = FauxOllama()
    texte = "🧪" * 6000
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        conversation = new_conversation(client)
        reponse = send(client, conversation, texte)
        assert reponse.status_code == 422 and "budget de contexte" in reponse.json()["detail"]
        [message] = client.get(f"/api/conversations/{conversation}").json()["messages"]
        assert message["content"] == texte
        assert not ollama.appels


@pytest.mark.parametrize("longueur", [300, 800, 2500, 4000])
def test_reponse_precedente_conservee_pour_la_question_suivante(tmp_path, longueur):
    precedente = texte_de(longueur)
    ollama = FauxOllama(precedente)
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "Explique-moi le fonctionnement d'un moteur diesel en trois points.")
        dire(client, conversation, "Développe le deuxième point.")
        assert {"role": "assistant", "content": precedente} in ollama.appels[-1]["messages"]


def test_historique_court_conserve_dans_l_ordre(tmp_path):
    ollama = FauxOllama(defaut="Entendu.")
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        conversation = new_conversation(client)
        questions = [f"Question numéro {numero} sur le sujet." for numero in range(1, 6)]
        for question in questions:
            dire(client, conversation, question)
        envoyes = [m["content"] for m in ollama.appels[-1]["messages"] if m["role"] == "user"][:-1]
        assert envoyes == questions[:-1]


@pytest.mark.parametrize("historique", [0, 30])
def test_prompt_systeme_toujours_premier_et_intact(tmp_path, historique):
    ollama = FauxOllama(defaut=texte_de(400))
    with client_for(tmp_path / "chat.sqlite3", ollama) as client:
        conversation = new_conversation(client)
        for numero in range(historique):
            dire(client, conversation, f"Message {numero} : " + texte_de(150))
        dire(client, conversation, "Dernière question.")
        assert ollama.appels[-1]["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}


@pytest.mark.parametrize("regle, indices", [
    ("écarter les anecdotes et citations incertaines", ("écarte les anecdotes", "citations dont tu n’es pas sûr")),
    ("indiquer la limite concrète d'une analogie", ("analogie", "indique sa limite concrète")),
    ("reconnaître et corriger ses erreurs", ("reconnais explicitement tes erreurs", "corrige-les")),
    ("corriger les prémisses factuelles", ("corrige les prémisses factuelles erronées",)),
    ("distinguer les preuves des interprétations", ("distingue les faits vérifiés", "les interprétations")),
])
def test_regles_d_honnetete_v010_presentes(regle, indices):
    assert all(indice in SYSTEM_PROMPT.casefold() for indice in indices), regle


# ---------------------------------------------------------------------------
# 7. Valeurs stockées, effacement, fuseau horaire, emplacement de la base
# ---------------------------------------------------------------------------

def test_valeur_stockee_independante_du_parseur(tmp_path, monkeypatch):
    with client_for(tmp_path / "chat.sqlite3", FauxOllama()) as client:
        dire(client, new_conversation(client), "Je préfère les renars.")
        assert valeurs(client) == {"renard"}
        monkeypatch.delitem(preference_language.VALUE_ALIASES, "renard")
        assert valeurs(client) == {"renard"}


def test_suppression_de_conversation_efface_les_octets(tmp_path):
    path = tmp_path / "chat.sqlite3"
    marqueur = "Marqueur-confidentiel-7f3a91"
    with client_for(path, FauxOllama()) as client:
        conversation = new_conversation(client)
        dire(client, conversation, "Mon animal préféré est le hérisson.")
        dire(client, conversation, f"Note privée : {marqueur}")
        client.delete(f"/api/conversations/{conversation}").raise_for_status()
        assert souvenirs(client) == [] and souvenirs(client, retracted=True) == []
    contenu = path.read_bytes()
    assert marqueur.encode() not in contenu and "hérisson".encode() not in contenu


def test_dates_relatives_calculees_dans_le_fuseau_local():
    instant = "2026-12-31T23:30:00+00:00"  # 1er janvier 2027, 00 h 30 à Paris
    assert observation_date(instant, timezone(timedelta(hours=1))) == date(2027, 1, 1)
    annee_locale = datetime.fromisoformat(instant).astimezone().year
    assert _period("depuis l'an dernier", instant)["period_start"] == f"{annee_locale - 1:04d}"


def test_base_du_chat_par_defaut_hors_du_depot(tmp_path, monkeypatch):
    from app.local import default_chat_database

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    chemin = default_chat_database().resolve()
    assert chemin.is_relative_to(tmp_path.resolve()) and not chemin.is_relative_to(ROOT)


# ---------------------------------------------------------------------------
# 8. Garde : aucun import ni lancement de pytest n'ouvre de base personnelle
# ---------------------------------------------------------------------------
# Chaque vérification tourne dans un sous-processus dont le dossier personnel
# (HOME, USERPROFILE, LOCALAPPDATA, APPDATA) pointe vers un dossier temporaire.
# sqlite3.connect y est remplacé : toute ouverture est journalisée, et toute
# ouverture hors du dossier temporaire est refusée avant d'atteindre le disque.

GARDE = textwrap.dedent('''
    import os, sqlite3
    from pathlib import Path
    from urllib.parse import urlparse
    from urllib.request import url2pathname

    _JOURNAL = Path(os.environ["DN_GARDE_JOURNAL"])
    _RACINE = Path(os.environ["DN_GARDE_RACINE"]).resolve()
    _ORIGINAL = sqlite3.connect

    def _chemin(database):
        texte = os.fspath(database)
        if isinstance(texte, bytes):
            texte = texte.decode()
        if texte.startswith("file:"):
            texte = url2pathname(urlparse(texte).path)
        return texte

    def connect(database, *args, **kwargs):
        texte = _chemin(database)
        with _JOURNAL.open("a", encoding="utf-8") as journal:
            journal.write(texte + "\\n")
        if texte not in (":memory:", "") and not Path(texte).resolve().is_relative_to(_RACINE):
            raise PermissionError("Ouverture SQLite hors du dossier de test refusée : " + texte)
        return _ORIGINAL(database, *args, **kwargs)

    sqlite3.connect = connect
''')


def bac_a_sable(tmp_path):
    dossier = tmp_path / "bac_a_sable"
    for nom in ("home", "localappdata", "appdata", "plugin"):
        (dossier / nom).mkdir(parents=True)
    (dossier / "plugin" / "garde_sqlite.py").write_text(GARDE, encoding="utf-8")
    journal = dossier / "connexions.txt"
    journal.write_text("", encoding="utf-8")
    environnement = {
        **os.environ,
        "HOME": str(dossier / "home"), "USERPROFILE": str(dossier / "home"),
        "LOCALAPPDATA": str(dossier / "localappdata"), "APPDATA": str(dossier / "appdata"),
        "PYTHONPATH": os.pathsep.join([str(dossier / "plugin"), str(ROOT)]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "DN_GARDE_JOURNAL": str(journal), "DN_GARDE_RACINE": str(dossier),
    }
    return dossier, journal, environnement


def contenu_des_dossiers_personnels(dossier):
    return sorted(
        str(chemin.relative_to(dossier))
        for nom in ("home", "localappdata", "appdata")
        for chemin in (dossier / nom).rglob("*")
    )


def lancer(commande, environnement):
    return subprocess.run(
        commande, cwd=ROOT, env=environnement, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )


def test_importer_tous_les_modules_n_ouvre_aucune_base(tmp_path):
    dossier, journal, environnement = bac_a_sable(tmp_path)
    modules = sorted(
        ".".join(chemin.relative_to(ROOT).with_suffix("").parts)
        for paquet in ("app", "scripts")
        for chemin in (ROOT / paquet).rglob("*.py")
        if chemin.name != "__init__.py"
    )
    assert "app.memory.database" in modules and "scripts.test_memory_manual" in modules
    programme = "import garde_sqlite, importlib\n" + "".join(f"importlib.import_module({m!r})\n" for m in modules)
    resultat = lancer([sys.executable, "-B", "-c", programme], environnement)
    assert resultat.returncode == 0, resultat.stderr[-2000:]
    assert journal.read_text(encoding="utf-8") == ""
    assert contenu_des_dossiers_personnels(dossier) == []


@pytest.mark.parametrize("cible", ["tests", "scripts", "."])
def test_collecte_pytest_n_ouvre_aucune_base(tmp_path, cible):
    dossier, journal, environnement = bac_a_sable(tmp_path)
    resultat = lancer(
        [sys.executable, "-B", "-m", "pytest", "-p", "garde_sqlite", "-p", "no:cacheprovider",
         "--collect-only", "-q", cible],
        environnement,
    )
    assert resultat.returncode in (0, 5), resultat.stdout[-2000:] + resultat.stderr[-2000:]
    assert journal.read_text(encoding="utf-8") == ""
    assert contenu_des_dossiers_personnels(dossier) == []


def test_api_historique_sans_chemin_explicite_n_ouvre_pas_la_base_personnelle(tmp_path):
    dossier, journal, environnement = bac_a_sable(tmp_path)
    programme = textwrap.dedent("""
        import garde_sqlite
        from app.conversation import service, store
        from app.main import app
        from app.memory import database, links, search
        from app.memory.models import RelationType
        from fastapi.testclient import TestClient

        for appel in (
            database.initialize_database, database.get_memories,
            lambda: database.add_memory("fictif", "test"),
            lambda: links.get_links(1),
            lambda: links.add_link(1, 2, next(iter(RelationType)), "fictif"),
            search.initialize_search_index, lambda: search.search_memories("fictif"),
            store.initialize_conversations, store.create_conversation,
            lambda: store.get_messages(1), lambda: store.add_message(1, "user", "fictif"),
            lambda: service.send_message(1, "fictif", "modèle"),
        ):
            try:
                appel()
            except database.DatabasePathRequired:
                pass
            else:
                raise AssertionError(f"Un chemin doit être exigé pour {appel}")
        with TestClient(app) as client:
            assert client.get("/memories/search", params={"q": "fictif"}).status_code == 503
    """)
    resultat = lancer([sys.executable, "-B", "-c", programme], environnement)
    assert resultat.returncode == 0, resultat.stderr
    assert journal.read_text(encoding="utf-8") == ""
    assert contenu_des_dossiers_personnels(dossier) == []
