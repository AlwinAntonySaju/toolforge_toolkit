"""
Toolforge Components Service integration (`toolforge.yaml` v1beta1).

Builds, validates, registers (`toolforge config create`), and deploys Toolforge
components via the Toolforge Components API over SSH.
"""

import json
import logging
import os
import re
import shlex
import urllib.error
import urllib.request

import yaml

from services.config_service import verify_and_read_ssh_key
from services.ssh_service import run_ssh_command_capture

logger = logging.getLogger(__name__)

CONFIG_VERSION = "v1beta1"
DEFAULT_PORT = 8000
VALID_COMPONENT_TYPES = {"continuous", "scheduled"}
VALID_RUNTIMES = {"python", "node", "static-spa", "go", "php", "static", "procfile", "custom"}

_STATIC_RUNTIME_CMDS = {
    "node": ("npm start", None),
    "static-spa": ("npx serve -s dist -l {port}", "serve"),
    "go": ("./app", None),
    "php": ("heroku-php-apache2", None),
    "static": ("python3 -m http.server {port}", None),
    "procfile": ("web", None),
}

STATE_MAP = {
    "successful": "running",
    "running": "deploying",
    "pending": "deploying",
    "failed": "error",
    "timed_out": "error",
    "cancelling": "stopped",
    "cancelled": "stopped",
}

_GITHUB_REPO_RE = re.compile(
    r"(?:https://github\.com/|git@github\.com:)([^/]+)/([^/.]+?)(?:\.git)?/?$"
)


def _strip_module_name(entry_file: str) -> str:
    """Return Python module name without .py extension."""
    cleaned = (entry_file or "app.py").strip()
    base = os.path.splitext(cleaned)[0]
    return base.replace("/", ".").strip(".") or "app"


def resolve_start_command(params: dict) -> tuple[str, str | None]:
    """Return (start_command, required_server_package) from component parameters."""
    explicit = (params.get("start_command") or "").strip()
    runtime = (params.get("runtime") or "python").strip().lower()
    if explicit:
        pkg = None
        if runtime == "python" and "gunicorn" in explicit.lower():
            pkg = "gunicorn"
        elif runtime == "static-spa" and "serve" in explicit.lower():
            pkg = "serve"
        return explicit, pkg

    port = int(params.get("port") or DEFAULT_PORT)
    if runtime in _STATIC_RUNTIME_CMDS:
        tpl, pkg = _STATIC_RUNTIME_CMDS[runtime]
        return tpl.format(port=port), pkg

    module = _strip_module_name(params.get("entry_file") or "app.py")
    app_var = (params.get("app_var_name") or "app").strip() or "app"
    return f"gunicorn --bind 0.0.0.0:{port} {module}:{app_var}", "gunicorn"


def build_toolforge_config(params: dict) -> dict:
    """Build a Toolforge v1beta1 components config dict from tool parameters."""
    git_url = (params.get("git_url") or params.get("url") or "").strip()
    if not git_url:
        raise ValueError("Missing 'git_url' for toolforge.yaml build.repository.")

    component_type = (params.get("component_type") or "continuous").strip().lower()
    if component_type not in VALID_COMPONENT_TYPES:
        raise ValueError(
            f"Unsupported component_type '{component_type}'. "
            f"Choose one of: {', '.join(sorted(VALID_COMPONENT_TYPES))}."
        )

    branch = (params.get("branch") or "main").strip() or "main"
    command, _ = resolve_start_command(params)
    component_name = (params.get("component_name") or "web-service").strip() or "web-service"

    component: dict = {
        "component_type": component_type,
        "build": {
            "repository": git_url,
            "ref": branch,
        },
        "run": {
            "command": command,
        },
    }

    if component_type == "continuous":
        port = int(params.get("port") or DEFAULT_PORT)
        component["run"]["port"] = port
        component["run"]["publish"] = "/"
    elif component_type == "scheduled":
        schedule = (params.get("schedule") or "").strip()
        if not schedule:
            raise ValueError("Scheduled components require a 'schedule' (e.g. '@daily').")
        component["schedule"] = schedule

    return {
        "config_version": CONFIG_VERSION,
        "components": {
            component_name: component,
        },
    }


def render_toolforge_yaml(config_dict: dict) -> str:
    """Serialize a Toolforge config dict to YAML."""
    return yaml.safe_dump(config_dict, sort_keys=False, default_flow_style=False)


def parse_toolforge_yaml(yaml_text: str) -> dict:
    """Parse and validate a toolforge.yaml string."""
    data = yaml.safe_load(yaml_text)
    if not isinstance(data, dict):
        raise ValueError("toolforge.yaml must be a YAML mapping.")
    if data.get("config_version") != CONFIG_VERSION:
        raise ValueError(f"Unsupported config_version: {data.get('config_version')!r}")
    if not isinstance(data.get("components"), dict) or not data["components"]:
        raise ValueError("toolforge.yaml must define at least one component.")
    return data


def _fetch_raw_github_file(owner: str, repo: str, branch: str, path: str) -> str | None:
    """Fetch a raw file from GitHub; returns None if missing or unreachable."""
    url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
    req = urllib.request.Request(url, headers={"User-Agent": "Deployr"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        logger.warning("GitHub raw fetch failed (%s) for %s", exc.code, url)
        return None
    except Exception as exc:
        logger.warning("GitHub raw fetch error for %s: %s", url, exc)
        return None


def _fetch_github_root_files(owner: str, repo: str, branch: str) -> set[str]:
    """Return lowercase filenames at the root of a GitHub repo."""
    url = f"https://api.github.com/repos/{owner}/{repo}/contents?ref={branch}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Deployr", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        if isinstance(items, list):
            return {str(i.get("name", "")).lower() for i in items if isinstance(i, dict)}
    except Exception as exc:
        logger.warning("GitHub root contents fetch failed for %s/%s: %s", owner, repo, exc)
    return set()


def _detect_node_or_spa(owner: str, repo: str, branch: str) -> dict:
    """Distinguish Node.js server apps from static React/Vite/CRA SPAs via package.json."""
    raw = _fetch_raw_github_file(owner, repo, branch, "package.json")
    if not raw:
        return {"runtime": "node", "start_command": "npm start", "port": DEFAULT_PORT, "language": "Node.js"}
    try:
        pkg = json.loads(raw)
    except json.JSONDecodeError:
        return {"runtime": "node", "start_command": "npm start", "port": DEFAULT_PORT, "language": "Node.js"}

    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    scripts = pkg.get("scripts", {})
    has_server_dep = any(k in deps for k in ("express", "fastify", "koa", "hapi", "@nestjs/core", "next", "nuxt"))
    if has_server_dep or "start" in scripts and not any(k in deps for k in ("vite", "react-scripts")):
        return {"runtime": "node", "start_command": "npm start", "port": DEFAULT_PORT, "language": "Node.js"}

    out_dir = "build" if "react-scripts" in deps else "dist"
    return {
        "runtime": "static-spa",
        "start_command": f"npx serve -s {out_dir} -l {DEFAULT_PORT}",
        "port": DEFAULT_PORT,
        "language": "React / SPA",
    }


def detect_stack_from_github(owner: str, repo: str, branch: str = "main") -> dict:
    """Inspect a GitHub repo root and infer runtime, start_command, and port."""
    files = _fetch_github_root_files(owner, repo, branch)
    if not files:
        return {}

    if "procfile" in files:
        return {"runtime": "procfile", "start_command": "web", "port": DEFAULT_PORT}

    if "package.json" in files:
        return _detect_node_or_spa(owner, repo, branch)

    if "go.mod" in files:
        go_mod = _fetch_raw_github_file(owner, repo, branch, "go.mod") or ""
        mod_match = re.search(r"^\s*module\s+(\S+)", go_mod, re.M)
        bin_name = mod_match.group(1).rstrip("/").split("/")[-1] if mod_match else "app"
        return {"runtime": "go", "start_command": f"bin/{bin_name}", "port": DEFAULT_PORT, "language": "Go"}

    if "requirements.txt" in files or "pyproject.toml" in files:
        req = _fetch_raw_github_file(owner, repo, branch, "requirements.txt") or ""
        if re.search(r"^\s*(fastapi|uvicorn)\b", req, re.I | re.M):
            return {
                "runtime": "python",
                "start_command": f"uvicorn app:app --host 0.0.0.0 --port {DEFAULT_PORT}",
                "port": DEFAULT_PORT,
                "language": "Python · FastAPI",
            }
        return {
            "runtime": "python",
            "start_command": f"gunicorn --bind 0.0.0.0:{DEFAULT_PORT} app:app",
            "port": DEFAULT_PORT,
            "language": "Python",
        }

    if "composer.json" in files or "index.php" in files:
        return {"runtime": "php", "start_command": "heroku-php-apache2", "port": DEFAULT_PORT, "language": "PHP"}

    if "index.html" in files:
        return {"runtime": "static", "start_command": f"python3 -m http.server {DEFAULT_PORT}", "port": DEFAULT_PORT, "language": "HTML"}

    return {}


def check_gunicorn_in_repo(git_url: str, branch: str = "main") -> dict:
    """Backward-compatible wrapper checking gunicorn in Python repos."""
    res = check_http_server_in_repo(git_url, branch=branch, runtime="python", server_package="gunicorn")
    return {"checked": res["checked"], "has_gunicorn": res["has_server"], "reason": res["reason"]}


def check_http_server_in_repo(
    git_url: str,
    branch: str = "main",
    runtime: str = "python",
    server_package: str | None = "gunicorn",
) -> dict:
    """Best-effort check whether the required HTTP server package exists in a GitHub repo."""
    if not server_package:
        return {"checked": False, "has_server": True, "server_package": None, "reason": ""}

    match = _GITHUB_REPO_RE.search((git_url or "").strip())
    if not match:
        return {
            "checked": False,
            "has_server": True,
            "server_package": server_package,
            "reason": "Non-GitHub URL; skipped server package check.",
        }

    owner, repo = match.group(1), match.group(2)
    branch = (branch or "main").strip() or "main"

    if runtime == "static-spa" and server_package == "serve":
        raw_pkg = _fetch_raw_github_file(owner, repo, branch, "package.json")
        if not raw_pkg:
            return {"checked": False, "has_server": False, "server_package": "serve", "reason": "package.json not found."}
        try:
            pkg = json.loads(raw_pkg)
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            has_serve = "serve" in deps
            return {
                "checked": True,
                "has_server": has_serve,
                "server_package": "serve",
                "reason": "Found serve in package.json." if has_serve else "serve not found in package.json dependencies.",
            }
        except json.JSONDecodeError:
            return {"checked": False, "has_server": False, "server_package": "serve", "reason": "Invalid package.json."}

    req_txt = _fetch_raw_github_file(owner, repo, branch, "requirements.txt")
    if req_txt is not None:
        has_gunicorn = any(
            re.match(r"^\s*gunicorn([=<>!~;\s]|$)", line, re.I)
            for line in req_txt.splitlines()
            if not line.strip().startswith("#")
        )
        return {
            "checked": True,
            "has_server": has_gunicorn,
            "server_package": "gunicorn",
            "reason": "Found gunicorn in requirements.txt." if has_gunicorn else "gunicorn not found in requirements.txt.",
        }

    pyproject = _fetch_raw_github_file(owner, repo, branch, "pyproject.toml")
    if pyproject is not None:
        has_gunicorn = "gunicorn" in pyproject.lower()
        return {
            "checked": True,
            "has_server": has_gunicorn,
            "server_package": "gunicorn",
            "reason": "Found gunicorn in pyproject.toml." if has_gunicorn else "gunicorn not found in pyproject.toml.",
        }

    return {
        "checked": False,
        "has_server": False,
        "server_package": "gunicorn",
        "reason": "Neither requirements.txt nor pyproject.toml found at repo root.",
    }


def apply_toolforge_config(config: dict, yaml_text: str) -> tuple[bool, str]:
    """Register toolforge.yaml on Toolforge via `toolforge config create`."""
    stdout, stderr, code = run_ssh_command_capture(
        config,
        "toolforge config create",
        as_tool=True,
        stdin_data=yaml_text,
        timeout=60,
    )
    output = (stdout or stderr or "").strip()
    return (code == 0), output


def sync_envvars(config: dict, env_vars: dict) -> tuple[bool, list[str]]:
    """Create or update runtime environment variables via `toolforge envvars create`."""
    messages: list[str] = []
    for key, val in (env_vars or {}).items():
        clean_key = str(key).strip()
        if not clean_key:
            continue
        cmd = f"toolforge envvars create {shlex.quote(clean_key)} {shlex.quote(str(val))}"
        stdout, stderr, code = run_ssh_command_capture(config, cmd, as_tool=True, timeout=30)
        if code != 0:
            messages.append(f"Failed to set envvar {clean_key}: {stderr or stdout}")
            return False, messages
        messages.append(f"Synced envvar {clean_key}.")
    return True, messages


def trigger_deployment(
    config: dict,
    force_build: bool = True,
    force_run: bool = True,
) -> dict:
    """Trigger a new deployment via the Toolforge Components API."""
    tool_name = config["tool_name"]
    fb = "true" if force_build else "false"
    fr = "true" if force_run else "false"
    url = (
        f"https://api.svc.tools.eqiad1.wikimedia.cloud:30003/components/v1/tool/{tool_name}"
        f"/deployment?force-build={fb}&force-run={fr}"
    )
    cert_dir = f"/data/project/{tool_name}/.toolskube"
    curl_cmd = (
        "curl -sSk -w '\\n%{http_code}' "
        "-X POST "
        f"--cert {shlex.quote(cert_dir + '/client.crt')} "
        f"--key {shlex.quote(cert_dir + '/client.key')} "
        f"{shlex.quote(url)}"
    )
    stdout, stderr, code = run_ssh_command_capture(config, curl_cmd, as_tool=True, timeout=60)
    if code != 0:
        return {"success": False, "error": stderr or stdout or "curl failed"}

    lines = stdout.strip().splitlines()
    http_code = lines[-1] if lines else ""
    body = "\n".join(lines[:-1]) if len(lines) > 1 else ""

    try:
        payload = json.loads(body) if body else {}
    except json.JSONDecodeError:
        payload = {"raw": body}

    if not http_code.startswith("2"):
        return {
            "success": False,
            "http_status": http_code,
            "error": payload.get("detail") or payload.get("message") or body or f"HTTP {http_code}",
        }

    data = payload.get("data", payload)
    return {
        "success": True,
        "deployment_id": data.get("id") or data.get("deployment_id") or "latest",
        "status": data.get("status", "pending"),
        "raw": payload,
    }


def get_deployment_status(config: dict, deployment_id: str = "latest") -> dict:
    """Fetch live deployment status from the Toolforge Components API."""
    tool_name = config["tool_name"]
    url = (
        f"https://api.svc.tools.eqiad1.wikimedia.cloud:30003/components/v1/tool/{tool_name}"
        f"/deployment/{deployment_id}"
    )
    cert_dir = f"/data/project/{tool_name}/.toolskube"
    curl_cmd = (
        "curl -sfk "
        f"--cert {shlex.quote(cert_dir + '/client.crt')} "
        f"--key {shlex.quote(cert_dir + '/client.key')} "
        f"{shlex.quote(url)}"
    )
    stdout, stderr, code = run_ssh_command_capture(config, curl_cmd, as_tool=True, timeout=30)

    if code != 0 or not stdout.strip():
        stdout2, stderr2, code2 = run_ssh_command_capture(
            config, "toolforge webservice status", as_tool=True, timeout=30
        )
        return {"success": (code2 == 0), "status": stdout2 or stderr2 or "unknown"}

    try:
        payload = json.loads(stdout)
        data = payload.get("data", {})
        deploy_state = data.get("status", "unknown")
        return {
            "success": True,
            "status": STATE_MAP.get(deploy_state, "unknown"),
            "raw_state": deploy_state,
            "detail": data.get("long_status", ""),
        }
    except (json.JSONDecodeError, AttributeError):
        return {"success": True, "status": stdout.strip()}


def deploy_component(config: dict, params: dict, env_vars: dict | None = None) -> dict:
    """End-to-end one-click deploy using toolforge.yaml and Components API."""
    logs: list[dict] = []

    def log(msg: str, category: str = "info") -> None:
        logs.append({"message": msg, "category": category})
        logger.info("[%s] %s", category, msg)

    log("Verifying local SSH key...")
    try:
        verify_and_read_ssh_key(config)
    except Exception as exc:
        log(f"Local SSH key verification failed: {exc}", "error")
        return {"success": False, "logs": logs}

    log(f"Checking bastion SSH connection ({config['bastion_host']})...")
    stdout, stderr, code = run_ssh_command_capture(config, "echo 'ready'", timeout=30)
    if code != 0:
        log(f"SSH bastion connection failed (code {code}): {stderr or stdout}", "error")
        return {"success": False, "logs": logs}

    try:
        cfg_dict = build_toolforge_config(params)
        yaml_text = render_toolforge_yaml(cfg_dict)
    except ValueError as exc:
        log(f"Invalid component configuration: {exc}", "error")
        return {"success": False, "logs": logs}

    runtime = (params.get("runtime") or "python").strip().lower()
    _, server_pkg = resolve_start_command(params)
    needs_server_pr = False
    if server_pkg:
        srv_check = check_http_server_in_repo(
            params.get("git_url") or params.get("url") or "",
            branch=params.get("branch") or "main",
            runtime=runtime,
            server_package=server_pkg,
        )
        if srv_check["checked"] and not srv_check["has_server"]:
            needs_server_pr = True
            log(
                f"Warning: {srv_check['reason']} You can add {server_pkg} via a PR or set a custom Start Command.",
                "warning",
            )

    log("Applying toolforge.yaml via `toolforge config create`...")
    ok, apply_out = apply_toolforge_config(config, yaml_text)
    if not ok:
        log(f"Failed to register toolforge.yaml: {apply_out}", "error")
        return {
            "success": False,
            "logs": logs,
            "yaml": yaml_text,
            "needs_server_pr": needs_server_pr,
            "needs_gunicorn_pr": needs_server_pr,
            "server_package": server_pkg,
        }
    if apply_out:
        log(apply_out, "remote")

    if env_vars:
        log("Syncing runtime environment variables via `toolforge envvars`...")
        env_ok, env_msgs = sync_envvars(config, env_vars)
        for msg in env_msgs:
            log(msg, "info" if env_ok else "error")
        if not env_ok:
            return {
                "success": False,
                "logs": logs,
                "yaml": yaml_text,
                "needs_server_pr": needs_server_pr,
                "needs_gunicorn_pr": needs_server_pr,
                "server_package": server_pkg,
            }

    log("Triggering build & deployment via Toolforge Components API...")
    deploy_res = trigger_deployment(config)
    if not deploy_res.get("success"):
        log(f"Deployment trigger failed: {deploy_res.get('error')}", "error")
        return {
            "success": False,
            "logs": logs,
            "yaml": yaml_text,
            "needs_server_pr": needs_server_pr,
            "needs_gunicorn_pr": needs_server_pr,
            "server_package": server_pkg,
        }

    tool_name = config["tool_name"]
    deployment_id = deploy_res.get("deployment_id", "latest")
    log(
        f"Deployment started (id={deployment_id}, status={deploy_res.get('status')}). "
        f"Toolforge is building and rolling out https://{tool_name}.toolforge.org/",
        "success",
    )
    return {
        "success": True,
        "logs": logs,
        "deployment_id": deployment_id,
        "status": deploy_res.get("status", "pending"),
        "yaml": yaml_text,
        "needs_server_pr": needs_server_pr,
        "needs_gunicorn_pr": needs_server_pr,
        "server_package": server_pkg,
        "url": f"https://{tool_name}.toolforge.org/",
    }
