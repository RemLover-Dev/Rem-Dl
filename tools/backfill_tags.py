"""Repair tag data between gallery.json and the metadata embedded in files.

The folder rescan rebuilt thousands of gallery entries carrying only the
folder name, while the full tag set still sits inside the jpg/png as a
Rems_Dl JPEG COM / PNG tEXt block. This walks both directions:

  file meta richer than gallery  -> gallery entry restored from the file
  gallery richer, file stale     -> categories healed from the worker tag
                                    caches, then re-embedded into the file

Run:  python3 tools/backfill_tags.py [--dry]
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

shared = None  # imported in main(), after argument parsing
EMBEDDABLE = parse_meta = item_count = None


def norm_tags(d):
    """Order/duplicate/empty-bucket-insensitive form, embeddable buckets only.

    Duplicates or non-category buckets can never round-trip through the
    embedded meta, so comparing them verbatim re-embedded forever.
    """
    return {k: sorted(set(v)) for k, v in (d or {}).items()
            if k in shared.TAG_CATEGORIES and isinstance(v, list) and v}


def union_tags(gallery_tags, file_tags):
    """Per-bucket union: restoring from a richer file must not drop tags
    only the gallery holds."""
    merged = {k: list(v) for k, v in (gallery_tags or {}).items()
              if isinstance(v, list)}
    for bucket, values in (file_tags or {}).items():
        if isinstance(values, list):
            merged[bucket] = sorted(set(merged.get(bucket, [])) | set(values))
    return merged


def main(argv):
    # argparse, not substring scan: a typo like --dry-run used to mean
    # "real run with writes"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry", action="store_true",
                        help="report only, write nothing")
    dry = parser.parse_args(argv).dry
    global shared, EMBEDDABLE, parse_meta, item_count
    from core import shared as _shared
    from core.database import DatabaseManager
    shared = _shared
    EMBEDDABLE = shared.EMBEDDABLE
    parse_meta = shared.parse_meta
    item_count = shared.count_tags  # guarded against legacy/corrupt shapes
    gallery = shared.load_gallery()
    caches = shared.load_tag_caches()
    restored = embedded = unrecoverable = skipped = site_fixed = recatted = 0
    changed = []  # entries to persist (partial save: never prune others)

    def with_tags(images):
        # batch-prefetch stored tags chunk by chunk: entry_tags() per
        # image was one store query per row (N+1), and holding every
        # tag set resident at once is the growth the split prevents
        for i in range(0, len(images), 500):
            chunk = images[i:i + 500]
            want = [img.get("id") or img.get("filename") for img in chunk
                    if isinstance(img, dict) and img.get("tags") is None]
            prefetched = shared.gallery_tags_for(
                [w for w in want if w is not None])
            for img in chunk:
                tags = img.get("tags") if isinstance(img, dict) else None
                if tags is None and isinstance(img, dict):
                    tags = prefetched.get(
                        img.get("id") or img.get("filename")) or {}
                yield img, tags or {}

    for img, gal_tags in with_tags(gallery.get("images", [])):
        if not isinstance(img, dict):
            skipped += 1
            continue
        rel = img.get("filepath") or ""
        if not isinstance(rel, str) or not rel:
            skipped += 1
            continue
        path = os.path.join(shared.MASTER_FOLDER, rel)
        if not os.path.exists(path):
            skipped += 1
            continue
        meta = shared.read_image_metadata(path)
        sites, file_tags = parse_meta(meta) if meta else ([], {})
        if meta and item_count(file_tags) > item_count(gal_tags):
            img["tags"] = gal_tags = union_tags(gal_tags, file_tags)
            restored += 1
            changed.append(img)
        if sites:
            canon = shared.normalize_site(sites[0])
            if canon != img.get("site"):
                img["site"] = canon
                site_fixed += 1
                changed.append(img)
        # heal categories frozen at download time (failed / capped fetches)
        # once the worker caches carry the tag's real category
        if shared.recategorize_tags(gal_tags, img.get("site"), caches):
            recatted += 1
            # gal_tags is a copy fetched from the store (the resident entry
            # carries none) — reattach it or the change never reaches save
            img["tags"] = gal_tags
            changed.append(img)
        ext = os.path.splitext(path)[1].lower()
        if norm_tags(file_tags) != norm_tags(gal_tags):
            if ext in EMBEDDABLE and (meta or item_count(gal_tags) > 1):
                # with file meta: refresh even a 1-tag set (category moved);
                # without: only embed real tag sets, not folder-name rebuilds
                if dry:
                    embedded += 1
                else:
                    t = gal_tags
                    shared.write_image_metadata(
                        path, t.get("tag", []), t.get("artist", []), img.get("site", ""),
                        t.get("character"), t.get("copyright"), t.get("metadata"),
                        t.get("outfit"), t.get("group"), t.get("hair"), t.get("eyes"),
                        extra_sites=sites[1:],  # keep the post's own site tags
                    )
                    # verify content, not truthiness: a failed write leaves
                    # the old stale meta readable and counted as success
                    read_back = shared.read_image_metadata(path)
                    _, back_tags = parse_meta(read_back) if read_back else ([], {})
                    if norm_tags(back_tags) == norm_tags(gal_tags):
                        embedded += 1
                    else:
                        skipped += 1
            elif not meta and item_count(gal_tags) <= 1:
                unrecoverable += 1
            else:
                skipped += 1  # gallery is fine, file is a format we can't embed

    hist_recat = 0 if dry else DatabaseManager.recat_image_history(caches)
    if not dry and changed:
        # one entry can be appended by several fixes above; save it once.
        # Partial save only: a full save prunes entries the running app
        # added while this walk was in progress
        unique, seen_ids = [], set()
        for img in changed:
            key = id(img)
            if key not in seen_ids:
                seen_ids.add(key)
                unique.append(img)
        shared.save_gallery_partial(unique)
    print(f"{'[dry] ' if dry else ''}restored from file meta: {restored} | "
          f"recategorized: {recatted} (+{hist_recat} history) | "
          f"embedded into files: {embedded} | site corrected: {site_fixed} | "
          f"no tags anywhere: {unrecoverable} | skipped: {skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
