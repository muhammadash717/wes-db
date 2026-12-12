# 10. Troubleshooting

Find the symptom, read the cause, apply the fix. For messages produced by the ingestion tools see also
[4.4](04-ingestion.md#44-step-3-ingest-a-sample).

## 10.1 Installation and connection

| Symptom | Likely cause | Fix |
|---|---|---|
| `Authentication failed` / `requires authentication` | wrong user or password in `.env`, or `.env` was changed **after** the first start (the password is only applied when the database is first created) | put the password that the database really has into `.env`, or change the database password ([9.7](09-operations.md#97-security-checklist)) |
| `ServerSelectionTimeoutError` / `Connection refused` | container not running, wrong `MONGO_HOST` / `MONGO_PORT`, or you are on another machine (port is bound to `127.0.0.1`) | `docker compose ps`; `docker logs wes_variantdb`; use an SSH tunnel ([6.1](06-querying-mongosh.md#61-connecting)) |
| `docker compose up`: `variable is not set` warnings | no `.env` next to `docker-compose.yml` | `cp env.example .env`, edit it |
| `port is already allocated` | another MongoDB is using 27017 | change `MONGO_PORT` in `.env` |
| Indexes are missing (`getIndexes()` shows only `_id`) | the volume existed already, so `init_indexes.js` did not run | run it by hand: `docker exec -i wes_variantdb mongosh -u ... -p ... --authenticationDatabase admin wes_variants < db/init_indexes.js` |
| `docker compose up` fails with "out of memory" / container is killed (`OOMKilled`) | `MONGO_MEM_LIMIT` is lower than the cache plus working memory | raise `MONGO_MEM_LIMIT` above `MONGO_CACHE_GB` (e.g. 16 GB cache, 32 GB limit) |
| `ModuleNotFoundError: pymongo` (or another package) | virtual environment not active / packages not installed | `source .venv/bin/activate; pip install -r requirements.txt` |
| `python -m ingestion.ingest`: `No module named ingestion` | not run from the repository root | `cd` to the root, then run it again |
| `TypeError` about the database name when importing `db_queries` / starting the web app | `MONGO_DATABASE` missing in `.env` | add `MONGO_DATABASE=wes_variants` |
| `Failed to connect to MongoDB server` printed by the web app / `db_queries` | MongoDB is not reachable with the `.env` settings | as for `ServerSelectionTimeoutError` |

## 10.2 Loading data

| Symptom | Likely cause | Fix |
|---|---|---|
| `Missing required columns` | wrong file, or a different export | compare the header with the list in [4.1](04-ingestion.md#41-input-files) |
| `Sample 'X' was already ingested` | you ran it twice | nothing is changed; use `--force` only if you want to redo it |
| `A previous ingest of 'X' did not finish` | an earlier run crashed or was interrupted | `ingest --force`, then `python -m ingestion.recompute_cohort` ([4.6](04-ingestion.md#46-when-an-ingest-fails-or-a-sample-must-be-redone)) |
| Many `skipped` rows | missing `priority_score`, or missing chr / pos / ref / alt | `validate_tsv` shows the line numbers |
| `N gene symbols ... are not in 'genes'` | the gene table uses other symbols than your annotation | variants load, but without HPO / OMIM; fix the symbols (aliases) or extend the gene table, then re-run `verify_db` for the coverage figure |
| `verify_db`: `genotypes != sum(cohort.sample_count)` | counters out of date after a crash or manual change | `python -m ingestion.recompute_cohort` |
| `verify_db`: genotype sample IDs differ from `samples` | a crashed ingest left genotypes without a sample record | re-ingest that sample with `--force` |
| `DuplicateKeyError` on `idx_geno_sample_variant` | two ingests of the same sample ran at once, or a crash | wait for running loads to finish; `ingest --force` for that sample |
| Loading is slow | HDD, many indexes, other load on the server, huge `--batch-size` | one ingest at a time; check `iostat`; SSD ([9.5](09-operations.md#95-performance-tuning)); the index trick ([4.5](04-ingestion.md#45-ingesting-many-samples)) |
| `No space left on device` | disk full (the data, backups, or Docker logs) | free space (old backups, `docker system prune` after checking what it removes), then rerun the failed sample with `--force` |

## 10.3 Searching and results

| Symptom | Likely cause | Fix |
|---|---|---|
| A gene search finds nothing | gene symbols are case-sensitive in `by_gene` / the web search | use the exact symbol (`PROK2`) |
| Searching "VUS" finds nothing | the data stores another label (e.g. `Uncertain Significance`) | `db.variants.distinct("acmg.acmg_classification")`, then use the stored label (or change the dropdown in `search.html`) |
| A lower-case allele (`c`) found nothing | old code compared case-sensitively | fixed: alleles are upper-cased now. Make sure you use this version |
| Variants have no HPO / OMIM data | their gene symbol is not in `genes` | [4.4](04-ingestion.md#44-step-3-ingest-a-sample) |
| An OMIM / HPO search returns far more variants than expected | it matches the **gene's** annotation and returns every variant in those genes | filter further (ACMG class, rare, sample) |
| "Rare" variants include ones with a high gnomAD frequency | a missing value in the other gnomAD set counts as rare | [7.5](07-rest-api.md#75-the-rare-filter-max_af) |
| `cohort.frequency` changed | frequency is `sample_count / current number of samples` | expected after adding samples |
| Chromosome `M` or `MT` cannot be searched in the web app | the dropdown has 1-22, X, Y | use the REST API (`chr=M`) or `mongosh`; or extend the dropdown in `search.html` |
| The REST API says `422 Unprocessable Entity` | an invalid parameter (e.g. `limit` above 500) | read the message in the response |
| `total` is `null` | counting took more than 5 s | add filters, or ignore the total and page with `count` |

## 10.4 Speed

| Symptom | Likely cause | Fix |
|---|---|---|
| The first query after a restart is slow, later ones are fast | cold cache on a hard disk | warm up ([9.5](09-operations.md#95-performance-tuning)); SSD |
| One query is always slow | it is not using an index | `.explain("executionStats")`: `COLLSCAN`? ([6.8](06-querying-mongosh.md#68-checking-performance-of-a-query)); see [6.7](06-querying-mongosh.md#67-queries-to-be-careful-with) |
| Everything is slow and `docker stats` shows high I/O | HDD saturated by a load, backup or another program | schedule heavy jobs separately; `iostat -x 5` |
| The cache is full and evicting | the cache is smaller than the working set | raise `MONGO_CACHE_GB` ([9.3](09-operations.md#93-monitoring-and-finding-slow-queries)) |
| The browser freezes on a sample page | **All Variants** loads ~38,000 rows | use the filtered views, or the REST API with `format=tsv` |
| The dashboard is slow to appear the first time | charts are calculated, then cached for 10 minutes | wait; later loads are instant |
| Dashboard numbers did not change after an ingest | cache per web process, up to 10 minutes | wait, or restart the web app |

## 10.5 Web application

| Symptom | Likely cause | Fix |
|---|---|---|
| Cannot log in | no account, wrong password | `create_user.py list` / `create` |
| Logged out frequently | the session lasts 8 hours; or several app instances use different `FLASK_SECRET_KEY` values | set the same `FLASK_SECRET_KEY` everywhere |
| The dashboard charts stay empty | the browser cannot reach the CDN, or `/api/dashboard/charts` returned an error | check the browser's developer console (F12 > Network); look at the app's terminal output |
| Tables look unstyled | CDN files blocked | [8.7](08-web-frontend.md#87-security-notes) |
| `create_user.py` asks for a sudo password | it re-launches itself as root on purpose | enter it; or edit the script if you do not want that |

## 10.6 Still stuck?

Collect this information before asking someone:

```bash
docker compose ps
docker logs --tail 200 wes_variantdb
python -m ingestion.verify_db
python --version; pip list 2>/dev/null | grep -i -E "pymongo|flask|fastapi|pandas"
```
and the exact command and the complete error text (remove passwords).
