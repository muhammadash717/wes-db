# 5. Querying from Python (`db_queries`)

`flask_frontend/db_queries.py` is the query library behind the web app. You can import it in a script or notebook to
run the same pre-defined queries and get plain Python dictionaries back.

## 5.1 Getting started

```bash
cd flask_frontend
source ../.venv/bin/activate
python
```

```python
import db_queries as dbq          # connects using the .env file (see chapter 2); exits with a message if MongoDB is unreachable

dbq.get_db_stats()
# example output: {'variants': 500000, 'samples': 402, 'genotypes': 15200000, 'pathogenic': 8123, 'novel': 41200, 'singletons': 120300}

rows = dbq.by_gene("PROK2", "Likely Pathogenic")
len(rows)
rows[0]["hgvs_c"], rows[0]["cohort"]["frequency"], rows[0]["hpo"]["HPO_Terms"][:3]
```

`MONGO_DATABASE` must be set in `.env` (this module has no default database name). If you work from another directory,
add the folder to the path first: `import sys; sys.path.insert(0, "/path/to/GenMongoDB/flask_frontend")`.

The module also exposes the pymongo handles for your own queries: `dbq.db`, `dbq.variants`, `dbq.genotypes`,
`dbq.samples`, `dbq.gene_info`.

## 5.2 What a result looks like

Every function that returns variants returns a **list of dictionaries** in the same shape as the old (v1) documents:

```python
{
  "_id": "3:71774498:C:A", "chr": "3", "pos": 71774498, "ref": "C", "alt": "A",
  "gene_symbol": "PROK2", "hgvs_c": "c.232G>T", "hgvs_p": "p.Gly78*", "effect": "stop_gained", ...
  "acmg": {...}, "scores": {...}, "clinvar": {...}, "pop_freq": {...}, "miscellaneous": {...},
  "cohort": {"sample_count": 2, "het_count": 1, "hom_count": 1,
             "frequency": 0.005},              # <- added at read time: sample_count / total samples
  # joined from the `genes` collection:
  "gene": {...}, "OMIM": [...], "hpo": {...}, "disease": {...},
  # only on sample-specific functions: this sample's genotype
  "sample": {"_id": "S001", "genotype": "0/1", "zygosity": "heterozygous", "priority_score": 60, "Matched_HPO_Terms": [...]},
  # only after attach_carriers(): every sample that carries the variant
  "cohort": {..., "samples": [{"_id": "S001", "genotype": "0/1", ...}, {"_id": "S002", ...}]}
}
```

* Gene data (`gene`, `OMIM`, `hpo`, `disease`) is absent for variants whose gene symbol is not in the `genes` collection.
* `cohort.samples` is **not** stored; call `attach_carriers(rows)` when you need it (5.4).

## 5.3 Function reference

### Counts and statistics

| Function | Returns |
|---|---|
| `get_db_variants()` / `get_db_samples()` | total variants / samples (instant) |
| `get_db_pathogenic()` | variants classified Pathogenic or Likely Pathogenic |
| `get_db_novel()` | variants flagged `novel` |
| `get_db_singletons()` | variants carried by exactly one sample |
| `get_db_stats()` | all of the above plus the genotype count, as a dict |
| `get_pathogenic_per_gene(classes=None)` | `{gene: count}` sorted by count, default classes P and LP (answered from an index, no documents read) |
| `get_dashboard_charts(ttl=600)` | the chart data of the dashboard (cached) |

### Variant searches

| Function | Arguments | Matching |
|---|---|---|
| `by_gene(gene_symbol, acmg_class=None)` | `"PROK2"`, optional exact class | gene symbol exact (**case-sensitive**); `acmg_class` exact **and case-sensitive** (`"Likely Pathogenic"`) |
| `by_acmg(acmg_class)` | `"likely pathogenic"` | exact, case-insensitive |
| `by_hgvs(hgvs, gene_symbol=None)` | `"c.232G>T"` or `"p.Gly78*"` | exact; must start with `c.` or `p.`, otherwise `ValueError` |
| `by_dbsnp(rsid)` | `"rs868109280"` | exact |
| `by_position(chr, start, end=None)` | `"chr3", 71774498` or with `end` | chromosome with or without `chr`; with `end` the range is inclusive |
| `by_ref_alt(chr, pos, ref, alt)` | `"3", 71774498, "c", "a"` | exact; alleles are upper-cased for you |
| `by_omim(disease_name)` | `"hypogonadotropic"` | **substring**, case-insensitive, on the OMIM disease names of the gene |
| `by_hpo(hpo_term)` | `"anxiety"` | **substring**, case-insensitive, on the HPO terms of the gene |
| `by_clinvar(classification)` | `"pathogenic"` | **substring**, case-insensitive: `"pathogenic"` also matches `"Likely pathogenic"` and `"Conflicting ... pathogenic"` |

`by_omim` and `by_hpo` search the **gene's** annotation, so they return every variant in every matching gene, not only
the ones that cause that phenotype.

### Gene and carriers

| Function | Returns |
|---|---|
| `get_gene(gene_symbol)` | the `genes` document (or `None`) |
| `get_carriers(variant_id)` | list of genotype records (`sample_id`, `genotype`, `zygosity`, `priority_score`, ...) of the samples carrying a variant, best priority first |
| `attach_carriers(rows)` | adds `cohort.samples` to every variant in `rows` (in place; also returns `rows`) |

### Samples

| Function | Returns |
|---|---|
| `list_db_samples(batch=None)` | sample documents (newest first), optionally one batch |
| `sample_info(sample_id)` | one sample document or `None` |
| `get_sample_rare_pathogenic(sample_id)` | variants of the sample that are P/LP and rare (see 5.5) |
| `get_sample_priority_20(sample_id, min_score=20)` | variants with `priority_score` **greater than** `min_score` |
| `get_sample_unique_variants(sample_id)` | variants of the sample that no other sample has |
| `get_sample_all_variants(sample_id)` | everything the sample carries (~38,000 rows: heavy) |

All sample functions return rows sorted by `priority_score` (highest first), each with a `sample` dictionary.

### Combining and exporting

| Function | Purpose |
|---|---|
| `get_shared_variants(sample_a, sample_b)` | variants carried by both samples |
| `filter_by_sample(rows, sample_id)` | keep only the rows that the given sample carries |
| `get_common_dicts(list1, list2)` | rows of `list1` that are also in `list2` (matched on `_id`) |
| `export_tsv(rows, filename)` | write rows to a TSV file (nested fields become `a.b` columns; lists joined with `\|`) |

## 5.4 Recipes

**Rare pathogenic variants of a sample as a table**

```python
import pandas as pd
rows = dbq.get_sample_rare_pathogenic("S001")
df = pd.json_normalize(rows)          # nested fields become columns: acmg.acmg_classification, sample.priority_score, ...
df[["_id", "gene_symbol", "hgvs_c", "acmg.acmg_classification", "sample.zygosity",
    "sample.priority_score", "cohort.sample_count"]].head()
```

**Who else carries these variants?**

```python
rows = dbq.attach_carriers(dbq.get_sample_rare_pathogenic("S001"))
for r in rows[:5]:
    others = [s["_id"] for s in r["cohort"]["samples"] if s["_id"] != "S001"]
    print(r["_id"], r["gene_symbol"], others)
```

**Variants shared by two samples that are also rare pathogenic in one of them**

```python
shared = dbq.get_shared_variants("S001", "S002")
rp = dbq.get_sample_rare_pathogenic("S001")
both = dbq.get_common_dicts(rp, shared)
```

**Several steps: P/LP variants of a gene that a sample carries**

```python
rows = dbq.by_gene("PROK2", "Pathogenic") + dbq.by_gene("PROK2", "Likely Pathogenic")
mine = dbq.filter_by_sample(rows, "S001")
```

**Export to TSV**

```python
dbq.export_tsv(dbq.get_sample_priority_20("S001"), "S001_priority.tsv")
```
(The web app and the REST API can do the same; see chapters 7 and 8.)

**Your own query with pymongo (only the fields you need)**

```python
cur = dbq.variants.find(
    {"gene_symbol": {"$in": ["PROK2", "ALDH2"]}, "cohort.sample_count": {"$gte": 3}},
    {"hgvs_c": 1, "cohort": 1, "acmg.acmg_classification": 1},
).limit(100)
for d in cur:
    print(d["_id"], d["cohort"]["sample_count"])
```

## 5.5 Things to know

* **"Rare" means:** gnomAD exomes AF below 1% **or** gnomAD genomes AF below 1% **or** either one missing. A variant
  with exomes AF 0.5 and no genomes value therefore counts as rare. Chapter [7.5](07-rest-api.md#75-the-rare-filter-max_af)
  explains this in more detail and how to be stricter.
* **Case sensitivity:** `by_gene` needs the exact gene symbol and ACMG class as stored. Use `by_acmg` when the case of
  the class is uncertain.
* **Size:** `by_gene("TTN")`, `by_omim(...)` or `get_sample_all_variants(...)` can return thousands of full documents.
  If you only need a few fields, use your own pymongo query as shown above.
* **Frequency** is `sample_count / (number of samples in the database)` and changes as samples are added.
* The module connects when it is imported. If MongoDB is down it prints `Failed to connect to MongoDB server` and exits.
* Results are plain dictionaries copied out of MongoDB: modifying them does not change the database.

---

## Query examples (Summarized)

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
