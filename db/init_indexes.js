// =============================================================================
// init_indexes.js - index initialization for the v2 schema
//   variants | genes | genotypes | samples | ingestion_log
// Runs automatically on the FIRST start of an empty data volume.
// To apply to an existing DB:  mongosh -u USER -p PASS --authenticationDatabase admin wes_variants init_indexes.js
// Safe to re-run (createIndex is idempotent when name + spec are unchanged).
// =============================================================================

const dbName = process.env.MONGO_INITDB_DATABASE || process.env.MONGO_DATABASE || "wes_variants";
db = db.getSiblingDB(dbName);

print(`Initializing indexes for '${dbName}'...`);

// ── 1. VARIANTS (write-once annotation, ~500K docs) ──────────────────────────
db.variants.createIndex({ chr: 1, pos: 1 },                                  { name: "idx_var_coordinates" });
db.variants.createIndex({ dbsnp: 1 },                                        { name: "idx_var_dbsnp", sparse: true });
db.variants.createIndex({ gene_symbol: 1, "acmg.acmg_classification": 1 },   { name: "idx_var_gene_acmg" });   // by gene (+ class)
db.variants.createIndex({ "acmg.acmg_classification": 1, gene_symbol: 1 },   { name: "idx_var_acmg_gene" });   // covered "pathogenic per gene"
db.variants.createIndex({ effect: 1 },                                       { name: "idx_var_effect" });
db.variants.createIndex({ "clinvar.clinvar_classification": 1 },             { name: "idx_var_clinvar_class" });
db.variants.createIndex({ hgvs_c: 1, gene_symbol: 1 },                       { name: "idx_var_hgvs_c" });
db.variants.createIndex({ hgvs_p: 1, gene_symbol: 1 },                       { name: "idx_var_hgvs_p" });
db.variants.createIndex({ "pop_freq.gnomad_exomes_af": 1 },                  { name: "idx_var_gnomad_exomes" });
db.variants.createIndex({ "pop_freq.gnomad_genomes_af": 1 },                 { name: "idx_var_gnomad_genomes" });
db.variants.createIndex({ "cohort.sample_count": 1 },                        { name: "idx_var_cohort_sample_count" });
// "novel" is stored only when true, so this index is tiny
db.variants.createIndex({ novel: 1 },                                        { name: "idx_var_novel", partialFilterExpression: { novel: true } });

// ── 2. GENES (~20K docs, _id = gene_symbol) ──────────────────────────────────
db.genes.createIndex({ "hpo.HPO_Terms": 1 },   { name: "idx_gene_hpo_terms" });
db.genes.createIndex({ "hpo.HPO_IDs": 1 },     { name: "idx_gene_hpo_ids" });
db.genes.createIndex({ OMIM: 1 },              { name: "idx_gene_omim" });
db.genes.createIndex({ "disease.OMIM_IDs": 1 },{ name: "idx_gene_omim_ids" });
db.genes.createIndex({ "gene.gene_hgnc_id": 1 },{ name: "idx_gene_hgnc", sparse: true });

// ── 3. GENOTYPES (one doc per sample x variant, ~15M docs) ───────────────────
db.genotypes.createIndex({ sample_id: 1, variant_id: 1 },     { name: "idx_geno_sample_variant", unique: true }); // also covers "all variants of a sample"
db.genotypes.createIndex({ sample_id: 1, acmg_class: 1 },     { name: "idx_geno_sample_acmg" });
db.genotypes.createIndex({ sample_id: 1, priority_score: -1 },{ name: "idx_geno_sample_priority" });
db.genotypes.createIndex({ variant_id: 1, sample_id: 1 },     { name: "idx_geno_variant_sample" });                // carriers of a variant

// ── 4. SAMPLES (402 small docs; _id is the sample_id) ────────────────────────
db.samples.createIndex({ "metadata.batch": 1 },       { name: "idx_sample_batch", sparse: true });
db.samples.createIndex({ "metadata.ingested_at": -1 },{ name: "idx_sample_ingested" });

// ── 5. INGESTION LOG ─────────────────────────────────────────────────────────
db.ingestion_log.createIndex({ sample_id: 1 },    { name: "idx_log_sample_id" });
db.ingestion_log.createIndex({ ingested_at: -1 }, { name: "idx_log_timestamp_desc" });

print("All indexes created.");
