# Contract: CLI

**Feature**: 001-rust-slint-port | **Date**: 2026-11-21

The binary is `rems-dl`. With no arguments it opens the native window.

```text
rems-dl [OPTIONS]

Options:
  --config <PATH>        Settings file to load (default: existing app settings)
  --library <PATH>       Override the library root for this run
  --data-dir <PATH>      Override the data directory (databases, caches)
  --no-dedup             Disable duplicate detection for this run
  --auto-jxl             Convert downloads to JPEG XL
  --jxl-lossless         Use lossless JXL when converting
  --jxl-effort <0-9>     JXL effort level
  --version              Print version and exit
  --help                 Print help and exit
```

## Rules

- Unknown options exit with code 2 and a usage message.
- `--help` and `--version` exit 0 and do not open a window.
- Headless/server flags are intentionally absent in this release; passing them exits with code 2
  and a message that headless mode is not part of the native app yet.
- Path overrides affect only the current run and are not written back to settings.
- Exit codes: `0` success, `1` runtime failure, `2` usage error.

## Test Obligations

- `--help`, `--version`, and an unknown flag are asserted with `assert_cmd`.
- A run with `--data-dir` pointing at a fixture directory opens without touching the user's real
  data.
