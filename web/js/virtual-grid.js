'use strict';
/* Windowed grid renderer (TanStack Virtual design reference, own
 * implementation, MIT-clean). The gallery page already fits the panel
 * without internal scrolling, so DOM is bounded by per_page; this
 * virtualizer keeps the *initial* commit constant by mounting cards
 * in frame-sized chunks and cancelling stale mounts on re-render.
 * Glow/no-scroll/black-gallery CSS is untouched — cards are the same
 * nodes, just mounted progressively. */
function mountCardsChunked(grid, html, chunkSize) {
    const token = (grid._mountToken = (grid._mountToken || 0) + 1);
    if (grid._galleryMarkup === html) return;
    grid._galleryMarkup = html;
    grid.querySelectorAll('[data-hover-src]').forEach(card =>
        galleryHoverPreview(card, false));
    const tpl = document.createElement('template');
    tpl.innerHTML = html;
    const nodes = [...tpl.content.children];
    const size = chunkSize || 48;
    grid.replaceChildren(...nodes.slice(0, size));
    let i = size;
    const step = () => {
        if (grid._mountToken !== token || i >= nodes.length) return;
        grid.append(...nodes.slice(i, i + size));
        i += size;
        if (i < nodes.length) requestAnimationFrame(step);
    };
    if (i < nodes.length) requestAnimationFrame(step);
    return nodes.length;
}
