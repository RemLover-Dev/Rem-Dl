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
    elif sort_by in ("stars", "stars_asc"):
        # user star rating (not the content rating): most-starred
        # first for "stars", fewest first for "stars_asc"; unrated
        # counts as 0 and ties break newest-first then identity, so
        # the order stays a pure function of row content.
        def _stars(x):
            v = x.get("user_rating")
            return v if isinstance(v, int) and not isinstance(v, bool) else 0
        if sort_by == "stars":
            images.sort(key=lambda x: (-_stars(x), -timestamp(x))
                        + _identity(x))
        else:
            images.sort(key=lambda x: (_stars(x), -timestamp(x))
                        + _identity(x))
    else:
        images.sort(key=lambda x: (not x.get("favourite"), timestamp(x))
                    + _identity(x))
    return images
