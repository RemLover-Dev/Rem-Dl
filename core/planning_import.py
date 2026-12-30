"""Bulk-import normalizer for the Download Planning List.

Parses free-form pasted text (Telegram exports, chat logs) into preview
rows. Nothing here writes anything — the import route stores only the
rows the user confirms in the preview.

Site names were chosen so most aliases are the site name with some
letters missing (dan -> danbooru, kona -> Konachan, gel -> Gelbooru,
yande -> yande.re). Exact aliases match first; anything else falls back
to prefix matching against every known name, and prefix collisions are
reported as candidates instead of silently picking one.
"""
import re
import unicodedata
from collections import Counter

# canonical -> aliases (lowercase). Canonicals themselves always count
# as exact names, so "anime_dl" typed as an id resolves directly.
SITE_ALIASES = {
    "dan": ["danbooru", "dan"],
    "gelbooru": ["gelbooru", "gel"],
    "gsbooru": ["gsbooru", "gs"],
    "kona": ["konachan", "kona"],
    "yande": ["yande.re", "yandere", "yande"],
    "safe": ["safebooru", "safe"],
    "sankaku": ["sankaku", "sanka"],
    "rule34": ["rule34", "r34"],
    "zero": ["zerochan", "zero"],
    "anime_dl": ["anime-pictures", "animepictures", "anime", "anime_dl"],
    "pixiv": ["pixiv", "pix"],
    "eshuushuu": ["e-shuushuu", "eshuushuu", "shuushuu", "esh"],
    "nekosapi": ["nekosapi"],
    "nekosia": ["nekosia"],
    "neko": ["nekos.best", "nekobest", "neko"],
    "nekos_life": ["nekos.life", "nekoslife"],
    "x": ["twitter", "x"],
}

SITE_ORDER = sorted(SITE_ALIASES)  # alphabetical — dropdowns list it as-is

DEFAULT_SITE = "gelbooru"

# rating metatag hosts — a pasted "rating:x" token promotes into the
# entry's rating only for these; everywhere else it is an ordinary tag
ALLOWED_RATINGS = {
    "dan": set("gseq"), "gelbooru": set("gseq"),
    "gsbooru": set("gsq"),
    "kona": set("sqe"), "yande": set("sqe"), "sankaku": set("sqe"),
}
RATING_SITES = set(ALLOWED_RATINGS)

_TOKEN_TRIM = ";:.,!?*\"'`()[]{}"
_TIME_LEAD = re.compile(
    r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?[,]?\s+\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\]?"
    r"|\[?\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm)?\]?"
    r"|\d{4}-\d{2}-\d{2}[ T]\d{1,2}:\d{2}(?::\d{2})?"
    r"|\[\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}(?::\d{2})?\]"
    r"|\[?\d{1,2}:\d{2}(?::\d{2})?\]?"
    r"|\d{1,2}:\d{2}\s*(?:am|pm)"
    r")\s*(?:utc|gmt)?(?:[+-]\d{1,2}(?::\d{2})?)?\s*", re.IGNORECASE)
# a plain "-" is NOT a bullet — it introduces exclusion tags (-video etc.)
_BULLET_LEAD = re.compile(r"^(?:[\u2013\u2014\u2022*\u25aa>\u00bb]+\s+)+")
_KICKER = re.compile(r"^([^\W\d_][\w .\-]{0,31}?):\s+(\S.*)$", re.UNICODE)
_SYMBOL_TOKEN = re.compile(r"^[\W_]+$", re.UNICODE)
_URL = re.compile(r"^https?://", re.IGNORECASE)
_DOMAIN = re.compile(
    r"^[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|re|life|best|app|co|jp|io|me|ru|xxx|to|id)\b.*$",
    re.IGNORECASE)
_RATING_TOKEN = re.compile(r"^rating:([gsqe])$", re.IGNORECASE)
_PURE_DIGITS = re.compile(r"^#?\d{4,10}$")


def normalize_site_term(term):
    """Lowercase + strip outer punctuation so 'Dan:' / '[gelbooru]' / 'kona.' resolve."""
    return str(term or "").strip().lower().strip(_TOKEN_TRIM).strip()


def resolve_site(term):
    """One token -> (site|None, candidates|None)."""
    term = normalize_site_term(term)
    if not term:
        return (None, None)
    exact = [c for c in SITE_ORDER if term == c or term in SITE_ALIASES[c]]
    if exact:
        return (exact[0], None)
    hits = [c for c in SITE_ORDER
            if any(name.startswith(term) for name in [c] + SITE_ALIASES[c])]
    if len(term) == 1:
        # too short to guess a site ('a' -> anime_dl), but an ambiguous
        # short prefix still surfaces its candidates
        return (None, hits) if len(hits) > 1 else (None, None)
    if len(hits) == 1:
        return (hits[0], None)
    return (None, hits or None)  # SITE_ORDER is sorted


def _clean_line(raw):
    """Strip chat noise: bullets, leading timestamps, sender kickers."""
    line = raw.strip()
    if not line:
        return ""
    line = _BULLET_LEAD.sub("", line).strip()
    line = _TIME_LEAD.sub("", line, count=1).strip()
    # "(rem dan)" / "[ahoge blue_hair]" — whole-line bracket peel
    opener = line[0] if len(line) > 1 else ""
    closers = {"(": ")", "[": "]", "{": "}"}
    if opener in closers and line[-1] == closers[opener]:
        line = line[1:-1].strip()
    tokens = line.split()
    if len(tokens) == 1 and tokens[0].endswith(":"):
        # bare sender-name line ('Hanekawa:') — pure Telegram noise unless it
        # resolves to a site label ('Dan:')
        name = tokens[0].rstrip(": \"'")
        if name.isalpha():
            site, cand = resolve_site(name)
            if site is None and not cand:
                return ""
    if len(tokens) >= 2:
        kick = _KICKER.match(line)
        if kick:
            site, cand = resolve_site(kick.group(1))
            # a site kicker ("Dan: rem blue_hair") stays for the site-first
            # rule; only a chat sender name is real noise
            if site is None and not cand and kick.group(1)[0].isupper():
                remainder = kick.group(2).strip()
                if remainder:
                    return remainder
                return ""  # '[10:34] Hanekawa: ' — sender line with no message
    return line


def _classify(tokens, ctx_site):
    """Tokens -> (sites, tags, rating, note, warnings, had_rating).

    Lines may be 'site tags', 'tags site', all-site (label line → sites
    with no tags), or plain tags under the site context already known."""
    r = [(t, resolve_site(t)[0]) for t in tokens]
    sites, body = [], tokens
    lead = 0
    while lead < len(r) and r[lead][1]:
        lead += 1
    trail = 0
    while trail < len(r) and r[-1 - trail][1]:
        trail += 1
    # a lone site at both ends ('dan rem gel') keeps the old trailing
    # reading; a run of 2+ at either end wins over a lone opposite end
    if 0 < lead < len(r) and (lead >= 2 or trail == 0):
        sites, body = [x[1] for x in r[:lead]], tokens[lead:]
    elif 0 < trail < len(r):
        sites, body = [x[1] for x in r[len(r) - trail:]], tokens[:len(r) - trail]
    elif all(s for _, s in r):
        sites, body = [s for _, s in r], []
    tags, rating, note, warns = [], "", "", []
    if len(sites) > 1 and body:
        warns.append("multiple site labels on one line — using the last one")
    dash = False
    had_rating = False
    for t in body:
        if _URL.match(t) or _DOMAIN.match(t):
            # source links are useful as a note, not as a tag
            note = (note + " " + t).strip()
            continue
        st = t.strip('"`').lstrip(",;").rstrip(",;.")
        if not st:
            continue
        if st == "-":
            # leading bare dash = Telegram exclusion marker: attaches to
            # the tokens after it ('- video' -> tags '-video')
            dash = True
            warns.append("treated the stray dash as an exclusion marker")
            continue
        if dash and not _SYMBOL_TOKEN.match(st):
            st = "-" + st  # sticky: every remaining token becomes excluded
        elif _SYMBOL_TOKEN.match(st):
            continue  # >>, ---, ... — transient formatting noise
        elif st.startswith("-") and len(st) > 1:
            warns.append(f"exclusion '{st}' — kept as a '-' tag token")
        site, _cand = resolve_site(st)
        if site and not sites and not tags:
            # a second site name on the line ('gel dan rem') is noise
            warns.append(f"token '{st}' looks like a site name but the site placement is unclear")
        rt = _RATING_TOKEN.match(st.lower())
        host = sites[-1] if sites else ctx_site  # row lands on the last label
        if rt and host in RATING_SITES:
            had_rating = True
            code = rt.group(1).lower()
            if code not in ALLOWED_RATINGS[host]:
                # Never silently drop a rating the user typed: with no
                # rating filter the search broadens to every rating.
                # Keep the token as an ordinary tag so it still
                # restricts the query, and say so.
                warns.append(f"rating '{code}' is not supported by {host}"
                             " — kept as a tag")
                tags.append(f"rating:{code}")
            elif not rating:
                rating = f"rating:{code}"
            continue
        if _PURE_DIGITS.match(st):
            if host == "pixiv":
                tags.append(f"artworks:{st.lstrip('#')}")
                continue
            warns.append(f"bare number '{st.lstrip('#')}' is only auto-detected for Pixiv feeds")
        tags.append(st)
    return sites, tags, rating, note, warns, had_rating


def _row(source, site, tags, rating, note, warnings, existing_keys, seen):
    tags_str = " ".join(tags)
    key = (site, tags_str.lower(), rating)
    row = {
        "source": source, "site": site, "tags": tags_str, "rating": rating,
        "note": note, "warnings": list(warnings),
        "duplicate": seen[key] > 0, "exists": (site, tags_str.lower()) in existing_keys,
        "candidates": None,
    }
    seen[key] += 1
    return row


def normalize_bulk_text(text, existing=None):
    """Parse pasted text into preview rows (see module docstring).

    One tag line = one entry. A tag line with no site yet stays pending
    until the next site label ('taya_oco' then 'dan'); further site-less
    tag lines merge into the same pending entry; anything still pending
    at the end defaults to Gelbooru with a warning — nothing is silently
    discarded.
    """
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    # BOM/ZWSP/bidi marks break site labels; other Cf (ZWNJ in Persian
    # text) and whitespace breaks (\f \v \r) are meaningful — keep them
    text = "".join(c for c in text
                   if c not in "\ufeff\u200b\u200e\u200f"
                   and (c in "\n\t\f\v\r"
                        or unicodedata.category(c) not in ("Cc", "Cs")))
    if not isinstance(existing, (list, tuple)):
        existing = []
    existing_keys = {
        (p["site"].strip().lower() if isinstance(p.get("site"), str) else "",
         p["tags"].strip().lower() if isinstance(p.get("tags"), str) else "")
        for p in existing if isinstance(p, dict)
    }
    seen = Counter()
    rows: list[dict] = []
    current_site = None
    current_rating = ""  # a rating token carried by a label line ('Dan: rating:s')
    rating_site = None  # the site that label applies to
    # kept-as-tag rating tokens from a label line ('Kona: rating:g', where
    # g is unsupported): they ride onto the next tag row of that site
    # instead of becoming a standalone rating-only entry
    label_tags: list[str] = []
    label_tags_site = None
    label_extra = {"warnings": [], "note": ""}  # label-line warns/notes ride on the next row

    def apply_extra(warnings, note):
        base = list(label_extra["warnings"]) + list(warnings)
        merged = (label_extra["note"] + " " + note).strip()
        label_extra["warnings"].clear()
        label_extra["note"] = ""
        return base, merged

    pending = None  # {"tags": [...], "sources": [..], "rating", "note", "warnings"}
    deferred = []  # candidate rows seen while a pending entry was open

    def flush(default_site=True):
        nonlocal pending
        if pending is None:
            rows.extend(deferred)
            deferred.clear()
            return
        site = pending["site"] or DEFAULT_SITE
        # the site arrived after the tags: rating/pixiv tokens that were
        # plain tags under no context get their site meaning now
        if site in RATING_SITES:
            kept = []
            for t in pending["tags"]:
                rt = _RATING_TOKEN.match(t.lower())
                if not rt:
                    kept.append(t)
                elif not pending["rating"] and \
                        rt.group(1).lower() in ALLOWED_RATINGS[site]:
                    pending["rating"] = f"rating:{rt.group(1).lower()}"
                elif rt.group(1).lower() not in ALLOWED_RATINGS[site]:
                    # unsupported here: keep as a tag, never broaden
                    kept.append(t)
                    pending["warnings"].append(
                        f"rating '{rt.group(1).lower()}' is not supported"
                        f" by {site} — kept as a tag")
                else:
                    pending["warnings"].append(
                        f"rating token dropped with the tags ('{t.lower()}')")
            pending["tags"] = kept
        if site == "pixiv":
            pending["tags"] = [
                f"artworks:{t.lstrip('#')}" if _PURE_DIGITS.match(t) else t
                for t in pending["tags"]]
            pending["warnings"] = [w for w in pending["warnings"]
                                   if "bare number" not in w]
        base, note = apply_extra(pending["warnings"], pending["note"])
        if default_site and not pending["site"]:
            base.append(f"no site label found — defaulted to {DEFAULT_SITE}")
        rows.append(_row("\n".join(pending["sources"]), site,
                         pending["tags"], pending["rating"], note,
                         base, existing_keys, seen))
        pending = None
        rows.extend(deferred)
        deferred.clear()

    for raw in text.splitlines():
        line = _clean_line(raw)
        if not line:
            continue
        tokens = line.split()
        if not any(resolve_site(t)[0] for t in tokens):
            # ambiguous site prefix, alone or beside tags ('ne rem') —
            # surface the candidates instead of guessing/defaulting
            cand, rest = None, []
            for idx in (0, -1):
                _site, cand = resolve_site(tokens[idx])
                if cand:
                    rest = tokens[1:] if idx == 0 else tokens[:-1]
                    break
            if cand:
                _s, ctags, crating, cnote, cwarns, _h = _classify(rest, None)
                row = _row(line, None, ctags, crating, cnote,
                           [f"'{normalize_site_term(tokens[idx])}' matches several sites — pick one below"]
                           + cwarns, existing_keys, seen)
                row["candidates"] = cand
                (deferred if pending is not None else rows).append(row)
                continue
        sites, tags, rating, note, warns, had_rating = _classify(tokens, current_site)
        host = sites[-1] if sites else current_site
        if tags and not rating and not had_rating and current_rating and rating_site == host:
            # the rating label ('Dan: rating:s') only applies to tag lines of
            # its own site, and only when the code is allowed there
            code = current_rating.split(":", 1)[-1]
            if host in ALLOWED_RATINGS and code in ALLOWED_RATINGS[host]:
                rating = current_rating

        def _kept_rating_only(tag_list, site):
            # every tag is a rating token the site does not support, so
            # _classify kept it as a tag ('rating:g' on kona)
            return bool(tag_list) and site in RATING_SITES and all(
                (m := _RATING_TOKEN.match(t.lower())) is not None
                and m.group(1).lower() not in ALLOWED_RATINGS[site]
                for t in tag_list)

        if sites and _kept_rating_only(tags, sites[-1]):
            # a label line carrying only kept rating tokens behaves as a
            # label: the tokens carry onto the next tag row (or merge
            # into the pending entry this label claims), never a
            # standalone importable rating-only entry
            if pending is not None:
                pending["site"] = sites[-1]
                pending["tags"].extend(
                    t for t in tags if t not in pending["tags"])
                if rating and not pending["rating"]:
                    pending["rating"] = rating
                pending["note"] = (pending["note"] + " " + note).strip()
                # flush() re-derives the kept-as-tag warning for the
                # merged token; do not report it twice
                pending["warnings"].extend(
                    w for w in warns if "kept as a tag" not in w)
                flush(default_site=False)
            else:
                if label_tags_site != sites[-1]:
                    label_tags = []
                label_tags.extend(t for t in tags if t not in label_tags)
                label_tags_site = sites[-1]
                label_extra["warnings"].extend(warns)
                label_extra["note"] = (label_extra["note"] + " " + note).strip()
            current_site = sites[-1]
            current_rating = rating
            rating_site = sites[-1]
            continue

        if not tags:
            if not sites:
                if note or warns or rating:
                    skim = warns or []
                    if rating:
                        skim.append(f"rating token dropped with the tags ('{rating}')")
                    rows.append({
                        "source": line, "site": None, "tags": "", "rating": "",
                        "note": note,
                        "warnings": skim or ["could not confidently parse this line"],
                        "duplicate": False, "exists": False, "candidates": None,
                    })
                continue
            # label line: the label closes a pending entry AND becomes the
            # context for whatever follows; a rating token on the label
            # ('Dan: rating:s') is the default rating for those entries
            if pending is not None and _kept_rating_only(
                    pending["tags"], sites[-1]) and not pending["rating"]:
                # pending entry is only kept rating tokens ('rating:g'
                # then 'kona:'): same label behaviour — carry them onto
                # the next tag row instead of a rating-only entry
                label_tags = list(dict.fromkeys(pending["tags"]))
                label_tags_site = sites[-1]
                label_extra["warnings"].extend(
                    pending["warnings"] + warns + [
                        f"rating '{t.split(':', 1)[-1]}' is not supported"
                        f" by {sites[-1]} — kept as a tag"
                        for t in label_tags])
                label_extra["note"] = (
                    label_extra["note"] + " " + pending["note"]
                    + " " + note).strip()
                pending = None
                rows.extend(deferred)
                deferred.clear()
            elif pending is not None:
                # the label claimed the pending entry: its rating/note/
                # warnings belong to that entry, not the next one
                pending["site"] = sites[-1]
                if rating and not pending["rating"]:
                    pending["rating"] = rating
                pending["note"] = (pending["note"] + " " + note).strip()
                pending["warnings"].extend(warns)
                flush(default_site=False)
            else:
                # successive labels accumulate instead of overwriting
                label_extra["warnings"].extend(warns)
                label_extra["note"] = (label_extra["note"] + " " + note).strip()
                if label_tags and label_tags_site != sites[-1]:
                    label_extra["warnings"].append(
                        "kept rating tag(s) "
                        + " ".join(label_tags)
                        + f" dropped — the site changed to {sites[-1]}")
                    label_tags = []
                    label_tags_site = None
            current_site = sites[-1]
            current_rating = rating
            rating_site = sites[-1]
            continue

        def attach_exclusion_to_previous():
            # pylint: disable=cell-var-from-loop,unsubscriptable-object,unsupported-assignment-operation  # called synchronously in the same loop iteration; prev is a None-guarded dict row (astroid cannot infer list[dict] through _row appends)
            """'X tag' then '-Y tag' belong to ONE entry — an exclusion-only
            line merges into the previous row instead of becoming its own."""
            if not tags or not all(t.startswith("-") for t in tags):
                return False
            prev: dict | None = next(
                (r for r in reversed(rows)
                 if r.get("tags") and r.get("site")), None)
            host = sites[-1] if sites else current_site
            if prev is None:
                return False
            if host and host != prev.get("site"):
                return False  # exclusion points at a different site element
            old_key = (prev["site"], prev["tags"].lower(), prev["rating"] or "")
            merged = (prev["tags"] + " " + " ".join(tags)).strip()
            eff_rating = prev["rating"] or rating
            new_key = (prev["site"], merged.lower(), eff_rating or "")
            base_warns, merged_note = apply_extra(warns, note)
            if rating and prev["rating"] and rating != prev["rating"]:
                base_warns.append(
                    f"rating '{rating}' ignored — entry already has '{prev['rating']}'")
            prev["tags"] = merged
            prev["rating"] = eff_rating
            prev["note"] = (prev["note"] + " " + merged_note).strip()
            seen[old_key] -= 1
            prev["duplicate"] = seen[new_key] > 0
            seen[new_key] += 1
            prev["exists"] = (prev["site"], merged.lower()) in existing_keys
            prev["warnings"] = list(prev["warnings"]) + base_warns + [
                "exclusion line attached to the previous entry"]
            return True

        if sites or current_site:
            if pending is not None and sites:
                # the first site-bearing line claims the pending entry,
                # even when it carries its own tags ('rem' then
                # 'dan: marisa'): the pending tags belong to that site,
                # not to a defaulted Gelbooru entry with a false
                # no-site-label warning
                pending["site"] = sites[-1]
                flush(default_site=False)
            else:
                flush()
            if attach_exclusion_to_previous():
                continue
            if sites:
                current_site = sites[-1]
                if current_site != rating_site:
                    current_rating = ""  # label rating does not resurrect
            if label_tags:
                if label_tags_site == current_site:
                    tags = [t for t in label_tags if t not in tags] + tags
                else:
                    warns = warns + [
                        "kept rating tag(s) " + " ".join(label_tags)
                        + f" dropped — the site changed to {current_site}"]
                label_tags = []
                label_tags_site = None
            base, note = apply_extra(warns, note)
            rows.append(_row(line, current_site, tags, rating, note, base,
                             existing_keys, seen))
            continue

        # no site anywhere yet — collect into the pending entry
        if pending is None:
            pending = {"site": None, "tags": [], "sources": [], "rating": "",
                       "note": "", "warnings": []}
        pending["tags"].extend(tags)
        pending["sources"].append(line)
        pending["rating"] = pending["rating"] or rating
        pending["note"] = (pending["note"] + " " + note).strip()
        pending["warnings"].extend(warns)

    flush()
    # label lines at the top ('Dan:' with entries underneath) already
    # produced their rows; unresolved labels add nothing
    return rows
