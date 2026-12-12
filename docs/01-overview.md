# 1. Overview

GenMongoDB stores annotated variants from Whole Exome Sequencing (WES) samples in MongoDB and gives you four ways to
work with them:

| Way in | For whom | What it is |
|---|---|---|
| **Web app** (`flask_frontend/`) | Analysts, clinicians | Dashboard, variant search, per-sample views, TSV export |
| **Python functions** (`flask_frontend/db_queries.py`) | Bioinformaticians, notebooks | `by_gene("PROK2")`, `get_sample_rare_pathogenic("S001")`, ... |
| **REST API** (`db/api.py`) | Programs, scripts, other tools | Read-only JSON/TSV endpoints with filters and pagination |
| **mongosh / Compass** | Database users | Direct queries (see [the mongosh cookbook](06-querying-mongosh.md)) |

Data gets in through a small set of command-line tools in `ingestion/`.

> **Schema version.** This documentation describes **schema v2**. If you are looking at an older database that has
> `cohort.samples` arrays inside variants and a `variants` list inside samples, that is v1; see
> [section 11.6](11-developer-guide.md#116-migration-notes-v1--v2) for what changed.

---

## 1.1 Architecture

```mermaid
flowchart LR
    subgraph Inputs
        G["gene / HPO / OMIM TSV<br/>(one row per gene)"]
        S["annotated sample TSVs<br/>(one file per sample)"]
    end
    subgraph ING["ingestion/ (Python CLI)"]
        LG[load_genes]
        VA[validate_tsv]
        IN[ingest]
        RC["recompute_cohort<br/>verify_db"]
    end
    subgraph DB["MongoDB 8 in Docker"]
        genes[(genes)]
        variants[(variants)]
        genotypes[(genotypes)]
        samples[(samples)]
        ilog[(ingestion_log)]
    end
    subgraph ACC["Ways to query"]
        PQ["db_queries.py<br/>Python functions"]
        API["db/api.py<br/>REST API :8000"]
        WEB["flask_frontend/app.py<br/>Web app :5000"]
        SH["mongosh / Compass"]
    end
    G --> LG --> genes
    S --> VA
    S --> IN
    IN --> variants
    IN --> genotypes
    IN --> samples
    IN --> ilog
    RC -.repair / check.-> variants
    RC -.-> genotypes
    PQ --> DB
    API --> DB
    WEB --> PQ
    SH --> DB
```

* The **web app** uses the **Python functions** (`db_queries.py`) and talks to MongoDB directly.
* The **REST API** is independent of the web app: it has its own query code and can run without it.
* Nothing in the query layer writes to the data collections. Only the `ingestion/` tools do. (The web app writes only to
  the `users` collection, which holds login accounts.)

## 1.2 What is stored, and how much

The numbers below are the current production size; the design targets "hundreds to a few thousand samples".

| Item | Approximate size |
|---|---|
| Samples | 402 |
| Unique variants | ~500,000 |
| Variants per sample | ~38,000 |
| Genotype records (sample x variant) | ~15 million |
| Genes in the reference table | ~20,000 |

## 1.3 Design principles (why it looks the way it does)

The database is organised for fast *reads* on a server with spinning disks (HDD) that also runs other workloads.
Each rule below removes a specific cost:

| Principle | What it replaces | Why it matters |
|---|---|---|
| **Gene data lives once** in `genes` and is joined on read | The same gene description, ~80 HPO terms and OMIM text copied into every variant of that gene | Variant documents are several times smaller, so scans, aggregations and inserts read far less from disk |
| **One `genotypes` document per sample and variant** | A list of every variant inside each sample document, and a list of every carrier inside each variant | No 16 MB document limit, no ever-growing arrays, and "variants of sample X" becomes an index range scan |
| **Variants are write-once** | Rewriting variant annotation for every new sample | Ingesting a sample only increments three counters on existing variants |
| **Cohort frequency is computed, not stored** | A job that rewrote all 500K variants after every batch | `frequency = sample_count / number_of_samples` is evaluated when results are read |
| **A few fields are copied into `genotypes`** (`gene_symbol`, `acmg_class`, `gnomad_*_af`) | A join from genotypes to variants for the most common sample filters | "Rare pathogenic variants of sample X" is answered from one index |
| **Null / NaN values are not stored; numbers are numbers** | Strings such as `"71774498"`, `"NaN"`, `null` leaves | Smaller documents, correct numeric range queries |
| **Exact `$in` lookups instead of case-insensitive regex** where the set of values is small | `{$regex: "^pathogenic$", $options: "i"}` | A case-insensitive regex cannot use an index efficiently |

## 1.4 Glossary

| Term | Meaning in this project |
|---|---|
| **WES** | Whole Exome Sequencing: sequencing of the protein-coding part of the genome |
| **Variant** | A difference from the reference genome, identified by `chromosome:position:ref:alt`, e.g. `3:71774498:C:A` |
| **Variant ID** | That four-part string. It is the `_id` of the variant and is how all collections refer to a variant |
| **Genotype** | What one sample carries at one variant (`0/1`, `1/1`, ...). Stored in the `genotypes` collection |
| **Zygosity** | `heterozygous`, `homozygous`, `hemizygous`, `homoplasmic`, `heteroplasmic` |
| **Carrier** | A sample that has a given variant |
| **Cohort** | All samples in this database |
| **Singleton** | A variant carried by exactly one sample (`cohort.sample_count == 1`) |
| **Novel** | A variant with no gnomAD allele frequency, no dbSNP id and no ClinVar classification |
| **ACMG classification** | The five-tier pathogenicity class: Pathogenic, Likely Pathogenic, Uncertain Significance, Likely Benign, Benign (exact spelling is whatever is in your TSVs) |
| **P/LP** | Pathogenic or Likely Pathogenic |
| **ClinVar** | Public database of clinical variant interpretations |
| **gnomAD AF** | Allele frequency in the gnomAD population database (exomes and genomes); small = rare |
| **Rare** | In this project: gnomAD exomes *or* genomes AF below a threshold (default 0.01), **or** absent from gnomAD. See [the rare filter](07-rest-api.md#75-the-rare-filter-max_af) |
| **HPO** | Human Phenotype Ontology: standard vocabulary of clinical features (`HP:0000739` = Anxiety) |
| **OMIM** | Catalogue of genetic disorders and the genes behind them |
| **HGVS** | Standard notation for variants: `c.` = coding DNA (`c.232G>T`), `p.` = protein (`p.Gly78*`) |
| **HGNC id / NCBI gene** | Identifiers of a gene in the HGNC and NCBI databases |
| **MANE Select** | The single preferred transcript of a gene |
| **Priority score** | Per-sample, per-variant ranking number computed by the upstream annotation/prioritisation pipeline (not by this project). Higher = more relevant; negative values occur |
| **Matched HPO terms / count / ratio** | Match between the patient's phenotype terms and the gene's HPO terms, also computed upstream and stored per sample and variant |
| **Batch** | An optional label (e.g. `batch_01`) you attach to samples when ingesting them |

## 1.5 Scope and limitations

* The REST API and the web app are **read-only** for variant data.
* **Annotation is frozen at first ingest.** A variant's annotation (ClinVar class, gnomAD frequency, ...) is stored the
  first time any sample brings it. Re-annotating a sample later does not update variants that already exist; see
  [refreshing annotation](04-ingestion.md#48-refreshing-annotation-after-a-new-annotation-release).
* The REST API has **no authentication**. Keep it on a private network or behind a reverse proxy
  ([security checklist](09-operations.md#97-security-checklist)).
* Run **one ingest at a time**.
* This is a research database. It does not implement audit-grade access control or de-identification; sample IDs are
  whatever you supply, so do not use patient names as sample IDs if the data may leave a controlled environment.

## 1.6 Where to go next

| I want to... | Read |
|---|---|
| Install and start everything | [2. Installation](02-installation.md) |
| Understand the collections and fields | [3. Data model](03-data-model.md) |
| Load data | [4. Ingestion](04-ingestion.md) |
| Query from Python or a notebook | [5. Python queries](05-querying-python.md) |
| Query with mongosh | [6. mongosh cookbook](06-querying-mongosh.md) |
| Call the API from a script | [7. REST API](07-rest-api.md) |
| Use the website | [8. Web app](08-web-frontend.md) |
| Back up, monitor, tune | [9. Operations](09-operations.md) |
| Fix a problem | [10. Troubleshooting](10-troubleshooting.md) |
| Change the code | [11. Developer guide](11-developer-guide.md) |
