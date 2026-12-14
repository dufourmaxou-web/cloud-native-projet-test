"""Service notifications : réagit aux événements publiés par le service emprunts.

Communication par une liste d'événements Redis (modèle : charroux/NoSQL, demos/redis-list-spring
et charroux/EventDrivenArchitecture, module 02 "Redis Lists") :

    emprunts  --RPUSH-->  [bibliotheque:v1:emprunt-events]  --BLMOVE-->  notifications

Les deux services ne s'appellent jamais directement : si notifications est arrêté,
les événements attendent dans la liste et sont traités à son redémarrage.
"""
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import date

import redis
from fastapi import FastAPI, HTTPException

REDIS_HOST = os.getenv("REDIS_HOST", "redis.default.svc.cluster.local")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

# --- Les clés Redis ---
FILE_EVENEMENTS = "bibliotheque:v1:emprunt-events"        # écrite par emprunts (liste "ready")
FILE_EN_COURS = "notifications:v1:processing"              # événement en cours de traitement
EVENEMENTS_TRAITES = "notifications:v1:evenements-traites" # ensemble des eventId déjà traités
JOURNAL = "notifications:v1:journal"                       # les notifications produites (vue locale)
COMPTEURS = "notifications:v1:compteurs"                   # nombre d'événements reçus par type
TAILLE_MAX_JOURNAL = 1000

redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)
log = logging.getLogger("uvicorn.error")


# --- Transformer un événement en notification ---
def en_francais(texte_date: str) -> str:
    return date.fromisoformat(texte_date).strftime("%d/%m/%Y")


def creer_notification(evenement: dict) -> dict | None:
    """Règles métier : quel message et quel niveau pour chaque type d'événement."""
    qui, titre = evenement["utilisateurNom"], evenement["livreTitre"]
    type_evenement = evenement["eventType"]

    if type_evenement == "EmpruntCree":
        niveau = "info"
        message = f"{qui} a emprunté « {titre} ». À rendre avant le {en_francais(evenement['dateRetourPrevue'])}."
    elif type_evenement == "LivreRendu":
        retard = evenement["joursDeRetard"]
        if retard > 0:
            niveau = "alerte"
            message = f"{qui} a rendu « {titre} » avec {retard} jour(s) de retard."
        else:
            niveau = "info"
            message = f"{qui} a rendu « {titre} » à temps."
    elif type_evenement == "EmpruntRefuse":
        niveau = "alerte"
        message = f"Emprunt de « {titre} » refusé pour {qui} : {evenement['motif']}."
    else:
        return None  # type inconnu (version future d'emprunts) : ignoré

    return {
        "eventId": evenement["eventId"],
        "eventType": type_evenement,
        "niveau": niveau,
        "utilisateur_id": evenement["utilisateurId"],
        "message": message,
        "date": evenement["occurredAt"],
    }


def traiter(texte: str):
    """Traite un événement. Peut être appelé deux fois avec le même : le résultat ne change pas."""
    try:
        evenement = json.loads(texte)
        event_id = evenement["eventId"]
    except (json.JSONDecodeError, KeyError):
        log.error("Événement invalide retiré de la liste : %s", texte)
        return

    # Idempotence : SADD renvoie 0 si l'eventId était déjà connu -> doublon, on l'ignore
    if redis_client.sadd(EVENEMENTS_TRAITES, event_id) == 0:
        log.info("Doublon ignoré : %s", event_id)
        return

    redis_client.hincrby(COMPTEURS, evenement.get("eventType", "inconnu"), 1)
    notification = creer_notification(evenement)
    if notification is not None:
        redis_client.lpush(JOURNAL, json.dumps(notification, ensure_ascii=False))
        redis_client.ltrim(JOURNAL, 0, TAILLE_MAX_JOURNAL - 1)
        log.info("Notification : %s", notification["message"])


# --- Le consommateur, qui tourne en continu à côté de l'API ---
def consommer(arret: threading.Event):
    # Au démarrage : un événement resté dans "processing" (arrêt brutal pendant son traitement)
    # est remis dans la file pour ne pas être perdu.
    while True:
        try:
            while redis_client.lmove(FILE_EN_COURS, FILE_EVENEMENTS, "RIGHT", "LEFT"):
                log.info("Événement non terminé remis dans la file")
            break
        except redis.RedisError:
            log.warning("Redis pas encore prêt, nouvel essai dans 2 s...")
            if arret.wait(2):
                return

    while not arret.is_set():
        try:
            # Attend un événement (au plus 1 s) et le déplace dans la liste "processing" :
            # il n'est retiré définitivement qu'une fois traité.
            texte = redis_client.blmove(FILE_EVENEMENTS, FILE_EN_COURS, 1, "LEFT", "RIGHT")
            if texte is None:
                continue
            traiter(texte)
            redis_client.lrem(FILE_EN_COURS, 1, texte)
        except redis.RedisError as erreur:
            log.warning("Redis indisponible (%s), nouvel essai dans 2 s", erreur)
            time.sleep(2)


@asynccontextmanager
async def demarrage(app):
    arret = threading.Event()
    consommateur = threading.Thread(target=consommer, args=(arret,), daemon=True)
    consommateur.start()
    yield
    arret.set()
    consommateur.join(timeout=3)


app = FastAPI(title="Service notifications", lifespan=demarrage)


# --- Les routes ---
@app.get("/health")
def sante():
    try:
        redis_client.ping()
    except redis.RedisError:
        raise HTTPException(status_code=503, detail="Redis injoignable")
    return {"status": "ok"}


@app.get("/notifications")
def liste_des_notifications(utilisateur_id: int | None = None, niveau: str | None = None, limite: int = 50):
    # La plus récente en premier ; ?utilisateur_id=3 ; ?niveau=alerte
    try:
        notifications = [json.loads(n) for n in redis_client.lrange(JOURNAL, 0, -1)]
    except redis.RedisError:
        raise HTTPException(status_code=503, detail="Redis injoignable")
    if utilisateur_id is not None:
        notifications = [n for n in notifications if n["utilisateur_id"] == utilisateur_id]
    if niveau is not None:
        notifications = [n for n in notifications if n["niveau"] == niveau]
    return notifications[:limite]


@app.get("/notifications/compteurs")
def compteurs():
    # Combien d'événements de chaque type ont été reçus, et combien attendent encore
    try:
        return {
            "evenements_recus": {k: int(v) for k, v in redis_client.hgetall(COMPTEURS).items()},
            "evenements_en_attente": redis_client.llen(FILE_EVENEMENTS),
        }
    except redis.RedisError:
        raise HTTPException(status_code=503, detail="Redis injoignable")
