"""Selfies : âge, consentement, propositions, accord par serveur, effacement."""

import hashlib
import io
import shutil
from datetime import date
from pathlib import Path

import pytest
from PIL import Image
from test_api import (
    MAISON,
    MOT_DE_PASSE,
    RAPIDE,
    _avec,
    _client,
    _conforme,
    _entrer,
)

from aiematour_joueurs.__main__ import main
from aiematour_joueurs.comptes import DepotComptes, majeur
from aiematour_joueurs.portraits import DepotPortraits
from aiematour_joueurs.selfies import (
    CONSERVATION_S,
    DepotSelfies,
    ErreurSelfie,
    preparer,
)

REFERENCES = Path(__file__).parents[1] / "portraits" / "references"
AMUSANT = MAISON.model_copy(update={"mode_amusant": True})
AMIS = AMUSANT.model_copy(update={"instance_id": "amis", "nom": "Les amis"})
LISTE = "/v1/instances/maison/portraits"
ETAT = "/v1/moi/amusant"
ACCORD = "/v1/moi/serveurs/maison/portraits"
ADULTE = date(1990, 5, 4)
ENFANT = date(date.today().year - 10, 1, 1)


def _photo(taille=(600, 800), format_="JPEG", **options):
    tampon = io.BytesIO()
    Image.new("RGB", taille, (180, 140, 120)).save(tampon, format_, **options)
    return tampon.getvalue()


class Monde:
    """Un adulte (alice), un enfant (bob), un compte sans date (carole)."""

    def __init__(self, dossier, instances=(AMUSANT,)):
        self.maintenant = 1_800_000_000.0
        self.comptes = DepotComptes(dossier / "comptes.db", hacheur=RAPIDE)
        self.alice = self.comptes.ajouter(
            "alice", "Alice", MOT_DE_PASSE, naissance=ADULTE
        )
        self.bob = self.comptes.ajouter("bob", "Bob", MOT_DE_PASSE, naissance=ENFANT)
        self.carole = self.comptes.ajouter("carole", "Carole", MOT_DE_PASSE)
        self.dossier = dossier / "selfies"
        self.selfies = DepotSelfies(self.dossier, horloge=lambda: self.maintenant)
        self.portraits = DepotPortraits(dossier / "portraits")
        self.client = _client(
            depot=self.comptes,
            instances=list(instances),
            portraits=self.portraits,
            selfies=self.selfies,
        )
        self.tires = dossier / "tires"
        self.tires.mkdir()
        shutil.copy(REFERENCES / "portrait_golem.png", self.tires / "golem.png")
        shutil.copy(REFERENCES / "portrait_mage.png", self.tires / "mage.png")

    def entetes(self, identifiant="alice"):
        return _avec(_entrer(self.client, identifiant))

    def envoyer(self, identifiant="alice", photo=None, consentement=1):
        return self.client.put(
            f"/v1/moi/selfie?consentement={consentement}",
            content=_photo() if photo is None else photo,
            headers=self.entetes(identifiant),
        )

    def etat(self, identifiant="alice"):
        reponse = self.client.get(ETAT, headers=self.entetes(identifiant))
        _conforme(reponse.json(), ETAT, "get", 200)
        return reponse.json()

    def repondre(self, personnage, empreinte, accepte=True, identifiant="alice"):
        return self.client.post(
            f"/v1/moi/portraits/{personnage}",
            json={"sha256": empreinte, "accepte": accepte},
            headers=self.entetes(identifiant),
        )

    def autoriser(self, autorise=True, identifiant="alice", chemin=ACCORD):
        return self.client.put(
            chemin, json={"autorise": autorise}, headers=self.entetes(identifiant)
        )

    def proposes(self):
        """Dépose le selfie d'alice et ses propositions : personnage -> empreinte."""
        assert self.envoyer().status_code == 204
        self.selfies.proposer(self.alice.compte_id, self.tires)
        return {p["personnage"]: p["sha256"] for p in self.etat()["portraits"]}

    def composition(self, identifiant="alice"):
        reponse = self.client.get(LISTE, headers=self.entetes(identifiant))
        return [p["personnage"] for p in reponse.json()["portraits"]]

    def fichiers(self):
        return sorted(p.name for p in self.dossier.iterdir() if p.suffix != ".db")


@pytest.fixture
def monde(tmp_path):
    return Monde(tmp_path, instances=(AMUSANT, AMIS))


def test_majorite():
    assert majeur(date(2000, 3, 10), date(2018, 3, 10))
    assert not majeur(date(2000, 3, 10), date(2018, 3, 9))
    assert not majeur(None, date(2018, 3, 10))


def test_photo_redressee_reduite_et_sans_metadonnees():
    exif = Image.Exif()
    exif[0x0112] = 6  # à tourner d'un quart de tour
    exif[0x010F] = "Appareil"

    with Image.open(io.BytesIO(preparer(_photo((3000, 2000), exif=exif)))) as image:
        assert (image.format, image.size) == ("JPEG", (1067, 1600))
        assert not image.getexif()


@pytest.mark.parametrize(
    "contenu", [b"du texte", _photo((100, 100)), _photo(format_="GIF")]
)
def test_photo_refusee(monde, contenu):
    reponse = monde.envoyer(photo=contenu)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "photo_refusee")
    assert monde.fichiers() == []


def test_photo_trop_lourde(monde, monkeypatch):
    monkeypatch.setattr("aiematour_joueurs.api.SELFIE_OCTETS_MAX", 100)

    assert monde.envoyer().status_code == 413
    assert monde.fichiers() == []


def test_consentement_obligatoire(monde):
    assert monde.envoyer(consentement=0).status_code == 422
    assert monde.fichiers() == []


def test_invite_refuse(monde):
    assert monde.client.put("/v1/moi/selfie", content=_photo()).status_code == 401
    assert monde.client.get(ETAT).status_code == 401
    assert monde.fichiers() == []


@pytest.mark.parametrize("identifiant", ["bob", "carole"])
def test_mineur_ou_sans_date(monde, identifiant):
    reponse = monde.envoyer(identifiant)

    assert reponse.status_code == 403
    assert reponse.json()["code"] == "selfie_reserve_aux_majeurs"
    assert monde.autoriser(identifiant=identifiant).status_code == 403
    assert monde.etat(identifiant)["majeur"] is False
    assert monde.fichiers() == []
    # Le mode amusant leur reste ouvert.
    liste = monde.client.get(LISTE, headers=monde.entetes(identifiant))
    assert liste.json()["disponible"] is True


def test_date_declaree_une_seule_fois(monde):
    entetes = monde.entetes("carole")
    chemin = "/v1/moi/date-naissance"

    for fausse in ("2000-13-01", "1700-01-01", "2999-01-01"):
        corps = {"date_naissance": fausse}
        assert monde.client.put(chemin, json=corps, headers=entetes).status_code in (
            400,
            409,
        )
    corps = {"date_naissance": "1990-01-01"}
    assert monde.client.put(chemin, json=corps, headers=entetes).status_code == 204
    assert monde.etat("carole")["majeur"] is True
    assert monde.client.put(chemin, json=corps, headers=entetes).status_code == 409


def test_effacement_apres_90_jours(monde):
    empreintes = monde.proposes()
    monde.repondre("golem", empreintes["golem"])
    depot = monde.etat()["selfie"]
    assert depot["efface_le"] > depot["depose_le"]

    monde.maintenant += CONSERVATION_S - 1
    assert monde.etat()["selfie"] is not None
    monde.maintenant += 1

    assert monde.etat()["selfie"] is None
    assert not [f for f in monde.fichiers() if f.endswith(".jpg")]
    # Les portraits restent, mais on n'en tire plus de nouveaux.
    assert len(monde.etat()["portraits"]) == 2
    with pytest.raises(ErreurSelfie, match="conservation"):
        monde.selfies.proposer(monde.alice.compte_id, monde.tires)


def test_rien_n_est_diffuse_sans_accord(monde):
    empreintes = monde.proposes()
    alice = monde.alice.compte_id

    # Une proposition n'est visible que de son joueur.
    mienne = f"/v1/moi/portraits/{empreintes['golem']}"
    reponse = monde.client.get(mienne, headers=monde.entetes())
    assert hashlib.sha256(reponse.content).hexdigest() == empreintes["golem"]
    assert monde.client.get(mienne, headers=monde.entetes("bob")).status_code == 404
    assert monde.composition("bob") == []

    with pytest.raises(ErreurSelfie, match="accepté"):
        monde.selfies.designer("maison", "golem", alice)
    assert monde.repondre("golem", empreintes["golem"]).status_code == 204
    with pytest.raises(ErreurSelfie, match="autorisé"):
        monde.selfies.designer("maison", "golem", alice)
    assert monde.autoriser().status_code == 204
    assert monde.composition("bob") == []

    monde.selfies.designer("maison", "golem", alice)

    assert monde.composition("bob") == ["golem"]
    entetes = monde.entetes("bob")
    assert (
        monde.client.get(f"{LISTE}/{empreintes['golem']}", headers=entetes).status_code
        == 200
    )
    # Ni les invités, ni un autre serveur.
    assert monde.client.get(LISTE).json()["portraits"] == []
    autre = "/v1/instances/amis/portraits"
    assert monde.client.get(autre, headers=entetes).json()["portraits"] == []


def _representer(monde):
    empreintes = monde.proposes()
    monde.repondre("golem", empreintes["golem"])
    monde.autoriser()
    monde.selfies.designer("maison", "golem", monde.alice.compte_id)
    return empreintes


def test_le_retrait_vaut_jusqu_a_un_nouveau_choix(monde):
    _representer(monde)

    assert monde.autoriser(False).status_code == 204
    assert monde.composition("bob") == []
    monde.autoriser(True)
    assert monde.composition("bob") == []


def test_le_compte_desactive_disparait(monde):
    _representer(monde)

    monde.comptes.activer("alice", False)

    assert monde.composition("bob") == []


def test_refuser_garde_le_portrait_accepte(monde):
    empreintes = monde.proposes()
    monde.repondre("golem", empreintes["golem"])
    shutil.copy(REFERENCES / "portrait_ninja.png", monde.tires / "golem.png")
    monde.selfies.proposer(monde.alice.compte_id, monde.tires)
    golems = [p for p in monde.etat()["portraits"] if p["personnage"] == "golem"]
    nouveau = next(p["sha256"] for p in golems if p["etat"] == "propose")

    assert monde.repondre("golem", nouveau, accepte=False).status_code == 204

    golems = [p for p in monde.etat()["portraits"] if p["personnage"] == "golem"]
    assert golems == [
        {"personnage": "golem", "etat": "accepte", "sha256": empreintes["golem"]}
    ]
    assert f"{nouveau}.webp" not in monde.fichiers()
    # La proposition refusée n'existe plus.
    assert monde.repondre("golem", nouveau).json()["code"] == "proposition_absente"


def test_effacement_demande_par_le_joueur(monde):
    _representer(monde)

    reponse = monde.client.delete("/v1/moi/selfie", headers=monde.entetes())

    assert reponse.status_code == 204
    assert monde.fichiers() == []
    etat = monde.etat()
    assert (etat["selfie"], etat["portraits"]) == (None, [])
    assert not any(s["autorise"] for s in etat["serveurs"])
    assert monde.composition("bob") == []
    assert monde.selfies.representants("maison") == []


def test_envois_limites(monde):
    entetes = monde.entetes()
    chemin = "/v1/moi/selfie?consentement=1"
    for _ in range(5):
        monde.client.put(chemin, content=b"x", headers=entetes)

    assert monde.client.put(chemin, content=b"x", headers=entetes).status_code == 429


def test_inscription_avec_date(tmp_path):
    comptes = DepotComptes(tmp_path / "c.db", hacheur=RAPIDE)
    comptes.definir_code("code-famille")
    client = _client(depot=comptes)

    reponse = client.post(
        "/v1/comptes",
        json={
            "identifiant": "dora",
            "pseudo": "Dora",
            "mot_de_passe": MOT_DE_PASSE,
            "code": "code-famille",
            "date_naissance": "1980-02-29",
        },
    )

    assert reponse.status_code == 200
    assert comptes.trouver("dora").naissance == date(1980, 2, 29)


def test_commandes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AIEMATOUR_MOT_DE_PASSE", MOT_DE_PASSE)
    config = tmp_path / "joueurs.yaml"
    config.write_text(
        f"donnees:\n  base: {tmp_path}/j.db\n  selfies: {tmp_path}/selfies\n"
        f"  portraits: {tmp_path}/portraits\n"
        "serveurs:\n  - instance_id: maison\n    nom: Maison\n"
        "    adresses: [ws://192.168.1.20:8765]\n",
        encoding="utf-8",
    )

    def lancer(*mots):
        main(["--config", str(config), *mots])
        return capsys.readouterr().out

    lancer("compte", "ajouter", "alice", "--naissance", "1990-05-04")
    assert "né(e) le 1990-05-04" in lancer("compte", "lister")
    selfies = DepotSelfies(tmp_path / "selfies")
    alice = DepotComptes(tmp_path / "j.db").trouver("alice").compte_id
    selfies.deposer(alice, _photo(), 1)
    assert "photo jusqu'au" in lancer("selfies", "lister")
    lancer("selfies", "exporter", "alice", str(tmp_path / "export"))
    assert (tmp_path / "export" / "alice.jpg").exists()

    tires = tmp_path / "tires"
    tires.mkdir()
    shutil.copy(REFERENCES / "portrait_golem.png", tires / "golem.png")
    assert "golem" in lancer("portraits", "proposer", "alice", str(tires))
    empreinte = selfies.portraits(alice)[0]["sha256"]
    selfies.repondre(alice, "golem", empreinte, True)
    selfies.autoriser("maison", alice, True)
    lancer("portraits", "representant", "maison", "golem", "alice")
    assert "golem (alice)" in lancer("portraits", "lister")

    assert "mineur" in lancer("compte", "naissance", "alice", "2020-01-01")
    assert selfies.portraits(alice) == [] and selfies.selfie(alice) is None


def test_compte_retire_du_serveur(tmp_path):
    prive = AMUSANT.model_copy(update={"comptes_autorises": ["alice", "bob"]})
    monde = Monde(tmp_path, instances=(prive,))
    _representer(monde)
    assert monde.composition("bob") == ["golem"]

    prive.comptes_autorises.remove("alice")

    assert monde.composition("bob") == []
    # L'accord donné reste visible, pour pouvoir le retirer.
    assert monde.etat()["serveurs"] == [
        {"instance_id": "maison", "nom": prive.nom, "autorise": True}
    ]
    assert monde.autoriser(False).status_code == 204
    assert monde.etat()["serveurs"] == []


def test_aucun_fichier_orphelin(monde):
    monde.proposes()
    restes = [monde.dossier / n for n in ("selfie_x.tmp", "selfie_y.jpg", "ff.webp")]
    for reste in restes:
        reste.write_bytes(b"visage")
    gardes = [f for f in monde.fichiers() if f not in {r.name for r in restes}]

    monde.selfies.purger()

    assert monde.fichiers() == gardes


def test_photo_demesuree(monde):
    reponse = monde.envoyer(photo=_photo((14000, 14000), "PNG"))

    assert (reponse.status_code, reponse.json()["code"]) == (422, "photo_refusee")
