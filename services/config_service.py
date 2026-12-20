import json
import os
import subprocess
from pathlib import Path

CONFIG_FILE_NAME = ".toolforge_config.json"
DEFAULT_BASTION_HOST = "login.toolforge.org"
DEFAULT_KEY_PATH = "~/.ssh/id_ed25519_toolforge"


def get_config_path():
    return Path.home() / CONFIG_FILE_NAME


def load_config():
    """Load config from file, falling back to env vars and then defaults."""
    config_path = get_config_path()
    config = {
        "username": "",
        "tool_name": "",
        "ssh_key": os.environ.get("TOOLFORGE_SSH_KEY", ""),
        "bastion_host": os.environ.get("TOOLFORGE_BASTION_HOST", DEFAULT_BASTION_HOST),
        "github_token": os.environ.get("GITHUB_TOKEN", ""),
    }
    if config_path.is_file():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            config.update({k: v for k, v in saved.items() if v})
        except Exception as e:
            print(f"Error loading config from {config_path}: {e}")
    return config


def save_config(config):
    """Save configuration to the user's home directory."""
    config_path = get_config_path()
    try:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4)
        return True
    except Exception as e:
        print(f"Error saving config: {e}")
        return False


def apply_request_overrides(
    config: dict, data: dict | None, fields: tuple = ("tool_name",)
) -> dict:
    """Overlay non-empty string fields from request data onto config."""
    data = data or {}
    for field in fields:
        val = (data.get(field) or "").strip()
        if val:
            config[field] = val
    return config


def validate_config(config: dict, required: tuple = ("username", "tool_name")) -> list:
    """Returns the list of required fields missing (empty/blank) from config."""
    return [field for field in required if not config.get(field)]


def verify_and_read_ssh_key(config: dict) -> str:
    """Reads the SSH private key from the local device to verify access and format."""
    ssh_key_path = os.path.expanduser((config.get("ssh_key") or "").strip())
    if not ssh_key_path:
        raise Exception("SSH key path is not configured. Add your SSH key path in Settings.")
    if not os.path.exists(ssh_key_path):
        raise Exception(f"Local SSH key file not found at: {ssh_key_path}")
    if os.path.isdir(ssh_key_path):
        raise Exception(f"SSH key path is a directory, expected a private key file: {ssh_key_path}")
    try:
        with open(ssh_key_path, "r", encoding="utf-8") as f:
            key_content = f.read()
        if "PRIVATE KEY" not in key_content:
            raise Exception("Invalid private SSH key file format.")
        return key_content
    except Exception as e:
        raise Exception(f"Failed to read SSH key: {str(e)}")


def _read_saved_config() -> dict:
    """Read raw config JSON from disk without env var fallbacks."""
    config_path = get_config_path()
    if not config_path.is_file():
        return {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_config_sources() -> dict:
    """Report where ssh_key and github_token originate: 'config', 'env', or None."""
    saved = _read_saved_config()

    if (saved.get("ssh_key") or "").strip():
        ssh_source = "config"
    elif (os.environ.get("TOOLFORGE_SSH_KEY") or "").strip():
        ssh_source = "env"
    else:
        ssh_source = None

    if (saved.get("github_token") or "").strip():
        token_source = "config"
    elif (os.environ.get("GITHUB_TOKEN") or "").strip():
        token_source = "env"
    else:
        token_source = None

    return {"ssh_key_source": ssh_source, "github_token_source": token_source}


def is_deployr_generated_key(key_path: str | None) -> bool:
    """Return True if the corresponding .pub file carries Deployr's key comment."""
    if not key_path:
        return False
    pub_path = f"{os.path.expanduser(key_path.strip())}.pub"
    if not os.path.isfile(pub_path) or os.path.islink(pub_path):
        return False
    try:
        with open(pub_path, "r", encoding="utf-8") as f:
            return "deployr-toolforge" in f.read()
    except OSError:
        return False


def remove_github_token() -> dict:
    """Remove github_token from ~/.toolforge_config.json without affecting other fields."""
    saved = _read_saved_config()
    removed = bool(saved.pop("github_token", None))
    if not save_config(saved):
        raise RuntimeError("Failed to update configuration file.")

    config = load_config()
    sources = get_config_sources()
    warning = None
    if sources["github_token_source"] == "env":
        warning = "Saved token removed, but GITHUB_TOKEN is still set in the environment."

    return {
        "removed": removed,
        "config": config,
        "warning": warning,
        **sources,
    }


def _delete_local_key_files(expanded_path: str, is_deployr_key: bool, confirm_external_delete: bool) -> list[str]:
    """Delete a regular SSH private key file and its matching .pub file if present."""
    if not is_deployr_key and not confirm_external_delete:
        raise ValueError(
            "This key was not generated by Deployr. Explicit confirmation is required to delete local files."
        )

    if os.path.islink(expanded_path) or os.path.isdir(expanded_path):
        raise ValueError(f"Refusing to delete non-regular file: {expanded_path}")

    deleted: list[str] = []
    if os.path.exists(expanded_path):
        with open(expanded_path, "r", encoding="utf-8") as f:
            content = f.read()
        if "PRIVATE KEY" not in content:
            raise ValueError(f"Refusing to delete file that does not look like a private SSH key: {expanded_path}")
        os.remove(expanded_path)
        deleted.append(expanded_path)

    pub_path = f"{expanded_path}.pub"
    if os.path.isfile(pub_path) and not os.path.islink(pub_path):
        os.remove(pub_path)
        deleted.append(pub_path)

    return deleted


def remove_ssh_key(delete_files: bool = False, confirm_external_delete: bool = False) -> dict:
    """Unlink ssh_key from ~/.toolforge_config.json and optionally delete local key files."""
    saved = _read_saved_config()
    saved_key_path = (saved.get("ssh_key") or "").strip()
    if not saved_key_path:
        raise ValueError("No SSH key is saved in the local configuration file.")

    expanded = os.path.expanduser(saved_key_path)
    is_deployr = is_deployr_generated_key(saved_key_path)
    deleted_files: list[str] = []

    if delete_files:
        deleted_files = _delete_local_key_files(expanded, is_deployr, confirm_external_delete)

    saved.pop("ssh_key", None)
    if not save_config(saved):
        raise RuntimeError("Failed to update configuration file.")

    config = load_config()
    sources = get_config_sources()
    warning = None
    if sources["ssh_key_source"] == "env":
        warning = "Saved key unlinked, but TOOLFORGE_SSH_KEY is still set in the environment."

    return {
        "removed_path": saved_key_path,
        "deleted_files": deleted_files,
        "is_deployr_key": is_deployr,
        "config": config,
        "warning": warning,
        **sources,
    }


def generate_ssh_keypair(key_path: str | None = None, overwrite: bool = False) -> dict:
    """Generate an Ed25519 SSH key pair and return its path and public key."""
    target = (key_path or DEFAULT_KEY_PATH).strip() or DEFAULT_KEY_PATH
    expanded = os.path.expanduser(target)
    pub_path = f"{expanded}.pub"

    if os.path.exists(expanded) and not overwrite:
        if os.path.exists(pub_path):
            with open(pub_path, "r", encoding="utf-8") as f:
                pub_key = f.read().strip()
            return {"ssh_key": target, "public_key": pub_key, "already_exists": True}
        raise Exception(f"Key already exists at {target} without a .pub file.")

    ssh_dir = os.path.dirname(os.path.abspath(expanded))
    os.makedirs(ssh_dir, mode=0o700, exist_ok=True)
    if overwrite:
        for p in (expanded, pub_path):
            if os.path.exists(p):
                os.remove(p)

    res = subprocess.run(
        ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "deployr-toolforge", "-f", expanded],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
    )
    if res.returncode != 0:
        raise Exception(f"ssh-keygen failed: {res.stderr or res.stdout}")

    os.chmod(expanded, 0o600)
    with open(pub_path, "r", encoding="utf-8") as f:
        public_key = f.read().strip()

    return {"ssh_key": target, "public_key": public_key, "already_exists": False}
