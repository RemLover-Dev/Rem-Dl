// Appearance: theme mode + surface style (frost/glass/solid).
// Loaded before script.js; uiConfig/currentActiveTheme are globals it
// declares, only touched at call time (after both files have run).

// Deband dither: kwin-effects-glass (GPL-3.0) kills blur banding with a
// per-pixel uniform-noise texture (256x256, NEAREST/REPEAT) over the
// blurred backdrop. The old SVG feTurbulence overlay was fractal
// (spatially smooth) at 3.5% opacity and frost-only, so dark-blue
// wallpaper gradients still stepped visibly. This canvas is per-pixel
// sign noise on every surface, plain alpha (no mix-blend: a viewport
// blend layer caused tile artifacts/glitch specks, cycle41). Alphas are
// theme-tuned so the mean delta is ~0 on dark (or light) gradients:
// white specks need far less alpha than black ones on a dark backdrop.
let _debandCanvas = null;
let _debandTile = null;
function _debandTileFor(theme) {
    const tile = document.createElement("canvas");
    tile.width = tile.height = 256;
    const tctx = tile.getContext("2d");
    if (!tctx) return null;
    const img = tctx.createImageData(256, 256);
    const light = theme === "light";
    const whiteA = light ? 15 : 4;   // /255
    const blackA = light ? 4 : 15;   // /255
    for (let i = 0; i < img.data.length; i += 4) {
        if (Math.random() < 0.5) {
            img.data[i] = img.data[i + 1] = img.data[i + 2] = 255;
            img.data[i + 3] = whiteA;
        } else {
            img.data[i + 3] = blackA;
        }
    }
    tctx.putImageData(img, 0, 0);
    return tile;
}
function _drawDebandNoise() {
    if (!_debandCanvas || !_debandTile) return;
    _debandCanvas.width = window.innerWidth;
    _debandCanvas.height = window.innerHeight;
    const ctx = _debandCanvas.getContext("2d");
    if (!ctx) return;
    ctx.fillStyle = ctx.createPattern(_debandTile, "repeat");
    ctx.fillRect(0, 0, _debandCanvas.width, _debandCanvas.height);
}
function _ensureDebandNoise() {
    if (_debandCanvas) return;
    _debandTile = _debandTileFor(document.documentElement.dataset.theme);
    if (!_debandTile) return;
    _debandCanvas = document.createElement("canvas");
    _debandCanvas.className = "deband-noise";
    _debandCanvas.setAttribute("aria-hidden", "true");
    _drawDebandNoise();
    let resizeTimer = null;
    window.addEventListener("resize", () => {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(_drawDebandNoise, 150);
    });
    document.body.appendChild(_debandCanvas);
}
function _refreshDebandNoise(theme) {
    if (!_debandCanvas) return;
    _debandTile = _debandTileFor(theme);
    _drawDebandNoise();
}
document.addEventListener("DOMContentLoaded", _ensureDebandNoise);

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
const _appearanceRevision = { theme_mode: 0, surface_style: 0 };
const _appearanceSaved = {};
function _normalizeAppearance(key, value) {
    if (key === "theme_mode") return ["dark", "light", "system"].includes(value) ? value : "dark";
    return ["frost", "glass", "solid"].includes(value) ? value : "frost";
}
function _saveAppearance(key, value, prev, revert, label) {
    if (!(key in _appearanceSaved)) _appearanceSaved[key] = _normalizeAppearance(key, prev);
    const seq = ++_appearanceSeq[key];
    const op = () =>
        fetch("/api/ui_config", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({[key]: value}) })
            .then(r => { if (!r.ok) throw new Error(r.status); _appearanceSaved[key] = value; })
            .catch(() => {
                if (seq !== _appearanceSeq[key]) return; // a newer flip owns the UI
                const saved = _normalizeAppearance(key, _appearanceSaved[key]);
                uiConfig[key] = revert(saved) || saved;
                if (typeof showToast === "function") showToast("Could not save " + label);
            });
    // rejection-proof: a throwing rollback must not poison later saves
    _appearanceChain = _appearanceChain.then(op, op);
}

function changeSurfaceStyle(style) {
    _appearanceRevision.surface_style++;
    const prev = uiConfig.surface_style;
    uiConfig.surface_style = applySurfaceStyle(style);
    _saveAppearance("surface_style", uiConfig.surface_style, prev,
        v => applySurfaceStyle(v), "surface style");
}

function _applyThemeMode(mode) {
    mode = _normalizeAppearance("theme_mode", mode);
    let resolvedTheme = mode === 'system' ? ((window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light') : mode;
    applyRenderTheme(resolvedTheme);
    const radio = document.querySelector(`input[name="themeMode"][value="${CSS.escape(mode)}"]`);
    if (radio) radio.checked = true;
    return mode;
}

function changeThemeMode(mode) {
    _appearanceRevision.theme_mode++;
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
    _refreshDebandNoise(themeStr);
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) themeMeta.content = themeStr === 'light' ? '#eef1f6' : '#0b0e14';

    // wallpaper first: a colors-less config (pre-load flip) used to return
    // before this and keep the old theme's wallpaper until a tab switch
    let activeTabBtn = document.querySelector(".tab-btn.active");
    if (activeTabBtn && activeTabBtn.dataset.arg) updateBackground(activeTabBtn.dataset.arg);
    if (window.requestIdleCallback) requestIdleCallback(preloadWallpapers, {timeout:5000});
    else setTimeout(preloadWallpapers, 3000);
    let colors = uiConfig.colors && uiConfig.colors[themeStr];
    if (window.applyThemePack && !colors) window.applyThemePack(themeStr);
    if (!colors) return;
    for (const key of ['title','text','accent','tab_text','tab_hover_bg','tab_active_bg','btn_start_bg','btn_start_text','btn_stop_bg','btn_stop_text'])
        updateLiveColor(key, colors[key], false);
    // Theme pack layers over the legacy palette (Default pack clears
    // its overrides, preserving the palette exactly). System mode
    // reaches here with the resolved variant, so packs follow the OS.
    if (window.applyThemePack) window.applyThemePack(themeStr);
}

// Themed RGB wheel picker replacing native (always-white) color dialog:
// hue/saturation disc + lightness slider + hex code input.
function _hslToHex(h,s,l){s/=100;l/=100;const k=n=>(n+h/30)%12,a=s*Math.min(l,1-l),f=n=>l-a*Math.max(-1,Math.min(k(n)-3,Math.min(9-k(n),1)));return '#'+[f(0),f(8),f(4)].map(v=>Math.round(v*255).toString(16).padStart(2,'0')).join('');}
function _hexToHsl(hex){let alpha=1;const rm=/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)$/i.exec(hex||'');let rgb=null;if(rm){rgb=[+rm[1],+rm[2],+rm[3]];if(rm[4]!==undefined)alpha=Math.min(1,Math.max(0,parseFloat(rm[4])));}const m=rgb?null:/^#?([0-9a-f]{6})$/i.exec(hex||'');if(!rgb&&!m)return[0,100,50,1];let[r,g,b]=rgb?rgb.map(v=>v/255):[0,2,4].map(i=>parseInt(m[1].substr(i,2),16)/255);const mx=Math.max(r,g,b),mn=Math.min(r,g,b);let h=0;const d=mx-mn;if(d){if(mx===r)h=((g-b)/d)%6;else if(mx===g)h=(b-r)/d+2;else h=(r-g)/d+4;h*=60;if(h<0)h+=360;}const l=(mx+mn)/2,s=d?d/(1-Math.abs(2*l-1)):0;return[h,s*100,l*100,alpha];}
document.addEventListener('DOMContentLoaded',()=>{
 document.querySelectorAll('input[type="color"].color-circle').forEach(inp=>{
  const btn=document.createElement('button');btn.type='button';btn.className='color-wheel-btn';btn.id=inp.id;btn.dataset.arg=inp.dataset.arg;btn.value=inp.value;btn.style.background=inp.value||'#888';btn.setAttribute('aria-label','Pick color: '+(inp.dataset.arg||'').replace(/_/g,' '));btn.setAttribute('aria-haspopup','dialog');btn.setAttribute('aria-expanded','false');
  inp.replaceWith(btn);
  btn.addEventListener('click',()=>{
   // remove the old popover AND its document close listener (re-clicking
   // the same button used to stack one listener per reopen)
   const oldPop=document.querySelector('.color-pop');
   if(oldPop){const sameBtn=oldPop._btn===btn;if(oldPop._closePop)oldPop._closePop(false);else oldPop.remove();if(sameBtn)return;}
   let[h,s,l,alpha]=_hexToHsl(btn.value||'#00d2d3');
   const pop=document.createElement('div');pop.className='color-pop';pop._btn=btn;pop.setAttribute('role','dialog');pop.setAttribute('aria-label','Color picker: '+(btn.dataset.arg||'').replace(/_/g,' '));btn.setAttribute('aria-expanded','true');
   pop.innerHTML='<canvas width="180" height="180"></canvas><input type="range" min="0" max="100" aria-label="Lightness"><div class="hexrow"><span class="swatch"></span><input aria-label="Hex color code" spellcheck="false"></div>';
   document.body.appendChild(pop);
   const r=btn.getBoundingClientRect();pop.style.left=Math.max(8,Math.min(r.left,innerWidth-248))+'px';pop.style.top=Math.max(8,Math.min(r.bottom+8,innerHeight-300))+'px';
   const cv=pop.querySelector('canvas'),ctx=cv.getContext('2d'),range=pop.querySelector('input[type=range]'),hex=pop.querySelector('.hexrow input'),sw=pop.querySelector('.swatch');
   range.value=l;
   // disc pixels depend only on lightness: cache per quantized l so a
   // pointermove drag redraws the marker, not 32,400 pixels
   let _discCache=null,_discL=null;
   const draw=()=>{const ql=Math.round(l);if(!_discCache||_discL!==ql){_discL=ql;_discCache=document.createElement('canvas');_discCache.width=_discCache.height=180;const dctx=_discCache.getContext('2d'),img=dctx.createImageData(180,180);for(let y=0;y<180;y++)for(let x=0;x<180;x++){const dx=x-90,dy=y-90,d=Math.hypot(dx,dy),i=(y*180+x)*4;if(d>90){img.data[i+3]=0;continue;}const hue=(Math.atan2(dy,dx)*180/Math.PI+360)%360,c=_hslToHex(hue,d/90*100,ql);img.data[i]=parseInt(c.substr(1,2),16);img.data[i+1]=parseInt(c.substr(3,2),16);img.data[i+2]=parseInt(c.substr(5,2),16);img.data[i+3]=255;}dctx.putImageData(img,0,0);}ctx.clearRect(0,0,180,180);ctx.drawImage(_discCache,0,0);ctx.beginPath();ctx.arc(90+Math.cos(h*Math.PI/180)*s/100*90,90+Math.sin(h*Math.PI/180)*s/100*90,6,0,7);ctx.strokeStyle='#fff';ctx.lineWidth=2;ctx.stroke();};
   const apply=()=>{const hexC=_hslToHex(h,s,l);const c=alpha<1?`rgba(${parseInt(hexC.substr(1,2),16)}, ${parseInt(hexC.substr(3,2),16)}, ${parseInt(hexC.substr(5,2),16)}, ${alpha})`:hexC;btn.value=c;btn.style.background=c;hex.value=hexC.toUpperCase();sw.style.background=c;draw();updateLiveColor(btn.dataset.arg,c);};
   cv.addEventListener('pointerdown',e=>{const pid=e.pointerId;const pick=ev=>{if(ev.pointerId!==pid||!pop.isConnected)return;const b=cv.getBoundingClientRect(),dx=ev.clientX-b.left-90,dy=ev.clientY-b.top-90,d=Math.min(90,Math.hypot(dx,dy));h=(Math.atan2(dy,dx)*180/Math.PI+360)%360;s=d/90*100;apply();};pick(e);const mv=ev=>pick(ev);addEventListener('pointermove',mv);const up=ev=>{if(ev.pointerId!==pid)return;removeEventListener('pointermove',mv);removeEventListener('pointerup',up);removeEventListener('pointercancel',up);};addEventListener('pointerup',up);addEventListener('pointercancel',up);});
   range.addEventListener('input',()=>{l=+range.value;apply();});
   hex.addEventListener('change',()=>{let v=hex.value.trim();if(!v.startsWith('#'))v='#'+v;if(/^#[0-9a-f]{6}$/i.test(v)){[h,s,l]=_hexToHsl(v);alpha=1;range.value=l;apply();}else hex.value=_hslToHex(h,s,l).toUpperCase();});
   draw();hex.value=_hslToHex(h,s,l).toUpperCase();sw.style.background=btn.value;
   pop._closePop=restore=>{const hadFocus=pop.contains(document.activeElement);pop.remove();document.removeEventListener('pointerdown',pop._close);document.removeEventListener('keydown',pop._esc,true);btn.setAttribute('aria-expanded','false');if(restore&&hadFocus)btn.focus();};
   pop._close=e=>{if(!pop.contains(e.target)&&e.target!==btn)pop._closePop(false);};
   // Tab/focus leaving the pop closes it — otherwise it floats over other
   // layers (viewer) where the viewer key guard makes it un-Escapeable
   pop.addEventListener('focusout',e=>{if(e.relatedTarget&&!pop.contains(e.relatedTarget)&&e.relatedTarget!==btn)pop._closePop(false);});
   pop._esc=e=>{if(e.key==='Escape'){if(typeof _escBail==='function'&&_escBail(e))return;if(typeof _escAnyOpen==='function'&&_escAnyOpen('confirm','customSelect','datePicker','galleryDropdown','ctx','jxlModal','queueList','autosuggest'))return;e.preventDefault();e.stopImmediatePropagation();pop._closePop(true);if(!pop.isConnected&&document.activeElement===document.body)btn.focus();}};
   document.addEventListener('keydown',pop._esc,true);
   setTimeout(()=>{if(pop.isConnected)document.addEventListener('pointerdown',pop._close);},0);
   hex.focus({preventScroll:true});
  });
 });
});
