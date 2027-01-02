let globalNetConfig = { "proxy_url": "", "use_proxy": false, "verify_tls": true, "dedup_enabled": true };
var workerRunning = {};
// REMS_BASE_PATH support: the reverse proxy strips the subpath before the app
// sees it, so the browser must prefix every same-origin URL itself. The server
// injects window.REMS_BASE into the page; empty means root deployment.
const BASE = document.querySelector('meta[name="rems-base"]')?.content || window.REMS_BASE || "";
const withBase = p => BASE && typeof p === "string" && p.startsWith("/") && p !== BASE && !p.startsWith(BASE + "/") ? BASE + p : p;
// cycle28: initial hidden state lives in .u-hidden, not inline style,
// so visibility reads must use computed display (inline '' != visible)
const displayOf = el => el ? getComputedStyle(el).display : 'none';
const stripBase = u => BASE && typeof u === "string" && (u === BASE || u.startsWith(BASE + "/")) ? u.slice(BASE.length) : u;
// one hook covers every fetch() call in script.js, planning.js, ux.js, jxl.js
if (BASE) {
    const _origFetch = window.fetch.bind(window);
    window.fetch = (input, init) => _origFetch(typeof input === "string" ? withBase(input) : input, init);
}
let queuedCounts = {}; // site -> waiting entries, tracked so START can kick off the queue
// The HTML carries the on-disk effects choice so startup cannot reset it.
const initialEffects = document.querySelector('meta[name="rems-performance-mode"]');
let uiConfig = {performance_mode: initialEffects && initialEffects.content === 'full' ? 'full' : 'lite'};
let currentActiveTheme = 'dark';

// localStorage throws when blocked (private mode / file://) — a crash here kills the whole script
function storeGet(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
function storeSet(key, val) { try { localStorage.setItem(key, val); } catch (e) {} }
// serialize async ops in issue order (wire order = issue order); a failed
// op never poisons the chain for the next one
function _promiseChain() {
    let chain = Promise.resolve();
    return function(op) {
        const run = chain.then(op, op);
        chain = run.catch(function() {});
        return run;
    };
}
// Effects are persisted by /api/ui_config in database/ui_config.json.
function lightweightUI() { return uiConfig.performance_mode !== 'full'; }
// explicit behavior:'smooth' overrides the CSS reduced-motion guard, so
// keyboard/programmatic scrolls must ask here (wheel handler already did)
function scrollBehavior() {
    return lightweightUI() || (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) ? 'auto' : 'smooth';
}
// enhanced-select label/aria sync WITHOUT dispatching change (setSelectValue
// dispatches; programmatic applies/rollbacks must not re-enter save handlers)
function syncEnhancedSelect(sel) {
    const wrap = sel && sel.closest ? sel.closest('.custom-select') : null;
    if (!wrap) return;
    const label = wrap.querySelector('.cs-label');
    const opt = sel.options[sel.selectedIndex];
    if (label && opt) label.textContent = opt.textContent;
    wrap.querySelectorAll('.cs-item').forEach((it, i) => {
        it.classList.toggle('active', i === sel.selectedIndex);
        it.setAttribute('aria-selected', String(i === sel.selectedIndex));
    });
    const trigger = wrap.querySelector('.cs-trigger');
    if (trigger && label) {
        const purpose = wrap.dataset.purpose || '';
        trigger.setAttribute('aria-label', purpose ? `${purpose}: ${label.textContent}` : label.textContent);
    }
}
function applyPerformanceMode() {
    document.documentElement.dataset.effects = lightweightUI() ? 'lite' : 'full';
    const select = document.getElementById('performanceMode');
    if (select) { select.value = lightweightUI() ? 'lite' : 'full'; syncEnhancedSelect(select); }
}
// one serialized lane for partial ui_config patches — whole-object POSTs
// re-sent stale keys and clobbered newer saves from other lanes
const _queueUiConfigSave = _promiseChain();
function saveUiConfigPatch(patch) {
    return _queueUiConfigSave(async () => {
        const r = await fetch("/api/ui_config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch) });
        if (!r.ok) throw new Error("ui_config save failed");
    });
}
let performanceModeRevision = 0;
let _performanceSaved = uiConfig.performance_mode;
const _queuePerformanceModeSave = _promiseChain();
async function savePerformanceMode() {
    const mode = document.getElementById('performanceMode').value === 'full' ? 'full' : 'lite';
    const seq = ++performanceModeRevision;
    uiConfig.performance_mode = mode;
    applyPerformanceMode();
    // Serialize rapid changes, and save just this preference to durable config.
    const save = _queuePerformanceModeSave(async () => {
        const response = await fetch('/api/ui_config', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({performance_mode: mode}) });
        if (!response.ok) throw new Error('Save failed');
        _performanceSaved = mode;
    });
    try {
        await save;
    } catch (error) {
        // only the latest flip rolls back, to the last saved mode — a
        // failed save must not leave the UI running an unsaved mode that
        // silently reverts on reload (mirrors _saveAppearance)
        if (seq === performanceModeRevision) {
            uiConfig.performance_mode = _performanceSaved;
            applyPerformanceMode();
            showToast('Could not save performance mode. Please try again.', {warn:true});
        }
    }
    try { trimViewerCaches(); } catch (error) { console.warn('Viewer cache cleanup failed', error); }
}
applyPerformanceMode();
// fullscreen keybind (default F11) in the pywebview desktop shell — plain
// browsers have no window.pywebview, so we bail out and let their native key handle it
document.addEventListener("keydown", function (e) {
    if (e.key.toLowerCase() !== String(uiConfig.fullscreen_key || "F11").toLowerCase() || !window.pywebview || !window.pywebview.api) return;
    // a printable key assigned before this guard must not eat typing
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || "")) && !/^F\d{1,2}$/.test(e.key)) return;
    e.preventDefault();
    window.pywebview.api.toggle_fullscreen();
});
// CSS gives every scroller scroll-behavior:smooth; programmatic position
// restores/tail-follow must be instant or they animate and fight the user
function jumpScroll(el, top) {
    if (!el) return;
    const prev = el.style.scrollBehavior;
    el.style.scrollBehavior = "auto";
    el.scrollTop = top;
    el.style.scrollBehavior = prev;
}
// Mouse-wheel smoothing: CSS scroll-behavior only smooths programmatic scrolls,
// the wheel itself jumps in WebKitGTK — so ease every scroller toward its target.
(function () {
    const anim = new WeakMap();
    function scrollableAncestor(el) {
        while (el && el !== document.documentElement && el.nodeType === 1) {
            const oy = getComputedStyle(el).overflowY;
            if ((oy === "auto" || oy === "scroll") && el.scrollHeight > el.clientHeight + 1) return el;
            el = el.parentElement;
        }
        return null;
    }
    document.addEventListener("wheel", function (e) {
        if (lightweightUI() || (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) || e.defaultPrevented || e.ctrlKey || e.metaKey || e.shiftKey) return;
        if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
        if (e.target.closest && e.target.closest("#galleryViewer")) return; // viewer owns wheel (Ctrl zoom / plain nav)
        const el = scrollableAncestor(e.target);
        if (!el) return;
        let dy = e.deltaY;
        if (e.deltaMode === 1) dy *= 40; else if (e.deltaMode === 2) dy *= el.clientHeight;
        const max = el.scrollHeight - el.clientHeight;
        let s = anim.get(el);
        if (!s) { s = { raf: 0, pos: 0, target: 0 }; anim.set(el, s); }
        if (!s.raf) { s.pos = el.scrollTop; s.target = el.scrollTop; }
        const next = Math.max(0, Math.min(max, s.target + dy));
        if (next === s.target && !s.raf) return; // already at the edge: let it chain naturally
        e.preventDefault();
        s.target = next;
        if (s.raf) return;
        el.style.scrollBehavior = "auto";
        const step = function () {
            const diff = s.target - s.pos;
            if (Math.abs(diff) < 0.5) {
                el.scrollTop = s.target;
                s.raf = 0;
                el.style.scrollBehavior = "";
                return;
            }
            s.pos += diff * 0.2;
            el.scrollTop = s.pos;
            s.raf = requestAnimationFrame(step);
        };
        s.raf = requestAnimationFrame(step);
    }, { passive: false });
})();
// history rows already played their slide-in once; re-renders must not replay it
const _histAnimated = new Set();
function histRowKey(img) { return String(img.filepath || img.filename || ""); }
function markHistRowsAnimated(rows) {
    const ui = document.getElementById("imageHistoryUI");
    if (!ui || ui.offsetParent === null) return; // hidden tab: animation hasn't played yet
    rows.forEach(img => _histAnimated.add(histRowKey(img)));
}
// layered Escape: capture-phase layer handlers (select-mode, viewer, tag
// selection) must yield when a higher layer (dropdown, custom-select,
// autosuggest, color popover, date picker, queue list) is open — one
// press peels exactly one layer
// One named layer map for every Escape handler: handlers ask which
// layers above them are open instead of hand-rolling selector lists
// that drift (ctx-menu over the JXL modal used to close the modal).
const _ESC_LAYERS = {
    confirm: '.custom-confirm-overlay',
    ctx: '.ctx-menu',
    customSelect: '.custom-select.open',
    galleryDropdown: '.gallery-dropdown-menu.open',
    colorPop: '.color-pop',
    datePicker: '.hp-picker',
    queueList: '.queue-list[style*="block"]',
    jxlModal: '#jxlCompareModal:not([hidden])',
};
function _escLayerOpen(name) {
    if (name === 'autosuggest')
        return [...document.querySelectorAll('.autosuggest-item')].some(i => i.offsetParent !== null);
    const sel = _ESC_LAYERS[name];
    return !!sel && !!document.querySelector(sel);
}
function _escAnyOpen(...names) { return names.some(_escLayerOpen); }
function _topEscLayerOpen() {
    return _escAnyOpen('galleryDropdown', 'customSelect', 'colorPop',
        'datePicker', 'queueList', 'jxlModal', 'autosuggest');
}
function _escBail(e) { return e.isComposing || e.repeat || e.ctrlKey || e.altKey || e.metaKey; }
// innerHTML re-renders (gallery/history/favorites) replace the focused
// node and strand keyboard focus on <body> — snapshot identity before,
// restore the equivalent node after, only if focus actually fell to body
function _focusSnapshot(container) {
    const ae = document.activeElement;
    if (!ae || !container || !container.contains(ae)) return null;
    // A tag/artist chip inside a history row is itself [data-ctx], but
    // the same chip repeats across rows — identity must be the row,
    // with the chip remembered via action+arg for the inner restore.
    const host = ae.closest
        ? (ae.closest('.image-card-log')
           || ae.closest('.gallery-card, [data-ctx], [data-sel-tag]'))
        : null;
    if (!host) return null;
    // Neighbour fallback counts only hosts of the same kind: history
    // rows contain nested [data-ctx] tag hosts, so a flat index would
    // land inside the wrong row after a delete.
    const kind = host.classList.contains('gallery-card') ? '.gallery-card'
        : host.classList.contains('image-card-log') ? '.image-card-log'
        : host.hasAttribute('data-sel-tag') ? '[data-sel-tag]' : '[data-ctx]';
    const peers = [...container.querySelectorAll(kind)];
    return { id: host.dataset.id || '',
             historyId: host.dataset.historyId && host.dataset.historyId !== '0'
                 ? host.dataset.historyId : '',
             ctx: host.dataset.ctx || '',
             arg: (ae.dataset && ae.dataset.arg) || host.dataset.arg || '',
             arg2: (ae.dataset && ae.dataset.arg2) || host.dataset.arg2 || '',
             selTag: host.dataset.selTag || '', selSite: host.dataset.selSite || '',
             kind, index: peers.indexOf(host),
             action: ae.dataset ? (ae.dataset.action || '') : '' };
}
function _focusRestore(container, snap) {
    if (!snap || !container || document.activeElement !== document.body) return;
    const hosts = [...container.querySelectorAll('.gallery-card, .image-card-log, [data-ctx], [data-sel-tag]')];
    // Exact equivalent first; if the action deleted it (context-menu
    // Delete / remove-from-history), land on the neighbour that took
    // its place instead of stranding keyboard focus on <body>.
    const peers = snap.kind ? [...container.querySelectorAll(snap.kind)] : hosts;
    const host = hosts.find(h =>
        (snap.id && h.dataset.id === snap.id) ||
        (snap.historyId && h.dataset.historyId === snap.historyId) ||
        (snap.ctx && h.dataset.ctx === snap.ctx && h.dataset.arg === snap.arg && h.dataset.arg2 === snap.arg2) ||
        (snap.selTag && h.dataset.selTag === snap.selTag && h.dataset.selSite === snap.selSite))
        || peers[Math.min(Math.max(snap.index || 0, 0), peers.length - 1)];
    if (!host) return;
    const inner = snap.action
        ? [...host.querySelectorAll(`[data-action="${CSS.escape(snap.action)}"]`)]
            .find(el => !snap.arg
                || ((el.dataset.arg || '') === snap.arg
                    && (el.dataset.arg2 || '') === snap.arg2))
        : null;
    const target = inner || host;
    if (target.tabIndex < 0 && !target.hasAttribute('tabindex')) target.tabIndex = -1;
    target.focus({ preventScroll: true });
}
function escapeHtml(str) {
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

const TAG_CATEGORIES =["artist", "character", "copyright", "metadata", "outfit", "group", "hair", "eyes", "mangaka", "game", "theme", "source", "meta", "vtuber", "series", "studio", "tag"];
const RATING_INPUT_BY_WORKER = {dan:'danRating', gelbooru:'gelbooruRating', gsbooru:'gsbooruRating', kona:'konaRating', yande:'yandeRating', sankaku:'sankakuRating', nekosapi:'nekosapiRating', nekosia:'nekosiaRating', pixiv:'pixivRating'};

function getTagCategoryClass(cat) {
    return 'tag-' + cat;
}

function categorizeTag(tag) {
    let t = tag.toLowerCase().trim();
    for (let i = 0; i < TAG_CATEGORIES.length; i++) {
        let prefix = TAG_CATEGORIES[i] + ':';
        if (t.startsWith(prefix)) return TAG_CATEGORIES[i];
    }
    return "tag";
}

function normalizeTags(tagsInput) {
    if (Array.isArray(tagsInput)) {
        let result = {};
        TAG_CATEGORIES.forEach(c => result[c] = []);
        tagsInput.forEach(t => {
            let cat = categorizeTag(t);
            let clean = t;
            let prefix = cat + ':';
            if (t.toLowerCase().startsWith(prefix)) clean = t.substring(prefix.length);
            result[cat].push(clean);
        });
        return result;
    }
    if (tagsInput && typeof tagsInput === 'object') {
        let result = {};
        TAG_CATEGORIES.forEach(c => result[c] = []);
        TAG_CATEGORIES.forEach(c => {
            if (tagsInput[c] && Array.isArray(tagsInput[c])) {
                result[c] = tagsInput[c];
            }
        });
        let known = new Set(TAG_CATEGORIES);
        Object.keys(tagsInput).forEach(k => {
            if (!known.has(k) && Array.isArray(tagsInput[k])) {
                result[k] = tagsInput[k];
            }
        });
        return result;
    }
    let result = {};
    TAG_CATEGORIES.forEach(c => result[c] = []);
    return result;
}

// standalone lowercase roman numerals (iii -> III); runs before first-letter cap
// so "iii" doesn't become "Iii". Validated roman so "filmi"/"cd-ish" junk is safe.
const _ROMAN_RE = /^m{0,4}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$/;
// leading "-" (exclude markers) must not block the first-letter cap: -kafka -> -Kafka
function cleanTagDisplay(t) { let s = String(t || "").replace(/\\[uU]([0-9a-fA-F]{4})/g, (_, h) => String.fromCharCode(parseInt(h, 16))); if (/\p{L}/u.test(s)) s = s.replace(/_/g, ' '); const s2 = s.replace(/\b([ivxlcdm]+)\b/g, m => (m === m.toLowerCase() && m.length > 0 && _ROMAN_RE.test(m)) ? m.toUpperCase() : m); return s2.replace(/^([^\p{L}]*)(\p{L})/u, (_, pre, c) => pre + c.toUpperCase()).replace(/\.([a-z])/g, (_, c) => '.' + c.toUpperCase()).replace(/\(([a-z])/g, (_, c) => '(' + c.toUpperCase()).replace(/:([ ]*)([a-z])/g, (_, sp, c) => ':' + sp + c.toUpperCase()); }
// history rows & queue pills: zero is comma-joined; free-text/pick sites
// (anime_dl, eshuushuu, pixiv, nekosapi) keep spaces INSIDE one tag
// — only comma-split them; underscore-joined boorus are space-joined, split on
// spaces and commas. Each tag gets its own first-letter cap.
const NOSPACE_SPLIT_SITES = ["anime_dl", "eshuushuu", "pixiv", "nekosapi", "zero"];
function displayTagList(raw, site) {
    const s = String(raw || "").trim();
    if (!s) return "";
    const parts = NOSPACE_SPLIT_SITES.includes(String(site || "")) ? s.split(/,/) : s.split(/[\s,]+/);
    return parts.filter(Boolean).map(cleanTagDisplay).join(", ");
}
// canonical keys -> the exact names the worker tab buttons use (index.html)
const SITE_DISPLAY_NAMES = { anime_dl: "Anime DL", dan: "Danbooru", eshuushuu: "E-Shuushuu", gelbooru: "Gelbooru", gsbooru: "Gsbooru", kona: "Konachan", neko: "Nekos", nekos_life: "Nekos.life", nekosapi: "NekosAPI", nekosia: "Nekosia", pixiv: "Pixiv", rule34: "Rule34", safe: "Safebooru", sankaku: "Sankaku", x: "X (Twitter)", yande: "Yande.re", zero: "Zerochan" };
function siteLabel(site) {
    const s = site || "unknown";
    if (SITE_DISPLAY_NAMES[s]) return SITE_DISPLAY_NAMES[s];
    return (s === "dan" ? "Danbooru" : s === "eshuushuu" ? "e-shuushuu" : s.replace(/_/g, " ")).replace(/(^|[\s-])([a-z])/g, (_, sep, c) => sep + c.toUpperCase());
}
// progress fills are real progressbars for assistive tech, not just divs
function setProgressFill(fill, pct) {
    if (!fill) return;
    const v = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
    fill.style.width = v + "%";
    fill.setAttribute("role", "progressbar");
    fill.setAttribute("aria-valuemin", "0");
    fill.setAttribute("aria-valuemax", "100");
    fill.setAttribute("aria-valuenow", String(v));
}
// classify rating from a lowercase path+tag haystack and site name — the
// single rule set behind the log card, history row and viewer badges
function classifyRating(pLow, siteLower) {
    const NSFW = {label: "NSFW", fg: "#e74c3c", bg: "rgba(231, 76, 60, 0.15)", rating: "explicit"};
    const QUES = {label: "Questionable", fg: "#f39c12", bg: "rgba(243, 156, 18, 0.15)", rating: "questionable"};
    const SENS = {label: "Sensitive", fg: "#9b59b6", bg: "rgba(155, 89, 182, 0.15)", rating: "sensitive"};
    const SAFE = {label: "Safe", fg: "#2ecc71", bg: "rgba(46, 204, 113, 0.15)", rating: "safe"};
    if (siteLower === "rule34" || pLow.includes('rule34')) return NSFW;
    if (pLow.includes('nsfw') || pLow.includes('explicit') || pLow.includes('rating:e')) return NSFW;
    if (pLow.includes('/r18g/')) return NSFW;
    if (pLow.includes('/r18/')) return QUES;
    if (pLow.includes('/sensitive') || pLow.includes('rating:sensitive') || /(^|[^a-z])sexually_suggestive([^a-z]|$)/.test(pLow)) return SENS;
    if (/(^|[^a-z])(moderate|questionable)([^a-z]|$)/.test(pLow) || pLow.includes('rating:q')) return QUES;
    if (/(^|[^a-z])(safe|general)([^a-z]|$)/.test(pLow) || pLow.includes('rating:s') || pLow.includes('rating:g') || pLow.includes('safebooru')) return SAFE;
    return null;
}

// ponytail: focusing any limit box selects its value — one handler, every worker
let _selBox = null, _selAt = 0;
document.addEventListener("focusin", e => { if (e.target && e.target.matches('input[type="number"]')) { _selBox = e.target; _selAt = Date.now(); try { e.target.select(); } catch (_) {} } });
// ponytail: the mouseup ending the click clears the select-all — swallow it only while fresh, so later drag-selects still work
document.addEventListener("mouseup", e => { if (e.target !== _selBox) { _selBox = null; return; } if (Date.now() - _selAt < 1000) e.preventDefault(); _selBox = null; });

// Persian / Arabic-Indic digits -> ASCII. Replacement is 1:1 in length, so
// caret offsets never move.
function faToEnDigits(s) {
    return String(s)
        .replace(/[\u06F0-\u06F9]/g, d => String.fromCharCode(d.charCodeAt(0) - 0x06F0 + 0x30))
        .replace(/[\u0660-\u0669]/g, d => String.fromCharCode(d.charCodeAt(0) - 0x0660 + 0x30));
}
const _FA_DIGIT_RE = /[\u06F0-\u06F9\u0660-\u0669]/;
// capture phase: convert before the element's own input handlers run, so
// autosuggest/search handlers never see the raw Persian digits
document.addEventListener("input", function (e) {
    const el = e.target;
    if (!el || el.tagName !== "INPUT" || !el.value || !_FA_DIGIT_RE.test(el.value)) return;
    el.value = faToEnDigits(el.value);
    try { el.setSelectionRange(el.selectionStart, el.selectionEnd); } catch (_) {}
}, true);
// number inputs drop non-ASCII digits before they ever land — catch at keydown
document.addEventListener("keydown", function (e) {
    const el = e.target;
    if (!el || el.tagName !== "INPUT" || el.type !== "number" || !e.key || !_FA_DIGIT_RE.test(e.key)) return;
    e.preventDefault();
    try {
        if (!document.execCommand("insertText", false, faToEnDigits(e.key))) el.value = (el.value || "") + faToEnDigits(e.key);
    } catch (_) { el.value = (el.value || "") + faToEnDigits(e.key); }
});

// Streamline heart (web/icons/heart.svg): one asset, both states via paint
const HEART_PATH = "M16 5c0 -2.20914 -1.7909 -4 -4 -4 -2.20914 0 -4 1.79086 -4 4 0 -2.20914 -1.79086 -4 -4 -4S0 2.79086 0 5c0 6.5 8 10 8 10s8 -3.5 8 -10Z";
function heartIcon(filled) {
    const paint = filled
        ? 'fill="currentColor" stroke="none"'
        : 'fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"';
    return `<svg class="icon" viewBox="-1 -1 18 18" data-grid="18" aria-hidden="true" focusable="false"><path ${paint} d="${HEART_PATH}"/></svg>`;
}

// One stroke icon set (24 grid, currentColor) for glyphs that used to be
// text/emoji characters — same optical size in every font/platform.
const _icon24 = inner => `<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${inner}</svg>`;
const ICON_X = _icon24('<path d="M6 6l12 12M18 6L6 18"/>');
const ICON_PLAY = `<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="currentColor" aria-hidden="true" focusable="false"><path d="M8 5.14v13.72c0 .8.87 1.3 1.56.88l10.5-6.86a1.04 1.04 0 0 0 0-1.76L9.56 4.26A1.03 1.03 0 0 0 8 5.14Z"/></svg>`;
const ICON_CHEV_D = _icon24('<path d="m6 9 6 6 6-6"/>');
const ICON_CHEV_L = _icon24('<path d="m15 6-6 6 6 6"/>');
const ICON_CHEV_R = _icon24('<path d="m9 6 6 6-6 6"/>');
const ICON_CHEVS_L = _icon24('<path d="m11 6-6 6 6 6"/><path d="m18 6-6 6 6 6"/>');
const ICON_CHEVS_R = _icon24('<path d="m6 6 6 6-6 6"/><path d="m13 6 6 6-6 6"/>');
const ICON_PAUSE = `<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="currentColor" aria-hidden="true" focusable="false"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>`;
const ICON_VOL_X = _icon24('<path d="M11 5 6.5 9H3v6h3.5L11 19V5Z" fill="currentColor" stroke="none"/><path d="m16 9.5 5 5M21 9.5l-5 5"/>');
const ICON_VOL_1 = _icon24('<path d="M11 5 6.5 9H3v6h3.5L11 19V5Z" fill="currentColor" stroke="none"/><path d="M15.5 9.5a4 4 0 0 1 0 5"/>');
const ICON_VOL_2 = _icon24('<path d="M11 5 6.5 9H3v6h3.5L11 19V5Z" fill="currentColor" stroke="none"/><path d="M15.5 9.5a4 4 0 0 1 0 5"/><path d="M18 7a7.5 7.5 0 0 1 0 10"/>');


// viewer/log/history tag pill -> gallery search: clean form, quoted (exact),
// trailing comma so more terms can follow; user lands on the Gallery tab
function searchGalleryTag(raw, exact = true) {
    const s = document.getElementById('gallerySearch');
    const t = cleanTagDisplay(raw);
    if (s) s.value = exact ? '"' + t + '",' : t;
    openTab('Gallery');
    closeGalleryViewer();
    loadGallery(1);
}

// dims pill click: both dimensions exact — h:/w: tokens from the same box
function searchGalleryDims(w, h) {
    const s = document.getElementById('gallerySearch');
    if (s) s.value = 'h:' + h + ' w:' + w;
    openTab('Gallery');
    closeGalleryViewer();
    loadGallery(1);
}

function renderCategorizedTags(tagsInput, clickable, img) {
    let tagsDict = normalizeTags(tagsInput);
    let html = '';
    const seenTags = new Set();
    TAG_CATEGORIES.forEach(cat => {
        if (cat === "artist") return;
        let tags = tagsDict[cat] || [];
        tags.forEach(t => {
            let display = cleanTagDisplay(t);
            const dedupeKey = display.toLowerCase();
            if (seenTags.has(dedupeKey)) return;
            seenTags.add(dedupeKey);
            let cls = getTagCategoryClass(cat);
            const ctxAttr = ` data-ctx="tag-ctx" data-arg="${escapeHtml(t)}" data-arg2="${escapeHtml((img && img.site) || "")}"`;
            const selAttr = ` data-sel-tag="${escapeHtml(t)}" data-sel-site="${escapeHtml((img && img.site) || "")}"`;
            if (clickable) {
                html += `<span class="g-tag-pill ${cls}" aria-pressed="false" data-action="search-tag"${ctxAttr}${selAttr}>${escapeHtml(display)}</span>`;
            } else {
                html += `<span class="g-tag-pill ${cls}"${ctxAttr}${selAttr}>${escapeHtml(display)}</span>`;
            }
        });
    });
    // pixel dims trail the tag pills (-1 sentinel rows hide; click filters)
    const dw = Number(img && img.width), dh = Number(img && img.height);
    if (dw > 0 && dh > 0) {
        html += `<span class="g-tag-pill tag-dims" aria-pressed="false" data-sel-dims="${dw}x${dh}" data-action="search-dims" data-ctx="dims-ctx" data-arg="${dw}" data-arg2="${dh}" >${dw}&times;${dh}</span>`;
    }
    return html;
}

if (window.matchMedia) {
    const themeQuery = window.matchMedia('(prefers-color-scheme: dark)');
    const changeTheme = e => { if (uiConfig.theme_mode === 'system') applyRenderTheme(e.matches ? 'dark' : 'light'); };
    if (themeQuery.addEventListener) themeQuery.addEventListener('change', changeTheme);
    else if (themeQuery.addListener) themeQuery.addListener(changeTheme);
}

async function loadUIConfig() {
    try {
        const modeRevision = performanceModeRevision;
        const appearanceRevision = {..._appearanceRevision};
        let resp = await fetch("/api/ui_config");
        if (!resp.ok) throw new Error('Could not load UI settings');
        const loaded = await resp.json();
        // A startup response must not undo a dropdown change made while loading.
        if (modeRevision !== performanceModeRevision) loaded.performance_mode = uiConfig.performance_mode;
        // A startup GET must not undo appearance flips made while it flew;
        // untouched keys seed the rollback baseline from the loaded value.
        for (const key of ["theme_mode", "surface_style"]) {
            if (appearanceRevision[key] !== _appearanceRevision[key]) loaded[key] = uiConfig[key];
            else {
                loaded[key] = _normalizeAppearance(key, loaded[key]);
                _appearanceSaved[key] = loaded[key];
            }
        }
        uiConfig = loaded;
        if (modeRevision === performanceModeRevision)
            _performanceSaved = uiConfig.performance_mode === 'full' ? 'full' : 'lite';
        applyPerformanceMode();
        applySurfaceStyle(uiConfig.surface_style);
        applyConsoleBlur(uiConfig.console_blur);
        const fk = document.getElementById("fullscreenKey");
        if (fk) fk.value = uiConfig.fullscreen_key || "F11";
        const zs = document.getElementById("viewerZoomStep");
        if (zs) zs.value = uiConfig.viewer_zoom_pct !== undefined ? uiConfig.viewer_zoom_pct : 15;
        const ps = document.getElementById("viewerPostSharpen");
        if (ps) ps.checked = uiConfig.viewer_post_sharpen === true;
        const hdrBox = document.getElementById("viewerHdr");
        if (hdrBox) hdrBox.checked = uiConfig.viewer_hdr !== false;
        window.__viewerHdrEnabled = uiConfig.viewer_hdr !== false;
        const zpSel = document.getElementById("zoomPersistence");
        if (zpSel) zpSel.value = ["keep", "per-image"].includes(uiConfig.zoom_persistence)
            ? uiConfig.zoom_persistence : "autofit";
        const intentSel = document.getElementById("viewerIntent");
        if (intentSel) intentSel.value =
            uiConfig.viewer_rendering_intent === "perceptual" ? "perceptual" : "relative";
        const hdrStatus = document.getElementById("viewerHdrStatus");
        if (hdrStatus && typeof viewerPipelineStatus === 'function')
            hdrStatus.textContent = viewerPipelineStatus().text;
            if (typeof webgpuStatusText === 'function')
                webgpuStatusText().then(t => { hdrStatus.textContent += ' ' + t; });
        await syncBlurSettings();

        let radio = document.querySelector(`input[name="themeMode"][value="${CSS.escape(String(uiConfig.theme_mode ?? ""))}"]`);
        if (radio) radio.checked = true;

        let resolvedTheme = uiConfig.theme_mode;
        if (resolvedTheme === 'system') {
            resolvedTheme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
        }
        applyRenderTheme(resolvedTheme);
        renderWallpaperGrid();
        if (window.requestIdleCallback) requestIdleCallback(preloadWallpapers, { timeout: 5000 });
        else setTimeout(preloadWallpapers, 3000);
    } catch(e) { console.error("Error loading UI config", e); }
}

function viewerZoomPctInput() {
    const zs = document.getElementById("viewerZoomStep");
    const v = zs ? parseFloat(zs.value) : NaN;
    return (isFinite(v) && v > 0 && v <= 100) ? v : 15; // speed is >0 by definition; 0 would freeze zoom
}
function saveViewerZoomStep() {
    uiConfig.viewer_zoom_pct = viewerZoomPctInput();
    const zs = document.getElementById("viewerZoomStep");
    if (zs) zs.value = uiConfig.viewer_zoom_pct;
    saveUiConfigPatch({viewer_zoom_pct: uiConfig.viewer_zoom_pct}).catch(() => showToast("Could not save zoom step.", {warn:true}));
}
function saveViewerPostSharpen() {
    const ps = document.getElementById("viewerPostSharpen");
    uiConfig.viewer_post_sharpen = !!(ps && ps.checked);
    saveUiConfigPatch({viewer_post_sharpen: uiConfig.viewer_post_sharpen})
        .catch(() => showToast("Could not save post-sharpening.", {warn:true}));
    // Repaint with the new setting: drop cached rasters so the next
    // paint re-renders instead of blitting the previous variant.
    clearViewerFitRaster();
    if (window.viewerGpuLanczosTiled) window.viewerGpuLanczosTiled.release();
    scheduleViewerPaint();
}
function saveViewerHdr() {
    const box = document.getElementById("viewerHdr");
    uiConfig.viewer_hdr = !!(box && box.checked);
    window.__viewerHdrEnabled = uiConfig.viewer_hdr;
    saveUiConfigPatch({viewer_hdr: uiConfig.viewer_hdr})
        .catch(() => showToast("Could not save HDR setting.", {warn:true}));
    // Canvas tone mapping is fixed at context creation; the new
    // setting applies from the next app load.
    showToast("HDR " + (uiConfig.viewer_hdr ? "on" : "off") +
        " — applies on next app load.");
}
function saveViewerIntent() {
    const sel = document.getElementById("viewerIntent");
    const v = sel && sel.value === "perceptual" ? "perceptual" : "relative";
    uiConfig.viewer_rendering_intent = v;
    saveUiConfigPatch({viewer_rendering_intent: v})
        .catch(() => showToast("Could not save rendering intent.", {warn:true}));
}
function saveFilenameTemplate() {
    const el = document.getElementById("filenameTemplate");
    const v = el ? el.value.trim() : "";
    uiConfig.filename_template = v;
    saveUiConfigPatch({filename_template: v})
        .catch(() => showToast("Could not save filename template.", {warn:true}));
}
function saveTagBlacklistMode() {
    const el = document.getElementById("tagBlacklistMode");
    const v = el && el.value === "mark" ? "mark" : "hide";
    uiConfig.tag_blacklist_mode = v;
    saveUiConfigPatch({tag_blacklist_mode: v})
        .catch(() => showToast("Could not save blacklist mode.", {warn:true}));
}
async function downloadLibraryBackup() {
    const r = await fetch("/api/library/backup");
    if (!r.ok) { showToast("Backup failed.", {warn:true}); return; }
    const blob = await r.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "rem-dl-backup.json";
    a.click();
    URL.revokeObjectURL(a.href);
}
async function loadLibraryTab() {
    try {
        const [subs, rel] = await Promise.all([
            fetch("/api/subscriptions").then(r => r.json()),
            fetch("/api/library/relations").then(r => r.json())]);
        const sl = document.getElementById("subscriptionList");
        if (sl) sl.innerHTML = (subs.subscriptions || []).length
            ? subs.subscriptions.map(w => '<div>' + escapeHtml(w.source || '') +
                ': ' + escapeHtml(w.tags || w.query || '') + ' (every ' +
                escapeHtml(String(w.interval_minutes || 5)) + ' min)</div>').join('')
            : 'No subscriptions yet — add a tag watcher on a source tab.';
        const rl = document.getElementById("relationList");
        if (rl) {
            const rows = [];
            for (const [kind, map] of [['sibling', rel.siblings || {}],
                                       ['parent', rel.parents || {}]])
                for (const [tag, vals] of Object.entries(map))
                    rows.push('<div>' + escapeHtml(tag) + ' → ' + kind + ': ' +
                        escapeHtml(vals.join(', ')) + '</div>');
            rl.innerHTML = rows.length ? rows.join('') : 'No relations yet.';
        }
    } catch (e) { /* tab still usable for edits */ }
}
async function saveTagRelation() {
    const kind = document.getElementById("relationKind").value;
    const tag = document.getElementById("relationTag").value.trim();
    const values = document.getElementById("relationValues").value
        .split(',').map(s => s.trim()).filter(Boolean);
    if (!tag) { showToast("Tag required.", {warn:true}); return; }
    const r = await fetch("/api/library/relations", {method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({kind, tag, values})});
    if (r.ok) { showToast("Relation saved."); loadLibraryTab(); }
    else showToast("Could not save relation.", {warn:true});
}
async function saveSourceFilter() {
    const split = id => document.getElementById(id).value
        .split(',').map(s => s.trim()).filter(Boolean);
    const r = await fetch("/api/library/source-filter", {method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({source: document.getElementById("sourceFilterSite").value.trim(),
            whitelist: split("sourceFilterWhite"),
            blacklist: split("sourceFilterBlack")})});
    showToast(r.ok ? "Source filter saved." : "Could not save source filter.",
              r.ok ? {} : {warn:true});
}
async function restoreLibraryBackup() {
    const input = document.getElementById("backupRestoreFile");
    const file = input && input.files && input.files[0];
    if (!file) return;
    try {
        const data = JSON.parse(await file.text());
        const r = await fetch("/api/library/backup", {method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(data)});
        showToast(r.ok ? "Backup restored." : "Restore failed.",
                  r.ok ? {} : {warn:true});
        if (r.ok) loadLibraryTab();
    } catch (e) { showToast("Restore failed: invalid file.", {warn:true}); }
}
function saveZoomPersistence() {
    const v = document.getElementById("zoomPersistence").value;
    uiConfig.zoom_persistence = v;
    saveUiConfigPatch({zoom_persistence: v}).catch(() => {});
}
function saveUntaggedPolicy() {
    const v = document.getElementById("untaggedPolicy").value;
    uiConfig.untagged_policy = v;
    saveUiConfigPatch({untagged_policy: v}).catch(() => {});
}
function saveHdrTonemap() {
    localStorage.setItem('hdrExposure', document.getElementById("hdrExposure").value);
    localStorage.setItem('hdrSaturation', document.getElementById("hdrSaturation").value);
    localStorage.setItem('hdrHighlight', document.getElementById("hdrHighlight").value);
    if (typeof applyHdrTonemap === 'function') applyHdrTonemap();
}
function getViewerZoomStep() {
    const fromConfig = Number(uiConfig.viewer_zoom_pct);
    const pct = (isFinite(fromConfig) && fromConfig > 0) ? Math.min(100, fromConfig) : viewerZoomPctInput();
    return pct / 100;
}
let capturingFullscreenKey = false;
function startFullscreenKeyCapture() {
    const inp = document.getElementById("fullscreenKey");
    if (!inp) return;
    capturingFullscreenKey = true;
    inp.value = "";
    inp.placeholder = "Press any key\u2026";
    inp.focus();
}
function cancelFullscreenKeyCapture() {
    if (!capturingFullscreenKey) return;
    capturingFullscreenKey = false;
    const inp = document.getElementById("fullscreenKey");
    if (inp) { inp.value = uiConfig.fullscreen_key || "F11"; inp.placeholder = "Click to change"; }
}
function captureFullscreenKey(e) {
    if (!capturingFullscreenKey) return true;
    e.preventDefault();
    if (e.key === "Shift" || e.key === "Control" || e.key === "Alt" || e.key === "Meta") return false;
    // only function/navigation keys: Escape/Tab/printables break
    // cancelling, focus order, typing; arrows page the gallery
    if (!/^(F\d{1,2}|Home|End|PageUp|PageDown|Insert|Delete|Pause|ScrollLock)$/.test(e.key)) {
        capturingFullscreenKey = false;
        e.target.value = uiConfig.fullscreen_key || "F11";
        e.target.placeholder = "Click to change";
        if (typeof showToast === "function") showToast("Pick a function or navigation key for fullscreen.", {warn:true});
        return false;
    }
    capturingFullscreenKey = false;
    const k = e.key.length === 1 && e.key.toLowerCase() !== e.key.toUpperCase() ? e.key.toUpperCase() : e.key;
    e.target.value = k;
    e.target.placeholder = "Click to change";
    uiConfig.fullscreen_key = k;
    saveUiConfigPatch({fullscreen_key: k}).catch(() => showToast("Could not save fullscreen key.", {warn:true}));
    return false;
}





function updateLiveColor(key, hexVal, saveToConfig = true) {
    let cssKey = key;
    if (key === 'title') cssKey = 'title-color';
    else if (key === 'text') cssKey = 'text-color';
    else if (key === 'accent') cssKey = 'accent-color';
    else cssKey = key.replace(/_/g, '-');

    document.documentElement.style.setProperty(`--${cssKey}`, hexVal);

    let colorInput = document.getElementById(`color_${key}`);
    if (colorInput) { colorInput.value = hexVal; colorInput.style.background = hexVal; }

    if (saveToConfig && uiConfig.colors && uiConfig.colors[currentActiveTheme])
        uiConfig.colors[currentActiveTheme][key] = hexVal;
}

function renderWallpaperGrid() {
    let ui = document.getElementById("wpGridUI");
    if (!ui) return;
    ui.innerHTML = "";
    // saved configs can name a tab that no longer exists (removed worker)
    Object.keys(uiConfig.wallpapers).filter(tab => document.getElementById(tab)).forEach(tab => {
        let boxIdDark = `file_${tab}_dark`;
        let boxIdLight = `file_${tab}_light`;

        ui.innerHTML += `
        <div style="display: flex; flex-direction: column; gap: 5px;">
        <span style="color: var(--text-color); font-size: 13px; font-weight: bold;">${escapeHtml(siteLabel(tab))}</span>
        <div style="display: flex; gap: 10px;">
        <div class="wp-box dark-mode" data-action="pick-wp" data-arg="${escapeHtml(tab)}" data-arg2="dark">Dark Mode<br><span style="font-size:10px; opacity:0.7;">Click to upload</span><input type="file" id="${escapeHtml(boxIdDark)}" accept="image/*" style="display:none" data-stop="1" data-action="upload-wp" data-arg="${escapeHtml(tab)}" data-arg2="dark"></div>
        <div class="wp-box light-mode" data-action="pick-wp" data-arg="${escapeHtml(tab)}" data-arg2="light">Light Mode<br><span style="font-size:10px; opacity:0.7;">Click to upload</span><input type="file" id="${escapeHtml(boxIdLight)}" accept="image/*" style="display:none" data-stop="1" data-action="upload-wp" data-arg="${escapeHtml(tab)}" data-arg2="light"></div>
        </div>
        </div>
        `;
    });
}

function _wpUploaded(tabName, mode, result) {
    if (!result.success) return;
    uiConfig.wallpapers[tabName][mode] = result.filename;
    let box = document.getElementById(`file_${tabName}_${mode}`).parentElement;
    box.style.border = "2px solid var(--title-color)";
    setTimeout(() => box.style.border = "", 1000);

    let activeTabBtn = document.querySelector(".tab-btn.active");
    if (activeTabBtn && activeTabBtn.dataset.arg === tabName && currentActiveTheme === mode) {
        updateBackground(tabName);
    }
}

async function uploadWpBox(tabName, mode, fileInput) {
    if (!fileInput.files || fileInput.files.length === 0) return;
    let formData = new FormData();
    formData.append("file", fileInput.files[0]);
    try {
        let resp = await fetch("/api/upload_wallpaper", { method: "POST", body: formData });
        _wpUploaded(tabName, mode, await resp.json());
    } catch (e) { alert("Upload failed: " + e); }
    fileInput.value = "";
}

// on KDE the webview's file input opens the default file manager instead of a
// file dialog — ask the backend for the native kdialog picker, else fall back
async function pickWpBox(tabName, mode) {
    try {
        let resp = await fetch("/api/file/browse", { method: "POST" });
        let data = await resp.json();
        if (data.cancelled) return;
        if (data.path) {
            let formData = new FormData();
            formData.append("path", data.path);
            resp = await fetch("/api/upload_wallpaper", { method: "POST", body: formData });
            _wpUploaded(tabName, mode, await resp.json());
            return;
        }
    } catch (e) {}
    document.getElementById(`file_${tabName}_${mode}`).click();
}

const _wpReady = {};
const _wpReadyOrder = new Map();
const _wpWaiters = {};
function _markWpReady(url) {
    _wpReady[url] = true;
    _wpReadyOrder.delete(url);
    _wpReadyOrder.set(url, true);
    const cap = (typeof lightweightUI === 'function' && lightweightUI()) ? 3 : 6;
    while (_wpReadyOrder.size > cap) {
        const oldest = _wpReadyOrder.keys().next().value;
        _wpReadyOrder.delete(oldest);
        delete _wpReady[oldest];
    }
}
// ponytail: shipped defaults live in web/wallpaper/, user uploads in user_wallpapers/
const _wpDefaults = new Set(["Rem_main_d.png", "Rem_main_l.png", "Rem_Gallery_d.jpg", "Rem_Gallery_l.jpg", "Rem_history_d.png", "Rem_history_l.png", "Rem_AnimeDl_d.jpg", "Rem_AnimeDl_l.jpg", "Rem_danbooru_d.jpg", "Rem_danbooru_l.jpg", "Rem_EShuushuu_d.jpg", "Rem_EShuushuu_l.jpg", "Rem_gelbooru_d.png", "Rem_gelbooru_l.png", "Rem_Gsbooru_d.jpg", "Rem_Gsbooru_l.jpg", "Rem_Kona_d.jpg", "Rem_Kona_l.jpg", "Rem_neko_d.png", "Rem_neko_l.png", "Rem_nekolife_d.png", "Rem_nekolife_l.png", "Rem_NekosAPI_d.jpg", "Rem_NekosAPI_l.jpg", "Rem_Nekosia_d.jpg", "Rem_Nekosia_l.jpg", "Rem_Pixiv_d.jpg", "Rem_Pixiv_l.jpg", "Rem_rule34_d.png", "Rem_rule34_l.png", "Rem_safe_d.png", "Rem_safe_l.png", "Rem_Sankaku_d.jpg", "Rem_Sankaku_l.jpg", "Rem_yande_d.png", "Rem_yande_l.png", "Rem_zero_d.png", "Rem_zero_l.png", "Rem_custom_d.png", "Rem_custom_l.png", "Rem_option_d.png", "Rem_option_l.png"]);
function _wpUrl(filename) {
    // encode: a raw # ? ' % in the name truncated the URL or broke
    // out of the url('...') CSS string it is interpolated into
    return (_wpDefaults.has(filename) ? "wallpaper/" : "user_wallpapers/")
        + encodeURIComponent(filename);
}
function warmWallpaper(url, cb) {
    if (cb) (_wpWaiters[url] = _wpWaiters[url] || []).push(cb);
    if (_wpReady[url]) { _markWpReady(url); _drainWpWaiters(url); return; }
    if (warmWallpaper._loading && warmWallpaper._loading[url]) return;
    (warmWallpaper._loading = warmWallpaper._loading || {})[url] = true;
    const img = new Image();
    const done = () => {
        img.onload = img.onerror = null;
        _markWpReady(url);
        delete warmWallpaper._loading[url];
        _drainWpWaiters(url);
    };
    // ponytail: onload is bytes-arrived, not painted — a 6MB PNG still needs
    // decode, and fading onto an undecoded image flashes whatever is beneath
    const decoded = () => {
        try {
            if (img.decode) { img.decode().then(done, done); return; }
        } catch (e) {}
        done();
    };
    img.onload = decoded;
    img.onerror = done;
    img.src = url;
}
function _drainWpWaiters(url) {
    const fns = _wpWaiters[url] || [];
    delete _wpWaiters[url];
    fns.forEach(fn => { try { fn(); } catch (e) {} });
}
let _wpLayer = null;
let _wpGen = 0;

function _ensureWpLayers() {
    if (_wpLayer) return;
    _wpLayer = document.createElement('div');
    _wpLayer.className = 'wp-bg';
    document.body.prepend(_wpLayer);
}

function updateBackground(tabName) {
    let wp = uiConfig.wallpapers && uiConfig.wallpapers[tabName];
    if (!wp) return;
    let filename = wp[currentActiveTheme] || wp['dark'];
    if (!filename) return;
    const url = _wpUrl(filename);

    _ensureWpLayers();

    // ponytail: rapid tab switches used to tangle the layers — a stale
    // switch now bails
    const myGen = ++_wpGen;
    if (_wpLayer.dataset.url === url) return;
    // Instant decode-gated swap: every wallpaper fade tried on WebKitGTK
    // (layer crossfades, pinned compositor layers, dip-through-cover)
    // blinked, and the cover read as a black flash on tab change. A swap
    // of an already-decoded image is atomic, so nothing can flash.
    const apply = () => {
        if (myGen !== _wpGen) return;
        // mpv-style deband canvas owns the layer when it can
        // (appearance.js); CSS background is the fallback
        if (!(typeof renderWallpaperDeband === 'function'
                && renderWallpaperDeband(_wpLayer, url)))
            _wpLayer.style.backgroundImage = `url('${url}')`;
        _wpLayer.dataset.url = url;
    };
    if (_wpReady[url]) { _markWpReady(url); apply(); }
    else warmWallpaper(url, apply);
}

// In lite mode load wallpapers on demand when a tab is visited; in full
// mode warm only the 3 primary menu tabs so startup doesn't decode 22+ PNGs.
let _wallpaperPreloadTheme = '';
function preloadWallpapers() {
    if (typeof lightweightUI === 'function' && lightweightUI()) return;
    if (_wallpaperPreloadTheme === currentActiveTheme || !uiConfig.wallpapers) return;
    const theme = currentActiveTheme;
    _wallpaperPreloadTheme = theme;
    const seen = new Set();
    const urls = [];
    ['Main', 'Gallery', 'History'].forEach(tab => {
        const wp = uiConfig.wallpapers[tab];
        if (!wp) return;
        const fn = wp[currentActiveTheme] || wp.dark;
        if (fn && !seen.has(fn)) {
            seen.add(fn);
            urls.push(_wpUrl(fn));
        }
    });
    // one at a time, in idle windows: forty parallel Image+decode() calls
    // starved WebKitGTK's main thread for seconds — the first tab switch
    // right after launch froze until they finished
    const next = i => {
        if (i >= urls.length || currentActiveTheme !== theme) return;
        const go = () => {
            if (currentActiveTheme !== theme) return;
            if (document.hidden) {
                const resume = () => { if (!document.hidden) { document.removeEventListener('visibilitychange', resume); go(); } };
                document.addEventListener('visibilitychange', resume);
                return;
            }
            warmWallpaper(urls[i], () => next(i + 1));
        };
        if (window.requestIdleCallback) requestIdleCallback(go, { timeout: 2000 });
        else setTimeout(go, 100);
    };
    next(0);
}

async function saveColors() {
    let status = document.getElementById("colorSaveStatus");
    try { await saveUiConfigPatch({colors: uiConfig.colors}); }
    catch (_) { status.textContent = "Colors save failed!"; setTimeout(()=> status.textContent = "", 3000); return false; }
    status.textContent = "Colors Saved!";
    setTimeout(()=> status.textContent = "", 2000);
    return true;
}

async function resetColors() {
    if (!await customConfirm("Are you sure you want to reset all COLORS to default? Wallpapers will not be changed.", "Reset")) return;
    uiConfig.colors = {
        "dark": { "title": "#00d2d3", "text": "#ffffff", "accent": "#ff9ff3", "tab_text": "#ffffff", "tab_hover_bg": "rgba(255, 255, 255, 0.15)", "tab_active_bg": "rgba(0, 210, 211, 0.3)", "btn_start_bg": "#00d2d3", "btn_start_text": "#0a0a0a", "btn_stop_bg": "#ff9ff3", "btn_stop_text": "#1a0a1a" },
        "light": { "title": "#004d4d", "text": "#1a1a2e", "accent": "#a0008a", "tab_text": "#1a1a2e", "tab_hover_bg": "rgba(0, 0, 0, 0.05)", "tab_active_bg": "rgba(0, 122, 122, 0.12)", "btn_start_bg": "#004d4d", "btn_start_text": "#ffffff", "btn_stop_bg": "#a0008a", "btn_stop_text": "#ffffff" }
    };
    applyRenderTheme(currentActiveTheme);
    if (!await saveColors()) return;
    let status = document.getElementById("colorSaveStatus");
    status.textContent = "Colors Reset!";
    setTimeout(() => { status.textContent = ""; }, 2000);
}

async function saveWallpapersUI() {
    let status = document.getElementById("wpSaveStatusUI");
    try { await saveUiConfigPatch({wallpapers: uiConfig.wallpapers}); }
    catch (_) { status.textContent = "Wallpapers save failed!"; setTimeout(()=> status.textContent = "", 3000); return false; }
    status.textContent = "Wallpapers Saved!";
    setTimeout(()=> status.textContent = "", 2000);
    return true;
}

async function resetWallpapersUI() {
    if (!await customConfirm("Are you sure you want to reset all WALLPAPERS to default? Colors will not be changed.", "Reset")) return;
    uiConfig.wallpapers = {
        "Main": {"dark": "Rem_main_d.png", "light": "Rem_main_l.png"}, "Gallery": {"dark": "Rem_Gallery_d.jpg", "light": "Rem_Gallery_l.jpg"}, "History": {"dark": "Rem_history_d.png", "light": "Rem_history_l.png"}, "AnimeDL": {"dark": "Rem_AnimeDl_d.jpg", "light": "Rem_AnimeDl_l.jpg"}, "Danbooru": {"dark": "Rem_danbooru_d.jpg", "light": "Rem_danbooru_l.jpg"}, "EShuushuu": {"dark": "Rem_EShuushuu_d.jpg", "light": "Rem_EShuushuu_l.jpg"}, "Gelbooru": {"dark": "Rem_gelbooru_d.png", "light": "Rem_gelbooru_l.png"}, "Gsbooru": {"dark": "Rem_Gsbooru_d.jpg", "light": "Rem_Gsbooru_l.jpg"}, "Kona": {"dark": "Rem_Kona_d.jpg", "light": "Rem_Kona_l.jpg"}, "Neko": {"dark": "Rem_neko_d.png", "light": "Rem_neko_l.png"}, "NekosLife": {"dark": "Rem_nekolife_d.png", "light": "Rem_nekolife_l.png"}, "NekosAPI": {"dark": "Rem_NekosAPI_d.jpg", "light": "Rem_NekosAPI_l.jpg"}, "Nekosia": {"dark": "Rem_Nekosia_d.jpg", "light": "Rem_Nekosia_l.jpg"}, "Pixiv": {"dark": "Rem_Pixiv_d.jpg", "light": "Rem_Pixiv_l.jpg"}, "Rule34": {"dark": "Rem_rule34_d.png", "light": "Rem_rule34_l.png"}, "Safe": {"dark": "Rem_safe_d.png", "light": "Rem_safe_l.png"}, "Sankaku": {"dark": "Rem_Sankaku_d.jpg", "light": "Rem_Sankaku_l.jpg"}, "Yande": {"dark": "Rem_yande_d.png", "light": "Rem_yande_l.png"}, "Zero": {"dark": "Rem_zero_d.png", "light": "Rem_zero_l.png"}, "Options": {"dark": "Rem_option_d.png", "light": "Rem_option_l.png"}, "Customize": {"dark": "Rem_custom_d.png", "light": "Rem_custom_l.png"}
    };
    renderWallpaperGrid();
    if (!await saveWallpapersUI()) return;
    updateBackground("Customize");
    let status = document.getElementById("wpSaveStatusUI");
    status.textContent = "Wallpapers Reset!";
    setTimeout(() => { status.textContent = ""; }, 2000);
}

// WebSocket first (one held connection instead of a polling request cycle
// per log line); polling stays as the fallback for proxies/WebViews that
// refuse the upgrade.
const socket = io({ transports: ["websocket", "polling"], path: withBase("/socket.io") });

const WORKER_TO_TAB = {
    "neko": "neko", "nekos_life": "nekos_life", "zero": "zero",
    "safe": "safe", "gelbooru": "gelbooru", "gsbooru": "gsbooru", "rule34": "rule34", "yande": "yande",
    "kona": "kona", "dan": "dan", "sankaku": "sankaku", "anime_dl": "anime_dl",
    "pixiv": "pixiv", "eshuushuu": "eshuushuu", "nekosapi": "nekosapi", "nekosia": "nekosia", "x": "x"
};

// worker name -> sidebar tab target + primary tag input (history jumps, nav icons)
const siteMap = { "zero": { tab: "Zero", input: "zeroTag" }, "neko": { tab: "Neko", input: null }, "nekos_life":{ tab: "NekosLife", input: null }, "safe": { tab: "Safe", input: "safeTag" }, "gelbooru": { tab: "Gelbooru", input: "gelbooruTag" }, "gsbooru": { tab: "Gsbooru", input: "gsbooruTag" }, "yande": { tab: "Yande", input: "yandeTag" }, "kona": { tab: "Kona", input: "konaTag" }, "dan": { tab: "Danbooru", input: "danTag" }, "rule34": { tab: "Rule34", input: "rule34TagInput" }, "sankaku": { tab: "Sankaku", input: "sankakuTag" }, "anime_dl": { tab: "AnimeDL", input: "animeDlTag" }, "pixiv": { tab: "Pixiv", input: "pixivTag" }, "eshuushuu": { tab: "EShuushuu", input: "eshuushuuTag" }, "nekosapi": { tab: "NekosAPI", input: "nekosapiTag" }, "nekosia": { tab: "Nekosia", input: "nekosiaTag" }, "x": { tab: "X", input: "xTag" } };

// ponytail: one green check for every end-of-run box — SVG, not an emoji
const CHECK_SVG = `<svg class="icon" viewBox="0 0 14 14" data-grid="14" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" d="M7.96405.431215c-.10711-.328136-.45996-.5073077-.78809-.4001899-.32814.1071179-.50731.4599609-.40019.7880979.30408.931507.26406 1.941167-.11279 2.845677-.13275.31863.01793.68455.33656.8173.31863.13275.68455-.01793.8173-.33656.49188-1.18062.54412-2.49848.14721-3.714325ZM10.1206 2.56112c.3419-.04754.6575.19109.7051.53298.0915.65842-.0608 1.32759-.4282 1.88155-.1908.28764-.57871.36615-.86636.17534-.28764-.1908-.36615-.57866-.17534-.86631.1989-.29985.28133-.66206.23178-1.01845-.04753-.34189.19109-.65758.53302-.70511Zm.2309 3.74936c.6464-.14677 1.3242-.04928 1.903.27371.3014.16821.4094.54892.2412.85034s-.5489.40941-.8504.24121c-.3093-.17263-.6715-.22473-1.017-.14629-.3366.07643-.67144-.13448-.74788-.47109-.07643-.33661.13448-.67144.47108-.74788Zm1.6484-3.06049c0-.55229.4477-1 1-1s1 .44771 1 1c0 .55228-.4477 1-1 1s-1-.44772-1-1Zm-8.20286.66477c.28698-.07383.58794-.07401.875-.00053s.55092.21826.76712.42089l.01163.01126 4.19 4.19.00498.00498-.00004.00004c.20465.2105.35306.4691.43157.75199.0785.2829.0845.581.0176.86681-.0669.2859-.2047.5503-.40063.769-.19488.2174-.44106.3827-.7161.4806l-6.6763 2.4886-.00761.0029-.00003-.0001c-.3018.107-.62746.1275-.94032.0594s-.600501-.2222-.830541-.4449C.293328 13.293.130021 13.0105.0518304 12.7s-.0681611-.6366.0289612-.9417c.0023914-.0075.0049602-.015.0077042-.0224L2.5652 5.0648c.09213-.27758.25201-.52787.46524-.72821.21595-.2029.47963-.348.7666-.42183Z"/></svg>`;
// ponytail: JXL conversion window — gear marks the bar while cards are held
const GEAR_SVG = `<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" clip-rule="evenodd" d="M10.166 1.6a1 1 0 0 1 .99-.84h1.688a1 1 0 0 1 .99.84l.3 1.86c.597.202 1.16.47 1.685.797l1.696-.727a1 1 0 0 1 1.22.356l.844 1.24a1 1 0 0 1-.13 1.253l-1.33 1.315c.113.435.19.884.225 1.345l1.7.763a1 1 0 0 1 .584 1.147l-.358 1.647a1 1 0 0 1-1.038.785l-1.876-.108a8.16 8.16 0 0 1-.87 1.12l.635 1.766a1 1 0 0 1-.436 1.194l-1.433.831a1 1 0 0 1-1.23-.213l-1.226-1.416a8.05 8.05 0 0 1-1.42.003l-1.225 1.413a1 1 0 0 1-1.23.213l-1.433-.831a1 1 0 0 1-.436-1.194l.634-1.764a8.16 8.16 0 0 1-.871-1.121l-1.874.107a1 1 0 0 1-1.038-.785l-.358-1.647a1 1 0 0 1 .583-1.147l1.699-.762c.035-.462.112-.911.225-1.346L2.11 7.744a1 1 0 0 1-.13-1.253l.844-1.24a1 1 0 0 1 1.22-.356l1.694.726a8.02 8.02 0 0 1 1.687-.796l.3-1.865ZM12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z"/></svg>`;
// worker -> true while its batch's JXL conversions still hold the cards
const _convertingBar = {};
// per-worker elapsed timer for the in-flight conversion (self-clears when the
// window ends — _convertingBar[worker] goes false)
const _cvTimer = {};

function updateProgressBar(worker, msg) {
    let key = WORKER_TO_TAB[worker];
    if (!key) return;
    let container = document.getElementById("dualProgress_" + key);
    if (!container) return;

    // 0. conversion window: transient card/percent messages must not stomp
    // the converting bar — only the final "---" lines end the window
    if (_convertingBar[worker] && !(typeof msg === "string" && msg.startsWith("---"))) return;
    _convertingBar[worker] = false;

    // 1. نمایش پیام پایانی بزرگ و زیبا و حذف نوارها
    if (msg.includes("Queue finished")) {
        workerRunning[worker] = false; renderRunBtn(worker);
        const m = msg.match(/Queue finished: (\d+) tasks(?:, (\d+) downloaded)?(?:, (\d+) failed)?(?: \(([^)]*)\))?/);
        const jobs = m ? m[1] : "", d = m && m[2] ? m[2] : "0", f = m && m[3] ? m[3] : "0", z = m && m[4] ? m[4] : "";
        let endText = `${CHECK_SVG} Queue finished: ${jobs} tasks - ${d} downloaded`;
        if (f !== "0") endText += `, <span style="color: #e74c3c;">${f} failed</span>`;
        if (z) endText += ` (${escapeHtml(z)})`;
        endText += ` ${CHECK_SVG}`;
        container.innerHTML = `<div style="text-align:center; padding: 20px 0; font-size: 17px; font-weight: bold; color: #2ecc71; text-shadow: 0 0 10px rgba(46, 204, 113, 0.5);">${endText}</div>`;
        return;
    }
    if (msg.includes("downloads completed successfully") || msg.includes("Task finished") || msg.includes("No new") || msg.includes("No posts")) {
        workerRunning[worker] = false; renderRunBtn(worker);
        let match = msg.match(/All (\d+) downloads/);
        let countText = match ? match[1] : "";

        let endText = countText ? `${CHECK_SVG} All ${countText} Media Downloaded Successfully! ${CHECK_SVG}` : `${CHECK_SVG} Task Finished Successfully! ${CHECK_SVG}`;
        // nothing found is not a success: warning icons on both sides, red
        let endColor = "#2ecc71", endGlow = "rgba(46, 204, 113, 0.5)";
        if (msg.includes("No new") || msg.includes("No posts")) {
            endText = `${WARN_ICON} No New Images Found. ${WARN_ICON}`;
            endColor = "#e74c3c"; endGlow = "rgba(231, 76, 60, 0.45)";
        }
        if (msg.includes("failed to download!")) {
            let failMatch = msg.match(/([\d]+) failed to download!/);
            let successMatch = msg.match(/([\d]+) downloaded successfully/);
            let sc = successMatch ? successMatch[1] : "0";
            let fc = failMatch ? failMatch[1] : "0";
            endText = `${WARN_ICON} Finished: ${sc} Downloaded, <span style="color: #e74c3c;">${fc} Failed</span>`;
        }

        // جایگزین کردن کل ساختار نوارها با یک متن وسط‌چین و بزرگ
        container.innerHTML = `<div style="text-align:center; padding: 20px 0; font-size: 17px; font-weight: bold; color: ${endColor}; text-shadow: 0 0 10px ${endGlow};">${endText}</div>`;
        return;
    }

    // 2. ساخت مجدد نوارها در زمان استارت شدن یه اسکن جدید
    if (msg.includes("Phase 1")) {
        container.innerHTML = `
        <div style="display:flex; justify-content:space-between; font-size:12px; margin-top:10px; margin-bottom:5px;">
        <span><svg class="icon" viewBox="0 0 14 14" data-grid="14" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" d="m6.54699 10.2633 -2.8103 -2.81029c0.30897 -0.5174 0.61681 -1.05238 0.92246 -1.58357l0.00001 -0.00002c1.01621 -1.76605 2.0083 -3.49017 2.93771 -4.38696C10.1208 -1.04151 13.578 0.421966 13.578 0.421966s1.4635 3.457194 -1.0605 5.981154c-0.8894 0.92177 -2.58638 1.89901 -4.33893 2.90824l-0.00002 0 -0.00005 0.00003 -0.00004 0.00003c-0.54602 0.31442 -1.09742 0.63196 -1.63147 0.95188Zm2.14057 -6.53255c0 -0.87355 0.70815 -1.5817 1.58174 -1.5817 0.8735 0 1.5817 0.70815 1.5817 1.5817 0 0.87355 -0.7082 1.58171 -1.5817 1.58171 -0.87359 0 -1.58174 -0.70816 -1.58174 -1.58171Zm-4.0909 -0.23186c-1.41788 -0.37731 -2.74833 0.32133 -3.928816 1.40414 -0.237448 0.21781 -0.187858 0.59878 0.088141 0.76505L2.66123 6.81582l0.0022 -0.00371c0.27484 -0.46023 0.58205 -0.99335 0.89331 -1.53347l0.00003 -0.00005 0.00005 -0.0001 0.00001 -0.00001 0 -0.00001 0.00005 -0.00007c0.35541 -0.61676 0.71608 -1.24263 1.03978 -1.77951ZM7.1842 11.3387l1.14775 1.9052c0.16627 0.276 0.54725 0.3256 0.76505 0.0882 1.0832 -1.1809 1.7819 -2.5118 1.4038 -3.93024 -0.52137 0.3142 -1.0696 0.63054 -1.61266 0.94334l-0.08286 0.0477c-0.54854 0.3159 -1.09139 0.6285 -1.61594 0.9427l-0.00514 0.0031ZM2.62213 9.3429c0.26854 -0.00474 0.53528 0.04466 0.78432 0.14525 0.24903 0.10059 0.47526 0.25031 0.66517 0.44023 0.18992 0.18992 0.33964 0.41612 0.44023 0.66522 0.10059 0.249 0.14999 0.5157 0.14525 0.7843 -0.00474 0.2685 -0.06352 0.5333 -0.17283 0.7787 -0.10875 0.2441 -0.2653 0.4639 -0.4604 0.6464 -0.22177 0.2124 -0.56879 0.3785 -0.89051 0.5063 -0.34303 0.1364 -0.73445 0.2582 -1.0999 0.3579 -0.36667 0.1001 -0.71688 0.1806 -0.98135 0.2331 -0.131335 0.026 -0.247189 0.0463 -0.335989 0.0584 -0.042627 0.0058 -0.08971 0.0112 -0.133167 0.0131 -0.0197 0.0009 -0.055308 0.002 -0.096026 -0.0019 -0.019518 -0.0019 -0.057305 -0.0064 -0.102242 -0.0198 -0.029662 -0.0089 -0.144888 -0.044 -0.240883 -0.156 -0.082221 -0.0959 -0.1046054 -0.196 -0.1099979 -0.2201l-0.0000982 -0.0005c-0.0086444 -0.0386 -0.0111888 -0.0708 -0.0121888 -0.0882 -0.0020745 -0.036 -0.000506 -0.0679 0.0007215 -0.0869 0.0026628 -0.0411 0.0083355 -0.0864 0.0145069 -0.1288 0.0127737 -0.0879 0.0335265 -0.2028 0.0601107 -0.3338 0.0534708 -0.2635 0.1346528 -0.6121 0.2352338 -0.9772 0.10023 -0.3639 0.222304 -0.7535 0.358782 -1.0951 0.128082 -0.3206 0.294153 -0.6661 0.506147 -0.88738 0.18254 -0.19509 0.40233 -0.35164 0.6464 -0.46039 0.24533 -0.10931 0.51017 -0.16809 0.77871 -0.17283Z"/></svg> Downloading...</span>
        <span id="dlText_${key}">0%</span>
        </div>
        <div class="progress-bar-bg"><div class="progress-bar-fill dl-fill" id="dlBar_${key}" style="width:0%;" role="progressbar" aria-label="Download progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"></div></div>
        `;
        container.style.display = "block";
        return;
    }

    // 3. پیدا کردن المان‌های نوار (در صورتی که در حال لود شدن باشه)
    let dlBar = document.getElementById("dlBar_" + key);
    let dlText = document.getElementById("dlText_" + key);

    if (!dlBar || !dlText) return;



    // آپدیت نوار دانلود
    if (msg.includes("[SUCCESS] Downloaded")) {
        let m = msg.match(/\[(\d+)%\]/);
        if (m) {
            let pct = Math.max(0, Math.min(parseInt(m[1]), 100));
            setProgressFill(dlBar, pct);
            dlText.textContent = pct + "%";
        }
        return;
    }
}
// JXL conversion window: downloads done, image cards still publishing —
// the bar becomes a purple-to-pink "Converting" gauge until the last card
// lands (then the backend re-emits worker_finished / the completion log)
function renderConvertingBar(worker, done, total, current) {
    let key = WORKER_TO_TAB[worker];
    if (!key) return;
    let container = document.getElementById("dualProgress_" + key);
    if (!container) return;
    _convertingBar[worker] = true;
    if (workerRunning[worker] !== false) { workerRunning[worker] = false; renderRunBtn(worker); }
    // all files converted but the window waits for the last cards to publish —
    // never show 100% while that finishing step can still take a while
    const finishing = total > 0 && done >= total;
    const pct = finishing ? 99 : (total > 0 ? Math.max(0, Math.min(99, Math.floor(done * 100 / total))) : 0);
    const countText = !finishing && total > 1 ? `${Math.floor(done)}/${total} · ` : "";
    const label = finishing ? `${GEAR_SVG} Finishing...` : (current ? `${GEAR_SVG} Converting <span style="opacity:.85">${escapeHtml(current)}</span>` : `${GEAR_SVG} Converting...`);
    const head = finishing ? "" : `${countText}${pct}%`;
    container.innerHTML = `
    <div style="display:flex; justify-content:space-between; font-size:12px; margin-top:10px; margin-bottom:5px;">
    <span>${label}</span>
    <span id="cvText_${key}">${head}</span>
    </div>
    <div class="progress-bar-bg${current ? ' cv-indet' : ''}"><div class="progress-bar-fill cv-shimmer" id="cvBar_${key}" style="width:${pct}%; background: linear-gradient(90deg, #9b59b6, #e84393);" role="progressbar" aria-label="Conversion progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"></div></div>
    `;
    container.style.display = "block";
    // the encoder is one blocking call with no intra-encode progress — tick
    // the elapsed time per file so the bar stays visibly alive while it runs
    if (!_cvTimer[worker] || _cvTimer[worker].key !== current) {
        if (_cvTimer[worker]) clearInterval(_cvTimer[worker].iv);
        _cvTimer[worker] = { key: current, t0: Date.now(), iv: 0 };
    }
    const t0 = _cvTimer[worker].t0;
    clearInterval(_cvTimer[worker].iv);
    _cvTimer[worker].iv = setInterval(() => {
        if (!_convertingBar[worker]) { clearInterval(_cvTimer[worker].iv); return; }
        const el = document.getElementById("cvText_" + key);
        if (el) el.textContent = head ? `${head} (${Math.round((Date.now() - t0) / 1000)}s)` : `(${Math.round((Date.now() - t0) / 1000)}s)`;
        else clearInterval(_cvTimer[worker].iv);
    }, 1000);
}
// --- Ultimate GUI Log Parser ---
function capConsole(cb, max) {
    max = max || 200;
    while (cb.children.length > max) cb.removeChild(cb.firstChild);
}
// ponytail: single source of truth — logToConsole and clearLog shared this map verbatim
const CONSOLE_BOX_MAP = { "neko": "consoleLog_neko", "nekos_life": "consoleLog_nekos_life", "zero": "consoleLog_zero", "safe": "consoleLog_safe", "rule34": "consoleLog_rule34", "gelbooru": "consoleLog_gelbooru", "gsbooru": "consoleLog_gsbooru", "yande": "consoleLog_yande", "kona": "consoleLog_kona", "dan": "consoleLog_dan", "sankaku": "consoleLog_sankaku", "anime_dl": "consoleLog_anime_dl", "pixiv": "consoleLog_pixiv", "eshuushuu": "consoleLog_eshuushuu", "nekosapi": "consoleLog_nekosapi", "nekosia": "consoleLog_nekosia", "x": "consoleLog_x" };
// ponytail: hide image filenames in log/toast text — names still drive thumbs & actions
function hideFileNames(s) {
    return String(s).replace(/\b[\w\-.]+(?:[/\\][\w\-.]+)*\.(?:jpe?g|png|gif|webp|avif|bmp|tiff?|mp4|webm|mov|avi|mkv)\b/gi, "image").replace(/\s{2,}/g, " ").trim();
}
function appendLogCard(cb, card) {
    // follow the tail only if the user was already at the bottom — scrolling
    // up to read shouldn't be yanked back down by the next log entry
    const atBottom = cb.scrollTop + cb.clientHeight >= cb.scrollHeight - 30;
    if (atBottom) {
        cb.appendChild(card);
        capConsole(cb);
        jumpScroll(cb, cb.scrollHeight);
    } else {
        // capping trims the head while you read — pin the first visible card so
        // a flood of new downloads can't drag what you're looking at upward
        const viewTop = cb.getBoundingClientRect().top;
        let ref = cb.firstElementChild;
        while (ref && ref.getBoundingClientRect().bottom <= viewTop) ref = ref.nextElementSibling;
        const before = ref ? ref.getBoundingClientRect().top : null;
        cb.appendChild(card);
        capConsole(cb);
        if (ref && ref.parentElement === cb && before !== null) jumpScroll(cb, cb.scrollTop + ref.getBoundingClientRect().top - before);
    }
    // a new card may have joined the box the open viewer walks — update now so
    // the next/prev arrows appear without reopening the image
    refreshViewerSingleList();
}
// a fresh card's thumb can fail while a viewer session mutes thumb decodes
// (503) or during the JXL conversion swap — retry on a ladder; a card must
// heal once the viewer closes, not settle for the placeholder forever
const _thumbPending = [];
function thumbRetry(img) {
    if (_thumbPending.length < 64 && !_thumbPending.includes(img)) _thumbPending.push(img);
    const n = +(img.dataset.rt || 0);
    if (n >= 4) { img.onerror = null; img.src = img.dataset.fb; return; }
    img.dataset.rt = n + 1;
    img.dataset.ob = img.dataset.ob || img.src;
    setTimeout(() => { img.src = img.dataset.ob.split('?')[0] + '?r=' + Date.now(); }, [2000, 6000, 15000, 30000][n]);
}
function thumbLoaded(img) {
    const i = _thumbPending.indexOf(img);
    if (i >= 0) _thumbPending.splice(i, 1);
}
// viewer close: the mute just lifted — make the server start generating the
// thumbs that 503'd, then refetch them right away instead of waiting on the
// retry ladder
function flushPendingThumbs() {
    if (!_thumbPending.length) return;
    const list = _thumbPending.splice(0);
    const fps = [...new Set(list.map(i => i.dataset.ofi).filter(Boolean))];
    if (fps.length) fetch("/api/gallery/warm_thumbs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filepaths: fps }) }).catch(() => {});
    list.forEach(i => {
        if (!i.isConnected || !i.dataset.ob) return;
        // no i.onerror here: ux.js's delegated capture-phase error handler
        // already calls thumbRetry for data-img="thumb" — assigning both
        // double-incremented the retry ladder
        i.src = i.dataset.ob.split('?')[0] + '?r=' + Date.now();
    });
}
function logToConsole(tabID, msg) {
    let boxMap = CONSOLE_BOX_MAP;
    let cb = document.getElementById(boxMap[tabID.toLowerCase()] || "");
    // jxl-auto conversion lines are background bookkeeping, not news:
    // they used to fall through to the unmapped-worker toast below and
    // pop up bottom-right after every download. Drop them here.
    if (String(tabID).toLowerCase() === "jxl-auto") return;
    // no consoleLog_main element exists: an unmapped worker's line used
    // to vanish silently — surface it as a toast instead
    if (!cb) { if (typeof showToast === "function") showToast(hideFileNames(String(msg))); return; }

    let raw = String(msg);

    // مخفی کردن پیام‌های اضافی و اسکیپ شده‌ها
    if (raw.includes("Phase 1") || raw.includes("Scanning")) return;
    if (raw.includes("[SKIPPED]")) return;

    // ساخت کارت مدرن و تمیز
    if (raw.includes("[SUCCESS] Downloaded")) {
        let pathMatch = raw.match(/\|PATH\|\s*(.*?)(?:\s*\|TAGS\||$)/);
        let rawPath = pathMatch ? pathMatch[1].trim() : "";
        let tagsMatch = raw.match(/\|TAGS\|\s*(.*?)(?:\s*\|TAGD\||$)/);
        let tagsStr = tagsMatch ? tagsMatch[1].trim() : "No tags";
        // |DIMS| W H tail: cut before tag parsing or the last |TAGD| piece
        // swallows "|DIMS| W H" as tag text (dims live in the viewer only)
        let dimsMatch = raw.match(/\|DIMS\|\s*(\d+)\s+(\d+)/);
        if (dimsMatch) raw = raw.slice(0, dimsMatch.index);
        // ponytail: TAGD carries categories — pills with true colors; else legacy flat text
        let tagdMatch = raw.match(/\|TAGD\|\s*(.*)/);
        let tagsHtml;
        if (tagdMatch && tagdMatch[1].trim()) {
            let cats = {};
            tagdMatch[1].split(',').forEach(function(piece) {
                let ci = piece.indexOf(':');
                if (ci < 0) return;
                let ck = piece.slice(0, ci).trim().toLowerCase();
                let nm = piece.slice(ci + 1).trim();
                if (!nm) return;
                (cats[ck] = cats[ck] || []).push(nm);
            });
            let artistNames = cats.artist || [];
            delete cats.artist;
            var logArtistBadge = artistNames.map(a => `<span data-action="search-tag" data-ctx="tag-ctx" data-arg="${escapeHtml(a)}" data-arg2="${escapeHtml(tabID)}" data-sel-tag="${escapeHtml(a)}" data-sel-site="${escapeHtml(tabID)}" style="background:rgba(255,140,0,0.15); color:#e67e00; padding: 4px 10px; border-radius: 20px; font-size: 12px; font-weight: bold; cursor: pointer; border: 1px solid rgba(255,140,0,0.4);">${escapeHtml(cleanTagDisplay(a))}</span>`).join('');
            // ponytail: log cards show plain tag text — only the artist keeps a colored badge
            tagsHtml = `<span style="color: var(--text-color); opacity: 0.85;">` + Object.values(cats).flat().map(t => `<span style="cursor:pointer;" data-action="search-tag" data-ctx="tag-ctx" data-arg="${escapeHtml(t)}" data-arg2="${escapeHtml(tabID)}" data-sel-tag="${escapeHtml(t)}" data-sel-site="${escapeHtml(tabID)}">${escapeHtml(cleanTagDisplay(t))}</span>`).join(', ') + `</span>`;
        } else {
            var logArtistBadge = "";
            tagsHtml = (tagsStr && tagsStr !== "No tags") ? `<span style="color: var(--text-color); opacity: 0.85;">` + tagsStr.split(', ').map(t => `<span style="cursor:pointer;" data-action="search-tag" data-ctx="tag-ctx" data-arg="${escapeHtml(t)}" data-arg2="${escapeHtml(tabID)}" data-sel-tag="${escapeHtml(t)}" data-sel-site="${escapeHtml(tabID)}">${escapeHtml(cleanTagDisplay(t))}</span>`).join(', ') + `</span>` : "No tags";
        }
        // filenames may contain spaces (anime_dl: "Tag Name_123.jpg") — the
        // token after "Downloaded" truncates there and the viewer's tag-box
        // lookup misses; the |PATH| tail is the real name (same as viewerNav)
        let pathSeg = rawPath ? (rawPath.replace(/\\/g, '/').split('/').filter(Boolean).pop() || "") : "";
        let fnMatch = raw.match(/Downloaded ([^\s]+)/);
        let fn = pathSeg || (fnMatch ? fnMatch[1] : "image");

        let pathUrlStr = rawPath ? rawPath.replace(/\\/g, '/').split('/').map(encodeURIComponent).join('/').replace(/'/g, "%27") : encodeURIComponent(fn).replace(/'/g, "%27");

        let ratingHtml = "";
        let logRating = "";
        let pLow = rawPath.toLowerCase().replace(/\\/g, '/');
        // one rule set for the log card, history rows and the viewer
        // (r18g before r18 — pixiv stores files under <tag>/R18/ and <tag>/R18G/)
        const _cr = classifyRating(pLow, "");
        if (_cr) {
            ratingHtml = `<div class="img-card-rating" style="background:${_cr.bg}; color:${_cr.fg};">${_cr.label}</div>`;
            logRating = _cr.rating;
        }
        // ponytail: badge only matters when the tab's rating filter doesn't pin it down
        const _ratingInputByWorker = RATING_INPUT_BY_WORKER;
        const _rsId = _ratingInputByWorker[tabID];
        if (_rsId) {
            const _rsEl = document.getElementById(_rsId);
            if (_rsEl && _rsEl.value && _rsEl.value.split(/\s+/).length === 1) ratingHtml = "";
        }
        // ponytail: safebooru is all-safe and rule34 all-explicit — badge states the obvious
        if (tabID === 'safe' || tabID === 'rule34') ratingHtml = "";

        // بررسی اینکه فایل ویدیو هست یا نه، تا آیکون درست رو نشون بدیم
        let ext = fn.split('.').pop().toLowerCase();
        let isVideo = ['mp4', 'webm', 'mov', 'avi', 'mkv'].includes(ext);
        let fallbackSrc = isVideo
            ? `data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='90' height='90'><rect width='90' height='90' fill='%231a1c29' rx='8'/><rect x='27' y='30' width='36' height='30' rx='5' fill='none' stroke='%23888888' stroke-width='3'/><path d='M41 38.5v13l11-6.5z' fill='%23888888'/></svg>`
            : `data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='90' height='90'><rect width='90' height='90' fill='%231a1c29' rx='8'/><g transform='translate(26,26) scale(2.714)'><path fill='%23888888' fill-rule='evenodd' clip-rule='evenodd' d='M3.05245 2.51408C4.03771 1.6911 5.49493 1.25 7.00004 1.25c1.5051 0 2.96232 0.4411 3.94756 1.26408 1.0842 0.9056 1.706 2.44224 1.7926 4.09343 0.0866 1.6505 -0.3692 3.29207 -1.2845 4.36679 -0.98 1.1509 -2.67952 1.7757 -4.45566 1.7757 -1.77614 0 -3.47564 -0.6248 -4.45569 -1.7757 -0.91524 -1.07472 -1.37107 -2.71629 -1.28451 -4.36679 0.08659 -1.65119 0.70844 -3.18783 1.79261 -4.09343Zm8.69655 -0.95935C10.4845 0.498503 8.71831 0 7.00004 0 5.28177 0 3.51561 0.498503 2.25111 1.55473 0.823564 2.74715 0.11037 4.65779 0.0115513 6.54204 -0.0873029 8.42697 0.42108 10.409 1.59266 11.7848 2.87827 13.2945 4.97748 14 7.00004 14s4.12176 -0.7055 5.40736 -2.2152c1.1716 -1.3758 1.68 -3.35783 1.5811 -5.24276 -0.0988 -1.88425 -0.812 -3.79489 -2.2395 -4.98731ZM7.87691 3.7829c0 -0.34518 -0.27982 -0.625 -0.625 -0.625 -0.34517 0 -0.625 0.27982 -0.625 0.625v0.31657c0 0.34518 0.27983 0.625 0.625 0.625 0.34518 0 0.625 -0.27982 0.625 -0.625V3.7829ZM5.14498 6.01923c0 -0.34518 0.27982 -0.625 0.625 -0.625h0.48689c0.88685 0 1.60579 0.71894 1.60577 1.6058v1.88259c0.33235 0.03652 0.66758 0.10241 1.01035 0.19769 0.33257 0.09243 0.52723 0.43697 0.4348 0.76954 -0.09244 0.33255 -0.43698 0.52725 -0.76955 0.43485 -0.89263 -0.2482 -1.69361 -0.2482 -2.58624 0 -0.33257 0.0924 -0.67711 -0.1023 -0.76954 -0.43485 -0.09244 -0.33257 0.10223 -0.67711 0.4348 -0.76954 0.33762 -0.09384 0.66793 -0.15919 0.99538 -0.19603V7.00003c0.00001 -0.19649 -0.15928 -0.3558 -0.35577 -0.3558h-0.48689c-0.34518 0 -0.625 -0.27983 -0.625 -0.625Z'/></g></svg>`;

        let card = document.createElement("div");
        card.className = "image-card-log";
        if (logRating) card.dataset.rating = logRating;
        if (ratingBlurred(logRating)) card.classList.add("is-nsfw");
        let thumbSrc = withBase('/api/gallery/thumb/' + pathUrlStr);
        let safeFn = escapeHtml(fn);
        const logHoverKind = isVideo ? 'video' : (ext === 'gif' ? 'gif' : '');
        const logFullU = fullImageUrl(pathUrlStr, fn);
        const logHoverU = logHoverKind === 'video' ? previewImageUrl(pathUrlStr, fn) : logFullU;
        const logHoverAttr = logHoverKind ? ` data-hover="${logHoverKind}" data-hover-src="${logHoverU}" data-thumb="${thumbSrc}"` : '';

        card.innerHTML = `
        <div class="img-card-left"${logHoverAttr}>
        <!-- استفاده از Date.now برای جلوگیری از باگ لود شدن -->
        <img src="${thumbSrc}" data-ofi="${pathUrlStr}" data-action="open-full" data-arg="${pathUrlStr}" data-arg2="${safeFn}" data-fb="${fallbackSrc}" data-img="thumb" style="cursor: pointer;">${isVideo ? '<span class="gallery-card-play"></span>' : ''}
        </div>
        <div class="img-card-right">
        <div class="img-card-title" style="display:flex;align-items:center;gap:8px;opacity:1;padding:2px;"><span style="display:inline-flex;gap:6px;flex-shrink:0;">${logArtistBadge}</span></div>
        <div class="img-card-tags">${tagsHtml}</div>
        ${ratingHtml}
        </div>
        `;
        appendLogCard(cb, card);
        return;
    }

    if (raw.includes("[FAILED]") || raw.includes("ERROR") || raw.includes("BAN") || raw.includes("API Alert:")) {
        showToast(hideFileNames(raw.replace(/\[.*?\]/g, '').split("|PATH|")[0].trim()), { warn: true, icon: `<svg class="icon" viewBox="0 0 14 14" data-grid="14" fill="none" aria-hidden="true" focusable="false"><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7.89003 1.0499C7.80611 0.886097 7.67861 0.748632 7.52158 0.652642 7.36455 0.556651 7.18407 0.505859 7.00003 0.505859c-0.18405 0 -0.36453 0.050792 -0.52156 0.146783 -0.15703 0.09599 -0.28453 0.233455 -0.36844 0.397258l-5.500004 11c-0.07671 0.1522 -0.113232 0.3215 -0.106098 0.4919 0.007134 0.1703 0.057688 0.3359 0.146861 0.4812 0.089172 0.1453 0.214003 0.2654 0.362641 0.3488 0.14863 0.0835 0.31613 0.1276 0.4866 0.1281H12.5c0.1705 -0.0005 0.338 -0.0446 0.4866 -0.1281 0.1487 -0.0834 0.2735 -0.2035 0.3627 -0.3488 0.0891 -0.1453 0.1397 -0.3109 0.1468 -0.4812 0.0072 -0.1704 -0.0294 -0.3397 -0.1061 -0.4919l-5.49997 -11Z"/><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7 5v3.25"/><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7 11c-0.13807 0 -0.25 -0.1119 -0.25 -0.25s0.11193 -0.25 0.25 -0.25"/><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7 11c0.13807 0 0.25 -0.1119 0.25 -0.25s-0.11193 -0.25 -0.25 -0.25"/></svg>` });
        return;
    }

    if (raw.includes("Phase 2") || raw.includes("Terminated") || raw.includes("Initializing") || raw.includes("Total valid items found") || raw.includes("Notice:") || raw.includes("API error") || raw.includes("API Exception") || raw.includes("API BAN") || raw.includes("No more images") || raw.includes("No new images") || raw.includes("ZERO images") || raw.includes("0 images found") || raw.includes("End of database") || raw.includes("Authenticating") || raw.includes("Proxy:") || raw.includes("Enqueued") || raw.includes("Rating:") || raw.includes("Exclusions:")) {
        if (raw.includes("Terminated")) { workerRunning[tabID] = false; renderRunBtn(tabID); }
        let clean = raw.replace(/\[.*?\]/g, '').split("|PATH|")[0].trim();
        // ponytail: prettify quoted tags for display — split per site rules
        // (space sites: spaces+commas; NOSPACE sites: commas only so multi-word
        // tags stay whole), cap each tag; skip paths and filenames (slashes/dots)
        clean = clean.replace(/'([^']*)'/g, (m, t) => {
            if (/[/.]/.test(t)) return m;
            const parts = NOSPACE_SPLIT_SITES.includes(tabID) ? t.split(',') : t.split(/[\s,]+/);
            return "'" + parts.filter(p => p.trim()).map(p => cleanTagDisplay(p.trim())).join(', ') + "'";
        });
        clean = hideFileNames(clean);
        // escape log-derived text before it hits innerHTML — tags are
        // attacker-controlled; WARN_ICON swap happens after so the svg survives
        clean = escapeHtml(clean);
        clean = clean.replace(/⚠️?/g, WARN_ICON);
        let card = document.createElement("div");
        card.className = "log-item system";
        card.innerHTML = `<span style="font-size:16px;display:inline-flex;"><svg class="icon" viewBox="0 0 48 48" data-grid="48" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" d="M18.98 2.458c0.805 -0.423 2.358 -0.958 5.02 -0.958s4.215 0.535 5.022 0.958c0.612 0.32 0.97 0.83 1.174 1.256 0.29 0.605 0.925 1.97 1.48 3.449a18.483 18.483 0 0 1 3.063 1.771c1.56 -0.26 3.061 -0.39 3.731 -0.443 0.47 -0.036 1.09 0.02 1.675 0.39 0.77 0.486 2.01 1.563 3.34 3.869 1.332 2.306 1.644 3.918 1.681 4.828 0.029 0.69 -0.233 1.255 -0.5 1.645a44.816 44.816 0 0 1 -2.25 3.01 18.738 18.738 0 0 1 0 3.534 44.867 44.867 0 0 1 2.25 3.01c0.267 0.39 0.529 0.954 0.5 1.645 -0.037 0.91 -0.35 2.522 -1.68 4.828 -1.332 2.306 -2.572 3.383 -3.341 3.87 -0.584 0.37 -1.204 0.425 -1.675 0.389a44.829 44.829 0 0 1 -3.731 -0.443 18.478 18.478 0 0 1 -3.063 1.771 44.816 44.816 0 0 1 -1.48 3.449c-0.204 0.426 -0.562 0.935 -1.174 1.256 -0.807 0.422 -2.36 0.958 -5.022 0.958 -2.662 0 -4.215 -0.535 -5.022 -0.958 -0.612 -0.32 -0.97 -0.83 -1.174 -1.256 -0.29 -0.605 -0.925 -1.97 -1.48 -3.449a18.48 18.48 0 0 1 -3.063 -1.771c-1.56 0.26 -3.062 0.39 -3.732 0.443 -0.47 0.036 -1.09 -0.02 -1.674 -0.39 -0.77 -0.486 -2.01 -1.563 -3.34 -3.869 -1.332 -2.306 -1.645 -3.918 -1.682 -4.828 -0.028 -0.69 0.234 -1.255 0.5 -1.645a44.84 44.84 0 0 1 2.25 -3.01 18.727 18.727 0 0 1 0 -3.534 44.844 44.844 0 0 1 -2.25 -3.01c-0.266 -0.39 -0.528 -0.954 -0.5 -1.645 0.038 -0.91 0.35 -2.522 1.681 -4.828 1.331 -2.306 2.572 -3.383 3.341 -3.87 0.584 -0.37 1.204 -0.425 1.675 -0.389 0.67 0.052 2.17 0.184 3.73 0.443a18.48 18.48 0 0 1 3.064 -1.771 44.852 44.852 0 0 1 1.48 -3.449c0.204 -0.426 0.562 -0.935 1.174 -1.256ZM32 24a8 8 0 1 1 -16 0 8 8 0 0 1 16 0Z" clip-rule="evenodd"></path></svg></span> <span style="flex:1;">${clean}</span>`;
        appendLogCard(cb, card);
        return;
    }

    // plain lines with no special pattern still deserve a row — otherwise
    // e.g. the pixiv auth steps and "Auth error: ..." are silently dropped
    let plain = document.createElement("div");
    plain.className = "log-item system";
    plain.innerHTML = `<span style="flex:1;">${escapeHtml(raw).replace(/⚠️?/g, WARN_ICON)}</span>`;
    appendLogCard(cb, plain);
}

// --- Rule34 Interactive Tag System ---
let currentRule34Tags = [];
function addRule34Tag() {
    let input = document.getElementById("rule34TagInput");
    if (!input) return;
    let added = false;
    chipsFromTyped(input.value).forEach(function(val) {
        if (!currentRule34Tags.includes(val)) { replaceTagToken(currentRule34Tags, val); added = true; }
    });
    if (added) {
        input.value = "";
        renderRule34Tags();
    }
}
function removeRule34Tag(tag) {
    currentRule34Tags = withoutTagToken(currentRule34Tags, tag);
    renderRule34Tags();
}
function renderRule34Tags() {
    let container = document.getElementById("rule34TagsContainer");
    let methodSelect = document.getElementById("rule34Method");
    if (!container) return;

    let hasNegative = currentRule34Tags.some(function(t) { return t.startsWith('-'); });
    if (hasNegative) {
        if (methodSelect) { if (methodSelect.value !== "and") setSelectValue(methodSelect, "and"); methodSelect.disabled = true; }
    } else {
        if (methodSelect) methodSelect.disabled = false;
    }

    renderTagChips(container, currentRule34Tags, null, "removeRule34Tag",
        { firstClass: 'positive', subClass: 'positive', neutralClass: 'positive',
          firstIcon: ZERO_CHECK_ICON, otherIcon: ZERO_CHECK_ICON });
}

// --- Gelbooru interactive tags (mirrors rule34; joined with ' ' for the worker) ---
// --- Booru chip rows: one factory, eight tag boxes --------------------------
// add/remove/render were per-site copy-paste; payload join, tab-clear and
// restore paths keep working through the returned object (chips.tags etc.)
function tagKey(tag) {
    return String(tag == null ? "" : tag).replace(/^-/, "").toLowerCase();
}
// a tag and its "-tag" exclusion are one choice: adding either replaces both
function replaceTagToken(list, val) {
    const key = tagKey(val);
    const removed = [];
    for (let i = list.length - 1; i >= 0; i--) {
        if (tagKey(list[i]) === key) removed.push(list.splice(i, 1)[0]);
    }
    list.push(val);
    return removed;
}
function withoutTagToken(list, tag) {
    const key = tagKey(tag);
    return list.filter(function(t) { return tagKey(t) !== key; });
}
function renderTagChips(container, tags, subTags, removeName, opts) {
    if (!container) return;
    opts = opts || {};
    const negClass = opts.negClass || 'warning';
    const firstClass = opts.firstClass || 'main';
    const subClass = opts.subClass || 'sub';
    const neutralClass = opts.neutralClass || 'neutral';
    const firstIcon = opts.firstIcon || ZERO_STAR_ICON;
    const otherIcon = opts.otherIcon || ZERO_CHECK_ICON;
    container.innerHTML = tags.map(function(t, idx) {
        const isNeg = t.startsWith('-');
        const text = isNeg ? t.substring(1) : t;
        const cls = isNeg ? negClass : (idx === 0 ? firstClass : (subTags && subTags.has(t) ? subClass : neutralClass));
        const icon = isNeg ? '− ' : (idx === 0 ? firstIcon : otherIcon);
        return '<span class="v-tag ' + cls + '" data-action="chip-remove" data-arg="' + escapeHtml(removeName) + '" data-arg2="' + escapeHtml(t) + '" tabindex="0" role="button" aria-label="Remove tag ' + escapeHtml(cleanTagDisplay(text)) + '" style="cursor:pointer;" title="Click to remove">' + icon + escapeHtml(cleanTagDisplay(text)) + '</span>';
    }).join('');
}
function makeChips(name) {
    const chips = {
        tags: [],
        subTags: new Set(),
        add() {
            let input = document.getElementById(name + "Tag");
            if (!input) return;
            let added = false;
            let raw = ((input.dataset && input.dataset.raw) || "").trim().toLowerCase();
            // pretty box ("reze (chainsaw man)") vs raw tag ("reze_(chainsaw_man)"):
            // danTagForRequest reads dataset.raw so pretty text isn't shredded
            chipsFromTyped(danTagForRequest(name + "Tag")).forEach(function(val) {
                if (!chips.tags.includes(val)) {
                    replaceTagToken(chips.tags, val).forEach(function(t) { chips.subTags.delete(t); });
                    if (val === raw) chips.subTags.add(val);
                    added = true;
                }
            });
            if (added) { input.value = ""; delete input.dataset.raw; chips.render(); }
        },
        remove(tag) {
            chips.tags = withoutTagToken(chips.tags, tag);
            const key = tagKey(tag);
            chips.subTags.forEach(function(t) { if (tagKey(t) === key) chips.subTags.delete(t); });
            chips.render();
        },
        render() {
            let container = document.getElementById(name + "TagsContainer");
            if (!container) return;
            renderTagChips(container, chips.tags, chips.subTags, name + "Chips.remove");
        }
    };
    return chips;
}

const gelbooruChips = makeChips("gelbooru");
function addGelbooruTag() { gelbooruChips.add(); }
// --- NekosAPI tag dropdown (flat ~50-tag vocabulary, laid out in columns) ---
let currentNekosapiTags = []; // tokens: 'tag' = include, '-tag' = exclude
let nekosapiTagList = [];

function renderNekosapiTagDropdown() {
    let menu = document.getElementById("nekosapiTagDropdown");
    if (!menu) return;
    menu.innerHTML = nekosapiTagList.filter(function(t) {
        return !tagIsPermanentlyExcluded("nekosapi", t);
    }).map(function(t) {
        let exc = currentNekosapiTags.includes('-' + t);
        let inc = currentNekosapiTags.includes(t);
        return '<div class="dd-item' + (exc ? ' dd-excl' : '') + '" data-tag="' + escapeHtml(t) + '" data-action="nekosapi-toggle" data-ctx="nekosapi-toggle" tabindex="0" role="checkbox" aria-checked="' + (exc ? 'mixed' : String(inc)) + '" aria-label="' + escapeHtml(cleanTagDisplay(t)) + (exc ? ' (excluded)' : '') + '" title="Enter/Space: include · Delete: exclude"><span>' + escapeHtml(cleanTagDisplay(t)) + '</span><input type="checkbox" tabindex="-1" aria-hidden="true"' + (inc ? ' checked' : '') + '></div>';
    }).join('');
}

// same cycle as the tag toggles above; mutates the row in place — an innerHTML
// rebuild would detach the click target and the outside-click closer
// would fold the open menu
function nekosapiTagToggle(el, isRight) {
    let tag = el.dataset.tag;
    let next = isRight
        ? (currentNekosapiTags.includes('-' + tag) ? null : '-' + tag)
        : (currentNekosapiTags.includes(tag) ? null : tag);
    currentNekosapiTags = currentNekosapiTags.filter(function(t) { return t !== tag && t !== '-' + tag; });
    if (next) currentNekosapiTags.push(next);
    const exc = !!next && next[0] === '-';
    el.classList.toggle('dd-excl', exc);
    el.querySelector('input').checked = !!next && !exc;
    el.setAttribute('aria-checked', exc ? 'mixed' : String(!!next));
    let hidden = document.getElementById("nekosapiTag");
    if (hidden) hidden.value = currentNekosapiTags.join(" ");
    return false;
}

function syncNekosapiTags() {
    let hidden = document.getElementById("nekosapiTag");
    if (hidden) hidden.value = currentNekosapiTags.join(" ");
    renderNekosapiTagDropdown();
}

// --- Gelbooru tag watcher (chips mirror the downloader; ratings reuse the shared dropdown machinery) ---
let watcherTags = [];
let gelWatchers = [];
let editingWatcherId = null;
let _gelWatchersSeq = 0;
let _watcherSaving = false;
const _watcherBusy = new Set();  // ids with a toggle/delete in flight

function addWatcherTag() {
    let input = document.getElementById("watcherTag");
    if (!input) return;
    let added = false;
    chipsFromTyped(danTagForRequest('watcherTag')).forEach(function(val) {
        if (!watcherTags.includes(val)) { replaceTagToken(watcherTags, val); added = true; }
    });
    if (added) { input.value = ""; delete input.dataset.raw; renderWatcherTags(); }
}
function removeWatcherTag(tag) {
    watcherTags = withoutTagToken(watcherTags, tag);
    renderWatcherTags();
}
function renderWatcherTags() {
    let container = document.getElementById("watcherTagsContainer");
    if (!container) return;
    renderTagChips(container, watcherTags, null, "removeWatcherTag");
}
function watcherSourceId() {
    const el = document.getElementById("watcherSource");
    return (el && el.value) || "gelbooru";
}

// tag-suggest route per watcher source (source ids differ from the
// downloader tab keys: danbooru→dan, konachan→kona, ...)
const WATCHER_SUGGEST = {
    gelbooru: "gelbooru", danbooru: "dan", safebooru: "safe", rule34: "rule34",
    konachan: "kona", yande: "yande", sankaku: "sankaku", gsbooru: "gsbooru",
    zerochan: "zerochan", eshuushuu: "eshuushuu", anime_dl: "anime_dl",
};

function syncWatcherRatingBox() {
    const src = NOTIF_SOURCES[watcherSourceId()] || {};
    // sources without rating semantics hide the dropdown entirely
    const rbox = document.getElementById("watcherRatingBox");
    if (rbox) rbox.style.display = (src.ratings === false) ? "none" : "";
    // X watches an account, not tags
    const isX = watcherSourceId() === "x";
    const label = document.getElementById("watcherTagLabel");
    if (label) label.textContent = isX ? "Account:" : "Watch tags:";
    const input = document.getElementById("watcherTag");
    if (input) input.placeholder = isX ? "e.g. @artist or x.com/artist" : "e.g. rem_blue_hair, 1girl";
}

function onWatcherSourceChange(sel) {
    cancelGelWatcherEdit();
    syncWatcherRatingBox();
    loadGelWatchers();
}

async function loadGelWatchers() {
    // Sequenced: overlapping loads (tab switch + save + check-now
    // timer) could land out of order and resurrect a deleted or
    // re-enabled watcher in the list.
    const seq = ++_gelWatchersSeq;
    try {
        const r = await fetch("/api/watchers");
        const d = await r.json();
        if (seq !== _gelWatchersSeq) return;
        gelWatchers = d.watchers || [];
        renderGelWatcherList();
    } catch (e) { if (seq === _gelWatchersSeq) console.error("watchers load failed", e); }
}

function relTime(ts) {
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 90) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " d ago";
}

function renderGelWatcherList() {
    const box = document.getElementById("gelWatcherList");
    if (!box) return;
    if (!gelWatchers.length) {
        box.innerHTML = `<div style="opacity:0.6; font-size:13px;">No watchers yet — add tags above to get notified about new matching posts.</div>`;
        return;
    }
    box.innerHTML = gelWatchers.map(w => {
        const ratings = (w.ratings || []).map(r => (GEL_RATING_LABEL[r.split(":")[1]] || r)).join(", ") || "All ratings";
        const last = w.last_checked_at ? relTime(w.last_checked_at) : "never";
        const site = (NOTIF_SOURCES[w.source] && NOTIF_SOURCES[w.source].name) || w.source;
        const state = w.enabled ? "" : " (disabled)";
        const err = w.error ? `<div style="color:#e08585; font-size:11px;">${WARN_ICON} ${escapeHtml(w.error)} ${WARN_ICON}</div>` : "";
        const pending = !w.initialized ? `<div style="opacity:0.6; font-size:11px;">first check establishes a baseline (no notifications)</div>` : "";
        return `<div style="border:1px solid var(--border-color); border-radius:8px; padding:8px 10px; display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
            <div style="flex:1; min-width:200px;">
                <div style="font-size:13px; font-weight:bold;">${escapeHtml(w.tags.map(t => t.startsWith("-") ? "-" + cleanTagDisplay(t.slice(1)) : cleanTagDisplay(t)).join(" "))}${state}</div>
                <div style="font-size:11px; opacity:0.7;">${escapeHtml(site)} · ${escapeHtml(ratings)} · checked ${last} · every ${escapeHtml(String(w.interval_minutes))} min</div>
                ${err}${pending}
            </div>
            <button class="action-btn" data-action="watcher-edit" data-arg="${escapeHtml(w.watcher_id)}">Edit</button>
            <button class="action-btn" data-action="watcher-toggle" data-arg="${escapeHtml(w.watcher_id)}" data-arg2="${!w.enabled}">${w.enabled ? "Disable" : "Enable"}</button>
            <button class="action-btn stop-btn" data-action="watcher-delete" data-arg="${escapeHtml(w.watcher_id)}" title="Delete watcher" style="display: inline-flex; align-items: center; justify-content: center; padding: 9px 14px;"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path stroke="currentColor" stroke-width="2.5" stroke-linecap="round" d="M6 6l12 12M18 6L6 18"/></svg></button>
        </div>`;
    }).join("");
}

async function saveGelWatcher() {
    // Double-submit guard: a second click while the POST is in
    // flight created a duplicate watcher (create) or raced the
    // update against itself.
    if (_watcherSaving) return;
    if (!watcherTags.length) { showToast("Add at least one tag first", { warn: true }); return; }
    _watcherSaving = true;
    const saveBtn = document.getElementById("watcherSaveBtn");
    if (saveBtn) saveBtn.disabled = true;
    try {
        await _saveGelWatcherOnce();
    } finally {
        _watcherSaving = false;
        if (saveBtn) saveBtn.disabled = false;
    }
}

async function _saveGelWatcherOnce() {
    const body = {
        source: watcherSourceId(),
        tags: watcherTags,
        // rating-less sources hide the dropdown; its stale value must
        // not ride along (the server rejects ratings it cannot apply)
        ratings: (NOTIF_SOURCES[watcherSourceId()] || {}).ratings === false
            ? []
            : (document.getElementById("watcherGelRating").value || "").split(/\s+/).filter(Boolean),
        interval_minutes: parseInt(document.getElementById("watcherInterval").value, 10) || 5,
    };
    const url = editingWatcherId ? "/api/watchers/" + editingWatcherId : "/api/watchers";
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json();
    if (!r.ok) { showToast(d.error || "Failed to save watcher", { warn: true }); return; }
    showToast(editingWatcherId ? "Watcher updated - fresh baseline on next check" : "Watcher added - baseline on first check");
    cancelGelWatcherEdit();
    await loadGelWatchers();
}

function editGelWatcher(id) {
    const w = gelWatchers.find(x => x.watcher_id === id);
    if (!w) return;
    // switch the form's site first — its change handler cancels any edit
    const ssel = document.getElementById("watcherSource");
    if (ssel && w.source) setSelectValue(ssel, w.source);
    editingWatcherId = id;
    watcherTags = (w.tags || []).slice();
    renderWatcherTags();
    const hidden = document.getElementById("watcherGelRating");
    hidden.value = (w.ratings || []).join(" ");
    hidden.dispatchEvent(new Event("change", { bubbles: true })); // syncs checkboxes + label
    const iv = document.getElementById("watcherInterval");
    const ivVal = String(w.interval_minutes || 5);
    if (iv && ![...iv.options].some(o => o.value === ivVal)) {
        const opt = document.createElement("option"); // custom values keep their own menu entry
        opt.value = ivVal; opt.textContent = ivVal + " min";
        iv.appendChild(opt);
    }
    if (iv) setSelectValue(iv, ivVal);
    const sb = document.getElementById("watcherSaveBtn");
    if (sb) sb.textContent = "Update Watcher";
    const cb = document.getElementById("watcherCancelBtn");
    if (cb) cb.style.display = "inline-block";
}

function cancelGelWatcherEdit() {
    editingWatcherId = null;
    watcherTags = [];
    renderWatcherTags();
    const input = document.getElementById("watcherTag");
    if (input) { input.value = ""; delete input.dataset.raw; }
    const hidden = document.getElementById("watcherGelRating");
    if (hidden) { hidden.value = ""; hidden.dispatchEvent(new Event("change", { bubbles: true })); }
    const sb = document.getElementById("watcherSaveBtn");
    if (sb) sb.textContent = "Add Watcher";
    const cb = document.getElementById("watcherCancelBtn");
    if (cb) cb.style.display = "none";
}

// --- Permanent per-site tag excludes (sent as -tag with every download) ---
const TAG_EXCLUDE_MAX = { dan: 2 };
const TAG_EXCLUDE_LABELS = {
    anime_dl: "Anime DL", dan: "Danbooru", eshuushuu: "E-Shuushuu",
    gelbooru: "Gelbooru", gsbooru: "Gsbooru", kona: "Konachan",
    nekosapi: "NekosAPI", nekosia: "Nekosia", rule34: "Rule34",
    safe: "Safebooru", sankaku: "Sankaku", yande: "Yande.re", zero: "Zerochan",
};
const TAG_EXCLUDE_SUGGEST = { zero: "zerochan" };
const TAG_EXCLUDE_SPACE_SITES = ["anime_dl", "eshuushuu", "nekosapi", "zero"];
let tagExcludeTags = [];
let _tagExcludeSeq = 0;
let siteTagExcludes = {};
// every load/save runs through one chain, in issue order: two rapid
// add/remove clicks must not POST out of order (the older list landing
// last would resurrect a removed tag), and a load issued after a save
// must read the saved state, not race it
const _queueTagExclude = _promiseChain();
const _tagExcludeDirty = new Set();  // sites saved before the boot fetch lands
const siteTagExcludesReady = fetch("/api/tag-excludes")
    .then(function(r) { return r.json(); })
    .then(function(d) {
        const all = d.all || {};
        // a save that beat the boot fetch is newer than its snapshot
        _tagExcludeDirty.forEach(function(site) { all[site] = siteTagExcludes[site]; });
        siteTagExcludes = all;
        renderNekosapiTagDropdown();
    })
    .catch(function() {});

function tagExcludeSiteId() {
    const el = document.getElementById("tagExcludeSite");
    return (el && el.value) || "dan";
}

function tagExclusionKey(tag, site) {
    const base = String(tag == null ? "" : tag).replace(/^-/, "").trim();
    return (TAG_EXCLUDE_SPACE_SITES.includes(site) ? base : base.replace(/\s+/g, "_")).toLowerCase();
}

function tagIsPermanentlyExcluded(site, tag) {
    if (!site) return false;
    const key = tagExclusionKey(tag, site);
    return (siteTagExcludes[site] || []).some(function(t) {
        return tagExclusionKey(t, site) === key;
    });
}

function chipStateForSite(site) {
    if (site === "zero") return { list: currentZerochanTags, sub: zerochanSubTags, render: renderZerochanTags };
    if (site === "dan") return { list: currentDanTags, sub: danSubTags, render: renderDanTags };
    if (site === "rule34") return { list: currentRule34Tags, render: renderRule34Tags };
    if (site === "anime_dl") return { list: currentAnimeDlTags, sub: animeDlSubTags, render: renderAnimeDlTags };
    if (site === "nekosapi") return { list: currentNekosapiTags, render: syncNekosapiTags };
    const chips = {
        eshuushuu: eshuushuuChips, gelbooru: gelbooruChips, gsbooru: gsbooruChips,
        kona: konaChips, nekosia: nekosiaChips, safe: safeChips,
        sankaku: sankakuChips, yande: yandeChips,
    }[site];
    return chips ? { list: chips.tags, sub: chips.subTags, render: chips.render } : null;
}

// a permanent exclude is the same choice as a search chip: do not keep both
function stripExcludedChips(site, tags) {
    const state = chipStateForSite(site);
    if (!state) return;
    const keys = new Set((tags || []).map(function(t) { return tagExclusionKey(t, site); }));
    for (let i = state.list.length - 1; i >= 0; i--) {
        if (keys.has(tagExclusionKey(state.list[i], site))) {
            const removed = state.list.splice(i, 1)[0];
            if (state.sub) state.sub.delete(removed);
        }
    }
    state.render();
}

function tagExcludeValues(site) {
    const raw = danTagForRequest("tagExcludeInput");
    if (["zero", "anime_dl", "eshuushuu", "nekosapi"].includes(site)) {
        return raw.split(",").map(function(s) { return s.trim(); })
            .filter(Boolean)
            .map(function(s) { return site === "zero" ? s : s.toLowerCase(); });
    }
    return chipsFromTyped(raw);
}

function loadTagExcludes() {
    const site = tagExcludeSiteId();
    const box = document.getElementById("tagExcludeChips");
    if (box) { box.innerHTML = '<span class="tag-exclude-empty">Loading…</span>'; box.style.pointerEvents = 'none'; box.style.opacity = '.55'; }
    const addBtn = document.querySelector('[data-arg="addTagExclude"]');
    if (addBtn) addBtn.disabled = true;
    const seq = ++_tagExcludeSeq;
    return _queueTagExclude(async function() {
        let tags;
        try {
            const r = await fetch("/api/tag-excludes?site=" + encodeURIComponent(site));
            if (!r.ok) throw new Error("tag-excludes " + r.status);
            const d = await r.json();
            tags = d.tags || [];
        } catch (e) { return; }  // transient failure keeps the known list
        siteTagExcludes[site] = tags.slice();
        if (seq !== _tagExcludeSeq || tagExcludeSiteId() !== site) return;
        tagExcludeTags = tags;
        stripExcludedChips(site, tagExcludeTags);
        renderTagExcludeChips();
    });
}

function renderTagExcludeChips() {
    const box = document.getElementById("tagExcludeChips");
    if (!box) return;
    box.style.pointerEvents = ''; box.style.opacity = '';
    const addBtn2 = document.querySelector('[data-arg="addTagExclude"]');
    if (addBtn2) addBtn2.disabled = false;
    const site = tagExcludeSiteId();
    const cap = TAG_EXCLUDE_MAX[site];
    const hint = document.getElementById("tagExcludeHint");
    if (hint) hint.textContent = cap
        ? `${TAG_EXCLUDE_LABELS[site] || site} free accounts allow at most ${cap} excluded tags (3-tag search limit).`
        : `These tags are excluded from every download on ${TAG_EXCLUDE_LABELS[site] || site}.`;
    if (!tagExcludeTags.length) {
        box.innerHTML = '<span class="tag-exclude-empty">No excluded tags for this site yet.</span>';
        return;
    }
    box.innerHTML = tagExcludeTags.map(function(t) {
        return '<span class="v-tag warning" data-action="remove-tag-exclude" data-arg="' + escapeHtml(t) + '" tabindex="0" role="button" aria-label="Remove excluded tag ' + escapeHtml(t) + '" title="Click to remove">' + ICON_X + ' ' + escapeHtml(cleanTagDisplay(t)) + '</span>';
    }).join('');
}

// next may be a mutator(currentTags) -> nextTags|null: it runs inside the
// chain against the latest list, so rapid clicks compose instead of each
// snapshotting the pre-click list and undoing the previous click
function saveTagExcludes(next, site) {
    site = site || tagExcludeSiteId();
    const seq = ++_tagExcludeSeq;
    return _queueTagExclude(async function() {
        // siteTagExcludes is updated by every landed save/load; the chip
        // list only renders for the latest seq, so it can lag one save
        const current = siteTagExcludes[site] || (site === tagExcludeSiteId() ? tagExcludeTags : []);
        const tags = typeof next === "function" ? next(current.slice()) : next;
        if (!tags) return false;
        let r, d;
        try {
            r = await fetch("/api/tag-excludes", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ site: site, tags: tags })
            });
            d = await r.json();
        } catch (e) {
            showToast("Failed to save excluded tags", { warn: true, icon: WARN_ICON });
            return false;
        }
        if (!r.ok) {
            showToast(d.error || "Failed to save excluded tags", { warn: true, icon: WARN_ICON });
            return false;
        }
        const saved = d.tags || [];
        siteTagExcludes[site] = saved.slice();
        _tagExcludeDirty.add(site);
        if (seq === _tagExcludeSeq && tagExcludeSiteId() === site) {
            tagExcludeTags = saved;
            stripExcludedChips(site, tagExcludeTags);
            renderTagExcludeChips();
        }
        return true;
    });
}

async function addTagExclude() {
    const input = document.getElementById("tagExcludeInput");
    if (!input) return;
    const site = tagExcludeSiteId();
    const cap = TAG_EXCLUDE_MAX[site] || 20;
    const values = tagExcludeValues(site);
    const typed = input.value;
    let overflow = false, unchanged = false;
    const saved = await saveTagExcludes(function(current) {
        const next = current.slice();
        values.forEach(function(val) {
            if (!next.includes(val)) next.push(val);
            if (next.length > cap) overflow = true;
        });
        if (overflow) return null;
        if (next.length === current.length) { unchanged = true; return null; }
        return next;
    }, site);
    if (overflow) {
        showToast(`${TAG_EXCLUDE_LABELS[site] || site} allows at most ${cap} excluded tags`, { warn: true, icon: WARN_ICON });
        return;
    }
    if ((saved || unchanged) && input.value === typed) {
        input.value = ""; delete input.dataset.raw;
    }
}

async function removeTagExclude(tag) {
    const site = tagExcludeSiteId();
    await saveTagExcludes(function(current) {
        return current.filter(function(t) { return t !== tag; });
    }, site);
}

async function toggleGelWatcher(id, enabled) {
    if (_watcherBusy.has(id)) return;
    _watcherBusy.add(id);
    try {
        await fetch("/api/watchers/" + id, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: enabled }) });
        await loadGelWatchers();
    } finally { _watcherBusy.delete(id); }
}

async function deleteGelWatcher(id) {
    if (_watcherBusy.has(id)) return;
    _watcherBusy.add(id);
    try {
        if (!await customConfirm("Delete this watcher? Its notifications stay in the Notifications tab.", "Delete")) return;
        await fetch("/api/watchers/" + id, { method: "DELETE" });
        await loadGelWatchers();
    } finally { _watcherBusy.delete(id); }
}

function checkGelWatchersNow() {
    // no source: the panel lists every site's watchers
    fetch("/api/watchers/check_now", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) })
        .then(r => r.json())
        .then(d => {
            if (d.started) showToast("Checking watchers…");
            else showToast("A check is already running", { warn: true });
            setTimeout(loadGelWatchers, 6000);
        })
        .catch(() => {});
}

// --- E-Shuushuu interactive tags (mirrors gelbooru; joined with ' ' for the worker) ---
const eshuushuuChips = makeChips("eshuushuu");
function addEshuushuuTag() {
    let input = document.getElementById("eshuushuuTag");
    if (!input) return;
    let added = false;
    // e-shuushuu tags contain spaces ("fire keeper") — comma is the only
    // separator; a picked raw tag stays one chip, the rest splits on commas
    let full = danTagForRequest('eshuushuuTag').trim().toLowerCase();
    let raw = ((input.dataset && input.dataset.raw) || "").trim().toLowerCase();
    let vals;
    if (raw && (full === raw || full.startsWith(raw + ' ') || full.startsWith(raw + ','))) {
        vals = [raw].concat(full.slice(raw.length).split(',').map(s => s.trim()).filter(Boolean));
    } else {
        vals = full.split(',').map(s => s.trim()).filter(Boolean);
    }
    vals.forEach(function(val) {
        if (!eshuushuuChips.tags.includes(val)) {
            replaceTagToken(eshuushuuChips.tags, val).forEach(function(t) { eshuushuuChips.subTags.delete(t); });
            if (val === raw) eshuushuuChips.subTags.add(val);
            added = true;
        }
    });
    if (added) { input.value = ""; delete input.dataset.raw; eshuushuuChips.render(); }
}
eshuushuuChips.add = addEshuushuuTag;

// --- Gsbooru interactive tags (mirrors gelbooru; joined with ' ' for the worker) ---
const gsbooruChips = makeChips("gsbooru");
function addGsbooruTag() { gsbooruChips.add(); }

// --- Konachan interactive tags (mirrors gelbooru; joined with ' ' for the worker) ---
const konaChips = makeChips("kona");
function addKonaTag() { konaChips.add(); }

// --- Nekosia interactive tags (mirrors gelbooru; first chip is the category) ---
const nekosiaChips = makeChips("nekosia");
function addNekosiaTag() { nekosiaChips.add(); }

// --- Safebooru interactive tags (mirrors gelbooru; joined with ' ' for the worker) ---
const safeChips = makeChips("safe");
function addSafeTag() { safeChips.add(); }

// --- Sankaku interactive tags (mirrors gelbooru; joined with ' ' for the worker) ---
const sankakuChips = makeChips("sankaku");
function addSankakuTag() { sankakuChips.add(); }

// --- Yande.re interactive tags (mirrors gelbooru; joined with ' ' for the worker) ---
const yandeChips = makeChips("yande");
function addYandeTag() { yandeChips.add(); }

// --- Zerochan interactive tags (mirrors rule34; joined with ',' for the worker) ---
let currentZerochanTags = [];
let zeroSubtagCache = {};
let zerochanSubTags = new Set();
function addZerochanTagName(name, viaSubtag) {
    // ponytail: zerochan tags are proper nouns ("RezDen") — never lowercase
    let val = (name || "").trim();
    if (val && !currentZerochanTags.includes(val)) {
        replaceTagToken(currentZerochanTags, val).forEach(function(t) { zerochanSubTags.delete(t); });
        if (viaSubtag) zerochanSubTags.add(val);
        renderZerochanTags();
    }
}
function addZerochanTag() {
    let input = document.getElementById("zeroTag");
    if (!input) return;
    addZerochanTagName(input.value);
    input.value = "";
    renderZerochanTags();
    input.focus();
}
function removeZerochanTag(tag) {
    currentZerochanTags = withoutTagToken(currentZerochanTags, tag);
    const key = tagKey(tag);
    zerochanSubTags.forEach(function(t) { if (tagKey(t) === key) zerochanSubTags.delete(t); });
    renderZerochanTags();
}
const ZERO_STAR_ICON = '<svg class="icon" viewBox="0 0 14 14" data-grid="14" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" d="M7 0.276855c-0.19843 0 -0.39272 0.056768 -0.55993 0.163603 -0.16508 0.10547 -0.29697 0.255388 -0.38055 0.432443L4.47196 4.07799c-0.00312 0.0063 -0.00611 0.01266 -0.00896 0.01909 -0.00071 0.00159 -0.00183 0.00298 -0.00324 0.00401 -0.00141 0.00103 -0.00306 0.00168 -0.0048 0.00187 -0.00609 0.00067 -0.01217 0.00146 -0.01823 0.00236l-3.495581 0.51786c-0.193204 0.01879 -0.377444 0.09129 -0.531759 0.20949 -0.159672 0.12231 -0.280454 0.28829 -0.3477142 0.47784 -0.06726016 0.18955 -0.0781133 0.39454 -0.0312442 0.59014 0.0466876 0.19483 0.1486564 0.37202 0.2936224 0.51027L2.88283 8.87974l-0.00004 0.00005 0.00587 0.00548c0.00365 0.00342 0.0064 0.00769 0.00798 0.01244 0.00158 0.00474 0.00195 0.00981 0.00107 0.01473l-0.00056 0.00327 -0.60974 3.56839 -0.00015 0.0009c-0.0335 0.1934 -0.01214 0.3923 0.06167 0.5741 0.07391 0.1822 0.19747 0.3399 0.3566 0.4553 0.15914 0.1153 0.34746 0.1837 0.54354 0.1973 0.19569 0.0136 0.39127 -0.0279 0.56457 -0.1197l0.00006 -0.0001 0.00099 -0.0005 3.14948 -1.6645c0.01129 -0.0049 0.0235 -0.0075 0.03585 -0.0075s0.02455 0.0026 0.03585 0.0075l3.14943 1.6645 0.0006 0.0003c0.1734 0.0921 0.3692 0.1337 0.565 0.12 0.1961 -0.0136 0.3844 -0.082 0.5436 -0.1973 0.1591 -0.1154 0.2827 -0.2731 0.3566 -0.4553 0.0738 -0.1818 0.0951 -0.3806 0.0617 -0.5739l-0.0002 -0.0011 -0.6097 -3.5684 -0.0006 -0.00326c-0.0009 -0.00492 -0.0005 -0.00999 0.0011 -0.01473 0.0015 -0.00474 0.0043 -0.00902 0.0079 -0.01244l0.0001 0.00005 0.0058 -0.00558 2.5588 -2.46885c0.1449 -0.13825 0.2469 -0.31542 0.2936 -0.51024 0.0468 -0.1956 0.036 -0.40059 -0.0313 -0.59014 -0.0672 -0.18955 -0.188 -0.35553 -0.3477 -0.47784 -0.1543 -0.1182 -0.3385 -0.1907 -0.5317 -0.20949l-3.49562 -0.51786c-0.00606 -0.0009 -0.01214 -0.00169 -0.01823 -0.00236 -0.00174 -0.00019 -0.0034 -0.00084 -0.00481 -0.00187 -0.00141 -0.00103 -0.00252 -0.00242 -0.00323 -0.00401 -0.00285 -0.00643 -0.00584 -0.01279 -0.00896 -0.01909L7.94048 0.872887C7.8569 0.695838 7.72501 0.545925 7.55994 0.440458 7.39272 0.333623 7.19843 0.276855 7 0.276855Z"/></svg>';
const ZERO_CHECK_ICON = '<svg class="icon" viewBox="0 0 14 14" data-grid="14" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" d="M13.637 1.198a1 1 0 0 1 0.134 1.408l-8.04 9.73 -0.003 0.002a1.922 1.922 0 0 1 -1.5 0.693 1.923 1.923 0 0 1 -1.499 -0.748l-0.001 -0.002L0.21 9.045a1 1 0 1 1 1.578 -1.228l2.464 3.167 7.976 -9.652a1 1 0 0 1 1.408 -0.134Z"/></svg>';
function renderZerochanTags() {
    let container = document.getElementById("zeroTagsContainer");
    if (!container) return;
    renderTagChips(container, currentZerochanTags, zerochanSubTags, "removeZerochanTag");
}
// one token per suggest/subtag render: any newer keystroke, close, pick or
// subtag request bumps it, and a late response whose token moved on must
// not repaint the dropdown
function _nextSuggestSeq(input) {
    const n = String(parseInt(input.dataset.suggestSeq || "0", 10) + 1);
    input.dataset.suggestSeq = n;
    return n;
}
// Shared by both autosuggest engines (initAutosuggest + setupAutosuggest):
// the engines keep their own fetch/pick deltas, but query parsing, keyboard
// navigation, active-row rendering, row construction and label dedupe must
// not drift apart again.
function suggestQueryParts(value) {
    const val = String(value || "").trim();
    const isNegative = val.startsWith("-");
    return { val, isNegative, queryVal: isNegative ? val.substring(1) : val };
}
function suggestNavIndex(event, activeIndex, itemCount) {
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return null;
    event.preventDefault();
    if (!itemCount) return -1;
    if (event.key === "ArrowDown") return activeIndex + 1 >= itemCount ? 0 : activeIndex + 1;
    if (event.key === "ArrowUp") return activeIndex - 1 < 0 ? itemCount - 1 : activeIndex - 1;
    return event.key === "Home" ? 0 : itemCount - 1;
}
function setSuggestActive(input, items, activeIndex) {
    for (let i = 0; i < items.length; i++) items[i].classList.remove("active");
    if (activeIndex > -1 && items[activeIndex]) {
        items[activeIndex].classList.add("active");
        items[activeIndex].scrollIntoView({ block: "nearest" });
    }
    suggestActiveDescendant(input, [...items], activeIndex);
}
function makeSuggestItem(dropdown, text, onPick, onHover, color) {
    const div = document.createElement("div");
    div.className = "autosuggest-item";
    if (color) div.style.color = color;
    div.textContent = text;
    div.onclick = onPick;
    div.onmouseenter = function() { onHover(div); };
    dropdown.appendChild(div);
    return div;
}
// One click-away registry for every suggest box, both engines: the
// old hardcoded id list drifted from the boxes actually created.
const _suggestBoxes = [];
function registerSuggestBox(input, dropdown, closeFn) {
    if (!_suggestBoxes.length) {
        document.addEventListener("click", function(e) {
            for (const box of _suggestBoxes)
                if (e.target !== box.input && e.target !== box.dropdown) box.close();
        });
    }
    _suggestBoxes.push({ input, dropdown, close: closeFn });
}
function suggestLabelSeen(seen, label) {
    // distinct site tags can render identically (zani_(x) vs zani_(x)_) —
    // one row per label, first occurrence wins
    const key = String(label || "").trim().toLowerCase();
    if (seen.has(key)) return true;
    seen.add(key);
    return false;
}
async function showZeroSubtags(dropdown, input) {
    if (!currentZerochanTags.length || input.value.trim() !== "") { dropdown.style.display = "none"; return; }
    const baseTag = currentZerochanTags[currentZerochanTags.length - 1].replace(/^-/, '');
    const token = _nextSuggestSeq(input);
    const stale = () => input.dataset.suggestSeq !== token || input.value.trim() !== ""
        || !currentZerochanTags.length || currentZerochanTags[currentZerochanTags.length - 1].replace(/^-/, '') !== baseTag;
    const key = baseTag.toLowerCase();
    if (!zeroSubtagCache[key]) {
        try {
            let resp = await fetch("/api/tags/zerochan/subtags", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tag: baseTag, net_config: globalNetConfig })
            });
            zeroSubtagCache[key] = await resp.json();
        } catch(e) { return; }  // do not cache a failure as "no subtags"
    }
    // ponytail: user kept typing while we fetched — normal suggest owns the box now
    if (stale()) return;
    await siteTagExcludesReady;
    if (stale()) return;
    const seenSubtagLabels = new Set();
    const items = (zeroSubtagCache[key] || []).filter(s => s && s.name && !currentZerochanTags.includes(s.name) && !tagIsPermanentlyExcluded("zero", s.name) && !suggestLabelSeen(seenSubtagLabels, cleanTagDisplay(s.name)));
    dropdown.innerHTML = "";
    if (!items.length) { dropdown.style.display = "none"; return; }
    items.forEach((s) => {
        let div = document.createElement("div");
        div.className = "autosuggest-item";
        div.textContent = cleanTagDisplay(s.name);
        div.title = s.kind || "";
        div.onclick = function() {
            _nextSuggestSeq(input);
            input.value = "";
            dropdown.style.display = "none";
            addZerochanTagName(s.name, true);
            input.focus();
        };
        dropdown.appendChild(div);
    });
    dropdown.style.display = "block";
}

// combobox ARIA for both suggest engines + subtag lists: one observer
// keeps role/ids/aria-expanded truthful however the rows were rendered
function setupComboboxAria(input, dropdown) {
    if (!input || !dropdown || input.dataset.comboboxAria) return;
    input.dataset.comboboxAria = "1";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", dropdown.id);
    dropdown.setAttribute("role", "listbox");
    const sync = () => {
        const items = dropdown.querySelectorAll(".autosuggest-item");
        items.forEach((it, i) => {
            it.id = dropdown.id + "-opt-" + i;
            it.setAttribute("role", "option");
            it.setAttribute("aria-selected", String(it.classList.contains("active")));
        });
        const open = dropdown.style.display === "block" && items.length > 0;
        input.setAttribute("aria-expanded", String(open));
        if (!open) input.removeAttribute("aria-activedescendant");
    };
    new MutationObserver(sync).observe(dropdown,
        { childList: true, attributes: true, attributeFilter: ["style", "class"], subtree: true });
    sync();
}
function suggestActiveDescendant(input, items, activeIndex) {
    items.forEach((it, i) => it.setAttribute("aria-selected", String(i === activeIndex)));
    if (activeIndex > -1 && items[activeIndex]) {
        if (!items[activeIndex].id) items[activeIndex].id = input.id + "-opt-" + activeIndex;
        input.setAttribute("aria-activedescendant", items[activeIndex].id);
    } else input.removeAttribute("aria-activedescendant");
}

// --- Autosuggest: one engine, five tag boxes -------------------------------
// debounce + in-flight-seq guard + keyboard nav + click-away; each site only
// supplies its deltas (endpoint, pick behavior, subtag hook, item shaping)
function initAutosuggest(cfg) {
    let timer = null;
    let activeIndex = -1;
    document.addEventListener("DOMContentLoaded", function() {
        let input = document.getElementById(cfg.inputId);
        let dropdown = document.getElementById(cfg.dropdownId);
        if (!input || !dropdown) return;
        setupComboboxAria(input, dropdown);
        input.removeAttribute("onkeydown");

        function setActive(items) { setSuggestActive(input, items, activeIndex); }
        function close() { clearTimeout(timer); timer = null; activeIndex = -1; input.dataset.suggestSeq = String((parseInt(input.dataset.suggestSeq || "0", 10) + 1)); dropdown.style.display = "none"; }

        input.addEventListener("input", function() {
            clearTimeout(timer);
            input.dataset.suggestSeq = String((parseInt(input.dataset.suggestSeq || "0", 10) + 1));
            if (cfg.clearOnInput) cfg.clearOnInput(input);
            let { val, isNegative, queryVal } = suggestQueryParts(input.value);
            if (!queryVal) {
                if (cfg.showSubtags) { activeIndex = -1; cfg.showSubtags(dropdown, input); return; }
                close();
                return;
            }
            if (queryVal.length < 2) { close(); return; }
            timer = setTimeout(async () => {
                // latest keystroke wins — an in-flight older fetch
                // must not overwrite the newer dropdown
                input.dataset.suggestSeq = String((parseInt(input.dataset.suggestSeq || "0", 10) + 1));
                let mySeq = input.dataset.suggestSeq;
                const excludeSiteAtFetch = typeof cfg.excludeSite === "function" ? cfg.excludeSite() : cfg.excludeSite;
                try {
                    let resp = await fetch("/api/tags/" + cfg.endpoint, {
                        method: "POST", headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ query: queryVal, net_config: globalNetConfig })
                    });
                    let data = await resp.json();
                    if (input.dataset.suggestSeq !== mySeq) return;
                    if (cfg.skipIfEmptyInput && input.value.trim() === "") return;
                    if (cfg.excludeSite) await siteTagExcludesReady;
                    // the ready await is a window for newer keystrokes, a
                    // close, or a dynamic site switch: recheck everything
                    if (input.dataset.suggestSeq !== mySeq || input.value.trim() !== val) return;
                    if ((typeof cfg.excludeSite === "function" ? cfg.excludeSite() : cfg.excludeSite) !== excludeSiteAtFetch) return;
                    if (data && data.length > 0) {
                        activeIndex = -1;
                        dropdown.innerHTML = "";
                        let excludeSite = excludeSiteAtFetch;
                        const seenLabels = new Set();
                        data.forEach((item) => {
                            let name = cfg.itemName
                                ? cfg.itemName(item)
                                : (typeof item === "string" ? item : (item.tag || item.value || ""));
                            if (!name) return;
                            if (excludeSite && tagIsPermanentlyExcluded(excludeSite, name)) return;
                            let finalTag = isNegative ? '-' + name : name;
                            const label = cleanTagDisplay(finalTag);
                            // eshuushuu rows carry a type (color) — same title
                            // in two types is two rows, exact dupes collapse
                            const typeKey = item && typeof item === "object" && item.type != null ? "|" + item.type : "";
                            if (suggestLabelSeen(seenLabels, label + typeKey)) return;
                            makeSuggestItem(dropdown, label,
                                function() { _nextSuggestSeq(input); activeIndex = -1; cfg.pick(finalTag, input, dropdown); },
                                function(div) {
                                    const items = dropdown.getElementsByClassName("autosuggest-item");
                                    activeIndex = [...items].indexOf(div); setActive(items);
                                },
                                cfg.itemColor ? cfg.itemColor(item) || '' : '');
                        });
                        // all rows filtered as excluded = no list, not an empty box
                        if (dropdown.children.length) dropdown.style.display = "block";
                        else close();
                    } else {
                        close();
                    }
                } catch(e) {
                    if (input.dataset.suggestSeq === mySeq) close();
                }
            }, 400); // 400ms debounce
        });

        input.addEventListener("keydown", function(e) {
            if (e.isComposing) return; // IME candidate Enter is not a pick
            if (e.key === "Tab") { close(); return; }
            if (e.key === "Escape" && dropdown.style.display !== "block") { close(); return; }
            if (dropdown.style.display === "block") {
                let items = dropdown.getElementsByClassName("autosuggest-item");
                const navIndex = suggestNavIndex(e, activeIndex, items.length);
                if (navIndex !== null) {
                    activeIndex = navIndex;
                    setActive(items);
                } else if (e.key === "Enter") {
                    e.preventDefault();
                    if (activeIndex > -1 && items[activeIndex]) {
                        items[activeIndex].click();
                    } else {
                        close();
                        cfg.enter();
                    }
                } else if (e.key === "Escape") {
                    e.preventDefault(); e.stopPropagation();
                    close();
                }
            } else {
                if (e.key === "Enter") {
                    e.preventDefault();
                    cfg.enter();
                } else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && input.value.trim() === "" && cfg.showSubtags) {
                    e.preventDefault();
                    cfg.showSubtags(dropdown, input);
                }
            }
        });
        if (cfg.showSubtags) {
            input.addEventListener("focus", function() {
                if (input.value.trim() === "") cfg.showSubtags(dropdown, input);
            });
        }
        registerSuggestBox(input, dropdown, close);
    });
}

// pick adds the tag straight to the chip list and clears the box
function pickAddTag(addFn) {
    return function(finalTag, input, dropdown) {
        input.value = "";
        dropdown.style.display = "none";
        addFn(finalTag);
        input.focus();
    };
}

initAutosuggest({
    inputId: "rule34TagInput", dropdownId: "rule34Autosuggest", endpoint: "rule34",
    excludeSite: "rule34",
    enter: () => addRule34Tag(),
    pick: function(finalTag, input, dropdown) {
        input.value = finalTag;
        dropdown.style.display = "none";
        input.focus();
        addRule34Tag();
    }
});

// --- Zerochan tag box: empty shows sub-tags of the last tag, typing suggests ---
// --- AnimeDL tag box: same pattern, joined with '&&', child tags standalone ---
let currentAnimeDlTags = [];
let animeDlSubtagCache = {};
let animeDlSubTags = new Set();
function addAnimeDlTagName(name, viaSubtag) {
    let val = (name || "").trim();
    if (val && !currentAnimeDlTags.includes(val)) {
        replaceTagToken(currentAnimeDlTags, val).forEach(function(t) { animeDlSubTags.delete(t); });
        if (viaSubtag) animeDlSubTags.add(val);
        renderAnimeDlTags();
    }
}
function addAnimeDlTag() {
    let input = document.getElementById("animeDlTag");
    if (!input) return;
    addAnimeDlTagName(input.value);
    input.value = "";
    renderAnimeDlTags();
    input.focus();
}
function removeAnimeDlTag(tag) {
    currentAnimeDlTags = withoutTagToken(currentAnimeDlTags, tag);
    const key = tagKey(tag);
    animeDlSubTags.forEach(function(t) { if (tagKey(t) === key) animeDlSubTags.delete(t); });
    renderAnimeDlTags();
}
function renderAnimeDlTags() {
    let container = document.getElementById("animeDlTagsContainer");
    if (!container) return;
    renderTagChips(container, currentAnimeDlTags, animeDlSubTags, "removeAnimeDlTag");
}
async function showAnimeDlSubtags(dropdown, input) {
    if (!currentAnimeDlTags.length || input.value.trim() !== "") { dropdown.style.display = "none"; return; }
    const baseTag = currentAnimeDlTags[currentAnimeDlTags.length - 1].replace(/^-/, '');
    const token = _nextSuggestSeq(input);
    const stale = () => input.dataset.suggestSeq !== token || input.value.trim() !== ""
        || !currentAnimeDlTags.length || currentAnimeDlTags[currentAnimeDlTags.length - 1].replace(/^-/, '') !== baseTag;
    const key = baseTag.toLowerCase();
    if (!animeDlSubtagCache[key]) {
        try {
            let resp = await fetch("/api/tags/anime_dl/subtags", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tag: baseTag, net_config: globalNetConfig })
            });
            animeDlSubtagCache[key] = await resp.json();
        } catch(e) { return; }  // do not cache a failure as "no subtags"
    }
    if (stale()) return;
    await siteTagExcludesReady;
    if (stale()) return;
    const seenSubtagLabels = new Set();
    const items = (animeDlSubtagCache[key] || []).filter(s => s && s.name && !currentAnimeDlTags.includes(s.name) && !tagIsPermanentlyExcluded("anime_dl", s.name) && !suggestLabelSeen(seenSubtagLabels, cleanTagDisplay(s.name)));
    dropdown.innerHTML = "";
    if (!items.length) { dropdown.style.display = "none"; return; }
    items.forEach((s) => {
        let div = document.createElement("div");
        div.className = "autosuggest-item";
        div.textContent = `${cleanTagDisplay(s.name)} (${s.count})`;
        div.title = s.kind || "";
        div.onclick = function() {
            _nextSuggestSeq(input);
            input.value = "";
            dropdown.style.display = "none";
            addAnimeDlTagName(s.name, true);
            input.focus();
        };
        dropdown.appendChild(div);
    });
    dropdown.style.display = "block";
}

// --- Danbooru tag box: same pattern, joined with ' ', related tags as subs ---
let currentDanTags = [];
let danSubtagCache = {};
let danSubTags = new Set();
function addDanTagName(name, viaSubtag) {
    let added = false;
    chipsFromTyped(name).forEach(function(val) {
        if (!currentDanTags.includes(val)) {
            replaceTagToken(currentDanTags, val).forEach(function(t) { danSubTags.delete(t); });
            if (viaSubtag) danSubTags.add(val);
            added = true;
        }
    });
    if (added) renderDanTags();
}
function addDanTag() {
    let input = document.getElementById("danTag");
    if (!input) return;
    addDanTagName(input.value);
    input.value = "";
    renderDanTags();
    input.focus();
}
function removeDanTag(tag) {
    currentDanTags = withoutTagToken(currentDanTags, tag);
    const key = tagKey(tag);
    danSubTags.forEach(function(t) { if (tagKey(t) === key) danSubTags.delete(t); });
    renderDanTags();
}
function renderDanTags() {
    let container = document.getElementById("danTagsContainer");
    if (!container) return;
    renderTagChips(container, currentDanTags, danSubTags, "removeDanTag");
}
async function showDanSubtags(dropdown, input) {
    if (!currentDanTags.length || input.value.trim() !== "") { dropdown.style.display = "none"; return; }
    const baseTag = currentDanTags[currentDanTags.length - 1].replace(/^-/, '');
    const token = _nextSuggestSeq(input);
    const stale = () => input.dataset.suggestSeq !== token || input.value.trim() !== ""
        || !currentDanTags.length || currentDanTags[currentDanTags.length - 1].replace(/^-/, '') !== baseTag;
    const key = baseTag.toLowerCase();
    if (!danSubtagCache[key]) {
        try {
            let resp = await fetch("/api/tags/dan/subtags", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tag: baseTag, net_config: globalNetConfig })
            });
            danSubtagCache[key] = await resp.json();
        } catch(e) { return; }  // do not cache a failure as "no subtags"
    }
    if (stale()) return;
    await siteTagExcludesReady;
    if (stale()) return;
    const seenSubtagLabels = new Set();
    const items = (danSubtagCache[key] || []).filter(s => s && (s.tag || s.name) && !currentDanTags.includes(s.tag || s.name) && !tagIsPermanentlyExcluded("dan", s.tag || s.name) && !suggestLabelSeen(seenSubtagLabels, cleanTagDisplay(s.tag || s.name)));
    dropdown.innerHTML = "";
    if (!items.length) { dropdown.style.display = "none"; return; }
    items.forEach((s) => {
        const nm = s.tag || s.name;
        let div = document.createElement("div");
        div.className = "autosuggest-item";
        div.textContent = `${cleanTagDisplay(nm)} (${s.count || 0})`;
        div.onclick = function() {
            _nextSuggestSeq(input);
            input.value = "";
            dropdown.style.display = "none";
            addDanTagName(nm, true);
            input.focus();
        };
        dropdown.appendChild(div);
    });
    dropdown.style.display = "block";
}


// Zerochan: empty input lists sub-tags of the last tag; typing suggests
// (the old block pointed at "zerochanTag"/"zerochanAutosuggest" — ids that
// exist nowhere — so the whole suggest never ran; these are the real ids)
initAutosuggest({
    inputId: "zeroTag", dropdownId: "zeroAutosuggest", endpoint: "zerochan",
    skipIfEmptyInput: true, showSubtags: showZeroSubtags, excludeSite: "zero",
    enter: () => addZerochanTag(),
    pick: pickAddTag(addZerochanTagName)
});

// AnimeDL: same pattern, joined with '&&', child tags standalone
initAutosuggest({
    inputId: "animeDlTag", dropdownId: "animeDlAutosuggest", endpoint: "anime_dl",
    skipIfEmptyInput: true, showSubtags: showAnimeDlSubtags, excludeSite: "anime_dl",
    enter: () => addAnimeDlTag(),
    pick: pickAddTag(addAnimeDlTagName)
});

// Danbooru: same pattern, joined with ' ', related tags as subs
initAutosuggest({
    inputId: "danTag", dropdownId: "danAutosuggest", endpoint: "dan",
    skipIfEmptyInput: true, showSubtags: showDanSubtags, excludeSite: "dan",
    enter: () => addDanTag(),
    pick: pickAddTag(addDanTagName)
});

// E-Shuushuu: rows colored by tag type; a pick fills the box, then adds the chip
const ESHU_TAG_COLOR = { 1: '#00e5e5', 2: '#ff69b4', 3: '#e67e00', 4: '#228b22' };
initAutosuggest({
    inputId: "eshuushuuTag", dropdownId: "eshuushuuAutosuggest", endpoint: "eshuushuu",
    excludeSite: "eshuushuu",
    clearOnInput: function(input) { delete input.dataset.raw; },
    itemName: (item) => (item && item.title) || "",
    itemColor: (item) => ESHU_TAG_COLOR[item && item.type] || "",
    enter: () => addEshuushuuTag(),
    pick: function(finalTag, input, dropdown) {
        let neg = finalTag.startsWith('-');
        input.value = (neg ? '-' : '') + cleanTagDisplay(neg ? finalTag.slice(1) : finalTag);
        input.dataset.raw = finalTag;
        dropdown.style.display = "none";
        input.focus();
        addEshuushuuTag();
    }
});


// Enhanced selects in throwaway modals (planning bulk rows) used to each
// add two document listeners + two MutationObservers that were never
// removed, retaining every detached wrap forever. One shared pair of
// document listeners closes open menus; a registry prunes observers of
// disconnected selects on each enhanceAllSelects() pass.
const _enhancedSelects = new Set();
let _selectCloseListeners = false;
function _pruneEnhancedSelects() {
    for (const rec of [..._enhancedSelects]) {
        if (rec.select.isConnected) continue;
        rec.observers.forEach(o => o.disconnect());
        _enhancedSelects.delete(rec);
    }
}
function closeAllSelects(except) {
    document.querySelectorAll('.custom-select.open').forEach(w => {
        if (w === except) return;
        if (w._csClose) w._csClose();
        else {
            w.classList.remove('open');
            const tr = w.querySelector('.cs-trigger');
            if (tr) { tr.setAttribute('aria-expanded', 'false'); tr.removeAttribute('aria-activedescendant'); }
        }
    });
}
let _csUid = 0;
function enhanceAllSelects() {
    _pruneEnhancedSelects();
    if (!_selectCloseListeners) {
        _selectCloseListeners = true;
        document.addEventListener('click', () => closeAllSelects());
        document.addEventListener('scroll', e =>
            document.querySelectorAll('.custom-select.open').forEach(w => {
                if (!w.contains(e.target)) { if (w._csClose) w._csClose(); else { w.classList.remove('open'); const tr = w.querySelector('.cs-trigger'); if (tr) { tr.setAttribute('aria-expanded', 'false'); tr.removeAttribute('aria-activedescendant'); } } }
            }), true);
    }
    document.querySelectorAll('select').forEach(enhanceSelect);
}

function enhanceSelect(select) {
    if (select.dataset.enhanced || select.closest('.custom-select')) return;
    // before wrap adoption — inside .custom-select the native node is CSS-hidden,
    // which would read as wasHidden for every select
    const wasHidden = select.style.display === 'none' || getComputedStyle(select).display === 'none';
    const wrap = document.createElement('div');
    wrap.className = 'custom-select';
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'cs-trigger';
    trigger.setAttribute('role', 'combobox');
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    // the native select is display:none, so its disabled state must be
    // mirrored on the trigger or a disabled control stays clickable
    trigger.disabled = select.disabled;
    const menu = document.createElement('div');
    menu.className = 'cs-menu';
    menu.setAttribute('role', 'listbox');
    menu.id = select.id ? select.id + '-listbox' : 'cs-listbox-' + (++_csUid);
    trigger.setAttribute('aria-controls', menu.id);
    const label = document.createElement('span');
    label.className = 'cs-label';
    // native select ends up display:none: carry its <label>/aria-label
    // purpose onto the trigger, or the name is only the selected value
    const purpose = (select.id && document.querySelector(`label[for="${select.id}"]`)?.textContent.trim().replace(/:$/, ''))
        || select.getAttribute('aria-label') || '';
    wrap.dataset.purpose = purpose;
    const syncTriggerName = () => trigger.setAttribute('aria-label',
        purpose ? `${purpose}: ${label.textContent}` : label.textContent);
    trigger.appendChild(label);
    select.parentNode.insertBefore(wrap, select);
    select.parentNode.removeChild(select);
    wrap.appendChild(trigger);
    wrap.appendChild(select);
    wrap.appendChild(menu);
    // native node hidden by CSS (.custom-select > select); do NOT set
    // inline display:none here — styleMo below mirrors inline display
    // to the wrap, so forcing it made any later style/disabled toggle
    // hide the whole control
    select.dataset.enhanced = '1';
    if (wasHidden) wrap.style.display = 'none';
    if (select.style.width) trigger.style.width = select.style.width;

    let kbIndex = -1, typeBuf = '', typeTimer = null;
    function renderItems() {
        menu.innerHTML = '';
        [...select.options].forEach((opt, i) => {
            const item = document.createElement('div');
            item.className = 'cs-item';
            item.id = menu.id + '-opt-' + i;
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', opt.selected ? 'true' : 'false');
            if (opt.disabled) { item.setAttribute('aria-disabled', 'true'); item.classList.add('disabled'); }
            item.textContent = opt.textContent;
            if (opt.selected) {
                item.classList.add('active');
                label.textContent = opt.textContent;
            }
            item.onpointerenter = () => { if (!opt.disabled) kbHighlight(i); };
            item.onclick = () => {
                if (select.disabled || opt.disabled) return;
                select.value = opt.value;
                label.textContent = opt.textContent;
                syncTriggerName();
                menu.querySelectorAll('.cs-item').forEach(i => { i.classList.remove('active'); i.setAttribute('aria-selected', 'false'); });
                item.classList.add('active');
                item.setAttribute('aria-selected', 'true');
                kbClose();
                trigger.focus();
                select.dispatchEvent(new Event('change', { bubbles: true }));
            };
            menu.appendChild(item);
        });
        if (label.textContent === '') label.textContent = select.options[select.selectedIndex] ? select.options[select.selectedIndex].textContent : '';
        syncTriggerName();
        if (wrap.classList.contains('open') && kbIndex >= 0) kbHighlight(kbIndex);
    }
    renderItems();
    // fixed-position open: an absolute menu inside a scrolling panel
    // (modals list boxes) gets clipped — the trigger rect pins the menu at
    // the spot absolute positioning gives. Coordinates must be measured
    // against the menu's REAL containing block: any ancestor with
    // filter/backdrop-filter/transform (the app's glass panel) replaces the
    // viewport as the fixed-position origin. A zero-position probe returns
    // that origin in viewport coords; the trigger's viewport rect minus the
    // probe lands the menu under the trigger in every engine.
    trigger.onclick = (e) => {
        e.stopPropagation();
        if (select.disabled) { wrap.classList.remove('open'); return; }
        if (!wrap.classList.contains('open')) {
            closeAllSelects(wrap);
            const r = trigger.getBoundingClientRect();
            menu.style.position = 'fixed';
            menu.style.minWidth = Math.max(r.width, 150) + 'px';
            wrap.classList.add('open');
            trigger.setAttribute('aria-expanded', 'true');
            menu.style.left = '0px';
            menu.style.top = '0px';
            const probe = menu.getBoundingClientRect();
            // clamp/flip inside viewport: bottom/right triggers used to
            // put items offscreen unreachable
            const mw = menu.offsetWidth, mh = menu.offsetHeight;
            let vx = Math.max(4, Math.min(r.left, window.innerWidth - mw - 4));
            let vy = r.bottom + 4;
            if (vy + mh > window.innerHeight - 4) vy = Math.max(4, r.top - mh - 4);
            menu.style.left = (vx - probe.left) + 'px';
            menu.style.top = (vy - probe.top) + 'px';
            kbHighlight(Math.max(0, select.selectedIndex));
        } else {
            kbClose();
        }
    };
    // cycle28: keyboard operation — arrows/Home/End move a kb-active
    // highlight (opening the menu if closed), Enter/Space commits it,
    // Escape closes without changing, printable keys typeahead.
    function kbItems() { return [...menu.querySelectorAll('.cs-item')]; }
    function kbHighlight(i) {
        const items = kbItems(); if (!items.length) return;
        kbIndex = Math.max(0, Math.min(items.length - 1, i));
        // step over disabled options in the direction of travel
        const dir = i >= kbIndex ? 1 : -1;
        while (items[kbIndex] && items[kbIndex].getAttribute('aria-disabled') === 'true'
               && kbIndex + dir >= 0 && kbIndex + dir < items.length) kbIndex += dir;
        items.forEach((it, j) => it.classList.toggle('kb-active', j === kbIndex));
        if (items[kbIndex]) trigger.setAttribute('aria-activedescendant', items[kbIndex].id);
        menu.scrollTop = Math.max(0, Math.min(menu.scrollTop, items[kbIndex].offsetTop)); if (items[kbIndex].offsetTop + items[kbIndex].offsetHeight > menu.scrollTop + menu.clientHeight) menu.scrollTop = items[kbIndex].offsetTop + items[kbIndex].offsetHeight - menu.clientHeight;
    }
    function kbOpen() {
        if (!wrap.classList.contains('open')) trigger.click();
        trigger.setAttribute('aria-expanded', 'true');
        kbHighlight(Math.max(0, select.selectedIndex));
    }
    function kbClose() {
        wrap.classList.remove('open');
        trigger.setAttribute('aria-expanded', 'false');
        trigger.removeAttribute('aria-activedescendant');
        kbItems().forEach(it => it.classList.remove('kb-active'));
        kbIndex = -1;
    }
    wrap._csClose = kbClose;
    // option mousedown must not blur the trigger (focus stays for AT)
    menu.addEventListener('mousedown', e => { if (e.target.closest('.cs-item')) e.preventDefault(); });
    trigger.addEventListener('keydown', e => {
        const open = wrap.classList.contains('open');
        if (e.key === 'Tab' && open) { kbClose(); return; }
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            if (!open) kbOpen();
            else kbHighlight(kbIndex + (e.key === 'ArrowDown' ? 1 : -1));
        } else if (e.key === 'Home' || e.key === 'End') {
            if (!open) return;
            e.preventDefault();
            kbHighlight(e.key === 'Home' ? 0 : kbItems().length - 1);
        } else if ((e.key === 'Enter' || e.key === ' ') && open && kbIndex >= 0) {
            e.preventDefault(); e.stopPropagation();
            const item = kbItems()[kbIndex];
            kbClose();
            if (item) item.click();
        } else if (e.key === 'Escape' && open) {
            if (_escBail(e)) return;
            e.preventDefault(); e.stopPropagation();
            kbClose();
        } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
            typeBuf += e.key.toLowerCase();
            clearTimeout(typeTimer);
            typeTimer = setTimeout(() => { typeBuf = ''; }, 600);
            const idx = [...select.options].findIndex(o => o.textContent.trim().toLowerCase().startsWith(typeBuf));
            if (idx >= 0) { if (!open) kbOpen(); kbHighlight(idx); }
        }
    });
    trigger.addEventListener('click', () =>
        trigger.setAttribute('aria-expanded', wrap.classList.contains('open') ? 'true' : 'false'));
    const observers = [];
    if (window.MutationObserver) {
        const mo = new MutationObserver(() => {
            if (!select.isConnected) { _pruneEnhancedSelects(); return; }
            renderItems();
        });
        mo.observe(select, { childList: true, subtree: true });
        const styleMo = new MutationObserver(() => {
            if (!select.isConnected) { _pruneEnhancedSelects(); return; }
            wrap.style.display = select.style.display === 'none' ? 'none' : '';
        });
        styleMo.observe(select, { attributes: true, attributeFilter: ['style'] });
        const disabledMo = new MutationObserver(() => {
            trigger.disabled = select.disabled;
            if (select.disabled) kbClose();
        });
        disabledMo.observe(select, { attributes: true, attributeFilter: ['disabled'] });
        observers.push(disabledMo);
        observers.push(mo, styleMo);
    }
    _enhancedSelects.add({ select, observers });
}

// ponytail: enhanced selects only refresh .cs-label on real menu clicks —
// programmatic value sets must go through here or the visible label goes stale
function setSelectValue(sel, value) {
    if (!sel) return;
    sel.value = value;
    syncEnhancedSelect(sel);
    sel.dispatchEvent(new Event('change', { bubbles: true }));
}

function setupAutosuggest(inputId, dropdownId, apiEndpoint, displayFn, enterFn, excludeSite) {
    let input = document.getElementById(inputId);
    let dropdown = document.getElementById(dropdownId);
    if (!input || !dropdown) return;
    setupComboboxAria(input, dropdown);

    let suggestTimer = null;
    let activeIndex = -1;
    function close() {
        clearTimeout(suggestTimer); suggestTimer = null;
        _nextSuggestSeq(input); activeIndex = -1;
        dropdown.style.display = "none";
    }
    registerSuggestBox(input, dropdown, close);

    input.addEventListener("input", function() {
        clearTimeout(suggestTimer);
        delete input.dataset.raw;
        // ponytail: stamp every keystroke — a slow earlier response must
        // never overwrite rows fetched for newer text (stale "1gir" rows)
        let mySeq = (parseInt(input.dataset.suggestSeq || "0", 10) + 1);
        input.dataset.suggestSeq = String(mySeq);
        let { val, isNegative, queryVal } = suggestQueryParts(input.value);

        if (queryVal.length < 2) {
            dropdown.style.display = "none";
            return;
        }

        suggestTimer = setTimeout(async () => {
            try {
                // apiEndpoint may be a function: the watcher form's site
                // select changes the suggest route while the input lives on
                const url = (typeof apiEndpoint === "function") ? apiEndpoint() : apiEndpoint;
                const siteAtFetch = typeof excludeSite === "function" ? excludeSite() : excludeSite;
                if (!url) { dropdown.style.display = "none"; return; }
                let resp = await fetch(url, {
                    method: "POST", headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ query: queryVal, net_config: globalNetConfig })
                });
                let data = await resp.json();
                if (String(input.dataset.suggestSeq || "0") !== String(mySeq)) return;
                if (excludeSite) {
                    await siteTagExcludesReady;
                    // recheck after the await: newer text, a click-away, or
                    // a dynamic endpoint/site switch invalidates these rows
                    if (String(input.dataset.suggestSeq || "0") !== String(mySeq)) return;
                    if (input.value.trim() !== val) return;
                    if (((typeof apiEndpoint === "function") ? apiEndpoint() : apiEndpoint) !== url) return;
                    if ((typeof excludeSite === "function" ? excludeSite() : excludeSite) !== siteAtFetch) return;
                    data = (data || []).filter(function(item) {
                        return !siteAtFetch || !tagIsPermanentlyExcluded(siteAtFetch, item);
                    });
                }
                if (data && data.length > 0) {
                    activeIndex = -1;
                    dropdown.innerHTML = "";
                    let seenLabels = new Set();
                    data.forEach((item) => {
                        let label = displayFn ? displayFn(item) : String(item);
                        if (suggestLabelSeen(seenLabels, label)) return;
                        let finalTag = isNegative ? '-' + item : item;
                        // ponytail: pretty display only — finalTag (underscores intact) is what gets sent
                        makeSuggestItem(dropdown, (isNegative ? '-' : '') + label, function() {
                            _nextSuggestSeq(input);
                            if (displayFn) {
                                // ponytail: pretty in the box, raw (underscores) stashed for the request
                                input.value = (isNegative ? '-' : '') + displayFn(item);
                                input.dataset.raw = finalTag;
                            } else {
                                input.value = finalTag;
                            }
                            dropdown.style.display = "none";
                            input.focus();
                            // ponytail: chip tabs add on pick — other tabs keep fill-then-confirm
                            var _chipFn = { 'gelbooruTag': 'addGelbooruTag', 'watcherTag': 'addWatcherTag', 'tagExcludeInput': 'addTagExclude', 'gsbooruTag': 'addGsbooruTag', 'konaTag': 'addKonaTag', 'nekosiaTag': 'addNekosiaTag', 'safeTag': 'addSafeTag', 'sankakuTag': 'addSankakuTag', 'yandeTag': 'addYandeTag' }[inputId];
                            if (_chipFn && typeof window[_chipFn] === 'function') window[_chipFn]();
                        }, function(div) {
                            const items = dropdown.getElementsByClassName("autosuggest-item");
                            activeIndex = [...items].indexOf(div); updateSuggestActive(items);
                        });
                    });
                    if (dropdown.children.length) dropdown.style.display = "block";
                    else dropdown.style.display = "none";
                } else {
                    dropdown.style.display = "none";
                }
            } catch(e) {
                if (String(input.dataset.suggestSeq || "0") === String(mySeq)) dropdown.style.display = "none";
            }
        }, 300);
    });

    input.addEventListener("keydown", function(e) {
        if (e.isComposing) return;
        if (e.key === "Tab" || (e.key === "Escape" && dropdown.style.display !== "block")) {
            close(); return;
        }
        if (dropdown.style.display === "block") {
            let items = dropdown.getElementsByClassName("autosuggest-item");
            const navIndex = suggestNavIndex(e, activeIndex, items.length);
            if (navIndex !== null) {
                activeIndex = navIndex;
                updateSuggestActive(items);
            } else if (e.key === "Enter") {
                e.preventDefault();
                if (activeIndex > -1 && items[activeIndex]) {
                    items[activeIndex].click();
                } else {
                    dropdown.style.display = "none";
                    if (typeof enterFn === "function") enterFn();
                }
            } else if (e.key === "Escape") {
                e.preventDefault(); e.stopPropagation();
                // close bumps seq: a late response must not reopen a
                // list the user just dismissed
                close();
            }
        } else if (e.key === "Enter" && typeof enterFn === "function") {
            e.preventDefault();
            enterFn();
        }
    });

    function updateSuggestActive(items) { setSuggestActive(input, items, activeIndex); }
}

// ponytail: a box showing spaces needs its picked pretty prefix swapped back
// to the stashed raw form for the request; anything else goes as typed
function danTagForRequest(inputId) {
    let el = document.getElementById(inputId || 'danTag');
    if (!el) return '';
    let val = el.value;
    let raw = el.dataset.raw || "";
    if (raw) {
        let neg = raw.startsWith('-');
        let pretty = (neg ? '-' : '') + cleanTagDisplay(neg ? raw.slice(1) : raw);
        if (val.startsWith(pretty)) return raw + val.slice(pretty.length);
    }
    return val;
}

// underscore-native boorus (dan/rule34/gelbooru/...): free-typed spaces are
// part of the tag name ("hiiragi yuuko" = hiiragi_yuuko), commas separate
// tags — same rule the e-shuushuu adder already uses for its space tags
function chipsFromTyped(str) {
    return String(str || "").trim().toLowerCase().split(',')
        .map(function(s) { return s.trim().replace(/\s+/g, '_'); })
        .filter(Boolean);
}

document.addEventListener("DOMContentLoaded", function() {
    enhanceAllSelects();
    setupAutosuggest("nekosiaTag", "nekosiaAutosuggest", "/api/tags/nekosia", cleanTagDisplay, null, "nekosia");
    setupAutosuggest("gelbooruTag", "gelbooruAutosuggest", "/api/tags/gelbooru", cleanTagDisplay, null, "gelbooru");
    setupAutosuggest("watcherTag", "watcherAutosuggest", function() { const s = WATCHER_SUGGEST[watcherSourceId()]; return s ? "/api/tags/" + s : ""; }, cleanTagDisplay, null, function() { const s = WATCHER_SUGGEST[watcherSourceId()]; return s === "zerochan" ? "zero" : s; });
    syncWatcherRatingBox();
    setupAutosuggest("konaTag", "konaAutosuggest", "/api/tags/kona", cleanTagDisplay, null, "kona");
    setupAutosuggest("safeTag", "safeAutosuggest", "/api/tags/safe", cleanTagDisplay, null, "safe");
    setupAutosuggest("sankakuTag", "sankakuAutosuggest", "/api/tags/sankaku", cleanTagDisplay, null, "sankaku");
    setupAutosuggest("yandeTag", "yandeAutosuggest", "/api/tags/yande", cleanTagDisplay, null, "yande");
    setupAutosuggest("gsbooruTag", "gsbooruAutosuggest", "/api/tags/gsbooru", cleanTagDisplay, null, "gsbooru");
    setupAutosuggest("tagExcludeInput", "tagExcludeAutosuggest", function() { return "/api/tags/" + (TAG_EXCLUDE_SUGGEST[tagExcludeSiteId()] || tagExcludeSiteId()); }, cleanTagDisplay, addTagExclude, tagExcludeSiteId);
    loadTagExcludes();


});

socket.on("python_log", function (data) {
    updateProgressBar(data.worker, data.msg);
    logToConsole(data.worker, data.msg);
});

socket.on("conversion_progress", function (data) {
    if (!data || !data.worker) return;
    renderConvertingBar(data.worker, data.done || 0, data.total || 0, data.current);
});

// ponytail: authoritative finish signal — reuses the log parser so both paths render identically
socket.on("worker_finished", function (data) {
    if (!data || data.stopped || data.more || data.converting) return;
    const d = data.downloaded || 0, f = data.failed || 0, z = data.duplicates || 0;
    const note = [z ? `${z} duplicates removed` : ""].filter(Boolean).join(", ");
    const dup = note ? ` (${note})` : "";
    const jobs = data.jobs || 1;
    if (jobs > 1) {
        showToast(`${siteLabel(data.worker)} finished downloading`);
        if (d > 0 && f > 0) updateProgressBar(data.worker, `--- Queue finished: ${jobs} tasks, ${d} downloaded, ${f} failed${dup}! ---`);
        else if (d > 0) updateProgressBar(data.worker, `--- Queue finished: ${jobs} tasks, ${d} downloaded${dup}! ---`);
        else updateProgressBar(data.worker, `--- Queue finished: ${jobs} tasks, no new images${dup} ---`);
        return;
    }
    if (d > 0 && f > 0) updateProgressBar(data.worker, `--- Task finished: ${d} downloaded successfully, ${f} failed to download${dup}! ---`);
    else if (d > 0) updateProgressBar(data.worker, `--- All ${d} downloads completed successfully!${dup} ---`);
    else updateProgressBar(data.worker, `Task finished. No new images to download${dup}.`);
});

socket.on("notifications", function (data) {
    setNotifDot((data && data.unread) || 0);
    if (data && data.new > 0) {
        const src = NOTIF_SOURCES[data.source];
        showToast(src && src.toast ? src.toast(data.new) : `${data.new} new notification${data.new === 1 ? "" : "s"}`);
    }
    const tab = document.getElementById("Notifications");
    if (tab && displayOf(tab) !== "none") loadNotifications();
});

let _histReloadTimer = null;
socket.on("update_history", function () {
    // ponytail: downloads fire this per file — coalesce history reloads or
    // the tab re-fetches and re-renders dozens of times per run
    if (_histReloadTimer) return;
    _histReloadTimer = setTimeout(() => {
        _histReloadTimer = null;
        const gallery = document.getElementById('Gallery');
        if (gallery && displayOf(gallery) !== 'none') {
            loadGallery();
            populateGallerySiteFilter(true);
        } else {
            invalidateGalleryBuffer();
            if (!(typeof lightweightUI === 'function' && lightweightUI())) {
                preloadGalleryPage(galleryRequestParams(currentGalleryPage, Math.min(36, galleryPerPage())));
            }
        }
        const history = document.getElementById('History');
        if (history && displayOf(history) !== 'none') loadTagsData();
    }, 1500);
});

socket.on("scan_progress", function (data) {
    // live image count while a scan walks a new folder: patch the pill text
    // in place; the rescan_done reload brings the pages themselves up to date
    const pill = document.querySelector(".gallery-count-pill");
    if (pill && data && typeof data.total === "number" &&
            pill.lastChild && pill.lastChild.nodeType === 3) pill.lastChild.textContent = data.total;
});

socket.on("gallery_rescan_done", function (data) {
    const silent = !!(data && (data.startup || data.skipped));
    if (data && data.success) {
        if (!silent) showToast(`Rescan complete. Added ${data.added} new images, removed ${data.removed_entries ?? 0} stale entries / ${data.retained_records ?? 0} hash records kept for moved/deleted images.`, { key: "rescan" });
        // a pending jump against the pre-scan page count retries here, so it
        // can only be discarded by the finished dataset itself (server clamp)
        loadGallery(galleryPendingPage >= 2 ? galleryPendingPage : currentGalleryPage);
        populateGallerySiteFilter(true);
    } else showToast("Rescan failed", { warn: true, icon: WARN_ICON, key: "rescan" });
});

// images deleted server-side (delete buttons, dedup kill, auto-cull) must not
// keep living as dead log cards with broken thumbnails
socket.on("image_deleted", function (data) {
    const fn = (data && data.filename) || "";
    const filepath = (data && data.filepath) || "";
    const id = (data && data.id) || "";
    if (!filepath && !fn && !id) return;
    // A path is the identity. Basename fallback is reserved for older server
    // events that predate filepath/id payloads.
    markDeleted(filepath, filepath ? "" : fn);
    if (id) {
        const card = document.querySelector(`.gallery-card[data-id="${CSS.escape(String(id))}"]`);
        if (card) card.remove();
    }
    // The server's replacement/delete cleanup also removes the matching
    // history row. Keep an already-open History tab in sync without a reload.
    if (filepath && typeof imageHistory !== "undefined" && Array.isArray(imageHistory)) {
        const before = imageHistory.length;
        imageHistory = imageHistory.filter(function (entry) {
            return normPath(entry.filepath || "") !== normPath(filepath);
        });
        if (imageHistory.length !== before && typeof renderImageHistory === "function") {
            renderImageHistory();
        }
    }
    document.querySelectorAll(".image-card-log img[data-ofi]").forEach(function (img) {
        const candidate = normPath(img.dataset.ofi || "");
        let hit = filepath ? candidate === normPath(filepath) : false;
        if (!filepath && fn) {
            const tail = candidate.split("/").pop();
            let decoded = tail;
            try { decoded = decodeURIComponent(tail); } catch (e) {}
            hit = decoded === fn;
        }
        if (hit) {
            const card = img.closest(".image-card-log");
            if (card) card.remove();
        }
    });
});

// live byte-level progress while files stream (throttled server-side ~5/s)
socket.on("dl_progress", function (data) {
    let key = WORKER_TO_TAB[data.worker];
    if (!key) return;
    let fill = document.getElementById("dlBar_" + key);
    let txt = document.getElementById("dlText_" + key);
    let container = document.getElementById("dualProgress_" + key);
    if (container) container.style.display = "flex";
    setProgressFill(fill, data.pct);
    if (txt) txt.textContent = Math.round(data.pct) + "%";
});

let openQueueSite = null; // worker whose pill list is open (survives re-renders)
// Queue position clamp: Number() (not parseInt: "1e2"/"2.9" must not
// truncate to 1/2), rounded, clamped to the list; null = no verdict.
function queueClampTarget(value, length) {
    if (String(value).trim() === '') return null; // cleared field is not "move to first"
    const v = Number(value);
    if (!Number.isFinite(v) || !(length >= 1)) return null;
    return Math.min(Math.max(Math.round(v), 1), length) - 1;
}
// Drop target after removal, or null for a no-op / stale drag (indices
// from a render whose list has since shrunk).
function queueDropTarget(from, n, below, length) {
    if (!Number.isInteger(from) || !Number.isInteger(n)) return null;
    if (from < 0 || n < 0 || from >= length || n >= length || from === n) return null;
    let to = below ? (from < n ? n : n + 1) : (from < n ? n - 1 : n);
    to = Math.min(Math.max(to, 0), length - 1);
    return to === from ? null : to;
}
// ponytail: a locally stopped site stays server-active while its thread winds
// down (in-flight awaits ignore stop_event) — suppress that ghost in the pill
// until the server's real clear arrives
let stoppedWorker = {};
function renderQueueChip(data) {
    const actives = ((data && data.active) || []).filter(a => !stoppedWorker[a.site]);
    const queued = (data && data.queue) || [];
    // one pill per worker — a pill's list never mixes in another worker's jobs
    const bySite = {};
    queued.forEach(j => (bySite[j.site] = bySite[j.site] || []).push(j));
    queuedCounts = Object.fromEntries(Object.keys(bySite).map(s => [s, bySite[s].length]));
    const actBySite = {};
    actives.forEach(a => (actBySite[a.site] = actBySite[a.site] || []).push(a));
    if (openQueueSite && !bySite[openQueueSite] && !actBySite[openQueueSite]) openQueueSite = null;
    // rebuild destroys the focused chip/pos/x on every queue update —
    // remember identity and hand focus to its replacement below
    const ae = document.activeElement;
    const focusKey = ae && ae.closest && ae.closest(".queue-chip-row") ? {
        site: ae.closest(".queue-chip")?.dataset.site,
        kind: ae.classList.contains("queue-pos") && ae.dataset.committed ? "chip"
            : ae.classList.contains("queue-pos") ? "pos"
            : ae.classList.contains("queue-bump") ? "bump"
            : ae.classList.contains("queue-cancel") ? "cancel"
            : ae.classList.contains("queue-x") ? "x" : "chip",
        idx: ae.closest(".queue-item")?.dataset.siteIdx,
        val: ae.classList.contains("queue-pos") && !ae.dataset.committed ? ae.value : null,
        sel: ae.classList.contains("queue-pos") ? ae.selectionStart : null,
    } : null;
    // the pill lives inside the worker's own tab — clear all, rebuild per worker
    document.querySelectorAll(".queue-chip-row").forEach(r => {
        const t = r.closest(".tab-content");
        if (t) t.classList.remove("has-queue");
        r.remove();
    });
    const sites = new Set([...Object.keys(bySite), ...Object.keys(actBySite)]);
    if (!sites.size) return;
    let drag = null; // {site, from} while dragging
    const cleanDragMarkers = () => {
        document.querySelectorAll(".queue-chip-row .queue-list").forEach(l => l.classList.remove("dragging"));
        document.querySelectorAll(".queue-chip-row .queue-item").forEach(r => r.classList.remove("drop-above", "drop-below", "drop-bump"));
        document.querySelectorAll(".queue-chip-row .queue-chip").forEach(c => c.classList.remove("drop-bump"));
        drag = null;
    };
    const stopBtn = (site) => {
        const x = document.createElement("button");
        x.className = "queue-x";
        x.title = "Stop this download";
        x.setAttribute("aria-label", "Stop " + siteLabel(site) + " download");
        x.innerHTML = ICON_X;
        x.onclick = e => { e.stopPropagation(); stoppedWorker[site] = true; socket.emit("stop_worker", { worker: site }); };
        return x;
    };
    sites.forEach(site => {
        // find this worker's tab via its progress bar — the ids are the only
        // worker→tab link that exists (tab ids are capitalized, worker ids aren't)
        const key = WORKER_TO_TAB[site];
        const bar = key && document.getElementById("dualProgress_" + key);
        const tab = bar && bar.closest(".tab-content");
        if (!tab) return;
        const items = bySite[site] || [];
        const pillRow = document.createElement("div");
        pillRow.className = "queue-chip-row";

        // one pill per worker: the tag downloading right now (▶) when busy,
        // otherwise the waiting count — clicking opens the waiting list
        const acts = actBySite[site] || [];
        const chip = document.createElement("div");
        chip.className = "queue-chip";
        chip.dataset.site = site;
        chip.tabIndex = 0;
        chip.setAttribute("role", "button");
        chip.setAttribute("aria-haspopup", "true");
        chip.setAttribute("aria-expanded", String(openQueueSite === site));
        chip.setAttribute("aria-label", `${siteLabel(site)} download queue`);
        chip.onclick = toggleQueueList;
        chip.onkeydown = e => {
            if (e.key === "Escape" && openQueueSite === site) {
                e.preventDefault(); e.stopPropagation();
                list.style.display = "none";
                chip.setAttribute("aria-expanded", "false");
                openQueueSite = null;
                chip.focus();
                return;
            }
            if (e.target !== chip || (e.key !== "Enter" && e.key !== " ")) return;
            e.preventDefault(); toggleQueueList(e);
        };
        chip.addEventListener("focusout", e => {
            if (openQueueSite === site && !chip.contains(e.relatedTarget)) {
                list.style.display = "none";
                chip.setAttribute("aria-expanded", "false");
                openQueueSite = null;
            }
        });
        const text = document.createElement("span");
        if (acts.length) {
            text.innerHTML = ICON_PLAY; text.append(document.createTextNode(` ${siteLabel(site)}: ${displayTagList(acts[0].tag, site)}`));
            text.title = `${acts[0].site}: ${acts[0].tag}`;
        } else {
            text.textContent = `${siteLabel(site)}: ${items.length} queued`;
        }
        const list = document.createElement("div");
        list.className = "queue-list";
        list.id = "queueList-" + site;
        chip.setAttribute("aria-controls", list.id);
        list.style.display = openQueueSite === site ? "block" : "none";
        // keep row clicks/dblclicks from toggling the pill open/closed
        list.onclick = e => e.stopPropagation();
        list.ondblclick = e => e.stopPropagation();
        if (acts.length) chip.append(text, stopBtn(acts[0].site));
        else chip.append(text);
        if (!items.length) {
            const empty = document.createElement("div");
            empty.className = "queue-item queue-empty";
            empty.textContent = "no queued tags";
            list.appendChild(empty);
        }
        items.forEach((j, n) => {
            const row = document.createElement("div");
            row.className = "queue-item";
            row.draggable = true;
            row.dataset.site = j.site;
            row.dataset.siteIdx = n;

            const pos = document.createElement("input");
            pos.className = "queue-pos";
            pos.type = "number";
            pos.min = "1";
            pos.max = String(items.length);
            pos.value = String(n + 1);
            pos.title = "Priority position (press Enter to move)";
            pos.setAttribute("aria-label", `Position for ${displayTagList(j.tag, j.site)}, currently ${n + 1} of ${items.length}`);
            pos.onclick = e => e.stopPropagation();
            pos.ondblclick = e => e.stopPropagation();
            let posCommitted = false;
            const commitPos = () => {
                if (posCommitted) return;
                const to = queueClampTarget(pos.value, items.length);
                // invalid, or clamped back onto itself (0 on first, 999 on
                // last): reset the display, emit nothing
                if (to === null || to === n) { pos.value = String(n + 1); return; }
                posCommitted = true; pos.dataset.committed = "1";
                pos.value = String(to + 1); // display the clamped target
                socket.emit("queue_move", { site: j.site, from: n, to });
            };
            pos.onchange = commitPos;
            pos.onkeydown = e => {
                if (e.key === "Enter") { e.preventDefault(); commitPos(); chip.focus(); }
                else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); pos.value = String(n + 1); chip.focus(); }
            };

            const label = document.createElement("span");
            label.className = "queue-label";
            label.textContent = displayTagList(j.tag, j.site);
            label.title = `${j.site}: ${j.tag}`;

            const x = document.createElement("button");
            x.className = "queue-x queue-cancel";
            x.title = "Cancel this request";
            x.setAttribute("aria-label", "Cancel " + displayTagList(j.tag, j.site));
            x.innerHTML = ICON_X;
            x.onclick = e => { e.stopPropagation(); socket.emit("queue_cancel", { site: j.site, index: n }); };

            const bump = document.createElement("button");
            bump.className = "queue-x queue-bump";
            bump.title = "Start this one now (holds the running job)";
            bump.innerHTML = ICON_PLAY;
            bump.setAttribute("aria-label", "Start " + displayTagList(j.tag, j.site) + " now");
            bump.onclick = e => { e.stopPropagation(); socket.emit("queue_bump", { site: j.site, index: n }); };
            row.append(pos, label, bump, x);

            // double-click anywhere on the row (not on its controls) → hold the
            // running job of this worker and start this one now
            row.ondblclick = e => {
                if (e.target.closest(".queue-pos, .queue-x")) return;
                socket.emit("queue_bump", { site: j.site, index: n });
            };

            row.ondragstart = e => {
                drag = { site: j.site, from: n };
                e.dataTransfer.setData("text/plain", String(n));
                e.dataTransfer.effectAllowed = "move";
                list.classList.add("dragging");
            };
            row.ondragover = e => {
                if (!drag) return;
                // only reorder within this worker's queue, never onto itself
                if (drag.site !== j.site || n === drag.from) return;
                e.preventDefault();
                const r = row.getBoundingClientRect();
                const above = e.clientY < r.top + r.height / 2;
                row.classList.toggle("drop-above", above);
                row.classList.toggle("drop-below", !above);
                row.dataset.side = above ? "above" : "below";
            };
            row.ondragleave = () => { row.classList.remove("drop-above", "drop-below"); delete row.dataset.side; };
            row.ondrop = e => {
                e.preventDefault();
                const d = drag;
                const below = row.dataset.side === "below";
                cleanDragMarkers();
                if (!d || d.site !== j.site) return;
                const to = queueDropTarget(d.from, n, below, items.length);
                if (to === null) return;
                socket.emit("queue_move", { site: d.site, from: d.from, to });
            };
            row.ondragend = cleanDragMarkers;

            list.appendChild(row);
        });
        chip.append(list);
        // dropping a waiting item on the pill itself (outside its list) = bump
        chip.ondragover = e => {
            if (e.target.closest(".queue-list") || !drag || drag.site !== site) return;
            e.preventDefault();
            chip.classList.add("drop-bump");
        };
        chip.ondragleave = e => { if (!e.target.closest(".queue-list")) chip.classList.remove("drop-bump"); };
        chip.ondrop = e => {
            if (e.target.closest(".queue-list")) return;
            e.preventDefault();
            const d = drag;
            cleanDragMarkers();
            if (d && d.site === site && d.from >= 0 && d.from < items.length) socket.emit("queue_bump", { site: d.site, index: d.from });
        };
        pillRow.appendChild(chip);
        const h2 = tab.querySelector("h2");
        if (h2 && h2.parentNode === tab) tab.insertBefore(pillRow, h2.nextSibling);
        else tab.prepend(pillRow);
        tab.classList.add("has-queue");
    });
    if (focusKey && focusKey.site) {
        const chip = document.querySelector(`.queue-chip[data-site="${CSS.escape(focusKey.site)}"]`);
        let target = chip;
        if (chip && focusKey.kind !== "chip" && focusKey.idx !== undefined) {
            const row = chip.querySelector(`.queue-item[data-site-idx="${focusKey.idx}"]`);
            target = (row && row.querySelector(focusKey.kind === "pos" ? ".queue-pos"
                : focusKey.kind === "bump" ? ".queue-bump" : ".queue-cancel")) || chip;
        }
        if (target) {
            target.focus();
            // a half-typed priority must survive the rebuild too
            if (focusKey.kind === "pos" && focusKey.val !== null && target.value !== focusKey.val) {
                target.value = focusKey.val;
                try { target.setSelectionRange(focusKey.sel, focusKey.sel); } catch { /* number input */ }
            }
        }
    }
}

function toggleQueueList(ev) {
    ev.stopPropagation();
    const chip = ev.currentTarget;
    const list = chip.querySelector(".queue-list");
    const opening = list.style.display === "none";
    document.querySelectorAll(".queue-chip-row .queue-list").forEach(l => l.style.display = "none");
    list.style.display = opening ? "block" : "none";
    document.querySelectorAll(".queue-chip").forEach(c => c.setAttribute("aria-expanded", "false"));
    chip.setAttribute("aria-expanded", String(opening));
    openQueueSite = opening ? chip.dataset.site : null;
}
document.addEventListener("click", function () {
    document.querySelectorAll(".queue-chip-row .queue-list").forEach(l => l.style.display = "none");
    document.querySelectorAll(".queue-chip").forEach(c => c.setAttribute("aria-expanded", "false"));
    openQueueSite = null;
});

// server: one tag at a time per worker — sync buttons/progress and the queue chip
socket.on("dl_queue", function (data) {
    if (!data) return;
    const actives = data.active || [];
    const queued = data.queue || [];
    const busy = new Set();
    const activeSites = new Set();
    actives.forEach(a => { busy.add(a.site); activeSites.add(a.site); });
    queued.forEach(j => busy.add(j.site));
    Object.keys(workerRunning).forEach(w => {
        if (busy.has(w)) {
            // queued-only sites must show START (it kicks off the queue) — but
            // never override a local STOP press while its worker winds down
            if (!activeSites.has(w) && workerRunning[w]) { workerRunning[w] = false; renderRunBtn(w); }
        } else if (workerRunning[w]) {
            workerRunning[w] = false; renderRunBtn(w);
        }
    });
    // a worker active on the server but never started locally (page reload
    // mid-run) still has a running task — mark it so STOP + the nav icon show
    actives.forEach(a => {
        if (!workerRunning[a.site] && !stoppedWorker[a.site]) { workerRunning[a.site] = true; renderRunBtn(a.site); }
    });
    // jobs still waiting: hide their progress bar until the job actually starts
    queued.forEach(j => {
        const key = WORKER_TO_TAB[j.site];
        const c = document.getElementById("dualProgress_" + key);
        if (c) c.style.display = "none";
    });
    // drop the stop marker once the server agrees the job is gone
    Object.keys(stoppedWorker).forEach(w => { if (!activeSites.has(w)) delete stoppedWorker[w]; });
    renderQueueChip(data);
});

window.onload = async function () {
    const uiConfigReady = loadUIConfig();
    socket.emit("get_queue");
    // buttons must exist before any queue state arrives
    Object.keys(WORKER_TO_TAB).forEach(renderRunBtn);
    try {
        let resp = await fetch("/api/config");
        let config = await resp.json();
        if (config) {
            globalNetConfig = config;
            document.getElementById("verifyTls").checked = config.verify_tls === true;
            document.getElementById("proxyEnabled").checked = config.use_proxy || false;
            document.getElementById("proxyUrl").value = config.proxy_url || "http://127.0.0.1:10808";
            document.getElementById("apiTimeout").value = config.api_timeout || 10;
            document.getElementById("retryWait").value = config.retry_wait || 5;
            document.getElementById("antiBanPause").value = config.anti_ban_pause || 3;
            document.getElementById("downloadRetries").value = config.download_retries || 3;
            // show the stored limit faithfully; an invalid stored
            // value falls back to the default 4 (never a hidden 0 =
            // pacing off — the backend refuses non-positive limits)
            const _rrl = Number(config.req_rate_limit);
            document.getElementById("reqRateLimit").value =
                (Number.isFinite(_rrl) && _rrl > 0) ? Math.min(_rrl, 10000) : 4;
            if (document.getElementById("dedupEnabled")) document.getElementById("dedupEnabled").checked = config.dedup_enabled !== false;
            if (document.getElementById("autoJxlEnabled")) {
                document.getElementById("autoJxlEnabled").checked = config.auto_convert_jxl === true;
                document.getElementById("autoJxlEffort").value = config.jxl_effort || 5;
            }
        }
    } catch (e) { console.error("Config error:", e); }

    try {
        let resp = await fetch("/api/folder");
        let data = await resp.json();
        if (data.folder) document.getElementById("folderDisplay").innerText = data.folder;
    } catch (e) { console.error("folder load failed:", e); }

    updateNekoDropdown();
    // ponytail: hardcoded option labels display clean like everything else
    document.querySelectorAll('#nekosLifeCat option, #nekosLifeFormat option').forEach(o => { o.textContent = cleanTagDisplay(o.textContent); });
    // after the labels are prettified: the format filter snapshots them
    updateNekosLifeFormat();
    updatePixivMode();
    await uiConfigReady;

    // ponytail: history/settings/import are mutually independent;
    // NekosAPI/Nekos.best tag lists and full image history load lazily on tab open.
    await Promise.allSettled([loadTagsData(false), loadApiSettings(), importGallery()]);
    const gBlurBtn = document.getElementById("galleryBlurBtn");
    if (gBlurBtn) gBlurBtn.classList.toggle("active", galleryBlurNsfw);
    // ponytail: Gallery is display:none at startup (default tab is MAIN), so clientWidth/clientHeight
    // are 0 and per_page comes from a window-width guess — openTab refetches when Gallery is
    // actually shown, so the startup fetch only wastes work; skip it unless the tab is visible.
    if (displayOf(document.getElementById("Gallery")) !== "none") {
        loadGallery();
        populateGallerySiteFilter();
    }
};

const nekoImages = ["husbando", "kitsune", "neko", "waifu"];
const nekoGifs = ["angry", "baka", "bite", "bleh", "blowkiss", "blush", "bonk", "bored", "carry", "clap", "confused", "cry", "cuddle", "dance", "facepalm", "feed", "handhold", "handshake", "happy", "highfive", "hug", "kabedon", "kick", "kiss", "lappillow", "laugh", "lurk", "nod", "nom", "nope", "nya", "pat", "peck", "poke", "pout", "punch", "run", "salute", "shake", "shoot", "shocked", "shrug", "sip", "slap", "sleep", "smile", "smug", "spin", "stare", "tableflip", "teehee", "think", "thumbsup", "tickle", "wag", "wave", "wink", "yawn", "yeet"];
// category -> format ("png"/"gif") from /api/tags/nekosbest; empty until it loads
let nekoEndpoints = {};
let _nekosapiLoaded = false;
let _nekoEpsLoaded = false;
let _imgHistLoaded = false;
async function ensureNekosapiTags() {
    if (_nekosapiLoaded) return;
    _nekosapiLoaded = true;
    try {
        const resp = await fetch("/api/tags/nekosapi", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(globalNetConfig)
        });
        nekosapiTagList = await resp.json();
        renderNekosapiTagDropdown();
    } catch (e) {
        _nekosapiLoaded = false;
        console.error("nekosapi tags load failed:", e);
    }
}
async function ensureNekoEndpoints() {
    if (_nekoEpsLoaded) return;
    _nekoEpsLoaded = true;
    try {
        const resp = await fetch("/api/tags/nekosbest", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(globalNetConfig)
        });
        nekoEndpoints = await resp.json();
        updateNekoDropdown();
    } catch (e) {
        _nekoEpsLoaded = false;
        console.error("nekosbest endpoints load failed:", e);
    }
}

function nekoVisibleCats() {
    const fmt = document.getElementById("nekoFormat").value;
    const names = Object.keys(nekoEndpoints);
    // until /api/tags/nekosbest loads, fall back to the old hardcoded lists
    if (!names.length) return fmt === "Images" ? nekoImages : nekoGifs;
    return names.filter(n => ((nekoEndpoints[n] || "png") === "gif") === (fmt === "GIFs"));
}

function updateNekoDropdown() {
    const menu = document.getElementById("nekoCatDropdown");
    if (!menu) return;
    const items = nekoVisibleCats();
    menu.innerHTML = '<div class="dd-item" data-action="dropdown-check"><span>All</span><input type="checkbox" value="" checked></div>' +
        items.map(c => '<div class="dd-item" data-action="dropdown-check"><span>' + escapeHtml(cleanTagDisplay(c)) + '</span><input type="checkbox" value="' + escapeHtml(c) + '"></div>').join('');
    onNekoCatChange();
}

function onNekoCatChange() {
    const menu = document.getElementById('nekoCatDropdown');
    const hidden = document.getElementById('nekoCat');
    if (!menu || !hidden) return;
    const itemChecks = [...menu.querySelectorAll('input[type="checkbox"]')].filter(c => c.value !== '');
    const allCheck = menu.querySelector('input[value=""]');
    const checked = itemChecks.filter(c => c.checked);
    if (checked.length === 0 && allCheck) allCheck.checked = true;
    // "All" spells out every category of the current format so the payload
    // always carries an explicit list the worker can loop over
    hidden.value = ((allCheck && allCheck.checked) ? itemChecks : checked).map(c => c.value).join(' ');
    const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="nekoCatDropdown"]');
    if (btn) btn.textContent = getMultiLabel('nekoCatDropdown', 'All Categories');
}

function updatePixivMode() {
    let mode = document.getElementById("pixivMode").value;
    let rankingDropdown = document.getElementById("pixivRankingMode");
    let ratingDropdown = document.getElementById("pixivRating");
    let tagInput = document.getElementById("pixivTag");

    function setVisible(el, visible) {
        let wrap = el.closest('.custom-select');
        if (wrap) wrap.style.display = visible ? "" : "none";
        else el.style.display = visible ? "inline-block" : "none";
    }

    if (mode === "ranking") {
        setVisible(rankingDropdown, true);
        // ranking API has no rating param
        setVisible(ratingDropdown, false);
        setSelectValue(ratingDropdown, "");
        tagInput.placeholder = "Ranking mode ignores value field";
        tagInput.style.display = "none";
    } else {
        setVisible(rankingDropdown, false);
        // search mode has no rating filter
        setVisible(ratingDropdown, mode !== "search");
        if (mode === "search") setSelectValue(ratingDropdown, "");
        tagInput.style.display = "inline-block";
        if (mode === "search") tagInput.placeholder = "tag name (e.g. blue_hair)";
        else tagInput.placeholder = "user ID";
    }
}

function toggleGifExclusion(formatId, checkboxId) {
    let format = document.getElementById(formatId).value;
    let checkbox = document.getElementById(checkboxId);
    let label = checkbox.nextElementSibling;
    if (format === 'gifs') { checkbox.style.display = 'none'; label.style.display = 'none'; }
    else { checkbox.style.display = ''; label.style.display = ''; }
}

// The format dropdown drives the category list: each optgroup is one bucket
// (GIF Only / Static Only / Mixed), so picking a format narrows the categories
// down to the ones that can actually deliver it.
function updateNekosLifeFormat() {
    const fmtSel = document.getElementById("nekosLifeFormat");
    const catSel = document.getElementById("nekosLifeCat");

    // snapshot the full list once — the labels only live in the markup, and
    // the custom menu rebuilds itself from whatever options are present
    if (!catSel.dataset.all) {
        catSel.dataset.all = JSON.stringify([...catSel.options].map(
            o => ({ v: o.value, t: o.textContent, g: o.parentNode.label || "" })));
    }
    const group = { gif: "GIF Only", image: "Static Only" }[fmtSel.value] || "Mixed (GIF/Static)";
    const keep = JSON.parse(catSel.dataset.all).filter(o => o.g === group);
    const prev = catSel.value;

    catSel.innerHTML = "";
    keep.forEach(o => catSel.appendChild(new Option(o.t, o.v)));
    // a category that survives the new format stays selected, otherwise land on
    // the first one; through setSelectValue so the trigger's label follows
    const target = keep.find(o => o.v === prev) || keep[0];
    if (target) setSelectValue(catSel, target.v);
}

async function saveProxySettings() {
    globalNetConfig.use_proxy = document.getElementById("proxyEnabled").checked;
    globalNetConfig.proxy_url = document.getElementById("proxyUrl").value;
    try {
        const r = await fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(globalNetConfig) });
        if (!r.ok) throw new Error("HTTP " + r.status);
        showToast("Proxy updated.", { icon: CHECK_ICON });
    } catch (e) { showToast("Proxy save failed - check the connection", { warn: true, icon: WARN_ICON }); }
}

async function browseFolder() {
    try {
        let resp = await fetch("/api/folder/browse", { method: "POST" });
        let data = await resp.json();
        if (data.cancelled) return;
        if (data.error) {
            let folder = prompt("Folder picker unavailable. Enter the master download folder path:", document.getElementById("folderDisplay").innerText || "");
            if (!folder) return;
            let postResp = await fetch("/api/folder", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ folder: folder }) });
            let postData = await postResp.json();
            if (postData.folder) {
                document.getElementById("folderDisplay").innerText = postData.folder;
                showToast("Master folder updated", { icon: CHECK_ICON });
            } else {
                showToast("Folder not updated: " + (postData.error || "rejected by server"), { warn: true, icon: WARN_ICON });
            }
            return;
        }
        if (data.folder) {
            document.getElementById("folderDisplay").innerText = data.folder;
            showToast("Master folder updated", { icon: CHECK_ICON });
        }
    } catch(e) {
        let folder = prompt("Enter the master download folder path:", document.getElementById("folderDisplay").innerText || "");
        if (folder) {
            try {
                let postResp = await fetch("/api/folder", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ folder: folder }) });
                let postData = await postResp.json();
                if (postData.folder) {
                    document.getElementById("folderDisplay").innerText = postData.folder;
                    showToast("Master folder updated", { icon: CHECK_ICON });
                } else {
                    showToast("Folder not updated: " + (postData.error || "rejected by server"), { warn: true, icon: WARN_ICON });
                }
            } catch (err) {
                showToast("Failed to update folder: " + (err.message || err), { warn: true, icon: WARN_ICON });
            }
        }
    }
}

function openTab(tabName, btn) {
    if (gallerySelectMode && tabName !== "Gallery") exitSelectMode();
    let contents = document.getElementsByClassName("tab-content");
    for (let i = 0; i < contents.length; i++) contents[i].style.display = "none";
    let buttons = document.getElementsByClassName("tab-btn");
    for (let i = 0; i < buttons.length; i++) {
        buttons[i].classList.remove("active");
        buttons[i].removeAttribute("aria-current");
    }

    // btn is optional: programmatic jumps (e.g. notifications -> Pixiv) find it
    if (!btn) btn = Array.from(buttons).find(b => b.dataset.arg === tabName);
    document.getElementById(tabName).style.display = "flex";
    if (btn) { btn.classList.add("active"); btn.setAttribute("aria-current", "page"); }
    updateBackground(tabName);
    if (tabName === "Gallery") {
        const blurBtn = document.getElementById("galleryBlurBtn");
        if (blurBtn) {
            blurBtn.classList.toggle("active", galleryBlurNsfw);
            blurBtn.setAttribute("aria-pressed", String(galleryBlurNsfw));
        }
        // Opening and resize share one frame so they cannot launch duplicate
        // requests while the tab's flex box is becoming visible.
        settleGalleryLayout(true);
    } else {
        if (typeof abortGalleryPrefetch === "function") abortGalleryPrefetch();
        if (typeof galleryThumbCache !== "undefined" && galleryThumbCache.size) {
            for (const img of galleryThumbCache.values()) {
                if (img) { img.onload = img.onerror = null; img.src = ''; }
            }
            galleryThumbCache.clear();
        }
        if (typeof trimViewerCaches === "function") trimViewerCaches();
    }
    // gallery keeps its hearts fresh by reloading on open; the history tab
    // must refetch too, or favourites toggled in the gallery stay stale here
    if (tabName === "History") {
        // rows rendered while the tab was hidden start their slide-in only now —
        // mark them played so the refetch/re-render below can't replay it
        if (typeof imgHistFiltered !== "undefined" && imgHistFiltered.length) markHistRowsAnimated(imgHistFiltered.slice(0, imageHistoryVisible));
        loadTagsData(true);
    }
    if (tabName === "NekosAPI") ensureNekosapiTags();
    if (tabName === "Neko") ensureNekoEndpoints();
    if (tabName === "Notifications") loadNotifications();
    if (tabName === "TagExcludes") loadTagExcludes();
    if (tabName === "Planning") loadPlanning();
    if (tabName === "Library") loadLibraryTab();
    if (tabName === "Options") loadExtensions();
}

// --- Multi-source notifications ---
let notifItems = [];
const NOTIF_FALLBACK = "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='100' height='100'><rect width='100' height='100' fill='%231a1c29' rx='8'/><rect x='30' y='34' width='40' height='32' rx='4' fill='none' stroke='%23888888' stroke-width='4'/><circle cx='42' cy='46' r='4' fill='%23888888'/><path d='M34 62l12-12 8 8 6-6 6 6z' fill='%23888888'/></svg>";
const GEL_RATING_LABEL = { g: "Safe", s: "Sensitive", q: "Questionable", e: "NSFW" };

// Source registry: display name, toast, card markup and the ⚡ flash all
// come from here — the general feed mixes sources by looking each item's
// `source` up in this map.
const NOTIF_SOURCES = {
    gelbooru: {
        name: "Gelbooru",
        thumbRoute: "/api/gelbooru/notif_thumb", // hotlink-blocked: proxy it
        empty: "No watcher notifications yet - matching posts from your Gelbooru watchers will appear here.",
        toast: n => `${n} new Gelbooru post${n === 1 ? "" : "s"}`,
        flash: n => gelbooruGotoFlash(n),
        card: (n, idx) => booruNotifCard(n, idx, "gelbooru"),
    },
    danbooru: {
        name: "Danbooru",
        thumbRoute: "/api/danbooru/notif_thumb", // previews on cdn.donmai.us
        empty: "No watcher notifications yet - matching posts from your Danbooru watchers will appear here.",
        toast: n => `${n} new Danbooru post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("dan", (m.tags || []).join(" "), (m.ratings || []).join(" ")); },
        card: (n, idx) => booruNotifCard(n, idx, "danbooru"),
    },
    // the other booru sources share one card; `site` is the jumpToSite key,
    // ratings:false hides the watcher panel's rating dropdown
    safebooru: {
        name: "Safebooru", site: "safe",
        empty: "No watcher notifications yet - matching posts from your Safebooru watchers will appear here.",
        toast: n => `${n} new Safebooru post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("safe", (m.tags || []).join(" "), (m.ratings || []).join(" ")); },
        card: (n, idx) => booruNotifCard(n, idx, "safebooru"),
    },
    rule34: {
        name: "Rule34", site: "rule34", ratings: false,
        empty: "No watcher notifications yet - matching posts from your Rule34 watchers will appear here.",
        toast: n => `${n} new Rule34 post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("rule34", (m.tags || []).join(" "), ""); },
        card: (n, idx) => booruNotifCard(n, idx, "rule34"),
    },
    konachan: {
        name: "Konachan", site: "kona",
        empty: "No watcher notifications yet - matching posts from your Konachan watchers will appear here.",
        toast: n => `${n} new Konachan post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("kona", (m.tags || []).join(" "), (m.ratings || []).join(" ")); },
        card: (n, idx) => booruNotifCard(n, idx, "konachan"),
    },
    yande: {
        name: "Yande.re", site: "yande",
        empty: "No watcher notifications yet - matching posts from your Yande.re watchers will appear here.",
        toast: n => `${n} new Yande.re post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("yande", (m.tags || []).join(" "), (m.ratings || []).join(" ")); },
        card: (n, idx) => booruNotifCard(n, idx, "yande"),
    },
    sankaku: {
        name: "Sankaku", site: "sankaku",
        empty: "No watcher notifications yet - matching posts from your Sankaku watchers will appear here.",
        toast: n => `${n} new Sankaku post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("sankaku", (m.tags || []).join(" "), (m.ratings || []).join(" ")); },
        card: (n, idx) => booruNotifCard(n, idx, "sankaku"),
    },
    gsbooru: {
        name: "Gsbooru", site: "gsbooru",
        empty: "No watcher notifications yet - matching posts from your Gsbooru watchers will appear here.",
        toast: n => `${n} new Gsbooru post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("gsbooru", (m.tags || []).join(" "), (m.ratings || []).join(" ")); },
        card: (n, idx) => booruNotifCard(n, idx, "gsbooru"),
    },
    zerochan: {
        name: "Zerochan", site: "zero", ratings: false,
        empty: "No watcher notifications yet - matching posts from your Zerochan watchers will appear here.",
        toast: n => `${n} new Zerochan post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("zero", (m.tags || []).join(","), ""); },
        card: (n, idx) => booruNotifCard(n, idx, "zerochan"),
    },
    eshuushuu: {
        name: "E-shuushuu", site: "eshuushuu", ratings: false,
        empty: "No watcher notifications yet - matching posts from your E-shuushuu watchers will appear here.",
        toast: n => `${n} new E-shuushuu post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("eshuushuu", (m.tags || []).join(","), ""); },
        card: (n, idx) => booruNotifCard(n, idx, "eshuushuu"),
    },
    anime_dl: {
        name: "Anime DL", site: "anime_dl", ratings: false,
        empty: "No watcher notifications yet - matching posts from your Anime DL watchers will appear here.",
        toast: n => `${n} new Anime DL post${n === 1 ? "" : "s"}`,
        // the tab's tag pills keep spaces inside one tag — "&&" is the pill split
        flash: n => { const m = n.metadata || {}; jumpToSite("anime_dl", (m.tags || []).join(" && "), ""); },
        card: (n, idx) => booruNotifCard(n, idx, "anime_dl"),
    },
    pixiv: {
        name: "Pixiv",
        thumbRoute: "/api/pixiv/notif_thumb",
        empty: "No notifications yet - new works from the artists you follow and from your Pixiv tag watchers will appear here.",
        toast: n => `${n} new Pixiv post${n === 1 ? "" : "s"}`,
        flash: n => n.artist_id
            ? pixivGotoArtist(String(n.artist_id).replace(/[^0-9]/g, ""))
            : pixivGotoTags((n.metadata || {}).tags || []),
        // follows entries carry artist_id; watcher entries are plain booru cards
        card: (n, idx) => n.artist_id ? pixivNotifCard(n, idx) : booruNotifCard(n, idx, "pixiv"),
    },
    x: {
        name: "X (Twitter)", ratings: false,
        empty: "No watcher notifications yet - new posts from the accounts you watch will appear here.",
        toast: n => `${n} new X post${n === 1 ? "" : "s"}`,
        flash: n => { const m = n.metadata || {}; jumpToSite("x", (m.tags || []).join(" "), ""); },
        card: (n, idx) => booruNotifCard(n, idx, "x"),
    },
};

function setNotifDot(n) {
    const d = document.getElementById("notifDot");
    if (d) d.style.display = n > 0 ? "inline-block" : "none";
    const btn = d && d.closest("button");
    if (btn) btn.setAttribute("aria-label", n > 0 ? `Notifications (${n} unread)` : "Notifications");
}
let _notifSeq = 0;
// startup: show the dot for unread that arrived before this page load.
// Sequenced with loadNotifications: a slow startup response landing
// after the page was viewed (and marked read) relit the dot.
fetch("/api/notifications").then(r => r.json()).then(d => { if (_notifSeq === 0) setNotifDot((d && d.unread) || 0); }).catch(() => {});

async function loadNotifications() {
    // Sequenced: overlapping loads could land out of order, and a
    // stale load must not render old items, relight the dot, or
    // mark-read notifications it never showed.
    const seq = ++_notifSeq;
    try {
        // one general list: every source mixed, newest first
        const resp = await fetch("/api/notifications?source=all");
        const data = await resp.json();
        if (seq !== _notifSeq) return;
        notifItems = data.items || [];
        renderNotifications();
        setNotifDot(data.unread || 0);
        loadGelWatchers();
        const status = data.status || {};
        updateNotifStatus(status);
        if (status.pending_toast > 0) showToast(NOTIF_SOURCES.pixiv.toast(status.pending_toast));
        // viewing the page = reading it (the bell only lights for unread)
        if (notifItems.some(i => !i.read)) {
            const r = await fetch("/api/notifications/read", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ source: "all" }) });
            const rd = await r.json();
            if (seq === _notifSeq) setNotifDot((rd && rd.unread) || 0);
        }
    } catch (e) { console.error("Notifications load failed", e); }
}

function updateNotifStatus(d) {
    const el = document.getElementById("notifStatus");
    if (!el) return;
    const parts = [];
    if (d.error) parts.push(WARN_ICON + " " + escapeHtml(d.error));
    if (d.last_check) parts.push(escapeHtml("Last check: " + new Date(d.last_check * 1000).toLocaleString()));
    if (!d.error && d.due_in > 0) parts.push("next check in " + Math.max(1, Math.round(d.due_in / 60)) + " min");
    el.innerHTML = parts.join("  ·  ");
}

// canonical blur rating for a notification card. Stored ratings use
// each source vocabulary (moebooru s = safe, danbooru s = sensitive,
// gelbooru words, pixiv letters/canonical); rule34 is all-explicit.
// Unknown/missing on a source that can carry explicit content blurs
// as explicit (fail closed); safe-only sources stay unblurred.
function notifRatingCanon(n) {
    const src = String((n && n.source) || "").toLowerCase();
    if (src === "rule34") return "explicit";
    const r = String((n && n.rating) || "").trim().toLowerCase();
    const moe = ["konachan", "yande", "sankaku"].includes(src);
    const map = moe
        ? { s: "safe", safe: "safe", g: "safe", general: "safe", q: "questionable", questionable: "questionable", e: "explicit", explicit: "explicit" }
        : { g: "safe", general: "safe", safe: "safe", s: "sensitive", sensitive: "sensitive", suggestive: "sensitive", q: "questionable", questionable: "questionable", e: "explicit", explicit: "explicit" };
    if (map[r]) return map[r];
    return ["safebooru", "zerochan", "eshuushuu"].includes(src) ? "safe" : "explicit";
}

function notifCardShell(n, idx, body, flashTitle) {
    const canon = notifRatingCanon(n);
    return `
        <div class="image-card-log${ratingBlurred(canon) ? " is-nsfw" : ""}" data-rating="${canon}" style="position: relative; align-items: stretch; ">
            ${body}
            <button data-action="flash-notif" data-arg="${idx}" title="${flashTitle}" style="position: absolute; top: 10px; right: 10px; padding: 5px 8px; background: transparent; border: 1px solid var(--border-color); color: var(--text-color); border-radius: 6px; display: flex; align-items: center; justify-content: center; cursor: pointer; z-index: 5; font-size: 14px; transition: 0.2s; line-height: 1;"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" d="M23.987 12a2.411 2.411 0 0 0 -0.814 -1.8L11.994 0.361a1.44 1.44 0 0 0 -1.9 2.162l8.637 7.6a0.25 0.25 0 0 1 -0.165 0.437H1.452a1.44 1.44 0 0 0 0 2.88h17.111a0.251 0.251 0 0 1 0.165 0.438l-8.637 7.6a1.44 1.44 0 1 0 1.9 2.161L23.172 13.8a2.409 2.409 0 0 0 0.815 -1.8Z"/></svg></button>
        </div>`;
}

function pixivNotifCard(n, idx) {
    const title = escapeHtml(n.title || "Untitled");
    const artist = escapeHtml(n.artist_name || "Unknown artist");
    const artistId = String(n.artist_id || "").replace(/[^0-9]/g, "");
    const date = String(n.create_date || "").replace("T", " ").slice(0, 16);
    const thumb = n.thumb ? withBase(`/api/pixiv/notif_thumb?url=${encodeURIComponent(n.thumb)}`) : "";
    return notifCardShell(n, idx, `
            <div class="img-card-left" style="width: 100px; display: flex; flex-direction: column; gap: 6px;">
                <img src="${thumb}" loading="lazy" decoding="async" data-fb="${NOTIF_FALLBACK}" data-img="fb" style="width: 100px; height: 100px; object-fit: cover; border-radius: 8px;">
            </div>
            <div class="img-card-right" style="justify-content: flex-start; gap: 8px; flex: 1; padding-right: 40px;">
                <div class="img-card-title" style="font-size: 14px; color: var(--text-color); font-weight: bold;">${title}</div>
                <div>${artistId ? `<span data-action="pixiv-artist" data-arg="${escapeHtml(artistId)}" style="background:rgba(255,140,0,0.15); color:#e67e00; padding: 4px 10px; border-radius: 20px; font-size: 12px; font-weight: bold; cursor: pointer; border: 1px solid rgba(255,140,0,0.4);">${artist}</span>` : artist}</div>
                <div style="font-size: 12px; opacity: 0.75;">${date ? " · " + escapeHtml(date) : ""}</div>
            </div>`, "Open this artist in the Pixiv downloader");
}

// gelbooru notif titles are the watcher's raw tags bullet-joined
// (core/watchers.py _entries) — clean each part, then show the SAME tags as
// clickable gallery pills, but only the ones the title didn't already cover
function notifTagRow(m, titleClean) {
    const titleBits = new Set(titleClean.split(/\s*•\s*/).filter(Boolean).map(s => s.toLowerCase()));
    const tags = (m.tags || [])
        .map(t => String(t).trim())
        .filter(Boolean)
        .filter(t => !titleBits.has(cleanTagDisplay(t).toLowerCase()));
    if (!tags.length) return "";
    const pills = tags.map(t =>
        `<span class="g-tag-pill ${getTagCategoryClass(categorizeTag(t))}" aria-pressed="false" data-action="search-tag" data-arg="${escapeHtml(t)}" data-sel-tag="${escapeHtml(t)}" data-sel-site="">${escapeHtml(cleanTagDisplay(t))}</span>`
    ).join(' ');
    return `<div style="display: flex; flex-wrap: wrap; gap: 6px; max-height: 60px; overflow: hidden;">${pills}</div>`;
}

// shared card for the booru watcher sources — thumbs hotlink the site's
// own preview (onerror falls back); a thumbRoute fetches server-side
function booruNotifCard(n, idx, key) {
    const src = NOTIF_SOURCES[key];
    const m = n.metadata || {};
    const titleClean = String(n.title || "").split("•").map(p => cleanTagDisplay(p.trim())).filter(Boolean).join(" • ");
    const title = escapeHtml(titleClean || "New matching " + src.name + " post");
    const rating = GEL_RATING_LABEL[n.rating] || (n.rating ? escapeHtml(n.rating) : "any rating");
    const date = n.created_at ? new Date(n.created_at * 1000).toLocaleString() : "";
    const thumb = n.thumb ? (src.thumbRoute ? withBase(src.thumbRoute + "?url=" + encodeURIComponent(n.thumb)) : escapeHtml(n.thumb)) : "";
    return notifCardShell(n, idx, `
            <div class="img-card-left" style="width: 100px; display: flex; flex-direction: column; gap: 6px;">
                <img src="${thumb}" loading="lazy" decoding="async" data-fb="${NOTIF_FALLBACK}" data-img="fb" style="width: 100px; height: 100px; object-fit: cover; border-radius: 8px;">
            </div>
            <div class="img-card-right" style="justify-content: flex-start; gap: 8px; flex: 1; padding-right: 40px;">
                <div class="img-card-title" style="font-size: 14px; color: var(--text-color); font-weight: bold;">${title}</div>
                ${notifTagRow(m, titleClean)}
                <div style="font-size: 12px; opacity: 0.75;">New matching ${escapeHtml(src.name)} post · ${rating}${date ? " · " + date : ""}</div>
            </div>`, "Populate the " + escapeHtml(src.name) + " downloader with this watcher's tags");
}

// ponytail: newest 100 cards only — 1000 <img> cards is a DOM stall;
// counts/status stay exact, flashNotif idx stays valid (slice from 0)
const NOTIF_RENDER_CAP = 100;

function renderNotifications() {
    const box = document.getElementById("notifList");
    if (!box) return;
    if (!notifItems.length) {
        box.innerHTML = `<div style="opacity:0.6; font-size:13px;">No notifications yet - matching posts from your tag watchers and new works from artists you follow will appear here.</div>`;
        return;
    }
    const shown = notifItems.slice(0, NOTIF_RENDER_CAP);
    const hidden = notifItems.length - shown.length;
    box.innerHTML = shown.map((n, idx) => {
        const s = NOTIF_SOURCES[n.source];
        return (s && s.card ? s.card : pixivNotifCard)(n, idx);
    }).join("") + (hidden
        ? `<div style="opacity:0.6; font-size:12px; margin-top:8px;">${hidden} older notification${hidden === 1 ? "" : "s"} not shown</div>`
        : "");
}

function flashNotif(idx) {
    const n = notifItems[idx];
    const s = n && NOTIF_SOURCES[n.source];
    if (n && s && s.flash) s.flash(n);
}

function gelbooruGotoFlash(n) {
    const m = n.metadata || {};
    jumpToSite("gelbooru", (m.tags || []).join(" "), (m.ratings || []).join(" "));
}

function pixivGotoArtist(artistId) {
    if (!artistId) return;
    openTab("Pixiv");
    // setSelectValue, not .value=: the enhanced dropdown's label only follows it
    setSelectValue(document.getElementById("pixivMode"), "artworks");
    document.getElementById("pixivTag").value = artistId;
}

function pixivGotoTags(tags) {
    const word = (tags || []).filter(t => t && !String(t).startsWith("-")).join(" ");
    if (!word) return;
    openTab("Pixiv");
    setSelectValue(document.getElementById("pixivMode"), "search");
    document.getElementById("pixivTag").value = word;
}

async function clearNotifications() {
    if (!await customConfirm("Clear all notifications? Posts you've already seen won't reappear.", "Clear")) return;
    await fetch("/api/notifications/clear", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ source: "all" }) });
    await loadNotifications();
}

function toggleMenu(groupId) {
    const group = document.getElementById(groupId);
    const title = group.previousElementSibling;
    const collapsed = group.classList.toggle('collapsed');
    title.classList.toggle('collapsed', collapsed);
    title.setAttribute('aria-expanded', String(!collapsed));
    title.setAttribute('aria-controls', groupId);
}

function clearLog(tabID) {
    let boxMap = CONSOLE_BOX_MAP;
    let cb = document.getElementById(boxMap[tabID.toLowerCase()] || "");
    if (cb) cb.innerHTML = "";
}

function showToast(msg, opts) {
    opts = opts || {};
    const container = document.getElementById("toastContainer") || (() => { const c = document.createElement('div'); c.id = 'toastContainer'; c.className = 'toast-container'; document.body.appendChild(c); return c; })();
    // replace instead of stacking: same key, or an identical message still on
    // screen (holding an arrow key at the last image spams "Last image")
    if (opts.key) container.querySelectorAll(".toast-item").forEach(t => { if (t.dataset.toastKey === opts.key) t.remove(); });
    else container.querySelectorAll(".toast-item").forEach(t => { if (t.querySelector(".toast-title").textContent === msg) t.remove(); });
    let toast = document.createElement("div");
    toast.className = "toast-item" + (opts.warn ? " warn" : "");
    if (opts.key) toast.dataset.toastKey = opts.key;
    toast.innerHTML = `<div class="toast-icon">${opts.icon || '<svg class="icon" viewBox="0 0 14 14" data-grid="14" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" clip-rule="evenodd" d="M3.05245 2.51408C4.03771 1.6911 5.49493 1.25 7.00004 1.25c1.5051 0 2.96232 0.4411 3.94756 1.26408 1.0842 0.9056 1.706 2.44224 1.7926 4.09343 0.0866 1.6505 -0.3692 3.29207 -1.2845 4.36679 -0.98 1.1509 -2.67952 1.7757 -4.45566 1.7757 -1.77614 0 -3.47564 -0.6248 -4.45569 -1.7757 -0.91524 -1.07472 -1.37107 -2.71629 -1.28451 -4.36679 0.08659 -1.65119 0.70844 -3.18783 1.79261 -4.09343Zm8.69655 -0.95935C10.4845 0.498503 8.71831 0 7.00004 0 5.28177 0 3.51561 0.498503 2.25111 1.55473 0.823564 2.74715 0.11037 4.65779 0.0115513 6.54204 -0.0873029 8.42697 0.42108 10.409 1.59266 11.7848 2.87827 13.2945 4.97748 14 7.00004 14s4.12176 -0.7055 5.40736 -2.2152c1.1716 -1.3758 1.68 -3.35783 1.5811 -5.24276 -0.0988 -1.88425 -0.812 -3.79489 -2.2395 -4.98731ZM7.87691 3.7829c0 -0.34518 -0.27982 -0.625 -0.625 -0.625 -0.34517 0 -0.625 0.27982 -0.625 0.625v0.31657c0 0.34518 0.27983 0.625 0.625 0.625 0.34518 0 0.625 -0.27982 0.625 -0.625V3.7829ZM5.14498 6.01923c0 -0.34518 0.27982 -0.625 0.625 -0.625h0.48689c0.88685 0 1.60579 0.71894 1.60577 1.6058v1.88259c0.33235 0.03652 0.66758 0.10241 1.01035 0.19769 0.33257 0.09243 0.52723 0.43697 0.4348 0.76954 -0.09244 0.33255 -0.43698 0.52725 -0.76955 0.43485 -0.89263 -0.2482 -1.69361 -0.2482 -2.58624 0 -0.33257 0.0924 -0.67711 -0.1023 -0.76954 -0.43485 -0.09244 -0.33257 0.10223 -0.67711 0.4348 -0.76954 0.33762 -0.09384 0.66793 -0.15919 0.99538 -0.19603V7.00003c0.00001 -0.19649 -0.15928 -0.3558 -0.35577 -0.3558h-0.48689c-0.34518 0 -0.625 -0.27983 -0.625 -0.625Z"/></svg>'}</div><div class="toast-body"><span class="toast-title">${escapeHtml(msg)}</span></div><button class="toast-dismiss" aria-label="Dismiss notification" data-action="toast-dismiss">${ICON_X}</button>`;
    container.appendChild(toast);
    // ponytail: warnings (e.g. copy fallback) stay until dismissed; info toasts fade
    if (!opts.sticky) setTimeout(() => { if (!toast.parentElement) return; toast.classList.add("fade-out"); setTimeout(() => toast.remove(), 350); }, 4000);
}

// ponytail: silent JS failures are undebuggable in the desktop window — surface them
window.addEventListener("unhandledrejection", function (e) { console.error("Unhandled promise rejection:", e.reason); });
const WARN_ICON = `<svg class="icon" viewBox="0 0 14 14" data-grid="14" fill="none" aria-hidden="true" focusable="false"><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7.89003 1.0499C7.80611 0.886097 7.67861 0.748632 7.52158 0.652642 7.36455 0.556651 7.18407 0.505859 7.00003 0.505859c-0.18405 0 -0.36453 0.050792 -0.52156 0.146783 -0.15703 0.09599 -0.28453 0.233455 -0.36844 0.397258l-5.500004 11c-0.07671 0.1522 -0.113232 0.3215 -0.106098 0.4919 0.007134 0.1703 0.057688 0.3359 0.146861 0.4812 0.089172 0.1453 0.214003 0.2654 0.362641 0.3488 0.14863 0.0835 0.31613 0.1276 0.4866 0.1281H12.5c0.1705 -0.0005 0.338 -0.0446 0.4866 -0.1281 0.1487 -0.0834 0.2735 -0.2035 0.3627 -0.3488 0.0891 -0.1453 0.1397 -0.3109 0.1468 -0.4812 0.0072 -0.1704 -0.0294 -0.3397 -0.1061 -0.4919l-5.49997 -11Z"/><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7 5v3.25"/><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7 11c-0.13807 0 -0.25 -0.1119 -0.25 -0.25s0.11193 -0.25 0.25 -0.25"/><path stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" d="M7 11c0.13807 0 0.25 -0.1119 0.25 -0.25s-0.11193 -0.25 -0.25 -0.25"/></svg>`;
const CHECK_ICON = ZERO_CHECK_ICON;
const TRASH_ICON = `<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" d="M15.2188 0c0.2229 0.0000058603 0.4394 0.0747674 0.6152 0.211914 0.1757 0.137143 0.3013 0.328695 0.3555 0.544922L16.6182 3H24v2h-3v16c0 0.7957 -0.3163 1.5585 -0.8789 2.1211S18.7957 24 18 24H6c-0.79565 0 -1.55849 -0.3163 -2.12109 -0.8789C3.3163 22.5585 3 21.7957 3 21V5H0V3h7.38184L7.81055 0.756836c0.05418 -0.216227 0.17973 -0.407779 0.35547 -0.544922C8.34176 0.0747674 8.55833 0.0000058603 8.78125 0zM8 19h2V8H8zm6 -11v11h2V8z"></path></svg>`;
const COPY_ICON = `<svg class="icon" viewBox="0 0 48 48" data-grid="48" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" fill-rule="evenodd" d="M17.5535 0.678504C19.0646 0.585621 21.2133 0.5 23.9996 0.5c2.7865 0 4.9354 0.085632 6.4467 0.178522 0.9153 0.056262 1.7297 0.431898 2.3401 1.013578 0.0486 -0.00131 0.0976 -0.00087 0.1469 0.00138 1.9679 0.08977 3.6262 0.20096 4.975 0.31121 3.5231 0.288 6.2657 3.00338 6.5533 6.54187C44.7266 11.8067 45 16.9901 45 24.501c0 7.5109 -0.2734 12.6943 -0.5384 15.9544 -0.2876 3.5385 -3.0302 6.2539 -6.5533 6.5419 -3.0518 0.2494 -7.6879 0.5037 -13.9083 0.5037 -6.2204 0 -10.8565 -0.2543 -13.9083 -0.5037 -3.52314 -0.288 -6.26573 -3.0034 -6.55333 -6.5419C3.2734 37.1953 3 32.0119 3 24.501c0 -7.5109 0.2734 -12.6943 0.53837 -15.95444 0.2876 -3.53848 3.03019 -6.25387 6.55333 -6.54187 1.3488 -0.11025 3.0071 -0.22144 4.9748 -0.3112 0.0494 -0.00225 0.0983 -0.00269 0.1469 -0.00139 0.6104 -0.58168 1.4247 -0.957331 2.3401 -1.013596ZM14.1563 5.74299c-1.4462 0.07621 -2.6925 0.16289 -3.7387 0.24841 -1.58575 0.12962 -2.76472 1.30856 -2.89238 2.8792C7.26992 12.0117 7 17.0863 7 24.501c0 7.4146 0.26992 12.4892 0.52522 15.6304 0.12766 1.5706 1.30663 2.7496 2.89238 2.8792 2.9437 0.2406 7.4711 0.4904 13.5824 0.4904s10.6387 -0.2498 13.5824 -0.4904c1.5858 -0.1296 2.7647 -1.3086 2.8924 -2.8792 0.2553 -3.1412 0.5252 -8.2158 0.5252 -15.6304 0 -7.4147 -0.2699 -12.4893 -0.5252 -15.6304 -0.1277 -1.57064 -1.3067 -2.74958 -2.8924 -2.8792 -1.0463 -0.08553 -2.2925 -0.1722 -3.7389 -0.24841 -0.0339 0.44693 -0.0705 0.86533 -0.1069 1.24504 -0.1654 1.72545 -1.4854 3.11107 -3.2524 3.26737 -1.4089 0.1246 -3.5319 0.2446 -6.4846 0.2446 -2.9525 0 -5.0753 -0.1199 -6.4841 -0.2446 -1.7669 -0.1563 -3.0868 -1.54188 -3.2522 -3.26725 -0.0364 -0.37974 -0.073 -0.79818 -0.107 -1.24516Z" clip-rule="evenodd"></path></svg>`;
const DL_ICON = `<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" d="M12 3.5v11m0 0 4-4m-4 4-4-4M4.5 20h15"/></svg>`;
window.addEventListener("error", function(e) {
    try {
        const stack = (e.error && e.error.stack ? String(e.error.stack) : "").split("\n").slice(0, 3).join(" | ");
        const where = (e.filename ? String(e.filename).split("/").pop() : "") + (e.lineno ? ":" + e.lineno : "");
        showToast("Error: " + (e.message || "unknown") + (where ? " @" + where : "") + (stack ? " - " + stack : ""), { warn: true, sticky: true, icon: WARN_ICON });
    } catch (_) {}
});

// sidebar marker: download arrow on a worker's Downloaders tab while it runs
function renderWorkerNavIcon(workerName) {
    const tab = (siteMap[workerName] || {}).tab;
    if (!tab) return;
    const btn = Array.from(document.querySelectorAll('#group-downloaders .tab-btn')).find(el => el.dataset.arg === tab);
    if (!btn) return;
    let icon = btn.querySelector('.nav-dl-icon');
    if (workerRunning[workerName]) {
        if (!icon) {
            icon = document.createElement('span');
            icon.className = 'nav-dl-icon';
            icon.innerHTML = DL_ICON;
            btn.appendChild(icon);
        }
    } else if (icon) {
        icon.remove();
    }
}

function renderRunBtn(workerName) {
    renderWorkerNavIcon(workerName);
    const btn = document.getElementById("runBtn_" + workerName);
    if (!btn) return;
    const running = !!workerRunning[workerName];
    btn.textContent = running ? "STOP" : "START";
    btn.setAttribute("aria-label", (running ? "Stop " : "Start ") + siteLabel(workerName) + " download");
    btn.classList.toggle("stop-btn", running);
    // busy: "add to queue" appears just before this worker's Limit/Amount box
    let add = document.getElementById("queueAdd_" + workerName);
    if (!add) {
        add = document.createElement("button");
        add.id = "queueAdd_" + workerName;
        add.className = "action-btn";
        add.textContent = "Add to queue";
        add.title = "Add these form values to this worker's queue (press START to begin)";
        add.onclick = () => addWorkerToQueue(workerName);
        const tab = btn.closest(".tab-content") || btn.parentElement;
        const limLabel = Array.from(tab.querySelectorAll("label")).find(l => /^(limit|amount):?$/i.test(l.textContent.trim()));
        (limLabel ? limLabel.parentElement : btn.parentElement).insertBefore(add, limLabel || btn);
    }
}
function toggleWorker(workerName) {
    if (workerRunning[workerName]) stopWorker(workerName);
    else startWorker(workerName);
}
function buildWorkerPayload(workerName, allowEmpty) {
    let payload = { worker: workerName, net_config: { ...globalNetConfig } };
    payload.net_config.api_timeout = document.getElementById("apiTimeout").value;
    payload.net_config.retry_wait = document.getElementById("retryWait").value;
    payload.net_config.anti_ban_pause = document.getElementById("antiBanPause").value;

    if (workerName === 'zero') { payload.tag = currentZerochanTags.join(','); payload.limit = document.getElementById('zeroLimit').value; }
    else if (workerName === 'neko') { payload.category = document.getElementById('nekoCat').value; payload.limit = document.getElementById('nekoAmount').value; }
    else if (workerName === 'nekos_life') { payload.category = document.getElementById('nekosLifeCat').value; payload.limit = document.getElementById('nekosLifeAmount').value; payload.format = document.getElementById('nekosLifeFormat').value; }
    else if (workerName === 'safe') { payload.tag = safeChips.tags.join(' '); payload.limit = document.getElementById('safeLimit').value; payload.exclusions = []; }
    else if (workerName === 'gelbooru') { payload.tag = gelbooruChips.tags.join(' '); payload.limit = document.getElementById('gelbooruLimit').value; payload.rating = document.getElementById('gelbooruRating').value; let format = document.getElementById('gelFormat').value; let ex = []; if (format === 'images') ex.push('-video'); else if (format === 'videos') { ex.push('-image'); payload.tag += " video"; } payload.exclusions = ex; if (document.getElementById('gelNoAI').checked && !gelbooruChips.tags.includes('-ai_generated')) payload.tag += " -ai_generated"; }
    else if (workerName === 'gsbooru') { payload.tag = gsbooruChips.tags.join(' '); payload.limit = document.getElementById('gsbooruLimit').value; payload.rating = document.getElementById('gsbooruRating').value; }
    else if (workerName === 'yande') { payload.tag = yandeChips.tags.join(' '); payload.limit = document.getElementById('yandeLimit').value; payload.rating = document.getElementById('yandeRating').value; }
    else if (workerName === 'dan') { const _typed=document.getElementById('danTag').value.trim(); if(_typed){addDanTagName(_typed);document.getElementById('danTag').value='';} payload.tag = currentDanTags.join(' '); payload.limit = document.getElementById('danLimit').value; payload.rating = document.getElementById('danRating').value; let format = document.getElementById('danFormat').value; let ex = []; if (format === 'images') ex.push('-video'); else if (format === 'videos') { ex.push('-image'); payload.tag += " video"; } if (document.getElementById('danExGif').checked) ex.push('-gif'); payload.exclusions = ex; }
    else if (workerName === 'kona') { payload.tag = konaChips.tags.join(' '); payload.limit = document.getElementById('konaLimit').value; payload.rating = document.getElementById('konaRating').value; let format = document.getElementById('konaFormat').value; let ex = []; if (format === 'images') ex.push('-video'); else if (format === 'videos') { ex.push('-image'); payload.tag += " video"; } if (document.getElementById('konaExGif').checked) ex.push('-gif'); payload.exclusions = ex; }
    else if (workerName === 'rule34') { payload.tag = currentRule34Tags.join(' '); payload.limit = document.getElementById('rule34Limit').value; payload.method = document.getElementById('rule34Method').value; payload.sort_type = document.getElementById('rule34SortType').value; payload.sort_order = document.getElementById('rule34SortOrder').value; let format = document.getElementById('rule34Format').value; let ex = []; if (format === 'images') ex.push('-video'); else if (format === 'gifs') { ex.push('-video'); ex.push('-image'); } else if (format === 'videos') { ex.push('-image'); payload.tag += " video"; } if (document.getElementById('exGif').checked) ex.push('-gif'); if (document.getElementById('exComic').checked) ex.push('-comic'); if (document.getElementById('ex3D').checked) ex.push('-3d'); payload.exclusions = ex; payload.exclude_ai = document.getElementById('rule34-exclude-ai').checked; }
    else if (workerName === 'sankaku') { payload.tag = sankakuChips.tags.join(' '); payload.limit = document.getElementById('sankakuLimit').value; payload.rating = document.getElementById('sankakuRating').value; payload.exclusions = []; payload.net_config.hide_pools = document.getElementById('sankakuHideBooks').checked; if (document.getElementById('sankakuExcludeAi').checked && !sankakuChips.tags.includes('-ai-created')) payload.tag += " -ai-created"; }
    else if (workerName === 'anime_dl') { payload.tag = currentAnimeDlTags.join(' '); payload.limit = document.getElementById('animeDlLimit').value; }
    else if (workerName === 'pixiv') {
        let mode = document.getElementById('pixivMode').value;
        let ranking = document.getElementById('pixivRankingMode').value;

        if (mode === 'ranking') {
            payload.tag = 'ranking:' + ranking;
        } else {
            let val = document.getElementById('pixivTag').value.trim();
            if (!val && !allowEmpty) { logToConsole('pixiv', 'Error: Please enter a user ID or search term'); return null; }
            payload.tag = val ? (mode + ':' + val) : '';
        }

        payload.limit = document.getElementById('pixivLimit').value;
        payload.rating = document.getElementById('pixivRating').value;
        payload.exclude_ai = document.getElementById('pixiv-exclude-ai').checked;
        payload.exclusions = [];
    }
    else if (workerName === 'eshuushuu') {
        payload.tag = eshuushuuChips.tags.join(' ');
        payload.user_id = document.getElementById('eshuushuuUser').value;
        payload.limit = document.getElementById('eshuushuuLimit').value;
    }
    else if (workerName === 'nekosapi') {
        // the nekosapi worker splits on commas, not spaces
        payload.tag = currentNekosapiTags.join(',');
        payload.limit = document.getElementById('nekosapiLimit').value;
        payload.rating = document.getElementById('nekosapiRating').value;
    }
    else if (workerName === 'x') { payload.tag = document.getElementById('xTag').value; payload.limit = document.getElementById('xLimit').value; }
    else if (workerName === 'nekosia') {
        payload.tag = nekosiaChips.tags.join(' ');
        payload.limit = document.getElementById('nekosiaLimit').value;
        payload.rating = document.getElementById('nekosiaRating').value;
    }

    // ponytail: don't fire a worker with no query — it scans nothing and
    // the empty limit box (now possible) already defaults server-side
    // (allowEmpty = settings-only START with a waiting queue: the chips were
    // cleared at enqueue, only limit/rating/... travel with this payload)
    const TAG_REQUIRED = ['zero', 'safe', 'gelbooru', 'gsbooru', 'yande', 'dan', 'kona', 'rule34', 'sankaku', 'anime_dl', 'nekosapi', 'nekosia', 'x'];
    const _bareTag = (payload.tag || '').replace(/(^|\s)(video|-ai_generated|-ai-created)(?=\s|$)/g, ' ').trim();
    if (!allowEmpty && TAG_REQUIRED.includes(workerName) && !_bareTag) {
        showToast("Enter a tag first");
        logToConsole(workerName, "Error: tag is empty - nothing to search");
        return null;
    }
    if (!allowEmpty && workerName === 'eshuushuu' && !(payload.tag || '').trim() && !(payload.user_id || '').trim()) {
        showToast("Enter a tag or user ID first");
        logToConsole('eshuushuu', "Error: tag and user ID are both empty - nothing to search");
        return null;
    }

    return payload;
}

function clearSubmittedTags(workerName) {
    // ponytail: submitted combo clears so the box is fresh for the next search
    if (workerName === 'zero') { currentZerochanTags = []; zerochanSubTags.clear(); renderZerochanTags(); document.getElementById('zeroTag').value = ''; }
    if (workerName === 'anime_dl') { currentAnimeDlTags = []; animeDlSubTags.clear(); renderAnimeDlTags(); document.getElementById('animeDlTag').value = ''; }
    if (workerName === 'dan') { currentDanTags = []; danSubTags.clear(); renderDanTags(); document.getElementById('danTag').value = ''; }
    if (workerName === 'gelbooru') { gelbooruChips.tags = []; gelbooruChips.subTags.clear(); gelbooruChips.render(); document.getElementById('gelbooruTag').value = ''; }
    if (workerName === 'nekosapi') { currentNekosapiTags = []; syncNekosapiTags(); }
    if (workerName === 'eshuushuu') { eshuushuuChips.tags = []; eshuushuuChips.subTags.clear(); eshuushuuChips.render(); document.getElementById('eshuushuuTag').value = ''; }
    if (workerName === 'gsbooru') { gsbooruChips.tags = []; gsbooruChips.subTags.clear(); gsbooruChips.render(); document.getElementById('gsbooruTag').value = ''; }
    if (workerName === 'kona') { konaChips.tags = []; konaChips.subTags.clear(); konaChips.render(); document.getElementById('konaTag').value = ''; }
    if (workerName === 'nekosia') { nekosiaChips.tags = []; nekosiaChips.subTags.clear(); nekosiaChips.render(); document.getElementById('nekosiaTag').value = ''; }
    if (workerName === 'safe') { safeChips.tags = []; safeChips.subTags.clear(); safeChips.render(); document.getElementById('safeTag').value = ''; }
    if (workerName === 'rule34') { currentRule34Tags = []; renderRule34Tags(); document.getElementById('rule34TagInput').value = ''; }
    if (workerName === 'sankaku') { sankakuChips.tags = []; sankakuChips.subTags.clear(); sankakuChips.render(); document.getElementById('sankakuTag').value = ''; }
    if (workerName === 'yande') { yandeChips.tags = []; yandeChips.subTags.clear(); yandeChips.render(); document.getElementById('yandeTag').value = ''; }
    // plain-text boxes (no tag-chip state): empty the field that was queued
    if (workerName === 'pixiv') document.getElementById('pixivTag').value = '';
    if (workerName === 'x') document.getElementById('xTag').value = '';
}

// START/Add-to-queue are ack-gated: Socket.IO buffers emits while offline
// and would replay a stale START on reconnect, and clearing staged tags
// before the server accepts loses them on any rejection/disconnect.
const _pendingWorkerSubmits = new Set();
function _setWorkerSubmitPending(workerName, pending) {
    // visible pending state while the ack is in flight: a second click was
    // already ignored by the guard, but silently — button still read START
    for (const id of ["runBtn_" + workerName, "queueAdd_" + workerName]) {
        const btn = document.getElementById(id);
        if (!btn) continue;
        btn.disabled = pending;
        if (pending) btn.setAttribute("aria-busy", "true");
        else btn.removeAttribute("aria-busy");
    }
    const run = document.getElementById("runBtn_" + workerName);
    if (run && pending) run.textContent = "START\u2026";
    const add = document.getElementById("queueAdd_" + workerName);
    if (add) add.textContent = pending ? "Adding\u2026" : "Add to queue";
    if (!pending) renderRunBtn(workerName);
}
function _submittedFormStamp(workerName) {
    const payload = buildWorkerPayload(workerName, true) || {};
    const btn = document.getElementById("runBtn_" + workerName);
    const tab = btn ? btn.closest(".tab-content") : null;
    const texts = tab ? [...tab.querySelectorAll('input[type="text"], textarea')].map(el => el.value) : [];
    return JSON.stringify([payload.tag || "", payload.category || "", payload.user_id || "", texts]);
}
function emitWorkerJob(event, payload, workerName, opts) {
    opts = opts || {};
    // per-worker, not per-event: START and Add-to-queue carry the same
    // staged tags, so letting both fly duplicates the job
    const pendingKey = workerName;
    if (_pendingWorkerSubmits.has(pendingKey)) return false;
    if (!socket.connected) {
        showToast("Not connected — your tags were kept", { warn: true, icon: WARN_ICON });
        logToConsole(workerName, "Error: not connected - nothing was sent, tags kept");
        return false;
    }
    _pendingWorkerSubmits.add(pendingKey);
    _setWorkerSubmitPending(workerName, true);
    const stamp = opts.clearTags ? _submittedFormStamp(workerName) : null;
    let settled = false;
    const fail = message => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        _pendingWorkerSubmits.delete(pendingKey);
        _setWorkerSubmitPending(workerName, false);
        showToast(message, { warn: true, icon: WARN_ICON });
        logToConsole(workerName, "Error: " + message);
    };
    const timer = setTimeout(
        () => fail("No server acknowledgement — tags kept; check the queue before retrying"), 10000);
    socket.emit(event, payload, ack => {
        if (settled) return;
        if (!ack || !ack.success) {
            fail("Server did not accept the job — your tags were kept");
            return;
        }
        settled = true;
        clearTimeout(timer);
        _pendingWorkerSubmits.delete(pendingKey);
        _setWorkerSubmitPending(workerName, false);
        // only clear the exact form that was submitted — tags typed while
        // the ack was in flight are not part of this job
        if (opts.clearTags && _submittedFormStamp(workerName) === stamp) {
            clearSubmittedTags(workerName);
        }
        if (opts.onAccepted) opts.onAccepted();
    });
    return true;
}

function startWorker(workerName) {
    delete stoppedWorker[workerName];
    let payload;
    let clearTags = false;
    if (queuedCounts[workerName]) {
        // jobs are already waiting — START kicks the head and stamps this
        // form's limit/rating/... onto every waiting job (settings_only: the
        // chips were cleared at enqueue, so no new job is appended)
        payload = buildWorkerPayload(workerName, true);
        if (payload) payload.settings_only = true;
        else payload = { worker: workerName };
    } else {
        // a tag typed but never committed with Enter must still run
        const addFn = window[PENDING_TAG_ADD[workerName]];
        if (addFn) addFn();
        payload = buildWorkerPayload(workerName);
        if (!payload) return false;
        clearTags = true;
    }
    return emitWorkerJob("start_worker", payload, workerName, {
        clearTags,
        onAccepted: () => {
            workerRunning[workerName] = true; renderRunBtn(workerName);
            let key = WORKER_TO_TAB[workerName];
            if (key) {
                let container = document.getElementById("dualProgress_" + key);
                let dlBar = document.getElementById("dlBar_" + key);
                let dlText = document.getElementById("dlText_" + key);
                if (container && dlBar && dlText) {
                    container.style.display = "flex";
                    setProgressFill(dlBar, 0);
                    dlText.textContent = "0%";
                }
            }
            setTimeout(loadTagsData, 1000);
        },
    });
}

const PENDING_TAG_ADD = { zero:'addZerochanTag', anime_dl:'addAnimeDlTag', dan:'addDanTag', gelbooru:'addGelbooruTag', eshuushuu:'addEshuushuuTag', gsbooru:'addGsbooruTag', kona:'addKonaTag', nekosia:'addNekosiaTag', safe:'addSafeTag', sankaku:'addSankakuTag', yande:'addYandeTag', rule34:'addRule34Tag' };
function addWorkerToQueue(workerName) {
    // a tag typed in the box but never committed with Enter must still be queued
    const addFn = window[PENDING_TAG_ADD[workerName]];
    if (addFn) addFn();
    const payload = buildWorkerPayload(workerName);
    if (!payload) return false;
    delete stoppedWorker[workerName];
    return emitWorkerJob("queue_add", payload, workerName, { clearTags: true });
}

function stopWorker(workerName) {
    stoppedWorker[workerName] = true;
    socket.emit("stop_worker", { worker: workerName });
    workerRunning[workerName] = false; renderRunBtn(workerName);
    let key = WORKER_TO_TAB[workerName];
    if (key) {
        let container = document.getElementById("dualProgress_" + key);
        if (container) container.style.display = "none";
    }
}

let _apiSettingsLoaded = false;
async function loadApiSettings() {
    let resp = await fetch("/api/api-settings");
    if (!resp.ok) throw new Error("api-settings load " + resp.status);
    let settings = await resp.json();
    _apiSettingsLoaded = true;
    document.getElementById("r34Key").value = settings.rule34_api_key || "";
    document.getElementById("r34Uid").value = settings.rule34_user_id || "";
    document.getElementById("danLogin").value = settings.danbooru_login || "";
    document.getElementById("danApiKey").value = settings.danbooru_api_key || "";
    document.getElementById("gelKey").value = settings.gelbooru_api_key || "";
    document.getElementById("gelUid").value = settings.gelbooru_user_id || "";
    document.getElementById("gsApiKey").value = settings.gsbooru_api_key || "";
    document.getElementById("konaLogin").value = settings.konachan_login || "";
    document.getElementById("konaPassword").value = settings.konachan_password || "";
    document.getElementById("sankaLogin").value = settings.sanka_login || "";
    document.getElementById("sankaPassword").value = settings.sanka_password || "";
    document.getElementById("zeroLogin").value = settings.zerochan_login || "";
    document.getElementById("zeroPassword").value = settings.zerochan_password || "";
    document.getElementById("pixivToken").value = settings.pixiv_refresh_token || "";
    document.getElementById("pixivCookie").value = settings.pixiv_cookie || "";
    document.getElementById("xCookies").value = settings.x_cookies || "";
    document.getElementById("xUsername").value = settings.x_username || "";
}

async function saveApiSettings() {
    // never save blanks over stored credentials when the load failed
    if (!_apiSettingsLoaded) return "API settings not loaded - reload before saving.";
    let payload = {
        rule34_api_key: document.getElementById("r34Key").value.trim(),
        rule34_user_id: document.getElementById("r34Uid").value.trim(),
        danbooru_login: document.getElementById("danLogin").value.trim(),
        danbooru_api_key: document.getElementById("danApiKey").value.trim(),
        gelbooru_api_key: document.getElementById("gelKey").value.trim(),
        gelbooru_user_id: document.getElementById("gelUid").value.trim(),
        gsbooru_api_key: document.getElementById("gsApiKey").value.trim(),
        konachan_login: document.getElementById("konaLogin").value.trim(),
        konachan_password: document.getElementById("konaPassword").value.trim(),
        sanka_login: document.getElementById("sankaLogin").value.trim(),
        sanka_password: document.getElementById("sankaPassword").value.trim(),
        zerochan_login: document.getElementById("zeroLogin").value.trim(),
        zerochan_password: document.getElementById("zeroPassword").value.trim(),
        pixiv_refresh_token: document.getElementById("pixivToken").value.trim(),
        pixiv_cookie: document.getElementById("pixivCookie").value.trim(),
        x_cookies: document.getElementById("xCookies").value.trim(),
        x_username: document.getElementById("xUsername").value.trim()
    };
    let resp = await fetch("/api/api-settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    let result = await resp.json();
    return resp.ok && result.success ? "Saved!" : "Could not save API settings.";
}

// X cookie import: native picker on KDE (webview file input opens the file
// manager there), hidden file-input fallback elsewhere. Both routes end
// with a PATH in the xCookies field — the worker reads the file itself.
function _fillXCookie(path) {
    const field = document.getElementById("xCookies");
    field.value = path;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    showToast("Cookie file imported - press Save Settings");
}

async function importXCookie() {
    try {
        let resp = await fetch("/api/file/browse", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind: "cookies" }) });
        if (resp.ok) {
            let data = await resp.json();
            if (data.cancelled) return;
            if (data.path) { _fillXCookie(data.path); return; }
        }
    } catch (e) {}
    document.getElementById("xCookieFile").click();
}

async function xCookieFileChosen(fileInput) {
    if (!fileInput.files || fileInput.files.length === 0) return;
    let formData = new FormData();
    formData.append("file", fileInput.files[0]);
    try {
        let resp = await fetch("/api/import-x-cookies", { method: "POST", body: formData });
        let data = await resp.json();
        if (data.success && data.path) _fillXCookie(data.path);
        else showToast(data.error || "Could not import cookie file");
    } catch (e) { showToast("Cookie import failed: " + e); }
    fileInput.value = "";
}

async function startPixivLogin() {
    let statusEl = document.getElementById("pixivTokenStatus");
    statusEl.textContent = "Getting login URL...";
    try {
        let resp = await fetch("/api/pixiv/oauth/start", { method: "POST" });
        let result = await resp.json();
        if (!result.success) { statusEl.textContent = result.error || "Failed to start login."; return; }
        window.open(result.url, "_blank", "noopener,noreferrer");
        statusEl.textContent = "Log in, then paste the code from Network → callback?state=... ";
        const a = document.createElement("a");
        a.href = result.url;
        a.target = "_blank";
        a.rel = "noopener";
        a.textContent = "(open URL again)";
        a.style.textDecoration = "underline";
        statusEl.appendChild(a);
    } catch(e) { statusEl.textContent = "Failed: " + e; }
}

async function exchangePixivCookie() {
    let statusEl = document.getElementById("pixivTokenStatus");
    let cookie = document.getElementById("pixivCookie").value.trim();
    if (!cookie) { statusEl.textContent = "Paste the code (or PHPSESSID cookie) first."; return; }
    statusEl.textContent = "Exchanging...";
    try {
        let resp = await fetch("/api/pixiv/exchange-cookie", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cookie: cookie }) });
        let result = await resp.json();
        if (result.success) {
            document.getElementById("pixivToken").value = result.refresh_token;
            statusEl.textContent = "Token saved!";
        } else {
            statusEl.textContent = result.error || "Exchange failed.";
        }
    } catch(e) { statusEl.textContent = "Exchange failed: " + e; }
    setTimeout(()=> statusEl.textContent = "", 8000);
}

async function saveDownloadSettings() {
    globalNetConfig.verify_tls = document.getElementById("verifyTls").checked;
    globalNetConfig.api_timeout = document.getElementById("apiTimeout").value;
    globalNetConfig.retry_wait = document.getElementById("retryWait").value;
    globalNetConfig.anti_ban_pause = document.getElementById("antiBanPause").value;
    globalNetConfig.download_retries = document.getElementById("downloadRetries").value;
    // an invalid/non-positive entry must never store a value that
    // disables pacing: keep the previous valid limit (default 4) and
    // show what will actually be saved, capped like the backend
    const _rrlInput = document.getElementById("reqRateLimit");
    const _rrl = Number(_rrlInput.value);
    if (Number.isFinite(_rrl) && _rrl > 0) {
        globalNetConfig.req_rate_limit = Math.min(_rrl, 10000);
    } else {
        const _prev = Number(globalNetConfig.req_rate_limit);
        globalNetConfig.req_rate_limit =
            (Number.isFinite(_prev) && _prev > 0) ? Math.min(_prev, 10000) : 4;
    }
    _rrlInput.value = globalNetConfig.req_rate_limit;
    if (document.getElementById("dedupEnabled")) globalNetConfig.dedup_enabled = document.getElementById("dedupEnabled").checked;
    if (document.getElementById("autoJxlEnabled")) {
        globalNetConfig.auto_convert_jxl = document.getElementById("autoJxlEnabled").checked;
        globalNetConfig.jxl_effort = Number(document.getElementById("autoJxlEffort").value) || 5;
    }
    const response = await fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(globalNetConfig) });
    if (!response.ok) throw new Error(response.status === 401 ? "Session ended. Sign in again to save." : "Could not save download settings.");
    return "Saved!";
}

let _settingsSavePending = false;
async function signOut() {
    try { await fetch("/auth/logout", { method: "POST" }); } catch (e) { /* reload lands on login either way */ }
    location.reload();
}
async function saveAllSettings() {
    if (_settingsSavePending) return;
    _settingsSavePending = true;
    const st = document.getElementById('settingsSaveStatus');
    const button = document.getElementById('saveAllSettingsBtn');
    const started = window.RemUX ? window.RemUX.settingsRevision() : 0;
    if (button) { button.disabled = true; button.setAttribute('aria-busy', 'true'); }
    if (st) st.textContent = 'Saving…';
    try {
        // SaveAllHelper policy (Gwenview app/saveallhelper.cpp): attempt
        // every section even when one fails, then report the failures by
        // name — fail-fast left later sections silently unsaved.
        const failures = [];
        for (const [name, save] of [["API", saveApiSettings],
                ["Download", saveDownloadSettings], ["Blur ratings", saveBlurRatings]]) {
            try {
                const result = await save();
                if (result !== 'Saved!') failures.push(name + ": " + (result || 'Could not save settings.'));
            } catch (e) { failures.push(name + ": " + (e && e.message || e)); }
        }
        if (failures.length) throw new Error(failures.join("; "));
        if (window.RemUX) window.RemUX.settingsSaved(started);
        else if (st) st.textContent = 'All changes saved';
        showToast(window.RemUX && window.RemUX.hasUnsavedChanges() ? 'Settings saved. New edits remain unsaved.' : 'Settings saved');
    } catch (error) {
        if (window.RemUX) window.RemUX.settingsFailed();
        if (st) st.textContent = (error.message || 'Save failed.') + ' Your edits are still here. Retry saving.';
        showToast('Some settings could not be saved. Your edits are still here.', {warn:true});
    } finally {
        _settingsSavePending = false;
        if (button) { button.disabled = false; button.removeAttribute('aria-busy'); }
    }
}

// --- Extensions panel (cycle29): catalog + quarantine surfacing ---
// Backend fields integrity/verified/quarantined/allow_unverified may be
// absent on older servers: only render a badge when the field is present,
// never guess "unverified" from absence. Contributions/manifest markup is
// extension-supplied and is deliberately never rendered as HTML here.
let extensionsCatalog = [];
let _extensionsSeq = 0;
const _extensionBusy = new Set();
// Panel hidden by default: the server only stamps this meta when
// REMS_ALLOW_LOCAL_EXT=1, so normal users never see an Extensions UI
// (and loadExtensions never calls the API for them).
const extensionsUiEnabled =
    document.querySelector('meta[name="rems-extensions-ui"]')?.content === '1';
if (extensionsUiEnabled) {
    const panel = document.getElementById('extensionsPanel');
    if (panel) panel.hidden = false;
}

function extensionBadges(ext) {
    const badges = [];
    const badge = (cls, text) => badges.push(`<span class="v-tag ${cls}">${escapeHtml(text)}</span>`);
    if (!ext.installed) { badge('neutral', 'Not installed'); return badges.join(''); }
    if (ext.is_active) badge('neutral', 'Active');
    else if (ext.enabled) badge('warning', 'Enabled, not active');
    else badge('neutral', 'Disabled');
    if (ext.quarantined) badge('warning', 'Quarantined');
    if (ext.integrity === 'mismatch') badge('warning', 'Integrity mismatch');
    else if (ext.integrity === 'missing') badge('warning', 'No integrity record');
    else if (ext.integrity === 'ok' && ext.verified) badge('neutral', 'Verified');
    else if (ext.verified === false && !ext.quarantined) badge('warning', 'Unverified');
    if (ext.allow_unverified) badge('warning', 'Unverified allowed');
    return badges.join('');
}

function renderExtensions() {
    const list = document.getElementById('extensionsList');
    if (!list) return;
    if (!extensionsCatalog.length) {
        list.innerHTML = '<div class="extension-empty">No extensions in the catalog.</div>';
        return;
    }
    list.innerHTML = extensionsCatalog.map(ext => {
        const id = escapeHtml(ext.id ?? '');
        const name = escapeHtml(ext.name || ext.id || 'Extension');
        const busy = _extensionBusy.has(ext.id) ? ' disabled aria-busy="true"' : '';
        const sub = [ext.author, ext.version ? 'v' + ext.version : '', ext.repository]
            .filter(Boolean).map(v => escapeHtml(v)).join(' · ');
        let actions = '';
        if (!ext.installed) {
            actions = `<button class="action-btn" type="button" data-action="extension-install" data-arg="${id}" aria-label="Install ${name}"${busy}>Install</button>`;
        } else {
            const enableBlocked = ext.quarantined && !ext.allow_unverified && !ext.enabled;
            actions =
                `<button class="action-btn" type="button" data-action="extension-toggle" data-arg="${id}" data-arg2="${String(!ext.enabled)}" aria-label="${ext.enabled ? 'Disable' : 'Enable'} ${name}"${busy}${enableBlocked ? ' disabled title="Quarantined: no verified integrity record"' : ''}>${ext.enabled ? 'Disable' : 'Enable'}</button>` +
                (ext.repository ? `<button class="action-btn" type="button" data-action="extension-check-update" data-arg="${id}" aria-label="Check updates for ${name}"${busy}>Check updates</button>` : '') +
                `<button class="action-btn stop-btn" type="button" data-action="extension-uninstall" data-arg="${id}" aria-label="Uninstall ${name}"${busy}>Uninstall</button>`;
        }
        return `<div class="extension-row"><div class="extension-meta">` +
            `<div class="extension-name">${name}</div>` +
            (sub ? `<div class="extension-sub">${sub}</div>` : '') +
            (ext.description ? `<div class="extension-desc">${escapeHtml(ext.description)}</div>` : '') +
            `<div class="extension-badges">${extensionBadges(ext)}</div></div>` +
            `<div class="extension-actions">${actions}</div></div>`;
    }).join('');
}

async function loadExtensions() {
    if (!extensionsUiEnabled) return;
    const seq = ++_extensionsSeq;
    const status = document.getElementById('extensionsStatus');
    try {
        const r = await fetch('/api/extensions', { cache: 'no-store' });
        const d = await r.json().catch(() => ({}));
        if (seq !== _extensionsSeq) return;
        if (!r.ok || !d.success || !Array.isArray(d.extensions)) throw new Error(d.error || 'Extension catalog failed');
        extensionsCatalog = d.extensions;
        renderExtensions();
        const quarantined = extensionsCatalog.filter(e => e.quarantined).length;
        if (status) status.textContent = quarantined
            ? `${quarantined} extension${quarantined === 1 ? ' is' : 's are'} quarantined and will not load.`
            : '';
    } catch (e) {
        if (seq !== _extensionsSeq) return;
        // keep the last render on transient failure; Refresh is the retry
        if (status) status.textContent = 'Could not load extensions: ' + (e.message || e);
        if (!extensionsCatalog.length) {
            const list = document.getElementById('extensionsList');
            if (list) list.innerHTML = '<div class="extension-empty">Extensions unavailable. Use Refresh to retry.</div>';
        }
    }
}

async function extensionPost(path, body, failMsg) {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d.success) throw new Error(d.error || d.message || failMsg);
    return d;
}

async function withExtensionBusy(id, fn) {
    if (_extensionBusy.has(id)) return;
    _extensionBusy.add(id); renderExtensions();
    try { await fn(); }
    catch (e) { showToast(e.message || 'Extension action failed', { warn: true, icon: WARN_ICON, key: 'extensions' }); }
    finally { _extensionBusy.delete(id); await loadExtensions(); }
}

function findExtension(id) { return extensionsCatalog.find(e => e.id === id); }

async function installExtension(id) {
    const ext = findExtension(id);
    if (!ext || !ext.repository) { showToast('No repository known for this extension', { warn: true, icon: WARN_ICON }); return; }
    if (!await customConfirm(`Install ${ext.name || id} from ${ext.repository}? It will run third-party code inside Rems Dl.`, 'Install')) return;
    await withExtensionBusy(id, async () => {
        const d = await extensionPost('/api/extensions/install', { repo: ext.repository, id }, 'Install failed');
        showToast(d.message || 'Extension installed', { icon: CHECK_ICON, key: 'extensions' });
    });
}

async function installExtensionFromForm() {
    const input = document.getElementById('extensionRepo');
    const repo = (input?.value || '').trim();
    if (!/^[\w.-]+\/[\w.-]+$/.test(repo)) { showToast('Enter a repository as owner/repo', { warn: true, icon: WARN_ICON }); return; }
    if (!await customConfirm(`Install extension from ${repo}? It will run third-party code inside Rems Dl.`, 'Install')) return;
    await withExtensionBusy(repo, async () => {
        const d = await extensionPost('/api/extensions/install', { repo }, 'Install failed');
        if (input) input.value = '';
        showToast(d.message || 'Extension installed', { icon: CHECK_ICON, key: 'extensions' });
    });
}

async function toggleExtension(id, enabled) {
    const ext = findExtension(id);
    if (enabled && ext && (ext.quarantined || ext.verified === false) &&
        !await customConfirm(`${ext.name || id} has no verified integrity record. Enable it anyway? It will run third-party code inside Rems Dl.`, 'Enable')) return;
    await withExtensionBusy(id, async () => {
        await extensionPost('/api/extensions/toggle', { id, enabled }, enabled ? 'Enable failed' : 'Disable failed');
        showToast(enabled ? 'Extension enabled' : 'Extension disabled', { icon: CHECK_ICON, key: 'extensions' });
    });
}

async function uninstallExtension(id) {
    const ext = findExtension(id);
    if (!await customConfirm(`Uninstall ${ext?.name || id}? Its files will be removed.`, 'Uninstall')) return;
    await withExtensionBusy(id, async () => {
        await extensionPost('/api/extensions/uninstall', { id }, 'Uninstall failed');
        showToast('Extension uninstalled', { icon: TRASH_ICON, key: 'extensions' });
    });
}

async function checkExtensionUpdate(id) {
    const ext = findExtension(id);
    if (!ext || !ext.repository) return;
    await withExtensionBusy(id, async () => {
        const d = await extensionPost('/api/extensions/check_update', { id, repo: ext.repository }, 'Update check failed');
        const info = d.update_info || {};
        showToast(info.has_update
            ? `Update available: ${info.installed_version || '?'} → ${info.latest_version || '?'}`
            : 'Extension is up to date', { icon: CHECK_ICON, key: 'extensions' });
    });
}

let historyTags = [];
let favoriteTags = [];
let imageHistory = [];
// filenames whose imageHistory lookup missed — refetch once, not per click
// viewer meta generation/abort: one lookup per open, superseded opens drop theirs
let viewerMetaGen = 0;
let viewerMetaAbort = null;
let historyQuery = "";
let historyDateFilter = null;  // calendar filter {y,mo,d,h,mm}, kept out of the search box
let galleryDateFilter = null;  // same shape, for the Gallery tab
let historyExpanded = false;
let historySort = "newest";

// history ratings encode differently per site (yande "rating:s" == Safe,
// danbooru "rating:s" == Sensitive) — canonicalize before filtering/labels
const HISTORY_RATING_DAN = {'rating:g':'safe','rating:s':'sensitive','rating:q':'questionable','rating:e':'explicit','rating:general':'safe','rating:sensitive':'sensitive','rating:questionable':'questionable','rating:explicit':'explicit','safe':'safe','sensitive':'sensitive','questionable':'questionable','explicit':'explicit','general':'safe'};
const HISTORY_RATING_YANDE = {'rating:s':'safe','rating:q':'questionable','rating:e':'explicit','safe':'safe','questionable':'questionable','explicit':'explicit'};
function historyRatingCanon(site, rating) {
    if (!rating) return "";
    const m = ['yande', 'kona', 'sankaku'].includes(site) ? HISTORY_RATING_YANDE : HISTORY_RATING_DAN;
    return m[String(rating).toLowerCase()] || "";
}
function historyRatingLabel(site, rating) {
    const c = historyRatingCanon(site, rating);
    return c === 'explicit' ? 'NSFW' : c ? c.charAt(0).toUpperCase() + c.slice(1) : "";
}
function selectHistorySort(el, value) {
    historySort = value;
    const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="histSortDropdown"]');
    if (btn) btn.textContent = el.textContent.trim();
    const menu = document.getElementById("histSortDropdown");
    if (menu) menu.classList.remove("open");
    if (window._syncDropdownAria) window._syncDropdownAria();
    if (btn) btn.focus();
    renderHistory();
}
function populateHistSourceDropdown() {
    const menu = document.getElementById("histSourceDropdown");
    if (!menu) return;
    const sites = [...new Set(historyTags.map(x => String(x.site || "").toLowerCase()).filter(Boolean))].sort();
    const key = sites.join(",");
    if (menu.dataset.sites === key) return;
    menu.dataset.sites = key;
    const prev = getMultiSelectValues("histSourceDropdown");
    const prevSet = prev && prev !== "__none__" ? prev.split(",") : [];
    menu.innerHTML = `<div class="dd-item" data-action="dropdown-check" data-then="renderHistory"><span>All</span><input type="checkbox" value="" checked></div>` +
        sites.map(s => `<div class="dd-item" data-action="dropdown-check" data-then="renderHistory"><span>${escapeHtml(siteLabel(s))}</span><input type="checkbox" value="${escapeHtml(s)}"></div>`).join("");
    if (prevSet.length) {
        menu.querySelectorAll('input[type="checkbox"]').forEach(c => { if (prevSet.includes(c.value)) c.checked = true; });
        const all = menu.querySelector('input[value=""]');
        if (all) all.checked = false;
    }
}

function toggleHistoryExpanded() { historyExpanded = !historyExpanded; renderHistory(); }

const HISTORY_MONTHS = {jan:0,feb:1,mar:2,apr:3,may:4,jun:5,jul:6,aug:7,sep:8,oct:9,nov:10,dec:11};
function historyDayRange(y, mo, d) {
    const from = new Date(y, mo, d).getTime();
    return { from, to: from + 86400000 - 1 };
}
// date/time tokens in the search box filter BOTH history sections:
// a full date = that calendar day, date + time = that hour (00:00 keeps the
// whole day), a lone hour = past 24 hours
function parseHistoryQuery(q) {
    let s = " " + q.trim().toLowerCase().replace(/,/g, " ") + " ";
    let range = null, m;
    if ((m = s.match(/\b(\d{4})-(\d{1,2})-(\d{1,2})\b/))) {
        if (+m[2] >= 1 && +m[2] <= 12 && +m[3] >= 1 && +m[3] <= 31) { range = historyDayRange(+m[1], +m[2] - 1, +m[3]); s = s.replace(m[0], " "); }
    }
    if (!range && (m = s.match(/\b(\d{1,2})\/(\d{1,2})(?:\/(\d{2,4}))?\b/))) {
        const y = m[3] ? (+m[3] < 100 ? 2000 + +m[3] : +m[3]) : new Date().getFullYear();
        if (+m[1] >= 1 && +m[1] <= 12 && +m[2] >= 1 && +m[2] <= 31) { range = historyDayRange(y, +m[1] - 1, +m[2]); s = s.replace(m[0], " "); }
    }
    if (!range && (m = s.match(/\b([a-z]{3,9})\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?\b/))) {
        const mo = HISTORY_MONTHS[m[1].slice(0, 3)];
        if (mo !== undefined && +m[2] >= 1 && +m[2] <= 31) { range = historyDayRange(m[3] ? +m[3] : new Date().getFullYear(), mo, +m[2]); s = s.replace(m[0], " "); }
    }
    if (!range && (m = s.match(/\b(\d{1,2})\s+([a-z]{3,9})\.?(?:\s+(\d{4}))?\b/))) {
        const mo = HISTORY_MONTHS[m[2].slice(0, 3)];
        if (mo !== undefined && +m[1] >= 1 && +m[1] <= 31) { range = historyDayRange(m[3] ? +m[3] : new Date().getFullYear(), mo, +m[1]); s = s.replace(m[0], " "); }
    }
    // explicit time syntax is consumed even alongside a date; a lone
    // hour-only query (e.g. "14") means the past 24 hours — with a date
    // already picked, the time narrows that day to the selected hour
    let tm = s.match(/\b(\d{1,2}):(\d{2})\s*(am|pm)?\b/);
    const tmHasColon = !!tm;
    if (!tm) tm = s.match(/\b(\d{1,2})(am|pm)\b/);
    if (tm) {
        let th = +tm[1];
        const ap = (tmHasColon ? (tm[3] || "") : (tm[2] || "")).toLowerCase();
        if (ap === "pm" && th < 12) th += 12;
        if (ap === "am" && th === 12) th = 0;
        const tmin = tmHasColon ? +tm[2] : 0;
        if (th <= 23) {
            if (range && (th > 0 || tmin > 0)) {
                const t0 = range.from + (th * 60 + tmin) * 60000;
                range = { from: t0, to: t0 + 3599999 };
            } else if (!range) {
                range = { from: Date.now() - 86400000, to: Date.now() };
            }
            s = s.replace(tm[0], " ");
        }
    }
    let toks = s.trim().split(/\s+/).filter(t => t && t !== "am" && t !== "pm");
    if (!range && toks.length === 1 && /^\d{1,2}$/.test(toks[0]) && +toks[0] <= 23) {
        range = { from: Date.now() - 86400000, to: Date.now() };
        toks = [];
    }
    const terms = toks.map(t => t.replace(/_/g, " ").replace(/"/g, ""));
    return { terms, range };
}
function dateFilterRange(f) {
    const from = new Date(f.y, f.mo, f.d, f.h || 0, f.mm || 0).getTime();
    let to;
    if (f.h == null) to = from + 86400000 - 1;       // no hour picked = whole day
    else if (f.mm == null) to = from + 3600000 - 1;  // hour only = that hour
    else to = from + 60000 - 1;                      // minute picked = that minute
    return { from, to };
}
// box text terms + calendar filter; a calendar date wins over a typed date
function historyQueryParts() {
    const box = parseHistoryQuery(historyQuery || "");
    return { terms: box.terms, range: historyDateFilter ? dateFilterRange(historyDateFilter) : box.range };
}
function applyDateParams(params, f) {
    if (f) {
        const r = dateFilterRange(f);
        params.set("from_ts", r.from / 1000);
        params.set("to_ts", r.to / 1000);
    }
    return params;
}
function historySearchInput(v) {
    historyQuery = v;
    imageHistoryVisible = 30;
    renderHistory();
    reloadImgHist();
}
// custom date+time picker (native datetime-local has no time UI in webkit)
const HP_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const HP_DAYS = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
let hp = null;
function historyPickerClose() {
    if (!hp) return;
    const btn = hp.btn, target = hp.target, hadFocus = hp.el.contains(document.activeElement);
    if (btn) btn.setAttribute("aria-expanded", "false");
    hp.el.remove();
    document.removeEventListener("mousedown", hp.onDoc, true);
    document.removeEventListener("keydown", hp.onKey, true);
    window.removeEventListener("resize", hp.onResize);
    hp = null;
    if (hadFocus && btn && btn.isConnected) {
        // opener may sit in a hidden tab (gallery vs history share the
        // picker) — fall back to the visible picker button for this target
        const visible = btn.offsetParent !== null ? btn
            : document.querySelector(`[data-action="open-history-picker"][data-target="${target}"]`);
        (visible && visible.offsetParent !== null ? visible : btn).focus();
    }
}
function openHistoryPicker(btn) {
    if (hp) { historyPickerClose(); return; }
    const target = btn.dataset.target || "history";
    const now = new Date();
    const el = document.createElement("div");
    el.className = "hp-picker";
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-modal", "true");
    el.setAttribute("aria-label", "Date and time filter");
    btn.setAttribute("aria-haspopup", "dialog");
    btn.setAttribute("aria-expanded", "true");
    el.style.cssText = "position: fixed; z-index: 9999; width: 232px; padding: 10px; background: var(--input-bg); border: 1px solid var(--border-color); border-radius: 8px; box-shadow: 0 8px 24px rgba(0,0,0,.35); color: var(--text-color); font-size: 13px;";
    document.body.appendChild(el);
    // anchor to the button; re-run on resize so maximizing mid-open keeps it placed
    const place = () => {
        const r = btn.getBoundingClientRect();
        el.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 248)) + "px";
        el.style.top = Math.min(r.bottom + 6, Math.max(8, window.innerHeight - el.offsetHeight - 8)) + "px";
    };
    place();
    // reopen on this target's current filter (or today)
    const f = target === "gallery" ? galleryDateFilter : historyDateFilter;
    hp = {
        target,
        vy: f ? f.y : now.getFullYear(),
        vm: f ? f.mo : now.getMonth(),
        // open on today's date pre-selected — no filter applied until Search
        sel: f ? { y: f.y, mo: f.mo, d: f.d } : { y: now.getFullYear(), mo: now.getMonth(), d: now.getDate() },
        hi: f && f.h != null ? String(f.h).padStart(2, "0") : "",
        mi: f && f.mm != null ? String(f.mm).padStart(2, "0") : "",
        view: null, // null | 'months' | 'years' — header-label pick lists
        btn, el, onDoc: null, onKey: null, onResize: null,
    };
    hp.onDoc = (e) => { if (!el.contains(e.target) && !btn.contains(e.target)) historyPickerClose(); };
    hp.onKey = (e) => {
        if (e.key === "Escape") { if (_escBail(e)) return; if (_escAnyOpen('confirm', 'ctx', 'customSelect', 'galleryDropdown', 'colorPop', 'jxlModal', 'autosuggest')) return; e.preventDefault(); e.stopImmediatePropagation(); historyPickerClose(); }
        else if (e.key === "Tab") {
            // trap Tab inside the picker; i===-1 recaptures focus that a
            // re-render stranded on <body>
            const items = [...el.querySelectorAll('button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])')]
                .filter(n => n.offsetParent !== null);
            if (!items.length) { e.preventDefault(); return; }
            const i = items.indexOf(document.activeElement);
            if (e.shiftKey && i <= 0) { e.preventDefault(); items[items.length - 1].focus(); }
            else if (!e.shiftKey && (i === -1 || i === items.length - 1)) { e.preventDefault(); items[0].focus(); }
        }
        else if (e.key === "Enter" && e.target.matches?.("[data-action^='hp-live']")) { e.preventDefault(); hpApply(); }
    };
    hp.onResize = place;
    document.addEventListener("mousedown", hp.onDoc, true);
    document.addEventListener("keydown", hp.onKey, true);
    window.addEventListener("resize", hp.onResize);
    renderHistoryPicker();
    // re-clamp with the real measured height (renderHistoryPicker sized el)
    place();
    // keyboard users land on the selected day, not back on the button
    el.querySelector('[data-action="hp-day"][aria-pressed="true"]')?.focus();
}
function renderHistoryPicker() {
    const s = hp;
    const focusAct = s.el.contains(document.activeElement)
        ? { a: document.activeElement.dataset.action, arg: document.activeElement.dataset.arg } : null;
    const active = s.target === "gallery" ? galleryDateFilter : historyDateFilter;
    const first = new Date(s.vy, s.vm, 1).getDay();
    const n = new Date(s.vy, s.vm + 1, 0).getDate();
    const now = new Date();
    let days = "";
    const isFutureDay = (d) => s.vy > now.getFullYear() || (s.vy === now.getFullYear() && (s.vm > now.getMonth() || (s.vm === now.getMonth() && d > now.getDate())));
    for (let i = 0; i < first; i++) days += "<span></span>";
    // roving tabindex: one Tab stop for the grid (selected, else today,
    // else first enabled) — every cell used to be a Tab stop
    const rovingDay = (s.sel && s.sel.y === s.vy && s.sel.mo === s.vm) ? s.sel.d
        : (s.vm === now.getMonth() && s.vy === now.getFullYear()) ? now.getDate() : 1;
    for (let d = 1; d <= n; d++) {
        const sel = s.sel && s.sel.y === s.vy && s.sel.mo === s.vm && s.sel.d === d;
        const today = d === now.getDate() && s.vm === now.getMonth() && s.vy === now.getFullYear();
        const future = isFutureDay(d);
        days += `<span ${future ? `aria-disabled="true"` : `data-action="hp-day" data-arg="${d}" tabindex="${d === rovingDay ? 0 : -1}" role="button" aria-pressed="${sel}" aria-label="${HP_MONTHS[s.vm]} ${d}, ${s.vy}"`} style="text-align:center; padding:4px 0; border-radius:4px; cursor:${future ? "default" : "pointer"}; ${sel ? "background: var(--accent-color); color: #fff; font-weight: 600;" : today ? "box-shadow: inset 0 0 0 1px var(--accent-color);" : ""}${future ? " opacity:.3;" : ""}">${d}</span>`;
    }
    const navBtn = "background: transparent; border: 1px solid var(--border-color); color: inherit; border-radius: 4px; width: 24px; height: 24px; cursor: pointer; font-size: 14px; line-height: 1;";
    const selStyle = "appearance: none; -webkit-appearance: none; min-width: 0; background: var(--input-bg); color: var(--text-color); border: 1px solid var(--border-color); border-radius: 4px; padding: 3px 2px; font-size: 12px; width: 44px; text-align: center; flex: none;";
    let body = `<div style="display: grid; grid-template-columns: repeat(7, 1fr); gap: 2px; text-align: center; font-size: 11px; opacity: .6; margin-bottom: 4px;">${HP_DAYS.map(x => `<span>${x}</span>`).join("")}</div><div style="display: grid; grid-template-columns: repeat(7, 1fr); gap: 2px;">${days}</div>`;
    const pickCell = (label, pickAction, pickArg, cur, future) =>
        `<span ${future ? `aria-disabled="true"` : `data-action="${pickAction}" data-arg="${pickArg}" tabindex="${cur ? 0 : -1}" role="button" aria-pressed="${cur}" aria-label="${label}"`} style="text-align:center; padding:6px 0; border-radius:4px; font-size:11px; cursor:${future ? "default" : "pointer"}; ${cur ? "background: var(--accent-color); color: #fff; font-weight: 600;" : future ? "opacity:.3;" : ""}">${label}</span>`;
    if (s.view === "months") {
        body = `<div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 2px;">` +
            HP_MONTHS.map((name, m) => pickCell(name, 'hp-month', m, m === s.vm, s.vy === now.getFullYear() && m > now.getMonth())).join("") + `</div>`;
    } else if (s.view === "years") {
        body = `<div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 2px;">` +
            Array.from({ length: 16 }, (_, i) => { const y = s.vy - 8 + i; return pickCell(y, 'hp-year', y, y === s.vy, y > now.getFullYear()); }).join("") + `</div>`;
    }
    s.el.innerHTML = `
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px;">
            <button data-action="hp-nav-year" data-arg="-1" aria-label="Previous year" style="${navBtn}">&laquo;</button>
            <b data-action="hp-view" data-arg="years" tabindex="0" role="button" aria-label="Pick year, currently ${s.vy}" style="font-weight: 600; cursor: pointer;">${s.vy}</b>
            <button data-action="hp-nav-year" data-arg="1" aria-label="Next year" style="${navBtn}">&raquo;</button>
        </div>
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px;">
            <button data-action="hp-nav" data-arg="-1" aria-label="Previous month" style="${navBtn}">&lsaquo;</button>
            <span data-action="hp-view" data-arg="months" tabindex="0" role="button" aria-label="Pick month, currently ${HP_MONTHS[s.vm]}" style="font-weight: 600; cursor: pointer;">${HP_MONTHS[s.vm]}</span>
            <button data-action="hp-nav" data-arg="1" aria-label="Next month" style="${navBtn}">&rsaquo;</button>
        </div>
        ${body}
        <div style="display: flex; align-items: center; gap: 6px; margin-top: 10px;">
            <span style="opacity: .7;">Time</span>
            <input type="text" inputmode="numeric" aria-label="Hour" value="${escapeHtml(s.hi)}" data-action="hp-live-hour" style="${selStyle}">
            <span style="opacity: .7;">:</span>
            <input type="text" inputmode="numeric" aria-label="Minute" value="${escapeHtml(s.mi)}" data-action="hp-live-min" style="${selStyle}">
        </div>
        <div style=" display: flex; justify-content: flex-end; gap: 6px; margin-top: 10px;">
            ${active ? `<button data-action="hp-clear" style="background: transparent; color: inherit; border: 1px solid var(--border-color); border-radius: 5px; padding: 5px 12px; font-size: 12px; cursor: pointer;">Clear</button>` : ""}
            <button data-action="hp-apply" ${s.sel ? "" : "disabled"} style="background: var(--accent-color); color: #fff; border: none; border-radius: 5px; padding: 5px 14px; font-size: 12px; cursor: ${s.sel ? "pointer" : "default"}; opacity: ${s.sel ? 1 : .4};">Search</button>
        </div>`;
    if (focusAct && focusAct.a) {
        // same control if it still exists (day picked, month nav), else
        // the selected day — re-render must not strand focus on <body>
        const same = focusAct.arg !== undefined
            ? s.el.querySelector(`[data-action="${focusAct.a}"][data-arg="${focusAct.arg}"]`)
            : s.el.querySelector(`[data-action="${focusAct.a}"]`);
        (same || s.el.querySelector('[data-action="hp-day"][aria-pressed="true"]')
            || s.el.querySelector('[data-action="hp-view"][data-arg="months"]'))?.focus();
    }
}
function hpNav(dir) {
    const s = hp, now = new Date();
    // never navigate into the future — no future month/year is pickable
    if (dir > 0 && (s.vy > now.getFullYear() || (s.vy === now.getFullYear() && s.vm >= now.getMonth()))) return;
    s.vm += dir;
    if (s.vm < 0) { s.vm = 11; s.vy--; }
    if (s.vm > 11) { s.vm = 0; s.vy++; }
    if (s.vy === now.getFullYear() && s.vm > now.getMonth()) s.vm = now.getMonth();
    renderHistoryPicker();
}
function hpNavYear(dir) {
    const now = new Date();
    if (dir > 0 && hp.vy >= now.getFullYear()) return;
    hp.vy += dir;
    if (hp.vy === now.getFullYear() && hp.vm > now.getMonth()) hp.vm = now.getMonth();
    renderHistoryPicker();
}
function hpToggleView(v) {
    hp.view = hp.view === v ? null : v;
    renderHistoryPicker();
}
function hpIsFuture(y, mo, d) {
    const now = new Date();
    return y > now.getFullYear() || (y === now.getFullYear() && (mo > now.getMonth() || (mo === now.getMonth() && d > now.getDate())));
}
function hpPickDay(d) {
    if (hpIsFuture(hp.vy, hp.vm, d)) return;
    hp.sel = { y: hp.vy, mo: hp.vm, d };
    hp.view = null;
    renderHistoryPicker();
}
function hpPickMonth(m) {
    if (m === hp.vm) { hp.view = null; renderHistoryPicker(); return; }
    hp.vm = m;
    hp.view = null;
    renderHistoryPicker();
}
function hpPickYear(y) {
    if (y === hp.vy) { hp.view = null; renderHistoryPicker(); return; }
    hp.vy = y;
    hp.view = null;
    renderHistoryPicker();
}
function hpSetHour(v) {
    hp.hi = _clampClock(v, 23, false);
}
function hpSetMin(v) {
    hp.mi = _clampClock(v, 59, true);
}
function _clampClock(v, max, wrap) {
    let n = parseInt(String(v).replace(/\D/g, ""), 10);
    if (isNaN(n)) return "";
    if (wrap && n > max) n %= 60;  // 60 is really just 00
    else if (n > max) n = max;
    return String(n).padStart(2, "0");
}
// a time on today's date can't be in the future — clamp to right now
function hpClampToday(h, m) {
    const now = new Date(), s = hp && hp.sel;
    if (h == null || !s || s.y !== now.getFullYear() || s.mo !== now.getMonth() || s.d !== now.getDate()) return [h, m];
    const nh = now.getHours(), nm = now.getMinutes();
    if (h > nh) return [nh, nm];
    if (h === nh && m != null && m > nm) m = nm;
    return [h, m];
}
// live typing: clamp in place (no re-render, focus stays); the change event
// then commits the normalized string via hpSetHour/hpSetMin
function hpLiveHour(input) {
    const n = _clampClock(input.value, 23, false);
    const out = n === "" ? input.value.replace(/\D/g, "").slice(0, 2) : String(hpClampToday(parseInt(n, 10), null)[0]);
    if (out !== input.value) input.value = out;
    hp.hi = out;
}
function hpLiveMin(input) {
    const n = _clampClock(input.value, 59, true);
    const h = hp.hi === "" ? null : parseInt(hp.hi, 10);
    const out = n === "" ? input.value.replace(/\D/g, "").slice(0, 2) : String(hpClampToday(h, parseInt(n, 10))[1]);
    if (out !== input.value) input.value = out;
    hp.mi = out;
}
function hpApply() {
    const s = hp;
    if (!s || !s.sel) return;
    const hi = (s.hi || "").trim(), mi = (s.mi || "").trim();
    const f = { y: s.sel.y, mo: s.sel.mo, d: s.sel.d, h: null, mm: null };
    if (/^\d{1,2}$/.test(hi) && +hi <= 23) {
        f.h = +hi;
        // anything but plain digits in the minute box = filter by hour only
        if (/^\d{1,2}$/.test(mi) && +mi <= 59) f.mm = +mi;
        [f.h, f.mm] = hpClampToday(f.h, f.mm);
    }
    if (s.target === "gallery") {
        galleryDateFilter = f;
        dateBtnState(s.btn, true);
        loadGallery(1);
    } else {
        historyDateFilter = f;
        dateBtnState(s.btn, true);
        renderHistory();
        reloadImgHist();
    }
    historyPickerClose();
}
function hpClear() {
    const s = hp;
    if (!s) return;
    if (s.target === "gallery") {
        galleryDateFilter = null;
        dateBtnState(s.btn, false);
        loadGallery(1);
    } else {
        historyDateFilter = null;
        dateBtnState(s.btn, false);
        renderHistory();
        reloadImgHist();
    }
    historyPickerClose();
}
function dateBtnState(btn, active) {
    if (btn) btn.style.borderColor = active ? "var(--accent-color)" : "";
}

async function loadTagsData(includeImageHistory = false) {
    const favSeqAtIssue = _favoriteSeq;
    try {
        // ponytail: independent reads — never serialize round trips
        let [hist, favs] = await Promise.all([
            fetch("/api/history").then(r => { if (!r.ok) throw new Error("history " + r.status); return r.json(); }),
            fetch("/api/favorites").then(r => { if (!r.ok) throw new Error("favorites " + r.status); return r.json(); })
        ]);
        if (!Array.isArray(hist) || !Array.isArray(favs)) throw new Error("bad tags payload");
        // refetch on tab open is only for staleness (favs toggled elsewhere) —
        // rebuild only the sections whose data actually changed, or the archive
        // replays its slide-in animation every time and looks like it reloaded
        const h = JSON.stringify(hist) !== JSON.stringify(historyTags);
        const f = JSON.stringify(favs) !== JSON.stringify(favoriteTags);
        if (h) historyTags = hist;
        if (f && favSeqAtIssue === _favoriteSeq) favoriteTags = favs; // toggle during GET owns favs
        if (h || f) renderHistory();
        if (f) renderFavorites();
        const histTab = document.getElementById("History");
        const histVisible = !!(histTab && displayOf(histTab) !== "none");
        if (includeImageHistory || histVisible) {
            // image history is paged (300 rows) — refresh page 0 only when
            // History is visible or explicitly requested
            await fetchImgHistPage(0);
            _imgHistLoaded = true;
            renderImageHistory();
        }
    } catch(e) { console.error("loadTagsData failed:", e); }
}

function isFavorite(site, tag) { return favoriteTags.some(x => x.site === site && x.tag === tag); }

function renderHistory() {
    let ui = document.getElementById("historyListUI");
    if(!ui) return;
    let currentScroll = ui.parentElement.scrollTop;
    populateHistSourceDropdown();
    // gallery-style query: underscores == spaces, split on spaces/commas,
    // every term must match (multi-tag AND across site/tag/rating);
    // date/time tokens in the query filter by searched_at instead
    const { terms, range } = historyQueryParts();
    const srcSel = getMultiSelectValues("histSourceDropdown");
    const ratSel = getMultiSelectValues("histRatingDropdown");
    const srcSet = srcSel && srcSel !== "__none__" ? srcSel.split(",") : null;
    const ratSet = ratSel && ratSel !== "__none__" ? ratSel.split(",") : null;
    let filtered = historyTags.filter(it => {
        if (srcSet && !srcSet.includes(String(it.site || "").toLowerCase())) return false;
        if (ratSet && !ratSet.includes(historyRatingCanon(it.site, it.rating))) return false;
        if (range) {
            const t = it.searched_at ? it.searched_at * 1000 : 0;
            if (t < range.from || t > range.to) return false;
        }
        if (!terms.length) return true;
        const hay = ((it.site || "") + " " + it.tag + " " + (it.rating || "")).toLowerCase().replace(/_/g, " ");
        return terms.every(t => hay.includes(t));
    });
    if (historySort === "oldest") filtered.reverse();
    const srcBtn = document.querySelector('[data-action="toggle-dropdown"][data-arg="histSourceDropdown"]');
    if (srcBtn) srcBtn.textContent = getMultiLabel("histSourceDropdown", "All Sources");
    const ratBtn = document.querySelector('[data-action="toggle-dropdown"][data-arg="histRatingDropdown"]');
    if (ratBtn) ratBtn.textContent = getMultiLabel("histRatingDropdown", "All Ratings");
    const list = historyExpanded ? filtered : filtered.slice(0, 10);
    const wrap = document.getElementById("historyExpandWrap");
    if (wrap) wrap.innerHTML = filtered.length > 10
        ? `<button class="action-btn" style="padding: 4px 10px; font-size: 12px; background: transparent; border: 1px solid var(--title-color); color: var(--title-color);" data-action="toggle-history-expanded">${historyExpanded ? "Show Less" : `Show All (${filtered.length})`}</button>`
        : "";
    let htmlStr = "";
    if (historyTags.length === 0) {
        htmlStr = "<p style='color: var(--text-color); opacity: 0.7; font-size: 13px;'>No search history yet.</p>";
    } else {
        if (list.length === 0) htmlStr += "<p style='color: var(--text-color); opacity: 0.7; font-size: 13px;'>No matches.</p>";
        list.forEach(item => {
            let isFav = isFavorite(item.site, item.tag);
            let heartBtn = heartIcon(isFav);
            let heartColor = isFav ? "#ff6b6b" : "var(--text-color)";
            let heartBg = isFav ? "rgba(255, 107, 107, 0.2)" : "transparent";
            const _lab = historyRatingLabel(item.site, item.rating);
            let ratingBadge = _lab ? `<span style="color: #2dd4bf; font-size: 11px; border: 1px solid rgba(45, 212, 191, 0.4); padding: 2px 5px; border-radius: 4px; margin-left: 10px;">${_lab}</span>` : "";
            let timeSpan = "";
            if (item.searched_at) {
                const d = new Date(item.searched_at * 1000);
                const when = d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) + " " + d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
                timeSpan = `<span class="hist-time" title="${when}" style="font-size: 11px; color: var(--text-color); margin-left: 10px; white-space: nowrap;">${when}</span>`;
            }
            htmlStr += `<div class="hist-item" data-ctx="tag-ctx" data-arg="${escapeHtml(item.tag)}" data-arg2="${escapeHtml(item.site)}" data-sel-tag="${escapeHtml(item.tag)}" data-sel-site="${escapeHtml(item.site || '')}" style="display: flex; justify-content: space-between; align-items: center; background: var(--input-bg); padding: 8px 12px; border-radius: 6px; border: 1px solid var(--border-color);"><div><span style="color: var(--accent-color); font-size: 11px; text-transform: uppercase; border: 1px solid var(--accent-color); padding: 2px 5px; border-radius: 4px; margin-right: 10px;">${escapeHtml(siteLabel(item.site))}</span><span class="hist-tag" style="font-size: 14px; color: var(--text-color);">${escapeHtml(displayTagList(item.tag.replace(/^[a-z_]+:/i, "").replace(/\s*-ai[-_ ](?:generated|created)\b/gi, "").replace(/\s{2,}/g, " ").trim(), item.site))}</span>${ratingBadge}${timeSpan}</div><div class="hist-actions" style="display: flex; gap: 8px;"><button class="action-btn" style="padding: 4px 8px; font-size: 12px; background: transparent; border: 1px solid var(--border-color); color: var(--text-color);" data-action="queue-history" data-arg="${escapeHtml(item.site)}" data-arg2="${escapeHtml(item.tag)}" data-arg3="${escapeHtml(item.rating || '')}" data-arg4="${item.exclude_ai ? "true" : "false"}" data-arg5="${escapeHtml((item.filters && Object.keys(item.filters).length) ? JSON.stringify(item.filters) : '')}"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" d="M23.987 12a2.411 2.411 0 0 0 -0.814 -1.8L11.994 0.361a1.44 1.44 0 0 0 -1.9 2.162l8.637 7.6a0.25 0.25 0 0 1 -0.165 0.437H1.452a1.44 1.44 0 0 0 0 2.88h17.111a0.251 0.251 0 0 1 0.165 0.438l-8.637 7.6a1.44 1.44 0 1 0 1.9 2.161L23.172 13.8a2.409 2.409 0 0 0 0.815 -1.8Z"/></svg></button><button class="action-btn" style="padding: 4px 8px; font-size: 12px; background: ${heartBg}; border: 1px solid ${heartColor}; color: ${heartColor};" data-action="toggle-favorite" data-arg="${escapeHtml(item.site)}" data-arg2="${escapeHtml(item.tag)}">${heartBtn}</button><button class="action-btn stop-btn" style="padding: 4px 8px; font-size: 12px; display: inline-flex; align-items: center; justify-content: center;" data-action="remove-history" data-arg="${escapeHtml(item.site)}" data-arg2="${escapeHtml(item.tag)}" data-arg3="${escapeHtml(item.rating || '')}"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path stroke="currentColor" stroke-width="2.5" stroke-linecap="round" d="M6 6l12 12M18 6L6 18"/></svg></button></div></div>`;
        });
    }
    const _fs = _focusSnapshot(ui);
    ui.innerHTML = htmlStr;
    _focusRestore(ui, _fs);
    jumpScroll(ui.parentElement, currentScroll);
}

function renderFavorites() {
    let ui = document.getElementById("favoritesListUI");
    if(!ui) return;
    if (favoriteTags.length === 0) {
        ui.innerHTML = "<p style='color: var(--text-color); opacity: 0.7; font-size: 12px;'>Click the heart icon in the History tab to add favorites.</p>";
        return;
    }
    const _fs = _focusSnapshot(ui);
    // array + one innerHTML: `ui.innerHTML +=` in a loop re-parses the whole list per item
    ui.innerHTML = favoriteTags.map(item =>
        `<div data-sel-tag="${escapeHtml(item.tag)}" data-sel-site="${escapeHtml(item.site)}" style="background: var(--tab-active-bg); border: 1px solid var(--title-color); padding: 5px 10px; border-radius: 20px; font-size: 13px; display: flex; align-items: center; gap: 5px; transition: 0.2s;"><span data-action="jump-site" data-arg="${escapeHtml(item.site)}" data-arg2="${escapeHtml(item.tag)}" style="cursor: pointer; display: flex; align-items: center; gap: 5px; flex: 1; color: var(--text-color);"><span>${heartIcon(true)}</span><span style="color: var(--title-color); font-weight: bold; font-size: 10px; text-transform: uppercase;">[${escapeHtml(siteLabel(item.site))}]</span><span>${escapeHtml(cleanTagDisplay(item.tag.replace(/\s*-ai[-_ ](?:generated|created)\b/gi, "").replace(/\s{2,}/g, " ").trim()))}</span></span><button data-stop="1" data-action="toggle-favorite" data-arg="${escapeHtml(item.site)}" data-arg2="${escapeHtml(item.tag)}" style="background: transparent; border: none; color: #ff6b6b; cursor: pointer; font-size: 12px; padding: 0 0 0 5px; line-height: 1;">${ICON_X}</button></div>`
    ).join("");
    _focusRestore(ui, _fs);
}

let _favoriteSeq = 0;
const _queueFavoriteSave = _promiseChain();
async function toggleFavorite(site, tag) {
    const seq = ++_favoriteSeq;
    const prevFavorites = favoriteTags.slice();
    let action = isFavorite(site, tag) ? "remove" : "add";
    if (action === "add") { favoriteTags.push({ site, tag }); } else { favoriteTags = favoriteTags.filter(x => !(x.site === site && x.tag === tag)); }
    renderHistory();
    renderFavorites();
    try {
        // serialized: concurrent add/remove POSTs could land reversed
        let data = await _queueFavoriteSave(async () => {
            let resp = await fetch("/api/favorites", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ site: site, tag: tag, action: action }) });
            let d = await resp.json();
            if (!resp.ok || !Array.isArray(d.favorites)) throw new Error("favorites save failed");
            return d;
        });
        if (seq !== _favoriteSeq) return; // a newer toggle owns the state
        favoriteTags = data.favorites;
        renderHistory();
        renderFavorites();
    } catch(e) { if (seq === _favoriteSeq) { favoriteTags = prevFavorites; renderHistory(); renderFavorites(); } console.error("favorites save failed:", e); }
}

async function removeFromHistory(site, tag, rating) { await fetch("/api/history/remove", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ site: site, tag: tag, rating: rating || "" }) }); await loadTagsData(); }
async function clearHistory() { if(await customConfirm("Are you sure you want to delete all search history?", "Delete")) { await fetch("/api/history/clear", { method: "POST" }); await loadTagsData(); } }

function jumpToSite(site, tag, rating, excludeAI, filters) {
    // leaving the grid for a worker tab: the viewer must not stay on top
    closeGalleryViewer();
    let f = {};
    try { f = JSON.parse(filters || "{}") || {}; } catch (e) {}
    // the "videos" format appends " video" to the stored tag — put it back in the dropdown
    let histFmt = null;
    if (Array.isArray(f.exclusions)) {
        const v = f.exclusions.includes("-video"), i = f.exclusions.includes("-image");
        if (v && !i) histFmt = "images"; else if (v && i) histFmt = "gifs"; else if (i && !v) histFmt = "videos"; else histFmt = "all";
        if (histFmt === "videos") tag = String(tag || "").replace(/\s+video\b/i, "").trim();
    }
    // a typed-but-uncommitted tag (and its raw stash / subtag marks) from
    // the tab's previous state must not merge into the history job when
    // queueHistoryEntry's pending-add runs
    const _chipSites = ["zero", "dan", "rule34", "gelbooru", "eshuushuu", "gsbooru", "kona", "nekosia", "safe", "sankaku", "yande", "anime_dl"];
    if (_chipSites.includes(site)) {
        const _in = document.getElementById((siteMap[site] || {}).input || "");
        if (_in) { _in.value = ""; delete _in.dataset.raw; }
        const _subs = { zero: zerochanSubTags, anime_dl: animeDlSubTags, dan: danSubTags,
            gelbooru: gelbooruChips.subTags, eshuushuu: eshuushuuChips.subTags,
            gsbooru: gsbooruChips.subTags, kona: konaChips.subTags,
            nekosia: nekosiaChips.subTags, safe: safeChips.subTags,
            sankaku: sankakuChips.subTags, yande: yandeChips.subTags }[site];
        if (_subs) _subs.clear();
    }
    // ponytail: pill-based tabs take separate tags, not one joined string
    if (site === "zero") {
        currentZerochanTags = String(tag || "").split(",").map(t => t.trim()).filter(Boolean);
        renderZerochanTags();
    } else if (site === "dan") {
        currentDanTags = String(tag || "").split(/\s+/).filter(Boolean);
        renderDanTags();
    } else if (site === "rule34") {
        currentRule34Tags = String(tag || "").split(/\s+/).filter(Boolean);
        renderRule34Tags();
        const exAI34 = document.getElementById('rule34-exclude-ai');
        if (exAI34) exAI34.checked = excludeAI === true;
    } else if (site === "gelbooru") {
        // the saved tag carries the AI exclusion — map it to the checkbox, never a pill
        const hadAI = /\s*-ai[_ ]generated\b/i.test(tag || "");
        gelbooruChips.tags = String(tag || "").replace(/\s*-ai[_ ]generated\b/gi, "").trim().split(/\s+/).filter(Boolean);
        gelbooruChips.render();
        const gelNoAI = document.getElementById('gelNoAI');
        if (gelNoAI) gelNoAI.checked = hadAI;
    } else if (site === "eshuushuu") {
        // e-shuushuu tags contain spaces ("fire keeper") — comma only, like zero
        eshuushuuChips.tags = String(tag || "").split(",").map(t => t.trim()).filter(Boolean);
        eshuushuuChips.render();
        const eshuUser = document.getElementById('eshuushuuUser');
        if (eshuUser) eshuUser.value = "";
    } else if (site === "gsbooru") {
        gsbooruChips.tags = String(tag || "").split(/\s+/).filter(Boolean);
        gsbooruChips.render();
    } else if (site === "kona") {
        konaChips.tags = String(tag || "").split(/\s+/).filter(Boolean);
        konaChips.render();
    } else if (site === "nekosia") {
        nekosiaChips.tags = String(tag || "").split(/\s+/).filter(Boolean);
        nekosiaChips.render();
    } else if (site === "safe") {
        safeChips.tags = String(tag || "").split(/\s+/).filter(Boolean);
        safeChips.render();
    } else if (site === "sankaku") {
        // the saved tag carries the AI exclusion — map it to the checkbox, never a pill
        const sankHadAI = /\s*-ai-created\b/i.test(tag || "");
        sankakuChips.tags = String(tag || "").replace(/\s*-ai-created\b/gi, "").trim().split(/\s+/).filter(Boolean);
        sankakuChips.render();
        const sankNoAI = document.getElementById('sankakuExcludeAi');
        if (sankNoAI) sankNoAI.checked = sankHadAI;
    } else if (site === "yande") {
        yandeChips.tags = String(tag || "").split(/\s+/).filter(Boolean);
        yandeChips.render();
    } else if (site === "anime_dl") {
        currentAnimeDlTags = String(tag || "").split("&&").map(t => t.trim()).filter(Boolean);
        renderAnimeDlTags();
    } else if (site === "pixiv") {
        // history stores "mode:value" — restore the mode dropdown instead of
        // typing the prefix into the search box (search:artworks:123 ...)
        const input = document.getElementById("pixivTag");
        const modeSel = document.getElementById("pixivMode");
        const m = String(tag || "").match(/^(search|artworks|bookmark|ranking):(.*)$/);
        if (m && modeSel) {
            if (m[1] === "ranking") {
                if (m[2]) setSelectValue(document.getElementById("pixivRankingMode"), m[2]);
                if (input) input.value = "";
            } else if (input) {
                input.value = m[2];
            }
            // dispatches change → updatePixivMode(), label stays truthful
            setSelectValue(modeSel, m[1]);
        } else if (input) {
            input.value = tag || "";
        }
        const pixExAI = document.getElementById('pixiv-exclude-ai');
        if (pixExAI) pixExAI.checked = excludeAI === true;
    } else if (site === "nekosapi") {
        // legacy history entries were free text ("catgirl yuri" / "catgirl, yuri")
        currentNekosapiTags = String(tag || "").split(/[\s,]+/).filter(Boolean);
        syncNekosapiTags();
    } else if (site === "neko") {
        // history stores the space-joined categories, not the format — derive the
        // format first (switching it rebuilds the menu), then re-check exactly those
        const cats = String(tag || "").trim().split(/[\s,]+/).filter(Boolean);
        const isGif = c => (nekoEndpoints[c] || (nekoGifs.includes(c) ? "gif" : "png")) === "gif";
        if (cats.length) {
            setSelectValue(document.getElementById("nekoFormat"), isGif(cats[0]) ? "GIFs" : "Images");
            const menu = document.getElementById("nekoCatDropdown");
            if (menu) {
                menu.querySelectorAll('input[type="checkbox"]').forEach(c => {
                    c.checked = c.value !== '' && cats.includes(c.value);
                });
                onNekoCatChange();
            }
        }
    }
    else if (site === "nekos_life") {
        // history tag is the category; restore it (and the format bucket
        // that contains it) instead of queueing the tab's current pick
        const cat = String(tag || "").trim();
        const catSel = document.getElementById("nekosLifeCat");
        const fmtSel = document.getElementById("nekosLifeFormat");
        if (cat && catSel && fmtSel) {
            const all = catSel.dataset.all ? JSON.parse(catSel.dataset.all)
                : [...catSel.options].map(o => ({ v: o.value, g: (o.parentNode && o.parentNode.label) || "" }));
            const found = all.find(o => o.v === cat);
            if (found) {
                setSelectValue(fmtSel, { "GIF Only": "gif", "Static Only": "image" }[found.g] || "both");
                updateNekosLifeFormat();
                setSelectValue(catSel, cat);
            }
        }
    }
    let mapping = siteMap[site] || { tab: "Safe", input: "safeTag" };
    // ponytail: match the button's open-tab data-arg, not its label —
    // labels like "e-shuushuu" never contain the key "eshuushuu"
    let btn = Array.from(document.querySelectorAll('.tab-btn')).find(el => el.dataset.arg === mapping.tab);
    if(btn) openTab(mapping.tab, btn);
    if(mapping.input && site !== "zero" && site !== "rule34" && site !== "anime_dl" && site !== "dan" && site !== "gelbooru" && site !== "eshuushuu" && site !== "gsbooru" && site !== "kona" && site !== "nekosia" && site !== "safe" && site !== "sankaku" && site !== "yande" && site !== "pixiv") { let inputEl = document.getElementById(mapping.input); if(inputEl) inputEl.value = tag; }
    // filters reset to defaults when the entry carries none — a legacy
    // no-filter entry must not inherit the tab's stale format/exclusions
    if (site === "sankaku") { const el = document.getElementById("sankakuHideBooks"); if (el) el.checked = !!f.hide_pools; }
    if (site === "rule34") {
        setSelectValue(document.getElementById("rule34Method"), f.method || "and");
        setSelectValue(document.getElementById("rule34SortType"), f.sort_type || "id");
        setSelectValue(document.getElementById("rule34SortOrder"), f.sort_order || "desc");
    }
    const fmtSelId = { rule34: "rule34Format", gelbooru: "gelFormat", dan: "danFormat", kona: "konaFormat" }[site];
    if (fmtSelId) setSelectValue(document.getElementById(fmtSelId), histFmt || "images");
    const exChecks = { rule34: [["exGif", "-gif"], ["exComic", "-comic"], ["ex3D", "-3d"]], dan: [["danExGif", "-gif"]], kona: [["konaExGif", "-gif"]] }[site];
    if (exChecks) {
        const ex = Array.isArray(f.exclusions) ? f.exclusions : [];
        exChecks.forEach(([id, flag]) => { const el = document.getElementById(id); if (el) el.checked = ex.includes(flag); });
    }
    // always write the rating, even when the history entry has none:
    // otherwise the tab's stale filter silently rides along on the queued
    // job. Empty = All Ratings (nekosia's select defaults to Safe).
    const rsId = RATING_INPUT_BY_WORKER[site];
    if (rsId) {
        const rsEl = document.getElementById(rsId);
        if (rsEl) setSelectValue(rsEl, rating || (site === "nekosia" ? "safe" : ""));
    }
}

// arrow button: fill the worker's tab state, then enqueue it — the same as
// typing the tag there and pressing "Add to queue", never just the tag box
function queueHistoryEntry(site, tag, rating, excludeAI, filters) {
    jumpToSite(site, tag, rating, excludeAI, filters);
    addWorkerToQueue(site);
}

// یک هلپر حرفه‌ای برای درست کردن آدرس‌های عکس بدون قاطی کردن Flask
function getSafeThumbUrl(filepath, filename) {
    if (filepath) {
        let parts = filepath.replace(/\\/g, '/').split('/');
        return withBase('/api/gallery/thumb/' + parts.map(encodeURIComponent).join('/'));
    }
    return withBase('/api/thumb_by_name/' + encodeURIComponent(filename || ""));
}

// تابع جدید هیستوری که دقیقاً کپی عکسی هست که دادی
let imageHistoryVisible = 30;
let imgHistFiltered = [];
// ponytail: 22k history rows = 14MB + ~2s of server/parse per tab open —
// the archive shows 30 rows at a time, so fetch it from the server in pages
// (search + date filter run server-side; X-Total-Count bounds paging)
const IMG_HIST_PAGE = 300;
let imgHistTotal = Infinity;
let imgHistParams = new URLSearchParams();
let imgHistLoading = false;
let imgHistInflight = null;
function imgHistQueryParams() {
    const { terms, range } = historyQueryParts();
    const p = new URLSearchParams();
    if (terms.length) p.set("q", terms.join(" "));
    if (range) { p.set("from_ts", String(range.from / 1000)); p.set("to_ts", String(range.to / 1000)); }
    return p;
}
function imgHistHasMore() { return imageHistory.length < imgHistTotal; }
let imgHistInflightParams = null;
async function fetchImgHistPage(offset) {
    // join same-query in-flight pages; a different query must NOT adopt the
    // stale rows — wait for the old request, then run the fresh one (an
    // instant return let renderImageHistory re-trigger itself in a loop)
    while (imgHistLoading && imgHistInflight) {
        if (imgHistInflightParams === imgHistParams) return imgHistInflight;
        await imgHistInflight;
    }
    // offset>0 callers mean "the next unfetched row": the wait may have
    // loaded rows, so re-anchor to the list's current end (no dupes/gaps)
    if (offset > 0) offset = imageHistory.length;
    imgHistLoading = true;
    imgHistInflightParams = imgHistParams;
    imgHistInflight = _fetchImgHistPage(offset);
    try { await imgHistInflight; }
    finally { imgHistLoading = false; imgHistInflight = null; imgHistInflightParams = null; }
}
async function _fetchImgHistPage(offset) {
    try {
        const p = new URLSearchParams(imgHistParams);
        p.set("limit", IMG_HIST_PAGE);
        p.set("offset", offset);
        const r = await fetch("/api/image_history?" + p.toString());
        const h = r.headers.get("X-Total-Count");
        imgHistTotal = h === null ? Infinity : (+h || 0);
        const rows = await r.json();
        if (Array.isArray(rows)) imageHistory = offset === 0 ? rows : imageHistory.concat(rows);
    } catch (e) { console.error("image history page failed:", e); imgHistTotal = Math.min(imgHistTotal, imageHistory.length); }
}
async function reloadImgHist() {
    imageHistoryVisible = 30;
    imgHistParams = imgHistQueryParams();
    await fetchImgHistPage(0);
    renderImageHistory();
}
function filteredImageHistory() {
    // server-side now: imgHistParams carried q/from_ts/to_ts on the page
    // fetch, so the loaded rows are already the filtered set
    return imageHistory;
}
function appendHistoryRows(n) {
    const ui = document.getElementById("imageHistoryUI");
    if (!ui) return;
    const next = imgHistFiltered.slice(imageHistoryVisible, imageHistoryVisible + n);
    if (!next.length) return;
    imageHistoryVisible += next.length;
    ui.insertAdjacentHTML("beforeend", next.map(historyRowHtml).join(""));
    markHistRowsAnimated(next);
}

function historyRowHtml(img) {
    let tagsStr = renderCategorizedTags(img.tags || {}, true, img);

    let ratingHtml = "";
    let histRating = "";
    let allTags = [];
    let tagsDict = normalizeTags(img.tags || {});
    TAG_CATEGORIES.forEach(c => { if (tagsDict[c]) allTags.push(...tagsDict[c]); });
    let pLow = ((img.filepath || img.filename) + " " + allTags.join(' ')).toLowerCase();
    let siteLower = (img.site || "").toLowerCase();
    const _cr = classifyRating(pLow, siteLower);
    if (_cr) {
        ratingHtml = `<span style="background:${_cr.bg}; color:${_cr.fg}; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: bold;">${_cr.label}</span>`;
        histRating = _cr.rating;
    }

    let thumbUrl = getSafeThumbUrl(img.filepath, img.filename);
    let safeFn = escapeHtml(img.filename || "");
    let fallbackSrc = `data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='100' height='100'><rect width='100' height='100' fill='%231a1c29' rx='8'/><g transform='translate(31,31) scale(2.714)'><path fill='%23888888' fill-rule='evenodd' clip-rule='evenodd' d='M3.05245 2.51408C4.03771 1.6911 5.49493 1.25 7.00004 1.25c1.5051 0 2.96232 0.4411 3.94756 1.26408 1.0842 0.9056 1.706 2.44224 1.7926 4.09343 0.0866 1.6505 -0.3692 3.29207 -1.2845 4.36679 -0.98 1.1509 -2.67952 1.7757 -4.45566 1.7757 -1.77614 0 -3.47564 -0.6248 -4.45569 -1.7757 -0.91524 -1.07472 -1.37107 -2.71629 -1.28451 -4.36679 0.08659 -1.65119 0.70844 -3.18783 1.79261 -4.09343Zm8.69655 -0.95935C10.4845 0.498503 8.71831 0 7.00004 0 5.28177 0 3.51561 0.498503 2.25111 1.55473 0.823564 2.74715 0.11037 4.65779 0.0115513 6.54204 -0.0873029 8.42697 0.42108 10.409 1.59266 11.7848 2.87827 13.2945 4.97748 14 7.00004 14s4.12176 -0.7055 5.40736 -2.2152c1.1716 -1.3758 1.68 -3.35783 1.5811 -5.24276 -0.0988 -1.88425 -0.812 -3.79489 -2.2395 -4.98731ZM7.87691 3.7829c0 -0.34518 -0.27982 -0.625 -0.625 -0.625 -0.34517 0 -0.625 0.27982 -0.625 0.625v0.31657c0 0.34518 0.27983 0.625 0.625 0.625 0.34518 0 0.625 -0.27982 0.625 -0.625V3.7829ZM5.14498 6.01923c0 -0.34518 0.27982 -0.625 0.625 -0.625h0.48689c0.88685 0 1.60579 0.71894 1.60577 1.6058v1.88259c0.33235 0.03652 0.66758 0.10241 1.01035 0.19769 0.33257 0.09243 0.52723 0.43697 0.4348 0.76954 -0.09244 0.33255 -0.43698 0.52725 -0.76955 0.43485 -0.89263 -0.2482 -1.69361 -0.2482 -2.58624 0 -0.33257 0.0924 -0.67711 -0.1023 -0.76954 -0.43485 -0.09244 -0.33257 0.10223 -0.67711 0.4348 -0.76954 0.33762 -0.09384 0.66793 -0.15919 0.99538 -0.19603V7.00003c0.00001 -0.19649 -0.15928 -0.3558 -0.35577 -0.3558h-0.48689c-0.34518 0 -0.625 -0.27983 -0.625 -0.625Z'/></g></svg>`;
    let safeFp = (img.filepath || "").replace(/\\/g, '/').split('/').map(encodeURIComponent).join('/').replace(/'/g, "%27");
    let siteBadge = `<span style="background: #ff9ff3; color: #000; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: bold; text-transform: uppercase;">${escapeHtml(siteLabel(img.site))}</span>`;
    let artistName = (img.tags?.artist || [])[0] || "";
    let artistHtml = artistName ? `<span data-action="search-tag" data-ctx="tag-ctx" data-arg="${escapeHtml(artistName)}" data-arg2="${escapeHtml(img.site || "")}" style="background:rgba(255,140,0,0.15); color:#e67e00; padding: 4px 10px; border-radius: 20px; font-size: 12px; font-weight: bold; cursor: pointer; border: 1px solid rgba(255,140,0,0.4);">${escapeHtml(cleanTagDisplay(artistName))}</span>` : "";

    const hExt = (img.filename || '').split('.').pop().toLowerCase();
    const hHoverKind = ['mp4', 'webm', 'mov', 'avi', 'mkv'].includes(hExt) ? 'video' : (hExt === 'gif' ? 'gif' : '');
    const hHoverSrc = hHoverKind === 'video' ? previewImageUrl(safeFp, img.filename) : fullImageUrl(safeFp, img.filename);
    const hHoverAttr = hHoverKind ? ` data-hover="${hHoverKind}" data-hover-src="${hHoverSrc}" data-thumb="${thumbUrl}"` : '';
    return `
    <div class="image-card-log${ratingBlurred(histRating) ? ' is-nsfw' : ''}${_histAnimated.has(histRowKey(img)) ? ' no-anim' : ''}" data-history-id="${Number(img.history_id) || 0}" data-rating="${histRating}" style="position: relative; align-items: stretch; ">
    <button data-action="remove-image-history" data-arg="${Number(img.history_id) || 0}" class="img-card-btn" title="Delete from History" style="position: absolute; top: 10px; right: 10px; background: rgba(255,107,107,0.2); border: 1px solid #ff6b6b; color: #ff6b6b; border-radius: 50%; width: 24px; height: 24px; display:flex; align-items:center; justify-content:center; cursor: pointer; z-index: 5; font-size: 14px; font-weight: bold; transition: 0.2s; line-height: 1;">×</button>
    <button data-action="toggle-image-history-fav" data-arg="${escapeHtml(img.filepath || "")}" class="img-card-btn" title="Favourite" style="position: absolute; top: 10px; right: 42px; background: rgba(0,0,0,0.55); border: 1px solid rgba(255,64,128,0.5); color: #ff4080; border-radius: 50%; width: 24px; height: 24px; display:flex; align-items:center; justify-content:center; cursor: pointer; z-index: 5; font-size: 14px; transition: 0.2s; line-height: 1;">${heartIcon(img.favourite)}</button>
    <div class="img-card-left"${hHoverAttr} style="width: 100px; display: flex; flex-direction: column; gap: 6px;">
    <img src="${thumbUrl}" loading="lazy" decoding="async" data-fb="${fallbackSrc}" data-ofi="${safeFp}" data-img="fb" data-ctx="history-image-ctx" data-action="open-full" data-arg="${safeFp}" data-arg2="${safeFn}" style="width: 100px; height: 100px; object-fit: cover; border-radius: 8px; cursor: pointer;">${hHoverKind === 'video' ? '<span class="gallery-card-play"></span>' : ''}
    </div>
    <div class="img-card-right" style="justify-content: flex-start; gap: 8px; flex: 1; padding-right: 25px;">
    <div class="img-card-title" style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; font-size: 14px; color: var(--text-color); font-weight: bold; padding: 2px; opacity:1;">${artistHtml} ${siteBadge} ${ratingHtml}</div>
    <div class="hist-tags" style="display:flex; flex-wrap:wrap; gap:6px; max-height: 62px; overflow-y:auto; padding: 3px 4px 3px 2px; align-content:flex-start;">
    ${tagsStr}
    </div>
    </div>
    </div>`;
}

function renderImageHistory() {
    let ui = document.getElementById("imageHistoryUI");
    if(!ui) return;
    let scroller = ui.parentElement;
    // ponytail: infinite scroll — load more as the user nears the bottom
    if (scroller && !scroller.dataset.histScroll) {
        scroller.dataset.histScroll = "1";
        scroller.addEventListener("scroll", () => {
            if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 400) {
                if (imageHistoryVisible >= imgHistFiltered.length) {
                    if (imgHistHasMore()) fetchImgHistPage(imageHistory.length).then(() => { imgHistFiltered = filteredImageHistory(); appendHistoryRows(IMG_HIST_PAGE); });
                    return;
                }
                appendHistoryRows(30);
            }
        });
    }
    let currentScroll = scroller ? scroller.scrollTop : 0;
    imgHistFiltered = filteredImageHistory();
    // rows rendered while the tab is hidden would all play slide-in the moment
    // it first shows — thirty blur rasters in one frame = the multi-second
    // stall. Bake no-anim in now (the class is markup, marking after the
    // innerHTML below is too late)
    if (ui.offsetParent === null) imgHistFiltered.slice(0, imageHistoryVisible).forEach(img => _histAnimated.add(histRowKey(img)));
    let htmlStr = "";
    if (imageHistory.length === 0) {
        htmlStr = "<p style='color: var(--text-color); opacity: 0.7; font-size: 13px;'>No images downloaded yet.</p>";
    } else if (imgHistFiltered.length === 0) {
        htmlStr = "<p style='color: var(--text-color); opacity: 0.7; font-size: 13px;'>No matches.</p>";
    } else {
        // ponytail: render in pages — full DOM + 100 thumb requests froze the tab
        imgHistFiltered.slice(0, imageHistoryVisible).forEach(img => { htmlStr += historyRowHtml(img); });
    }
    const _fs = _focusSnapshot(ui);
    ui.innerHTML = htmlStr;
    _focusRestore(ui, _fs);
    if (imgHistFiltered.length) markHistRowsAnimated(imgHistFiltered.slice(0, imageHistoryVisible));
    if (scroller) jumpScroll(scroller, currentScroll);
    // if the rendered list still doesn't fill the view, keep loading —
    // ponytail: never while hidden (clientHeight 0), or the startup render
    // walks the whole history; the scroll listener pages from there.
    // append, don't rebuild: a full innerHTML wipe re-animates every row above
    // and leaves stale thumb paints on screen until the next forced repaint
    while (imageHistoryVisible < imgHistFiltered.length && scroller && scroller.clientHeight > 0 && scroller.scrollHeight <= scroller.clientHeight + 400) {
        appendHistoryRows(30);
    }
    // local rows exhausted and the viewport still isn't full: pull the next
    // server page, then re-render to append it
    if (!imgHistLoading && imageHistory.length > 0 && imgHistHasMore() && scroller && scroller.clientHeight > 0 && scroller.scrollHeight <= scroller.clientHeight + 400) {
        const before = imageHistory.length;
        fetchImgHistPage(before).then(() => { if (imageHistory.length > before) renderImageHistory(); });
    }
}

async function removeImageHistory(historyId) {
    if (!historyId) return;
    const resp = await fetch("/api/image_history/remove", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ history_id: Number(historyId) })
    });
    if (resp.ok) await loadTagsData();
}
async function toggleImageHistoryFav(filepath, btn) {
    try {
        let resp = await fetch("/api/gallery/favourite_by_name", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ filepath: filepath })
        });
        let data = await resp.json();
        if (data.success) {
            if (btn) btn.innerHTML = heartIcon(data.favourite);
            const h = imageHistory.find(i => i.filepath === filepath);
            if (h) h.favourite = data.favourite;
        }
    } catch(e) { console.error("image-history favourite save failed:", e); }
}
async function clearImageHistory() { if(await customConfirm("Delete all image tag history?", "Delete")) { await fetch("/api/image_history/clear", { method: "POST" }); await loadTagsData(); } }

// --- Gallery Engine ---
let galleryState = { images: [], total: 0, page: 1, total_pages: 1, per_page: 24 };
let currentGalleryPage = 1;
let galleryFavFilter = false;
let gallerySelectMode = false;
const gallerySelected = new Map(); // id -> filepath snapshot (survives search/filter re-renders)
let _dragPaint = false;
let _dragSelect = true;
let _dragSuppressClick = false;
let _paintPending = false, _paintCard = null, _paintPt = [0, 0];
// blur settings persist server-side in ui_config.json — localStorage dies with the app session
let galleryBlurNsfw = storeGet('gallery_blur_nsfw') !== 'false';
if (document.body) document.body.classList.toggle("blur-nsfw", galleryBlurNsfw);
async function persistUiConfig() {
    try {
        await saveUiConfigPatch({gallery_blur_nsfw: uiConfig.gallery_blur_nsfw, blur_ratings: uiConfig.blur_ratings});
        return true;
    } catch (_) {
        showToast('Could not save display preferences. Try again.', {warn:true});
        return false;
    }
}
function toggleGalleryBlur() {
    galleryBlurNsfw = !galleryBlurNsfw;
    uiConfig.gallery_blur_nsfw = galleryBlurNsfw ? 'true' : 'false';
    persistUiConfig();
    const btn = document.getElementById("galleryBlurBtn");
    if (btn) {
        btn.classList.toggle("active", galleryBlurNsfw);
        btn.setAttribute("aria-pressed", String(galleryBlurNsfw));
    }
    document.body.classList.toggle("blur-nsfw", galleryBlurNsfw);
    if (galleryBlurNsfw) {
        const viewer = document.getElementById("galleryViewer");
        if (viewer) viewer.classList.remove("viewer-unblurred");
        // cards rendered before the config loaded may carry stale marks;
        // re-render so the toggle always has visible effect
        if (typeof galleryState !== "undefined" && galleryState.images && galleryState.images.length) renderGallery();
        if (typeof refreshViewerBlur === "function") refreshViewerBlur();
    }
}
// which ratings get blurred — picked in Settings; default = old explicit+questionable behavior
function getBlurRatings() {
    const v = uiConfig.blur_ratings !== undefined ? uiConfig.blur_ratings : storeGet('blur_ratings');
    // accept every shape a config may carry (array, comma- or space-joined,
    // mixed case, legacy single-letter codes g/s/q/e — the server
    // validator accepts those, so ignoring them here silently replaced
    // the user's choice with the default pair); an empty/invalid value
    // must not silently kill blur while the toggle is on — fall back to
    // the default pair instead, and any unknown token adds the default
    // pair back (fail closed: blur more, never less)
    const codes = { g: 'safe', s: 'sensitive', q: 'questionable', e: 'explicit' };
    const parts = (Array.isArray(v) ? v.join(' ') : String(v == null ? '' : v))
        .toLowerCase().split(/[\s,]+/).filter(Boolean);
    const known = [...new Set(parts.map(p => codes[p] || p)
        .filter(p => ['safe', 'sensitive', 'questionable', 'explicit'].includes(p)))];
    const hasUnknown = parts.some(p => !codes[p]
        && !['safe', 'sensitive', 'questionable', 'explicit'].includes(p));
    if (!known.length) return ['questionable', 'explicit'];
    return hasUnknown ? [...new Set([...known, 'questionable', 'explicit'])] : known;
}
function ratingBlurred(canon) {
    return ['safe', 'sensitive', 'questionable', 'explicit'].includes(canon) && getBlurRatings().includes(canon);
}
function applyBlurMarks() {
    document.querySelectorAll('.image-card-log[data-rating]').forEach(c => c.classList.toggle('is-nsfw', ratingBlurred(c.dataset.rating)));
}
async function saveBlurRatings() {
    const on = [...document.querySelectorAll('.blur-rating-box:checked')].map(cb => cb.value);
    uiConfig.blur_ratings = on.join(' ');
    if (!await persistUiConfig()) return "Could not save blur settings.";
    applyBlurMarks();
    renderGallery();
    renderHistory();
    renderImageHistory();
    refreshViewerBlur();
    return "Saved!";
}
// re-apply everything once the server config has loaded
async function syncBlurSettings() {
    const gv = uiConfig.gallery_blur_nsfw !== undefined ? uiConfig.gallery_blur_nsfw : storeGet('gallery_blur_nsfw');
    galleryBlurNsfw = gv !== 'false' && gv !== false;
    document.body.classList.toggle("blur-nsfw", galleryBlurNsfw);
    const btn = document.getElementById("galleryBlurBtn");
    if (btn) {
        btn.classList.toggle("active", galleryBlurNsfw);
        btn.setAttribute("aria-pressed", String(galleryBlurNsfw));
    }
    document.querySelectorAll('.blur-rating-box').forEach(cb => { cb.checked = getBlurRatings().includes(cb.value); });
    applyBlurMarks();
    // gallery cards/viewer rendered before the config arrived used default
    // marks; re-apply the loaded ratings to them too, not just log cards
    if (typeof galleryState !== "undefined" && galleryState.images && galleryState.images.length) renderGallery();
    if (typeof refreshViewerBlur === "function") refreshViewerBlur();
}
document.querySelectorAll('.blur-rating-box').forEach(cb => { cb.checked = getBlurRatings().includes(cb.value); });

// worst-wins ladder: a source may only ever *raise* the rating, never lower it
const RATING_RANK = { safe: 0, sensitive: 1, questionable: 2, explicit: 3 };
// the folder the downloader wrote is the real rating, so it is read as whole
// path segments (mirrors matches_any_rating on the server)
const RATING_SEGS = {
    explicit: ['nsfw', 'explicit'],
    sensitive: ['sensitive', 'suggestive'],
    questionable: ['questionable'],
    safe: ['safe', 'general'],
};
// tags are only a fallback and are matched whole. Substring matching here is
// what left a Questionable image unblurred: `sexually_suggestive` contains
// "suggestive", so it sniffed as sensitive and left the blur list entirely.
const RATING_TAGS = {
    explicit: ['nsfw', 'explicit', 'rating:e', 'r18', 'r18g'],
    sensitive: ['rating:sensitive', 'rating:s', 'suggestive'],
    questionable: ['rating:questionable', 'rating:q', 'borderline', 'moderate'],
    safe: ['rating:safe', 'rating:g', 'rating:general'],
};

function getGalleryImageRating(img) {
    if (!img) return "safe";
    // stored per-image rating wins outright — a mixed Safe_Sensitive_Questionable
    // folder name would otherwise sniff as questionable for every file in it
    const stored = (img.rating || "").toLowerCase();
    if (RATING_RANK[stored] !== undefined) return stored;
    const siteLower = (img.site || "").toLowerCase();
    if (siteLower === "rule34") return "explicit";
    const fpl = (img.filepath || img.filename || "").toLowerCase();
    const segs = new Set(fpl.split(/[\\/]+/).map(s => s.trim()).filter(Boolean));
    // pixiv: R18 tier is its questionable, only R18G is explicit
    if (siteLower === "pixiv") {
        if (segs.has('r18g')) return "explicit";
        if (segs.has('r18')) return "questionable";
        return "safe";
    }
    let worst = "safe";
    const bump = c => { if (RATING_RANK[c] > RATING_RANK[worst]) worst = c; };
    for (const canon in RATING_SEGS) {
        if (RATING_SEGS[canon].some(s => segs.has(s))) bump(canon);
    }
    const tagsDict = normalizeTags(img.tags || {});
    const tags = new Set();
    TAG_CATEGORIES.forEach(c => { (tagsDict[c] || []).forEach(t => tags.add(String(t).toLowerCase())); });
    for (const canon in RATING_TAGS) {
        if (RATING_TAGS[canon].some(t => tags.has(t))) bump(canon);
    }
    return worst;
}

function selectAllCurrentPage() {
    if (!galleryState.images) return;
    const idSet = new Set(galleryState.images.map(img => String(img.id)));
    const allSel = idSet.size > 0 && [...idSet].every(id => gallerySelected.has(id));
    if (allSel) idSet.forEach(id => gallerySelected.delete(id));
    else galleryState.images.forEach(img => gallerySelected.set(String(img.id), img.filepath || ""));
    document.querySelectorAll('#galleryGrid .gallery-card').forEach(card => {
        const on = allSel ? false : idSet.has(card.dataset.id);
        card.classList.toggle("selected", on);
        const box = card.querySelector(".gallery-card-select");
        if (box) box.checked = on;
    });
    updateSelectBar();
}

function clearSelection() {
    gallerySelected.clear();
    document.querySelectorAll('#galleryGrid .gallery-card').forEach(card => card.classList.remove('selected'));
    document.querySelectorAll('#galleryGrid .gallery-card-select').forEach(b => b.checked = false);
    updateSelectBar();
}

const SOURCE_RATINGS = {
    safebooru: ['safe'],
    danbooru: ['safe', 'sensitive', 'questionable', 'explicit'],
    gelbooru: ['safe', 'sensitive', 'questionable', 'explicit'],
    gsbooru: ['safe', 'sensitive', 'questionable', 'explicit'],
    konachan: ['safe', 'questionable', 'explicit'],
    yande: ['safe', 'questionable', 'explicit'],
    sankaku: ['safe', 'questionable', 'explicit'],
    rule34: ['explicit'],
    nekosapi: ['safe', 'sensitive', 'questionable', 'explicit'],
    nekosia: ['safe', 'sensitive'],
    pixiv: ['safe', 'questionable', 'explicit'],
    zerochan: ['safe'],
    'nekos.best': ['safe'],
    'nekos_best': ['safe'],
    'nekos.life': ['safe'],
    'nekos_life': ['safe'],
    anime_dl: ['safe'],
    eshuushuu: ['safe']
};

// when the applied filter leaves a menu with exactly one option, "All" points
// at that same set anyway — hide it and let the one option stand alone
function dropdownAllItem(menu) {
    const allCheck = menu ? menu.querySelector('input[value=""]') : null;
    return allCheck ? allCheck.closest('.dd-item') : null;
}

function dropdownAllHidden(menu) {
    const item = dropdownAllItem(menu);
    return !!item && item.style.display === 'none';
}

function snapAloneMenu(menuId, defaultLabel) {
    const menu = document.getElementById(menuId);
    if (!menu) return;
    const allItem = dropdownAllItem(menu);
    if (!allItem) return;
    const alone = [...menu.querySelectorAll('.dd-item')].filter(el => {
        const cb = el.querySelector('input[type="checkbox"]');
        return el !== allItem && cb && el.style.display !== 'none';
    });
    if (alone.length !== 1) {
        allItem.style.display = '';
        return;
    }
    allItem.style.display = 'none';
    const cb = alone[0].querySelector('input[type="checkbox"]');
    if (!cb.checked) {
        menu.querySelectorAll('input[type="checkbox"]').forEach(c => { c.checked = (c === cb); });
    }
    // the label has to follow: with All hidden, that one checked item IS the filter
    const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="' + CSS.escape(menuId) + '"]');
    if (btn) btn.textContent = getMultiLabel(menuId, defaultLabel);
}

function toggleDropdownCheck(el, event) {
    if (event && event.target && event.target.tagName === 'INPUT') {
        // Native checkbox clicked, checked state already toggled
    } else {
        const cb = el.querySelector('input[type="checkbox"]');
        if (cb) cb.checked = !cb.checked;
    }
    const clickedCb = el.querySelector('input[type="checkbox"]');
    const menu = el.closest('.gallery-dropdown-menu');
    if (!clickedCb || !menu) return;

    const allCheck = menu.querySelector('input[value=""]');
    const itemChecks = [...menu.querySelectorAll('input[type="checkbox"]')].filter(c => c.value !== '');

    if (clickedCb === allCheck) {
        // "All" is exclusive: it represents the whole set, so items show no checkmarks
        itemChecks.forEach(c => c.checked = false);
    } else {
        // Clicking items drops "All"; if they end up covering everything, collapse to All
        // — unless All is hidden (alone menu), where "All" is exactly this option
        const aloneMenu = dropdownAllHidden(menu);
        const allItemsChecked = itemChecks.length > 0 && itemChecks.every(c => c.checked);
        if (allCheck && !aloneMenu) {
            allCheck.checked = allItemsChecked;
            if (allItemsChecked) itemChecks.forEach(c => c.checked = false);
        } else if (allCheck) {
            allCheck.checked = false;
        }
    }

    if (menu.id === 'sourceDropdown') onSourceChange();
    else if (menu.id === 'ratingDropdown') onRatingChange();
    else if (menu.id === 'typeDropdown') onTypeChange();
    else if (Object.hasOwn(MULTI_RATING_MENUS, menu.id))
        onMultiRatingChange(menu.id, MULTI_RATING_MENUS[menu.id]);
    else if (menu.id === 'nekoCatDropdown') onNekoCatChange();
}

function updateMultiRatingBtn(menuId) {
    const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="' + CSS.escape(menuId) + '"]');
    if (btn) btn.textContent = getMultiLabel(menuId, 'All Ratings');
}

function onMultiRatingChange(menuId, hiddenId) {
    const menu = document.getElementById(menuId);
    const hidden = document.getElementById(hiddenId);
    if (!menu || !hidden) return;
    const itemChecks = [...menu.querySelectorAll('input[type="checkbox"]')].filter(c => c.value !== '');
    const checkedItems = itemChecks.filter(c => c.checked);
    const allCheck = menu.querySelector('input[value=""]');
    // zero checked means the same as All — normalize so the value stays truthful
    if (checkedItems.length === 0 && allCheck) allCheck.checked = true;
    hidden.value = checkedItems.map(c => c.value).join(' ');
    updateMultiRatingBtn(menuId);
}

// menu id -> hidden input id; the single source for rating dispatch and
// the history-restore sync below (was 8 wrappers + a reversed pairs list)
const MULTI_RATING_MENUS = {
    gelRatingDropdown: 'gelbooruRating', watcherRatingDropdown: 'watcherGelRating',
    danRatingDropdown: 'danRating', gsRatingDropdown: 'gsbooruRating',
    konaRatingDropdown: 'konaRating', nekosapiRatingDropdown: 'nekosapiRating',
    yandeRatingDropdown: 'yandeRating', sankakuRatingDropdown: 'sankakuRating',
};

// jumpToSite writes the hidden input's value directly for history restores;
// keep the checkboxes and button label in sync with it
document.addEventListener('DOMContentLoaded', function () {
    Object.entries(MULTI_RATING_MENUS).forEach(function ([menuId, hiddenId]) {
        const hidden = document.getElementById(hiddenId);
        if (!hidden) return;
        hidden.addEventListener('change', function () {
            const menu = document.getElementById(menuId);
            if (!menu) return;
            const vals = this.value.split(/\s+/).filter(Boolean);
            menu.querySelectorAll('input[type="checkbox"]').forEach(c => {
                c.checked = c.value === '' ? vals.length === 0 : vals.includes(c.value);
            });
            updateMultiRatingBtn(menuId);
        });
    });
});

function updateRatingDropdown() {
    const sourceChecks = [...document.querySelectorAll('#sourceDropdown input[type="checkbox"]')].filter(c => c.value !== '');
    const allSourcesCheck = document.querySelector('#sourceDropdown input[value=""]');
    let selectedSources = sourceChecks.filter(c => c.checked).map(c => c.value);
    let allSelected = (allSourcesCheck && allSourcesCheck.checked) || selectedSources.length === sourceChecks.length || selectedSources.length === 0;

    if (allSelected) {
        document.querySelectorAll('#ratingDropdown .dd-item').forEach(el => el.style.display = '');
        snapAloneMenu('ratingDropdown', 'All Ratings');
        return;
    }
    // union, not intersection: sources differ in which ratings they carry, so
    // picking gelbooru + zerochan must not collapse the menu down to "safe"
    const common = new Set(['']);
    selectedSources.forEach(s => {
        (SOURCE_RATINGS[s.toLowerCase()] || []).forEach(r => common.add(r));
    });
    document.querySelectorAll('#ratingDropdown .dd-item').forEach(el => {
        const cb = el.querySelector('input[type="checkbox"]');
        if (!cb) return;
        const show = common.has(cb.value);
        el.style.display = show ? '' : 'none';
        if (!show) cb.checked = false;
    });
    snapAloneMenu('ratingDropdown', 'All Ratings');
}

function updateSourceDropdown() {
    const ratingChecks = [...document.querySelectorAll('#ratingDropdown input[type="checkbox"]')].filter(c => c.value !== '');
    const allRatingCheck = document.querySelector('#ratingDropdown input[value=""]');
    let selectedRatings = ratingChecks.filter(c => c.checked).map(c => c.value);
    let allSelected = (allRatingCheck && allRatingCheck.checked) || selectedRatings.length === ratingChecks.length || selectedRatings.length === 0;

    if (allSelected) {
        document.querySelectorAll('#sourceDropdown .dd-item').forEach(el => el.style.display = '');
        snapAloneMenu('sourceDropdown', 'All Sources');
        return;
    }
    document.querySelectorAll('#sourceDropdown .dd-item').forEach(el => {
        const cb = el.querySelector('input[type="checkbox"]');
        if (!cb || cb.value === '') { el.style.display = ''; return; }
        const ratings = SOURCE_RATINGS[cb.value.toLowerCase()];
        const show = ratings && selectedRatings.some(r => ratings.includes(r));
        el.style.display = show ? '' : 'none';
        if (!show) cb.checked = false;
    });
    snapAloneMenu('sourceDropdown', 'All Sources');
}

function getMultiSelectValues(id) {
    const menu = document.getElementById(id);
    if (!menu) return '';
    const allCheck = menu.querySelector('input[value=""]');
    const itemChecks = [...menu.querySelectorAll('input[type="checkbox"]')].filter(c => c.value !== '');
    if (allCheck && allCheck.checked) return '';
    const checkedVals = itemChecks.filter(c => c.checked).map(c => c.value);
    if (checkedVals.length === itemChecks.length && itemChecks.length > 0 && !dropdownAllHidden(menu)) {
        // every item selected == All; keep only All's checkmark
        if (allCheck) allCheck.checked = true;
        itemChecks.forEach(c => c.checked = false);
        return '';
    }
    if (checkedVals.length === 0) return '';
    return checkedVals.join(',');
}

function getMultiLabel(id, defaultLabel) {
    const menu = document.getElementById(id);
    if (!menu) return defaultLabel;
    const allCheck = menu.querySelector('input[value=""]');
    const itemChecks = [...menu.querySelectorAll('input[type="checkbox"]')].filter(c => c.value !== '');
    if (allCheck && allCheck.checked) return defaultLabel;
    const checkedItems = itemChecks.filter(c => c.checked);
    if (checkedItems.length === itemChecks.length && itemChecks.length > 0 && !dropdownAllHidden(menu)) return defaultLabel;
    // deselecting everything reads as All — the state the menu starts in —
    // not as a filter that matches nothing
    if (checkedItems.length === 0) return defaultLabel;
    if (checkedItems.length === 1) {
        const item = checkedItems[0].closest('.dd-item');
        const span = item ? item.querySelector('span') : null;
        return (span ? span.textContent : checkedItems[0].value).replace(/\s*\(\d+\)\s*$/, '').trim();
    }
    return `${checkedItems.length} Selected`;
}

function getGalleryTargetTileWidth() {
    const w = window.innerWidth;
    if (w >= 3840) return 200; // 4K / UHD
    if (w >= 2560) return 170; // 1440p / 2K
    if (w >= 1920) return 155; // 1080p
    if (w >= 1400) return 150; // Desktop
    return 140; // Standard / smaller laptop displays
}

function getGridEstimatedWidth(grid) {
    if (grid && grid.clientWidth > 50) return grid.clientWidth;
    const w = window.innerWidth;
    let sidebarW = 260;
    let panelPct = 0.95;
    if (w >= 2560) {
        sidebarW = 300;
        panelPct = 0.88;
    } else if (w >= 1920) {
        sidebarW = 280;
        panelPct = 0.92;
    } else if (w <= 768) {
        sidebarW = 0;
        panelPct = 0.98;
    }
    return Math.max(280, Math.floor(w * panelPct - sidebarW - 32));
}

function getGridEstimatedHeight() {
    const tabContainer = document.querySelector(".tab-container") || document.querySelector(".glass-panel-content");
    const containerH = (tabContainer && tabContainer.clientHeight > 80)
        ? tabContainer.clientHeight
        : Math.max(300, window.innerHeight * 0.94 - 80);
    // Deduct: toolbar (~44px) + pagination (~38px) + tab padding (24px) + margins (~14px) = ~120px
    return Math.max(200, containerH - 120);
}

let galleryCols = 0;
let galleryLastPerPage = 0;
let _galleryLayoutFrame = null;
let _galleryRefreshOnFrame = false;
function settleGalleryLayout(refresh = false) {
    _galleryRefreshOnFrame = _galleryRefreshOnFrame || refresh;
    // ResizeObserver and window resize can arrive together. Reflow once, on
    // the next frame, using the element's current dimensions. Never defer the
    // geometry until a network response or a multi-second settle timer.
    if (_galleryLayoutFrame !== null) return;
    _galleryLayoutFrame = requestAnimationFrame(() => {
        _galleryLayoutFrame = null;
        const refreshContent = _galleryRefreshOnFrame;
        _galleryRefreshOnFrame = false;
        const tab = document.getElementById("Gallery");
        const grid = document.getElementById("galleryGrid");
        if (!tab || displayOf(tab) === "none" || !grid ||
            grid.clientWidth <= 0 || grid.clientHeight <= 0) return;
        const layout = measureGalleryLayout();
        applyGalleryLayout(layout);
        if (refreshContent || galleryLastPerPage !== layout.perPage) loadGallery(undefined, false, true);
    });
}
// Measurement is separate from DOM writes; rendering always applies the live
// layout rather than geometry captured when an earlier fetch began.
function measureGalleryLayout() {
    const grid = document.getElementById("galleryGrid");
    const targetW = getGalleryTargetTileWidth();
    try {
        // Measure the grid as CSS actually lays it out. Guessing the gap
        // from window width (8/10px) while shell.css sets 12px made every
        // page a few px taller than the panel — a scrollbar inside the
        // gallery, which must never scroll (Hanekawa, 2026-12-30).
        const cs = grid ? getComputedStyle(grid) : null;
        const gap = cs ? (parseFloat(cs.rowGap) || 0) : 12;
        const padX = cs ? (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0) : 0;
        const padY = cs ? (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0) : 0;
        const availW = Math.max(60, getGridEstimatedWidth(grid) - padX);
        const cols = Math.max(2, Math.floor(availW / targetW));
        // ponytail: grid is flex:1, so its box is a real measured height — guessing (-120)
        // overshoots on wrapped toolbars and forces a scroll
        const availH = (grid && grid.clientHeight > 80) ? grid.clientHeight - padY : getGridEstimatedHeight();
        const tile = Math.max(60, (availW - (cols - 1) * gap) / cols);
        const floorR = Math.max(1, Math.floor((availH + gap) / (tile + gap)));
        // floor to whole px: a fractional track height rounds up per row
        // in the compositor and the last row spills past the panel
        const rowHFor = r => Math.floor((availH - (r - 1) * gap) / r);
        // ponytail: square tiles always leave <1 row of dead space — try floor and floor+1
        // rows and take the one whose natural height stays within ±15% of square: that
        // fills the panel exactly; past that we'd rather keep cards near-square
        const cands = [floorR, floorR + 1]
            .map(r => ({ r: r, rh: rowHFor(r) }))
            .filter(c => c.rh >= tile * 0.85 && c.rh <= tile * 1.15);
        let rows = floorR, rowH = Math.floor(Math.min(rowHFor(floorR), tile * 1.15));
        if (cands.length) {
            cands.sort((a, b) => Math.abs(a.rh - tile) - Math.abs(b.rh - tile));
            rows = cands[0].r;
            rowH = cands[0].rh;
        }
        // ponytail: no 24-item floor — it added a row the grid can't show, i.e. a scrollbar
        return { cols, rowH, perPage: Math.min(400, cols * rows) };
    } catch (e) {
        const cols = Math.max(2, Math.floor(getGridEstimatedWidth(grid) / targetW));
        return { cols, rowH: null, perPage: Math.min(400, cols * Math.max(1, Math.floor((window.innerHeight - 240) / (targetW + 10)))) };
    }
}
function applyGalleryLayout(l) {
    const grid = document.getElementById("galleryGrid");
    if (!grid || !l) return;
    galleryCols = l.cols;
    // no images = empty state up: its row must stay content-sized. The early
    // call from loadGallery runs while the empty state is still displayed and
    // would re-apply the tile height, re-cropping the icon until the fetch
    // returns (renderGallery removes it again in the empty branch).
    if (!galleryState.images.length) {
        grid.style.removeProperty('--gal-row-h');
        return;
    }
    const columns = `repeat(${l.cols}, minmax(0, 1fr))`;
    if (grid.style.gridTemplateColumns !== columns) grid.style.gridTemplateColumns = columns;
    if (l.rowH) {
        const height = l.rowH + 'px';
        if (grid.style.getPropertyValue('--gal-row-h') !== height) grid.style.setProperty('--gal-row-h', height);
    } else grid.style.removeProperty('--gal-row-h');
    // Restore must not temporarily add a scrollbar from the larger old page.
    // Keep the nodes so another maximize can reveal them without decoding again.
    let index = 0;
    for (const card of grid.children) {
        if (card.classList.contains('gallery-card')) card.hidden = index++ >= l.perPage;
    }
}
function galleryPerPage() { return measureGalleryLayout().perPage; }
// Bounded look-ahead data and decoded thumbnail cache. A hidden gallery can
// prepare its next visible page without depending on hidden-element geometry.
const galleryPageBuffer = new Map();
let galleryBufferEpoch = 0;
const galleryBufferRequests = new Map();
const galleryThumbCache = new Map();
const galleryThumbQueued = new Set();
const galleryThumbQueue = [];
let galleryThumbActive = 0;
function galleryRequestParams(page, perPage) {
    const params = new URLSearchParams({
        search: document.getElementById('gallerySearch').value,
        site: getMultiSelectValues('sourceDropdown'),
        sort: document.getElementById('sortDropdown').dataset.sort || 'newest',
        type: getMultiSelectValues('typeDropdown'),
        rating: getMultiSelectValues('ratingDropdown'), page, per_page: perPage
    });
    if (galleryFavFilter) params.set('favourites', 'true');
    applyDateParams(params, galleryDateFilter);
    return params;
}
function galleryBufferKey(params) {
    const key = new URLSearchParams(params);
    key.delete('page'); key.delete('per_page'); key.sort();
    return key.toString();
}
// A flip (esp. a held arrow key sweeping many pages) makes every in-flight
// prefetch stale: its block data and queued thumbnail decodes belong to pages
// the user already left, yet they still occupy the connection pool and the
// decode queue the target page's own fetch and thumbs need. Abort both;
// already-stored ranges stay valid for instant reuse.
function abortGalleryPrefetch() {
    for (const request of galleryBufferRequests.values()) {
        try { request.controller.abort(); } catch (e) {}
    }
    galleryBufferRequests.clear();
    while (galleryThumbQueue.length) galleryThumbQueued.delete(galleryThumbQueue.shift());
}
function invalidateGalleryBuffer() {
    galleryBufferEpoch++;
    galleryPageBuffer.clear();
    for (const request of galleryBufferRequests.values()) request.controller.abort();
    galleryBufferRequests.clear();
    // A new search/filter supersedes speculative thumbnail work too.
    while (galleryThumbQueue.length) galleryThumbQueued.delete(galleryThumbQueue.shift());
    _thumbRetryN.clear();
}
function rememberGalleryPage(params, data) {
    const key = galleryBufferKey(params);
    let ranges = galleryPageBuffer.get(key) || [];
    // A changed count invalidates offsets in all older ranges.
    if (ranges.some(r => r.data.total !== data.total)) ranges = [];
    const start = (data.page - 1) * data.per_page;
    ranges = ranges.filter(r => r.start !== start || r.data.images.length > data.images.length);
    ranges.push({ start, data, time: Date.now() });
    galleryPageBuffer.delete(key);
    galleryPageBuffer.set(key, ranges.slice(-4));
    while (galleryPageBuffer.size > 2) galleryPageBuffer.delete(galleryPageBuffer.keys().next().value);
}
function bufferedGalleryPage(params) {
    const ranges = (galleryPageBuffer.get(galleryBufferKey(params)) || [])
        .filter(r => Date.now() - r.time < 60000);
    if (!ranges.length) return null;
    const latest = ranges[ranges.length - 1].data;
    const perPage = +params.get('per_page');
    const totalPages = Math.max(1, Math.ceil(latest.total / perPage));
    const page = Math.min(+params.get('page'), totalPages);
    const start = (page - 1) * perPage, end = Math.min(latest.total, start + perPage);
    const images = [];
    for (let i = start; i < end; i++) {
        const range = [...ranges].reverse().find(r => i >= r.start && i < r.start + r.data.images.length);
        if (!range) return null;
        images.push(range.data.images[i - range.start]);
    }
    return { images, total: latest.total, page, total_pages: totalPages, per_page: perPage };
}
function warmGalleryThumbnails(images) {
    if (typeof lightweightUI === 'function' && lightweightUI()) return;
    for (const image of images) {
        const url = galleryThumbUrl(image.filepath);
        if (!url || galleryThumbQueued.has(url)) continue;
        if (galleryThumbCache.has(url)) {
            const hit = galleryThumbCache.get(url);
            galleryThumbCache.delete(url); galleryThumbCache.set(url, hit);
            continue;
        }
        if (galleryThumbQueue.length >= 24) break;
        galleryThumbQueued.add(url);
        galleryThumbQueue.push(url);
    }
    pumpGalleryThumbnails();
}
// While a viewer session mutes the server, card thumbs that 503 are hidden
// by the card's one-shot onerror — remember those cards and revive them
// when the session closes (error doesn't bubble, so capture phase catches it)
document.addEventListener('error', e => {
    const im = e.target;
    if (!im || !im.classList || !im.closest) return;
    const card = im.closest('.gallery-card');
    if (!card || !(im.getAttribute('src') || '').includes('/api/gallery/thumb/')) return;
    // hide first — no broken-image glyph while we decide what to do
    im.style.display = 'none';
    if (typeof _viewerLease !== 'undefined' && _viewerLease) {
        card.classList.add('thumb-muted');   // viewing: try again on close
        return;
    }
    // not viewing: a stray close-race 503 — bounded self-retries
    const n = (+card.dataset.thumbRetry || 0) + 1;
    if (n > 4) return;
    card.dataset.thumbRetry = n;
    setTimeout(() => {
        if (card.classList.contains('thumb-muted')) return;
        if (_viewerLease) { card.classList.add('thumb-muted'); return; }
        // restore a hiding onerror: the inline one was consumed on the first
        // failure, so without this a failed retry paints the ?-glyph
        im.onerror = function(){ this.style.display = 'none'; };
        const u = im.getAttribute('src');
        im.style.display = '';
        im.removeAttribute('src');
        im.setAttribute('src', u);
    }, n * 3000);
}, true);

function pumpGalleryThumbnails() {
    if (document.hidden || (typeof lightweightUI === 'function' && lightweightUI())) return;
    while (galleryThumbActive < 4 && galleryThumbQueue.length) {
        const url = galleryThumbQueue.shift();
        galleryThumbActive++;
        const image = new Image();
        image.decoding = 'async';
        try { image.fetchPriority = 'low'; } catch (e) {}
        const done = ok => {
            image.onload = image.onerror = null;
            if (ok) {
                galleryThumbCache.set(url, image);
                _thumbRetryN.delete(url);  // retry bookkeeping must not outlive success
                // decoded bitmaps are the RAM driver while paging — release evicted
                // backing bitmaps immediately and cap ring at 16 in full mode
                while (galleryThumbCache.size > 16) {
                    const oldestKey = galleryThumbCache.keys().next().value;
                    const evicted = galleryThumbCache.get(oldestKey);
                    galleryThumbCache.delete(oldestKey);
                    if (evicted) { evicted.onload = evicted.onerror = null; evicted.src = ''; }
                }
            } else if (_viewerLease && !_thumbDeferred.has(url)) {
                _thumbDeferred.add(url);  // 503 while viewing: try again on close
            } else if (!_viewerLease && (!_thumbRetryN.has(url) || _thumbRetryN.get(url) < 8)) {
                // race: the close requeue lands before the server's lease
                // revocation, the thumb 503s once, nobody re-requests it and
                // the card never gets a thumbnail — retry a few times; the
                // server's background-mute hold can last ~60s past close
                const n = (_thumbRetryN.get(url) || 0) + 1;
                _thumbRetryN.set(url, n);
                setTimeout(() => { if (!galleryThumbQueued.has(url) && !_viewerLease) { galleryThumbQueued.add(url); galleryThumbQueue.push(url); pumpGalleryThumbnails(); } else _thumbRetryN.delete(url); }, n * 2000);
            }
            galleryThumbQueued.delete(url);
            galleryThumbActive--;
            pumpGalleryThumbnails();
        };
        image.onload = () => {
            if (image.decode) image.decode().then(() => done(true), () => done(true));
            else done(true);
        };
        image.onerror = () => done(false);
        image.src = url;
    }
}
function preloadGalleryPage(params) {
    const perPage = +params.get('per_page'), start = (+params.get('page') - 1) * perPage;
    const epoch = galleryBufferEpoch;
    // Fixed-size 64-item blocks with at most 1 look-ahead block when multi-page.
    const blockSize = 64;
    const first = Math.floor(start / blockSize);
    const endBlock = Math.floor((start + perPage - 1) / blockSize);
    const hasMorePages = !galleryState || !galleryState.total_pages || galleryState.total_pages > 1;
    const last = hasMorePages ? Math.min(first + 1, endBlock + 1) : endBlock;
    const warmCount = Math.min(36, perPage);
    for (let block = first; block <= last; block++) {
        const query = new URLSearchParams(params);
        query.set('page', block + 1); query.set('per_page', blockSize);
        const key = query.toString();
        if (galleryBufferRequests.has(key)) continue;
        const hit = bufferedGalleryPage(query);
        if (hit) { warmGalleryThumbnails(hit.images.slice(0, warmCount)); continue; }
        const controller = new AbortController();
        const request = { controller };
        galleryBufferRequests.set(key, request);
        (async () => {
            try {
                const response = await fetch(`/api/gallery?${query}`, { signal: controller.signal });
                if (!response.ok) return;
                const data = await response.json();
                if (epoch !== galleryBufferEpoch || controller.signal.aborted) return;
                rememberGalleryPage(query, data);
                const offset = Math.max(0, start - (data.page - 1) * data.per_page);
                warmGalleryThumbnails(data.images.slice(offset, offset + warmCount));
                // Opening may have raced the preload. Fill the live grid from
                // this response immediately instead of waiting on a second fetch.
                const tab = document.getElementById('Gallery');
                if (tab && displayOf(tab) !== 'none' && galleryBufferKey(galleryRequestParams(currentGalleryPage, perPage)) === galleryBufferKey(query)) {
                    const layout = measureGalleryLayout();
                    const ready = bufferedGalleryPage(galleryRequestParams(currentGalleryPage, layout.perPage));
                    if (ready && (!galleryState.images.length || galleryState.per_page !== layout.perPage)) {
                        const prevId = viewerIndex >= 0 ? (galleryState.images[viewerIndex] || {}).id : null;
                        galleryState = { ...ready, layout };
                        currentGalleryPage = ready.page;
                        reanchorGalleryViewer(prevId);
                        renderGallery();
                    }
                }
            } catch (error) {
                if (error && error.name !== 'AbortError') console.debug('Gallery preload failed', error);
            } finally {
                if (galleryBufferRequests.get(key) === request) galleryBufferRequests.delete(key);
            }
        })();
    }
}
let galleryReqId = 0;
// page number a jump asked for while the dataset was still too small (server
// clamped to last). Retained across rescan/import completions; a grown scan
// retries it. Cleared on any OTHER explicit numeric navigation.
let galleryPendingPage = 0;
// one in-flight data fetch per gallery view: a rapid page flip aborts the
// older query instead of leaving stacked fetches fighting for the browser's
// connection pool while each abandoned result is already discarded anyway
let _galleryFetchAbort = null;
function _abortGalleryFetch() {
    if (_galleryFetchAbort) {
        try { _galleryFetchAbort.abort(); } catch (e) {}
    }
    _galleryFetchAbort = new AbortController();
    return _galleryFetchAbort.signal;
}
async function loadGallery(page, remeasured, reuseBuffered = false) {
    const prevPage = currentGalleryPage, prevPending = galleryPendingPage;
    if (!reuseBuffered) invalidateGalleryBuffer();
    const reqId = ++galleryReqId;
    if (page) currentGalleryPage = page;
    // any deliberate numeric navigation other than the pending target retires it
    if (typeof page === "number" && page !== galleryPendingPage) galleryPendingPage = 0;
    const layout = measureGalleryLayout();
    const perPage = layout.perPage;
    galleryLastPerPage = perPage;
    applyGalleryLayout(layout);
    const params = galleryRequestParams(currentGalleryPage, perPage);
    const buffered = reuseBuffered ? bufferedGalleryPage(params) : null;
    if (buffered) {
        const prevId = viewerIndex >= 0 ? (galleryState.images[viewerIndex] || {}).id : null;
        galleryState = { ...buffered, layout };
        currentGalleryPage = buffered.page;
        reanchorGalleryViewer(prevId);
        renderGallery();
    }
    try {
        let resp = await fetch(`/api/gallery?${params}`, { signal: _abortGalleryFetch() });
        if (!resp.ok) throw new Error('gallery HTTP ' + resp.status);
        const data = await resp.json();
        if (reqId !== galleryReqId) return;
        // A size change only needs new data when the page capacity changed.
        // Height-only resizes matter too; width-only changes with the same
        // capacity can reuse this response and the current grid geometry.
        const liveLayout = measureGalleryLayout();
        if (liveLayout.perPage !== perPage) return loadGallery(page, false, true);
        const prevViewId = viewerIndex >= 0 ? (galleryState.images[viewerIndex] || {}).id : null;
        rememberGalleryPage(params, data);
        warmGalleryThumbnails(data.images);
        galleryState = data;
        galleryState.layout = liveLayout;
        // server clamps page to total_pages — trust its answer, not our guess
        if (data.page) currentGalleryPage = data.page;
        if (galleryPendingPage) {
            // resolved only when the dataset really offers it; a smaller
            // response means the scan hadn't grown yet — keep the target
            if (currentGalleryPage === galleryPendingPage) galleryPendingPage = 0;
        }
        reanchorGalleryViewer(prevViewId);
        renderGallery();
        // layout may have settled after we measured (maximize, workload) —
        // refetch once if the measured per_page no longer fits, in EITHER
        // direction (maximize → more, restore/blur → less)
        if (!remeasured && galleryPerPage() !== perPage) return loadGallery(page, true);
        populateGallerySiteFilter();
        preloadGalleryPage(params);
    } catch (e) { if (e && e.name !== "AbortError" && reqId === galleryReqId) { currentGalleryPage = prevPage; galleryPendingPage = prevPending; renderGallery(); showToast("Gallery failed to load", {warn:true}); console.error("loadGallery failed:", e); } }
}
async function loadGalleryPage(page, callback) {
    const reqId = ++galleryReqId;
    // viewer page flips are deliberate navigation — retire a pending jump
    if (typeof page === "number" && page !== galleryPendingPage) galleryPendingPage = 0;
    const search = document.getElementById("gallerySearch").value;
    const site = getMultiSelectValues('sourceDropdown');
    const sort = document.getElementById("sortDropdown").dataset.sort || 'newest';
    const type = getMultiSelectValues('typeDropdown');
    const rating = getMultiSelectValues('ratingDropdown');
    const layout = measureGalleryLayout();
    const perPage = layout.perPage;
    galleryLastPerPage = perPage;
    applyGalleryLayout(layout);
    const params = new URLSearchParams({ search, site, sort, type, rating, page, per_page: perPage });
    if (galleryFavFilter) params.set("favourites", "true");
    applyDateParams(params, galleryDateFilter);
    try {
        let resp = await fetch(`/api/gallery?${params}`, { signal: _abortGalleryFetch() });
        if (!resp.ok) throw new Error('gallery HTTP ' + resp.status);
        const data = await resp.json();
        if (reqId !== galleryReqId) return;
        const liveLayout = measureGalleryLayout();
        if (liveLayout.perPage !== perPage) return loadGalleryPage(page, callback);
        const prevViewId = viewerIndex >= 0 ? (galleryState.images[viewerIndex] || {}).id : null;
        rememberGalleryPage(params, data);
        warmGalleryThumbnails(data.images);
        preloadGalleryPage(params);
        galleryState = data;
        galleryState.layout = liveLayout;
        if (data.page) currentGalleryPage = data.page;
        if (galleryPendingPage && currentGalleryPage === galleryPendingPage) galleryPendingPage = 0;
        reanchorGalleryViewer(prevViewId);
        if (callback) callback();
    } catch (e) { if (e && e.name !== "AbortError" && reqId === galleryReqId) { showToast("Gallery failed to load", {warn:true}); console.error("loadGalleryPage failed:", e); } }
}
function resetGalleryFilters() {
    const s = document.getElementById("gallerySearch");
    if (s) s.value = "";
    galleryFavFilter = false;
    galleryDateFilter = null;
    dateBtnState(document.getElementById("galleryDateWrap"), false);
    const favBtn = document.getElementById("galleryFavBtn");
    if (favBtn) { favBtn.classList.remove("active"); favBtn.setAttribute("aria-pressed", "false"); }

    ['sourceDropdown', 'typeDropdown', 'ratingDropdown'].forEach(id => {
        const menu = document.getElementById(id);
        if (menu) {
            menu.querySelectorAll('input[type="checkbox"]').forEach(cb => cb.checked = cb.value === '');
        }
    });
    // restore any "All" item a snap hid (All is checked everywhere now → not alone)
    updateSourceDropdown();
    updateRatingDropdown();
    const srcBtn = document.querySelector('[data-action="toggle-dropdown"][data-arg="sourceDropdown"]');
    if (srcBtn) srcBtn.textContent = 'All Sources';
    const typeBtn = document.querySelector('[data-action="toggle-dropdown"][data-arg="typeDropdown"]');
    if (typeBtn) typeBtn.textContent = 'All Types';
    const ratingBtn = document.querySelector('[data-action="toggle-dropdown"][data-arg="ratingDropdown"]');
    if (ratingBtn) ratingBtn.textContent = 'All Ratings';

    loadGallery(1);
    populateGallerySiteFilter();
}

// GIFs and videos come alive under the cursor: swap the still for the live
// media, then put the card back the way it was
function galleryHoverPreview(card, on) {
    const url = card.dataset.hoverSrc;
    if (!url) return;
    const img = card.querySelector('img');
    if (card.dataset.hover === 'gif') {
        if (!img) return;
        if (on) { img.style.display = ''; img.src = url; }
        else { img.src = card.dataset.thumb || img.src; img.style.display = ''; }
        return;
    }
    if (on) {
        if (document.hidden || card._hoverCtl || card.querySelector('.gallery-hover-media')) return;
        // WebKitGTK freezes the main thread for seconds when a streaming <video>
        // (or one with an audio track) is stopped mid-download — so fetch the
        // audio-free preview fully first and play from the blob: teardown of a
        // buffered blob pauses in ~1ms
        const ctl = new AbortController();
        card._hoverCtl = ctl;
        fetch(url, { signal: ctl.signal }).then(r => {
            if (!r.ok) throw new Error("preview unavailable (HTTP " + r.status + ")");
            return r.blob();
        }).then(b => {
            if (card._hoverCtl !== ctl || !card.isConnected) return;
            card._hoverCtl = null;
            const v = document.createElement('video');
            v.className = 'gallery-hover-media gallery-hover-src';
            v.src = URL.createObjectURL(b);
            v.muted = true;
            v.loop = false;
            v.autoplay = true;
            v.playsInline = true;
            v.style.opacity = '0';   // decoder only — the canvas below is what you see
            v.addEventListener('ended', () => {
                if (!v.isConnected) return;
                try { v.currentTime = 0; } catch (e) {}
                v.play().catch(() => {});
            });

            // canvas mirror: keeps showing the last frame while the video
            // restarts, so the loop wrap never exposes the thumbnail or a blank
            const c = document.createElement('canvas');
            c.className = 'gallery-hover-media gallery-hover-canvas';
            const cx = c.getContext('2d');
            const drawFrame = () => {
                if (!v.isConnected) return;
                if (document.hidden || !card.getClientRects().length) { galleryHoverPreview(card, false); return; }
                if (cx && v.videoWidth > 0 && v.readyState >= 2) {
                    const size = hoverPreviewSize(v.videoWidth, v.videoHeight, card.clientWidth, card.clientHeight, window.devicePixelRatio);
                    if (c.width !== size.width || c.height !== size.height) {
                        c.width = size.width;
                        c.height = size.height;
                    }
                    try { cx.drawImage(v, 0, 0, c.width, c.height); } catch (e) {}
                }
                scheduleDraw();
            };
            const scheduleDraw = () => {
                if (v.requestVideoFrameCallback) v.requestVideoFrameCallback(drawFrame);
                else requestAnimationFrame(drawFrame);
            };

            card.appendChild(v);
            card.appendChild(c);
            scheduleDraw();
            v.play().catch(() => {});
        }).catch(() => { if (card._hoverCtl === ctl) card._hoverCtl = null; });
    } else {
        if (card._hoverCtl) { card._hoverCtl.abort(); card._hoverCtl = null; }
        card.querySelectorAll('.gallery-hover-media').forEach(el => {
            if (el.tagName === 'VIDEO') {
                const u = el.src;
                el.pause(); el.removeAttribute('src'); el.load(); el.remove();
                if (u.startsWith('blob:')) URL.revokeObjectURL(u);
            } else {
                if (el.tagName === 'CANVAS') el.width = el.height = 1;
                el.remove();
            }
        });
        if (img) img.style.opacity = '';
    }
}
function commitGalleryMarkup(grid, html) {
    if (grid._galleryMarkup === html) return;
    if (typeof mountCardsChunked === 'function') {
        mountCardsChunked(grid, html);
        return;
    }
    grid.querySelectorAll('[data-hover-src]').forEach(card => galleryHoverPreview(card, false));
    grid.innerHTML = html;
    grid._galleryMarkup = html;
}
function renderGallery() {
    const grid = document.getElementById("galleryGrid");
    const pagination = document.getElementById("galleryPagination");
    if (!grid) return;
    // Fetches may finish during maximize/restore. Never put the grid back
    // onto the layout measured before the request started.
    galleryState.layout = measureGalleryLayout();
    applyGalleryLayout(galleryState.layout);
    // keep the page-jump input alive across background re-renders (downloads
    // fire update_history -> loadGallery while the user is typing a page no.)
    const jumpFocused = document.activeElement && document.activeElement.classList
        && document.activeElement.classList.contains('gallery-page-jump');
    const blurBtn = document.getElementById("galleryBlurBtn");
    if (blurBtn) {
        blurBtn.classList.toggle("active", galleryBlurNsfw);
        blurBtn.setAttribute("aria-pressed", String(galleryBlurNsfw));
    }

    const { images, total, page, total_pages, per_page } = galleryState;
    if (images.length === 0) {
        const searchVal = (document.getElementById("gallerySearch") ? document.getElementById("gallerySearch").value : '').trim();

        let hint = "No images found";
        let detail = "No images match the current filters.";
        if (searchVal) {
            hint = "No Matches Found";
            detail = `No downloaded images matched "${searchVal}".`;
        } else if (galleryFavFilter) {
            hint = "No Favorites";
            detail = "You have not marked any images as favorites yet.";
        } else if (total === 0) {
            hint = "Gallery is Empty";
            detail = "No downloaded images found in the gallery folder. Download some images or click Rescan.";
        }

        const safeHint = escapeHtml(hint);
        const safeDetail = escapeHtml(detail);
        // the JS row height sized for image tiles would force the empty state
        // into a too-short track — centered content then overflows the track
        // top and overflow above the scroll origin is unreachable (cropped
        // icon). Unsized rows fit the content; applyGalleryLayout restores
        // the height on the next image render.
        grid.style.removeProperty('--gal-row-h');
        grid._galleryMarkup = null;
        grid.innerHTML = `<div class="gallery-empty-state" style="grid-column: 1 / -1; width: 100%; padding: 60px 20px; text-align: center; color: var(--text-color); display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px;">
            <div style="font-size: 36px; opacity: 0.6;"><svg class="icon" viewBox="0 0 24 24" data-grid="24" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5-9 9"/></svg></div>
            <div style="font-size: 16px; font-weight: 600; opacity: 0.95;">${safeHint}</div>
            <div style="font-size: 13px; opacity: 0.65; max-width: 480px; line-height: 1.5;">${safeDetail}</div>
            <button class="action-btn" data-action="reset-gallery-filters" style="margin-top: 8px; padding: 6px 18px; font-size: 13px; cursor: pointer;">Reset All Filters</button>
        </div>`;
        if (!jumpFocused) pagination.innerHTML = '';
        return;
    }
    let html = '';
    // In lite mode skip hover 2560px display prefetch completely; in full
    // mode require a 350ms hover dwell so sweeping across cards never spikes RAM.
    if (!grid.dataset.warmBind) {
        grid.dataset.warmBind = '1';
        let warmTimer = 0;
        let warmCard = null;
        const clearWarmTimer = () => {
            if (warmTimer) { clearTimeout(warmTimer); warmTimer = 0; }
            warmCard = null;
        };
        grid.addEventListener('mouseover', e => {
            if (typeof lightweightUI === 'function' && lightweightUI()) return;
            const c = e.target && e.target.closest ? e.target.closest('.gallery-card') : null;
            if (!c || !c.dataset.full || c.dataset.warm || c === warmCard) return;
            clearWarmTimer();
            warmCard = c;
            warmTimer = setTimeout(() => {
                warmTimer = 0;
                if (warmCard !== c || !c.isConnected || c.dataset.warm) return;
                c.dataset.warm = '1';
                // filename+dims: the same inputs open uses, so a small
                // direct-raster warms /file/ (what open fetches), not a
                // /display/ copy open will never request
                const preview = viewerStageUrl(c.dataset.full, c.dataset.filename, c.dataset.width, c.dataset.height);
                if (preview) preloadViewerRaster(preview);
            }, 350);
        });
        grid.addEventListener('mouseout', e => {
            if (!warmCard) return;
            const related = e.relatedTarget;
            if (related && warmCard.contains(related)) return;
            clearWarmTimer();
        });
    }
    images.forEach(img => {
        const fp = (img.filepath || '').replace(/\\/g, '/');
        const ext = ((img.filename || '').split('.').pop() || '').toLowerCase();
        const isVideo = ['mp4','webm','mov','avi','mkv'].includes(ext);
        // per-segment encoding: encodeURI leaves "#"/"?" raw, which truncates
        // the request at the fragment — filepaths can legitimately contain them
        const src = galleryThumbUrl(fp);
        // raw fp must be pre-encoded: fullImageUrl decodes its input first, and
        // decoding a raw path corrupts filenames that literally contain %XX
        // (gelbooru saves URL-encoded titles) — hover then 404s and never plays
        const fullU = fullImageUrl(fp.split('/').map(encodeURIComponent).join('/'), img.filename);
        const imgTag = `<img src="${galleryPagingFast ? 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7' : src}" loading="lazy" decoding="async" data-img="hide">`;
        const playOverlay = isVideo ? '<span class="gallery-card-play"></span>'  : '';
        const hoverKind = isVideo ? 'video' : (ext === 'gif' ? 'gif' : '');
        const hoverU = hoverKind === 'video' ? previewImageUrl(fp.split('/').map(encodeURIComponent).join('/'), img.filename) : fullU;
        const hoverAttr = hoverKind ? ` data-hover="${hoverKind}" data-hover-src="${hoverU}" data-thumb="${src}"` : '';
        const prefetchAttr = isVideo ? '' : ` data-full="${fullU}" data-filename="${escapeHtml(img.filename || '')}" data-width="${escapeHtml(img.width ?? '')}" data-height="${escapeHtml(img.height ?? '')}"`;
        const selCls = gallerySelected.has(String(img.id)) ? ' selected' : '';

        const rating = getGalleryImageRating(img);

        const siteBadge = ''; // User requested: do not show site name on cards
        // which ratings blur is user-chosen in Settings (default explicit + questionable)
        const isBlurTarget = ratingBlurred(rating);
        const nsfwClass = isBlurTarget ? ' is-nsfw' : '';
        const favCls = img.favourite ? ' is-fav' : '';
        const selBox = `<input type="checkbox" class="gallery-card-select" aria-label="Select ${escapeHtml(img.filename || 'image')}" ${gallerySelected.has(String(img.id)) ? 'checked' : ''} data-stop="1" data-action="gallery-card-select" data-arg="${escapeHtml(img.id)}">`;

        const ph = (typeof thumbhashDataUrl === 'function' && img.thumbhash)
            ? thumbhashDataUrl(img.thumbhash) : '';
        const phStyle = ph ? ` style="background-image:url(${ph});background-size:cover;"` : '';
        html += `<div class="gallery-card${selCls}${nsfwClass}${favCls}"${phStyle} aria-label="Open ${escapeHtml(img.filename || 'image')}" data-id="${escapeHtml(img.id)}" data-action="open-gallery-viewer" data-ctx="gallery-card-ctx" data-arg="${escapeHtml(img.id)}"${prefetchAttr}${hoverAttr}>${playOverlay}${siteBadge}${selBox}${imgTag}<button class="gallery-card-heart" aria-label="Favourite ${escapeHtml(img.filename || 'image')}" aria-pressed="${img.favourite ? 'true' : 'false'}" data-stop="1" data-action="gallery-fav" data-arg="${escapeHtml(img.id)}">${heartIcon(img.favourite)}</button></div>`;
    });
    // pin the column count so the last row is always full
    grid.style.gridTemplateColumns = `repeat(${galleryCols}, minmax(0, 1fr))`;
    // Tab returns and unchanged background refreshes keep decoded thumbnail
    // nodes alive rather than tearing them down and re-triggering lazy loads.
    const _fs = _focusSnapshot(grid);
    commitGalleryMarkup(grid, html);
    _focusRestore(grid, _fs);
    applyGalleryLayout(galleryState.layout);
    renderGalleryPagination(page);
}
function renderGalleryPagination(page) {
    const pagination = document.getElementById("galleryPagination");
    if (!pagination) return;
    // keep the page-jump input alive across background re-renders (downloads
    // fire update_history -> loadGallery while the user is typing a page no.)
    const jumpFocused = document.activeElement && document.activeElement.classList
        && document.activeElement.classList.contains('gallery-page-jump');
    const { total, total_pages } = galleryState;
    const countPill = `<span class="gallery-count-pill"><svg class="icon" viewBox="0 0 24 24" data-grid="24" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5-9 9"/></svg>${total}</span>`;
    if (total_pages <= 1) { if (!jumpFocused) pagination.innerHTML = countPill; updateSelectBar(); return; }
    let pHtml = '';
    // ponytail: reuseBuffered — page turns render the prefetched block
    // instantly instead of wiping it first; filters/search still invalidate
    if (page > 2) pHtml += '<button data-action="load-gallery" data-arg="1" aria-label="First page">' + ICON_CHEVS_L + '</button>';
    if (page > 1) pHtml += '<button data-action="load-gallery" data-arg="'+(page-1)+'" aria-label="Previous page">' + ICON_CHEV_L + '</button>';
    const range = paginationRange(page, total_pages);
    range.forEach(p => {
        if (p === 0 || p === -1) { pHtml += `<button data-action="page-jump" title="Go to page…">…</button>`; return; }
        pHtml += `<button data-action="load-gallery" data-arg="${p}" ${p===page?'class="active"':''}>${p}</button>`;
    });
    if (page < total_pages) pHtml += '<button data-action="load-gallery" data-arg="'+(page+1)+'" aria-label="Next page">' + ICON_CHEV_R + '</button>';
    if (page < total_pages - 1) pHtml += '<button data-action="load-gallery" data-arg="'+total_pages+'" aria-label="Last page">' + ICON_CHEVS_R + '</button>';
    pHtml += countPill;
    if (!jumpFocused) pagination.innerHTML = pHtml;
    updateSelectBar();
}
function paginationRange(current, total) {
    if (total <= 7) return Array.from({length: total}, (_,i)=>i+1);
    const range = [];
    if (current <= 4) { for (let i=1; i<=5; i++) range.push(i); range.push(-1, total); }
    else if (current >= total-3) { range.push(1, 0); for (let i=total-4; i<=total; i++) range.push(i); }
    else { range.push(1, 0); for (let i=current-1; i<=current+1; i++) range.push(i); range.push(-1, total); }
    return range;
}
function pageJumpInput(btn) {
    const total = galleryState.total_pages || 1;
    const input = document.createElement('input');
    input.className = 'gallery-page-jump';
    input.placeholder = '…';
    input.inputMode = 'numeric';
    input.autocomplete = 'off';
    input.setAttribute('aria-label', 'Go to page');
    btn.replaceWith(input);
    input.focus();
    let done = false;
    function go() {
        if (done) return; done = true;
        // ponytail: digits only — negatives and junk never survive the input filter
        const n = parseInt(String(faToEnDigits(input.value)).replace(/\D/g, ''), 10);
        // blur first: renderGallery skips its rebuild while the jump input is
        // focused, so let go of it before reloading
        input.blur();
        // no local top clamp: within the first seconds galleryState.total_pages
        // is still unloaded and every number clamped down to 1 — the server
        // clamps out-of-range pages anyway
        if (!isNaN(n)) {
            const target = Math.max(n, 1);
            // the dataset may still be small; keep the true target so a grown
            // startup rescan can retry it without the user re-entering it
            galleryPendingPage = target;
            loadGallery(target);
        } else renderGallery();
    }
    input.addEventListener('input', () => { input.value = faToEnDigits(input.value).replace(/\D/g, ''); });
    input.addEventListener('keydown', e => {
        e.stopPropagation();
        if (e.key === 'Enter') go();
        else if (e.key === 'Escape') { done = true; input.blur(); renderGallery(); document.querySelector('[data-action="page-jump"]')?.focus({ preventScroll: true }); }
    });
    input.addEventListener('blur', go);
}
function toggleFavFilter() {
    galleryFavFilter = !galleryFavFilter;
    const btn = document.getElementById("galleryFavBtn");
    btn.classList.toggle("active", galleryFavFilter);
    btn.setAttribute("aria-pressed", String(galleryFavFilter));
    loadGallery(1);
}
function onGalleryFavBtn() {
    if (gallerySelectMode) favouriteSelected();
    else toggleFavFilter();
}
// edit mode: heart SETS favourite=true on every selected image in one
// batch request — a mixed selection must not un-favourite the ones already
// favourited (the old toggle contract did exactly that); selection
// survives pages
async function favouriteSelected() {
    const ids = [...gallerySelected.keys()];
    if (!ids.length) return;
    try {
        const resp = await fetch("/api/gallery/favourite_batch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids, favourite: true }) });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.success) throw new Error("favourite batch " + resp.status);
    } catch (e) {
        console.error("favourite batch save failed:", e);
        showToast("Could not favourite the selected images", { warn: true, icon: WARN_ICON });
    }
    loadGallery();
}
async function toggleGalleryFav(id) { try { let resp = await fetch("/api/gallery/favourite", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id}) }); if (resp.ok) loadGallery(); } catch (e) { console.error("favourite save failed:", e); } }
let viewerIndex = -1;
// boundary page-flips resolve async; a close (or newer nav) during the
// load must retire the pending callback or it reopens the viewer
let _viewerNavGen = 0;
// background refetches (new download, delete, resize) replace galleryState.images
// and shift every index — re-find the open image by id so viewerIndex keeps
// pointing at it, otherwise Next lands on whatever slid into the old slot
// (typically the freshly downloaded image).
function reanchorGalleryViewer(prevId) {
    if (viewerIndex < 0 || !prevId) return;
    const at = galleryState.images.findIndex(i => i.id === prevId);
    viewerIndex = at >= 0 ? at : Math.min(viewerIndex, galleryState.images.length - 1);
}
// on open: +/−1 neighbor's display copy only — each is a full-server-side
// PIL resize (~1-2s of CPU) that would otherwise contend with a page switch
// or the next viewer open right after (±3 was the pre-display-cache count
// when neighbors were just HTTP bytes). closeGalleryViewer stops the queue
// behind an aborted generation, so ±1 keeps ←/→ feeling instant.
let _neighborPrefetchGen = 0;
function prefetchViewerNeighbors() {
    // current image first: neighbors wait for idle time, run low-priority,
    // and a newer navigation/close cancels the pending schedule
    const gen = ++_neighborPrefetchGen;
    const run = () => { if (gen === _neighborPrefetchGen) _prefetchViewerNeighborsNow(); };
    if (window.requestIdleCallback) requestIdleCallback(run, { timeout: 1200 });
    else setTimeout(run, 350);
}
let _neighborPreloadUrls = new Set();
function _prefetchViewerNeighborsNow() {
    // Priority/cancellation scheduling (Gwenview app/preloader.cpp:
    // preload only what the next navigation needs, downsampled to fit;
    // a newer preload supersedes the old one): the neighbor in the
    // direction of travel first, then behind, then two ahead (full UI
    // only — lite's preload budget is current+display+two neighbors).
    // Pending preloads that fell out of the neighbor set are cancelled
    // instead of finishing a decode nobody will look at; completed
    // ones stay in the bounded cache for a flip back.
    const offsets = [_viewerNavDir, -_viewerNavDir];
    if (!(typeof lightweightUI === 'function' && lightweightUI()))
        offsets.push(2 * _viewerNavDir);
    const urls = [];
    const urlAt = i => {
        if (viewerSingle) {
            const p = viewerSingleList[i];
            if (p === undefined) return null;
            const clean = (() => { try { return decodeURIComponent(p); } catch (e) { return p; } })();
            const ext = ((clean.split('/').pop() || '').split('.').pop() || '').toLowerCase();
            if (['mp4', 'webm', 'mov', 'avi', 'mkv'].includes(ext)) return null;
            return viewerStageUrl(fullImageUrl(p, clean.split('/').pop() || "image"), clean.split('/').pop());
        }
        const img = galleryState.images && galleryState.images[i];
        if (!img) return null;
        const ext = ((img.filename || '').split('.').pop() || '').toLowerCase();
        if (['mp4', 'webm', 'mov', 'avi', 'mkv'].includes(ext)) return null;
        const fp = (img.filepath || '').replace(/\\/g, '/');
        if (!fp) return null;
        return viewerStageUrl(fullImageUrl(fp.split('/').map(encodeURIComponent).join('/'), img.filename), img.filename, img.width, img.height);
    };
    const idx = viewerSingle ? viewerSingleIdx : viewerIndex;
    if (idx < 0) return;
    for (const off of offsets) {
        const du = urlAt(idx + off);
        if (du && !urls.includes(du)) urls.push(du);
    }
    const desired = new Set(urls);
    for (const url of _neighborPreloadUrls) {
        if (desired.has(url)) continue;
        const record = _viewerPreloadRecords.get(url);
        if (!record || !record.pending) continue;
        if (url === viewerResource.url
                || (viewerDisplayPinned && url === viewerStageUrl(viewerResource.url, viewerResource.filename))
                || record.image === viewerStageImage) continue;
        _viewerPreloadCache.delete(url);
        _viewerPreloadRecords.delete(url);
        if (record.image) {
            record.image.onload = record.image.onerror = null;
            record.image.src = '';
        }
        if (record.cancel) record.cancel();
    }
    _neighborPreloadUrls = desired;
    // display copies decode across server request threads in parallel —
    // warm those; the neighbor's original bakes into the cache when
    // the user actually opens it
    for (const du of urls) preloadViewerRaster(du, true);
}
// viewerZoom is a multiplier relative to fit-to-window (1 = fit).
// The displayed percentage is viewerFitScale * viewerZoom.
let viewerZoom = 1;
let viewerFitScale = 1;
let viewerFitWidth = 0;
let viewerFitHeight = 0;
let viewerNaturalWidth = 0;
let viewerNaturalHeight = 0;
let viewerPanX = 0;
let viewerPanY = 0;
// Zoom persistence (Gwenview ZoomMode Autofit/KeepSame/Individual,
// lib/zoommode.h + app/viewmainpage.cpp openUrls): the setting was saved
// but never consumed. State is absolute zoom (fitScale * viewerZoom, so
// KeepSame keeps the same magnification across differently-sized images,
// not the same fit-relative ratio) plus the image fraction at the
// viewport centre, so pan survives viewport/image size changes.
let _viewerZoomKey = null;
let _zoomKeepState = null;
let _viewerNavDir = 1;
function _viewerZoomMode() {
    return ["keep", "per-image"].includes(uiConfig.zoom_persistence)
        ? uiConfig.zoom_persistence : "autofit";
}
function captureViewerZoom() {
    // A video owns the stage: natural dims/fit are the previous raster's,
    // capturing them would clobber the kept zoom with a fake autofit state.
    if (document.getElementById('galleryViewerVideo')) return;
    if (!_viewerZoomKey || !(viewerNaturalWidth > 0) || !(viewerNaturalHeight > 0)
            || !(viewerFitScale > 0) || !isFinite(viewerZoom)) return;
    const viewer = document.getElementById("galleryViewer");
    const vw = (viewer && viewer.clientWidth) || window.innerWidth;
    const vh = (viewer && viewer.clientHeight) || window.innerHeight;
    const dispW = viewerNaturalWidth * viewerFitScale * viewerZoom;
    const dispH = viewerNaturalHeight * viewerFitScale * viewerZoom;
    if (!(dispW > 0) || !(dispH > 0)) return;
    const clamp01 = v => Math.min(1, Math.max(0, v));
    const state = {
        absZoom: viewerFitScale * viewerZoom,
        cx: clamp01((vw / 2 - ((vw - dispW) / 2 + viewerPanX)) / dispW),
        cy: clamp01((vh / 2 - ((vh - dispH) / 2 + viewerPanY)) / dispH),
    };
    _zoomKeepState = state;
    if (typeof _zoomMemory !== "undefined") {
        _zoomMemory.delete(_viewerZoomKey);
        _zoomMemory.set(_viewerZoomKey, state);
        while (_zoomMemory.size > 200) _zoomMemory.delete(_zoomMemory.keys().next().value);
    }
}
function applyViewerZoomPersistence() {
    // Called from revealViewer once the new fit scale is known.
    const mode = _viewerZoomMode();
    const state = mode === "keep" ? _zoomKeepState
        : mode === "per-image" && typeof _zoomMemory !== "undefined"
            ? _zoomMemory.get(_viewerZoomKey) : null;
    if (!state || !(state.absZoom > 0) || !(viewerFitScale > 0)) {
        viewerZoom = 1; viewerPanX = 0; viewerPanY = 0;
    } else {
        // Same clamps as manual zoom: floor is actual size when fit
        // upscales, else fit; ceiling 10x fit-relative.
        const abs = Math.min(10 * viewerFitScale,
            Math.max(Math.min(viewerFitScale, 1), state.absZoom));
        viewerZoom = abs / viewerFitScale;
        if (viewerZoom <= 1.001) { viewerPanX = 0; viewerPanY = 0; }
        else {
            const viewer = document.getElementById("galleryViewer");
            const vw = (viewer && viewer.clientWidth) || window.innerWidth;
            const vh = (viewer && viewer.clientHeight) || window.innerHeight;
            const dispW = viewerNaturalWidth * abs;
            const dispH = viewerNaturalHeight * abs;
            viewerPanX = vw / 2 - state.cx * dispW - (vw - dispW) / 2;
            viewerPanY = vh / 2 - state.cy * dispH - (vh - dispH) / 2;
        }
    }
    updateViewerZoomPct();
}
// The pill shows the user-applied zoom offset from fit-to-window (0 = fit).
// Only values above 0% show the pill; the % glyph is an SVG, not text.
const VIEWER_ZOOM_PCT_ICON = `<svg class="icon" viewBox="0 0 24 24" data-grid="24" stroke="currentColor" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M19 5 5 19"/><circle cx="7.5" cy="7.5" r="2.5"/><circle cx="16.5" cy="16.5" r="2.5"/></svg>`;
function updateViewerZoomPct() {
    const label = document.getElementById("galleryViewerZoom");
    if (!label) return;
    const pct = Math.round((viewerZoom - 1) * 100);
    label.innerHTML = `${pct}${VIEWER_ZOOM_PCT_ICON}`;
    label.classList.toggle('show', pct > 0);
}
function openGalleryViewer(id, force) {
    if (gallerySelectMode && !force) {
        if (_dragSuppressClick) {
            _dragSuppressClick = false;
            return;
        }
        toggleGallerySelected(id);
        return;
    }
    viewerIndex = galleryState.images.findIndex(i => i.id === id);
    if (viewerIndex < 0) return;
    // ponytail: while an image is open, server-side thumb/preview generation
    // holds — paused before this fetch can even race the display request
    _viewerOpen();
    // the viewer may page forward while browsing (boundary → next page);
    // on close we restore the page the user actually opened the viewer on,
    // otherwise the tab-switch reload surprises them with a different page
    _viewerOpenedPage = currentGalleryPage;
    const mp = document.getElementById("galleryViewerMeta");
    if (mp) mp.style.minWidth = "";
    showViewerImage(true);
    _viewerFocusIn();
}

// card checkbox: checking it (from anywhere) enters edit/select mode
function galleryCardSelectClick(id, on) {
    if (on && !gallerySelectMode) gallerySelectMode = true;
    setGallerySelected(id, on);
}

function updateSelectBar() {
    // the select bar is a floating overlay (see .gallery-select-bar in
    // style.css), not a toolbar item — showing/hiding it changes no layout,
    // so the grid never re-measures, resizes or repaints on select
    const bar = document.getElementById("gallerySelectBar");
    if (bar) bar.style.display = gallerySelectMode ? "flex" : "none";
    ["selectCopy", "selectDelete", "clearSelection"].forEach(fn => {
        const b = document.querySelector(`[data-arg="${fn}"]`);
        if (b) b.disabled = gallerySelected.size === 0;
    });
    const countEl = document.getElementById("gallerySelectCount");
    if (countEl) countEl.textContent = gallerySelected.size + " selected";
    // page button reflects state: whole page selected → it deselects
    const spBtn = document.getElementById("gallerySelectPageBtn");
    if (spBtn && galleryState.images) {
        const ids = galleryState.images.map(i => String(i.id));
        spBtn.textContent = (ids.length > 0 && ids.every(id => gallerySelected.has(id))) ? "Deselect Page" : "Select Page";
    }
    // heart = favourite-only filter normally, bulk "favourite selected" in edit mode
    const favBtn = document.getElementById("galleryFavBtn");
    if (favBtn) { favBtn.title = gallerySelectMode ? "Favorite selected" : "Favorites only"; favBtn.setAttribute("aria-label", favBtn.title); }
    const grid = document.getElementById("galleryGrid");
    if (grid) grid.classList.toggle("select-mode", gallerySelectMode);
}

function setGallerySelected(id, on) {
    id = String(id); // dataset ids are strings, API ids numeric: one key type
    if (on) {
        if (gallerySelected.has(id)) return;
        const img = galleryState.images.find(i => String(i.id) === id);
        if (!img) return;
        gallerySelected.set(id, img.filepath || "");
    } else {
        if (!gallerySelected.has(id)) return;
        gallerySelected.delete(id);
    }
    const card = document.querySelector(`.gallery-card[data-id="${CSS.escape(String(id))}"]`);
    if (card) {
        card.classList.toggle("selected", on);
        const box = card.querySelector(".gallery-card-select");
        if (box && box.checked !== on) box.checked = on;
    }
    updateSelectBar();
}

function toggleGallerySelected(id) { setGallerySelected(id, !gallerySelected.has(String(id))); }

function galleryCardContextmenu(e, id) {
    const img = galleryState.images.find(i => String(i.id) === String(id));
    const ids = [...gallerySelected.keys()].map(String);
    if (ids.length > 1 && ids.includes(String(id))) {
        const imgs = ids.map(x => galleryState.images.find(i => String(i.id) === x)).filter(Boolean);
        if (imgs.length > 1) { multiImageContextMenu(e, imgs, img); return; }
    }
    if (img) imageContextMenu(e, img);
}

function exitSelectMode() {
    gallerySelectMode = false;
    gallerySelected.clear();
    _dragPaint = false;
    _dragSuppressClick = false;
    _paintPending = false;
    updateSelectBar();
    document.querySelectorAll('#galleryGrid .gallery-card').forEach(card => card.classList.remove('selected'));
    document.querySelectorAll('#galleryGrid .gallery-card-select').forEach(b => b.checked = false);
}

async function selectCopy() {
    const paths = [...gallerySelected.values()].filter(Boolean);
    if (!paths.length) return;
    // the native backend writes the SERVER's clipboard — for a remote client
    // the copied paths are meaningless, so copy them as text instead
    const localUi = ["localhost", "127.0.0.1", "::1"].includes(location.hostname);
    if (localUi) {
        try {
            await writeClipboardPath(paths.join("\n"));
            showToast(`Copied ${paths.length} file${paths.length > 1 ? "s" : ""} to clipboard`, { icon: COPY_ICON });
        } catch (err) {
            console.error("Copy failed:", err);
            showToast("Copy failed - check server logs", { warn: true, icon: WARN_ICON, sticky: true });
        }
        return;
    }
    const text = paths.join("\n");
    try {
        await navigator.clipboard.writeText(text);
    } catch (err) {
        const holder = document.createElement('textarea');
        holder.value = text;
        holder.style.position = 'fixed';
        holder.style.opacity = '0';
        document.body.appendChild(holder);
        holder.select();
        const ok = document.execCommand('copy');
        holder.remove();
        if (!ok) { showToast("Copy failed - browser refused clipboard access", { warn: true, icon: WARN_ICON }); return; }
    }
    showToast(`Copied ${paths.length} server path${paths.length > 1 ? "s" : ""} as text`, { icon: COPY_ICON });
}

let _selectDeleting = false;
async function selectDelete() {
    if (_selectDeleting) return;
    // snapshot id->path now: the selection can change while the confirm is
    // up or deletes are in flight, and markDeleted must use the path that
    // belonged to the id we actually deleted
    const snapshot = [...gallerySelected.entries()];
    if (!snapshot.length) return;
    _selectDeleting = true;
    try {
    if (!await customConfirm(`Delete ${snapshot.length} image${snapshot.length > 1 ? "s" : ""}? This removes them from disk.`, "Delete")) return;
    let ok = 0, dedup = false;
    const failed = [];
    async function deleteOne(entry, isRetry) {
        const [id, path] = entry;
        try {
            const r = await fetch("/api/gallery/delete", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ id }) });
            const d = await r.json().catch(() => ({}));
            // a retry 404 means the first attempt landed but its response
            // was lost — the image is gone either way
            if (r.ok || (isRetry && r.status === 404)) {
                ok++; if (d.dedup_warning) dedup = true; markDeleted(path);
                return true;
            }
            if (r.status >= 500 && !isRetry) return false;  // retryable
        } catch (e) {
            console.error("Delete error", e);
            if (!isRetry) return false;  // network loss: retryable
        }
        failed.push(entry);
        return true;
    }
    async function runPass(entries, isRetry) {
        let next = 0;
        await Promise.all(Array.from({ length: Math.min(6, entries.length) }, async () => {
            while (next < entries.length) {
                const entry = entries[next++];
                if (!await deleteOne(entry, isRetry)) retryQueue.push(entry);
            }
        }));
    }
    const retryQueue = [];
    await runPass(snapshot, false);
    if (retryQueue.length) await runPass(retryQueue.splice(0), true);
    if (failed.length) {
        // keep the failures selected so Delete can be pressed again;
        // everything else leaves select mode as before
        gallerySelected.clear();
        failed.forEach(([id, path]) => gallerySelected.set(id, path));
        updateSelectBar();
    } else {
        exitSelectMode();
    }
    loadGallery();
    if (dedup) showToast(`Deleted ${ok} — duplicate-cleanup pending; Refresh will finish it`, { warn: true, icon: WARN_ICON });
    else if (failed.length) showToast(`Deleted ${ok} of ${snapshot.length} — ${failed.length} failed and stayed selected`, { warn: true, icon: WARN_ICON });
    else showToast(`Deleted ${ok} of ${snapshot.length} image${snapshot.length > 1 ? "s" : ""}`, { icon: TRASH_ICON });
    } finally { _selectDeleting = false; }
}

document.addEventListener('keydown', function(e) {
    if (e.key !== 'Escape' || !gallerySelectMode || _escBail(e)) return;
    if (capturingFullscreenKey) return;
    if (e.target.closest && e.target.closest('.gallery-page-jump, #navFilter')) return;
    const viewer = document.getElementById('galleryViewer');
    if (viewer && displayOf(viewer) === 'flex') return;
    if (_escAnyOpen('confirm', 'ctx')) return;
    if (_topEscLayerOpen()) return;
    e.preventDefault(); e.stopImmediatePropagation();
    exitSelectMode();
}, true);

// shared guard: skip keys only when the user is actually typing —
// a focused checkbox/select is NOT a text field (Del after clicking a
// gallery check must still delete, not get eaten by the INPUT guard)
function isTypingTarget(t) {
    if (!t) return false;
    if (t.isContentEditable) return true;
    if (t.tagName === 'TEXTAREA' || t.tagName === 'SELECT') return true;
    if (t.tagName === 'INPUT') return !['checkbox', 'radio', 'button', 'submit', 'range', 'file'].includes((t.type || '').toLowerCase());
    return false;
}

// gallery scroll: the grid is a div scroller, so arrow/PageUp/PageDown have
// nothing to scroll when focus sits on the page body — drive it explicitly
document.addEventListener('keydown', function(e) {
    const gal = document.getElementById('Gallery');
    if (!gal || displayOf(gal) === 'none') return;
    const viewer = document.getElementById('galleryViewer');
    if (viewer && displayOf(viewer) === 'flex') return;
    if (e.defaultPrevented) return;
    if (_escAnyOpen('galleryDropdown', 'confirm', 'datePicker', 'ctx', 'colorPop', 'customSelect', 'jxlModal')) return;
    if (isTypingTarget(e.target)) return;
    const grid = document.getElementById('galleryGrid');
    if (!grid) return;
    const page = Math.max(80, grid.clientHeight - 40);
    let delta = null;
    if (e.key === 'ArrowDown') delta = 100;
    else if (e.key === 'ArrowUp') delta = -100;
    else if (e.key === 'PageDown') delta = page;
    else if (e.key === 'PageUp') delta = -page;
    if (delta === null) return;
    e.preventDefault();
    grid.scrollBy({ top: delta, behavior: scrollBehavior() });
});

// gallery pagination: ←/→ (and a/d) turn pages when nothing else owns the keys
// (the image viewer above keeps ←/→ for next/prev image while it is open)
// While a key is held, pages render normally but with placeholder thumbs so the
// traversal stays visible without fetching previews for every page passed over.
let _galNavTimer = null;
let galleryPagingFast = false;
function galleryPageNav(page) {
    const first = _galNavTimer === null;   // single press = normal render with thumbs
    clearTimeout(_galNavTimer);
    abortGalleryPrefetch();   // only the page the user is landing on matters now
    if (!first) galleryPagingFast = true;  // key held: placeholder thumbs while traversing
    // held-key repeats abort every in-flight fetch, so renderGallery never
    // runs mid-hold — keep the page numbers moving with the presses
    galleryState.page = page;
    renderGalleryPagination(page);
    _galNavTimer = setTimeout(() => {
        _galNavTimer = null;
        if (galleryPagingFast) {
            galleryPagingFast = false;
            loadGallery(currentGalleryPage, false, true);   // settled: real thumbnails for this page
        }
    }, 200);
    loadGallery(page, false, true);
}
// viewer close may leave an arrow key auto-repeating (it was still held for
// viewer ←/→); those repeats must not silently page the gallery beneath a
// frozen repaint — swallow paging keys until the held key is released
let _viewerKeyCooldown = false;
let _viewerOpenedPage = null;
let _viewerInvoker = null;
// keyboard entry/exit for the viewer dialog: capture the opener on first
// open, focus the container (not Close — Space must stay play/pause),
// restore the opener on close
function _viewerFocusIn() {
    const viewer = document.getElementById("galleryViewer");
    if (!viewer) return;
    if (!viewer.contains(document.activeElement)) {
        const ae = document.activeElement;
        if (ae && ae !== document.body) _viewerInvoker = ae;
    }
    viewer.focus({ preventScroll: true });
}
const _pageKeys = new Set(['ArrowLeft', 'ArrowRight', 'a', 'd']);
document.addEventListener('keydown', function(e) {
    const gal = document.getElementById('Gallery');
    if (!gal || displayOf(gal) === 'none') return;
    const viewer = document.getElementById('galleryViewer');
    if (viewer && displayOf(viewer) === 'flex') return;
    if (e.defaultPrevented) return;
    if (_escAnyOpen('galleryDropdown', 'confirm', 'datePicker', 'ctx', 'colorPop', 'customSelect', 'jxlModal')) return;
    if (isTypingTarget(e.target)) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (_viewerKeyCooldown && _pageKeys.has(e.key)) {
        if (e.repeat) return;
        _viewerKeyCooldown = false;  // fresh press after close: not a repeat
    }
    let page = null;
    const k = e.key.toLowerCase();
    if (e.key === 'ArrowRight' || k === 'd') page = currentGalleryPage + 1;
    else if (e.key === 'ArrowLeft' || k === 'a') page = currentGalleryPage - 1;
    if (page === null || page < 1 || page > (galleryState.total_pages || 1)) return;
    e.preventDefault();
    galleryPageNav(page);
});
document.addEventListener('keyup', function(e) {
    if (_viewerKeyCooldown && _pageKeys.has(e.key)) _viewerKeyCooldown = false;
}, true);

// drag-paint: hold left button and sweep across cards to select/deselect
document.addEventListener('mousedown', function(e) {
    if (e.button !== 0) { _paintPending = false; return; }
    const card = e.target.closest && e.target.closest('.gallery-card');
    if (!card || !card.dataset.id || e.target.closest('.gallery-card-heart, .gallery-card-select')) {
        _dragSuppressClick = false;
        _paintPending = false;
        return;
    }
    e.preventDefault(); // block native image drag
    if (gallerySelectMode) {
        _dragPaint = true;
        _dragSelect = !gallerySelected.has(card.dataset.id);
        _dragSuppressClick = true;
        setGallerySelected(card.dataset.id, _dragSelect);
        return;
    }
    // normal mode: arm a pending paint; a plain click still opens the viewer,
    // only a real drag (threshold below) promotes into select mode
    _paintPending = true;
    _paintCard = card.dataset.id;
    _paintPt = [e.clientX, e.clientY];
}, true);

// promote an armed drag from normal mode into select mode (paint mode)
document.addEventListener('mousemove', function(e) {
    if (!_paintPending || _dragPaint) return;
    if (Math.hypot(e.clientX - _paintPt[0], e.clientY - _paintPt[1]) < 6) return;
    _paintPending = false;
    gallerySelectMode = true;
    _dragPaint = true;
    _dragSelect = !gallerySelected.has(_paintCard);
    _dragSuppressClick = true;
    setGallerySelected(_paintCard, _dragSelect);
}, true);

document.addEventListener('mouseover', function(e) {
    if (!_dragPaint || !gallerySelectMode) return;
    const card = e.target.closest && e.target.closest('.gallery-card');
    if (!card || !card.dataset.id) return;
    setGallerySelected(card.dataset.id, _dragSelect);
});

document.addEventListener('mouseup', function() { _dragPaint = false; _paintPending = false; });
window.addEventListener('blur', function() { _dragPaint = false; _paintPending = false; });

// ctrl/cmd+A: select all images on the current page (again = clear)
document.addEventListener('keydown', function(e) {
    // e.code first: WebKit can report empty/wrong e.key while Ctrl is held
    if (!((e.ctrlKey || e.metaKey) && (e.code === 'KeyA' || e.key === 'a' || e.key === 'A' || e.key === '\x01'))) return;
    const gal = document.getElementById('Gallery');
    if (!gal || displayOf(gal) === 'none') return;
    if (isTypingTarget(e.target)) return;
    const viewer = document.getElementById('galleryViewer');
    if (viewer && displayOf(viewer) === 'flex') return;
    if (_escAnyOpen('confirm', 'datePicker', 'ctx', 'colorPop', 'customSelect', 'galleryDropdown', 'jxlModal')) return;
    e.preventDefault();
    gallerySelectMode = true;
    const ids = galleryState.images.map(i => String(i.id));
    const allSelected = ids.length > 0 && ids.every(id => gallerySelected.has(id));
    if (allSelected) ids.forEach(id => gallerySelected.delete(id));
    else {
        ids.forEach(id => {
            if (gallerySelected.has(id)) return;
            const img = galleryState.images.find(i => String(i.id) === id);
            if (img) gallerySelected.set(id, img.filepath || "");
        });
    }
    renderGallery();
    updateSelectBar();
}, true);

// Del key: same action as the gallery toolbar Delete button
// (the image viewer wires its own Del while open — skip here to avoid doubles)
document.addEventListener('keydown', function(e) {
    if (e.key !== 'Delete') return;
    const gal = document.getElementById('Gallery');
    if (!gal || displayOf(gal) === 'none') return;
    if (isTypingTarget(e.target)) return;
    const viewer = document.getElementById('galleryViewer');
    if (viewer && displayOf(viewer) === 'flex') return;
    if (_escAnyOpen('confirm', 'datePicker', 'ctx', 'colorPop', 'customSelect', 'galleryDropdown', 'jxlModal')) return;
    if (!gallerySelectMode || !gallerySelected.size) return;
    e.preventDefault();
    selectDelete();
}, true);

// hover previews are muted: point them at the audio-free remux so stopping the
// video can't hit WebKitGTK's multi-second audio-pipeline teardown
// WebKitGTK bug: a <video> can wedge in `waiting` after about a second even
// though data has arrived — only pause->play wakes it. Watch for playback that
// should be moving but isn't, and do that kick automatically.
function attachVideoStallRecovery(video) {
    let lastT = -1, stuckMs = 0, kicks = 0;
    const STEP = 400;
    const timer = setInterval(() => {
        if (!video.isConnected) { clearInterval(timer); return; }
        if (video.paused || video.ended || video.seeking) { lastT = video.currentTime; stuckMs = 0; kicks = 0; return; }
        if (Math.abs(video.currentTime - lastT) > 0.01) { lastT = video.currentTime; stuckMs = 0; kicks = 0; return; }
        stuckMs += STEP;
        // is there buffered data ahead of the playhead? then it's wedged, not loading
        let ahead = 0;
        for (let i = 0; i < video.buffered.length; i++) {
            if (video.currentTime >= video.buffered.start(i) - 0.1 && video.currentTime <= video.buffered.end(i)) {
                ahead = video.buffered.end(i) - video.currentTime;
            }
        }
        const wedged = ahead > 0.3 && stuckMs >= 800;
        const longStall = stuckMs >= 4000;
        if (!wedged && !longStall) return;
        stuckMs = 0;
        kicks++;
        const t = video.currentTime;
        video.pause();
        setTimeout(() => {
            if (!video.isConnected) return;
            if (kicks > 1) { try { video.currentTime = t + 0.05; } catch (e) {} } // second kick: nudge the playhead
            video.play().catch(() => {});
        }, 50);
    }, STEP);
}

function previewImageUrl(filepath, filename) {
    return withBase(fullImageUrl(filepath, filename).replace('/api/gallery/file/', '/api/gallery/preview/'));
}

function fullImageUrl(filepath, filename) {
    // ponytail: some callers pass pre-encoded paths — normalize before encoding exactly once
    let clean = filepath || "";
    try { clean = decodeURIComponent(clean); } catch (e) {}
    return withBase(clean ? `/api/gallery/file/${clean.replace(/\\/g, '/').replace(/^\/+/, '').split('/').map(encodeURIComponent).join('/')}` : `/api/thumb_by_name/${encodeURIComponent(filename || '')}`);
}
// viewer-open fast path: the server's fit-to-screen copy (display cache),
// or '' when the URL isn't a gallery file (fallback thumbs etc.)
function displayImageUrl(fullUrl) {
    const u = stripBase(fullUrl);
    return u && u.startsWith('/api/gallery/file/')
        ? withBase(u.replace('/api/gallery/file/', '/api/gallery/display/'))
        : '';
}
// Stage-1 URL. Direct-original for every JPEG/WebP/AVIF regressed
// loading on Hanekawa's KDE/WebKitGTK machine (2026-12-31): neighbor
// preloads decoded full originals and fought the current image, and
// a warm 2560px display copy decodes ~2.5x faster than a 4000px+
// original (benchmarked headless Chromium: 6000x4000 median 923ms
// original vs 362ms display copy; 1920x1080 direct wins, no copy
// needed). So: direct only when the image is known to fit the
// display size anyway; large or unknown dims take the display copy
// (hover/neighbor warms keep that cache hot, stage 2 swaps in the
// original for zoom). PNG/JXL always display copy.
function viewerDirectRaster(url, filename) {
    return /\.(jpe?g|webp|avif)(\?|#|$)/i.test(url || '')
        || /\.(jpe?g|webp|avif)$/i.test(filename || '');
}
function viewerStageUrl(fullUrl, filename, width, height) {
    if (!fullUrl) return '';
    const fits = Number(width) > 0 && Number(height) > 0
        && Math.max(Number(width), Number(height)) <= 2560;
    return (fits && viewerDirectRaster(fullUrl, filename))
        ? fullUrl : (displayImageUrl(fullUrl) || fullUrl);
}
function galleryThumbUrl(fp) {
    return fp ? withBase(`/api/gallery/thumb/${String(fp).replace(/\\/g, '/').replace(/^\/+/, '').split('/').map(encodeURIComponent).join('/')}`) : '';
}
// deleted this session: the browser may still hold a day-fresh cached copy of
// the old max-age responses, so a 200 from cache must not reopen them
const deletedPaths = new Set();
const deletedNames = new Set();
function normPath(p) {
    let s = String(p || "");
    try { s = decodeURIComponent(s); } catch (e) {}
    return s.replace(/\\/g, "/");
}
function markDeleted(path, name) {
    if (path) deletedPaths.add(normPath(path));
    else if (name) deletedNames.add(name);
}
function isDeleted(path, name) {
    return !!((path && deletedPaths.has(normPath(path))) || (name && deletedNames.has(name)));
}
function galleryPathFromUrl(url) {
    const prefix = "/api/gallery/file/";
    const u = stripBase(url);
    return u && u.startsWith(prefix) ? normPath(u.slice(prefix.length)) : "";
}
function openFullImage(filepath, filename, el) {
    if (isDeleted(filepath, filename)) { showToast("Image was deleted", { warn: true, icon: WARN_ICON }); return; }
    const url = fullImageUrl(filepath, filename);
    // log images and history cards: hand the viewer their siblings so ←/→ walks them
    let list = null, idx = -1;
    const box = el && el.closest ? (el.closest('.console-log') || el.closest('#imageHistoryUI')) : null;
    if (box && filepath) {
        const imgs = [...box.querySelectorAll('img[data-ofi]')];
        idx = imgs.indexOf(el);
        if (idx >= 0) list = imgs.map(i => i.dataset.ofi);
    }
    // always use the in-app viewer — new tabs don't exist in the desktop app
    const rating = el && el.closest ? (el.closest('.image-card-log')?.dataset.rating || "") : "";
    openViewerSingle(url, filename || "image", list, idx, list && box.id ? box.id : null, rating);
}

let viewerSingle = false;
let viewerSingleList = [];
let viewerSingleIdx = -1;
let viewerSingleUrl = "";
let viewerSingleFilename = "";
// log/history box the viewer was opened from — lets steps re-read the live
// DOM so images downloaded after open stay reachable
let viewerSingleBoxId = null;
// removing a <video> from the DOM does not stop it: a detached element
// keeps decoding/playing (invisible audio) and its canplay can start it
function teardownGalleryVideo(wrap) {
    if (!wrap) return;
    const v = wrap.querySelector('video');
    if (v) { try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {} }
    wrap.remove();
}
let viewerPendingBlur = null;
let viewerStageFresh = false;
function queueViewerBlur(rating, revealDirect) {
    viewerPendingBlur = { rating: rating, revealDirect: !!revealDirect };
}
function commitViewerBlur(force) {
    if (!force && !viewerStageFresh) return;
    viewerStageFresh = false;
    if (!viewerPendingBlur) return;
    const pending = viewerPendingBlur;
    viewerPendingBlur = null;
    applyViewerBlur(pending.rating);
    if (pending.revealDirect && viewerBlurActive()) {
        document.getElementById("galleryViewer").classList.add("viewer-unblurred");
    }
}
function applyViewerBlur(rating) {
    const viewer = document.getElementById("galleryViewer");
    if (!viewer) return;
    viewer.classList.toggle("is-nsfw", ratingBlurred(rating));
    viewer.classList.remove("viewer-unblurred");
}
function viewerBlurActive() {
    const viewer = document.getElementById("galleryViewer");
    return !!(galleryBlurNsfw && viewer && viewer.classList.contains("is-nsfw")
        && !viewer.classList.contains("viewer-unblurred"));
}
function viewerSingleRating(entry, boxId) {
    const box = boxId ? document.getElementById(boxId) : null;
    if (!box || !entry) return "";
    const img = [...box.querySelectorAll('img[data-ofi]')].find(i => i.dataset.ofi === entry);
    const card = img && img.closest('.image-card-log');
    return card ? (card.dataset.rating || "") : "";
}
function refreshViewerBlur() {
    const viewer = document.getElementById("galleryViewer");
    if (!viewer || displayOf(viewer) === "none") return;
    if (viewerSingle) {
        applyViewerBlur(viewerSingleRating(viewerSingleList[viewerSingleIdx], viewerSingleBoxId));
    } else {
        applyViewerBlur(getGalleryImageRating(galleryState.images[viewerIndex]));
    }
    viewerPendingBlur = null;
}
// Viewer resource: tracks the in-flight raster load (URL, generation, abort).
let viewerResource = {
    url: null,
    filename: null,
    objectUrl: null,
    loadPromise: null,
    abortController: null,
    generation: 0
};
let viewerStage2Trigger = null;
function clearViewerResource() {
    if (viewerStage2Trigger) {
        const cancel = viewerStage2Trigger.cancel;
        viewerStage2Trigger = null;
        if (cancel) cancel();
    }
    clearViewerFitRaster();
    viewerAnimatedRaster = false;
    viewerDisplayPinned = false;
    const r = viewerResource;
    if (r.abortController) { try { r.abortController.abort(); } catch (e) {} r.abortController = null; }
    r.generation++;
    r.loadPromise = null;
    if (r.objectUrl) { try { URL.revokeObjectURL(r.objectUrl); } catch (e) {} r.objectUrl = null; }
    r.url = null;
    r.filename = null;
}
// shared decode cache: URL -> Promise<Image> (loaded + decoded once, reused by
// neighbor prefetch and the actual display load; bounded so long sessions
// don't retain every image)
const _viewerPreloadCache = new Map();
const _viewerPreloadRecords = new Map();
function preloadViewerRaster(url, lowPriority) {
    if (!url) return Promise.resolve(null);
    const hit = _viewerPreloadCache.get(url);
    if (hit) {
        _viewerPreloadCache.delete(url); _viewerPreloadCache.set(url, hit);
        return hit;
    }
    const record = { image: null, pending: true, cancelled: false };
    const p = new Promise(resolve => {
        const image = new Image();
        // cancelled flag: eviction resolves null even if load/decode
        // completes afterwards — a cancelled entry never hands back a bitmap
        record.cancel = () => { if (!record.cancelled) { record.cancelled = true; resolve(null); } };
        record.image = image;
        if (lowPriority) { try { image.fetchPriority = 'low'; } catch (e) {} image.decoding = 'async'; }
        image.onload = () => { if (!record.cancelled) resolve(image); };
        image.onerror = () => resolve(null);
        image.src = url;
    }).then(async image => {
        if (record.cancelled) { record.pending = false; return null; }
        if (image && image.decode) { try { await image.decode(); } catch (e) {} }
        record.pending = false;
        if (record.cancelled) return null;
        if (_viewerPreloadRecords.get(url) === record) {
            if (!image) { _viewerPreloadCache.delete(url); _viewerPreloadRecords.delete(url); }
            trimViewerCaches();
        }
        return image;
    });
    _viewerPreloadRecords.set(url, record);
    _viewerPreloadCache.set(url, p);
    trimViewerCaches(url); // never evict the just-inserted pending entry
    return p;
}
function loadViewerRaster(url, filename, width, height) {
    const viewerImg = document.getElementById("galleryViewerImg");
    if (viewerImg) viewerImg.alt = filename || "image";
    // ponytail: single owner — abort the previous load, drop its Blob, revoke its URL
    clearViewerResource();
    viewerStageFresh = false;
    const generation = viewerResource.generation;
    viewerResource.url = url;
    viewerResource.filename = filename || "image";
    viewerAnimatedRaster = viewerAnimatedByExt(url, filename);
    viewerDisplayPinned = true;
    const controller = new AbortController();
    viewerResource.abortController = controller;
    // the display img (video/fallback shell) and the canvas both stay hidden
    // until revealViewer has a decoded image to paint
    viewerImg.style.display = 'none';

    // revealViewer paints the loaded image into the viewer canvas and retakes
    // the fit box from its real intrinsic dims; no reveal race (the canvas
    // draws atomically once decoded). Stage 1 is the server's display-size
    // copy; stage 2 swaps in the original for full-res zooming. Same aspect
    // ratio and the same uncapped fit → the box never moves.
    let painted = false;
    const revealViewer = async (src, keepZoom, prebuilt) => {
        const image = prebuilt || await preloadViewerRaster(src);
        if (generation !== viewerResource.generation || controller.signal.aborted) return;
        if (!image || !image.naturalWidth) throw new Error("Image load failed");
        viewerStageImage = image; window.viewerStageImage = image;
        viewerStageFresh = true;
        painted = true;
        viewerNaturalWidth = image.naturalWidth;
        viewerNaturalHeight = image.naturalHeight;

        const fitViewer = document.getElementById("galleryViewer");
        const availableWidth = fitViewer?.clientWidth || window.innerWidth;
        const availableHeight = fitViewer?.clientHeight || window.innerHeight;

        // Fit-to-window: uniform scale filling the viewport on one axis.
        // No 1x cap: capping at native/display-copy pixels left smaller
        // images floating small in a big window (user report).
        viewerFitScale = viewerNaturalWidth && viewerNaturalHeight
            ? Math.min(availableWidth / viewerNaturalWidth, availableHeight / viewerNaturalHeight)
            : 1;

        viewerFitWidth = viewerNaturalWidth * viewerFitScale;
        viewerFitHeight = viewerNaturalHeight * viewerFitScale;

        if (!keepZoom) applyViewerZoomPersistence();

        if (keepZoom) {
            // Register before painting; manual zoom builds only its needed sample.
            const detail = viewerDetailFor(url);
            if (!detail || detail.img !== image) {
                viewerDetailCache.set(url, { img: image, third: null, sixth: null });
                trimViewerCaches();
            }
        }
        viewerShowCanvas();
        setViewerTransform(viewerPanX, viewerPanY);
    };
    const p = (async () => {
        // Probes and first paint race in parallel (Gwenview starts the
        // decode immediately; serial sniff -> pixels -> display stacked
        // two round-trips before any byte of the image was requested).
        // Reveal still waits for the animated/deep verdicts, so an
        // animated or HDR image never paints the wrong path — the
        // speculative decode just lands in the shared cache.
        const stageUrl = viewerStageUrl(url, filename, width, height);
        const firstPromise = preloadViewerRaster(stageUrl);
        const sniffPromise = viewerAnimatedRaster
            ? Promise.resolve(true) : sniffViewerAnimated(url, filename);
        const pixelsPromise = fetchViewerPixels(url, 2560, controller.signal)
            .catch(e => { if (e && e.name === 'AbortError') throw e; return null; });
        // animated WebP/APNG behind .webp/.png names: sniff header bytes
        // before any reveal, or the canvas freezes them on frame 0.
        // Generation guard: a flip during the probe retires this load.
        const animated = await sniffPromise;
        if (generation !== viewerResource.generation || controller.signal.aborted) return null;
        viewerAnimatedRaster = animated;
        if (animated) {
            // original only, live <img> path; no display copy, no stage 2
            viewerDisplayPinned = false;
            const full = await preloadViewerRaster(url);
            if (generation !== viewerResource.generation || controller.signal.aborted) return null;
            if (!full) throw new Error("Image load failed");
            await revealViewer(url, false);
            return null;
        }
        // Deep/wide/HDR stills: server-decoded float pixels, never the
        // browser's truncating <img> decode. 204 (plain sRGB 8-bit)
        // falls through to the display-copy flow below, unchanged.
        const pxStage = await pixelsPromise;
        if (generation !== viewerResource.generation || controller.signal.aborted) return null;
        if (pxStage) {
            await revealViewer(url, false, pxStage);
            if (!pxStage._pixelMeta.full) {
                // settle before the full-size float fetch, same as stage 2
                await new Promise(res => {
                    let settled = false;
                    const done = () => {
                        if (settled) return;
                        settled = true;
                        clearTimeout(timer);
                        if (viewerStage2Trigger === trigger) viewerStage2Trigger = null;
                        res();
                    };
                    const timer = setTimeout(done, 650);
                    const trigger = () => done();
                    trigger.cancel = () => {
                        if (settled) return;
                        settled = true;
                        clearTimeout(timer);
                        res();
                    };
                    viewerStage2Trigger = trigger;
                });
                if (generation !== viewerResource.generation || controller.signal.aborted) return null;
                const pxFull = await fetchViewerPixels(url, 0, controller.signal)
                    .catch(e => { if (e && e.name === 'AbortError') throw e; return null; });
                if (generation !== viewerResource.generation || controller.signal.aborted) return null;
                if (pxFull) {
                    await revealViewer(url, true, pxFull);
                } else {
                    // Over the 64 MP float cap: tiled <img> deep zoom.
                    const full = await preloadViewerRaster(url);
                    if (generation !== viewerResource.generation || controller.signal.aborted) return null;
                    if (full) await revealViewer(url, true);
                }
            }
            viewerDisplayPinned = false;
            trimViewerCaches();
            return null;
        }
        // stage 1: direct original for browser-native formats, small
        // display copy otherwise — already decoding since the probes
        // started above.
        const dispUrl = stageUrl === url ? '' : stageUrl;
        const first = await firstPromise;
        if (generation !== viewerResource.generation || controller.signal.aborted) return null;
        if (!first) throw new Error("Image load failed");
        await revealViewer(stageUrl, false);
        // stage 2: the original, so zooming uses true pixels. Wait briefly
        // first: a fast flip would otherwise start a multi-second main-thread
        // decode per visited image — those pile up and freeze the gallery
        // after the viewer closes. Only the image the user actually settles
        // on decodes; abort/generation checks skip the rest.
        if (dispUrl && dispUrl !== url) {
            // Server flags display copies that ARE the full-size original
            // (identical bytes to stage 2): skip the second full decode.
            let displayFull = false;
            try {
                const headResp = await fetch(dispUrl, { method: 'HEAD', signal: controller.signal });
                displayFull = headResp.headers.get('x-rems-display-full') === '1';
            } catch (e) { /* fall through to stage 2 */ }
            if (generation !== viewerResource.generation || controller.signal.aborted) return null;
            if (!displayFull) await new Promise(res => {
                let settled = false;
                const done = () => {
                    if (settled) return;
                    settled = true;
                    clearTimeout(timer);
                    if (viewerStage2Trigger === trigger) viewerStage2Trigger = null;
                    res();
                };
                const timer = setTimeout(done, 650);
                const trigger = () => done();
                trigger.cancel = () => {
                    if (settled) return;
                    settled = true;
                    clearTimeout(timer);
                    res();
                };
                viewerStage2Trigger = trigger;
            });
            if (!displayFull) {
                if (generation !== viewerResource.generation || controller.signal.aborted) return null;
                const full = await preloadViewerRaster(url);
                if (generation !== viewerResource.generation || controller.signal.aborted) return null;
                if (!full) throw new Error("Image load failed");
                await revealViewer(url, true);
            }
            // stage 2 landed (or display WAS the original): the display
            // copy is no longer pinned and can be evicted for neighbors
            viewerDisplayPinned = false;
            trimViewerCaches();
        }
        return null;
    })().catch((err) => {
        if (generation === viewerResource.generation && err && err.name !== "AbortError") {
            // stage 2 (original) can fail to decode after stage 1 already
            // painted — the picture IS on screen, so don't toast a failure;
            // console keeps the detail for format debugging
            if (painted) {
                console.warn("Original failed to decode; display copy stays:", err);
                return Promise.resolve();
            }
            viewerPendingBlur = null;
            viewerStageFresh = false;
            let msg2 = err.message || "Image load failed";
            return Promise.resolve().then(async () => {
                try {
                    const r = await fetch(url, { method: "HEAD", signal: controller.signal });
                    if (r.status) msg2 = r.status === 404 ? "image was deleted" : "Image load failed (" + r.status + ")";
                } catch (e) {}
                showToast("Failed to load image: " + msg2, { warn: true, icon: WARN_ICON });
            }).then(() => { throw err; });
        }
        throw err;
    });
    viewerResource.loadPromise = p;
    p.catch(() => {});
    return p;
}
function openViewerSingle(url, filename, list, idx, boxId, rating) {
    // ←/→ lands here directly: block a path deleted this session even when
    // the browser serves it from cache
    const dp = galleryPathFromUrl(url);
    if (dp && deletedPaths.has(dp)) { showToast("Image was deleted", { warn: true, icon: WARN_ICON }); return; }
    const viewer = document.getElementById("galleryViewer");
    const viewerImg = document.getElementById("galleryViewerImg");
    // switching inside an already-open single viewer must hold the current
    // frame and the ±1 preload cache — full teardown would blank the canvas
    // and drop the neighbor warm right before it's needed. Gallery mode has
    // always switched without tearing down (showViewerImage); this matches it.
    const reSwitch = viewerSingle && displayOf(viewer) !== 'none';
    const _invoker = !reSwitch && document.activeElement !== document.body ? document.activeElement : null;
    if (!reSwitch) {
        closeGalleryViewer();
        if (_invoker) _viewerInvoker = _invoker;
        _viewerOpen();  // single-log opens own the decode cores too
    }
    viewerSingle = true;
    viewerSingleBoxId = boxId || null;
    viewerSingleList = Array.isArray(list) && idx >= 0 ? list : [];
    viewerSingleIdx = viewerSingleList.length ? idx : -1;
    viewerSingleUrl = url;
    viewerSingleFilename = filename || "image";
    viewer.classList.add("single");
    viewer.classList.toggle("has-list", viewerSingleList.length > 1);
    // hold the previous frame's blur state until this image actually paints
    queueViewerBlur(rating, !reSwitch);
    // leftovers a skipped teardown would strand (same as showViewerImage)
    teardownGalleryVideo(viewer.querySelector('.gallery-video-wrap'));
    viewerDrag.active = false;
    captureViewerZoom();
    _viewerZoomKey = galleryPathFromUrl(url) || url;
    viewerZoom = 1;
    const ext = ((filename || "").split('.').pop() || "").toLowerCase();
    if (['mp4', 'webm', 'mov', 'avi', 'mkv'].includes(ext)) {
        // abort any in-flight raster load — its late reveal would paint the
        // canvas over the video (gallery's video path clears too, at 6495)
        clearViewerResource();
        viewerImg.style.display = 'none';
        // the canvas holds the previous raster — hide it so the video owns the stage
        const cv = document.getElementById("galleryViewerCanvas");
        if (cv) cv.style.display = 'none';
        const wrap = document.createElement('div');
        wrap.className = 'gallery-video-wrap';
        const video = document.createElement('video');
        video.id = 'galleryViewerVideo';
        video.src = url;
        video.controls = true;
        // no autoplay: WebKit kickstarts playback during the initial buffer
        // and wedges in `waiting` — the user then needs pause->play to recover
        video.preload = 'auto';
        attachVideoStallRecovery(video);
        wrap.appendChild(video);
        viewer.insertBefore(wrap, viewerImg.nextSibling);
        commitViewerBlur(true);
    } else {
        loadViewerRaster(url, filename || "image");
    }
    const metaPanel = document.getElementById("galleryViewerMeta");
    if (metaPanel) {
        const emptyEntry = { filename: filename, filepath: "", site: "", tags: {} };
        // one generation per open: a slow lookup that returns after the user
        // already flipped to another image must not paint over it (and its
        // fetch is aborted, so rapid flipping never piles up requests)
        const gen = ++viewerMetaGen;
        const fillMeta = (entry) => {
            if (gen !== viewerMetaGen) return;
            renderViewerMeta(entry, galleryPathFromUrl(viewerSingleUrl));
        };
        const lookup = () => {
            if (typeof imageHistory === "undefined") return null;
            const hit = imageHistory.find(i => i.filename === filename);
            if (hit) return hit;
            // auto-JXL renames the file (and its history row) right after the
            // log card carried the original extension — match the twin by stem
            const stem = (filename || "").replace(/\.[^.]+$/, "");
            return stem && stem !== filename ? imageHistory.find(i => (i.filename || "").replace(/\.[^.]+$/, "") === stem) || null : null;
        };
        // paint now, synchronously: the previous image's tags are gone the
        // moment this one opens — found-with-dims keeps an instant hit free
        // of any fetch
        const found = lookup();
        if (found && Number(found.width) > 0 && Number(found.height) > 0) fillMeta(found);
        else fillMeta(emptyEntry);
        // targeted row fetch: an indexed SQLite read, so the tag box fills
        // within a few ms even when the row is outside the loaded page
        if (viewerMetaAbort) viewerMetaAbort.abort();
        const ac = viewerMetaAbort = new AbortController();
        const fetchRow = (name) => {
            const p = new URLSearchParams({ filename: name });
            const fp = galleryPathFromUrl(viewerSingleUrl);
            if (fp) p.set("filepath", fp);
            return fetch("/api/image_history/lookup?" + p.toString(), { signal: ac.signal })
                .then(r => r.ok ? r.json() : null)
                .catch(() => null);
        };
        fetchRow(filename).then(row => {
            if (gen !== viewerMetaGen) return;
            if (row && row.filename) { fillMeta(row); return; }
            // JXL twin: the row was renamed after the card was made
            const stem = (filename || "").replace(/\.[^.]+$/, "");
            if (!stem || stem === filename) return;
            fetchRow(stem).then(row2 => {
                if (gen !== viewerMetaGen) return;
                if (row2 && row2.filename) fillMeta(row2);
            });
        });
    }
    viewer.style.display = 'flex';
    updateViewerNav();
    prefetchViewerNeighbors();
    if (typeof filmstripSync === 'function') filmstripSync();
    if (!reSwitch) _viewerFocusIn();
}
function viewerMetaHtml(img, tagsClickable) {
    let tagsHtml = renderCategorizedTags(img.tags || {}, tagsClickable, img);
    let ratingHtml = "";
    let _viewerTd = normalizeTags(img.tags || {});
    let _viewerAllTags = [];
    TAG_CATEGORIES.forEach(c => { if (_viewerTd[c]) _viewerAllTags.push(..._viewerTd[c]); });
    let pLow = ((img.filepath || "") + " " + _viewerAllTags.join(' ')).toLowerCase();
    let vSiteLower = (img.site || "").toLowerCase();
    const _cr = classifyRating(pLow, vSiteLower);
    if (_cr) {
        ratingHtml = `<span style="background:${_cr.bg}; color:${_cr.fg}; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: bold;">${_cr.label}</span>`;
    }
    let _srcLabels = (Array.isArray(img.sources) && img.sources.length ? img.sources : [img.site])
        .filter(Boolean).map(siteLabel);
    let siteBadge;
    if (_srcLabels.length > 1) {
        siteBadge = `<span data-collapsed="${_srcLabels.length} sources" data-list="${escapeHtml(_srcLabels.join(', '))}" data-open="0" data-action="toggle-source-box" title="Click to show all sources" style="background: var(--accent-color); color: #000; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: bold; text-transform: uppercase; cursor: pointer;">${_srcLabels.length} sources</span>`;
    } else {
        siteBadge = `<span style="background: var(--accent-color); color: #000; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: bold; text-transform: uppercase;">${escapeHtml(_srcLabels[0] || siteLabel(img.site))}</span>`;
    }
    let artistName = (img.tags?.artist || [])[0] || "";
    let artistHtml = artistName ? `<span data-action="search-tag" data-ctx="tag-ctx" data-arg="${escapeHtml(artistName)}" data-arg2="${escapeHtml(img.site || "")}" style="background:rgba(255,140,0,0.15); color:#e67e00; padding: 4px 10px; border-radius: 20px; font-size: 12px; font-weight: bold; cursor: pointer; border: 1px solid rgba(255,140,0,0.4);">${escapeHtml(cleanTagDisplay(artistName))}</span>` : "";

    return `
    <div class="g-meta-header">
    <div class="g-meta-title"><span class="g-expand-hint" style="margin-left:0;">Hover to see tags ${ICON_CHEV_D}</span></div>
    <div class="g-meta-badges">${artistHtml} ${siteBadge} ${ratingHtml}</div>
    </div>
    <div class="g-meta-tags">${tagsHtml}</div>
    `;
}
function toggleSourceBox(el) {
    const open = el.dataset.open === "1";
    el.textContent = open ? el.dataset.collapsed : el.dataset.list;
    el.dataset.open = open ? "0" : "1";
}
let _metaFillSeq = 0;
function renderViewerMeta(entry, filepath) {
    // one paint only: the file's embedded site is read BEFORE the panel
    // renders, so the badge never flashes from a folder-derived site to the
    // real one. Files without metadata (or videos) keep the stored row's site.
    const mp = document.getElementById("galleryViewerMeta");
    const fav = document.getElementById("galleryViewerFav");
    if (!mp) return;
    const seq = ++_metaFillSeq;
    const paint = (site) => {
        if (seq !== _metaFillSeq) return;
        // ratchet the collapsed width to the previous content so switching to
        // a shorter title cannot snap the panel narrower mid-browse
        const prevW = mp.getBoundingClientRect().width;
        mp.innerHTML = viewerMetaHtml(Object.assign({}, entry, { site: site }), true);
        if (prevW) mp.style.minWidth = Math.min(prevW, 560, window.innerWidth * 0.92) + "px"; // cap at collapsed-capsule width: ratcheting an expanded panel's width would keep the capsule huge
        if (fav) fav.innerHTML = heartIcon(!!entry.favourite);
    };
    const ext = ((filepath || "").split('.').pop() || "").toLowerCase();
    if (!filepath || ['mp4', 'webm', 'mov', 'avi', 'mkv'].includes(ext)) return paint(entry.site);
    fetch("/api/gallery/embedded_site?filepath=" + encodeURIComponent(filepath))
        .then(r => r.ok ? r.json() : null)
        .then(d => paint(d && d.site ? d.site : entry.site))
        .catch(() => paint(entry.site));
}
function showViewerImage(revealDirect) {
    const viewer = document.getElementById("galleryViewer");
    viewer.classList.remove("single");
    viewerSingle = false;
    const viewerImg = document.getElementById("galleryViewerImg");
    const img = galleryState.images[viewerIndex];
    if (!img) return closeGalleryViewer();
    captureViewerZoom();
    _viewerZoomKey = (img.filepath || img.id || img.filename || "") + "";
    viewerImg.alt = img.filename || "image";
    // hold the previous frame's blur state until this image actually paints
    queueViewerBlur(getGalleryImageRating(img), revealDirect);
    teardownGalleryVideo(document.querySelector('.gallery-video-wrap'));
    const safeFp = (img.filepath || '').replace(/\\/g, '/');
    const fullSrc = safeFp ? withBase(`/api/gallery/file/${safeFp.replace(/^\/+/, '').split('/').map(encodeURIComponent).join('/')}`) : '';
    const ext = ((img.filename || '').split('.').pop() || '').toLowerCase();
    const isVideo = ['mp4','webm','mov','avi','mkv'].includes(ext);
    viewerImg.className = '';
    viewerImg.style.transform = '';
    viewerImg.style.transformOrigin = '';
    if (isVideo) {
        // videos own their layout; drop raster leftovers
        viewerImg.style.position = '';
        viewerImg.style.left = '';
        viewerImg.style.top = '';
        viewerImg.style.width = '';
        viewerImg.style.height = '';
        viewerImg.style.maxWidth = '';
        viewerImg.style.maxHeight = '';
    }
    viewerDrag.active = false;
    const zl = document.getElementById("galleryViewerZoom");
    zl.innerHTML = `0${VIEWER_ZOOM_PCT_ICON}`;
    zl.classList.remove('show');
    viewerZoom = 1;
    if (isVideo) {
        clearViewerResource();
        viewerImg.style.display = 'none';
        const _vc = document.getElementById("galleryViewerCanvas");
        if (_vc) _vc.style.display = 'none';
        teardownGalleryVideo(document.querySelector('.gallery-video-wrap'));
        const wrap = document.createElement('div');
        wrap.className = 'gallery-video-wrap';
        const video = document.createElement('video');
        video.id = 'galleryViewerVideo';
        video.poster = galleryThumbUrl(safeFp);
        video.src = fullSrc;
        const ctrls = document.createElement('div');
        ctrls.className = 'gallery-video-ctrls';
        ctrls.innerHTML = `<button class="gv-play-btn" title="Play/Pause (Space)" aria-label="Play or pause">${ICON_PLAY}</button><div class="gv-progress-wrap" title="Seek (arrow keys, J/L)" tabindex="0" role="slider" aria-label="Seek" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" aria-valuetext="0:00 of 0:00"><div class="gv-progress"><div class="gv-progress-fill"></div><div class="gv-progress-thumb"></div></div></div><span class="gv-time">0:00 / 0:00</span><button class="gv-vol-btn" title="Mute (click)" aria-label="Mute or unmute">${ICON_VOL_2}</button><input type="range" class="gv-vol-slider" min="0" max="1" step="0.05" value="1" title="Volume" aria-label="Volume">`;
        wrap.append(video, ctrls);
        viewer.insertBefore(wrap, viewerImg.nextSibling);
        commitViewerBlur(true);
        const playBtn = ctrls.querySelector('.gv-play-btn');
        const progressFill = ctrls.querySelector('.gv-progress-fill');
        const progressThumb = ctrls.querySelector('.gv-progress-thumb');
        const progressWrap = ctrls.querySelector('.gv-progress-wrap');
        const timeEl = ctrls.querySelector('.gv-time');
        const volBtn = ctrls.querySelector('.gv-vol-btn');
        const volSlider = ctrls.querySelector('.gv-vol-slider');
        function fmt(t) { if (!isFinite(t) || t < 0) t = 0; const m = Math.floor(t/60); const s = Math.floor(t%60); return m+':'+(s<10?'0':'')+s; }
        function syncSeekAria() {
            const pct = video.duration && isFinite(video.duration) ? Math.round(video.currentTime / video.duration * 100) : 0;
            progressWrap.setAttribute('aria-valuenow', String(pct));
            progressWrap.setAttribute('aria-valuetext', fmt(video.currentTime) + ' of ' + fmt(video.duration));
        }
        video.addEventListener('loadedmetadata', () => { timeEl.textContent = '0:00 / '+fmt(video.duration); syncSeekAria(); });
        video.addEventListener('timeupdate', () => { const pct = video.duration ? (video.currentTime/video.duration*100) : 0; progressFill.style.width = pct+'%'; progressThumb.style.left = pct+'%'; timeEl.textContent = fmt(video.currentTime)+' / '+fmt(video.duration); syncSeekAria(); });
        function togglePlay() { if (video.paused || video.ended) video.play(); else video.pause(); }
        // icon follows the element state (play/pause events), not a manual write
        function syncPlayIcon() { playBtn.innerHTML = (video.paused || video.ended) ? ICON_PLAY : ICON_PAUSE; }
        playBtn.onclick = togglePlay;
        video.onclick = () => { togglePlay(); showCtrls(); };
        video.addEventListener('play', syncPlayIcon);
        video.addEventListener('pause', syncPlayIcon);
        video.addEventListener('ended', syncPlayIcon);
        // control bar: wakes on mouse activity, hides after 2.5s only while playing
        let gvHideTimer = null;
        function showCtrls() {
            ctrls.classList.add('gv-show');
            clearTimeout(gvHideTimer);
            if (!video.paused && !video.ended) gvHideTimer = setTimeout(() => {
                // keyboard users tabbing through the bar must not lose it
                if (!ctrls.contains(document.activeElement)) ctrls.classList.remove('gv-show');
            }, 2500);
        }
        wrap.addEventListener('mousemove', showCtrls);
        ctrls.addEventListener('focusin', showCtrls);
        video.addEventListener('play', showCtrls);
        video.addEventListener('pause', () => { clearTimeout(gvHideTimer); ctrls.classList.add('gv-show'); });
        showCtrls();
        // seek: WebKit blanks the video element while it fetches/decodes the
        // jumped-to frame — hold a snapshot of the last good frame over it and
        // only swap once the new frame is actually presented
        let gvSnap = null, gvSeekId = 0;
        function gvHoldOff() {
            if (gvSnap) gvSnap.classList.remove('gv-hold');
            video.style.visibility = '';
        }
        function seekTo(frac) {
            if (!isFinite(video.duration) || video.duration <= 0) return;
            frac = Math.min(1, Math.max(0, frac));
            gvSeekId++;
            const id = gvSeekId;
            try {
                if (!gvSnap) {
                    gvSnap = document.createElement('canvas');
                    gvSnap.className = 'gv-snapshot';
                    wrap.appendChild(gvSnap);
                }
                if (video.videoWidth > 0) {
                    gvSnap.width = video.videoWidth;
                    gvSnap.height = video.videoHeight;
                    const gctx = gvSnap.getContext('2d');
                    gctx.drawImage(video, 0, 0);
                    // force the draw to materialize before the video blanks
                    gctx.getImageData(0, 0, 1, 1);
                    const r = video.getBoundingClientRect();
                    gvSnap.style.left = r.left + 'px';
                    gvSnap.style.top = r.top + 'px';
                    gvSnap.style.width = r.width + 'px';
                    gvSnap.style.height = r.height + 'px';
                    gvSnap.classList.add('gv-hold');
                    // hide the video layer itself: a composited media layer
                    // can paint above page content regardless of z-index
                    video.style.visibility = 'hidden';
                }
            } catch (e) { /* no decodable frame to hold — just seek */ }
            const onSeeked = () => {
                video.removeEventListener('seeked', onSeeked);
                if (id !== gvSeekId) return; // superseded by a newer jump
                const release = () => { if (id === gvSeekId) gvHoldOff(); };
                // seeked = data ready; wait until the new frame is actually
                // presented, else the overlay drops one frame too early
                if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(() => requestAnimationFrame(release));
                else requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(release)));
                // bounded: never strand a hidden video if rVFC goes silent
                setTimeout(release, 1000);
            };
            video.addEventListener('seeked', onSeeked);
            video.currentTime = frac * video.duration;
        }
        // playback flowing = real frames on screen — never strand the overlay
        video.addEventListener('play', () => { if (!video.seeking) gvHoldOff(); });
        progressWrap.onclick = (e) => { const r = progressWrap.getBoundingClientRect(); seekTo((e.clientX - r.left) / r.width); };
        // keyboard seek: arrows step 5s (Shift 30s), Home/End jump to the
        // ends. The viewer's global arrow handler yields to this control.
        progressWrap.addEventListener('keydown', (e) => {
            if (!isFinite(video.duration) || video.duration <= 0) return;
            const step = e.shiftKey ? 30 : 5;
            let target = null;
            if (e.key === 'ArrowRight' || e.key === 'ArrowUp') target = video.currentTime + step;
            else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') target = video.currentTime - step;
            else if (e.key === 'PageUp') target = video.currentTime + 30;
            else if (e.key === 'PageDown') target = video.currentTime - 30;
            else if (e.key === 'Home') target = 0;
            else if (e.key === 'End') target = video.duration;
            if (target === null) return;
            e.preventDefault(); e.stopPropagation();
            seekTo(target / video.duration);
            showCtrls();
        });
        function syncVolIcon() { volBtn.innerHTML = (video.muted || video.volume == 0) ? ICON_VOL_X : video.volume < 0.5 ? ICON_VOL_1 : ICON_VOL_2; }
        volBtn.onclick = () => { video.muted = !video.muted; };
        volSlider.oninput = () => { video.muted = false; video.volume = Number(volSlider.value); };
        video.addEventListener('volumechange', () => { volSlider.value = video.volume; syncVolIcon(); });
        syncVolIcon();
        // start only once there is enough data — play() straight after setting
        // src is what wedges WebKitGTK in `waiting`
        video.preload = 'auto';
        video.addEventListener('canplay', () => { if (video.isConnected && video.paused && !video.ended) video.play().catch(() => {}); }, { once: true });
        attachVideoStallRecovery(video);
    } else if (fullSrc) { loadViewerRaster(fullSrc, img.filename, img.width, img.height); }
    else { clearViewerResource(); viewerImg.removeAttribute('src'); viewerImg.style.display = 'none'; commitViewerBlur(true); }
    { const f = document.getElementById("galleryViewerFav"); f.innerHTML = heartIcon(img.favourite); f.setAttribute("aria-pressed", String(!!img.favourite)); }

    // === پنل اطلاعات و تگ‌ها پایین صفحه ===
    const metaPanel = document.getElementById("galleryViewerMeta");
    if(metaPanel) {
        renderViewerMeta(img, img.filepath);
    }

    viewer.style.display = 'flex';
    updateViewerNav();
    prefetchViewerNeighbors();
    if (typeof filmstripSync === 'function') filmstripSync();
}
let _viewerLease = null, _viewerLeaseTimer = null, _viewerClosing = false, _viewerLeaseGen = 0;
// open/close POSTs are serialized: a close is authoritative server-side
// (close-all), so an open landing after it would birth an orphan lease
// that mutes thumbs until expiry; the chain makes issue order = wire order
const _queueViewerLease = _promiseChain();
let _viewerLeaseServer = null;  // latest lease the server handed us, adopted or not
function _viewerLeasePost(body) {
    return fetch('/api/gallery/viewing', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body), keepalive: true });
}
const _thumbDeferred = new Set();  // thumbs that 503'd while viewing, retried on close
const _thumbRetryN = new Map();   // post-close 503 races: bounded second chances
function _viewerOpen() {
    // the server mutes background thumb/preview generation for this image:
    // the request owns the cores until close or lease expiry
    _viewerClosing = false;
    const gen = ++_viewerLeaseGen;
    _queueViewerLease(async () => {
        if (gen !== _viewerLeaseGen) return;  // superseded before it ran
        if (_viewerLeaseServer) {  // re-open without close: revoke the old lease
            const old = _viewerLeaseServer; _viewerLeaseServer = null;
            try { await _viewerLeasePost({ state: 0, lease: old }); } catch (e) {}
            if (gen !== _viewerLeaseGen) return;
        }
        let d = null;
        try {
            const r = await _viewerLeasePost({ state: 1 });
            d = r.ok ? await r.json() : null;
        } catch (e) { return; }
        if (!d || !d.ok || !d.lease) return;
        _viewerLeaseServer = d.lease;
        // a quick exit queued its close behind this open: the close revokes
        // _viewerLeaseServer, so never adopt or heartbeat the lease here
        if (_viewerClosing || gen !== _viewerLeaseGen) return;
        _viewerLease = d.lease;
        clearInterval(_viewerLeaseTimer);
        _viewerLeaseTimer = setInterval(() => {
            const lease = _viewerLease;
            if (!lease) return;
            _viewerLeasePost({ state: 1, lease: lease }).then(r => {
                // 410: lease already gone (expiry / authoritative close) —
                // stop heartbeating a corpse and unmute thumb logic
                if (r.status === 410 && _viewerLease === lease) {
                    _viewerLease = null;
                    if (_viewerLeaseServer === lease) _viewerLeaseServer = null;
                    clearInterval(_viewerLeaseTimer); _viewerLeaseTimer = null;
                }
            }).catch(() => {});
        }, 15000);
    });
}
function _viewerClose() {
    _viewerClosing = true;
    _viewerLeaseGen++;
    clearInterval(_viewerLeaseTimer); _viewerLeaseTimer = null;
    _viewerLease = null;
    // queued behind any in-flight open, so it revokes that lease too;
    // state 0 with no lease is still authoritative (server close-all)
    _queueViewerLease(async () => {
        const lease = _viewerLeaseServer; _viewerLeaseServer = null;
        try { await _viewerLeasePost(lease ? { state: 0, lease: lease } : { state: 0 }); }
        catch (e) {}
    });
    // 503-held thumbs can generate now: requeue the deferred ones once
    for (const url of _thumbDeferred) {
        if (!galleryThumbQueued.has(url) && galleryThumbQueue.length < 128) {
            galleryThumbQueued.add(url);
            galleryThumbQueue.push(url);
        }
    }
    _thumbDeferred.clear();
    pumpGalleryThumbnails();
    revokeMutedThumbs();
}

// grid cards hidden by 503s during the session: unhide them and re-request —
// the server just unmuted, the thumb either regenerates or retries below
function revokeMutedThumbs() {
    document.querySelectorAll('.gallery-card').forEach(card => {
        const im = card.querySelector('img');
        if (!im || displayOf(im) !== 'none') return;
        const u = im.getAttribute('src');
        if (!u || !u.includes('/api/gallery/thumb/')) return;
        card.classList.remove('thumb-muted');
        card.dataset.thumbRetry = 0;
        // failed thumbs must hide, not paint the ?-glyph: the card's inline
        // onerror was consumed by the first failure, restore a hiding one
        im.onerror = function(){ this.style.display = 'none'; };
        im.style.display = '';
        im.removeAttribute('src');
        im.setAttribute('src', u);
    });
}

function closeGalleryViewer() {
    const _wasOpen = displayOf(document.getElementById("galleryViewer")) === 'flex';
    const _invoker = _viewerInvoker;
    _viewerNavGen++;
    captureViewerZoom();
    _viewerZoomKey = null;
    _neighborPrefetchGen++; // cancel a scheduled neighbor warm
    if (typeof stopSlideshow === 'function') stopSlideshow();
    _viewerClose();
    // a paging key still held when the viewer was closed (its ←/→ repeats)
    // must not page the gallery until the key is released
    _viewerKeyCooldown = true;
    // the viewer's own boundary-crossing may have moved currentGalleryPage
    // (loadGalleryPage under the viewer); restore the page the user opened
    // the viewer on so the tab-switch reload doesn't surprise them
    if (_viewerOpenedPage !== null && _viewerOpenedPage !== currentGalleryPage) {
        currentGalleryPage = _viewerOpenedPage;
        // galleryState still holds the walked-to page; the visible grid shows
        // the opened one — refetch it so card clicks resolve ids again
        loadGalleryPage(currentGalleryPage);
    }
    _viewerOpenedPage = null;
    clearViewerResource(); flushPendingThumbs(); document.getElementById("galleryViewer").classList.remove("single", "has-list", "at-start", "at-end", "is-nsfw", "viewer-unblurred"); viewerSingle = false; viewerSingleList = []; viewerSingleIdx = -1; viewerSingleUrl = ""; viewerSingleFilename = ""; viewerSingleBoxId = null; viewerPendingBlur = null; viewerStageFresh = false; document.getElementById("galleryViewer").style.display = 'none'; document.getElementById("galleryViewerImg").className = ''; document.getElementById("galleryViewerImg").style.transform = ''; document.getElementById("galleryViewerImg").style.transformOrigin = ''; const _closeImg = document.getElementById("galleryViewerImg"); if (_closeImg) { _closeImg.removeAttribute('src'); _closeImg.style.display = 'none'; _closeImg.style.position = ''; _closeImg.style.left = ''; _closeImg.style.top = ''; _closeImg.style.width = ''; _closeImg.style.height = ''; _closeImg.style.maxWidth = ''; _closeImg.style.maxHeight = ''; _closeImg.style.pointerEvents = ''; } teardownGalleryVideo(document.querySelector('.gallery-video-wrap')); const _closeCanvas = document.getElementById("galleryViewerCanvas"); if (_closeCanvas) { delete _closeCanvas._safeRatio; delete _closeCanvas._failedSize; _closeCanvas.width = _closeCanvas.height = 1; _closeCanvas.style.visibility = ''; _closeCanvas.style.opacity = ''; _closeCanvas.style.display = 'none'; _closeCanvas.classList.remove('zoomed', 'dragging'); } viewerStageImage = null; viewerZoom = 1; viewerFitScale = 1; viewerFitWidth = 0; viewerFitHeight = 0; viewerPanX = 0; viewerPanY = 0; viewerIndex = -1; viewerDrag.active = false; if (window.viewerGpuLanczosTiled) window.viewerGpuLanczosTiled.release(); terminateViewerLanczosWorker(); releaseViewerCaches();
    if (_wasOpen) {
        _viewerInvoker = null;
        if (_invoker && _invoker.isConnected && !_invoker.closest('#galleryViewer')) _invoker.focus({ preventScroll: true });
    }
    if (typeof filmstripSync === 'function') filmstripSync();
}
function updateViewerNav() {
    // boundary buttons: no prev on the first image, no next on the last one
    const v = document.getElementById("galleryViewer");
    if (!v) return;
    if (viewerSingle) {
        const moreHistory = viewerSingleBoxId === "imageHistoryUI"
            && (imageHistoryVisible < imgHistFiltered.length || imgHistHasMore());
        v.classList.toggle("at-start", viewerSingleIdx <= 0);
        v.classList.toggle("at-end", viewerSingleList.length > 0
            && viewerSingleIdx >= viewerSingleList.length - 1 && !moreHistory);
    } else {
        v.classList.toggle("at-start", currentGalleryPage <= 1 && viewerIndex <= 0);
        v.classList.toggle("at-end", currentGalleryPage >= (galleryState.total_pages || 1)
            && viewerIndex >= galleryState.images.length - 1);
    }
}
function refreshViewerSingleList() {
    // re-read the origin box so images downloaded after the viewer opened are
    // reachable, and flip has-list on when the count crosses to 2
    if (!viewerSingle || !viewerSingleBoxId) return;
    const box = document.getElementById(viewerSingleBoxId);
    if (!box) return;
    const fresh = [...box.querySelectorAll('img[data-ofi]')].map(i => i.dataset.ofi);
    const at = fresh.indexOf(viewerSingleList[viewerSingleIdx]);
    if (at < 0) return; // current card left the log (cleared/capped) — keep snapshot
    viewerSingleList = fresh;
    viewerSingleIdx = at;
    document.getElementById("galleryViewer").classList.toggle("has-list", fresh.length > 1);
    updateViewerNav();
}
let _viewerNavLast = 0;
function viewerNav(dir, opts) {
    // auto-repeat flood: ~30 repeats/s each starting a server-side display
    // generation + original preload; repeats also keep arriving for a moment
    // after release when threads catch up, so a held key must not queue a
    // load per event. ~70ms = ~14 flips/s held; fresh presses never wait.
    const now = performance.now();
    if (now - _viewerNavLast < 70) return false;
    _viewerNavLast = now;
    _viewerNavDir = dir < 0 ? -1 : 1;
    // Gwenview SlideShow::setCurrentUrl restarts the timer on manual
    // navigation so the new image gets a full interval.
    if (!(opts && opts.slideshow) && typeof slideshowRestart === 'function')
        slideshowRestart();
    const navGen = ++_viewerNavGen;
    if (viewerSingle) {
        // log previews carry their sibling list — walk it like the gallery
        refreshViewerSingleList();
        // stepping past the last rendered archive card pulls the next page in
        if (dir > 0 && viewerSingleBoxId === "imageHistoryUI"
                && viewerSingleIdx >= viewerSingleList.length - 1) {
            if (imageHistoryVisible >= imgHistFiltered.length && imgHistHasMore()) {
                // wait for the server rows rather than stepping into a stale list
                fetchImgHistPage(imageHistory.length).then(() => {
                    renderImageHistory();
                    refreshViewerSingleList();
                });
                return true;
            }
            imageHistoryVisible += 30;
            renderImageHistory();
            refreshViewerSingleList();
        }
        if (!viewerSingleList.length) return false;
        const n = viewerSingleIdx + dir;
        if (n < 0) return false;
        if (n >= viewerSingleList.length) {
            if (!(opts && opts.slideshow)) showToast("Last image");
            return false;
        }
        const p = viewerSingleList[n];
        let clean = p; try { clean = decodeURIComponent(p); } catch (e) {}
        const fn = (clean.split('/').pop() || "image");
        openViewerSingle(fullImageUrl(p, fn), fn, viewerSingleList, n, viewerSingleBoxId, viewerSingleRating(p, viewerSingleBoxId));
        return true;
    }
    const total = galleryState.images.length; const newIdx = viewerIndex + dir; if (newIdx < 0 && currentGalleryPage > 1) { loadGalleryPage(currentGalleryPage - 1, () => { if (navGen !== _viewerNavGen) return; viewerIndex = galleryState.images.length - 1; showViewerImage(); }); return true; } if (newIdx >= total && currentGalleryPage < galleryState.total_pages) { loadGalleryPage(currentGalleryPage + 1, () => { if (navGen !== _viewerNavGen) return; viewerIndex = 0; showViewerImage(); }); return true; } if (newIdx >= total && currentGalleryPage >= galleryState.total_pages) { if (!(opts && opts.slideshow)) showToast("Last image"); return false; } if (newIdx < 0 && currentGalleryPage <= 1) { return false; } viewerIndex = newIdx; showViewerImage(); return true; }
window.viewerNext = () => viewerNav(1, { slideshow: true });
function toggleViewerFav() {
    if (viewerSingle) {
        fetch("/api/gallery/favourite_by_name", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ filename: viewerSingleFilename, filepath: galleryPathFromUrl(viewerSingleUrl) }) })
        .then(async r => { const data = await r.json().catch(() => ({})); if (!r.ok || !data.success) throw new Error("favourite " + r.status); return data; }).then(data => {
            if (data.success) {
                { const f = document.getElementById("galleryViewerFav"); f.innerHTML = heartIcon(data.favourite); f.setAttribute("aria-pressed", String(!!data.favourite)); }
                const viewerPath = galleryPathFromUrl(viewerSingleUrl);
                const h = typeof imageHistory !== "undefined" ? imageHistory.find(i => i.filepath === viewerPath) : null;
                if (h) h.favourite = data.favourite;
            }
        }).catch(e => { console.error("Fav toggle error:", e); showToast("Could not save favourite", { warn: true, icon: WARN_ICON }); });
        return;
    }
    const img = galleryState.images[viewerIndex]; if (!img) return;
    // adopt the server value — an optimistic flip desyncs on 404/500
    fetch("/api/gallery/favourite", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: img.id}) })
        .then(async r => { const data = await r.json().catch(() => ({})); if (!r.ok || !data.success) throw new Error("favourite " + r.status); return data; })
        .then(data => { img.favourite = data.favourite; const f = document.getElementById("galleryViewerFav"); f.innerHTML = heartIcon(img.favourite); f.setAttribute("aria-pressed", String(!!img.favourite)); })
        .catch(e => { console.error("Fav toggle error:", e); showToast("Could not save favourite", { warn: true, icon: WARN_ICON }); });
}
    let _copyBusy = false;
    async function writeClipboardPath(path) {
        const r = await fetch("/api/clipboard?uri=1", { method: "POST", body: path });
        if (!r.ok) {
            throw new Error(`Native clipboard API status: ${r.status}`);
        }
    }
    function clipboardRelPath(url, filename) {
        const u = stripBase(url);
        for (const pre of ["/api/gallery/file/", "/api/gallery/display/"]) {
            if (u && u.startsWith(pre)) return decodeURIComponent(u.slice(pre.length).split("?")[0]);
        }
        if (u && u.startsWith("/api/thumb_by_name/")) return decodeURIComponent(u.slice("/api/thumb_by_name/".length));
        return filename || "";
    }
    function saveAsDownload(url, filename) {
        const a = document.createElement('a');
        const u = stripBase(url);
        a.href = /\.jxl$/i.test(filename || '') && u.startsWith('/api/gallery/file/') ? withBase(u + (u.includes('?') ? '&' : '?') + 'download=1') : withBase(u);
        a.download = filename || 'file';
        document.body.appendChild(a);
        a.click();
        a.remove();
        showToast("Clipboard refused this file type - saved to your PC instead", { warn: true, sticky: true, icon: WARN_ICON });
    }
    async function copyToClipboard(url, filename) {
        // the native backend writes the SERVER's clipboard — only useful when
        // the browser runs on the same machine (localhost); a remote client
        // over plain HTTP has no navigator.clipboard either
        const localUi = ["localhost", "127.0.0.1", "::1"].includes(location.hostname);
        if (localUi) {
            // 1. Try native backend clipboard (file copy across Win/Mac/Linux)
            try {
                const rel = clipboardRelPath(url, filename);
                if (rel) {
                    await writeClipboardPath(rel);
                    showToast("Image copied to clipboard", { icon: COPY_ICON });
                    return;
                }
            } catch (nativeErr) {
                console.warn("Native clipboard write failed, trying web clipboard:", nativeErr);
            }
        }

        // browser clipboard path: use the fit-to-screen display copy, not the
        // original — a 64MB PNG takes seconds to fetch/decode for no visible gain
        const blobUrl = (/\.(mp4|webm|mov|avi|mkv)$/i.test(filename || "") ? "" : displayImageUrl(url)) || url;
        let blob = null;
        const getBlob = async () => {
            if (!blob) {
                const r = await fetch(blobUrl);
                if (!r.ok) throw new Error("HTTP " + r.status);
                blob = await r.blob();
            }
            return blob;
        };
        // 2. Try standard browser clipboard API
        try {
            const b = await getBlob();
            await navigator.clipboard.write([new ClipboardItem({ [b.type || 'image/png']: b })]);
            showToast("Image copied to clipboard", { icon: COPY_ICON });
        } catch (webErr) {
            // 3. insecure context (remote over plain HTTP): legacy canvas copy
            try {
                const b = await getBlob();
                const bmp = await createImageBitmap(b);
                const canvas = document.createElement('canvas');
                canvas.width = bmp.width;
                canvas.height = bmp.height;
                canvas.getContext('2d').drawImage(bmp, 0, 0);
                bmp.close();
                const holder = document.createElement('div');
                holder.contentEditable = 'true';
                holder.style.position = 'fixed';
                holder.style.opacity = '0';
                holder.appendChild(canvas);
                document.body.appendChild(holder);
                const range = document.createRange();
                range.selectNode(holder);
                const sel = getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
                const ok = document.execCommand('copy');
                sel.removeAllRanges();
                holder.remove();
                if (!ok) throw new Error("legacy copy refused");
                showToast("Image copied to clipboard", { icon: COPY_ICON });
            } catch (legacyErr) {
                // 4. Fallback to download
                saveAsDownload(url, filename);
            }
        }
    }
    async function copyViewerImage() {
        if (_copyBusy) return;
        _copyBusy = true;
        try {
            let url, filename;
            if (viewerSingle) {
                if (!viewerSingleUrl) return;
                url = viewerSingleUrl;
                filename = viewerSingleFilename;
            } else {
                const img = galleryState.images[viewerIndex];
                if (!img) return;
                const rel = (img.filepath || "").replace(/\\/g, '/');
                url = rel ? `/api/gallery/file/${rel.replace(/^\/+/, '').split('/').map(encodeURIComponent).join('/')}` : `/api/thumb_by_name/${encodeURIComponent(img.filename || '')}`;
                filename = img.filename;
            }
            // no image load wait: localhost copies the path immediately, remote
            // clients fetch the small display copy on demand inside copyToClipboard
            await copyToClipboard(url, filename);
        } catch (e) { showToast("Copy failed: " + (e && e.message || e), { warn: true, icon: WARN_ICON }); }
        finally { _copyBusy = false; }
    }
    function hoverPreviewSize(sw, sh, cw, ch, ratio) {
        const dpr = Number.isFinite(ratio) && ratio > 0 ? ratio : 1;
        const scale = Math.min(1, Math.max(cw / sw, ch / sh) * dpr, 640 / Math.max(sw, sh));
        return {width: Math.max(1, Math.round(sw * scale)), height: Math.max(1, Math.round(sh * scale))};
    }
    function viewerSurfaceScale(width, height, ratio) {
        const dpr = Number.isFinite(ratio) && ratio > 0 ? ratio : 1;
        const maxPixels = (lightweightUI() ? 16 : 32) * 1024 * 1024;
        return Math.min(dpr, 8192 / Math.max(1, width, height), Math.sqrt(maxPixels / Math.max(1, width * height)));
    }
    function allocateViewerSurface(canvas, width, height) {
        const sizeKey = width + 'x' + height + 'x' + window.devicePixelRatio;
        if (canvas._failedSize === sizeKey) return null;
        let dpr = viewerSurfaceScale(width, height, window.devicePixelRatio);
        if (canvas._safeRatio) dpr = Math.min(dpr, canvas._safeRatio);
        canvas.style.width = width + 'px';
        canvas.style.height = height + 'px';
        for (let attempt = 0; attempt < 5; attempt++, dpr /= 2) {
            const bw = Math.max(1, Math.round(width * dpr)), bh = Math.max(1, Math.round(height * dpr));
            try {
                if (canvas.width !== bw || canvas.height !== bh) { canvas.width = bw; canvas.height = bh; }
                // first context fixes format: Display-P3/float16/HDR
                // extended when genuinely supported (viewer.js probe)
                const ctx = typeof viewerCanvasContext === 'function'
                    ? viewerCanvasContext(canvas) : canvas.getContext('2d');
                if (ctx && !(ctx.isContextLost && ctx.isContextLost())) {
                    // Remember allocation failures; panning must not repeat them.
                    if (attempt) canvas._safeRatio = dpr;
                    return {ctx, dpr, bw, bh};
                }
            } catch (error) {}
        }
        canvas.width = canvas.height = 1;
        canvas._failedSize = sizeKey;
        return null;
    }
    function viewerImageFallback(canvas, layout) {
        const image = document.getElementById('galleryViewerImg');
        if (!image || !viewerStageImage || !viewerStageImage.src) return;
        const [sx, sy] = viewerPanToScroll(layout, viewerPanX, viewerPanY);
        if (image.src !== viewerStageImage.src) image.src = viewerStageImage.src;
        Object.assign(image.style, {display:'block', position:'absolute', left:(layout.offX - sx)+'px', top:(layout.offY - sy)+'px',
            width:layout.dispW+'px', height:layout.dispH+'px', maxWidth:'none', maxHeight:'none', transform:'none', pointerEvents:'none'});
        image.classList.add('viewer-alpha-checker');
        // Keep the invisible canvas hit-testable so zoom, drag and fit-click
        // semantics work identically through the image fallback.
        canvas.style.opacity = '0';
        canvas.dataset.viewerRaster = 'image-fallback';
    }
    function observeDisplayDensity(onChange) {
        let query = null;
        const changed = () => { arm(); onChange(); };
        const arm = () => {
            if (query) {
                if (query.removeEventListener) query.removeEventListener('change', changed);
                else if (query.removeListener) query.removeListener(changed);
            }
            if (!window.matchMedia) return;
            query = window.matchMedia('(resolution: ' + (window.devicePixelRatio || 1) + 'dppx)');
            if (query.addEventListener) query.addEventListener('change', changed);
            else if (query.addListener) query.addListener(changed);
        };
        arm();
    }
    function viewerLayoutState() {
        const viewer = document.getElementById("galleryViewer");
        const vw = (viewer && viewer.clientWidth) || window.innerWidth;
        const vh = (viewer && viewer.clientHeight) || window.innerHeight;
        const zoom = viewerFitScale * viewerZoom;
        const dispW = viewerNaturalWidth * zoom;
        const dispH = viewerNaturalHeight * zoom;
        return {
            vw, vh, zoom, dispW, dispH,
            offX: Math.max(0, (vw - dispW) / 2),
            offY: Math.max(0, (vh - dispH) / 2),
            maxScrollX: Math.max(0, dispW - vw),
            maxScrollY: Math.max(0, dispH - vh)
        };
    }
    // stored pan (image origin minus the signed centering pos) → Gwenview
    // scrollPos clamped to [0, displayed - view]
    function viewerPanToScroll(L, px, py) {
        const sx = L.offX - ((L.vw - L.dispW) / 2 + px);
        const sy = L.offY - ((L.vh - L.dispH) / 2 + py);
        return [
            Math.min(Math.max(sx, 0), L.maxScrollX),
            Math.min(Math.max(sy, 0), L.maxScrollY)
        ];
    }
    function viewerShowCanvas() {
        const canvas = document.getElementById("galleryViewerCanvas");
        if (canvas) canvas.style.display = 'block';
    }
    // Gwenview RasterImageItem::paint: clear the viewport, map the visible
    // rect (+margin) into image space, draw the chosen representation once
    function paintViewer() {
        const canvas = document.getElementById("galleryViewerCanvas");
        if (!canvas || displayOf(canvas) === 'none') return;
        const L = viewerLayoutState();
        if (L.vw < 1 || L.vh < 1 || L.zoom <= 0 || viewerNaturalWidth <= 0) return;
        // animated rasters reuse the image-fallback painter: a live <img>
        // element keeps animating, a canvas draw would freeze on frame 0
        if (viewerAnimatedRaster) { viewerImageFallback(canvas, L); commitViewerBlur(); return; }
        const surface = allocateViewerSurface(canvas, L.vw, L.vh);
        if (!surface) { viewerImageFallback(canvas, L); commitViewerBlur(); return; }
        const {ctx, dpr, bw, bh} = surface;
        canvas.style.visibility = '';
        canvas.style.opacity = '';
        const fallback = document.getElementById('galleryViewerImg');
        if (fallback && fallback !== canvas) { fallback.style.display = 'none'; fallback.classList.remove('viewer-alpha-checker'); }
        try {
        // Linear-light filter for every scaled view: Lanczos3 downscale
        // (GPU WebGL2 primary, CPU worker fallback), Mitchell upscale on
        // GPU (Lanczos3 haloes on upscale; browser bilinear is softer).
        // The raster is prepared at display size, visible crop blitted 1:1.
        // Exact 1:1 stays on the browser path below (snapped, unfiltered):
        // Mitchell at aligned 1:1 would blur. >=400% is nearest there.
        const stageW = viewerStageImage && (viewerStageImage.naturalWidth || viewerStageImage.width);
        const stageH = viewerStageImage && (viewerStageImage.naturalHeight || viewerStageImage.height);
        if (viewerStageImage && L.zoom * dpr < 4 &&
            !(Math.round(L.dispW * dpr) === stageW && Math.round(L.dispH * dpr) === stageH)) {
            const fw = Math.max(1, Math.round(L.dispW * dpr));
            const fh = Math.max(1, Math.round(L.dispH * dpr));
            const mitchell = L.zoom * dpr >= 1;
            // Post-sharpening: Settings toggle, off by default,
            // downscale only (never 1:1/nearest/upscale).
            const sharpen = !mitchell && uiConfig.viewer_post_sharpen === true;
            const blitRaster = (raster, blitX, blitY, label) => {
                ctx.setTransform(1, 0, 0, 1, 0, 0);
                ctx.clearRect(0, 0, bw, bh);
                // Alpha checkerboard under the image rect only;
                // opaque images cover it completely.
                viewerCheckerFill(ctx, blitX, blitY, raster.width, raster.height,
                    Math.max(8, Math.round(12 * dpr)));
                ctx.imageSmoothingEnabled = false;
                ctx.drawImage(raster, blitX, blitY);
                canvas.dataset.viewerRaster = label;
                commitViewerBlur();
            };
            // Past ~4x the viewport area a full-size raster would stall
            // the settle, so deep zoom renders only the visible crop
            // (plus margin) on the GPU instead of browser-smooth.
            if (fw * fh > bw * bh * 4 && window.viewerGpuLanczosTiled) {
                const [sx, sy] = viewerPanToScroll(L, viewerPanX, viewerPanY);
                const imgX = Math.round((L.offX - sx) * dpr);
                const imgY = Math.round((L.offY - sy) * dpr);
                // Crop origin quantized to a 128px grid in raster
                // space: small pans reuse the cached crop and just
                // blit it shifted; zoom changes re-render on settle.
                const margin = 128;
                const cropDestX = Math.max(0, Math.min(fw - 1,
                    Math.floor((Math.max(0, -imgX) - margin) / margin) * margin));
                const cropDestY = Math.max(0, Math.min(fh - 1,
                    Math.floor((Math.max(0, -imgY) - margin) / margin) * margin));
                const cropDestW = Math.min(fw - cropDestX, bw + margin * 2);
                const cropDestH = Math.min(fh - cropDestY, bh + margin * 2);
                const crop = {
                    x: Math.floor(cropDestX * stageW / fw),
                    y: Math.floor(cropDestY * stageH / fh),
                    w: Math.ceil(cropDestW * stageW / fw),
                    h: Math.ceil(cropDestH * stageH / fh)
                };
                const outW = Math.max(1, Math.round(crop.w * fw / stageW));
                const outH = Math.max(1, Math.round(crop.h * fh / stageH));
                const key = ['crop', fw, fh, crop.x, crop.y, crop.w, crop.h,
                    mitchell ? 'm' : 'l', sharpen ? 's' : '-'].join(':');
                if (key === viewerRasterKey) {
                    const gpuCanvas = window.viewerGpuLanczosTiled.render(
                        viewerStageImage, outW, outH, mitchell, {crop, sharpen});
                    if (gpuCanvas) {
                        blitRaster(gpuCanvas,
                            imgX + Math.round(crop.x * fw / stageW),
                            imgY + Math.round(crop.y * fh / stageH),
                            mitchell ? 'webgl2-crop-mitchell' : 'webgl2-crop-lanczos3');
                        return;
                    }
                } else {
                    viewerRasterKey = key;
                    clearTimeout(viewerRasterSettle);
                    viewerRasterSettle = setTimeout(() => { viewerRasterSettle = 0; paintViewer(); }, 120);
                }
            }
            if (fw * fh <= bw * bh * 4) {
                const key = fw + 'x' + fh + (sharpen ? ':s' : '');
                if (viewerZoom === 1 || key === viewerRasterKey) {
                    // Tiled GPU (separate file, removable); null when the
                    // stack lacks WebGL2 or its probe fails -> CPU worker.
                    const gpuCanvas = window.viewerGpuLanczosTiled && window.viewerGpuLanczosTiled.render(viewerStageImage, fw, fh, mitchell, {sharpen});
                    if (gpuCanvas) {
                        const [sx, sy] = viewerPanToScroll(L, viewerPanX, viewerPanY);
                        blitRaster(gpuCanvas, Math.round((L.offX - sx) * dpr), Math.round((L.offY - sy) * dpr),
                            mitchell ? 'webgl2-tiled-mitchell' : 'webgl2-tiled-lanczos3');
                        return;
                    }
                    // CPU worker raster is downscale-only: an upscale raster
                    // at display size costs more than the browser smooth draw
                    // it would replace.
                    const fitted = mitchell ? null : viewerPrepareFitRaster(viewerStageImage, fw, fh, sharpen);
                    if (fitted) {
                        const [sx, sy] = viewerPanToScroll(L, viewerPanX, viewerPanY);
                        blitRaster(fitted, Math.round((L.offX - sx) * dpr), Math.round((L.offY - sy) * dpr),
                            'software-linear-lanczos3-v3');
                        return;
                    }
                    // At fit, hold the previous frame while the filter runs so
                    // an aliased browser resize never flashes. Zoomed views
                    // fall through: holding would freeze the gesture. Commit
                    // the pending blur first: the held frame must not stay
                    // unblurred under the new image's rating.
                    if (!mitchell && viewerZoom === 1 && (!viewerFitRaster || !viewerFitRaster.failed)) { commitViewerBlur(); return; }
                } else {
                    viewerRasterKey = key;
                    clearTimeout(viewerRasterSettle);
                    viewerRasterSettle = setTimeout(() => { viewerRasterSettle = 0; paintViewer(); }, 120);
                }
            }
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, L.vw, L.vh);
        canvas.dataset.viewerRaster = 'browser';
        const [sx, sy] = viewerPanToScroll(L, viewerPanX, viewerPanY);
        const ix0 = (sx - L.offX) / L.zoom;
        const iy0 = (sy - L.offY) / L.zoom;
        const margin = 8 / L.zoom;
        const ix = Math.max(0, Math.floor(ix0 - margin));
        const iy = Math.max(0, Math.floor(iy0 - margin));
        const ix1 = Math.min(viewerNaturalWidth, Math.ceil(ix0 + L.vw / L.zoom + margin));
        const iy1 = Math.min(viewerNaturalHeight, Math.ceil(iy0 + L.vh / L.zoom + margin));
        if (ix1 <= ix || iy1 <= iy) return;
        // coarsest representation still finer than the displayed scale
        let rep = null, repScale = 1;
        const cachedDetail = viewerResource.url ? viewerDetailFor(viewerResource.url) : null;
        const detail = cachedDetail && cachedDetail.img === viewerStageImage ? cachedDetail : null;
        const deviceZoom = L.zoom * dpr;
        ensureViewerSample(detail, deviceZoom);
        if (deviceZoom <= VIEWER_SAMPLE_SIXTH && detail && detail.sixth) { rep = detail.sixth; repScale = VIEWER_SAMPLE_SIXTH; }
        else if (deviceZoom <= VIEWER_SAMPLE_THIRD && detail && detail.third) { rep = detail.third; repScale = VIEWER_SAMPLE_THIRD; }
        else rep = viewerStageImage;
        if (!rep) return;
        // Gwenview: smooth below ~400%, nearest above (pixel peeping)
        ctx.imageSmoothingEnabled = L.zoom < 4;
        ctx.imageSmoothingQuality = 'high';
        // source rect snapped to the representation's own grid, dest derived
        // from it — never out of bounds, never proportionally clipped
        const rx = Math.floor(ix * repScale);
        const ry = Math.floor(iy * repScale);
        const rw = Math.min(rep.width, Math.ceil(ix1 * repScale)) - rx;
        const rh = Math.min(rep.height, Math.ceil(iy1 * repScale)) - ry;
        if (rw <= 0 || rh <= 0) return;
        // Alpha checkerboard under the image rect (device px, since
        // the pattern is anchored in the current transform's space
        // scaled by dpr via the cell size).
        viewerCheckerFill(ctx,
            Math.round((L.offX - sx + rx / repScale * L.zoom) * dpr) / dpr,
            Math.round((L.offY - sy + ry / repScale * L.zoom) * dpr) / dpr,
            rw / repScale * L.zoom, rh / repScale * L.zoom, 12);
        // Snap the dest origin to the device-pixel grid: a fractional
        // origin bilinear-blurs even an exact 1:1 view.
        viewerDrawScaled(ctx, rep, rx, ry, rw, rh,
            Math.round((L.offX - sx + rx / repScale * L.zoom) * dpr) / dpr,
            Math.round((L.offY - sy + ry / repScale * L.zoom) * dpr) / dpr,
            rw / repScale * L.zoom,
            rh / repScale * L.zoom);
        commitViewerBlur();
        } catch (error) { viewerImageFallback(canvas, L); commitViewerBlur(); }
    }
    let _viewerPaintFrame = 0;
    function scheduleViewerPaint() {
        if (_viewerPaintFrame) return;
        _viewerPaintFrame = requestAnimationFrame(() => { _viewerPaintFrame = 0; paintViewer(); });
    }
    function getViewerTransform() {
        return [viewerPanX, viewerPanY];
    }
    function setViewerTransform(tx, ty) {
        const viewer = document.getElementById("galleryViewer");
        if (!viewer) return;

        viewerPanX = Number.isFinite(tx) ? tx : 0;
        viewerPanY = Number.isFinite(ty) ? ty : 0;

        // Gwenview adjustScrollPos: clamp the pan so the image edges never
        // leave blank bands beyond the viewport
        const L = viewerLayoutState();
        const [sx, sy] = viewerPanToScroll(L, viewerPanX, viewerPanY);
        viewerPanX = L.offX - sx - (L.vw - L.dispW) / 2;
        viewerPanY = L.offY - sy - (L.vh - L.dispH) / 2;

        const canvas = document.getElementById("galleryViewerCanvas");
        if (canvas) canvas.classList.toggle('zoomed', viewerZoom > 1.001);
        scheduleViewerPaint();
    }
    function zoomViewer(delta, cx, cy) {
        const viewer = document.getElementById("galleryViewer");
        const canvas = document.getElementById("galleryViewerCanvas");

        if (!viewer || !canvas || displayOf(canvas) === 'none') return;
        if (viewerNaturalWidth <= 0 || !viewerFitWidth || !viewerFitHeight) return;

        if (!isFinite(delta)) return;
        const oldZoom = viewerZoom;
        // floor is actual size when fit upscales a small image
        // (viewerZoom < 1), else fit-to-window
        const floor = Math.min(1, 1 / viewerFitScale);
        const newZoom = Math.max(floor, Math.min(10, oldZoom + delta));

        if (Math.abs(newZoom - oldZoom) < 0.0001) return;

        if (cx == null || cy == null) {
            const viewerRect = viewer.getBoundingClientRect();
            cx = viewerRect.left + viewerRect.width / 2;
            cy = viewerRect.top + viewerRect.height / 2;
        }

        // Preserve the image point underneath the cursor while zooming
        // (Gwenview setZoom re-anchors the scroll around the pointer).
        const rect = canvas.getBoundingClientRect();
        const L = viewerLayoutState();
        const [sx, sy] = viewerPanToScroll(L, viewerPanX, viewerPanY);
        const imageX = (cx - rect.left - (L.offX - sx)) / L.zoom;
        const imageY = (cy - rect.top - (L.offY - sy)) / L.zoom;

        viewerZoom = newZoom;

        if (viewerZoom > 1.001 && typeof viewerStage2Trigger === 'function') {
            viewerStage2Trigger();
        }

        if (viewerZoom <= 1) {
            // At or below fit-to-window, center the image (actual-size
            // of a small image lands here too).
            viewerPanX = 0;
            viewerPanY = 0;
            stopViewerDrag();
        } else {
            const L2 = viewerLayoutState();
            const drawX = (cx - rect.left) - imageX * L2.zoom;
            const drawY = (cy - rect.top) - imageY * L2.zoom;
            setViewerTransform(drawX - (L2.vw - L2.dispW) / 2, drawY - (L2.vh - L2.dispH) / 2);
        }

        updateViewerZoomPct();
        scheduleViewerPaint();
    }
    // Absolute zoom targets (Gwenview fit-width / actual-size):
    // viewerZoom is relative to fit scale, so target/fitScale.
    function viewerZoomToScale(scale) {
        const viewer = document.getElementById("galleryViewer");
        const canvas = document.getElementById("galleryViewerCanvas");
        if (!viewer || !canvas || displayOf(canvas) === 'none') return;
        if (viewerNaturalWidth <= 0 || !(viewerFitScale > 0) || !(scale > 0)
                || !isFinite(scale)) return;
        // Floor must not block exact 1:1 for tiny images: fitScale 200
        // needs relative zoom 0.005, below the old flat 0.01 clamp.
        viewerZoom = Math.max(Math.min(0.01, 1 / viewerFitScale),
            Math.min(10, scale / viewerFitScale));
        if (viewerZoom > 1.001 && typeof viewerStage2Trigger === 'function')
            viewerStage2Trigger();
        viewerPanX = 0; viewerPanY = 0;
        stopViewerDrag();
        setViewerTransform(0, 0);
        updateViewerZoomPct();
        scheduleViewerPaint();
    }
    function viewerZoomFitWindow() { viewerZoomToScale(viewerFitScale); }
    function viewerZoomFitWidth() {
        const viewer = document.getElementById("galleryViewer");
        const vw = (viewer && viewer.clientWidth) || window.innerWidth;
        if (viewerNaturalWidth > 0) viewerZoomToScale(vw / viewerNaturalWidth);
    }
    function viewerZoomActualSize() { viewerZoomToScale(1); }
    window.viewerZoomFitWindow = viewerZoomFitWindow;
    window.viewerZoomFitWidth = viewerZoomFitWidth;
    window.viewerZoomActualSize = viewerZoomActualSize;
    document.addEventListener('keydown', function(e) {
        const viewer = document.getElementById("galleryViewer");
        if (displayOf(viewer) !== 'flex' || _escLayerOpen('confirm')) return;
        if (_escAnyOpen('ctx', 'jxlModal')) return; // overlay above owns keys
        if (e.key === 'Escape' && (_escBail(e) || _topEscLayerOpen())) return;

        if (e.key === 'Tab') {
            // trap Tab inside the dialog: visible controls only
            const items = [...viewer.querySelectorAll('button:not([disabled]), input:not([disabled]):not([type="hidden"]), textarea:not([disabled]), select:not([disabled]), a[href], video[controls], [tabindex]:not([tabindex="-1"])')]
                .filter(el => el.offsetParent !== null || el === document.activeElement);
            if (!items.length) { e.preventDefault(); viewer.focus({ preventScroll: true }); return; }
            const i = items.indexOf(document.activeElement);
            if (e.shiftKey && i <= 0) { e.preventDefault(); items[items.length - 1].focus(); }
            else if (!e.shiftKey && (i === -1 || i === items.length - 1)) { e.preventDefault(); items[0].focus(); }
        }
        else if (e.key === 'Escape') {
            e.preventDefault(); e.stopImmediatePropagation();
            if (viewer.classList.contains("focus")) {
                viewer.classList.remove("focus");
                syncFocusCursor();
            } else {
                closeGalleryViewer();
            }
        }
        else if ((e.code === 'KeyF' || e.key === 'f' || e.key === 'F') && !e.ctrlKey && !e.metaKey && !e.altKey
                 && !/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) {
            // f toggles focus mode (same as the 👁 button); skip when typing.
            // e.code first: with a non-English layout e.key is the layout
            // character (а, ß, …), not 'f'
            viewer.classList.toggle("focus");
            syncFocusCursor();
        }
        else if (e.key === ' ') {
            // space = play/pause when a video is showing; a focused button
            // already owns Space natively (its click would double-toggle)
            if (e.target && e.target.closest && e.target.closest('button')) return;
            const v = document.getElementById('galleryViewerVideo');
            if (!v) return;
            e.preventDefault();
            if (v.paused || v.ended) v.play(); else v.pause();
        }
        else if ((e.key === 'j' || e.key === 'J' || e.key === 'l' || e.key === 'L')
                 && !e.ctrlKey && !e.metaKey && !e.altKey
                 && !/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) {
            // j/l seek -/+10s in videos (arrows stay prev/next image)
            const v = document.getElementById('galleryViewerVideo');
            if (!v || !isFinite(v.duration) || v.duration <= 0) return;
            e.preventDefault();
            v.currentTime = Math.min(v.duration, Math.max(0, v.currentTime + (e.key.toLowerCase() === 'l' ? 10 : -10)));
        }
        else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            // a focused seek bar / volume slider owns its arrows
            if (e.target && e.target.closest && e.target.closest('.gv-progress-wrap, .gv-vol-slider') || e.target.id === 'galleryViewerVideo') return;
            viewerNav(e.key === 'ArrowLeft' ? -1 : 1);
        }
        else if (!e.ctrlKey && !e.metaKey && !e.altKey
                 && !/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)
                 && (e.key === '1' || e.key === '0' || e.code === 'KeyW'
                     || e.key === 'w' || e.key === 'W')) {
            // 1 = actual size (exact 1:1), w = fit width, 0 = fit window
            e.preventDefault();
            if (e.key === '1') viewerZoomActualSize();
            else if (e.key === '0') viewerZoomFitWindow();
            else viewerZoomFitWidth();
        }
        else if (e.key === '+' || e.key === '=') zoomViewer(getViewerZoomStep(), window.innerWidth/2, window.innerHeight/2);
        else if (e.key === '-') zoomViewer(-getViewerZoomStep(), window.innerWidth/2, window.innerHeight/2);
        else if (e.key === 'Delete') { deleteViewerImage(); }
        else if ((e.ctrlKey || e.metaKey) && (e.code === 'KeyC' || e.key.toLowerCase() === 'c')) {
            e.preventDefault();
            e.stopPropagation();
            copyViewerImage();
        }
    }, true);

    // OLED/QD-OLED burn-in: static bright chrome over the image
    // auto-dims when idle; any pointer move wakes it instantly.
    let _viewerIdleTimer = null;
    document.addEventListener('mousemove', function(e) {
        const viewer = document.getElementById("galleryViewer");
        if (!viewer || displayOf(viewer) !== 'flex') return;
        viewer.classList.remove('chrome-idle');
        clearTimeout(_viewerIdleTimer);
        _viewerIdleTimer = setTimeout(() => {
            const v = document.getElementById("galleryViewer");
            if (v && displayOf(v) === 'flex' &&
                !v.querySelector(':hover .gallery-viewer-meta, .gallery-viewer-meta:hover'))
                v.classList.add('chrome-idle');
        }, 3500);
    }, { passive: true });
    // focus mode hides the cursor; moving it brings it back for 5s of idle
    let _focusCursorTimer = null;
    function syncFocusCursor() {
        const viewer = document.getElementById("galleryViewer");
        if (!viewer) return;
        clearTimeout(_focusCursorTimer);
        if (viewer.classList.contains("focus")) {
            viewer.classList.add("cursor-hidden");
            const ae = document.activeElement;
            if (ae && viewer.contains(ae) && !ae.classList.contains('focus-mode')) {
                const btn = viewer.querySelector('.gallery-viewer-top-btn.focus-mode');
                if (btn) btn.focus({ preventScroll: true });
            }
        } else viewer.classList.remove("cursor-hidden");
    }
    document.addEventListener("mousemove", function() {
        const viewer = document.getElementById("galleryViewer");
        if (!viewer || !viewer.classList.contains("focus")) return;
        viewer.classList.remove("cursor-hidden");
        clearTimeout(_focusCursorTimer);
        _focusCursorTimer = setTimeout(function() {
            if (viewer.classList.contains("focus")) viewer.classList.add("cursor-hidden");
        }, 5000);
    });
    // single refit helper: viewer element dims are the source of truth (a
    // maximized window's viewport can differ from screen size)
    const _viewerFit = { w: 0, h: 0 };
    function refitViewerImage() {
        const viewer = document.getElementById("galleryViewer");
        if (!viewer) return false;
        const availableWidth = viewer.clientWidth;
        const availableHeight = viewer.clientHeight;
        // hidden while closed → force a real refit on the next show
        if (!availableWidth || !availableHeight ||
            viewerNaturalWidth <= 0 || viewerNaturalHeight <= 0) {
            _viewerFit.w = 0;
            _viewerFit.h = 0;
            return false;
        }
        // manual zoom: pin the image point at the viewport centre while the
        // fit scale changes (Gwenview resizeEvent re-anchors the scroll)
        let anchorX = null, anchorY = null;
        if (viewerZoom > 1.001) {
            const L0 = viewerLayoutState();
            const [sx, sy] = viewerPanToScroll(L0, viewerPanX, viewerPanY);
            anchorX = (L0.vw / 2 - (L0.offX - sx)) / L0.zoom;
            anchorY = (L0.vh / 2 - (L0.offY - sy)) / L0.zoom;
        }
        _viewerFit.w = availableWidth;
        _viewerFit.h = availableHeight;
        // Fit-to-window, no 1x cap (see revealViewer): always fill the
        // viewport on one axis instead of floating at native size.
        viewerFitScale = Math.min(
            availableWidth / viewerNaturalWidth,
            availableHeight / viewerNaturalHeight);
        viewerFitWidth = viewerNaturalWidth * viewerFitScale;
        viewerFitHeight = viewerNaturalHeight * viewerFitScale;
        if (anchorX != null) {
            const L1 = viewerLayoutState();
            const drawX = L1.vw / 2 - anchorX * L1.zoom;
            const drawY = L1.vh / 2 - anchorY * L1.zoom;
            setViewerTransform(drawX - (L1.vw - L1.dispW) / 2, drawY - (L1.vh - L1.dispH) / 2);
        } else {
            viewerPanX = 0;
            viewerPanY = 0;
            setViewerTransform(0, 0);
        }
        updateViewerZoomPct();
        return true;
    }
    window.addEventListener('resize', function() {
        const viewer = document.getElementById("galleryViewer");
        if (viewer && displayOf(viewer) === 'flex') refitViewerImage();
        settleGalleryLayout();
    });
    const _contextCanvas = document.getElementById('galleryViewerCanvas');
    if (_contextCanvas) {
        _contextCanvas.addEventListener('contextlost', event => {
            event.preventDefault();
            clearViewerFitRaster();
            if (window.viewerGpuLanczosTiled) window.viewerGpuLanczosTiled.release();
            if (viewerStageImage) viewerImageFallback(_contextCanvas, viewerLayoutState());
        });
        _contextCanvas.addEventListener('contextrestored', () => {
            delete _contextCanvas._safeRatio;
            delete _contextCanvas._failedSize;
            scheduleViewerPaint();
        });
    }
    observeDisplayDensity(() => {
        const canvas = document.getElementById('galleryViewerCanvas');
        if (canvas) { delete canvas._safeRatio; delete canvas._failedSize; }
        clearViewerFitRaster();
        const viewer = document.getElementById('galleryViewer');
        if (viewer && displayOf(viewer) === 'flex') refitViewerImage();
        settleGalleryLayout();
    });
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) { pumpGalleryThumbnails(); return; }
        document.querySelectorAll('[data-hover-src]').forEach(card => galleryHoverPreview(card, false));
    });
    try {
        const _viewerEl = document.getElementById("galleryViewer");
        if (_viewerEl && typeof ResizeObserver !== "undefined") {
            // window resize alone misses maximize/restore changes that the
            // app relayouts without a viewport resize event — observe the
            // element's own box
            const _viewerObserver = new ResizeObserver(entries => {
                for (const entry of entries) {
                    const w = Math.round(entry.contentRect.width);
                    const h = Math.round(entry.contentRect.height);
                    if (!w || !h ||
                        (w === _viewerFit.w && h === _viewerFit.h)) continue;
                    refitViewerImage();
                }
            });
            _viewerObserver.observe(_viewerEl);
        }
    } catch (e) {}

    try {
        const _gridEl = document.getElementById("galleryGrid");
        if (_gridEl && typeof ResizeObserver !== "undefined") {
            const _gridObserver = new ResizeObserver(() => settleGalleryLayout());
            _gridObserver.observe(_gridEl);
        }
    } catch (e) {}
    let viewerDrag = { active: false, startX: 0, startY: 0, imgX: 0, imgY: 0 };
    document.getElementById("galleryViewer").addEventListener('click', function(e) { // the canvas covers the whole viewport: only empty space at fit
        const canvas = e.target.id === 'galleryViewerCanvas';
        const img = e.target.id === 'galleryViewerImg';
        if (viewerBlurActive() && (canvas || img)) {
            // only the painted image unblurs — clicks in the letterbox do not
            const L = viewerLayoutState();
            const [sx, sy] = viewerPanToScroll(L, viewerPanX, viewerPanY);
            const r = this.getBoundingClientRect();
            const x = e.clientX - r.left, y = e.clientY - r.top;
            const left = L.offX - sx, top = L.offY - sy;
            if (x >= left && x <= left + L.dispW && y >= top && y <= top + L.dispH) {
                this.classList.add('viewer-unblurred');
                return;
            }
        }
        // zoom closes; a zoomed canvas owns its area (drag/click)
        if (e.target === this || (canvas && viewerZoom <= 1.001)) closeGalleryViewer(); });
    let zoomThrottle = 0;


    let wheelNavThrottle = 0;
    document.getElementById("galleryViewer").addEventListener('wheel', function(e) {
        if (e.target.closest('.gallery-viewer-meta')) return;
        if (e.target.closest('.viewer-filmstrip')) return; // strip scrolls itself
        e.preventDefault();
        const now = performance.now();
        // Zoom ONLY with Ctrl held (trackpad pinch reports ctrlKey
        // too) — plain scroll steps prev/next instead of zooming
        // (Hanekawa 2026-12-31).
        if (e.ctrlKey || e.metaKey) {
            // Ignore duplicate/high-frequency wheel events.
            if (now - zoomThrottle < 40) return;
            zoomThrottle = now;
            const delta = e.deltaY < 0 ? getViewerZoomStep() : -getViewerZoomStep();
            zoomViewer(delta, e.clientX, e.clientY);
            return;
        }
        // Plain wheel: one image per gesture tick, gated so a
        // trackpad burst does not skip a dozen images.
        if (now - wheelNavThrottle < 220) return;
        if (Math.abs(e.deltaY) < 4 && Math.abs(e.deltaX) < 4) return;
        wheelNavThrottle = now;
        viewerNav((e.deltaY || e.deltaX) > 0 ? 1 : -1);
    }, { passive: false });
    function stopViewerDrag() { viewerDrag.active = false; const canvas = document.getElementById("galleryViewerCanvas"); if (canvas) canvas.classList.remove('dragging'); }
    document.getElementById("galleryViewerCanvas").addEventListener('mousedown', function(e) { if (viewerZoom <= 1.001 || e.button !== 0) return; e.preventDefault(); viewerDrag.active = true; viewerDrag.startX = e.clientX; viewerDrag.startY = e.clientY; const t = getViewerTransform(); viewerDrag.imgX = t[0]; viewerDrag.imgY = t[1]; this.classList.add('dragging'); });
    document.addEventListener('mousemove', function(e) { if (!viewerDrag.active) return; e.preventDefault(); const dx = e.clientX - viewerDrag.startX; const dy = e.clientY - viewerDrag.startY; setViewerTransform(viewerDrag.imgX + dx, viewerDrag.imgY + dy); });
    document.addEventListener('mouseup', stopViewerDrag); document.addEventListener('mouseleave', stopViewerDrag);
    async function importGallery() { if (storeGet('gallery_imported')) return; try { let resp = await fetch("/api/gallery/import", {method: "POST"}); let data = await resp.json(); if (data.success) { storeSet('gallery_imported', '1'); loadGallery(galleryPendingPage >= 2 ? galleryPendingPage : currentGalleryPage); populateGallerySiteFilter(true); } } catch (e) { console.error("gallery import failed:", e); } }
// --- extra gallery roots (folders outside the download folder) ---
async function loadGalleryRoots() {
    try {
        const resp = await fetch('/api/gallery/roots');
        const data = await resp.json();
        const list = document.getElementById('galleryRootList');
        if (!list) return;
        list.innerHTML = '';
        const mkRow = (path, removable, badge) => {
            const row = document.createElement('div');
            row.className = 'gallery-root-item';
            const span = document.createElement('span');
            span.className = 'gallery-root-path';
            span.textContent = path;
            span.title = path;
            row.appendChild(span);
            if (badge) {
                const b = document.createElement('em');
                b.className = 'gallery-root-badge';
                b.textContent = badge;
                row.appendChild(b);
            }
            if (removable) {
                const del = document.createElement('button');
                del.className = 'action-btn';
                del.textContent = '\u2715';
                del.title = 'Stop reading this folder (image records + hashes are kept)';
                del.onclick = () => removeGalleryRoot(path);
                row.appendChild(del);
            }
            list.appendChild(row);
        };
        if (data.master) mkRow(data.master, false, 'main');
        // a configured root whose folder is gone (unplugged drive) stays
        // listed so its ghost rows can be removed
        const offline = new Set(data.offline || []);
        const roots = (data.roots || []).concat(data.offline || []);
        if (!roots.length) {
            list.appendChild(Object.assign(document.createElement('div'), {
                className: 'gallery-roots-empty',
                textContent: 'No extra folders yet. Add an HDD path; rescan then reads its images.'
            }));
            return;
        }
        roots.forEach(p => mkRow(p, true, offline.has(p) ? 'offline' : null));
    } catch (e) { showToast('Could not load gallery folders: ' + (e.message || e), { warn: true, icon: WARN_ICON }); }
}
async function browseGalleryRoot(event) {
    if (event) event.stopPropagation();
    const input = document.getElementById('galleryRootInput');
    try {
        const resp = await fetch('/api/gallery/roots/browse', { method: 'POST' });
        const data = await resp.json().catch(() => ({}));
        if (data.cancelled) return;
        if (!resp.ok || data.error) {
            showToast(data.error || 'Folder picker unavailable — paste the folder path manually', { warn: true, icon: WARN_ICON });
            if (input) input.focus();
            return;
        }
        if (data.path && input) {
            input.value = data.path;
            await addGalleryRoot();
        }
    } catch (e) {
        showToast('Folder picker unavailable — paste the folder path manually', { warn: true, icon: WARN_ICON });
        if (input) input.focus();
    }
}
async function addGalleryRoot() { const input = document.getElementById('galleryRootInput'); const path = input.value.trim(); if (!path) return; try { const resp = await fetch('/api/gallery/roots', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }) }); const data = await resp.json(); if (!resp.ok) { showToast(data.error || 'Could not add the folder', { warn: true, icon: WARN_ICON }); return; } input.value = ''; showToast('Folder added — scanning it now', { key: 'rescan' }); loadGalleryRoots(); rescanGallery(); } catch (e) { showToast('Could not add the folder: ' + (e.message || e), { warn: true, icon: WARN_ICON }); } }
async function removeGalleryRoot(path) { try { const resp = await fetch('/api/gallery/roots', { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }) }); const data = await resp.json(); if (!resp.ok) { showToast(data.error || 'Could not remove the folder', { warn: true, icon: WARN_ICON }); return; } loadGalleryRoots(); rescanGallery(); } catch (e) { showToast('Could not remove the folder: ' + (e.message || e), { warn: true, icon: WARN_ICON }); } }
async function rescanGallery() { try { let resp = await fetch("/api/gallery/rescan", {method: "POST"}); let data = await resp.json(); if (data.started) { showToast("Rescan started - results will pop up when it finishes", { key: "rescan" }); return; } if (data.success) { showToast(`Rescan complete. Added ${data.added} new images, removed ${data.removed_entries ?? 0} stale entries / ${data.retained_records ?? 0} hash records kept for moved/deleted images.`, { key: "rescan" }); loadGallery(galleryPendingPage >= 2 ? galleryPendingPage : currentGalleryPage); populateGallerySiteFilter(true); } else showToast("Rescan failed", { warn: true, icon: WARN_ICON, key: "rescan" }); } catch (e) { showToast("Rescan failed: " + (e.message || e), { warn: true, icon: WARN_ICON, key: "rescan" }); } }
    let _siteFilterSeq = 0;
    let _lastSourceFilterKey = null;
    async function populateGallerySiteFilter(force) {
        if (force) _lastSourceFilterKey = null;
        const container = document.getElementById("sourceDropdown");
        if (!container) return;
        // rebuild wipes innerHTML, which would snap an open, scrolled menu to the top
        const prevScroll = container.scrollTop;
        const prevSelected = getMultiSelectValues('sourceDropdown');
        const params = new URLSearchParams({ search: document.getElementById("gallerySearch").value, type: getMultiSelectValues('typeDropdown'), rating: getMultiSelectValues('ratingDropdown') });
        if (galleryFavFilter) params.set("favourites", "true");
        applyDateParams(params, galleryDateFilter);
        // same filters → same counts; loadGallery calls us on every render
        // (pagination, re-measure) and that was a wasted /sources roundtrip
        let key = params.toString();
        if (key === _lastSourceFilterKey) return;
        _lastSourceFilterKey = key;
        const seq = ++_siteFilterSeq;
        const focusedVal = container.contains(document.activeElement)
            ? (document.activeElement.querySelector?.('input[type="checkbox"]')?.value
               ?? document.activeElement.value) : undefined;
        try {
            let resp = await fetch(`/api/gallery/sources?${params}`);
            if (!resp.ok) throw new Error("sources " + resp.status);
            const counts = await resp.json();
            if (!counts || typeof counts !== 'object' || Array.isArray(counts)) throw new Error("bad sources payload");
            if (seq !== _siteFilterSeq) return;
            // wipe only after the seq check — a stale or failed call used to
            // destroy a menu a newer call had already rebuilt
            container.innerHTML = '<div class="dd-item" data-action="dropdown-check"><span>All</span><input type="checkbox" value="" checked></div>';
            const sorted = Object.entries(counts).sort((a,b) => a[0].localeCompare(b[0]));
            
            const allSelectedBefore = !prevSelected || prevSelected === '';
            const selList = prevSelected && prevSelected !== '__none__' ? prevSelected.split(',') : [];

            sorted.forEach(([site, count]) => {
                const div = document.createElement("div");
                div.className = "dd-item";
                div.dataset.action = "dropdown-check";
                const isChecked = !allSelectedBefore && selList.includes(site);
                div.innerHTML = `<span>${escapeHtml(siteLabel(site))} (${Number(count) || 0})</span><input type="checkbox" value="${escapeHtml(site)}" ${isChecked ? 'checked' : ''}>`;
                container.appendChild(div);
            });

            const allCb = container.querySelector('input[value=""]');
            if (allCb) {
                if (allSelectedBefore) {
                    allCb.checked = true;
                } else if (prevSelected === '__none__') {
                    allCb.checked = false;
                    container.querySelectorAll('input[type="checkbox"]').forEach(cb => cb.checked = false);
                } else {
                    const itemCbs = [...container.querySelectorAll('input[type="checkbox"]')].filter(c => c.value !== '');
                    const allItems = itemCbs.length > 0 && itemCbs.every(c => c.checked);
                    allCb.checked = allItems;
                    if (allItems) itemCbs.forEach(c => c.checked = false);
                }
            }
        } catch (e) { if (seq === _siteFilterSeq) _lastSourceFilterKey = null; console.error("site filter load failed:", e); }
        const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="sourceDropdown"]');
        if (btn) btn.textContent = getMultiLabel('sourceDropdown', 'All Sources');
        updateSourceDropdown();
        container.scrollTop = prevScroll;
            if (focusedVal !== undefined) {
                const item = [...container.querySelectorAll('.dd-item')]
                    .find(d => d.querySelector('input[type="checkbox"]')?.value === focusedVal);
                if (item) item.focus();
            }
    }
    function _syncDropdownAria() { document.querySelectorAll('[data-action="toggle-dropdown"]').forEach(b => { const m = document.getElementById(b.dataset.arg); b.setAttribute('aria-haspopup', 'true'); b.setAttribute('aria-expanded', m && m.classList.contains('open') ? 'true' : 'false'); if (m) b.setAttribute('aria-controls', m.id); }); const pb = document.getElementById('planSrcBtn'); if (pb) { const pm = document.getElementById('planSrcDropdown'); pb.setAttribute('aria-haspopup', 'true'); pb.setAttribute('aria-controls', 'planSrcDropdown'); pb.setAttribute('aria-expanded', pm && pm.classList.contains('open') ? 'true' : 'false'); } }
    window._syncDropdownAria = _syncDropdownAria;
    _syncDropdownAria();
    function toggleDropdown(id) { const menu = document.getElementById(id); document.querySelectorAll('.gallery-dropdown-menu.open').forEach(m => { if (m.id !== id) m.classList.remove('open'); }); menu.classList.toggle('open'); _syncDropdownAria(); }
    function onSourceChange() {
        const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="sourceDropdown"]');
        if (btn) btn.textContent = getMultiLabel('sourceDropdown', 'All Sources');
        updateRatingDropdown();
        loadGallery(1);
    }
    function onRatingChange() {
        const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="ratingDropdown"]');
        if (btn) btn.textContent = getMultiLabel('ratingDropdown', 'All Ratings');
        updateSourceDropdown();
        loadGallery(1);
    }
    function onTypeChange() {
        const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="typeDropdown"]');
        if (btn) btn.textContent = getMultiLabel('typeDropdown', 'All Types');
        loadGallery(1);
    }
    function selectSort(el, value) { document.getElementById("sortDropdown").dataset.sort = value; const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="sortDropdown"]'); btn.textContent = el.textContent.trim(); document.getElementById("sortDropdown").classList.remove('open'); _syncDropdownAria(); btn.focus(); loadGallery(1); }
    document.addEventListener('click', function(e) { if (!e.target.closest('.gallery-dropdown')) { document.querySelectorAll('.gallery-dropdown-menu.open').forEach(m => m.classList.remove('open')); _syncDropdownAria(); } });
    document.addEventListener('keydown', function(e) {
        if (e.key !== 'Escape' || _escBail(e)) return;
        const open = document.querySelector('.gallery-dropdown-menu.open');
        if (!open) return;
        e.preventDefault();
        const focusInside = open.contains(document.activeElement) || document.activeElement === document.body;
        open.classList.remove('open'); _syncDropdownAria();
        const btn = document.querySelector('[data-action="toggle-dropdown"][data-arg="' + open.id + '"]')
            || (open.id === 'planSrcDropdown' ? document.getElementById('planSrcBtn') : null);
        if (btn && focusInside) btn.focus();
        e.stopPropagation();
    });

    // themed replacement for native confirm() (which ignores dark mode)
    function customConfirm(message, okLabel) {
        return new Promise(resolve => {
            const ov = document.createElement("div");
            ov.className = "custom-confirm-overlay";
            ov.innerHTML = `<div class="custom-confirm-box"><div class="custom-confirm-msg">${escapeHtml(message)}</div><div class="custom-confirm-btns"><button class="action-btn stop-btn" id="cfOk">${escapeHtml(okLabel || "Delete")}</button><button class="action-btn" id="cfCancel">Cancel</button></div></div>`;
            const previous = document.activeElement;
            const box = ov.querySelector('.custom-confirm-box');
            box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true');
            ov.querySelector('.custom-confirm-msg').id = 'cfMessage';
            box.setAttribute('aria-labelledby', 'cfMessage');
            document.body.appendChild(ov);
            let settled = false;
            const done = (v) => {
                if (settled) return;
                settled = true;
                document.removeEventListener("keydown", esc, true);
                ov.remove();
                if (previous && previous.isConnected) previous.focus();
                resolve(v);
            };
            ov.querySelector("#cfOk").onclick = () => done(true);
            ov.querySelector("#cfCancel").onclick = () => done(false);
            ov.addEventListener("click", (e) => { if (e.target === ov) done(false); });
            const esc = (e) => {
                if (e.key === "Escape") { if (_escBail(e)) return; e.preventDefault(); e.stopImmediatePropagation(); done(false); }
                else if (e.key === "Tab") {
                    e.preventDefault();
                    const next = document.activeElement === ov.querySelector('#cfOk') ? '#cfCancel' : '#cfOk';
                    ov.querySelector(next).focus();
                }
            };
            document.addEventListener("keydown", esc, true);
            ov.querySelector("#cfCancel").focus();
        });
    }
    // تابع حذف تصویر خراب
    let _viewerDeleteBusy = false;
    async function deleteViewerImage() {
        if (_viewerDeleteBusy) return;
        // capture identity NOW: confirm + fetch are awaits, and navigating
        // (or closing) during them must not retarget the delete or the
        // post-delete splice/viewer update at whatever is shown then
        const single = viewerSingle;
        const singleFilename = viewerSingleFilename;
        const singlePath = galleryPathFromUrl(viewerSingleUrl);
        const img = single ? null : galleryState.images[viewerIndex];
        if (!single && !img) return;
        _viewerDeleteBusy = true;
        try {
            if (!await customConfirm("Are you sure you want to delete this image? It will be removed from disk.", "Delete")) return;
            if (single) {
                let resp = await fetch("/api/gallery/delete_by_name", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ filename: singleFilename, filepath: singlePath }) });
                let data = await resp.json().catch(() => ({}));
                if (resp.ok) {
                    markDeleted(singlePath, singleFilename);
                    if (data.dedup_warning) showToast("Image deleted - duplicate-cleanup failed; it will finish on next Refresh", { warn: true, icon: WARN_ICON });
                    else showToast("Image deleted completely!", { icon: TRASH_ICON });
                    // only close if the viewer still shows the deleted file
                    if (viewerSingle && viewerSingleFilename === singleFilename
                            && galleryPathFromUrl(viewerSingleUrl) === singlePath) closeGalleryViewer();
                    loadGallery();
                } else {
                    showToast("Delete failed: not found in gallery", { warn: true, icon: WARN_ICON });
                }
                return;
            }
            let resp = await fetch("/api/gallery/delete", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: img.id}) });
            let data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                showToast("Delete failed: not found in gallery", { warn: true, icon: WARN_ICON });
                return;
            }
            markDeleted(img.filepath, img.filename);
            if (data.dedup_warning) showToast("Image deleted - duplicate-cleanup failed; it will finish on next Refresh", { warn: true, icon: WARN_ICON });
            else showToast("Image deleted completely!", { icon: TRASH_ICON });
            let card = document.querySelector(`.gallery-card[data-id="${CSS.escape(String(img.id))}"]`);
            if (card) card.remove();
            const at = galleryState.images.findIndex(i => i.id === img.id);
            if (at >= 0) galleryState.images.splice(at, 1);
            // viewer update only if it is still open on the deleted image;
            // if the user navigated away, keep their place (index shifts
            // left when the deleted slot was before them)
            const viewerEl = document.getElementById("galleryViewer");
            if (!viewerSingle && viewerIndex >= 0 && viewerEl && displayOf(viewerEl) !== 'none') {
                if (at >= 0 && at < viewerIndex) viewerIndex--;
                else if (at === viewerIndex) {
                    if (galleryState.images.length > 0) {
                        if (viewerIndex >= galleryState.images.length) {
                            viewerIndex = galleryState.images.length - 1;
                        }
                        showViewerImage();
                    } else {
                        closeGalleryViewer();
                    }
                }
            }
            // refetch the current page so the next page's first image
            // slides in to fill the vacated slot (viewerIndex still lands
            // on the same image after the shifted refetch)
            loadGallery();
        } catch (e) {
            showToast("Delete failed: " + e.message, { warn: true, icon: WARN_ICON });
        } finally {
            _viewerDeleteBusy = false;
        }
    }

    // تابع حالت تمرکز
    function toggleFocusMode() {
        const viewer = document.getElementById("galleryViewer");
        if (viewer) viewer.classList.toggle("focus");
        syncFocusCursor();
    }

    document.addEventListener("DOMContentLoaded", function() {
        // ponytail: Enter in any tag box starts its worker — but only inputs
        // WITHOUT their own add-tag-on-Enter handler (those carry
        // data-action="enter", so mapping them here would do both)
        // cycle27: zero/dan/anime_dl tag boxes add a chip on Enter via
        // autosuggest — mapping them here also started the download.
        const ENTER_TO_WORKER = {
            pixivTag: 'pixiv',
            eshuushuuUser: 'eshuushuu',
            xTag: 'x'
        };
        document.addEventListener("keydown", function(e) {
            if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
            const w = ENTER_TO_WORKER[e.target && e.target.id];
            if (w) { e.preventDefault(); startWorker(w); }
        });
        document.querySelectorAll('input[type="number"]').forEach(function(el) {
            el.addEventListener("input", function() {
                // fractional-step inputs (Anti-Ban Pause 0.5) keep their dot;
                // stripping it silently turned 0.5 into 5
                const step = parseFloat(this.step);
                if (step && step % 1 !== 0) {
                    let v = this.value.replace(/[^0-9.]/g, "");
                    const dot = v.indexOf(".");
                    if (dot !== -1) v = v.slice(0, dot + 1) + v.slice(dot + 1).replace(/\./g, "");
                    this.value = v;
                } else {
                    this.value = this.value.replace(/[^0-9]/g, "");
                }
            });
        });
    });

// viewer open: keys belong to the viewer only — stop anything aimed at the
// page behind it (hidden inputs, gallery shortcuts, scrolling). Registered
// last so the viewer's own key handler runs first; the fullscreen key (its
// handler runs first, and plain browsers rely on the native F11 default this
// guard would otherwise cancel), the viewer's controls and the delete-confirm
// dialog pass through.
document.addEventListener("keydown", function (e) {
    const viewer = document.getElementById("galleryViewer");
    if (!viewer || displayOf(viewer) !== "flex") return;
    if (e.key && e.key.toLowerCase() === String(uiConfig.fullscreen_key || "F11").toLowerCase()) return;
    const t = e.target;
    if (t && t.closest && (t.closest("#galleryViewer") || t.closest(".custom-confirm-overlay, .color-pop, .custom-select.open, .hp-picker, .ctx-menu"))) return;
    e.preventDefault();
    e.stopImmediatePropagation();
}, true);

// General keyboard scrolling for every UI panel, not just the Gallery.
// ArrowUp/ArrowDown move by a small step; PageUp/PageDown move by one viewport.
// The Gallery's dedicated handler above gets first refusal, preserving its
// grid-specific behavior. Text fields, selects, the image viewer and dialogs
// keep their native/own keyboard controls.
(function () {
    function canScroll(el) {
        if (!el || el.nodeType !== 1) return false;
        const oy = getComputedStyle(el).overflowY;
        return (oy === "auto" || oy === "scroll") && el.scrollHeight > el.clientHeight + 1;
    }

    function findScroller(start) {
        let el = start;
        while (el && el !== document.body && el !== document.documentElement) {
            if (canScroll(el)) return el;
            el = el.parentElement;
        }
        return null;
    }

    document.addEventListener("keydown", function (e) {
        if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
        if (!["ArrowDown", "ArrowUp", "PageDown", "PageUp"].includes(e.key)) return;
        if (isTypingTarget(e.target)) return;

        const viewer = document.getElementById("galleryViewer");
        if (viewer && displayOf(viewer) === "flex") return;
        if (_escAnyOpen('confirm', 'galleryDropdown', 'customSelect', 'datePicker', 'colorPop', 'ctx', 'jxlModal')) return;

        // Prefer the panel containing the focused control (e.g. the sidebar).
        // If focus is on the document body, use the currently visible tab.
        let scroller = findScroller(e.target);
        if (!scroller) scroller = findScroller(document.activeElement);

        if (!scroller) {
            const activeTab = document.querySelector(".tab-content:not([style*='display: none'])");
            if (activeTab) {
                const candidates = [...activeTab.querySelectorAll("*")].filter(canScroll);
                // Prefer the largest visible scroll region, avoiding tiny chips/dropdowns.
                candidates.sort((a, b) => (b.clientHeight * b.clientWidth) - (a.clientHeight * a.clientWidth));
                scroller = candidates[0] || (canScroll(activeTab) ? activeTab : null);
            }
        }
        if (!scroller) return;

        const step = e.key.startsWith("Arrow") ? 64 : Math.max(100, scroller.clientHeight * 0.85);
        const direction = (e.key === "ArrowDown" || e.key === "PageDown") ? 1 : -1;
        e.preventDefault();
        scroller.scrollBy({ top: direction * step, behavior: scrollBehavior() });
    });
})();

