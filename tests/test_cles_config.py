"""Création des clés et lecture de la configuration."""

from pathlib import Path

import pytest

from aiematour_joueurs import cles
from aiematour_joueurs.__main__ import main
from aiematour_joueurs.config import ErreurConfig, charger

RACINE = Path(__file__).parents[1]


def test_generer_puis_relire_sans_jamais_ecraser(tmp_path):
    privee = tmp_path / "secrets" / "2026.pem"
    publique = cles.generer(privee, tmp_path / "publiques")
    assert publique == tmp_path / "publiques" / "2026.pem"
    assert b"PUBLIC KEY" in publique.read_bytes()
    cles.charger_privee(privee)
    avant = privee.read_bytes()
    with pytest.raises(FileExistsError):
        cles.generer(privee, tmp_path / "publiques")
    assert privee.read_bytes() == avant


def test_la_configuration_livree_est_valide():
    config = charger(RACINE / "config" / "joueurs.yaml")
    # Les serveurs déclarés sont ceux de l'installation : leurs noms sont libres.
    assert config.serveurs


@pytest.mark.parametrize(
    "contenu",
    [
        "inconnu: 1",
        "serveurs: [{instance_id: maison, nom: A, adresses: []}]",
        "serveurs: [{instance_id: maison, nom: A, adresses: ['http://x']}]",
        "serveurs:\n  - &s {instance_id: abc, nom: A, adresses: ['ws://x']}\n  - *s",
        "reseau: [",
        "serveurs: [{instance_id: abc, nom: A, adresses: ['ws://x'], comptes_autorises: []}]",
    ],
)
def test_configuration_incorrecte(tmp_path, contenu):
    fichier = tmp_path / "c.yaml"
    fichier.write_text(contenu, "utf-8")
    with pytest.raises(ErreurConfig):
        charger(fichier)


def test_sans_cle_le_message_dit_quoi_faire(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="generer-cle"):
        main(["--config", str(RACINE / "config" / "joueurs.yaml")])


def _config_de_test(dossier):
    """Une configuration à part : les tests ne dépendent pas de la vôtre."""
    chemin = dossier / "joueurs.yaml"
    chemin.write_text(
        "serveurs:\n  - {instance_id: tests, nom: Test, adresses: [ws://pc:8765]}\n"
        "tickets: {cle_privee: secrets/test.pem}\n",
        encoding="utf-8",
    )
    return str(chemin)


def test_commandes_de_comptes(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIEMATOUR_MOT_DE_PASSE", "un-mot-de-passe")
    config = ["--config", _config_de_test(tmp_path), "compte"]
    main([*config, "ajouter", "Zoe", "--pseudo", "Zoé"])
    main([*config, "desactiver", "zoe"])
    main([*config, "lister"])
    assert "Zoé  [désactivé]" in capsys.readouterr().out
    contenu = (tmp_path / "donnees" / "joueurs.db").read_bytes()
    assert b"un-mot-de-passe" not in contenu


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["ajouter", "a"], "Identifiant"),
        (["ajouter", "zoe", "--pseudo", "Invité-1234"], "Invité"),
        (["ajouter", "zoe", "--pseudo", "INVITE"], "Invité"),
        (["ajouter", "zed", "--pseudo", "alice"], "existe déjà"),
        (["desactiver", "personne"], "inconnu"),
    ],
)
def test_commande_refusee(tmp_path, monkeypatch, arguments, message):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIEMATOUR_MOT_DE_PASSE", "un-mot-de-passe")
    config = ["--config", _config_de_test(tmp_path), "compte"]
    main([*config, "ajouter", "alice"])
    with pytest.raises(SystemExit, match=message):
        main([*config, *arguments])
