import asyncio

from workers.gelbooru import GelbooruWorker


class _Resp:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    """Fake gelbooru tag index: exact-name echo with a type, plus failure injection."""

    def __init__(self, fail_first=None):
        self.calls = []
        self.timeouts = []
        self.fail_first = dict(fail_first or {})

    def get(self, url, params=None, **kw):
        name = (params or {}).get("name", "")
        self.calls.append(name)
        self.timeouts.append(kw.get("timeout"))
        if self.fail_first.get(name, 0) > 0:
            self.fail_first[name] -= 1
            return _Resp(500, {})
        return _Resp(200, {"tag": [{"name": name, "type": 1}]})


def _worker(tmp_path, monkeypatch):
    monkeypatch.setattr("core.shared.MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr("workers.gelbooru.TAG_TYPES_FILE", str(tmp_path / "types.json"))

    async def _fast(_delay):
        return None

    monkeypatch.setattr("workers.gelbooru.asyncio.sleep", _fast)
    return GelbooruWorker("ines (arknights)", 0, "", "", {})


def test_tag_fetch_covers_every_uncached_tag(tmp_path, monkeypatch):
    """The old [:150] cap left the rest of a page's tags uncategorized, and
    that wrong default was frozen into downloaded files' metadata."""
    w = _worker(tmp_path, monkeypatch)
    tags = [f"tag_{i:04d}" for i in range(300)]
    sess = _Session()
    setattr(w, "session", sess)

    asyncio.run(w._fetch_tag_types(tags))

    assert len(sess.calls) == 300
    assert all(w.tag_cache[t] == "artist" for t in tags)


def test_tag_fetch_retries_transient_failures(tmp_path, monkeypatch):
    w = _worker(tmp_path, monkeypatch)
    sess = _Session(fail_first={"uof": 2})  # two 500s, third attempt ok
    setattr(w, "session", sess)

    asyncio.run(w._fetch_tag_types(["uof"]))

    assert w.tag_cache["uof"] == "artist"
    assert sess.calls.count("uof") == 3


def test_tag_fetch_permanent_failure_stays_uncached(tmp_path, monkeypatch):
    """A tag that never comes back must not be cached as 'tag' — that would
    mislabel it forever; it retries next run instead."""
    w = _worker(tmp_path, monkeypatch)
    sess = _Session(fail_first={"uof": 99})
    setattr(w, "session", sess)

    asyncio.run(w._fetch_tag_types(["uof"]))

    assert "uof" not in w.tag_cache
    assert sess.calls.count("uof") == 3


def test_pace_spaces_request_starts_under_isp_limit(monkeypatch):
    """Every worker shares one rate budget (Settings → req_rate_limit,
    default 4 req/s) — the old 32-way tag fan-out burst exceeded the ISP
    cap and the failures left tags uncategorized after 3 retries."""
    from core import shared

    monkeypatch.setenv("REQ_RATE_LIMIT", "4")

    async def _fast(_delay):
        return None

    monkeypatch.setattr(shared.asyncio, "sleep", _fast)

    async def run():
        await shared._pace_on_request_start(None, None, None)  # prime: move slot into the future
        before = shared._pace_next
        for _ in range(5):
            await shared._pace_on_request_start(None, None, None)
        return shared._pace_next - before

    assert abs(asyncio.run(run()) - 5 * 0.25) < 1e-6


def test_pace_session_paces_request_funnel(monkeypatch):
    """Sync workers (rule34 lib, eshuushuu, pixiv) pace via
    session.request — every verb funnels through it, once."""
    from core import shared

    monkeypatch.setenv("REQ_RATE_LIMIT", "4")
    monkeypatch.setattr(shared.time, "sleep", lambda _s: None)

    class _S:
        def request(self, *a, **k):
            return "ok"

    s = shared.pace_session(_S())
    assert s.request("GET", "prime") == "ok"  # first slot lands on `now`
    before = shared._pace_next
    assert s.request("POST", "u") == "ok"
    assert s.request("GET", "u") == "ok"
    assert abs((shared._pace_next - before) - 0.5) < 1e-3
    assert shared.pace_session(s) is s  # idempotent — no double pace


def test_base_session_wires_rate_pace(tmp_path, monkeypatch):
    """The aiohttp trace hook is what paces tag fetches, page scans and
    downloads — one insertion covers every worker session."""
    w = _worker(tmp_path, monkeypatch)

    async def _mk():
        s = await w._create_session()
        cfgs = list(s._trace_configs)
        await s.close()
        return cfgs

    cfgs = asyncio.run(_mk())
    assert cfgs
    assert len(cfgs[0].on_request_start) == 1


def test_tag_fetch_attempts_have_short_timeout(tmp_path, monkeypatch):
    """A dead tag host must not stall a page for 3 x 30s session timeouts."""
    w = _worker(tmp_path, monkeypatch)
    sess = _Session()
    setattr(w, "session", sess)

    asyncio.run(w._fetch_tag_types(["uof"]))

    assert sess.timeouts == [8]


def test_tag_fetch_backoff_does_not_hold_semaphore(tmp_path, monkeypatch):
    """Retry backoff sleeps outside the semaphore: with sem_limit=1, a
    failing tag in backoff must not block the next tag's first attempt."""
    import time as _time

    from workers import BaseWorker

    w = _worker(tmp_path, monkeypatch)
    order = []
    attempts = {"slow": 0}

    async def attempt2(tag):
        order.append(tag)
        if tag == "slow":
            attempts["slow"] += 1
            return attempts["slow"] > 1
        return True

    # real sleeps: backoff is 0.5s; if it held the only slot, "fast"
    # could not run until slow's retry finished
    async def _real_sleep(delay):
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        loop.call_later(delay, fut.set_result, None)
        await fut

    monkeypatch.setattr("workers.gelbooru.asyncio.sleep", _real_sleep)
    start = _time.monotonic()
    asyncio.run(BaseWorker._run_tag_fetch(
        w, ["slow", "fast"], attempt2, str(tmp_path / "t.json"), sem_limit=1))
    elapsed = _time.monotonic() - start
    assert order.index("fast") < len(order) - 1  # fast ran before slow retry
    assert elapsed < 1.0
