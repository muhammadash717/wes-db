function getNestedValue(obj, path) {
    return path.split('.').reduce((prev, curr) => (prev && prev[curr] !== undefined) ? prev[curr] : '', obj);
}

// -------------------------------------------------------------------
// Value helpers
// -------------------------------------------------------------------

function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => (
        { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
}

// {"$date": "..."} / {"$oid": "..."} (from bson json_util) -> plain value
function unwrapBson(v) {
    const wrappers = ['$date', '$oid', '$numberLong', '$numberInt', '$numberDouble', '$numberDecimal'];
    while (v && typeof v === 'object' && !Array.isArray(v)) {
        const ks = Object.keys(v);
        if (ks.length === 1 && wrappers.includes(ks[0])) v = v[ks[0]];
        else break;
    }
    return v;
}

function isComplex(v) {
    v = unwrapBson(v);
    return v !== null && typeof v === 'object';
}

// Render any value (scalar / array / nested object) as safe HTML for a table cell
function renderValue(val) {
    val = unwrapBson(val);
    if (val === null || val === undefined || val === '') return '-';

    if (Array.isArray(val)) {
        if (val.length === 0) return '-';
        return val.map(v => `<div class="cell-list-item">${renderValue(v)}</div>`).join('');
    }

    if (typeof val === 'object') {
        const entries = Object.entries(val);
        if (entries.length === 0) return '-';
        return entries.map(([k, v]) => {
            const key = `<strong>${escapeHtml(k)}:</strong>`;
            return isComplex(v)
                ? `<div class="kv">${key}<div class="kv-nested">${renderValue(v)}</div></div>`
                : `<div class="kv">${key} <span>${renderValue(v)}</span></div>`;
        }).join('');
    }

    return escapeHtml(val);
}

// Show a "click to expand" cue only on cells whose content is actually clipped
function markOverflow(wrapper) {
    wrapper.find('.cell-content').each(function () {
        const $el = $(this);
        $el.toggleClass('is-overflowing', !$el.hasClass('expanded') && this.scrollHeight > this.clientHeight + 2);
    });
}

// -------------------------------------------------------------------
// TSV export: user-friendly columns instead of the database structure
// -------------------------------------------------------------------

function prettyKey(k) {
    if (k === '_id') return 'ID';
    return String(k).replace(/_/g, ' ').trim().replace(/\b[a-z]/g, c => c.toUpperCase());
}

// Any value -> a single readable cell of text (lists joined with " | ")
function toText(v) {
    v = unwrapBson(v);
    if (v === null || v === undefined) return '';
    if (Array.isArray(v)) return v.map(toText).filter(s => s !== '').join(' | ');
    if (typeof v === 'object') {
        return Object.entries(v).map(([k, x]) => `${prettyKey(k)}: ${toText(x)}`).join('; ');
    }
    return String(v);
}

// Generic rows (samples index, carrier summary, ...): flatten nested objects into
// readable columns such as "Stats: Total Variants"
function flattenForExport(obj, prefix = '') {
    const out = {};
    Object.entries(obj).forEach(([k, v]) => {
        if (k === 'Actions' || k === '_selected_label') return;
        v = unwrapBson(v);
        const key = prefix + prettyKey(k);
        if (v && typeof v === 'object' && !Array.isArray(v)) {
            Object.assign(out, flattenForExport(v, key + ': '));
        } else {
            out[key] = toText(v);
        }
    });
    return out;
}

function isVariantRow(row) {
    // null fields are not stored any more, so don't rely on gene_symbol / hgvs being present
    return row && ('chr' in row && 'pos' in row && 'ref' in row);
}

function carriers(row) {
    // cohort.samples = every carrier (searches, filtered sample views); `sample` = this sample's genotype
    // (sample views, incl. 'All Variants' where the full carrier list is not loaded)
    const s = getNestedValue(row, 'cohort.samples') || row.sample;
    if (!s) return [];
    return Array.isArray(s) ? s : [s];
}

// [column title, extractor]
const VARIANT_EXPORT_COLUMNS = [
    ['Variant ID',              r => r._id],
    ['Chr',                     r => r.chr],
    ['Pos',                     r => r.pos],
    ['Ref',                     r => r.ref],
    ['Alt',                     r => r.alt],
    ['Gene',                    r => r.gene_symbol],
    ['HGVS c.',                 r => r.hgvs_c],
    ['HGVS p.',                 r => r.hgvs_p],
    ['dbSNP',                   r => r.dbsnp],
    ['Effect',                  r => r.effect],
    ['MANE Select',             r => r.mane_select],
    ['ACMG Classification',     r => getNestedValue(r, 'acmg.acmg_classification')],
    ['ACMG Score',              r => getNestedValue(r, 'acmg.acmg_score')],
    ['ACMG Criteria',           r => getNestedValue(r, 'acmg.acmg_criteria')],
    ['ClinVar Classification',  r => getNestedValue(r, 'clinvar.clinvar_classification')],
    ['ClinVar Disease',         r => getNestedValue(r, 'clinvar.clinvar_disease')],
    ['ClinVar Review Status',   r => getNestedValue(r, 'clinvar.clinvar_review_status')],
    ['gnomAD Exomes AF',        r => getNestedValue(r, 'pop_freq.gnomad_exomes_af')],
    ['gnomAD Genomes AF',       r => getNestedValue(r, 'pop_freq.gnomad_genomes_af')],
    ['OMIM Phenotypes',         r => r.OMIM],
    ['OMIM IDs',                r => getNestedValue(r, 'disease.OMIM_IDs')],
    ['HPO Terms',               r => getNestedValue(r, 'hpo.HPO_Terms')],
    ['REVEL',                   r => getNestedValue(r, 'scores.revel_score')],
    ['AlphaMissense',           r => getNestedValue(r, 'scores.alphamissense_score')],
    ['BayesDel noAF',           r => getNestedValue(r, 'scores.bayesdelnoaf_score')],
    ['SpliceAI Max',            r => getNestedValue(r, 'scores.spliceai_max_score')],
    ['PhyloP 100way',           r => getNestedValue(r, 'scores.phylop100way_score')],
    ['Cohort Sample Count',     r => getNestedValue(r, 'cohort.sample_count')],
    ['Cohort Het Count',        r => getNestedValue(r, 'cohort.het_count')],
    ['Cohort Hom Count',        r => getNestedValue(r, 'cohort.hom_count')],
    ['Cohort Frequency',        r => getNestedValue(r, 'cohort.frequency')],
    ['Carrier Samples',         r => carriers(r).map(s => s._id + (s.zygosity ? ` (${s.zygosity})` : ''))],
    ['Priority Score',          r => carriers(r).map(s => s.priority_score)],
    ['Matched HPO Terms',       r => carriers(r).map(s => toText(s.Matched_HPO_Terms))]
];

function variantExportRow(row) {
    const out = {};
    VARIANT_EXPORT_COLUMNS.forEach(([title, get]) => { out[title] = toText(get(row)); });
    return out;
}

function buildExportRow(row, label) {
    const base = isVariantRow(row) ? variantExportRow(row) : flattenForExport(row);
    return Object.assign({ 'Selection': label || '' }, base);
}

// -------------------------------------------------------------------
// Interactive table
// -------------------------------------------------------------------

function createInteractiveTable(containerSelector, dataArray, exportFilename = 'export.tsv') {
    const wrapper = $(containerSelector);

    // Re-creating a table in the same container: drop old handlers and the old
    // row filter so they don't pile up or affect other tables.
    wrapper.off('.tbl');
    const oldFilter = wrapper.data('rowFilterFn');
    if (oldFilter) {
        $.fn.dataTable.ext.search = $.fn.dataTable.ext.search.filter(f => f !== oldFilter);
        wrapper.removeData('rowFilterFn');
    }
    wrapper.empty();

    if (!dataArray || dataArray.length === 0) {
        wrapper.html('<div class="alert alert-info shadow-sm">No records found.</div>');
        return;
    }

    const tableId = 'tbl_' + Math.random().toString(36).substr(2, 9);

    // Dynamic Column Detection
    let allKeys = new Set();
    dataArray.forEach(row => {
        Object.keys(row).forEach(k => {
            if (k !== '_selected_label') allKeys.add(k);
        });
    });
    const columnsConfig = Array.from(allKeys).map(key => ({ title: key, key: key }));

    // Column widths: one source of truth, forced onto the header, body and cloned
    // scroll-header tables by a single stylesheet (see applyColumnWidths).
    const MIN_COL_W = 60;
    const LABEL_W = 140;
    const scope = `#${tableId}_wrapper`;
    const colWidths = [LABEL_W].concat(columnsConfig.map(c => {
        const first = dataArray.find(r => r[c.key] !== null && r[c.key] !== undefined);
        let w = Math.max(120, c.title.length * 9 + 44);
        if (first && isComplex(first[c.key])) w = Math.max(w, 260);
        if (c.key === 'Actions') w = 170;
        return Math.min(w, 380);
    }));
    // Few columns: stretch them to fill the container
    const avail = wrapper.width();
    const used = colWidths.reduce((a, b) => a + b, 0);
    if (avail > used && used > LABEL_W) {
        const f = (avail - LABEL_W - 20) / (used - LABEL_W);
        for (let i = 1; i < colWidths.length; i++) colWidths[i] = Math.floor(colWidths[i] * f);
    }
    let dt = null;

    // 1. Control Bar
    let controlsHtml = `
        <div class="d-flex flex-wrap justify-content-between align-items-center mb-3 gap-2">
            <div class="btn-group btn-group-sm">
                <button class="btn btn-outline-dark btn-preset-selected"><i class="fa-solid fa-check-double me-1"></i>Show Selected</button>
                <button class="btn btn-outline-primary btn-preset-plp"><i class="fa-solid fa-biohazard me-1"></i>P/LP Variants</button>
                <button class="btn btn-outline-secondary btn-preset-reset"><i class="fa-solid fa-rotate-left me-1"></i>Reset Filters</button>
            </div>
            <div class="d-flex align-items-center gap-3">
                <div class="badge bg-primary text-wrap fs-6 px-3 py-2 shadow-sm">
                    <span class="selected-rows-count fw-bold">0</span> Selected
                </div>
                <button class="btn btn-sm btn-success btn-export-tsv"><i class="fa-solid fa-file-export me-1"></i>Export TSV</button>
                <div class="dropdown">
                    <button class="btn btn-sm btn-outline-secondary dropdown-toggle" type="button" data-bs-toggle="dropdown">
                        <i class="fa-solid fa-columns me-1"></i>Columns
                    </button>
                    <ul class="dropdown-menu dropdown-menu-end p-2 col-toggle-menu" style="max-height: 250px; overflow-y: auto;">
                    </ul>
                </div>
            </div>
        </div>
    `;

    // 2. Table Markup (each search box carries its DataTables column index)
    let tableHtml = `
        <div class="table-responsive">
            <table id="${tableId}" class="table table-hover table-bordered table-striped align-middle w-100 display nowrap">
                <thead class="table-dark">
                    <tr>
                        <th class="tc0 no-resize">Label</th>
                        ${columnsConfig.map((c, i) => `<th class="tc${i + 1}">${escapeHtml(c.title)}<div class="resize-handle" data-col="${i + 1}"></div></th>`).join('')}
                    </tr>
                    <tr class="column-search-row bg-secondary">
                        <th class="tc0"></th>
                        ${columnsConfig.map((c, i) => `<th class="tc${i + 1}"><input type="text" class="form-control form-control-sm col-search" data-col="${i + 1}" placeholder="Search..."></th>`).join('')}
                    </tr>
                </thead>
                <tbody></tbody>
            </table>
        </div>
    `;

    wrapper.html(controlsHtml + tableHtml);

    const $style = $('<style></style>').appendTo(wrapper);
    function applyColumnWidths() {
        let total = 0, css = '';
        colWidths.forEach((w, i) => {
            if (!dt || dt.column(i).visible()) total += w;
            css += `${scope} .tc${i}{width:${w}px!important;min-width:${w}px!important;max-width:${w}px!important}`;
        });
        css += `${scope} .dataTables_scrollHeadInner,${scope} .dataTables_scrollHeadInner table,` +
               `${scope} .dataTables_scrollBody table{width:${total}px!important;table-layout:fixed!important}`;
        $style.text(css);
    }
    applyColumnWidths();

    // Populate Column Toggles
    const toggleMenu = wrapper.find('.col-toggle-menu');
    columnsConfig.forEach((col, idx) => {
        toggleMenu.append(`
            <li>
                <label class="dropdown-item small">
                    <input type="checkbox" class="col-toggle-chk" data-col="${idx + 1}" checked> ${escapeHtml(col.title)}
                </label>
            </li>
        `);
    });

    // Populate Rows
    const tableBody = wrapper.find('tbody');
    dataArray.forEach((row, rowIdx) => {
        row._selected_label = "";
        let rowHtml = `<tr data-row-index="${rowIdx}">
            <td class="tc0">
                <select class="form-select form-select-sm row-label-select">
                    <option value="">None</option>
                    <option value="Primary">Primary</option>
                    <option value="Secondary">Secondary</option>
                    <option value="Attached">Attached</option>
                </select>
            </td>`;

        columnsConfig.forEach((col, ci) => {
            const val = row[col.key];
            // 'Actions' holds trusted HTML built by the page (e.g. a button); everything else is escaped
            const cellBody = col.key === 'Actions' ? (val || '') : renderValue(val);
            const cls = isComplex(val) ? 'cell-content complex' : 'cell-content';
            rowHtml += `<td class="tc${ci + 1}"><div class="${cls}">${cellBody}</div></td>`;
        });
        rowHtml += `</tr>`;
        tableBody.append(rowHtml);
    });

    // Per-table row filter for "Show Selected" (only applies to THIS table)
    let showSelectedOnly = false;
    const rowFilter = function(settings, data, dataIndex) {
        if (!showSelectedOnly || settings.nTable.id !== tableId) return true;
        return !!dataArray[dataIndex]._selected_label;
    };
    $.fn.dataTable.ext.search.push(rowFilter);
    wrapper.data('rowFilterFn', rowFilter);

    // Initialize DataTable
    dt = $(`#${tableId}`).DataTable({
        autoWidth: false,
        pageLength: 100,
        scrollY: "550px",
        scrollX: true,
        scrollCollapse: true,
        dom: '<"d-flex justify-content-between align-items-center mb-2"if>rt<"d-flex justify-content-between align-items-center mt-2"lp>',
        orderCellsTop: true,
        language: { info: "Showing _START_ to _END_ of _TOTAL_ rows" },
        drawCallback: function() { markOverflow(wrapper); }
    });

    // Column resizing (drag the right edge of a header)
    wrapper.find('.resize-handle').on('click', e => e.stopPropagation()); // a drag must not trigger sorting
    wrapper.on('mousedown.tbl', '.resize-handle', function(e) {
        e.preventDefault();
        e.stopPropagation();
        const col = parseInt($(this).data('col'));
        const startX = e.pageX;
        const startW = colWidths[col];
        const $handle = $(this).addClass('resizing');
        $('body').addClass('col-resizing');

        function onMove(ev) {
            colWidths[col] = Math.max(MIN_COL_W, startW + (ev.pageX - startX));
            applyColumnWidths();
        }
        function onUp() {
            $handle.removeClass('resizing');
            $('body').removeClass('col-resizing');
            $(document).off('mousemove.colresize mouseup.colresize');
            dt.columns.adjust();
            markOverflow(wrapper);
        }
        $(document).on('mousemove.colresize', onMove).on('mouseup.colresize', onUp);
    });

    // Click a clipped cell to expand it / collapse it again
    wrapper.on('click.tbl', '.cell-content.is-overflowing, .cell-content.expanded', function() {
        if (window.getSelection && window.getSelection().toString()) return; // user is selecting text
        $(this).toggleClass('expanded');
        markOverflow(wrapper);
    });

    // Selection Counting
    wrapper.on('change.tbl', '.row-label-select', function() {
        const idx = $(this).closest('tr').data('row-index');
        dataArray[idx]._selected_label = $(this).val();

        const count = dataArray.filter(r => r._selected_label).length;
        wrapper.find('.selected-rows-count').text(count);
        if (showSelectedOnly) dt.draw(false);
    });

    // Per-column Search Boxes.
    // With scrollX, DataTables moves the real header into its own scroll container and
    // keeps a hidden, re-created clone beside the body, so handlers must be delegated
    // from the wrapper (not bound to inputs found via the table id).
    let searchTimer = null;
    const pendingSearch = {};
    wrapper.on('input.tbl change.tbl', '.col-search', function() {
        pendingSearch[$(this).data('col')] = this.value;
        clearTimeout(searchTimer);
        searchTimer = setTimeout(function() {
            Object.keys(pendingSearch).forEach(c => {
                dt.column(parseInt(c)).search(pendingSearch[c]);
                delete pendingSearch[c];
            });
            dt.draw();
        }, 200);
    });

    // Column Show/Hide Checkboxes
    wrapper.find('.col-toggle-chk').on('change', function() {
        const colIdx = parseInt($(this).data('col'));
        dt.column(colIdx).visible(this.checked);
        applyColumnWidths();
        dt.columns.adjust();
        markOverflow(wrapper);
    });

    // Presets
    wrapper.find('.btn-preset-reset').on('click', function() {
        showSelectedOnly = false;
        wrapper.find('.btn-preset-selected').removeClass('active');
        wrapper.find('.col-search, .dataTables_filter input').val('');
        dt.search('').columns().search('').draw();
    });

    wrapper.find('.btn-preset-selected').on('click', function() {
        showSelectedOnly = !showSelectedOnly;
        $(this).toggleClass('active', showSelectedOnly);
        dt.draw();
    });

    wrapper.find('.btn-preset-plp').on('click', function() {
        // Filter on the ACMG column itself so "Pathogenic" predictions in score columns don't match
        const acmgIdx = columnsConfig.findIndex(c => c.key === 'acmg' || c.key.startsWith('acmg'));
        if (acmgIdx >= 0) {
            const col = acmgIdx + 1;
            wrapper.find(`.col-search[data-col="${col}"]`).val('Pathogenic');
            dt.column(col).search('Pathogenic').draw();
        } else {
            dt.search('Pathogenic').draw();
        }
    });

    // TSV Export: the rows marked Primary / Secondary / Attached
    wrapper.find('.btn-export-tsv').on('click', function() {
        const $btn = $(this);
        const rank = { Primary: 0, Secondary: 1, Attached: 2 };

        // All row indexes in the table's current sort order, ignoring filters
        const orderedIdx = dt.rows({ order: 'applied', search: 'none' }).indexes().toArray();
        let picked = orderedIdx.filter(i => dataArray[i]._selected_label);

        if (picked.length) {
            // Group by label (Primary, Secondary, Attached), keeping table order inside each group
            picked = picked
                .map((i, pos) => ({ i, pos }))
                .sort((a, b) => (rank[dataArray[a.i]._selected_label] - rank[dataArray[b.i]._selected_label]) || (a.pos - b.pos))
                .map(x => x.i);
        } else {
            const filtered = dt.rows({ order: 'applied', search: 'applied' }).indexes().toArray();
            if (!filtered.length) { alert('There are no rows to export.'); return; }
            if (!confirm(`No rows are marked Primary / Secondary / Attached.\n\nExport all ${filtered.length} rows currently shown instead?`)) return;
            picked = filtered;
        }

        const exportData = picked.map(i => buildExportRow(dataArray[i], dataArray[i]._selected_label));

        $btn.prop('disabled', true);
        fetch('/api/export/tsv', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify({ data: exportData, filename: exportFilename })
        })
        .then(resp => {
            if (!resp.ok) throw new Error('Server returned ' + resp.status);
            return resp.blob();
        })
        .then(blob => {
            const url = window.URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.download = exportFilename;
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);
        })
        .catch(err => alert('Export failed: ' + err.message))
        .finally(() => $btn.prop('disabled', false));
    });
}