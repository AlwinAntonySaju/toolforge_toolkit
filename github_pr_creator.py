#!/usr/bin/env python3
"""
GitHub PR Creator
Automates raising a pull request to a GitHub repository with HTTP server
dependencies and a Procfile for Wikimedia Toolforge Build Service.
"""

import os
import re
import json
import uuid
import shutil
import tempfile
import subprocess
import urllib.request
import urllib.error

def parse_github_url(url):
    """
    Parses a GitHub repository URL to extract the owner and repository name.
    Supports both HTTPS and SSH format.
    """
    pattern = r'(?:https://github\.com/|git@github\.com:)([^/]+)/([^/.]+)(?:\.git)?'
    match = re.search(pattern, url)
    if match:
        owner = match.group(1)
        repo = match.group(2)
        return owner, repo
    raise Exception(f"Could not parse owner and repo name from GitHub URL: {url}")

def create_pull_request(owner, repo, title, head, base, body, token):
    """
    Uses the GitHub REST API to create a Pull Request.
    """
    url = f"https://api.github.com/repos/{owner}/{repo}/pulls"
    payload = {
        "title": title,
        "head": head,
        "base": base,
        "body": body
    }
    req_body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=req_body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Toolforge-Manager-PR-Creator",
            "Content-Type": "application/json"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf-8")
        raise Exception(f"GitHub API Error ({e.code}): {err_msg}")

def create_http_server_setup_pr(
    repo_url,
    runtime="python",
    entry_file="app.py",
    app_var_name="app",
    port=8000,
    start_command="",
    github_token=None,
):
    """Open a PR adding the HTTP server package (gunicorn or serve) and Procfile."""
    if not github_token:
        github_token = os.environ.get("GITHUB_TOKEN")
        if not github_token:
            raise Exception(
                "GitHub personal access token is required. Pass it or set GITHUB_TOKEN."
            )

    owner, repo = parse_github_url(repo_url)
    runtime_clean = (runtime or "python").strip().lower()
    module = os.path.splitext((entry_file or "app.py").strip())[0].replace("/", ".").strip(".") or "app"
    app_var = (app_var_name or "app").strip() or "app"

    temp_dir = tempfile.mkdtemp()
    try:
        auth_url = f"https://x-access-token:{github_token}@github.com/{owner}/{repo}.git"
        clone_res = subprocess.run(["git", "clone", auth_url, temp_dir], capture_output=True, text=True)
        if clone_res.returncode != 0:
            raise Exception(f"Git clone failed: {clone_res.stderr.replace(github_token, '********')}")

        default_branch = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=temp_dir, capture_output=True, text=True, check=True,
        ).stdout.strip()

        new_branch = f"toolforge-server-{str(uuid.uuid4())[:8]}"
        subprocess.run(["git", "checkout", "-b", new_branch], cwd=temp_dir, check=True)

        files_to_add = ["Procfile"]
        if runtime_clean in ("static", "static-spa"):
            pkg_path = os.path.join(temp_dir, "package.json")
            pkg_data = {}
            pkg_existed = os.path.exists(pkg_path)
            if pkg_existed:
                with open(pkg_path, "r", encoding="utf-8") as f:
                    pkg_data = json.load(f)
            else:
                pkg_data = {"name": repo, "private": True}
            deps = pkg_data.setdefault("dependencies", {})
            if "serve" not in deps and "serve" not in pkg_data.get("devDependencies", {}):
                deps["serve"] = "^14.2.0"
                with open(pkg_path, "w", encoding="utf-8") as f:
                    json.dump(pkg_data, f, indent=2)
                    f.write("\n")
                files_to_add.append("package.json")
            elif not pkg_existed:
                with open(pkg_path, "w", encoding="utf-8") as f:
                    json.dump(pkg_data, f, indent=2)
                    f.write("\n")
                files_to_add.append("package.json")
            if runtime_clean == "static":
                out_dir = "."
            else:
                out_dir = "build" if "react-scripts" in {**deps, **pkg_data.get("devDependencies", {})} else "dist"
            procfile_line = f"web: npx serve -s {out_dir} -l $PORT\n"
            pkg_label = "serve"
        elif runtime_clean == "python":
            req_path = os.path.join(temp_dir, "requirements.txt")
            existing_req = ""
            if os.path.exists(req_path):
                with open(req_path, "r", encoding="utf-8") as f:
                    existing_req = f.read()
            if not re.search(r"^\s*gunicorn([=<>!~;\s]|$)", existing_req, re.I | re.M):
                sep = "" if (not existing_req or existing_req.endswith("\n")) else "\n"
                with open(req_path, "w", encoding="utf-8") as f:
                    f.write(f"{existing_req}{sep}gunicorn>=21.2.0\n")
                files_to_add.append("requirements.txt")
            procfile_line = f"web: gunicorn --bind 0.0.0.0:$PORT {module}:{app_var}\n"
            pkg_label = "gunicorn"
        else:
            return {"success": False, "error": f"Unsupported runtime '{runtime}' for HTTP server PR."}

        proc_path = os.path.join(temp_dir, "Procfile")
        if not os.path.exists(proc_path):
            with open(proc_path, "w", encoding="utf-8") as f:
                f.write(procfile_line)

        subprocess.run(["git", "config", "user.name", "Toolforge Manager PR Creator"], cwd=temp_dir, check=True)
        subprocess.run(["git", "config", "user.email", "toolforge-manager@local"], cwd=temp_dir, check=True)
        subprocess.run(["git", "add", *files_to_add], cwd=temp_dir, check=True)

        status_res = subprocess.run(["git", "status", "--porcelain"], cwd=temp_dir, capture_output=True, text=True, check=True)
        if not status_res.stdout.strip():
            return {"success": True, "pr_url": None, "message": f"{pkg_label} and Procfile already present."}

        subprocess.run(["git", "commit", "-m", f"Add {pkg_label} and Procfile for Toolforge Build Service"], cwd=temp_dir, check=True)
        push_res = subprocess.run(["git", "push", "origin", new_branch], cwd=temp_dir, capture_output=True, text=True)
        if push_res.returncode != 0:
            raise Exception(f"Git push failed: {push_res.stderr.replace(github_token, '********')}")

        pr_response = create_pull_request(
            owner=owner,
            repo=repo,
            title=f"Add {pkg_label} & Procfile for Toolforge Build Service",
            head=new_branch,
            base=default_branch,
            body=(
                f"Adds `{pkg_label}` and a `Procfile` so Wikimedia Toolforge's "
                f"Build Service can serve this application on port `{port}`."
            ),
            token=github_token,
        )
        return {"success": True, "pr_url": pr_response.get("html_url"), "branch": new_branch}
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir)

