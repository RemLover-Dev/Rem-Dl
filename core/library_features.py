"""Hydrus/Grabber-inspired library features (ideas only, own code).

Tag siblings/parents, system: search predicates, filename templates,
per-source import tag filters, and backup payload shaping. Storage is
one JSON file beside the other app state; every function is pure or
explicitly path-scoped so it unit-tests without the app.
"""
import json
import os
import re
import copy
import threading

from core.atomic_io import write_json

_lock = threading.Lock()
_state = {"path": None, "data": None}
_DEFAULT = {"siblings": {}, "parents": {}, "source_filters": {}}


def configure(path):
    with _lock:
        _state["path"] = path
        _state["data"] = None


def _load():
    if _state["data"] is not None:
        return _state["data"]
    # Deep-fresh defaults: dict(_DEFAULT) shared the nested dicts,
    # so relations written under one configure() bled into the next
    # file/process state (Rem cycles 74r-76r).
    data = {key: {} for key in _DEFAULT}
    try:
        with open(_state["path"], encoding="utf-8-sig") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            for key in _DEFAULT:
                if isinstance(loaded.get(key), dict):
                    data[key] = _sanitize(loaded[key])
    except Exception:
        # Preserve a corrupt-but-recoverable file instead of letting
        # the next save silently overwrite it.
        try:
            if _state["path"] and os.path.exists(_state["path"]):
                os.replace(_state["path"], _state["path"] + ".corrupt")
        except OSError:
            pass
    _state["data"] = data
    return data


def _save(data):
    """Persist `data` durably before it becomes the live state.

    write_json stages to a unique temp file, fsyncs it, renames, and
    fsyncs the directory — the old fixed ``path + ".tmp"`` with no fsync
    could tear on crash and collided with any other writer staging the
    same name. Callers swap _state["data"] only after this returns, so
    a failed write never leaves memory ahead of disk.
    """
    path = _state["path"]
    if not path:
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    write_json(path, data, backup=False)


def _sanitize(mapping):
    """Loaded JSON -> {str: [str]} / filter specs; malformed values
    (a bare string iterated per-character in expand/filter) drop."""
    out = {}
    for key, val in mapping.items():
        if isinstance(val, dict):  # source filter spec
            out[str(key)] = {
                part: sorted({_norm(t) for t in val.get(part) or []
                              if isinstance(t, str) and _norm(t)})
                if isinstance(val.get(part), list) else []
                for part in ("whitelist", "blacklist")}
        elif isinstance(val, list):
            vals = sorted({_norm(t) for t in val
                           if isinstance(t, str) and _norm(t)})
            if vals and _norm(key):
                out[_norm(key)] = vals
    return out


def _norm(tag):
    return " ".join(str(tag or "").lower().replace("_", " ").split())


def get_relations():
    with _lock:
        data = _load()
        return copy.deepcopy(data)


def _tag_list(values):
    if not isinstance(values, (list, tuple)) or \
            not all(isinstance(v, str) for v in values):
        return None
    return sorted({_norm(v) for v in values if _norm(v)})


def set_relation(kind, tag, values):
    """kind: siblings|parents. values: list of tags."""
    if kind not in ("siblings", "parents"):
        return False
    checked = _tag_list(values)
    if checked is None:
        return False
    values = checked
    tag = _norm(tag)
    if not tag:
        return False
    vals = [v for v in values if v != tag]
    with _lock:
        data = copy.deepcopy(_load())
        if vals:
            data[kind][tag] = vals
        else:
            data[kind].pop(tag, None)
        _save(data)
        _state["data"] = data
    return True


def expand_term(tag):
    """Tags T such that an image tagged T matches query `tag`.

    Hydrus semantics: siblings are undirected aliases; parents are
    implications (child -> parent), so searching a parent must find
    child-tagged images — walk parent edges in reverse, closing
    over siblings at each step. (The old upward walk inverted this.)
    """
    with _lock:
        data = _load()
        siblings = {k: list(v) for k, v in data["siblings"].items()}
        parents = {k: list(v) for k, v in data["parents"].items()}
    sib = {}
    for a, bs in siblings.items():
        for b in bs:
            sib.setdefault(a, set()).add(b)
            sib.setdefault(b, set()).add(a)
    children = {}
    for child, ps in parents.items():
        for par in ps:
            children.setdefault(par, set()).add(child)
    seen, stack = set(), [_norm(tag)]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack += sib.get(cur, ())
        stack += children.get(cur, ())
    return seen

def set_source_filter(source, whitelist, blacklist):
    if not str(source or "").strip():
        return False
    white, black = _tag_list(whitelist), _tag_list(blacklist)
    if white is None or black is None:
        return False
    with _lock:
        data = copy.deepcopy(_load())
        data["source_filters"][str(source).strip().lower()] = {
            "whitelist": white, "blacklist": black}
        _save(data)
        _state["data"] = data
    return True


def filter_import_tags(source, tags):
    """Apply per-source whitelist/blacklist to a tag dict/list."""
    with _lock:
        spec = _load()["source_filters"].get(str(source).strip().lower()) or {}
        # copy under the lock: the live lists must not escape it
        white = set(spec.get("whitelist") or [])
        black = set(spec.get("blacklist") or [])
    if tags is None or isinstance(tags, str):
        tags = [tags] if isinstance(tags, str) else []
    if isinstance(tags, dict):
        out = {}
        for bucket, vals in tags.items():
            if isinstance(vals, str):
                vals = [vals]
            kept = [t for t in vals
                    if _norm(t) not in black
                    and (not white or _norm(t) in white)]
            if kept:
                out[bucket] = kept
        return out
    return [t for t in tags if _norm(t) not in black
            and (not white or _norm(t) in white)]


_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(b|kb|mb|gb)?$", re.I)


def _parse_size(text):
    text = str(text).strip()
    if len(text) > 32:  # a size literal is short; cap before the regex
        return None
    m = _SIZE_RE.match(text)
    if not m:
        return None
    mult = {"b": 1, "kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3}
    return float(m.group(1)) * mult[(m.group(2) or "b").lower()]


def _parse_comparison(expr):
    """(key, op, raw_value) for filesize/width/height comparisons."""
    for key in ("filesize", "width", "height"):
        if not expr.startswith(key):
            continue
        tail = expr[len(key):].strip()
        for op in (">=", "<=", ">", "<", "="):
            if tail.startswith(op):
                raw = tail[len(op):].strip()
                return (key, op, raw) if raw else None
        return None
    return None


def parse_system_terms(search):
    """Extract system: predicates; returns (predicates, remainder).

    Supported: system:duplicate, system:filesize>2mb (also <, =),
    system:width>1920, system:height<800, system:rating=explicit,
    system:favourite. Negation with a leading '-'.
    """
    preds, rest = [], []
    for part in str(search or "").split(","):
        p = part.strip()
        neg = p.startswith("-")
        body = p[1:].strip() if neg else p
        if not body.lower().startswith("system:"):
            if p:
                rest.append(p)
            continue
        expr = body[7:].strip().lower()
        # Hand-parsed, no regex: the old ^(filesize|width|height)\s*
        # (op)\s*(.+)$ backtracked polynomially on "width>" followed
        # by a long run of spaces (the \s* and .+ overlap).
        parsed = _parse_comparison(expr)
        if parsed is not None:
            key, op, raw = parsed
            val = _parse_size(raw) if key == "filesize" \
                else float(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 18 \
                else None
            if val is not None:
                preds.append((key, op, val, neg))
                continue
        if expr.startswith("rating"):
            tail = expr[len("rating"):].strip()
            if tail.startswith("="):
                rating = tail[1:].strip()
                if rating and all(c.isalnum() or c == "_"
                                  for c in rating):
                    preds.append(("rating", "=", rating, neg))
                    continue
        if expr in ("duplicate", "favourite", "favorite"):
            preds.append((expr, "=", True, neg))
            continue
        if p:
            rest.append(p)
    return preds, ", ".join(rest)


def _cmp(actual, op, val):
    return {">": actual > val, "<": actual < val, "=": actual == val,
            ">=": actual >= val, "<=": actual <= val}[op]


def apply_system_predicates(images, preds, dup_paths=(), rating_of=None,
                            resolve=None):
    if not preds:
        return images
    dup = set(dup_paths)
    out = []
    for img in images:
        ok = True
        for kind, op, val, neg in preds:
            if kind == "duplicate":
                hit = img.get("filepath") in dup
            elif kind in ("favourite", "favorite"):
                fav = img.get("favourite", img.get("favorite"))
                hit = fav is True or fav == 1 or \
                    (isinstance(fav, str) and fav.lower() == "true")
            elif kind == "rating":
                rating = rating_of(img) if rating_of else img.get("rating")
                rating = str(rating or "").lower()
                hit = (rating == val) if rating else None
            elif kind == "filesize":
                path = img.get("filepath") or ""
                if resolve is not None:
                    path = resolve(path)
                try:
                    hit = _cmp(os.path.getsize(path), op, val)
                except OSError:
                    hit = None
            else:  # width / height stored on the row when known
                try:
                    actual = float(img.get(kind))
                except (TypeError, ValueError):
                    actual = 0
                hit = _cmp(actual, op, val) if actual > 0 else None
            if hit is None or hit == neg:
                ok = False
                break
        if ok:
            out.append(img)
    return out


_TEMPLATE_TOKEN = re.compile(r"%(\w+)%")
_TEMPLATE_OK = {"artist", "copyright", "character", "md5", "ext",
                "site", "id", "rating", "filename"}


def render_filename(template, fields):
    """Grabber-style %token% filename; unknown tokens drop out,
    path separators in values are neutralised."""
    def sub(m):
        key = m.group(1).lower()
        if key not in _TEMPLATE_OK:
            return ""
        val = str(fields.get(key) or "")
        return re.sub(r'[\\/:*?"<>|]', "_", val).strip()
    name = _TEMPLATE_TOKEN.sub(sub, str(template or "")[:500])
    name = re.sub(r"[\x00-\x1f\x7f]", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or \
            re.match(r"(?i)(COM|LPT)[1-9]$", name):
        name += "_"
    return name[:200]


def backup_payload(ui_config, favourites, watchers_list):
    return {"version": 1, "ui_config": ui_config or {},
            "favourites": favourites or [],
            "watchers": watchers_list or [],
            "relations": get_relations()}
