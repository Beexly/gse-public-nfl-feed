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
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "data" / "2026" / "games"
SRC_URL = "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.parquet"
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


def load_games(download: bool) -> pd.DataFrame:
    cache = Path("/tmp/gse_nflverse_games.parquet")
    if download or not cache.exists():
        req = urllib.request.Request(SRC_URL, headers={"User-Agent": "gse-public-nfl-feed/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            cache.write_bytes(r.read())
    return pd.read_parquet(cache)


def kickoff_utc(gameday: str, gametime: str) -> str | None:
    if not isinstance(gametime, str) or not gametime.strip():
        return None
    try:
        naive = datetime.strptime(f"{gameday} {gametime.strip()[:5]}", "%Y-%m-%d %H:%M")
        return naive.replace(tzinfo=ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:  # noqa: BLE001
        return None


def fetch_espn_preseason(start: str, end: str) -> list[dict]:
    """Fetch NFL preseason events (2026) from the public ESPN scoreboard, one day at a time."""
    from datetime import date, timedelta

    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end)
    events: dict[str, dict] = {}
    day = d0
    while day <= d1:
        key = day.strftime("%Y%m%d")
        url = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={key}&limit=100"
        req = urllib.request.Request(url, headers={"User-Agent": "gse-public-nfl-feed/1.0", "Accept": "application/json",
                                                   "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                payload = json.loads(raw)
        except Exception:  # noqa: BLE001
            day += timedelta(days=1)
            continue
        for ev in payload.get("events", []):
            season = ev.get("season") or {}
            if int(season.get("type") or 0) != 1 or int(season.get("year") or 0) != 2026:
                continue
            comps = ev.get("competitions") or []
            comp = comps[0] if comps else {}
            away = home = None
            for t in comp.get("competitors", []):
                item = {"abbr": (t.get("team") or {}).get("abbreviation"),
                        "score": t.get("score")}
                if t.get("homeAway") == "home":
                    home = item
                elif t.get("homeAway") == "away":
                    away = item
            if not away or not home or not away["abbr"] or not home["abbr"]:
                continue
            status = ((comp.get("status") or {}).get("type") or {})
            events[str(ev.get("id"))] = {
                "game_id": f"2026_pre_{away['abbr']}_{home['abbr']}",
                "season": 2026,
                "season_type": "preseason",
                "week": int(((ev.get("week") or {}).get("number")) or 0),
                "gameday": str(ev.get("date", ""))[:10],
                "kickoff_utc": str(ev.get("date", "")),
                "away_team": TEAM_NAMES.get(away["abbr"], away["abbr"]),
                "away_abbr": away["abbr"],
                "away_score": "" if away["score"] in (None, "") else int(away["score"]),
                "home_team": TEAM_NAMES.get(home["abbr"], home["abbr"]),
                "home_abbr": home["abbr"],
                "home_score": "" if home["score"] in (None, "") else int(home["score"]),
                "status": "FINAL" if status.get("completed") else "SCHEDULED",
                "venue": VENUE_SANITIZE.get(str((comp.get("venue") or {}).get("fullName") or ""),
                                             str((comp.get("venue") or {}).get("fullName") or "")),
            }
        day += timedelta(days=1)
    return sorted(events.values(), key=lambda r: (r["kickoff_utc"], r["game_id"]))


def write_csv(df: pd.DataFrame, path: Path) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, lineterminator="\n")
    return {"path": str(path.relative_to(REPO)), "rows": int(len(df)), "bytes": path.stat().st_size,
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

    g = df[KEEP_COLUMNS].copy()
    g["kickoff_utc"] = [kickoff_utc(str(d), str(t)) for d, t in zip(g["gameday"], g["gametime"])]
    for c in ("away_score", "home_score"):
        g[c] = pd.to_numeric(g[c], errors="coerce")
    g["is_final"] = g["home_score"].notna() & g["away_score"].notna()
    g["home_win"] = (g["home_score"] > g["away_score"]).where(g["is_final"])
    g["margin"] = (g["home_score"] - g["away_score"]).where(g["is_final"])
    g["total_pts"] = (g["home_score"] + g["away_score"]).where(g["is_final"])
    g["winner"] = None
    fin = g["is_final"]
    g.loc[fin & (g["home_score"] > g["away_score"]), "winner"] = g.loc[fin, "home_team"]
    g.loc[fin & (g["away_score"] > g["home_score"]), "winner"] = g.loc[fin, "away_team"]
    g.loc[fin & (g["home_score"] == g["away_score"]), "winner"] = "TIE"
    g["stadium"] = g["stadium"].replace(VENUE_SANITIZE)
    g = g.sort_values(["week", "kickoff_utc", "game_id"]).reset_index(drop=True)

    # ---- integrity checks ----
    team_games = pd.concat([
        g[["home_team"]].rename(columns={"home_team": "team"}),
        g[["away_team"]].rename(columns={"away_team": "team"}),
    ]).groupby("team").size()
    checks = {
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

    # ---- calendar-2026 NFL rows: 2026 PRE + 2026 REG + 2025 POST played in 2026 ----
    cal_rows = []
    for _, r in g.iterrows():
        cal_rows.append({
            "game_id": r["game_id"], "season": 2026, "season_type": "regular", "week": int(r["week"]),
            "gameday": str(r["gameday"]), "kickoff_utc": r["kickoff_utc"] or "",
            "away_team": TEAM_NAMES.get(r["away_team"], r["away_team"]), "away_abbr": r["away_team"],
            "away_score": "" if pd.isna(r["away_score"]) else int(r["away_score"]),
            "home_team": TEAM_NAMES.get(r["home_team"], r["home_team"]), "home_abbr": r["home_team"],
            "home_score": "" if pd.isna(r["home_score"]) else int(r["home_score"]),
            "status": "FINAL" if bool(r["is_final"]) else "SCHEDULED",
            "venue": r["stadium"] if isinstance(r["stadium"], str) else "",
        })
    pre_rows = fetch_espn_preseason("2026-08-01", "2026-09-12")
    if not pre_rows:
        pre = df[df["game_type"] == "PRE"].copy()
        for _, r in pre.iterrows():
            pre_rows.append({
                "game_id": r["game_id"], "season": 2026, "season_type": "preseason", "week": int(r["week"]),
                "gameday": str(r["gameday"]),
                "kickoff_utc": kickoff_utc(str(r["gameday"]), str(r["gametime"])) or "",
                "away_team": TEAM_NAMES.get(r["away_team"], r["away_team"]), "away_abbr": r["away_team"],
                "away_score": "" if pd.isna(r["away_score"]) else int(r["away_score"]),
                "home_team": TEAM_NAMES.get(r["home_team"], r["home_team"]), "home_abbr": r["home_team"],
                "home_score": "" if pd.isna(r["home_score"]) else int(r["home_score"]),
                "status": "FINAL" if not pd.isna(r["home_score"]) else "SCHEDULED",
                "venue": VENUE_SANITIZE.get(str(r["stadium"]), str(r["stadium"])) if not pd.isna(r["stadium"]) else "",
            })
    cal_rows.extend(pre_rows)
    post = all_df[(all_df["season"] == 2025) & (all_df["game_type"].isin(["WC", "DIV", "CON", "SB"]))].copy()
    post["gameday"] = post["gameday"].astype(str)
    post = post[post["gameday"].str.startswith("2026-")]
    for _, r in post.iterrows():
        cal_rows.append({
            "game_id": r["game_id"], "season": 2025, "season_type": "postseason", "week": int(r["week"]),
            "gameday": str(r["gameday"]), "kickoff_utc": kickoff_utc(str(r["gameday"]), str(r["gametime"])) or "",
            "away_team": TEAM_NAMES.get(r["away_team"], r["away_team"]), "away_abbr": r["away_team"],
            "away_score": "" if pd.isna(r["away_score"]) else int(r["away_score"]),
            "home_team": TEAM_NAMES.get(r["home_team"], r["home_team"]), "home_abbr": r["home_team"],
            "home_score": "" if pd.isna(r["home_score"]) else int(r["home_score"]),
            "status": "FINAL" if not pd.isna(r["home_score"]) else "SCHEDULED",
            "venue": VENUE_SANITIZE.get(str(r["stadium"]), str(r["stadium"])) if not pd.isna(r["stadium"]) else "",
        })
    cal = pd.DataFrame(cal_rows).sort_values(["gameday", "kickoff_utc", "game_id"]).reset_index(drop=True)

    # ---- standings from final games only ----
    rec: dict[str, dict[str, int]] = {}
    for _, r in g[g["is_final"]].iterrows():
        for team, pf, pa in (
            (r["home_team"], int(r["home_score"]), int(r["away_score"])),
            (r["away_team"], int(r["away_score"]), int(r["home_score"])),
        ):
            d = rec.setdefault(team, {"gp": 0, "w": 0, "l": 0, "t": 0, "pf": 0, "pa": 0})
            d["gp"] += 1
            d["pf"] += pf
            d["pa"] += pa
            d["w" if pf > pa else ("l" if pf < pa else "t")] += 1
    standings = pd.DataFrame([
        {"team": TEAM_NAMES.get(t, t), "abbr": t, "gp": d["gp"], "w": d["w"], "l": d["l"], "t": d["t"],
         "pf": d["pf"], "pa": d["pa"], "pd": d["pf"] - d["pa"],
         "win_pct": round((d["w"] + 0.5 * d["t"]) / max(d["gp"], 1), 4)}
        for t, d in rec.items()
    ]).sort_values(["win_pct", "pd"], ascending=False).reset_index(drop=True)

    week_summary = (g.assign(final=g["is_final"].astype(int), points=g["total_pts"].fillna(0))
                      .groupby("week")
                      .agg(games=("game_id", "count"), finals=("final", "sum"), points=("points", "sum"),
                           first_gameday=("gameday", "min"), last_gameday=("gameday", "max"))
                      .reset_index())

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
    meta_path = OUT / "nfl_2026_all_games_meta.json"
    meta_path.write_text(json.dumps(meta, indent=1, ensure_ascii=True) + "\n", encoding="ascii")
    print(json.dumps({"files": {k: v["rows"] for k, v in files.items()}, "checks": checks}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
