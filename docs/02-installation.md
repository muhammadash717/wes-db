# 2. Installation and configuration

## 2.1 Requirements

| Requirement | Notes |
|---|---|
| Linux server | Any distribution with Docker |
| Docker Engine + Docker Compose v2 | `docker compose version` must work (the commands use `docker compose`, not `docker-compose`) |
| Python 3.10 or newer | For ingestion, the API and the web app. A virtual environment is recommended |
| ~20 GB free disk | The dataset is about 8 GB; leave room for indexes, backups and growth |
| RAM | MongoDB is capped at 16 GB cache / 32 GB container by default; the dataset fits in RAM many times over |
| A modern browser | The web app loads jQuery, Bootstrap, DataTables, Chart.js and Font Awesome from public CDNs |

Python packages (your `requirements.txt` should list these):

| Package | Used by |
|---|---|
| `pymongo` | everything |
| `pandas` | ingestion (reading TSVs) |
| `python-dotenv` | everything (reads `.env`) |
| `fastapi`, `uvicorn` | REST API |
| `flask`, `flask-bcrypt` | web app |
| `gunicorn` (optional) | running the web app in production |

## 2.2 Step by step

```bash
# 1. Get the code
cd GenMongoDB

# 2. Configure credentials and limits
cp env.example .env
nano .env                       # at least: set MONGO_ROOT_PASSWORD

# 3. Start MongoDB (creates all indexes on the first start)
docker compose up -d
docker logs wes_variantdb 2>&1 | grep "All indexes created"    # should print one line

# 4. Python environment
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 5. Load the gene / HPO / OMIM table, then your samples  (see section 4)
python -m ingestion.load_genes --file supplementary/gene_hpo_omim.tsv
python -m ingestion.ingest --file sample_files/S001.tsv --sample-id S001 --batch batch_01
python -m ingestion.verify_db

# 6. Create a web login, then start the web app and the API
python3 flask_frontend/create_user.py create
python3 flask_frontend/app.py                         # http://127.0.0.1:5000
(cd db && uvicorn api:app --host 127.0.0.1 --port 8000)   # http://127.0.0.1:8000/docs
```

> **Important:** the index script (`db/init_indexes.js`) and the root user are only applied **the first time the
> database starts on an empty volume**. Changing `MONGO_ROOT_PASSWORD` in `.env` later does *not* change the password
> inside an existing database. See [changing the password](09-operations.md#97-security-checklist).

Run all `python -m ingestion....` commands **from the repository root** (the folder containing `ingestion/`), with the
virtual environment active.

## 2.3 The `.env` file

Every component reads the same `.env` file (Docker Compose, the ingestion tools, the API and the web app).

| Variable | Default / example | Used by | Meaning |
|---|---|---|---|
| `MONGO_ROOT_USERNAME` | `admin` | Docker, Python | MongoDB root user, created on first start |
| `MONGO_ROOT_PASSWORD` | `admin` | Docker, Python | Its password. **Change it.** Special characters are fine in Python (they are URL-encoded) |
| `MONGO_DATABASE` | `wes_variants` | Docker, Python, `init_indexes.js` | Database name |
| `MONGO_HOST` | `localhost` | Python | Host of the MongoDB server |
| `MONGO_PORT` | `27017` | Docker, Python | Published port on the host |
| `MONGO_BIND` | `127.0.0.1` | Docker | Interface the port is published on. `127.0.0.1` = only this machine. `0.0.0.0` = all interfaces (avoid) |
| `MONGO_CACHE_GB` | `16` | Docker | WiredTiger cache size in GB (`--wiredTigerCacheSizeGB`) |
| `MONGO_MEM_LIMIT` | `32g` | Docker | Hard memory cap for the container. Keep it above the cache size |
| `MONGO_CPUS` | `8` | Docker | CPU cap for the container |
| `CSRF_TRUSTED_ORIGINS` | `http://localhost:8000,...` | REST API | Comma-separated origins allowed by CORS (browser apps calling the API) |
| `FLASK_SECRET_KEY` | *(built-in default)* | Web app | Signs login sessions. **Set a long random value in production** |
| `FLASK_DEBUG` | unset (off) | Web app | `1` enables Flask's debugger and auto-reload. Never on a network-reachable server |
| `ALLOWED_HOSTS` | | | Present in the template for historical reasons; not read by the current code |

Generate a secret key with: `python3 -c "import secrets; print(secrets.token_hex(32))"`

## 2.4 What Docker starts

`docker-compose.yml` defines one service:

| Setting | Value | Why |
|---|---|---|
| Image | `mongo:8.0` | |
| Container name | `wes_variantdb` | used by `docker exec` / `docker logs` |
| `--wiredTigerCacheSizeGB` | `${MONGO_CACHE_GB:-16}` | Without it MongoDB takes about half of the host RAM, competing with your other workloads |
| `--wiredTigerCollectionBlockCompressor=zstd` | | Smaller files means fewer disk reads. Applies to collections created *after* start-up |
| `--slowms=100` | | Queries slower than 100 ms are written to the MongoDB log |
| `mem_limit`, `cpus` | `32g`, `8` | Protect the rest of the server |
| Port | `127.0.0.1:27017 -> 27017` | Not reachable from other machines unless you change `MONGO_BIND` |
| Volume | `mongo_data` (named volume) | All data lives here; see below to move it to an SSD |
| Init script | `./db/init_indexes.js` | Mounted read-only into `/docker-entrypoint-initdb.d/` |

**Put the data on an SSD** (the single biggest speed-up on an HDD server): replace the named volume with a bind mount.

```yaml
    volumes:
      - /mnt/ssd/mongo:/data/db        # instead of  - mongo_data:/data/db
```

(Do this on a fresh install, or stop the container and copy the data directory first.)

## 2.5 Ports and processes

| Process | Default address | Start command |
|---|---|---|
| MongoDB | `127.0.0.1:27017` | `docker compose up -d` |
| REST API | `127.0.0.1:8000` (`/docs` = interactive documentation) | `cd db && uvicorn api:app --host 127.0.0.1 --port 8000` |
| Web app | `0.0.0.0:5000` when started with `python3 flask_frontend/app.py` | see below |

To reach the services from other machines, put a reverse proxy (nginx, Caddy) with TLS and authentication in front of
them rather than exposing the ports directly.

### Running the web app and API as services

For anything beyond a quick test, run them under a process manager. Example `systemd` units (adjust paths and user):

```ini
# /etc/systemd/system/genmongodb-api.service
[Unit]
Description=GenMongoDB REST API
After=docker.service

[Service]
User=genmongo
WorkingDirectory=/opt/GenMongoDB/db
ExecStart=/opt/GenMongoDB/.venv/bin/uvicorn api:app --host 127.0.0.1 --port 8000
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/genmongodb-web.service
[Unit]
Description=GenMongoDB web app
After=docker.service

[Service]
User=genmongo
WorkingDirectory=/opt/GenMongoDB/flask_frontend
ExecStart=/opt/GenMongoDB/.venv/bin/gunicorn -w 2 -b 127.0.0.1:5000 app:app
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Then `sudo systemctl enable --now genmongodb-api genmongodb-web`. Note that the web app caches dashboard data per worker
process (see [8.2](08-web-frontend.md#82-dashboard)).

## 2.6 Creating web logins

```bash
python3 flask_frontend/create_user.py create     # asks for username, password (twice) and role
python3 flask_frontend/create_user.py list       # lists usernames and roles
```

* Accounts are stored in the `users` collection with a bcrypt password hash.
* The script re-launches itself with `sudo` when it is not run as root, so you may be asked for your sudo password.
* Roles (`admin` / `analyst`) are stored in the session, but the current code does **not** use them to restrict
  anything: every logged-in user can see everything.

## 2.7 Check that everything works

```bash
set -a; source .env; set +a        # make the .env values available to your shell (for the commands below)

# MongoDB is up and indexed
docker exec -i wes_variantdb mongosh -u "$MONGO_ROOT_USERNAME" -p "$MONGO_ROOT_PASSWORD" \
    --authenticationDatabase admin --quiet --eval 'db.getSiblingDB("'"$MONGO_DATABASE"'").variants.getIndexes().length'
# prints 13 (the _id index plus 12 others)

# The API answers
curl -s http://127.0.0.1:8000/health          # {"status":"ok","database":"wes_variants"}
curl -s http://127.0.0.1:8000/api/stats       # counts

# Data consistency after a load
python -m ingestion.verify_db
```

If something fails, see [10. Troubleshooting](10-troubleshooting.md).

## 2.8 Starting over

To wipe the database and rebuild from the TSVs, see [9.6 Resetting everything](09-operations.md#96-resetting-everything).
