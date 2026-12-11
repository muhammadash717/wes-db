#!/usr/bin/env python3
"""
ingestion/ingest.py - Load one genebe-annotated WES TSV into the wes_variants DB (schema v2).

Per sample this writes
  variants   : $setOnInsert annotation (first time only) + $inc cohort counters
  genotypes  : one small document per sample x variant
  samples    : one small document (stats + metadata), written LAST
  ingestion_log : status running -> success / failed

Gene / HPO / OMIM data is NOT read from the sample TSV; load it once with
    python -m ingestion.load_genes --file gene_hpo_omim.tsv

Usage:
    python -m ingestion.ingest --file sample01.tsv --sample-id S001
    python -m ingestion.ingest --file sample01.tsv --sample-id S001 --batch batch_01
    python -m ingestion.ingest --file sample01.tsv --sample-id S001 --dry-run
    python -m ingestion.ingest --file sample01.tsv --sample-id S001 --force      # re-ingest

Run ONE ingest at a time (concurrent upserts of the same variant can collide).
"""

import os
import sys
import json
import logging
import argparse
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from pymongo import MongoClient, UpdateOne

from ingestion.parsers import (
    build_genotype_doc, build_variant_doc, build_variant_id, check_tsv_columns,
    read_tsv, safe_int, safe_str, zygosity_flags,
)

load_dotenv()

user = quote_plus(os.getenv("MONGO_ROOT_USERNAME", ""))
password = quote_plus(os.getenv("MONGO_ROOT_PASSWORD", ""))
database = os.getenv("MONGO_DATABASE", "wes_variants")
host = os.getenv("MONGO_HOST", "localhost")
port = os.getenv("MONGO_PORT", "27017")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)])
log = logging.getLogger(__name__)


# ── Builders ──────────────────────────────────────────────────────────────────

def build_variant_op(row: dict, variant_id: str, is_het: bool, is_hom: bool) -> UpdateOne:
    """
    First time a variant is seen: $setOnInsert writes the annotation.
    Every time: $inc bumps the cohort counters. Nothing is ever pushed onto the variant.
    """
    doc = build_variant_doc(row, variant_id)
    doc.pop("_id", None)
    return UpdateOne(
        {"_id": variant_id},
        {
            "$setOnInsert": doc,
            "$inc": {
                "cohort.sample_count": 1,
                "cohort.het_count": int(is_het),
                "cohort.hom_count": int(is_hom),
            },
        },
        upsert=True,
    )


def remove_sample(db, sample_id: str, batch_size: int = 5000) -> int:
    """
    Undo a previous ingest of `sample_id`: decrement the cohort counters of every variant it carried,
    delete its genotypes and sample document, and drop variants that are left with no carrier.
    """
    ops, n = [], 0
    cursor = db.genotypes.find({"sample_id": sample_id}, {"variant_id": 1, "zygosity": 1})
    for g in cursor:
        is_het, is_hom = zygosity_flags(g.get("zygosity"))
        ops.append(UpdateOne({"_id": g["variant_id"]}, {"$inc": {
            "cohort.sample_count": -1,
            "cohort.het_count": -int(is_het),
            "cohort.hom_count": -int(is_hom),
        }}))
        n += 1
        if len(ops) >= batch_size:
            db.variants.bulk_write(ops, ordered=False)
            ops = []
    if ops:
        db.variants.bulk_write(ops, ordered=False)
    db.genotypes.delete_many({"sample_id": sample_id})
    db.samples.delete_one({"_id": sample_id})
    removed = db.variants.delete_many({"cohort.sample_count": {"$lte": 0}}).deleted_count
    log.info(f"Removed previous data of '{sample_id}': {n:,} genotypes, {removed:,} variants left without carriers.")
    return n


# ── Main entry point ──────────────────────────────────────────────────────────

def ingest(
    tsv_path: Path,
    sample_id: str,
    mongo_uri: str,
    batch: str = None,
    dry_run: bool = False,
    force: bool = False,
    batch_size: int = 2000,
) -> None:

    log.info(f"Reading TSV: {tsv_path}")
    df = read_tsv(tsv_path)

    report = check_tsv_columns(df)
    if not report["ok"]:
        log.error(f"Missing required columns: {report['missing_required']}")
        sys.exit(1)
    log.info(f"Loaded {len(df):,} rows | {report['total_columns']} columns | sample: {sample_id}")
    records = df.to_dict("records")

    if dry_run:
        row = records[0]
        vid = build_variant_id(row)
        print(json.dumps({
            "variant":  build_variant_doc(row, vid),
            "genotype": build_genotype_doc(row, sample_id, vid),
        }, indent=2, default=str))
        return

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
    db = client[database]
    variants, genotypes, samples = db["variants"], db["genotypes"], db["samples"]
    genes, log_col = db["genes"], db["ingestion_log"]

    if genes.estimated_document_count() == 0:
        log.warning("The 'genes' collection is empty - run: python -m ingestion.load_genes --file <gene_hpo_omim.tsv>")

    # ── Guard against duplicate / half-finished ingestion ─────────────────────
    has_sample = samples.find_one({"_id": sample_id}, {"_id": 1}) is not None
    has_genos = genotypes.find_one({"sample_id": sample_id}, {"_id": 1}) is not None
    # an earlier attempt that crashed may have bumped cohort counters before failing
    unfinished = log_col.find_one({"sample_id": sample_id, "status": {"$in": ["running", "failed"]}}) is not None
    if (has_sample or has_genos or unfinished) and not force:
        if unfinished or (has_genos and not has_sample):
            log.warning(f"A previous ingest of '{sample_id}' did not finish. Re-run with --force, "
                        "then run: python -m ingestion.recompute_cohort")
        else:
            log.warning(f"Sample '{sample_id}' was already ingested. Use --force to re-ingest.")
        client.close()
        return
    if has_sample or has_genos:
        remove_sample(db, sample_id)
    if unfinished:
        log.warning("The previous attempt was incomplete - run 'python -m ingestion.recompute_cohort' after this ingest "
                    "so the cohort counters are exact.")

    started = datetime.now(timezone.utc)
    log_id = log_col.insert_one({
        "sample_id": sample_id, "file": str(tsv_path), "ingested_at": started, "status": "running",
    }).inserted_id

    try:
        # ── Parse + write in batches ──────────────────────────────────────────
        v_ops, g_docs = [], []
        seen = set()
        symbols, hgnc = set(), {}
        n_variants = skipped = duplicates = het_count = hom_count = 0

        def flush():
            nonlocal v_ops, g_docs
            if v_ops:
                variants.bulk_write(v_ops, ordered=False)
            if g_docs:
                genotypes.insert_many(g_docs, ordered=False)
            v_ops, g_docs = [], []

        for line_no, row in enumerate(records, start=2):          # line 1 is the header
            try:
                vid = build_variant_id(row)
                if vid in seen:
                    duplicates += 1
                    log.warning(f"Line {line_no}: duplicate variant {vid} in file - ignored")
                    continue
                gdoc = build_genotype_doc(row, sample_id, vid)
                is_het, is_hom = zygosity_flags(gdoc["zygosity"])
                v_ops.append(build_variant_op(row, vid, is_het, is_hom))
            except Exception as e:
                log.warning(f"Line {line_no} skipped - {e}")
                skipped += 1
                continue

            seen.add(vid)
            g_docs.append(gdoc)
            n_variants += 1
            het_count += int(is_het)
            hom_count += int(is_hom)

            sym = safe_str(row, "gene_symbol")
            if sym:
                symbols.add(sym)
                if sym not in hgnc:
                    h = safe_int(row, "gene_hgnc_id")
                    if h is not None:
                        hgnc[sym] = h

            if len(v_ops) >= batch_size:
                flush()
                if (n_variants // batch_size) % 10 == 0:
                    log.info(f"  ... {n_variants:,} variants written")
        flush()
        skipped += duplicates
        log.info(f"Variants written: {n_variants:,} | skipped: {skipped:,} (duplicates in file: {duplicates:,})")

        # ── Gene bookkeeping ─────────────────────────────────────────────────
        known_genes = set(genes.distinct("_id"))
        unknown = sorted(symbols - known_genes)
        if unknown:
            log.warning(f"{len(unknown):,} gene symbols in this file are not in 'genes' "
                        f"(e.g. {', '.join(unknown[:8])}). Their variants will have no HPO/OMIM data.")
        have_hgnc = set(genes.distinct("_id", {"gene.gene_hgnc_id": {"$exists": True}}))
        hgnc_ops = [UpdateOne({"_id": s}, {"$set": {"gene.gene_hgnc_id": h}})
                    for s, h in hgnc.items() if s in known_genes and s not in have_hgnc]
        if hgnc_ops:
            genes.bulk_write(hgnc_ops, ordered=False)

        # ── Sample document (written last) ───────────────────────────────────
        metadata = {"filename": tsv_path.name, "ingested_at": datetime.now(timezone.utc)}
        if batch:
            metadata["batch"] = batch
        samples.replace_one({"_id": sample_id}, {
            "_id": sample_id,
            "sample_id": sample_id,
            "metadata": metadata,
            "stats": {"total_variants": n_variants, "het_count": het_count,
                      "hom_count": hom_count, "skipped": skipped},
        }, upsert=True)

        log_col.update_one({"_id": log_id}, {"$set": {
            "status": "success", "variant_count": n_variants, "het_count": het_count,
            "hom_count": hom_count, "skipped": skipped,
            "finished_at": datetime.now(timezone.utc),
        }})
        # earlier failed/running attempts of this sample are history now
        log_col.update_many({"sample_id": sample_id, "status": {"$in": ["running", "failed"]}, "_id": {"$ne": log_id}},
                            {"$set": {"status": "superseded"}})
        log.info("Ingestion complete.")

    except Exception as e:
        log_col.update_one({"_id": log_id}, {"$set": {"status": "failed", "error": str(e)[:500]}})
        log.error(f"Ingestion FAILED: {e}")
        log.error(f"Clean up with:  python -m ingestion.ingest --file {tsv_path} --sample-id {sample_id} --force   "
                  "then:  python -m ingestion.recompute_cohort")
        raise
    finally:
        client.close()


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Ingest a genebe-annotated WES TSV into MongoDB wes_variants (schema v2)")
    parser.add_argument("--file",       required=True, help="Path to annotated TSV")
    parser.add_argument("--sample-id",  required=True, help="Unique sample identifier")
    parser.add_argument("--batch",      default=None,  help="Batch label (e.g. batch_01)")
    parser.add_argument("--mongo",      default=f"mongodb://{user}:{password}@{host}:{port}/", help="MongoDB URI")
    parser.add_argument("--batch-size", default=2000, type=int)
    parser.add_argument("--dry-run",    action="store_true", help="Parse first row and print documents - no DB writes")
    parser.add_argument("--force",      action="store_true", help="Re-ingest even if the sample already exists")
    args = parser.parse_args()

    ingest(
        tsv_path   = Path(args.file),
        sample_id  = args.sample_id,
        mongo_uri  = args.mongo,
        batch      = args.batch,
        dry_run    = args.dry_run,
        force      = args.force,
        batch_size = args.batch_size,
    )
