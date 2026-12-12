# 4. Ingestion: getting data in

All loading is done by command-line tools in `ingestion/`. Run them from the **repository root** with the virtual
environment active. They read their connection settings from `.env`.

| Tool | Purpose |
|---|---|
| `python -m ingestion.load_genes` | Load the gene / HPO / OMIM table (once, plus whenever it changes) |
| `python -m ingestion.validate_tsv` | Check a sample TSV before ingesting it |
| `python -m ingestion.ingest` | Load one sample |
| `python -m ingestion.verify_db` | Consistency checks after loading |
| `python -m ingestion.recompute_cohort` | Repair the cohort counters |

```mermaid
flowchart TD
    A[gene / HPO / OMIM TSV] -->|load_genes| B[(genes)]
    C[sample TSV] -->|validate_tsv| D{OK?}
    D -- no --> C
    D -- yes --> E[ingest]
    E --> F[(variants<br/>new variants + counters)]
    E --> G[(genotypes)]
    E --> H[(samples)]
    E --> I[(ingestion_log)]
    F & G & H --> J[verify_db]
```

## 4.1 Input files

### Gene / HPO / OMIM table (one file, one row per gene)

Tab-separated, with a header. Columns:

| Column | Example | Notes |
|---|---|---|
| `gene_symbol` | `PROK2` | **required**; becomes the `_id` |
| `NCBI_gene` | `60675` | |
| `OMIM_gene` | `607002` | |
| `OMIM_IDs` | `OMIM:146110; OMIM:610628` | separator `;` |
| `OMIM` | `Hypogonadotropic hypogonadism 7 ..., AR \| Hypogonadotropic hypogonadism 4 ..., AD` | separator `\|` |
| `Diseases_description` | `HH7: A hypogonadotropic ... \| HH4: Any ...` | separator `\|` |
| `HPO_IDs` | `HP:0000739; HP:0000551` | separator `;` |
| `HPO_Terms` | `Anxiety; Color vision defect` | separator `;` |
| `Gene_description` | `prokineticin 2 (PROK2) is a gene ...` | free text |

### Sample TSV (one file per sample)

Tab-separated, with a header, one row per variant in that sample. It is the output of the annotation +
prioritisation pipeline (GeneBe annotation columns, plus per-sample columns). The full column list is in
`supplementary/column_names.txt`.

**Required columns** (ingest stops if any is missing): `chr`, `pos`, `ref`, `alt`, `genotype`, `zygosity`,
`priority_score`.

How the columns are used:

| Columns | Goes to |
|---|---|
| `chr`, `pos`, `ref`, `alt` | variant ID and `variants.chr/pos/ref/alt` |
| `gene_symbol`, `hgvs_c`, `hgvs_p`, `dbsnp`, `effect`, `mane_select` | `variants` (top level) |
| `acmg_classification`, `acmg_score`, `acmg_criteria` (`,`-separated) | `variants.acmg` (and `acmg_class` on the genotype) |
| 16 score columns (`revel_score`, `revel_prediction`, ...) | `variants.scores` |
| `clinvar_*` | `variants.clinvar` |
| `gnomad_exomes_af`, `gnomad_genomes_af`, `gnomad_mito_*` | `variants.pop_freq` (the two AFs also on the genotype) |
| 42 transcript/other columns (`aa_*`, `cds_*`, `exon_*`, `transcript`, ...) | `variants.miscellaneous` (typed) |
| `genotype`, `zygosity`, `priority_score`, `Matched_HPO_Count`, `Matched_HPO_Terms` (`;`-separated), `Matched_HPO_Ratio` | `genotypes` |
| `gene_hgnc_id` | `genes.gene.gene_hgnc_id` (one-off backfill) |
| `NCBI_gene`, `OMIM_gene`, `OMIM_IDs`, `OMIM`, `Diseases_description`, `HPO_IDs`, `HPO_Terms`, `Gene_description` | **ignored**: this data comes from the gene table |

Values treated as missing: empty, `NA`, `NaN`, `nan`, `None`, `null`.

## 4.2 Step 1: load the gene table

```bash
python -m ingestion.load_genes --file supplementary/gene_hpo_omim.tsv
python -m ingestion.load_genes --file supplementary/gene_hpo_omim.tsv --dry-run     # print the first gene only
```

* Safe to run again: genes are updated in place (`upsert`). If a symbol appears twice in the file, the **last row wins**
  (a count is logged).
* Fields that are absent in the new file are removed from the gene document; `gene.gene_hgnc_id` is preserved.
* Rows without a `gene_symbol` are skipped; a file without a `gene_symbol` column stops with `Column 'gene_symbol' not found. Columns present: ...`.
* Do this **before** ingesting samples. `ingest` warns if `genes` is empty.

| Option | Default | |
|---|---|---|
| `--file` | required | gene TSV |
| `--mongo` | built from `.env` | MongoDB URI |
| `--batch-size` | 2000 | bulk write size |
| `--dry-run` | off | parse and print the first gene, write nothing |

## 4.3 Step 2: validate a sample file

```bash
python -m ingestion.validate_tsv sample_files/S001.tsv
```

Exit code is `0` when there are no errors, `1` otherwise.

| Message | Kind | Meaning / action |
|---|---|---|
| `Missing required columns: [...]` | error | wrong file or wrong export; fix the file |
| `N rows with non-numeric pos` | error | fix those rows |
| `N rows have a missing/non-numeric priority_score and will be skipped` | warning | those rows will not be ingested |
| `N rows cannot form a variant id and will be skipped (file lines: [...])` | warning | missing chr/pos/ref/alt |
| `N duplicate variant IDs within this file (only the first is ingested)` | warning | the same `chr:pos:ref:alt` appears more than once |
| `Unexpected zygosity values` / `Unexpected genotype values` | warning | outside the usual sets; they are still stored as given |

## 4.4 Step 3: ingest a sample

```bash
python -m ingestion.ingest --file sample_files/S001.tsv --sample-id S001 --batch batch_01
```

| Option | Default | Meaning |
|---|---|---|
| `--file` | required | the sample TSV |
| `--sample-id` | required | unique sample ID (becomes `samples._id`). Use letters, digits, `_`, `-` |
| `--batch` | none | label for grouping samples (shown on the web app's Samples page; filterable in the REST API with `/api/samples?batch=...` and in Python with `list_db_samples(batch)`) |
| `--batch-size` | 2000 | rows per bulk write |
| `--mongo` | from `.env` | MongoDB URI |
| `--dry-run` | off | print the variant and genotype documents of the first row, write nothing |
| `--force` | off | re-ingest a sample that already exists (undoes its previous data first) |

### What happens, in order

1. Read the TSV; stop if a required column is missing.
2. **Refuse to continue** if the sample already exists (or an earlier attempt did not finish) unless `--force` is given.
3. With `--force`: undo the previous data of the sample (decrement the cohort counters of its variants, delete its
   genotypes and sample record, delete variants left with no carrier).
4. Write an `ingestion_log` entry with status `running`.
5. For every row, in batches: upsert the **variant** (`$setOnInsert` annotation the first time; always `$inc` the three
   counters) and insert the **genotype**.
6. Backfill `gene.gene_hgnc_id` for genes that do not have it yet; warn about gene symbols that are not in `genes`.
7. Write the **sample** document, then mark the log entry `success`.

If anything raises an error in steps 5-7 the log entry becomes `failed` (with the error text) and the exception is shown.

### Example output (small test file)

```
[INFO] Reading TSV: S001.tsv
[INFO] Loaded 6 rows | 94 columns | sample: S001
[WARNING] Line 5 skipped - missing or non-numeric priority_score
[WARNING] Line 6 skipped - missing chr / pos / ref / alt
[WARNING] Line 7: duplicate variant 3:71774498:C:A in file - ignored
[INFO] Variants written: 3 | skipped: 3 (duplicates in file: 1)
[WARNING] 1 gene symbols in this file are not in 'genes' (e.g. UNKNOWNGENE). Their variants will have no HPO/OMIM data.
[INFO] Ingestion complete.
```

### Messages you may see

| Message | Meaning / action |
|---|---|
| `Missing required columns: [...]` | see 4.1 |
| `The 'genes' collection is empty - run: python -m ingestion.load_genes ...` | do step 1 first (variants still load, but without gene data) |
| `Line N skipped - missing or non-numeric priority_score` | that row is not ingested |
| `Line N skipped - missing chr / pos / ref / alt` | that row is not ingested |
| `Line N: duplicate variant X in file - ignored` | only the first occurrence is ingested |
| `K gene symbols in this file are not in 'genes' (e.g. ...)` | those genes use a different symbol/alias than the gene table; their variants have no HPO/OMIM. Fix the symbols or extend the gene table |
| `Sample 'X' was already ingested. Use --force to re-ingest.` | nothing was changed |
| `A previous ingest of 'X' did not finish. Re-run with --force, then run: python -m ingestion.recompute_cohort` | see 4.6 |
| `Ingestion FAILED: ...` followed by `Clean up with: ... --force then: ... recompute_cohort` | see 4.6; the error is also stored in `ingestion_log` |

## 4.5 Ingesting many samples

```bash
source .venv/bin/activate
for f in sample_files/*.tsv; do
    python -m ingestion.ingest --file "$f" --sample-id "$(basename "${f%.tsv}")" --batch batch_01 \
        >> ingest_batch_01.log 2>&1 || echo "FAILED: $f" >> ingest_failures.txt
done
python -m ingestion.verify_db
```

* **One ingest at a time.** Two ingests running together can collide when both try to create the same new variant.
* The loop is safe to re-run: samples that already exist are skipped with a warning.
* `*.log` files are ignored by the provided `.gitignore`.

**Speeding up a very large first load (optional).** Every secondary index adds work for each of the ~15 M genotype
inserts. You can drop the three non-unique genotype indexes first and rebuild them afterwards:

```bash
# in mongosh, before loading
db.genotypes.dropIndex("idx_geno_sample_acmg")
db.genotypes.dropIndex("idx_geno_sample_priority")
db.genotypes.dropIndex("idx_geno_variant_sample")
# ... load all samples ...
# afterwards, re-create them by re-running the index script (existing indexes are left alone)
#   docker exec -i wes_variantdb mongosh -u ... -p ... --authenticationDatabase admin wes_variants < db/init_indexes.js
```

Keep `idx_geno_sample_variant` (unique): it guarantees one record per sample and variant, and `--force` relies on it. Do not query the
database until the indexes are back.

## 4.6 When an ingest fails or a sample must be redone

| Situation | What to do |
|---|---|
| Sample was ingested, you want to redo it | `ingest ... --force` |
| An ingest crashed (power cut, disk full, Ctrl-C) | Re-run it with `--force`, then run `python -m ingestion.recompute_cohort` |
| `verify_db` reports a counter mismatch | `python -m ingestion.recompute_cohort` |
| A sample was ingested by mistake | See [9.2 Removing a sample](09-operations.md#92-day-to-day-tasks) |

Why the extra `recompute_cohort` after a crash: the variant counters are incremented batch by batch, so a crash can
leave counters ahead of the genotypes that were actually written. `--force` undoes what it can see (the genotypes that
exist); `recompute_cohort` rebuilds the counters from the genotypes and is always exact.

### `recompute_cohort`

```bash
python -m ingestion.recompute_cohort
```

Rebuilds `cohort.sample_count`, `het_count` and `hom_count` for every variant from the `genotypes` collection (zygosity
rule: contains `hetero` -> het; contains `homo` or `hemi` -> hom), and sets the counters of variants without any carrier
to zero. It takes a while on 15 M genotypes (a full pass) but is safe to run at any time. You do **not** need it after a
normal ingest.

### `verify_db`

```bash
python -m ingestion.verify_db       # exit code 1 if any check FAILs
```

| Check | Failing means |
|---|---|
| collections are populated | something was not loaded |
| `genotypes == sum(samples.stats.total_variants)` | a sample's genotypes are incomplete or doubled |
| `genotypes == sum(variants.cohort.sample_count)` | counters are out of date -> `recompute_cohort` |
| genotype sample IDs == `samples` | genotypes without a sample record (or vice versa): a crashed ingest |
| random 2000 genotypes all have a variant | orphaned genotypes |
| variant gene symbols found in `genes` (warning only) | gene table does not cover your annotation's symbols |
| every sample has a successful `ingestion_log` entry | |
| no `running`/`failed` log entries (warning only) | an attempt crashed and was never redone |

## 4.7 Re-loading the gene table

Run `load_genes` again with the new file; genes are updated in place and variants pick up the change immediately because
gene data is joined at read time. No re-ingest is needed.

## 4.8 Refreshing annotation after a new annotation release

Variant annotation is written with `$setOnInsert`, i.e. **only the first time a variant is seen**. Re-ingesting a
re-annotated sample with `--force` re-creates its genotypes but does **not** update the annotation of variants that
already exist (ClinVar class, gnomAD frequency, ACMG class, ...).

To refresh annotation for the whole cohort, rebuild from re-annotated TSVs:
[9.6 Resetting everything](09-operations.md#96-resetting-everything). (If this becomes a regular need, the ingest logic
can be changed to update annotation fields on re-ingest; see [11.7](11-developer-guide.md#117-known-limitations-and-ideas).)
