# 11. Developer guide

For programmers who want to understand, change or extend the code.

## 11.1 Code layout

```
GenMongoDB/
├── docker-compose.yml          MongoDB 8.0 container (cache cap, zstd, slow-query log, localhost-only port)
├── env.example                 template for .env
├── db/
│   ├── init_indexes.js         creates all indexes (runs automatically on an EMPTY data volume only)
│   └── api.py                  read-only FastAPI REST API
├── ingestion/
│   ├── parsers.py              pure functions: TSV row -> documents (no database access)
│   ├── ingest.py               CLI: loads one sample; also remove_sample()
│   ├── load_genes.py           CLI: loads the gene / HPO / OMIM table
│   ├── validate_tsv.py         CLI: checks a sample file
│   ├── recompute_cohort.py     CLI: rebuilds the cohort counters from genotypes
│   └── verify_db.py            CLI: consistency checks
├── flask_frontend/
│   ├── db_queries.py           query library (also used from scripts / notebooks)
│   ├── app.py                  Flask routes
│   ├── create_user.py          CLI: web accounts
│   ├── templates/              Jinja2 pages (base, dashboard, login, search, samples, sample_detail)
│   └── static/{css,js}/        style.css, table_utils.js (interactive tables, export)
├── supplementary/schema_v2.md  schema summary
└── docs/                       this documentation
```

| Module | Responsibility | Depends on |
|---|---|---|
| `parsers.py` | all knowledge about the TSV columns and how they map to documents | pandas |
| `ingest.py` | database writes during loading; bookkeeping (log, counters) | `parsers`, pymongo |
| `db_queries.py` | every read query used by the web app; joins done in Python | pymongo |
| `app.py` | HTTP, sessions, JSON conversion | `db_queries`, Flask |
| `table_utils.js` | table behaviour and the TSV export columns | jQuery, DataTables |
| `api.py` | the same read logic as `db_queries`, exposed as REST (separate file, no import of `db_queries`) | FastAPI |

> `api.py` and `db_queries.py` intentionally duplicate a few helpers (`rare_condition`, `match_values`, ...) so that the API can be
> deployed on its own. If you change query semantics in one, change the other.

## 11.2 How data flows

**Write path (ingestion).** `ingest.py` reads the TSV with `parsers.read_tsv`, and for each row `parsers.build_variant_doc` and
`parsers.build_genotype_doc` create documents. Variants are written with an upsert: all annotation under `$setOnInsert` (written
once), the three cohort counters under `$inc`. Genotypes are inserted. The sample document is written last.

**Read path (a typical query).** Resolve the *small* thing first (a sample's genotypes, the gene symbols for an OMIM term), then
fetch the *big* documents by `_id` in chunks of 5000 and attach the data that lives elsewhere (`attach genes`, `add frequency`).
Nothing needs a MongoDB `$lookup` join, which keeps every step an indexed lookup.

```mermaid
flowchart LR
    Q[request] --> A[find in genotypes<br/>or genes]
    A -->|variant_ids / symbols| B[find variants<br/>_id $in chunk]
    B --> C[attach gene data<br/>find genes _id $in]
    C --> D[add cohort.frequency]
    D --> E[response]
```

## 11.3 Conventions

* **Documents** follow [3.2](03-data-model.md#32-conventions-that-apply-everywhere): no nulls/NaN/empty values, typed numbers, upper-case alleles, IDs as `CHR:pos:REF:ALT`.
* **Write-once annotation.** Never update annotation fields on an existing variant in ordinary code; only `cohort.*` changes.
* **Normalise input at the edge** (`norm_chr`, upper-casing alleles) so stored values can be compared exactly and indexes used.
* **Prefer exact matches and `$in`** over regexes on `variants`. For "contains" searches on small categorical fields, look up the matching
  stored values first (`match_values`), then query with `$in`.
* **Keep the ingestion logic in `parsers.py` free of I/O**: easy to test with a dictionary.
* **Large lists go in chunks** (`ID_CHUNK = 5000`) to stay below BSON's 16 MB command limit.
* **Never import `db_queries` from the ingestion code**: it connects at import time and exits on failure.

## 11.4 How to change things

### Add a TSV column to the variants

1. Add the column name to the matching list in `parsers.py` (`SCORE_COLS`, `POP_COLS`, `MISC_COLS`) or write a small builder if it needs
   its own structure (see `build_clinvar`). Values are cleaned and typed by `coerce_scalar` / `prune`.
2. Add it to `check_tsv_columns` if it must be present, and to `validate_tsv.py` if it needs checks.
3. Existing variants are **not** updated (write-once): re-ingest from scratch ([9.6](09-operations.md#96-resetting-everything)) to fill it for the whole cohort.
4. If it should be searchable, add an index ([below](#add-an-index)); if it should show in the web tables, add it to `VARIANT_EXPORT_COLUMNS` in `table_utils.js`.

### Add a search type to the web app

1. Write the function in `db_queries.py`, returning `_finish(list(variants.find(query)))`.
2. In `app.py`, add a branch in `api_search` for a new `mode`, then call `dbq.attach_carriers(results)` (already done after the branches).
3. In `templates/search.html`, add a tab with a form, and a `$('#form-xyz').submit(...)` handler that calls `executeSearch('xyz', {...})`.
4. Mirror it in `api.py` as a filter of `/api/variants` so the REST API stays in step.

### Add a filter to the REST API

Add a parameter to `search_variants` in `api.py` and append a condition to `conds` (variant level) or, when it should work with a
sample, to `target` (genotype level if a sample is given). If it needs a different field on `genotypes`, see 11.5.

### Add an index

1. Add `createIndex` with a **name** to `db/init_indexes.js` (for new installations).
2. Create it on the running database by hand (the init script does not run again):
   `db.variants.createIndex({"effect": 1}, {name: "idx_var_effect"})`. On the 15 M-document `genotypes` collection this takes minutes and uses disk.
3. Update [3.8](03-data-model.md#38-indexes). Verify use with `.explain("executionStats")`.

### Add a dashboard chart

Add the aggregation to `get_dashboard_charts` (it is cached and invalidated by sample / variant counts), add a `<canvas>` and the Chart.js
code to `dashboard.html`. Aggregations over all variants are scans; keep them in the cached function.

## 11.5 Keeping denormalised fields in sync

`genotypes` carries copies of `gene_symbol`, `acmg_class`, `gnomad_exomes_af` and `gnomad_genomes_af`. They are copied from the variant
at ingest time (`build_genotype_doc`). Because annotation is write-once they cannot drift in normal operation. If you ever change one of
these fields on a variant (a one-off correction, a different design that updates annotation), update the genotypes as well, for
example:

```js
db.genotypes.updateMany({variant_id: "3:71774498:C:A"}, {$set: {acmg_class: "Pathogenic"}})
```

The consistency checks in `verify_db` do not compare these copies: add such a check if you start updating annotation.

## 11.6 Migration notes v1 → v2

What changed relative to the first version of this project, and why:

| v1 | v2 | Reason |
|---|---|---|
| gene / HPO / OMIM text copied into every variant | one document per gene in `genes`, joined at read time | much smaller variants; a gene is stored once, not once per variant |
| `cohort.samples` = embedded array of every carrier in each variant, with the genotype and HPO details | one `genotypes` document per sample x variant; `cohort.samples` is rebuilt on demand | no ever-growing documents, no per-batch rewriting of ~500 K variants, queries by sample use an index |
| `samples` document held the list of all its variants | no variant list; the variants are in `genotypes` | a sample document stays small |
| `cohort.frequency` stored and recomputed for every variant at the end of each batch | computed at read time (`sample_count / total samples`) | removes a very expensive full pass per batch |
| `pos` stored as string | integer | range queries and sorting work |
| `null` / `NaN` / empty fields stored | omitted | smaller documents, simpler queries |
| `miscellaneous` all strings | typed (int, float, bool, string) | |
| case-insensitive regex for ACMG / ClinVar / HGVS | exact `$in` on stored values via cached `distinct()` | regex cannot use an index |
| `countDocuments({})` for totals | `estimatedDocumentCount()` | instant |
| one big HPO multikey index on every variant | the index lives on `genes` (20 K documents) | a smaller index, faster loads |
| `novel` computed by a scan | `novel: true` flag set at ingest, partial index | the dashboard count is instant |
| `init_indexes.js` read `MONGO_DATABASE` that the container never received | passed through in `docker-compose.yml` | the indexes now land in the right database |

**There is no in-place migration.** v2 is built by re-ingesting the original TSV files ([9.6](09-operations.md#96-resetting-everything)); the README describes keeping a
`mongodump` of the old database before removing its volume.

## 11.7 Known limitations and ideas

| Limitation | Notes / possible improvement |
|---|---|
| Variant annotation is frozen at first ingest | a new annotation release needs a rebuild. An "update annotation on re-ingest" mode would need to also update the copies on `genotypes` |
| The REST API has no authentication | put a proxy in front; or add API keys |
| User roles are stored, not enforced | add checks in `login_required` variants |
| The web tables receive whole result sets | add server-side paging (DataTables `serverSide`) for very large results |
| The "All Variants" sample view shows only that sample's genotype | by design: attaching all carriers for ~38 K variants would be heavy |
| Dashboard cache is per process | use a shared cache (Redis) if many workers are used |
| The indel chart scans all variants | store an `is_indel` flag at ingest and index it |
| The "rare" rule treats a missing gnomAD value as rare | an option for the strict rule ("every available value below the threshold") could be added |
| The ACMG dropdown contains "VUS" | align with the stored label or read the distinct values from the database |
| Only one ingest at a time is safe | two ingests of different samples could race when creating the same new variant |
| Search results for very common phenotype terms are huge | add a result limit or paging in `/api/search` |
| `db_queries.py` and `api.py` duplicate helper logic | extract a shared module |

## 11.8 Testing

There is no automated test suite in the repository. The code was exercised with [mongomock](https://github.com/mongomock/mongomock)
(an in-memory fake of pymongo) on small synthetic files, and not against a real MongoDB or the real data. **Before relying on it, run a real ingest of a few
samples and `verify_db`.**

A minimal harness for the ingestion tools:

```python
import sys; sys.path.insert(0, "/path/to/GenMongoDB")
from pathlib import Path
import mongomock, mongomock.collection as mc

# mongomock does not know the `sort` argument that newer pymongo versions pass to bulk updates
_orig = mc.BulkOperationBuilder.add_update
mc.BulkOperationBuilder.add_update = lambda self, *a, sort=None, **k: _orig(self, *a, **k)

client = mongomock.MongoClient()
import ingestion.ingest as ing, ingestion.load_genes as lg
for m in (ing, lg):
    m.MongoClient = lambda *a, **k: client          # replace the real client
    m.database = "wes_test"

lg.load(Path("genes.tsv"), "mongodb://unused")
ing.ingest(Path("S001.tsv"), "S001", "mongodb://unused", batch="b1")
db = client["wes_test"]
print(db.variants.count_documents({}), db.genotypes.count_documents({}))
```

Known mongomock gaps: no `$strLenCP` (the dashboard's indel chart), and no real index behaviour or query-planner output, so **performance and `explain` results cannot be tested with it**. To
test the web app, patch `pymongo.MongoClient` to return the same fake client *before* importing `db_queries` / `app`, and use `app.test_client()`;
for the REST API use `fastapi.testclient.TestClient(api.app)`.

Things worth checking after any change: a re-ingest with `--force` leaves identical counters; `verify_db` passes after loading several samples;
a query's `explain` shows `IXSCAN` on a copy of the real data.
