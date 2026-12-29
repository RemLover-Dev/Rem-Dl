import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import zipfile
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from core.extensions import (
    EXTENSIONS_DIR,
    INTEGRITY_FILE,
    OFFICIAL_CATALOG,
    extension_fingerprint,
    get_extension_manager,
)

logger = logging.getLogger("RemsDl.ExtensionDownloader")

GITHUB_API_URL = "https://api.github.com/repos/{repo}/releases/latest"


def _get_request_proxies():
    """Obtain proxy config from environment if present."""
    # same env spelling/default as SettingsManager (core.database.env_bool):
    # USE_PROXY=1/true/yes/on enables, everything else is direct
    from core.database import env_bool
    if env_bool("USE_PROXY", False):
        proxy_url = os.getenv("PROXY_URL", "").strip()
        if proxy_url:
            return {"http": proxy_url, "https": proxy_url}
    return None


def _clean_ext_id(ext_id):
    """Sanitize an extension id into a safe single path component.

    ext_id lands straight in os.path.join(EXTENSIONS_DIR, ext_id) and both
    install paths rmtree(target_dir) first — '../../downloads' or '..' would
    delete directories far outside the extension root.
    """
    ext_id = str(ext_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", ext_id):
        return None
    if ext_id.upper() in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(10)], *[f"LPT{i}" for i in range(10)]}:
        return None
    return ext_id


_INSTALL_LOCK = threading.RLock()
MAX_DOWNLOAD = 64 * 1024 * 1024
MAX_EXTRACTED = 256 * 1024 * 1024


def _github_get(url, **kwargs):
    # Validate every redirect before sending another request.
    hosts = {"github.com", "api.github.com", "codeload.github.com",
             "objects.githubusercontent.com", "release-assets.githubusercontent.com",
             "github-releases.githubusercontent.com"}
    # Code downloads never honor verify_tls=False: an unverified TLS
    # connection to a release archive is unauthenticated code execution,
    # whatever the general download setting says.
    kwargs["verify"] = True
    timeout = kwargs.pop("timeout", 30)
    for _ in range(6):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise SecurityError("Invalid GitHub download URL")
        response = requests.get(url, allow_redirects=False, timeout=timeout, **kwargs)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location", "")
        response.close()
        url = urljoin(url, location)
    raise SecurityError("Too many GitHub redirects")


def fetch_release_info(repo: str) -> dict[str, Any]:
    """Query GitHub API for the latest release info.

    No main-branch fallback: installing a "release" must never execute
    whatever unpinned code main points at right now.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or any(part in (".", "..") for part in repo.split("/")):
        raise SecurityError("Use a GitHub owner/repository name")
    proxies = _get_request_proxies()
    headers = {"User-Agent": "RemsDl-ExtensionDownloader/1.0"}

    url = GITHUB_API_URL.format(repo=repo)
    resp = _github_get(url, headers=headers, proxies=proxies, timeout=10)
    if resp.status_code != 200:
        raise RuntimeError(f"GitHub has no release for {repo} (HTTP {resp.status_code})")
    data = resp.json()
    tag = data.get("tag_name", "1.0.0")
    version = tag.lstrip("v")
    zip_url = data.get("zipball_url")
    # Look for an explicit .zip asset
    for asset in data.get("assets", []):
        if asset.get("name", "").endswith(".zip"):
            zip_url = asset.get("browser_download_url")
            break
    if not zip_url:
        raise RuntimeError(f"GitHub release for {repo} has no downloadable archive")
    return {
        "version": version,
        "download_url": zip_url,
        "name": data.get("name", tag),
        "body": data.get("body", ""),
        "published_at": data.get("published_at", "")
    }


def _safe_extract_zip(zip_path: str, extract_to: str) -> bool:
    """Extract zip with Zip-Slip path traversal protection and directory un-nesting."""
    extract_to = os.path.abspath(extract_to)
    os.makedirs(extract_to, exist_ok=True)

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_dir_abs = os.path.abspath(temp_dir)
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            members = zip_ref.infolist()
            if len(members) > 10000 or sum(m.file_size for m in members) > MAX_EXTRACTED:
                raise SecurityError("Extension archive exceeds extraction limits")
            seen = set()
            for member in members:
                name = member.filename
                parts = name.rstrip("/").split("/")
                bad_part = any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts)
                unsafe_chars = "\\" in name or ":" in name or name.startswith("/")
                if (not name or unsafe_chars or bad_part
                        or stat.S_ISLNK(member.external_attr >> 16)):
                    raise SecurityError("Unsafe archive path")
                key = name.rstrip("/").casefold()
                if key in seen:
                    raise SecurityError("Duplicate archive path")
                seen.add(key)
            # Extract by hand and cap the bytes actually written: the declared
            # file_size comes from the archive itself and can lie.
            written = 0
            for member in members:
                dest = os.path.join(temp_dir_abs, *member.filename.rstrip("/").split("/"))
                if member.is_dir():
                    os.makedirs(dest, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with zip_ref.open(member) as src, open(dest, "wb") as out:
                    # pylint: disable-next=cell-var-from-loop  # lambda consumed by iter() in this same with-block
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        written += len(chunk)
                        if written > MAX_EXTRACTED:
                            raise SecurityError("Extension archive exceeds extraction limits")
                        out.write(chunk)
        # 2. Check if archive is wrapped in a single root folder (GitHub standard)
        extracted_entries = [os.path.join(temp_dir_abs, e) for e in os.listdir(temp_dir_abs)]
        source_dir = temp_dir_abs
        if len(extracted_entries) == 1 and os.path.isdir(extracted_entries[0]):
            # Has single root folder, e.g. Rems-Watcher-main
            source_dir = extracted_entries[0]

        # 3. Move contents to target directory
        for item in os.listdir(source_dir):
            src_item = os.path.join(source_dir, item)
            dst_item = os.path.join(extract_to, item)
            if os.path.exists(dst_item):
                if os.path.isdir(dst_item):
                    shutil.rmtree(dst_item)
                else:
                    os.remove(dst_item)
            shutil.move(src_item, dst_item)

    return True


def _install_source(local_path, ext_id):
    manager = get_extension_manager()
    ext_id = _clean_ext_id(ext_id)
    if not ext_id:
        raise SecurityError("Invalid extension ID")
    root = os.path.realpath(EXTENSIONS_DIR)
    os.makedirs(root, exist_ok=True)
    target = os.path.realpath(os.path.join(root, ext_id))
    # bare startswith+sep is CodeQL's containment barrier (commonpath is not)
    if not target.startswith(root + os.sep):
        raise SecurityError("Extension target escapes extension directory")
    if os.path.islink(target):
        raise SecurityError("Extension target cannot be a symbolic link")
    with _INSTALL_LOCK, tempfile.TemporaryDirectory(prefix=".install-", dir=root) as work:
        stage = os.path.join(work, "stage")
        if os.path.isdir(local_path):
            source = os.path.realpath(local_path)
            if os.path.commonpath([root, source]) == source:
                raise SecurityError("Cannot install the extension root or its parent")
            for parent, dirs, files in os.walk(source):
                if any(os.path.islink(os.path.join(parent, n)) for n in dirs + files):
                    raise SecurityError("Local extension cannot contain symbolic links")
            shutil.copytree(source, stage)
        elif zipfile.is_zipfile(local_path):
            if os.path.getsize(local_path) > MAX_DOWNLOAD:
                raise SecurityError("Extension archive exceeds download limit")
            _safe_extract_zip(local_path, stage)
        else:
            raise SecurityError("Source must be an extension directory or ZIP")
        with open(os.path.join(stage, "manifest.json"), encoding="utf-8") as stream:
            manifest = json.load(stream)
        if not isinstance(manifest, dict) or manifest.get("id") != ext_id:
            raise SecurityError("Manifest ID must match the extension ID")
        entry = manifest.get("entry_point", "plugin.py")
        if not isinstance(entry, str) or not entry.endswith(".py"):
            raise SecurityError("Extension entry point must be a .py file")
        plugin = os.path.realpath(os.path.join(stage, entry))
        if not plugin.startswith(os.path.realpath(stage) + os.sep) or not os.path.isfile(plugin):
            raise SecurityError("Entry point must be a file inside the extension")
        # Fingerprint + sidecar in staging, before the swap: a crash
        # after os.replace must never leave enabled code with no
        # integrity record (which the loader would now quarantine, and
        # previously would have executed unverified).
        sidecar_path = os.path.join(stage, INTEGRITY_FILE)
        with open(sidecar_path, "w", encoding="utf-8") as stream:
            json.dump(extension_fingerprint(stage), stream)
            stream.flush()
            os.fsync(stream.fileno())
        # Validate first. A malformed archive must never remove a working install.
        previous_enabled = manager.is_enabled(ext_id)
        previous_active = ext_id in manager.active_plugins
        manager.unload_extension(ext_id)
        backup = os.path.join(work, "previous")
        if os.path.exists(target):
            os.replace(target, backup)
        try:
            os.replace(stage, target)
            if not manager.enable_extension(ext_id):
                raise RuntimeError("Extension setup failed")
        except Exception:
            manager.unload_extension(ext_id)
            if os.path.exists(target):
                shutil.rmtree(target)
            if os.path.exists(backup):
                os.replace(backup, target)
                manager.set_enabled(ext_id, previous_enabled)
                if previous_active:
                    manager.load_extension(ext_id)
            else:
                manager.set_enabled(ext_id, False)
            raise
    return True, f"Extension '{ext_id}' installed successfully."


def install_from_local_path(local_path: str, ext_id: str) -> tuple[bool, str]:
    # Arbitrary user-picked paths are the feature; validate shape, not location.
    if not isinstance(local_path, str) or not local_path or "\x00" in local_path:
        return False, "Invalid local path."
    local_path = os.path.realpath(os.path.abspath(local_path))
    if not os.path.exists(local_path):
        return False, "Local path does not exist."
    try:
        return _install_source(local_path, ext_id)
    except SecurityError as exc:
        # curated validation message — safe to show
        return False, str(exc)
    except Exception as exc:
        logger.warning("Local extension installation failed (%s)", type(exc).__name__)
        return False, "Extension installation failed."


def _check_catalog_binding(repo: str, ext_id: str) -> None:
    """Bind catalog IDs to their catalog repositories (and vice versa).

    Without this, any repository could install over an official
    extension's ID (or claim the official repo under another ID) and
    inherit its enabled/trusted slot."""
    for item in OFFICIAL_CATALOG:
        if ext_id == item["id"] and repo.lower() != item["repository"].lower():
            raise SecurityError(
                f"Extension '{ext_id}' must come from {item['repository']}")
        if repo.lower() == item["repository"].lower() and ext_id != item["id"]:
            raise SecurityError(
                f"Repository {item['repository']} is catalog extension '{item['id']}'")


def install_from_github(repo: str, ext_id: str | None = None) -> tuple[bool, str]:
    try:
        ext_id = _clean_ext_id(ext_id or repo.split("/")[-1].lower())
        if not ext_id:
            raise SecurityError("Invalid extension ID")
        _check_catalog_binding(repo, ext_id)
        info = fetch_release_info(repo)
        with tempfile.TemporaryDirectory() as work:
            archive = os.path.join(work, "extension.zip")
            with _github_get(info["download_url"], headers={"User-Agent": "RemsDl-ExtensionDownloader/1.0"},
                             proxies=_get_request_proxies(), stream=True, timeout=30) as response:
                response.raise_for_status()
                total = 0
                with open(archive, "wb") as stream:
                    for chunk in response.iter_content(chunk_size=65536):
                        total += len(chunk)
                        if total > MAX_DOWNLOAD:
                            raise SecurityError("Extension archive exceeds download limit")
                        stream.write(chunk)
            return _install_source(archive, ext_id)
    except SecurityError as exc:
        return False, str(exc)
    except Exception as exc:
        logger.warning("GitHub extension installation failed (%s)", type(exc).__name__)
        return False, "Extension installation from GitHub failed."


def check_for_updates(ext_id: str, repo: str) -> dict[str, Any]:
    """Compare local extension version against latest GitHub release."""
    manager = get_extension_manager()
    installed = {item["id"]: item for item in manager.discover_installed()}

    if ext_id not in installed:
        return {"has_update": False, "installed_version": None, "latest_version": None}

    current_ver = installed[ext_id].get("version", "0.0.0")
    release_info = fetch_release_info(repo)
    latest_ver = release_info.get("version", current_ver)

    # Basic semantic comparison
    has_update = False
    try:
        def parse_v(v_str):
            nums = re.findall(r'\d+', str(v_str))
            return [int(n) for n in nums] if nums else [0]
        has_update = parse_v(latest_ver) > parse_v(current_ver)
    except Exception:
        has_update = latest_ver not in (current_ver, "latest")

    return {
        "has_update": has_update,
        "installed_version": current_ver,
        "latest_version": latest_ver,
        "release_notes": release_info.get("body", "")
    }


class SecurityError(Exception):
    """Raised when an archive operation violates filesystem security bounds."""
