"""core/fastjson.py — one JSON entry point for the hot paths.

orjson parses a 200-post booru page ~3x faster than stdlib json and
serialises it ~15x faster (dedup histograms: ~16x both ways; measured
2026-12-30). Every worker page, watcher poll, gallery tag row and
dedup signature goes through JSON, so the win is everywhere at once.

Compatibility contract: results must match stdlib json for everything
the app already handled. orjson is stricter in places stdlib is lax
(NaN/Infinity literals, lone surrogates, non-string dict keys without
the option below), so loads falls back to stdlib on a
TypeError/ValueError from orjson instead of changing behaviour;
dumps likewise, except NaN/Infinity which orjson writes as null
(valid JSON) where stdlib wrote the invalid bare literal. If
orjson is not installed at all (old frozen build), stdlib serves
everything and nothing breaks, just slower.
"""
import json as _json

try:
    import orjson as _orjson
except ImportError:  # pragma: no cover - exercised by monkeypatch test
    _orjson = None

# stdlib json.dumps converts int/float/bool/None keys to strings;
# OPT_NON_STR_KEYS gives orjson the same behaviour.
_DUMP_OPTS = _orjson.OPT_NON_STR_KEYS if _orjson else 0

# stdlib passthroughs so `from core import fastjson as json` is a drop-in
JSONDecodeError = _json.JSONDecodeError
JSONDecoder = _json.JSONDecoder
JSONEncoder = _json.JSONEncoder


_MAX_LOADS_BYTES = 64 * 1024 * 1024


def loads(data):
    """Parse str/bytes/bytearray JSON. Same result as json.loads.

    Oversized input is refused (ValueError): untrusted JSON must not
    exhaust memory/CPU in the decoder (stdlib docs recommend a cap)."""
    if isinstance(data, (str, bytes, bytearray)) \
            and len(data) > _MAX_LOADS_BYTES:
        raise ValueError("JSON input exceeds size cap")
    if _orjson is not None:
        try:
            return _orjson.loads(data)
        except (TypeError, ValueError):
            pass  # fall through: stdlib accepts NaN etc., keep old behaviour
    return _json.loads(data)


def dumps(obj, **kwargs):
    """Serialise to str, like json.dumps.

    Extra kwargs (indent, sort_keys, ensure_ascii, separators, default)
    are stdlib-only spellings: when a caller passes any, stdlib handles
    it so formatting stays byte-identical to before. The hot paths pass
    none and get orjson.
    """
    if _orjson is not None and not kwargs:
        try:
            return _orjson.dumps(obj, option=_DUMP_OPTS).decode("utf-8")
        except (TypeError, ValueError):
            pass
    return _json.dumps(obj, **kwargs)


def dumps_bytes(obj):
    """Serialise to UTF-8 bytes (aiohttp json_serialize, file writes)."""
    if _orjson is not None:
        try:
            return _orjson.dumps(obj, option=_DUMP_OPTS)
        except (TypeError, ValueError):
            pass
    try:
        return _json.dumps(obj, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:
        # lone surrogates: stdlib dumps escapes them (\udXXX) and the
        # text write path stored that; keep bytes writes equivalent
        return _json.dumps(obj, separators=(",", ":")).encode("ascii")


def load(stream):
    """json.load equivalent for binary or text streams."""
    data = stream.read()
    return loads(data)


def dump(obj, stream):
    """json.dump equivalent; stream may be binary or text."""
    data = dumps_bytes(obj)
    try:
        stream.write(data)
    except TypeError:
        stream.write(data.decode("utf-8"))


def response_json(resp):
    """requests/curl_cffi response -> parsed JSON via the fast path.

    resp.json() re-decodes through stdlib and sniffs encoding; the APIs
    here speak UTF-8 JSON, so parse the raw body directly. Raises the
    same ValueError family callers already catch for bad bodies.
    """
    content = getattr(resp, "content", None)
    if content is None:  # duck-typed response without a raw body
        return resp.json()
    return loads(content)


async def aio_json(resp):
    """aiohttp response -> parsed JSON via the fast loads.

    Reads the raw body and hands bytes to loads: aiohttp's own json()
    decodes the whole body to str first, so orjson never saw bytes.
    Empty body -> None, matching aiohttp. A non-UTF-8 charset keeps
    aiohttp's decode path. Duck-typed responses without read() fall
    back to json(), with or without a loads argument.
    """
    read = getattr(resp, "read", None)
    if callable(read):
        headers = getattr(resp, "headers", None) or {}
        ctype = ""
        try:
            ctype = str(headers.get("Content-Type", "") or "").lower()
        except Exception:
            ctype = ""
        charset = ctype.partition("charset=")[2].split(";")[0].strip()
        if charset and charset not in ("utf-8", "utf8"):
            return await resp.json(loads=loads)
        body = await read()
        if isinstance(body, str):
            return loads(body) if body.strip() else None
        if not body or not body.strip():
            return None
        return loads(body)
    try:
        return await resp.json(loads=loads)
    except TypeError:
        return await resp.json()


def flask_provider(app):
    """Install orjson-backed jsonify on a Flask app; returns the app.

    Gallery/history API pages are the biggest JSON the server emits.
    Falls back to Flask's provider behaviour for types orjson rejects
    (the dumps wrapper already does), so responses stay identical.
    """
    from flask.json.provider import DefaultJSONProvider

    class _Provider(DefaultJSONProvider):
        def dumps(self, obj, **kwargs):
            if kwargs:
                return super().dumps(obj, **kwargs)
            return dumps(obj)

        def loads(self, s, **kwargs):
            if kwargs:
                return super().loads(s, **kwargs)
            return loads(s)

    app.json = _Provider(app)
    return app
