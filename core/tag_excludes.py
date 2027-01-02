"""Per-site permanent tag excludes applied to every download search.

Stored as one JSON map (site -> [tag]) and applied to every download search
on that site, so it keeps excluding them until removed here. Most sites get
``-tag`` tokens appended to the query; sites whose tags contain spaces pass
the exclusions to the worker separately.
"""
import os
import re
import threading
import unicodedata

from core.database import DATABASE_DIR, DatabaseManager

EXCLUDES_FILE = os.path.join(DATABASE_DIR, "tag_excludes.json")
_LOCK = threading.RLock()

SITES = ("anime_dl", "dan", "eshuushuu", "gelbooru", "gsbooru", "kona",
         "nekosapi", "nekosia", "rule34", "safe", "sankaku", "yande", "zero")

# Tags that contain spaces stay one token; zerochan also keeps its case.
_SPACE_TAGS = {"anime_dl", "eshuushuu", "nekosapi", "zero"}
# These sites separate tags with commas instead of spaces.
_COMMA_SITES = {"nekosapi", "zero"}

# Danbooru's free tier caps a search at 3 tags (rating excluded); reserving
# one slot for the user's own tag leaves at most 2 permanent exclusions.
MAX_PER_SITE = {"dan": 2}
DEFAULT_MAX = 20
MAX_TAG_LEN = 200


def _site(site):
    return site.strip().lower() if isinstance(site, str) else ""


def _cap(site):
    return MAX_PER_SITE.get(site, DEFAULT_MAX)


def _bad_char(site, raw):
    """First query-syntax character in a would-be plain tag, or ''."""
    # comma injects a positive term on comma sites; * ~ are wildcard/OR
    # syntax everywhere; colon is metatag syntax (rating:safe) and a
    # leading/unbalanced paren is grouping — but a balanced qualifier
    # like hatsune_miku_(vocaloid) is an ordinary tag
    bad = ",*~" if site in _SPACE_TAGS else ",*~:"
    hit = next((c for c in raw if c in bad), "")
    if hit:
        return hit
    if site not in _SPACE_TAGS and (
            raw.startswith("(") or raw.count("(") != raw.count(")")):
        return "("
    return ""


def _clean_one(site, tag):
    """One tag -> (cleaned, bad_char|'len'|''); cleaned '' means invalid."""
    raw = unicodedata.normalize("NFC", tag.strip())
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in raw):
        return "", "control"
    # '--guro'/'---guro' are negations with extra dashes; a single
    # leading dash is the negation marker ('-guro' saved as 'guro')
    raw = raw.lstrip("-") if raw.startswith("--") else raw.removeprefix("-")
    bad = _bad_char(site, raw)
    if bad:
        return "", bad
    if len(raw) > MAX_TAG_LEN:
        return "", "len"
    if site == "zero":
        cleaned = " ".join(raw.split())
    elif site in _SPACE_TAGS:
        cleaned = " ".join(raw.lower().split())
    else:
        cleaned = "_".join(p for p in re.split(r"[\s_]+", raw.lower()) if p)
    if not cleaned or not any(c.isalnum() for c in cleaned):
        return "", ""
    return cleaned, ""


def _clean(site, tags, limit=None):
    # a bare string is ONE tag, never char-split; non-list/non-str
    # values from a corrupt file are ignored instead of crashing search
    if isinstance(tags, str):
        tags = [tags]
    elif not isinstance(tags, (list, tuple)):
        tags = []
    out, seen = [], set()
    for tag in tags:
        if not isinstance(tag, str):
            continue
        cleaned, _bad = _clean_one(site, tag)
        # zero keeps display case but matches case-insensitively
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            out.append(cleaned)
            if limit is not None and len(out) >= limit:
                break
    return out


def _load():
    with _LOCK:
        raw = DatabaseManager.load_json(EXCLUDES_FILE)
        return raw if isinstance(raw, dict) else {}


def get(site):
    site = _site(site)
    return _clean(site, _load().get(site, []), limit=_cap(site))


def all_tags():
    raw = _load()
    return {site: _clean(site, raw.get(site, []), limit=_cap(site))
            for site in SITES}


def save(site, tags):
    site = _site(site)
    if site not in SITES:
        return None, f"unknown site '{site}'"
    # anything but a list of strings is a caller bug — never let it
    # silently clear the stored excludes
    if not isinstance(tags, (list, tuple)) or not all(
            isinstance(t, str) for t in tags):
        return None, "tags must be a list of strings"
    for t in tags:
        cleaned, bad = _clean_one(site, t)
        if bad == "len":
            return None, f"excluded tags are at most {MAX_TAG_LEN} characters"
        if bad:
            return None, f"excluded tags cannot contain '{bad}'"
        if not cleaned:
            return None, f"invalid excluded tag '{t.strip()}'"
    cap = _cap(site)
    tags = _clean(site, tags, limit=cap + 1)
    if len(tags) > cap:
        return None, f"{site} allows at most {cap} excluded tags"
    with _LOCK:
        raw = _load()
        raw[site] = tags
        DatabaseManager.save_json(EXCLUDES_FILE, raw)
    return tags, ""


def apply(site, tag):
    """Append this site's permanent excludes to a download's search tag."""
    site = _site(site)
    tag = tag.strip() if isinstance(tag, str) else ""
    if site not in SITES:
        return tag
    sep = "," if site in _COMMA_SITES else " "
    parts = [q for p in tag.split(sep) if (q := p.strip())] if tag else []
    excludes = get(site)
    if site in _SPACE_TAGS and sep == " ":
        # space-containing tags have no delimiter to split on; match the
        # negated tag at a token boundary so '-solomon' != '-solo'
        already = {t.lower() for t in excludes if re.search(
            r"(?:^|\s)-" + re.escape(t.lower()) + r"(?=$|[\s,])",
            tag.lower())}
    else:
        already = {p[1:].lower() for p in parts
                   if p.startswith("-") and not p.startswith("--")}
    extra = [t for t in excludes if t.lower() not in already]
    if site == "dan":
        # free tier: 3 tags total, rating metatags don't count
        used = sum(1 for p in parts if not p.lower().startswith("rating:"))
        extra = extra[:max(0, 3 - used)]
    if not extra:
        return tag
    return sep.join(parts + ["-" + t for t in extra])


def _key(site, tag):
    cleaned = _clean(site, [tag])
    return cleaned[0].lower() if cleaned else ""


def strip(site, tag):
    """Remove permanently excluded positive tags from a queued search."""
    site = _site(site)
    tag = tag.strip() if isinstance(tag, str) else ""
    if site not in SITES or not tag:
        return tag
    excluded = {t.lower() for t in get(site)}
    if not excluded:
        return tag
    if site in _COMMA_SITES:
        parts = [p.strip() for p in tag.split(",") if p.strip()]
        kept = [p for p in parts
                if p.startswith("-") or _key(site, p) not in excluded]
        return ",".join(kept) if len(kept) != len(parts) else tag
    if site in _SPACE_TAGS:
        # shortcut: space-containing tags have no delimiter, so only an exact
        # match is safe; upgrade when the payload keeps tag boundaries
        if not tag.startswith("-") and _key(site, tag) in excluded:
            return ""
        return tag
    parts = tag.split()
    kept = [p for p in parts
            if p.startswith("-") or _key(site, p) not in excluded]
    if len(kept) == len(parts):
        return tag  # nothing excluded — leave the query byte-identical
    return " ".join(p for p in kept if p != "-")
