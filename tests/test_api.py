"""L'API respecte ``contrat/`` et applique ses limites."""

import json
import tempfile
from pathlib import Path

import jsonschema
import jwt
import pytest
import yaml
from argon2 import PasswordHasher
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from aiematour_joueurs.annuaire import Annuaire
from aiematour_joueurs.api import creer_application
from aiematour_joueurs.comptes import DUREE_SESSION_S, MOT_DE_PASSE_MIN, DepotComptes
from aiematour_joueurs.config import Instance, Versions
from aiematour_joueurs.limites import LimiteParAdresse
from aiematour_joueurs.portraits import DepotPortraits
from aiematour_joueurs.resultats import JournalResultats
from aiematour_joueurs.selfies import DepotSelfies
from aiematour_joueurs.themes import DepotThemes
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


RAPIDE = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
MOT_DE_PASSE = "un-mot-de-passe"


def _depot(dossier, **options):
    depot = DepotComptes(dossier / "comptes.db", hacheur=RAPIDE, **options)
    depot.ajouter("alice", "Alice", MOT_DE_PASSE)
    depot.ajouter("bob", "Bob", MOT_DE_PASSE)
    return depot


def _client(
    maximum=20,
    adresse="192.168.1.5",
    horloge=None,
    depot=None,
    instances=None,
    journal=None,
    cles=None,
    version="godot-1.6.0",
    inscription=True,
    themes=None,
    portraits=None,
    selfies=None,
):
    options = {} if horloge is None else {"horloge": horloge}
    app = creer_application(
        Annuaire(instances or [MAISON, PRIVEE]),
        Emetteur("test", CLE),
        LimiteParAdresse(maximum, **options),
        depot or _depot(Path(tempfile.mkdtemp())),
        LimiteParAdresse(5, 60.0, **options),
        journal or JournalResultats(Path(tempfile.mkdtemp()) / "journal.db"),
        cles or {},
        Versions(),
        LimiteParAdresse(5, 60.0, **options),
        inscription,
        themes or DepotThemes(Path(tempfile.mkdtemp())),
        portraits or DepotPortraits(Path(tempfile.mkdtemp())),
        selfies or DepotSelfies(Path(tempfile.mkdtemp())),
    )
    en_tetes = {} if version is None else {"X-AieMaTour-Version": version}
    return TestClient(app, client=(adresse, 50000), headers=en_tetes)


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


# --- Comptes -----------------------------------------------------------------


def _entrer(client, identifiant="alice", mot_de_passe=MOT_DE_PASSE):
    charge = {"identifiant": identifiant, "mot_de_passe": mot_de_passe}
    return client.post("/v1/sessions", json=charge)


def _avec(reponse):
    return {"Authorization": f"Bearer {reponse.json()['session']}"}


PRIVEE_A_ALICE = Instance(
    instance_id="famille",
    nom="Entre nous",
    adresses=["wss://jeu.example.org"],
    invites_acceptes=False,
    comptes_autorises=["Alice "],
)


def test_ouvrir_une_session_puis_lire_son_profil():
    client = _client()
    reponse = _entrer(client, "  ALICE ")
    assert reponse.status_code == 200
    _conforme(reponse.json(), "/v1/sessions", "post", 200)
    profil = client.get("/v1/moi", headers=_avec(reponse))
    _conforme(profil.json(), "/v1/moi", "get", 200)
    assert profil.json()["pseudo"] == "Alice"


@pytest.mark.parametrize(
    ("identifiant", "mot_de_passe"),
    [("alice", "mauvais-mot-de-passe"), ("inconnu", MOT_DE_PASSE)],
)
def test_identifiants_refuses_sans_dire_lequel(identifiant, mot_de_passe):
    reponse = _entrer(_client(), identifiant, mot_de_passe)
    assert (reponse.status_code, reponse.json()["code"]) == (
        401,
        "identifiants_invalides",
    )
    _conforme(reponse.json(), "/v1/sessions", "post", 401)


def test_cinq_echecs_par_minute_les_reussites_ne_comptent_pas():
    maintenant = [0.0]
    client = _client(horloge=lambda: maintenant[0])
    for _ in range(10):
        assert _entrer(client).status_code == 200
    essais = [_entrer(client, mot_de_passe="x" * 8).status_code for _ in range(6)]
    assert essais == [401] * 5 + [429]
    assert _entrer(client).status_code == 429  # même le bon, le temps de la pénalité
    maintenant[0] = 60.0
    assert _entrer(client).status_code == 200


def test_se_deconnecter_revoque_la_session_presentee_seulement():
    client = _client()
    premiere, seconde = _avec(_entrer(client)), _avec(_entrer(client))
    assert client.delete("/v1/sessions/courante", headers=premiere).status_code == 204
    assert client.get("/v1/moi", headers=premiere).status_code == 401
    assert client.get("/v1/moi", headers=seconde).status_code == 200
    assert client.delete("/v1/sessions/courante").status_code == 401


@pytest.mark.parametrize(
    "action",
    [
        lambda d: d.activer("alice", False),
        lambda d: d.changer_mot_de_passe("alice", "un-autre-mot-de-passe"),
        lambda d: d.deconnecter("alice"),
    ],
)
def test_l_administrateur_revoque_les_sessions(tmp_path, action):
    depot = _depot(tmp_path)
    client = _client(depot=depot)
    session = _avec(_entrer(client))
    action(depot)
    assert client.get("/v1/moi", headers=session).status_code == 401


def test_la_session_expire(tmp_path):
    maintenant = [1_000_000.0]
    client = _client(depot=_depot(tmp_path, horloge=lambda: maintenant[0]))
    session = _avec(_entrer(client))
    maintenant[0] += DUREE_SESSION_S
    assert client.get("/v1/moi", headers=session).status_code == 401


def test_ticket_de_compte():
    client = _client(maximum=1)
    session = _avec(_entrer(client))
    for _ in range(3):  # la limite des invités ne concerne pas les comptes
        reponse = _demander(client, **session)
        assert reponse.status_code == 200
    contenu = jwt.decode(
        reponse.json()["ticket"],
        CLE.public_key(),
        algorithms=["EdDSA"],
        audience="maison",
    )
    jsonschema.validate(contenu, SCHEMA_TICKET)
    assert (contenu["type"], contenu["pseudo"]) == ("compte", "Alice")
    profil = client.get("/v1/moi", headers=session).json()
    assert contenu["sub"] == profil["compte_id"]


def test_instance_privee_reservee_a_ses_comptes():
    client = _client(instances=[MAISON, PRIVEE_A_ALICE])
    alice, bob = (_avec(_entrer(client, n)) for n in ("alice", "bob"))

    def voit(en_tetes):
        reponse = client.get("/v1/serveurs", headers=en_tetes)
        _conforme(reponse.json(), "/v1/serveurs", "get", 200)
        assert "comptes_autorises" not in reponse.text
        return [s["instance_id"] for s in reponse.json()["serveurs"]]

    assert voit(alice) == ["maison", "famille"]
    assert voit(bob) == ["maison"]
    assert voit({}) == ["maison"]
    assert _demander(client, "famille", **alice).status_code == 200
    refus = _demander(client, "famille", **bob)
    assert (refus.status_code, refus.json()["code"]) == (403, "instance_non_autorisee")
    _conforme(refus.json(), "/v1/tickets", "post", 403)


@pytest.mark.parametrize("entete", ["Bearer", "Basic abc", "Bearer inconnue", ""])
def test_en_tete_invalide(entete):
    reponse = _demander(_client(), Authorization=entete)
    assert (reponse.status_code, reponse.json()["code"]) == (401, "session_invalide")


def test_mot_de_passe_le_plus_court_accepte(tmp_path):
    """La commande et l'API appliquent la même longueur minimale."""
    court = "x" * MOT_DE_PASSE_MIN
    depot = _depot(tmp_path)
    depot.ajouter("court", "Court", court)
    assert _entrer(_client(depot=depot), "court", court).status_code == 200
