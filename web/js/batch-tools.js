'use strict';
/* Batch convert/copy/move for the gallery selection (Lane C T4).
 * nomacs-style flow: filter -> dry-run preview (old -> new + log) ->
 * run. No rename, no resize, destinations are never overwritten. */
function _batchPanel() {
    let panel = document.getElementById('batchPanel');
    if (panel) return panel;
    panel = document.createElement('div');
    panel.id = 'batchPanel';
    panel.style.cssText = 'position:fixed;left:50%;top:12%;transform:translateX(-50%);' +
        'z-index:60;display:none;width:min(680px,94vw);background:rgba(12,9,16,.96);' +
        'color:#eee;border:1px solid rgba(255,159,243,.45);border-radius:14px;' +
        'padding:14px;font:13px system-ui';
    panel.innerHTML =
        '<h3 style="margin:0 0 10px">Batch convert / copy / move</h3>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">' +
        '<select id="batchProfile" aria-label="Profile">' +
        '<option value="jpeg-web">Convert to JPEG (web)</option>' +
        '<option value="jpeg-high">Convert to JPEG (high)</option>' +
        '<option value="png-lossless">Convert to PNG</option>' +
        '<option value="webp">Convert to WebP</option>' +
        '<option value="jpeg-auto">JPEG + auto adjust</option>' +
        '<option value="jpeg-normalize">JPEG + normalize</option>' +
        '<option value="png-grayscale">PNG grayscale</option>' +
        '<option value="webp-sharpen">WebP + sharpen</option>' +
        '<option value="copy">Copy as-is</option>' +
        '<option value="move">Move as-is</option></select>' +
        '<input id="batchDest" type="text" value="batch-out" ' +
        'aria-label="Destination folder (inside library)" ' +
        'title="Folder inside the library">' +
        '<input id="batchFilterExt" type="text" placeholder="ext filter e.g. png,jxl" ' +
        'aria-label="Extension filter">' +
        '<input id="batchFilterName" type="text" placeholder="name contains" ' +
        'aria-label="Name filter"></div>' +
        '<p id="batchCount" style="margin:8px 0"></p>' +
        '<pre id="batchLog" style="max-height:240px;overflow:auto;' +
        'background:rgba(0,0,0,.5);border-radius:8px;padding:8px;' +
        'white-space:pre-wrap"></pre>' +
        '<div style="display:flex;gap:8px;justify-content:flex-end">' +
        '<button type="button" id="batchPreviewBtn">Dry-run preview</button>' +
        '<button type="button" id="batchRunBtn" disabled>Run</button>' +
        '<button type="button" id="batchCloseBtn">Close</button></div>';
    document.body.appendChild(panel);
    const run = dry => _batchCall(dry);
    document.getElementById('batchPreviewBtn')
        .addEventListener('click', () => run(true));
    document.getElementById('batchRunBtn')
        .addEventListener('click', () => run(false));
    document.getElementById('batchCloseBtn').addEventListener('click', () => {
        panel.style.display = 'none';
    });
    ['batchProfile', 'batchDest', 'batchFilterExt', 'batchFilterName']
        .forEach(id => document.getElementById(id)
            .addEventListener('change', () => {
                document.getElementById('batchRunBtn').disabled = true;
            }));
    return panel;
}
function _batchSelection() {
    if (typeof gallerySelected === 'undefined') return [];
    return [...gallerySelected.values()].filter(Boolean);
}
async function _batchCall(dryRun) {
    const exts = document.getElementById('batchFilterExt').value
        .split(',').map(s => s.trim()).filter(Boolean);
    const filters = {};
    if (exts.length) filters.extensions = exts;
    const name = document.getElementById('batchFilterName').value.trim();
    if (name) filters.name_contains = name;
    const r = await fetch('/api/gallery/batch', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            filepaths: _batchSelection(),
            dest_dir: document.getElementById('batchDest').value,
            profile: document.getElementById('batchProfile').value,
            filters, dry_run: dryRun }) });
    const d = await r.json().catch(() => ({}));
    const log = document.getElementById('batchLog');
    if (!r.ok) { log.textContent = 'error: ' + (d.error || r.status); return; }
    log.textContent = (d.log || []).join('\n') +
        `\n— ${d.dry_run ? 'would process' : 'done'} ${d.done}, ` +
        `skipped ${d.skipped}, failed ${d.failed}`;
    document.getElementById('batchRunBtn').disabled = !dryRun;
}
function openBatchPanel() {
    const panel = _batchPanel();
    const n = _batchSelection().length;
    document.getElementById('batchCount').textContent =
        n + ' selected image(s). Existing destinations are skipped, never overwritten.';
    document.getElementById('batchLog').textContent = '';
    document.getElementById('batchRunBtn').disabled = true;
    panel.style.display = 'block';
}
(function _batchButton() {
    const bar = document.getElementById('gallerySelectBar');
    if (!bar || document.getElementById('batchOpenBtn')) return;
    const btn = document.createElement('button');
    btn.id = 'batchOpenBtn'; btn.type = 'button';
    btn.className = 'action-btn'; btn.textContent = 'Batch…';
    btn.title = 'Batch convert / copy / move selected';
    btn.addEventListener('click', openBatchPanel);
    bar.appendChild(btn);
})();
