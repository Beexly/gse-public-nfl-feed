# gse-public-nfl-feed

Clean-room public MIT-licensed NFL post-game standings, boxscores, and team/player statistical feeds.

## Scope and Clean-Room Boundaries

This repository contains public post-game NFL statistical tables, bitemporal SQL schema definitions, and a lightweight validation/sync worker.

It intentionally contains **zero** proprietary prediction models, **zero** paid pick packs, **zero** sportsbook odds feeds, and **zero** API keys or credentials.

## Repository Layout

- `data/2026/csv/*.csv` - 3 factual public-domain post-game CSV tables (`factual_2026_nfl_standings.csv`, `factual_2026_week11_scores.csv`, `factual_2026_week12_holiday_scores.csv`).
- `data/2026/latest/master_dataset.json` - Consolidated 2026 post-game master JSON feed (4 factual tables including active week scores, live standings, and preserved Week 11/12 compatibility keys).
- `data/2026/games/` - Complete zero-market 2026 NFL games dataset: `nfl_2026_all_games.csv` (272 regular-season games, weeks 1-18), `nfl_2026_calendar_all_games.csv` (all 334 NFL games of the 2026 league year: 49 preseason + 272 regular, weeks 17-18 dated Jan 2027, + 13 2025 postseason played in Jan/Feb 2026), `nfl_2026_standings.csv` (computed from final scores only), `nfl_2026_week_summary.csv`, `nfl_2026_all_games_meta.json` (counts, checks, sha256).
- `workers/build_nfl_2026_games.py` - Regenerates `data/2026/games/` from nflverse games.parquet plus ESPN preseason scores. Requires `pandas` and `pyarrow` (`pip install pandas pyarrow`), then `python workers/build_nfl_2026_games.py --download`.
- `workers/refresh_master_dataset.py` - Pure stdlib script that additively refreshes `master_dataset.json`, `dataset/gse_2026_nfl_postgame_master_dataset.json`, and `factual_2026_nfl_standings.csv` from `data/2026/games/`, verifying CSV SHA-256 checksums and emitting a real `window_tag`.
- `dataset/gse_2026_nfl_postgame_master_dataset.json` - Canonical copy of the consolidated master JSON feed.
- `sql/001_gse_nfl_postgame_neon_schema.sql` - Bitemporal PostgreSQL schema for Neon (`gse_nfl_stats`).
- `workers/sync_nfl_postgame_to_neon_r2.py` - Dataset validator and optional Neon / Cloudflare R2 / Vercel ISR sync worker (supports `--window-tag` and dataset `window_tag`).
- `tests/test_postgame_feed.py` - Automated verification suite for sleep-window enforcement, dataset integrity, freshness (`<= 72h` in-season), workflow secret isolation, and clean-room hygiene.
- `.github/workflows/postgame-nfl-sync.yml` - Secret-isolated (`contents: read`) validation and optional sync workflow.
- `.github/workflows/refresh-public-nfl-data.yml` - Zero-secret (`contents: write`) auto-refresh workflow that rebuilds `data/2026/games/`, additively updates `master_dataset.json`, runs `pytest`, and commits changes back to `main`.

## Neon 02:30-06:30 America/Chicago Sleep Guard

To avoid unnecessary database compute wakes during overnight hours, `in_neon_sleep_window(now_utc)` enforces a hard zero-DB-wake window from `02:30` through `06:30` `America/Chicago` (`150 <= minutes < 390`).

Both the Python worker (`workers/sync_nfl_postgame_to_neon_r2.py`) and the GitHub Actions cron schedule (`.github/workflows/postgame-nfl-sync.yml`) are scoped strictly outside `02:30-06:30` Central Time (`08:30-12:30 UTC` during CST).

## Sync Targets and Exit Codes

Each target is configured and reported independently, so one failing does not silently take the
others down. `ISR` runs first but its failure never blocks the database write; a cache that stays
stale for one cycle is recoverable, a missing data load is not.

| Target | Env vars | Effect |
|---|---|---|
| Vercel ISR | `VERCEL_REVALIDATE_URL`, `VERCEL_REVALIDATE_SECRET` | POST tag revalidation |
| Neon | `NEON_DATABASE_URL` or `DATABASE_URL` | schema apply + upsert in one transaction |
| Cloudflare R2 | `R2_ENDPOINT_URL`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | SigV4 PUT of the dataset to `nfl/<season>/wk<NN>/latest/master_dataset.json` |

Exit codes: `0` all configured targets succeeded (or nothing configured with
`--validate-if-unconfigured`), `1` at least one target failed, `2` inside the sleep window with the
flag absent, `3` no sync secrets configured with the flag absent. Log lines are prefixed per target
(`ISR_`, `NEON_`, `R2_`) and a `TARGETS:` line states what was configured before anything runs.

Window tags: `workers/sync_nfl_postgame_to_neon_r2.py` resolves `window_tag` from `--window-tag`,
then `master_dataset.json["window_tag"]` (emitted by `refresh_master_dataset.py`, e.g.
`WK16_SUN_EARLY`, `WK16_CHR`, `WK16_SNF`, `WK16_MNF`), falling back to `WK<week>_POST_SUN` only
when absent.

## Local Validation

```bash
python -m pytest -v
python workers/sync_nfl_postgame_to_neon_r2.py --validate-if-unconfigured
```

In public CI or local runs without sync secrets configured, `--validate-if-unconfigured` validates `data/2026/latest/master_dataset.json` and exits `0` cleanly without attempting external network sync.

## All 2026 NFL Games Dataset

`data/2026/games/` carries the complete 2026 season game list, zero-market by construction (moneyline, spread, total and odds columns are dropped by the builder and asserted absent by `tests/test_nfl_2026_games.py`).

| File | Rows | Content |
|---|---|---|
| `nfl_2026_all_games.csv` | 272 | Every 2026 regular-season game, weeks 1-18 (auto-refreshed through the latest completed week) |
| `nfl_2026_calendar_all_games.csv` | 334 | Every NFL game of the 2026 league year: 49 preseason + 272 regular (weeks 1-18; weeks 17-18 kick off in Jan 2027) + 13 2025 postseason (Jan/Feb 2026); `gameday` is the Eastern Time calendar date |
| `nfl_2026_standings.csv` | 32 | Standings computed from final scores only (W-L-T, PF, PA, PD, win pct) |
| `nfl_2026_week_summary.csv` | 18 | Per-week games, finals, points, first/last gameday |
| `nfl_2026_all_games_meta.json` | 1 | Counts, integrity checks, sha256 per CSV, source URL |

Sources: nflverse `games.parquet` (CC-BY 4.0) for schedule, scores, rest, roof, surface, weather, officials, coaches and quarterbacks; public ESPN scoreboard for the 49 2026 preseason scores. Two venue names that carried sportsbook brand tokens are published under neutral names (New Orleans Superdome, Detroit Arena).

## Sources and Attribution

The tables in this repository contain strictly factual public-domain NFL standings and final game scores derived from `factual_nfl_postgame` (32 NFL standings rows, 13 Week 11 scores, and 5 Week 12 holiday slate scores). Third-party `pfr_*`, `sharp_*`, and `savant_*` CSV files and tables were removed under clean-room MIT compliance review (CF-17).

The MIT license applies to the code in this repository and to the GSE-authored structure (file layout, schema, and tooling) only. Third-party data remains subject to its owners' terms. Rights holders who want any table changed or removed can open an issue in this repository.

## License

MIT - see [LICENSE](LICENSE).
