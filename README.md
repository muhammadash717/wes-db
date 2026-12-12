# GenMongoDB

A MongoDB-based database for storing, tracking, and analysing genetic variants from Whole Exome Sequencing.

> **Schema v2.** Gene/HPO/OMIM data is stored once per gene, sample genotypes live in their own collection,
> and cohort frequency is computed at query time. See `supplementary/schema_v2.md` for the exact field contract.

---

## Documentation

Full documentation is in [`docs/`](docs/README.md):

| | |
|---|---|
| [Overview](docs/01-overview.md) · [Installation](docs/02-installation.md) · [Data model](docs/03-data-model.md) | what it is, how to set it up, every collection / field / index |
| [Ingestion](docs/04-ingestion.md) | loading genes and samples, validation, recovery, verification |
| [Python](docs/05-querying-python.md) · [mongosh](docs/06-querying-mongosh.md) · [REST API](docs/07-rest-api.md) · [Web app](docs/08-web-frontend.md) | ways to query the data |
| [Operations](docs/09-operations.md) · [Troubleshooting](docs/10-troubleshooting.md) · [Developer guide](docs/11-developer-guide.md) | backup, monitoring, security, fixing problems, extending the code |

---

## Database `wes_variants` Architecture

### Five collections

| Collection | One document (row) per | Purpose |
|---|---|---|
| `variants` | Unique variant | Write-once annotation + cohort counters (`sample_count`, `het_count`, `hom_count`) |
| `genes` | Gene symbol (~20K) | Gene description, HPO terms, OMIM diseases (loaded once from a TSV) |
| `genotypes` | Sample x variant | Genotype, zygosity, priority score, matched HPO + a few denormalized fields |
| `samples` | Sample | Metadata and stats only (no variant list) |
| `ingestion_log` | Ingestion event | Audit trail (`running` / `success` / `failed`) |

### Cohort frequency

`variants.cohort.sample_count / het_count / hom_count` are maintained during ingestion with `$inc`.
`cohort.frequency` is **not stored**: the query layer computes `sample_count / total_samples` when results are read.
To filter by frequency, filter on `cohort.sample_count` (the total is a constant).

`python -m ingestion.recompute_cohort` rebuilds the counters from `genotypes`. It is only for repair
(interrupted ingest, manual edits); `compute_frequencies.py` no longer exists.

---

## Quick start

### 1 - Start MongoDB

Credentials and resource limits are read from `.env`. Copy the template first:

```bash
cp env.example .env  # set a real password before any deployment
docker compose up -d
```

`db/init_indexes.js` runs automatically **only the first time, on an empty data volume**.
For an existing database apply it by hand:

```bash
docker exec -i wes_variantdb mongosh -u "$MONGO_ROOT_USERNAME" -p "$MONGO_ROOT_PASSWORD" \
    --authenticationDatabase admin "$MONGO_DATABASE" < db/init_indexes.js
```

### 2 - Create a Python venv and install dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3 - Create Flask admin user & start app

```bash
python3 flask_frontend/create_user.py
python3 flask_frontend/app.py               # http://127.0.0.1:5000
```
> Flask frontend notes (schema v2): search results and the filtered sample views get a rebuilt `cohort.samples` carrier list
> from `genotypes` (`db_queries.attach_carriers`); the "All Variants" sample view only shows that sample's genotype (`sample`).
> Dashboard charts are cached for 10 minutes (and recomputed when the variant/sample counts change).
> The Werkzeug debugger is off unless you start the app with `FLASK_DEBUG=1`.

### 4 - Enable the JSON endpoints

```bash
cd db
uvicorn api:app --host 0.0.0.0 --port 8000

# curl http://localhost:8000/api/stats
# Interactive docs: http://localhost:8000/docs
```

### 5 - Load genes, validate and ingest samples

```bash
# Once (and again whenever the gene/HPO/OMIM table changes). Safe to re-run.
python -m ingestion.load_genes --file supplementary/gene_hpo_omim.tsv

# Exits non-zero on failure.
python -m ingestion.validate_tsv path/to/sample.tsv

# Real ingest (see all options below). Run ONE ingest at a time.
python -m ingestion.ingest --file sample.tsv --sample-id S001 --batch batch_01

# Optional consistency check after a load
python -m ingestion.verify_db
```

No frequency step is needed any more.

All `ingest` options:

```
[REQUIRED]
        --file        Path to the genebe-annotated TSV
        --sample-id   Unique sample identifier - used as the sample document _id

[OPTIONAL with defaults]
        --mongo       MongoDB URI (default: built from the .env values)
        --batch-size  Bulk write batch size (default: 2000)

[OTHERS]
        --batch       Optional batch label for grouping samples
        --dry-run     Parse first row and print the variant + genotype documents - no DB writes
        --force       Re-ingest: undoes the sample's previous data first
```

If an ingest fails half way, `ingestion_log` shows `failed`. Re-run the same command with `--force`, then run
`python -m ingestion.recompute_cohort` to make the counters exact.

---

## Migrating from the v1 layout (rebuild from the TSVs)

The v1 and v2 layouts cannot share a database, so rebuild from the original TSVs.

```bash
# 0. Keep a backup of the old database (restore later with mongorestore --archive --gzip)
docker exec wes_variantdb sh -c 'mongodump -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" \
    --authenticationDatabase admin --archive --gzip' > backup_v1.archive.gz

# 1. Drop the old container + volume (check the volume name with: docker volume ls)
docker compose down
docker volume rm genvardb-mongodb_mongo_data

# 2. Update .env from env.example, then start the new database (indexes are created on first start)
docker compose up -d
docker logs wes_variantdb 2>&1 | grep "All indexes created"

# 3. Load genes, then every sample (sequentially)
source .venv/bin/activate
python -m ingestion.load_genes --file supplementary/gene_hpo_omim.tsv
ls sample_files | while read file; do
    python -m ingestion.ingest --file sample_files/"${file}" --sample-id "${file%.tsv}" --batch batch_01
done

# 4. Verify
python -m ingestion.verify_db
```

---

## Project structure

```
GenMongoDB/
├── db
│   ├── api.py                      JSON endpoints (read-only)
│   └── init_indexes.js             All MongoDB indexes (auto-applied on first start)
├── docker-compose.yml              Container setup (memory/CPU limits, zstd, slow-query log)
├── docs                            Full documentation (start at docs/README.md)
├── env.example                     Credential + resource template
├── flask_frontend
│   ├── app.py                      Main Flask app script
│   ├── create_user.py              Script to create/list flask users
│   ├── db_queries.py               Functions for pre-defined DB queries
│   ├── static/  templates/
├── ingestion
│   ├── load_genes.py               Gene/HPO/OMIM TSV -> `genes`
│   ├── ingest.py                   CLI - loads one sample TSV (variants + genotypes + sample)
│   ├── parsers.py                  Field-level parsing (no DB dependency)
│   ├── validate_tsv.py             Pre-ingest column and data sanity check
│   ├── recompute_cohort.py         Repair: rebuild cohort counters from genotypes
│   └── verify_db.py                Post-load consistency checks
├── requirements.txt
├── sample_files/                   Sample TSVs
└── supplementary
    ├── column_names.txt            Annotation columns in the sample TSV
    ├── gene_hpo_omim.tsv           Gene / HPO / OMIM reference table
    └── schema_v2.md                Field-level schema contract
```

---

## Document structures (with example values)

### `variants`

```
_id            3:71774498:C:A
chr            3
pos            71774498                    (integer)
ref / alt      C / A
gene_symbol    PROK2
hgvs_c         c.232G>T
hgvs_p         p.Gly78*
dbsnp          rs868109280
effect         stop_gained
mane_select    NM_001126128.2

acmg{}         acmg_score, acmg_classification, acmg_criteria[]
scores{}       *_prediction, *_score        (only the tools that produced a value)
clinvar{}      clinvar_classification, clinvar_disease, clinvar_review_status, clinvar_submissions_summary
pop_freq{}     gnomad_exomes_af, gnomad_genomes_af, gnomad_mito_*
miscellaneous{}  typed values (numbers are numbers, "True" -> true); empty/NaN values are omitted
novel          true   (stored only when absent from gnomAD, dbSNP and ClinVar)

cohort{}       sample_count, het_count, hom_count
```
Null and NaN fields are not stored. Queries such as `{"pop_freq.gnomad_exomes_af": None}` still match them.

### `genes`

```
_id            PROK2
gene{}         gene_hgnc_id, NCBI_gene, Gene_description
OMIM           [ "Hypogonadotropic hypogonadism 7 without anosmia, AR", ... ]
hpo{}          HPO_IDs[], HPO_Terms[]
disease{}      OMIM_gene, OMIM_IDs[], Diseases_description[]
```

### `genotypes`

```
sample_id, variant_id, genotype, zygosity, priority_score,
Matched_HPO_Count, Matched_HPO_Terms[], Matched_HPO_Ratio,
gene_symbol, acmg_class, gnomad_exomes_af, gnomad_genomes_af      (copied from the variant)
```

### `samples`

```
_id / sample_id   S001
metadata{}        filename, batch, ingested_at
stats{}           total_variants, het_count, hom_count, skipped
```

---

## Index Reference

All indexes are created by `db/init_indexes.js`.

### `variants`

| Pattern | Purpose |
| --- | --- |
| `chr + pos` | Coordinate lookups and region scans |
| `dbsnp` (sparse) | rsID lookups |
| `gene_symbol + acmg.acmg_classification` | Variants of a gene, optionally by class |
| `acmg.acmg_classification + gene_symbol` | Covered query for "pathogenic variants per gene" |
| `effect` | Consequence filter |
| `clinvar.clinvar_classification` | ClinVar class lookups |
| `hgvs_c + gene_symbol`, `hgvs_p + gene_symbol` | HGVS lookups |
| `pop_freq.gnomad_exomes_af`, `pop_freq.gnomad_genomes_af` | Rare variant filters |
| `cohort.sample_count` | Singletons / cohort count filters |
| `novel` (partial, only `true`) | Novel variants |

### `genes`

| Pattern | Purpose |
| --- | --- |
| `hpo.HPO_Terms`, `hpo.HPO_IDs` | Phenotype to gene lookups |
| `OMIM`, `disease.OMIM_IDs` | Disease to gene lookups |
| `gene.gene_hgnc_id` (sparse) | HGNC id lookups |

### `genotypes`

| Pattern | Purpose |
| --- | --- |
| `sample_id + variant_id` (unique) | All variants of a sample; prevents duplicates |
| `sample_id + acmg_class` | "Pathogenic variants of sample X" |
| `sample_id + priority_score` | Ranked variants of a sample |
| `variant_id + sample_id` | Carriers of a variant |

### `samples`, `ingestion_log`

`metadata.batch` (sparse), `metadata.ingested_at`; `ingestion_log.sample_id`, `ingestion_log.ingested_at`.

---

## Query examples

```python
from db_queries import *

get_db_variants()      # total variants (metadata read, instant)
get_db_samples()       # total samples
get_db_pathogenic()    # pathogenic or likely pathogenic
get_db_novel()         # novel variants (not in gnomAD, dbSNP or ClinVar)
get_db_singletons()    # variants present in only one sample
get_db_stats()         # all of the above in one call
get_pathogenic_per_gene()   # {gene: number of P/LP variants}

by_gene("PROK2");  by_gene("PROK2", "Pathogenic")
by_acmg("Pathogenic")
by_hgvs("c.232G>T", "PROK2");  by_hgvs("p.Gly78*")
by_dbsnp("rs868109280")
by_position("3", "71774498");  by_position("3", "71774497", "71774499")
by_ref_alt("3", "71774498", "C", "A")
by_omim("Usher");  by_hpo("infertility");  by_clinvar("pathogenic")
get_gene("PROK2");  get_carriers("3:71774498:C:A")

list_db_samples();  sample_info("S001")
get_sample_rare_pathogenic("S001")   # rare (gnomAD < 1%) && P/LP
get_sample_priority_20("S001")       # priority score > 20
get_sample_unique_variants("S001")   # only in this sample
get_sample_all_variants("S001")
get_shared_variants("S001", "S002")

filter_by_sample(by_omim("Usher"), "S001")
get_common_dicts(by_omim("Usher"), by_hpo("infertility"))
export_tsv(by_omim("Usher"), "usher_variants.tsv")
```

---

## Monitoring

```js
// mongosh: log and inspect slow queries
db.setProfilingLevel(1, { slowms: 100 })
db.system.profile.find({ millis: { $gt: 100 } }).sort({ ts: -1 }).limit(10)

// index usage (accesses.ops == 0 means the index is a candidate to drop)
db.variants.aggregate([{ $indexStats: {} }])

// per-query check: totalDocsExamined should be close to nReturned, and there should be no COLLSCAN
db.genotypes.find({ sample_id: "S001", acmg_class: "Pathogenic" }).explain("executionStats")
```

```bash
docker stats wes_variantdb      # container CPU / memory
iostat -x 5                     # host disk: %util near 100 and high r_await = the HDD is the limit
```

---

## Security

Default credentials (`admin` / `admin`) are for local development only.

Before any network-accessible deployment:
1. Set strong passwords in `.env`
2. MongoDB is published on `127.0.0.1` by default (`MONGO_BIND`); never expose port `27017` to the internet
3. Never commit `.env`
