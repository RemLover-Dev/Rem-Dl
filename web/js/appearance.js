// Appearance: theme mode + surface style (frost/glass/solid).
// Loaded before script.js; uiConfig/currentActiveTheme are globals it
// declares, only touched at call time (after both files have run).

function applySurfaceStyle(style) {
    const value = ["frost", "glass", "solid"].includes(style) ? style : "frost";
    document.documentElement.dataset.surface = value;
    const radio = document.querySelector(`input[name="surfaceStyle"][value="${value}"]`);
    if (radio) radio.checked = true;
    return value;
}

// POSTs are chained so rapid flips reach the server in click order (an
// unsequenced pair could land reversed and persist the older choice);
// only the latest flip may roll the UI back, to the last saved value
let _appearanceChain = Promise.resolve();
const _appearanceSeq = { theme_mode: 0, surface_style: 0 };
const _appearanceSaved = {};
function _saveAppearance(key, value, prev, revert, label) {
    if (!(key in _appearanceSaved)) _appearanceSaved[key] = prev;
    const seq = ++_appearanceSeq[key];
    _appearanceChain = _appearanceChain.then(() =>
        fetch("/api/ui_config", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({[key]: value}) })
            .then(r => { if (!r.ok) throw new Error(r.status); _appearanceSaved[key] = value; })
            .catch(() => {
                if (seq !== _appearanceSeq[key]) return; // a newer flip owns the UI
                uiConfig[key] = _appearanceSaved[key];
                revert(_appearanceSaved[key]);
                if (typeof showToast === "function") showToast("Could not save " + label);
            }));
}

function changeSurfaceStyle(style) {
    const prev = uiConfig.surface_style;
    uiConfig.surface_style = applySurfaceStyle(style);
    _saveAppearance("surface_style", uiConfig.surface_style, prev,
        v => applySurfaceStyle(v), "surface style");
}

function _applyThemeMode(mode) {
    let resolvedTheme = mode === 'system' ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : mode;
    applyRenderTheme(resolvedTheme);
    const radio = document.querySelector(`input[name="themeMode"][value="${mode}"]`);
    if (radio) radio.checked = true;
}

function changeThemeMode(mode) {
    if (!["dark", "light", "system"].includes(mode)) mode = "dark";
    const prev = uiConfig.theme_mode;
    uiConfig.theme_mode = mode;
    _applyThemeMode(mode);
    _saveAppearance("theme_mode", mode, prev, _applyThemeMode, "theme");
}

function applyRenderTheme(themeStr) {
    themeStr = themeStr === 'light' ? 'light' : 'dark';
    currentActiveTheme = themeStr;
    document.documentElement.setAttribute('data-theme', themeStr);

    let colors = uiConfig.colors && uiConfig.colors[themeStr];
    if (!colors) return;
    updateLiveColor('title', colors.title, false);
    updateLiveColor('text', colors.text, false);
    updateLiveColor('accent', colors.accent, false);
    updateLiveColor('tab_text', colors.tab_text, false);
    updateLiveColor('tab_hover_bg', colors.tab_hover_bg, false);
    updateLiveColor('tab_active_bg', colors.tab_active_bg, false);
    updateLiveColor('btn_start_bg', colors.btn_start_bg, false);
    updateLiveColor('btn_start_text', colors.btn_start_text, false);
    updateLiveColor('btn_stop_bg', colors.btn_stop_bg, false);
    updateLiveColor('btn_stop_text', colors.btn_stop_text, false);

    let activeTabBtn = document.querySelector(".tab-btn.active");
    if (activeTabBtn) {
        let tabMatch = (activeTabBtn.getAttribute("onclick") || "").match(/'([^']+)'/);
        if (tabMatch) updateBackground(tabMatch[1]);
    }
    if (window.requestIdleCallback) requestIdleCallback(preloadWallpapers, {timeout:5000});
    else setTimeout(preloadWallpapers, 3000);
}
