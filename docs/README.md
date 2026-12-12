# Documentation

Documentation for the WES variant database: MongoDB storage, ingestion tools, a Python query library, a REST API and a web
application.

## Where to start

| You are... | Read |
|---|---|
| **New to the project** | [1. Overview](01-overview.md), then the glossary at its end |
| **Setting it up on a server** | [2. Installation](02-installation.md), then [4. Ingestion](04-ingestion.md) |
| **A user who searches variants in the browser** | [8. Web application](08-web-frontend.md) |
| **An analyst writing scripts / notebooks** | [5. Python](05-querying-python.md), [7. REST API](07-rest-api.md) |
| **Comfortable with MongoDB** | [3. Data model](03-data-model.md), [6. mongosh cookbook](06-querying-mongosh.md) |
| **Looking after the server** | [9. Operations](09-operations.md), [10. Troubleshooting](10-troubleshooting.md) |
| **Changing the code** | [11. Developer guide](11-developer-guide.md), [3. Data model](03-data-model.md) |

## Chapters

1. [Overview](01-overview.md): what the system is, architecture, design principles, glossary
2. [Installation](02-installation.md): requirements, `.env`, Docker, services, first checks
3. [Data model](03-data-model.md): every collection, field and index
4. [Ingestion](04-ingestion.md): loading genes and samples, validation, failures, verification
5. [Querying from Python](05-querying-python.md): the `db_queries` library
6. [Querying with mongosh](06-querying-mongosh.md): cookbook of queries
7. [REST API](07-rest-api.md): endpoints, parameters, examples
8. [Web application](08-web-frontend.md): dashboard, search, sample pages, tables and export
9. [Operations](09-operations.md): daily tasks, monitoring, backup, tuning, security
10. [Troubleshooting](10-troubleshooting.md): symptom, cause, fix
11. [Developer guide](11-developer-guide.md): code layout, how to extend, limitations, testing

## Cheat sheet

```bash
# start the database
docker compose up -d

# load data
python -m ingestion.load_genes --file genes.tsv
python -m ingestion.validate_tsv sample_files/S001.tsv
python -m ingestion.ingest --file sample_files/S001.tsv --sample-id S001 --batch batch_01
python -m ingestion.verify_db

# use it
(cd db && uvicorn api:app --host 127.0.0.1 --port 8000)          # REST API,  http://127.0.0.1:8000/docs
(cd flask_frontend && python3 app.py)                            # web app,   http://127.0.0.1:5000
python3 flask_frontend/create_user.py create                     # new web login

# look after it
docker logs wes_variantdb | grep '"Slow query"'                  # slow queries
docker exec wes_variantdb sh -c 'mongodump -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin --db wes_variants --archive --gzip' > backup.archive.gz
```

| Task | Command / place |
|---|---|
| Rare pathogenic variants of a sample | web: Samples > View Variants > Rare Pathogenic; API: `/api/samples/S001/variants?mode=rare_pathogenic`; Python: `get_sample_rare_pathogenic("S001")` |
| Who carries a variant | web: search, "Carrier Samples" column; API: `/api/variants/3:71774498:C:A`; Python: `get_carriers(id)` |
| Variants in a gene | web: Gene / ACMG tab; API: `/api/variants?gene=PROK2`; Python: `by_gene("PROK2")` |
| Fix wrong counters | `python -m ingestion.recompute_cohort` |
| Redo a sample | `python -m ingestion.ingest ... --force` |
| Remove a sample | [9.2](09-operations.md#92-day-to-day-tasks) |
