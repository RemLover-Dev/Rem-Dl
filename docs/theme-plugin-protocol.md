# Theme packs and plugin protocol

## Theme packs (data only)

A theme pack is one JSON object. It names base colors; hover, active,
soft, pressed, focus and glow states are derived from the accent by
fixed steps, never hand-picked per theme.

```json
{
  "format": "remdl-theme",
  "name": "Mine",
  "author": "you",
  "version": "1.0.0",
  "variant": "dark",
  "description": "Pink on plum",
  "colors": {
    "accent": "#ff5fa2",
    "accent2": "#ff9ff3",
    "background": "#120a12",
    "surface": "#1c111c",
    "text": "#fff5f9",
    "muted": "#c9a7ba",
    "border": "rgba(255, 159, 243, 0.22)"
  }
}
```

- Required colors: `accent`, `background`, `surface`, `text`.
  `accent2`, `muted`, `border` derive from those when omitted.
- Colors must be plain `#rgb` / `#rrggbb` / `#rrggbbaa` or
  `rgb()` / `rgba()` with numeric channels. Anything else — named
  colors, `hsl()`, `var()`, `url()`, `expression()`, arbitrary CSS
  text — is rejected with the offending path named. Unknown keys are
  errors too. Low contrast (text/background under 4.5:1, accent under
  3:1) imports with a warning.
- One pack is assigned per variant (dark slot + light slot); Theme
  Mode `System Auto` follows the OS into the matching slot. Built-ins:
  Rem Default (dark/light, the shipped palette — applying it clears
  pack overrides so the legacy color palette stays exact), Rem Pink
  (dark/light), Midnight Blue, Forest, Amber, High Contrast
  (dark/light), Paper.
- Import by file or paste in Customize → Theme Packs; export writes
  the same JSON back. Custom packs persist in `ui_config.json`
  (`theme_packs`, `theme_assignment`) and are re-validated on load.
- The gallery grid and viewer letterbox stay solid black under every
  pack; forced-colors and reduced-transparency media queries win over
  pack styling.

Base colors map onto the existing CSS custom properties
(`--title-color`, `--accent-color`, `--bg`, `--surface*`, `--text-color`,
`--muted`, `--border-color`, `--line`, `--panel-bg`, `--input-bg`,
`--tab-active-bg`, `--btn-start/stop-*`) plus derived tokens
(`--accent-hover`, `--accent-active`, `--accent-soft`,
`--accent-pressed`, `--focus-ring`, `--accent-glow`).

## Plugins (trust by hash)

A plugin is a folder in `plugins/` containing `plugin.json`:

```json
{
  "id": "my-codec",
  "name": "My Codec",
  "version": "1.0.0",
  "author": "you",
  "description": "Decodes .xyz",
  "type": "codec",
  "entry": "decode.py",
  "formats": ["xyz"],
  "capabilities": ["decode"],
  "priority": 10
}
```

Types: `codec`, `command`, `external-tool`. Capabilities:
`decode`, `command`, `read-state`, `run-commands`.

Lifecycle, enforced server-side:

1. **Disabled by default.** Discovery reads manifests and hashes files;
   it never executes plugin code.
2. **Approve** is an explicit two-step action in Settings → Plugins
   that pins the SHA-256 of every file in the folder. The approval
   request must echo the hash the UI displayed.
3. **Changed files auto-disable.** If any file differs from the pinned
   hash the plugin is `changed`, cannot enable or run, and stays that
   way until re-approved. The hash (v2: versioned, length-framed
   relpath + content, `__pycache__` included) is re-verified
   immediately before every execution, and execution redirects the
   Python bytecode cache to a fresh temp directory so planted `.pyc`
   files are never read.
4. **Enable** is separate from approval. Revoking trust deletes the
   pinned hash, enable flag, format opt-ins and any API token, kills
   any in-flight run of that plugin, and drops its queued host
   commands; disabling does the same to in-flight/queued work.
5. Codec plugins additionally need a **per-format opt-in** (checkbox
   per declared format). `codec_for_format()` resolves live — highest
   priority opted-in codec wins over built-ins, no restart needed.

Execution is always out-of-process: argv list, never a shell string;
scrubbed environment (PATH + plugin id); plugin folder as cwd;
10 s (command) / 30 s (codec) timeout; stdout/stderr capped at
64 KiB and codec output at 256 MiB, both enforced while the plugin
runs (it is killed at the cap, not buffered first). Entry points must live inside
the plugin folder (no symlinks, no `__pycache__`); `.py` entries run
with the app's Python, anything else must be directly executable.

- Codec contract: `entry decode <input> <output.png>`, exit 0 on success.
- Command contract: JSON request on stdin, JSON (or plain text) on stdout.

`REMS_ALLOW_LOCAL_EXT=1` still gates the legacy in-process extensions
(install/enable/update) exactly as before. For plugins, the
hash-pinned trust action supersedes it: it is per-plugin, revocable,
and plugin code never runs inside the app process.

## External tools protocol

An approved `external-tool` plugin is issued a token once (shown in
the UI, stored only as a SHA-256 hash; rotate any time). The API is
localhost-only — non-loopback callers are rejected at the access
guard before routing — and every request needs the header:

```
X-Rems-Plugin-Token: <token>
```

Endpoints (capability-gated):

- `GET /api/plugins/external/state` (`read-state`) — current photo
  (id, filename, filepath, site, dimensions), current list (max 500),
  selection ids, sequence number. Published by the UI while an
  external tool is enabled.
- `GET /api/plugins/external/events?since=<seq>` (`read-state`) —
  navigation events since a sequence number, for following the viewer.
- `POST /api/plugins/external/command` (`run-commands`) —
  `{"command": "viewer.next"}`. Fixed allowlist, no arguments:
  `viewer.next`, `viewer.previous`, `viewer.close`,
  `viewer.toggle-favorite`, `gallery.open`, `customize.open`,
  `settings.open`. Commands queue for the UI (30 s expiry, max 32).

## Security review

Threat model: theme packs and plugin folders are untrusted input
(downloaded, synced, copied). The owner approving in the UI is the
trust boundary; the app access token/session is the owner credential.

What a malicious theme pack **cannot** do: inject CSS or script
(colors are parsed against a strict grammar and re-serialized; the
client re-checks every variable value), load remote assets, repaint
the gallery/letterbox, or persist anything beyond its validated
colors. Worst case is an ugly or low-contrast UI, with contrast
warnings shown at import.

What an unapproved plugin **cannot** do: run at all. Discovery only
reads `plugin.json` (size-capped) and hashes regular files; symlinks,
special files and oversize folders are unhashable and unapprovable.
A changed plugin cannot run, enable, or hold a working token
(authentication requires trusted + enabled).

What an approved plugin **can** do: run code as the user account,
out-of-process, when invoked (codec decode, command run). That is the
point of approval, and why it is hash-pinned and two-step: approval
covers exactly the bytes reviewed, and any update needs a fresh
decision. Sandboxing beyond process separation (no network/file
confinement) is not claimed — treat approval like installing software.

External tokens are narrow: loopback only, one plugin, capability
gated, read published state or queue allowlisted navigation commands
with no arguments. A leaked token cannot read files, run code, change
settings, or authenticate any other route (the access guard only
honors it under `/api/plugins/external/`). Revoke or rotate to kill it.

Known remainder: the codec registry is live and tested, but the
viewer/preview decode path does not call it yet — that hook belongs
with the preview-cache ownership and lands separately, so today an
opted-in codec is resolvable and runnable via the protocol but does
not yet intercept viewer decoding.
