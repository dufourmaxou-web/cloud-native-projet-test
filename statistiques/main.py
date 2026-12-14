import os
from collections import Counter
from datetime import date

import httpx
from fastapi import FastAPI, HTTPException

app = FastAPI(title="Service statistiques")

# Adresse du service "emprunts", donnée par Kubernetes (variable d'environnement, pas dans le code).
# Format DNS Kubernetes : <service>.<namespace>.svc.cluster.local:<port>
EMPRUNTS_URL = os.getenv("EMPRUNTS_URL", "http://emprunts-service.default.svc.cluster.local:80")


def lire(chemin: str) -> list[dict]:
    """Demande des données au service "emprunts" (statistiques n'accède jamais à la base)."""
    try:
        reponse = httpx.get(f"{EMPRUNTS_URL}{chemin}", timeout=5)
        reponse.raise_for_status()
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="Service emprunts injoignable")
    return reponse.json()


def en_date(texte: str | None) -> date | None:
    return None if texte is None else date.fromisoformat(texte)


# --- Santé du service (utilisée par Kubernetes : livenessProbe / readinessProbe) ---
@app.get("/health")
def sante():
    return {"status": "ok"}


# --- Les calculs ---
@app.get("/statistiques")
def resume():
    """Vue d'ensemble de la bibliothèque."""
    livres = lire("/livres")
    emprunts = lire("/emprunts")
    en_cours = [e for e in emprunts if e["date_retour"] is None]
    en_retard = [e for e in en_cours if en_date(e["date_retour_prevue"]) < date.today()]
    total_exemplaires = sum(l["exemplaires_total"] for l in livres)
    return {
        "nombre_de_livres": len(livres),
        "nombre_d_exemplaires": total_exemplaires,
        "emprunts_total": len(emprunts),
        "emprunts_en_cours": len(en_cours),
        "emprunts_en_retard": len(en_retard),
        # part des exemplaires actuellement sortis de la bibliothèque
        "taux_d_occupation_pourcent": round(100 * len(en_cours) / total_exemplaires, 1) if total_exemplaires else 0,
    }


@app.get("/statistiques/livres-populaires")
def livres_populaires(top: int = 3):
    """Les livres les plus empruntés depuis le début."""
    titres = {l["id"]: l["titre"] for l in lire("/livres")}
    compteur = Counter(e["livre_id"] for e in lire("/emprunts"))
    return [
        {"livre_id": livre_id, "titre": titres.get(livre_id), "nombre_d_emprunts": n}
        for livre_id, n in compteur.most_common(top)
    ]


@app.get("/statistiques/genres")
def par_genre():
    """Nombre d'emprunts par genre et part de chaque genre (en %)."""
    genre_du_livre = {l["id"]: l["genre"] for l in lire("/livres")}
    emprunts = lire("/emprunts")
    compteur = Counter(genre_du_livre[e["livre_id"]] for e in emprunts)
    total = len(emprunts)
    return [
        {"genre": genre, "nombre_d_emprunts": n, "part_pourcent": round(100 * n / total, 1)}
        for genre, n in compteur.most_common()
    ]


@app.get("/statistiques/utilisateurs-actifs")
def utilisateurs_actifs():
    """Pour chaque adhérent : nombre d'emprunts, emprunts en cours, utilisation de son quota."""
    emprunts = lire("/emprunts")
    resultat = []
    for u in lire("/utilisateurs"):
        les_siens = [e for e in emprunts if e["utilisateur_id"] == u["id"]]
        en_cours = sum(1 for e in les_siens if e["date_retour"] is None)
        resultat.append({
            "utilisateur_id": u["id"],
            "nom": f'{u["prenom"]} {u["nom"]}',
            "emprunts_total": len(les_siens),
            "emprunts_en_cours": en_cours,
            "quota_utilise_pourcent": round(100 * en_cours / u["quota_max"], 1),
        })
    return sorted(resultat, key=lambda r: r["emprunts_total"], reverse=True)


@app.get("/statistiques/retards")
def retards():
    """Durée moyenne d'un emprunt et taux de livres rendus en retard."""
    rendus = [e for e in lire("/emprunts") if e["date_retour"] is not None]
    if not rendus:
        return {"emprunts_rendus": 0, "duree_moyenne_jours": None, "taux_de_retard_pourcent": None}
    durees = [(en_date(e["date_retour"]) - en_date(e["date_emprunt"])).days for e in rendus]
    rendus_en_retard = [e for e in rendus if en_date(e["date_retour"]) > en_date(e["date_retour_prevue"])]
    return {
        "emprunts_rendus": len(rendus),
        "duree_moyenne_jours": round(sum(durees) / len(durees), 1),
        "taux_de_retard_pourcent": round(100 * len(rendus_en_retard) / len(rendus), 1),
        "actuellement_en_retard": lire("/emprunts/en-retard"),
    }
