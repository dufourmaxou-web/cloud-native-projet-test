import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone

import redis

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import (Column, Date, ForeignKey, Integer, MetaData, String, Table,
                        create_engine, func, insert, select, update)
from sqlalchemy.exc import OperationalError

DUREE_EMPRUNT_JOURS = 14  # un livre doit être rendu 14 jours après l'emprunt

# --- Connexion à la base MySQL ---
# La configuration vient des variables d'environnement (données par Kubernetes),
# le mot de passe vient d'un Secret Kubernetes : rien n'est écrit en dur dans le code.
DB_HOST = os.getenv("DB_HOST", "mysql.default.svc.cluster.local")
DB_NAME = os.getenv("DB_NAME", "bibliotheque")
DB_USER = os.getenv("DB_USER", "bibliotheque")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DATABASE_URL = os.getenv(
    "DATABASE_URL", f"mysql+pymysql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:3306/{DB_NAME}"
)
engine = create_engine(DATABASE_URL, pool_pre_ping=True)

# --- Connexion à Redis : la liste d'événements partagée avec le service notifications ---
# Modèle : charroux/NoSQL (demos/redis-list-spring) — le producteur ajoute en fin de liste (RPUSH)
REDIS_HOST = os.getenv("REDIS_HOST", "redis.default.svc.cluster.local")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
FILE_EVENEMENTS = "bibliotheque:v1:emprunt-events"
redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True, socket_timeout=2)
log = logging.getLogger("uvicorn.error")


def publier_evenement(type_evenement: str, **donnees):
    """Publie un événement métier (un fait qui s'est produit) dans la liste Redis.

    Si Redis est indisponible, l'emprunt reste valide (il est déjà enregistré dans MySQL) :
    on l'indique dans les logs, mais l'événement est perdu (limite connue, voir README).
    """
    evenement = {
        "eventId": str(uuid.uuid4()),            # identifiant unique : permet d'ignorer les doublons
        "eventType": type_evenement,
        "eventVersion": 1,
        "occurredAt": datetime.now(timezone.utc).isoformat(),
        **donnees,
    }
    try:
        taille = redis_client.rpush(FILE_EVENEMENTS, json.dumps(evenement, default=str, ensure_ascii=False))
        log.info("Événement %s publié (%s en attente)", type_evenement, taille)
    except redis.RedisError as erreur:
        log.warning("Événement %s non publié, Redis indisponible : %s", type_evenement, erreur)

# --- Les tables ---
metadata = MetaData()

livres = Table(
    "livres", metadata,
    Column("id", Integer, primary_key=True),
    Column("titre", String(200), nullable=False),
    Column("auteur", String(200), nullable=False),
    Column("genre", String(100), nullable=False),
    Column("exemplaires_total", Integer, nullable=False),
)

utilisateurs = Table(
    "utilisateurs", metadata,
    Column("id", Integer, primary_key=True),
    Column("nom", String(100), nullable=False),
    Column("prenom", String(100), nullable=False),
    Column("quota_max", Integer, nullable=False),
)

emprunts = Table(
    "emprunts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("utilisateur_id", Integer, ForeignKey("utilisateurs.id"), nullable=False),
    Column("livre_id", Integer, ForeignKey("livres.id"), nullable=False),
    Column("date_emprunt", Date, nullable=False),
    Column("date_retour_prevue", Date, nullable=False),
    Column("date_retour", Date, nullable=True),  # vide tant que le livre n'est pas rendu
)


def preparer_base():
    """Crée les tables si besoin et ajoute des données d'exemple si la base est vide."""
    # MySQL peut démarrer plus lentement que ce service : on réessaie pendant 60 s
    for _ in range(30):
        try:
            metadata.create_all(engine)
            break
        except OperationalError:
            print("Base de données pas encore prête, nouvel essai dans 2 s...")
            time.sleep(2)
    else:
        raise RuntimeError("Impossible de joindre la base de données")

    with engine.begin() as conn:
        if conn.execute(select(func.count()).select_from(livres)).scalar() > 0:
            return
        conn.execute(insert(livres), [
            {"id": 1, "titre": "Le Petit Prince", "auteur": "Antoine de Saint-Exupéry", "genre": "Conte", "exemplaires_total": 3},
            {"id": 2, "titre": "L'Étranger", "auteur": "Albert Camus", "genre": "Roman", "exemplaires_total": 2},
            {"id": 3, "titre": "Dune", "auteur": "Frank Herbert", "genre": "Science-fiction", "exemplaires_total": 1},
            {"id": 4, "titre": "Les Misérables", "auteur": "Victor Hugo", "genre": "Roman", "exemplaires_total": 2},
            {"id": 5, "titre": "Fondation", "auteur": "Isaac Asimov", "genre": "Science-fiction", "exemplaires_total": 2},
        ])
        conn.execute(insert(utilisateurs), [
            {"id": 1, "nom": "Martin", "prenom": "Léa", "quota_max": 3},
            {"id": 2, "nom": "Bernard", "prenom": "Hugo", "quota_max": 1},
            {"id": 3, "nom": "Petit", "prenom": "Inès", "quota_max": 5},
        ])
        # Quelques emprunts passés, pour que les statistiques aient des données dès le départ
        aujourd_hui = date.today()
        historique = [
            (1, 2, 40, 30), (3, 2, 35, 20), (1, 1, 30, 25), (3, 5, 25, None),  # Inès : en retard
            (1, 4, 10, None), (3, 1, 5, None), (2, 2, 3, None),
        ]
        conn.execute(insert(emprunts), [
            {
                "utilisateur_id": u, "livre_id": l,
                "date_emprunt": aujourd_hui - timedelta(days=il_y_a),
                "date_retour_prevue": aujourd_hui - timedelta(days=il_y_a) + timedelta(days=DUREE_EMPRUNT_JOURS),
                "date_retour": None if rendu_il_y_a is None else aujourd_hui - timedelta(days=rendu_il_y_a),
            }
            for u, l, il_y_a, rendu_il_y_a in historique
        ])


@asynccontextmanager
async def demarrage(app):
    # Exécuté une fois, au démarrage du service
    preparer_base()
    yield


app = FastAPI(title="Service emprunts", lifespan=demarrage)


# --- Ce que le client envoie pour emprunter ---
class DemandeEmprunt(BaseModel):
    utilisateur_id: int
    livre_id: int


def ligne_en_dict(ligne):
    return dict(ligne._mapping)


# --- Santé du service (utilisée par Kubernetes : livenessProbe / readinessProbe) ---
@app.get("/health")
def sante():
    with engine.connect() as conn:
        conn.execute(select(1))  # vérifie aussi que la base répond
    return {"status": "ok"}


# --- Les routes de consultation ---
@app.get("/livres")
def liste_des_livres():
    # Pour chaque livre : combien d'exemplaires sont empruntés en ce moment, combien restent
    en_cours = (
        select(emprunts.c.livre_id, func.count().label("empruntes"))
        .where(emprunts.c.date_retour.is_(None))
        .group_by(emprunts.c.livre_id)
        .subquery()
    )
    requete = (
        select(livres, func.coalesce(en_cours.c.empruntes, 0).label("empruntes"))
        .outerjoin(en_cours, livres.c.id == en_cours.c.livre_id)
        .order_by(livres.c.id)
    )
    with engine.connect() as conn:
        resultat = [ligne_en_dict(l) for l in conn.execute(requete)]
    for livre in resultat:
        livre["disponibles"] = livre["exemplaires_total"] - livre["empruntes"]
    return resultat


@app.get("/utilisateurs")
def liste_des_utilisateurs():
    with engine.connect() as conn:
        return [ligne_en_dict(l) for l in conn.execute(select(utilisateurs).order_by(utilisateurs.c.id))]


@app.get("/emprunts")
def liste_des_emprunts(utilisateur_id: int | None = None, en_cours: bool | None = None):
    # ?utilisateur_id=1 : les emprunts d'un adhérent ; ?en_cours=true : seulement ceux pas encore rendus
    requete = select(emprunts).order_by(emprunts.c.id)
    if utilisateur_id is not None:
        requete = requete.where(emprunts.c.utilisateur_id == utilisateur_id)
    if en_cours is True:
        requete = requete.where(emprunts.c.date_retour.is_(None))
    if en_cours is False:
        requete = requete.where(emprunts.c.date_retour.is_not(None))
    with engine.connect() as conn:
        return [ligne_en_dict(l) for l in conn.execute(requete)]


@app.get("/emprunts/en-retard")
def emprunts_en_retard():
    # Pas encore rendus et date de retour dépassée
    requete = (
        select(emprunts, livres.c.titre, utilisateurs.c.nom, utilisateurs.c.prenom)
        .join(livres, emprunts.c.livre_id == livres.c.id)
        .join(utilisateurs, emprunts.c.utilisateur_id == utilisateurs.c.id)
        .where(emprunts.c.date_retour.is_(None), emprunts.c.date_retour_prevue < date.today())
    )
    with engine.connect() as conn:
        resultat = [ligne_en_dict(l) for l in conn.execute(requete)]
    for e in resultat:
        e["jours_de_retard"] = (date.today() - e["date_retour_prevue"]).days
    return resultat


@app.get("/emprunts/{emprunt_id}")
def un_emprunt(emprunt_id: int):
    with engine.connect() as conn:
        ligne = conn.execute(select(emprunts).where(emprunts.c.id == emprunt_id)).first()
    if ligne is None:
        raise HTTPException(status_code=404, detail="Emprunt inconnu")
    return ligne_en_dict(ligne)


# --- Les routes qui appliquent les règles de la bibliothèque ---
@app.post("/emprunts", status_code=201)
def emprunter(demande: DemandeEmprunt):
    # Tout se passe dans une seule transaction : soit tout réussit, soit rien n'est enregistré
    with engine.begin() as conn:
        # 1. L'adhérent existe-t-il ?
        utilisateur = conn.execute(
            select(utilisateurs).where(utilisateurs.c.id == demande.utilisateur_id)
        ).first()
        if utilisateur is None:
            raise HTTPException(status_code=404, detail="Utilisateur inconnu")

        # 2. Le livre existe-t-il ? "FOR UPDATE" verrouille la ligne du livre :
        #    deux personnes ne peuvent pas emprunter le dernier exemplaire en même temps.
        livre = conn.execute(
            select(livres).where(livres.c.id == demande.livre_id).with_for_update()
        ).first()
        if livre is None:
            raise HTTPException(status_code=404, detail="Livre inconnu")

        # 3. A-t-il encore le droit d'emprunter ? (quota)
        nb_en_cours = conn.execute(
            select(func.count()).select_from(emprunts).where(
                emprunts.c.utilisateur_id == demande.utilisateur_id, emprunts.c.date_retour.is_(None)
            )
        ).scalar()
        if nb_en_cours >= utilisateur.quota_max:
            refuser(utilisateur, livre, "quota d'emprunts atteint")
            raise HTTPException(status_code=409, detail="Quota d'emprunts atteint")

        # 4. Reste-t-il un exemplaire ?
        nb_empruntes = conn.execute(
            select(func.count()).select_from(emprunts).where(
                emprunts.c.livre_id == demande.livre_id, emprunts.c.date_retour.is_(None)
            )
        ).scalar()
        if nb_empruntes >= livre.exemplaires_total:
            refuser(utilisateur, livre, "aucun exemplaire disponible")
            raise HTTPException(status_code=409, detail="Aucun exemplaire disponible")

        # 5. On enregistre l'emprunt
        aujourd_hui = date.today()
        nouvel_id = conn.execute(insert(emprunts).values(
            utilisateur_id=demande.utilisateur_id,
            livre_id=demande.livre_id,
            date_emprunt=aujourd_hui,
            date_retour_prevue=aujourd_hui + timedelta(days=DUREE_EMPRUNT_JOURS),
        )).inserted_primary_key[0]
        emprunt = ligne_en_dict(conn.execute(select(emprunts).where(emprunts.c.id == nouvel_id)).first())

    # 6. La transaction est validée : on publie le fait "un emprunt a été créé"
    publier_evenement(
        "EmpruntCree",
        empruntId=emprunt["id"],
        utilisateurId=utilisateur.id, utilisateurNom=f"{utilisateur.prenom} {utilisateur.nom}",
        livreId=livre.id, livreTitre=livre.titre,
        dateRetourPrevue=emprunt["date_retour_prevue"],
    )
    return emprunt


def refuser(utilisateur, livre, motif: str):
    publier_evenement(
        "EmpruntRefuse",
        utilisateurId=utilisateur.id, utilisateurNom=f"{utilisateur.prenom} {utilisateur.nom}",
        livreId=livre.id, livreTitre=livre.titre,
        motif=motif,
    )


@app.post("/emprunts/{emprunt_id}/rendre")
def rendre(emprunt_id: int):
    with engine.begin() as conn:
        emprunt = conn.execute(select(emprunts).where(emprunts.c.id == emprunt_id)).first()
        if emprunt is None:
            raise HTTPException(status_code=404, detail="Emprunt inconnu")
        if emprunt.date_retour is not None:
            raise HTTPException(status_code=409, detail="Livre déjà rendu")
        conn.execute(update(emprunts).where(emprunts.c.id == emprunt_id).values(date_retour=date.today()))
        resultat = ligne_en_dict(conn.execute(select(emprunts).where(emprunts.c.id == emprunt_id)).first())
        utilisateur = conn.execute(select(utilisateurs).where(utilisateurs.c.id == emprunt.utilisateur_id)).first()
        livre = conn.execute(select(livres).where(livres.c.id == emprunt.livre_id)).first()

    # La transaction est validée : on publie le fait "un livre a été rendu"
    publier_evenement(
        "LivreRendu",
        empruntId=emprunt_id,
        utilisateurId=utilisateur.id, utilisateurNom=f"{utilisateur.prenom} {utilisateur.nom}",
        livreId=livre.id, livreTitre=livre.titre,
        dateRetourPrevue=resultat["date_retour_prevue"], dateRetour=resultat["date_retour"],
        joursDeRetard=max(0, (resultat["date_retour"] - resultat["date_retour_prevue"]).days),
    )
    return resultat
