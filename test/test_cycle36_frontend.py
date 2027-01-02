"""Cycle 36: socket-ack staged tags, favourite set contract, history
rating/filter reset, shared autosuggest helpers."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
CTX = (ROOT / "web/js/contextmenu.js").read_text(encoding="utf-8")
ENTRY = (ROOT / "Rems_Dl.py").read_text(encoding="utf-8")
H = {"User-Agent": "RemsDlDesktopApp/1.0"}


# --- socket ack: staged tags clear only on server acceptance -------------

def test_socket_ack_frontend_contract():
    assert "function emitWorkerJob(event, payload, workerName, opts)" in SCRIPT
    # offline emits are never sent (Socket.IO would buffer + replay stale)
    assert "if (!socket.connected)" in SCRIPT
    assert "Not connected — your tags were kept" in SCRIPT
    # ack callback + timeout; clear only on success with unchanged form
    assert "socket.emit(event, payload, ack =>" in SCRIPT
    assert "No server acknowledgement — tags kept" in SCRIPT
    assert "_submittedFormStamp(workerName) === stamp" in SCRIPT
    # pending guard is per-worker: START + Add-to-queue must not both fly
    assert "const pendingKey = workerName;" in SCRIPT
    # no direct fire-and-clear left in start/queue paths
    assert 'socket.emit("start_worker", payload);\n        clearSubmittedTags' not in SCRIPT
    assert 'socket.emit("queue_add", payload);' not in SCRIPT


def test_socket_ack_server_returns():
    import Rems_Dl

    assert Rems_Dl.handle_queue_add({"worker": 123, "tag": "x"})["success"] is False
    assert Rems_Dl.handle_queue_add({"worker": "gelbooru", "tag": ""})["success"] is False
    assert Rems_Dl.handle_start_worker({"worker": "gelbooru", "tag": ""})["success"] is False
    assert 'return {"success": True}' in ENTRY  # queue_add ack


def test_settings_only_never_starts_own_payload(monkeypatch):
    import Rems_Dl

    started = []
    monkeypatch.setattr(Rems_Dl, "_start_job_thread", lambda job: started.append(job))
    monkeypatch.setattr(Rems_Dl, "_emit_queue_state", lambda: None)
    with Rems_Dl.QUEUE_LOCK:
        Rems_Dl.ACTIVE_JOBS.pop("gelbooru", None)
        Rems_Dl.DOWNLOAD_QUEUES["gelbooru"] = []
    # stale queuedCounts: queue drained, settings_only must not run payload
    ack = Rems_Dl.handle_start_worker(
        {"worker": "gelbooru", "tag": "rem", "settings_only": True})
    assert ack["success"] is False
    assert started == []
    # already running: settings stamp is what was asked for -> accepted
    with Rems_Dl.QUEUE_LOCK:
        Rems_Dl.ACTIVE_JOBS["gelbooru"] = {"worker": "gelbooru", "tag": "run"}
    try:
        ack = Rems_Dl.handle_start_worker(
            {"worker": "gelbooru", "tag": "rem", "settings_only": True, "limit": "5"})
        assert ack["success"] is True
        assert started == []
    finally:
        with Rems_Dl.QUEUE_LOCK:
            Rems_Dl.ACTIVE_JOBS.pop("gelbooru", None)
            Rems_Dl.DOWNLOAD_QUEUES.pop("gelbooru", None)


# --- favourite set contract ------------------------------------------------

class _FakeStore:
    def __init__(self):
        self.writes = []

    def set_favourite(self, gid, value):
        self.writes.append((gid, value))


def test_favourite_batch_explicit_set_is_idempotent(monkeypatch):
    import Rems_Dl
    from core import shared

    gal = {"images": [
        {"id": "a", "favourite": False},
        {"id": "b", "favourite": True},   # mixed selection
        {"id": "c", "favourite": False},
    ]}
    store = _FakeStore()
    monkeypatch.setattr(shared, "load_gallery", lambda: gal)
    monkeypatch.setattr(shared, "_store", lambda: store)
    Rems_Dl.app.config["TESTING"] = True
    with Rems_Dl.app.test_client() as client:
        r = client.post("/api/gallery/favourite_batch",
                        json={"ids": ["a", "b"], "favourite": True}, headers=H)
        assert r.get_json() == {"success": True, "flipped": 1, "matched": 2, "missing": 0, "favourite": True}
        assert [i["favourite"] for i in gal["images"]] == [True, True, False]
        assert store.writes == [("a", True)]  # b already set: no write
        # set false works too; legacy toggle (absent field) still flips
        r = client.post("/api/gallery/favourite_batch",
                        json={"ids": ["a", "b"], "favourite": False}, headers=H)
        assert r.get_json()["flipped"] == 2
        r = client.post("/api/gallery/favourite_batch",
                        json={"ids": ["c"]}, headers=H)
        assert r.get_json() == {"success": True, "flipped": 1, "matched": 1, "missing": 0}
        assert gal["images"][2]["favourite"] is True
        # non-boolean favourite is a client error, never a truthy toggle
        r = client.post("/api/gallery/favourite_batch",
                        json={"ids": ["a"], "favourite": "false"}, headers=H)
        assert r.status_code == 400


def test_favourite_frontend_sends_set():
    assert "body: JSON.stringify({ ids, favourite: true })" in SCRIPT
    assert "favourite: true" in CTX
    # context bulk covers all selected ids, not just the current page
    assert "favouriteImagesBulk(imgs, selectedIds)" in CTX
    # viewer adopts the server value instead of optimistic flip
    assert "img.favourite = !img.favourite" not in SCRIPT
    assert "img.favourite = data.favourite" in SCRIPT


# --- history rating / filter reset -----------------------------------------

def test_history_jump_resets_rating_and_filters():
    assert 'setSelectValue(rsEl, rating || (site === "nekosia" ? "safe" : ""))' in SCRIPT
    assert 'f.method || "and"' in SCRIPT
    assert 'histFmt || "images"' in SCRIPT
    assert "const ex = Array.isArray(f.exclusions) ? f.exclusions : [];" in SCRIPT
    # typed-but-uncommitted tag + raw stash cleared before chip replace
    assert "delete _in.dataset.raw" in SCRIPT
    # nekos_life history restores its category
    assert 'site === "nekos_life"' in SCRIPT
    assert "updateNekosLifeFormat();" in SCRIPT.split('site === "nekos_life"')[1][:900]


# --- autosuggest shared helpers ---------------------------------------------

def test_autosuggest_helpers_used_by_both_engines():
    for name in ("suggestQueryParts", "suggestNavIndex", "setSuggestActive",
                 "makeSuggestItem", "suggestLabelSeen"):
        assert f"function {name}" in SCRIPT
    # both engines parse + navigate + dedupe through the helpers
    assert SCRIPT.count("suggestQueryParts(input.value)") == 2
    assert SCRIPT.count("suggestNavIndex(e, activeIndex, items.length)") == 2
    assert SCRIPT.count("makeSuggestItem(dropdown,") == 3  # definition + both engines
    assert SCRIPT.count("suggestLabelSeen(seenLabels,") == 2
    assert SCRIPT.count("suggestLabelSeen(seenSubtagLabels,") == 3
    # duplicated inline nav/active code is gone
    assert "activeIndex++;" not in SCRIPT
    assert "activeIndex--;" not in SCRIPT


def test_autosuggest_helper_behaviour_in_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = r"""
"use strict";
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
function slice(a, b) {
  const i = src.indexOf(a), j = src.indexOf(b, i);
  if (i < 0 || j < 0) throw new Error("markers " + a + " .. " + b);
  return src.slice(i, j);
}
const code = slice("function suggestQueryParts", "\nasync function showZeroSubtags");
const { suggestQueryParts, suggestNavIndex, suggestLabelSeen } =
  eval(code + "\n({suggestQueryParts, suggestNavIndex, suggestLabelSeen})");
const out = {};
out.pos = suggestQueryParts("  rem_blue ");
out.neg = suggestQueryParts("-rem");
out.empty = suggestQueryParts("");
out.dash = suggestQueryParts("-");
const ev = key => ({ key, preventDefault() { this.prevented = true; } });
out.downWrap = suggestNavIndex(ev("ArrowDown"), 2, 3);
out.downFromNone = suggestNavIndex(ev("ArrowDown"), -1, 3);
out.upWrap = suggestNavIndex(ev("ArrowUp"), 0, 3);
out.upFromNone = suggestNavIndex(ev("ArrowUp"), -1, 3);
out.home = suggestNavIndex(ev("Home"), 2, 3);
out.end = suggestNavIndex(ev("End"), 0, 3);
out.other = suggestNavIndex(ev("Enter"), 1, 3);
out.noItems = suggestNavIndex(ev("ArrowDown"), -1, 0);
const seen = new Set();
out.first = suggestLabelSeen(seen, "Zani (Wuthering Waves)");
out.dupe = suggestLabelSeen(seen, " zani (wuthering waves) ");
out.otherLabel = suggestLabelSeen(seen, "Rem");
console.log(JSON.stringify(out));
"""
    r = subprocess.run(
        [node, "-e", harness, str(ROOT / "web/js/script.js")],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["pos"] == {"val": "rem_blue", "isNegative": False, "queryVal": "rem_blue"}
    assert out["neg"] == {"val": "-rem", "isNegative": True, "queryVal": "rem"}
    assert out["empty"]["queryVal"] == "" and out["dash"]["queryVal"] == ""
    assert out["downWrap"] == 0 and out["downFromNone"] == 0
    assert out["upWrap"] == 2 and out["upFromNone"] == 2
    assert out["home"] == 0 and out["end"] == 2
    assert out["other"] is None and out["noItems"] == -1
    assert out["first"] is False and out["dupe"] is True and out["otherLabel"] is False
