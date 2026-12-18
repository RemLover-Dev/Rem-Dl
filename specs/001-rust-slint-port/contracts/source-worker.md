# Contract: Source Worker

**Feature**: 001-rust-slint-port | **Date**: 2026-11-21

Every source implements one trait in `rems-sources`. The trait is object-safe so the UI can hold a
`Vec<Box<dyn SourceWorker>>`.

```rust
#[async_trait]
pub trait SourceWorker: Send + Sync {
    fn site_id(&self) -> &'static str;
    fn display_name(&self) -> &'static str;
    async fn search(&self, query: &SearchQuery, cancel: CancelToken)
        -> Result<SourceListing, SourceError>;
    async fn resolve(&self, candidate: &Candidate, cancel: CancelToken)
        -> Result<ResolvedAsset, SourceError>;
    fn rate_limit(&self) -> RateLimit;
}
```

## Requirements

- `site_id` MUST equal the Python worker's `site` string exactly.
- `search` MUST return a `SourceListing` with a stable `next_cursor` or `None`.
- `resolve` MUST return the direct media URL, tags, rating, dimensions when available, and the
  source identity (`post_id`).
- Every network call MUST go through `rems_core::net::guarded_client`, which applies SSRF checks,
  the configured proxy, and the per-site rate limiter.
- On HTTP 429 or 5xx, the worker MUST back off exponentially and retry within the configured
  budget, then return `SourceError::RateLimited` or `SourceError::Upstream`.
- Cancellation MUST be cooperative via `CancelToken` and MUST NOT leave partial state.
- No worker may panic on malformed upstream data; it returns `SourceError::Parse`.

## Test Obligations

- A recorded-fixture test per source: search page -> parsed candidates -> resolved asset.
- A rate-limit test asserting backoff and no unbounded retries.
- A cancellation test asserting the request stops promptly.
- A parity test comparing parsed fields against the frozen Python worker for the same fixture.

## Supported Sites

`rule34`, `safebooru`, `gelbooru`, `gsbooru`, `zerochan`, `nekos_best`, `nekos_life`, `yande`,
`konachan`, `danbooru`, `sankaku`, `eshuushuu`, `nekosapi`, `nekosia`, `anime_dl`, `pixiv`,
`pinterest`, `x_twitter`.
