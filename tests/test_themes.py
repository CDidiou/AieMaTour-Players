"""Publication et distribution des thèmes."""

import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image
from test_api import MAISON, PRIVEE, _client, _conforme

from aiematour_joueurs.themes import PERSONNAGES, DepotThemes, ErreurTheme, preparer

MEDIEVAL = Path(__file__).parents[1] / "themes" / "medieval"


@pytest.fixture
def depot(tmp_path):
    return DepotThemes(tmp_path / "depot")


@pytest.fixture
def dossier(tmp_path):
    return Path(shutil.copytree(MEDIEVAL, tmp_path / "medieval"))


def _definir(dossier, **sections):
    chemin = dossier / "theme.json"
    definition = json.loads(chemin.read_text("utf-8"))
    definition.update(sections)
    chemin.write_text(json.dumps(definition), encoding="utf-8")


def _image(cote, forme="PNG"):
    tampon = io.BytesIO()
    Image.new("RGBA", (cote, cote), (200, 40, 40, 255)).save(tampon, forme)
    return tampon.getvalue()


def test_le_theme_medieval_fourni_respecte_les_limites():
    manifeste, fichiers = preparer(MEDIEVAL)

    assert {r["id"] for r in manifeste["ressources"]} == {
        f"images.{p}" for p in PERSONNAGES
    }
    assert sum(map(len, fichiers.values())) < 200 * 1024


def test_publier_puis_telecharger(depot, dossier):
    assert depot.publier("maison", "medieval", dossier) == (1, True)
    client = _client(themes=depot)

    liste = client.get("/v1/instances/maison/themes")
    manifeste = client.get("/v1/instances/maison/themes/medieval/1")

    assert liste.json()["themes"][0]["nom"] == "Médiéval"
    _conforme(liste.json(), "/v1/instances/{instance_id}/themes", "get", 200)
    _conforme(
        manifeste.json(),
        "/v1/instances/{instance_id}/themes/{theme_id}/{publication}",
        "get",
        200,
    )
    for ressource in manifeste.json()["ressources"]:
        contenu = client.get("/v1/fichiers/" + ressource["sha256"]).content
        assert len(contenu) == ressource["taille"]
        assert hashlib.sha256(contenu).hexdigest() == ressource["sha256"]


def test_une_publication_est_immuable(depot, dossier):
    depot.publier("maison", "medieval", dossier)
    avant = depot.manifeste("maison", "medieval", 1)

    assert depot.publier("maison", "medieval", dossier) == (1, False)
    (dossier / "images" / "golem.webp").write_bytes(_image(64, "WEBP"))
    assert depot.publier("maison", "medieval", dossier) == (2, True)

    assert depot.manifeste("maison", "medieval", 1) == avant
    assert depot.catalogue("maison")[0]["publication"] == 2
    ancienne = next(r for r in avant["ressources"] if r["id"] == "images.golem")
    assert depot.fichier(ancienne["sha256"]) is not None


def test_chaque_serveur_a_ses_themes(depot, dossier):
    depot.publier("maison", "medieval", dossier)

    assert depot.catalogue("privee") == []
    assert depot.manifeste("privee", "medieval", 1) is None


def test_retirer_puis_republier(depot, dossier):
    depot.publier("maison", "medieval", dossier)

    assert depot.retirer("maison", "medieval") == 1
    assert depot.catalogue("maison") == []
    assert depot.manifeste("maison", "medieval", 1) is None
    assert depot.publier("maison", "medieval", dossier) == (2, True)


def test_le_theme_par_defaut_doit_etre_publie(depot, dossier):
    instance = MAISON.model_copy(update={"theme_defaut": "medieval"})
    client = _client(themes=depot, instances=[instance])
    assert client.get("/v1/instances/maison/themes").json()["defaut"] is None

    depot.publier("maison", "medieval", dossier)

    assert client.get("/v1/instances/maison/themes").json()["defaut"] == "medieval"


@pytest.mark.parametrize(
    ("chemin", "statut", "code"),
    [
        ("/v1/instances/inconnue/themes", 404, "instance_inconnue"),
        ("/v1/instances/privee/themes", 403, "invites_refuses"),
        ("/v1/instances/maison/themes/medieval/9", 404, "theme_inconnu"),
        ("/v1/fichiers/" + "0" * 64, 404, "fichier_inconnu"),
        ("/v1/fichiers/pas-une-empreinte", 400, "requete_invalide"),
    ],
)
def test_refus(depot, chemin, statut, code):
    reponse = _client(themes=depot, instances=[MAISON, PRIVEE]).get(chemin)

    assert (reponse.status_code, reponse.json()["code"]) == (statut, code)


@pytest.mark.parametrize(
    ("nom", "contenu", "motif"),
    [
        ("golem.webp", _image(512, "WEBP"), "de côté"),
        ("golem.webp", b"du texte", "format non admis"),
        ("golem.webp", _image(64)[:40], "illisible"),
        ("golem.webp", _image(64) + b"0" * 200_000, "Kio"),
    ],
)
def test_image_refusee(dossier, nom, contenu, motif):
    (dossier / "images" / nom).write_bytes(contenu)

    with pytest.raises(ErreurTheme, match=motif):
        preparer(dossier)


@pytest.mark.parametrize(
    "sections",
    [
        {"images": {}},
        {"images": {"golem": "../../secret"}},
        {"sons": {"inconnu": "images/golem.webp"}},
        {"nom": {}},
    ],
)
def test_definition_refusee(dossier, sections):
    _definir(dossier, **sections)

    with pytest.raises(ErreurTheme):
        preparer(dossier)


def test_classic_ne_se_publie_pas(depot, dossier):
    with pytest.raises(ErreurTheme, match="intégré"):
        depot.publier("maison", "classic", dossier)
