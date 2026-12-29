# Marathon collaboration protocol

Both sides (Hanekawa/Muse: web/UI/entry; Lord AM/Rem: core/workers/CI)
work on the `tests` branch in parallel. A stale local clone must never
clobber the other side's landed work. Mandatory for every increment:

1. **Before editing:** `git fetch origin tests` and check
   `git log HEAD..origin/tests`. If origin moved, rebase onto it first.
2. **Immediately before pushing:** fetch and check again. If origin moved
   while you worked:
   - rebase your increment onto the new HEAD (never force-push, never
     push a stale patch/tree over newer work);
   - union-merge `docs/COVERAGE_CHECKLIST.md` ticks — a tick from either
     side survives; never untick the other side's files;
   - if the other side already landed the same increment, drop yours
     instead of duplicating it;
   - rerun the full test suite on the rebased tree before pushing.
3. Push only fast-forward. If the push is rejected as non-fast-forward,
   that is the protocol working: go back to step 2, do not force.
4. One owner per file (see coverage checklist ownership); flag
   boundary/structural changes to the other side before landing them.
