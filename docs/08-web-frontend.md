# 8. The web application

A browser interface for people who do not want to write queries: a dashboard, variant search, and a per-sample view with
sortable, filterable tables and TSV export. It is a Flask application in `flask_frontend/`.

## 8.1 Starting it and signing in

```bash
cd flask_frontend
python3 app.py                                  # development: http://127.0.0.1:5000
gunicorn -w 2 -b 127.0.0.1:5000 app:app         # production style
```

`python3 app.py` listens on **all network interfaces** (port 5000); `gunicorn -b 127.0.0.1:5000` listens on this machine only, which is what you want behind a reverse proxy. (Permanent service: [chapter 2](02-installation.md).) Accounts are created on the server, there is no self-registration:

```bash
python3 flask_frontend/create_user.py create    # username, password (twice), role
python3 flask_frontend/create_user.py list
```

`create_user.py` re-launches itself with `sudo`, so it asks for the server password first.
Passwords are stored as bcrypt hashes in the `users` collection. A login lasts 8 hours.

Every page except `/login` requires a login.

## 8.2 Dashboard

The start page (`/`). Top row: number of variants, samples, pathogenic / likely pathogenic variants, novel variants and
singletons (variants found in only one sample).

Below are six charts:

| Chart | Shows |
|---|---|
| Top genes (all variants) | the 10 genes with the most variants |
| Top genes (P/LP) | the 10 genes with the most pathogenic / likely pathogenic variants |
| Top genes (indels) | the 10 genes with the most insertions / deletions (ref and alt of different length) |
| ACMG classification | how many variants per class |
| Consequence (effect) | the 8 most frequent consequences |
| Cohort frequency | variants binned by the share of samples that carry them: < 1%, 1-5%, 5-10%, 10-50%, > 50% |

The chart data is calculated by one function (`get_dashboard_charts`) and **cached for 10 minutes** in the memory of the
web process. It is recalculated early when the number of samples or variants changes (e.g. after an ingest). With several
gunicorn workers each one has its own cache, so a freshly ingested sample may show up in the numbers a few minutes
apart on different page loads. The first load after a restart is slower (the indel chart scans all variants).

The charts need the browser to download Chart.js and Bootstrap from a CDN; on a computer without internet access they
will be empty (see 8.7).

## 8.3 Variant search

Menu: **Variant Search**. Four tabs, one search at a time:

| Tab | Fields | Notes |
|---|---|---|
| Gene / ACMG | gene symbol, ACMG class (dropdown) | gene alone, class alone, or both. The gene symbol is **case-sensitive** (`PROK2`, not `prok2`) |
| Variant / HGVS | HGVS (`c.232G>T` or `p.Gly78*`), optional gene | must start with `c.` or `p.` |
| Phenotype / Disease | OMIM disease text **or** HPO term text | substring, case-insensitive. Returns *all* variants in the genes that match (not only the causative ones). Fill in one of the two |
| Genomic Region / dbSNP | chromosome, position or range, ref, alt, rsID | `rsID` alone; or chromosome + position + ref + alt for an exact variant; or chromosome + position (`71774498`) or range (`71774497-71774499`) |

Chromosome choices are 1-22, X and Y. The ACMG dropdown values are `Pathogenic`, `Likely Pathogenic`, `VUS`,
`Likely Benign`, `Benign`; **if your data calls the middle class `Uncertain Significance`, "VUS" finds nothing**: check the
distinct values with `db.variants.distinct("acmg.acmg_classification")` ([10](10-troubleshooting.md)).

After a search two tables appear:

1. **Variants**, one row per variant with annotation, gene / HPO / OMIM data, cohort counts, and **all carrier samples**.
2. **Carrier samples summary**, how many of the found variants each sample carries.

The whole result set is sent to the browser; very broad searches (a whole big gene, a common phenotype word) can return
many thousands of rows and take a while.

## 8.4 Samples and the sample page

**Samples** lists every ingested sample with batch, ingestion date and statistics; **View Variants** opens the sample page.

The sample page has four buttons:

| Button | Shows |
|---|---|
| **Rare Pathogenic** (default) | Pathogenic / Likely Pathogenic and rare (rule: [7.5](07-rest-api.md#75-the-rare-filter-max_af)) |
| **Priority Score > 20** | variants with `priority_score` above 20 |
| **Unique Variants** | variants that no other sample has |
| **All Variants** | everything the sample carries (~38,000 rows; takes longer). Only this sample's genotype is shown, not the other carriers |

Rows are sorted by priority score, highest first. In the filtered views the other carriers of each variant are listed too.

## 8.5 Working with the tables

All tables have the same tools:

| Tool | How |
|---|---|
| Sort | click a column header |
| Search one column | type in the box under the header |
| Global search | the search box at the top right of the table |
| Show / hide columns | **Columns** menu (checkboxes) |
| Resize a column | drag the right edge of the header |
| Expand a long cell | click it (cells with a "click to expand" cue are clipped) |
| Paging | 100 rows per page by default; the rows-per-page menu is at the bottom left, the page buttons at the bottom right |
| Mark rows | the dropdown in the first column: **Primary**, **Secondary** or **Attached** |
| **Show Selected** | toggle: only the marked rows |
| **P/LP Variants** | shortcut that searches `Pathogenic` in the ACMG column (also matches "Likely Pathogenic") |
| **Reset Filters** | clears all searches |
| **Export TSV** | downloads the **marked** rows (Primary first, then Secondary, then Attached), in the order shown |

Column order is alphabetical because the server returns the fields as JSON objects with sorted keys.

**Marking and exporting.** Mark the variants you want in a report (e.g. one Primary, three Secondary, the rest
Attached), press **Export TSV** and open the file in Excel. The export uses readable column names instead of database
field names ("Variant ID", "Gene", "HGVS c.", "ACMG Classification", "gnomAD Exomes AF", "Cohort Frequency",
"Carrier Samples", "Priority Score", ...), with the marking in a `Selection` column.

## 8.6 Routes (for developers)

| Route | Method | Purpose |
|---|---|---|
| `/login`, `/logout` | GET, POST | authentication |
| `/` | GET | dashboard page |
| `/api/dashboard/charts` | GET | chart data (JSON, cached) |
| `/search` | GET | search page |
| `/api/search` | POST | body `{"mode": "gene_acmg" \| "hgvs" \| "phenotype" \| "genomic", "data": {...}}` -> `{"variants": [...], "sample_summary": [...]}` |
| `/samples`, `/samples/<id>` | GET | pages |
| `/api/samples/<id>/variants?filter=rare_pathogenic\|priority_20\|unique\|all` | GET | table data for the sample page |
| `/api/export/tsv` | POST | turns the posted rows into a TSV download |

These `/api/...` routes belong to the web app and need a login session; they are different from the public REST API in
[chapter 7](07-rest-api.md) (which has no login but is read-only).

## 8.7 Security notes

* Set a long random `FLASK_SECRET_KEY` in `.env`. If it is not set, a **built-in default** is used, which anyone who read the source could use
  to forge a login cookie.
* Do not set `FLASK_DEBUG=1` on a server. Debug mode exposes an interactive console that allows code execution.
* The `role` stored with a user (`analyst`, `admin`, ...) is saved in the session but **not used to restrict anything yet**: every
  logged-in user can see all data.
* Use HTTPS in front of the app (reverse proxy such as nginx or Caddy). Login cookies are marked `HttpOnly` and `SameSite=Lax`, but
  not `Secure`; add `SESSION_COOKIE_SECURE = True` once the site is served over HTTPS.
* The pages load Bootstrap, jQuery, DataTables, Chart.js and Font Awesome from public CDNs. For an offline or
  restricted network, download those files into `static/` and change the `<script>` / `<link>` tags in `templates/base.html`.
* More: [9.7 Security checklist](09-operations.md#97-security-checklist).
