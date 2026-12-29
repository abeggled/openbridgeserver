## Detailed agent reference

This file contains task-specific instructions routed from the root `AGENTS.md`. Read the
applicable named sections before acting. The root file remains authoritative on conflicts.

## Local Development Setup

### Prerequisites
- Python 3.13+, Docker Desktop, Node.js 24 (use nvm; `.nvmrc` pins v24)

### One-time setup

```bash
# 1. Create local venv
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements_dev.txt

# 2. Config files
cp config.example.yaml config.yaml   # then edit (see below)
cp .env.example .env                  # set OBS_MQTT_PASSWORD

# 3. Frontend deps
cd gui && npm install
```

### Python venv resolver for agents and worktrees

Local checks must use the project venv through `tools/with-venv`:

```bash
tools/with-venv python -m pytest tests/unit
tools/with-venv ./tools/lint.sh --check
```

The resolver checks `OBS_VENV`, then the current worktree's `.venv`, then the main Git worktree's
`.venv`. If no usable venv exists, it exits with a hard error and explicitly forbids installing
dependencies into the worktree.

For linked worktrees, prefer a local `.venv` symlink to the main worktree venv:

```bash
tools/link-worktree-venvs
```

Do not run `pip install ...` in issue or PR worktrees. Install or update Python dependencies only
in the shared project venv, then let worktrees resolve that environment through `.venv` or
`OBS_VENV`.

### GUI Node dependencies for agents and worktrees

Which command applies depends on whether this checkout is a **linked worktree** beside a main
worktree, or a **standalone checkout** (CI job, review sandbox, fresh clone). Check with
`git worktree list`:

**Linked worktree (more than one entry).** Do not run `npm install` or `npm ci` here. GUI
dependencies are shared from the main worktree through a local `gui/node_modules` symlink:

```bash
tools/link-worktree-node-modules
```

The pre-push hook runs this linker automatically before GUI Vitest gates if `gui/node_modules` is
missing. If the main worktree dependencies are missing or stale, update them in the main worktree,
not in the issue/PR worktree.

**Standalone checkout (a single entry).** There is no main worktree to share from, so the linker
cannot help and exits 1 by design. Install directly:

```bash
cd gui && npm ci
```

This is the supported path for CI jobs, automated review sandboxes and fresh clones. The rule above
exists to keep several local worktrees on one shared `node_modules`, not to forbid installing
dependencies where none exist.

> Why this distinction is spelled out: an automated reviewer followed the linked-worktree rule in a
> standalone sandbox, hit `vitest: not found` (exit 127), saw the linker exit 1, and reported the
> whole GUI surface as unreviewed partial coverage rather than installing. The commands were right,
> the precondition was not stated.

### config.yaml — required local overrides

The defaults assume a Docker deployment (`/data/obs.db`, `/mosquitto/passwd/passwd`).
For local dev, override these keys:

```yaml
mqtt:
  username: obs
  password: <value of OBS_MQTT_PASSWORD in .env>

database:
  path: <absolute-project-path>/data/obs.db

mosquitto:
  passwd_file: <absolute-project-path>/data/mosquitto/passwd
  reload_pid: null
  reload_command: null
  service_username: obs
  service_password: <same as mqtt.password>
```

**Important:** `mqtt.password` and `mosquitto.service_password` must match `OBS_MQTT_PASSWORD` in `.env`,
which is the password the Dockerized Mosquitto is initialized with. Mismatch → `MqttConnectError: Not authorized`.

### PyCharm run configurations

Shared configs live in `.run/` and are loaded automatically by PyCharm:

| Config | Description |
|---|---|
| **OBS Mosquitto (Docker)** | Starts MQTT broker via `docker compose up mosquitto` |
| **OBS Backend** | Runs `python -m obs` with project venv |
| **OBS GUI (Admin)** | Runs `npm run dev` in `gui/`, serves on `localhost:5173` |
| **OBS GUI (Visu)** | Runs `npm run dev` in `frontend/`, serves on `localhost:5174` |
| **OBS Full Dev Stack** | Compound — launches all four at once |

### Dev URLs

| Service | URL |
|---|---|
| Admin GUI | http://localhost:5173 |
| API docs (Swagger) | http://localhost:8080/docs |
| MQTT | localhost:1883 |

Default login: `admin` / `admin`

### GUI architecture

- `gui/` — Admin GUI (Vue 3 + Vite), dev server on port 5173, built to `gui_dist/` (served by FastAPI at `/`)
- `frontend/` — Visu SPA (Vue 3 + TypeScript), built to `frontend_dist/` (served by FastAPI at `/visu`)
- Both proxy `/api` to `localhost:8080` during dev via `vite.config`; the Admin GUI additionally
  proxies `/help` and `/hook` (the WEBHOOK adapter's trigger endpoint, #1256 — the binding form
  builds its call URL from the browser origin, so without that proxy a URL copied in dev would hit
  Vite's SPA fallback instead of the backend)

#### Logic editor node cards

Every node component under `gui/src/components/logic/nodes/` must render its card on the shared
opaque surface (issue #1074) so the configurable canvas raster (issue #1072) cannot show through
the block body:

- add the global `logic-node-surface` class (defined unlayered at the end of `gui/src/style.css`)
  to the card element, and
- pass the block's category colour as the inline `--node-tint` custom property, built with
  `nodeTint()` from `gui/src/utils/logicNodeSurface.js` so all blocks share one tint alpha.

The card element's own scoped styles must **not** declare `background`/`background-color` — scoped
selectors (`.gn-card[data-v-…]`) outrank the shared class and would mask the opaque surface again.
Card text, borders and handles use the `--node-*` / `--handle-*` theme tokens; hardcoded dark
colours become unreadable on the light-mode surface. The spec
`gui/tests/components/logic/nodes/nodeCardSurface.spec.js` asserts this for every node component —
extend its `CARDS` table when adding one.

### Internationalisation (i18n)

Both frontends use **vue-i18n v9** (Composition API mode, `legacy: false`).

| File | Purpose |
|---|---|
| `gui/src/i18n.js` | i18n instance; locale auto-detected from `localStorage` → browser language; `fallbackLocale: 'en'` |
| `gui/src/locales/de.json` | German source strings (authoritative Weblate source language; must be complete) |
| `gui/src/locales/en.json` | English translation and runtime fallback; must be complete |
| `gui/src/components/ui/LocaleSwitcher.vue` | Dropdown wired into Settings → Appearance |
| `frontend/src/i18n.ts` | Same setup for the Visu SPA (TypeScript) |
| `frontend/src/locales/{de,en}.json` | Visu locale files |
| `.weblate` | Weblate CLI (`wlc`) config for community translations |

#### Rules — every new feature must follow these

**No hardcoded user-facing strings.** Any text visible to the user — labels, button text, placeholders, tooltips, error messages, badge text, empty-state messages — must go through `$t()` / `t()`. This includes strings returned from utility functions (`utils/`, composables) that end up rendered in a template.

**`de.json` is the source of truth.** German is the configured Weblate source language; English is
the runtime `fallbackLocale`. Both files must remain complete. Always add the German source string
to `de.json` and its English translation to `en.json` in the same commit. Use Python
(`json.dumps(..., ensure_ascii=False)`) when writing locale files programmatically — never shell
heredocs, which strip non-ASCII characters.

#### Key namespace conventions

Admin GUI (`gui/src/locales/`):

| Namespace | Used for |
|---|---|
| `nav.*` | Sidebar navigation labels; page titles in TopBar |
| `topbar.*` | TopBar actions (e.g. `topbar.logout`) |
| `sidebar.*` | Connection status labels |
| `login.*` | Login view |
| `dashboard.*` | Dashboard view (stats, adapter status, live values, warnings) |
| `datapoints.*` | Data points list + detail view |
| `adapters.*` | Adapter instances view; `adapters.status.*` for badge labels |
| `history.*` | History view |
| `ringbuffer.*` | Monitor / ring-buffer view |
| `logs.*` | Log view |
| `logic.*` | Logic engine view |
| `settings.*` | Settings view |
| `common.*` | Shared across views (save, cancel, delete, error, warning, …) |
| `hierarchy.*` | Hierarchy manager |
| `help.*` | Integrated help drawer (#896) — `HelpButton.vue`/`HelpDrawer.vue` |

Visu SPA (`frontend/src/locales/`):

| Namespace | Used for |
|---|---|
| `login.*`, `pin.*` | Auth views |
| `common.*` | Shared UI strings |
| `widgets.common.*` | Strings shared across widget configs |
| `widgets.<name>.*` | Per-widget config strings |

#### Usage patterns

**Template-only** — no script import needed when `t()` is not called from JS:
```vue
<label>{{ $t('datapoints.form.name') }}</label>
<input :placeholder="$t('datapoints.searchPlaceholder')" />
<button :title="$t('common.delete')">…</button>
```

**Script usage** — import `useI18n` only when `t()` is called in `<script setup>`:
```js
import { useI18n } from 'vue-i18n'
const { t } = useI18n()

// computed properties, functions, error messages:
const label = computed(() => t('adapters.status.connected'))
const msg = t('ringbuffer.queryFailed')
```

Do **not** add `const { t } = useI18n()` if the component only uses `$t()` in its template — TypeScript will flag `t` as declared but never used.

**Parametrized strings** — use named placeholders in the JSON value, pass an object as the second argument:
```json
{ "bindings": "{n} Verknüpfungen", "areasCount": "{n} Bereiche" }
```
```vue
{{ $t('dashboard.adapterStatus.bindings', { n: a.bindings }) }}
{{ $t('widgets.grundriss.areasCount', { n: cfg.areas.length }) }}
```

**Reactive option arrays** — when an array of `{ label, value }` objects is used in a `v-for` select/radio, it must be `computed` so labels update when the locale changes:
```js
// Wrong — labels are frozen at component creation time
const MODES = [{ value: 'a', label: t('key.a') }, …]

// Correct — labels recompute on locale change
const MODES = computed(() => [{ value: 'a', label: t('key.a') }, …])
```

**Pure utility functions** (`utils/`, plain `.js`/`.ts` files without a Vue setup context) cannot call `t()`. Instead, return locale key strings and translate at the callsite:
```js
// utils/adapterStatus.js
export function adapterStatusLabel(a) {
  if (!a.running) return 'adapters.status.inactive'
  if (a.connected) return 'adapters.status.connected'
  return 'adapters.status.running'
}

// In the template:
{{ $t(adapterStatusLabel(a)) }}
```

#### Checklist for new features

When adding a new view, widget config, or significant UI component:

1. Add all user-facing strings to `gui/src/locales/de.json` **and** `en.json` under the appropriate namespace, in the same commit.
2. Use `$t('namespace.key')` in templates; `t('namespace.key')` in script (after `const { t } = useI18n()`).
3. Only add `useI18n()` to a component's script if `t()` is actually called there.
4. Make option/select arrays `computed` if they contain translated labels.
5. Pure utility functions must return keys, not translated strings.
6. Run `npm run build` in `gui/` (and `frontend/` if Visu was touched) — a missing key does not throw at dev time but will surface as `[namespace.key]` in production.

#### Hard-Gate (local + CI)

`./tools/check-i18n-hardcoded-strings.sh` runs two gates on the PR/push diff; both must pass.

**Frontend** (`tools/check_i18n_guard.py`):

1. Changed files under `gui/src` and `frontend/src` with extension `.vue`, `.js`, `.ts` are scanned file-wide for hardcoded user-facing strings outside `$t()` / `t()`.
2. If locale files changed, `de.json` and `en.json` are compared pairwise (`gui/src/locales/` and `frontend/src/locales/`); missing counterpart keys fail the gate.

Allowlisted technical literals are maintained in `tools/i18n-allowlist.txt`. Keep the list minimal and reviewable.

**Backend adapter strings** (`tools/check_adapter_i18n.py`, issue #779): changed files under `obs/adapters/**` and `obs/api/v1/adapters.py` are AST-scanned — any `_publish_status(...)` / `TestResult(...)` call (and the thin wrappers around them) whose `detail` is a non-empty **string literal** must also pass a stable `code=` / `detail_code=`, and every referenced code must exist in both `en.json` and `de.json`. Dynamic fallbacks (f-strings, variables, `str(exc)`) are allowed without a code.

##### Backend adapter status / schema strings (issue #779)

Adapter status details and config-schema labels are user-facing and must use locale keys, **not** German literals:

- **Status details** — `_publish_status(connected, detail, *, code=..., params=...)` emits a stable `code` (key suffix under `adapters.statusDetail.*`) plus interpolation `params`; the frontend translates it via `adapterStatusDetailText()` in `gui/src/utils/adapterStatus.js`. `detail` stays as the non-localized fallback for genuinely dynamic text. `TestResult` works the same way via `detail_code` / `adapters.testResult.*`.
- **Schema labels** — `gui/src/components/adapters/SchemaForm.vue` prefers `adapters.schema.<ADAPTER_TYPE>.<field>.{title,description}` over the backend Pydantic `Field(title/description=)`. Add keys for every field of any `SchemaForm`-rendered adapter (KNX & Anwesenheit use custom forms). `<ADAPTER_TYPE>` is the registry type string (e.g. `HOME_ASSISTANT`, `MODBUS_TCP`).

##### `gui/src/utils/hierarchyDepthOptions.js`

This utility builds option labels that mix runtime tree node names with translated structural level names. It accepts an optional `t` function from the caller. Composite labels are assembled from translated parts and runtime data using local variables (not `label:` assignments) to stay clean of the i18n guard ASSIGN_RE scan. Call it from a `computed()` and pass `t` to keep labels reactive on locale changes.

#### E2E tests (Playwright) and locale

The Playwright suite lives in `tests/gui/` and requires a running full stack (backend + both frontends, typically via `docker compose up`). Run with `npx playwright test` from `tests/gui/`.

**Locale requirement:** `tests/gui/playwright.config.ts` sets `locale: 'de'` in the global `use` config. This tells Playwright's Chromium to simulate a German browser (`navigator.language = 'de'`), so `detectLocale()` always picks German and all test assertions against German strings work. Do not remove this setting — without it every test that checks a translated string will fail when run on a machine with an English OS/browser.

#### Adding a new locale

1. Add `src/locales/<lang>.json` (copy `de.json` as a starting point)
2. Import it in `i18n.js` / `i18n.ts` and add to `messages` + `SUPPORTED_LOCALES`
3. Run `wlc push gui-admin` to upload source; community translates on Weblate; `wlc pull gui-admin` to pull back

**i18n-guard and non-ASCII language names:** The `label` field in `SUPPORTED_LOCALES` holds the native name of the language (e.g. `Español`, `Français`). These are intentionally hardcoded — `$t()` cannot be used here because the locale has not been bootstrapped yet when `SUPPORTED_LOCALES` is evaluated. The i18n-guard passes pure-ASCII names automatically (e.g. `Italiano`, `Schweizerdeutsch`) via its technical-token check, but **names containing non-ASCII characters** (accented letters, ñ, ç, etc.) must be added to `tools/i18n-allowlist.txt` with a short comment. Do this in the same commit that introduces the new locale.

**Weblate** components are named `gui-admin` (Admin GUI) and `frontend-visu` (Visu SPA) under the `openbridgeserver` project on [hosted.weblate.org](https://hosted.weblate.org/projects/openbridgeserver/). Source language is `de`; file format is `JSON (simple)`. CLI tool: `pip install wlc`; credentials in `~/.config/weblate` or via `WLC_URL` / `WLC_KEY` env vars.

#### Help site translations (Weblate) — #896

The `help/` VitePress site (issue #896 — no dedicated architecture doc yet, this section is the reference) is content, not UI strings, so it doesn't fit the `de.json`/`en.json` pattern above. Weblate supports it via a different mechanism — see `.weblate` for the exact "Component discovery" add-on configuration (not wired up yet as of this writing; `.weblate` documents the plan for whoever sets up the Weblate-side component).

**Unlike `gui-admin`/`frontend-visu` above, English (not German) is the Weblate source language for the help site.** Every help page is authored in both German and English by hand from the start (not translated from one into the other), so translators working on additional languages need a source they can read without German — English. German is still a completely normal Weblate *target* language for the help site (same as for `gui-admin`/`frontend-visu`), it just starts out already complete since it's hand-authored alongside English. This is why `help/*.md` content lives under `help/de/...` and `help/en/...` symmetrically — both prefixed, no unprefixed "root" locale — unlike `gui/src/locales/de.json` having no directory-prefix equivalent to worry about. The backend redirects the bare `/help/` to `/help/de/` (see `obs/main.py`) since VitePress does not pick a default locale for you once there's no root locale.

**The one rule that matters for anyone editing `help/*.md` by hand or reviewing a Weblate-sourced translation:**

Every `help_id` lives *inside* the heading it belongs to, as an explicit anchor:

```md
## Zeitzone, Datums- und Zeitformat {#settings-general}
```

If Weblate (or a human translator) changes or drops the `{#settings-general}` part while translating the heading text, that locale's `help_id` stops resolving — the Admin-GUI's `HelpButton` for that section would show "no help available" for that language. `help/scripts/generate-help-index.mjs` itself only *warns* (non-blocking) about this, but the help-contract gate below turns the same finding into a CI failure, so a dropped anchor cannot reach main unnoticed. When reviewing a Weblate-translated heading, always verify the `{#...}` suffix survived unchanged.

#### Help contract gate — #1183

`tools/check_help_contract.py` (workflow `.github/workflows/help-contract.yml`) is the completeness gate for documentation, next to `check_authz_contract.py` for routes and `check_i18n_guard.py` for strings. It enumerates the UI surfaces that must be documented from the registries that already define them, derives the `help_id` each is expected to carry, and fails CI when that id has no help page — so a new view, widget type, or skin cannot go green without either help content or an explicit, justified exemption.

| Surface | Enumerated from | Expected `help_id` |
|---|---|---|
| Admin route | `gui/src/router/index.js` (`routes[]`, named routes only) | `route.meta.helpId` |
| Visu widget type | `frontend/src/widgets/*/index.ts` (`WidgetRegistry.register`) | `widget-<kebab-case type>` |
| Logic function block | `obs.logic.registry.BUILTIN_NODE_TYPES` (excluding `hidden_from_palette`) | `NodeTypeDef.help_id` |
| Skin | `<obs-visu-skins>/packages/skins/*/manifest.json` | `skin-<kebab-case name>` |

Routes and Logic blocks declare their id explicitly because it is live wiring, not gate-only metadata: `TopBar.vue` renders the page-level help button from `route.meta.helpId`, and `NodePalette.vue` renders a block's button from `nt.help_id`, served by the backend as part of the node type definition (`obs/logic/models.py::NodeTypeDef.help_id`). These ids are not computable from the type name — `scale` is documented as `logic-block-math-map`, `gate` as `logic-block-gate` — so the gate reads the declared value and checks that. A palette-visible block that declares none renders no button, so no user meets a dead link, but it ships undocumented: the gate reports it, and it needs either a help section or an allowlist entry with a reason. **Adding a Logic function block without a help section fails CI.** Widgets and skins, which have no such declaration, still follow the naming convention in the table.

`hidden_from_palette` blocks are excluded by rule rather than by allowlist: the palette is the only place a block can be picked from, so one it never offers is not a surface anyone can land on (today, the two legacy notification blocks).

On top of coverage the gate enforces two things the generator does not: every `help_id` literally referenced from `gui/src` or `frontend/src` must exist in the index (no broken help links — the dynamic `:help-id="expr"` form is out of reach and is skipped), and a `help_id` present in one locale but not another fails instead of warning.

**Everything the gate reads, it reads from a real parse.** `tools/scan-help-declarations.mjs` parses the frontends with `@babel/parser` (JavaScript and TypeScript) and `@vue/compiler-sfc` (single-file components), and `tools/rendered-help-ids.mjs` builds the help site and reports the heading ids VitePress actually emitted, which the gate compares against the generated `help-index.json`. Neither reimplements a language: an earlier version scanned both with regexes, and review after review found the next construct it misread — quoted property keys, a comment after a closing quote, a regex holding a quote, `${…}` expressions, spreads, shorthand properties, a CSS custom property shaped like a JS one; on the Markdown side fenced code, HTML comments, raw HTML blocks, escaped braces, frontmatter, indented headings. A parser has no special cases for those, and a build has no opinion about them at all.

Where a declaration cannot be resolved to a literal — a route `name`, a `children` array, or a widget registration's `type` given by a constant — the gate **fails closed** with the file and line rather than skipping it. A skipped declaration is the one outcome a coverage gate must never produce: the surface ships and the run reports success.

The help build writes to a temporary directory, never to `help_dist/` — three integration tests in `tests/integration/test_visu_static_files.py` assert that directory is absent, so a stray build breaks them. (That is also why `cd help && npm run build`, used for local preview, should be followed by `rm -rf help_dist`.)

Skins live in the separate `obs-visu-skins` repository. Without `--skins-dir` (or `OBS_VISU_SKINS_DIR`) pointing at a checkout, the gate reports that surface as *not checked* rather than passing it silently; CI does not check skins today.

Deliberately undocumented surfaces belong in `tools/help-contract-allowlist.txt` as `<route|widget|logic-block|skin>:<name>  # reason`, mirroring `tools/i18n-allowlist.txt`. The reason is mandatory, and the list is validated back against reality: an entry for a surface that no longer exists — or for one that meanwhile *is* documented — fails too, so it cannot rot into a blanket exemption. The Visu widget types are currently listed there as tracked debt; each entry disappears as its `{#widget-<type>}` section is written.

Run it before pushing anything that adds a route, a widget type, a Logic function block, or help content:

```bash
python tools/check_help_contract.py
```

## Architecture

### Startup Sequence (`obs/main.py`)

Services initialize in this fixed order (reverse-order shutdown):
0. Log buffer (`LogBufferHandler.install`) — attached to root logger before the async startup; broadcasts all log records via WebSocket
1. SQLite DB + migrations
2. EventBus (async pub/sub)
3. MQTT client (connects to Mosquitto)
4. DataPoint Registry (loads from DB)
5. RingBuffer
6. History plugin
7. WebSocket Manager
8. WriteRouter (MQTT `dp/{uuid}/set` → adapters; cross-protocol propagation; re-sends the system
   DataPoint values to every adapter instance that (re)connects, subscribed before step 10, #1370)
9. KNX health diagnostics (`init_knx_health` from `obs/knx_health/service.py`, #1474) — before the
   adapters, so every KNX instance installs its cEMI observer when it connects; stopped after them
10. Protocol adapters (`@register` decorator triggers self-registration on import)
11. Logic Engine
12. Autobackup Scheduler (`init_autobackup_scheduler` from `obs/api/v1/autobackup.py`)
13. DB maintenance scheduler (`obs/db/maintenance.py`)
14. Update check (`init_update_service` from `obs/update/service.py`, issue #1370) — publishes the
    read-only system DataPoints of `obs/core/system_datapoints.py` (created by the DataPoint
    Registry on every load) and schedules the first GitHub check a random 0–719 minutes later.
    `update_check.enabled: false` in `config.yaml` turns every request to GitHub off; the
    integration test session does that.
14. Telemetry (`init_telemetry_service` from `obs/telemetry/scheduler.py`, issue #1235) — opt-in
    usage statistics. Without an administrator's consent no request leaves the host;
    `telemetry.enabled: false` switches it off for good and hides the question in the Admin GUI,
    which the integration test session and the E2E stack rely on. A payload key may only be added
    together with `ALLOWED_KEYS`, the JSON schema in `tests/contracts/` and in
    `open-bridge-project/openbridge-www` (the server first), the help page and the privacy policy.

### Core Data Flow

```
Protocol Adapter → DataValueEvent (EventBus) → [Registry, RingBuffer, History, WebSocket, WriteRouter]
                                                       ↓
                                               DEST/BOTH Bindings → other adapters
```

- **DataPoint**: a named, typed value with a stable UUID. MQTT topic `dp/{uuid}/value`.
- **AdapterBinding**: connects a DataPoint to a protocol endpoint. `direction` is `SOURCE` (reads), `DEST` (writes), or `BOTH`.
- **WriteRouter**: when a SOURCE/BOTH binding fires a `DataValueEvent`, the router automatically writes to all DEST/BOTH bindings of the same DataPoint (skipping the originating binding to prevent loops). Also handles `dp/{uuid}/set` MQTT writes from external clients.

### Registry Pattern

All major subsystems use the same singleton pattern:
- `init_*()` constructs and stores a module-level singleton
- `get_*()` retrieves it (raises `RuntimeError` if not initialized)

Adapters self-register at import time via `@register` (from `obs/adapters/registry.py`). The adapter import block in `obs/main.py` is therefore the authoritative list of enabled adapters.

### Adding a New Adapter

1. Create `obs/adapters/<name>/adapter.py`
2. Subclass `AdapterBase`, set `adapter_type`, `config_schema`, `binding_config_schema`
3. Implement `connect`, `disconnect`, `read`, `write`
4. Decorate the class with `@register`
5. Add the import to the adapter block in `obs/main.py`

### Logic Function Blocks

Built-in Logic function blocks live in one module per block under `obs/logic/nodes/<category>/`,
each exporting a single `NODE_TYPE`. The category package name always equals the node's `category`
field, and each category `__init__.py` exports its own `NODE_TYPES` tuple. `obs/logic/registry.py`
combines those tuples into the public catalogue (`BUILTIN_NODE_TYPES`, `NODE_TYPE_REGISTRY`,
`get_node_type`, `list_node_types`); `obs/logic/node_types.py` is a deprecated compatibility facade
that only re-exports them.

Node behaviour stays in the two documented shared handlers — `GraphExecutor._eval_node`
(`obs/logic/executor.py`, per-tick evaluation) and `LogicManager` (`obs/logic/manager.py`,
scheduling and side-effect orchestration). Node-specific branches elsewhere are not allowed.

**Adding a new block** touches its own module, one category `__init__.py`, `obs/logic/capabilities.py`,
the dispatcher and its focused tests under `tests/unit/logic/nodes/<category>/`. The complete
contract, dependency rules and step-by-step procedure are in
[`docs/architecture/logic-nodes.md`](architecture/logic-nodes.md); the guardrails are enforced by
`tests/unit/logic/test_node_architecture.py` and `tests/unit/logic/test_node_registry.py`.

### Configuration

Priority (highest → lowest): environment variables → `config.yaml` → built-in defaults.

Env var pattern: `OBS_<SECTION>__<KEY>` (double underscore for nesting), e.g.:
- `OBS_MQTT__HOST=192.168.1.10`
- `OBS_SECURITY__JWT_SECRET=...`
- `OBS_DATABASE__PATH=/data/obs.db`

History backend is configured at runtime via the Admin UI (stored in `app_settings` table), not in `config.yaml`.

### Authentication

Dual-auth: JWT Bearer token (`Authorization: Bearer {token}`) and API Key (`X-API-Key: {key}`). Default credentials: `admin` / `admin`.

### Test Structure

| Directory | Scope | External deps |
|---|---|---|
| `tests/unit/` | Pure logic (converter, models, DPT registry, etc.) | None |
| `tests/adapters/` | Adapter unit tests with mocked EventBus | None |
| `tests/contracts/` | External library API surface contracts (see below) | None |
| `tests/integration/` | Full FastAPI app + real SQLite + real MQTT | Docker (Mosquitto) |

Integration tests spin up a `eclipse-mosquitto` Docker container on port 18830 automatically via the session-scoped `mosquitto_port` fixture. The `make_binding()` helper in `tests/adapters/conftest.py` creates mock bindings for adapter tests.

#### Contract tests (`tests/contracts/`)

One file per external library. Each test verifies the exact import paths and API surface that OBS uses — constructor parameter names, method signatures, return types. They run without Docker and complete in ~2 seconds.

**Purpose:** catch breaking changes when Renovate/Dependabot bumps a dependency. A library that renames a constructor parameter (e.g. `aiomqtt` 1.x→2.x changed `host=` to `hostname=`) will fail a contract test immediately rather than failing silently at runtime.

| File | Library | Key checks |
|---|---|---|
| `test_aiomqtt_contract.py` | `aiomqtt` | `Client(hostname=, port=, username=, password=)`, `publish/subscribe/messages`, `Message` fields |
| `test_astral_contract.py` | `astral` | `LocationInfo.observer`, `sun()` keys, `SunDirection`, `time_at_elevation()` |
| `test_croniter_contract.py` | `croniter` | `croniter(expr, now).get_next(datetime)` on the canonical form `obs.logic.cron_dialect` hands it (explicit lists, second last, #1567) and DST transitions in `Europe/Zurich`; the dialect itself is pinned by `tests/unit/logic/test_cron_dialect.py`, the migration by `test_cron_migration.py` against croniter 6.2.4 fire times |
| `test_fastapi_contract.py` | `fastapi` | Routing, 422 response shape (`detail` list with `loc`/`msg`), `HTTPException`, `APIRouter` |
| `test_holidays_contract.py` | `holidays` | `country_holidays()`, `.items()`, date membership, `subdiv` kwarg |
| `test_jose_contract.py` | `python-jose` | `jwt.encode/decode` roundtrip, `JWTError`, expiry handling |
| `test_pydantic_contract.py` | `pydantic` | v2 APIs: `model_dump()`, `model_validate()`, `field_validator(mode=)`, `model_config` |
| `test_pymodbus_contract.py` | `pymodbus` | Import path `from pymodbus.client import Async*`, all read/write method names, `connected`; TLS: `CommParams` TLS fields, MBAP-over-TLS subclass keeps preset `comm_params` and uses `FramerSocket`, `ctx.call_create` |
| `test_slowapi_contract.py` | `slowapi` | `Limiter`, `_rate_limit_exceeded_handler`, `RateLimitExceeded` |
| `test_socketio_contract.py` | `python-socketio` | `AsyncClient`, `@sio.event`, `connect/emit/disconnect` as coroutines |
| `test_xknx_contract.py` | `xknx` | `Telegram`, `GroupAddress`, `DPTArray/DPTBinary`, APCI types |
| `test_icalendar_contract.py` | `icalendar` + `recurring_ical_events` | `Calendar.from_ical()`, `component.name`, `component.get()`, `of(cal).between(start, end)` |
| `test_pysnmp_contract.py` | `pysnmp` | `getCmd/setCmd/nextCmd`, `CommunityData`, `UsmUserData`, `UdpTransportTarget`, `ObjectType/ObjectIdentity`; tries v6 path (`hlapi.v3arch.asyncio`) first, falls back to v5 (`hlapi.asyncio`) |

#### Response shape helpers (`tests/integration/conftest.py`)

`assert_datapoint_shape()`, `assert_datapoint_page_shape()`, `assert_value_out_shape()`, `assert_auth_token_shape()` — call these after any integration test that reads a response body to verify all expected fields are present. Catches silent Pydantic/FastAPI serialization regressions that still return HTTP 200.

#### Dependency version bounds

`requirements.txt` caps all volatile libraries at the next major version (e.g. `pydantic>=2.13.3,<3`, `aiomqtt>=2.5.1,<3`). Renovate PRs are therefore scoped to minor/patch upgrades by default; a deliberate edit is required to cross a major version boundary. Coverage config lives in `.coveragerc`.

### Linting

`ruff` is the sole linter/formatter. Config in `.ruff.toml`: line length 150, target Python 3.13. Run `./tools/lint.sh --check` for the exact same lint path as GitHub CI, or `./tools/lint.sh --fix` for local autofix. Tests have relaxed rules (no `assert` warnings, no type annotations required, no docstrings). Contract tests (`tests/contracts/`) additionally suppress E402 (module-level import not at top of file) because `pytest.importorskip()` must precede the library imports it guards — a standard pytest pattern.

## Release & CI

### Workflows

PR/branch quality workflows:

| Workflow | Purpose |
|---|---|
| `.github/workflows/lint.yml` | Ruff lint + format-check via `./tools/lint.sh --check` |
| `.github/workflows/unittest.yml` | Python test matrix + coverage upload |
| `.github/workflows/e2e.yml` | Full-stack Playwright E2E |
| `.github/workflows/i18n-guard.yml` | Hard gate for i18n in changed frontend files + locale parity checks |

GitHub CI enforcement (required for merge gate):

1. Open `Settings` → `Branches` in `open-bridge-project/openbridgeserver`.
2. Edit the branch protection rule for `main`.
3. Enable `Require status checks to pass before merging`.
4. Add `i18n-guard` as a required status check.

Two workflows run on every tag push (`push: tags: '*'`):

| Workflow | Purpose |
|---|---|
| `.github/workflows/release.yml` | Creates the GitHub release, builds and pushes the Docker image to GHCR |
| `.github/workflows/lxc-template.yml` | Builds the Proxmox LXC template and app bundle, uploads both as release assets |

`lxc-template.yml` never creates a release — it only uploads assets to the release that `release.yml` already created. The LXC build takes several minutes, so no race condition exists.

### Update channels

The repository `open-bridge-project/openbridgeserver-ops` holds one manifest per update channel under
`channels/<channel>.json`, one channel per kind of build (#1639):

| Channel | Holds | Written by |
|---|---|---|
| `canary` | latest nightly, version `nightly-YYYYMMDD` | `nightly-docker.yml` (docker block), `nightly-lxc.yml` (lxc block) |
| `staging` | latest RC, `YYYY.M.P-RC<n>` | `release.yml` (docker), `lxc-template.yml` (lxc) on an RC tag |
| `stable` | latest release, `YYYY.M.P` | the same two workflows on a release tag — the tag is the approval |

- All four workflows go through `.github/actions/update-ops-manifest`, which runs `tools/ops_manifest_patch.py` and pushes with the deploy key `OPS_REPO_DEPLOY_KEY` (without the secret the step is skipped).
- `ops_manifest_patch.py` refuses a build of another kind (no RC or nightly in `stable`, no nightly in `staging`) and stamps the version into every block it writes. A version older than the channel's (a patch of an older line) leaves the file alone with a `::warning::`, so the release itself stays green.
- `scripts/obs-update --channel=<name>` reads only the lxc block and refuses a manifest whose top-level `version` differs from the lxc block's — the window between the docker and the lxc write, or a failed second write.
- Rollback: `rollback.yml` ("Roll back channel") in the ops repo, for every channel. Without a `ref` it takes the newest earlier complete build with another version and checks the same kind rules. There is no promotion between channels any more.

### Versioning

- The version is derived from the **topmost `## ` headline in `RELEASENOTES.md`**, with the RC suffix (e.g. `-RC1`) appended from the git tag when applicable.
- `obs/version` is committed to the repo as `dev-version` (indicates a local dev environment). Both `release.yml` and `lxc-template.yml` overwrite it with the real version at build time before packaging.
- `obs/__init__.py` reads `obs/version` at import time to expose `__version__`. Do not hardcode the version there.
- To start a new release cycle: add a new `## <version>` headline at the top of `RELEASENOTES.md`. No other file needs to change.

### Docker Image Tags

| Release type | Tags applied |
|---|---|
| Stable release | `latest`, `<version>`, `<short-git-hash>` |
| Release candidate | `<version-RC#>`, `<short-git-hash>` |

RCs never receive the `latest` tag.

### LXC Template

- Base OS: **Ubuntu 26.04 LTS (Resolute)** — chosen for native Python 3.14 support
- The build job runs as a **matrix** (two parallel jobs): `amd64` on `ubuntu-latest`, `arm64` on `ubuntu-24.04-arm` (native runner — no QEMU)
  - `amd64` uses `archive.ubuntu.com`; `arm64` uses `ports.ubuntu.com/ubuntu-ports` (including security updates)
- Three release assets are produced:
  - `openbridgeserver-lxc_<version>_amd64.tar.zst` — full Proxmox CT template (x86-64)
  - `openbridgeserver-lxc_<version>_arm64.tar.zst` — full Proxmox CT template (ARM64)
  - `openbridgeserver-app-bundle_<version>.tar.gz` — arch-agnostic app archive (`obs/`, `gui_dist/`, `frontend_dist/`, `help_dist/`, `requirements.txt`, `obs-update`) used for in-place updates; built once from the amd64 job
- App installs to `/opt/obs/`, Python venv at `/opt/obs/venv/`, data volume at `/data/`
- Installed version tracked in `/opt/obs/version` (written by `obs-update` after each install)
- `/opt/obs/install-kind` holds `lxc` (the Docker image sets `OBS_INSTALL_KIND=docker` instead); `obs/core/platform_info.py` reads it. The template build writes it, the app bundle must not contain it, so `obs-update` never touches it
- `obs-update` script at `/usr/local/bin/obs-update` presents an interactive version picker (all RCs + up to two stable releases, sorted semantically; `--nightly` adds the nightlies). `--channel=<canary|staging|stable>` installs a channel's build without asking (see "Update channels"), `--help` lists the options. It self-updates on every install by copying the `obs-update` from the extracted bundle.

#### Mosquitto in the LXC template

Mosquitto is installed as a systemd service alongside OBS. Key paths:

| Path | Purpose |
|---|---|
| `/etc/mosquitto/mosquitto.conf` | Broker config (no anonymous, MQTT 1883, WebSocket 9001) |
| `/etc/mosquitto/passwd` | Password file managed by OBS |
| `/etc/obs.env` | Runtime environment vars including generated MQTT credentials |
| `/opt/obs/obs-first-boot.sh` | First-boot credential generator |

**First-boot credential setup:** `obs-first-boot.service` is a oneshot unit that runs once before `mosquitto.service` and `obs.service` on the first boot. It generates a 32-character random MQTT password, creates the Mosquitto passwd file for the `obs` service account, and appends all `OBS_MQTT__*` / `OBS_MOSQUITTO__*` / `OBS_SECURITY__*` variables to `/etc/obs.env`. A flag file `/etc/obs-first-boot-done` prevents it from running again on subsequent boots.

OBS reloads Mosquitto after passwd file changes via `OBS_MOSQUITTO__RELOAD_COMMAND=systemctl reload mosquitto`.

#### Logs in the LXC template — issue #1555

The journal is the only log store: `/etc/systemd/journald.conf.d/obs.conf` caps it at
`SystemMaxUse=200M` and sets `ForwardToSyslog=no`, and the install stage purges `rsyslog` if the
base system contains it; it would otherwise copy every journal line into a
`/var/log/syslog` that logrotate only rotates daily. Both the release workflow
(`.github/workflows/lxc-template.yml`) and `tools/_lxc-inner.sh` carry this block, in their install
stage rather than the cached base system so a cached build picks it up;
`tests/unit/test_disk_space.py` checks both copies. In OBS itself, per-value messages (value
events, telegrams, writes) belong on DEBUG, guarded by `tests/adapters/test_log_volume.py`, and
`obs/db/disk_space.py` logs an error when less than 100 MiB are free next to the database.

#### owserver (1-Wire) in the LXC template — issue #1040

`owserver` (the OWFS 1-Wire bus server the `ONEWIRE` adapter talks to via `pyownet`, see #6) is
installed alongside Mosquitto but, unlike Mosquitto, is **opt-in**: an idle, unconfigured `owserver`
wastes resources on the small hosts OBS often runs on, so the packaged `owserver.service` only
actually starts once an admin has configured a 1-Wire bus master.

| Path | Purpose |
|---|---|
| `/etc/systemd/system/owserver.service.d/override.conf` | Drop-in that gates the packaged unit — does not replace its `ExecStart=`, so package upgrades keep working |
| `/etc/systemd/system/owserver.socket.d/override.conf` | Binds the packaged, always-enabled `owserver.socket` to `127.0.0.1:4304` instead of all interfaces — owserver has no authentication (#1288). With socket activation owserver ignores the port from `/etc/owfs.conf`, so `OBS_ONEWIRE__PORT` has no effect in the LXC; change the socket instead |
| `scripts/obs-onewire-should-run.sh` | `ExecCondition=` — exits 0 only if `OBS_ONEWIRE__USB_ALL=true` or `OBS_ONEWIRE__PBM_DEVICES` is set in `/etc/obs.env` |
| `scripts/obs-onewire-configure.sh` | `ExecStartPre=` — (re)generates `/etc/owfs.conf` from those same env vars on every start attempt |
| `/etc/obs.env` | Same file as the MQTT credentials; `OBS_ONEWIRE__*` lines ship commented out |

Both scripts are shared verbatim with the Docker sidecar image (`tools/docker/owserver.Dockerfile`)
— one script, two consumers. To enable 1-Wire on an installed LXC: uncomment/add the relevant
`OBS_ONEWIRE__*` lines in `/etc/obs.env`, then `systemctl restart owserver` (systemd re-evaluates
`ExecCondition` on every start attempt, so there is no first-boot-only flag file to worry about).

**Env vars:**
- `OBS_ONEWIRE__USB_ALL=true` → `server: usb = all` (plain USB busmasters, e.g. DS9490)
- `OBS_ONEWIRE__PBM_DEVICES=/dev/serial/by-id/...` → one `server: pbm = <path>` line per
  comma-separated entry (ElabNET PBM). Use a stable `/dev/serial/by-id/...` path, not
  `/dev/ttyUSB0` — the latter can shift across reboots or when other serial devices are attached.
- `OBS_ONEWIRE__PORT` → optional, defaults to `4304` (owserver's own historical default, matches the
  `ONEWIRE` adapter's default `port` config field)

**Proxmox host-side USB/serial passthrough** (not automatable from inside the container — hardware
topology is host-specific): both a `lxc.mount.entry` **and** the matching `lxc.cgroup2.devices.allow`
cgroup rule are required — the mount alone is not sufficient and this is easy to forget. Confirmed
against real hardware: a plain USB busmaster needs its `/dev/bus/usb/BBB/DDD` node passed through; the
ElabNET PBM enumerates as an FTDI serial device and needs its `/dev/serial/by-id/...` path passed
through (mapped to e.g. `/dev/ttyUSB0` inside the container).

**Docker Compose equivalent:** the `owserver` service in `docker-compose.yml` is gated by a Compose
profile (`profiles: ["onewire"]`) instead of `ExecCondition`, activated via
`COMPOSE_PROFILES=onewire`. See the comments in `docker-compose.yml` and `.env.example`.

### Release Notes

`RELEASENOTES_FOOTER.md` contains an invisible HTML comment `<!-- LXC_INSERT -->` that marks where the LXC checksum block is injected by `lxc-template.yml`. Do not remove this marker.

Within each section of a version's changelog (`### Breaking changes`, `### New features`, `### Fixes`, etc.), entries must be sorted alphabetically by their leading component label (e.g. `Admin GUI/Visu:` before `Logic Engine/Admin GUI:`). When adding a new entry, insert it at the alphabetically correct position rather than appending it at the end.
