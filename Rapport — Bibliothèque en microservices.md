# Rapport — Bibliothèque en microservices

Dec 26, 2026 · @MD

## Introduction

Nous avons réalisé une petite bibliothèque en microservices : on emprunte et on rend des livres, et on calcule des statistiques sur l’activité. Les services sont écrits en Python, conteneurisés avec Docker, publiés sur Docker Hub et déployés sur Kubernetes (minikube), avec une base MySQL sur un volume persistant.

- **Binôme** : Abinaya Subramaniam, Maxence Dufour (Master 1 MLSD, Université Paris Cité)
- **Code** : [github.com/dufourmaxou-web/cloud-native-projet-test](https://github.com/dufourmaxou-web/cloud-native-projet-test)
- **Images Docker** : [emprunts-service](https://hub.docker.com/r/max12344985/emprunts-service) et [statistiques-service](https://hub.docker.com/r/max12344985/statistiques-service)
- **Technologies** : Python (FastAPI, SQLAlchemy), REST, MySQL, Docker, Docker Hub, Kubernetes (minikube), Ingress NGINX, Istio

## Architecture

Deux microservices et une base MySQL tournent dans un cluster Kubernetes ; une passerelle unique les expose au client.

![Diagram: Seul emprunts accède à MySQL ; statistiques passe par lui en REST (architecture · 2 microservices, MySQL, volume, passerelle)](images/chart-69ccb6245ac7f9a5.png)

+ Cluster Kubernetes (minikube)
  + Passerelle · Ingress ou Istio
  + emprunts (highlighted) · règles d'emprunt · 2 pods
  + statistiques · calculs en mémoire · 1 pod
  + MySQL · livres, utilisateurs · et emprunts
  + Volume 1 Gi · PV + PVC (Bound)
+ Client
+ Client → Passerelle
+ Passerelle → emprunts
+ Passerelle → statistiques
+ statistiques → emprunts: REST
+ emprunts → MySQL: SQL
+ MySQL → Volume 1 Gi: données

La passerelle envoie `/statistiques` vers `statistiques` et le reste vers `emprunts`. Seul `emprunts` lit et écrit dans MySQL, dont les données sont sur un volume persistant ; `statistiques` lui demande les données par REST.

## Les microservices

Chaque service a une logique propre : `emprunts` applique les règles de la bibliothèque, `statistiques` calcule des indicateurs. Un service qui ne ferait que lire et écrire une table ne serait pas un vrai microservice : les livres et les adhérents sont donc de simples tables MySQL.

### `emprunts` : les règles d’emprunt

| Méthode | Route | Rôle |
| --- | --- | --- |
| GET | `/livres` | catalogue, avec exemplaires empruntés et disponibles |
| GET | `/utilisateurs` | adhérents et quota |
| GET | `/emprunts` | liste des emprunts (filtres `?utilisateur_id=`, `?en_cours=true`) |
| GET | `/emprunts/en-retard` | emprunts non rendus après 14 jours |
| POST | `/emprunts` | emprunter un livre |
| POST | `/emprunts/{id}/rendre` | rendre un livre |

Pour un emprunt, le service vérifie dans l’ordre : l’adhérent existe, le livre existe, le quota de l’adhérent n’est pas atteint, il reste un exemplaire. Une règle non respectée renvoie une erreur 404 (inconnu) ou 409 (refusé). Au premier démarrage, il crée les tables et ajoute un jeu de démonstration : 5 livres, 3 adhérents fictifs, 7 emprunts passés.

### `statistiques` : les calculs, en mémoire

| Route | Calcul |
| --- | --- |
| `/statistiques` | vue d’ensemble : emprunts en cours, en retard, taux d’occupation |
| `/statistiques/livres-populaires` | livres les plus empruntés |
| `/statistiques/genres` | emprunts par genre et part en % |
| `/statistiques/utilisateurs-actifs` | emprunts par adhérent et % de quota utilisé |
| `/statistiques/retards` | durée moyenne d’un emprunt, taux de retard |

`statistiques` ne stocke rien : à chaque appel, il demande les données à `emprunts` par REST, puis calcule en mémoire. Chaque service a aussi une page de documentation interactive (`/docs`) et une route de santé (`/health`).

## Docker

Chaque microservice a son propre Dockerfile et sa propre image, publiée sur Docker Hub sous le compte `max12344985`. Les deux images ont été construites et publiées le 15/12.

Le Dockerfile part de l’image officielle `python:3.12-slim`, installe les bibliothèques de `requirements.txt`, copie le code, puis lance le serveur :

```
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

Commandes utilisées :

```
docker build -t max12344985/emprunts-service:1 emprunts
docker build -t max12344985/statistiques-service:1 statistiques
docker push max12344985/emprunts-service:1
docker push max12344985/statistiques-service:1
```

| Image | Taille | Lien |
| --- | --- | --- |
| `max12344985/emprunts-service:1` | 68 Mo | [Docker Hub](https://hub.docker.com/r/max12344985/emprunts-service) |
| `max12344985/statistiques-service:1` | 53 Mo | [Docker Hub](https://hub.docker.com/r/max12344985/statistiques-service) |

**\[Capture : Docker Desktop → Images → My Hub, avec emprunts-service et statistiques-service\]**

**\[Capture : résultat de `docker images` avec les deux images\]**

## Kubernetes

Le projet tourne sur minikube : 4 pods en `Running`, dont MySQL avec ses données sur un volume persistant de 1 Gi. Chaque fichier Kubernetes suit un exemple du cours.

| Composant | Fichier | Objets Kubernetes | Exemple du cours |
| --- | --- | --- | --- |
| MySQL | `k8s/mysql/` | Secret, PersistentVolume + PersistentVolumeClaim, Deployment, Service ClusterIP | `charroux/noops/mysql`, `charroux/kubernetes-volumes` |
| `emprunts` | `k8s/emprunts.yaml` | Deployment (2 pods) + Service NodePort 31280 | `charroux/CodingWithKubernetes` |
| `statistiques` | `k8s/statistiques.yaml` | Deployment (1 pod) + Service NodePort 31282 | `charroux/CodingWithKubernetes` |
| passerelle | `k8s/ingress.yaml`, `k8s/istio.yaml` | Ingress NGINX, ou Gateway Istio | `charroux/kubernetes-minikube`, `charroux/servicemesh-kubernetes` |

Ordre de déploiement : MySQL d’abord, car `emprunts` en a besoin pour démarrer.

```
minikube start
kubectl apply -f k8s/mysql/mysql-secret.yaml
kubectl apply -f k8s/mysql/mysql-storage.yaml
kubectl apply -f k8s/mysql/mysql-deployment.yaml
kubectl apply -f k8s/mysql/mysql-serviceClusterIp.yaml
kubectl apply -f k8s/emprunts.yaml
kubectl apply -f k8s/statistiques.yaml
```

Le volume repose sur deux objets : le PersistentVolume `mysql-pv-volume` (le disque, 1 Gi) et le PersistentVolumeClaim `mysql-pv-claim` (la demande faite pour MySQL). Le statut `Bound` montre que Kubernetes les a reliés. MySQL range ses tables dans `/var/lib/mysql`, branché sur ce volume : les données survivent au redémarrage du pod.

**\[Capture : `kubectl get pods`, avec les 4 pods en Running\]**

**\[Capture : `kubectl get pv` et `kubectl get pvc`, avec le statut Bound\]**

**\[Capture : `kubectl get services` et `kubectl get deployments`\]**

## Tests

Les services se testent depuis le navigateur, par l’adresse que donne minikube et la documentation interactive `/docs` générée par FastAPI.

```
minikube service emprunts-service --url
minikube service statistiques-service --url
```

| Test | Requête | Résultat attendu |
| --- | --- | --- |
| Catalogue | `GET /livres` | les 5 livres, avec leurs exemplaires disponibles |
| Emprunt accepté | `POST /emprunts` avec `{"utilisateur_id": 1, "livre_id": 3}` | 201 : l’emprunt est enregistré, à rendre sous 14 jours |
| Livre épuisé | le même livre pour un autre adhérent | 409 : « Aucun exemplaire disponible » |
| Quota atteint | `POST /emprunts` avec `{"utilisateur_id": 2, "livre_id": 1}` | 409 : « Quota d’emprunts atteint » |
| Retards | `GET /emprunts/en-retard` | l’emprunt de « Fondation » par Inès Petit |
| Statistiques | `GET /statistiques` sur le service `statistiques` | la vue d’ensemble, calculée à partir d’`emprunts` |

Le dernier test montre que les deux services communiquent dans Kubernetes : `statistiques` joint `emprunts` à l’adresse `emprunts-service.default.svc.cluster.local`.

**\[Capture : la page `/docs` du service emprunts\]**

**\[Capture : `GET /livres`\]**

**\[Capture : un emprunt accepté (201) et un emprunt refusé (409)\]**

**\[Capture : `/statistiques`\]**

## Choix de conception et difficultés

### Choix de conception

- **Chaque microservice gère ses propres données** (cours *Software Architecture*) : `statistiques` n’accède jamais à la base, il passe par l’API REST d’`emprunts`.
- **La configuration est dans l’environnement, pas dans le code** (principe des *twelve-factor apps*) : l’adresse de la base et celle d’`emprunts` sont des variables d’environnement données par Kubernetes.
- **Le mot de passe de la base est dans un Secret** Kubernetes, et MySQL n’est joignable que depuis l’intérieur du cluster (Service ClusterIP).
- **Un emprunt se fait dans une seule transaction**, qui verrouille la ligne du livre (`SELECT ... FOR UPDATE`) : deux personnes ne peuvent pas emprunter le dernier exemplaire en même temps (le « lockdown problem » du cours *Web Services*).
- **`emprunts` tourne sur 2 pods** : comme ses données sont dans MySQL et non dans le pod, plusieurs copies peuvent fonctionner en même temps.
- **Des sondes de santé** (readinessProbe, livenessProbe) appellent `/health` : un pod ne reçoit du trafic que s’il est prêt, et Kubernetes le redémarre s’il ne répond plus.

### Difficultés rencontrées

| Problème | Cause | Solution |
| --- | --- | --- |
| Publication refusée sur Docker Hub | nom d’image avec des majuscules (`MAX12344985/...`) | renommer l’image en minuscules avec `docker tag` |
| `docker build` en échec à l’étape `pip install` | version de bibliothèque inexistante (PyMySQL 2.2.8) | corrigée en 1.2.4 dans `requirements.txt` |
| `kubectl apply` ne trouvait pas les fichiers | PowerShell ouvert en administrateur démarre dans `C:\Windows\system32` | se placer d’abord dans le dossier du projet avec `cd` |
| Pod MySQL bloqué en `ContainerCreating` | image `mysql:8.4` volumineuse et connexion lente (13 minutes) | attendre, en suivant avec `kubectl get pods -w` |
| Premier découpage refusé | `livres` et `utilisateurs` ne faisaient que lire et écrire une table | les transformer en tables MySQL, et créer `statistiques`, qui calcule |

## Bilan et suite

Les paliers 10, 14 et 16 sont déployés et testés sur minikube ; la passerelle et la sécurité sont écrites mais pas encore déployées.

| Palier | Attendu par l’énoncé | État |
| --- | --- | --- |
| 10/20 | un service, image Docker, Docker Hub, Deployment, Service | fait |
| 12/20 | une passerelle (Ingress ou service mesh) | fichiers `ingress.yaml` et `istio.yaml` écrits, à déployer |
| 14/20 | un deuxième service qui communique en REST | fait : `statistiques` appelle `emprunts` |
| Étape 2026 | un troisième service par une liste d’événements Redis | service `notifications` codé, à déployer |
| 16/20 | une base de données | fait : MySQL sur un volume persistant |
| 18/20 | sécuriser le cluster | Secret, ClusterIP et mTLS Istio écrits ; RBAC à faire |
| 20/20 | déployer dans un cloud | à faire |
| Bonus | gRPC | à faire |

La suite prévue : déployer la passerelle, puis le service `notifications` avec Redis, puis la sécurité (RBAC, Istio).
