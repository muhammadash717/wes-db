# Schema v2 (contract between ingestion, db_queries.py and api.py)

Rules for ALL collections: drop null / NaN leaves instead of storing them; store numbers as numbers
(pos is an int); never store the same gene-level text twice.

## `genes`  (~20K docs, loaded once from the gene/HPO/OMIM TSV)
```
_id            "PROK2"                      # gene symbol = join key with variants.gene_symbol
gene           { gene_hgnc_id, NCBI_gene, Gene_description }
OMIM           [ "disease name, AR", ... ]
hpo            { HPO_IDs: [...], HPO_Terms: [...] }
disease        { OMIM_gene, OMIM_IDs: [...], Diseases_description: [...] }
```
Same field paths as the old embedded variant document, so results look the same after the join.

## `variants`  (~500K docs, write-once annotation)
```
_id "3:71774498:C:A"   chr "3"   pos 71774498 (int)   ref   alt
gene_symbol  hgvs_c  hgvs_p  dbsnp  effect  mane_select
acmg{}  scores{}  clinvar{}  pop_freq{}      # always present (may be {}), null leaves omitted
miscellaneous{}                              # typed, no NaN
novel: true                                  # ONLY when no gnomAD AF, no dbSNP, no ClinVar
cohort { sample_count, het_count, hom_count }  # maintained by ingest ($inc) / recompute_cohort.py
```
Removed: gene/hpo/disease/OMIM (now in `genes`), cohort.samples, cohort.frequency (computed at query time).

## `genotypes`  (one doc per sample x variant, ~15M docs)
```
sample_id, variant_id, genotype "0/1", zygosity "heterozygous"|"homozygous", priority_score,
Matched_HPO_Count, Matched_HPO_Terms [..], Matched_HPO_Ratio
# denormalized from the variant so sample queries need no join:
gene_symbol, acmg_class, gnomad_exomes_af, gnomad_genomes_af
```

## `samples`  (one small doc per sample)
```
_id = sample_id, sample_id, metadata{filename, ingested_at, batch}, stats{total_variants, het_count, hom_count, skipped}
```
No embedded variant list.

## Ingest flow per sample (to be implemented in ingest.py)
1. `--force`: delete_many genotypes + decrement cohort counts for that sample (or run recompute_cohort.py afterwards).
2. Bulk upsert variants: `UpdateOne({_id}, {$setOnInsert: <annotation>, $inc: {cohort.sample_count: 1, cohort.het_count: h, cohort.hom_count: o}}, upsert=True)`.
3. Bulk insert genotypes (`ordered=False`).
4. Insert the sample doc and ingestion_log entry LAST, so a half-ingested sample is detectable.
5. `compute_frequencies.py` is no longer needed. `recompute_cohort.py` is for repair only.
