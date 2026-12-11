#!/usr/bin/env python3
"""
ingestion/validate_tsv.py - Sanity-check a genebe-annotated sample TSV before ingestion.

Checks:
  - all required columns are present
  - zygosity / genotype values look sensible
  - chr / pos / ref / alt can be turned into a variant id (pos numeric)
  - priority_score is numeric on every row (rows without it are skipped by ingest)
  - no duplicate chr:pos:ref:alt rows within the file

Usage:
    python -m ingestion.validate_tsv path/to/sample.tsv
"""

import argparse
import sys
from pathlib import Path

import pandas as pd

from ingestion.parsers import build_variant_id, check_tsv_columns, read_tsv

VALID_ZYGOSITY = {"heterozygous", "homozygous", "hemizygous", "homoplasmic", "heteroplasmic"}
VALID_GENOTYPES = {"0/1", "0|1", "1/1", "1|1", "1/0", "1|0"}


def validate(tsv_path: Path) -> bool:
    print(f"\nValidating: {tsv_path.name}")
    print("-" * 50)

    df = read_tsv(tsv_path)
    issues, warnings = [], []

    # 1. Required columns
    report = check_tsv_columns(df)
    for k, v in report.items():
        print(f"{k} : {v}")
    if not report["ok"]:
        issues.append(f"Missing required columns: {report['missing_required']}")
        _print_result(issues, warnings)
        return False

    # 2. Zygosity values
    bad_zyg = df[~df["zygosity"].fillna("").str.lower().isin(VALID_ZYGOSITY)]["zygosity"].unique()
    if len(bad_zyg):
        warnings.append(f"Unexpected zygosity values: {list(bad_zyg)}")

    # 3. Genotype format
    bad_gt = df[~df["genotype"].isin(VALID_GENOTYPES)]["genotype"].unique()
    if len(bad_gt):
        warnings.append(f"Unexpected genotype values: {list(bad_gt)}")

    # 4. pos numeric
    non_numeric = df[pd.to_numeric(df["pos"], errors="coerce").isna()]
    if len(non_numeric):
        issues.append(f"{len(non_numeric)} rows with non-numeric pos")

    # 5. priority_score numeric (ingest skips rows without it)
    bad_prio = pd.to_numeric(df["priority_score"], errors="coerce").isna().sum()
    if bad_prio:
        warnings.append(f"{bad_prio} rows have a missing/non-numeric priority_score and will be skipped")

    # 6. Variant ids + duplicates within this file
    ids, unusable = [], []
    for line_no, rec in enumerate(df.to_dict("records"), start=2):
        try:
            ids.append(build_variant_id(rec))
        except Exception:
            unusable.append(line_no)
    if unusable:
        warnings.append(f"{len(unusable)} rows cannot form a variant id and will be skipped "
                        f"(file lines: {unusable[:10]}{' ...' if len(unusable) > 10 else ''})")
    ids = pd.Series(ids, dtype=str)
    dup_count = int(ids.duplicated().sum())
    if dup_count:
        examples = ids[ids.duplicated(keep=False)].unique()[:10]
        warnings.append(f"{dup_count} duplicate variant IDs within this file (only the first is ingested), "
                        f"e.g. {' - '.join(map(str, examples))}")

    _print_result(issues, warnings)
    return not issues


def _print_result(issues, warnings) -> None:
    print("")
    for w in warnings:
        print(f"  !  {w}")
    for e in issues:
        print(f"  x  {e}")
    if issues:
        print("\n  Result: FAILED - fix issues before ingesting.\n")
    else:
        print("  OK  All checks passed." + (" (with warnings above)" if warnings else ""))
        print("")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Validate a genebe-annotated TSV before ingestion")
    parser.add_argument("file", help="Path to TSV file")
    args = parser.parse_args()
    sys.exit(0 if validate(Path(args.file)) else 1)
