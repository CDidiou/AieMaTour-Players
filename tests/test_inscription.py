"""Inscription, mot de passe et adresse e-mail gérés par le joueur."""

import sqlite3

import pytest
from test_api import MOT_DE_PASSE, _client, _conforme, _depot

from aiematour_joueurs.comptes import DepotComptes, ErreurCompte, generer_code

CODE = "Sésame-42"
NOUVEAU = "un-autre-mot-de-passe"


@pytest.fixture
def depot(tmp_path):
    depot = _depot(tmp_path)
    depot.definir_code(CODE)
    return depot


def _demande(**champs):
    return {
        "identifiant": "carole",
        "pseudo": "Carole",
        "mot_de_passe": MOT_DE_PASSE,
        "code": CODE,
        **champs,
    }


def _session(client, identifiant="alice", mot_de_passe=MOT_DE_PASSE):
    reponse = client.post(
        "/v1/sessions",
        json={"identifiant": identifiant, "mot_de_passe": mot_de_passe},
    )
    assert reponse.status_code == 200, reponse.text
    return {"Authorization": "Bearer " + reponse.json()["session"]}


def test_un_joueur_cree_son_compte_et_obtient_un_ticket(depot):
    client = _client(depot=depot)

    reponse = client.post("/v1/comptes", json=_demande(email=" c@example.org "))

    assert reponse.status_code == 200
    _conforme(reponse.json(), "/v1/comptes", "post", 200)
    assert reponse.json()["profil"]["email"] == "c@example.org"
    en_tete = {"Authorization": "Bearer " + reponse.json()["session"]}
    ticket = client.post("/v1/tickets", json={"instance_id": "maison"}, headers=en_tete)
    assert ticket.status_code == 200


def test_le_code_ignore_la_casse_et_les_espaces(depot):
    reponse = _client(depot=depot).post(
        "/v1/comptes", json=_demande(code="  sÉSAME-42 ")
    )

    assert reponse.status_code == 200


@pytest.mark.parametrize(
    ("options", "champs", "statut", "code"),
    [
        ({"inscription": False}, {}, 403, "inscription_fermee"),
        ({}, {"code": "mauvais-code"}, 403, "code_invalide"),
        ({}, {"identifiant": "alice"}, 409, "compte_refuse"),
        ({}, {"pseudo": "ALICE"}, 409, "compte_refuse"),
        ({}, {"pseudo": "Invité-12"}, 409, "compte_refuse"),
        ({}, {"email": "pas-une-adresse"}, 409, "compte_refuse"),
        ({}, {"mot_de_passe": "1234567"}, 400, "requete_invalide"),
    ],
)
def test_inscription_refusee(depot, options, champs, statut, code):
    reponse = _client(depot=depot, **options).post(
        "/v1/comptes", json=_demande(**champs)
    )

    assert (reponse.status_code, reponse.json()["code"]) == (statut, code)
    _conforme(reponse.json(), "/v1/comptes", "post", statut)
    assert [c.identifiant for c in depot.lister()] == ["alice", "bob"]


def test_sans_code_defini_aucune_inscription(tmp_path):
    reponse = _client(depot=_depot(tmp_path)).post("/v1/comptes", json=_demande())

    assert reponse.json()["code"] == "code_invalide"


def test_les_essais_d_inscription_sont_limites(depot):
    client = _client(depot=depot)
    for _ in range(5):
        client.post("/v1/comptes", json=_demande(code="mauvais-code"))

    assert client.post("/v1/comptes", json=_demande()).status_code == 429


def test_changer_le_code_annule_l_ancien(depot):
    depot.definir_code("nouveau-code")

    assert not depot.code_valide(CODE)
    assert depot.code_valide("nouveau-code")
    code = generer_code()
    assert not depot.code_valide(code)
    depot.definir_code(code)
    assert depot.code_valide(code)


def test_un_code_trop_court_est_refuse(depot):
    with pytest.raises(ErreurCompte):
        depot.definir_code("12345")


def test_changer_son_mot_de_passe_ferme_les_autres_sessions(depot):
    client = _client(depot=depot)
    ici, ailleurs = _session(client), _session(client)

    reponse = client.put(
        "/v1/moi/mot-de-passe",
        json={"ancien": MOT_DE_PASSE, "nouveau": NOUVEAU},
        headers=ici,
    )

    assert reponse.status_code == 204
    assert client.get("/v1/moi", headers=ici).status_code == 200
    assert client.get("/v1/moi", headers=ailleurs).status_code == 401
    _session(client, mot_de_passe=NOUVEAU)


def test_l_ancien_mot_de_passe_est_exige(depot):
    client = _client(depot=depot)
    en_tete = _session(client)

    reponse = client.put(
        "/v1/moi/mot-de-passe",
        json={"ancien": "faux-mot-de-passe", "nouveau": NOUVEAU},
        headers=en_tete,
    )

    assert reponse.status_code == 403
    _conforme(reponse.json(), "/v1/moi/mot-de-passe", "put", 403)
    _session(client)


def test_enregistrer_puis_retirer_son_adresse(depot):
    client = _client(depot=depot)
    en_tete = _session(client)

    for envoyee, gardee in (("a@example.org", "a@example.org"), (None, None)):
        reponse = client.put("/v1/moi/email", json={"email": envoyee}, headers=en_tete)
        profil = client.get("/v1/moi", headers=en_tete).json()

        assert reponse.status_code == 204
        assert profil["email"] == gardee
        _conforme(profil, "/v1/moi", "get", 200)


def test_une_base_sans_adresse_est_completee(tmp_path):
    chemin = tmp_path / "ancienne.db"
    with sqlite3.connect(chemin) as base:
        base.execute(
            "CREATE TABLE comptes (compte_id TEXT PRIMARY KEY, identifiant TEXT "
            "NOT NULL UNIQUE, pseudo TEXT NOT NULL, pseudo_cle TEXT NOT NULL "
            "UNIQUE, mot_de_passe TEXT NOT NULL, actif INTEGER NOT NULL DEFAULT 1)"
        )
        base.execute("INSERT INTO comptes VALUES ('1', 'zoe', 'Zoé', 'zoé', 'x', 1)")

    [compte] = DepotComptes(chemin).lister()

    assert (compte.identifiant, compte.email) == ("zoe", None)
