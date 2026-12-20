from flask import Blueprint, request, jsonify
from services.config_service import (
    load_config,
    save_config,
    validate_config,
    verify_and_read_ssh_key,
    generate_ssh_keypair,
    get_config_sources,
    is_deployr_generated_key,
    remove_github_token,
    remove_ssh_key,
)
from services.ssh_service import run_ssh_command_capture

config_bp = Blueprint('config', __name__)

def _public_config(cfg: dict) -> dict:
    """Return config safe for HTTP responses (masks github_token)."""
    token = (cfg.get("github_token") or "").strip()
    ssh_key = (cfg.get("ssh_key") or "").strip()
    sources = get_config_sources()
    out = {k: v for k, v in cfg.items() if k != "github_token"}
    out["has_ssh_key"] = bool(ssh_key)
    out["ssh_key_source"] = sources["ssh_key_source"]
    out["ssh_key_is_deployr"] = is_deployr_generated_key(ssh_key) if ssh_key else False
    out["has_github_token"] = bool(token)
    out["github_token_source"] = sources["github_token_source"]
    out["github_token_masked"] = (f"{token[:4]}••••{token[-4:]}" if len(token) > 8 else ("••••" if token else ""))
    return out


@config_bp.route("/api/config", methods=["GET"])
def get_config_endpoint():
    """Retrieves current configuration."""
    return jsonify(_public_config(load_config()))

@config_bp.route("/api/config", methods=["POST"])
def save_config_endpoint():
    """Saves/updates configuration."""
    data = request.json or {}
    config = load_config()
    for field in ["username", "tool_name", "ssh_key", "bastion_host", "github_token"]:
        if field in data:
            val = data[field].strip() if isinstance(data[field], str) else data[field]
            # Keep existing token if the UI sends blank/masked placeholder
            if field == "github_token" and (not val or "••••" in str(val)):
                continue
            config[field] = val

    if config.get("ssh_key"):
        try:
            verify_and_read_ssh_key(config)
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 400

    if save_config(config):
        return jsonify({"success": True, "message": "Configuration saved successfully", "config": _public_config(config)})
    return jsonify({"success": False, "message": "Failed to save configuration"}), 500

@config_bp.route("/api/test-connection", methods=["POST"])
def test_connection_endpoint():
    """Validates SSH connection to the Toolforge bastion."""
    data = request.json or {}
    config = load_config()
    for field in ["username", "tool_name", "ssh_key", "bastion_host"]:
        val = data.get(field)
        if isinstance(val, str) and val.strip():
            config[field] = val.strip()

    missing = validate_config(config, required=("username", "ssh_key"))
    if missing:
        return jsonify({"success": False, "message": f"Missing required fields: {', '.join(missing)}"}), 400

    try:
        verify_and_read_ssh_key(config)
    except Exception as e:
        return jsonify({"success": False, "message": f"SSH key error: {str(e)}"})

    stdout, stderr, code = run_ssh_command_capture(config, "echo 'ready'")
    if code == 0:
        return jsonify({"success": True, "message": "SSH connection verified successfully!"})
    else:
        return jsonify({"success": False, "message": f"SSH connection failed (code {code}): {stderr or stdout}"})


@config_bp.route("/api/config/generate-ssh-key", methods=["POST"])
def generate_ssh_key_endpoint():
    """Generate an Ed25519 SSH key pair, save its path, and return the public key."""
    data = request.json or {}
    key_path = (data.get("ssh_key") or "").strip() or None
    overwrite = bool(data.get("overwrite", False))

    try:
        result = generate_ssh_keypair(key_path=key_path, overwrite=overwrite)
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 400

    config = load_config()
    config["ssh_key"] = result["ssh_key"]
    save_config(config)

    return jsonify({
        "success": True,
        "ssh_key": result["ssh_key"],
        "public_key": result["public_key"],
        "already_exists": result["already_exists"],
        "config": _public_config(config),
    })


@config_bp.route("/api/config/ssh-key", methods=["DELETE"])
def remove_ssh_key_endpoint():
    """Unlink ssh_key from saved config and optionally delete local key files."""
    data = request.get_json(silent=True) or {}
    delete_files = bool(data.get("delete_files", False))
    confirm_external = bool(data.get("confirm_external_delete", False))

    try:
        result = remove_ssh_key(
            delete_files=delete_files,
            confirm_external_delete=confirm_external,
        )
    except ValueError as e:
        return jsonify({"success": False, "message": str(e)}), 400
    except RuntimeError as e:
        return jsonify({"success": False, "message": str(e)}), 500

    msg = (
        f"Unlinked and deleted {len(result['deleted_files'])} local key file(s)."
        if delete_files
        else "SSH key unlinked from Deployr. Local key files were kept."
    )
    return jsonify({
        "success": True,
        "message": msg,
        "deleted_files": result["deleted_files"],
        "warning": result["warning"],
        "config": _public_config(result["config"]),
    })


@config_bp.route("/api/config/github-token", methods=["DELETE"])
def remove_github_token_endpoint():
    """Remove the saved github_token from ~/.toolforge_config.json."""
    try:
        result = remove_github_token()
    except RuntimeError as e:
        return jsonify({"success": False, "message": str(e)}), 500

    return jsonify({
        "success": True,
        "message": "GitHub token removed from saved configuration.",
        "warning": result["warning"],
        "config": _public_config(result["config"]),
    })
