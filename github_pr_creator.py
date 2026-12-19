#!/usr/bin/env python3
"""
GitHub Action PR Creator
Automates the process of raising a pull request to a GitHub repository 
containing a continuous deployment workflow template depending on the app type (flask/node).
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

def create_github_action_pr(repo_url, app_type, github_token=None):
    """
    Selects the continuous deployment workflow file from the current directory,
    clones the target repository, commits the workflow, pushes it, and opens a GitHub PR.
    
    Parameters:
        repo_url (str): The HTTPS or SSH URL of the target GitHub repository.
        app_type (str): The application framework type ('flask' or 'node').
        github_token (str, optional): GitHub Personal Access Token. If omitted,
                                     looks for the GITHUB_TOKEN environment variable.
                                     
    Returns:
        dict: Success status, PR URL, and branch names.
    """
    if not github_token:
        github_token = os.environ.get("GITHUB_TOKEN")
        if not github_token:
            raise Exception("GitHub personal access token is required. Pass it to the function or set the GITHUB_TOKEN env var.")

    # 1. Parse repository URL
    owner, repo = parse_github_url(repo_url)
    print(f"Target repository: {owner}/{repo}")

    # 2. Select workflow template file from current directory
    workflow_files = {
        "flask": "flask_cd.yml",
        "node": "node_cd.yml"
    }
    
    app_type_clean = app_type.lower().strip()
    source_file = workflow_files.get(app_type_clean)
    
    if not source_file:
        raise Exception(f"Unsupported app type: '{app_type}'. Supported types: 'flask', 'node'")
        
    if not os.path.exists(source_file):
        raise Exception(f"Workflow template file '{source_file}' not found in current directory.")

    with open(source_file, "r", encoding="utf-8") as f:
        workflow_content = f.read()

    # 3. Perform Git and API operations in a temporary directory
    temp_dir = tempfile.mkdtemp()
    try:
        # Use authenticated URL for git operations
        auth_url = f"https://x-access-token:{github_token}@github.com/{owner}/{repo}.git"
        
        print(f"Cloning repository into temporary directory...")
        clone_res = subprocess.run(["git", "clone", auth_url, temp_dir], capture_output=True, text=True)
        if clone_res.returncode != 0:
            clean_err = clone_res.stderr.replace(github_token, "********")
            raise Exception(f"Git clone failed: {clean_err}")

        # Get default branch name (usually main or master)
        default_branch = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], 
            cwd=temp_dir, 
            capture_output=True, 
            text=True, 
            check=True
        ).stdout.strip()
        print(f"Detected default branch: {default_branch}")

        # Create a new branch for the PR
        branch_suffix = str(uuid.uuid4())[:8]
        new_branch = f"add-cd-workflow-{app_type_clean}-{branch_suffix}"
        print(f"Creating new branch: {new_branch}")
        subprocess.run(["git", "checkout", "-b", new_branch], cwd=temp_dir, check=True)

        # Ensure directory structure exists and write workflow file
        workflows_dir = os.path.join(temp_dir, ".github", "workflows")
        os.makedirs(workflows_dir, exist_ok=True)
        dest_file_path = os.path.join(workflows_dir, "deploy.yml")
        
        with open(dest_file_path, "w", encoding="utf-8") as f:
            f.write(workflow_content)
        print(f"Copied {source_file} template contents to {dest_file_path}")

        # Configure local git repository context for commit
        subprocess.run(["git", "config", "user.name", "Toolforge Manager PR Creator"], cwd=temp_dir, check=True)
        subprocess.run(["git", "config", "user.email", "toolforge-manager@local"], cwd=temp_dir, check=True)
        
        # Add, commit and push changes
        subprocess.run(["git", "add", ".github/workflows/deploy.yml"], cwd=temp_dir, check=True)
        subprocess.run(["git", "commit", "-m", f"Add Continuous Deployment action workflow for {app_type_clean}"], cwd=temp_dir, check=True)
        
        print(f"Pushing branch {new_branch} to origin...")
        push_res = subprocess.run(["git", "push", "origin", new_branch], cwd=temp_dir, capture_output=True, text=True)
        if push_res.returncode != 0:
            clean_err = push_res.stderr.replace(github_token, "********")
            raise Exception(f"Git push failed: {clean_err}")

        # Create the PR via GitHub REST API
        print("Creating Pull Request on GitHub...")
        pr_title = f"Add CI/CD Workflow for {app_type.capitalize()}"
        pr_body = (
            f"This PR adds a default GitHub Action workflow for Continuous Deployment "
            f"configured specifically for **{app_type.capitalize()}** applications.\n\n"
            f"Workflow file added: `.github/workflows/deploy.yml`"
        )
        
        pr_response = create_pull_request(
            owner=owner,
            repo=repo,
            title=pr_title,
            head=new_branch,
            base=default_branch,
            body=pr_body,
            token=github_token
        )
        
        pr_url = pr_response.get("html_url")
        print(f"Successfully raised Pull Request! URL: {pr_url}")
        
        return {
            "success": True,
            "pr_url": pr_url,
            "branch": new_branch,
            "default_branch": default_branch
        }

    except Exception as e:
        print(f"Error executing PR pipeline: {e}")
        return {"success": False, "error": str(e)}
        
    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir)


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
        if runtime_clean == "static-spa":
            pkg_path = os.path.join(temp_dir, "package.json")
            pkg_data = {}
            if os.path.exists(pkg_path):
                with open(pkg_path, "r", encoding="utf-8") as f:
                    pkg_data = json.load(f)
            deps = pkg_data.setdefault("dependencies", {})
            if "serve" not in deps and "serve" not in pkg_data.get("devDependencies", {}):
                deps["serve"] = "^14.2.0"
                with open(pkg_path, "w", encoding="utf-8") as f:
                    json.dump(pkg_data, f, indent=2)
                    f.write("\n")
                files_to_add.append("package.json")
            out_dir = "build" if "react-scripts" in {**deps, **pkg_data.get("devDependencies", {})} else "dist"
            procfile_line = f"web: npx serve -s {out_dir} -l $PORT\n"
            pkg_label = "serve"
        else:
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


def create_gunicorn_setup_pr(
    repo_url,
    entry_file="app.py",
    app_var_name="app",
    port=8000,
    github_token=None,
):
    """Backward-compatible helper for Python/gunicorn PRs."""
    return create_http_server_setup_pr(
        repo_url=repo_url,
        runtime="python",
        entry_file=entry_file,
        app_var_name=app_var_name,
        port=port,
        github_token=github_token,
    )

