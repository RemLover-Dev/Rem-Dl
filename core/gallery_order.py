"""Deterministic gallery ordering for viewer prev/next navigation.

Timestamp-only sorting left equal-timestamp rows (bulk imports, same-second
downloads, missing downloaded_at -> 0) in resident-list order, which can
change on refresh/rescan — prev/next then jumps and pages can repeat/skip
rows between requests. Tie-break on filepath, then id/filename, so the
order is a pure function of row content.
"""


def _identity(img):
    return (str(img.get("filepath") or ""),
            str(img.get("id") or img.get("filename") or ""))


def sort_gallery_images(images, sort_by, timestamp):
    """Sort in place; timestamp(img) -> float. Unknown sort = favourites
    first, then oldest (existing behaviour), now deterministic."""
    if sort_by == "newest":
        images.sort(key=lambda x: (timestamp(x),) + _identity(x),
                    reverse=True)
    elif sort_by == "oldest":
        images.sort(key=lambda x: (timestamp(x),) + _identity(x))
    else:
        images.sort(key=lambda x: (not x.get("favourite"), timestamp(x))
                    + _identity(x))
    return images
