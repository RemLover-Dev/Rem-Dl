"""Hydrus/Grabber-inspired library features (ideas only, own code).

Tag siblings/parents, system: search predicates, filename templates,
per-source import tag filters, and backup payload shaping. Storage is
one JSON file beside the other app state; every function is pure or
explicitly path-scoped so it unit-tests without the app.
"""
import json
import os
import re
import threading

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
        with open(_state["path"], encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            for key in _DEFAULT:
                if isinstance(loaded.get(key), dict):
                    data[key] = _sanitize(loaded[key])
    except Exception:
        pass
    _state["data"] = data
    return data


def _save():
    path = _state["path"]
    if not path:
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(_state["data"], fh)
    os.replace(tmp, path)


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
    return str(tag or "").strip().lower().replace("_", " ")


def get_relations():
    with _lock:
        data = _load()
        return {"siblings": dict(data["siblings"]),
                "parents": dict(data["parents"]),
                "source_filters": dict(data["source_filters"])}


def set_relation(kind, tag, values):
    """kind: siblings|parents. values: list of tags."""
    if kind not in ("siblings", "parents"):
        return False
    tag = _norm(tag)
    if not tag:
        return False
    vals = sorted({_norm(v) for v in values if _norm(v) and _norm(v) != tag})
    with _lock:
        data = _load()
        if vals:
            data[kind][tag] = vals
        else:
            data[kind].pop(tag, None)
        _save()
    return True


def expand_term(tag):
    """Tag plus its siblings and (transitively) parents."""
    with _lock:
        data = _load()
        siblings = data["siblings"]
        parents = data["parents"]
    seen, stack = set(), [_norm(tag)]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack += siblings.get(cur, [])
        stack += parents.get(cur, [])
    return seen


def set_source_filter(source, whitelist, blacklist):
    with _lock:
        data = _load()
        data["source_filters"][str(source)] = {
            "whitelist": sorted({_norm(t) for t in whitelist if _norm(t)}),
            "blacklist": sorted({_norm(t) for t in blacklist if _norm(t)}),
        }
        _save()
    return True


def filter_import_tags(source, tags):
    """Apply per-source whitelist/blacklist to a tag dict/list."""
    with _lock:
        spec = _load()["source_filters"].get(str(source)) or {}
    white, black = set(spec.get("whitelist") or []), set(spec.get("blacklist") or [])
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
                else float(raw) if raw.isdigit() and len(raw) <= 18 \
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


def apply_system_predicates(images, preds, dup_paths=(), rating_of=None):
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
                hit = bool(img.get("favourite"))
            elif kind == "rating":
                hit = (rating_of(img) if rating_of else
                       str(img.get("rating") or "").lower()) == val
            elif kind == "filesize":
                try:
                    hit = _cmp(os.path.getsize(img.get("filepath") or ""),
                               op, val)
                except OSError:
                    hit = False
            else:  # width / height stored on the row when known
                actual = img.get(kind)
                hit = actual is not None and _cmp(float(actual), op, val)
            if hit == neg:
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
    name = _TEMPLATE_TOKEN.sub(sub, str(template or ""))
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:200]


def backup_payload(ui_config, favourites, watchers_list):
    return {"version": 1, "ui_config": ui_config or {},
            "favourites": favourites or [],
            "watchers": watchers_list or [],
            "relations": get_relations()}
