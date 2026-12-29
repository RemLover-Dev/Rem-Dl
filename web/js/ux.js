/* Small, event-driven UI helpers. No polling, external assets or saved search text. */
(function () {
    'use strict';
    if (new URLSearchParams(window.location.hash.slice(1)).has('rems-token')) history.replaceState(null, '', window.location.pathname + window.location.search);

    // Delegated actions (CSP migration, cycles 20+22): inline handlers became
    // data-action/data-arg; dispatch is a fixed allowlist keyed by action and
    // event type, never eval or a window lookup by dataset value. Remaining
    // inline handlers are inventoried in docs/CSP_INLINE_PLAN.md; script-src
    // drops 'unsafe-inline' only when that inventory reaches zero.
    const ENTER_ACTIONS = {
        addEshuushuuTag: () => addEshuushuuTag(),
        addNekosiaTag: () => addNekosiaTag(),
        addGelbooruTag: () => addGelbooruTag(),
        addGsbooruTag: () => addGsbooruTag(),
        addKonaTag: () => addKonaTag(),
        addWatcherTag: () => addWatcherTag(),
        addRule34Tag: () => addRule34Tag(),
        addSafeTag: () => addSafeTag(),
        addSankakuTag: () => addSankakuTag(),
        addYandeTag: () => addYandeTag(),
        loadGallery: () => loadGallery(1),
        addGalleryRoot: () => addGalleryRoot(),
    };
    const ACTIONS = {
        'dropdown-check': ['click', (el, event) => {
            toggleDropdownCheck(el, event);
            if (el.dataset.then === 'renderHistory') renderHistory();
            else if (el.dataset.then === 'planOnSourceChange') planOnSourceChange();
        }],
        'toggle-worker': ['click', el => toggleWorker(el.dataset.arg)],
        'clear-log': ['click', el => clearLog(el.dataset.arg)],
        'live-color': ['input', el => updateLiveColor(el.dataset.arg, el.value)],
        'open-tab': ['click', el => openTab(el.dataset.arg, el)],
        'toggle-dropdown': ['click', el => {
            toggleDropdown(el.dataset.arg);
            if (el.dataset.then === 'loadGalleryRoots') loadGalleryRoots();
        }],
        'toggle-menu': ['click', el => toggleMenu(el.dataset.arg)],
        'select-sort': ['click', el => selectSort(el, el.dataset.arg)],
        'select-history-sort': ['click', el => selectHistorySort(el, el.dataset.arg)],
        'open-history-picker': ['click', el => openHistoryPicker(el)],
        'theme-mode': ['change', el => changeThemeMode(el.value)],
        'surface-style': ['change', el => changeSurfaceStyle(el.value)],
        'render-planning': ['input change', () => renderPlanning()],
        'history-search': ['input', el => historySearchInput(el.value)],
        'enter': ['keydown', (el, event) => {
            if (event.key !== 'Enter') return;
            if (el.dataset.prevent) event.preventDefault();
            const fn = ENTER_ACTIONS[el.dataset.arg];
            if (typeof fn === 'function') fn(); // '__proto__' etc. are not entries
        }],
    };
    for (const type of ['click', 'input', 'change', 'keydown']) {
        document.addEventListener(type, event => {
            const el = event.target.closest?.('[data-action]');
            const entry = el && ACTIONS[el.dataset.action];
            if (Array.isArray(entry) && entry[0].split(' ').includes(type)) entry[1](el, event);
        });
    }

    // Accessible names for controls that ship without one (~144 unlabeled):
    // derive from wrapping/for label, placeholder, title, visible text, then
    // a humanized id/name/value. Existing aria-label/labelledby wins; buttons
    // with real text already have a name and are left alone.
    function humanize(s) {
        return String(s || '').replace(/([a-z0-9])([A-Z])/g, '$1 $2')
            .replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim()
            .replace(/^./, c => c.toUpperCase());
    }
    function labelControl(el) {
        if (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby')) return;
        if (el.type === 'hidden') return;
        const text = (el.textContent || '').replace(/\s+/g, ' ').trim();
        if (el.tagName === 'BUTTON' && /[A-Za-z]{2,}/.test(text)) return;
        const wrap = el.closest('label');
        const label = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || wrap;
        const name = (label && label.textContent.replace(/\s+/g, ' ').trim())
            || el.getAttribute('placeholder') || el.title || text
            || humanize(el.id || el.name || el.value);
        if (name) el.setAttribute('aria-label', name.slice(0, 120));
    }
    function labelAll(root) {
        root.querySelectorAll?.('button, input, select, textarea').forEach(labelControl);
        if (root.matches?.('button, input, select, textarea')) labelControl(root);
    }
    labelAll(document);
    let labelQueued = false;
    new MutationObserver(() => {
        if (labelQueued) return;
        labelQueued = true;
        requestAnimationFrame(() => { labelQueued = false; labelAll(document); });
    }).observe(document.body, {childList: true, subtree: true});

    // Sidebar filter: 17 downloaders is a lot of scrolling to reach one.
    const navFilter = document.getElementById('navFilter');
    if (navFilter) {
        const groups = [...document.querySelectorAll('.tab-buttons .tab-group-content')];
        navFilter.addEventListener('input', () => {
            const q = navFilter.value.trim().toLowerCase();
            for (const group of groups) {
                let visible = 0;
                for (const btn of group.querySelectorAll('.tab-btn')) {
                    const match = !q || btn.textContent.toLowerCase().includes(q);
                    btn.hidden = !match;
                    if (match) visible++;
                }
                // a group with no matches (or a collapsed group being filtered)
                // must not leave its heading floating over nothing
                if (q && group.dataset.preFilterCollapsed === undefined)
                    group.dataset.preFilterCollapsed = group.classList.contains('collapsed') ? '1' : '';
                group.classList.toggle('collapsed',
                    q ? visible === 0 : group.dataset.preFilterCollapsed === '1');
                if (!q) delete group.dataset.preFilterCollapsed;
                const title = group.previousElementSibling;
                if (title) title.style.display = q && visible === 0 ? 'none' : '';
            }
        });
        navFilter.addEventListener('keydown', event => {
            if (event.key === 'Escape') { navFilter.value = ''; navFilter.dispatchEvent(new Event('input')); }
            if (event.key === 'Enter') {
                const first = document.querySelector('.tab-buttons .tab-btn:not([hidden])');
                if (first) first.click();
            }
        });
    }

    let dirty = false, revision = 0;
    const status = document.getElementById('settingsSaveStatus');
    const savedFields = new Set(['r34Key','r34Uid','danLogin','danApiKey','gelKey','gelUid','gsApiKey',
        'konaLogin','konaPassword','sankaLogin','sankaPassword','zeroLogin','zeroPassword',
        'pixivToken','pixivCookie',
        'xCookies','xUsername','autoJxlEnabled','autoJxlEffort',
        'verifyTls','apiTimeout','retryWait','antiBanPause','downloadRetries','reqRateLimit','dedupEnabled']);
    function setDirty(value) {
        dirty = value;
        const marker = document.getElementById('settingsDirtyMark');
        if (marker) marker.hidden = !value;
        if (status) status.textContent = value ? 'Unsaved changes' : 'All changes saved';
    }
    function edited(event) {
        if (savedFields.has(event.target.id) || event.target.classList.contains('blur-rating-box')) {
            revision++;
            setDirty(true);
        }
    }
    const optionsEl = document.getElementById('Options');
    if (optionsEl) {
        optionsEl.addEventListener('input', edited); // input only: change-on-blur after Ctrl+S re-dirtied saved values
    }
    window.addEventListener('beforeunload', event => {
        if (dirty) { event.preventDefault(); event.returnValue = ''; }
    });
    window.RemUX = {
        settingsRevision: () => revision,
        settingsSaved: started => setDirty(revision !== started),
        settingsFailed: () => { dirty = true; const m = document.getElementById('settingsDirtyMark'); if (m) m.hidden = false; if (status) status.textContent = 'Unsaved changes'; },
        hasUnsavedChanges: () => dirty
    };

    document.addEventListener('keydown', event => {
        if (event.defaultPrevented || event.isComposing || event.altKey || document.querySelector('.custom-confirm-overlay')) return;
        const viewer = document.getElementById('galleryViewer');
        if (viewer && viewer.style.display === 'flex') return;
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's' && (document.getElementById('Options') || {}).style?.display !== 'none') { event.preventDefault(); saveAllSettings(); }
        else if (!event.ctrlKey && !event.metaKey && !isTypingTarget(event.target)) {
            if (event.key === '/') { event.preventDefault(); openTab('Gallery'); const search = document.getElementById('gallerySearch'); search.focus(); search.select(); }
        }
    });

    const banner = document.getElementById('connectionBanner');
    const message = document.getElementById('connectionMessage');
    const retry = document.getElementById('connectionRetry');
    const signIn = document.getElementById('connectionSignIn');
    let everConnected = socket.connected, lastAuthCheck = 0, checking = false, connectionEpoch = 0;
    function showConnection(text, auth = false) {
        if (!banner) return;
        banner.hidden = false; if (message) message.textContent = text;
        if (retry) retry.hidden = auth; if (signIn) signIn.hidden = !auth;
    }
    socket.on('connect', () => {
        connectionEpoch++;
        if (banner) banner.hidden = true;
        if (everConnected) { showToast('Connection restored'); socket.emit('get_queue'); }
        everConnected = true;
    });
    socket.on('disconnect', reason => { connectionEpoch++; showConnection('Connection lost. Reconnecting… Downloads may still be running.'); if (reason === 'io server disconnect') socket.connect(); });
    socket.on('connect_error', async () => {
        showConnection('Unable to connect. Retrying automatically…');
        if (checking || Date.now() - lastAuthCheck < 10000) return;
        lastAuthCheck = Date.now(); checking = true;
        const epoch = connectionEpoch;
        try {
            const response = await fetch('/api/config', {cache:'no-store'});
            if (response.status === 401 && epoch === connectionEpoch && !socket.connected) {
                socket.disconnect();
                showConnection('Your session has ended. Sign in again to reconnect.', true);
            }
        } catch (_) { /* The connection message already explains network failure. */ }
        finally { checking = false; }
    });
    if (retry) retry.onclick = () => { lastAuthCheck = 0; socket.disconnect(); socket.connect(); };
    if (signIn) signIn.onclick = async () => {
        if (dirty && !await customConfirm('Sign in again? Unsaved settings on this page will be lost.', 'Sign in')) return;
        dirty = false; window.location.assign(withBase('/'));
    };
})();
