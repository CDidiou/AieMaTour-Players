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


def _changer(dossier, cote):
    (dossier / "images" / "golem.webp").write_bytes(_image(cote, "WEBP"))


def _golem(depot, publication):
    manifeste = depot.manifeste("maison", "medieval", publication)
    return next(r for r in manifeste["ressources"] if r["id"] == "images.golem")


def test_revenir_a_la_publication_precedente(depot, dossier):
    depot.publier("maison", "medieval", dossier)
    _changer(dossier, 64)
    depot.publier("maison", "medieval", dossier)

    assert depot.revenir("maison", "medieval") == (1, 3)

    assert _golem(depot, 3) == _golem(depot, 1)
    assert depot.catalogue("maison")[0]["publication"] == 3
    assert [p["courante"] for p in depot.historique("maison", "medieval")] == [
        False,
        False,
        True,
    ]
    # Republier le dossier fautif reste possible.
    assert depot.publier("maison", "medieval", dossier) == (4, True)


def test_revenir_a_un_numero(depot, dossier):
    for cote in (32, 48, 64):
        _changer(dossier, cote)
        depot.publier("maison", "medieval", dossier)

    assert depot.revenir("maison", "medieval", 1) == (1, 4)
    assert depot.revenir("maison", "medieval", 1) == (1, 4)  # déjà ce contenu


def test_retablir_un_theme_retire(depot, dossier):
    depot.publier("maison", "medieval", dossier)
    depot.retirer("maison", "medieval")

    with pytest.raises(ErreurTheme, match="numéro"):
        depot.revenir("maison", "medieval")
    assert depot.revenir("maison", "medieval", 1) == (1, 2)
    assert depot.catalogue("maison")[0]["publication"] == 2


@pytest.mark.parametrize(
    ("theme", "publication", "motif"),
    [
        ("absent", None, "jamais publié"),
        ("medieval", None, "Aucune publication"),
        ("medieval", 9, "inconnue"),
    ],
)
def test_retour_impossible(depot, dossier, theme, publication, motif):
    depot.publier("maison", "medieval", dossier)

    with pytest.raises(ErreurTheme, match=motif):
        depot.revenir("maison", theme, publication)


def test_defaut_change_sans_redemarrer(depot, dossier):
    instance = MAISON.model_copy(update={"theme_defaut": "medieval"})
    depot.publier("maison", "medieval", dossier)
    depot.publier("maison", "autre", dossier)
    client = _client(themes=depot, instances=[instance])

    def defaut():
        return client.get("/v1/instances/maison/themes").json()["defaut"]

    depot.definir_defaut("maison", "autre")
    assert defaut() == "autre"
    depot.definir_defaut("maison", "classic")
    assert defaut() == "classic"
    depot.oublier_defaut("maison")
    assert defaut() == "medieval"
    with pytest.raises(ErreurTheme, match="non proposé"):
        depot.definir_defaut("maison", "absent")
