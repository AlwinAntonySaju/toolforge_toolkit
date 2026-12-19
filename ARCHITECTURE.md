# Deployr — Architecture & Function Reference

> One-click deployment platform for **Wikimedia Toolforge**. Paste (or pick) a
> repository, hit **Deploy**, and Deployr SSHes into the tool's Toolforge VM,
> ships the code, wires up the database credentials, builds the virtualenv, and
> (re)starts the webservice — all driven from a Codex-styled web dashboard.

---

## 1. The plan (what this is and why)

Deploying a tool to Toolforge by hand means: SSH to the bastion → `become <tool>`
→ pull code → build a venv (via a Kubernetes job on modern Toolforge) → restart the
webservice. Every maintainer repeats this. **Deployr turns that into a button.**

- **Frontend** (`frontend/`) — a no-build dashboard. Lists deployable tools, lets
  you add one by pasting a repo URL, and exposes Deploy / Start / Stop / Restart /
  Status per tool, with a live log console.
- **Backend** (`app.py` + `routes/` + `services/`) — a Flask API that does the real
  work over SSH/SCP against the Toolforge bastion (`login.toolforge.org`).
- **Catalogue DB** (`db.py`, MariaDB/MySQL) — stores the list of tools ("which repos
  can I deploy"), so the catalogue is persistent and editable, not hardcoded.
- **CD bootstrap** (`github_pr_creator.py` + `*_cd.yml`) — optionally opens a PR on the
  target repo adding a GitHub Actions workflow, so future pushes auto-deploy.

Two separate databases are involved — don't confuse them:

| | Purpose | Where |
|---|---|---|
| **Deployr catalogue DB** (`deployr.tools`) | Deployr's own list of deployable tools | Local MariaDB/MySQL (`db.py`) |
| **A tool's ToolsDB** | The deployed app's own data, creds in `replica.my.cnf` | On the tool's Toolforge VM, wired into its `.env` at deploy time |

---

## 2. Architecture at a glance

```
┌──────────────────────────────┐         ┌──────────────────────────────────────┐
│  Browser (frontend/)         │  HTTP   │  Flask backend (app.py)                │
│  index.html · app.js · CSS   │ ──────► │  ┌─────────── routes/ ─────────────┐   │
│  - lists tools               │  /api/* │  │ tools.py    config.py           │   │
│  - Deploy / Start / Stop     │ ◄────── │  │ deploy.py   webservice.py       │   │
│  - live log console          │  JSON   │  └─────────────┬───────────────────┘   │
└──────────────────────────────┘         │   ┌────────────┴── services/ ──────┐   │
                                          │   │ components_svc  ssh_service    │   │
        ┌─────────────────────┐           │   │ config_service                 │   │
        │ deployr.tools (DB)  │◄──────────┤   └────────────┬───────────────────┘   │
        │ SQLite / MariaDB    │  db.py    │                │ ssh                   │
        └─────────────────────┘           └────────────────┼───────────────────────┘
                                                            ▼
                                          ┌──────────────────────────────────────┐
                                          │  Toolforge bastion → tool VM          │
                                          │  /data/project/<tool>/www/python/src  │
                                          │  replica.my.cnf → .env · venv · k8s   │
                                          └──────────────────────────────────────┘
```

---

## 3. Project layout

```
toolforge_toolkit/
├── app.py                      # Flask entry point: registers blueprints, serves the UI
├── db.py                       # Catalogue DB layer (schema, seed, CRUD, URL parsing)
├── github_pr_creator.py        # Opens a server/Procfile PR on the target repo
├── requirements.txt            # Flask, SQLAlchemy, PyMySQL, PyYAML, etc.
├── routes/                     # HTTP layer (thin Flask blueprints)
│   ├── tools.py                #   /api/tools*       (catalogue CRUD + inspect)
│   ├── config.py               #   /api/config*, /api/test-connection
│   ├── deploy.py               #   /api/deploy, /api/components/*
│   └── webservice.py           #   /api/webservice/*
├── services/                   # Business logic (no Flask imports)
│   ├── components_service.py   #   toolforge.yaml v1beta1 build, config, & deploy
│   ├── ssh_service.py          #   ssh command construction + execution
│   └── config_service.py       #   ~/.toolforge_config.json read/write + key check
└── frontend/                   # Dashboard (vanilla HTML/CSS/JS, no build step)
    └── index.html · styles.css · app.js
```

---

## 4. The deploy flow, end to end

What happens when you click **Deploy** on a card:

```mermaid
sequenceDiagram
    participant UI as Browser (app.js)
    participant API as routes/deploy.py
    participant SVC as services/components_service.py
    participant TF as Toolforge VM (over SSH)

    UI->>API: POST /api/deploy {url, tool_name, runtime, ...}
    API->>SVC: deploy_component(config, params, env_vars)
    SVC->>SVC: verify_and_read_ssh_key()
    SVC->>TF: ssh "echo ready"
    SVC->>SVC: build_toolforge_config() + render_toolforge_yaml()
    SVC->>TF: ssh (as tool) toolforge config create
    opt env_vars provided
        SVC->>TF: ssh (as tool) toolforge envvars create ...
    end
    SVC->>TF: curl Components API /deployment?force-build=true&force-run=true
    SVC-->>API: {success, logs[], deployment_id, status, yaml, url}
    API-->>UI: JSON → streamed into the log console
```

---

## 5. Backend function reference

### `app.py`
| Function | Does |
|---|---|
| *(module)* | Creates the Flask app with `static_folder=frontend`, registers the 4 blueprints. |
| `index()` | Serves the dashboard (`frontend/index.html`) at `/`. |
| `api_info()` | JSON API discovery banner at `/api` (status + endpoint list). |

### `routes/tools.py` — catalogue API
| Function | Endpoint | Does |
|---|---|---|
| *(import)* | — | Runs `db.init_db()` once; sets `DB_OK` (degrades gracefully if DB down). |
| `_enrich_from_github(owner, repo)` | — | Best-effort GitHub API fetch: description, language, default branch, name. |
| `list_tools_endpoint()` | `GET /api/tools` | Returns the catalogue from the DB. |
| `inspect_tool_endpoint()` | `POST /api/tools/inspect` | Parses a pasted URL + GitHub enrichment, returns a draft record (not saved). |
| `create_tool_endpoint()` | `POST /api/tools` | Upserts a tool (auto-fills `repo`/`url`, dedupes the slug id). |
| `delete_tool_endpoint(tid)` | `DELETE /api/tools/<id>` | Removes a tool. |

### `routes/config.py` — connection config
| Function | Endpoint | Does |
|---|---|---|
| `get_config_endpoint()` | `GET /api/config` | Returns `{username, tool_name, ssh_key, bastion_host}`. |
| `save_config_endpoint()` | `POST /api/config` | Updates the saved config (only the fields supplied). |
| `test_connection_endpoint()` | `POST /api/test-connection` | Verifies the SSH key is readable and the bastion responds to `echo ready`. |

### `routes/webservice.py` — lifecycle
| Function | Endpoint | Does |
|---|---|---|
| `webservice_status()` | `GET /api/webservice/status` | Runs `toolforge webservice status` as the configured tool. |
| `webservice_control()` | `POST /api/webservice/control` | `start` / `stop` / `restart` the webservice. |

### `routes/deploy.py`
| Function | Endpoint | Does |
|---|---|---|
| `deploy_endpoint()` | `POST /api/deploy` | Validates `url` + config, applies per-request overrides, calls `deploy_component`. |

### `services/components_service.py`
| Function | Does |
|---|---|
| `build_toolforge_config(params)` / `render_toolforge_yaml(cfg)` | Builds and serializes a `v1beta1` `toolforge.yaml` dict. |
| `detect_stack_from_github(owner, repo, branch)` | Inspects GitHub repo root to infer runtime, start command, and port. |
| `check_http_server_in_repo(...)` | Checks whether `gunicorn` or `serve` is present in the target GitHub repo. |
| `deploy_component(config, params, env_vars)` | End-to-end deploy: key check → bastion check → `toolforge config create` → `toolforge envvars create` → Components API deployment trigger. |

### `services/ssh_service.py`
| Function | Does |
|---|---|
| `get_ssh_cmd_base(config, tty)` | Builds the `ssh` command (key, `BatchMode=yes`, no host-key prompts, `user@bastion`). |
| `run_ssh_command_capture(config, command, as_tool)` | Runs a remote command (optionally `sudo -i -u tools.<tool>`); returns `(stdout, stderr, code)` with a 180s timeout. |

### `services/config_service.py`
| Function | Does |
|---|---|
| `get_config_path()` | Path to `~/.toolforge_config.json`. |
| `load_config()` | Loads it, or returns defaults (`bastion_host=login.toolforge.org`). |
| `save_config(config)` | Writes it as JSON. |
| `apply_request_overrides(config, data, fields)` | Overlays non-empty string fields from request data onto `config`. |
| `verify_and_read_ssh_key(config)` | Confirms the key path exists and looks like a private key; raises otherwise. |
| `generate_ssh_keypair(key_path, overwrite)` | Generates an Ed25519 SSH key pair and returns its path and public key. |

### `github_pr_creator.py`
| Function | Does |
|---|---|
| `parse_github_url(url)` | Extracts `(owner, repo)` from HTTPS or SSH GitHub URLs. |
| `create_pull_request(...)` | Opens a PR via the GitHub REST API. |
| `create_http_server_setup_pr(...)` | Clones the target repo, adds `gunicorn`/`serve` and a `Procfile`, pushes a new branch, and opens a PR. |

### `db.py` — catalogue data layer
| Function | Does |
|---|---|
| `init_db()` | Verifies DB connectivity and creates tables via `db.create_all()`. |
| `list_tools()` | All tools as JSON-ready dicts (`last_deploy`→`lastDeploy`, `live`→bool), ordered. |
| `slugify(s)` | Toolforge-friendly slug (lowercase, hyphenated, alnum). |
| `derive_from_url(url)` | Parses a git/archive URL into a tool skeleton (id, name, repo, tool, defaults). |
| `ensure_unique_id(base)` | Returns `base`, or `base-2`, `base-3`… if taken. |
| `upsert_tool(data)` | Insert-or-update by id (whitelisted columns); returns the stored record. |
| `delete_tool(tid)` | Remove one tool by id. |
| `_next_sort_order()` | `MAX(sort_order)+1` for ordering new tools. |

---

## 6. Frontend function reference (`frontend/app.js`)

Vanilla JS, single IIFE, no framework. Grouped by concern:

| Area | Functions | Does |
|---|---|---|
| **API layer** | `api`, `pingApi`, `setPill` | `fetch` wrapper + JSON/error handling; health check via `/api/config` drives the Connected/Offline pill. |
| **Catalogue** | `loadToolsFromApi` | Pulls `/api/tools` (DB) and renders the tool cards. |
| **Config / active tool** | `loadBackendConfig`, `ensureActive`, `saveSettings` | Reads/writes backend config; sets the "active" tool before status/control calls. |
| **Status** | `parseStatus`, `refreshStatus`, `refreshStatusByName` | Maps `toolforge webservice status` text → running/stopped/unknown. |
| **Deploy** | `deploy`, `streamLogs` | `POST /api/deploy`; streams category-colored log lines into the console. |
| **Lifecycle** | `control` | Start / Stop / Restart via `/api/webservice/control`. |
| **Rendering** | `filteredTools`, `renderTools`, `cardHtml`, `setStat` | Search/filter, card markup, animated stat counters. |
| **Drawer** | `openDrawer`, `closeDrawer`, `switchTab`, `fillConfigForm`, `currentTool` | The per-tool slide-over (Deploy & logs / Configuration tabs). |
| **Console** | `clearConsole`, `setConsoleTitle`, `appendLog`, `catTag` | The log panel. |
| **Add a tool** | `openAdd`, `closeAdd`, `inspectRepo`, `saveNewTool`, `deleteTool` | Paste URL → Inspect → edit → Add (or Remove). |
| **Toasts / theme / misc** | `toast`, `toastIcon`, `initTheme`, `toggleTheme`, `escapeHtml`, `prettyHost`, … | Notifications, light/Codex-night theme, helpers. |
| **Boot** | `wire`, `init` | Binds events; on load: theme → render → ping → load tools → load config. |

---

## 7. Database

**Connection (local defaults, overridable via env):**

| Env var | Default |
|---|---|
| `DEPLOYR_DB_HOST` | `127.0.0.1` |
| `DEPLOYR_DB_PORT` | `3306` |
| `DEPLOYR_DB_USER` | `root` |
| `DEPLOYR_DB_PASS` | *(empty)* |
| `DEPLOYR_DB_NAME` | `deployr` |

Connect: `mysql -uroot --protocol=TCP deployr`

**`tools` table** (one row per deployable tool): `id` (PK slug), `name`, `tool`
(Toolforge account), `repo`, `git_url`, `branch`, `entry_file`, `app_var_name`,
`python_version`, `language`, `description`, `url`, `live`, `status`, `last_deploy`,
`sort_order`.

---

## 8. API reference

| Method | Path | Body / params | Returns |
|---|---|---|---|
| GET | `/` | — | Dashboard HTML |
| GET | `/api` | — | `{status, message, endpoints[]}` |
| GET | `/api/tools` | — | `{tools[]}` |
| POST | `/api/tools/inspect` | `{url}` | `{success, tool}` (draft, not saved) |
| POST | `/api/tools` | tool fields incl. `git_url` | `{success, tool}` |
| DELETE | `/api/tools/<id>` | — | `{success, message}` |
| GET | `/api/config` | — | `{username, tool_name, ssh_key, bastion_host}` |
| POST | `/api/config` | any config fields | `{success, config}` |
| POST | `/api/test-connection` | — | `{success, message}` |
| POST | `/api/deploy` | `{url, tool_name?, entry_file?, app_var_name?, python_version?, app_type?}` | `{success, logs[], url}` |
| GET | `/api/webservice/status` | — | `{success, status}` |
| POST | `/api/webservice/control` | `{action: start\|stop\|restart, type?}` | `{success, message}` |

---

## 9. Running locally

```bash
pip install -r requirements.txt        # flask + PyMySQL
python app.py --port 8765              # serves UI + API (same origin, no CORS)
# open http://localhost:8765/
```

A local MariaDB/MySQL must be reachable; `db.py` auto-creates and seeds `deployr` on
first start. Avoid port `5000` (macOS AirPlay) and `8080` (Jenkins). Real
deploy/start/stop need valid SSH creds in **Settings** (`~/.toolforge_config.json`)
for a tool you maintain on Toolforge.
