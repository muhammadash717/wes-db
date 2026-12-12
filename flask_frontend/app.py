import os
import csv
import io
from datetime import timedelta
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify, Response
from flask_bcrypt import Bcrypt
from bson import json_util
import json
import db_queries as dbq

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "genmongodb_secret_key_2026")

app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=8) # Auto-logout after 8 hours
app.config['SESSION_COOKIE_HTTPONLY'] = True                  # Prevent XSS script session stealing
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'                # CSRF protection setting

bcrypt = Bcrypt(app)
users_col = dbq.db["users"]  # Users collection in MongoDB

# -------------------------------------------------------------------
# Auth & Helpers
# -------------------------------------------------------------------

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'logged_in' not in session:
            flash("Please sign in to access this page.", "warning")
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def parse_json(data):
    """Convert PyMongo BSON/ObjectId structures to JSON serializable objects."""
    return json.loads(json_util.dumps(data))


# -------------------------------------------------------------------
# Authentication Routes
# -------------------------------------------------------------------

@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('logged_in'):
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')

        # Query user from MongoDB
        user = users_col.find_one({"username": username})

        # Verify existence and password hash
        if user and bcrypt.check_password_hash(user['password'], password):
            session.clear() # Clear any existing stale session data
            session.permanent = True
            session['logged_in'] = True
            session['user'] = user['username']
            session['role'] = user.get('role', 'analyst')
            
            flash(f"Welcome back, {user['username']}!", "success")
            return redirect(url_for('dashboard'))
        else:
            # Generic error message to prevent account enumeration attacks
            flash('Invalid username or password.', 'danger')

    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash("You have been logged out safely.", "info")
    return redirect(url_for('login'))


# -------------------------------------------------------------------
# 1. Dashboard
# -------------------------------------------------------------------

@app.route('/')
@login_required
def dashboard():
    # Summary Metrics
    stats = {
        "total_variants": dbq.get_db_variants(),
        "total_samples": dbq.get_db_samples(),
        "pathogenic": dbq.get_db_pathogenic(),
        "novel": dbq.get_db_novel(),
        "singletons": dbq.get_db_singletons(),
    }
    return render_template('dashboard.html', stats=stats)

@app.route('/api/dashboard/charts')
@login_required
def dashboard_charts():
    """Chart data for the dashboard (aggregated in db_queries.get_dashboard_charts, cached for a few minutes)."""
    return jsonify(parse_json(dbq.get_dashboard_charts()))


# -------------------------------------------------------------------
# 2. Variant Search Page
# -------------------------------------------------------------------

@app.route('/search')
@login_required
def search():
    return render_template('search.html')

@app.route('/api/search', methods=['POST'])
@login_required
def api_search():
    mode = request.json.get('mode')
    data = request.json.get('data', {})
    results = []

    try:
        # Tab 1: Gene / ACMG
        if mode == 'gene_acmg':
            gene = data.get('gene', '').strip()
            acmg = data.get('acmg', '').strip() or None
            if gene:
                results = dbq.by_gene(gene, acmg)
            elif acmg:
                results = dbq.by_acmg(acmg)

        # Tab 2: Variant / HGVS
        elif mode == 'hgvs':
            hgvs = data.get('hgvs', '').strip()
            gene = data.get('gene', '').strip() or None
            if hgvs:
                results = dbq.by_hgvs(hgvs, gene)

        # Tab 3: Phenotype / Disease
        elif mode == 'phenotype':
            omim = data.get('omim', '').strip()
            hpo = data.get('hpo', '').strip()
            if omim:
                results = dbq.by_omim(omim)
            elif hpo:
                results = dbq.by_hpo(hpo)

        # Tab 4: Genomic Region / dbSNP
        elif mode == 'genomic':
            chr_val = data.get('chr', '').strip()
            pos_val = data.get('pos', '').strip()
            ref = data.get('ref', '').strip()
            alt = data.get('alt', '').strip()
            rsid = data.get('rsid', '').strip()

            if rsid:
                results = dbq.by_dbsnp(rsid)
            elif chr_val and pos_val and ref and alt:
                results = dbq.by_ref_alt(chr_val, int(pos_val), ref, alt)
            elif chr_val and pos_val:
                if '-' in pos_val:
                    start, end = map(int, pos_val.split('-'))
                    results = dbq.by_position(chr_val, start, end)
                else:
                    results = dbq.by_position(chr_val, int(pos_val))

        # carriers now live in the genotypes collection: re-create cohort.samples for the table + carrier summary
        dbq.attach_carriers(results)

    except Exception as e:
        return jsonify({"error": str(e)}), 400

    parsed_results = parse_json(results)

    # Compute breakdown of carrier samples across the returned variants
    sample_counts = {}
    for v in parsed_results:
        for s in v.get('cohort', {}).get('samples', []):
            s_id = s.get('_id')
            if s_id:
                sample_counts[s_id] = sample_counts.get(s_id, 0) + 1

    sample_summary = [{"sample_id": k, "variant_count": v} for k, v in sample_counts.items()]

    return jsonify({
        "variants": parsed_results,
        "sample_summary": sample_summary
    })


# -------------------------------------------------------------------
# 3. Samples Index Page
# -------------------------------------------------------------------

@app.route('/samples')
@login_required
def samples():
    samples_list = parse_json(dbq.list_db_samples())
    return render_template('samples.html', samples=samples_list)

@app.route('/samples/<sample_id>')
@login_required
def sample_detail(sample_id):
    info = parse_json(dbq.sample_info(sample_id))
    if not info:
        flash("Sample ID not found.", "warning")
        return redirect(url_for('samples'))
    return render_template('sample_detail.html', sample_id=sample_id, info=info)

@app.route('/api/samples/<sample_id>/variants')
@login_required
def sample_variants_api(sample_id):
    filter_type = request.args.get('filter', 'rare_pathogenic')
    
    if filter_type == 'rare_pathogenic':
        results = dbq.get_sample_rare_pathogenic(sample_id)
    elif filter_type == 'priority_20':
        results = dbq.get_sample_priority_20(sample_id)
    elif filter_type == 'unique':
        results = dbq.get_sample_unique_variants(sample_id)
    elif filter_type == 'all':
        results = dbq.get_sample_all_variants(sample_id)
    else:
        results = []

    # The filtered views are small, so show every carrier of each variant (cohort.samples).
    # 'all' can be ~40K variants: skip it there. Each row still has `sample` (this sample's genotype).
    if filter_type != 'all':
        dbq.attach_carriers(results)

    return jsonify(parse_json(results))


# -------------------------------------------------------------------
# TSV Export API
# -------------------------------------------------------------------

@app.route('/api/export/tsv', methods=['POST'])
@login_required
def export_tsv_api():
    payload = request.json
    data = payload.get('data', [])
    filename = payload.get('filename', 'export.tsv')

    if not data:
        return Response("No data to export", status=400)

    def flat(obj, prefix=""):
        # Nested dicts -> "a.b" columns; lists -> "x | y | z" in one cell
        out = {}
        for k, v in obj.items():
            key = f"{prefix}{k}"
            if isinstance(v, dict):
                out.update(flat(v, key + "."))
            elif isinstance(v, list):
                out[key] = " | ".join(
                    json.dumps(x) if isinstance(x, (dict, list)) else str(x) for x in v)
            else:
                out[key] = "" if v is None else str(v)
        return out

    flattened = [flat(row) for row in data]

    # Keep column order as first seen (not alphabetical)
    all_keys = []
    for item in flattened:
        for k in item:
            if k not in all_keys:
                all_keys.append(k)

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=all_keys, delimiter='\t', lineterminator='\n')
    writer.writeheader()
    writer.writerows(flattened)

    safe_name = "".join(c for c in filename if c.isalnum() or c in "._-") or "export.tsv"
    return Response(
        output.getvalue(),
        mimetype="text/tab-separated-values",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'}
    )


if __name__ == '__main__':
    # The Werkzeug debugger allows remote code execution: enable it only for local development (FLASK_DEBUG=1)
    app.run(host='0.0.0.0', port=5000, debug=os.getenv('FLASK_DEBUG') == '1')