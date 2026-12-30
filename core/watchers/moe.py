"""Shared moebooru adapter pieces: konachan/yande fetch pages, sankaku
reuses the query/keep shape with its own API. Moebooru has no comma-OR
in the rating metatag (live-verified) — a single rating goes
server-side, multi-rating is filtered locally via keep()."""

from core.watchers.net import std_fields


def letters_of(ratings):
    # the watcher UI encodes Safe as rating:g for every source; moebooru
    # calls safe "s" — without the map a Safe-only watcher dropped the
    # filter entirely and notified explicit posts
    out = set()
    for r in (ratings or []):
        letter = str(r).strip().lower().rsplit(":", maxsplit=1)[-1]
        if letter == "g":
            letter = "s"
        if letter in ("s", "q", "e"):
            out.add(letter)
    return out


def query(tags, ratings):
    tag = " ".join(str(t) for t in tags if str(t).strip())
    letters = sorted(letters_of(ratings))
    if len(letters) == 1:
        tag = (tag + " rating:" + letters[0]).strip()
    return tag


def keep(w, p):
    letters = letters_of(w.get("ratings") or [])
    return len(letters) <= 1 or p.get("rating") in letters


fields = std_fields
