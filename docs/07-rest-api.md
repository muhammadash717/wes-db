# 7. REST API

A **read-only** JSON API (FastAPI) for scripts, notebooks, other tools and other programming languages. It has only
`GET` endpoints, no code that inserts, updates or deletes.

> **No authentication.** Anyone who can reach the port can read all data. Keep it on `127.0.0.1` (the default in the
> examples), behind an SSH tunnel or a reverse proxy that adds authentication. See the
> [security checklist](09-operations.md#97-security-checklist).

## 7.1 Starting it

```bash
cd db
uvicorn api:app --host 127.0.0.1 --port 8000
```

* Interactive documentation, where every endpoint can be tried in the browser: `http://127.0.0.1:8000/docs`
* From another machine, use a tunnel: `ssh -N -L 8000:127.0.0.1:8000 your_user@the.server`, then browse to `http://localhost:8000/docs`.
* Running it permanently: [chapter 2, systemd](02-installation.md).
* CORS (browser JavaScript calling the API from another origin) is limited to the origins in `CSRF_TRUSTED_ORIGINS`
  in `.env`; only `GET` is allowed.

## 7.2 Endpoint overview

| Endpoint | Purpose |
|---|---|
| `GET /health` | checks the database connection |
| `GET /api/stats` | totals for the dashboard |
| `GET /api/stats/pathogenic-per-gene` | P/LP variants per gene |
| `GET /api/variants` | search variants (many filters, combined with AND) |
| `GET /api/variants/lookup` | exact variant by `chr`, `pos`, `ref`, `alt` |
| `GET /api/variants/{variant_id}` | one variant by ID, including all carrier samples |
| `GET /api/genes` | search the gene / HPO / OMIM table |
| `GET /api/genes/{symbol}` | one gene |
| `GET /api/samples` | list samples |
| `GET /api/samples/{sample_id}` | one sample |
| `GET /api/samples/{sample_id}/variants` | variants of a sample, with preset modes |
| `GET /api/samples/{a}/shared/{b}` | variants carried by both samples |

## 7.3 Parameters shared by the list endpoints

| Parameter | Default | Meaning |
|---|---|---|
| `limit` | 50 | page size, 1 to 500 |
| `skip` | 0 | number of results to skip (paging). Results are ordered by variant `_id` as text, not by genomic position |
| `fields` | all (without heavy fields) | comma-separated field list, e.g. `gene_symbol,hgvs_c,acmg.acmg_classification,hpo.HPO_Terms`. `_id` is always included. Fields that live in `genes` (`gene`, `hpo`, `disease`, `OMIM`) are joined automatically |
| `full` | `false` | `true` also returns the heavy fields: `miscellaneous`, `gene.Gene_description`, `disease.Diseases_description` |
| `with_genes` | `true` | `false` skips joining gene / HPO / OMIM data (faster, smaller) |
| `format` | `json` | `tsv` returns a downloadable tab-separated file instead (nested fields become `a.b` columns, lists are joined with `\|`). Respects `fields`, `limit`, `skip` |

List responses look like:

```json
{ "total": 1, "limit": 50, "skip": 0, "count": 1, "results": [ ... ] }
```

`count` is the number of rows in this page. `total` is the number of matches over all pages; it is `null` if counting
took more than 5 seconds (the results are still returned).

## 7.4 Variant search: `GET /api/variants`

All filters are optional and combined with AND.

| Filter | Example | Matching |
|---|---|---|
| `gene` | `gene=PROK2` | exact symbol |
| `acmg` | `acmg=likely pathogenic` | exact class, case-insensitive |
| `hgvs` | `hgvs=c.232G>T` | exact; must start with `c.` or `p.` (otherwise 400) |
| `dbsnp` | `dbsnp=rs868109280` | exact |
| `chr`, `start`, `end` | `chr=chr3&start=71700000&end=71800000` | chromosome with or without `chr`; `start` alone = one position; `start` requires `chr` (otherwise 400) |
| `ref`, `alt` | `ref=c&alt=a` | exact, case-insensitive |
| `omim` | `omim=hypogonadotropic` | substring of an OMIM disease name of the gene |
| `hpo` | `hpo=anxiety` | substring of an HPO term of the gene |
| `clinvar` | `clinvar=pathogenic` | substring of the ClinVar classification |
| `effect` | `effect=stop_gained` | exact consequence |
| `novel` | `novel=true` | not in gnomAD, dbSNP or ClinVar |
| `singleton` | `singleton=true` | carried by exactly one sample |
| `max_af` | `max_af=0.01` | rare filter, see 7.5 |
| `sample` | `sample=S001` | only variants carried by this sample (unknown sample: 404). Each result gets a `sample` object with that sample's genotype |
| `min_priority` | `min_priority=20` | with `sample` only: genotype `priority_score` greater than this value (without `sample`: 400) |

When `sample` is given, the `gene`, `acmg` and `max_af` filters are applied to that sample's genotype records, which
makes "P/LP variants of a sample" a fast, indexed query.

### Examples

```bash
# P/LP variants of a gene, selected fields only
curl 'http://127.0.0.1:8000/api/variants?gene=PROK2&acmg=likely%20pathogenic&fields=hgvs_c,hgvs_p,acmg.acmg_classification'

# rare P/LP variants of a sample with priority above 20, as a TSV file
curl -OJ 'http://127.0.0.1:8000/api/variants?sample=S001&acmg=pathogenic&max_af=0.01&min_priority=20&format=tsv'

# one variant exactly
curl 'http://127.0.0.1:8000/api/variants/lookup?chr=chr3&pos=71774498&ref=C&alt=A'
```

### Python

```python
import requests

BASE = "http://127.0.0.1:8000"

r = requests.get(f"{BASE}/api/variants", params={
    "gene": "PROK2", "fields": "hgvs_c,acmg.acmg_classification,cohort", "limit": 100})
r.raise_for_status()
data = r.json()
print(data["total"], "matches")
for v in data["results"]:
    print(v["_id"], v["hgvs_c"], v["cohort"]["frequency"])

# page through a larger result
skip, rows = 0, []
while True:
    page = requests.get(f"{BASE}/api/variants",
                        params={"acmg": "pathogenic", "fields": "gene_symbol,hgvs_c", "limit": 500, "skip": skip}).json()
    rows += page["results"]
    skip += page["count"]
    if page["count"] < 500:
        break
```

## 7.5 The rare filter (`max_af`)

`max_af=0.01` keeps a variant when **any** of these is true:

* gnomAD exomes allele frequency < 0.01
* gnomAD genomes allele frequency < 0.01
* gnomAD exomes allele frequency is missing
* gnomAD genomes allele frequency is missing

So a variant with exomes AF 0.5 and **no** genomes value passes, because the missing genomes value counts as rare. This is
the same rule the original (v1) web app used, kept so results stay comparable. It is also what the **rare pathogenic**
button of the web app does.

If you need "rare in every dataset that has a value", filter the returned rows yourself, or query with `fields` including
`pop_freq` and keep rows where both values are missing or below the threshold:

```python
def strictly_rare(v, t=0.01):
    pf = v.get("pop_freq", {})
    return all(pf.get(k) is None or pf[k] < t for k in ("gnomad_exomes_af", "gnomad_genomes_af"))
```

## 7.6 One variant: `GET /api/variants/{variant_id}` and `/lookup`

Returns the **full** record: all annotation, the gene / HPO / OMIM data, `cohort.frequency` and
`cohort.samples`, the list of all samples that carry the variant (list responses only contain the counts).

```json
{
  "_id": "3:71774498:C:A",
  "gene_symbol": "PROK2", "hgvs_c": "c.232G>T", "effect": "stop_gained",
  "acmg": {"acmg_score": 6, "acmg_classification": "Likely Pathogenic", "acmg_criteria": ["PVS1_Strong", "PM2"]},
  "cohort": {
    "sample_count": 2, "het_count": 1, "hom_count": 1, "frequency": 1.0,
    "samples": [
      {"_id": "S001", "genotype": "0/1", "zygosity": "heterozygous", "priority_score": 60,
       "Matched_HPO_Count": 2, "Matched_HPO_Terms": ["Azoospermia", "Infertility"], "Matched_HPO_Ratio": 1.0},
      {"_id": "S002", "genotype": "1/1", "zygosity": "homozygous", "priority_score": 25}
    ]
  },
  "...": "..."
}
```

(Excerpt; response from the small test dataset, so the frequency is 1.0.) The variant ID contains colons; no URL-encoding
is needed. Unknown variant: `404 {"detail": "Variant not found"}`.

## 7.7 Genes: `GET /api/genes`, `GET /api/genes/{symbol}`

| Parameter | Meaning |
|---|---|
| `symbol` | gene symbol **prefix**, case-insensitive (`symbol=PRO` finds PROK2, PROC, ...) |
| `hpo` | substring of an HPO term |
| `omim` | substring of an OMIM disease name |
| `limit`, `skip`, `full` | as in 7.3 (`full=true` adds the long descriptions) |

```json
{ "_id": "PROK2",
  "gene": {"NCBI_gene": 60675, "gene_hgnc_id": 18455},
  "OMIM": ["Hypogonadotropic hypogonadism 7 without anosmia, AR"],
  "hpo": {"HPO_IDs": ["HP:0000739"], "HPO_Terms": ["Anxiety"]},
  "disease": {"OMIM_gene": 607002, "OMIM_IDs": ["OMIM:146110"]} }
```

## 7.8 Samples

```bash
curl 'http://127.0.0.1:8000/api/samples?batch=batch_01&limit=10'      # newest first
curl 'http://127.0.0.1:8000/api/samples/S001'
curl 'http://127.0.0.1:8000/api/samples/S001/variants?mode=rare_pathogenic&fields=gene_symbol,hgvs_c'
curl 'http://127.0.0.1:8000/api/samples/S001/shared/S002?fields=gene_symbol,hgvs_c'
```

`GET /api/samples/{id}/variants` modes:

| `mode` | Returns |
|---|---|
| `all` (default) | everything the sample carries (use `limit`/`skip` or `format=tsv`; ~38,000 variants) |
| `rare_pathogenic` | Pathogenic or Likely Pathogenic **and** rare (rule in 7.5, threshold 1%) |
| `priority` | `priority_score` greater than `min_score` (default 20) |
| `unique` | variants that no other sample has |

Each variant carries a `sample` object (that sample's genotype fields):

```json
{ "gene_symbol": "PROK2", "hgvs_c": "c.232G>T", "_id": "3:71774498:C:A",
  "sample": {"_id": "S001", "genotype": "0/1", "zygosity": "heterozygous", "priority_score": 60,
             "Matched_HPO_Count": 2, "Matched_HPO_Terms": ["Azoospermia", "Infertility"], "Matched_HPO_Ratio": 1.0} }
```

Sample statistics look like `{"_id": "S001", "metadata": {"filename": "S001.tsv", "batch": "batch_01", "ingested_at": "..."}, "stats": {"total_variants": 3, "het_count": 2, "hom_count": 1, "skipped": 3}}`.

## 7.9 Statistics

```bash
curl http://127.0.0.1:8000/api/stats
# {"variants": 4, "samples": 2, "genotypes": 6, "pathogenic": 3, "novel": 1, "singletons": 2}

curl 'http://127.0.0.1:8000/api/stats/pathogenic-per-gene?limit=20'
# {"classes": ["Pathogenic", "Likely Pathogenic"], "results": [{"gene": "ALDH2", "count": 1}, ...]}
```

`pathogenic-per-gene` also accepts `acmg=Pathogenic,Likely Pathogenic` (comma-separated, **exact** class names).

## 7.10 Errors

| Status | Example body | Cause |
|---|---|---|
| 400 | `{"detail": "'min_priority' requires 'sample'"}` | invalid combination of parameters |
| 400 | `{"detail": "HGVS notation must start with 'c.' or 'p.'"}` | |
| 404 | `{"detail": "Variant not found"}` / `"Sample not found"` / `"Sample 'X' not found"` / `"Gene not found"` | unknown ID |
| 422 | validation details | wrong parameter type or out-of-range value (e.g. `limit=1000`) |
| 503 | `{"detail": "Database error: ..."}` | MongoDB unreachable or errored |

## 7.11 Tips

* Always pass `fields` when you only need a few columns: responses are much smaller and faster.
* `format=tsv` is the easiest way to get a table into Excel / R / pandas (`pd.read_csv(url, sep="\t")`).
* `total` is not computed from a stored count; for very broad filters it may be `null`.
* The API opens its own connection; it can run beside the web app and the ingestion tools.
