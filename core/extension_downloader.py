import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import unicodedata
import zipfile
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from werkzeug.security import safe_join

from core.extensions import (
    EXTENSIONS_DIR,
    INTEGRITY_FILE,
    MAX_MANIFEST_BYTES,
    OFFICIAL_CATALOG,
    _is_link,
    _str_or,
    extension_fingerprint,
    remove_tree,
    get_extension_manager,
)
from core.fastjson import response_json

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


_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL",
                     *[f"COM{i}" for i in range(1, 10)],
                     *[f"LPT{i}" for i in range(1, 10)]}


def _clean_ext_id(ext_id):
    """Sanitize an extension id into a safe single path component.

    ext_id lands straight in os.path.join(EXTENSIONS_DIR, ext_id) and both
    install paths rmtree(target_dir) first — '../../downloads' or '..' would
    delete directories far outside the extension root.
    """
    ext_id = str(ext_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", ext_id):
        return None
    if ext_id.upper() in _WINDOWS_RESERVED:
        return None
    return ext_id


_INSTALL_LOCK = threading.RLock()
MAX_DOWNLOAD = 64 * 1024 * 1024
MAX_EXTRACTED = 256 * 1024 * 1024
MAX_FILES = 10000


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
    if not isinstance(repo, str) or len(repo) > 201 or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repo) or any(part in (".", "..") for part in repo.split("/")):
        raise SecurityError("Use a GitHub owner/repository name")
    proxies = _get_request_proxies()
    headers = {"User-Agent": "RemsDl-ExtensionDownloader/1.0"}

    url = GITHUB_API_URL.format(repo=repo)
    with _github_get(url, headers=headers, proxies=proxies, timeout=10,
                     stream=True) as resp:
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub has no release for {repo} (HTTP {resp.status_code})")
        try:
            if callable(getattr(resp, "iter_content", None)):
                chunks, total = [], 0
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_MANIFEST_BYTES:
                        raise RuntimeError(
                            f"GitHub release info for {repo} is too large")
                    chunks.append(chunk)
                data = json.loads(b"".join(chunks))
            else:  # test doubles without a stream
                if len(resp.content) > MAX_MANIFEST_BYTES:
                    raise RuntimeError(f"GitHub release info for {repo} is too large")
                data = response_json(resp)
        except ValueError:
            raise RuntimeError(f"GitHub release info for {repo} is not valid JSON") from None
    if not isinstance(data, dict):
        raise RuntimeError(f"GitHub release info for {repo} is malformed")
    tag = data.get("tag_name", "1.0.0")
    if not isinstance(tag, str) or not tag:
        tag = "1.0.0"
    # "v1.2" -> "1.2", but a tag like "version1" keeps its name.
    version = re.sub(r"^v(?=\d)", "", tag)
    zip_url = data.get("zipball_url")
    # Look for an explicit .zip asset
    assets = data.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = asset.get("name")
            asset_url = asset.get("browser_download_url")
            if (isinstance(name, str) and name.lower().endswith(".zip")
                    and isinstance(asset_url, str) and asset_url):
                zip_url = asset_url
                break
    if not isinstance(zip_url, str) or not zip_url:
        raise RuntimeError(f"GitHub release for {repo} has no downloadable archive")
    return {
        "version": version,
        "download_url": zip_url,
        "name": _str_or(data.get("name"), tag),
        "body": _str_or(data.get("body"), ""),
        "published_at": _str_or(data.get("published_at"), "")
    }


def _safe_extract_zip(zip_path: str, extract_to: str) -> bool:
    """Extract zip with Zip-Slip path traversal protection and directory un-nesting."""
    extract_to = os.path.abspath(extract_to)
    os.makedirs(extract_to, exist_ok=True)

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_dir_abs = os.path.abspath(temp_dir)
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            members = zip_ref.infolist()
            if len(members) > MAX_FILES or sum(m.file_size for m in members) > MAX_EXTRACTED:
                raise SecurityError("Extension archive exceeds extraction limits")
            seen = set()
            file_paths = set()
            normalized = []
            for member in members:
                name = member.filename
                # Some zip tools prefix every entry with "./".
                while name.startswith("./"):
                    name = name[2:]
                if not name and member.is_dir():
                    continue  # bare "./" root entry
                if len(name) > 1024 or name.count("/") > 32:
                    raise SecurityError("Unsafe archive path")
                parts = name.rstrip("/").split("/")
                bad_part = any(
                    p in ("", ".", "..") or p.endswith((" ", "."))
                    or p.split(".")[0].upper() in _WINDOWS_RESERVED for p in parts)
                unsafe_chars = "\\" in name or ":" in name or name.startswith("/")
                if (not name or unsafe_chars or bad_part
                        or stat.S_ISLNK(member.external_attr >> 16)):
                    raise SecurityError("Unsafe archive path")
                # NFC too: "café" composed vs decomposed collide on
                # normalization-insensitive filesystems.
                key = unicodedata.normalize("NFC", name.rstrip("/").casefold())
                if key in seen:
                    raise SecurityError("Duplicate archive path")
                seen.add(key)
                if not member.is_dir():
                    file_paths.add(key)
                normalized.append((member, name, key))
            # A file where another entry needs a directory ("a" plus
            # "a/b") would otherwise die mid-extraction with a raw
            # OSError instead of a clean validation error.
            for _member, _name, key in normalized:
                parts = key.split("/")
                for i in range(1, len(parts)):
                    if "/".join(parts[:i]) in file_paths:
                        raise SecurityError("Conflicting archive paths")
            # Extract by hand and cap the bytes actually written: the declared
            # file_size comes from the archive itself and can lie.
            written = 0
            for member, name, _key in normalized:
                dest = os.path.join(temp_dir_abs, *name.rstrip("/").split("/"))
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
    # Source must live under home, temp, or beside the extensions
    # root; bare startswith guards dominate every sink below.
    import tempfile as _tempfile
    local_path = os.path.realpath(local_path)
    _roots = (os.path.realpath(os.path.expanduser("~")),
              os.path.realpath(_tempfile.gettempdir()),
              os.path.dirname(os.path.realpath(EXTENSIONS_DIR)))
    # safe_join rebuild: the path used below is constructed from a
    # trusted root + relative part, never the raw user string.
    _joined = None
    for _root in _roots:
        if os.path.normcase(local_path) == os.path.normcase(_root) or \
                os.path.normcase(local_path).startswith(
                    os.path.normcase(_root) + os.sep):
            _rel = os.path.relpath(local_path, _root)
            _candidate = safe_join(_root, *_rel.split(os.sep))
            if _candidate is not None:
                _joined = _candidate
                break
    if _joined is None:
        raise SecurityError("Local path must be inside your home folder")
    local_path = _joined
    manager = get_extension_manager()
    ext_id = _clean_ext_id(ext_id)
    if not ext_id:
        raise SecurityError("Invalid extension ID")
    # A case-variant of a catalog id installs under the catalog id,
    # never as a split non-catalog identity.
    for item in OFFICIAL_CATALOG:
        if ext_id.lower() == item["id"]:
            ext_id = item["id"]
            break
    root = os.path.realpath(EXTENSIONS_DIR)
    os.makedirs(root, exist_ok=True)
    target = os.path.realpath(os.path.join(root, ext_id))
    # bare startswith+sep is CodeQL's containment barrier (commonpath is not)
    if not target.startswith(root + os.sep):
        raise SecurityError("Extension target escapes extension directory")
    if _is_link(os.path.join(root, ext_id)):
        raise SecurityError("Extension target cannot be a symbolic link")
    uninstall_rev = manager.uninstall_rev(ext_id)
    with _INSTALL_LOCK, tempfile.TemporaryDirectory(prefix=".install-", dir=root,
                                        ignore_cleanup_errors=True) as work:
        stage = os.path.join(work, "stage")
        if os.path.isdir(local_path):
            source = local_path
            try:
                is_root_or_parent = os.path.commonpath([root, source]) == source
            except ValueError:
                is_root_or_parent = False  # different Windows drives
            if is_root_or_parent:
                raise SecurityError("Cannot install the extension root or its parent")
            # Same caps as the zip path: a local folder install must
            # not copy an unbounded tree into the extensions dir.
            total_bytes = 0
            total_files = 0
            for parent, dirs, files in os.walk(source):
                total_files += len(dirs)
                if total_files > MAX_FILES:
                    raise SecurityError("Extension exceeds extraction limits")
                if any(_is_link(os.path.join(parent, n)) for n in dirs + files):
                    raise SecurityError("Local extension cannot contain symbolic links")
                for name in files:
                    total_files += 1
                    full = os.path.join(parent, name)
                    try:
                        info = os.lstat(full)
                    except OSError:
                        raise SecurityError(
                            "Local extension contains an unreadable file") from None
                    if not stat.S_ISREG(info.st_mode):
                        # FIFO/device: copytree would block opening it.
                        raise SecurityError(
                            "Local extension contains a non-regular file")
                    total_bytes += info.st_size
                    if total_files > MAX_FILES or total_bytes > MAX_EXTRACTED:
                        raise SecurityError("Extension exceeds extraction limits")
            shutil.copytree(source, stage)
        elif zipfile.is_zipfile(local_path):
            if os.path.getsize(local_path) > MAX_DOWNLOAD:
                raise SecurityError("Extension archive exceeds download limit")
            _safe_extract_zip(local_path, stage)
        else:
            raise SecurityError("Source must be an extension directory or ZIP")
        # Revalidate what actually landed in staging: the source walk
        # above is check-then-copy, and the fingerprint/sidecar below
        # would otherwise bless a swapped-in link as verified. Caps
        # are re-checked on the staged tree too: a source swapped
        # between the walk and copytree could otherwise stage an
        # unbounded tree the pre-copy count never saw.
        staged_files = 0
        staged_bytes = 0
        for parent, dirs, files in os.walk(stage):
            if any(_is_link(os.path.join(parent, n)) for n in dirs + files):
                raise SecurityError("Extension cannot contain symbolic links")
            staged_files += len(dirs) + len(files)
            if staged_files > MAX_FILES:
                raise SecurityError("Extension exceeds extraction limits")
            for name in files:
                try:
                    info = os.lstat(os.path.join(parent, name))
                except OSError:
                    raise SecurityError(
                        "Extension contains an unreadable file") from None
                if not stat.S_ISREG(info.st_mode):
                    raise SecurityError(
                        "Extension contains a non-regular file")
                staged_bytes += info.st_size
                if staged_bytes > MAX_EXTRACTED:
                    raise SecurityError("Extension exceeds extraction limits")
        manifest_path = os.path.join(stage, "manifest.json")
        if not os.path.isfile(manifest_path):
            raise SecurityError("Extension manifest is missing")
        if os.path.getsize(manifest_path) > MAX_MANIFEST_BYTES:
            raise SecurityError("Extension manifest is too large")
        with open(manifest_path, encoding="utf-8") as stream:
            manifest = json.load(stream)
        if not isinstance(manifest, dict) or manifest.get("id") != ext_id:
            raise SecurityError("Manifest ID must match the extension ID")
        entry = manifest.get("entry_point", "plugin.py")
        if not isinstance(entry, str) or not entry.lower().endswith(".py"):
            raise SecurityError("Extension entry point must be a .py file")
        plugin = os.path.realpath(os.path.join(stage, entry))
        if "__pycache__" in entry.replace("\\", "/").split("/"):
            raise SecurityError("Entry point must not live in __pycache__")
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
        # The whole swap holds the manager's lifecycle lock so a
        # concurrent uninstall/enable cannot interleave with it.
        with manager.locked():
            if manager.uninstall_rev(ext_id) != uninstall_rev:
                # Uninstalled while this install was staging: the
                # uninstall was the later user action, so the swap
                # must not resurrect (and auto-enable) the extension.
                raise RuntimeError(
                    "Extension was uninstalled during install")
            if _is_link(os.path.join(root, ext_id)):
                # Target became a link after the pre-staging check;
                # never swap through it.
                raise SecurityError(
                    "Extension target cannot be a symbolic link")
            previous_enabled = manager.is_enabled(ext_id)
            previous_active = ext_id in manager.active_plugins
            had_previous = os.path.exists(target)
            manager.unload_extension(ext_id)
            backup = os.path.join(work, "previous")
            if had_previous:
                os.replace(target, backup)
            try:
                os.replace(stage, target)
                if had_previous and not previous_enabled and not previous_active:
                    # Updating a deliberately disabled extension must
                    # not turn it on.
                    manager.set_enabled(ext_id, False)
                elif not manager.enable_extension(ext_id):
                    raise RuntimeError("Extension setup failed")
            except Exception:
                manager.unload_extension(ext_id)
                if os.path.exists(target):
                    # Rename aside instead of deleting in place: a
                    # locked/read-only file in the failed install
                    # must not block restoring the previous one.
                    try:
                        os.replace(target, os.path.join(work, "failed"))
                    except OSError:
                        try:
                            remove_tree(target)
                        except Exception:
                            logger.warning(
                                "Failed extension folder could not be removed")
                if os.path.exists(backup) and not os.path.exists(target):
                    os.replace(backup, target)
                    manager.set_enabled(ext_id, previous_enabled)
                    if previous_active and not manager.load_extension(ext_id):
                        logger.warning(
                            "Extension '%s' restored but failed to reload",
                            ext_id.replace("\r", "_").replace("\n", "_"))
                elif not os.path.exists(backup):
                    manager.set_enabled(ext_id, False)
                raise
            # Verified install: any stale manual-copy quarantine
            # opt-in for this id must not linger.
            try:
                manager.clear_allow_unverified(ext_id)
            except Exception:
                logger.warning("Could not clear stale quarantine opt-in")
    return True, f"Extension '{ext_id}' installed successfully."


# Curated SecurityError texts that are safe to show the user. The install
# routes return these messages in the HTTP response, so they are mapped
# through this allowlist instead of passing exception text through: a
# SecurityError raised with anything else (a path, a URL, upstream detail)
# collapses to the generic fallback and never reaches the response.
_SAFE_SECURITY_MESSAGES = {
    'Cannot install the extension root or its parent': 'Cannot install the extension root or its parent',
    'Conflicting archive paths': 'Conflicting archive paths',
    'Duplicate archive path': 'Duplicate archive path',
    'Entry point must be a file inside the extension': 'Entry point must be a file inside the extension',
    'Entry point must not live in __pycache__': 'Entry point must not live in __pycache__',
    'Extension archive exceeds download limit': 'Extension archive exceeds download limit',
    'Extension archive exceeds extraction limits': 'Extension archive exceeds extraction limits',
    'Extension cannot contain symbolic links': 'Extension cannot contain symbolic links',
    'Extension contains a non-regular file': 'Extension contains a non-regular file',
    'Extension contains an unreadable file': 'Extension contains an unreadable file',
    'Extension entry point must be a .py file': 'Extension entry point must be a .py file',
    'Extension exceeds extraction limits': 'Extension exceeds extraction limits',
    'Extension manifest is missing': 'Extension manifest is missing',
    'Extension manifest is too large': 'Extension manifest is too large',
    'Extension target cannot be a symbolic link': 'Extension target cannot be a symbolic link',
    'Extension target escapes extension directory': 'Extension target escapes extension directory',
    'Invalid GitHub download URL': 'Invalid GitHub download URL',
    'Invalid extension ID': 'Invalid extension ID',
    'Local extension cannot contain symbolic links': 'Local extension cannot contain symbolic links',
    'Local extension contains a non-regular file': 'Local extension contains a non-regular file',
    'Local extension contains an unreadable file': 'Local extension contains an unreadable file',
    'Local path must be inside your home folder': 'Local path must be inside your home folder',
    'Manifest ID must match the extension ID': 'Manifest ID must match the extension ID',
    'Source must be an extension directory or ZIP': 'Source must be an extension directory or ZIP',
    'Too many GitHub redirects': 'Too many GitHub redirects',
    'Unsafe archive path': 'Unsafe archive path',
    'Use a GitHub owner/repository name': 'Use a GitHub owner/repository name',
    'Extension must come from its catalog repository': 'Extension must come from its catalog repository',
    'Repository is a catalog extension; use its catalog ID': 'Repository is a catalog extension; use its catalog ID',
}


def _safe_security_message(exc, fallback):
    return _SAFE_SECURITY_MESSAGES.get(str(exc), fallback)


def install_from_local_path(local_path: str, ext_id: str) -> tuple[bool, str]:
    # Arbitrary user-picked paths are the feature; validate shape, not location.
    if not isinstance(local_path, str) or not local_path or "\x00" in local_path:
        return False, "Invalid local path."
    local_path = os.path.realpath(os.path.abspath(local_path))
    # Local installs read a user-picked path, but only from places a
    # user would keep a download: home, the temp dir, or beside the
    # extensions root. Bare startswith is the containment barrier.
    roots = [os.path.realpath(os.path.expanduser("~")),
             os.path.realpath(tempfile.gettempdir()),
             os.path.dirname(os.path.realpath(EXTENSIONS_DIR))]
    if not any(local_path == root or local_path.startswith(root + os.sep)
               for root in roots):
        return False, "Local path must be inside your home folder."
    if not os.path.exists(local_path):
        return False, "Local path does not exist."
    try:
        return _install_source(local_path, ext_id)
    except SecurityError as exc:
        return False, _safe_security_message(
            exc, "Extension installation rejected.")
    except Exception as exc:
        logger.warning("Local extension installation failed (%s)", type(exc).__name__)
        return False, "Extension installation failed."


def _check_catalog_binding(repo: str, ext_id: str) -> None:
    """Bind catalog IDs to their catalog repositories (and vice versa).

    Without this, any repository could install over an official
    extension's ID (or claim the official repo under another ID) and
    inherit its enabled/trusted slot."""
    # Case-insensitive on the id too: "Rems-Watcher" is the same
    # folder as "rems-watcher" on Windows/macOS filesystems.
    for item in OFFICIAL_CATALOG:
        if ext_id.lower() == item["id"] and repo.lower() != item["repository"].lower():
            raise SecurityError(
                "Extension must come from its catalog repository")
        if repo.lower() == item["repository"].lower() and ext_id.lower() != item["id"]:
            raise SecurityError(
                "Repository is a catalog extension; use its catalog ID")


def install_from_github(repo: str, ext_id: str | None = None) -> tuple[bool, str]:
    try:
        if not isinstance(repo, str) or not repo:
            raise SecurityError("Use a GitHub owner/repository name")
        if not ext_id:
            # A catalog repository installs under its catalog id;
            # deriving from the repo name ("re-watch") would then be
            # rejected by the catalog binding below.
            ext_id = next(
                (item["id"] for item in OFFICIAL_CATALOG
                 if repo.lower() == item["repository"].lower()),
                repo.split("/")[-1].lower())
        ext_id = _clean_ext_id(ext_id)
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
        return False, _safe_security_message(
            exc, "Extension installation from GitHub rejected.")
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

    # Basic semantic comparison, zero-padded so "1.0" == "1.0.0"
    # instead of reporting a phantom update.
    def parse_v(v_str):
        # Leading dotted-numeric part only: "2.0rc1" is 2.0, and a
        # huge digit run must not hit int()'s conversion limit.
        match = re.match(r"v?(\d+(?:\.\d+)*)", str(v_str).strip())
        if not match:
            return [0]
        return [int(n[:18]) for n in match.group(1).split(".")]
    latest_parts = parse_v(latest_ver)
    current_parts = parse_v(current_ver)
    width = max(len(latest_parts), len(current_parts))
    latest_parts += [0] * (width - len(latest_parts))
    current_parts += [0] * (width - len(current_parts))
    has_update = latest_parts > current_parts

    return {
        "has_update": has_update,
        "installed_version": current_ver,
        "latest_version": latest_ver,
        "release_notes": release_info.get("body", "")
    }


class SecurityError(Exception):
    """Raised when an archive operation violates filesystem security bounds."""
