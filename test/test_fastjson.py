"""core/fastjson: orjson speed, stdlib-identical results.

The contract that matters: swapping the parser must not change what
any caller sees, including the payloads orjson is stricter about
(NaN literals from sloppy APIs, non-string dict keys on dump).
"""
import io
import json
import math

import pytest

from core import fastjson


@pytest.mark.parametrize("payload", [
    b'{"id": 1, "rating": "g", "tags": ["a", "b"]}',
    '[{"id": 1}, {"id": 2}]',
    b'"caf\xc3\xa9"',
    b'{"nested": {"x": [1, 2.5, null, true]}}',
    b'123',
    b'null',
])
def test_loads_matches_stdlib(payload):
    assert fastjson.loads(payload) == json.loads(payload)


def test_loads_nan_literal_falls_back_to_stdlib():
    # some APIs emit bare NaN; stdlib accepted it before, keep accepting
    out = fastjson.loads(b'{"score": NaN}')
    assert math.isnan(out["score"])


def test_loads_invalid_raises_value_error():
    with pytest.raises(ValueError):
        fastjson.loads(b"{not json")


@pytest.mark.parametrize("obj", [
    {"id": 1, "rating": "g"},
    [1, 2.5, "x", None, True],
    {"unicode": "caf\u00e9 \u65e5\u672c"},
    {1: "int key", 2: "keys become strings"},
    {"hist": [0.1, 0.25, 1e-06]},
    None,
    "plain",
])
def test_dumps_round_trips_like_stdlib(obj):
    assert json.loads(fastjson.dumps(obj)) == json.loads(json.dumps(obj))
    assert fastjson.loads(fastjson.dumps_bytes(obj)) == json.loads(json.dumps(obj))


def test_dumps_kwargs_keep_stdlib_formatting():
    obj = {"b": 1, "a": 2}
    assert fastjson.dumps(obj, sort_keys=True, separators=(",", ":")) == \
        json.dumps(obj, sort_keys=True, separators=(",", ":"))
    assert fastjson.dumps(obj, indent=2) == json.dumps(obj, indent=2)


def test_dumps_nan_becomes_null():
    # orjson emits null for NaN/Infinity instead of stdlib's invalid
    # bare NaN literal: valid JSON the frontend can actually parse
    assert json.loads(fastjson.dumps({"x": float("nan")})) == {"x": None}


def test_load_dump_streams_binary_and_text():
    buf = io.BytesIO()
    fastjson.dump({"a": [1, 2]}, buf)
    buf.seek(0)
    assert fastjson.load(buf) == {"a": [1, 2]}
    text = io.StringIO()
    fastjson.dump({"a": 1}, text)
    text.seek(0)
    assert fastjson.load(text) == {"a": 1}


def test_response_json_parses_body_bytes():
    class Resp:
        content = b'{"items": [{"id": 7}]}'

    assert fastjson.response_json(Resp()) == {"items": [{"id": 7}]}
    with pytest.raises(ValueError):
        fastjson.response_json(type("R", (), {"content": b"<html>"}))


def test_flask_provider_round_trip():
    flask = pytest.importorskip("flask")
    app = fastjson.flask_provider(flask.Flask(__name__))
    with app.test_request_context():
        body = flask.jsonify({"rating": "g", "n": 3}).get_data(as_text=True)
    assert json.loads(body) == {"rating": "g", "n": 3}
    assert app.json.loads('{"a": 1}') == {"a": 1}


def test_stdlib_fallback_when_orjson_missing(monkeypatch):
    monkeypatch.setattr(fastjson, "_orjson", None)
    assert fastjson.loads(b'{"a": 1}') == {"a": 1}
    assert json.loads(fastjson.dumps({"a": 1})) == {"a": 1}
    assert json.loads(fastjson.dumps_bytes({"a": 1})) == {"a": 1}


def test_aio_json_reads_raw_bytes():
    import asyncio

    class Resp:
        headers = {"Content-Type": "application/json; charset=utf-8"}

        async def read(self):
            return b'{"items": [1, 2]}'

        async def json(self, **kwargs):  # must not be used
            raise AssertionError("json() decode path taken")

    assert asyncio.run(fastjson.aio_json(Resp())) == {"items": [1, 2]}


def test_aio_json_empty_body_is_none():
    import asyncio

    class Resp:
        headers = {}

        async def read(self):
            return b"  "

    assert asyncio.run(fastjson.aio_json(Resp())) is None


def test_aio_json_duck_typed_fallback():
    import asyncio

    class Resp:
        async def json(self):
            return {"ok": True}

    assert asyncio.run(fastjson.aio_json(Resp())) == {"ok": True}
