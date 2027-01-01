"""Portraits du Mode amusant : la composition de chaque serveur de jeu.

Ce n'est pas un thème : des visages de vraies personnes remplacent l'image des
personnages, quel que soit le thème. Une composition remplace la précédente et les
fichiers qui n'y sont plus sont effacés : aucun historique de visages n'est gardé.
"""

from __future__ import annotations

import hashlib
import io
import json
import warnings
from pathlib import Path

from PIL import Image, ImageOps

from aiematour_joueurs.themes import PERSONNAGES

COTE = 256
OCTETS_MAX = 30 * 1024
SOURCE_MAX = 12 * 1024 * 1024
_EXTENSIONS = (".png", ".webp", ".jpg", ".jpeg")
_QUALITES = (85, 75, 65, 55, 45, 35)


class ErreurPortrait(ValueError):
    """Publication impossible ; le message est destiné à l'administrateur."""


def convertir(chemin: Path) -> bytes:
    """Un portrait prêt à distribuer : WebP carré, sans aucune métadonnée."""
    try:
        if chemin.stat().st_size > SOURCE_MAX:
            raise ErreurPortrait(f"{chemin.name} : fichier trop gros.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(chemin) as source:
                image = ImageOps.exif_transpose(source).convert("RGBA")
    except (OSError, SyntaxError, ValueError, Warning) as erreur:
        if isinstance(erreur, ErreurPortrait):
            raise
        raise ErreurPortrait(f"{chemin.name} : image illisible.") from erreur
    if image.width != image.height:
        raise ErreurPortrait(
            f"{chemin.name} : {image.width} × {image.height}, image carrée attendue."
        )
    if image.width > COTE:
        image = image.resize((COTE, COTE), Image.Resampling.LANCZOS)
    # Une image neuve ne reprend rien du fichier d'origine (EXIF, lieu, date).
    propre = Image.new("RGBA", image.size)
    propre.paste(image)
    for qualite in _QUALITES:
        tampon = io.BytesIO()
        propre.save(tampon, "WEBP", quality=qualite, method=6)
        if tampon.tell() <= OCTETS_MAX:
            return tampon.getvalue()
    raise ErreurPortrait(
        f"{chemin.name} : impossible de descendre à {OCTETS_MAX // 1024} Kio."
    )


def trouver(dossier: Path) -> dict[str, Path]:
    """Les fichiers « golem.png » ou « portrait_golem.png » du dossier."""
    if not dossier.is_dir():
        raise ErreurPortrait(f"Dossier introuvable : {dossier}")
    trouves: dict[str, Path] = {}
    for chemin in sorted(dossier.iterdir()):
        nom = chemin.stem.lower().removeprefix("portrait_")
        if chemin.suffix.lower() not in _EXTENSIONS or nom not in PERSONNAGES:
            continue
        if nom in trouves:
            raise ErreurPortrait(f"Deux images pour « {nom} ».")
        trouves[nom] = chemin
    return trouves


class DepotPortraits:
    def __init__(self, dossier: Path) -> None:
        self._dossier = dossier

    def composition(self, instance_id: str) -> list[dict]:
        try:
            texte = (self._dossier / instance_id / "composition.json").read_text(
                encoding="utf-8"
            )
        except FileNotFoundError:
            return []
        portraits: list[dict] = json.loads(texte)["portraits"]
        return portraits

    def publier(self, instance_id: str, dossier: Path) -> list[str]:
        """Remplace la composition ; rend les personnages surchargés."""
        sources = trouver(dossier)
        if not sources:
            raise ErreurPortrait(
                "Aucun portrait : nommer les images "
                + ", ".join(f"{p}.png" for p in PERSONNAGES)
            )
        # Tout est contrôlé avant de toucher à la composition en place.
        images = {p: convertir(sources[p]) for p in PERSONNAGES if p in sources}
        cible = self._dossier / instance_id
        cible.mkdir(parents=True, exist_ok=True)
        portraits = []
        for personnage, octets in images.items():
            empreinte = hashlib.sha256(octets).hexdigest()
            (cible / f"{empreinte}.webp").write_bytes(octets)
            portraits.append(
                {
                    "personnage": personnage,
                    "format": "webp",
                    "taille": len(octets),
                    "sha256": empreinte,
                }
            )
        self._remplacer(instance_id, portraits)
        return list(images)

    def retirer(self, instance_id: str, personnage: str | None = None) -> int:
        """Retire un portrait, ou tous : le personnage reprend l'image du thème."""
        avant = self.composition(instance_id)
        apres = [
            p for p in avant if personnage is not None and p["personnage"] != personnage
        ]
        if len(apres) != len(avant):
            self._remplacer(instance_id, apres)
        return len(avant) - len(apres)

    def fichier(self, instance_id: str, empreinte: str) -> Path | None:
        """Seuls les fichiers de la composition actuelle sont distribués."""
        if not any(p["sha256"] == empreinte for p in self.composition(instance_id)):
            return None
        chemin = self._dossier / instance_id / f"{empreinte}.webp"
        return chemin if chemin.is_file() else None

    def _remplacer(self, instance_id: str, portraits: list[dict]) -> None:
        cible = self._dossier / instance_id
        temporaire = cible / "composition.tmp"
        temporaire.write_text(json.dumps({"portraits": portraits}), encoding="utf-8")
        temporaire.replace(cible / "composition.json")
        gardes = {p["sha256"] for p in portraits}
        for chemin in cible.glob("*.webp"):
            if chemin.stem not in gardes:
                chemin.unlink(missing_ok=True)
