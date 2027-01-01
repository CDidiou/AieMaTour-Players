"""API HTTP (``contrat/api.yaml``)."""

# Pas de « from __future__ import annotations » : FastAPI doit lire les annotations
# qui désignent les dépendances locales à ``creer_application``.

import ipaddress
import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path as FichierLocal
from typing import Annotated

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Depends, FastAPI, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from aiematour_joueurs import amusant
from aiematour_joueurs.annuaire import Annuaire, autorise
from aiematour_joueurs.comptes import (
    CODE_INVITATION_MAX,
    EMAIL_MAX,
    MOT_DE_PASSE_MAX,
    MOT_DE_PASSE_MIN,
    Compte,
    DepotComptes,
    ErreurCompte,
    majeur,
)
from aiematour_joueurs.config import IDENTIFIANT_INSTANCE, Instance, Versions
from aiematour_joueurs.limites import LimiteParAdresse
from aiematour_joueurs.portraits import DepotPortraits
from aiematour_joueurs.resultats import JournalResultats, ResultatRefuse, verifier
from aiematour_joueurs.selfies import (
    CONSENTEMENT,
    SELFIE_OCTETS_MAX,
    DepotSelfies,
    ErreurSelfie,
)
from aiematour_joueurs.themes import (
    EMPREINTE,
    IDENTIFIANT_THEME,
    PERSONNAGES,
    DepotThemes,
)
from aiematour_joueurs.tickets import Emetteur
from aiematour_joueurs.versions import EN_TETE_CLIENT, suffisante

logger = logging.getLogger(__name__)


FORMAT_DATE = r"^\d{4}-\d{2}-\d{2}$"


def _jour(texte: str | None) -> date | None:
    if texte is None:
        return None
    try:
        return date.fromisoformat(texte)
    except ValueError:
        raise Refus(400, "requete_invalide", "Date de naissance incorrecte.") from None


class Refus(Exception):
    def __init__(self, statut: int, code: str, message: str) -> None:
        super().__init__(code)
        self.statut = statut
        self.code = code
        self.message = message


class DemandeSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    identifiant: str = Field(min_length=1, max_length=64)
    mot_de_passe: str = Field(min_length=MOT_DE_PASSE_MIN, max_length=MOT_DE_PASSE_MAX)


class DemandeCompte(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    identifiant: str = Field(min_length=1, max_length=64)
    pseudo: str = Field(min_length=1, max_length=64)
    mot_de_passe: str = Field(min_length=MOT_DE_PASSE_MIN, max_length=MOT_DE_PASSE_MAX)
    code: str = Field(min_length=1, max_length=CODE_INVITATION_MAX)
    email: str | None = Field(default=None, max_length=EMAIL_MAX)
    # Absente (ancien client) : le joueur est traité comme mineur jusqu'à ce qu'il
    # la déclare.
    date_naissance: str | None = Field(default=None, pattern=FORMAT_DATE)


class DemandeNaissance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    date_naissance: str = Field(pattern=FORMAT_DATE)


class Reponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sha256: str = Field(pattern=EMPREINTE)
    accepte: bool


class Autorisation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    autorise: bool


class DemandeMotDePasse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ancien: str = Field(min_length=1, max_length=MOT_DE_PASSE_MAX)
    nouveau: str = Field(min_length=MOT_DE_PASSE_MIN, max_length=MOT_DE_PASSE_MAX)


class DemandeEmail(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # « null » retire l'adresse.
    email: str | None = Field(max_length=EMAIL_MAX)


class DemandeTicket(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    instance_id: str = Field(pattern=IDENTIFIANT_INSTANCE)


class EnvoiResultat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    resultat: str = Field(min_length=1, max_length=4096)


def adresse_client(request: Request) -> str:
    """Adresse du joueur.

    ``X-Forwarded-For`` n'est cru que s'il vient de cette machine (le proxy
    inverse, Caddy en développement) : on en prend la dernière adresse, celle
    qu'il a lui-même ajoutée.
    """
    directe = request.client.host if request.client else ""
    relayee = request.headers.get("x-forwarded-for")
    if relayee and _est_cette_machine(directe):
        return relayee.rsplit(",", 1)[-1].strip()
    return directe


def _est_cette_machine(adresse: str) -> bool:
    try:
        return ipaddress.ip_address(adresse).is_loopback
    except ValueError:
        return False


def _erreur(statut: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"code": code, "message": message}, status_code=statut)


def _date(instant: int) -> str:
    return datetime.fromtimestamp(instant, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _session_invalide() -> Refus:
    return Refus(401, "session_invalide", "Session expirée ou fermée.")


def creer_application(
    annuaire: Annuaire,
    emetteur: Emetteur,
    limite_invites: LimiteParAdresse,
    comptes: DepotComptes,
    limite_essais: LimiteParAdresse,
    journal: JournalResultats,
    cles_instances: Mapping[str, Ed25519PublicKey],
    versions: Versions,
    limite_inscriptions: LimiteParAdresse,
    inscription_autorisee: bool,
    themes: DepotThemes,
    portraits: DepotPortraits,
    selfies: DepotSelfies,
) -> FastAPI:
    app = FastAPI(title="AieMaTour - serveur de joueurs", openapi_url=None)
    # CORS: Cross-Origin Resource Sharing
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "https://aiematourclient.duckdns.org:16880",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "x-aiematour-version",
        ],
    )

    limite_selfies = LimiteParAdresse(5, 600.0)  # ici par compte

    @app.exception_handler(Refus)
    async def refuser(_: Request, refus: Refus) -> JSONResponse:
        return _erreur(refus.statut, refus.code, refus.message)

    @app.exception_handler(RequestValidationError)
    async def mal_formee(_: Request, __: RequestValidationError) -> JSONResponse:
        return _erreur(400, "requete_invalide", "Demande mal formée.")

    def _profil(compte: Compte) -> dict[str, object]:
        return {
            "compte_id": compte.compte_id,
            "pseudo": compte.pseudo,
            # Le profil n'est rendu qu'à son propriétaire.
            "email": compte.email,
            "statistiques": journal.statistiques(compte.compte_id),
        }

    def jeton_presente(request: Request) -> str | None:
        """La session de l'en-tête ``Authorization`` ; ``None`` sans en-tête."""
        entete = request.headers.get("authorization")
        if entete is None:
            return None
        genre, _, jeton = entete.partition(" ")
        if genre.lower() != "bearer" or not jeton.strip():
            raise _session_invalide()
        return jeton.strip()

    def client_a_jour(request: Request) -> None:
        # Avant tout le reste : un client trop ancien ne consomme aucun essai. Son
        # écran affiche le message, y compris celui des versions qui n'envoient rien.
        if not suffisante(request.headers.get(EN_TETE_CLIENT), versions.client_min):
            raise Refus(
                426,
                "client_trop_ancien",
                "Mettez le jeu à jour : version "
                f"{versions.client_min} ou plus récente.",
            )

    A_JOUR = [Depends(client_a_jour)]

    def compte_facultatif(
        jeton: Annotated[str | None, Depends(jeton_presente)],
    ) -> Compte | None:
        """Invité sans en-tête ; un en-tête invalide ne retombe pas en invité."""
        if jeton is None:
            return None
        compte = comptes.compte_de_session(jeton)
        if compte is None:
            raise _session_invalide()
        return compte

    def compte_exige(
        compte: Annotated[Compte | None, Depends(compte_facultatif)],
    ) -> Compte:
        if compte is None:
            raise _session_invalide()
        return compte

    Facultatif = Annotated[Compte | None, Depends(compte_facultatif)]
    Adresse = Annotated[str, Depends(adresse_client)]

    @app.get("/v1/sante")
    async def sante() -> dict[str, str]:
        return {"etat": "ok"}

    # Fonctions non « async » : la base et le hachage travaillent hors de la boucle.
    @app.post("/v1/sessions", dependencies=A_JOUR)
    def ouvrir_session(demande: DemandeSession, adresse: Adresse) -> dict[str, object]:
        # L'essai est compté avant la vérification (pas de rafale parallèle), puis
        # rendu s'il réussit : seuls les échecs restent.
        if not limite_essais.autoriser(adresse):
            raise Refus(429, "trop_de_demandes", "Trop d'essais, patientez une minute.")
        ouverte = comptes.ouvrir_session(demande.identifiant, demande.mot_de_passe)
        if ouverte is None:
            logger.warning("Connexion refusée depuis %s", adresse)
            raise Refus(
                401, "identifiants_invalides", "Identifiant ou mot de passe incorrect."
            )
        limite_essais.rendre(adresse)
        session, expire_a, compte = ouverte
        logger.info("Session ouverte pour %s (%s)", compte.identifiant, adresse)
        return {
            "session": session,
            "expire_le": _date(expire_a),
            "profil": _profil(compte),
        }

    @app.post("/v1/comptes", dependencies=A_JOUR)
    def inscrire(demande: DemandeCompte, adresse: Adresse) -> dict[str, object]:
        if not inscription_autorisee:
            raise Refus(403, "inscription_fermee", "Les inscriptions sont fermées.")
        # Tous les essais comptent, réussis compris : ni code deviné ni comptes
        # créés en série.
        if not limite_inscriptions.autoriser(adresse):
            raise Refus(429, "trop_de_demandes", "Trop d'essais, patientez une minute.")
        if not comptes.code_valide(demande.code):
            logger.warning("Code d'invitation refusé depuis %s", adresse)
            raise Refus(403, "code_invalide", "Code d'invitation incorrect.")
        try:
            compte = comptes.ajouter(
                demande.identifiant,
                demande.pseudo,
                demande.mot_de_passe,
                demande.email,
                _jour(demande.date_naissance),
            )
        except ErreurCompte as erreur:
            raise Refus(409, "compte_refuse", str(erreur)) from None
        ouverte = comptes.ouvrir_session(compte.identifiant, demande.mot_de_passe)
        assert ouverte is not None  # le compte vient d'être créé
        session, expire_a, compte = ouverte
        logger.info("Compte créé : %s (%s)", compte.identifiant, adresse)
        return {
            "session": session,
            "expire_le": _date(expire_a),
            "profil": _profil(compte),
        }

    @app.put("/v1/moi/mot-de-passe", status_code=204, dependencies=A_JOUR)
    def changer_mot_de_passe(
        demande: DemandeMotDePasse,
        jeton: Annotated[str | None, Depends(jeton_presente)],
        compte: Annotated[Compte, Depends(compte_exige)],
        adresse: Adresse,
    ) -> None:
        assert jeton is not None  # garanti par compte_exige
        # Une session volée ne doit pas permettre de deviner le mot de passe.
        if not limite_essais.autoriser(adresse):
            raise Refus(429, "trop_de_demandes", "Trop d'essais, patientez une minute.")
        if not comptes.changer_son_mot_de_passe(
            compte.compte_id, demande.ancien, demande.nouveau, jeton
        ):
            raise Refus(403, "mot_de_passe_incorrect", "Ancien mot de passe incorrect.")
        limite_essais.rendre(adresse)
        logger.info("Mot de passe changé par %s", compte.identifiant)

    @app.put("/v1/moi/email", status_code=204, dependencies=A_JOUR)
    def changer_email(
        demande: DemandeEmail, compte: Annotated[Compte, Depends(compte_exige)]
    ) -> None:
        try:
            comptes.definir_email(compte.compte_id, demande.email)
        except ErreurCompte as erreur:
            raise Refus(409, "compte_refuse", str(erreur)) from None

    @app.delete("/v1/sessions/courante", status_code=204)
    def fermer_session(
        jeton: Annotated[str | None, Depends(jeton_presente)],
        _: Annotated[Compte, Depends(compte_exige)],
    ) -> None:
        assert jeton is not None  # garanti par compte_exige
        comptes.fermer_session(jeton)

    @app.post("/v1/resultats")
    def resultats(envoi: EnvoiResultat, adresse: Adresse) -> dict[str, str]:
        try:
            resultat = verifier(envoi.resultat, cles_instances)
            nouveau = journal.enregistrer(resultat)
        except ResultatRefuse as refus:
            logger.warning("Résultat refusé (%s) depuis %s", refus.code, adresse)
            raise Refus(refus.statut, refus.code, refus.message) from None
        if nouveau:
            logger.info(
                "Résultat de %s, partie %s", resultat.instance_id, resultat.partie_id
            )
        return {"etat": "enregistre" if nouveau else "deja_enregistre"}

    @app.get("/v1/moi", dependencies=A_JOUR)
    def moi(compte: Annotated[Compte, Depends(compte_exige)]) -> dict[str, object]:
        return _profil(compte)

    @app.get("/v1/serveurs", dependencies=A_JOUR)
    def serveurs(compte: Facultatif) -> dict[str, list[dict]]:
        # La liste des comptes autorisés ne sort jamais du serveur.
        return {
            "serveurs": [
                s.model_dump(
                    exclude={"comptes_autorises", "cle_publique", "mode_amusant"}
                )
                for s in annuaire.pour(compte)
            ]
        }

    def instance_ouverte(instance_id: str, compte: Compte | None) -> Instance:
        """La fiche, si ce joueur y a accès ; mêmes refus que pour un ticket."""
        instance = annuaire.trouver(instance_id)
        if instance is None:
            raise Refus(404, "instance_inconnue", "Ce serveur de jeu est inconnu.")
        if not autorise(instance, compte):
            if compte is None:
                raise Refus(403, "invites_refuses", "Ce serveur refuse les invités.")
            raise Refus(
                403, "instance_non_autorisee", "Ce serveur ne vous est pas ouvert."
            )
        return instance

    Identifiant = Annotated[str, Path(pattern=IDENTIFIANT_INSTANCE)]
    Theme = Annotated[str, Path(pattern=IDENTIFIANT_THEME)]

    @app.get("/v1/instances/{instance_id}/themes", dependencies=A_JOUR)
    def liste_themes(instance_id: Identifiant, compte: Facultatif) -> dict[str, object]:
        instance = instance_ouverte(instance_id, compte)
        catalogue = themes.catalogue(instance_id)
        # Un défaut retiré ou jamais publié n'est pas proposé.
        defaut = themes.defaut(instance_id, instance.theme_defaut)
        return {"themes": catalogue, "defaut": defaut}

    @app.get(
        "/v1/instances/{instance_id}/themes/{theme_id}/{publication}",
        dependencies=A_JOUR,
    )
    def manifeste(
        instance_id: Identifiant,
        theme_id: Theme,
        publication: Annotated[int, Path(ge=1, le=1_000_000)],
        compte: Facultatif,
    ) -> dict:
        instance_ouverte(instance_id, compte)
        trouve = themes.manifeste(instance_id, theme_id, publication)
        if trouve is None:
            raise Refus(404, "theme_inconnu", "Ce thème n'est plus proposé.")
        return trouve

    # Sans session : l'empreinte ne se devine pas, elle vient d'un manifeste.
    @app.get("/v1/fichiers/{empreinte}")
    def fichier(empreinte: Annotated[str, Path(pattern=EMPREINTE)]) -> FileResponse:
        chemin = themes.fichier(empreinte)
        if chemin is None:
            raise Refus(404, "fichier_inconnu", "Fichier absent.")
        return FileResponse(chemin, media_type="application/octet-stream")

    # Des visages : réservés aux comptes, jamais par la route publique.
    @app.get("/v1/instances/{instance_id}/portraits", dependencies=A_JOUR)
    def liste_portraits(
        instance_id: Identifiant, compte: Facultatif
    ) -> dict[str, object]:
        instance = instance_ouverte(instance_id, compte)
        if not instance.mode_amusant or compte is None:
            return {"disponible": False, "portraits": []}
        composition = amusant.composition(comptes, selfies, portraits, instance)
        return {"disponible": True, "portraits": [e for e, _ in composition]}

    @app.get("/v1/instances/{instance_id}/portraits/{empreinte}", dependencies=A_JOUR)
    def portrait(
        instance_id: Identifiant,
        empreinte: Annotated[str, Path(pattern=EMPREINTE)],
        compte: Annotated[Compte, Depends(compte_exige)],
    ) -> FileResponse:
        instance = instance_ouverte(instance_id, compte)
        if instance.mode_amusant:
            for entree, chemin in amusant.composition(
                comptes, selfies, portraits, instance
            ):
                if entree["sha256"] == empreinte:
                    return _image(chemin)
        raise Refus(404, "fichier_inconnu", "Fichier absent.")

    def _image(chemin: FichierLocal) -> FileResponse:
        return FileResponse(
            chemin,
            media_type="image/webp",
            headers={"Cache-Control": "private, no-store"},
        )

    # --- Le selfie du joueur et ses portraits ---------------------------------

    def adulte(compte: Annotated[Compte, Depends(compte_exige)]) -> Compte:
        if not majeur(compte.naissance, date.today()):
            raise Refus(403, "selfie_reserve_aux_majeurs", "Réservé aux majeurs.")
        return compte

    Joueur = Annotated[Compte, Depends(compte_exige)]
    Adulte = Annotated[Compte, Depends(adulte)]
    Personnage = Annotated[str, Path(pattern="^(" + "|".join(PERSONNAGES) + ")$")]

    def serveurs_amusants(compte: Compte) -> list[Instance]:
        return [s for s in annuaire.pour(compte) if s.mode_amusant]

    def serveurs_du_joueur(compte: Compte, autorisees: set[str]) -> list[dict]:
        """Ceux qu'il peut autoriser, et ceux où son accord reste à retirer."""
        noms = {s.instance_id: s.nom for s in serveurs_amusants(compte)}
        for instance_id in sorted(autorisees - noms.keys()):
            connu = annuaire.trouver(instance_id)
            noms[instance_id] = connu.nom if connu else instance_id
        return [
            {"instance_id": i, "nom": nom, "autorise": i in autorisees}
            for i, nom in noms.items()
        ]

    @app.get("/v1/moi/amusant", dependencies=A_JOUR)
    def mon_mode_amusant(compte: Joueur) -> dict[str, object]:
        depot = selfies.selfie(compte.compte_id)
        autorisees = selfies.autorisees(compte.compte_id)
        return {
            "date_naissance": compte.naissance and compte.naissance.isoformat(),
            "majeur": majeur(compte.naissance, date.today()),
            "consentement": CONSENTEMENT,
            "selfie": depot
            and {"depose_le": _date(depot[0]), "efface_le": _date(depot[1])},
            "portraits": [
                {k: p[k] for k in ("personnage", "etat", "sha256")}
                for p in selfies.portraits(compte.compte_id)
            ],
            "serveurs": serveurs_du_joueur(compte, autorisees),
        }

    @app.put("/v1/moi/date-naissance", status_code=204, dependencies=A_JOUR)
    def declarer_naissance(demande: DemandeNaissance, compte: Joueur) -> None:
        naissance = _jour(demande.date_naissance)
        assert naissance is not None
        try:
            nouvelle = comptes.declarer_naissance(compte.compte_id, naissance)
        except ErreurCompte as erreur:
            raise Refus(409, "compte_refuse", str(erreur)) from None
        if not nouvelle:
            raise Refus(
                409,
                "compte_refuse",
                "La date est déjà enregistrée : voyez l'administrateur.",
            )

    # La photo est le corps de la demande ; elle est lue par morceaux, bornée.
    @app.put("/v1/moi/selfie", status_code=204, dependencies=A_JOUR)
    async def deposer_selfie(
        request: Request, compte: Adulte, consentement: int = 0
    ) -> None:
        if not limite_selfies.autoriser(compte.compte_id):
            raise Refus(429, "trop_de_demandes", "Trop d'envois, patientez.")
        octets = bytearray()
        async for morceau in request.stream():
            octets += morceau
            if len(octets) > SELFIE_OCTETS_MAX:
                raise Refus(413, "photo_refusee", "Photo trop lourde (12 Mo au plus).")
        try:
            await run_in_threadpool(
                selfies.deposer, compte.compte_id, bytes(octets), consentement
            )
        except ErreurSelfie as erreur:
            raise Refus(422, "photo_refusee", str(erreur)) from None
        logger.info("Selfie déposé par %s", compte.identifiant)

    # Aussi pour un compte devenu mineur après correction : effacer reste permis.
    @app.delete("/v1/moi/selfie", status_code=204, dependencies=A_JOUR)
    def effacer_selfie(compte: Joueur) -> None:
        selfies.effacer(compte.compte_id)
        logger.info("Selfie et portraits effacés : %s", compte.identifiant)

    @app.get("/v1/moi/portraits/{empreinte}", dependencies=A_JOUR)
    def mon_portrait(
        empreinte: Annotated[str, Path(pattern=EMPREINTE)], compte: Joueur
    ) -> FileResponse:
        chemin = selfies.image(compte.compte_id, empreinte)
        if chemin is None:
            raise Refus(404, "fichier_inconnu", "Fichier absent.")
        return _image(chemin)

    @app.post("/v1/moi/portraits/{personnage}", status_code=204, dependencies=A_JOUR)
    def repondre(personnage: Personnage, demande: Reponse, compte: Adulte) -> None:
        try:
            selfies.repondre(
                compte.compte_id, personnage, demande.sha256, demande.accepte
            )
        except ErreurSelfie as erreur:
            raise Refus(409, "proposition_absente", str(erreur)) from None

    @app.put(
        "/v1/moi/serveurs/{instance_id}/portraits",
        status_code=204,
        dependencies=A_JOUR,
    )
    def autoriser_portraits(
        instance_id: Identifiant, demande: Autorisation, compte: Joueur
    ) -> None:
        # Retirer son accord reste possible quel que soit l'état du serveur.
        if demande.autorise:
            if not majeur(compte.naissance, date.today()):
                raise Refus(403, "selfie_reserve_aux_majeurs", "Réservé aux majeurs.")
            if instance_id not in {s.instance_id for s in serveurs_amusants(compte)}:
                raise Refus(404, "instance_inconnue", "Ce serveur de jeu est inconnu.")
        selfies.autoriser(instance_id, compte.compte_id, demande.autorise)

    @app.post("/v1/tickets", dependencies=A_JOUR)
    def tickets(
        demande: DemandeTicket, compte: Facultatif, adresse: Adresse
    ) -> dict[str, object]:
        instance = annuaire.trouver(demande.instance_id)
        if instance is None:
            raise Refus(404, "instance_inconnue", "Ce serveur de jeu est inconnu.")
        if compte is None:
            if not instance.invites_acceptes:
                raise Refus(403, "invites_refuses", "Ce serveur refuse les invités.")
            if not limite_invites.autoriser(adresse):
                raise Refus(429, "trop_de_demandes", "Trop de demandes, patientez.")
            ticket, expire_a = emetteur.invite(instance.instance_id)
        else:
            if not autorise(instance, compte):
                raise Refus(
                    403, "instance_non_autorisee", "Ce serveur ne vous est pas ouvert."
                )
            # La trace d'abord : un ticket délivré est toujours connu du journal.
            journal.tracer_ticket(compte.compte_id, instance.instance_id)
            ticket, expire_a = emetteur.compte(
                instance.instance_id, compte.compte_id, compte.pseudo
            )
        logger.info(
            "Ticket %s pour %s (%s)",
            "invité" if compte is None else f"de {compte.identifiant}",
            instance.instance_id,
            adresse,
        )
        return {
            "ticket": ticket,
            "expire_le": _date(expire_a),
            "adresses": instance.adresses,
            # Le client refuse un serveur de jeu plus ancien.
            "version_min_serveur": versions.serveur_jeu_min,
        }

    return app
