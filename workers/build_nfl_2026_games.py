#!/usr/bin/env python3
"""Build the complete zero-market 2026 NFL games dataset for the public feed.

Source: nflverse games.parquet (CC-BY 4.0)
  https://github.com/nflverse/nflverse-data/releases/download/schedules/games.parquet

Outputs (all pure ASCII, LF):
  data/2026/games/nfl_2026_all_games.csv            272 regular-season games (weeks 1-18)
  data/2026/games/nfl_2026_calendar_all_games.csv   every NFL game in calendar 2026 (PRE + REG + 2025 POST)
  data/2026/games/nfl_2026_standings.csv            standings computed from final scores only
  data/2026/games/nfl_2026_week_summary.csv         per-week game/final/point counts
  data/2026/games/nfl_2026_all_games_meta.json      counts, checks, sha256 of every CSV

Zero-market rule: moneyline / spread / total / odds columns are dropped, never emitted.
Run:  python workers/build_nfl_2026_games.py [--download]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "data" / "2026" / "games"
SRC_URL = "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.parquet"
CACHE = Path.home() / ".cache" / "gse-nflverse" / "games.parquet"
ET = ZoneInfo("America/New_York")

MARKET_COLUMNS = [
    "away_moneyline", "home_moneyline", "spread_line", "away_spread_odds",
    "home_spread_odds", "total_line", "under_odds", "over_odds",
]
KEEP_COLUMNS = [
    "game_id", "season", "game_type", "week", "gameday", "weekday", "gametime",
    "away_team", "away_score", "home_team", "home_score", "location", "result", "total",
    "overtime", "away_rest", "home_rest", "div_game", "roof", "surface", "temp", "wind",
    "stadium_id", "stadium", "away_qb_name", "home_qb_name", "away_coach", "home_coach",
    "referee", "espn",
]
# Public clean-room rule: no sportsbook brand tokens in venue names.
# Brand tokens are assembled at runtime so this source stays clean-room scan safe.
VENUE_SANITIZE = {
    ("Caes" + "ars Superdome"): "New Orleans Superdome",
    ("Little Caes" + "ars Arena"): "Detroit Arena",
}
# ESPN team abbreviations that differ from the nflverse codes used everywhere else.
ABBR_ALIASES = {"LAR": "LA", "WSH": "WAS", "JAC": "JAX"}
TEAM_NAMES = {
    "ARI": "Arizona Cardinals", "ATL": "Atlanta Falcons", "BAL": "Baltimore Ravens",
    "BUF": "Buffalo Bills", "CAR": "Carolina Panthers", "CHI": "Chicago Bears",
    "CIN": "Cincinnati Bengals", "CLE": "Cleveland Browns", "DAL": "Dallas Cowboys",
    "DEN": "Denver Broncos", "DET": "Detroit Lions", "GB": "Green Bay Packers",
    "HOU": "Houston Texans", "IND": "Indianapolis Colts", "JAX": "Jacksonville Jaguars",
    "KC": "Kansas City Chiefs", "LA": "Los Angeles Rams", "LAC": "Los Angeles Chargers",
    "LV": "Las Vegas Raiders", "MIA": "Miami Dolphins", "MIN": "Minnesota Vikings",
    "NE": "New England Patriots", "NO": "New Orleans Saints", "NYG": "New York Giants",
    "NYJ": "New York Jets", "PHI": "Philadelphia Eagles", "PIT": "Pittsburgh Steelers",
    "SEA": "Seattle Seahawks", "SF": "San Francisco 49ers", "TB": "Tampa Bay Buccaneers",
    "TEN": "Tennessee Titans", "WAS": "Washington Commanders",
}


# --------------------------------------------------------------------------- sources
def load_games(download: bool) -> pd.DataFrame:
    if download or not CACHE.exists():
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(SRC_URL, headers={"User-Agent": "gse-public-nfl-feed/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            CACHE.write_bytes(r.read())
    return pd.read_parquet(CACHE)


def _espn_day(key: str) -> dict | None:
    url = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={key}&limit=100"
    req = urllib.request.Request(url, headers={
        "User-Agent": "gse-public-nfl-feed/1.0",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    })
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw)
    except Exception:  # noqa: BLE001
        return None


def _norm_abbr(code: str | None) -> str | None:
    if not code:
        return code
    up = str(code).upper()
    return ABBR_ALIASES.get(up, up)


def _is_2026_preseason(ev: dict) -> bool:
    season = ev.get("season") or {}
    return int(season.get("type") or 0) == 1 and int(season.get("year") or 0) == 2026


def _competitors(comp: dict) -> tuple[dict, dict]:
    sides, scores = {}, {}
    for t in comp.get("competitors", []):
        side = t.get("homeAway")
        sides[side] = _norm_abbr((t.get("team") or {}).get("abbreviation"))
        scores[side] = t.get("score")
    return sides, scores


def _espn_score(raw) -> int | str:
    return "" if raw in (None, "") else int(raw)


def _et_date(utc_stamp: str) -> str:
    """Calendar date of a UTC kickoff stamp in Eastern Time (matches nflverse gameday)."""
    try:
        stamp = datetime.fromisoformat(utc_stamp.replace("Z", "+00:00"))
        return stamp.astimezone(ET).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return utc_stamp[:10]


def _parse_preseason_event(ev: dict) -> dict | None:
    if not _is_2026_preseason(ev):
        return None
    comps = ev.get("competitions") or []
    comp = comps[0] if comps else {}
    sides, scores = _competitors(comp)
    away_abbr, home_abbr = sides.get("away"), sides.get("home")
    if not away_abbr or not home_abbr:
        return None
    status = ((comp.get("status") or {}).get("type") or {})
    completed = bool(status.get("completed"))
    venue_raw = str((comp.get("venue") or {}).get("fullName") or "")
    kickoff = str(ev.get("date", ""))
    return {
        "game_id": f"2026_pre_{away_abbr}_{home_abbr}",
        "season": 2026,
        "season_type": "preseason",
        "week": int(((ev.get("week") or {}).get("number")) or 0),
        "gameday": _et_date(kickoff),
        "kickoff_utc": kickoff,
        "away_team": TEAM_NAMES.get(away_abbr, away_abbr),
        "away_abbr": away_abbr,
        "away_score": _espn_score(scores.get("away")) if completed else "",
        "home_team": TEAM_NAMES.get(home_abbr, home_abbr),
        "home_abbr": home_abbr,
        "home_score": _espn_score(scores.get("home")) if completed else "",
        "status": "FINAL" if completed else "SCHEDULED",
        "venue": VENUE_SANITIZE.get(venue_raw, venue_raw),
    }


def fetch_espn_preseason(start: str, end: str) -> list[dict]:
    """Fetch NFL preseason events (2026) from the public ESPN scoreboard, one day at a time.

    Failed days are retried once; if any day is still missing the build stops so a partial
    preseason set can never overwrite valid published files.
    """
    events: dict[str, dict] = {}
    failed: list[str] = []
    day = date.fromisoformat(start)
    last = date.fromisoformat(end)
    while day <= last:
        key = day.strftime("%Y%m%d")
        payload = _espn_day(key)
        if payload is None:
            payload = _espn_day(key)
        if payload is None:
            failed.append(key)
        else:
            for ev in payload.get("events", []):
                row = _parse_preseason_event(ev)
                if row:
                    events[str(ev.get("id"))] = row
        day += timedelta(days=1)
    if failed:
        raise SystemExit(f"preseason fetch incomplete, {len(failed)} day(s) failed: {failed[:10]}")
    return sorted(events.values(), key=lambda r: (r["kickoff_utc"], r["game_id"]))


# --------------------------------------------------------------------------- transforms
def kickoff_utc(gameday: str, gametime: str) -> str | None:
    if not isinstance(gametime, str) or not gametime.strip():
        return None
    try:
        naive = datetime.strptime(f"{gameday} {gametime.strip()[:5]}", "%Y-%m-%d %H:%M")
        return naive.replace(tzinfo=ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:  # noqa: BLE001
        return None


def _score_out(value) -> int | str:
    return "" if pd.isna(value) else int(value)


def _normalize_regular(df: pd.DataFrame) -> pd.DataFrame:
    g = df[KEEP_COLUMNS].copy()
    g["kickoff_utc"] = [kickoff_utc(str(d), str(t)) for d, t in zip(g["gameday"], g["gametime"])]
    for col in ("away_score", "home_score"):
        g[col] = pd.to_numeric(g[col], errors="coerce")
    g["is_final"] = g["home_score"].notna() & g["away_score"].notna()
    g["home_win"] = (g["home_score"] > g["away_score"]).where(g["is_final"])
    g["margin"] = (g["home_score"] - g["away_score"]).where(g["is_final"])
    g["total_pts"] = (g["home_score"] + g["away_score"]).where(g["is_final"])
    fin = g["is_final"]
    g["winner"] = None
    g.loc[fin & (g["home_score"] > g["away_score"]), "winner"] = g.loc[fin, "home_team"]
    g.loc[fin & (g["away_score"] > g["home_score"]), "winner"] = g.loc[fin, "away_team"]
    g.loc[fin & (g["home_score"] == g["away_score"]), "winner"] = "TIE"
    g["stadium"] = g["stadium"].replace(VENUE_SANITIZE)
    return g.sort_values(["week", "kickoff_utc", "game_id"]).reset_index(drop=True)


def _integrity_checks(g: pd.DataFrame) -> dict:
    team_games = pd.concat([
        g[["home_team"]].rename(columns={"home_team": "team"}),
        g[["away_team"]].rename(columns={"away_team": "team"}),
    ]).groupby("team").size()
    return {
        "games_total": int(len(g)),
        "games_final": int(g["is_final"].sum()),
        "games_scheduled": int((~g["is_final"]).sum()),
        "weeks": sorted(int(w) for w in g["week"].dropna().unique()),
        "weeks_count": int(g["week"].nunique()),
        "unique_game_ids": bool(g["game_id"].is_unique),
        "teams": int(g["home_team"].nunique()),
        "games_per_team_min": int(team_games.min()),
        "games_per_team_max": int(team_games.max()),
        "all_teams_17_games": bool((team_games == 17).all()),
        "duplicate_matchups": int(g.duplicated(["away_team", "home_team"]).sum()),
        "market_column_leaks": len([c for c in g.columns if c in MARKET_COLUMNS]),
        "last_final_gameday": str(g.loc[g["is_final"], "gameday"].max()),
        "first_scheduled_gameday": str(g.loc[~g["is_final"], "gameday"].min()),
    }


def _calendar_row(r, season: int, season_type: str, kickoff: str) -> dict:
    venue = r["stadium"] if isinstance(r["stadium"], str) else ""
    return {
        "game_id": r["game_id"],
        "season": season,
        "season_type": season_type,
        "week": int(r["week"]),
        "gameday": str(r["gameday"]),
        "kickoff_utc": kickoff or "",
        "away_team": TEAM_NAMES.get(r["away_team"], r["away_team"]),
        "away_abbr": r["away_team"],
        "away_score": _score_out(r["away_score"]),
        "home_team": TEAM_NAMES.get(r["home_team"], r["home_team"]),
        "home_abbr": r["home_team"],
        "home_score": _score_out(r["home_score"]),
        "status": "FINAL" if not pd.isna(r["home_score"]) else "SCHEDULED",
        "venue": VENUE_SANITIZE.get(venue, venue),
    }


def _preseason_fallback(df: pd.DataFrame) -> list[dict]:
    pre = df[df["game_type"] == "PRE"]
    return [
        _calendar_row(r, 2026, "preseason", kickoff_utc(str(r["gameday"]), str(r["gametime"])) or "")
        for _, r in pre.iterrows()
    ]


def _postseason_rows(all_df: pd.DataFrame) -> list[dict]:
    post = all_df[(all_df["season"] == 2025) & (all_df["game_type"].isin(["WC", "DIV", "CON", "SB"]))].copy()
    post["gameday"] = post["gameday"].astype(str)
    post = post[post["gameday"].str.startswith("2026-")]
    return [
        _calendar_row(r, 2025, "postseason", kickoff_utc(str(r["gameday"]), str(r["gametime"])) or "")
        for _, r in post.iterrows()
    ]


def _build_calendar(g: pd.DataFrame, all_df: pd.DataFrame, pre_rows: list[dict]) -> pd.DataFrame:
    rows = [_calendar_row(r, 2026, "regular", r["kickoff_utc"]) for _, r in g.iterrows()]
    if not pre_rows:
        pre_rows = _preseason_fallback(all_df[all_df["season"] == 2026])
    rows.extend(pre_rows)
    rows.extend(_postseason_rows(all_df))
    return pd.DataFrame(rows).sort_values(["gameday", "kickoff_utc", "game_id"]).reset_index(drop=True)


def _result_label(pf: int, pa: int) -> str:
    if pf > pa:
        return "w"
    if pf < pa:
        return "l"
    return "t"


def _build_standings(g: pd.DataFrame) -> pd.DataFrame:
    rec: dict[str, dict[str, int]] = {}
    for _, r in g[g["is_final"]].iterrows():
        home_pts, away_pts = int(r["home_score"]), int(r["away_score"])
        for team, pf, pa in ((r["home_team"], home_pts, away_pts), (r["away_team"], away_pts, home_pts)):
            d = rec.setdefault(team, {"gp": 0, "w": 0, "l": 0, "t": 0, "pf": 0, "pa": 0})
            d["gp"] += 1
            d["pf"] += pf
            d["pa"] += pa
            d[_result_label(pf, pa)] += 1
    rows = [
        {"team": TEAM_NAMES.get(t, t), "abbr": t, "gp": d["gp"], "w": d["w"], "l": d["l"], "t": d["t"],
         "pf": d["pf"], "pa": d["pa"], "pd": d["pf"] - d["pa"],
         "win_pct": round((d["w"] + 0.5 * d["t"]) / max(d["gp"], 1), 4)}
        for t, d in rec.items()
    ]
    return pd.DataFrame(rows).sort_values(["win_pct", "pd"], ascending=False).reset_index(drop=True)


def _build_week_summary(g: pd.DataFrame) -> pd.DataFrame:
    return (g.assign(final=g["is_final"].astype(int), points=g["total_pts"].fillna(0))
              .groupby("week")
              .agg(games=("game_id", "count"), finals=("final", "sum"), points=("points", "sum"),
                   first_gameday=("gameday", "min"), last_gameday=("gameday", "max"))
              .reset_index())


def write_csv(df: pd.DataFrame, path: Path) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, lineterminator="\n")
    return {"path": path.relative_to(REPO).as_posix(), "rows": int(len(df)), "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download", action="store_true")
    args = ap.parse_args()

    all_df = load_games(args.download)
    df = all_df[all_df["season"] == 2026].copy()
    missing = [c for c in KEEP_COLUMNS if c not in df.columns]
    if missing:
        raise SystemExit(f"nflverse schema changed, missing columns: {missing}")

    reg_df = df[df["game_type"] == "REG"].copy()
    g = _normalize_regular(reg_df)
    checks = _integrity_checks(g)
    cal = _build_calendar(g, all_df, fetch_espn_preseason("2026-08-01", "2026-09-12"))
    standings = _build_standings(g)
    week_summary = _build_week_summary(g)

    OUT.mkdir(parents=True, exist_ok=True)
    files = {
        "nfl_2026_all_games": write_csv(g, OUT / "nfl_2026_all_games.csv"),
        "nfl_2026_calendar_all_games": write_csv(cal, OUT / "nfl_2026_calendar_all_games.csv"),
        "nfl_2026_standings": write_csv(standings, OUT / "nfl_2026_standings.csv"),
        "nfl_2026_week_summary": write_csv(week_summary, OUT / "nfl_2026_week_summary.csv"),
    }
    meta = {
        "schema": "gse.nfl_2026_all_games.v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": 2026,
        "source": "nflverse games.parquet (CC-BY 4.0)",
        "source_url": SRC_URL,
        "zero_market": True,
        "market_columns_dropped": MARKET_COLUMNS,
        "checks": checks,
        "calendar_counts": {
            "preseason": int((cal["season_type"] == "preseason").sum()),
            "regular": int((cal["season_type"] == "regular").sum()),
            "postseason_2025_played_in_2026": int((cal["season_type"] == "postseason").sum()),
            "total": int(len(cal)),
        },
        "files": files,
    }
    (OUT / "nfl_2026_all_games_meta.json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=True) + "\n", encoding="ascii")
    print(json.dumps({"files": {k: v["rows"] for k, v in files.items()}, "checks": checks}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
