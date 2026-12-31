/* Small, event-driven UI helpers. No polling, external assets or saved search text. */
(function () {
    'use strict';
    if (new URLSearchParams(window.location.hash.slice(1)).has('rems-token')) history.replaceState(null, '', window.location.pathname + window.location.search);

    // Delegated actions (CSP migration, cycles 20+22+23): inline handlers
    // became data-action/data-arg (data-ctx for contextmenu); dispatch is a
    // fixed allowlist keyed by action and event type, never eval or a
    // window lookup by dataset value. Inventory is zero (cycle 23), so
    // script-src no longer needs 'unsafe-inline'.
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
        installExtensionFromForm: () => installExtensionFromForm(),
        addGalleryRoot: () => addGalleryRoot(),
    };
    const CALL_ACTIONS = {
        browseFolder: () => browseFolder(),
        saveProxySettings: () => saveProxySettings(),
        saveColors: () => saveColors(),
        resetColors: () => resetColors(),
        saveWallpapersUI: () => saveWallpapersUI(),
        resetWallpapersUI: () => resetWallpapersUI(),
        toggleGalleryBlur: () => toggleGalleryBlur(),
        onGalleryFavBtn: () => onGalleryFavBtn(),
        rescanGallery: () => rescanGallery(),
        addGalleryRoot: () => addGalleryRoot(),
        selectAllCurrentPage: () => selectAllCurrentPage(),
        clearSelection: () => clearSelection(),
        selectCopy: () => selectCopy(),
        selectDelete: () => selectDelete(),
        exitSelectMode: () => exitSelectMode(),
        clearHistory: () => clearHistory(),
        clearImageHistory: () => clearImageHistory(),
        updateNekoDropdown: () => updateNekoDropdown(),
        updateNekosLifeFormat: () => updateNekosLifeFormat(),
        startPixivLogin: () => startPixivLogin(),
        exchangePixivCookie: () => exchangePixivCookie(),
        importXCookie: () => importXCookie(),
        savePerformanceMode: () => savePerformanceMode(),
        saveViewerZoomStep: () => saveViewerZoomStep(),
        saveViewerPostSharpen: () => saveViewerPostSharpen(),
        saveViewerHdr: () => saveViewerHdr(),
        saveViewerIntent: () => saveViewerIntent(),
        saveFilenameTemplate: () => saveFilenameTemplate(),
        saveTagBlacklistMode: () => saveTagBlacklistMode(),
        downloadLibraryBackup: () => downloadLibraryBackup(),
        openDupReview: () => openDupReview(),
        saveDupReviewMode: () => saveDupReviewMode(),
        saveTagRelation: () => saveTagRelation(),
        saveSourceFilter: () => saveSourceFilter(),
        restoreLibraryBackup: () => restoreLibraryBackup(),
        saveZoomPersistence: () => saveZoomPersistence(),
        saveUntaggedPolicy: () => saveUntaggedPolicy(),
        saveHdrTonemap: () => saveHdrTonemap(),
        filterSettingsInput: () => filterSettings(document.getElementById("settingsSearch").value),
        viewerZoomFitWidth: () => window.viewerZoomFitWidth && window.viewerZoomFitWidth(),
        viewerZoomActualSize: () => window.viewerZoomActualSize && window.viewerZoomActualSize(),
        saveAllSettings: () => saveAllSettings(),
        signOut: () => signOut(),
        loadTagExcludes: () => loadTagExcludes(),
        addTagExclude: () => addTagExclude(),
        openPlanEntryModal: () => openPlanEntryModal(),
        openPlanBulkModal: () => openPlanBulkModal(),
        planningListDedupe: () => planningListDedupe(),
        clearPlanningCompleted: () => clearPlanningCompleted(),
        clearPlanningAll: () => clearPlanningAll(),
        planShowMore: () => planShowMore(),
        clearNotifications: () => clearNotifications(),
        checkGelWatchersNow: () => checkGelWatchersNow(),
        loadExtensions: () => loadExtensions(),
        loadPlugins: () => loadPlugins(),
        importThemePackText: () => importThemePackText(),
        installExtensionFromForm: () => installExtensionFromForm(),
        saveGelWatcher: () => saveGelWatcher(),
        cancelGelWatcherEdit: () => cancelGelWatcherEdit(),
        updatePixivMode: () => updatePixivMode(),
        closeGalleryViewer: () => closeGalleryViewer(),
        toggleViewerFav: () => toggleViewerFav(),
        copyViewerImage: () => copyViewerImage(),
        deleteViewerImage: () => deleteViewerImage(),
        toggleFocusMode: () => toggleFocusMode(),
        browseGalleryRoot: (el, event) => browseGalleryRoot(event),
        xCookieFileChosen: el => xCookieFileChosen(el),
        onWatcherSourceChange: el => onWatcherSourceChange(el),
        planToggleMenu: el => planToggleMenu(el.dataset.arg2),
        toggleGifExclusion: el => toggleGifExclusion(el.dataset.arg2, el.dataset.arg3),
        viewerNav: el => viewerNav(Number(el.dataset.arg2)),
        toggleFilmstrip: () => toggleFilmstrip(),
        saveFilmstripSettings: () => saveFilmstripSettings(),
    };
    const CHIP_REMOVERS = {
        removeRule34Tag: t => removeRule34Tag(t),
        removeWatcherTag: t => removeWatcherTag(t),
        removeZerochanTag: t => removeZerochanTag(t),
        removeAnimeDlTag: t => removeAnimeDlTag(t),
        removeDanTag: t => removeDanTag(t),
        'gelbooruChips.remove': t => gelbooruChips.remove(t),
        'eshuushuuChips.remove': t => eshuushuuChips.remove(t),
        'gsbooruChips.remove': t => gsbooruChips.remove(t),
        'konaChips.remove': t => konaChips.remove(t),
        'nekosiaChips.remove': t => nekosiaChips.remove(t),
        'safeChips.remove': t => safeChips.remove(t),
        'sankakuChips.remove': t => sankakuChips.remove(t),
        'yandeChips.remove': t => yandeChips.remove(t),
    };
    const ACTIONS = {
        'dropdown-check': ['click', (el, event) => {
            toggleDropdownCheck(el, event);
            el.closest('.gallery-dropdown-menu')?.querySelectorAll('.dd-item').forEach(item => {
                const cb = item.querySelector('input[type="checkbox"]');
                if (cb && item.getAttribute('role') === 'checkbox')
                    item.setAttribute('aria-checked', String(cb.checked));
            });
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
        'select-stars': ['click', el => selectStars(el, el.dataset.arg)],
        'select-label': ['click', el => selectLabel(el, el.dataset.arg)],
        'select-history-sort': ['click', el => selectHistorySort(el, el.dataset.arg)],
        'open-history-picker': ['click', el => openHistoryPicker(el)],
        'theme-mode': ['change', el => changeThemeMode(el.value)],
        'surface-style': ['change', el => changeSurfaceStyle(el.value)],
        'render-planning': ['input change', () => renderPlanning()],
        'history-search': ['input', el => historySearchInput(el.value)],
        'call': ['click change', (el, event) => {
            // Per-arg event: buttons fire click only (keydown+click double-fired
            // toggles); selects/file/number inputs fire change only.
            // cycle27: derive from element type — the old name list omitted
            // savePerformanceMode/loadTagExcludes/toggleGifExclusion, whose
            // enhanced selects only dispatch change, so they were dead.
            const changeOnly = el.tagName === 'SELECT' || (el.tagName === 'INPUT' && ['file','number'].includes(el.type));
            if (event.type !== (changeOnly ? 'change' : 'click')) return;
            const fn = Object.hasOwn(CALL_ACTIONS, el.dataset.arg) ? CALL_ACTIONS[el.dataset.arg] : null;
            if (typeof fn === 'function') fn(el, event);
        }],
        'fullscreen-key': ['click keydown blur', (el, event) => {
            if (event.type === 'click') startFullscreenKeyCapture();
            else if (event.type === 'keydown') captureFullscreenKey(event);
            else cancelFullscreenKeyCapture();
        }],
        'search-tag': ['click', el => searchGalleryTag(el.dataset.arg)],
        'search-dims': ['click', el => searchGalleryDims(Number(el.dataset.arg), Number(el.dataset.arg2))],
        'pick-wp': ['click', el => pickWpBox(el.dataset.arg, el.dataset.arg2)],
        'upload-wp': ['change', el => uploadWpBox(el.dataset.arg, el.dataset.arg2, el)],
        'open-full': ['click', el => openFullImage(el.dataset.arg, el.dataset.arg2, el)],
        'chip-remove': ['click', el => {
            const fn = Object.hasOwn(CHIP_REMOVERS, el.dataset.arg) ? CHIP_REMOVERS[el.dataset.arg] : null;
            if (typeof fn !== 'function') return;
            const box = el.parentElement;
            const idx = box ? [...box.querySelectorAll('[data-action="chip-remove"]')].indexOf(el) : -1;
            const hadFocus = document.activeElement === el;
            fn(el.dataset.arg2);
            if (hadFocus && box && box.isConnected) {
                const chips = box.querySelectorAll('[data-action="chip-remove"]');
                (chips[Math.min(idx, chips.length - 1)] || box.closest('.tab-content')?.querySelector('input[type="text"]'))?.focus();
            }
        }],
        'nekosapi-toggle': ['click', el => nekosapiTagToggle(el, 0)],
        'watcher-edit': ['click', el => editGelWatcher(el.dataset.arg)],
        'watcher-toggle': ['click', el => toggleGelWatcher(el.dataset.arg, el.dataset.arg2 === 'true')],
        'watcher-delete': ['click', el => deleteGelWatcher(el.dataset.arg)],
        'extension-install': ['click', el => installExtension(el.dataset.arg)],
        'extension-toggle': ['click', el => toggleExtension(el.dataset.arg, el.dataset.arg2 === 'true')],
        'extension-uninstall': ['click', el => uninstallExtension(el.dataset.arg)],
        'extension-check-update': ['click', el => checkExtensionUpdate(el.dataset.arg)],
        'theme-assign': ['click', el => assignThemePack(el.dataset.arg, el.dataset.arg2)],
        'theme-export': ['click', el => exportThemePack(el.dataset.arg)],
        'theme-delete': ['click', el => deleteThemePack(el.dataset.arg)],
        'theme-import-file': ['change', el => importThemePackFile(el)],
        'plugin-approve': ['click', el => approvePlugin(el.dataset.arg, el)],
        'plugin-enable': ['click', el => pluginAction('enable', el.dataset.arg, el.dataset.arg2)],
        'plugin-revoke': ['click', el => pluginAction('revoke', el.dataset.arg)],
        'plugin-rotate': ['click', el => pluginAction('rotate', el.dataset.arg)],
        'plugin-run': ['click', el => pluginAction('run', el.dataset.arg)],
        'plugin-format': ['change', el => pluginFormatOptin(el.dataset.arg, el.dataset.arg2, el.checked)],
        'remove-tag-exclude': ['click', el => removeTagExclude(el.dataset.arg)],
        'flash-notif': ['click', el => flashNotif(Number(el.dataset.arg))],
        'pixiv-artist': ['click', el => pixivGotoArtist(el.dataset.arg)],
        'toast-dismiss': ['click', el => el.parentElement.remove()],
        'hp-day': ['click', el => hpPickDay(Number(el.dataset.arg))],
        'hp-month': ['click', el => hpPickMonth(Number(el.dataset.arg))],
        'hp-year': ['click', el => hpPickYear(Number(el.dataset.arg))],
        'hp-nav-year': ['click', el => hpNavYear(Number(el.dataset.arg))],
        'hp-nav': ['click', el => hpNav(Number(el.dataset.arg))],
        'hp-view': ['click', el => hpToggleView(el.dataset.arg)],
        'hp-live-hour': ['input change', (el, event) => event.type === 'input' ? hpLiveHour(el) : hpSetHour(el.value)],
        'hp-live-min': ['input change', (el, event) => event.type === 'input' ? hpLiveMin(el) : hpSetMin(el.value)],
        'hp-clear': ['click', () => hpClear()],
        'hp-apply': ['click', () => hpApply()],
        'toggle-history-expanded': ['click', () => toggleHistoryExpanded()],
        'queue-history': ['click', el => queueHistoryEntry(el.dataset.arg, el.dataset.arg2, el.dataset.arg3, el.dataset.arg4 === 'true', el.dataset.arg5 || undefined)],
        'toggle-favorite': ['click', el => toggleFavorite(el.dataset.arg, el.dataset.arg2)],
        'remove-history': ['click', el => removeFromHistory(el.dataset.arg, el.dataset.arg2, el.dataset.arg3)],
        'jump-site': ['click', el => jumpToSite(el.dataset.arg, el.dataset.arg2)],
        'remove-image-history': ['click', el => removeImageHistory(Number(el.dataset.arg))],
        'toggle-image-history-fav': ['click', el => toggleImageHistoryFav(el.dataset.arg, el)],
        'reset-gallery-filters': ['click', () => resetGalleryFilters()],
        'gallery-card-select': ['click', el => galleryCardSelectClick(el.dataset.arg, el.checked)],
        'open-gallery-viewer': ['click', el => openGalleryViewer(el.dataset.arg)],
        'gallery-fav': ['click', el => toggleGalleryFav(el.dataset.arg)],
        'load-gallery': ['click', el => loadGallery(Number(el.dataset.arg), false, true)],
        'page-jump': ['click', el => pageJumpInput(el)],
        'toggle-source-box': ['click', el => toggleSourceBox(el)],
        'enter': ['keydown', (el, event) => {
            if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
            if (el.dataset.prevent) event.preventDefault();
            const fn = Object.hasOwn(ENTER_ACTIONS, el.dataset.arg) ? ENTER_ACTIONS[el.dataset.arg] : null;
            if (typeof fn === 'function') fn(); // '__proto__' etc. are not entries
        }],
    };
    const CTX_ACTIONS = {
        'tag-ctx': (el, event) => tagContextMenu(event, el.dataset.arg, el.dataset.arg2),
        'dims-ctx': (el, event) => dimsContextMenu(event, Number(el.dataset.arg), Number(el.dataset.arg2)),
        'nekosapi-toggle': (el, event) => { event.preventDefault(); nekosapiTagToggle(el, 1); },
        'history-image-ctx': (el, event) => historyImageContextMenu(event, el.dataset.arg),
        'gallery-card-ctx': (el, event) => galleryCardContextmenu(event, el.dataset.arg),
    };
    for (const type of ['click', 'input', 'change', 'keydown', 'blur']) {
        document.addEventListener(type, event => {
            const stopEl = event.target.closest?.('[data-stop]');
            const el = event.target.closest?.('[data-action]');
            if (stopEl && stopEl !== el) { event.stopPropagation(); return; }
            if (stopEl) event.stopPropagation();
            const entry = el && Object.hasOwn(ACTIONS, el.dataset.action) ? ACTIONS[el.dataset.action] : null;
            if (Array.isArray(entry) && entry[0].split(' ').includes(type)) entry[1](el, event);
        }, type === 'blur');
    }
    // Enter/Space activate the span/div button-likes (tag chips, nekosapi
    // rows, date-picker cells); Delete on a nekosapi row = exclude (the
    // right-click path); arrows walk the date grid
    document.addEventListener('keydown', event => {
        const el = event.target.closest?.('[data-action]');
        if (!el) return;
        const act = el.dataset.action;
        if (act === 'nekosapi-toggle' && (event.key === 'Delete' || event.key === 'Backspace')) {
            event.preventDefault(); nekosapiTagToggle(el, 1); return;
        }
        if (el.classList.contains('dd-item')
                && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
            const items = [...el.closest('.gallery-dropdown-menu')
                .querySelectorAll('.dd-item')];
            const i = items.indexOf(el);
            const next = event.key === 'Home' ? items[0]
                : event.key === 'End' ? items[items.length - 1]
                : items[i + (event.key === 'ArrowDown' ? 1 : -1)];
            if (next) { event.preventDefault(); next.focus(); }
            return;
        }
        if (el.classList.contains('g-tag-pill')
                && ['ArrowRight', 'ArrowLeft', 'ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
            // Roving tabindex: one tab stop per pill group (viewer meta can
            // hold 60+ pills); arrows walk the group, Enter/Space activate.
            const pills = [...el.parentElement.querySelectorAll('.g-tag-pill[data-action]')];
            const i = pills.indexOf(el);
            const next = event.key === 'Home' ? pills[0]
                : event.key === 'End' ? pills[pills.length - 1]
                : pills[i + (['ArrowRight', 'ArrowDown'].includes(event.key) ? 1 : -1)];
            if (next) {
                event.preventDefault();
                pills.forEach(p => { p.tabIndex = p === next ? 0 : -1; });
                next.focus();
            }
            return;
        }
        if ((act === 'hp-day' || act === 'hp-month' || act === 'hp-year')
                && (event.key.startsWith('Arrow') || event.key === 'Home' || event.key === 'End')) {
            const cells = [...el.parentElement.querySelectorAll(`[data-action="${act}"]`)];
            const cols = act === 'hp-day' ? 7 : act === 'hp-month' ? 3 : 4;
            const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -cols, ArrowDown: cols }[event.key];
            const next = event.key === 'Home' ? cells[0]
                : event.key === 'End' ? cells[cells.length - 1]
                : cells[cells.indexOf(el) + step];
            // always consume: at a grid boundary the key must not fall
            // through to gallery paging/scroll behind the picker
            event.preventDefault(); event.stopPropagation();
            if (next) {
                cells.forEach(c => { c.tabIndex = c === next ? 0 : -1; });
                next.focus();
            }
            return;
        }
        // Enter/Space activation lives in the generic handler below
        // (labelAll section) — a second click() here double-toggled
        // in-place rows (nekosapi) and open/closed the history picker.
    });
    let _longPressTimer = 0, _longPressAt = 0, _longPressEl = null;
    document.addEventListener('contextmenu', event => {
        if (_longPressEl) { event.preventDefault(); return; }
        const el = event.target.closest?.('[data-ctx]');
        const fn = el && Object.hasOwn(CTX_ACTIONS, el.dataset.ctx) ? CTX_ACTIONS[el.dataset.ctx] : null;
        if (typeof fn === 'function') fn(el, event);
    });
    // long-press = right-click for touch (iOS Safari fires no contextmenu
    // on most elements): 500ms hold, movement/scroll cancels, the click
    // that follows the release is swallowed so the card doesn't also open
    document.addEventListener('pointerdown', event => {
        if (event.pointerType === 'mouse') return;
        const el = event.target.closest?.('[data-ctx]');
        if (!el) return;
        const x = event.clientX, y = event.clientY;
        let fired = false;
        clearTimeout(_longPressTimer);
        _longPressTimer = setTimeout(() => {
            fired = true;
            _longPressAt = Date.now();
            _longPressEl = el;
            const fn = Object.hasOwn(CTX_ACTIONS, el.dataset.ctx) ? CTX_ACTIONS[el.dataset.ctx] : null;
            if (typeof fn === 'function') fn(el, {
                target: el, clientX: x, clientY: y,
                preventDefault() {}, stopPropagation() {},
            });
        }, 500);
        const cancel = e => {
            if (e.type === 'pointermove') {
                if (Math.hypot(e.clientX - x, e.clientY - y) < 10) return;
                clearTimeout(_longPressTimer); return; // keep pointerup: re-anchor below
            }
            clearTimeout(_longPressTimer);
            if (fired) { // swallow window runs from release, not from timer fire
                _longPressAt = Date.now();
                setTimeout(() => { if (_longPressEl === el) _longPressEl = null; }, 700);
            }
            document.removeEventListener('pointermove', cancel);
            document.removeEventListener('pointerup', cancel);
            document.removeEventListener('pointercancel', cancel);
        };
        document.addEventListener('pointermove', cancel);
        document.addEventListener('pointerup', cancel);
        document.addEventListener('pointercancel', cancel);
    });
    document.addEventListener('click', event => {
        if (_longPressEl && Date.now() - _longPressAt < 700 && _longPressEl.contains(event.target)) {
            event.preventDefault(); event.stopPropagation();
            _longPressEl = null;
        }
    }, true);
    // Hover previews (was onmouseenter/onmouseleave): mouseover/out with a
    // relatedTarget containment check simulates enter/leave per card.
    for (const [type, on] of [['mouseover', 1], ['mouseout', 0]]) {
        document.addEventListener(type, event => {
            const el = event.target.closest?.('[data-hover]');
            if (!el || (event.relatedTarget && el.contains(event.relatedTarget))) return;
            galleryHoverPreview(el, on);
        });
    }
    // Image error/load don't bubble: capture phase (was onerror/onload).
    document.addEventListener('error', event => {
        const el = event.target;
        if (!el.dataset || !el.dataset.img) return;
        if (el.dataset.img === 'thumb') thumbRetry(el);
        else if (el.dataset.img === 'fb' && el.dataset.fb && el.src !== el.dataset.fb) el.src = el.dataset.fb;
        else if (el.dataset.img === 'hide') el.style.display = 'none';
    }, true);
    document.addEventListener('load', event => {
        const el = event.target;
        if (el.dataset && el.dataset.img === 'thumb') thumbLoaded(el);
    }, true);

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
        // Native label association stays live when its text changes (watcher
        // "Watch tags:" -> "Account:"); a stamped aria-label would go stale.
        if (label) return;
        const name = el.getAttribute('placeholder') || el.title || text
            || humanize(el.id || el.name || el.value);
        if (name) el.setAttribute('aria-label', name.slice(0, 120));
    }
    function labelAll(root) {
        root.querySelectorAll?.('button, input, select, textarea').forEach(labelControl);
        if (root.matches?.('button, input, select, textarea')) labelControl(root);
        // cycle26: mouse-only [data-action] divs/spans get keyboard access;
        // cycle41: include the added root itself — gallery cards/dd-items
        // arrive as direct children, querySelectorAll only saw descendants
        const actionEls = [...(root.querySelectorAll?.('[data-action]') || [])];
        if (root.matches?.('[data-action]')) actionEls.unshift(root);
        actionEls.forEach(el => {
            if (/^(BUTTON|A|INPUT|SELECT|TEXTAREA)$/.test(el.tagName)) return;
            if (!el.hasAttribute('tabindex')) el.tabIndex = 0;
            const cb = el.classList.contains('dd-item')
                ? el.querySelector('input[type="checkbox"]') : null;
            if (cb) {
                // one tab stop per item: the div is the checkbox, the
                // native input is decoration (was 2 stops + button>checkbox)
                if (!el.hasAttribute('role')) el.setAttribute('role', 'checkbox');
                el.setAttribute('aria-checked', String(cb.checked));
                cb.tabIndex = -1;
                cb.setAttribute('aria-hidden', 'true');
            } else if (!el.hasAttribute('role')) el.setAttribute('role', 'button');
            labelControl(el);
        });
        // Tag pills: roving tabindex so a 60-pill meta panel is one tab
        // stop, not sixty (arrows move within the group, see keydown).
        const pillGroups = new Map();
        const pills = [...(root.querySelectorAll?.('.g-tag-pill[data-action]') || [])];
        if (root.matches?.('.g-tag-pill[data-action]')) pills.unshift(root);
        for (const pill of pills) {
            const group = pillGroups.get(pill.parentElement) || [];
            group.push(pill);
            pillGroups.set(pill.parentElement, group);
        }
        for (const group of pillGroups.values()) {
            const current = group.find(p => p.tabIndex === 0) || group[0];
            group.forEach(p => { p.tabIndex = p === current ? 0 : -1; });
        }
    }
    document.addEventListener('keydown', event => {
        if (event.isComposing || event.keyCode === 229) return;
        if (event.key !== 'Enter' && event.key !== ' ') return;
        const el = event.target.closest?.('[data-action]');
        if (!el || /^(BUTTON|A|INPUT|SELECT|TEXTAREA)$/.test(el.tagName)) return;
        event.preventDefault(); el.click();
    });
    labelAll(document);
    // cycle27: label only added subtrees — a full-DOM scan per mutation
    // frame walked thousands of cards/pills during download floods.
    let labelQueued = false;
    const pendingRoots = new Set();
    new MutationObserver(mutations => {
        for (const m of mutations) for (const n of m.addedNodes) if (n.nodeType === 1) pendingRoots.add(n);
        if (labelQueued || !pendingRoots.size) return;
        labelQueued = true;
        requestAnimationFrame(() => {
            labelQueued = false;
            const roots = [...pendingRoots]; pendingRoots.clear();
            roots.forEach(r => { if (r.isConnected) labelAll(r); });
        });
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
                    const name = (btn.getAttribute('aria-label') || btn.textContent).toLowerCase();
                    const match = !q || name.includes(q);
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
                if (title) {
                    title.style.display = q && visible === 0 ? 'none' : '';
                    title.setAttribute('aria-expanded', String(!group.classList.contains('collapsed')));
                    title.classList.toggle('collapsed', group.classList.contains('collapsed'));
                    if (group.id) title.setAttribute('aria-controls', group.id);
                }
            }
        });
        navFilter.addEventListener('keydown', event => {
            if (event.key === 'Escape' && navFilter.value && !(typeof _escBail === 'function' && _escBail(event))) { event.preventDefault(); event.stopPropagation(); navFilter.value = ''; navFilter.dispatchEvent(new Event('input')); }
            if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229
                    && navFilter.value.trim()) {
                const first = [...document.querySelectorAll('.tab-buttons .tab-btn:not([hidden])')]
                    .find(btn => !btn.closest('.collapsed'));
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
    // Settings tab button name carries dirty/JXL state (dots are aria-hidden)
    window.__syncSettingsLabel = () => {
        const dot = document.getElementById('jxlDot');
        const btn = dot && dot.closest('button');
        if (!btn) return;
        const parts = ['Settings'];
        if (dirty) parts.push('unsaved changes');
        if (dot.style.display && dot.style.display !== 'none') parts.push('JPEG XL conversion running');
        btn.setAttribute('aria-label', parts.join(', '));
    };
    function setDirty(value) {
        dirty = value;
        const marker = document.getElementById('settingsDirtyMark');
        if (marker) marker.hidden = !value;
        window.__syncSettingsLabel();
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
        settingsFailed: () => setDirty(true),
        hasUnsavedChanges: () => dirty
    };

    document.addEventListener('keydown', event => {
        if (event.defaultPrevented || event.isComposing || event.altKey || (typeof _escLayerOpen === 'function' && _escLayerOpen('confirm'))) return;
        const viewer = document.getElementById('galleryViewer');
        if (viewer && getComputedStyle(viewer).display === 'flex') return;
        const options = document.getElementById('Options');
        // Options starts hidden via .u-hidden (inline ''), so inline-style
        // check hijacked Ctrl+S on every tab; use computed display
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's' && options && getComputedStyle(options).display !== 'none') { event.preventDefault(); saveAllSettings(); }
        else if (!event.ctrlKey && !event.metaKey && !isTypingTarget(event.target)) {
            // '/' must not jump behind an open modal/popup/menu
            const popupOpen = typeof _escAnyOpen === 'function' && _escAnyOpen('confirm', 'ctx', 'customSelect', 'galleryDropdown', 'datePicker', 'colorPop', 'jxlModal');
            if (event.key === '/' && !popupOpen) { event.preventDefault(); openTab('Gallery'); const search = document.getElementById('gallerySearch'); search.focus(); search.select(); }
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
