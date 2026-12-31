import argparse
import datetime as dt
import json
import os
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

HEADERS_BROWSER = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nba.com",
    "Referer": "https://www.nba.com/",
}

TEAM_ALIAS = {
    "NO": "NOP",
    "NOP": "NOP",
    "WSH": "WAS",
    "WAS": "WAS",
    "NY": "NYK",
    "NYK": "NYK",
    "UTAH": "UTA",
    "UTA": "UTA",
    "PHO": "PHX",
    "PHX": "PHX",
    "GS": "GSW",
    "GSW": "GSW",
    "SA": "SAS",
    "SAS": "SAS",
}


def norm_team(abbr: str) -> str:
    code = (abbr or "").strip().upper()
    return TEAM_ALIAS.get(code, code)


def http_get_json(url: str, headers: dict | None = None) -> dict | None:
    req = urllib.request.Request(url, headers=headers or HEADERS_BROWSER)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[WARN] GET failed {url}: {exc}")
        return None


def fetch_espn_finals(slate_us: str) -> list[dict]:
    compact = slate_us.replace("-", "")
    url = (
        "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
        f"scoreboard?dates={compact}"
    )
    data = http_get_json(url, {"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    if not data:
        return []

    out = []
    for ev in data.get("events") or []:
        status = (ev.get("status") or {}).get("type") or {}
        if not status.get("completed"):
            continue
        comps = ev.get("competitions") or []
        if not comps:
            continue
        away_abbr = home_abbr = ""
        away_score = home_score = None
        for c in comps[0].get("competitors") or []:
            abbr = norm_team((c.get("team") or {}).get("abbreviation") or "")
            score = c.get("score")
            if score is None:
                continue
            if c.get("homeAway") == "away":
                away_abbr = abbr
                away_score = int(float(score))
            elif c.get("homeAway") == "home":
                home_abbr = abbr
                home_score = int(float(score))
        if away_abbr and home_abbr and away_score is not None and home_score is not None:
            out.append(
                {
                    "slate_us": slate_us,
                    "away": away_abbr,
                    "home": home_abbr,
                    "final_away": away_score,
                    "final_home": home_score,
                }
            )
    return out


def fetch_nba_cdn_finals(slate_us: str) -> list[dict]:
    compact = slate_us.replace("-", "")
    url = (
        "https://cdn.nba.com/static/json/liveData/scoreboard/"
        f"scoreboard_{compact}.json"
    )
    data = http_get_json(url, HEADERS_BROWSER)
    if not data:
        return []

    games = ((data.get("scoreboard") or {}).get("games")) or []
    out = []
    for g in games:
        if int(g.get("gameStatus") or 0) != 3:
            continue
        away = norm_team((g.get("awayTeam") or {}).get("teamTricode") or "")
        home = norm_team((g.get("homeTeam") or {}).get("teamTricode") or "")
        away_score = (g.get("awayTeam") or {}).get("score")
        home_score = (g.get("homeTeam") or {}).get("score")
        if away and home and away_score is not None and home_score is not None:
            out.append(
                {
                    "slate_us": slate_us,
                    "away": away,
                    "home": home,
                    "final_away": int(away_score),
                    "final_home": int(home_score),
                }
            )
    return out


def get_candidate_slates(api_url: str, token: str, explicit_date: str | None) -> list[str]:
    if explicit_date:
        return [explicit_date.strip()]

    query = f"?token={urllib.parse.quote(token)}" if token else ""
    payload = http_get_json(f"{api_url}{query}", {"User-Agent": "Mozilla/5.0"})
    slates = set()
    if payload and payload.get("ok"):
        if payload.get("slate_us"):
            slates.add(str(payload["slate_us"]).lstrip("'").strip())
        for g in payload.get("games") or []:
            s = str(g.get("Slate_US") or "").lstrip("'").strip()
            if s:
                slates.add(s)

    now_et = dt.datetime.now(ZoneInfo("America/New_York"))
    slates.add((now_et - dt.timedelta(days=1)).strftime("%Y-%m-%d"))
    slates.add(now_et.strftime("%Y-%m-%d"))
    return sorted(slates)


def post_final_scores(api_url: str, token: str, scores: list[dict]) -> dict:
    sep = "&" if "?" in api_url else "?"
    url = f"{api_url}{sep}token={urllib.parse.quote(token)}" if token else api_url
    body = json.dumps({"mode": "final_scores", "scores": scores}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default="", help="Slate US (YYYY-MM-DD)")
    args = parser.parse_args()

    api_url = (
        os.environ.get("APPS_SCRIPT_URL") or os.environ.get("GAS_WEBAPP_URL") or ""
    ).strip()
    if not api_url:
        raise RuntimeError(
            "Lipsește APPS_SCRIPT_URL (sau GAS_WEBAPP_URL) din environment."
        )
    token = os.environ.get("GAS_API_TOKEN", "").strip()

    slates = get_candidate_slates(api_url, token, args.date or None)
    all_scores: dict[tuple[str, str, str], dict] = {}

    for slate in slates:
        rows = fetch_espn_finals(slate)
        if not rows:
            rows = fetch_nba_cdn_finals(slate)
        print(f"[INFO] {slate}: {len(rows)} meciuri finale găsite")
        for r in rows:
            all_scores[(r["slate_us"], r["away"], r["home"])] = r

    scores_list = list(all_scores.values())
    if not scores_list:
        print("[INFO] Niciun scor final de trimis.")
        return

    resp = post_final_scores(api_url, token, scores_list)
    print("[OK] Răspuns Apps Script:", resp)


if __name__ == "__main__":
    main()
