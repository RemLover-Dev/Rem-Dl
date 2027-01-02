"""Deterministic gallery ordering for viewer prev/next navigation.

Timestamp-only sorting left equal-timestamp rows (bulk imports, same-second
downloads, missing downloaded_at -> 0) in resident-list order, which can
change on refresh/rescan — prev/next then jumps and pages can repeat/skip
rows between requests. Tie-break on filepath, then id/filename, so the
order is a pure function of row content.
"""


def _identity(img):
    if not isinstance(img, dict):
        return ("", "")
    ident = img.get("id")
    return (str(img.get("filepath") or ""),
            str(ident if ident is not None else img.get("filename") or ""))


def _ts(timestamp, img):
    import math
    try:
        v = float(timestamp(img))
    except Exception:
        return 0.0
    return v if math.isfinite(v) else 0.0


def sort_gallery_images(images, sort_by, timestamp):
    """Sort in place; timestamp(img) -> float. Unknown sort = favourites
    first, then oldest (existing behaviour), now deterministic."""
    if sort_by == "newest":
        images.sort(key=lambda x: (_ts(timestamp, x),) + _identity(x),
                    reverse=True)
    elif sort_by == "oldest":
        images.sort(key=lambda x: (_ts(timestamp, x),) + _identity(x))
    else:
        images.sort(key=lambda x: (not (isinstance(x, dict) and x.get("favourite")), _ts(timestamp, x))
                    + _identity(x))
    return images
