"""Paire de clés Ed25519 qui signe les tickets."""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def generer(chemin_prive: Path, dossier_public: Path) -> Path:
    """Crée la clé privée et la clé publique ; renvoie le chemin de la publique.

    Le fichier public s'appelle ``<kid>.pem`` : c'est lui qu'on copie chez les
    serveurs de jeu. Une clé existante n'est jamais écrasée.
    """
    public = dossier_public / chemin_prive.name
    if public.resolve() == chemin_prive.resolve():
        raise ValueError("La clé privée et la clé publique doivent être séparées.")
    cle = Ed25519PrivateKey.generate()
    chemin_prive.parent.mkdir(parents=True, exist_ok=True)
    dossier_public.mkdir(parents=True, exist_ok=True)
    pem_prive = cle.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    # O_EXCL : échoue si le fichier existe ; 0o600 : lisible par son seul propriétaire.
    descripteur = os.open(chemin_prive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descripteur, "wb") as fichier:
        fichier.write(pem_prive)
    public.write_bytes(
        cle.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    return public


def charger_privee(chemin: Path) -> Ed25519PrivateKey:
    cle = serialization.load_pem_private_key(chemin.read_bytes(), password=None)
    if not isinstance(cle, Ed25519PrivateKey):
        raise ValueError(f"{chemin} n'est pas une clé privée Ed25519.")  # noqa: TRY004
    return cle


def charger_publique(chemin: Path) -> Ed25519PublicKey:
    cle = serialization.load_pem_public_key(chemin.read_bytes())
    if not isinstance(cle, Ed25519PublicKey):
        raise ValueError(f"{chemin} n'est pas une clé publique Ed25519.")  # noqa: TRY004
    return cle
