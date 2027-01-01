"""Portraits du Mode amusant : publication, droits et effacement."""

import hashlib
import io
import shutil
from pathlib import Path

import pytest
from PIL import Image
from test_api import MAISON, PRIVEE, _avec, _client, _conforme, _entrer

from aiematour_joueurs.portraits import DepotPortraits, ErreurPortrait, convertir
from aiematour_joueurs.themes import PERSONNAGES

REFERENCES = Path(__file__).parents[1] / "portraits" / "references"
AMUSANT = MAISON.model_copy(update={"mode_amusant": True})
LISTE = "/v1/instances/maison/portraits"


@pytest.fixture
def depot(tmp_path):
    return DepotPortraits(tmp_path / "depot")


@pytest.fixture
def dossier(tmp_path):
    cible = tmp_path / "famille"
    cible.mkdir()
    for personnage in ("golem", "mage"):
        shutil.copy(REFERENCES / f"portrait_{personnage}.png", cible)
    return cible


def _fichiers(depot_racine):
    return sorted(p.name for p in depot_racine.glob("maison/*.webp"))


def test_les_references_se_publient(depot):
    assert depot.publier("maison", REFERENCES) == list(PERSONNAGES)

    for portrait in depot.composition("maison"):
        assert portrait["taille"] <= 30 * 1024


def test_conversion_sans_metadonnees(tmp_path):
    source = tmp_path / "golem.jpg"
    exif = Image.Exif()
    exif[0x010F] = "Appareil"
    Image.new("RGB", (900, 900), (10, 20, 30)).save(source, exif=exif)

    with Image.open(io.BytesIO(convertir(source))) as image:
        assert (image.format, image.size) == ("WEBP", (256, 256))
        assert not image.getexif()


@pytest.mark.parametrize(
    ("contenu", "motif"), [(b"du texte", "illisible"), (None, "carrée")]
)
def test_image_refusee_sans_toucher_a_la_composition(depot, dossier, contenu, motif):
    depot.publier("maison", dossier)
    avant = depot.composition("maison")
    fautive = dossier / "portrait_ninja.png"
    if contenu is None:
        Image.new("RGBA", (200, 100)).save(fautive)
    else:
        fautive.write_bytes(contenu)

    with pytest.raises(ErreurPortrait, match=motif):
        depot.publier("maison", dossier)

    assert depot.composition("maison") == avant


def test_dossier_sans_portrait(depot, tmp_path):
    with pytest.raises(ErreurPortrait, match="Aucun portrait"):
        depot.publier("maison", tmp_path)


def _compte(client):
    return _avec(_entrer(client))


def test_telecharger(depot, dossier):
    depot.publier("maison", dossier)
    client = _client(portraits=depot, instances=[AMUSANT])
    entetes = _compte(client)

    liste = client.get(LISTE, headers=entetes)

    _conforme(liste.json(), "/v1/instances/{instance_id}/portraits", "get", 200)
    assert liste.json()["disponible"] is True
    for portrait in liste.json()["portraits"]:
        reponse = client.get(f"{LISTE}/{portrait['sha256']}", headers=entetes)
        assert hashlib.sha256(reponse.content).hexdigest() == portrait["sha256"]
        assert reponse.headers["cache-control"] == "private, no-store"
        # Jamais par la route publique des thèmes.
        assert client.get("/v1/fichiers/" + portrait["sha256"]).status_code == 404


def test_jamais_pour_les_invites(depot, dossier):
    depot.publier("maison", dossier)
    empreinte = depot.composition("maison")[0]["sha256"]
    client = _client(portraits=depot, instances=[AMUSANT])

    assert client.get(LISTE).json() == {"disponible": False, "portraits": []}
    assert client.get(f"{LISTE}/{empreinte}").status_code in (401, 404)


def test_mode_non_autorise(depot, dossier):
    depot.publier("maison", dossier)
    empreinte = depot.composition("maison")[0]["sha256"]
    client = _client(portraits=depot, instances=[MAISON])
    entetes = _compte(client)

    reponse = client.get(LISTE, headers=entetes)
    assert reponse.json() == {"disponible": False, "portraits": []}
    assert client.get(f"{LISTE}/{empreinte}", headers=entetes).status_code == 404
    assert "mode_amusant" not in client.get("/v1/serveurs").json()["serveurs"][0]


def test_memes_droits_que_les_tickets(depot):
    client = _client(portraits=depot, instances=[AMUSANT, PRIVEE])

    reponse = client.get("/v1/instances/privee/portraits")

    assert (reponse.status_code, reponse.json()["code"]) == (403, "invites_refuses")


def test_retirer_efface_les_fichiers(depot, dossier, tmp_path):
    depot.publier("maison", dossier)
    golem = depot.composition("maison")[0]["sha256"]
    client = _client(portraits=depot, instances=[AMUSANT])
    entetes = _compte(client)

    assert depot.retirer("maison", "golem") == 1
    assert client.get(f"{LISTE}/{golem}", headers=entetes).status_code == 404
    assert len(_fichiers(tmp_path / "depot")) == 1
    assert depot.retirer("maison") == 1
    assert _fichiers(tmp_path / "depot") == []


def test_publier_remplace_tout(depot, dossier, tmp_path):
    depot.publier("maison", dossier)
    (dossier / "portrait_golem.png").unlink()

    depot.publier("maison", dossier)

    assert [p["personnage"] for p in depot.composition("maison")] == ["mage"]
    assert len(_fichiers(tmp_path / "depot")) == 1
