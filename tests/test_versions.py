"""Un client trop ancien est refusé ; le ticket donne le minimum du serveur de jeu."""

import pytest
from pydantic import ValidationError
from test_api import _client, _conforme

from aiematour_joueurs.config import Versions
from aiematour_joueurs.versions import suffisante


@pytest.mark.parametrize(
    "annoncee", ["godot-1.6.0", "1.6.0", "1.6.1", "1.10.0", "2.0.0", "godot-1.6.0-rc1"]
)
def test_version_suffisante(annoncee):
    assert suffisante(annoncee, "1.6.0")


@pytest.mark.parametrize(
    "annoncee", [None, "", "inconnue", "godot-1.5.9", "0.9.9", "godot-inconnue", "1.6"]
)
def test_version_trop_ancienne_ou_illisible(annoncee):
    assert not suffisante(annoncee, "1.6.0")


@pytest.mark.parametrize("version", [None, "godot-1.5.0"])
@pytest.mark.parametrize(
    ("methode", "chemin", "corps"),
    [
        ("post", "/v1/sessions", {"identifiant": "alice", "mot_de_passe": "xxxx"}),
        ("get", "/v1/moi", None),
        ("get", "/v1/serveurs", None),
        ("post", "/v1/tickets", {"instance_id": "maison"}),
    ],
)
def test_un_client_trop_ancien_est_invite_a_se_mettre_a_jour(
    version, methode, chemin, corps
):
    client = _client(version=version)
    options = {} if corps is None else {"json": corps}

    reponse = getattr(client, methode)(chemin, **options)

    assert reponse.status_code == 426
    assert reponse.json()["code"] == "client_trop_ancien"
    assert "1.6.0" in reponse.json()["message"]
    _conforme(reponse.json(), chemin, methode, 426)


def test_la_sante_ne_demande_pas_de_version():
    assert _client(version=None).get("/v1/sante").status_code == 200


def test_le_ticket_donne_la_version_minimale_du_serveur_de_jeu():
    reponse = _client().post("/v1/tickets", json={"instance_id": "maison"})

    assert reponse.json()["version_min_serveur"] == "7.1.0"
    _conforme(reponse.json(), "/v1/tickets", "post", 200)


def test_un_minimum_mal_ecrit_est_refuse_au_demarrage():
    with pytest.raises(ValidationError):
        Versions(client_min="1.6")
