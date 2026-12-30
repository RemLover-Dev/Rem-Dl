// ============================================================
// Download Planning List — persistent planned-download entries,
// bulk Telegram-paste importer, per-entry "Open on site".
// Loaded after script.js; relies on its top-level helpers
// (escapeHtml, cleanTagDisplay, siteLabel, showToast,
// toggleDropdownCheck) and .custom-confirm-overlay CSS.
// ============================================================
let planningEntries = [];
let planningSites = [];
let planningDefaultSite = "gelbooru";
let planningRenderCap = 50;
let planBulkModal = null;
let planBulkRows = [];
let planBulkSourceText = null; // textarea text planBulkRows was normalized from
const planSelSites = new Set(); // empty = all sources
const planModalStack = []; // stacked modals: only the top one answers Escape
let planLoadEpoch = 0; // only the newest load may apply; mutations bump it
const planPendingIds = new Set(); // per-entry toggle/delete in flight

// rating options per site for the add/edit + bulk-preview selects;
// entries with a value outside these become a "Custom:" option
const PLAN_RATING_OPTIONS = {
    dan: [["rating:g", "Safe"], ["rating:s", "Sensitive"], ["rating:q", "Questionable"], ["rating:e", "NSFW"]],
    gelbooru: [["rating:g", "Safe"], ["rating:s", "Sensitive"], ["rating:q", "Questionable"], ["rating:e", "NSFW"]],
    gsbooru: [["rating:g", "Safe"], ["rating:s", "Sensitive"], ["rating:q", "Questionable"]],
    kona: [["rating:s", "Safe"], ["rating:q", "Questionable"], ["rating:e", "NSFW"]],
    yande: [["rating:s", "Safe"], ["rating:q", "Questionable"], ["rating:e", "NSFW"]],
    sankaku: [["rating:s", "Safe"], ["rating:q", "Questionable"], ["rating:e", "NSFW"]],
    pixiv: [["rating:g", "Safe"], ["rating:r18", "R-18"], ["rating:r18g", "R-18g"]],
    nekosapi: [["safe", "Safe"], ["suggestive", "Suggestive"], ["borderline", "Borderline"], ["explicit", "Explicit"]],
    nekosia: [["safe", "Safe"], ["suggestive", "Suggestive"]],
};

function planFetch(url, body) {
    return fetch(url, body === undefined ? undefined : {
        method: body.method || "POST",
        headers: { "Content-Type": "application/json" },
        body: body.json
    }).then(async r => {
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw Object.assign(new Error(d.error || r.statusText), { data: d, status: r.status });
        return d;
    });
}

function planToggleMenu(id) {
    const menu = document.getElementById(id);
    document.querySelectorAll('.gallery-dropdown-menu.open').forEach(m => { if (m.id !== id) m.classList.remove('open'); });
    if (menu) menu.classList.toggle('open');
    if (window._syncDropdownAria) window._syncDropdownAria();
    const btn = document.getElementById("planSrcBtn");
    if (btn && menu) {
        btn.setAttribute("aria-haspopup", "true");
        btn.setAttribute("aria-controls", id);
        btn.setAttribute("aria-expanded", String(menu.classList.contains('open')));
    }
}

function planModal(inner, escHandler, onClose) {
    const ov = document.createElement("div");
    ov.className = "custom-confirm-overlay";
    const panel = document.createElement("div");
    panel.className = "custom-confirm-box";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.style.cssText = "width:min(760px,94vw); max-height:88vh; overflow:auto; display:flex; flex-direction:column; gap:12px; text-align:left;";
    panel.innerHTML = inner;
    const heading = panel.querySelector("h3");
    if (heading) {
        if (!heading.id) heading.id = "planModalTitle" + Math.random().toString(36).slice(2, 8);
        panel.setAttribute("aria-labelledby", heading.id);
    } else {
        const msg = panel.querySelector("[data-plan-confirm-msg]");
        if (msg) {
            if (!msg.id) msg.id = "planModalMsg" + Math.random().toString(36).slice(2, 8);
            panel.setAttribute("aria-describedby", msg.id);
        }
    }
    ov.appendChild(panel);
    const previousFocus = document.activeElement;
    document.body.appendChild(ov);
    const entry = { ov };
    let closed = false;
    const close = () => {
        if (closed) return;
        closed = true;
        const i = planModalStack.indexOf(entry);
        if (i >= 0) planModalStack.splice(i, 1);
        document.removeEventListener("keydown", keyHandler, true);
        const hadFocus = ov.contains(document.activeElement) || document.activeElement === document.body;
        ov.remove();
        if (onClose) onClose();
        // hand focus back to the opener instead of dropping it on <body>
        if (hadFocus && previousFocus && previousFocus.isConnected) previousFocus.focus();
    };
    entry.close = close;
    const focusables = () => [...panel.querySelectorAll(
        'button:not([disabled]), input:not([disabled]):not([type="hidden"]), textarea:not([disabled]), select:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'
    )].filter(el => el.offsetParent !== null || el === document.activeElement);
    // Capture-phase Escape on every stacked modal used to close the whole
    // stack at once (confirm over bulk/entry); only the top modal answers.
    // Tab is trapped in the top modal the same way.
    const keyHandler = e => {
        if (!(planModalStack[planModalStack.length - 1] === entry)) return;
        if (e.key === "Escape") {
            // an open custom-select menu inside the modal eats Escape first
            if (typeof _escBail === 'function' && _escBail(e)) return;
            // yield only to an overlay opened above this modal: plan
            // modals reuse the confirm-overlay class, so a plain
            // selector matched our own overlay and Escape never closed
            const overlays = [...document.querySelectorAll('.custom-confirm-overlay')];
            if (overlays.indexOf(ov) < overlays.length - 1) return;
            const openSel = panel.querySelector(".custom-select.open");
            if (openSel) {
                e.preventDefault(); e.stopImmediatePropagation();
                if (openSel._csClose) openSel._csClose();
                else {
                    openSel.classList.remove("open");
                    const tr = openSel.querySelector(".cs-trigger");
                    if (tr) { tr.setAttribute("aria-expanded", "false"); tr.removeAttribute("aria-activedescendant"); }
                }
                return;
            }
            // top modal owns this Escape: later-registered capture
            // handlers (confirm/history opened above) must not also fire
            e.preventDefault(); e.stopImmediatePropagation();
        }
        if (e.key === "Tab") {
            const items = focusables();
            if (!items.length) { e.preventDefault(); return; }
            const i = items.indexOf(document.activeElement);
            if (e.shiftKey && i <= 0) { e.preventDefault(); items[items.length - 1].focus(); }
            else if (!e.shiftKey && (i === -1 || i === items.length - 1)) { e.preventDefault(); items[0].focus(); }
            return;
        }
        escHandler(e);
    };
    ov.addEventListener("click", e => { if (e.target === ov) close(); });
    panel.querySelectorAll("[data-close]").forEach(b => b.addEventListener("click", close));
    planModalStack.push(entry);
    document.addEventListener("keydown", keyHandler, true);
    // selects injected into this modal post-load still need the app's
    // custom-select treatment
    enhanceAllSelects();
    // initial focus: first field if there is one (bulk textarea), else the
    // safe button (confirm's Cancel) — callers may refocus after (entry tags)
    const firstField = panel.querySelector('textarea:not([disabled]), input:not([disabled]):not([type="hidden"])');
    const initial = firstField || panel.querySelector("[data-close]") || focusables()[0];
    if (initial) initial.focus();
    return { ov, panel, close };
}

function planConfirm(message, okLabel) {
    return new Promise(resolve => {
        let handlers;
        const { ov, panel, close } = planModal(
            `<div data-plan-confirm-msg style="font-size:14px;">${escapeHtml(message)}</div>
             <div style="display:flex; justify-content:flex-end; gap:10px;">
                 <button class="action-btn" data-close>Cancel</button>
                 <button class="action-btn stop-btn" data-plan-confirm-ok>${escapeHtml(okLabel || "Delete")}</button>
             </div>`,
            e => { if (e.key === "Escape") { handlers.close(); resolve(false); } });
        handlers = { close };
        panel.querySelector("[data-plan-confirm-ok]").addEventListener("click", () => { close(); resolve(true); });
        // Cancel / overlay click close the modal via planModal, but the
        // promise must still settle or every awaited caller hangs forever.
        panel.querySelector("[data-close]")?.addEventListener("click", () => resolve(false));
        ov.addEventListener("click", e => { if (e.target === ov) resolve(false); });
    });
}

function planWarnChip(text) {
    return `<span style="display:inline-flex; align-items:center; padding:1px 8px; border-radius:8px; font-size:11px; border:1px solid #e8a13d; color:#e8a13d;">${escapeHtml(text)}</span>`;
}

function planFormatDate(ts) {
    if (!ts) return "";
    try { return new Date(ts * 1000).toLocaleString(); } catch { return ""; }
}

function planRatingBadge(entry) {
    if (!entry.rating) return "";
    const opts = (PLAN_RATING_OPTIONS[entry.site] || []).find(o => o[0] === entry.rating);
    return planWarnChip("Rating: " + (opts ? opts[1] : entry.rating.replace(/^rating:/, "")));
}

function siteBadge(site) {
    return `<span style="display:inline-block; padding:1px 8px; border-radius:8px; font-size:11px; background:var(--input-bg);">${escapeHtml(siteLabel(site))}</span>`;
}

function planTagsDisplay(tags) {
    let html = "";
    const negative = [];
    String(tags || "").trim().split(/\s+/).filter(Boolean).forEach(t => {
        if (t.startsWith("-")) negative.push(t);
        else html += `<span>${escapeHtml(cleanTagDisplay(t))}</span> `;
    });
    if (negative.length) html += `<span style="color:#e8a13d;">${escapeHtml(negative.join(" "))}</span>`;
    return html || escapeHtml(tags || "");
}

function renderPlanSourceDropdown() {
    const menu = document.getElementById("planSrcDropdown");
    if (!menu) return;
    // re-render must not drop keyboard focus to <body> mid-selection;
    // focus sits on the .dd-item div (ux.js single tab stop), data-plan-src
    // lives on its checkbox, and All has none (-> "")
    const focusedCb = menu.contains(document.activeElement)
        ? document.activeElement.closest(".dd-item")?.querySelector('input[type="checkbox"]')
        : null;
    const focusedSrc = focusedCb ? (focusedCb.dataset.planSrc ?? "") : undefined;
    const all = !planSelSites.size || planningSites.every(s => planSelSites.has(s));
    menu.innerHTML =
        `<div class="dd-item" data-action="dropdown-check" data-then="planOnSourceChange"><span>All sources</span><input type="checkbox" value="" ${all ? "checked" : ""}></div>` +
        planningSites.map(s =>
            `<div class="dd-item" data-action="dropdown-check" data-then="planOnSourceChange"><span>${escapeHtml(siteLabel(s))}</span><input type="checkbox" data-plan-src="${escapeHtml(s)}" value="${escapeHtml(s)}" ${planSelSites.has(s) ? "checked" : ""}></div>`
        ).join("");
    const btn = document.getElementById("planSrcBtn");
    if (btn) {
        const n = planSelSites.size;
        btn.innerHTML = escapeHtml(all ? "All sources"
            : n === 1 ? siteLabel([...planSelSites][0])
            : n + " sources") + " " + ICON_CHEV_D;
    }
    if (focusedSrc !== undefined) {
        const cb = focusedSrc === ""
            ? menu.querySelector('input[value=""]')
            : menu.querySelector(`input[data-plan-src="${CSS.escape(focusedSrc)}"]`);
        const item = cb && cb.closest(".dd-item");
        if (item) { item.tabIndex = 0; item.focus(); }
    }
}

function planOnSourceChange() {
    planSelSites.clear();
    document.querySelectorAll('#planSrcDropdown input[data-plan-src]').forEach(cb => {
        if (cb.checked) planSelSites.add(cb.value);
    });
    renderPlanSourceDropdown();
    renderPlanning();
}

function planFilterList() {
    const terms = [];
    const statusEl = document.getElementById("planStatusFilter");
    const searchEl = document.getElementById("planSearch");
    if (searchEl) terms.push(...searchEl.value.toLowerCase().trim().split(/\s+/).filter(Boolean));
    return planningEntries.filter(e => {
        if (planSelSites.size && !planSelSites.has(e.site)) return false;
        if (statusEl && statusEl.value === "completed" && !e.completed) return false;
        if (statusEl && statusEl.value === "pending" && e.completed) return false;
        if (!terms.length) return true;
        const hay = [siteLabel(e.site), e.tags || "", e.note || "", e.rating || ""].join(" ").toLowerCase();
        return terms.every(t => hay.includes(t));
    });
}

function getPlanEntry(id) {
    return planningEntries.find(e => e.id === id) || null;
}

function renderPlanning() {
    const box = document.getElementById("planList");
    if (!box) return;
    const focusBtn = box.contains(document.activeElement) && document.activeElement.dataset.act
        ? { act: document.activeElement.dataset.act,
            id: document.activeElement.closest(".plan-item")?.dataset.id } : null;
    const shownAll = planFilterList();
    const shown = shownAll.slice(0, planningRenderCap);
    const hidden = shownAll.length - shown.length;
    const countEl = document.getElementById("planCount");
    if (countEl) {
        const pending = planningEntries.filter(e => !e.completed).length;
        countEl.textContent = `${pending} pending · ${planningEntries.length} total`;
    }
    const moreBtn = document.getElementById("planMoreBtn");
    if (moreBtn) moreBtn.style.display = hidden > 0 ? "inline-flex" : "none";
    if (!planningEntries.length) {
        box.innerHTML = `<div style="opacity:0.6; font-size:13px;">Nothing planned yet - add entries above or paste a chat dump with "Bulk import".</div>`;
        return;
    }
    box.innerHTML = shown.map(e => {
        const meta = [];
        if (e.note) meta.push("note: " + e.note);
        const hoverMeta = e.completed
            ? ((e.completed_at && `completed ${planFormatDate(e.completed_at)}`) || "")
            : ((e.created_at && `added ${planFormatDate(e.created_at)}`) || "");
        return `<div class="plan-item" data-id="${escapeHtml(e.id)}" style="display:flex; gap:10px; align-items:center; padding:10px 12px; border:1px solid var(--border-color); border-radius:10px; flex-wrap:wrap; ${e.completed ? "opacity:0.55;" : ""}">
            <button class="action-btn plan-toggle" data-act="toggle" title="${e.completed ? "Mark as pending" : "Mark as completed"}" style="padding: 4px 8px; font-size: 12px; background: transparent; border: 1px solid transparent; box-shadow: 0 0 0 1px ${e.completed ? "var(--accent-color)" : "var(--border-color)"}; color: var(--text-color);">${e.completed ? '<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m4.5 12.5 5 5 10-11"/></svg>' : '<svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" stroke="currentColor" aria-hidden="true" focusable="false"><circle cx="12" cy="12" r="8.5"/></svg>'}</button>
            <div style="flex:1; min-width:min(260px,100%);">
                <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
                    ${siteBadge(e.site)}
                    <span style="display:flex; gap:6px; flex-wrap:wrap;">${planTagsDisplay(e.tags)}</span>
                    ${planRatingBadge(e)}
                </div>
                <div style="font-size:11px; opacity:0.65; margin-top:3px;">${escapeHtml(meta.join(" · "))}${meta.length && hoverMeta ? " · " : ""}<span class="plan-added">${escapeHtml(hoverMeta)}</span></div>
            </div>
            <div class="plan-actions" style="display:flex; gap:8px;">
                <button class="action-btn" data-act="open" title="Load into the ${escapeHtml(siteLabel(e.site))} tab" style="padding: 4px 8px; font-size: 12px; background: transparent; border: 1px solid transparent; box-shadow: 0 0 0 1px var(--border-color); color: var(--text-color);"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path fill="currentColor" d="M23.987 12a2.411 2.411 0 0 0 -0.814 -1.8L11.994 0.361a1.44 1.44 0 0 0 -1.9 2.162l8.637 7.6a0.25 0.25 0 0 1 -0.165 0.437H1.452a1.44 1.44 0 0 0 0 2.88h17.111a0.251 0.251 0 0 1 0.165 0.438l-8.637 7.6a1.44 1.44 0 1 0 1.9 2.161L23.172 13.8a2.409 2.409 0 0 0 0.815 -1.8Z"/></svg></button>
                <button class="action-btn" data-act="edit" title="Edit entry" style="padding: 4px 8px; font-size: 12px; background: transparent; border: 1px solid transparent; box-shadow: 0 0 0 1px var(--border-color); color: var(--text-color); display: inline-flex; align-items: center; justify-content: center;"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="M17 3a2.828 2.828 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z"/></svg></button>
                <button class="action-btn stop-btn" data-act="delete" title="Delete entry" style="padding: 4px 8px; font-size: 12px; display: inline-flex; align-items: center; justify-content: center;"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" aria-hidden="true" focusable="false"><path stroke="currentColor" stroke-width="2.5" stroke-linecap="round" d="M6 6l12 12M18 6L6 18"/></svg></button>
            </div>
        </div>`;
    }).join("") + (hidden
        ? `<div style="opacity:0.6; font-size:12px; margin-top:8px;">${hidden} more hidden - "Show all" below</div>`
        : "");
    box.querySelectorAll("[data-act]").forEach(btn => btn.addEventListener("click", () => {
        const act = btn.dataset.act;
        const id = btn.closest(".plan-item").dataset.id;
        if (act === "toggle") togglePlanDone(id);
        else if (act === "open") queuePlanEntry(id);
        else if (act === "edit") openPlanEntryModal(getPlanEntry(id) || undefined);
        else if (act === "delete") deletePlanEntry(id);
    }));
    if (focusBtn && focusBtn.id) {
        // same entry's same button, else the toggle of the row that took
        // its place — never silently drop focus after toggle/delete
        const target = box.querySelector(
            `.plan-item[data-id="${CSS.escape(focusBtn.id)}"] [data-act="${focusBtn.act}"]`)
            || box.querySelector(".plan-item [data-act=\"toggle\"]");
        if (target) target.focus();
    }
}

function planShowMore() { planningRenderCap = planningEntries.length + 1; renderPlanning(); }

async function loadPlanning() {
    const epoch = ++planLoadEpoch;
    try {
        const d = await planFetch("/api/planning");
        if (epoch !== planLoadEpoch) return; // superseded / pre-mutation snapshot
        planningEntries = Array.isArray(d.entries) ? d.entries : [];
        if (Array.isArray(d.sites) && d.sites.length) planningSites = d.sites;
        planningDefaultSite = d.default_site || planningDefaultSite;
        renderPlanSourceDropdown();
        renderPlanning();
    } catch (err) {
        if (epoch === planLoadEpoch) showToast("Could not load the planning list: " + err.message, { warn: true });
    }
}

async function togglePlanDone(id) {
    const entry = getPlanEntry(id);
    if (!entry || planPendingIds.has(id)) return;
    planPendingIds.add(id);
    try {
        const d = await planFetch("/api/planning/update", { json: JSON.stringify({ id, completed: !entry.completed }) });
        planLoadEpoch++; // retire any load that started before this mutation
        const idx = planningEntries.findIndex(e => e.id === id);
        if (idx >= 0 && d.entry) planningEntries[idx] = d.entry;
        renderPlanning();
    } catch (err) {
        showToast(err.message, { warn: true });
    } finally {
        planPendingIds.delete(id);
    }
}

async function deletePlanEntry(id) {
    if (planPendingIds.has(id)) return;
    planPendingIds.add(id);
    try {
        if (!await planConfirm("Delete this entry from the planning list?", "Delete")) return;
        await planFetch("/api/planning/remove", { json: JSON.stringify({ id }) });
        planLoadEpoch++;
        planningEntries = planningEntries.filter(e => e.id !== id);
        renderPlanning();
    } catch (err) {
        showToast(err.message, { warn: true });
    } finally {
        planPendingIds.delete(id);
    }
}

// arrow button: same path as history queue (per-site tag splitting, AI
// exclusion and rating handled by jumpToSite) — staging pills by hand
// fused multi-tag entries into one bogus chip
function queuePlanEntry(id) {
    const entry = getPlanEntry(id);
    if (!entry) return;
    queueHistoryEntry(entry.site, String(entry.tags || "").trim(), entry.rating || "");
}

async function clearPlanningList(mode, msg) {
    if (!await planConfirm(msg, "Clear")) return;
    try {
        await planFetch("/api/planning/clear", { json: JSON.stringify({ mode }) });
        await loadPlanning();
    } catch (err) {
        showToast(err.message, { warn: true });
    }
}

function clearPlanningAll() {
    clearPlanningList("all", "Delete EVERY entry in the planning list? This cannot be undone.");
}
function clearPlanningCompleted() {
    clearPlanningList("completed", "Clear all completed entries? Pending ones stay.");
}
async function planningListDedupe() {
    if (!await planConfirm("Remove duplicate entries? One copy of each identical entry (site, tags, rating, note) stays.", "Remove duplicates")) return;
    try {
        const d = await planFetch("/api/planning/clear", { json: JSON.stringify({ mode: "duplicates" }) });
        showToast(d.removed ? `Removed ${d.removed} duplicate${d.removed === 1 ? "" : "s"}` : "Nothing removed");
        await loadPlanning();
    } catch (err) {
        showToast(err.message, { warn: true });
    }
}

// --- add / edit entry modal ---
function planRatingOptionsHtml(site, current, emptyLabel) {
    const opts = (PLAN_RATING_OPTIONS[site] || []).slice();
    if (current && !opts.some(o => o[0] === current)) opts.push([current, "Custom: " + current.replace(/^rating:/, "")]);
    return `<option value="">${escapeHtml(emptyLabel || "All (no rating filter)")}</option>` +
        opts.map(o => `<option value="${escapeHtml(o[0])}" ${o[0] === current ? "selected" : ""}>${escapeHtml(o[1])}</option>`).join("");
}

function openPlanEntryModal(entry) {
    entry = entry && entry.id ? entry : null;
    const { panel, close } = planModal(
        `<h3 style="margin-bottom:0;">${entry ? "Edit entry" : "Add entry"}</h3>
         <form data-plan-entry-form style="display:flex; flex-direction:column; gap:10px;">
             <div style="display:flex; gap:10px; flex-wrap:wrap;">
                 <select data-plan-entry-site style="flex:0 1 200px; min-width:150px;">
                     ${planningSites.map(s => `<option value="${escapeHtml(s)}" ${(entry ? entry.site : planningDefaultSite) === s ? "selected" : ""}>${escapeHtml(siteLabel(s))}</option>`).join("")}
                 </select>
                 <select data-plan-entry-rating style="flex:0 1 200px; min-width:130px;">${planRatingOptionsHtml(entry ? entry.site : planningDefaultSite, entry ? entry.rating || "" : "")}</select>
             </div>
             <label style="font-size:13px;">Tags - worker syntax; "-" tokens are downloaded exclusions</label>
             <input type="text" data-plan-entry-tags style="flex:1;" placeholder="e.g. rem blue_hair -ai_generated" value="${escapeHtml(entry ? entry.tags || "" : "")}">
             <label style="font-size:13px;">Note (optional)</label>
             <input type="text" data-plan-entry-note style="flex:1;" placeholder="why this is on the list / source of the paste" value="${escapeHtml(entry ? entry.note || "" : "")}">
             <div style="display:flex; justify-content:flex-end; gap:10px; margin-top:6px;">
                 <button type="button" class="action-btn" data-close>Cancel</button>
                 <button type="submit" class="action-btn">Save</button>
             </div>
         </form>`,
        e => { if (e.key === "Escape") { e.preventDefault(); close(); } });
    const siteSel = panel.querySelector("[data-plan-entry-site]");
    siteSel.addEventListener("change", () => {
        panel.querySelector("[data-plan-entry-rating]").innerHTML = planRatingOptionsHtml(siteSel.value, "");
    });
    let entrySaving = false;
    panel.querySelector("[data-plan-entry-form]").addEventListener("submit", async e => {
        e.preventDefault();
        if (entrySaving) return;
        const payload = {
            site: siteSel.value,
            tags: panel.querySelector("[data-plan-entry-tags]").value,
            rating: panel.querySelector("[data-plan-entry-rating]").value,
            note: panel.querySelector("[data-plan-entry-note]").value,
        };
        if (!payload.site) { showToast("Pick a site", { warn: true }); return; }
        if (!payload.tags.trim()) { showToast("Tags are required", { warn: true }); return; }
        if (entry
            && entry.site === payload.site
            && (entry.tags || "") === payload.tags
            && (entry.rating || "") === payload.rating
            && (entry.note || "") === payload.note) {
            close();
            return;
        }
        entrySaving = true;
        try {
            if (entry) {
                await planFetch("/api/planning/update", { json: JSON.stringify({ id: entry.id, ...payload }) });
                showToast("Entry updated");
            } else {
                await planFetch("/api/planning/add", { json: JSON.stringify(payload) });
                showToast("Entry added");
            }
            // close first: focus returns to the entry's Edit button while
            // it still exists, then renderPlanning's restore carries it
            // across the re-render (reverse order dropped focus to body)
            close();
            await loadPlanning();
        } catch (err) {
            showToast(err.status === 409 ? "An identical entry is already in the list" : err.message, { warn: true });
        } finally {
            entrySaving = false;
        }
    });
    panel.querySelector("[data-plan-entry-tags]").focus();
}

// --- bulk import + normalize ---
function openPlanBulkModal() {
    if (planBulkModal && planBulkModal.panel.isConnected) {
        planBulkModal.panel.querySelector("[data-plan-bulk-text]")?.focus();
        return;
    }
    let draft = "", draftRows = null, draftSource = null;
    try {
        const raw = localStorage.getItem("planBulkDraft") || "";
        try { const parsed = JSON.parse(raw); draft = parsed.text || ""; draftRows = parsed.rows || null; draftSource = typeof parsed.source === "string" ? parsed.source : null; }
        catch { draft = raw; } // pre-cycle34 plain-text draft
    } catch { /* storage unreachable */ }
    const { panel, close } = planModal(
        `<h3 style="margin-bottom:0;">Bulk import</h3>
         <div style="font-size:13px; opacity:0.8;">Paste a chat dump. Each tag line becomes one entry. Prefix a line with the site
         ("gel: rem blue_hair", "rem gel") or use a standalone site label ("Dan:") so the lines that follow inherit it.
         Site-less lines at the start merge into one Gelbooru entry. Unparseable lines stay editable - fix or delete them below.</div>
         <textarea data-plan-bulk-text style="min-height:170px; width:100%; font-family:inherit; background:var(--input-bg); border:1px solid var(--border-color); border-radius:8px; color:var(--text-color); padding:10px; box-sizing:border-box;">${escapeHtml(draft)}</textarea>
         <div style="display:flex; gap:12px; align-items:center; flex-wrap:wrap;">
             <button class="action-btn" data-plan-normalize>Normalize</button>
             <span data-plan-bulk-info style="font-size:12px; opacity:0.7;"></span>
         </div>
         <div data-plan-bulk-preview style="display:none; flex-direction:column; gap:8px;"></div>
         <div style="display:flex; justify-content:flex-end; gap:10px;">
             <button class="action-btn" data-close>Close</button>
             <button class="action-btn" data-plan-import style="display:none;">Import previewed entries</button>
         </div>`,
        e => { if (e.key === "Escape") { e.preventDefault(); close(); } },
        () => {
            // save from the captured panel: Close/backdrop run close()
            // first, which nulls planBulkModal before any click listener
            planSaveBulkDraft(panel);
            if (planBulkModal && planBulkModal.panel === panel) planBulkModal = null;
        });
    // draft survives tab close/crash, not only a polite Close click
    let draftTimer = null;
    panel.querySelector("[data-plan-bulk-text]").addEventListener("input", () => {
        if (planBulkRows.length) planBulkCountdown(); // hide Import while text diverges
        clearTimeout(draftTimer);
        draftTimer = setTimeout(planSaveBulkDraft, 300);
    });
    panel.querySelector("[data-plan-normalize]").addEventListener("click", planNormalize);
    panel.querySelector("[data-plan-import]").addEventListener("click", planImportSelected);
    planBulkModal = { panel, close };
    if (draftRows && draftRows.length) {
        // preview curation (site/tags/note/deleted edits) is draft too
        planBulkRows = draftRows;
        planBulkSourceText = draftSource;
        renderPlanBulkPreview();
    }
}

function planBulkEl(sel) {
    return planBulkModal && planBulkModal.panel.isConnected
        ? planBulkModal.panel.querySelector(sel) : null;
}
function planSaveBulkDraft(panel) {
    const el = panel ? panel.querySelector("[data-plan-bulk-text]")
        : planBulkEl("[data-plan-bulk-text]");
    try {
        if (el) localStorage.setItem("planBulkDraft",
            JSON.stringify({ text: el.value, rows: planBulkRows, source: planBulkSourceText }));
    } catch { /* ignore */ }
}

let planBulkBusy = false;
let _planBulkFocus = null;
function planBulkSetBusy(busy) {
    planBulkBusy = busy;
    const panel = planBulkModal && planBulkModal.panel;
    if (!panel) return;
    // disabling the focused button drops focus to body; remember + restore
    if (busy && panel.contains(document.activeElement)) _planBulkFocus = document.activeElement;
    panel.querySelectorAll("[data-plan-normalize], [data-plan-import], [data-plan-bulk-text], [data-plan-bulk-preview] input, [data-plan-bulk-preview] select, [data-plan-bulk-preview] button")
        .forEach(el => { el.disabled = busy; });
    panel.setAttribute("aria-busy", String(busy));
    if (!busy && _planBulkFocus && _planBulkFocus.isConnected) _planBulkFocus.focus();
    if (!busy) _planBulkFocus = null;
}
async function planNormalize() {
    if (planBulkBusy) return;
    const textEl = planBulkEl("[data-plan-bulk-text]");
    if (!textEl) return;
    const text = textEl.value;
    if (!text || !text.trim()) {
        const info = planBulkEl("[data-plan-bulk-info]");
        if (info) info.textContent = "Paste something first.";
        return;
    }
    const myModal = planBulkModal;
    planBulkSetBusy(true);
    try {
        const d = await planFetch("/api/planning/normalize", { json: JSON.stringify({ text }) });
        if (planBulkModal !== myModal) return; // closed/reopened mid-flight
        // text edited while normalizing (textarea is disabled now, but a
        // paste via keyboard shortcut race / autofill can still land):
        // rows must match the visible text or Import imports a stale paste
        if (textEl.value !== text) {
            const info = planBulkEl("[data-plan-bulk-info]");
            if (info) info.textContent = "Text changed while normalizing - press Normalize again.";
            return;
        }
        planBulkRows = d.rows || [];
        planBulkSourceText = text;
        if (Array.isArray(d.sites) && d.sites.length) planningSites = d.sites;
        planBulkCountdown();
        renderPlanBulkPreview();
        planSaveBulkDraft();
    } catch (err) {
        showToast(err.message, { warn: true });
    } finally {
        planBulkSetBusy(false);
    }
}

function planFillable(row) {
    return row.site && String(row.tags || "").trim();
}

function planBulkCountdown() {
    const good = planBulkRows.filter(r => !r.deleted && planFillable(r));
    const dup = good.filter(r => r.exists || r.duplicate).length;
    const textEl = planBulkEl("[data-plan-bulk-text]");
    const stale = planBulkRows.length
        && (planBulkSourceText === null || !textEl || textEl.value !== planBulkSourceText);
    const info = planBulkEl("[data-plan-bulk-info]");
    if (info) {
        info.textContent = stale
            ? "Text changed since Normalize - press Normalize again to import."
            : planBulkRows.length
            ? `${good.length} of ${planBulkRows.length} rows are ready${dup ? " - including " + dup + " duplicate flag(s)" : ""}`
            : "Nothing parsed - every line was dropped or is only warnings.";
    }
    const btn = planBulkEl("[data-plan-import]");
    if (btn) {
        btn.style.display = good.length && !stale ? "inline-flex" : "none";
        btn.textContent = `Import ${good.length} entr${good.length === 1 ? "y" : "ies"}`;
    }
}

function planRatingHtml(row) {
    return `<select data-f="rating" style="min-width:120px;">${planRatingOptionsHtml(row.site, row.rating, "—")}</select>`;
}

function renderPlanBulkPreview() {
    const box = planBulkEl("[data-plan-bulk-preview]");
    if (!box) return;
    box.style.display = "flex";
    box.innerHTML = planBulkRows.map((row, n) => {
        if (row.deleted) return ""; // deleted rows stay deleted across draft reopen
        const warns = row.warnings || [];
        const badges =
            (row.site && planFillable(row) && row.exists ? planWarnChip("already in list") : "") +
            (row.duplicate ? planWarnChip("duplicate in this paste") : "");
        const src = String(row.source || "").replace(/\n/g, " ⤶ ");
        return `<div class="plan-bulk-row" data-i="${n}" style="border:1px solid var(--border-color); border-radius:8px; padding:8px;">
            <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
                <select data-f="site" style="min-width:150px;">
                    <option value="">Site…</option>
                    ${planningSites.map(s => `<option value="${escapeHtml(s)}" ${s === row.site ? "selected" : ""}>${escapeHtml(siteLabel(s))}${row.site && s !== row.site && (row.candidates || []).includes(s) ? " ✓" : ""}</option>`).join("")}
                </select>
                <input data-f="tags" style="flex:1; min-width:180px;" value="${escapeHtml(row.tags || "")}" placeholder="tags (exclusions keep -word)">
                ${planRatingHtml(row)}
                <input data-f="note" style="flex:0 1 190px; min-width:120px;" value="${escapeHtml(row.note || "")}" placeholder="note">
                <button data-act="row-del" class="action-btn stop-btn" title="Remove this row"><svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" stroke="currentColor" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
            </div>
            <div style="font-size:11px; opacity:0.75; margin-top:5px;">
                <span style="opacity:0.8;">${escapeHtml(src)}</span>
                ${badges}
                ${warns.length ? `<span style="color:#e8a13d;"> <svg class="icon" viewBox="0 0 24 24" data-grid="24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M12 4 2.8 20h18.4L12 4Z"/><path d="M12 10v4.5"/><path d="M12 17.4h.01"/></svg> ${escapeHtml(warns.join("; "))}</span>` : ""}
            </div>
        </div>`;
    }).join("");
    box.querySelectorAll(".plan-bulk-row").forEach(el => {
        const n = parseInt(el.dataset.i, 10);
        const row = () => planBulkRows[n];
        const input = (name, fn) => el.querySelector(`[data-f="${name}"]`).addEventListener("input", fn);
        const bindRating = () => el.querySelector('[data-f="rating"]')
            .addEventListener("change", e => { row().rating = e.target.value; planSaveBulkDraft(); });
        input("tags", e => { row().tags = e.target.value; planBulkCountdown(); planSaveBulkDraft(); });
        input("note", e => { row().note = e.target.value; planSaveBulkDraft(); });
        bindRating();
        el.querySelector('[data-f="site"]').addEventListener("change", e => {
            row().site = e.target.value;
            row().rating = ""; // rating options differ per site; start clean
            // same-node swap: outerHTML would drop the .custom-select wrap
            el.querySelector('[data-f="rating"]').innerHTML =
                planRatingOptionsHtml(row().site, "", "—");
            planBulkCountdown();
            planSaveBulkDraft();
        });
        el.querySelector('[data-act="row-del"]').addEventListener("click", () => {
            row().deleted = true;
            const next = el.nextElementSibling;
            el.remove();
            planBulkCountdown();
            planSaveBulkDraft();
            // deleting the focused row must not drop focus to <body>
            (next?.querySelector('[data-act="row-del"]')
                || planBulkEl("[data-plan-normalize]"))?.focus();
        });
    });
    enhanceAllSelects(); // rows with selects arrived after page load
    planBulkCountdown();
}

async function planImportSelected() {
    if (planBulkBusy) return;
    planSaveBulkDraft();
    const textEl = planBulkEl("[data-plan-bulk-text]");
    if (planBulkSourceText === null || !textEl || textEl.value !== planBulkSourceText) {
        planBulkCountdown(); // stale preview must never import
        return;
    }
    const rows = planBulkRows.filter(r => !r.deleted && planFillable(r))
        .map(r => ({ site: r.site, tags: String(r.tags).trim(), rating: r.rating || "", note: r.note || "" }));
    if (!rows.length) return;
    const myModal = planBulkModal;
    planBulkSetBusy(true);
    try {
        const d = await planFetch("/api/planning/import", { json: JSON.stringify({ rows }) });
        if (planBulkModal !== myModal) { await loadPlanning(); return; }
        const skipped = d.skipped || 0;
        showToast(`Imported ${d.added || 0} entr${(d.added || 0) === 1 ? "y" : "ies"} (${skipped} skipped as duplicates/empty${d.truncated ? ", paste truncated at 10,000 rows" : ""})`);
        planBulkRows = [];
        planBulkSourceText = null;
        if (planBulkModal) { planBulkModal.close(); planBulkModal = null; }
        // close() re-saves the draft via onClose; remove after it
        try { localStorage.removeItem("planBulkDraft"); } catch { /* ignore */ }
        await loadPlanning();
    } catch (err) {
        showToast(err.message, { warn: true });
    } finally {
        planBulkSetBusy(false);
    }
}
