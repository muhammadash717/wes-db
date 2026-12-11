"""
Rebuild variants.cohort.{sample_count, het_count, hom_count} from the genotypes collection.

Normal ingestion keeps these counters up to date with $inc, so you do NOT need this after every batch.
Run it for repair: after deleting/re-ingesting samples, an interrupted ingest, or manual edits.

    python -m ingestion.recompute_cohort

cohort.frequency is no longer stored; it is computed at query time as sample_count / total samples.
"""
import os
from urllib.parse import quote_plus

from dotenv import load_dotenv
from pymongo import MongoClient

MERGE = {"$merge": {
    "into": "variants", "on": "_id",
    "whenMatched": [{"$set": {"cohort": "$$new.cohort"}}],
    "whenNotMatched": "discard",
}}


def main():
    load_dotenv()
    user = quote_plus(os.getenv("MONGO_ROOT_USERNAME", ""))
    pw = quote_plus(os.getenv("MONGO_ROOT_PASSWORD", ""))
    host = os.getenv("MONGO_HOST", "localhost")
    port = os.getenv("MONGO_PORT", "27017")
    db = MongoClient(f"mongodb://{user}:{pw}@{host}:{port}/")[os.getenv("MONGO_DATABASE", "wes_variants")]

    # 1) counts for every variant that has at least one carrier
    db.genotypes.aggregate([
        {"$group": {
            "_id": "$variant_id",
            "sample_count": {"$sum": 1},
            # same rule as ingest.py: hetero* = het (incl. heteroplasmic), homo*/hemi* = hom
            "het_count": {"$sum": {"$cond": [{"$regexMatch": {
                "input": {"$ifNull": ["$zygosity", ""]}, "regex": "hetero", "options": "i"}}, 1, 0]}},
            "hom_count": {"$sum": {"$cond": [{"$regexMatch": {
                "input": {"$ifNull": ["$zygosity", ""]}, "regex": "homo|hemi", "options": "i"}}, 1, 0]}},
        }},
        {"$project": {"cohort": {
            "sample_count": "$sample_count", "het_count": "$het_count", "hom_count": "$hom_count"}}},
        MERGE,
    ], allowDiskUse=True)

    # 2) variants that still say sample_count > 0 but no longer have any carrier
    db.variants.aggregate([
        {"$match": {"cohort.sample_count": {"$gt": 0}}},
        {"$lookup": {"from": "genotypes", "localField": "_id", "foreignField": "variant_id",
                     "pipeline": [{"$limit": 1}, {"$project": {"_id": 1}}], "as": "g"}},
        {"$match": {"g": {"$size": 0}}},
        {"$project": {"cohort": {"sample_count": {"$literal": 0},
                                 "het_count": {"$literal": 0}, "hom_count": {"$literal": 0}}}},
        MERGE,
    ], allowDiskUse=True)

    total = db.samples.estimated_document_count()
    print(f"Cohort counters rebuilt for {db.variants.estimated_document_count()} variants, {total} samples.")


if __name__ == "__main__":
    main()
