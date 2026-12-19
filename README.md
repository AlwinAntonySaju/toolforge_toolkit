# Deployr

Deployr is a web dashboard and Flask backend for managing and deploying tools to Wikimedia Toolforge using the Toolforge Components Service (`toolforge.yaml` `v1beta1`).

## Prerequisites

* A Wikimedia Developer account (Wikitech).
* Your public SSH key registered in Wikitech preferences (or generated from the UI).
* A registered Toolforge tool account.

## Setup

Install dependencies and start the server:
```bash
pip install -r requirements.txt
python app.py --port 8765
```

Open `http://localhost:8765/` in your browser and configure your Wikimedia username, SSH key path, and bastion host in **Settings**.

Configuration is stored in `~/.toolforge_config.json` (with environment variable fallbacks from `.env`).

## Features

* **Catalogue Management**: Add tools by Git URL, auto-inspect GitHub repositories for runtime/stack detection, and store them in SQLite or MySQL/MariaDB.
* **Toolforge Components Deploy**: Generates `toolforge.yaml` (`v1beta1`), syncs environment variables via `toolforge envvars`, and triggers builds/deployments via the Toolforge Components API.
* **HTTP Server PR Helper**: Opens a GitHub PR adding `gunicorn` or `serve` and a `Procfile` when missing.
* **Webservice Control**: Check live deployment status and start, stop, or restart Toolforge webservices.
