// Theme packs + plugin protocol UI. Loaded after script.js/ux.js;
// globals from those files (escapeHtml, showToast, galleryState,
// viewerIndex, gallerySelected, viewerNav, ...) are only touched at
// call time. All wiring goes through the ux.js data-action allowlist.
(function () {
    'use strict';
    let themes = [];
    let removedThemes = [];
    let assignment = { dark: 'rem-default-dark', light: 'rem-default-light' };
    let plugins = [];
    let externalTimer = null;
    let lastPublished = '';
    // Load sequencing: overlapping loads (boot + mutation reloads)
    // could land out of order and resurrect deleted themes/plugins
    // or a pre-assign assignment. Mutations bump the sequence too,
    // so a load issued before a mutation never overwrites it.
    let _themesSeq = 0;
    let _pluginsSeq = 0;
    let _externalBusy = false;
    let _externalGen = 0;

    // Server-derived vars are already sanitized; re-check client-side so
    // a compromised response still cannot smuggle CSS text into :root.
    const SAFE_COLOR = /^(#[0-9a-f]{6}|rgba\(\d{1,3}, \d{1,3}, \d{1,3}, [\d.]+\))$/;
    const PACK_VARS = ['--title-color', '--accent-color', '--text-color',
        '--tab-text', '--muted', '--bg', '--surface', '--surface-2',
        '--surface-3', '--border-color', '--line', '--panel-bg',
        '--input-bg', '--tab-active-bg', '--btn-start-bg',
        '--btn-start-text', '--btn-stop-bg', '--btn-stop-text',
        '--accent-hover', '--accent-active', '--accent-soft',
        '--accent-pressed', '--focus-ring', '--accent-glow'];

    function currentVariant() {
        return document.documentElement.getAttribute('data-theme') === 'light'
            ? 'light' : 'dark';
    }

    window.applyThemePack = function (variant) {
        variant = variant === 'light' ? 'light' : 'dark';
        const theme = themes.find(t => t.id === assignment[variant]);
        const root = document.documentElement;
        if (!theme || (theme.is_default && theme.variant === variant)) {
            // Default pack: clear overrides, legacy palette stays exact.
            PACK_VARS.forEach(v => root.style.removeProperty(v));
            root.removeAttribute('data-theme-pack');
            return;
        }
        for (const [key, value] of Object.entries(theme.css_vars || {})) {
            if (PACK_VARS.includes(key) && SAFE_COLOR.test(value))
                root.style.setProperty(key, value);
        }
        root.setAttribute('data-theme-pack', theme.id);
        const meta = document.querySelector('meta[name="theme-color"]');
        if (meta && SAFE_COLOR.test(theme.colors.background))
            meta.content = theme.colors.background;
    };

    function themeStatus(html) {
        const el = document.getElementById('themePackStatus');
        if (el) el.innerHTML = html;
    }

    function renderThemes() {
        const list = document.getElementById('themePackList');
        if (!list) return;
        list.innerHTML = themes.map(t => {
            const slots = ['dark', 'light']
                .filter(v => assignment[v] === t.id);
            const swatches = ['accent', 'accent2', 'background', 'surface', 'text']
                .map(k => `<span class="theme-pack-swatch" title="${k}" style="background:${escapeHtml(t.colors[k])}"></span>`)
                .join('');
            const slotBtn = (v, label) =>
                `<button class="action-btn" type="button" title="Use for ${v}" aria-label="Use ${escapeHtml(t.name)} for ${v}" data-action="theme-assign" data-arg="${escapeHtml(t.id)}" data-arg2="${v}"${assignment[v] === t.id ? ' disabled' : ''}>${label}</button>`;
            return `<div class="theme-pack-card${slots.length ? ' assigned' : ''}">` +
                `<div class="theme-pack-swatches">${swatches}</div>` +
                `<div class="theme-pack-name">${escapeHtml(t.name)}</div>` +
                `<div class="theme-pack-meta">${escapeHtml(t.variant)} · v${escapeHtml(t.version)}` +
                (t.author ? ` · ${escapeHtml(t.author)}` : '') +
                (slots.length ? ' · in use ' + slots.map(v => v === 'dark' ? 'D' : 'L').join('+') : '') + `</div>` +
                (t.description ? `<div class="theme-pack-meta">${escapeHtml(t.description)}</div>` : '') +
                `<div class="theme-pack-actions">` +
                slotBtn('dark', 'D') + slotBtn('light', 'L') +
                `<button class="action-btn" type="button" data-action="theme-export" data-arg="${escapeHtml(t.id)}">Export</button>` +
                `<button class="action-btn stop-btn" type="button" data-action="theme-delete" data-arg="${escapeHtml(t.id)}">Remove</button>` +
                `</div></div>`;
        }).join('') + (removedThemes.length
            ? `<div class="theme-pack-card"><div class="theme-pack-name">Removed packs</div>` +
              `<div class="theme-pack-meta">${removedThemes.length} hidden</div>` +
              `<div class="theme-pack-actions"><button class="action-btn" type="button" data-action="theme-restore">Restore all</button></div></div>`
            : '');
    }

    async function loadThemes() {
        const seq = ++_themesSeq;
        try {
            const r = await fetch('/api/themes', { cache: 'no-store' });
            const d = await r.json();
            if (seq !== _themesSeq) return;
            if (!r.ok || !d.success) throw new Error(d.error || 'themes failed');
            themes = d.themes;
            assignment = d.assignment;
            removedThemes = d.removed || [];
            renderThemes();
            window.applyThemePack(currentVariant());
        } catch (e) {
            if (seq === _themesSeq)
                themeStatus('Could not load theme packs: ' + escapeHtml(e.message || e));
        }
    }

    async function postJson(path, body) {
        const r = await fetch(path, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok || !d.success)
            throw new Error(d.error || (d.errors || []).join('; ') || 'request failed');
        return d;
    }

    window.assignThemePack = async function (id, variant) {
        _themesSeq++;  // invalidate loads issued before this mutation
        try {
            const d = await postJson('/api/themes/assign', { id, variant });
            assignment = d.assignment;
            renderThemes();
            if (variant === currentVariant()) {
                // Re-run the legacy palette first so switching back to
                // Default restores it exactly, then layer the pack.
                if (typeof applyRenderTheme === 'function')
                    applyRenderTheme(variant);
                else window.applyThemePack(variant);
            }
            showToast('Theme pack applied', { key: 'themes' });
        } catch (e) { showToast(e.message, { warn: true, key: 'themes' }); }
    };

    window.importThemePackText = async function () {
        _themesSeq++;  // invalidate loads issued before this mutation
        const box = document.getElementById('themeImportText');
        const text = (box?.value || '').trim();
        if (!text) { themeStatus('Paste theme JSON first.'); return; }
        try {
            const d = await postJson('/api/themes/import', { text });
            if (box) box.value = '';
            themeStatus('Imported ' + escapeHtml(d.theme.name) +
                (d.warnings?.length
                    ? ' <span class="warn">' + d.warnings.map(escapeHtml).join('; ') + '</span>'
                    : ''));
            await loadThemes();
        } catch (e) { themeStatus('Import failed: ' + escapeHtml(e.message)); }
    };

    window.importThemePackFile = async function (input) {
        _themesSeq++;  // invalidate loads issued before this mutation
        const file = input?.files?.[0];
        if (!file) return;
        try {
            const text = await file.text();
            const d = await postJson('/api/themes/import', { text });
            themeStatus('Imported ' + escapeHtml(d.theme.name) +
                (d.warnings?.length
                    ? ' <span class="warn">' + d.warnings.map(escapeHtml).join('; ') + '</span>'
                    : ''));
            await loadThemes();
        } catch (e) { themeStatus('Import failed: ' + escapeHtml(e.message)); }
        input.value = '';
    };

    window.exportThemePack = async function (id) {
        const r = await fetch('/api/themes/export?id=' + encodeURIComponent(id));
        if (!r.ok) { showToast('Export failed', { warn: true, key: 'themes' }); return; }
        const blob = await r.blob();
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = id + '.remtheme.json';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    };

    window.deleteThemePack = async function (id) {
        _themesSeq++;  // invalidate loads issued before this mutation
        try {
            await postJson('/api/themes/delete', { id });
            await loadThemes();
            if (typeof applyRenderTheme === 'function')
                applyRenderTheme(currentVariant());
        } catch (e) { showToast(e.message, { warn: true, key: 'themes' }); }
    };

    window.restoreThemePacks = async function () {
        _themesSeq++;
        try {
            await postJson('/api/themes/restore', {});
            await loadThemes();
        } catch (e) { showToast(e.message, { warn: true, key: 'themes' }); }
    };

    // Save the look on screen right now as a shareable pack. Colors
    // only: background/wallpaper images are never included.
    window.saveCurrentThemePack = async function () {
        _themesSeq++;
        const nameEl = document.getElementById('themeSaveName');
        const name = (nameEl?.value || '').trim() || 'My Theme';
        const cs = getComputedStyle(document.documentElement);
        const pick = v => cs.getPropertyValue(v).trim();
        const theme = {
            name, variant: currentVariant(), author: '',
            description: 'Saved from current theme',
            colors: {
                accent: pick('--title-color'),
                accent2: pick('--accent-color'),
                background: pick('--bg'),
                surface: pick('--surface'),
                text: pick('--text-color'),
                muted: pick('--muted'),
                border: pick('--border-color'),
            },
        };
        try {
            const d = await postJson('/api/themes/import', { theme });
            if (nameEl) nameEl.value = '';
            themeStatus('Saved ' + escapeHtml(d.theme.name) +
                ' — Export it to share the JSON with friends.');
            await loadThemes();
        } catch (e) { themeStatus('Save failed: ' + escapeHtml(e.message)); }
    };

    // -- plugins -----------------------------------------------------------
    function pluginStatus(msg) {
        const el = document.getElementById('pluginStatus');
        if (el) el.textContent = msg;
    }

    function showPluginToken(token) {
        const box = document.getElementById('pluginTokenBox');
        if (!box || !token) return;
        box.hidden = false;
        box.textContent = 'Plugin token (shown once, store it in the tool): ' + token;
    }

    function renderPlugins() {
        const list = document.getElementById('pluginList');
        if (!list) return;
        if (!plugins.length) {
            list.innerHTML = '<div class="plugin-sub">No plugins found. ' +
                'Drop a folder with plugin.json into the plugins/ directory, then Refresh.</div>';
            return;
        }
        list.innerHTML = plugins.map(p => {
            const m = p.manifest || {};
            const badges = [`<span class="plugin-badge ${escapeHtml(p.trust)}">${escapeHtml(p.trust)}</span>`,
                p.enabled ? '<span class="plugin-badge enabled">enabled</span>'
                          : '<span class="plugin-badge">disabled</span>'];
            if (m.type) badges.push(`<span class="plugin-badge">${escapeHtml(m.type)}</span>`);
            (m.capabilities || []).forEach(c =>
                badges.push(`<span class="plugin-badge">${escapeHtml(c)}</span>`));
            let actions = '';
            if (p.trust === 'untrusted' || p.trust === 'changed')
                actions += `<button class="action-btn" type="button" data-action="plugin-approve" data-arg="${escapeHtml(p.id)}">${p.trust === 'changed' ? 'Re-approve changed files' : 'Approve (trust hash)'}</button>`;
            if (p.trust === 'trusted')
                actions += `<button class="action-btn" type="button" data-action="plugin-enable" data-arg="${escapeHtml(p.id)}" data-arg2="${String(!p.enabled)}">${p.enabled ? 'Disable' : 'Enable'}</button>`;
            if (m.type === 'external-tool' && p.trust === 'trusted')
                actions += `<button class="action-btn" type="button" data-action="plugin-rotate" data-arg="${escapeHtml(p.id)}">New token</button>`;
            if (m.type === 'command' && p.enabled)
                actions += `<button class="action-btn" type="button" data-action="plugin-run" data-arg="${escapeHtml(p.id)}">Run</button>`;
            if (p.approved_hash)
                actions += `<button class="action-btn stop-btn" type="button" data-action="plugin-revoke" data-arg="${escapeHtml(p.id)}">Revoke trust</button>`;
            const formats = (m.type === 'codec' && m.formats?.length)
                ? '<div class="plugin-formats">' + m.formats.map(f =>
                    `<label><input type="checkbox" data-action="plugin-format" data-arg="${escapeHtml(p.id)}" data-arg2="${escapeHtml(f)}"${p.formats_optin.includes(f) ? ' checked' : ''}> .${escapeHtml(f)} via plugin</label>`).join('') + '</div>'
                : '';
            return `<div class="plugin-row"><div class="plugin-meta">` +
                `<div class="plugin-name">${escapeHtml(m.name || p.id)}</div>` +
                `<div class="plugin-sub">${escapeHtml([m.author, m.version && 'v' + m.version].filter(Boolean).join(' · '))}</div>` +
                (m.description ? `<div class="plugin-desc">${escapeHtml(m.description)}</div>` : '') +
                (p.errors?.length ? `<div class="plugin-desc">${p.errors.map(escapeHtml).join('; ')}</div>` : '') +
                `<div class="plugin-badges">${badges.join('')}</div>` +
                (p.hash ? `<div class="plugin-hash">sha256 ${escapeHtml(p.hash)}</div>` : '') +
                formats +
                `</div><div class="plugin-actions">${actions}</div></div>`;
        }).join('');
    }

    async function loadPlugins() {
        const seq = ++_pluginsSeq;
        try {
            const r = await fetch('/api/plugins', { cache: 'no-store' });
            const d = await r.json();
            if (seq !== _pluginsSeq) return;
            if (!r.ok || !d.success) throw new Error(d.error || 'plugins failed');
            plugins = d.plugins;
            renderPlugins();
            const changed = plugins.filter(p => p.trust === 'changed').length;
            pluginStatus(changed
                ? `${changed} plugin${changed === 1 ? '' : 's'} changed since approval and ${changed === 1 ? 'is' : 'are'} disabled until re-approved.`
                : '');
            syncExternalTimer();
        } catch (e) {
            if (seq === _pluginsSeq)
                pluginStatus('Could not load plugins: ' + (e.message || e));
        }
    }
    window.loadPlugins = loadPlugins;

    let armedApprove = null;
    window.approvePlugin = async function (id, btn) {
        _pluginsSeq++;  // invalidate loads issued before this mutation
        const p = plugins.find(x => x.id === id);
        if (!p) return;
        // Two-step explicit trust action (customConfirm is not global):
        // first click arms with the hash spelled out, second approves.
        if (armedApprove !== id + ':' + p.hash) {
            armedApprove = id + ':' + p.hash;
            if (btn) btn.textContent =
                'Trust sha256 ' + String(p.hash).slice(0, 12) + '…? Click again';
            pluginStatus('Approving pins this exact hash; any later file ' +
                'change disables the plugin until re-approved. Approved ' +
                'plugins run out-of-process with your user account.');
            return;
        }
        armedApprove = null;
        try {
            const d = await postJson('/api/plugins/approve',
                { id, hash: p.hash, confirm: true });
            showPluginToken(d.token);
            await loadPlugins();
        } catch (e) { showToast(e.message, { warn: true, key: 'plugins' }); }
    };

    window.pluginAction = async function (action, id, arg) {
        _pluginsSeq++;  // invalidate loads issued before this mutation
        try {
            if (action === 'enable')
                await postJson('/api/plugins/enable', { id, enabled: arg === 'true' });
            else if (action === 'revoke')
                await postJson('/api/plugins/revoke', { id });
            else if (action === 'rotate') {
                const d = await postJson('/api/plugins/rotate_token', { id });
                showPluginToken(d.token);
            } else if (action === 'run') {
                const d = await postJson('/api/plugins/run', { id, request: {} });
                pluginStatus('Plugin result: ' + JSON.stringify(d.result).slice(0, 300));
            }
            await loadPlugins();
        } catch (e) { showToast(e.message, { warn: true, key: 'plugins' }); }
    };

    window.pluginFormatOptin = async function (id, format, optin) {
        _pluginsSeq++;  // invalidate loads issued before this mutation
        try {
            await postJson('/api/plugins/format_optin', { id, format, optin });
            await loadPlugins();
        } catch (e) { showToast(e.message, { warn: true, key: 'plugins' }); }
    };

    // -- external-tool state publish + host commands -----------------------
    const HOST_COMMANDS = {
        'viewer.next': () => typeof viewerNav === 'function' && viewerNav(1),
        'viewer.previous': () => typeof viewerNav === 'function' && viewerNav(-1),
        'viewer.close': () => typeof closeGalleryViewer === 'function' && closeGalleryViewer(),
        'viewer.toggle-favorite': () => typeof toggleViewerFav === 'function' && toggleViewerFav(),
        'gallery.open': () => typeof openTab === 'function' && openTab('Gallery'),
        'customize.open': () => typeof openTab === 'function' && openTab('Customize'),
        'settings.open': () => typeof openTab === 'function' && openTab('Options'),
    };

    function publishedItem(img) {
        if (!img) return null;
        return { id: img.id, filename: img.filename, filepath: img.filepath,
                 site: img.site, width: img.width, height: img.height };
    }

    async function externalTick() {
        // Single-flight: setInterval does not wait for the async
        // tick, so slow ticks overlapped — an older state publish
        // could land after a newer one, and host commands fetched
        // by both ticks executed twice in the UI.
        if (_externalBusy) return;
        _externalBusy = true;
        const gen = _externalGen;
        try {
            const images = (typeof galleryState !== 'undefined' && galleryState.images) || [];
            const idx = typeof viewerIndex !== 'undefined' ? viewerIndex : -1;
            const current = idx >= 0 ? publishedItem(images[idx]) : null;
            const selection = typeof gallerySelected !== 'undefined'
                ? [...gallerySelected.keys()] : [];
            const payload = JSON.stringify({
                current, list: images.slice(0, 500).map(publishedItem),
                selection,
            });
            if (payload !== lastPublished) {
                const pr = await fetch('/api/plugins/state', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: payload,
                });
                // Mark published only after success: marking first
                // meant a failed POST was never retried until the
                // state happened to change again.
                if (pr.ok) lastPublished = payload;
            }
            if (gen !== _externalGen) return;
            const r = await fetch('/api/plugins/commands/pending',
                { cache: 'no-store' });
            const d = await r.json().catch(() => ({}));
            // The timer may have stopped (last external tool
            // disabled/revoked) while this tick was in flight:
            // commands fetched before that must not execute after it.
            if (gen !== _externalGen) return;
            (d.commands || []).forEach(c => {
                const fn = HOST_COMMANDS[c.command];
                if (fn) fn();
            });
        } catch (e) { /* next tick retries; external tools are optional */ }
        finally { _externalBusy = false; }
    }

    function syncExternalTimer() {
        const needed = plugins.some(p => p.enabled
            && p.manifest?.type === 'external-tool');
        if (needed && !externalTimer)
            externalTimer = setInterval(externalTick, 2500);
        if (!needed && externalTimer) {
            clearInterval(externalTimer);
            externalTimer = null;
            lastPublished = '';
            _externalGen++;  // in-flight tick must not act after stop
        }
    }

    document.addEventListener('DOMContentLoaded', () => {
        loadThemes();
        loadPlugins();
    });
})();
