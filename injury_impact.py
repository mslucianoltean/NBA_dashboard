import json
import os
import time
import urllib.request
from pathlib import Path

import pandas as pd

try:
    from nba_api.stats.endpoints import LeagueDashPlayerStats
except ImportError:
    LeagueDashPlayerStats = None

CACHE_DIR = Path("cache_injuries")
CACHE_DIR.mkdir(exist_ok=True)

APPS_SCRIPT_URL = os.getenv("APPS_SCRIPT_URL", "").strip()
API_TOKEN = os.getenv("APPS_SCRIPT_TOKEN", "").strip()

TEAM_NAME_TO_ABBR = {
    "Atlanta Hawks": "ATL", "Boston Celtics": "BOS", "Brooklyn Nets": "BKN",
    "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI", "Cleveland Cavaliers": "CLE",
    "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GSW", "Houston Rockets": "HOU", "Indiana Pacers": "IND",
    "Los Angeles Clippers": "LAC", "Los Angeles Lakers": "LAL", "Memphis Grizzlies": "MEM",
    "Miami Heat": "MIA", "Milwaukee Bucks": "MIL", "Minnesota Timberwolves": "MIN",
    "New Orleans Pelicans": "NOP", "New York Knicks": "NYK", "Oklahoma City Thunder": "OKC",
    "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX",
    "Portland Trail Blazers": "POR", "Sacramento Kings": "SAC", "San Antonio Spurs": "SAS",
    "Toronto Raptors": "TOR", "Utah Jazz": "UTA", "Washington Wizards": "WAS",
}


def fetch_injuries():
    url = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _prev_season(season):
    try:
        year = int(season[:4])
        return f"{year - 1}-{str(year)[-2:]}"
    except Exception:
        return "2025-26"


def fetch_player_stats_optional(season):
    if LeagueDashPlayerStats is None:
        return None

    # 1. Cache local recent (dacă există)
    for cand_season in [season, _prev_season(season)]:
        cache = CACHE_DIR / f"player_stats_{cand_season.replace('-', '_')}.csv"
        if cache.exists():
            try:
                df = pd.read_csv(cache)
                if df is not None and not df.empty:
                    print(f"  [cache] player stats {cand_season}: {len(df)} jucatori")
                    return df
            except Exception:
                pass

    # 2. Încercări scurte pe nba_api (ca să nu ardă 2+ minute pe timeout)
    headers = {
        "Host": "stats.nba.com",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nba.com/",
        "Origin": "https://www.nba.com",
        "x-nba-stats-origin": "stats",
        "x-nba-stats-token": "true",
    }

    for try_season in [season, _prev_season(season)]:
        for attempt in range(2):
            try:
                print(f"  [fetch] nba_api {try_season} (incercarea {attempt + 1}/2)...")
                stats = LeagueDashPlayerStats(
                    season=try_season,
                    per_mode_detailed="PerGame",
                    timeout=12,
                    headers=headers,
                )
                df = stats.get_data_frames()[0]
                if df is not None and not df.empty:
                    cache = CACHE_DIR / f"player_stats_{try_season.replace('-', '_')}.csv"
                    df.to_csv(cache, index=False, compression=None)
                    print(f"  [ok] {try_season}: {len(df)} jucatori")
                    return df
            except Exception as e:
                print(f"  [warn] {try_season} #{attempt + 1}: {e}")
                time.sleep(1.5)

    print("  [fallback] stats.nba.com indisponibil; folosesc estimare ESPN.")
    return None


def normalize_name(name):
    return str(name).lower().strip()


def compute_factor(mpg, gp):
    if gp < 3:
        return 0.0
    if mpg < 10:
        return 0.10
    elif mpg < 20:
        return 0.20
    elif mpg < 30:
        return 0.30
    else:
        return 0.40


def push_injuries_to_sheets(df_team, updated_utc):
    if not APPS_SCRIPT_URL:
        print("[!] APPS_SCRIPT_URL nu este setat. Sar peste push catre Sheet4.")
        return

    records = []
    for _, r in df_team.iterrows():
        records.append({
            "team": str(r["team"]).strip().upper(),
            "team_full": str(r["team_full"]).strip(),
            "injury_impact": float(r["injury_impact"]),
            "n_out": int(r["n_out"]),
            "n_d2d": int(r["n_d2d"]),
            "updated_utc": updated_utc,
        })

    url = APPS_SCRIPT_URL
    if API_TOKEN:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}token={API_TOKEN}"

    payload = json.dumps({"teams": records}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        body = resp.read().decode("utf-8")
        print(f"[push] Sheet4 response: {body}")


def main():
    print("[*] Fetch ESPN injuries...")
    data = fetch_injuries()
    ts = data.get("timestamp", "")
    season = data.get("season", {}).get("displayName", "2026-27")
    teams_data = data.get("injuries", [])
    print(f"  Sezon: {season} | Echipe: {len(teams_data)}")

    print(f"[*] Fetch NBA player stats ({season})...")
    stats = fetch_player_stats_optional(season)

    lookup = {}
    if stats is not None and "PLAYER_NAME" in stats.columns:
        stats["_key"] = stats["PLAYER_NAME"].map(normalize_name)
        lookup = stats.set_index("_key").to_dict("index")

    team_rows = []
    for team in teams_data:
        team_name = team.get("displayName", "")
        team_abbr = TEAM_NAME_TO_ABBR.get(team_name, team_name[:3].upper())

        total_impact = 0.0
        out_count = 0
        d2d_count = 0

        for inj in team.get("injuries", []):
            athlete = inj.get("athlete", {})
            name = athlete.get("displayName", "")
            status = inj.get("status", "")
            if status not in ("Out", "Day-To-Day"):
                continue

            player = lookup.get(normalize_name(name)) if lookup else None
            if player is not None:
                ppg = float(player.get("PTS", 0) or 0)
                mpg = float(player.get("MIN", 0) or 0)
                gp = float(player.get("GP", 0) or 0)
                factor = compute_factor(mpg, gp)
                if factor <= 0:
                    continue
                impact_raw = ppg * factor
                if status == "Out":
                    total_impact += impact_raw
                    out_count += 1
                else:
                    total_impact += impact_raw * 0.5
                    d2d_count += 1
            else:
                # Estimare simplă când lipsește stats.nba.com
                if status == "Out":
                    total_impact += 6.0
                    out_count += 1
                else:
                    total_impact += 3.0
                    d2d_count += 1

        team_rows.append({
            "team": team_abbr,
            "team_full": team_name,
            "injury_impact": round(total_impact, 2),
            "n_out": out_count,
            "n_d2d": d2d_count,
        })

    df_team = pd.DataFrame(team_rows).sort_values("injury_impact", ascending=False)
    df_team.to_csv("injury_impact.csv", index=False, compression=None)
    print(f"[*] Salvat: injury_impact.csv ({len(df_team)} echipe)")

    push_injuries_to_sheets(df_team, ts)


if __name__ == "__main__":
    main()
