#!/usr/bin/env python3
"""Additively refresh master_dataset.json and standings CSV from data/2026/games/.

Pure Python stdlib (zero third-party deps). Preserves backward-compatibility keys
consumed by Galaxy Sports Edge web clients:
  - tables.factual_2026_nfl_standings
  - tables.factual_2026_week11_scores
  - tables.factual_2026_week12_holiday_scores
  - factual_nfl_postgame.standings
  - factual_nfl_postgame.week11_scores
  - factual_nfl_postgame.week12_holiday_slate

Adds live factual fields:
  - window_tag (real intra-week bitemporal tag, e.g. WK16_SUN_EARLY)
  - tables.factual_2026_active_week_scores
  - factual_nfl_postgame.active_week_scores
  - factual_nfl_postgame.games_sha256

Zero-market rule: strictly factual scores, schedules, and standings only.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import pathlib
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
GAMES_DIR = REPO_ROOT / "data" / "2026" / "games"
CSV_DIR = REPO_ROOT / "data" / "2026" / "csv"
MASTER_PATH = REPO_ROOT / "data" / "2026" / "latest" / "master_dataset.json"
CANONICAL_PATH = REPO_ROOT / "dataset" / "gse_2026_nfl_postgame_master_dataset.json"
STANDINGS_CSV_PATH = CSV_DIR / "factual_2026_nfl_standings.csv"
ET = ZoneInfo("America/New_York")

AFC_EAST = "AFC East"
AFC_NORTH = "AFC North"
AFC_SOUTH = "AFC South"
AFC_WEST = "AFC West"
NFC_EAST = "NFC East"
NFC_NORTH = "NFC North"
NFC_SOUTH = "NFC South"
NFC_WEST = "NFC West"

DIVISION_ORDER = [
    AFC_EAST, AFC_NORTH, AFC_SOUTH, AFC_WEST,
    NFC_EAST, NFC_NORTH, NFC_SOUTH, NFC_WEST,
]

TEAM_META: dict[str, tuple[str, str, str]] = {
    "BUF": ("AFC", AFC_EAST, "Buffalo Bills"),
    "MIA": ("AFC", AFC_EAST, "Miami Dolphins"),
    "NE": ("AFC", AFC_EAST, "New England Patriots"),
    "NYJ": ("AFC", AFC_EAST, "New York Jets"),
    "BAL": ("AFC", AFC_NORTH, "Baltimore Ravens"),
    "CIN": ("AFC", AFC_NORTH, "Cincinnati Bengals"),
    "CLE": ("AFC", AFC_NORTH, "Cleveland Browns"),
    "PIT": ("AFC", AFC_NORTH, "Pittsburgh Steelers"),
    "HOU": ("AFC", AFC_SOUTH, "Houston Texans"),
    "IND": ("AFC", AFC_SOUTH, "Indianapolis Colts"),
    "JAX": ("AFC", AFC_SOUTH, "Jacksonville Jaguars"),
    "TEN": ("AFC", AFC_SOUTH, "Tennessee Titans"),
    "DEN": ("AFC", AFC_WEST, "Denver Broncos"),
    "KC": ("AFC", AFC_WEST, "Kansas City Chiefs"),
    "LAC": ("AFC", AFC_WEST, "Los Angeles Chargers"),
    "LV": ("AFC", AFC_WEST, "Las Vegas Raiders"),
    "DAL": ("NFC", NFC_EAST, "Dallas Cowboys"),
    "NYG": ("NFC", NFC_EAST, "New York Giants"),
    "PHI": ("NFC", NFC_EAST, "Philadelphia Eagles"),
    "WAS": ("NFC", NFC_EAST, "Washington Commanders"),
    "CHI": ("NFC", NFC_NORTH, "Chicago Bears"),
    "DET": ("NFC", NFC_NORTH, "Detroit Lions"),
    "GB": ("NFC", NFC_NORTH, "Green Bay Packers"),
    "MIN": ("NFC", NFC_NORTH, "Minnesota Vikings"),
    "ATL": ("NFC", NFC_SOUTH, "Atlanta Falcons"),
    "CAR": ("NFC", NFC_SOUTH, "Carolina Panthers"),
    "NO": ("NFC", NFC_SOUTH, "New Orleans Saints"),
    "TB": ("NFC", NFC_SOUTH, "Tampa Bay Buccaneers"),
    "ARI": ("NFC", NFC_WEST, "Arizona Cardinals"),
    "LA": ("NFC", NFC_WEST, "Los Angeles Rams"),
    "SEA": ("NFC", NFC_WEST, "Seattle Seahawks"),
    "SF": ("NFC", NFC_WEST, "San Francisco 49ers"),
}

DAY_ABBR = {
    "Monday": "Mon",
    "Tuesday": "Tue",
    "Wednesday": "Wed",
    "Thursday": "Thu",
    "Friday": "Fri",
    "Saturday": "Sat",
    "Sunday": "Sun",
}


def _read_csv(path: pathlib.Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _verify_games_meta(games_dir: pathlib.Path) -> dict:
    meta_path = games_dir / "nfl_2026_all_games_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("zero_market") is not True:
        raise ValueError("nfl_2026_all_games_meta.json must declare zero_market=true")
    checks = meta.get("checks", {})
    if checks.get("market_column_leaks", 1) != 0:
        raise ValueError("market_column_leaks must be 0")
    for name, info in meta.get("files", {}).items():
        path = REPO_ROOT / info["path"]
        if not path.is_file():
            raise FileNotFoundError(f"Missing games CSV for {name}: {path}")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != info["sha256"]:
            raise ValueError(f"SHA-256 mismatch for {name}: expected {info['sha256']}, got {actual}")
    return meta


def _format_time_et(gametime: str) -> str:
    raw = (gametime or "").strip()
    if len(raw) < 5 or ":" not in raw:
        return raw
    try:
        dt = datetime.strptime(raw[:5], "%H:%M")
        hour = dt.hour % 12 or 12
        suffix = "AM" if dt.hour < 12 else "PM"
        return f"{hour}:{dt.minute:02d}{suffix}"
    except ValueError:
        return raw


def _parse_optional_int(raw: str) -> int | None:
    text = (raw or "").strip()
    if not text or text.lower() == "nan":
        return None
    return int(float(text))


def _derive_window_tag(active_week: int, week_games: list[dict[str, str]]) -> str:
    """Compute a real bitemporal intra-week window tag from completed games."""
    finals = [g for g in week_games if g.get("is_final") == "True"]
    if not finals:
        return f"WK{active_week}_PRE"
    if len(finals) == len(week_games):
        return f"WK{active_week}_FINAL"

    def _sort_key(g: dict[str, str]) -> tuple[str, str, str]:
        return (g.get("gameday", ""), g.get("kickoff_utc", ""), g.get("game_id", ""))

    latest = max(finals, key=_sort_key)
    weekday = latest.get("weekday", "")
    gameday = latest.get("gameday", "")
    gametime = (latest.get("gametime") or "").strip()[:5]

    if gameday.endswith("-12-25"):
        slot = "CHR"
    elif weekday == "Wednesday":
        slot = "WED"
    elif weekday == "Thursday":
        slot = "TNF"
    elif weekday == "Friday":
        slot = "FRI"
    elif weekday == "Saturday":
        slot = "SAT"
    elif weekday == "Monday":
        slot = "MNF"
    elif weekday == "Sunday":
        if gametime >= "19:30":
            slot = "SNF"
        elif gametime >= "15:30":
            slot = "SUN_LATE"
        else:
            slot = "SUN_EARLY"
    else:
        slot = "POST_SUN"
    return f"WK{active_week}_{slot}"


def _build_standings(rows: list[dict[str, str]]) -> list[dict]:
    enriched: list[dict] = []
    for r in rows:
        abbr = r["abbr"].strip()
        if abbr not in TEAM_META:
            raise ValueError(f"Unknown NFL team abbreviation: {abbr}")
        conf, div, team = TEAM_META[abbr]
        wins = int(r["w"])
        losses = int(r["l"])
        ties = int(r["t"])
        pf = int(r["pf"])
        pa = int(r["pa"])
        pd_val = int(r["pd"])
        if pd_val != pf - pa:
            raise ValueError(f"Point differential mismatch for {abbr}: {pd_val} != {pf - pa}")
        gp = wins + losses + ties
        win_pct = round((wins + 0.5 * ties) / gp, 3) if gp > 0 else 0.0
        enriched.append({
            "team": team,
            "conference": conf,
            "division": div,
            "wins": wins,
            "losses": losses,
            "ties": ties,
            "win_pct": win_pct,
            "pf": pf,
            "pa": pa,
            "pd": pd_val,
        })

    if len(enriched) != 32:
        raise ValueError(f"Expected 32 standings teams, got {len(enriched)}")

    div_rank = {d: i for i, d in enumerate(DIVISION_ORDER)}
    enriched.sort(
        key=lambda x: (div_rank[x["division"]], -x["win_pct"], -x["pd"], x["team"])
    )
    return enriched


def _build_week_score_objects(active_week: int, week_games: list[dict[str, str]]) -> list[dict]:
    out: list[dict] = []
    ordered = sorted(
        week_games,
        key=lambda g: (g.get("kickoff_utc", ""), g.get("gameday", ""), g.get("game_id", "")),
    )
    for g in ordered:
        away_abbr = g["away_team"].strip()
        home_abbr = g["home_team"].strip()
        away_name = TEAM_META[away_abbr][2]
        home_name = TEAM_META[home_abbr][2]
        is_final = g.get("is_final") == "True"
        out.append({
            "week": active_week,
            "day": DAY_ABBR.get(g.get("weekday", ""), g.get("weekday", "")[:3]),
            "date": g["gameday"].strip(),
            "time_et": _format_time_et(g.get("gametime", "")),
            "status": "FINAL" if is_final else "SCHEDULED",
            "visitor": away_name,
            "visitor_pts": _parse_optional_int(g.get("away_score", "")) if is_final else None,
            "home": home_name,
            "home_pts": _parse_optional_int(g.get("home_score", "")) if is_final else None,
        })
    return out


def _write_standings_csv(standings: list[dict], path: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["conference,division,team,wins,losses,ties,pf,pa,pd"]
    for s in standings:
        lines.append(
            f"{s['conference']},{s['division']},{s['team']},{s['wins']},"
            f"{s['losses']},{s['ties']},{s['pf']},{s['pa']},{s['pd']}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="ascii")


def _build_upcoming_note(active_week: int, week_games: list[dict[str, str]]) -> str:
    finals = [g for g in week_games if g.get("is_final") == "True"]
    scheduled = [g for g in week_games if g.get("is_final") != "True"]
    if not scheduled:
        return f"Week {active_week} complete ({len(finals)}/{len(week_games)} finals recorded)."
    next_games = sorted(scheduled, key=lambda g: (g.get("kickoff_utc", ""), g.get("game_id", "")))
    first_date = next_games[0]["gameday"]
    return (
        f"Week {active_week} in progress ({len(finals)}/{len(week_games)} finals recorded; "
        f"{len(scheduled)} remaining from {first_date})."
    )


def refresh_master_dataset(
    games_dir: pathlib.Path = GAMES_DIR,
    master_path: pathlib.Path = MASTER_PATH,
    canonical_path: pathlib.Path = CANONICAL_PATH,
    standings_csv_path: pathlib.Path = STANDINGS_CSV_PATH,
    now_utc: datetime | None = None,
) -> dict:
    meta = _verify_games_meta(games_dir)
    all_games = _read_csv(games_dir / "nfl_2026_all_games.csv")
    raw_standings = _read_csv(games_dir / "nfl_2026_standings.csv")

    final_weeks = [int(g["week"]) for g in all_games if g.get("is_final") == "True"]
    if not final_weeks:
        raise ValueError("No final regular-season games found in nfl_2026_all_games.csv")
    active_week = max(final_weeks)
    week_games = [g for g in all_games if int(g["week"]) == active_week]
    window_tag = _derive_window_tag(active_week, week_games)

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    generated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    date_slug = now.astimezone(ET).strftime("%Y.%m.%d")

    existing = json.loads(master_path.read_text(encoding="utf-8"))
    standings = _build_standings(raw_standings)
    active_week_objs = _build_week_score_objects(active_week, week_games)

    standings_rows = [
        [
            s["conference"], s["division"], s["team"],
            str(s["wins"]), str(s["losses"]), str(s["ties"]),
            str(s["pf"]), str(s["pa"]), str(s["pd"]),
        ]
        for s in standings
    ]
    active_week_rows = [
        [
            str(g["week"]), g["day"], g["date"], g["time_et"], g["status"],
            g["visitor"],
            "" if g["visitor_pts"] is None else str(g["visitor_pts"]),
            g["home"],
            "" if g["home_pts"] is None else str(g["home_pts"]),
        ]
        for g in active_week_objs
    ]

    existing_tables = existing["tables"]
    tables = {
        "factual_2026_nfl_standings": {
            "source_url": "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.parquet",
            "as_of": generated_at,
            "columns": ["conference", "division", "team", "wins", "losses", "ties", "pf", "pa", "pd"],
            "rows": standings_rows,
        },
        "factual_2026_week11_scores": existing_tables["factual_2026_week11_scores"],
        "factual_2026_week12_holiday_scores": existing_tables["factual_2026_week12_holiday_scores"],
        "factual_2026_active_week_scores": {
            "source_url": "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.parquet",
            "as_of": generated_at,
            "columns": [
                "week", "day", "date", "time_et", "status",
                "visitor", "visitor_pts", "home", "home_pts",
            ],
            "rows": active_week_rows,
        },
    }

    games_sha256 = {name: info["sha256"] for name, info in sorted(meta["files"].items())}
    existing_fact = existing["factual_nfl_postgame"]
    factual_nfl_postgame = {
        "standings": standings,
        "week11_scores": existing_fact["week11_scores"],
        "week12_holiday_slate": existing_fact["week12_holiday_slate"],
        "active_week_scores": active_week_objs,
        "window_tag": window_tag,
        "games_sha256": games_sha256,
        "as_of": generated_at,
    }

    total_rows = sum(len(t["rows"]) for t in tables.values())
    updated = {
        "schema_version": f"{date_slug}-{window_tag.lower()}-v1",
        "generated_at_utc": generated_at,
        "entity": existing["entity"],
        "domain": existing["domain"],
        "nfl_season": 2026,
        "active_nfl_week": active_week,
        "window_tag": window_tag,
        "upcoming_slate_note": _build_upcoming_note(active_week, week_games),
        "governance_invariants": existing["governance_invariants"],
        "summary_counts": {
            "total_tables": len(tables),
            "total_rows": total_rows,
        },
        "tables": tables,
        "factual_nfl_postgame": factual_nfl_postgame,
    }

    _write_standings_csv(standings, standings_csv_path)
    rendered = json.dumps(updated, indent=2, ensure_ascii=True) + "\n"
    master_path.parent.mkdir(parents=True, exist_ok=True)
    canonical_path.parent.mkdir(parents=True, exist_ok=True)
    master_path.write_text(rendered, encoding="ascii")
    canonical_path.write_text(rendered, encoding="ascii")
    return updated


def main() -> int:
    ap = argparse.ArgumentParser(description="Refresh master_dataset.json additively from data/2026/games/")
    ap.parse_args()
    updated = refresh_master_dataset()
    print(json.dumps({
        "schema_version": updated["schema_version"],
        "generated_at_utc": updated["generated_at_utc"],
        "active_nfl_week": updated["active_nfl_week"],
        "window_tag": updated["window_tag"],
        "summary_counts": updated["summary_counts"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
