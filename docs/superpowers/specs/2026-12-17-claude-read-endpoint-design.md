# Accès lecture pour Claude (« snapshot » de la flotte) — design

Date : 2026-12-17 · Statut : **validé par Renaud le 2026-12-17**

## Intention

Claude doit pouvoir lire en un appel l'état de la flotte que Fleet collecte déjà : santé,
déploiements, CI, PR et issues `[fleet]`, sauvegardes, box et surtout **les dépendances** (versions
verrouillées, dernières versions, alertes Dependabot, blocages). Aujourd'hui il refait la collecte à
la main (26 verrous téléchargés depuis GitHub, `curl` sur 16 `/health/`), et il ne peut pas lire le
tableau de bord (mot de passe + TOTP de Renaud).

## Buts / non-buts / anti-buts

- **But** : un GET en lecture seule qui renvoie l'agrégat déjà calculé par l'API du SPA, accessible
  uniquement à quelqu'un qui détient **la clé SSH de la box et un jeton** qu'aucune app de la box ne
  peut lire.
- **Non-buts** : aucune écriture (pas de refresh, pas d'inventaire, pas d'échéances) ; pas de
  nouvelle collecte ; pas d'écran dans le SPA en v1.
- **Anti-buts** (échec même si ça marche) : l'endpoint répond depuis Internet ; le jeton se trouve
  dans SSM, un dépôt, un log ou sur le PC ; un jeton valide ouvre autre chose que ce GET ; une app
  compromise de la box (`django`, `wpia`, `flashcards`, `fleet`) peut lire le jeton.

## Contraintes

- Fleet est mono-opérateur, mot de passe + TOTP. Ce jeton est un **second accès qui contourne le
  TOTP** : accepté par Renaud le 2026-12-17 à condition d'être en lecture seule, révocable, journalisé.
- Faille IMDS ouverte (backlog #21) : tout processus de la box lit SSM → le jeton n'y va pas.
- Le vhost nginx est installé par le déploiement privilégié depuis le dépôt (`deploy/nginx/…`) :
  la règle de blocage passe par une PR, pas par une modification à la main.

## Approches envisagées

1. **Endpoint local + SSH + jeton (retenue).** Bloqué par nginx, appelé par Claude via
   `ssh … curl http://127.0.0.1:8014/…`. Deux facteurs : la clé SSH (PC de Renaud) et le jeton
   (fichier `600 ubuntu` sur la box). Rien d'exposé.
2. Endpoint public + jeton Bearer. Plus simple pour Claude, mais exposé à Internet et le jeton vit
   sur le PC : un seul facteur. Rejetée.
3. Endpoint public + liste d'IP. L'IP du PC est dynamique ; fragile. Rejetée.
4. Compte opérateur « claude » avec TOTP. Le secret TOTP devrait vivre côté Claude : équivaut à un
   jeton, avec plus de surface (tout le SPA). Rejetée.

## Design

### Route et contenu

`GET /api/v1/agent/snapshot/` — JSON, mêmes calculs que les vues existantes (aucune nouvelle collecte) :

- `generated_at`
- `overview` : le corps de `OverviewView` (cellules par site, box, échéances, état des sauvegardes) ;
- `updates` : le corps de `UpdatesView` avec `scope=all` (groupes de mises à jour par paquet, sites
  concernés, versions verrouillées → dernière, alertes Dependabot, PR et issues liées, `blocked_by`,
  `held`) ;
- `box` : le corps de `BoxView` ;
- `fabric_agent` : le corps de `FabricAgentView`.

`GET /api/v1/agent/sites/<slug>/` : le corps de `SiteDetailView` (détail par source), pour creuser un site.

Les vues existantes sont refactorées en fonctions `build_overview()`, `build_updates(scope)`,
`build_box()`, `build_fabric_agent()`, `build_site(slug)` appelées à la fois par le SPA et par l'agent :
une seule source de vérité, aucun champ calculé deux fois.

Rien n'est ajouté que le SPA ne montre déjà ; les données Sentry restent ce que la cellule résume
(pas d'événements bruts). Aucun secret, variable d'environnement ou chemin ne sort.

### Authentification

- Modèle `ReadToken` (app `api_auth`) : `name`, `token_hash` (SHA-256 du jeton, unique),
  `created_at`, `last_used_at`, `revoked_at`. Le jeton : 32 octets `secrets.token_urlsafe`, préfixe
  `fleetro_` pour être repérable s'il fuit.
- Classe `ReadTokenAuthentication` utilisée **seulement** sur les deux vues `agent/` (comparaison en
  temps constant du hash) ; ces vues n'acceptent pas le JWT, et le jeton n'est accepté nulle part
  ailleurs (les autres vues gardent JWT seul).
- **Tout échec répond 404** (jeton absent, inconnu, révoqué, requête non locale) : l'endpoint est
  invisible.
- **Requête locale obligatoire** (défense en profondeur si la règle nginx disparaissait) : refus si
  `REMOTE_ADDR` n'est pas `127.0.0.1`/`::1` **ou** si l'en-tête `X-Forwarded-For` ou `X-Real-IP`
  est présent (nginx les pose toujours ; un `curl` local n'en a pas).
- Débit : scope `agent`, `THROTTLE_AGENT` par défaut `6/min`.
- Journal : chaque appel accepté met à jour `last_used_at` et écrit une ligne de log
  (`agent read: token=<name> path=<path>`) ; chaque refus, une ligne de log sans le jeton.

### Gestion du jeton (commandes, sur la box)

`manage.py read_token create <name>` (affiche le jeton une seule fois), `read_token list` (nom,
dates, dernière utilisation, jamais le jeton), `read_token revoke <name>`. Pas d'écran SPA en v1.

Installation (action sur la box, accord de Renaud) : le jeton est créé via le helper `fleet_manage`
et écrit directement dans `/home/ubuntu/.fleet-agent-hdr` (`Authorization: Bearer fleetro_…`,
`600 ubuntu:ubuntu`), sans passer par la sortie de la session SSH ni par le PC.

Appel par Claude :
`ssh … "curl -sf -H @/home/ubuntu/.fleet-agent-hdr http://127.0.0.1:8014/api/v1/agent/snapshot/"`

### nginx

Dans `deploy/nginx/fleet-api.foxugly.com` : `location ^~ /api/v1/agent/ { return 404; }`, déployé
par le chemin privilégié habituel (`nginx -t`, retour à `.deploybak` en cas d'échec).

### Schéma OpenAPI

Les deux routes figurent dans `openapi-schema.yaml` (régénéré), avec les serializers existants.

## Tests attendus

- 200 avec un jeton valide depuis `127.0.0.1` sans en-têtes proxy ; contenu = celui des vues SPA.
- 404 : sans jeton ; jeton inconnu ; jeton révoqué ; `REMOTE_ADDR` non local ; `X-Forwarded-For`
  présent ; `X-Real-IP` présent ; JWT opérateur valide sur `agent/` ; jeton sur une vue SPA (401 là,
  comme aujourd'hui).
- 429 au-delà du débit.
- `last_used_at` mis à jour ; le jeton n'apparaît dans aucun log (caplog).
- Commandes : `create` n'enregistre que le hash ; `list` n'affiche jamais le jeton ; `revoke` coupe l'accès.
- Le vhost du dépôt contient le blocage de `/api/v1/agent/` (test texte sur le fichier).

## Laissé au constructeur

Noms internes des fonctions `build_*`, format exact de la ligne de log, emplacement du helper.

## Documentation

`README.md` (section « Accès lecture Claude »), `CLAUDE.md` (une ligne), `deploy/README.md`
(installation du fichier jeton), `OPERATIONS.md §2` bloc fleet (dans `foxugly-ops`).
