# Contract: UI View Model

**Feature**: 001-rust-slint-port | **Date**: 2026-11-21

Slint files in `../rust/ui/` expose properties and callbacks; `rems-ui` owns the Rust view models and
is the only crate that touches Slint types.

## Screens

- **Search**: site picker, tag input, exclude input, rating filter, results grid, pagination.
- **Downloads**: queue list, per-item progress, pause/resume/cancel, batch summary, convert gauge.
- **Gallery**: virtualized grid, selection (click, shift, drag-paint, Ctrl+A), bulk copy/delete,
  dimension and rating filters, search.
- **History**: paged list, search, selectable rows, context menu.
- **Viewer**: fit/zoom, pan, next/previous, metadata, anti-moire preview.
- **Settings**: library roots, concurrency, JXL, dedup, proxy, theme, notifications.

## Slint Model Contract

```slint
export struct ImageRow {
    id: string;
    filename: string;
    filepath: string;
    site: string;
    width: int;
    height: int;
    tags: [string];
    favourite: bool;
}

export component App inherits Window {
    in-out property <[ImageRow]> results;
    in-out property <[ImageRow]> gallery;
    in-out property <[ImageRow]> history;
    in-out property <string> status;
    in-out property <float> progress;
    in-out property <bool> converting;

    callback search(string, string, string);
    callback download(int);
    callback open_viewer(int);
    callback delete_selected();
    callback copy_selected();
    callback choose_folder();
}
```

## Rules

- The UI thread MUST never block on network, disk, or image decoding; work is dispatched to tokio
  and results are delivered via `slint::invoke_from_event_loop`.
- Every long operation exposes `status` and, when measurable, `progress`.
- Errors surface in a plain-language banner with a retry action; no panic, no modal dead-end.
- The viewer receives an already-resampled `Image` from `rems-viewer`; Slint must not rescale it.
- Large grids use `StandardListView`/`ListView` or an equivalent virtualized model; no widget per
  row beyond the visible window.

## Test Obligations

- View-model unit tests without a window for selection math, filtering, and pagination.
- A headless smoke test that constructs the view model and applies a fake search result.
- A UI snapshot or manual checklist for each screen in `quickstart.md`.
