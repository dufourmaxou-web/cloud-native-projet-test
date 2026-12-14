# Bibliothèque en microservices

Projet du cours Cloud Integration / Cloud native (Master 1 MLSD, Université Paris Cité).
Deux microservices REST qui se parlent, une base MySQL et une passerelle Ingress,
le tout conteneurisé avec Docker et déployé avec Kubernetes (minikube).

Auteur(s) : Abinaya Subramaniam, Maxence Dufour

## 1. Objectif
Une petite bibliothèque : on emprunte et on rend des livres (`emprunts`),
et on calcule des statistiques sur l'activité de la bibliothèque (`statistiques`).

## 2. Architecture
```
                                          ┌──> emprunts      (règles : disponibilité, quota, retards)
Client ──> Ingress (bibliotheque.info) ───┤        │ lit / écrit
                                          │        ▼
                                          │     MySQL  (tables livres, utilisateurs, emprunts)
                                          │
                                          └──> statistiques  ──REST──> emprunts
                                               (calculs : livres populaires, genres, adhérents actifs, retards)
```
| Composant | Rôle | Kubernetes |
|---|---|---|
| `emprunts` | emprunter / rendre, vérifie stock et quota, détecte les retards | `k8s/emprunts.yaml` : Deployment (2 pods) + Service NodePort 31280 |
| `statistiques` | calcule des indicateurs à partir des données d'`emprunts` | `k8s/statistiques.yaml` : Deployment + Service NodePort 31282 |
| MySQL | stocke livres, utilisateurs et emprunts | `k8s/mysql/` : Secret, volume (PV + PVC), Deployment, Service ClusterIP |
| passerelle | une seule entrée : `/statistiques` → statistiques, le reste → emprunts | `k8s/ingress.yaml` (NGINX) ou `k8s/istio.yaml` (service mesh) |

Chaque fichier Kubernetes suit un exemple du cours : `charroux/noops/mysql` (MySQL), `charroux/kubernetes-volumes` (volume),
`charroux/CodingWithKubernetes` (deux services reliés), `charroux/kubernetes-minikube` (Ingress),
`charroux/servicemesh-kubernetes` et `charroux/rentalservice` (Istio).

Choix de conception :
- `statistiques` n'accède **jamais** à la base : il demande les données à `emprunts` par REST,
  à l'adresse DNS Kubernetes `emprunts-service.default.svc.cluster.local`, donnée en variable d'environnement.
  Chaque microservice gère ses propres données (cours *Software Architecture*).
- Le mot de passe de la base est dans un **Secret** Kubernetes, et la configuration dans des
  variables d'environnement (principe « store config in the environment » des *twelve-factor apps*).
- MySQL n'est joignable que depuis l'intérieur du cluster (Service **ClusterIP**).
- Les données de MySQL sont sur un **volume persistant** : elles survivent au redémarrage du pod.
- Un emprunt se fait dans **une seule transaction** et verrouille la ligne du livre (`SELECT ... FOR UPDATE`) :
  deux personnes ne peuvent pas emprunter le dernier exemplaire en même temps
  (le « lockdown problem » du cours *Web Services*).
- Les données étant dans MySQL, `emprunts` peut tourner avec **plusieurs pods** (scaling).
- Chaque service a une route `/health` utilisée par Kubernetes (**readinessProbe** et **livenessProbe**) :
  un pod ne reçoit du trafic que s'il est prêt, et il est redémarré s'il ne répond plus.

Technologies : Python (FastAPI, SQLAlchemy), REST, MySQL, Docker, Docker Hub, Kubernetes (minikube), Ingress NGINX.

## 3. Les deux microservices

### `emprunts`
| Méthode | Route | Rôle |
|---|---|---|
| GET | `/livres` | catalogue, avec exemplaires empruntés et disponibles |
| GET | `/utilisateurs` | adhérents et quota |
| GET | `/emprunts` (`?utilisateur_id=`, `?en_cours=true`) | liste des emprunts |
| GET | `/emprunts/en-retard` | emprunts non rendus après 14 jours |
| GET | `/emprunts/{id}` | un emprunt |
| POST | `/emprunts` `{"utilisateur_id": 1, "livre_id": 3}` | emprunter (404 si inconnu, 409 si quota atteint ou plus d'exemplaire) |
| POST | `/emprunts/{id}/rendre` | rendre (409 si déjà rendu) |

Au premier démarrage, il crée les tables et ajoute un jeu de données de démonstration
(5 livres, 3 adhérents fictifs, 7 emprunts passés), dans la fonction `preparer_base()`.

### `statistiques`
| Route | Calcul |
|---|---|
| `/statistiques` | vue d'ensemble : emprunts en cours, en retard, taux d'occupation |
| `/statistiques/livres-populaires?top=3` | livres les plus empruntés |
| `/statistiques/genres` | emprunts par genre et part en % |
| `/statistiques/utilisateurs-actifs` | emprunts par adhérent et % de quota utilisé |
| `/statistiques/retards` | durée moyenne d'emprunt, taux de retard, retards en cours |

Documentation interactive (Swagger) de chaque service : ajouter `/docs` à son adresse. Route de santé : `/health`.

## 4. Données
Tables MySQL `livres`, `utilisateurs` et `emprunts`. Le nombre d'exemplaires disponibles n'est pas stocké :
il est calculé (exemplaires total − emprunts non rendus).

## 5. Lancer le projet
Prérequis : Docker Desktop, minikube et kubectl. Toutes les commandes se tapent depuis le dossier du projet.

### Images Docker
```
docker build -t max12344985/emprunts-service:1 emprunts
docker build -t max12344985/statistiques-service:1 statistiques
docker push max12344985/emprunts-service:1
docker push max12344985/statistiques-service:1
```

### Déploiement sur minikube
Changer d'abord les mots de passe dans `k8s/mysql/mysql-secret.yaml`, puis :
```
minikube start
kubectl apply -f k8s/mysql/mysql-secret.yaml
kubectl apply -f k8s/mysql/mysql-storage.yaml
kubectl apply -f k8s/mysql/mysql-deployment.yaml
kubectl apply -f k8s/mysql/mysql-serviceClusterIp.yaml
kubectl apply -f k8s/emprunts.yaml
kubectl apply -f k8s/statistiques.yaml
```
Vérifier :
```
kubectl get secrets
kubectl get pv
kubectl get pvc
kubectl get deployments
kubectl get services
kubectl get pods
```
MySQL met environ 30 s à démarrer ; `emprunts` l'attend tout seul.
En cas de problème : `kubectl describe pod <nom-du-pod>` et `kubectl logs <nom-du-pod>`.

### Accès direct aux services (NodePort)
```
minikube service emprunts-service --url
minikube service statistiques-service --url
```
Ajouter `/docs` à l'adresse affichée. Sous Windows, chaque commande garde son terminal ouvert.

### Passerelle, solution 1 : Ingress NGINX
```
minikube addons enable ingress
kubectl apply -f k8s/ingress.yaml
minikube tunnel
```
Ajouter `127.0.0.1 bibliotheque.info` au fichier `hosts`
(Windows : `C:\Windows\System32\drivers\etc\hosts`, ouvert en administrateur ; Linux : utiliser l'adresse de `minikube ip`).
Puis : http://bibliotheque.info/livres (emprunts) et http://bibliotheque.info/statistiques (statistiques).

### Passerelle, solution 2 : service mesh Istio (gateway + mTLS)
Installer Istio (https://istio.io/latest/docs/setup/getting-started/), puis :
```
istioctl install --set profile=demo -y
kubectl label namespace default istio-injection=enabled
kubectl rollout restart deployment      # pour ajouter le proxy Istio à chaque pod
kubectl apply -f k8s/istio.yaml
kubectl -n istio-system port-forward deployment/istio-ingressgateway 31380:8080
```
Puis : http://localhost:31380/livres et http://localhost:31380/statistiques.
`k8s/istio.yaml` contient la Gateway, le routage, de nouveaux essais automatiques entre services
et le **chiffrement mTLS obligatoire** (PeerAuthentication STRICT).
Avec le mTLS strict, utiliser la passerelle Istio plutôt que l'Ingress NGINX (qui n'est pas dans le service mesh).

### Tout supprimer
```
kubectl delete -f k8s/ -R
```
Supprime aussi le volume de MySQL, donc les données.

## 6. Scaling et mises à jour
Comme les données sont dans MySQL et non dans le pod, `emprunts` peut tourner sur plusieurs pods
qui partagent la même base (2 pods par défaut) :
```
kubectl scale --replicas=3 deployment/emprunts-deployment
```
Mise à jour sans interruption vers une nouvelle version d'image, et retour en arrière :
```
kubectl set image deployment/emprunts-deployment emprunts-container=max12344985/emprunts-service:2
kubectl rollout status deployment/emprunts-deployment
kubectl rollout undo deployment/emprunts-deployment
```

## 7. Développement local, sans Kubernetes
Avec une base de test SQLite à la place de MySQL, dans deux terminaux :
```
cd emprunts
pip install -r requirements.txt
$env:DATABASE_URL="sqlite:///test.db"; uvicorn main:app --port 8000
```
```
cd statistiques
pip install -r requirements.txt
$env:EMPRUNTS_URL="http://localhost:8000"; uvicorn main:app --port 8001
```
(Mac / Linux : `DATABASE_URL=sqlite:///test.db uvicorn main:app --port 8000`, idem pour `EMPRUNTS_URL`.)

## 8. Feuille de route (barème de l'énoncé)
Remise : 27 décembre 2026. Cocher au fur et à mesure.

**Palier 10/20 — un service déployé**
- [x] Code des microservices `emprunts` et `statistiques`
- [x] Dockerfiles
- [ ] Images construites et testées (`docker build`) — section 5
- [ ] Images publiées sur Docker Hub (`docker push`) — section 5
- [ ] Deployments et Services Kubernetes appliqués sur minikube — section 5

**Palier 12/20 — passerelle**
- [x] Fichiers `k8s/ingress.yaml` (NGINX) et `k8s/istio.yaml` (Istio)
- [ ] Ingress activé et testé (http://bibliotheque.info) — section 5

**Palier 14/20 — deux services reliés**
- [x] `statistiques` appelle `emprunts` en REST
- [ ] Testé dans Kubernetes (`/statistiques` renvoie des chiffres)

**Palier 16/20 — base de données**
- [x] MySQL avec volume persistant et Secret (dossier `k8s/mysql/`)
- [ ] Testé dans Kubernetes : les données restent après `kubectl delete pod <pod-mysql>`

**Palier 18/20 — sécuriser le cluster**
- [x] Mot de passe dans un Secret, MySQL non exposé hors du cluster (ClusterIP)
- [x] Sondes de santé (readinessProbe, livenessProbe)
- [ ] RBAC Kubernetes
- [x] Fichier Istio avec chiffrement mTLS (`k8s/istio.yaml`)
- [ ] Istio installé et testé — section 5
- [ ] Docker Hub sécurisé (double authentification, jeton d'accès)

**Palier 20/20 — cloud**
- [ ] Déploiement dans un cloud (ex. Google Cloud / GKE)

**Bonus**
- [ ] gRPC entre `statistiques` et `emprunts`

**À rendre (par mail à l'enseignant)**
- [ ] Code sur GitHub (ce dépôt)
- [ ] Mini rapport avec captures d'écran
- [ ] Captures individuelles des Google labs (chacun les siennes)

## 9. Journal de travail et captures
Mettre les captures dans `docs/captures/` et les citer ici.

| Date | Ce qui a été fait | Capture |
|---|---|---|
|  |  |  |

## 10. Difficultés rencontrées
- Nom d'image Docker avec des majuscules : refusé par Docker Hub, il faut tout en minuscules.
- 

## 11. Liens
- https://hub.docker.com/r/max12344985/emprunts-service
- https://hub.docker.com/r/max12344985/statistiques-service
- Exemples du cours suivis : https://github.com/charroux/kubernetes-minikube, https://github.com/charroux/noops/tree/main/mysql,
  https://github.com/charroux/CodingWithKubernetes, https://github.com/charroux/servicemesh-kubernetes
