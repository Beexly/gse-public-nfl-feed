"""Validation for the all-2026 NFL games dataset (data/2026/games/)."""
import csv
import datetime
import hashlib
import json
import pathlib
from zoneinfo import ZoneInfo

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
GAMES_DIR = REPO_ROOT / "data" / "2026" / "games"

MARKET_COLUMNS = {
    "away_moneyline", "home_moneyline", "spread_line", "away_spread_odds",
    "home_spread_odds", "total_line", "under_odds", "over_odds",
}


def _rows(name):
    with (GAMES_DIR / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_all_2026_regular_season_games_complete():
    rows = _rows("nfl_2026_all_games.csv")
    assert len(rows) == 272
    assert len({r["game_id"] for r in rows}) == 272
    assert sorted({int(r["week"]) for r in rows}) == list(range(1, 19))
    assert all(r["season"] == "2026" and r["game_type"] == "REG" for r in rows)

    # 32 teams x 17 games each
    team_counts = {}
    for r in rows:
        for t in (r["away_team"], r["home_team"]):
            team_counts[t] = team_counts.get(t, 0) + 1
    assert len(team_counts) == 32
    assert set(team_counts.values()) == {17}

    # 224+ finals (weeks 1-15 baseline, advancing live each week) across 272 regular-season games
    finals = [r for r in rows if r["is_final"] == "True"]
    scheduled = [r for r in rows if r["is_final"] == "False"]
    assert len(finals) >= 224
    assert len(finals) + len(scheduled) == 272
    assert max(r["gameday"] for r in finals) >= "2026-12-25"
    if scheduled:
        assert min(r["gameday"] for r in scheduled) >= max(r["gameday"] for r in finals)


def test_zero_market_and_winner_integrity():
    rows = _rows("nfl_2026_all_games.csv")
    headers = set(rows[0].keys())
    assert not (headers & MARKET_COLUMNS)
    assert not any("odds" in h or "moneyline" in h or "spread" in h for h in headers)

    ties = 0
    for r in rows:
        if r["is_final"] != "True":
            assert r["away_score"] == "" or r["away_score"] == "nan"
            continue
        a, h = float(r["away_score"]), float(r["home_score"])
        assert float(r["margin"]) == h - a
        assert float(r["total_pts"]) == h + a
        if h == a:
            ties += 1
            assert r["winner"] == "TIE"
        else:
            assert r["winner"] == (r["home_team"] if h > a else r["away_team"])
    assert ties == 2

    # standings reconcile with finals: total wins == finals - ties
    finals_count = sum(1 for r in rows if r["is_final"] == "True")
    standings = _rows("nfl_2026_standings.csv")
    assert len(standings) == 32
    assert sum(int(s["w"]) for s in standings) == finals_count - ties
    assert all(int(s["pd"]) == int(s["pf"]) - int(s["pa"]) for s in standings)
    top = standings[0]
    assert int(top["w"]) >= 13


def test_calendar_2026_all_nfl_games():
    rows = _rows("nfl_2026_calendar_all_games.csv")
    assert len(rows) == 334
    assert len({r["game_id"] for r in rows}) == 334
    by_type = {}
    for r in rows:
        by_type[r["season_type"]] = by_type.get(r["season_type"], 0) + 1
    assert by_type == {"preseason": 49, "regular": 272, "postseason": 13}
    # every row is a calendar-2026 kickoff (UTC date) or a 2026 season game scheduled into Jan 2027
    for r in rows:
        assert r["gameday"].startswith(("2026-", "2027-01-"))
    # 2025 postseason played in Jan/Feb 2026 (Super Bowl 2025 season on 2026-02-08)
    post = [r for r in rows if r["season_type"] == "postseason"]
    assert {r["week"] for r in post} == {"19", "20", "21", "22"}
    sb = [r for r in post if r["week"] == "22"]
    assert len(sb) == 1
    assert sb[0]["gameday"] == "2026-02-08"


def test_calendar_preseason_et_dates_and_codes():
    rows = _rows("nfl_2026_calendar_all_games.csv")
    regular = [r for r in rows if r["season_type"] == "regular"]
    preseason = [r for r in rows if r["season_type"] == "preseason"]
    reg_abbr = {a for r in regular for a in (r["away_abbr"], r["home_abbr"])}
    pre_abbr = {a for r in preseason for a in (r["away_abbr"], r["home_abbr"])}
    assert pre_abbr <= reg_abbr
    assert "LAR" not in pre_abbr
    assert "WSH" not in pre_abbr
    et = ZoneInfo("America/New_York")
    for row in preseason:
        utc = datetime.datetime.fromisoformat(row["kickoff_utc"].replace("Z", "+00:00"))
        assert row["gameday"] == utc.astimezone(et).strftime("%Y-%m-%d")
        if row["status"] != "FINAL":
            assert row["away_score"] == ""
            assert row["home_score"] == ""
    for row in regular:
        assert row["game_id"].startswith("2026_")
        assert row["week"].isdigit()


def test_meta_sha256_matches_files():
    meta = json.loads((GAMES_DIR / "nfl_2026_all_games_meta.json").read_text(encoding="utf-8"))
    assert meta["zero_market"] is True
    assert meta["checks"]["games_total"] == 272
    assert meta["checks"]["games_final"] >= 224
    assert meta["checks"]["games_final"] + meta["checks"]["games_scheduled"] == 272
    assert meta["checks"]["market_column_leaks"] == 0
    assert meta["calendar_counts"] == {"preseason": 49, "regular": 272, "postseason_2025_played_in_2026": 13, "total": 334}
    for name, info in meta["files"].items():
        assert "\\" not in info["path"], f"Non-POSIX path separator in meta for {name}: {info['path']}"
        path = REPO_ROOT / info["path"]
        assert path.is_file(), name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == info["sha256"], name
        assert info["rows"] >= 18


def test_no_sportsbook_brand_tokens_in_games_data():
    banned = ("draft" + "kings", "fan" + "duel", "bet" + "mgm", "caes" + "ars", "pick" + "pack")
    for path in sorted(GAMES_DIR.glob("*")):
        text = path.read_text(encoding="utf-8").lower()
        assert not any(b in text for b in banned), path.name
