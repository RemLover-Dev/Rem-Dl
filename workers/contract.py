"""Unified worker contract: one declaration per site worker.

Every worker keeps its own internals (sites genuinely differ: auth,
rating vocabularies, pagination, input kind). What is unified here is
the *contract* the rest of the app relies on:

- identity: site id (the ``worker`` value in a job dict), module,
  entry function and worker class;
- input: whether a job is driven by a tag query or a category, and
  which optional job fields the worker consumes (rating, exclusions,
  sort/method, format, user_id, exclude_ai);
- rating: the rating codes the worker accepts, mapped onto the
  canonical gallery vocabulary (safe/sensitive/questionable/explicit);
- auth: none / optional / required, and the env vars that carry it;
- pagination style, for documentation and conformance checks.

``build_call_args`` is the adapter from a unified job dict to each
entry function's positional arguments, so dispatch has one shape and
a worker whose signature drifts fails the conformance tests instead
of a live download.

Rating invariant (AGENTS.md): filters fail closed. ``rating_allowed``
is the contract-level statement of that rule — an unknown, missing or
invalid post rating never passes an active rating filter, and a
selection naming no recognized code matches nothing.
"""
from dataclasses import dataclass

CANONICAL_RATINGS = ("safe", "sensitive", "questionable", "explicit")

# Every spelling a worker may report, onto the canonical vocabulary.
# Exact matches only: "unsafe" must never read as "safe".
_RATING_ALIASES = {
    "g": "safe", "general": "safe", "safe": "safe",
    "s": "sensitive", "sensitive": "sensitive", "suggestive": "sensitive",
    "q": "questionable", "questionable": "questionable",
    "borderline": "questionable", "r18": "questionable",
    "e": "explicit", "explicit": "explicit", "nsfw": "explicit",
    "r18g": "explicit",
}


def canonical_rating(value):
    """Canonical rating for a worker-reported value, or None.

    None means unknown/invalid — callers must fail closed on it
    whenever a rating filter is active."""
    if not isinstance(value, str):
        return None
    return _RATING_ALIASES.get(value.strip().lower())


@dataclass(frozen=True)
class WorkerSpec:
    """One worker's contract declaration. See module docstring."""

    site: str                 # job-dict "worker" value
    module: str               # workers.<module>
    entry: str                # module-level worker_* function
    worker_class: str
    input_kind: str           # "tag" | "category"
    rating_codes: tuple = ()  # accepted codes, canonical order subset
    auth: str = "none"        # "none" | "optional" | "required"
    auth_env: tuple = ()      # env vars carrying the credential
    exclusions: bool = False  # consumes job["exclusions"]
    pagination: str = "page"  # page | cursor | random | feed
    extra_fields: tuple = ()  # other job fields consumed, in arg order
    default_limit: int = 50


# Registry order follows _dispatch_worker in Rems_Dl.py.
SPECS = (
    WorkerSpec("zero", "zerochan", "worker_zerochan", "ZerochanWorker",
               "tag", auth="optional",
               auth_env=("ZEROCHAN_LOGIN", "ZEROCHAN_PASSWORD")),
    WorkerSpec("neko", "nekos_best", "worker_nekos_best",
               "NekosBestWorker", "category", pagination="random",
               default_limit=20),
    WorkerSpec("safe", "safebooru", "worker_safebooru",
               "SafebooruWorker", "tag", rating_codes=("g",),
               exclusions=True),
    WorkerSpec("rule34", "rule34", "worker_rule34", "Rule34Worker",
               "tag", auth="optional",
               auth_env=("RULE34_API_KEY", "RULE34_USER_ID"),
               exclusions=True,
               extra_fields=("method", "sort_type", "sort_order",
                             "exclude_ai")),
    WorkerSpec("gelbooru", "gelbooru", "worker_gelbooru",
               "GelbooruWorker", "tag",
               rating_codes=("g", "s", "q", "e"), auth="required",
               auth_env=("GELBOORU_API_KEY", "GELBOORU_USER_ID"),
               exclusions=True),
    WorkerSpec("gsbooru", "gsbooru", "worker_gsbooru", "GsbooruWorker",
               "tag", rating_codes=("g", "s", "q", "e"),
               auth="required", auth_env=("GSBOORU_API_KEY",),
               exclusions=True),
    WorkerSpec("nekos_life", "nekos_life", "worker_nekos_life",
               "NekosLifeWorker", "category", pagination="random",
               extra_fields=("format",), default_limit=20),
    WorkerSpec("yande", "yande", "worker_yande", "YandeWorker", "tag",
               rating_codes=("s", "q", "e")),
    WorkerSpec("kona", "konachan", "worker_konachan", "KonachanWorker",
               "tag", rating_codes=("s", "q", "e"), exclusions=True),
    WorkerSpec("dan", "danbooru", "worker_danbooru", "DanbooruWorker",
               "tag", rating_codes=("g", "s", "q", "e"),
               exclusions=True),
    WorkerSpec("sankaku", "sankaku", "worker_sankaku", "SankakuWorker",
               "tag", rating_codes=("s", "q", "e"), auth="optional",
               exclusions=True),
    WorkerSpec("anime_dl", "anime_dl", "worker_anime_dl",
               "AnimeDlWorker", "tag", exclusions=True),
    WorkerSpec("pixiv", "pixiv", "worker_pixiv", "PixivWorker", "tag",
               rating_codes=("g", "s", "q", "e"), auth="required",
               auth_env=("PIXIV_REFRESH_TOKEN",), exclusions=True,
               pagination="cursor", extra_fields=("exclude_ai",)),
    WorkerSpec("eshuushuu", "eshuushuu", "worker_eshuushuu",
               "EShuushuuWorker", "tag", exclusions=True,
               extra_fields=("user_id",)),
    WorkerSpec("nekosapi", "nekosapi", "worker_nekosapi",
               "NekosApiWorker", "tag",
               rating_codes=("safe", "suggestive", "borderline",
                             "explicit")),
    WorkerSpec("nekosia", "nekosia", "worker_nekosia", "NekosiaWorker",
               "tag", rating_codes=("safe", "suggestive"),
               pagination="random"),
    WorkerSpec("x", "x_twitter", "worker_x", "XWorker", "tag",
               auth="required", auth_env=("X_COOKIES", "X_USERNAME"),
               pagination="feed"),
)

SPECS_BY_SITE = {spec.site: spec for spec in SPECS}


def get_spec(site):
    """Spec for a job-dict site id, or None for an unknown worker."""
    return SPECS_BY_SITE.get(site)


def rating_allowed(spec, selected, post_rating):
    """Contract rating check: may a post pass this worker's filter?

    ``selected`` is the iterable of rating codes the user picked
    (empty = no filter / all ratings). Fail-closed rules:
    a selection naming no code the worker accepts matches nothing,
    and an unknown post rating never passes an active filter."""
    codes = [c for c in (selected or ()) if c in spec.rating_codes]
    if selected and not codes:
        return False
    if not codes:
        return True
    canon = canonical_rating(post_rating)
    if canon is None:
        return False
    return canon in {canonical_rating(c) for c in codes}


# Defaults dispatch historically applied per field; kept here so the
# adapter reproduces the exact call each entry function received.
_FIELD_DEFAULTS = {
    "rating": "", "exclusions": [], "method": "and", "sort_type": "id",
    "sort_order": "desc", "format": "both", "user_id": "",
    "exclude_ai": False,
}


def build_call_args(spec, data, amount, net_config):
    """Positional args for spec.entry from a unified job dict.

    Argument order is the historical per-worker signature order:
    query, amount, then the worker's optional fields in the order its
    entry function declares them, with net_config where that worker
    expects it (anime_dl takes net_config before exclusions)."""
    query = data.get("category", "") if spec.input_kind == "category" \
        else data.get("tag", "")
    fields = []
    if spec.rating_codes and spec.site != "safe":
        fields.append("rating")
    # rule34/eshuushuu declare their extras before exclusions;
    # pixiv/nekos_life declare theirs after net_config (appended last).
    pre = [f for f in spec.extra_fields
           if f in ("method", "sort_type", "sort_order")]
    post = [f for f in spec.extra_fields
            if f not in pre and f != "user_id"]
    fields += pre
    if spec.exclusions and spec.site != "anime_dl":
        fields.append("exclusions")
    if "user_id" in spec.extra_fields:  # eshuushuu: after exclusions
        fields.append("user_id")
    def value(field):
        if field == "rating" and spec.site == "nekosia":
            return data.get(field, "safe")  # dispatch's historical default
        return data.get(field, _FIELD_DEFAULTS[field])

    args = [query, amount]
    args += [value(f) for f in fields]
    args.append(net_config)
    if spec.site == "anime_dl":
        args.append(data.get("exclusions", []))
    args += [data.get(f, _FIELD_DEFAULTS[f]) for f in post]
    return tuple(args)
