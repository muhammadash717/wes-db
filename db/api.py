"""
Read-only JSON API for the wes_variants MongoDB (schema v2, see schema_v2.md).

Run:   uvicorn api:app --host 0.0.0.0 --port 8000
Docs:  http://localhost:8000/docs   (interactive, auto-generated)

Only GET endpoints exist. No insert / update / delete code is present.

How queries are answered now
  - gene / HPO / OMIM data lives in `genes` and is joined onto variant results (one extra query per page)
  - "variants of sample X" goes through `genotypes` (indexed by sample_id), then fetches the variants by _id
  - OMIM / HPO searches look up matching gene symbols first, then use the gene_symbol index on variants
  - ACMG / ClinVar text matching resolves to exact stored values (index friendly) instead of regex
"""
import csv
import io
import json
import math
import os
import re
import time
from datetime import datetime
from typing import Optional
from urllib.parse import quote_plus

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pymongo import MongoClient
from pymongo.errors import ExecutionTimeout, PyMongoError

# -------------------------------------------------------------------
# Config / connection
# -------------------------------------------------------------------
load_dotenv()
USER = os.getenv("MONGO_ROOT_USERNAME")
PASSWORD = os.getenv("MONGO_ROOT_PASSWORD")
DB_NAME = os.getenv("MONGO_DATABASE", "wes_variants")
HOST = os.getenv("MONGO_HOST", "localhost")
PORT = os.getenv("MONGO_PORT", "27017")
CORS_ORIGINS = [
    o.strip()
    for o in os.getenv(
        "CSRF_TRUSTED_ORIGINS", "http://localhost:3000,http://localhost:8000"
    ).split(",")
    if o.strip()
]

MAX_LIMIT = 500
DEFAULT_LIMIT = 50
ID_CHUNK = 5000

mongo_uri = f"mongodb://{quote_plus(USER or '')}:{quote_plus(PASSWORD or '')}@{HOST}:{PORT}/"
client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
db = client[DB_NAME]
variants = db["variants"]
samples = db["samples"]
genotypes = db["genotypes"]
gene_info = db["genes"]


# -------------------------------------------------------------------
# JSON cleaning (stored docs can contain ObjectId, datetimes; NaN guarded just in case)
# -------------------------------------------------------------------
def clean(obj):
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return None
    if isinstance(obj, datetime):
        return obj.isoformat()
    if obj.__class__.__name__ == "ObjectId":
        return str(obj)
    return obj


class CleanJSONResponse(JSONResponse):
    def render(self, content) -> bytes:
        return super().render(clean(content))


app = FastAPI(
    title="WES Variant DB API (read-only)",
    version="2.0.0",
    default_response_class=CleanJSONResponse,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.exception_handler(PyMongoError)
async def mongo_error_handler(request, exc):
    return CleanJSONResponse(status_code=503, content={"detail": f"Database error: {exc.__class__.__name__}"})


# -------------------------------------------------------------------
# Helpers
# -------------------------------------------------------------------
PRIORITY_CLASSES = ["Pathogenic", "Likely Pathogenic"]
GENE_ROOTS = {"gene", "hpo", "disease", "OMIM"}          # fields that live in `genes`, not `variants`
GENO_FIELDS = ("genotype", "zygosity", "priority_score",
               "Matched_HPO_Count", "Matched_HPO_Terms", "Matched_HPO_Ratio")
HEAVY_VARIANT_FIELDS = {"miscellaneous": 0}
HEAVY_GENE_FIELDS = {"gene.Gene_description": 0, "disease.Diseases_description": 0}


def ci_contains(value: str) -> dict:
    return {"$regex": re.escape(value), "$options": "i"}


def norm_chr(chrom: str) -> str:
    return chrom.upper().replace("CHR", "")


_distinct_cache: dict = {}


def match_values(field: str, text: str, exact: bool = False, ttl: int = 300) -> list:
    """Stored values of an indexed variants field that match `text` case-insensitively."""
    now = time.time()
    hit = _distinct_cache.get(field)
    if not hit or now - hit[0] > ttl:
        vals = [v for v in variants.distinct(field) if isinstance(v, str)]
        _distinct_cache[field] = hit = (now, vals)
    t = text.strip().lower()
    return [v for v in hit[1] if (v.lower() == t if exact else t in v.lower())]


def symbols_for(field: str, text: str) -> list:
    """Gene symbols whose `genes` doc has `field` containing `text` (case-insensitive)."""
    return gene_info.distinct("_id", {field: ci_contains(text)})


def acmg_cond(values: list, geno: bool) -> dict:
    return {("acmg_class" if geno else "acmg.acmg_classification"): {"$in": values}}


def rare_condition(max_af: float, geno: bool = False) -> dict:
    # Rare in either gnomAD set, or absent (same logic as before).
    p = "" if geno else "pop_freq."
    return {"$or": [
        {f"{p}gnomad_exomes_af": {"$lt": max_af}},
        {f"{p}gnomad_genomes_af": {"$lt": max_af}},
        {f"{p}gnomad_exomes_af": None},
        {f"{p}gnomad_genomes_af": None},
    ]}


def require_sample(sample_id: str):
    if not samples.count_documents({"_id": sample_id}, limit=1):
        raise HTTPException(404, f"Sample '{sample_id}' not found")


def carrier_ids(sample_id: str, gconds: list) -> list:
    """Variant ids carried by a sample, optionally filtered on genotype-level fields."""
    q = {"sample_id": sample_id}
    if gconds:
        q = {"$and": [q, *gconds]}
    return [g["variant_id"] for g in genotypes.find(q, {"variant_id": 1, "_id": 0})]


def build_projections(fields: Optional[str], full: bool, join_genes: bool):
    """-> (variants projection, genes projection, whether to join genes)"""
    if fields:
        paths = [f.strip() for f in fields.split(",") if f.strip()]
        if paths:
            vp = {p: 1 for p in paths if p.split(".")[0] not in GENE_ROOTS}
            gp = {p: 1 for p in paths if p.split(".")[0] in GENE_ROOTS}
            if gp:
                vp["gene_symbol"] = 1  # needed for the join
            return vp, (gp or None), bool(gp)
    if full:
        return None, None, join_genes
    return dict(HEAVY_VARIANT_FIELDS), dict(HEAVY_GENE_FIELDS), join_genes


def attach_genes(docs: list, gproj: Optional[dict]) -> None:
    symbols = list({d["gene_symbol"] for d in docs if d.get("gene_symbol")})
    if not symbols:
        return
    by_id = {g["_id"]: g for g in gene_info.find({"_id": {"$in": symbols}}, gproj)}
    for d in docs:
        g = by_id.get(d.get("gene_symbol"))
        if g:
            d.update({k: v for k, v in g.items() if k != "_id"})


def attach_genotype(docs: list, sample_id: str) -> None:
    ids = [d["_id"] for d in docs]
    if not ids:
        return
    proj = {"_id": 0, "variant_id": 1, **{f: 1 for f in GENO_FIELDS}}
    by_v = {g["variant_id"]: g for g in genotypes.find(
        {"sample_id": sample_id, "variant_id": {"$in": ids}}, proj)}
    for d in docs:
        g = by_v.get(d["_id"])
        if g:
            d["sample"] = {"_id": sample_id, **{k: g[k] for k in GENO_FIELDS if k in g}}


def add_frequency(docs: list) -> None:
    total = samples.estimated_document_count() or 1
    for d in docs:
        c = d.get("cohort")
        if c is not None and "sample_count" in c:
            c["frequency"] = c["sample_count"] / total


def safe_count(query: dict):
    if not query:
        return variants.estimated_document_count()
    try:
        return variants.count_documents(query, maxTimeMS=5000)
    except ExecutionTimeout:
        return None  # count too slow; results are still returned


def flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        elif isinstance(v, list):
            if all(not isinstance(x, (dict, list)) for x in v):
                out[key] = "|".join("" if x is None else str(x) for x in v)
            else:
                out[key] = json.dumps(v, default=str)
        else:
            out[key] = v
    return out


def to_tsv(docs: list, filename: str) -> Response:
    rows = [flatten(clean(d)) for d in docs]
    keys = sorted(set().union(*rows)) if rows else []
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=keys, delimiter="\t", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return Response(
        buf.getvalue(),
        media_type="text/tab-separated-values",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def run_variant_query(conds, limit, skip, fields, full, fmt, join_genes=True,
                      sample_id=None, filename="variants.tsv"):
    query = {"$and": conds} if conds else {}
    vproj, gproj, join = build_projections(fields, full, join_genes)
    docs = list(variants.find(query, vproj).sort("_id", 1).skip(skip).limit(limit))
    if join:
        attach_genes(docs, gproj)
    if sample_id:
        attach_genotype(docs, sample_id)
    add_frequency(docs)
    if fmt == "tsv":
        return to_tsv(docs, filename)
    return {
        "total": safe_count(query),
        "limit": limit,
        "skip": skip,
        "count": len(docs),
        "results": docs,
    }


def fetch_variant(variant_id: str) -> dict:
    """Full record: variant + gene info + every carrier sample (replaces the old cohort.samples)."""
    doc = variants.find_one({"_id": variant_id})
    if not doc:
        raise HTTPException(404, "Variant not found")
    attach_genes([doc], None)
    proj = {"_id": 0, "sample_id": 1, **{f: 1 for f in GENO_FIELDS}}
    carriers = []
    for g in genotypes.find({"variant_id": variant_id}, proj).sort("priority_score", -1):
        sid = g.pop("sample_id")
        carriers.append({"_id": sid, **g})
    doc.setdefault("cohort", {})["samples"] = carriers
    add_frequency([doc])
    return doc


# Reusable query-parameter declarations
Limit = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description=f"Page size (max {MAX_LIMIT})")
Skip = Query(0, ge=0, description="Number of results to skip")
Fields = Query(None, description="Comma-separated fields to return, e.g. gene_symbol,hgvs_c,acmg.acmg_classification,hpo.HPO_Terms")
Full = Query(False, description="Include heavy fields (miscellaneous, gene/disease descriptions)")
Fmt = Query("json", pattern="^(json|tsv)$", description="json (default) or tsv download")
WithGenes = Query(True, description="Join gene / HPO / OMIM data onto each variant")


# -------------------------------------------------------------------
# General
# -------------------------------------------------------------------
@app.get("/health", tags=["general"])
def health():
    client.admin.command("ping")
    return {"status": "ok", "database": DB_NAME}


@app.get("/api/stats", tags=["general"])
def stats():
    """Dashboard numbers (counts answered from metadata or indexes only)."""
    return {
        "variants": variants.estimated_document_count(),
        "samples": samples.estimated_document_count(),
        "genotypes": genotypes.estimated_document_count(),
        "pathogenic": variants.count_documents({"acmg.acmg_classification": {"$in": PRIORITY_CLASSES}}),
        "novel": variants.count_documents({"novel": True}),
        "singletons": variants.count_documents({"cohort.sample_count": 1}),
    }


@app.get("/api/stats/pathogenic-per-gene", tags=["general"])
def pathogenic_per_gene(
    acmg: str = Query("Pathogenic,Likely Pathogenic", description="Comma-separated ACMG classes"),
    limit: int = Query(50, ge=1, le=5000),
):
    """Number of P/LP variants per gene (covered by the acmg+gene index; no documents are read)."""
    classes = [c.strip() for c in acmg.split(",") if c.strip()]
    rows = variants.aggregate([
        {"$match": {"acmg.acmg_classification": {"$in": classes}}},
        {"$group": {"_id": "$gene_symbol", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
        {"$limit": limit},
    ])
    return {"classes": classes, "results": [{"gene": r["_id"], "count": r["n"]} for r in rows]}


# -------------------------------------------------------------------
# Variants
# -------------------------------------------------------------------
@app.get("/api/variants", tags=["variants"])
def search_variants(
    gene: Optional[str] = Query(None, description="Gene symbol (exact)"),
    acmg: Optional[str] = Query(None, description="ACMG class, case-insensitive exact (e.g. 'Likely Pathogenic')"),
    hgvs: Optional[str] = Query(None, description="HGVS starting with c. or p."),
    dbsnp: Optional[str] = Query(None, description="rsID"),
    chr: Optional[str] = Query(None, description="Chromosome, with or without 'chr'"),
    start: Optional[int] = Query(None, ge=0, description="Position, or region start"),
    end: Optional[int] = Query(None, ge=0, description="Region end"),
    ref: Optional[str] = None,
    alt: Optional[str] = None,
    omim: Optional[str] = Query(None, description="OMIM disease name (substring, case-insensitive)"),
    hpo: Optional[str] = Query(None, description="HPO term (substring, case-insensitive)"),
    clinvar: Optional[str] = Query(None, description="ClinVar classification (substring)"),
    effect: Optional[str] = Query(None, description="Consequence, e.g. stop_gained"),
    sample: Optional[str] = Query(None, description="Only variants carried by this sample"),
    max_af: Optional[float] = Query(None, ge=0, le=1, description="Rare filter on gnomAD AF (e.g. 0.01)"),
    min_priority: Optional[int] = Query(None, description="Min priority_score of the sample's genotype (requires `sample`)"),
    novel: Optional[bool] = Query(None, description="true = not in gnomAD/dbSNP/ClinVar"),
    singleton: Optional[bool] = Query(None, description="true = present in only one sample"),
    limit: int = Limit, skip: int = Skip, fields: Optional[str] = Fields,
    full: bool = Full, with_genes: bool = WithGenes, format: str = Fmt,
):
    """Combine any of the filters; they are AND-ed together."""
    if min_priority is not None and not sample:
        raise HTTPException(400, "'min_priority' requires 'sample'")

    conds, gconds = [], []              # variants-level / genotypes-level conditions
    if sample:
        require_sample(sample)
    target = gconds if sample else conds  # with a sample, these filters run on the (denormalized) genotypes

    if gene:
        target.append({"gene_symbol": gene})
    if acmg:
        target.append(acmg_cond(match_values("acmg.acmg_classification", acmg, exact=True), bool(sample)))
    if max_af is not None:
        target.append(rare_condition(max_af, bool(sample)))
    if min_priority is not None:
        gconds.append({"priority_score": {"$gt": min_priority}})

    if hgvs:
        if hgvs.startswith("c."):
            conds.append({"hgvs_c": hgvs})
        elif hgvs.startswith("p."):
            conds.append({"hgvs_p": hgvs})
        else:
            raise HTTPException(400, "HGVS notation must start with 'c.' or 'p.'")
    if dbsnp:
        conds.append({"dbsnp": dbsnp})
    if chr:
        conds.append({"chr": norm_chr(chr)})
    if start is not None:
        if not chr:
            raise HTTPException(400, "'start' requires 'chr'")
        conds.append({"pos": start} if end is None else {"pos": {"$gte": start, "$lte": end}})
    if ref:
        conds.append({"ref": ref.strip().upper()})
    if alt:
        conds.append({"alt": alt.strip().upper()})
    if omim:
        conds.append({"gene_symbol": {"$in": symbols_for("OMIM", omim)}})
    if hpo:
        conds.append({"gene_symbol": {"$in": symbols_for("hpo.HPO_Terms", hpo)}})
    if clinvar:
        conds.append({"clinvar.clinvar_classification": {"$in": match_values("clinvar.clinvar_classification", clinvar)}})
    if effect:
        conds.append({"effect": effect})
    if novel:
        conds.append({"novel": True})
    if singleton:
        conds.append({"cohort.sample_count": 1})
    if sample:
        conds.append({"_id": {"$in": carrier_ids(sample, gconds)}})

    return run_variant_query(conds, limit, skip, fields, full, format, with_genes, sample)


@app.get("/api/variants/lookup", tags=["variants"])
def lookup_variant(chr: str, pos: int, ref: str, alt: str):
    """Exact variant by chr/pos/ref/alt (returns the full record)."""
    return fetch_variant(f"{norm_chr(chr)}:{pos}:{ref}:{alt}")


@app.get("/api/variants/{variant_id:path}", tags=["variants"])
def get_variant(variant_id: str):
    """Full record by _id, e.g. 3:71774498:C:A"""
    return fetch_variant(variant_id)


# -------------------------------------------------------------------
# Genes (gene / HPO / OMIM reference data)
# -------------------------------------------------------------------
@app.get("/api/genes", tags=["genes"])
def search_genes(
    symbol: Optional[str] = Query(None, description="Gene symbol prefix"),
    hpo: Optional[str] = Query(None, description="HPO term (substring, case-insensitive)"),
    omim: Optional[str] = Query(None, description="OMIM disease name (substring, case-insensitive)"),
    limit: int = Limit, skip: int = Skip, full: bool = Full,
):
    conds = []
    if symbol:
        conds.append({"_id": {"$regex": "^" + re.escape(symbol), "$options": "i"}})
    if hpo:
        conds.append({"hpo.HPO_Terms": ci_contains(hpo)})
    if omim:
        conds.append({"OMIM": ci_contains(omim)})
    query = {"$and": conds} if conds else {}
    docs = list(gene_info.find(query, None if full else dict(HEAVY_GENE_FIELDS))
                .sort("_id", 1).skip(skip).limit(limit))
    return {"total": gene_info.count_documents(query), "limit": limit, "skip": skip,
            "count": len(docs), "results": docs}


@app.get("/api/genes/{symbol}", tags=["genes"])
def get_gene(symbol: str):
    doc = gene_info.find_one({"_id": symbol})
    if not doc:
        raise HTTPException(404, "Gene not found")
    return doc


# -------------------------------------------------------------------
# Samples
# -------------------------------------------------------------------
@app.get("/api/samples", tags=["samples"])
def list_samples(
    batch: Optional[str] = None, limit: int = Limit, skip: int = Skip
):
    query = {"metadata.batch": batch} if batch else {}
    docs = list(samples.find(query).sort("metadata.ingested_at", -1).skip(skip).limit(limit))
    return {
        "total": samples.count_documents(query),
        "limit": limit, "skip": skip, "count": len(docs), "results": docs,
    }


@app.get("/api/samples/{sample_id}", tags=["samples"])
def get_sample(sample_id: str):
    doc = samples.find_one({"_id": sample_id})
    if not doc:
        raise HTTPException(404, "Sample not found")
    return doc


@app.get("/api/samples/{sample_id}/variants", tags=["samples"])
def sample_variants(
    sample_id: str,
    mode: str = Query(
        "all", pattern="^(all|rare_pathogenic|priority|unique)$",
        description="all | rare_pathogenic (P/LP and gnomAD<1%) | priority (score > min_score) | unique (only this sample)",
    ),
    min_score: int = Query(20, description="Used by mode=priority"),
    limit: int = Limit, skip: int = Skip, fields: Optional[str] = Fields,
    full: bool = Full, with_genes: bool = WithGenes, format: str = Fmt,
):
    require_sample(sample_id)
    gconds, conds = [], []
    if mode == "rare_pathogenic":
        gconds += [acmg_cond(PRIORITY_CLASSES, True), rare_condition(0.01, geno=True)]
    elif mode == "priority":
        gconds.append({"priority_score": {"$gt": min_score}})
    elif mode == "unique":
        conds.append({"cohort.sample_count": 1})
    conds.append({"_id": {"$in": carrier_ids(sample_id, gconds)}})
    return run_variant_query(conds, limit, skip, fields, full, format, with_genes,
                             sample_id, f"{sample_id}_{mode}.tsv")


@app.get("/api/samples/{sample_a}/shared/{sample_b}", tags=["samples"])
def shared_variants(
    sample_a: str, sample_b: str,
    limit: int = Limit, skip: int = Skip, fields: Optional[str] = Fields,
    full: bool = Full, with_genes: bool = WithGenes, format: str = Fmt,
):
    """Variants carried by both samples (computed on the covered genotypes index)."""
    require_sample(sample_a)
    require_sample(sample_b)
    rows = genotypes.aggregate([
        {"$match": {"sample_id": {"$in": [sample_a, sample_b]}}},
        {"$group": {"_id": "$variant_id", "n": {"$sum": 1}}},
        {"$match": {"n": 2}},
    ], allowDiskUse=True)
    ids = [r["_id"] for r in rows]
    return run_variant_query([{"_id": {"$in": ids}}], limit, skip, fields, full, format,
                             with_genes, sample_a, f"{sample_a}_{sample_b}_shared.tsv")
