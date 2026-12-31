'use strict';
/* Viewer filmstrip.
 *
 * Filmstrip: thumbnail strip on any side (left default), hidden when
 * an image opens — hovering that screen edge slides it in (like the
 * tag box), leaving hides it after a short delay, G pins/unpins it
 * for keyboard use. There is no toggle button. Windowed
 * rendering (only the visible cells + overscan exist in the DOM,
 * the spacer carries the full scroll extent — the TanStack Virtual
 * technique, hand-rolled for this dependency-free frontend),
 * current item accent-ringed and auto-scrolled, click to jump,
 * rich tooltip, optional filename labels, drag-out to the desktop
 * via HTML5 DownloadURL where the browser supports it. Thumbs come
 * from the existing /api/gallery/thumb/ endpoint as-is.
 *
 * Loaded after script.js; cross-references are call-time globals.
 * script.js calls filmstripSync() when the viewer image changes.
 */
const _filmstrip = {
    // `on` = feature enabled (Settings checkbox; only a persisted
    // 'false' disables it). The strip itself is always hidden when
    // an image opens and only reveals on edge hover or G.
    on: storeGet('filmstrip_on') !== 'false',
    side: ['bottom', 'top', 'left', 'right'].includes(storeGet('filmstrip_side'))
        ? storeGet('filmstrip_side') : 'left',
    size: Math.min(160, Math.max(56, Number(storeGet('filmstrip_size')) || 84)),
    labels: storeGet('filmstrip_labels') === 'true',
    cols: Math.min(3, Math.max(1, Number(storeGet('filmstrip_cols')) || 1)),
    items: [],
    current: -1,
    // Full-gallery sparse list (Hanekawa 2026-12-31: not limited to
    // the current gallery page): items is galleryState.total long,
    // holes fill from 400-item metadata ranges as the strip scrolls.
    total: 0,
    perPage: 0,
    key: '',
    ranges: new Set(),
    fetching: new Set(),
    epoch: 0,
    raf: 0,
    revealed: false,
    pinned: false,
    hideTimer: 0,
    scrollTimer: 0,
    drag: null,
    suppressClick: false,
};

function _filmstripSave() {
    storeSet('filmstrip_on', String(_filmstrip.on));
    storeSet('filmstrip_side', _filmstrip.side);
    storeSet('filmstrip_size', String(_filmstrip.size));
    storeSet('filmstrip_labels', String(_filmstrip.labels));
    storeSet('filmstrip_cols', String(_filmstrip.cols));
}

function _filmstripApplyReveal() {
    const el = document.getElementById('viewerFilmstrip');
    const viewer = document.getElementById('galleryViewer');
    if (el) {
        el.classList.toggle('revealed', _filmstrip.revealed);
        el.setAttribute('aria-hidden', String(!_filmstrip.revealed));
    }
    if (viewer) {
        viewer.classList.toggle('strip-revealed', _filmstrip.revealed);
        // meta capsule steps aside only while a bottom strip is out
        viewer.classList.toggle('strip-bottom',
            _filmstrip.revealed && _filmstrip.side === 'bottom');
        viewer.classList.toggle('strip-top',
            _filmstrip.revealed && _filmstrip.side === 'top');
    }
}

function _filmstripReveal(pin) {
    if (!_filmstrip.on) return;
    clearTimeout(_filmstrip.hideTimer);
    if (pin) _filmstrip.pinned = true;
    const was = _filmstrip.revealed;
    _filmstrip.revealed = true;
    _filmstripApplyReveal();
    if (!was) {
        _filmstripScrollToCurrent();
        _filmstripRenderWindow();
    }
}

function _filmstripHide() {
    clearTimeout(_filmstrip.hideTimer);
    _filmstrip.revealed = false;
    _filmstrip.pinned = false;
    _filmstripApplyReveal();
    const el = document.getElementById('viewerFilmstrip');
    const viewer = document.getElementById('galleryViewer');
    if (el && viewer && el.contains(document.activeElement))
        viewer.focus({ preventScroll: true });
}

function _filmstripScheduleHide() {
    if (_filmstrip.pinned || _filmstrip.drag) return;
    clearTimeout(_filmstrip.hideTimer);
    _filmstrip.hideTimer = setTimeout(() => {
        if (!_filmstrip.pinned && !_filmstrip.drag) _filmstripHide();
    }, 350);
}

/* Thin hot zone on the docked edge: hovering it slides the strip in.
 * Sits under the viewer buttons/nav (z 10010) so they stay clickable. */
function _filmstripEdgeEl() {
    let edge = document.getElementById('viewerFilmstripEdge');
    if (edge) return edge;
    const viewer = document.getElementById('galleryViewer');
    if (!viewer) return null;
    edge = document.createElement('div');
    edge.id = 'viewerFilmstripEdge';
    edge.className = 'viewer-filmstrip-edge';
    edge.setAttribute('aria-hidden', 'true');
    viewer.appendChild(edge);
    edge.addEventListener('pointerenter', () => _filmstripReveal(false));
    edge.addEventListener('pointerleave', _filmstripScheduleHide);
    // touch: tap the edge to reveal (no hover there)
    edge.addEventListener('click', () => _filmstripReveal(false));
    return edge;
}

function _filmstripMarkScrolling(el) {
    el.classList.add('scrolling');
    clearTimeout(_filmstrip.scrollTimer);
    _filmstrip.scrollTimer = setTimeout(
        () => el.classList.remove('scrolling'), 700);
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
        _filmstripMarkScrolling(el);
        if (_filmstrip.raf) return;
        _filmstrip.raf = requestAnimationFrame(() => {
            _filmstrip.raf = 0;
            _filmstripRenderWindow();
        });
    }, { passive: true });
    el.addEventListener('click', e => {
        if (_filmstrip.suppressClick) {
            _filmstrip.suppressClick = false;
            return;
        }
        const cell = e.target.closest('.filmstrip-cell');
        if (cell) _filmstripJump(Number(cell.dataset.index));
    });
    // Thumb failures must never paint the broken-image glyph:
    // hide and retry on a short ladder (503 races, generation
    // hiccups). strip=1 already exempts these from the viewer
    // mute server-side; this covers everything else.
    el.addEventListener('error', e => {
        const im = e.target;
        if (!im || im.tagName !== 'IMG') return;
        const n = (+im.dataset.retry || 0) + 1;
        im.style.visibility = 'hidden';
        if (n > 5) return;
        im.dataset.retry = n;
        const src = im.getAttribute('src');
        setTimeout(() => {
            if (!im.isConnected) return;
            im.removeAttribute('src');
            im.style.visibility = '';
            im.src = src + '&r=' + n;
        }, 500 * n);
    }, true);
    el.addEventListener('pointerenter', () => {
        clearTimeout(_filmstrip.hideTimer);
    });
    el.addEventListener('pointerleave', _filmstripScheduleHide);
    el.addEventListener('focusin', () => _filmstripReveal(false));
    el.addEventListener('focusout', e => {
        if (!el.contains(e.relatedTarget)) _filmstripScheduleHide();
    });
    // wheel scrolls the strip along its axis, never zooms the image
    el.addEventListener('wheel', e => {
        e.preventDefault();
        e.stopPropagation(); // never reaches the viewer's wheel nav/zoom
        const delta = Math.abs(e.deltaY) >= Math.abs(e.deltaX)
            ? e.deltaY : e.deltaX;
        if (_filmstripVertical()) el.scrollTop += delta;
        else el.scrollLeft += delta;
    }, { passive: false });
    // drag to scroll (mouse/pen; touch keeps native overflow scroll).
    // A plain click still jumps; drag-out to desktop still works when
    // the drag starts as an HTML5 drag before the scroll threshold.
    el.addEventListener('pointerdown', e => {
        if (e.pointerType === 'touch' || e.button !== 0) return;
        if (e.target.closest('.filmstrip-resize')) return;
        _filmstrip.drag = {
            id: e.pointerId, x: e.clientX, y: e.clientY,
            left: el.scrollLeft, top: el.scrollTop, moved: false,
        };
    });
    el.addEventListener('pointermove', e => {
        const drag = _filmstrip.drag;
        if (!drag || e.pointerId !== drag.id) return;
        const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
        if (!drag.moved && Math.hypot(dx, dy) < 5) return;
        if (!drag.moved) {
            drag.moved = true;
            el.classList.add('dragging');
            try { el.setPointerCapture(e.pointerId); } catch (err) { /* gone */ }
        }
        el.scrollLeft = drag.left - dx;
        el.scrollTop = drag.top - dy;
    });
    const endDrag = e => {
        const drag = _filmstrip.drag;
        if (!drag || e.pointerId !== drag.id) return;
        _filmstrip.drag = null;
        el.classList.remove('dragging');
        if (drag.moved) {
            _filmstrip.suppressClick = true;
            setTimeout(() => { _filmstrip.suppressClick = false; }, 80);
        }
        _filmstripScheduleHide();
    };
    el.addEventListener('pointerup', endDrag);
    el.addEventListener('pointercancel', endDrag);
    // keyboard: Enter/Space on a focused cell jumps to it
    el.addEventListener('keydown', e => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        const cell = e.target.closest('.filmstrip-cell');
        if (!cell) return;
        e.preventDefault();
        e.stopPropagation();
        _filmstripJump(Number(cell.dataset.index));
    });
    // Native drag-out swallows pointerup/pointerleave: without this
    // the pointer-drag state stayed set after drop and
    // _filmstripScheduleHide refused forever — strip stuck open with
    // the mouse nowhere near it (Hanekawa 2026-12-31).
    el.addEventListener('dragend', e => {
        _filmstrip.drag = null;
        el.classList.remove('dragging');
        const r = el.getBoundingClientRect();
        const inside = e.clientX >= r.left && e.clientX <= r.right
            && e.clientY >= r.top && e.clientY <= r.bottom;
        if (!inside) _filmstripScheduleHide();
    });
    el.addEventListener('dragstart', e => {
        // a drag-scroll in progress wins over drag-out
        if (_filmstrip.drag && _filmstrip.drag.moved) {
            e.preventDefault();
            return;
        }
        const cell = e.target.closest('.filmstrip-cell');
        if (!cell || !e.dataTransfer) return;
        const item = _filmstrip.items[Number(cell.dataset.index)];
        if (!item || !item.filepath) return;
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

function _filmstripKey() {
    try {
        return galleryBufferKey(galleryRequestParams(1,
            galleryState.per_page || 24));
    } catch (e) { return ''; }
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
            total: (viewerSingleList || []).length, perPage: 0, key: 'single',
        };
    }
    const pageImages = galleryState.images || [];
    const perPage = galleryState.per_page || pageImages.length || 24;
    const page = galleryState.page || currentGalleryPage || 1;
    const total = galleryState.total || pageImages.length;
    const key = _filmstripKey();
    // Same filter/sort and total: keep already-fetched ranges; a new
    // search or a changed count invalidates every offset.
    let items = (_filmstrip.key === key && _filmstrip.total === total
        && _filmstrip.items.length === total)
        ? _filmstrip.items : new Array(total);
    if (items !== _filmstrip.items) {
        _filmstrip.ranges = new Set();
        _filmstrip.fetching = new Set();
        _filmstrip.epoch++;
    }
    const start = (page - 1) * perPage;
    pageImages.forEach((img, i) => {
        items[start + i] = {
            id: img.id, filepath: (img.filepath || '').replace(/\\/g, '/'),
            filename: img.filename || 'image', img,
        };
    });
    return { items, current: start + viewerIndex, total, perPage, key };
}

/* Fill holes in [start, end) from 400-item metadata ranges (the API
 * cap). warm=0: fetching metadata must not queue thumbnail
 * generation — cells reuse the gallery's own default-bucket thumbs. */
function _filmstripFetchRange(start, end) {
    if (!_filmstrip.perPage || _filmstrip.key === 'single') return;
    const BLOCK = 400;
    const first = Math.floor(Math.max(0, start) / BLOCK);
    const last = Math.floor(Math.max(0, end - 1) / BLOCK);
    for (let block = first; block <= last; block++) {
        if (_filmstrip.ranges.has(block) || _filmstrip.fetching.has(block))
            continue;
        // already fully covered by the live page / earlier ranges
        let covered = true;
        for (let i = block * BLOCK;
                i < Math.min(_filmstrip.total, (block + 1) * BLOCK); i++) {
            if (!_filmstrip.items[i]) { covered = false; break; }
        }
        if (covered) { _filmstrip.ranges.add(block); continue; }
        _filmstrip.fetching.add(block);
        const epoch = _filmstrip.epoch;
        let params;
        try {
            params = galleryRequestParams(block + 1, BLOCK);
        } catch (e) { _filmstrip.fetching.delete(block); continue; }
        params.set('warm', '0');
        fetch('/api/gallery?' + params).then(r => r.ok ? r.json() : null)
            .then(data => {
                _filmstrip.fetching.delete(block);
                if (!data || epoch !== _filmstrip.epoch) return;
                if (data.total !== _filmstrip.total) {
                    // count moved under us: offsets are stale, resync
                    _filmstrip.key = '';
                    filmstripSync();
                    return;
                }
                const base = (data.page - 1) * data.per_page;
                (data.images || []).forEach((img, i) => {
                    _filmstrip.items[base + i] = {
                        id: img.id,
                        filepath: (img.filepath || '').replace(/\\/g, '/'),
                        filename: img.filename || 'image', img,
                    };
                });
                _filmstrip.ranges.add(block);
                const spacer = document.querySelector(
                    '#viewerFilmstrip .filmstrip-spacer');
                if (spacer) spacer.dataset.window = '';
                _filmstripRenderWindow();
            }).catch(() => { _filmstrip.fetching.delete(block); });
    }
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
        (_filmstrip.labels ? ' show-labels' : '') +
        (_filmstrip.revealed ? ' revealed' : '') +
        (el.classList.contains('scrolling') ? ' scrolling' : '') +
        (el.classList.contains('dragging') ? ' dragging' : '');
    const edge = _filmstripEdgeEl();
    if (edge) edge.className = 'viewer-filmstrip-edge side-' + _filmstrip.side;
    el.style.setProperty('--strip-size', _filmstrip.size + 'px');
    viewer.style.setProperty('--strip-size', _filmstrip.size + 'px');
    viewer.classList.toggle('strip-on', _filmstrip.on);
    _filmstripApplyReveal();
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
    _filmstripFetchRange(start, end);
    const key = start + ':' + end + ':' + _filmstrip.current + ':' +
        _filmstrip.size + ':' + _filmstrip.labels + ':' + _filmstrip.side;
    if (spacer.dataset.window === key) return;
    spacer.dataset.window = key;
    const focusedCell = spacer.contains(document.activeElement)
        ? document.activeElement.dataset.index : null;
    let html = '';
    for (let i = start; i < end; i++) {
        const item = _filmstrip.items[i] || { filename: '', filepath: '' };
        const row = vertical ? Math.floor(i / cols) : 0;
        const col = vertical ? i % cols : i;
        const img = item.img;
        const nsfw = img && typeof ratingBlurred === 'function' &&
            ratingBlurred(getGalleryImageRating(img));
        html += '<div class="filmstrip-cell' +
            (i === _filmstrip.current ? ' current' : '') +
            (nsfw ? ' is-nsfw' : '') +
            '" role="option" tabindex="-1" aria-selected="' +
            (i === _filmstrip.current) + '" data-index="' + i +
            '" draggable="true" title="' +
            escapeHtml(_filmstripTooltip(item)) +
            '" style="left:' + (col * cellW + 4) + 'px;top:' +
            (row * cellH + 4) + 'px;width:' + _filmstrip.size +
            'px;height:' + (cellH - 8) + 'px">' +
            // gallery's own thumbnail (default 256px bucket, same cache
            // file the cards use) — no filmstrip-only size bucket, so
            // the strip never generates its own thumbnails. strip=1
            // only exempts the request from the viewer mute.
            (item.filepath
                ? '<img src="' + galleryThumbUrl(item.filepath) +
                  '?strip=1" alt="" loading="lazy" decoding="async" draggable="true">'
                : '') +
            (_filmstrip.labels ? '<span class="filmstrip-label">' +
                escapeHtml(item.filename) + '</span>' : '') +
            '</div>';
    }
    spacer.innerHTML = html;
    if (focusedCell !== null && focusedCell !== undefined) {
        const cell = spacer.querySelector(
            '.filmstrip-cell[data-index="' + focusedCell + '"]');
        if (cell) cell.focus({ preventScroll: true });
    }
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
    const perPage = _filmstrip.perPage
        || (galleryState.images || []).length || 1;
    const page = Math.floor(index / perPage) + 1;
    const local = index % perPage;
    if (page === currentGalleryPage) {
        viewerIndex = local;
        showViewerImage(); // capture/apply zoom persistence inside
        return;
    }
    const navGen = (typeof _viewerNavGen !== 'undefined')
        ? ++_viewerNavGen : 0;
    loadGalleryPage(page, () => {
        if (typeof _viewerNavGen !== 'undefined'
                && navGen !== _viewerNavGen) return;
        viewerIndex = Math.min(local, galleryState.images.length - 1);
        showViewerImage();
    });
}

/* G key: pin the strip open (and focus the current cell) or hide it.
 * Hover reveal is the mouse path; this is the keyboard one. */
function toggleFilmstrip() {
    if (!_filmstrip.on || _filmstrip.items.length < 2) return;
    if (_filmstrip.revealed && _filmstrip.pinned) {
        _filmstripHide();
        const viewer = document.getElementById('galleryViewer');
        if (viewer) viewer.focus({ preventScroll: true });
        return;
    }
    _filmstripReveal(true);
    const cell = document.querySelector(
        '#viewerFilmstrip .filmstrip-cell.current');
    if (cell) cell.focus({ preventScroll: true });
}

/* Called by script.js whenever the viewer image changes (and on
 * close, where the viewer is hidden and everything just parks). */
function filmstripSync() {
    const viewer = document.getElementById('galleryViewer');
    const el = _filmstripEl();
    if (!viewer || !el) return;
    const open = viewer.style.display === 'flex';
    const { items, current, total, perPage, key } = _filmstripItems();
    _filmstrip.items = items;
    _filmstrip.current = current;
    _filmstrip.total = total;
    _filmstrip.perPage = perPage;
    _filmstrip.key = key;
    const available = open && _filmstrip.on && items.length > 1;
    if (!available) _filmstripHide();
    // available but translated off-edge until hover/G reveals it
    el.style.display = available ? '' : 'none';
    const edge = _filmstripEdgeEl();
    if (edge) edge.style.display = available ? '' : 'none';
    _filmstripLayout();
    const spacer = el.querySelector('.filmstrip-spacer');
    if (spacer) spacer.dataset.window = '';
    if (available && _filmstrip.revealed) {
        _filmstripScrollToCurrent();
        _filmstripRenderWindow();
    }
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
    if (!_filmstrip.on) _filmstripHide();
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
    }
});
document.addEventListener('DOMContentLoaded', _filmstripSyncSettings);
window.addEventListener('resize', () => {
    const spacer = document.querySelector('#viewerFilmstrip .filmstrip-spacer');
    if (spacer) spacer.dataset.window = '';
    _filmstripRenderWindow();
});
