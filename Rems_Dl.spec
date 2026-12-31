# -*- mode: python ; coding: utf-8 -*-
import sys
import os

block_cipher = None

# Files and directories to bundle with the application.
# NOT database/: bundling it ships the developer's personal libraries
# (gallery.db, dedup.sqlite3, watchers, history…) into every published
# installer; the app creates a fresh database dir at runtime.
added_files = [
    ('web', 'web'),
    ('icon', 'icon'),
    ('.env.example', '.'),
    # GPL-3.0 + third-party notices ship inside every binary/archive
    ('LICENSE', '.'),
    ('NOTICE.md', '.'),
    ('THIRD_PARTY_NOTICES.md', '.'),
]

# Collect package distribution metadata so importlib.metadata finds them in frozen bundles
try:
    from PyInstaller.utils.hooks import copy_metadata
    for pkg in ['rule34Py', 'gallery-dl', 'curl_cffi']:
        try:
            added_files.extend(copy_metadata(pkg))
        except Exception:
            pass
except Exception:
    pass

hidden_imports = [
    'engineio.async_drivers.threading',
    'flask_socketio',
    'jinja2',
    'curl_cffi',
    'PIL',
    'PIL.Image',
    'PIL.ImageResampling',
    'pillow_jxl',
    'loguru',
    'urllib3',
    'requests',
    'socks',
    'gallery_dl',
    'rule34Py',
    'twscrape',
    'webview',
    'core',
    'core.database',
    'core.shared',
    'core.dedup_store',
    'core.notifications',
    'core.watchers',
    'core.preview_cache',
    'core.md5_refetch',
    'core.pixiv_notify',
    'core.extensions',
    'core.extension_downloader',
    'workers',
    'core.atomic_io', 'core.fastjson', 'orjson', 'core.display_thumb', 'core.folder_policy',
    'core.gallery_store', 'core.jobs', 'core.media_sandbox',
    'core.media_worker', 'core.planning_import', 'core.privacy',
    'core.runtime_paths', 'core.tag_excludes', 'core.ui_config',
    'core.web_security', 'core.jxl', 'core.jxl.cpu', 'core.jxl.progress',
    'core.jxl.resources', 'core.jxl.routes', 'core.jxl.service',
    'core.jxl.worker', 'core.watchers.gelbooru', 'core.watchers.moe',
    'core.watchers.net',
    'workers.anime_dl', 'workers.danbooru', 'workers.eshuushuu',
    'workers.gelbooru', 'workers.gsbooru', 'workers.konachan',
    'workers.nekos_best', 'workers.nekos_life', 'workers.nekosapi',
    'workers.nekosia', 'workers.pixiv', 'workers.rule34',
    'workers.safebooru', 'workers.sankaku', 'workers.x_twitter',
    'workers.yande', 'workers.zerochan',
]

if sys.platform == 'win32':
    hidden_imports.extend([
        'webview.platforms.winforms',
        'webview.platforms.edgechromium',
        'clr',
    ])
elif sys.platform == 'linux':
    hidden_imports.extend([
        'webview.platforms.gtk',
        'gi',
    ])

a = Analysis(
    ['Rems_Dl.py'],
    pathex=['.'],
    binaries=[],
    datas=added_files,
    hiddenimports=hidden_imports,
    hookspath=['hooks'],
    hooksconfig={},
    runtime_hooks=['hooks/rthook-metadata.py'] if os.path.exists('hooks/rthook-metadata.py') else [],
    excludes=['tkinter', 'matplotlib', 'scipy', 'numpy', 'torch'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

icon_file = os.path.join('icon', 'icon.ico') if sys.platform == 'win32' else os.path.join('icon', 'icon.png')

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Rems_Dl',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_file if os.path.exists(icon_file) else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Rems_Dl',
)
