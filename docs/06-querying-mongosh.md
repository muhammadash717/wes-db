# 6. Querying with `mongosh` (cookbook)

For people who prefer the MongoDB shell, or who want to look at the data directly. Everything here is **read-only**.

## 6.1 Connecting

```bash
set -a; source .env; set +a      # makes MONGO_ROOT_USERNAME etc. available in your shell
docker exec -it wes_variantdb mongosh -u "$MONGO_ROOT_USERNAME" -p "$MONGO_ROOT_PASSWORD" \
    --authenticationDatabase admin "$MONGO_DATABASE"
```

**From your own computer with MongoDB Compass or `mongosh`:** the database port is only open on the server itself
(`MONGO_BIND=127.0.0.1`). Open an SSH tunnel and connect to the local end:

```bash
ssh -N -L 27017:127.0.0.1:27017 your_user@the.server        # leave running
# Compass / mongosh connection string:
# mongodb://USER:PASSWORD@localhost:27017/wes_variants?authSource=admin
```

Do not open port 27017 to the network instead.

## 6.2 Rules of thumb

1. **Start from an indexed field**: `sample_id` or `variant_id` on `genotypes`; `gene_symbol`, `acmg.acmg_classification`,
   `chr`+`pos`, `dbsnp`, `hgvs_*` on `variants`.
2. **Do not use `countDocuments({})`** on big collections; use `estimatedDocumentCount()`.
3. **Add a projection** (second argument of `find`) and a `.limit()`; full variant documents are large.
4. **Avoid case-insensitive regexes** (`/abc/i`) on `variants`; they cannot use indexes. They are fine on `genes` (20,000 small documents).
5. Check what a query does with `.explain("executionStats")` (6.8).

The examples assume you are in the `wes_variants` database (`use wes_variants`) and reuse this constant, so define it once per session:

```js
const PLP = ["Pathogenic", "Likely Pathogenic"];
```

## 6.3 Counts and overview

```js
db.variants.estimatedDocumentCount()          // total variants
db.samples.estimatedDocumentCount()           // total samples
db.genotypes.estimatedDocumentCount()         // total sample x variant records

db.variants.countDocuments({"acmg.acmg_classification": {$in: PLP}})   // P/LP variants
db.variants.countDocuments({novel: true})                              // novel variants
db.variants.countDocuments({"cohort.sample_count": 1})                 // singletons

// ACMG class distribution
db.variants.aggregate([{$group: {_id: "$acmg.acmg_classification", n: {$sum: 1}}}, {$sort: {n: -1}}])

// samples with the most variants
db.samples.find({}, {"stats.total_variants": 1, "metadata.batch": 1}).sort({"stats.total_variants": -1}).limit(5)
```

## 6.4 Pathogenic variants per gene

```js
db.variants.aggregate([
  {$match: {"acmg.acmg_classification": {$in: PLP}}},
  {$group: {_id: "$gene_symbol", n: {$sum: 1}}},
  {$sort: {n: -1}},
  {$limit: 20}
])
```
This is answered from the `idx_var_acmg_gene` index without reading documents.

## 6.5 Per-sample queries

**P/LP variants of one sample (fast, from `genotypes` only):**

```js
db.genotypes.find(
  {sample_id: "S001", acmg_class: {$in: PLP}},
  {_id: 0, variant_id: 1, gene_symbol: 1, genotype: 1, zygosity: 1, priority_score: 1}
).sort({priority_score: -1})
```

**The same, with details from `variants` (`$lookup` on `_id` is an index lookup):**

```js
db.genotypes.aggregate([
  {$match: {sample_id: "S001", acmg_class: {$in: PLP}}},
  {$lookup: {from: "variants", localField: "variant_id", foreignField: "_id", as: "v"}},
  {$unwind: "$v"},
  {$project: {_id: 0, variant_id: 1, gene: "$gene_symbol", zygosity: 1, priority_score: 1,
              hgvs_c: "$v.hgvs_c", hgvs_p: "$v.hgvs_p", effect: "$v.effect",
              cohort_count: "$v.cohort.sample_count"}},
  {$sort: {priority_score: -1}}
])
```

**Rare P/LP variants of one sample** (rare in either gnomAD set or absent, the same rule as the web app):

```js
db.genotypes.find({
  sample_id: "S001",
  acmg_class: {$in: PLP},
  $or: [
    {gnomad_exomes_af: {$lt: 0.01}}, {gnomad_genomes_af: {$lt: 0.01}},
    {gnomad_exomes_af: null},        {gnomad_genomes_af: null}
  ]
}, {_id: 0, variant_id: 1, gene_symbol: 1, priority_score: 1}).sort({priority_score: -1})
```

For a stricter definition (rare in **every** set that has a value):

```js
// ... replace the $or with:
$and: [
  {$or: [{gnomad_exomes_af:  {$lt: 0.01}}, {gnomad_exomes_af:  null}]},
  {$or: [{gnomad_genomes_af: {$lt: 0.01}}, {gnomad_genomes_af: null}]}
]
```

**High-priority variants:** `db.genotypes.find({sample_id: "S001", priority_score: {$gt: 20}}).sort({priority_score: -1})`

**Variants only this sample has:**

```js
db.genotypes.aggregate([
  {$match: {sample_id: "S001"}},
  {$lookup: {from: "variants", localField: "variant_id", foreignField: "_id", as: "v"}},
  {$unwind: "$v"},
  {$match: {"v.cohort.sample_count": 1}},
  {$project: {_id: 0, variant_id: 1, gene_symbol: 1, priority_score: 1}}
])
```
(~38,000 lookups; takes a few seconds on HDD.)

**Variants shared by two samples:**

```js
db.genotypes.aggregate([
  {$match: {sample_id: {$in: ["S001", "S002"]}}},
  {$group: {_id: "$variant_id", n: {$sum: 1}}},
  {$match: {n: 2}}
], {allowDiskUse: true})
```

## 6.6 Variant, gene, region and phenotype queries

```js
// one variant, and who carries it
db.variants.findOne({_id: "3:71774498:C:A"})
db.genotypes.find({variant_id: "3:71774498:C:A"}, {_id: 0, sample_id: 1, genotype: 1, zygosity: 1, priority_score: 1})

// by rsID / HGVS
db.variants.find({dbsnp: "rs868109280"})
db.variants.find({hgvs_c: "c.232G>T", gene_symbol: "PROK2"})

// a region (chromosome WITHOUT "chr", upper-case)
db.variants.find({chr: "3", pos: {$gte: 71700000, $lte: 71800000}}, {hgvs_c: 1, gene_symbol: 1, "acmg.acmg_classification": 1})

// a gene: annotation, and all its P/LP variants
db.genes.findOne({_id: "PROK2"})
db.variants.find({gene_symbol: "PROK2", "acmg.acmg_classification": {$in: PLP}})

// variants of a gene together with the gene's data
db.variants.aggregate([
  {$match: {gene_symbol: "PROK2"}},
  {$lookup: {from: "genes", localField: "gene_symbol", foreignField: "_id", as: "g"}},
  {$unwind: "$g"},
  {$project: {hgvs_c: 1, effect: 1, "g.hpo.HPO_Terms": 1, "g.OMIM": 1}}
])
```

**By phenotype or disease: two steps** (find the genes, then their variants):

```js
const genes = db.genes.distinct("_id", {"hpo.HPO_Terms": /anxiety/i});       // or {OMIM: /hypogonadotropic/i}
db.variants.find({gene_symbol: {$in: genes}, "acmg.acmg_classification": {$in: PLP}},
                 {gene_symbol: 1, hgvs_c: 1, "acmg.acmg_classification": 1})
```

**Cohort frequency** (not stored; compute it):

```js
const n = db.samples.estimatedDocumentCount();
// variants seen in more than 10% of the samples
db.variants.find({"cohort.sample_count": {$gt: 0.10 * n}}, {gene_symbol: 1, hgvs_c: 1, "cohort.sample_count": 1}).limit(20)

// add the frequency to the output
db.variants.aggregate([
  {$match: {gene_symbol: "PROK2"}},
  {$project: {hgvs_c: 1, frequency: {$divide: ["$cohort.sample_count", n]}}}
])
```

**Rare variants in the population** (gnomAD): `db.variants.find({"pop_freq.gnomad_exomes_af": {$lt: 0.0001}}, {...}).limit(20)`.
**Variants never seen in a population database or ClinVar:** `db.variants.find({novel: true}).limit(20)`.

## 6.7 Queries to be careful with

| Query | Problem | Better |
|---|---|---|
| `db.genotypes.distinct("sample_id", {gene_symbol: "X", acmg_class: {$in: PLP}})` | No index starts with `gene_symbol` on `genotypes`: scans all ~15 M documents | First get the variant ids: `const ids = db.variants.distinct("_id", {gene_symbol: "X", "acmg.acmg_classification": {$in: PLP}}); db.genotypes.distinct("sample_id", {variant_id: {$in: ids}})` |
| `db.variants.find({hgvs_c: /232/})` | unanchored regex: scans all variants | search by exact value, or use `gene_symbol` first |
| `db.variants.find({"miscellaneous.exon_rank": 3})` | no index on `miscellaneous.*` | combine with an indexed condition (gene, position) |
| `db.variants.find().sort({pos: 1})` | sorts without a usable index | add `chr` equality: `find({chr: "3"}).sort({pos: 1})` uses `idx_var_coordinates` |
| `db.genotypes.find({})` / `db.variants.find({})` without `limit` | returns millions of documents | add `.limit()` |
| `db.variants.countDocuments({})` | counts by scanning | `estimatedDocumentCount()` |

## 6.8 Checking performance of a query

```js
db.genotypes.find({sample_id: "S001", acmg_class: {$in: PLP}}).explain("executionStats")
```

Look at:

* `winningPlan` should contain **`IXSCAN`** with an index name (`idx_geno_sample_acmg`). `COLLSCAN` means no index is used.
* `executionStats.totalDocsExamined` should be close to `nReturned`.
* `executionStats.executionTimeMillis` is the time spent.

The slowest queries of the last period are in the container log (`docker logs wes_variantdb | grep -i "slow query"`,
threshold 100 ms) and are described in [9.3](09-operations.md#93-monitoring-and-finding-slow-queries).

## 6.9 Exporting results

* In the web app and REST API: **Export TSV** / `format=tsv` (chapters 7 and 8).
* From Python: `dbq.export_tsv(rows, "out.tsv")` (chapter 5).
* From the command line, for a simple collection query:

```bash
docker exec wes_variantdb sh -c 'mongoexport -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" \
  --authenticationDatabase admin -d wes_variants -c genotypes \
  -q "{\"sample_id\":\"S001\",\"acmg_class\":{\"\$in\":[\"Pathogenic\",\"Likely Pathogenic\"]}}" \
  --type=csv -f variant_id,gene_symbol,zygosity,priority_score' > S001_plp.csv
```
