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

function changeSurfaceStyle(style) {
    uiConfig.surface_style = applySurfaceStyle(style);
    fetch("/api/ui_config", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({surface_style: uiConfig.surface_style}) })
        .then(r => { if (!r.ok) throw new Error(r.status); })
        .catch(() => { if (typeof showToast === "function") showToast("Could not save surface style"); });
}

function changeThemeMode(mode) {
    if (!["dark", "light", "system"].includes(mode)) mode = "dark";
    uiConfig.theme_mode = mode;
    let resolvedTheme = mode === 'system' ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : mode;
    applyRenderTheme(resolvedTheme);
    fetch("/api/ui_config", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({theme_mode: mode}) })
        .then(r => { if (!r.ok) throw new Error(r.status); })
        .catch(() => { if (typeof showToast === "function") showToast("Could not save theme"); });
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
