# Accès lecture Claude (snapshot) — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** deux GET locaux en lecture seule (`/api/v1/agent/snapshot/`, `/api/v1/agent/sites/<slug>/`)
protégés par un jeton `fleetro_…` révocable, invisibles (404) pour tout le reste.

**Architecture:** les corps des vues SPA passent dans `apps/api/builders.py` (une seule source de
vérité) ; deux vues `agent/` les assemblent. Authentification dédiée (`ReadToken`, hash SHA-256,
requête locale sans en-tête proxy) dont chaque échec devient 404 ; nginx bloque le préfixe.

**Tech Stack:** Django 6, DRF, drf-spectacular, pytest-django.

**Spec:** `docs/superpowers/specs/2026-12-17-claude-read-endpoint-design.md`

## Global Constraints

- Préfixe du jeton `fleetro_` + `secrets.token_urlsafe(32)` ; seul `sha256(jeton).hexdigest()` est stocké.
- Tout échec d'accès à `agent/` = **404** (jeton absent, inconnu, révoqué, `REMOTE_ADDR` ∉ {`127.0.0.1`, `::1`}, `X-Forwarded-For` ou `X-Real-IP` présent). Seule exception : 429 au-delà du débit.
- Les vues `agent/` n'acceptent pas le JWT ; les autres vues n'acceptent pas le jeton (JWT seul, inchangé).
- Débit : scope `agent`, `THROTTLE_AGENT` défaut `6/min` (documenté dans `.env.example` et README).
- Le jeton n'apparaît jamais dans un log, une réponse (hors `create`) ni `read_token list`.
- Ligne de log acceptée : `agent read: token=<name> path=<path>` (logger `apps.api_auth.read_token`) ; refus : une ligne sans le jeton.
- Aucune écriture, aucune nouvelle collecte ; contenu = exactement celui des vues SPA.
- `openapi-schema.yaml` régénéré (`manage.py spectacular --file openapi-schema.yaml --validate`).
- Commandes Windows : tests `.venv/Scripts/python.exe -m pytest -q --basetemp=.pytest_tmp`, lint `ruff check .`, migrations `makemigrations --check --dry-run` (avec `STATE=DEV`).

## Review Focus

1. `REMOTE_ADDR` = `::ffff:127.0.0.1` (IPv4 mappé, gunicorn en dual-stack) : refusé (404) — on n'élargit pas la liste ; test dans Task 2.
2. En-tête `Authorization` sans `Bearer`, ou `Bearer` vide / à plusieurs mots : 404, pas 500 ni 401 ; test dans Task 2.
3. Jeton valide, slug inconnu sur `agent/sites/<slug>/` : 404 (comme le SPA), sans fuite ; test dans Task 3.
4. Une requête refusée ne consomme pas le débit et ne met pas à jour `last_used_at` (les permissions passent avant le throttle DRF) ; test dans Task 3.
5. `read_token create` sur un nom déjà actif : `CommandError`, pas de second jeton silencieux ; test dans Task 4.

---

### Task 1: Extraire les corps des vues dans `builders.py`

**Files:**
- Create: `apps/api/builders.py`
- Modify: `apps/api/views.py` (OverviewView, UpdatesView, SiteDetailView, BoxView, FabricAgentView deviennent des appels)
- Test: `tests/test_builders.py`

**Interfaces:**
- Produces (dans `apps/api/builders.py`) : `SITE_SOURCES`, `subjects_for(site, source) -> list[str]`,
  `build_overview() -> dict`, `build_updates(scope: str = "shared") -> dict` (`"all"` → `min_sites=1`),
  `build_site(slug: str) -> dict` (lève `Http404`), `build_box() -> dict`, `build_fabric_agent() -> dict`.
  `apps/api/views.py` ré-exporte `SITE_SOURCES` et `subjects_for` (utilisés par `seed_demo` et `test_seed_demo`).

- [ ] **Step 1: Test** — `tests/test_builders.py` (fixtures `inventory`, `auth_client` de conftest) :
  `test_builders_match_spa_views` : pour chaque paire (`build_overview()`, `/api/v1/overview/`),
  (`build_updates("all")`, `/api/v1/updates/?scope=all`), (`build_site("alpha")`, `/api/v1/sites/alpha/`),
  (`build_box()`, `/api/v1/box/`), (`build_fabric_agent()`, `/api/v1/fabric-agent/`) : égalité des
  dicts après suppression récursive des clés `generated_at`. `test_build_site_unknown_raises_404`.
- [ ] **Step 2:** lancer `pytest tests/test_builders.py -q` → FAIL (`ModuleNotFoundError: apps.api.builders`).
- [ ] **Step 3:** déplacer la logique (helpers `_iso`, `_backups`, `_subject_view` compris) dans `builders.py` ; chaque `get()` retourne `Response(build_…())`.
- [ ] **Step 4:** suite complète → PASS (`test_api.py`, `test_seed_demo.py` inchangés et verts) ; `ruff check .` propre.
- [ ] **Step 5:** commit `refactor(api): corps des vues de lecture dans builders.py`.

### Task 2: Modèle `ReadToken` et authentification locale

**Files:**
- Modify: `apps/api_auth/models.py`; Create: migration `apps/api_auth/migrations/0002_readtoken.py`
- Create: `apps/api_auth/read_token.py`
- Test: `tests/test_read_token_auth.py`

**Interfaces:**
- Produces : modèle `ReadToken(name: CharField(64, unique), token_hash: CharField(64, unique), created_at auto, last_used_at null, revoked_at null)`, `db_table = "read_tokens"`, propriété `active`.
- `read_token.py` : `TOKEN_PREFIX = "fleetro_"`, `hash_token(raw: str) -> str`,
  `issue(name: str) -> tuple[ReadToken, str]` (renvoie le jeton en clair une seule fois),
  `class ReadTokenUser` (`is_authenticated = True`, `pk = f"readtoken:{id}"`, `token: ReadToken`),
  `class ReadTokenAuthentication(BaseAuthentication)` : `authenticate(request) -> tuple[ReadTokenUser, ReadToken] | None` — renvoie `None` pour **tout** refus (jamais d'exception), après la ligne de log de refus ; en cas de succès met à jour `last_used_at` et écrit la ligne de log acceptée. Comparaison finale `hmac.compare_digest` du hash.

- [ ] **Step 1: Tests** (appel direct `ReadTokenAuthentication().authenticate(req)` sur `APIRequestFactory`, `REMOTE_ADDR` explicite) :
  `test_valid_token_from_loopback` (127.0.0.1 et ::1 → user dont `.token.name == "claude"`, `last_used_at` posé) ;
  `test_refused_returns_none` paramétré : sans en-tête, `Bearer` vide, `Basic xxx`, `Bearer a b`, jeton inconnu, jeton révoqué, `REMOTE_ADDR=10.0.0.5`, `REMOTE_ADDR=::ffff:127.0.0.1`, `HTTP_X_FORWARDED_FOR` présent, `HTTP_X_REAL_IP` présent ;
  `test_token_never_logged` (caplog sur succès et refus : le jeton brut absent de `caplog.text`, `"agent read: token=claude path=/api/v1/agent/snapshot/"` présent au succès) ;
  `test_issue_stores_only_hash` (jeton commence par `fleetro_`, `token_hash == sha256`, aucune colonne ne contient le clair).
- [ ] **Step 2:** → FAIL (import).
- [ ] **Step 3:** modèle + migration (`makemigrations api_auth`) + `read_token.py`.
- [ ] **Step 4:** tests → PASS ; `makemigrations --check --dry-run` → « No changes detected ».
- [ ] **Step 5:** commit `feat(auth): jeton de lecture local (ReadToken)`.

### Task 3: Vues `agent/`, débit, schéma

**Files:**
- Create: `apps/api/agent_views.py`; Modify: `apps/api/urls.py`, `apps/api/serializers.py`, `config/settings.py` (taux `agent`), `.env.example`, `openapi-schema.yaml`
- Create: `apps/api_auth/schema.py` (extension `OpenApiAuthenticationExtension` pour `ReadTokenAuthentication`, type http bearer, nom `readToken`), importée dans `ApiAuthConfig.ready()`
- Test: `tests/test_agent_api.py`

**Interfaces:**
- Consumes : `build_*` (Task 1), `ReadTokenAuthentication`, `issue` (Task 2).
- Produces : `AgentView(APIView)` base — `authentication_classes = [ReadTokenAuthentication]`,
  `permission_classes = [IsAuthenticated]`, `throttle_classes = [ScopedRateThrottle]`, `throttle_scope = "agent"`,
  `permission_denied()` surchargée pour lever `NotFound` ; `AgentSnapshotView` (operation_id `agent_snapshot_retrieve`, serializer `AgentSnapshotSerializer` = `generated_at` + `overview: OverviewSerializer` + `updates: UpdatesSerializer` + `box: BoxSerializer` + `fabric_agent: FabricAgentSerializer`), `AgentSiteView` (operation_id `agent_site_retrieve`, `SiteDetailSerializer`). Routes `agent/snapshot/` (name `agent-snapshot`) et `agent/sites/<slug:slug>/` (name `agent-site`).

- [ ] **Step 1: Tests** (`APIClient`, `REMOTE_ADDR="127.0.0.1"`, `HTTP_AUTHORIZATION=f"Bearer {raw}"`, fixture `inventory`) :
  `test_snapshot_ok` (200, clés `generated_at, overview, updates, box, fabric_agent` ; `updates` == `build_updates("all")` hors `generated_at`) ;
  `test_agent_site_ok` (200 pour `alpha`) et `test_agent_site_unknown_slug_404` ;
  `test_agent_refusals_are_404` paramétré : sans jeton, inconnu, révoqué, `REMOTE_ADDR=203.0.113.9`, XFF, X-Real-IP, JWT opérateur valide (`auth_client` + `REMOTE_ADDR` local) ;
  `test_read_token_rejected_on_spa_view` (`/api/v1/overview/` avec le jeton → 401) ;
  `test_agent_throttled` (`settings.REST_FRAMEWORK` taux `agent` = `2/min`, cache vidé : 3ᵉ appel → 429) ;
  `test_refused_calls_do_not_throttle_or_touch_last_used` (3 refus puis 1 appel valide → 200 avec taux `2/min`, `last_used_at` posé seulement après le valide) ;
  `test_agent_is_get_only` (POST → 405 avec jeton valide).
- [ ] **Step 2:** → FAIL (404 partout, routes absentes).
- [ ] **Step 3:** implémenter ; `"agent": _env("THROTTLE_AGENT", "6/min")` ; `.env.example` `THROTTLE_AGENT=` ; régénérer `openapi-schema.yaml`.
- [ ] **Step 4:** suite complète (dont `test_schema.py`) → PASS ; ruff propre.
- [ ] **Step 5:** commit `feat(api): snapshot lecture seule pour Claude (agent/)`.

### Task 4: Commande `read_token`

**Files:**
- Create: `apps/api_auth/management/commands/read_token.py`
- Test: `tests/test_read_token_command.py`

**Interfaces:**
- Consumes : `issue`, `ReadToken` (Task 2).
- Produces : `manage.py read_token create <name> [--header]` (sans `--header` : jeton seul sur une ligne + avertissement « affiché une seule fois » sur stderr ; avec `--header` : exactement `Authorization: Bearer <jeton>\n` sur stdout, rien d'autre, pour être redirigé vers le fichier) ; `read_token list` (nom, créé, dernière utilisation, révoqué — jamais le jeton ni le hash) ; `read_token revoke <name>` (pose `revoked_at`).

- [ ] **Step 1: Tests** (`call_command` avec `stdout`/`stderr` StringIO) :
  `test_create_prints_token_once_and_stores_hash` ; `test_create_header_format` (regex `^Authorization: Bearer fleetro_[A-Za-z0-9_-]{43}\n$`) ;
  `test_create_duplicate_active_name_fails` (`CommandError`) ; `test_create_after_revoke_reuses_name` (l'ancienne ligne est renommée `<name>-revoked-<id>` ou supprimée — choisir : **renommée**, pour garder la trace) ;
  `test_list_never_shows_token_or_hash` ; `test_revoke_cuts_access` (après revoke, `/api/v1/agent/snapshot/` → 404) ; `test_revoke_unknown_fails`.
- [ ] **Step 2:** → FAIL. **Step 3:** implémenter. **Step 4:** PASS + suite. **Step 5:** commit `feat(auth): commande read_token`.

### Task 5: nginx + documentation

**Files:**
- Modify: `deploy/nginx/fleet-api.foxugly.com` (bloc `location ^~ /api/v1/agent/ { return 404; }` **avant** `location /`, avec commentaire), `tests/test_deploy_files.py`, `README.md` (section « Accès lecture Claude » + `THROTTLE_AGENT` dans « Environment variables »), `CLAUDE.md` (une ligne Layout), `deploy/README.md` (installation du fichier jeton)

- [ ] **Step 1: Test** `test_nginx_blocks_agent_prefix` : le vhost contient `location ^~ /api/v1/agent/` dont le bloc est `return 404;` et aucun `proxy_pass` dans ce bloc. → FAIL, puis ajouter le bloc → PASS.
- [ ] **Step 2:** docs. Installation dans `deploy/README.md` (le jeton ne passe ni par la sortie SSH ni par le PC) :
  ```bash
  fleet_manage_raw() {  # comme fleet_manage, sans --pty : stdout pipeable
    sudo systemd-run --quiet --pipe --wait --collect --uid=fleet --gid=fleet \
      -p EnvironmentFile=/run/fleet/.env -p WorkingDirectory=/srv/fleet/Fleet_server \
      /srv/fleet/Fleet_server/.venv/bin/python manage.py "$@"
  }
  fleet_manage_raw read_token create claude --header \
    | sudo install -m 600 -o ubuntu -g ubuntu /dev/stdin /home/ubuntu/.fleet-agent-hdr
  curl -sf -o /dev/null -w '%{http_code}\n' -H @/home/ubuntu/.fleet-agent-hdr http://127.0.0.1:8014/api/v1/agent/snapshot/   # 200
  curl -s -o /dev/null -w '%{http_code}\n' https://fleet-api.foxugly.com/api/v1/agent/snapshot/                            # 404
  ```
  Révocation : `fleet_manage read_token revoke claude && sudo rm /home/ubuntu/.fleet-agent-hdr`.
- [ ] **Step 3:** suite complète + ruff → PASS ; commit `feat(deploy): nginx bloque /api/v1/agent/ ; docs accès lecture`.

### Après fusion (hors dépôt, accord de Renaud requis)

1. Vérifier le déploiement, puis `curl` public → 404.
2. Sur la box : installer le fichier jeton (bloc ci-dessus) — action box, **demander l'accord**.
3. `foxugly-ops` : `OPERATIONS.md §2` bloc fleet, une ligne (PR séparée).
