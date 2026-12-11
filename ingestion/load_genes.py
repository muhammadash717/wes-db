#!/usr/bin/env python3
"""
ingestion/load_genes.py - Load the gene / HPO / OMIM reference TSV into the `genes` collection.

Expected columns (tab separated):
  gene_symbol  NCBI_gene  OMIM_gene  OMIM_IDs  OMIM  Diseases_description  HPO_IDs  HPO_Terms  Gene_description

One document per gene symbol (_id = gene_symbol). Safe to re-run: existing genes are updated in place,
and gene.gene_hgnc_id (backfilled by ingest.py from the sample TSVs) is preserved.

Usage:
    python -m ingestion.load_genes --file gene_hpo_omim.tsv
    python -m ingestion.load_genes --file gene_hpo_omim.tsv --dry-run
"""

import os
import sys
import json
import logging
import argparse
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from pymongo import MongoClient, UpdateOne

from ingestion.parsers import build_gene_doc, read_tsv

load_dotenv()

user = quote_plus(os.getenv("MONGO_ROOT_USERNAME", ""))
password = quote_plus(os.getenv("MONGO_ROOT_PASSWORD", ""))
database = os.getenv("MONGO_DATABASE", "wes_variants")
host = os.getenv("MONGO_HOST", "localhost")
port = os.getenv("MONGO_PORT", "27017")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    handlers=[logging.StreamHandler(sys.stdout)])
log = logging.getLogger(__name__)

GENE_SUBFIELDS = ("NCBI_gene", "Gene_description")      # gene.gene_hgnc_id is owned by ingest.py
TOP_LEVEL = ("OMIM", "hpo", "disease")


def build_update(doc: dict) -> dict:
    """$set the fields present, $unset the ones that are absent in this version of the TSV."""
    to_set, to_unset = {}, {}
    gene = doc.get("gene", {})
    for k in GENE_SUBFIELDS:
        (to_set if k in gene else to_unset)[f"gene.{k}"] = gene.get(k, "")
    if "gene_hgnc_id" in gene:
        to_set["gene.gene_hgnc_id"] = gene["gene_hgnc_id"]
    for k in TOP_LEVEL:
        (to_set if k in doc else to_unset)[k] = doc.get(k, "")
    update = {"$set": to_set}
    if to_unset:
        update["$unset"] = to_unset
    return update


def load(path: Path, mongo_uri: str, batch_size: int = 2000, dry_run: bool = False) -> None:
    df = read_tsv(path)
    if "gene_symbol" not in df.columns:
        log.error("Column 'gene_symbol' not found. Columns present: " + ", ".join(df.columns))
        sys.exit(1)
    log.info(f"Read {len(df):,} rows from {path.name}")

    updates, no_symbol, duplicates = {}, 0, 0
    for row in df.to_dict("records"):
        built = build_gene_doc(row)
        if built is None:
            no_symbol += 1
            continue
        symbol, doc = built
        if symbol in updates:
            duplicates += 1                      # the last row for a symbol wins
        updates[symbol] = doc
    log.info(f"{len(updates):,} genes | rows without symbol: {no_symbol:,} | duplicate symbols: {duplicates:,}")

    if dry_run:
        symbol, doc = next(iter(updates.items()))
        print(json.dumps({"_id": symbol, **doc}, indent=2, default=str))
        return

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
    genes = client[database]["genes"]
    ops = []
    for symbol, doc in updates.items():
        ops.append(UpdateOne({"_id": symbol}, build_update(doc), upsert=True))
        if len(ops) >= batch_size:
            genes.bulk_write(ops, ordered=False)
            ops = []
    if ops:
        genes.bulk_write(ops, ordered=False)
    log.info(f"Done. 'genes' now holds {genes.estimated_document_count():,} documents.")
    client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Load the gene/HPO/OMIM TSV into the genes collection")
    parser.add_argument("--file", required=True, help="Path to gene/HPO/OMIM TSV")
    parser.add_argument("--mongo", default=f"mongodb://{user}:{password}@{host}:{port}/", help="MongoDB URI")
    parser.add_argument("--batch-size", default=2000, type=int)
    parser.add_argument("--dry-run", action="store_true", help="Parse and print the first gene, no DB writes")
    args = parser.parse_args()
    load(Path(args.file), args.mongo, args.batch_size, args.dry_run)
