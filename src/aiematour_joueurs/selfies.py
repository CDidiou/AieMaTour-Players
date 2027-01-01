"""Selfies des joueurs majeurs et portraits qui en sont tirés.

Le joueur dépose une photo ; l'administrateur en tire des portraits et les lui
propose ; le joueur les accepte ou les refuse, puis autorise leur diffusion serveur
de jeu par serveur de jeu ; l'administrateur choisit qui représente chaque
personnage. La photo est effacée au bout de 90 jours, les portraits acceptés
restent jusqu'à ce que le joueur efface tout.
"""

from __future__ import annotations

import hashlib
import io
import sqlite3
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageOps

from aiematour_joueurs.portraits import convertir, trouver
from aiematour_joueurs.themes import PERSONNAGES

CONSERVATION_S = 90 * 24 * 3600
CONSENTEMENT = 1  # version du texte accepté par le joueur, affiché par le client
SELFIE_OCTETS_MAX = 12 * 1024 * 1024
SELFIE_COTE_MIN, SELFIE_COTE_MAX = 256, 1600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS selfies (
    compte_id TEXT PRIMARY KEY,
    depose_le INTEGER NOT NULL,
    consentement INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS portraits (
    compte_id TEXT NOT NULL,
    personnage TEXT NOT NULL,
    etat TEXT NOT NULL CHECK (etat IN ('propose', 'accepte')),
    sha256 TEXT NOT NULL,
    taille INTEGER NOT NULL,
    PRIMARY KEY (compte_id, personnage, etat)
);
CREATE TABLE IF NOT EXISTS autorisations (
    instance_id TEXT NOT NULL,
    compte_id TEXT NOT NULL,
    PRIMARY KEY (instance_id, compte_id)
);
CREATE TABLE IF NOT EXISTS representants (
    instance_id TEXT NOT NULL,
    personnage TEXT NOT NULL,
    compte_id TEXT NOT NULL,
    PRIMARY KEY (instance_id, personnage)
);
"""


class ErreurSelfie(ValueError):
    """Demande impossible ; le message est destiné au joueur ou à l'administrateur."""


def preparer(octets: bytes) -> bytes:
    """La photo telle qu'elle est gardée : redressée, réduite, sans métadonnées."""
    if len(octets) > SELFIE_OCTETS_MAX:
        raise ErreurSelfie("Photo trop lourde (12 Mo au plus).")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(octets), formats=("JPEG", "PNG", "WEBP")) as lue:
                image = ImageOps.exif_transpose(lue).convert("RGB")
    # Pillow lève toutes sortes d'erreurs sur un fichier abîmé ou démesuré.
    except Exception as erreur:
        raise ErreurSelfie("Photo illisible : envoyez un JPEG ou un PNG.") from erreur
    if min(image.size) < SELFIE_COTE_MIN:
        raise ErreurSelfie(f"Photo trop petite ({SELFIE_COTE_MIN} pixels au moins).")
    image.thumbnail((SELFIE_COTE_MAX, SELFIE_COTE_MAX))
    # Une image neuve ne reprend rien de l'originale (lieu, date, appareil).
    propre = Image.new("RGB", image.size)
    propre.paste(image)
    tampon = io.BytesIO()
    propre.save(tampon, "JPEG", quality=90)
    return tampon.getvalue()


class DepotSelfies:
    def __init__(
        self, dossier: Path, *, horloge: Callable[[], float] = time.time
    ) -> None:
        self._dossier = dossier
        self._horloge = horloge
        dossier.mkdir(parents=True, exist_ok=True)
        with self._base() as base:
            base.executescript(_SCHEMA)
        self.purger()

    @contextmanager
    def _base(self) -> Iterator[sqlite3.Connection]:
        base = sqlite3.connect(self._dossier / "selfies.db", timeout=10)
        try:
            base.execute("PRAGMA secure_delete = ON")
            with base:
                yield base
        finally:
            base.close()

    # --- La photo ------------------------------------------------------------

    def deposer(self, compte_id: str, octets: bytes, consentement: int) -> None:
        if consentement != CONSENTEMENT:
            raise ErreurSelfie("Acceptez le texte de consentement actuel.")
        photo = preparer(octets)
        temporaire = self._photo(compte_id).with_suffix(".tmp")
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            try:
                temporaire.write_bytes(photo)
                temporaire.replace(self._photo(compte_id))
            finally:
                temporaire.unlink(missing_ok=True)
            base.execute(
                "INSERT OR REPLACE INTO selfies VALUES (?, ?, ?)",
                (compte_id, int(self._horloge()), consentement),
            )

    def selfie(self, compte_id: str) -> tuple[int, int] | None:
        """(dépôt, effacement prévu), en secondes Unix."""
        self.purger()
        with self._base() as base:
            ligne = base.execute(
                "SELECT depose_le FROM selfies WHERE compte_id = ?", (compte_id,)
            ).fetchone()
        return (ligne[0], ligne[0] + CONSERVATION_S) if ligne else None

    def selfies(self) -> list[tuple[str, int, int]]:
        """(compte, dépôt, effacement prévu)."""
        self.purger()
        with self._base() as base:
            lignes = base.execute("SELECT compte_id, depose_le FROM selfies").fetchall()
        return [(c, d, d + CONSERVATION_S) for c, d in lignes]

    def photo(self, compte_id: str) -> bytes | None:
        if self.selfie(compte_id) is None:
            return None
        return self._photo(compte_id).read_bytes()

    def purger(self) -> int:
        """Efface les photos gardées depuis 90 jours, et les fichiers orphelins."""
        limite = int(self._horloge()) - CONSERVATION_S
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            perimes = [
                c
                for (c,) in base.execute(
                    "SELECT compte_id FROM selfies WHERE depose_le <= ?", (limite,)
                )
            ]
            for compte_id in perimes:
                self._photo(compte_id).unlink(missing_ok=True)
                base.execute("DELETE FROM selfies WHERE compte_id = ?", (compte_id,))
            self._balayer(base)
        return len(perimes)

    def _balayer(self, base: sqlite3.Connection) -> None:
        """Ce qu'un arrêt brutal a pu laisser : aucun visage sans ligne en base.

        Les écritures de fichiers se font sous le verrou de la base : rien de ce
        qui est en cours ne peut être pris pour un orphelin.
        """
        photos = {
            self._photo(c).name
            for (c,) in base.execute("SELECT compte_id FROM selfies")
        }
        images = {
            self._portrait(e).name
            for (e,) in base.execute("SELECT sha256 FROM portraits")
        }
        for chemin in self._dossier.iterdir():
            if (
                chemin.suffix == ".tmp"
                or (chemin.suffix == ".jpg" and chemin.name not in photos)
                or (chemin.suffix == ".webp" and chemin.name not in images)
            ):
                chemin.unlink(missing_ok=True)

    def effacer(self, compte_id: str) -> None:
        """La photo, les portraits, les autorisations et les représentations."""
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            empreintes = [
                e
                for (e,) in base.execute(
                    "SELECT sha256 FROM portraits WHERE compte_id = ?", (compte_id,)
                )
            ]
            for table in ("selfies", "portraits", "autorisations", "representants"):
                base.execute(  # noms fixés ici
                    f"DELETE FROM {table} WHERE compte_id = ?", (compte_id,)
                )
            self._oublier(base, empreintes)
            # Sous le verrou : un envoi simultané ne perd pas sa photo après coup.
            self._photo(compte_id).unlink(missing_ok=True)

    # --- Les portraits proposés ----------------------------------------------

    def proposer(self, compte_id: str, dossier: Path) -> list[str]:
        """Dépose les portraits tirés de la photo ; rien n'est diffusé avant accord."""
        if self.selfie(compte_id) is None:
            raise ErreurSelfie("Ce compte n'a pas de selfie en cours de conservation.")
        sources = trouver(dossier)
        if not sources:
            raise ErreurSelfie("Aucun portrait dans ce dossier (golem.png, etc.).")
        images = {p: convertir(sources[p]) for p in PERSONNAGES if p in sources}
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            # La photo a pu être effacée par le joueur pendant la conversion.
            if not base.execute(
                "SELECT 1 FROM selfies WHERE compte_id = ?", (compte_id,)
            ).fetchone():
                raise ErreurSelfie("Le joueur vient d'effacer son selfie.")
            anciens = []
            for personnage, octets in images.items():
                empreinte = hashlib.sha256(octets).hexdigest()
                self._portrait(empreinte).write_bytes(octets)
                anciens += self._empreintes(base, compte_id, personnage, "propose")
                base.execute(
                    "INSERT OR REPLACE INTO portraits VALUES (?, ?, 'propose', ?, ?)",
                    (compte_id, personnage, empreinte, len(octets)),
                )
            self._oublier(base, anciens)
        return list(images)

    def portraits(self, compte_id: str) -> list[dict]:
        with self._base() as base:
            lignes = base.execute(
                "SELECT personnage, etat, sha256, taille FROM portraits "
                "WHERE compte_id = ? ORDER BY personnage, etat",
                (compte_id,),
            ).fetchall()
        return [
            {"personnage": p, "etat": e, "sha256": s, "taille": t}
            for p, e, s, t in lignes
        ]

    def image(self, compte_id: str, empreinte: str) -> Path | None:
        """Un portrait de ce joueur, pour lui seul."""
        if not any(p["sha256"] == empreinte for p in self.portraits(compte_id)):
            return None
        return self._portrait(empreinte)

    def repondre(
        self, compte_id: str, personnage: str, empreinte: str, accepte: bool
    ) -> None:
        """L'empreinte désigne l'image que le joueur a réellement vue."""
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            if empreinte not in self._empreintes(
                base, compte_id, personnage, "propose"
            ):
                raise ErreurSelfie("Cette proposition n'existe plus.")
            if accepte:
                anciens = self._empreintes(base, compte_id, personnage, "accepte")
                base.execute(
                    "DELETE FROM portraits WHERE compte_id = ? AND personnage = ? "
                    "AND etat = 'accepte'",
                    (compte_id, personnage),
                )
                base.execute(
                    "UPDATE portraits SET etat = 'accepte' WHERE compte_id = ? "
                    "AND personnage = ? AND etat = 'propose'",
                    (compte_id, personnage),
                )
            else:
                anciens = [empreinte]
                base.execute(
                    "DELETE FROM portraits WHERE compte_id = ? AND personnage = ? "
                    "AND etat = 'propose'",
                    (compte_id, personnage),
                )
            self._oublier(base, anciens)

    # --- Diffusion -----------------------------------------------------------

    def autoriser(self, instance_id: str, compte_id: str, autorise: bool) -> None:
        with self._base() as base:
            if autorise:
                base.execute(
                    "INSERT OR IGNORE INTO autorisations VALUES (?, ?)",
                    (instance_id, compte_id),
                )
                return
            # Un retrait retire aussi la représentation : revenir sur ce retrait
            # ne la rétablit pas sans un nouveau choix de l'administrateur.
            for table in ("autorisations", "representants"):
                base.execute(
                    f"DELETE FROM {table} WHERE instance_id = ? AND compte_id = ?",
                    (instance_id, compte_id),
                )

    def autorisees(self, compte_id: str) -> set[str]:
        with self._base() as base:
            lignes = base.execute(
                "SELECT instance_id FROM autorisations WHERE compte_id = ?",
                (compte_id,),
            ).fetchall()
        return {i for (i,) in lignes}

    def designer(self, instance_id: str, personnage: str, compte_id: str) -> None:
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            if not self._empreintes(base, compte_id, personnage, "accepte"):
                raise ErreurSelfie(
                    f"Ce joueur n'a pas accepté de portrait « {personnage} »."
                )
            if not base.execute(
                "SELECT 1 FROM autorisations WHERE instance_id = ? AND compte_id = ?",
                (instance_id, compte_id),
            ).fetchone():
                raise ErreurSelfie(
                    "Ce joueur n'a pas autorisé ses portraits sur ce serveur de jeu."
                )
            base.execute(
                "INSERT OR REPLACE INTO representants VALUES (?, ?, ?)",
                (instance_id, personnage, compte_id),
            )

    def liberer(self, instance_id: str, personnage: str | None = None) -> int:
        with self._base() as base:
            return base.execute(
                "DELETE FROM representants WHERE instance_id = ? "
                "AND (? IS NULL OR personnage = ?)",
                (instance_id, personnage, personnage),
            ).rowcount

    def representants(self, instance_id: str) -> list[dict]:
        """Composition effective : accord et portrait accepté vérifiés à l'instant."""
        with self._base() as base:
            lignes = base.execute(
                "SELECT r.personnage, r.compte_id, p.sha256, p.taille "
                "FROM representants r "
                "JOIN portraits p ON p.compte_id = r.compte_id "
                "AND p.personnage = r.personnage AND p.etat = 'accepte' "
                "JOIN autorisations a ON a.instance_id = r.instance_id "
                "AND a.compte_id = r.compte_id "
                "WHERE r.instance_id = ?",
                (instance_id,),
            ).fetchall()
        return [
            {"personnage": p, "compte_id": c, "sha256": s, "taille": t}
            for p, c, s, t in lignes
        ]

    def fichier(self, empreinte: str) -> Path:
        return self._portrait(empreinte)

    # --- Interne ---------------------------------------------------------------

    def _photo(self, compte_id: str) -> Path:
        return self._dossier / f"selfie_{compte_id}.jpg"

    def _portrait(self, empreinte: str) -> Path:
        return self._dossier / f"{empreinte}.webp"

    @staticmethod
    def _empreintes(
        base: sqlite3.Connection, compte_id: str, personnage: str, etat: str
    ) -> list[str]:
        return [
            e
            for (e,) in base.execute(
                "SELECT sha256 FROM portraits "
                "WHERE compte_id = ? AND personnage = ? AND etat = ?",
                (compte_id, personnage, etat),
            )
        ]

    def _oublier(self, base: sqlite3.Connection, empreintes: list[str]) -> None:
        """Efface les images que plus aucun portrait ne désigne."""
        for empreinte in set(empreintes):
            if not base.execute(
                "SELECT 1 FROM portraits WHERE sha256 = ?", (empreinte,)
            ).fetchone():
                self._portrait(empreinte).unlink(missing_ok=True)
