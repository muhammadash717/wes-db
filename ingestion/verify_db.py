#!/usr/bin/env python3
"""
ingestion/verify_db.py - Consistency checks after a (re)load. Exits non-zero if a check fails.

    python -m ingestion.verify_db

Checks
  1. every collection has data
  2. genotypes count == sum of samples.stats.total_variants
  3. genotypes count == sum of variants.cohort.sample_count
  4. every genotype's sample exists in `samples` (and vice versa)
  5. a random sample of genotypes all point at existing variants
  6. share of variant gene symbols that have a `genes` document (warning only)
  7. every sample has a successful ingestion_log entry
"""
import os
import sys
from urllib.parse import quote_plus

from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv()


def main() -> int:
    user = quote_plus(os.getenv("MONGO_ROOT_USERNAME", ""))
    pw = quote_plus(os.getenv("MONGO_ROOT_PASSWORD", ""))
    host = os.getenv("MONGO_HOST", "localhost")
    port = os.getenv("MONGO_PORT", "27017")
    db = MongoClient(f"mongodb://{user}:{pw}@{host}:{port}/")[os.getenv("MONGO_DATABASE", "wes_variants")]

    results = []

    def check(name, ok, detail="", warn_only=False):
        status = "PASS" if ok else ("WARN" if warn_only else "FAIL")
        results.append(status)
        print(f"[{status}] {name}" + (f"  - {detail}" if detail else ""))

    n_var = db.variants.estimated_document_count()
    n_geno = db.genotypes.estimated_document_count()
    n_samp = db.samples.estimated_document_count()
    n_gene = db.genes.estimated_document_count()
    print(f"variants={n_var:,}  genotypes={n_geno:,}  samples={n_samp:,}  genes={n_gene:,}\n")

    check("collections are populated", all([n_var, n_geno, n_samp, n_gene]))

    stat_sum = next(db.samples.aggregate([{"$group": {"_id": None, "n": {"$sum": "$stats.total_variants"}}}]), {}).get("n", 0)
    exact_geno = db.genotypes.count_documents({})
    check("genotypes == sum(samples.stats.total_variants)", exact_geno == stat_sum, f"{exact_geno:,} vs {stat_sum:,}")

    cohort_sum = next(db.variants.aggregate([{"$group": {"_id": None, "n": {"$sum": "$cohort.sample_count"}}}]), {}).get("n", 0)
    check("genotypes == sum(variants.cohort.sample_count)", exact_geno == cohort_sum,
          f"{exact_geno:,} vs {cohort_sum:,}" + ("" if exact_geno == cohort_sum else "  -> run: python -m ingestion.recompute_cohort"))

    geno_samples = set(db.genotypes.distinct("sample_id"))
    sample_ids = set(db.samples.distinct("_id"))
    check("genotype sample_ids == samples", geno_samples == sample_ids,
          f"only in genotypes: {sorted(geno_samples - sample_ids)[:5]}  only in samples: {sorted(sample_ids - geno_samples)[:5]}")

    orphans = next(db.genotypes.aggregate([
        {"$sample": {"size": 2000}},
        {"$lookup": {"from": "variants", "localField": "variant_id", "foreignField": "_id", "as": "v"}},
        {"$match": {"v": {"$size": 0}}},
        {"$count": "n"},
    ]), {}).get("n", 0)
    check("random 2000 genotypes all have a variant", orphans == 0, f"{orphans} orphans")

    symbols = {s for s in db.variants.distinct("gene_symbol") if s}
    known = set(db.genes.distinct("_id"))
    missing = sorted(symbols - known)
    share = 1 - len(missing) / len(symbols) if symbols else 1
    check("variant gene symbols found in genes", share >= 0.95,
          f"{share:.1%} matched; unmatched e.g. {missing[:8]}", warn_only=True)

    logged = set(db.ingestion_log.distinct("sample_id", {"status": "success"}))
    check("every sample has a successful ingestion_log entry", sample_ids <= logged,
          f"missing: {sorted(sample_ids - logged)[:5]}")
    stuck = db.ingestion_log.count_documents({"status": {"$in": ["running", "failed"]}})
    check("no running/failed ingestion_log entries", stuck == 0, f"{stuck} found", warn_only=True)

    print(f"\n{results.count('PASS')} passed, {results.count('WARN')} warnings, {results.count('FAIL')} failed")
    return 1 if "FAIL" in results else 0


if __name__ == "__main__":
    sys.exit(main())
