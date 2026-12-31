"""Réception des résultats, statistiques et annulation."""

import json
import tempfile
from pathlib import Path

import jsonschema
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_api import MAISON, MOT_DE_PASSE, _client, _conforme, _depot

from aiematour_joueurs.__main__ import main
from aiematour_joueurs.cles import charger_publique
from aiematour_joueurs.resultats import JournalResultats

CONTRAT = Path(__file__).parents[1] / "contrat"
SCHEMA = json.loads((CONTRAT / "resultat.schema.json").read_text("utf-8"))
EXEMPLES = json.loads((CONTRAT / "exemples" / "resultats.json").read_text("utf-8"))
CLES = {"maison": charger_publique(CONTRAT / "exemples" / "cle_instance.pem")}


def _journal(dossier=None, horloge=None):
    dossier = dossier or Path(tempfile.mkdtemp())
    options = {} if horloge is None else {"horloge": horloge}
    return JournalResultats(dossier / "comptes.db", **options)


def _envoyer(client, jeton):
    return client.post("/v1/resultats", json={"resultat": jeton})


@pytest.mark.parametrize("cas", EXEMPLES["cas"], ids=lambda c: c["nom"])
def test_exemples_du_contrat(cas):
    journal = _journal(horloge=lambda: EXEMPLES["emis_a"])
    for compte in EXEMPLES["comptes_avec_ticket"]:
        journal.tracer_ticket(compte, "maison")
    reponse = _envoyer(_client(journal=journal, cles=CLES), cas["resultat"])
    assert reponse.status_code == cas["statut"]
    corps = reponse.json()
    _conforme(corps, "/v1/resultats", "post", cas["statut"])
    assert corps.get("etat", corps.get("code")) == cas["attendu"]
    if cas["statut"] == 200:
        jsonschema.validate(cas["contenu"], SCHEMA)


class Scene:
    """Un serveur de joueurs, deux comptes et la clé d'un serveur de jeu."""

    def __init__(self):
        self.heure = 1_800_000_000.0
        self.dossier = Path(tempfile.mkdtemp())
        self.cle = Ed25519PrivateKey.generate()
        self.depot = _depot(self.dossier)
        self.journal = _journal(self.dossier, horloge=lambda: self.heure)
        self.client = _client(
            depot=self.depot,
            journal=self.journal,
            cles={MAISON.instance_id: self.cle.public_key()},
        )
        self.alice, self.bob = (c.compte_id for c in self.depot.lister())

    def prendre_ticket(self, identifiant):
        session = self.client.post(
            "/v1/sessions",
            json={"identifiant": identifiant, "mot_de_passe": MOT_DE_PASSE},
        ).json()["session"]
        en_tetes = {"Authorization": f"Bearer {session}"}
        reponse = self.client.post(
            "/v1/tickets", json={"instance_id": "maison"}, headers=en_tetes
        )
        assert reponse.status_code == 200
        return en_tetes

    def resultat(self, n=1, **champs):
        contenu = {
            "iss": "maison",
            "aud": "aiematour-joueurs",
            "partie_id": f"{n:032x}",
            "termine_a": int(self.heure),
            "duree_ticks": 100,
            "fin": "tours_detruites",
            "joueurs": [self.alice, self.bob],
            "vainqueur": self.alice,
            "interrompu": None,
            **champs,
        }
        return jwt.encode(contenu, self.cle, "EdDSA", headers={"kid": "maison"})

    def statistiques(self, en_tetes):
        profil = self.client.get("/v1/moi", headers=en_tetes).json()
        return tuple(profil["statistiques"].values())


def test_statistiques_et_retransmission():
    scene = Scene()
    alice, bob = scene.prendre_ticket("alice"), scene.prendre_ticket("bob")
    assert scene.statistiques(alice) == (0, 0, 0, 0)

    premier = scene.resultat(1)
    assert _envoyer(scene.client, premier).json() == {"etat": "enregistre"}
    assert _envoyer(scene.client, premier).json() == {"etat": "deja_enregistre"}
    _envoyer(scene.client, scene.resultat(2, vainqueur=None))
    _envoyer(
        scene.client,
        scene.resultat(3, fin="interruption", vainqueur=None, interrompu=scene.bob),
    )

    # victoires, défaites, égalités, interruptions
    assert scene.statistiques(alice) == (1, 0, 1, 0)
    assert scene.statistiques(bob) == (0, 1, 1, 1)


def test_un_joueur_sans_ticket_pour_l_instance_est_refuse():
    scene = Scene()
    scene.prendre_ticket("alice")
    reponse = _envoyer(scene.client, scene.resultat())
    assert (reponse.status_code, reponse.json()["code"]) == (422, "resultat_refuse")
    assert scene.journal.lister() == []


def test_un_ticket_delivre_apres_la_partie_ne_suffit_pas():
    scene = Scene()
    jeton = scene.resultat()
    scene.heure += 600
    scene.prendre_ticket("alice")
    scene.prendre_ticket("bob")
    assert _envoyer(scene.client, jeton).status_code == 422


def test_annulation_puis_recalcul():
    scene = Scene()
    alice = scene.prendre_ticket("alice")
    scene.prendre_ticket("bob")
    _envoyer(scene.client, scene.resultat(1))
    scene.heure += 86_400
    _envoyer(scene.client, scene.resultat(2))
    assert scene.statistiques(alice) == (2, 0, 0, 0)

    assert scene.journal.annuler("maison", int(scene.heure) - 10) == 1
    assert scene.statistiques(alice) == (1, 0, 0, 0)
    # Une retransmission ne ressuscite pas le résultat annulé.
    assert _envoyer(scene.client, scene.resultat(2)).status_code == 200
    assert scene.statistiques(alice) == (1, 0, 0, 0)
    assert scene.journal.annuler("autre", 0) == 0


def test_la_cle_publique_ne_sort_pas_de_l_annuaire():
    instance = MAISON.model_copy(update={"cle_publique": "cles_instances/maison.pem"})
    serveurs = _client(instances=[instance]).get("/v1/serveurs").json()["serveurs"]
    assert "cle_publique" not in serveurs[0]


def test_commande_annuler(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "c.yaml").write_text("donnees: {base: j.db}\n", encoding="utf-8")
    main(
        [
            "--config",
            "c.yaml",
            "resultats",
            "annuler",
            "maison",
            "--depuis",
            "2026-01-01",
        ]
    )
    assert capsys.readouterr().out.startswith("0 résultat(s) annulé(s)")
