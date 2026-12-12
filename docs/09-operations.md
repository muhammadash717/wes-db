# 9. Operations: running, monitoring, backing up

For whoever looks after the server. Commands assume you are in the repository root and have loaded the settings:

```bash
set -a; source .env; set +a
```

## 9.1 Routine at a glance

| When | What | How |
|---|---|---|
| After every load | check consistency | `python -m ingestion.verify_db` |
| Weekly | look at slow queries and disk space | 9.3 |
| Before big changes, and regularly | backup | 9.4 |
| After a MongoDB image update | check indexes and run `verify_db` | 9.8 |
| Occasionally | review users, passwords, firewall | 9.7 |

## 9.2 Day-to-day tasks

**Start, stop, status, logs**

```bash
docker compose up -d                 # start (creates the container and, the first time, the indexes)
docker compose stop                  # stop (data is kept in the volume)
docker compose ps
docker logs --tail 100 -f wes_variantdb
```

`docker compose down` removes the container but **keeps the data volume**. `docker compose down -v` also deletes the data.

**Add a sample**

```bash
python -m ingestion.validate_tsv sample_files/S403.tsv
python -m ingestion.ingest --file sample_files/S403.tsv --sample-id S403 --batch batch_09
python -m ingestion.verify_db
```

**Re-ingest a sample** (corrected file): add `--force`. See [4.6](04-ingestion.md#46-when-an-ingest-fails-or-a-sample-must-be-redone).

**Remove a sample**

There is no command-line switch for it, but the ingestion module contains the function that `--force` uses. It lowers the
cohort counters of the sample's variants, deletes its genotypes and sample record, and deletes variants that no sample
carries any more:

```bash
python - <<'EOF'
from pymongo import MongoClient
import ingestion.ingest as ing

db = MongoClient(f"mongodb://{ing.user}:{ing.password}@{ing.host}:{ing.port}/")[ing.database]
ing.remove_sample(db, "S403")          # change the sample id
EOF
python -m ingestion.verify_db
```

(Run it from the repository root. The entries in `ingestion_log` are kept as history.)

**Reload the gene / HPO / OMIM table:** `python -m ingestion.load_genes --file path/to/genes.tsv` ([4.2](04-ingestion.md#42-step-1-load-the-gene-table)).

**Open a shell, see which samples exist**

```bash
docker exec -it wes_variantdb mongosh -u "$MONGO_ROOT_USERNAME" -p "$MONGO_ROOT_PASSWORD" --authenticationDatabase admin "$MONGO_DATABASE"
> db.samples.find({}, {"metadata.batch": 1, "stats.total_variants": 1}).sort({"metadata.ingested_at": -1})
```

**Disk use**

```js
db.stats(1024 * 1024 * 1024)                    // GB: dataSize, storageSize, indexSize
db.genotypes.totalIndexSize() / 1e9             // index size of the biggest collection, in GB
```
```bash
docker system df -v | grep mongo_data
```

## 9.3 Monitoring and finding slow queries

**Is the cache under pressure?** (In the original setup it was not: about 8 GB of a 60 GB cache was used, with no evictions.)

```js
const c = db.serverStatus().wiredTiger.cache;
({
  inCacheGB:  c["bytes currently in the cache"] / 1e9,
  maxGB:      c["maximum bytes configured"] / 1e9,
  dirtyGB:    c["tracked dirty bytes in the cache"] / 1e9,
  pagesReadIntoCache: c["pages read into cache"],     // grows when data is read from disk
  evictedPages: c["unmodified pages evicted"] + c["modified pages evicted"]
})
```

If `inCacheGB` is close to `maxGB` **and** `evictedPages` keeps growing quickly, raise `MONGO_CACHE_GB` (and `MONGO_MEM_LIMIT`)
in `.env` and restart the container. If the cache is far from full, more cache will not help: look at the queries.

**Container resources:** `docker stats wes_variantdb` (CPU %, memory, disk and network I/O).
On the host, `iostat -x 5` shows whether the disk is saturated (`%util` near 100 with a high `await` on an HDD).

**Running operations**

```js
db.currentOp({active: true, secs_running: {$gt: 5}})      // anything running longer than 5 seconds
db.killOp(<opid>)                                          // stop one (use the opid from the line above)
```

**Slow queries.** The container is started with `--slowms=100`, so every operation slower than 100 ms is written to the log:

```bash
docker logs wes_variantdb 2>&1 | grep '"Slow query"' | tail -5
```

Each line is JSON. Read these fields: `attr.ns` (collection), `attr.durationMillis`, `attr.command` (the query),
`attr.planSummary` (`IXSCAN { ... }` is good, **`COLLSCAN`** means it read the entire collection) and `attr.docsExamined` versus
`attr.nreturned`. For a more detailed record for a few minutes:

```js
db.setProfilingLevel(1, {slowms: 100})                       // start
db.system.profile.find().sort({ts: -1}).limit(5).pretty()    // look
db.setProfilingLevel(0)                                      // stop
```

**Check one query** with `.explain("executionStats")` ([6.8](06-querying-mongosh.md#68-checking-performance-of-a-query)).

**Consistency:** `python -m ingestion.verify_db` ([4.6](04-ingestion.md#46-when-an-ingest-fails-or-a-sample-must-be-redone)).

## 9.4 Backup and restore

The database contains patient-derived data: **treat backups as sensitive**. Store them off the server, encrypted, with
restricted access, and never commit them to git.

**Backup** (the database, including the web users and index definitions; compressed, one file):

```bash
docker exec wes_variantdb sh -c 'mongodump -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" \
    --authenticationDatabase admin --db wes_variants --archive --gzip' > "backup_$(date +%F).archive.gz"
ls -lh backup_*.archive.gz
```

Run it when the server is quiet (it reads everything, which is slow on an HDD). Plan for several GB per backup.
Keep the original TSV files too: the whole database can be rebuilt from them (9.6).

**Restore** into the running container (replaces existing collections of the same name):

```bash
docker exec -i wes_variantdb sh -c 'mongorestore -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" \
    --authenticationDatabase admin --archive --gzip --drop' < backup_2026-12-12.archive.gz
python -m ingestion.verify_db
```

The dump contains the index definitions, so `mongorestore` rebuilds them; you do not need to run `init_indexes.js`.

**Test a restore** occasionally on another machine or a scratch container: an untested backup is only a hope.

## 9.5 Performance tuning

The data set is small enough (about 8 GB of data) to fit in the cache many times over, so tuning is mostly about reading
from the HDD less and doing less work per query.

1. **Warm up after a restart.** The first queries after starting MongoDB read from disk. Open the dashboard and run a typical
   sample query once, or run your usual `mongosh` queries, to bring the hot data into the cache.
2. **Keep queries index-driven** ([6.2](06-querying-mongosh.md#62-rules-of-thumb), [6.7](06-querying-mongosh.md#67-queries-to-be-careful-with)).
3. **Move the data directory to an SSD** if you can. In `docker-compose.yml` replace the named volume with a bind mount
   (`/mnt/ssd/mongo:/data/db`). This makes the biggest difference for cold reads and for loading. To move existing data:
   stop the container, copy the volume content to the new folder (keeping ownership), change the line, start the container.
4. **Host settings** (they apply to the whole server, not just the container; see MongoDB's "Production Notes" before
   changing): use XFS for the data disk, mount with `noatime`, keep the read-ahead low for random access, and
   disable transparent huge pages.
5. **Compression:** collections are created with zstd (smaller files, fewer disk reads). It applies to collections created
   after the setting; it is already on for a rebuilt database.
6. **Resource limits:** `MONGO_CACHE_GB`, `MONGO_MEM_LIMIT` and `MONGO_CPUS` in `.env` keep MongoDB from taking over a server
   that does other work. Changing them requires `docker compose up -d` to recreate the container.
7. **Loading:** one ingest at a time; for a very large first load consider the index trick in [4.5](04-ingestion.md#45-ingesting-many-samples).

## 9.6 Resetting everything

Use this when you want to start from scratch or when you have a new annotation release ([4.8](04-ingestion.md#48-refreshing-annotation-after-a-new-annotation-release)).
**It deletes all data**, so make a backup first (9.4).

```bash
docker compose down -v                  # removes the container AND the data volume
docker volume ls                        # make sure no old volume (e.g. ..._mongo_data) is left; remove with: docker volume rm <name>
docker compose up -d                    # new empty database; init_indexes.js runs automatically on the first start
python -m ingestion.load_genes --file path/to/genes.tsv
for f in sample_files/*.tsv; do
    python -m ingestion.ingest --file "$f" --sample-id "$(basename "${f%.tsv}")" --batch batch_01 >> ingest.log 2>&1
done
python -m ingestion.verify_db
python3 flask_frontend/create_user.py create      # users are lost with the volume unless restored from a backup
```

Without `-v`, the old data volume is kept and the indexes are **not** created again, because the init script only runs on
an empty volume.

## 9.7 Security checklist

| # | Check | How |
|---|---|---|
| 1 | `.env` is not in git and only you can read it | `.gitignore` has `.env`; `chmod 600 .env` |
| 2 | The database password is not the example one | `env.example` ships with `admin` / `admin` for convenience only |
| 3 | MongoDB is not reachable from the network | `MONGO_BIND=127.0.0.1` (default); firewall; use an SSH tunnel for remote tools ([6.1](06-querying-mongosh.md#61-connecting)) |
| 4 | The REST API is not public | bind to `127.0.0.1`; if others need it, put a reverse proxy with authentication / TLS in front ([7](07-rest-api.md)) |
| 5 | `FLASK_SECRET_KEY` is set to a long random value | `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| 6 | `FLASK_DEBUG` is not `1`, and the web app is not exposed directly | `python3 app.py` listens on all interfaces; use `gunicorn -b 127.0.0.1:5000` behind a proxy |
| 7 | The web app is served over HTTPS | reverse proxy; then set `SESSION_COOKIE_SECURE = True` ([8.7](08-web-frontend.md#87-security-notes)) |
| 8 | Only intended people have a web account | `create_user.py list`; roles are not enforced yet, so everyone sees all data |
| 9 | Backups and TSV/VCF files are protected | not in git, encrypted, off the server |
| 10 | Sample IDs do not contain patient names | the IDs appear in the database, API, web pages, exports, logs and in `sample_files/`; use pseudonymous IDs |
| 11 | Sample files committed to git are synthetic or anonymised | `.gitignore` ignores `*.tsv` except `sample_files/sample_*.tsv` |

**Changing the database password.** `MONGO_ROOT_PASSWORD` in `.env` is only used when the database is created for the first time.
Changing it later does not change the password inside MongoDB. Do it in two steps:

```bash
docker exec -it wes_variantdb mongosh -u "$MONGO_ROOT_USERNAME" -p "$MONGO_ROOT_PASSWORD" --authenticationDatabase admin \
    --eval 'db.getSiblingDB("admin").changeUserPassword("admin", passwordPrompt())'    # use your admin user name
# then edit .env, set MONGO_ROOT_PASSWORD to the new password, restart the web app / API
```

**Optional: a read-only account for the web app and the REST API.** Neither needs to write to the variant data (the
web app only reads the `users` collection).

```js
// in mongosh, as the admin user
db.getSiblingDB("admin").createUser({
  user: "wes_reader", pwd: passwordPrompt(),
  roles: [{role: "read", db: "wes_variants"}]
})
```

Give the web app and API this user through their service environment (for example a separate `EnvironmentFile=` in the
systemd unit with `MONGO_ROOT_USERNAME=wes_reader` and its password); variables that are already set in the environment take
precedence over `.env`. The ingestion tools and `create_user.py` still need the admin account.

## 9.8 Upgrades

* **MongoDB image** (`mongo:8.0`): the tag follows the latest 8.0.x patch. Back up, then `docker compose pull && docker compose up -d`, then
  `python -m ingestion.verify_db`. For a new major version, read MongoDB's upgrade notes first (feature compatibility version) and
  change the tag deliberately.
* **Python packages:** upgrade in a copy of the virtual environment first and run the checks in [11.8](11-developer-guide.md#118-testing).
* **This code:** after pulling a new version, check the [migration notes](11-developer-guide.md#116-migration-notes-v1--v2) and the index
  list in `db/init_indexes.js`. New indexes are not added to an existing database automatically; create them by hand in `mongosh`.
