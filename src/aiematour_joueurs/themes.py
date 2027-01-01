"""Thèmes publiés par serveur de jeu : contrôle, stockage et manifestes.

Un thème est un dossier contenant ``theme.json`` et les fichiers qu'il désigne.
Publier le copie sous les empreintes de ses fichiers et fige son manifeste : une
publication ne change plus. Le client ne voit jamais les chemins d'origine.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

IDENTIFIANT_THEME = r"^[a-z0-9_-]{1,32}$"
EMPREINTE = r"^[0-9a-f]{64}$"
# Intégré au client : il ne se publie pas.
THEME_EMBARQUE = "classic"

PERSONNAGES = ("golem", "ninja", "archer", "dragon", "pirate", "mage")
_KIO = 1024
_MIO = 1024 * _KIO
TOTAL_MAX = 8 * _MIO
DEFINITION_MAX = 64 * _KIO


@dataclass(frozen=True, slots=True)
class Limite:
    formats: tuple[str, ...]
    octets: int
    cote: int = 0  # plus grand côté d'une image, en pixels


_SPRITE = Limite(("png", "webp"), 100 * _KIO, 256)
_FOND = Limite(("png", "webp"), 512 * _KIO, 1536)
_POLICE = Limite(("ttf",), _MIO)
_SON = Limite(("wav", "ogg"), 4 * _MIO)

# Identifiants logiques admis, et leurs limites.
RESSOURCES: dict[str, dict[str, Limite]] = {
    "images": {
        **dict.fromkeys(PERSONNAGES, _SPRITE),
        "tour": _SPRITE,
        "emoji_rire": _SPRITE,
        "emoji_grr": _SPRITE,
        "menu": _FOND,
        "terrain": _FOND,
    },
    "polices": {"normale": _POLICE, "titre": _POLICE},
    "sons": dict.fromkeys(("victoire", "defaite", "egalite", "musique_jeu"), _SON),
}
# Sections de couleurs et de mise en page, recopiées telles quelles.
_DONNEES = ("general", "menu", "game")
# Ce qu'une publication reprend d'une autre lors d'un retour arrière.
_CONTENU = ("nom", "donnees", "ressources")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS publications (
    instance_id TEXT NOT NULL,
    theme_id TEXT NOT NULL,
    publication INTEGER NOT NULL,
    manifeste TEXT NOT NULL,
    publie_le INTEGER NOT NULL,
    retire INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (instance_id, theme_id, publication)
);
CREATE TABLE IF NOT EXISTS defauts (
    instance_id TEXT PRIMARY KEY,
    theme_id TEXT NOT NULL
);
"""


class ErreurTheme(ValueError):
    """Publication impossible ; le message est destiné à l'administrateur."""


def _format(contenu: bytes) -> str | None:
    """Le format réel, lu dans le fichier et non dans son nom."""
    if contenu.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if contenu[:4] == b"RIFF" and contenu[8:12] == b"WEBP":
        return "webp"
    if contenu[:4] == b"RIFF" and contenu[8:12] == b"WAVE":
        return "wav"
    # Godot ne lit que le Vorbis : un « .ogg » peut aussi contenir de l'Opus.
    if contenu.startswith(b"OggS") and b"\x01vorbis" in contenu[:128]:
        return "ogg"
    if contenu.startswith(b"\x00\x01\x00\x00"):
        return "ttf"
    return None


def _controler(nom: str, contenu: bytes, limite: Limite) -> str:
    reel = _format(contenu)
    if reel not in limite.formats:
        attendus = ", ".join(limite.formats)
        raise ErreurTheme(f"{nom} : format non admis (attendu : {attendus}).")
    if len(contenu) > limite.octets:
        raise ErreurTheme(
            f"{nom} : {len(contenu) // _KIO} Kio, {limite.octets // _KIO} au plus."
        )
    if limite.cote:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(contenu)) as image:
                    largeur, hauteur = image.size
                    if max(largeur, hauteur) <= limite.cote:
                        image.load()  # un fichier tronqué échoue ici
        except (OSError, SyntaxError, ValueError, Warning) as erreur:
            raise ErreurTheme(f"{nom} : image illisible.") from erreur
        if max(largeur, hauteur) > limite.cote:
            raise ErreurTheme(
                f"{nom} : {largeur} × {hauteur} pixels, {limite.cote} de côté au plus."
            )
    return reel


def _lire(dossier: Path, relatif: object, nom: str) -> bytes:
    if not isinstance(relatif, str) or not relatif:
        raise ErreurTheme(f"{nom} : chemin attendu.")
    chemin = (dossier / relatif).resolve()
    if not chemin.is_relative_to(dossier.resolve()):
        raise ErreurTheme(f"{nom} : le fichier doit être dans le dossier du thème.")
    try:
        if chemin.stat().st_size > TOTAL_MAX:
            raise ErreurTheme(f"{nom} : fichier trop gros.")
        return chemin.read_bytes()
    except OSError as erreur:
        raise ErreurTheme(f"{nom} : lecture impossible ({relatif}).") from erreur


def preparer(dossier: Path) -> tuple[dict, dict[str, bytes]]:
    """Contrôle un dossier de thème : son manifeste (sans numéro) et ses fichiers."""
    contenu = _lire(dossier, "theme.json", "theme.json")
    if len(contenu) > DEFINITION_MAX:
        raise ErreurTheme("theme.json est trop gros.")
    try:
        definition = json.loads(contenu.decode("utf-8"))
        nom = definition["nom"]["valeur"]
    except (ValueError, KeyError, TypeError) as erreur:
        raise ErreurTheme("theme.json : JSON avec « nom.valeur » attendu.") from erreur
    if not isinstance(nom, str) or not 1 <= len(nom) <= 64 or not nom.isprintable():
        raise ErreurTheme("nom.valeur : 1 à 64 caractères.")
    donnees = {s: definition.get(s, {}) for s in _DONNEES}
    if not all(isinstance(v, dict) for v in donnees.values()):
        raise ErreurTheme("Les sections general, menu et game sont des objets.")

    ressources: list[dict] = []
    fichiers: dict[str, bytes] = {}
    for categorie, admises in RESSOURCES.items():
        declarees = definition.get(categorie, {})
        if not isinstance(declarees, dict):
            raise ErreurTheme(f"La section {categorie} est un objet.")
        for cle, relatif in sorted(declarees.items()):
            identifiant = f"{categorie}.{cle}"
            if cle not in admises:
                raise ErreurTheme(f"Ressource inconnue : {identifiant}")
            octets = _lire(dossier, relatif, identifiant)
            reel = _controler(identifiant, octets, admises[cle])
            empreinte = hashlib.sha256(octets).hexdigest()
            fichiers[empreinte] = octets
            ressources.append(
                {
                    "id": identifiant,
                    "format": reel,
                    "taille": len(octets),
                    "sha256": empreinte,
                }
            )
    presentes = {r["id"] for r in ressources}
    manquantes = [p for p in PERSONNAGES if f"images.{p}" not in presentes]
    if manquantes:
        raise ErreurTheme("Images de personnage absentes : " + ", ".join(manquantes))
    if sum(len(f) for f in fichiers.values()) > TOTAL_MAX:
        raise ErreurTheme(f"Thème trop lourd : {TOTAL_MAX // _MIO} Mio au plus.")
    return {"nom": nom, "donnees": donnees, "ressources": ressources}, fichiers


class DepotThemes:
    def __init__(self, dossier: Path) -> None:
        self._fichiers = dossier / "fichiers"
        self._chemin = dossier / "themes.db"
        self._fichiers.mkdir(parents=True, exist_ok=True)
        with self._base() as base:
            base.executescript(_SCHEMA)

    @contextmanager
    def _base(self) -> Iterator[sqlite3.Connection]:
        base = sqlite3.connect(self._chemin, timeout=10)
        try:
            with base:
                yield base
        finally:
            base.close()

    def publier(
        self, instance_id: str, theme_id: str, dossier: Path
    ) -> tuple[int, bool]:
        """(numéro de publication, ``False`` si rien n'a changé)."""
        if not re.fullmatch(IDENTIFIANT_THEME, theme_id):
            raise ErreurTheme(
                "Identifiant de thème : 1 à 32 caractères parmi a-z, 0-9, « _ », « - »."
            )
        if theme_id == THEME_EMBARQUE:
            raise ErreurTheme(
                "« classic » est intégré au client : choisir un autre nom."
            )
        manifeste, fichiers = preparer(dossier)
        for empreinte, octets in fichiers.items():
            self._ecrire(empreinte, octets)
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            derniere = base.execute(
                "SELECT publication, manifeste, retire FROM publications "
                "WHERE instance_id = ? AND theme_id = ? "
                "ORDER BY publication DESC LIMIT 1",
                (instance_id, theme_id),
            ).fetchone()
            if derniere and not derniere[2]:
                precedent = json.loads(derniere[1])
                if all(precedent[k] == v for k, v in manifeste.items()):
                    return derniere[0], False
            numero = self._ajouter(base, instance_id, theme_id, manifeste)
        return numero, True

    def historique(self, instance_id: str, theme_id: str) -> list[dict]:
        """Toutes les publications, de la plus ancienne à la plus récente."""
        with self._base() as base:
            lignes = base.execute(
                "SELECT publication, manifeste, publie_le, retire FROM publications "
                "WHERE instance_id = ? AND theme_id = ? ORDER BY publication",
                (instance_id, theme_id),
            ).fetchall()
        # La publication proposée aux joueurs est la dernière, sauf thème retiré.
        courante = lignes[-1][0] if lignes and not lignes[-1][3] else None
        resultat = []
        for numero, texte, publie_le, retire in lignes:
            manifeste = json.loads(texte)
            resultat.append(
                {
                    "publication": numero,
                    "nom": manifeste["nom"],
                    "taille": sum(r["taille"] for r in manifeste["ressources"]),
                    "publie_le": publie_le,
                    "retire": bool(retire),
                    "courante": numero == courante,
                    "contenu": {k: manifeste[k] for k in _CONTENU},
                }
            )
        return resultat

    def revenir(
        self, instance_id: str, theme_id: str, publication: int | None = None
    ) -> tuple[int, int]:
        """Republie le contenu d'une publication antérieure.

        Sans numéro : la dernière dont le contenu diffère de la publication courante.
        Rend (numéro reproduit, numéro de la publication désormais courante).
        """
        historique = self.historique(instance_id, theme_id)
        if not historique:
            raise ErreurTheme(f"Thème jamais publié : {theme_id}")
        courante = next((p for p in historique if p["courante"]), None)
        if publication is None:
            if courante is None:
                raise ErreurTheme("Thème retiré : indiquer le numéro à rétablir.")
            anciennes = [p for p in historique if p["contenu"] != courante["contenu"]]
            if not anciennes:
                raise ErreurTheme("Aucune publication précédente différente.")
            source = anciennes[-1]
        else:
            trouvees = [p for p in historique if p["publication"] == publication]
            if not trouvees:
                raise ErreurTheme(f"Publication inconnue : {publication}")
            source = trouvees[0]
        if courante and source["contenu"] == courante["contenu"]:
            return source["publication"], courante["publication"]
        absents = [
            r["id"]
            for r in source["contenu"]["ressources"]
            if self.fichier(r["sha256"]) is None
        ]
        if absents:
            raise ErreurTheme("Fichiers disparus du serveur : " + ", ".join(absents))
        with self._base() as base:
            base.execute("BEGIN IMMEDIATE")
            numero = self._ajouter(base, instance_id, theme_id, source["contenu"])
        return source["publication"], numero

    def _ajouter(
        self,
        base: sqlite3.Connection,
        instance_id: str,
        theme_id: str,
        contenu: dict,
    ) -> int:
        numero = base.execute(
            "SELECT COALESCE(MAX(publication), 0) + 1 FROM publications "
            "WHERE instance_id = ? AND theme_id = ?",
            (instance_id, theme_id),
        ).fetchone()[0]
        complet = {
            "version": 1,
            "theme_id": theme_id,
            "publication": numero,
            **contenu,
        }
        base.execute(
            "INSERT INTO publications VALUES (?, ?, ?, ?, ?, 0)",
            (
                instance_id,
                theme_id,
                numero,
                json.dumps(complet, ensure_ascii=False),
                int(time.time()),
            ),
        )
        return int(numero)

    def definir_defaut(self, instance_id: str, theme_id: str) -> None:
        """Prend le pas sur « theme_defaut » de la configuration, sans redémarrage."""
        proposes = {t["id"] for t in self.catalogue(instance_id)}
        if theme_id != THEME_EMBARQUE and theme_id not in proposes:
            raise ErreurTheme(f"Thème non proposé : {theme_id}")
        with self._base() as base:
            base.execute(
                "INSERT OR REPLACE INTO defauts VALUES (?, ?)", (instance_id, theme_id)
            )

    def oublier_defaut(self, instance_id: str) -> None:
        with self._base() as base:
            base.execute("DELETE FROM defauts WHERE instance_id = ?", (instance_id,))

    def defaut(self, instance_id: str, configure: str | None) -> str | None:
        """Le thème proposé à qui n'a rien choisi, s'il est encore disponible."""
        with self._base() as base:
            ligne = base.execute(
                "SELECT theme_id FROM defauts WHERE instance_id = ?", (instance_id,)
            ).fetchone()
        voulu = ligne[0] if ligne else configure
        proposes = {t["id"] for t in self.catalogue(instance_id)}
        return voulu if voulu == THEME_EMBARQUE or voulu in proposes else None

    def _ecrire(self, empreinte: str, octets: bytes) -> None:
        cible = self._fichiers / empreinte
        if cible.is_file() and cible.read_bytes() == octets:
            return
        temporaire = cible.with_suffix(".tmp")
        temporaire.write_bytes(octets)
        temporaire.replace(cible)

    def catalogue(self, instance_id: str) -> list[dict]:
        """La dernière publication de chaque thème proposé par ce serveur."""
        with self._base() as base:
            lignes = base.execute(
                "SELECT manifeste FROM publications p "
                "WHERE instance_id = ? AND retire = 0 AND publication = ("
                "  SELECT MAX(publication) FROM publications q "
                "  WHERE q.instance_id = p.instance_id AND q.theme_id = p.theme_id) "
                "ORDER BY theme_id",
                (instance_id,),
            ).fetchall()
        return [
            {
                "id": m["theme_id"],
                "nom": m["nom"],
                "publication": m["publication"],
                "taille": sum(r["taille"] for r in m["ressources"]),
            }
            for m in (json.loads(ligne[0]) for ligne in lignes)
        ]

    def manifeste(
        self, instance_id: str, theme_id: str, publication: int
    ) -> dict | None:
        with self._base() as base:
            ligne = base.execute(
                "SELECT manifeste FROM publications WHERE instance_id = ? "
                "AND theme_id = ? AND publication = ? AND retire = 0",
                (instance_id, theme_id, publication),
            ).fetchone()
        return None if ligne is None else json.loads(ligne[0])

    def fichier(self, empreinte: str) -> Path | None:
        if not re.fullmatch(EMPREINTE, empreinte):
            return None
        chemin = self._fichiers / empreinte
        return chemin if chemin.is_file() else None

    def retirer(self, instance_id: str, theme_id: str) -> int:
        """Le thème n'est plus proposé ; le publier de nouveau le rétablit."""
        with self._base() as base:
            return base.execute(
                "UPDATE publications SET retire = 1 "
                "WHERE instance_id = ? AND theme_id = ? AND retire = 0",
                (instance_id, theme_id),
            ).rowcount
