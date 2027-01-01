# Bibliothèque en microservices

Projet du cours Cloud Integration / Cloud native (Master 1 MLSD, Université Paris Cité).
Trois microservices : deux qui se parlent en REST, un troisième qui reçoit des événements par Redis,
une base MySQL et une passerelle, le tout conteneurisé avec Docker et déployé avec Kubernetes (minikube).

Auteur(s) : Abinaya Subramaniam, Maxence Dufour

## 1. Objectif
Une petite bibliothèque : on emprunte et on rend des livres (`emprunts`),
on calcule des statistiques sur l'activité de la bibliothèque (`statistiques`),
et on prévient des emprunts, retours, retards et refus (`notifications`).

## 2. Architecture
```
                                          ┌──> emprunts      (règles : disponibilité, quota, retards)
Client ──> Ingress (bibliotheque.info) ───┤        │ lit / écrit
                                          │        ▼
                                          │     MySQL  (tables livres, utilisateurs, emprunts)
                                          │
                                          ├──> statistiques  ──REST──> emprunts
                                          │    (calculs : livres populaires, genres, adhérents actifs, retards)
                                          │
                                          └──> notifications  <──événements── Redis <──RPUSH── emprunts
                                               (messages : emprunt créé, livre rendu, retard, refus)
```
| Composant | Rôle | Kubernetes |
|---|---|---|
| `emprunts` | emprunter / rendre, vérifie stock et quota, détecte les retards | `k8s/emprunts.yaml` : Deployment (2 pods) + Service NodePort 31280 |
| `statistiques` | calcule des indicateurs à partir des données d'`emprunts` | `k8s/statistiques.yaml` : Deployment + Service NodePort 31282 |
| `notifications` | reçoit les événements d'`emprunts` par une liste Redis et produit des messages | `k8s/notifications.yaml` : Deployment + Service NodePort 31284 |
| Redis | liste d'événements entre `emprunts` et `notifications`, et vue locale de `notifications` | `k8s/redis/redis.yaml` : volume, Deployment, Service ClusterIP |
| MySQL | stocke livres, utilisateurs et emprunts | `k8s/mysql/` : Secret, volume (PV + PVC), Deployment, Service ClusterIP |
| passerelle | une seule entrée : `/statistiques` → statistiques, `/notifications` → notifications, le reste → emprunts | `k8s/ingress.yaml` (NGINX) ou `k8s/istio.yaml` (service mesh) |

Chaque fichier Kubernetes suit un exemple du cours : `charroux/noops/mysql` (MySQL), `charroux/kubernetes-volumes` (volume),
`charroux/CodingWithKubernetes` (deux services reliés), `charroux/kubernetes-minikube` (Ingress),
`charroux/servicemesh-kubernetes` et `charroux/rentalservice` (Istio),
`charroux/NoSQL` (`demos/redis-list-spring`) et `charroux/EventDrivenArchitecture` (événements par liste Redis).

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
- `notifications` ne connaît pas `emprunts` : ils communiquent **uniquement par des événements** dans une
  liste Redis (communication **asynchrone**). Si `notifications` est arrêté, les événements attendent dans
  la liste et sont traités à son redémarrage ; `emprunts` continue de fonctionner normalement.
- Chaque service a une route `/health` utilisée par Kubernetes (**readinessProbe** et **livenessProbe**) :
  un pod ne reçoit du trafic que s'il est prêt, et il est redémarré s'il ne répond plus.

Technologies : Python (FastAPI, SQLAlchemy), REST, événements (Redis Lists), MySQL, Redis, Docker, Docker Hub,
Kubernetes (minikube), Ingress NGINX, Istio.

## 3. Les trois microservices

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

### `notifications`
| Route | Rôle |
|---|---|
| `/notifications` (`?utilisateur_id=3`, `?niveau=alerte`, `?limite=10`) | les messages produits, du plus récent au plus ancien |
| `/notifications/compteurs` | nombre d'événements reçus par type, nombre en attente dans la liste |

### Les événements (de `emprunts` vers `notifications`)
`emprunts` publie un événement après chaque action, **une fois la transaction MySQL validée**, en l'ajoutant
à la fin de la liste Redis `bibliotheque:v1:emprunt-events` (`RPUSH`). Chaque événement est un fait, en JSON :
```json
{"eventId": "8d1778db-…", "eventType": "EmpruntCree", "eventVersion": 1,
 "occurredAt": "2026-12-14T13:15:08+00:00", "empruntId": 8, "utilisateurId": 1,
 "utilisateurNom": "Léa Martin", "livreId": 3, "livreTitre": "Dune", "dateRetourPrevue": "2026-12-28"}
```
| Événement | Quand | Notification produite |
|---|---|---|
| `EmpruntCree` | un emprunt est enregistré | info : « Léa Martin a emprunté « Dune ». À rendre avant le 28/12/2026. » |
| `LivreRendu` | un livre est rendu | info « … rendu à temps », ou **alerte** « … rendu avec 11 jour(s) de retard » |
| `EmpruntRefuse` | quota atteint ou plus d'exemplaire | **alerte** : « Emprunt de « Dune » refusé pour Inès Petit : aucun exemplaire disponible. » |

Côté récepteur, `notifications` (modèle : `charroux/NoSQL`, `demos/redis-list-spring`) :
- prend les événements un par un et les déplace dans une liste « en cours de traitement » (`BLMOVE`) ;
  il ne les retire qu'une fois traités : après un arrêt brutal, l'événement non terminé est repris au redémarrage ;
- ignore les **doublons** grâce à `eventId` (ensemble Redis des événements déjà traités) ;
- retire les messages invalides (JSON illisible) sans bloquer la liste ;
- range ses notifications dans sa propre liste Redis (sa **vue locale**).

Limite connue : si Redis est indisponible au moment d'un emprunt, l'emprunt est bien enregistré mais
l'événement est perdu (seulement noté dans les logs). La solution complète serait le *pattern outbox* du cours.

Documentation interactive (Swagger) de chaque service : ajouter `/docs` à son adresse. Route de santé : `/health`.

## 4. Données
Tables MySQL `livres`, `utilisateurs` et `emprunts`. Le nombre d'exemplaires disponibles n'est pas stocké :
il est calculé (exemplaires total − emprunts non rendus).

Clés Redis :
| Clé | Type | Écrite par | Contenu |
|---|---|---|---|
| `bibliotheque:v1:emprunt-events` | liste | emprunts | événements en attente |
| `notifications:v1:processing` | liste | notifications | événement en cours de traitement |
| `notifications:v1:evenements-traites` | ensemble | notifications | `eventId` déjà traités (doublons) |
| `notifications:v1:journal` | liste | notifications | notifications produites (1000 au plus) |
| `notifications:v1:compteurs` | hash | notifications | nombre d'événements reçus par type |

## 5. Lancer le projet
Prérequis : Docker Desktop, minikube et kubectl. Toutes les commandes se tapent depuis le dossier du projet.

### Images Docker
```
docker build -t max12344985/emprunts-service:1 emprunts
docker build -t max12344985/statistiques-service:1 statistiques
docker build -t max12344985/notifications-service:1 notifications
docker push max12344985/emprunts-service:1
docker push max12344985/statistiques-service:1
docker push max12344985/notifications-service:1
```

### Déploiement sur minikube
Changer d'abord les mots de passe dans `k8s/mysql/mysql-secret.yaml`, puis :
```
minikube start
kubectl apply -f k8s/mysql/mysql-secret.yaml
kubectl apply -f k8s/mysql/mysql-storage.yaml
kubectl apply -f k8s/mysql/mysql-deployment.yaml
kubectl apply -f k8s/mysql/mysql-serviceClusterIp.yaml
kubectl apply -f k8s/redis/redis.yaml
kubectl apply -f k8s/emprunts.yaml
kubectl apply -f k8s/statistiques.yaml
kubectl apply -f k8s/notifications.yaml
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
minikube service notifications-service --url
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
Puis : http://bibliotheque.info/livres (emprunts), http://bibliotheque.info/statistiques (statistiques)
et http://bibliotheque.info/notifications (notifications).

### Passerelle, solution 2 : service mesh Istio (gateway + mTLS)
Installer Istio (https://istio.io/latest/docs/setup/getting-started/), puis :
```
istioctl install --set profile=demo -y
kubectl label namespace default istio-injection=enabled
kubectl rollout restart deployment      # pour ajouter le proxy Istio à chaque pod
kubectl apply -f k8s/istio.yaml
kubectl -n istio-system port-forward deployment/istio-ingressgateway 31380:8080
```
Puis : http://localhost:31380/livres, http://localhost:31380/statistiques et http://localhost:31380/notifications.
`k8s/istio.yaml` contient la Gateway, le routage, de nouveaux essais automatiques entre services
et le **chiffrement mTLS obligatoire** (PeerAuthentication STRICT).
Avec le mTLS strict, utiliser la passerelle Istio plutôt que l'Ingress NGINX (qui n'est pas dans le service mesh).

### Sécurité : RBAC
`k8s/securite/rbac.yaml` applique le principe du moindre privilège :
| Compte (ServiceAccount) | Droits |
|---|---|
| `emprunts-sa`, `statistiques-sa` | **aucun** accès à l'API Kubernetes (pas de jeton monté dans le conteneur) |
| `observateur` | regarder pods, logs, services, déploiements ; **ne peut rien modifier ni lire les Secrets** |
| `deployeur` | mettre à jour les déploiements (image, nombre de pods) ; **ne peut ni supprimer ni lire les Secrets** |

À appliquer **avant** `emprunts.yaml` et `statistiques.yaml` (ils utilisent ces comptes) :
```
kubectl apply -f k8s/securite/rbac.yaml
kubectl apply -f k8s/emprunts.yaml
kubectl apply -f k8s/statistiques.yaml
```
Tester les droits (`--as` = se faire passer pour ce compte) :
```
kubectl auth can-i list pods --as=system:serviceaccount:default:observateur          # yes
kubectl auth can-i delete pods --as=system:serviceaccount:default:observateur        # no
kubectl auth can-i get secrets --as=system:serviceaccount:default:observateur        # no
kubectl auth can-i patch deployments --as=system:serviceaccount:default:deployeur    # yes
kubectl auth can-i delete deployments --as=system:serviceaccount:default:deployeur   # no
kubectl auth can-i list pods --as=system:serviceaccount:default:emprunts-sa          # no
```

### Tout supprimer
```
kubectl delete -f k8s/ -R
```
Supprime aussi les volumes de MySQL et de Redis, donc les données.

### Observer les événements dans Redis
```
kubectl exec -it deployment/redis -- redis-cli
LRANGE bibliotheque:v1:emprunt-events 0 -1     # événements en attente (vide si notifications tourne)
LRANGE notifications:v1:journal 0 4            # 5 dernières notifications
HGETALL notifications:v1:compteurs
```
Pour voir les événements s'accumuler : `kubectl scale --replicas=0 deployment/notifications-deployment`,
faire des emprunts, regarder la liste, puis remettre `--replicas=1` : tout est traité d'un coup.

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
Redis via Docker (comme le demande l'énoncé), puis une base de test SQLite à la place de MySQL, dans trois terminaux :
```
docker run -d --name redis -p 6379:6379 redis:7-alpine
```
```
cd emprunts
pip install -r requirements.txt
$env:DATABASE_URL="sqlite:///test.db"; $env:REDIS_HOST="localhost"; uvicorn main:app --port 8000
```
```
cd statistiques
pip install -r requirements.txt
$env:EMPRUNTS_URL="http://localhost:8000"; uvicorn main:app --port 8001
```
```
cd notifications
pip install -r requirements.txt
$env:REDIS_HOST="localhost"; uvicorn main:app --port 8002
```
(Mac / Linux : `DATABASE_URL=sqlite:///test.db REDIS_HOST=localhost uvicorn main:app --port 8000`, etc.)

Tester les événements à la main avec `docker exec -it redis redis-cli` :
`LRANGE bibliotheque:v1:emprunt-events 0 -1` pour lire la liste, ou `RPUSH bibliotheque:v1:emprunt-events '<un événement JSON>'`
pour en envoyer un sans passer par `emprunts`.

## 8. Feuille de route (barème de l'énoncé)
Remise : date reculée (nouvelle date à préciser). Cocher au fur et à mesure.

**Palier 10/20 — un service déployé**
- [x] Code des microservices `emprunts`, `statistiques` et `notifications`
- [x] Dockerfiles
- [x] Images `emprunts-service:1` et `statistiques-service:1` construites (`docker build`) — 15/12
- [x] Images publiées sur Docker Hub (`docker push`) — 15/12
- [x] minikube installé et démarré — 15/12
- [x] Deployments et Services `emprunts` et `statistiques` appliqués (`kubectl apply`) — 15/12
- [ ] Pods vérifiés en `Running` (`kubectl get pods`) et service testé (`/docs`)

**Palier 12/20 — passerelle**
- [x] Fichiers `k8s/ingress.yaml` (NGINX) et `k8s/istio.yaml` (Istio)
- [ ] Ingress activé et testé (http://bibliotheque.info) — section 5

**Palier 14/20 — deux services reliés**
- [x] `statistiques` appelle `emprunts` en REST
- [ ] Testé dans Kubernetes (`/statistiques` renvoie des chiffres)

**Étape suivante de l'énoncé 2026 — troisième service par une liste d'événements**
- [x] Service `notifications` défini, événements définis (`EmpruntCree`, `LivreRendu`, `EmpruntRefuse`)
- [x] Émetteur (`emprunts`, `RPUSH`) et récepteur (`notifications`, `BLMOVE`) programmés, doublons ignorés
- [x] Fichiers Kubernetes `k8s/redis/redis.yaml` et `k8s/notifications.yaml`
- [ ] Redis lancé via Docker et événements testés avec `redis-cli` — section 7
- [ ] Testé dans Kubernetes (`/notifications` affiche les messages) — section 5

**Palier 16/20 — base de données**
- [x] MySQL avec volume persistant et Secret (dossier `k8s/mysql/`)
- [x] Déployé sur minikube : PVC `mysql-pv-claim` en `Bound` (1 Gi), pod MySQL en `Running` — 15/12
- [ ] Testé dans Kubernetes : les données restent après `kubectl delete pod <pod-mysql>`

**Palier 18/20 — sécuriser le cluster**
- [x] Mot de passe dans un Secret, MySQL non exposé hors du cluster (ClusterIP)
- [x] Sondes de santé (readinessProbe, livenessProbe)
- [x] RBAC Kubernetes écrit (`k8s/securite/rbac.yaml`) : un compte sans droits par service, un observateur, un déployeur
- [ ] RBAC appliqué et testé avec `kubectl auth can-i` — section 5
- [x] Fichier Istio avec chiffrement mTLS (`k8s/istio.yaml`)
- [ ] Istio installé et testé — section 5
- [ ] Docker Hub sécurisé (double authentification, jeton d'accès)

**Palier 20/20 — cloud**
- [ ] Déploiement dans un cloud (ex. Google Cloud / GKE)

**Bonus**
- [ ] gRPC entre `statistiques` et `emprunts`

**À rendre (par mail à l'enseignant)**
- [x] Code sur GitHub (ce dépôt)
- [ ] Mini rapport avec captures d'écran
- [ ] Captures individuelles des Google labs (chacun les siennes)

## 9. Journal de travail et captures
Mettre les captures dans `docs/captures/` et les citer ici.

| Date | Ce qui a été fait | Capture |
|---|---|---|
| 10/11 | Première image (`livres-service`) construite et publiée sur Docker Hub | |
| 14/12 | Nouvelle architecture : `emprunts` (MySQL) + `statistiques` (en mémoire), fichiers Kubernetes, Ingress, Istio ; service `notifications` (Redis) | |
| 15/12 | Images `emprunts-service` et `statistiques-service` construites et publiées ; minikube installé ; MySQL + volume déployés (PVC `Bound`) ; `emprunts` et `statistiques` appliqués | `docker images` |
|  |  |  |

## 10. Difficultés rencontrées
- Nom d'image Docker avec des majuscules : refusé par Docker Hub, il faut tout en minuscules.
- `docker build` en échec à l'étape `pip install` : une version de bibliothèque inexistante (PyMySQL 2.2.8)
  dans `requirements.txt`, corrigée en 1.2.4.
- `kubectl apply` ne trouvait pas les fichiers : PowerShell ouvert en administrateur démarre dans
  `C:\Windows\system32`, il faut d'abord faire `cd` dans le dossier du projet.
- Commandes Linux dans PowerShell : `rm -rf` n'existe pas, l'équivalent est `Remove-Item -Recurse -Force`.
- Docker Desktop et le site Docker Hub sont deux connexions séparées ; seul le site (page de gestion
  en `/repository/…`, pas la page publique en `/r/…`) permet de supprimer un dépôt d'images.
- 

## 11. Liens
- https://hub.docker.com/r/max12344985/emprunts-service
- https://hub.docker.com/r/max12344985/statistiques-service
- https://hub.docker.com/r/max12344985/notifications-service
- Exemples du cours suivis : https://github.com/charroux/kubernetes-minikube, https://github.com/charroux/noops/tree/main/mysql,
  https://github.com/charroux/CodingWithKubernetes, https://github.com/charroux/servicemesh-kubernetes
