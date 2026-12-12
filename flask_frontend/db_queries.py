"""
Pre-defined queries for the wes_variants database (schema v2, see schema_v2.md).

Collections used:
  variants   - slim, write-once annotation + cohort counts
  genes      - gene / HPO / OMIM data (joined back onto variants in Python, ~1 query per call)
  genotypes  - one doc per sample x variant (replaces the embedded lists)
  samples    - one small doc per sample

Every public function keeps its old name and returns variant documents in the OLD shape
(gene/hpo/disease/OMIM + cohort.frequency are re-attached), so callers need no changes.
Sample-specific results also carry a  doc["sample"]  dict with that sample's genotype info.
"""
import os
import re
import csv
import time
import threading
from urllib.parse import quote_plus
from dotenv import load_dotenv
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure

# Load environment variables from .env file
try:
    load_dotenv()
    user = quote_plus(os.getenv("MONGO_ROOT_USERNAME", ""))
    password = quote_plus(os.getenv("MONGO_ROOT_PASSWORD", ""))
    db_name = os.getenv("MONGO_DATABASE")
    host = os.getenv("MONGO_HOST", "localhost")
    port = os.getenv("MONGO_PORT", "27017")
    mongo_uri = f"mongodb://{user}:{password}@{host}:{port}/"
except Exception as e:
    print(f"Error loading .env file: {e}")
    exit(1)

# Instantiate MongoClient
try:
    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)

    # Send a ping to confirm a successful connection
    client.admin.command('ping')

    # Select database & collections
    db = client[db_name]
    variants = db["variants"]
    samples = db["samples"]
    genotypes = db["genotypes"]
    gene_info = db["genes"]
except ConnectionFailure as e:
    print(f"Failed to connect to MongoDB server: {e}")
    exit(1)

PRIORITY_CLASSES = ["Pathogenic", "Likely Pathogenic"]
GENO_FIELDS = ("genotype", "zygosity", "priority_score",
               "Matched_HPO_Count", "Matched_HPO_Terms", "Matched_HPO_Ratio")
GENE_KEYS = ("gene", "hpo", "disease", "OMIM")


# -------------------------------------------------------------------
# Internal helpers
# -------------------------------------------------------------------
def _norm_chr(chr: str) -> str:
    return str(chr).upper().replace("CHR", "")


_distinct_cache: dict = {}


def _match_values(field: str, text: str, exact: bool = False, ttl: int = 300) -> list:
    """
    Case-insensitive match of `text` against the (few) distinct values of an indexed variants field.
    Returns the real stored values, so the final query is an exact $in that uses the index
    (a case-insensitive regex cannot).
    """
    now = time.time()
    hit = _distinct_cache.get(field)
    if not hit or now - hit[0] > ttl:
        vals = [v for v in variants.distinct(field) if isinstance(v, str)]
        _distinct_cache[field] = hit = (now, vals)
    t = text.strip().lower()
    return [v for v in hit[1] if (v.lower() == t if exact else t in v.lower())]


def _symbols_for(field: str, text: str) -> list:
    """Gene symbols whose `genes` doc has `field` (e.g. 'OMIM', 'hpo.HPO_Terms') containing text."""
    rx = {"$regex": re.escape(text), "$options": "i"}
    return gene_info.distinct("_id", {field: rx})


def _rare_cond(max_af: float = 0.01, geno: bool = False) -> dict:
    # Same logic as before: rare in either gnomAD set, or absent from it.
    p = "" if geno else "pop_freq."
    return {"$or": [
        {f"{p}gnomad_exomes_af": {"$lt": max_af}},
        {f"{p}gnomad_genomes_af": {"$lt": max_af}},
        {f"{p}gnomad_exomes_af": None},
        {f"{p}gnomad_genomes_af": None},
    ]}


def _attach_genes(docs: list) -> None:
    symbols = list({d["gene_symbol"] for d in docs if d.get("gene_symbol")})
    if not symbols:
        return
    by_id = {g["_id"]: g for g in gene_info.find({"_id": {"$in": symbols}})}
    for d in docs:
        g = by_id.get(d.get("gene_symbol"))
        if g:
            d.update({k: v for k, v in g.items() if k != "_id"})


def _add_frequency(docs: list) -> None:
    total = samples.estimated_document_count() or 1
    for d in docs:
        c = d.get("cohort")
        if c is not None and "sample_count" in c:
            c["frequency"] = c["sample_count"] / total


def _finish(docs: list, genes: bool = True) -> list:
    if genes:
        _attach_genes(docs)
    _add_frequency(docs)
    return docs


def _sample_variants(sample_id: str, geno_filter: dict = None, variant_filter: dict = None) -> list:
    """
    Variants carried by a sample. `geno_filter` is applied on the genotypes collection
    (fields: acmg_class, priority_score, gnomad_*_af, ...), `variant_filter` on variants.
    Results are sorted by priority_score (high first).
    """
    q = {"sample_id": sample_id}
    if geno_filter:
        q.update(geno_filter)
    proj = {"_id": 0, "variant_id": 1, **{f: 1 for f in GENO_FIELDS}}
    geno = {g["variant_id"]: g for g in genotypes.find(q, proj).sort("priority_score", -1)}
    ids = list(geno)

    found = {}
    for i in range(0, len(ids), 5000):
        vq = {"_id": {"$in": ids[i:i + 5000]}}
        if variant_filter:
            vq.update(variant_filter)
        for d in variants.find(vq):
            found[d["_id"]] = d

    out = []
    for vid in ids:
        d = found.get(vid)
        if d is None:
            continue
        g = geno[vid]
        d["sample"] = {"_id": sample_id, **{k: g[k] for k in GENO_FIELDS if k in g}}
        out.append(d)
    return _finish(out)


# -------------------------------------------------------------------
# Dashboard Queries
# -------------------------------------------------------------------

def get_db_variants():  # total number of variants in the database
    return variants.estimated_document_count()  # metadata read, instant

def get_db_samples():  # total number of samples in the database
    return samples.estimated_document_count()

def get_db_pathogenic():  # pathogenic or likely pathogenic
    return variants.count_documents({"acmg.acmg_classification": {"$in": PRIORITY_CLASSES}})

def get_db_novel():  # novel variants (not in gnomAD or dbSNP or ClinVar)
    return variants.count_documents({"novel": True})  # partial index, set at ingest

def get_db_singletons():  # variants present in only one sample
    return variants.count_documents({"cohort.sample_count": 1})

def get_db_stats():  # all dashboard numbers in one call
    return {
        "variants": get_db_variants(),
        "samples": get_db_samples(),
        "genotypes": genotypes.estimated_document_count(),
        "pathogenic": get_db_pathogenic(),
        "novel": get_db_novel(),
        "singletons": get_db_singletons(),
    }

def get_pathogenic_per_gene(classes: list = None):  # {gene: count}, answered from the index alone
    classes = classes or PRIORITY_CLASSES
    rows = variants.aggregate([
        {"$match": {"acmg.acmg_classification": {"$in": classes}}},
        {"$group": {"_id": "$gene_symbol", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
    ])
    return {r["_id"]: r["n"] for r in rows}


# -------------------------------------------------------------------
# Variant Queries (performed manually by the user)
# -------------------------------------------------------------------

def by_gene(gene_symbol: str, acmg_class: str = None):
    # Search by gene symbol and optional ACMG classification.
    query = {"gene_symbol": gene_symbol}
    if acmg_class:
        query["acmg.acmg_classification"] = acmg_class
    return _finish(list(variants.find(query)))

def by_acmg(acmg_class: str):
    # Search by ACMG classification (case-insensitive match).
    vals = _match_values("acmg.acmg_classification", acmg_class, exact=True)
    return _finish(list(variants.find({"acmg.acmg_classification": {"$in": vals}})))

def by_hgvs(hgvs: str, gene_symbol: str = None):
    # Search by HGVS notation and optional gene symbol.
    if hgvs.startswith("c."):
        query = {"hgvs_c": hgvs}
    elif hgvs.startswith("p."):
        query = {"hgvs_p": hgvs}
    else:
        raise ValueError("HGVS notation must start with 'c.' or 'p.'")
    if gene_symbol:
        query["gene_symbol"] = gene_symbol
    return _finish(list(variants.find(query)))

def by_dbsnp(rsid: str):
    # Search by dbSNP rsID.
    return _finish(list(variants.find({"dbsnp": rsid})))

def by_position(chr: str, start: int, end: int = None):
    # Search by genomic region or single position.
    chr = _norm_chr(chr)
    start = int(start)
    if end is None:
        query = {"chr": chr, "pos": start}
    else:
        query = {"chr": chr, "pos": {"$gte": start, "$lte": int(end)}}
    return _finish(list(variants.find(query)))

def by_ref_alt(chr: str, pos: int, ref: str, alt: str):
    # Search by chr, pos, ref, and alt.
    query = {"chr": _norm_chr(chr), "pos": int(pos), "ref": ref.strip().upper(), "alt": alt.strip().upper()}  # alleles are stored upper-case
    return _finish(list(variants.find(query)))

def by_omim(disease_name: str):
    # Search by OMIM disease name (case-insensitive substring match) - looked up in `genes`.
    symbols = _symbols_for("OMIM", disease_name)
    return _finish(list(variants.find({"gene_symbol": {"$in": symbols}})))

def by_hpo(hpo_term: str):
    # Search by HPO term (case-insensitive substring match) - looked up in `genes`.
    symbols = _symbols_for("hpo.HPO_Terms", hpo_term)
    return _finish(list(variants.find({"gene_symbol": {"$in": symbols}})))

def by_clinvar(classification: str):
    # Search by ClinVar classification (case-insensitive substring match).
    vals = _match_values("clinvar.clinvar_classification", classification)
    return _finish(list(variants.find({"clinvar.clinvar_classification": {"$in": vals}})))

def get_gene(gene_symbol: str):
    # Gene / HPO / OMIM record for one gene.
    return gene_info.find_one({"_id": gene_symbol})

def get_carriers(variant_id: str):
    # Samples carrying a variant (replaces the old cohort.samples list).
    return list(genotypes.find({"variant_id": variant_id}, {"_id": 0, "variant_id": 0})
                .sort("priority_score", -1))

def attach_carriers(docs: list) -> list:
    """
    Rebuild the old `cohort.samples` list on each variant: [{_id, genotype, zygosity, priority_score, ...}].
    One indexed query (genotypes: variant_id + sample_id) per 5000 variants.
    Use it for result sets of a sensible size (searches, filtered sample views), not for "all variants of a sample".
    """
    ids = [d["_id"] for d in docs]
    proj = {"_id": 0, "variant_id": 1, "sample_id": 1, **{f: 1 for f in GENO_FIELDS}}
    by_variant: dict = {}
    for i in range(0, len(ids), 5000):
        for g in genotypes.find({"variant_id": {"$in": ids[i:i + 5000]}}, proj):
            vid, sid = g.pop("variant_id"), g.pop("sample_id")
            by_variant.setdefault(vid, []).append({"_id": sid, **g})
    for d in docs:
        carriers = by_variant.get(d["_id"], [])
        carriers.sort(key=lambda s: s.get("priority_score", 0), reverse=True)
        d.setdefault("cohort", {})["samples"] = carriers
    return docs


# -------------------------------------------------------------------
# Dashboard charts (cached: the numbers only change when samples are ingested)
# -------------------------------------------------------------------

_dash_cache = {"key": None, "ts": 0.0, "data": None}
_dash_lock = threading.Lock()
FREQ_LOWER_BOUNDS = [0.0, 0.01, 0.05, 0.1, 0.5]    # < 1%, 1-5%, 5-10%, 10-50%, > 50% of the cohort


def _top_genes(match: dict = None, limit: int = 10) -> list:
    pipeline = ([{"$match": match}] if match else []) + [
        {"$group": {"_id": "$gene_symbol", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
        {"$limit": limit},
    ]
    return list(variants.aggregate(pipeline, allowDiskUse=True))


def _frequency_bins(total_samples: int) -> list:
    """
    5 ordered bins of cohort frequency. cohort.frequency is no longer stored, so the frequency
    thresholds are converted to sample_count thresholds (frequency = sample_count / total_samples).
    """
    if total_samples <= 0:
        return [{"_id": b, "count": 0} for b in FREQ_LOWER_BOUNDS]
    lowers = [b * total_samples for b in FREQ_LOWER_BOUNDS]
    rows = variants.aggregate([{"$bucket": {
        "groupBy": "$cohort.sample_count",
        "boundaries": lowers + [total_samples + 1],
        "default": "Unknown",
        "output": {"count": {"$sum": 1}},
    }}])
    bucketed = {r["_id"]: r["count"] for r in rows}
    # always exactly 5 bins ($bucket omits empty ones and adds "Unknown")
    return [{"_id": FREQ_LOWER_BOUNDS[i], "count": bucketed.get(lowers[i], 0)} for i in range(len(lowers))]


def get_dashboard_charts(ttl: int = 600) -> dict:
    """All dashboard chart data. Cached for `ttl` seconds and recomputed early when the variant/sample counts change."""
    key = (samples.estimated_document_count(), variants.estimated_document_count())
    with _dash_lock:
        c = _dash_cache
        if c["data"] is not None and c["key"] == key and time.time() - c["ts"] < ttl:
            return c["data"]
        data = {
            "top_genes_all": _top_genes(),
            "top_genes_plp": _top_genes({"acmg.acmg_classification": {"$in": PRIORITY_CLASSES}}),
            "top_genes_indels": _top_genes({"$expr": {"$ne": [{"$strLenCP": "$ref"}, {"$strLenCP": "$alt"}]}}),
            "acmg_dist": list(variants.aggregate([
                {"$group": {"_id": "$acmg.acmg_classification", "count": {"$sum": 1}}}])),
            "effect_dist": list(variants.aggregate([
                {"$group": {"_id": "$effect", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}}, {"$limit": 8}])),
            "freq_bins": _frequency_bins(samples.estimated_document_count()),
        }
        c.update(key=key, ts=time.time(), data=data)
        return data


# -------------------------------------------------------------------
# Sample Queries
# -------------------------------------------------------------------

def list_db_samples(batch: str = None):
    # List all ingested samples with their stats.
    query = {"metadata.batch": batch} if batch else {}
    return list(samples.find(query).sort("metadata.ingested_at", -1))

def sample_info(sample_id: str):
    # Metadata and stats for a sample.
    return samples.find_one({"_id": sample_id})

def get_sample_rare_pathogenic(sample_id: str):
    # Prioritised variants for a sample: rare (gnomAD < 1%) && P/LP.
    return _sample_variants(sample_id, {
        "acmg_class": {"$in": PRIORITY_CLASSES},
        **_rare_cond(0.01, geno=True),
    })

def get_sample_priority_20(sample_id: str, min_score: int = 20):
    # Prioritised variants for a sample: Priority score > 20.
    return _sample_variants(sample_id, {"priority_score": {"$gt": min_score}})

def get_sample_unique_variants(sample_id: str):
    # Get variants unique to a specific sample (not found in any other sample).
    return _sample_variants(sample_id, variant_filter={"cohort.sample_count": 1})

def get_sample_all_variants(sample_id: str):
    # Get all variants for a specific sample.
    return _sample_variants(sample_id)


# -------------------------------------------------------------------
# Special Functions
# -------------------------------------------------------------------

def filter_by_sample(results: list[dict], sample_id: str):
    # Filter results to only include variants in a specific sample (one indexed query, no scan).
    ids = [v["_id"] for v in results]
    carried = set()
    for i in range(0, len(ids), 5000):
        cur = genotypes.find({"sample_id": sample_id, "variant_id": {"$in": ids[i:i + 5000]}},
                             {"variant_id": 1, "_id": 0})
        carried.update(g["variant_id"] for g in cur)
    return [v for v in results if v["_id"] in carried]

def get_common_dicts(list1: list[dict], list2: list[dict]):
    # Get the common variants between two samples/filters/functions (matched on variant _id).
    ids = {d["_id"] for d in list2}
    return [d for d in list1 if d["_id"] in ids]

def get_shared_variants(sample_a: str, sample_b: str):
    # Variants carried by both samples (computed on the covered genotypes index).
    rows = genotypes.aggregate([
        {"$match": {"sample_id": {"$in": [sample_a, sample_b]}}},
        {"$group": {"_id": "$variant_id", "n": {"$sum": 1}}},
        {"$match": {"n": 2}},
    ], allowDiskUse=True)
    ids = [r["_id"] for r in rows]
    out = []
    for i in range(0, len(ids), 5000):
        out.extend(variants.find({"_id": {"$in": ids[i:i + 5000]}}))
    return _finish(out)

def _flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        elif isinstance(v, list):
            out[key] = "|".join("" if x is None else str(x) for x in v)
        else:
            out[key] = v
    return out

def export_tsv(results: list[dict], filename: str):
    # Export results to a TSV file (nested fields become dotted columns, lists are '|'-joined).
    if not results:
        print("No results to export.")
        return
    rows = [_flatten(r) for r in results]
    keys = sorted(set().union(*rows))
    with open(filename, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=keys, delimiter='\t', restval="")
        writer.writeheader()
        writer.writerows(rows)
