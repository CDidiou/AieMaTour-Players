"""L'API respecte ``contrat/`` et applique ses limites."""

import json
from pathlib import Path

import jsonschema
import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from aiematour_joueurs.annuaire import Annuaire
from aiematour_joueurs.api import creer_application
from aiematour_joueurs.config import Instance
from aiematour_joueurs.limites import LimiteParAdresse
from aiematour_joueurs.tickets import Emetteur

CONTRAT = Path(__file__).parents[1] / "contrat"
API = yaml.safe_load((CONTRAT / "api.yaml").read_text("utf-8"))
SCHEMA_TICKET = json.loads((CONTRAT / "ticket.schema.json").read_text("utf-8"))
CLE = Ed25519PrivateKey.generate()

MAISON = Instance(
    instance_id="maison", nom="AieMaTour", adresses=["ws://192.168.1.20:8765"]
)
PRIVEE = Instance(
    instance_id="privee",
    nom="Entre comptes",
    adresses=["wss://jeu.example.org"],
    invites_acceptes=False,
)


def _client(maximum=20, adresse="192.168.1.5", horloge=None):
    options = {} if horloge is None else {"horloge": horloge}
    app = creer_application(
        Annuaire([MAISON, PRIVEE]),
        Emetteur("test", CLE),
        LimiteParAdresse(maximum, **options),
    )
    return TestClient(app, client=(adresse, 50000))


def _conforme(corps, chemin, methode, statut):
    """Valide une réponse contre le schéma qu'``api.yaml`` lui donne."""
    reponse = API["paths"][chemin][methode]["responses"][str(statut)]
    if "$ref" in reponse:
        reponse = API["components"]["responses"][reponse["$ref"].rsplit("/", 1)[1]]
    schema = reponse["content"]["application/json"]["schema"]
    jsonschema.validate(corps, {**schema, "components": API["components"]})


def _demander(client, instance="maison", **en_tetes):
    return client.post("/v1/tickets", json={"instance_id": instance}, headers=en_tetes)


def test_sante():
    assert _client().get("/v1/sante").status_code == 200


def test_un_invite_ne_voit_que_les_serveurs_qui_l_acceptent():
    reponse = _client().get("/v1/serveurs")
    assert reponse.status_code == 200
    _conforme(reponse.json(), "/v1/serveurs", "get", 200)
    assert [s["instance_id"] for s in reponse.json()["serveurs"]] == ["maison"]


def test_ticket_invite_conforme_et_signe():
    reponse = _demander(_client())
    assert reponse.status_code == 200
    corps = reponse.json()
    _conforme(corps, "/v1/tickets", "post", 200)
    assert corps["adresses"] == MAISON.adresses
    assert jwt.get_unverified_header(corps["ticket"])["kid"] == "test"
    contenu = jwt.decode(
        corps["ticket"], CLE.public_key(), algorithms=["EdDSA"], audience="maison"
    )
    jsonschema.validate(contenu, SCHEMA_TICKET)
    assert contenu["exp"] - contenu["iat"] == 120


def test_chaque_ticket_est_different():
    client = _client()
    premier, second = (_demander(client).json()["ticket"] for _ in range(2))
    assert premier != second


@pytest.mark.parametrize(
    ("instance", "statut", "code"),
    [("inconnue", 404, "instance_inconnue"), ("privee", 403, "invites_refuses")],
)
def test_instance_refusee(instance, statut, code):
    reponse = _demander(_client(), instance)
    assert (reponse.status_code, reponse.json()["code"]) == (statut, code)
    _conforme(reponse.json(), "/v1/tickets", "post", statut)


@pytest.mark.parametrize(
    "corps",
    [
        b"",
        b"pas du json",
        b"[]",
        b"{}",
        b'{"instance_id": "A"}',
        b'{"instance_id": 3}',
        b'{"instance_id": "maison", "pseudo": "Zed"}',
    ],
)
def test_demande_mal_formee(corps):
    reponse = _client().post(
        "/v1/tickets", content=corps, headers={"Content-Type": "application/json"}
    )
    assert (reponse.status_code, reponse.json()["code"]) == (400, "requete_invalide")
    _conforme(reponse.json(), "/v1/tickets", "post", 400)


def test_une_session_presentee_ne_retombe_pas_en_invite():
    client = _client()
    en_tetes = {"Authorization": "Bearer perimee"}
    for reponse in (
        client.get("/v1/serveurs", headers=en_tetes),
        _demander(client, **en_tetes),
    ):
        assert (reponse.status_code, reponse.json()["code"]) == (
            401,
            "session_invalide",
        )


def test_limite_par_adresse_puis_liberation():
    maintenant = [0.0]
    client = _client(maximum=2, horloge=lambda: maintenant[0])
    assert [_demander(client).status_code for _ in range(3)] == [200, 200, 429]
    _conforme(_demander(client).json(), "/v1/tickets", "post", 429)
    maintenant[0] = 600.0
    assert _demander(client).status_code == 200


def test_derriere_le_proxy_local_chaque_joueur_a_sa_limite():
    client = _client(maximum=1, adresse="127.0.0.1")
    for adresse in ("203.0.113.1", "203.0.113.2"):
        assert _demander(client, **{"X-Forwarded-For": adresse}).status_code == 200
    # Seule la dernière adresse, ajoutée par le proxy, compte.
    forge = {"X-Forwarded-For": "198.51.100.9, 203.0.113.1"}
    assert _demander(client, **forge).status_code == 429


def test_x_forwarded_for_ignore_sans_proxy_local():
    client = _client(maximum=1)
    assert _demander(client, **{"X-Forwarded-For": "203.0.113.1"}).status_code == 200
    assert _demander(client, **{"X-Forwarded-For": "203.0.113.2"}).status_code == 429
