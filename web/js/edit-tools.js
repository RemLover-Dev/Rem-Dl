'use strict';
/* Crop + annotation editor (Lane C T3). Hand-rolled vector ops over an
 * overlay canvas aligned to the viewer stage; ops/crop stay in
 * original-image pixels (pixel-exact readout), undo/redo snapshot the
 * op list, export is a server-side flattened save-as copy — the
 * original is only overwritten after an explicit confirm. Aspect
 * presets follow Gwenview's ratio-constrained crop model. */
const _edit = { on: false, tool: 'crop', crop: null, ops: [],
                undo: [], redo: [], drag: null, natW: 0, natH: 0 };
const _EDIT_ASPECTS = { free: null, '1:1': [1, 1], '4:3': [4, 3],
    '3:4': [3, 4], '3:2': [3, 2], '2:3': [2, 3], '16:9': [16, 9],
    '9:16': [9, 16], original: 'original' };

function _editStage() {
    const canvas = document.getElementById('galleryViewerCanvas');
    if (canvas && canvas.offsetParent !== null &&
        canvas.getBoundingClientRect().width > 10) return canvas;
    return document.getElementById('galleryViewerImg');
}
function _editCurrent() {
    try {
        const img = galleryState.images[viewerIndex];
        return img && img.filepath ? img : null;
    } catch (e) { return null; }
}
function _editSnapshot() {
    _edit.undo.push(JSON.stringify({ crop: _edit.crop, ops: _edit.ops }));
    if (_edit.undo.length > 100) _edit.undo.shift();
    _edit.redo.length = 0;
}
function _editRestore(json) {
    const s = JSON.parse(json);
    _edit.crop = s.crop; _edit.ops = s.ops; _editDraw();
}
function editUndo() {
    if (!_edit.undo.length) return;
    _edit.redo.push(JSON.stringify({ crop: _edit.crop, ops: _edit.ops }));
    _editRestore(_edit.undo.pop());
}
function editRedo() {
    if (!_edit.redo.length) return;
    _edit.undo.push(JSON.stringify({ crop: _edit.crop, ops: _edit.ops }));
    _editRestore(_edit.redo.pop());
}
function _editEls() {
    let bar = document.getElementById('editBar');
    if (bar) return bar;
    bar = document.createElement('div');
    bar.id = 'editBar';
    bar.style.cssText = 'position:absolute;left:50%;transform:translateX(-50%);' +
        'top:56px;z-index:40;display:none;gap:6px;align-items:center;flex-wrap:wrap;' +
        'justify-content:center;max-width:96vw;background:rgba(10,8,14,.88);' +
        'color:#eee;border:1px solid rgba(255,159,243,.45);border-radius:12px;' +
        'padding:8px 10px;font:12px system-ui';
    const tools = ['crop', 'arrow', 'rect', 'ellipse', 'line', 'freehand', 'text'];
    bar.innerHTML =
        tools.map(t => `<button type="button" data-edit-tool="${t}">${t}</button>`).join('') +
        '<select id="editAspect" aria-label="Crop aspect">' +
        Object.keys(_EDIT_ASPECTS).map(a => `<option>${a}</option>`).join('') +
        '</select>' +
        '<input id="editColor" type="color" value="#ff3355" aria-label="Color">' +
        '<input id="editWidth" type="number" min="1" max="64" value="4" ' +
        'style="width:52px" aria-label="Stroke width">' +
        '<input id="editText" type="text" placeholder="text" maxlength="200">' +
        '<span id="editReadout" aria-live="polite"></span>' +
        '<button type="button" id="editUndoBtn">Undo</button>' +
        '<button type="button" id="editRedoBtn">Redo</button>' +
        '<button type="button" id="editClearBtn">Clear</button>' +
        '<label><input id="editOverwrite" type="checkbox"> overwrite original</label>' +
        '<button type="button" id="editExportBtn">Export copy</button>' +
        '<button type="button" id="editCloseBtn">Close</button>';
    document.getElementById('galleryViewer').appendChild(bar);
    const cv = document.createElement('canvas');
    cv.id = 'editCanvas';
    cv.style.cssText = 'position:absolute;z-index:35;display:none;' +
        'cursor:crosshair;touch-action:none';
    document.getElementById('galleryViewer').appendChild(cv);
    bar.querySelectorAll('[data-edit-tool]').forEach(b =>
        b.addEventListener('click', () => { _edit.tool = b.dataset.editTool; _editDraw(); }));
    document.getElementById('editUndoBtn').addEventListener('click', editUndo);
    document.getElementById('editRedoBtn').addEventListener('click', editRedo);
    document.getElementById('editClearBtn').addEventListener('click', () => {
        _editSnapshot(); _edit.crop = null; _edit.ops = []; _editDraw();
    });
    document.getElementById('editCloseBtn').addEventListener('click', toggleEditTools);
    document.getElementById('editExportBtn').addEventListener('click', editExport);
    document.getElementById('editAspect').addEventListener('change', _editDraw);
    cv.addEventListener('pointerdown', _editDown);
    cv.addEventListener('pointermove', _editMove);
    cv.addEventListener('pointerup', _editUp);
    return bar;
}
function _editLayout() {
    const stage = _editStage(), cv = document.getElementById('editCanvas');
    if (!stage || !cv) return null;
    const r = stage.getBoundingClientRect();
    const vr = document.getElementById('galleryViewer').getBoundingClientRect();
    cv.style.left = (r.left - vr.left) + 'px';
    cv.style.top = (r.top - vr.top) + 'px';
    cv.style.width = r.width + 'px'; cv.style.height = r.height + 'px';
    cv.width = Math.max(1, Math.round(r.width));
    cv.height = Math.max(1, Math.round(r.height));
    return r;
}
function _editToNatural(e) {
    const cv = document.getElementById('editCanvas');
    const r = cv.getBoundingClientRect();
    return { x: Math.round((e.clientX - r.left) / r.width * _edit.natW),
             y: Math.round((e.clientY - r.top) / r.height * _edit.natH) };
}
function _editApplyAspect(crop) {
    const key = document.getElementById('editAspect').value;
    let ratio = _EDIT_ASPECTS[key];
    if (ratio === 'original') ratio = [_edit.natW, _edit.natH];
    if (!ratio) return crop;
    const [aw, ah] = ratio;
    if (crop.w * ah > crop.h * aw) crop.w = Math.max(1, Math.floor(crop.h * aw / ah));
    else crop.h = Math.max(1, Math.floor(crop.w * ah / aw));
    return crop;
}
function _editRect(a, b) {
    return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y),
             w: Math.max(1, Math.abs(b.x - a.x)),
             h: Math.max(1, Math.abs(b.y - a.y)) };
}
function _editDown(e) {
    const p = _editToNatural(e);
    const color = document.getElementById('editColor').value;
    const width = Math.max(1, Math.min(64,
        Number(document.getElementById('editWidth').value) || 4));
    _editSnapshot();
    if (_edit.tool === 'text') {
        const text = document.getElementById('editText').value.trim();
        if (text) _edit.ops.push({ type: 'text', x: p.x, y: p.y, text,
                                   color, size: Math.max(8, width * 8) });
        _editDraw(); return;
    }
    _edit.drag = { start: p, color, width,
                   points: _edit.tool === 'freehand' ? [[p.x, p.y]] : null };
    e.target.setPointerCapture(e.pointerId);
}
function _editMove(e) {
    const p = _editToNatural(e);
    const readout = document.getElementById('editReadout');
    if (readout) readout.textContent = _edit.crop
        ? `crop ${_edit.crop.x},${_edit.crop.y} ${_edit.crop.w}×${_edit.crop.h}px`
        : `x ${p.x} y ${p.y} / ${_edit.natW}×${_edit.natH}`;
    if (!_edit.drag) return;
    const d = _edit.drag;
    if (_edit.tool === 'crop') _edit.crop = _editApplyAspect(_editRect(d.start, p));
    else if (_edit.tool === 'freehand') d.points.push([p.x, p.y]);
    else d.cur = p;
    _editDraw();
}
function _editUp(e) {
    if (!_edit.drag) return;
    const d = _edit.drag, p = _editToNatural(e);
    _edit.drag = null;
    if (_edit.tool === 'freehand' && d.points.length > 1)
        _edit.ops.push({ type: 'freehand', points: d.points,
                         color: d.color, width: d.width });
    else if (['arrow', 'rect', 'ellipse', 'line'].includes(_edit.tool))
        _edit.ops.push({ type: _edit.tool, x0: d.start.x, y0: d.start.y,
                         x1: p.x, y1: p.y, color: d.color, width: d.width });
    _editDraw();
}
function _editDraw() {
    if (!_edit.on) return;
    const r = _editLayout();
    const cv = document.getElementById('editCanvas');
    if (!r || !cv) return;
    const ctx = cv.getContext('2d');
    const sx = cv.width / _edit.natW, sy = cv.height / _edit.natH;
    ctx.clearRect(0, 0, cv.width, cv.height);
    const drawOp = op => {
        ctx.strokeStyle = op.color; ctx.fillStyle = op.color;
        ctx.lineWidth = Math.max(1, (op.width || 4) * sx);
        if (op.type === 'rect')
            ctx.strokeRect(op.x0 * sx, op.y0 * sy,
                           (op.x1 - op.x0) * sx, (op.y1 - op.y0) * sy);
        else if (op.type === 'ellipse') {
            ctx.beginPath();
            ctx.ellipse((op.x0 + op.x1) / 2 * sx, (op.y0 + op.y1) / 2 * sy,
                        Math.abs(op.x1 - op.x0) / 2 * sx,
                        Math.abs(op.y1 - op.y0) / 2 * sy, 0, 0, 7);
            ctx.stroke();
        } else if (op.type === 'text') {
            ctx.font = `bold ${op.size * sy}px system-ui`;
            ctx.fillText(op.text, op.x * sx, op.y * sy + op.size * sy);
        } else {
            const pts = op.type === 'freehand' ? op.points
                : [[op.x0, op.y0], [op.x1, op.y1]];
            ctx.beginPath();
            pts.forEach(([x, y], i) =>
                i ? ctx.lineTo(x * sx, y * sy) : ctx.moveTo(x * sx, y * sy));
            ctx.stroke();
            if (op.type === 'arrow') {
                const a = Math.atan2(op.y1 - op.y0, op.x1 - op.x0);
                const head = Math.max(10, op.width * 4);
                [2.65, -2.65].forEach(sp => {
                    ctx.beginPath(); ctx.moveTo(op.x1 * sx, op.y1 * sy);
                    ctx.lineTo((op.x1 + head * Math.cos(a + sp)) * sx,
                               (op.y1 + head * Math.sin(a + sp)) * sy);
                    ctx.stroke();
                });
            }
        }
    };
    _edit.ops.forEach(drawOp);
    if (_edit.drag && _edit.drag.cur && _edit.tool !== 'crop')
        drawOp({ type: _edit.tool, x0: _edit.drag.start.x,
                 y0: _edit.drag.start.y, x1: _edit.drag.cur.x,
                 y1: _edit.drag.cur.y, color: _edit.drag.color,
                 width: _edit.drag.width });
    if (_edit.drag && _edit.tool === 'freehand')
        drawOp({ type: 'freehand', points: _edit.drag.points,
                 color: _edit.drag.color, width: _edit.drag.width });
    if (_edit.crop) {
        const c = _edit.crop;
        ctx.fillStyle = 'rgba(0,0,0,.55)';
        ctx.fillRect(0, 0, cv.width, c.y * sy);
        ctx.fillRect(0, (c.y + c.h) * sy, cv.width, cv.height);
        ctx.fillRect(0, c.y * sy, c.x * sx, c.h * sy);
        ctx.fillRect((c.x + c.w) * sx, c.y * sy, cv.width, c.h * sy);
        ctx.strokeStyle = '#ff9ff3'; ctx.lineWidth = 2;
        ctx.strokeRect(c.x * sx, c.y * sy, c.w * sx, c.h * sy);
        const readout = document.getElementById('editReadout');
        if (readout)
            readout.textContent = `crop ${c.x},${c.y} ${c.w}×${c.h}px`;
    }
}
async function editExport() {
    const img = _editCurrent();
    if (!img) return;
    const overwrite = document.getElementById('editOverwrite').checked;
    if (overwrite && !confirm('Overwrite the original file? This cannot be undone.'))
        return;
    const r = await fetch('/api/gallery/edit_export', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filepath: img.filepath, crop: _edit.crop,
            ops: _edit.ops, aspect: document.getElementById('editAspect').value,
            overwrite_original: overwrite }) });
    const d = await r.json().catch(() => ({}));
    const readout = document.getElementById('editReadout');
    if (readout) readout.textContent = r.ok
        ? `saved ${d.saved}` : `error: ${d.error || r.status}`;
}
function toggleEditTools() {
    const bar = _editEls();
    const cv = document.getElementById('editCanvas');
    _edit.on = !_edit.on;
    if (_edit.on) {
        const stage = window.viewerStageImage;
        _edit.natW = (typeof viewerNaturalWidth !== 'undefined' &&
                      viewerNaturalWidth) ||
                     (stage && stage.naturalWidth) || 0;
        _edit.natH = (typeof viewerNaturalHeight !== 'undefined' &&
                      viewerNaturalHeight) ||
                     (stage && stage.naturalHeight) || 0;
        if (!_edit.natW || !_editCurrent()) { _edit.on = false; return false; }
        _edit.crop = null; _edit.ops = []; _edit.undo = []; _edit.redo = [];
    }
    bar.style.display = _edit.on ? 'flex' : 'none';
    cv.style.display = _edit.on ? 'block' : 'none';
    if (_edit.on) _editDraw();
    return _edit.on;
}
document.addEventListener('keydown', e => {
    const viewer = document.getElementById('galleryViewer');
    if (!viewer || viewer.style.display === 'none') return;
    if (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
    if (_edit.on && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault(); e.shiftKey ? editRedo() : editUndo(); return;
    }
    if (_edit.on && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') {
        e.preventDefault(); editRedo(); return;
    }
    if (_edit.on && e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation(); toggleEditTools(); return;
    }
    if (e.key === 'e' || e.key === 'E') toggleEditTools();
}, true);
window.addEventListener('resize', () => { if (_edit.on) _editDraw(); });
