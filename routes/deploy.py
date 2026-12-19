import os

from flask import Blueprint, request, jsonify

from github_pr_creator import create_http_server_setup_pr
from services.components_service import (
    build_toolforge_config,
    deploy_component,
    render_toolforge_yaml,
)
from services.config_service import load_config, build_config, validate_config
from services.deploy_service import deploy_from_url

deploy_bp = Blueprint("deploy", __name__)


@deploy_bp.route("/api/deploy", methods=["POST"])
def deploy_endpoint():
    """Deploy a tool via Toolforge Components Service (or legacy SCP mode)."""
    data = request.json or {}
    url = data.get("url") or data.get("git_url")
    if not url:
        return jsonify({"success": False, "message": "Missing 'url' parameter in request body"}), 400

    config = load_config()
    runtime = build_config(data)
    if runtime.get("tool_name"):
        config["tool_name"] = runtime["tool_name"]

    missing = validate_config(config)
    if missing:
        return jsonify({"success": False, "message": f"Missing required fields: {', '.join(missing)}"}), 400

    env_vars = data.get("env_vars", {})
    if data.get("mode") == "legacy":
        return jsonify(deploy_from_url(config, data, env_vars))

    return jsonify(deploy_component(config, data, env_vars))


@deploy_bp.route("/api/components/preview-yaml", methods=["POST"])
def preview_yaml_endpoint():
    """Generate and return the v1beta1 toolforge.yaml for the given parameters."""
    data = request.json or {}
    try:
        cfg = build_toolforge_config(data)
        yaml_text = render_toolforge_yaml(cfg)
        return jsonify({"success": True, "yaml": yaml_text, "config": cfg})
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400


@deploy_bp.route("/api/components/server-pr", methods=["POST"])
@deploy_bp.route("/api/components/gunicorn-pr", methods=["POST"])
def server_pr_endpoint():
    """Open a GitHub PR adding the HTTP server package and Procfile to the target repo."""
    data = request.json or {}
    repo_url = (data.get("git_url") or data.get("url") or "").strip()
    if not repo_url:
        return jsonify({"success": False, "message": "Missing 'git_url' parameter"}), 400

    cfg = load_config()
    token = (
        data.get("github_token")
        or cfg.get("github_token")
        or os.environ.get("GITHUB_TOKEN")
        or ""
    ).strip()
    if not token:
        return jsonify({
            "success": False,
            "needs_github_token": True,
            "message": "GitHub token is not configured. Add it in Connection settings.",
        }), 400

    res = create_http_server_setup_pr(
        repo_url=repo_url,
        runtime=data.get("runtime") or "python",
        entry_file=data.get("entry_file") or "app.py",
        app_var_name=data.get("app_var_name") or "app",
        port=int(data.get("port") or 8000),
        start_command=data.get("start_command") or "",
        github_token=token,
    )
    return jsonify(res), (200 if res.get("success") else 400)
