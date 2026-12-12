# 3. Data model

Database name: `wes_variants` (configurable with `MONGO_DATABASE`).
This chapter is the reference for every collection, field and index. The machine-readable summary is
[`supplementary/schema_v2.md`](../supplementary/schema_v2.md).

## 3.1 The collections at a glance

| Collection | One document per | Approx. documents | Role |
|---|---|---|---|
| `variants` | unique variant | ~500,000 | Write-once annotation plus three cohort counters |
| `genes` | gene symbol | ~20,000 | Gene description, HPO terms, OMIM diseases |
| `genotypes` | sample x variant | ~15,000,000 | What each sample carries at each variant |
| `samples` | sample | 402 | Sample metadata and statistics (no variant list) |
| `ingestion_log` | ingest attempt | one or more per sample | Audit trail with status |
| `users` | web login | a few | Created by `create_user.py`; not part of the variant data |

```mermaid
erDiagram
    GENES ||--o{ VARIANTS : "gene_symbol = _id"
    VARIANTS ||--o{ GENOTYPES : "variant_id = _id"
    SAMPLES ||--o{ GENOTYPES : "sample_id = _id"
    SAMPLES ||--o{ INGESTION_LOG : "sample_id"
    GENES {
        string _id "gene symbol, e.g. PROK2"
        object gene
        array OMIM
        object hpo
        object disease
    }
    VARIANTS {
        string _id "chr:pos:ref:alt"
        int pos
        string gene_symbol
        object acmg
        object pop_freq
        object cohort "sample_count, het_count, hom_count"
    }
    GENOTYPES {
        string sample_id
        string variant_id
        string zygosity
        int priority_score
        string acmg_class "copied from variant"
    }
    SAMPLES {
        string _id "sample id"
        object metadata
        object stats
    }
```

There are no foreign-key constraints; the links are plain values. They are kept consistent by the ingestion tools and can
be checked with `python -m ingestion.verify_db`.

## 3.2 Conventions that apply everywhere

1. **Missing values are omitted**, not stored as `null`, `""` or `NaN`. In a query, `{field: null}` matches both a missing
   field and a null one, so "AF is absent" queries still work.
2. **Numbers are numbers.** `pos` is an integer; scores and allele frequencies are floats; counts are integers;
   `"True"`/`"False"` in the TSV become booleans.
3. **Variant ID format:** `CHROM:POS:REF:ALT`, with `CHROM` upper-case and without the `chr` prefix (`chr3` -> `3`,
   `chrx` -> `X`, `chrM` -> `M`), `REF`/`ALT` upper-case. Example: `3:71774498:C:A`.
   Always normalise user input the same way before looking something up by ID.
4. **`_id` of a sample is its sample ID** (and `sample_id` repeats it for convenience).
5. **Lists are real arrays** (`acmg_criteria`, `HPO_Terms`, `OMIM`, ...), never delimited strings.

## 3.3 `variants`

Write-once annotation. Created the first time any sample carries the variant; afterwards only `cohort.*` changes.

| Field | Type | Example | Source TSV column | Notes |
|---|---|---|---|---|
| `_id` | string | `"3:71774498:C:A"` | built from `chr`,`pos`,`ref`,`alt` | |
| `chr` | string | `"3"` | `chr` | normalised, see 3.2 |
| `pos` | int | `71774498` | `pos` | |
| `ref`, `alt` | string | `"C"`, `"A"` | `ref`, `alt` | upper-case |
| `gene_symbol` | string | `"PROK2"` | `gene_symbol` | omitted for variants outside genes. Join key to `genes._id` |
| `hgvs_c` | string | `"c.232G>T"` | `hgvs_c` | |
| `hgvs_p` | string | `"p.Gly78*"` | `hgvs_p` | |
| `dbsnp` | string | `"rs868109280"` | `dbsnp` | |
| `effect` | string | `"stop_gained"` | `effect` | sequence-ontology consequence |
| `mane_select` | string | `"NM_001126128.2"` | `mane_select` | |
| `acmg` | object | | | always present, may be `{}` |
| `acmg.acmg_classification` | string | `"Likely Pathogenic"` | `acmg_classification` | |
| `acmg.acmg_score` | int | `6` | `acmg_score` | |
| `acmg.acmg_criteria` | array of string | `["PVS1_Strong","PM2"]` | `acmg_criteria` | split on `,` |
| `scores` | object | | | always present. See 3.3.1 |
| `clinvar` | object | | | always present. `clinvar_classification`, `clinvar_disease`, `clinvar_review_status`, `clinvar_submissions_summary` (all strings) |
| `pop_freq` | object | | | always present. `gnomad_exomes_af`, `gnomad_genomes_af` (float); `gnomad_mito_heteroplasmic`, `gnomad_mito_homoplasmic` (int) |
| `miscellaneous` | object | | | transcript-level details, typed. See 3.3.2. Omitted when empty |
| `novel` | bool | `true` | derived | **Only present when true**: no gnomAD exomes AF, no gnomAD genomes AF, no dbSNP id and no ClinVar classification |
| `cohort.sample_count` | int | `2` | derived | number of samples carrying the variant |
| `cohort.het_count` | int | `1` | derived | carriers counted as heterozygous (zygosity contains `hetero`) |
| `cohort.hom_count` | int | `1` | derived | carriers counted as homozygous (zygosity contains `homo` or `hemi`) |

`cohort.frequency` does **not** exist in the database. Query layers add it to results as `sample_count / total_samples`.

### 3.3.1 `scores`

Eight predictors, each with a `*_prediction` (string) and a `*_score` (float); only those that produced a value are present:
`alphamissense`, `apogee2`, `bayesdelnoaf`, `dbscsnv_ada`, `mitotip`, `phylop100way`, `revel`, `spliceai_max`
(e.g. `revel_score`, `revel_prediction`).

### 3.3.2 `miscellaneous`

<details>
<summary>The 42 possible keys</summary>

`acmg_by_gene`, `allele_count_reference_population`, `computational_prediction_selected`,
`computational_score_selected`, `computational_source_selected`, `custom_annotations`,
`frequency_reference_population`, `gnomad_exomes_ac`, `gnomad_exomes_homalt`, `gnomad_genomes_ac`,
`gnomad_genomes_homalt`, `hom_count_reference_population`, `pathogenicity_classification_combined`,
`phenotype_combined`, `splice_prediction_selected`, `splice_score_selected`, `splice_source_selected`, `aa_alt`,
`aa_end`, `aa_length`, `aa_ref`, `aa_start`, `biotype`, `canonical`, `cdna_end`, `cdna_length`, `cdna_start`,
`cds_end`, `cds_length`, `cds_start`, `exon_count`, `exon_rank`, `exon_rank_end`, `feature`, `intron_rank`,
`intron_rank_end`, `mane_plus`, `protein_coding`, `protein_id`, `strand`, `transcript`, `transcript_support_level`.

</details>

Values are converted by `coerce_scalar`: integer-looking text becomes an int, decimal text a float, `True`/`False` a
boolean, anything else stays a string; empty values, `NaN` and `[]` are dropped.

### Example document

```json
{
  "_id": "3:71774498:C:A",
  "chr": "3", "pos": 71774498, "ref": "C", "alt": "A",
  "gene_symbol": "PROK2", "hgvs_c": "c.232G>T", "hgvs_p": "p.Gly78*",
  "dbsnp": "rs868109280", "effect": "stop_gained", "mane_select": "NM_001126128.2",
  "acmg": { "acmg_score": 6, "acmg_classification": "Likely Pathogenic", "acmg_criteria": ["PVS1_Strong", "PM2"] },
  "scores": { "bayesdelnoaf_prediction": "Pathogenic", "bayesdelnoaf_score": 0.56, "spliceai_max_score": 0.0 },
  "clinvar": {},
  "pop_freq": { "gnomad_exomes_af": 7.14939e-07 },
  "miscellaneous": { "aa_length": 129, "canonical": true, "exon_rank": 3, "strand": false, "transcript": "ENST00000295619.4" },
  "cohort": { "sample_count": 2, "het_count": 1, "hom_count": 1 }
}
```

## 3.4 `genes`

Loaded once from the gene / HPO / OMIM TSV (see [4.2](04-ingestion.md#42-step-1-load-the-gene-table)).

| Field | Type | Example | Source column |
|---|---|---|---|
| `_id` | string | `"PROK2"` | `gene_symbol` |
| `gene.NCBI_gene` | int | `60675` | `NCBI_gene` |
| `gene.Gene_description` | string | `"prokineticin 2 (PROK2) is a gene involved in..."` | `Gene_description` |
| `gene.gene_hgnc_id` | int | `18455` | **not in the gene TSV**: copied from the sample TSVs' `gene_hgnc_id` column by `ingest.py` the first time a gene is seen |
| `OMIM` | array of string | `["Hypogonadotropic hypogonadism 7 without anosmia, AR", ...]` | `OMIM`, split on `\|` |
| `hpo.HPO_IDs` | array of string | `["HP:0000739", ...]` | `HPO_IDs`, split on `;` |
| `hpo.HPO_Terms` | array of string | `["Anxiety", "Color vision defect", ...]` | `HPO_Terms`, split on `;` |
| `disease.OMIM_gene` | int | `607002` | `OMIM_gene` |
| `disease.OMIM_IDs` | array of string | `["OMIM:146110", ...]` | `OMIM_IDs`, split on `;` |
| `disease.Diseases_description` | array of string | `["Hypogonadotropic hypogonadism 7: A hypogonadotropic..."]` | `Diseases_description`, split on `\|` |

A gene that has no HPO/OMIM data simply lacks those fields.

## 3.5 `genotypes`

One document per sample and variant. This is the largest collection (~15 M documents) and is kept deliberately small.

| Field | Type | Example | Notes |
|---|---|---|---|
| `_id` | ObjectId | | auto-generated, not used |
| `sample_id` | string | `"S001"` | -> `samples._id` |
| `variant_id` | string | `"3:71774498:C:A"` | -> `variants._id` |
| `genotype` | string | `"0/1"` | as in the TSV |
| `zygosity` | string | `"heterozygous"` | as in the TSV; `"unknown"` if the column is empty |
| `priority_score` | int | `60` | **required**: rows without a numeric value are skipped at ingest |
| `Matched_HPO_Count` | int | `2` | omitted when missing |
| `Matched_HPO_Terms` | array of string | `["Azoospermia","Infertility"]` | omitted when empty |
| `Matched_HPO_Ratio` | float | `1.0` | |
| `gene_symbol` | string | `"PROK2"` | **copied from the variant** |
| `acmg_class` | string | `"Likely Pathogenic"` | **copied** from `variants.acmg.acmg_classification` |
| `gnomad_exomes_af`, `gnomad_genomes_af` | float | `7.14939e-07` | **copied** from `variants.pop_freq` |

The copied fields exist so the most common sample queries (P/LP, rare, by gene) need no join. Because variants are
write-once they cannot drift; if you ever edit those fields on a variant by hand, update `genotypes` too
([11.5](11-developer-guide.md#115-keeping-denormalised-fields-in-sync)).

## 3.6 `samples`

| Field | Type | Example |
|---|---|---|
| `_id`, `sample_id` | string | `"S001"` |
| `metadata.filename` | string | `"S001.tsv"` |
| `metadata.batch` | string | `"batch_01"` (omitted if no batch was given) |
| `metadata.ingested_at` | datetime (UTC) | |
| `stats.total_variants` | int | variants written for this sample |
| `stats.het_count`, `stats.hom_count` | int | by the same zygosity rule as the variant counters |
| `stats.skipped` | int | rows skipped (bad rows plus duplicates within the file) |

A sample document is written **last** during ingestion, so its presence means the ingest finished.

## 3.7 `ingestion_log`

| Field | Meaning |
|---|---|
| `sample_id`, `file` | what was ingested |
| `ingested_at` | when the attempt started |
| `status` | `running` (in progress or crashed), `success`, `failed`, `superseded` (an old failed attempt that a later `--force` run replaced) |
| `variant_count`, `het_count`, `hom_count`, `skipped`, `finished_at` | written on success |
| `error` | first 500 characters of the error on failure |

## 3.8 Indexes

All indexes are created by [`db/init_indexes.js`](../db/init_indexes.js). The last column shows what each is for.

### `variants`

| Index name | Keys | Used by |
|---|---|---|
| `idx_var_coordinates` | `chr, pos` | position / region search, `by_ref_alt` |
| `idx_var_dbsnp` (sparse) | `dbsnp` | rsID lookup |
| `idx_var_gene_acmg` | `gene_symbol, acmg.acmg_classification` | all variants of a gene, optionally by class; OMIM / HPO searches (via gene symbols) |
| `idx_var_acmg_gene` | `acmg.acmg_classification, gene_symbol` | **covered** "pathogenic variants per gene" counts; ACMG class search |
| `idx_var_effect` | `effect` | consequence filter, dashboard chart |
| `idx_var_clinvar_class` | `clinvar.clinvar_classification` | ClinVar class search |
| `idx_var_hgvs_c`, `idx_var_hgvs_p` | `hgvs_c, gene_symbol` / `hgvs_p, gene_symbol` | HGVS lookup |
| `idx_var_gnomad_exomes`, `idx_var_gnomad_genomes` | `pop_freq.gnomad_exomes_af` / `...genomes_af` | rare-variant filters |
| `idx_var_cohort_sample_count` | `cohort.sample_count` | singletons, frequency charts |
| `idx_var_novel` (partial: only `novel: true`) | `novel` | novel variants (tiny index) |

### `genes`

| Index name | Keys | Used by |
|---|---|---|
| `idx_gene_hpo_terms`, `idx_gene_hpo_ids` | `hpo.HPO_Terms`, `hpo.HPO_IDs` | phenotype search |
| `idx_gene_omim`, `idx_gene_omim_ids` | `OMIM`, `disease.OMIM_IDs` | disease search |
| `idx_gene_hgnc` (sparse) | `gene.gene_hgnc_id` | HGNC lookups |

(Substring searches on HPO terms / OMIM names use a case-insensitive regex over ~20K gene documents, which is cheap.)

### `genotypes`

| Index name | Keys | Used by |
|---|---|---|
| `idx_geno_sample_variant` (**unique**) | `sample_id, variant_id` | all variants of a sample; prevents duplicates |
| `idx_geno_sample_acmg` | `sample_id, acmg_class` | "pathogenic variants of sample X" |
| `idx_geno_sample_priority` | `sample_id, priority_score` (desc) | ranked variants of a sample |
| `idx_geno_variant_sample` | `variant_id, sample_id` | carriers of a variant, carrier summaries |

### `samples` and `ingestion_log`

`idx_sample_batch` (`metadata.batch`, sparse), `idx_sample_ingested` (`metadata.ingested_at`, desc),
`idx_log_sample_id` (`sample_id`), `idx_log_timestamp_desc` (`ingested_at`, desc).

Check what MongoDB actually uses for a query with `.explain("executionStats")` ([9.3](09-operations.md#93-monitoring-and-finding-slow-queries)).

## 3.9 How a typical query travels through the collections

```mermaid
sequenceDiagram
    participant U as Caller
    participant G as genotypes
    participant V as variants
    participant N as genes
    U->>G: find {sample_id: S001, acmg_class: P/LP}<br/>(index sample_id + acmg_class)
    G-->>U: variant_ids + genotype fields
    U->>V: find {_id: {$in: variant_ids}}<br/>(_id index)
    V-->>U: variant documents
    U->>N: find {_id: {$in: gene_symbols}}
    N-->>U: gene / HPO / OMIM data
    Note over U: gene data is merged into each variant,<br/>cohort.frequency is computed
```

This is exactly what `get_sample_rare_pathogenic()` and `GET /api/samples/{id}/variants` do.
