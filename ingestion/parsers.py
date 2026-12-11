"""
parsers.py - Field-level parsing for the genebe-annotated sample TSVs and the gene/HPO/OMIM TSV (schema v2).

No DB dependency, so it can be imported by tests, notebooks and other loaders.

Rules (see supplementary/schema_v2.md):
  * null / NaN / empty leaves are omitted instead of stored
  * numbers are stored as numbers (pos is an int, miscellaneous values are typed)
  * gene-level text (description, HPO, OMIM, disease) never goes into variant documents;
    it lives once per gene in the `genes` collection
"""
import math
import re
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd


# ─────────────────────────────── Column mappings ───────────────────────────────

# Required columns - ingest FAILS if any is missing
REQUIRED_COLS = {"chr", "pos", "ref", "alt", "genotype", "zygosity", "priority_score"}

SCORE_COLS: List[str] = ["alphamissense_prediction", "alphamissense_score",
                         "apogee2_prediction", "apogee2_score",
                         "bayesdelnoaf_prediction", "bayesdelnoaf_score",
                         "dbscsnv_ada_prediction", "dbscsnv_ada_score",
                         "mitotip_prediction", "mitotip_score",
                         "phylop100way_prediction", "phylop100way_score",
                         "revel_prediction", "revel_score",
                         "spliceai_max_prediction", "spliceai_max_score"]

POP_COLS: List[str] = ["gnomad_exomes_af", "gnomad_genomes_af",
                       "gnomad_mito_heteroplasmic", "gnomad_mito_homoplasmic"]

MISC_COLS: List[str] = [
    "acmg_by_gene", "allele_count_reference_population", "computational_prediction_selected",
    "computational_score_selected", "computational_source_selected", "custom_annotations",
    "frequency_reference_population", "gnomad_exomes_ac", "gnomad_exomes_homalt",
    "gnomad_genomes_ac", "gnomad_genomes_homalt", "hom_count_reference_population",
    "pathogenicity_classification_combined", "phenotype_combined", "splice_prediction_selected",
    "splice_score_selected", "splice_source_selected", "aa_alt", "aa_end", "aa_length", "aa_ref",
    "aa_start", "biotype", "canonical", "cdna_end", "cdna_length", "cdna_start", "cds_end",
    "cds_length", "cds_start", "exon_count", "exon_rank", "exon_rank_end", "feature",
    "intron_rank", "intron_rank_end", "mane_plus", "protein_coding", "protein_id", "strand",
    "transcript", "transcript_support_level",
]

# Gene-level columns that are present in the sample TSVs but are NOT stored on variants any more
GENE_LEVEL_COLS = {"NCBI_gene", "OMIM_gene", "OMIM_IDs", "OMIM", "Diseases_description",
                   "HPO_IDs", "HPO_Terms", "Gene_description"}


# ────────────────────────────── Primitive helpers ──────────────────────────────

_MISSING_STR = {"", "None", "nan", "NaN", "NA", "null"}
_INT_RE = re.compile(r"^-?\d+$")
_NUM_RE = re.compile(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$")
_INT64_MAX = 2 ** 63 - 1


def _is_missing(v: Any) -> bool:
    """True for None, NaN and the usual 'empty' strings."""
    if v is None:
        return True
    if isinstance(v, float) and math.isnan(v):
        return True
    return str(v).strip() in _MISSING_STR


def safe_str(row: Dict, col: str) -> Optional[str]:
    v = row.get(col)
    return str(v).strip() if not _is_missing(v) else None


def safe_float(row: Dict, col: str) -> Optional[float]:
    v = row.get(col)
    if _is_missing(v):
        return None
    try:
        f = float(v)
    except (ValueError, TypeError):
        return None
    return f if math.isfinite(f) else None


def safe_int(row: Dict, col: str) -> Optional[int]:
    v = row.get(col)
    if _is_missing(v):
        return None
    try:
        return int(float(v))
    except (ValueError, TypeError, OverflowError):
        return None


def parse_delimited_field(raw: Any, sep: str) -> List[str]:
    """Split HPO IDs, ACMG criteria, ... into a clean list (empty list when missing)."""
    if _is_missing(raw):
        return []
    return [item.strip() for item in str(raw).split(sep) if item.strip()]


def coerce_scalar(v: Any) -> Any:
    """'1.0' -> 1.0, '129' -> 129, 'True' -> True, 'NaN' -> None, anything else stays a string."""
    if _is_missing(v):
        return None
    s = str(v).strip()
    if s in ("[]", "{}"):
        return None
    if s in ("True", "False"):
        return s == "True"
    if _INT_RE.match(s):
        i = int(s)
        return i if abs(i) <= _INT64_MAX else s
    if _NUM_RE.match(s):
        f = float(s)
        return f if math.isfinite(f) else None
    return s


def prune(obj: Any) -> Any:
    """Recursively drop None / NaN / inf / empty dicts / empty lists."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            v = prune(v)
            if v is None or v == {} or v == []:
                continue
            out[k] = v
        return out
    if isinstance(obj, list):
        return [x for x in (prune(i) for i in obj) if x is not None]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def zygosity_flags(zygosity: Any) -> Tuple[bool, bool]:
    """(is_het, is_hom). hemizygous / homoplasmic count as hom, heteroplasmic as het."""
    z = str(zygosity or "").lower()
    return ("hetero" in z, "homo" in z or "hemi" in z)


# ───────────────────────────────── Variant id ──────────────────────────────────

def normalize_chr(chrom: Any) -> str:
    """chr1 -> 1, chrx -> X, chrM -> M"""
    return str(chrom).strip().upper().replace("CHR", "")


def build_variant_id(row: Dict) -> str:
    """Canonical key chrom:pos:ref:alt (chrom without 'chr', upper case)."""
    chrom, ref, alt = safe_str(row, "chr"), safe_str(row, "ref"), safe_str(row, "alt")
    pos = safe_int(row, "pos")
    if not chrom or not ref or not alt or pos is None:
        raise ValueError("missing chr / pos / ref / alt")
    return f"{normalize_chr(chrom)}:{pos}:{ref.upper()}:{alt.upper()}"


# ──────────────────────────── Sub-document builders ────────────────────────────

def build_acmg(row: Dict) -> Dict:
    return prune({
        "acmg_score":          safe_int(row, "acmg_score"),
        "acmg_classification": safe_str(row, "acmg_classification"),
        "acmg_criteria":       parse_delimited_field(row.get("acmg_criteria"), ","),
    })


def build_scores(row: Dict) -> Dict:
    return prune({c: (safe_float(row, c) if c.endswith("_score") else safe_str(row, c))
                  for c in SCORE_COLS})


def build_clinvar(row: Dict) -> Dict:
    return prune({
        "clinvar_disease":             safe_str(row, "clinvar_disease"),
        "clinvar_classification":      safe_str(row, "clinvar_classification"),
        "clinvar_review_status":       safe_str(row, "clinvar_review_status"),
        "clinvar_submissions_summary": safe_str(row, "clinvar_submissions_summary"),
    })


def build_pop_freq(row: Dict) -> Dict:
    return prune({c: (safe_float(row, c) if c.endswith("_af") else safe_int(row, c))
                  for c in POP_COLS})


def build_miscellaneous(row: Dict) -> Dict:
    return prune({c: coerce_scalar(row.get(c)) for c in MISC_COLS})


def is_novel(row: Dict) -> bool:
    """Not in gnomAD (either set), dbSNP or ClinVar."""
    return (safe_float(row, "gnomad_exomes_af") is None
            and safe_float(row, "gnomad_genomes_af") is None
            and safe_str(row, "dbsnp") is None
            and safe_str(row, "clinvar_classification") is None)


# ─────────────────────────── Document builders (v2) ────────────────────────────

def build_variant_doc(row: Dict, variant_id: str) -> Dict:
    """
    Write-once variant annotation (no gene-level text, no cohort block).
    ingest.py adds the cohort counters with $inc.
    """
    doc = {
        "_id":          variant_id,
        "chr":          normalize_chr(row["chr"]),
        "pos":          safe_int(row, "pos"),
        "ref":          safe_str(row, "ref").upper(),
        "alt":          safe_str(row, "alt").upper(),
        "gene_symbol":  safe_str(row, "gene_symbol"),
        "hgvs_c":       safe_str(row, "hgvs_c"),
        "hgvs_p":       safe_str(row, "hgvs_p"),
        "dbsnp":        safe_str(row, "dbsnp"),
        "effect":       safe_str(row, "effect"),
        "mane_select":  safe_str(row, "mane_select"),
    }
    doc = {k: v for k, v in doc.items() if v is not None}

    # always present (may be empty) so queries like "acmg.acmg_classification" never need $exists
    doc["acmg"] = build_acmg(row)
    doc["scores"] = build_scores(row)
    doc["clinvar"] = build_clinvar(row)
    doc["pop_freq"] = build_pop_freq(row)

    misc = build_miscellaneous(row)
    if misc:
        doc["miscellaneous"] = misc
    if is_novel(row):
        doc["novel"] = True          # stored only when true -> tiny partial index
    return doc


def build_genotype_doc(row: Dict, sample_id: str, variant_id: str) -> Dict:
    """One sample x variant document, with the fields sample queries filter on copied from the variant."""
    priority = safe_int(row, "priority_score")
    if priority is None:
        raise ValueError("missing or non-numeric priority_score")
    doc = {
        "sample_id":         sample_id,
        "variant_id":        variant_id,
        "genotype":          safe_str(row, "genotype"),
        "zygosity":          safe_str(row, "zygosity") or "unknown",
        "priority_score":    priority,
        "Matched_HPO_Count": safe_int(row, "Matched_HPO_Count"),
        "Matched_HPO_Terms": parse_delimited_field(row.get("Matched_HPO_Terms"), ";"),
        "Matched_HPO_Ratio": safe_float(row, "Matched_HPO_Ratio"),
        # denormalized from the variant
        "gene_symbol":       safe_str(row, "gene_symbol"),
        "acmg_class":        safe_str(row, "acmg_classification"),
        "gnomad_exomes_af":  safe_float(row, "gnomad_exomes_af"),
        "gnomad_genomes_af": safe_float(row, "gnomad_genomes_af"),
    }
    return {k: v for k, v in doc.items() if v is not None and v != []}


def build_gene_doc(row: Dict) -> Optional[Tuple[str, Dict]]:
    """
    One row of the gene/HPO/OMIM TSV -> (gene_symbol, document without _id).
    Returns None when the row has no gene_symbol.
    Same field paths the variants used to carry, so joined results look unchanged.
    """
    symbol = safe_str(row, "gene_symbol")
    if not symbol:
        return None
    doc = {
        "gene": prune({
            "gene_hgnc_id":     safe_int(row, "gene_hgnc_id"),   # not in the gene TSV; backfilled by ingest.py
            "NCBI_gene":        safe_int(row, "NCBI_gene"),
            "Gene_description": safe_str(row, "Gene_description"),
        }),
        "OMIM": parse_delimited_field(row.get("OMIM"), "|"),
        "hpo": prune({
            "HPO_IDs":   parse_delimited_field(row.get("HPO_IDs"), ";"),
            "HPO_Terms": parse_delimited_field(row.get("HPO_Terms"), ";"),
        }),
        "disease": prune({
            "OMIM_gene":            safe_int(row, "OMIM_gene"),
            "OMIM_IDs":             parse_delimited_field(row.get("OMIM_IDs"), ";"),
            "Diseases_description": parse_delimited_field(row.get("Diseases_description"), "|"),
        }),
    }
    return symbol, {k: v for k, v in doc.items() if v not in ({}, [], None)}


# ── TSV validation helper (used by validate_tsv.py and ingest.py) ──────────────

def read_tsv(path) -> pd.DataFrame:
    """Read a TSV as strings, strip header whitespace and drop unnamed/blank columns."""
    df = pd.read_csv(path, sep="\t", dtype=str, keep_default_na=False,
                     na_values=["", "NA", "nan", "NaN", "None"])
    df.columns = [str(c).strip() if pd.notna(c) else f"unnamed_{i}" for i, c in enumerate(df.columns)]
    drop = df.columns.str.match(r"^(unnamed_|Unnamed:)")
    return df.loc[:, ~drop]


def check_tsv_columns(df: pd.DataFrame) -> Dict:
    """Report of present / missing columns."""
    present = set(df.columns)
    return {
        "total_columns":    len(present),
        "total_rows":       len(df),
        "ok":               all(c in present for c in REQUIRED_COLS),
        "missing_required": sorted(c for c in REQUIRED_COLS if c not in present),
        "score_cols_found": sum(1 for c in SCORE_COLS if c in present),
        "pop_cols_found":   sum(1 for c in POP_COLS if c in present),
    }
