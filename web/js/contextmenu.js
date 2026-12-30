// ---- right-click menus ---------------------------------------------------
// one engine: a menu is a list of {label, run} leaves, {label, items} submenus
// and {sep:true}, so nested menus come free
const CTX_CATEGORY_LABELS = {artist:"Artist", character:"Character", copyright:"Copyright", metadata:"Other tags", outfit:"Outfit", group:"Group", hair:"Hair", eyes:"Eyes", mangaka:"Mangaka", game:"Game", theme:"Theme", source:"Source", meta:"Meta", vtuber:"VTuber", series:"Series", studio:"Studio", tag:"General tags"};
// preset-only workers (neko/nekosapi/nekos_life) take no free-text tag
const QUEUE_SITE_KEYS = ["dan", "gelbooru", "gsbooru", "kona", "yande", "safe", "sankaku", "rule34", "zero", "pixiv", "x", "anime_dl", "eshuushuu", "nekosia"];

let _ctxMenus = [];
let _ctxCloseTimer = 0;
let _ctxInvoker = null;   // element to refocus when the menu closes
let _ctxPreFocus = null;  // focus before a pointer open stole it
let _ctxKeyboard = false; // keyboard-driven: pointer leaving must not close it
let _ctxHoverTimer = 0;   // pending hover-intent submenu switch
let _ctxHoverRow = null;
function _ctxCancelHover() {
    if (_ctxHoverTimer) { clearTimeout(_ctxHoverTimer); _ctxHoverTimer = 0; }
    _ctxHoverRow = null;
}
// Hover intent: with a submenu open, crossing a sibling row on the
// diagonal path into that submenu must not tear it down / swap it.
// The switch only happens if the pointer actually rests on the row.
function _ctxHoverIntent(row, action) {
    _ctxCancelHover();
    if (!_ctxMenus.some(m => m._depth > row._depth)) { action(); return; }
    if (_ctxMenus.some(m => m._parentRow === row)) return; // already open
    _ctxHoverRow = row;
    _ctxHoverTimer = setTimeout(() => {
        _ctxHoverTimer = 0; _ctxHoverRow = null;
        if (_ctxKeyboard || !row.isConnected || !row.matches(':hover')) return;
        action();
    }, 250);
}
function closeContextMenu(restoreFocus) {
    _ctxCancelHover();
    if (_ctxCloseTimer) { clearTimeout(_ctxCloseTimer); _ctxCloseTimer = 0; }
    const hadFocus = _ctxMenus.some(m => m.contains(document.activeElement));
    _ctxMenus.forEach(m => m.remove());
    _ctxMenus = [];
    _ctxKeyboard = false;
    document.querySelectorAll('.gallery-viewer-meta.menu-pin').forEach(m => m.classList.remove('menu-pin'));
    if (_ctxInvoker) _ctxInvoker.removeAttribute('aria-expanded');
    // 'pre': hover-away/wheel dismissal of a pointer-opened menu gives
    // focus back to wherever it was (e.g. a search input), not the card
    const target = restoreFocus === 'pre' ? _ctxPreFocus : _ctxInvoker;
    if (restoreFocus !== false && hadFocus && target && target !== document.body && target.isConnected)
        target.focus({ preventScroll: true });
    _ctxInvoker = null;
    _ctxPreFocus = null;
}
// right-click must not focus the pill: the browser scrolls a focused element
// into view, which shoved the viewer's tag box down as the menu opened
let _ctxScrollRestore = null;
document.addEventListener('mousedown', e => {
    if (e.button !== 2) return;
    if (e.target.closest && e.target.closest('.g-tag-pill, .gallery-card, .image-card-log')) e.preventDefault();
    const box = document.getElementById('galleryViewerMeta');
    if (box) _ctxScrollRestore = { el: box, top: box.scrollTop };
}, true);
function _ctxRestoreScroll() {
    const s = _ctxScrollRestore;
    _ctxScrollRestore = null;
    if (s && s.el.scrollTop !== s.top) s.el.scrollTop = s.top;
}
// pointer-driven menus: off they go, with a 150ms grace so the hop from a row
// into its submenu doesn't drop the whole stack
document.addEventListener('mouseover', e => {
    if (!_ctxMenus.length || _ctxKeyboard) return;
    if (e.target.closest && e.target.closest('.ctx-menu')) {
        if (_ctxCloseTimer) { clearTimeout(_ctxCloseTimer); _ctxCloseTimer = 0; }
        return;
    }
    if (_ctxCloseTimer) return;
    _ctxCloseTimer = setTimeout(() => { _ctxCloseTimer = 0; if (!_ctxKeyboard) closeContextMenu('pre'); }, 150);
}, true);
function _ctxCloseDeeper(depth) {
    _ctxCancelHover();
    // hovering another row tears down the submenu holding focus:
    // refocus its parent row instead of stranding focus on <body>
    const stranded = _ctxMenus.find(m => m._depth > depth && m.contains(document.activeElement));
    // Focus two levels deep: that menu's parent row lives in another
    // menu being torn down too — refocus the ancestor row in the
    // deepest surviving menu instead of a disconnected node.
    const anchor = stranded && _ctxMenus.find(m => m._depth > depth
        && m._parentRow && m._parentRow._depth === depth);
    const parentRow = anchor ? anchor._parentRow
        : (stranded && stranded._parentRow);
    _ctxMenus = _ctxMenus.filter(m => {
        if (m._depth > depth) { m.remove(); return false; }
        return true;
    });
    if (parentRow && parentRow.isConnected) _ctxFocus(parentRow, _ctxKeyboard);
    document.querySelectorAll('.ctx-item[aria-expanded="true"]').forEach(r => {
        if (r._depth >= depth) r.setAttribute('aria-expanded', 'false');
    });
}
function _ctxItems(menu) {
    return [...menu.querySelectorAll(':scope > .ctx-item:not(.disabled)')];
}
function _ctxFocus(row, keyboard) {
    if (!row) return;
    // hover teardown refocusing the parent row must not flip a pointer
    // menu into keyboard mode (it then never auto-closes on mouse-away)
    _ctxKeyboard = keyboard !== false;
    if (_ctxCloseTimer) { clearTimeout(_ctxCloseTimer); _ctxCloseTimer = 0; }
    row.focus();
}
function _ctxOpenSub(row, focusFirst) {
    _ctxCancelHover();
    const depth = row._depth;
    _ctxCloseDeeper(depth);
    const sub = _buildContextMenu(row._item.items, depth + 1);
    sub.style.left = '0px'; sub.style.top = '0px';
    document.body.appendChild(sub);
    const r = row.getBoundingClientRect();
    const sr = sub.getBoundingClientRect();
    let x = r.right, y = r.top - 4;
    if (x + sr.width > window.innerWidth - 8) x = Math.max(8, r.left - sr.width - 2);
    if (y + sr.height > window.innerHeight - 8) y = Math.max(8, window.innerHeight - sr.height - 8);
    sub.style.left = x + 'px';
    sub.style.top = y + 'px';
    sub._parentRow = row;
    _ctxMenus.push(sub);
    row.setAttribute('aria-expanded', 'true');
    if (focusFirst) _ctxFocus(_ctxItems(sub)[0]);
    return sub;
}
function _ctxActivate(row) {
    const it = row._item;
    if (!it || it.disabled) return;
    if (it.items) { _ctxOpenSub(row, true); return; }
    if (!it.run) return;
    closeContextMenu();
    Promise.resolve().then(it.run).catch(err => console.error("context menu action failed:", err));
}
function _buildContextMenu(items, depth) {
    const menu = document.createElement('div');
    menu.className = 'ctx-menu' + (depth ? ' ctx-sub' : '');
    menu.setAttribute('role', 'menu');
    menu._depth = depth;
    items.forEach(it => {
        if (it.sep) {
            const sep = document.createElement('div');
            sep.className = 'ctx-sep';
            sep.setAttribute('role', 'separator');
            menu.appendChild(sep);
            return;
        }
        const row = document.createElement('div');
        row.className = 'ctx-item' + (it.disabled ? ' disabled' : '') + (it.items ? ' has-sub' : '');
        row.setAttribute('role', 'menuitem');
        row.tabIndex = -1;
        row._item = it;
        row._depth = depth;
        if (it.disabled) row.setAttribute('aria-disabled', 'true');
        if (it.items) {
            row.setAttribute('aria-haspopup', 'menu');
            row.setAttribute('aria-expanded', 'false');
        }
        row.innerHTML = `<span>${escapeHtml(it.label)}</span>` + (it.items ? '<span class="ctx-arrow" aria-hidden="true"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m9 6 6 6-6 6"/></svg></span>' : '');
        row.addEventListener('pointerleave', e => {
            if (e.pointerType === 'mouse' && _ctxHoverRow === row) _ctxCancelHover();
        });
        if (it.disabled) {
            row.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') _ctxHoverIntent(row, () => _ctxCloseDeeper(depth)); });
        } else if (it.items) {
            // mouseenter opens for pointer users; click toggles so touch
            // (which never hovers) can open and close submenus too
            row.addEventListener('pointerenter', e => { if (e.pointerType !== 'mouse') return; _ctxKeyboard = false; _ctxHoverIntent(row, () => _ctxOpenSub(row, false)); });
            row.addEventListener('click', ev => {
                ev.stopPropagation();
                _ctxCancelHover();
                if (row.getAttribute('aria-expanded') === 'true' && _ctxMenus.some(m => m._depth > depth)) _ctxCloseDeeper(depth);
                else _ctxOpenSub(row, false);
            });
        } else if (it.run) {
            row.addEventListener('pointerenter', e => { if (e.pointerType !== 'mouse') return; _ctxKeyboard = false; _ctxHoverIntent(row, () => _ctxCloseDeeper(depth)); });
            row.addEventListener('click', ev => {
                ev.stopPropagation();
                _ctxCancelHover();
                _ctxActivate(row);
            });
        }
        menu.appendChild(row);
    });
    return menu;
}
function showContextMenu(e, items) {
    e.preventDefault();
    e.stopPropagation();
    const invoker = document.activeElement;
    const keyboardOpen = !e.clientX && !e.clientY;
    const prevPre = _ctxPreFocus;
    closeContextMenu(false);
    _ctxPreFocus = keyboardOpen ? null
        : (invoker && invoker.closest && invoker.closest('.ctx-menu') ? prevPre : invoker);
    // keyboard open: restore to what had focus. Pointer open: restore to
    // the clicked control, not whatever unrelated field had focus before
    _ctxInvoker = keyboardOpen
        ? (invoker && invoker !== document.body ? invoker : null)
        : (e.target && e.target.closest ? e.target.closest('[data-ctx], [tabindex], button, a, input, select, textarea') : null);
    // several data-ctx hosts (history rows, log tags) aren't focusable:
    // make the invoker programmatically focusable or restore is a no-op
    if (_ctxInvoker && _ctxInvoker.tabIndex < 0 && !_ctxInvoker.hasAttribute('tabindex'))
        _ctxInvoker.tabIndex = -1;
    if (_ctxInvoker) {
        _ctxInvoker.setAttribute('aria-haspopup', 'menu');
        _ctxInvoker.setAttribute('aria-expanded', 'true');
    }
    const menu = _buildContextMenu(items, 0);
    menu.style.left = '0px';
    menu.style.top = '0px';
    document.body.appendChild(menu);
    const r = menu.getBoundingClientRect();
    let x = e.clientX, y = e.clientY;
    if (!x && !y && e.target && e.target.getBoundingClientRect) {
        // keyboard invocation (Menu key / Shift+F10) reports 0,0 — anchor
        // to the invoking element instead of the top-left corner
        const tr = e.target.getBoundingClientRect();
        x = tr.left; y = tr.bottom;
    }
    if (x + r.width > window.innerWidth - 8) x = Math.max(8, window.innerWidth - r.width - 8);
    if (y + r.height > window.innerHeight - 8) y = Math.max(8, window.innerHeight - r.height - 8);
    menu.style.left = x + 'px';
    menu.style.top = y + 'px';
    _ctxMenus = [menu];
    // keep the viewer meta expanded while its menu is open: losing :hover as the
    // cursor travels into the menu collapsed the box and yanked the tags down
    const meta = e.target && e.target.closest && e.target.closest('.gallery-viewer-meta');
    if (meta) meta.classList.add('menu-pin');
    _ctxRestoreScroll();
    // focus the first item so arrows/Enter work immediately; preventScroll
    // keeps the viewer tag box from jumping (see mousedown guard above)
    const first = _ctxItems(menu)[0];
    if (first) first.focus({ preventScroll: true });
}
document.addEventListener('mousedown', e => {
    // click-away: let the mousedown's natural focus win instead of
    // restoring the invoker and then being overridden to <body>. The
    // click that follows is swallowed once — dismissing a menu must not
    // also activate whatever was underneath it (Delete, a card, a tab).
    if (_ctxMenus.length && !(e.target.closest && e.target.closest('.ctx-menu'))) {
        closeContextMenu(false);
        if (e.button !== 0) return;
        const swallow = ev => {
            document.removeEventListener('click', swallow, true);
            if (ev.detail !== 0 && !(ev.target.closest && ev.target.closest('.ctx-menu'))) { ev.preventDefault(); ev.stopPropagation(); }
        };
        document.addEventListener('click', swallow, true);
        setTimeout(() => document.removeEventListener('click', swallow, true), 500);
    }
}, true);
// wheel, not scroll: background panes (log consoles, gallery autoscroll) fire
// scroll events on their own and would tear the menu down mid-hover
document.addEventListener('wheel', e => { if (!(e.target.closest && e.target.closest('.ctx-menu'))) closeContextMenu('pre'); }, { capture: true, passive: true });
document.addEventListener('keydown', e => {
    if (!_ctxMenus.length) return;
    const row = e.target.closest && e.target.closest('.ctx-item');
    if (e.key === 'Escape') {
        if (typeof _escBail === 'function' && _escBail(e)) return;
        // stopImmediate: other document capture Escape handlers (select
        // mode, tag selection) must not also fire on the same press
        e.preventDefault(); e.stopImmediatePropagation();
        // Escape peels one submenu level at a time, then closes
        const deepest = _ctxMenus[_ctxMenus.length - 1];
        if (deepest._depth > 0) {
            const parent = deepest._parentRow;
            _ctxCloseDeeper(deepest._depth - 1);
            _ctxFocus(parent && parent.isConnected ? parent : _ctxItems(_ctxMenus[0])[0]);
        } else closeContextMenu();
        return;
    }
    if (!row) return;
    const menu = row.closest('.ctx-menu');
    const items = _ctxItems(menu);
    const i = items.indexOf(row);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault(); e.stopPropagation();
        const d = e.key === 'ArrowDown' ? 1 : -1;
        _ctxFocus(items[(i + d + items.length) % items.length]);
    } else if (e.key === 'Home' || e.key === 'End') {
        e.preventDefault(); e.stopPropagation();
        _ctxFocus(e.key === 'Home' ? items[0] : items[items.length - 1]);
    } else if (e.key === 'ArrowRight' && row._item && row._item.items) {
        e.preventDefault(); e.stopPropagation();
        _ctxOpenSub(row, true);
    } else if (e.key === 'ArrowLeft' && menu._depth > 0) {
        e.preventDefault(); e.stopPropagation();
        const parent = menu._parentRow;
        _ctxCloseDeeper(menu._depth - 1);
        _ctxFocus(parent);
    } else if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); e.stopPropagation();
        _ctxActivate(row);
    } else if (e.key === 'Tab') {
        closeContextMenu();
    } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const hit = items.find((it, j) => j > i && it.textContent.trim().toLowerCase().startsWith(e.key.toLowerCase()))
            || items.find(it => it.textContent.trim().toLowerCase().startsWith(e.key.toLowerCase()));
        if (hit) { e.preventDefault(); _ctxFocus(hit); }
    }
}, true);

async function copyTextToClipboard(text, okMsg) {
    if (!text) { showToast("Nothing to copy", { warn: true, icon: WARN_ICON }); return; }
    try {
        await navigator.clipboard.writeText(text);
    } catch (err) {
        const holder = document.createElement('textarea');
        holder.value = text;
        holder.style.position = 'fixed';
        holder.style.opacity = '0';
        document.body.appendChild(holder);
        holder.select();
        let ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
        holder.remove();
        if (!ok) { showToast("Copy failed - browser refused clipboard access", { warn: true, icon: WARN_ICON }); return; }
    }
    showToast(okMsg || "Copied to clipboard", { icon: COPY_ICON });
}

function imageContextMenu(e, img, historyMode) {
    const stem = String(img.filename || "").replace(/\.[^.]+$/, "");
    const dict = normalizeTags(img.tags || {});
    const allTags = TAG_CATEGORIES.reduce((acc, c) => acc.concat(dict[c] || []), []);
    const catRank = c => (c === "metadata" ? TAG_CATEGORIES.length : TAG_CATEGORIES.indexOf(c));
    const catItems = TAG_CATEGORIES
        .filter(c => (dict[c] || []).length)
        .sort((a, b) => catRank(a) - catRank(b))
        .map(c => ({ label: CTX_CATEGORY_LABELS[c] || c, run: () => copyTextToClipboard(dict[c].map(cleanTagDisplay).join(", "), `Copied ${dict[c].length} ${CTX_CATEGORY_LABELS[c] || c} tag(s)`) }));
    showContextMenu(e, [
        ...(img.id && !historyMode
            ? [{ label: "Open image", run: () => openGalleryViewer(img.id, true) }, { sep: true }]
            : []),
        { label: "Copy", items: [
            { label: "Image hash", run: () => copyTextToClipboard(stem, "Copied image hash") },
            { label: "Image", run: () => copyToClipboard(fullImageUrl(img.filepath, img.filename), img.filename) },
            { label: "Tags", items: [
                { label: "All tags", run: () => copyTextToClipboard(allTags.map(cleanTagDisplay).join(", "), "Copied all tags") },
                ...(catItems.length ? [{ sep: true }, ...catItems] : []),
            ]},
        ]},
        { sep: true },
        { label: img.favourite ? "Unfavourite" : "Favourite", run: () => toggleImageFavourite(img, historyMode) },
        { label: "Delete", run: () => deleteImageFromMenu(img, historyMode) },
    ]);
}

async function toggleImageFavourite(img, historyMode) {
    try {
        if (historyMode || !img.id) {
            const r = await fetch("/api/gallery/favourite_by_name", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ filename: img.filename, filepath: img.filepath }) });
            const d = await r.json().catch(() => ({}));
            if (r.ok && d && d.success) img.favourite = d.favourite;
            else showToast("Favourite failed: " + ((d && d.error) || r.status), { warn: true, icon: WARN_ICON });
        } else {
            const r = await fetch("/api/gallery/favourite", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ id: img.id }) });
            const d = await r.json().catch(() => ({}));
            // server returns the new value; flipping locally on a 404/500
            // desynced the UI from disk until the next reload
            if (r.ok && d && d.success) img.favourite = d.favourite;
            else showToast("Favourite failed: " + ((d && d.error) || r.status), { warn: true, icon: WARN_ICON });
        }
    } catch (err) { console.error("favourite save failed:", err); }
    if (historyMode) { if (typeof renderImageHistory === "function") renderImageHistory(); }
    else loadGallery();
}

async function deleteImageFromMenu(img, historyMode) {
    if (!await customConfirm("Delete this image? It will be removed from disk.", "Delete")) return;
    const byName = historyMode || !img.id;
    try {
        const r = await fetch(byName ? "/api/gallery/delete_by_name" : "/api/gallery/delete", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(byName ? { filename: img.filename, filepath: img.filepath } : { id: img.id }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) { showToast("Delete failed: " + (d.error || r.status), { warn: true, icon: WARN_ICON }); return; }
        markDeleted(img.filepath, img.filename);
        if (typeof gallerySelected !== "undefined") { gallerySelected.delete(img.id); gallerySelected.delete(String(img.id)); if (typeof updateSelectBar === "function") updateSelectBar(); }
        // Capture focus identity BEFORE removing the card: removal drops
        // focus to <body>, after which the re-render snapshot sees
        // nothing and keyboard focus is stranded (ctx restore deferred).
        const grid = document.getElementById("galleryGrid");
        const focusSnap = !historyMode && grid && typeof _focusSnapshot === "function"
            ? _focusSnapshot(grid) : null;
        if (img.id) {
            const card = document.querySelector(`.gallery-card[data-id="${CSS.escape(String(img.id))}"]`);
            if (card) card.remove();
        }
        showToast(d.dedup_warning ? "Image deleted - duplicate cleanup will finish on Refresh" : "Image deleted", d.dedup_warning ? { warn: true, icon: WARN_ICON } : { icon: TRASH_ICON });
        if (historyMode) { if (typeof renderImageHistory === "function") renderImageHistory(); }
        else {
            await loadGallery();
            if (focusSnap && typeof _focusRestore === "function") {
                _focusRestore(grid, focusSnap);
                // last card deleted: empty state replaces the grid, so
                // there is no neighbour — land on its reset action
                if (document.activeElement === document.body) {
                    const reset = grid.querySelector('[data-action="reset-gallery-filters"]');
                    if (reset) reset.focus({ preventScroll: true });
                }
            }
        }
    } catch (err) { showToast("Delete failed: " + err.message, { warn: true, icon: WARN_ICON }); }
}

function historyImageContextMenu(e, filepath) {
    const all = (typeof imgHistFiltered !== "undefined" && imgHistFiltered.length) ? imgHistFiltered : (typeof imageHistory !== "undefined" ? imageHistory : []);
    const norm = p => { try { return String(p).split('/').map(decodeURIComponent).join('/'); } catch (_) { return String(p); } };
    const img = all.find(i => String(i.filepath || "").replace(/\\/g, '/') === norm(filepath));
    if (img) imageContextMenu(e, img, true);
}

function multiImageContextMenu(e, imgs, openImg, selectedIds) {
    const stems = imgs.map(img => String(img.filename || "").replace(/\.[^.]+$/, ""));
    const tagsOf = img => {
        const dict = normalizeTags(img.tags || {});
        return TAG_CATEGORIES.reduce((acc, c) => acc.concat(dict[c] || []), []).map(cleanTagDisplay).join(", ");
    };
    const n = imgs.length;
    showContextMenu(e, [
        ...(openImg && openImg.id
            ? [{ label: "Open image", run: () => openGalleryViewer(openImg.id, true) }, { sep: true }]
            : []),
        { label: `Copy ${n} images`, items: [
            { label: "Hashes", run: () => copyTextToClipboard(stems.join("\n"), `Copied ${n} hashes`) },
            { label: "Files", run: () => selectCopy() },
            { label: "Tags", run: () => copyTextToClipboard(imgs.map((img, i) => stems[i] + ": " + tagsOf(img)).join("\n"), `Copied tags for ${n} images`) },
        ]},
        { sep: true },
        { label: `Favourite ${(selectedIds && selectedIds.length) || n} images`, run: () => favouriteImagesBulk(imgs, selectedIds) },
        { label: `Delete ${n} images`, run: () => selectDelete() },
    ]);
}

async function favouriteImagesBulk(imgs, selectedIds) {
    // one idempotent set request over ALL selected ids (selection survives
    // pages; imgs is only the current page) — per-image toggles raced any
    // concurrent favourite change and could flip an image back off
    const todo = imgs.filter(img => img.id && !img.favourite);
    const targetIds = (selectedIds && selectedIds.length) ? selectedIds : todo.map(img => img.id);
    let done = 0;
    let missing = 0;
    let ok = !targetIds.length;
    if (targetIds.length) {
        try {
            const r = await fetch("/api/gallery/favourite_batch", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ ids: targetIds, favourite: true }) });
            const d = await r.json().catch(() => ({}));
            if (r.ok && d && d.success) {
                ok = true;
                const targetSet = new Set(targetIds.map(String));
                imgs.forEach(img => { if (targetSet.has(String(img.id))) img.favourite = d.favourite; });
                done = typeof d.flipped === "number" ? d.flipped : targetIds.length;
                missing = typeof d.missing === "number" ? d.missing : 0;
            }
        } catch (err) { console.error("favourite save failed:", err); }
    }
    showToast(`Favourited ${done} image${done === 1 ? "" : "s"}${missing ? ` (${missing} no longer exist)` : ""}`, ok ? undefined : { warn: true, icon: WARN_ICON });
    loadGallery();
}

function multiTagContextMenu(e) {
    const items = typeof tagSelItems === "function" ? tagSelItems() : [];
    const dims = typeof dimSelItems === "function" ? dimSelItems() : [];
    if (items.length + dims.length < 2) return false;
    const tags = items.map(i => i.tag);
    const siteful = items.filter(i => i.site);
    const menu = [];
    if (items.length) {
        menu.push(
            { label: `Copy ${items.length} tag${items.length === 1 ? "" : "s"}`, run: () => copyTextToClipboard(tags.map(cleanTagDisplay).join(", "), `Copied ${items.length} tag${items.length === 1 ? "" : "s"}`) },
            { sep: true },
            { label: `Favourite ${items.length} tag${items.length === 1 ? "" : "s"}`, disabled: !siteful.length, run: () => favouriteTagsBulk(siteful) },
            { sep: true },
            { label: "Search tags", items: [
                { label: "Exact match", run: () => searchGalleryTags(tags, true) },
                { label: "Substring", run: () => searchGalleryTags(tags, false) },
            ]});
    }
    if (dims.length) {
        if (menu.length) menu.push({ sep: true });
        menu.push({ label: `Copy ${dims.length} dimension${dims.length === 1 ? "" : "s"}`, run: () => copyTextToClipboard(dims.join(", "), `Copied ${dims.length} dimension${dims.length === 1 ? "" : "s"}`) });
    }
    showContextMenu(e, menu);
    return true;
}

// a multi-selection owns the right-click: anywhere in the window opens the
// bulk menu, not just on a selected pill/card. Capture phase so the element's
// own inline oncontextmenu never runs.
document.addEventListener('contextmenu', e => {
    if (e.target.closest && e.target.closest('.ctx-menu')) { e.preventDefault(); return; }
    if (e.target.closest && e.target.closest('input, textarea, select')) return;
    if (!(e.target.closest && e.target.closest('#Gallery, #History, .gallery-viewer-meta, #galleryViewer'))) return;
    if (document.querySelector('.tag-sel-on') && multiTagContextMenu(e)) {
        e.preventDefault(); e.stopPropagation(); return;
    }
    if (typeof gallerySelected === "undefined" || typeof galleryState === "undefined") return;
    const ids = [...gallerySelected.keys()].map(String);
    if (ids.length < 2) return;
    const imgs = ids.map(x => galleryState.images.find(i => String(i.id) === x)).filter(Boolean);
    if (imgs.length > 1) {
        const card = e.target.closest && e.target.closest('.gallery-card');
        const openImg = card ? galleryState.images.find(i => String(i.id) === String(card.dataset.id)) : null;
        e.preventDefault(); e.stopPropagation(); multiImageContextMenu(e, imgs, openImg, ids);
    }
}, true);

async function favouriteTagsBulk(pairs) {
    if (typeof _favoriteSeq !== "undefined") _favoriteSeq++; // pending toggle must not overwrite bulk
    let done = 0;
    for (const { tag, site } of pairs) {
        if (!site || (typeof isFavorite === "function" && isFavorite(site, tag))) continue;
        try {
            const r = await fetch("/api/favorites", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ site, tag, action: "add" }) });
            const d = await r.json().catch(() => ({}));
            if (r.ok && d && d.favorites) { favoriteTags = d.favorites; done++; }
        } catch (err) { console.error("favorites save failed:", err); }
    }
    renderHistory();
    renderFavorites();
    tagSelClear();
    showToast(`Favourited ${done} tag${done === 1 ? "" : "s"}`);
}

function tagContextMenu(e, tag, site) {
    if (!tag) return;
    if (e.target.closest && e.target.closest('.tag-sel-on') && multiTagContextMenu(e)) return;
    const fav = !!site && typeof isFavorite === "function" && isFavorite(site, tag);
    showContextMenu(e, [
        { label: "Copy tag", run: () => copyTextToClipboard(cleanTagDisplay(tag), "Copied tag") },
        { sep: true },
        { label: fav ? "Remove tag favourite" : "Favourite tag", disabled: !site, run: () => toggleFavorite(site, tag) },
        { sep: true },
        { label: "Search tag", items: [
            { label: "Exact match", run: () => searchGalleryTag(tag, true) },
            { label: "Substring", run: () => searchGalleryTag(tag, false) },
        ]},
        { label: "Add to queue", items: QUEUE_SITE_KEYS
            .map(s => ({ key: s, label: siteLabel(s) }))
            .sort((a, b) => a.label.localeCompare(b.label))
            .map(s => ({ label: s.label, run: () => queueHistoryEntry(s.key, tag) })) },
    ]);
}

function dimsContextMenu(e, w, h) {
    showContextMenu(e, [
        { label: "Search dimensions", run: () => searchGalleryDims(w, h) },
        { label: "Copy dimensions", run: () => copyTextToClipboard(w + "x" + h, "Copied dimensions") },
    ]);
}
