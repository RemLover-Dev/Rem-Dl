'use strict';
/* Viewer filmstrip + user star rating bar.
 *
 * Filmstrip: thumbnail strip on any side (bottom default), windowed
 * rendering (only the visible cells + overscan exist in the DOM,
 * the spacer carries the full scroll extent — the TanStack Virtual
 * technique, hand-rolled for this dependency-free frontend),
 * current item accent-ringed and auto-scrolled, click to jump,
 * rich tooltip, optional filename labels, drag-out to the desktop
 * via HTML5 DownloadURL where the browser supports it. Thumbs come
 * from the existing /api/gallery/thumb/ endpoint as-is.
 *
 * Rating bar: the user's own 0-5 stars, colour label and comment
 * for the open gallery item (POST /api/gallery/user_rating; the
 * server mirrors to an XMP sidecar). Not the content rating.
 *
 * Loaded after script.js; cross-references are call-time globals.
 * script.js calls filmstripSync() when the viewer image changes.
 */
const FILMSTRIP_LABELS = ['red', 'yellow', 'green', 'blue', 'purple', 'pink'];
const _filmstrip = {
    on: storeGet('filmstrip_on') !== 'false',
    side: ['bottom', 'top', 'left', 'right'].includes(storeGet('filmstrip_side'))
        ? storeGet('filmstrip_side') : 'bottom',
    size: Math.min(160, Math.max(56, Number(storeGet('filmstrip_size')) || 84)),
    labels: storeGet('filmstrip_labels') === 'true',
    cols: Math.min(3, Math.max(1, Number(storeGet('filmstrip_cols')) || 1)),
    items: [],
    current: -1,
    raf: 0,
};

function _filmstripSave() {
    storeSet('filmstrip_on', String(_filmstrip.on));
    storeSet('filmstrip_side', _filmstrip.side);
    storeSet('filmstrip_size', String(_filmstrip.size));
    storeSet('filmstrip_labels', String(_filmstrip.labels));
    storeSet('filmstrip_cols', String(_filmstrip.cols));
}

function _filmstripEl() {
    let el = document.getElementById('viewerFilmstrip');
    if (el) return el;
    const viewer = document.getElementById('galleryViewer');
    if (!viewer) return null;
    el = document.createElement('div');
    el.id = 'viewerFilmstrip';
    el.className = 'viewer-filmstrip';
    el.setAttribute('role', 'listbox');
    el.setAttribute('aria-label', 'Filmstrip');
    el.innerHTML = '<div class="filmstrip-spacer"></div>' +
        '<div class="filmstrip-resize" title="Drag to resize the filmstrip"></div>';
    viewer.appendChild(el);
    el.addEventListener('scroll', () => {
        if (_filmstrip.raf) return;
        _filmstrip.raf = requestAnimationFrame(() => {
            _filmstrip.raf = 0;
            _filmstripRenderWindow();
        });
    }, { passive: true });
    el.addEventListener('click', e => {
        const cell = e.target.closest('.filmstrip-cell');
        if (cell) _filmstripJump(Number(cell.dataset.index));
    });
    el.addEventListener('dragstart', e => {
        const cell = e.target.closest('.filmstrip-cell');
        if (!cell || !e.dataTransfer) return;
        const item = _filmstrip.items[Number(cell.dataset.index)];
        if (!item) return;
        const url = new URL(fullImageUrl(
            item.filepath.split('/').map(encodeURIComponent).join('/'),
            item.filename), location.href).href;
        const mime = {
            jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png',
            gif: 'image/gif', webp: 'image/webp', avif: 'image/avif',
            jxl: 'image/jxl', bmp: 'image/bmp', mp4: 'video/mp4',
            webm: 'video/webm',
        }[(item.filename.split('.').pop() || '').toLowerCase()]
            || 'application/octet-stream';
        // DownloadURL is the Chromium drag-out-to-desktop contract;
        // other engines ignore it and take the uri-list instead.
        try {
            e.dataTransfer.setData('DownloadURL',
                mime + ':' + item.filename + ':' + url);
        } catch (err) { /* not supported here */ }
        e.dataTransfer.setData('text/uri-list', url);
        e.dataTransfer.setData('text/plain', item.filename);
        e.dataTransfer.effectAllowed = 'copy';
    });
    const handle = el.querySelector('.filmstrip-resize');
    handle.addEventListener('pointerdown', e => {
        e.preventDefault();
        handle.setPointerCapture(e.pointerId);
        const vertical = _filmstrip.side === 'left' || _filmstrip.side === 'right';
        const start = vertical ? e.clientX : e.clientY;
        const startSize = _filmstrip.size;
        const sign = (_filmstrip.side === 'bottom' || _filmstrip.side === 'right')
            ? -1 : 1;
        const move = ev => {
            const delta = ((vertical ? ev.clientX : ev.clientY) - start) * sign;
            _filmstrip.size = Math.min(160, Math.max(56,
                Math.round(startSize + delta)));
            _filmstripLayout();
            _filmstripRenderWindow();
        };
        const up = () => {
            handle.removeEventListener('pointermove', move);
            handle.removeEventListener('pointerup', up);
            _filmstripSave();
            _filmstripSyncSettings();
        };
        handle.addEventListener('pointermove', move);
        handle.addEventListener('pointerup', up);
    });
    return el;
}

function _filmstripItems() {
    if (typeof viewerSingle !== 'undefined' && viewerSingle) {
        return {
            items: (viewerSingleList || []).map(p => {
                let clean = p;
                try { clean = decodeURIComponent(p); } catch (e) { /* raw */ }
                return { id: null, filepath: clean.replace(/\\/g, '/'),
                    filename: clean.split('/').pop() || 'image' };
            }),
            current: viewerSingleIdx,
        };
    }
    return {
        items: (galleryState.images || []).map(img => ({
            id: img.id, filepath: (img.filepath || '').replace(/\\/g, '/'),
            filename: img.filename || 'image', img,
        })),
        current: viewerIndex,
    };
}

function _filmstripCellW() { return _filmstrip.size + 8; }
function _filmstripCellH() {
    return _filmstrip.size + 8 + (_filmstrip.labels ? 16 : 0);
}
function _filmstripVertical() {
    return _filmstrip.side === 'left' || _filmstrip.side === 'right';
}

function _filmstripLayout() {
    const el = _filmstripEl();
    const viewer = document.getElementById('galleryViewer');
    if (!el || !viewer) return;
    const vertical = _filmstripVertical();
    el.className = 'viewer-filmstrip side-' + _filmstrip.side +
        (_filmstrip.labels ? ' show-labels' : '');
    el.style.setProperty('--strip-size', _filmstrip.size + 'px');
    viewer.style.setProperty('--strip-size', _filmstrip.size + 'px');
    viewer.classList.toggle('strip-on', _filmstrip.on);
    viewer.classList.toggle('strip-bottom',
        _filmstrip.on && _filmstrip.side === 'bottom');
    viewer.classList.toggle('strip-top',
        _filmstrip.on && _filmstrip.side === 'top');
    if (vertical) {
        el.style.width = (_filmstrip.cols * _filmstripCellW() + 8) + 'px';
        el.style.height = '';
    } else {
        el.style.height = (_filmstripCellH() + 8) + 'px';
        el.style.width = '';
    }
    const spacer = el.querySelector('.filmstrip-spacer');
    const n = _filmstrip.items.length;
    if (vertical) {
        spacer.style.width = (_filmstrip.cols * _filmstripCellW()) + 'px';
        spacer.style.height =
            (Math.ceil(n / _filmstrip.cols) * _filmstripCellH()) + 'px';
    } else {
        spacer.style.width = (n * _filmstripCellW()) + 'px';
        spacer.style.height = _filmstripCellH() + 'px';
    }
}

function _filmstripTooltip(item) {
    const lines = [item.filename];
    const img = item.img;
    if (img) {
        if (img.width > 0 && img.height > 0)
            lines.push(img.width + ' × ' + img.height);
        const stars = Number(img.user_rating) || 0;
        if (stars) lines.push('★'.repeat(stars) + '☆'.repeat(5 - stars));
        if (img.color_label) lines.push('Label: ' + img.color_label);
        if (img.user_comment) lines.push(img.user_comment);
        if (img.site) lines.push(img.site);
    }
    return lines.join('\n');
}

function _filmstripRenderWindow() {
    const el = document.getElementById('viewerFilmstrip');
    if (!el || !_filmstrip.on) return;
    const spacer = el.querySelector('.filmstrip-spacer');
    const vertical = _filmstripVertical();
    const cellW = _filmstripCellW(), cellH = _filmstripCellH();
    const cols = vertical ? _filmstrip.cols : 1;
    const overscan = 6;
    let start, end;
    if (vertical) {
        const firstRow = Math.max(0,
            Math.floor(el.scrollTop / cellH) - overscan);
        const lastRow = Math.ceil((el.scrollTop + el.clientHeight) / cellH)
            + overscan;
        start = firstRow * cols;
        end = Math.min(_filmstrip.items.length, lastRow * cols);
    } else {
        start = Math.max(0, Math.floor(el.scrollLeft / cellW) - overscan);
        end = Math.min(_filmstrip.items.length,
            Math.ceil((el.scrollLeft + el.clientWidth) / cellW) + overscan);
    }
    // Reuse the window when it already covers the same range: scroll
    // events fire per frame and rebuilding cells restarts thumb loads.
    const key = start + ':' + end + ':' + _filmstrip.current + ':' +
        _filmstrip.size + ':' + _filmstrip.labels + ':' + _filmstrip.side;
    if (spacer.dataset.window === key) return;
    spacer.dataset.window = key;
    let html = '';
    for (let i = start; i < end; i++) {
        const item = _filmstrip.items[i];
        const row = vertical ? Math.floor(i / cols) : 0;
        const col = vertical ? i % cols : i;
        const img = item.img;
        const stars = img ? Number(img.user_rating) || 0 : 0;
        const nsfw = img && typeof ratingBlurred === 'function' &&
            ratingBlurred(getGalleryImageRating(img));
        html += '<div class="filmstrip-cell' +
            (i === _filmstrip.current ? ' current' : '') +
            (nsfw ? ' is-nsfw' : '') +
            (img && img.color_label ? ' label-' + img.color_label : '') +
            '" role="option" aria-selected="' +
            (i === _filmstrip.current) + '" data-index="' + i +
            '" draggable="true" title="' +
            escapeHtml(_filmstripTooltip(item)) +
            '" style="left:' + (col * cellW + 4) + 'px;top:' +
            (row * cellH + 4) + 'px;width:' + _filmstrip.size +
            'px;height:' + (cellH - 8) + 'px">' +
            '<img src="' + galleryThumbUrl(item.filepath) +
            '" alt="" loading="lazy" decoding="async" draggable="true">' +
            (stars ? '<span class="filmstrip-stars">' +
                '★'.repeat(stars) + '</span>' : '') +
            (_filmstrip.labels ? '<span class="filmstrip-label">' +
                escapeHtml(item.filename) + '</span>' : '') +
            '</div>';
    }
    spacer.innerHTML = html;
}

function _filmstripScrollToCurrent() {
    const el = document.getElementById('viewerFilmstrip');
    if (!el || _filmstrip.current < 0) return;
    const vertical = _filmstripVertical();
    const cellW = _filmstripCellW(), cellH = _filmstripCellH();
    if (vertical) {
        const row = Math.floor(_filmstrip.current / _filmstrip.cols);
        el.scrollTop = Math.max(0,
            row * cellH - (el.clientHeight - cellH) / 2);
    } else {
        el.scrollLeft = Math.max(0,
            _filmstrip.current * cellW - (el.clientWidth - cellW) / 2);
    }
}

function _filmstripJump(index) {
    const item = _filmstrip.items[index];
    if (!item || index === _filmstrip.current) return;
    if (typeof viewerSingle !== 'undefined' && viewerSingle) {
        const p = viewerSingleList[index];
        if (p === undefined) return;
        openViewerSingle(fullImageUrl(p, item.filename), item.filename,
            viewerSingleList, index, viewerSingleBoxId,
            viewerSingleRating(p, viewerSingleBoxId));
        return;
    }
    viewerIndex = index;
    viewerZoom = 1;
    showViewerImage();
}

function toggleFilmstrip() {
    _filmstrip.on = !_filmstrip.on;
    _filmstripSave();
    _filmstripSyncSettings();
    filmstripSync();
}

/* --- user rating bar --- */
function _ratingBarEl() {
    let el = document.getElementById('viewerRatingBar');
    if (el) return el;
    const viewer = document.getElementById('galleryViewer');
    if (!viewer) return null;
    el = document.createElement('div');
    el.id = 'viewerRatingBar';
    el.className = 'viewer-rating-bar';
    el.innerHTML =
        '<span class="rating-bar-stars" role="radiogroup" ' +
        'aria-label="Your star rating">' +
        [1, 2, 3, 4, 5].map(n =>
            '<button type="button" class="rating-star" data-stars="' + n +
            '" role="radio" aria-checked="false" title="Rate ' + n +
            ' star' + (n > 1 ? 's' : '') + ' (Alt+' + n + ')">★</button>'
        ).join('') + '</span>' +
        '<span class="rating-bar-labels" aria-label="Colour label">' +
        FILMSTRIP_LABELS.map(c =>
            '<button type="button" class="rating-dot label-' + c +
            '" data-label="' + c + '" title="' + c +
            ' label" aria-label="' + c + ' label"></button>').join('') +
        '</span>' +
        '<input type="text" class="rating-bar-comment" maxlength="2000" ' +
        'placeholder="Comment…" aria-label="Comment on this image">';
    viewer.appendChild(el);
    el.querySelector('.rating-bar-stars').addEventListener('click', e => {
        const btn = e.target.closest('.rating-star');
        if (!btn) return;
        const img = _ratingBarImage();
        if (!img) return;
        const n = Number(btn.dataset.stars);
        // clicking the current rating again clears it
        _saveUserRating({ stars: (Number(img.user_rating) || 0) === n ? 0 : n });
    });
    el.querySelector('.rating-bar-labels').addEventListener('click', e => {
        const btn = e.target.closest('.rating-dot');
        if (!btn) return;
        const img = _ratingBarImage();
        if (!img) return;
        _saveUserRating({
            color_label: img.color_label === btn.dataset.label
                ? '' : btn.dataset.label });
    });
    const comment = el.querySelector('.rating-bar-comment');
    const commit = () => {
        const img = _ratingBarImage();
        if (img && comment.value.trim() !== (img.user_comment || ''))
            _saveUserRating({ comment: comment.value.trim() });
    };
    comment.addEventListener('blur', commit);
    comment.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); comment.blur(); }
        e.stopPropagation(); // viewer keys (arrows, G) stay out of typing
    });
    return el;
}

function _ratingBarImage() {
    if (typeof viewerSingle !== 'undefined' && viewerSingle) return null;
    return (galleryState.images || [])[viewerIndex] || null;
}

function _ratingBarSync() {
    const el = _ratingBarEl();
    if (!el) return;
    const img = _ratingBarImage();
    el.style.display = img ? '' : 'none';
    if (!img) return;
    const stars = Number(img.user_rating) || 0;
    el.querySelectorAll('.rating-star').forEach(btn => {
        const on = Number(btn.dataset.stars) <= stars;
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-checked',
            String(Number(btn.dataset.stars) === stars));
    });
    el.querySelectorAll('.rating-dot').forEach(btn =>
        btn.classList.toggle('on', btn.dataset.label === img.color_label));
    const comment = el.querySelector('.rating-bar-comment');
    if (document.activeElement !== comment)
        comment.value = img.user_comment || '';
}

async function _saveUserRating(fields) {
    const img = _ratingBarImage();
    if (!img) return;
    try {
        const resp = await fetch('/api/gallery/user_rating', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(Object.assign({ id: img.id }, fields)),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.success)
            throw new Error(data.error || ('rating ' + resp.status));
        img.user_rating = data.user_rating;
        img.user_comment = data.user_comment;
        img.color_label = data.color_label;
        if (data.sidecar === false && typeof showToast === 'function')
            showToast('Rating saved in the library; the XMP sidecar ' +
                'could not be written', { warn: true });
    } catch (e) {
        console.error('user rating save failed:', e);
        if (typeof showToast === 'function')
            showToast('Could not save rating', { warn: true });
    }
    _ratingBarSync();
    const spacer = document.querySelector('#viewerFilmstrip .filmstrip-spacer');
    if (spacer) spacer.dataset.window = '';
    _filmstripRenderWindow();
    // the gallery card behind the viewer carries the same badge
    if (typeof renderGallery === 'function') renderGallery();
}

function setViewerStars(n) {
    if (_ratingBarImage()) _saveUserRating({ stars: n });
}

/* Called by script.js whenever the viewer image changes (and on
 * close, where the viewer is hidden and everything just parks). */
function filmstripSync() {
    const viewer = document.getElementById('galleryViewer');
    const el = _filmstripEl();
    if (!viewer || !el) return;
    const open = viewer.style.display === 'flex';
    const { items, current } = _filmstripItems();
    _filmstrip.items = items;
    _filmstrip.current = current;
    el.style.display = open && _filmstrip.on && items.length > 1 ? '' : 'none';
    _filmstripLayout();
    const spacer = el.querySelector('.filmstrip-spacer');
    if (spacer) spacer.dataset.window = '';
    if (open && _filmstrip.on) {
        _filmstripScrollToCurrent();
        _filmstripRenderWindow();
    }
    _ratingBarSync();
    const bar = document.getElementById('viewerRatingBar');
    if (bar && !open) bar.style.display = 'none';
    const btn = document.getElementById('galleryViewerFilmstrip');
    if (btn) btn.setAttribute('aria-pressed', String(_filmstrip.on));
}

function saveFilmstripSettings() {
    const side = document.getElementById('filmstripSide');
    const size = document.getElementById('filmstripSize');
    const labels = document.getElementById('filmstripLabels');
    const cols = document.getElementById('filmstripCols');
    const on = document.getElementById('filmstripOn');
    if (side && ['bottom', 'top', 'left', 'right'].includes(side.value))
        _filmstrip.side = side.value;
    if (size) _filmstrip.size = Math.min(160, Math.max(56,
        Number(size.value) || 84));
    if (labels) _filmstrip.labels = !!labels.checked;
    if (cols) _filmstrip.cols = Math.min(3, Math.max(1,
        Number(cols.value) || 1));
    if (on) _filmstrip.on = !!on.checked;
    _filmstripSave();
    filmstripSync();
}

function _filmstripSyncSettings() {
    const set = (id, value) => {
        const el = document.getElementById(id);
        if (el) el.value = value;
    };
    set('filmstripSide', _filmstrip.side);
    set('filmstripSize', _filmstrip.size);
    set('filmstripCols', _filmstrip.cols);
    const labels = document.getElementById('filmstripLabels');
    if (labels) labels.checked = _filmstrip.labels;
    const on = document.getElementById('filmstripOn');
    if (on) on.checked = _filmstrip.on;
}

document.addEventListener('keydown', e => {
    const viewer = document.getElementById('galleryViewer');
    if (!viewer || viewer.style.display !== 'flex') return;
    if (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
    if (e.isComposing || e.ctrlKey || e.metaKey) return;
    if ((e.key === 'g' || e.key === 'G') && !e.altKey) {
        e.preventDefault();
        toggleFilmstrip();
    } else if (e.altKey && /^[0-5]$/.test(e.key)) {
        // plain 0/1 are zoom keys in this viewer; Alt+digit rates
        e.preventDefault();
        setViewerStars(Number(e.key));
    }
});
document.addEventListener('DOMContentLoaded', _filmstripSyncSettings);
window.addEventListener('resize', () => {
    const spacer = document.querySelector('#viewerFilmstrip .filmstrip-spacer');
    if (spacer) spacer.dataset.window = '';
    _filmstripRenderWindow();
});
