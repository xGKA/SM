import os
import json
import time
import re
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timezone

# ================= Core Settings =================
FRIENDS_PAGE_URL = os.getenv(
    "FRIENDS_PAGE_URL",
    "https://steamcommunity.com/profiles/76561199671450650/friends"
)

# Read webhook securely from environment variable / GitHub / Fly secrets
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

# State file used to persist active sessions across runs (e.g., GitHub Actions)
STATE_FILE = os.getenv("STATE_FILE", "state.json")

# Run a single check and exit when RUN_ONCE is enabled ("1", "true", "yes")
RUN_ONCE = os.getenv("RUN_ONCE", "").strip().lower() in ("1", "true", "yes")

# Check interval in seconds (used when not running in RUN_ONCE mode)
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "60"))

# Show online & in-game lists inside Discord embeds as well
SHOW_STATUS_LISTS_IN_DISCORD = True

# Embed Colors (Decimal)
COLOR_GREEN = 3066993     # Game Started
COLOR_RED = 15158332      # Game Closed
COLOR_AMBER = 15105570    # Switched Game
# =================================================

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9"
}


def load_active_sessions(state_path):
    if not os.path.exists(state_path):
        return {}
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        sessions = {}
        for key, item in raw.items():
            start_str = item.get("start_time")
            try:
                start_dt = datetime.fromisoformat(start_str) if start_str else datetime.now()
            except ValueError:
                start_dt = datetime.now()
            sessions[key] = {
                "name": item.get("name", key),
                "game": item.get("game", "Unknown Game"),
                "url": item.get("url", ""),
                "start_time": start_dt
            }
        return sessions
    except Exception as e:
        print(f"[State Warning] Failed to load {state_path}: {e}")
        return {}


def save_active_sessions(state_path, sessions):
    serializable = {}
    for key, item in sessions.items():
        start_dt = item["start_time"]
        serializable[key] = {
            "name": item["name"],
            "game": item["game"],
            "url": item["url"],
            "start_time": start_dt.isoformat() if isinstance(start_dt, datetime) else str(start_dt)
        }
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(serializable, f, ensure_ascii=False, indent=2)


def send_discord_embed(title, fields, color):
    if not DISCORD_WEBHOOK_URL:
        print("[Discord Warning] DISCORD_WEBHOOK_URL is not set.")
        return

    payload = {
        "embeds": [
            {
                "title": title,
                "color": color,
                "fields": fields,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "footer": {"text": "Steam Friends Activity Monitor"}
            }
        ]
    }
    try:
        res = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=15)
        if res.status_code not in (200, 204):
            print(f"[Discord Warning] Status code: {res.status_code}")
    except Exception as e:
        print(f"[Discord Error] {e}")


def format_duration(seconds):
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0:
        parts.append(f"{minutes}m")
    if secs > 0 or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def fetch_friends_status():
    """
    Scrapes the public Steam friends page and returns:
    - ingame: dict of friends currently in-game
    - total_blocks: total friend cards found
    - online_friends: list of dicts for friends currently online (including in-game / away / snooze, excluding offline)
    """
    ingame = {}
    online_friends = []
    total_blocks = 0

    try:
        res = requests.get(FRIENDS_PAGE_URL, headers=HEADERS, timeout=15)
        if res.status_code != 200:
            print(f"[Steam Warning] HTTP status code: {res.status_code}")
            return ingame, total_blocks, online_friends

        soup = BeautifulSoup(res.text, "html.parser")
        friend_blocks = soup.select(".friend_block_v2")
        total_blocks = len(friend_blocks)

        for block in friend_blocks:
            classes = [c.lower() for c in block.get("class", [])]
            is_ingame = "in-game" in classes
            is_offline = "offline" in classes
            is_online = is_ingame or ("online" in classes) or (not is_offline and any(c in classes for c in ("away", "snooze")))

            name_el = block.select_one(".friend_block_content")
            if not name_el:
                continue

            raw_lines = [line.strip() for line in name_el.get_text("\n").splitlines() if line.strip()]
            if not raw_lines:
                continue

            friend_name = raw_lines[0]
            status_text = " ".join(raw_lines[1:]) if len(raw_lines) > 1 else ""

            game_el = block.select_one(".friend_game_block, .friend_last_online_text")
            game_detail = game_el.get_text(" ", strip=True) if game_el else status_text

            steam_id_attr = block.get("data-steamid")
            profile_link = block.select_one("a.friend_block_overlay")
            profile_url = profile_link.get("href", "") if profile_link else ""
            friend_key = steam_id_attr or profile_url or friend_name

            if is_ingame or ("in-game" in status_text.lower()):
                is_online = True
                clean_game = re.sub(r"\s+", " ", game_detail).strip()
                clean_game = re.sub(r"^In-Game\s*[-:]?\s*", "", clean_game, flags=re.IGNORECASE).strip()
                if not clean_game:
                    clean_game = "Unknown Game (In-Game)"

                ingame[friend_key] = {
                    "name": friend_name,
                    "game": clean_game,
                    "url": profile_url
                }
                online_friends.append({"name": friend_name, "detail": clean_game, "in_game": True})

            elif is_online:
                clean_status = re.sub(r"\s+", " ", game_detail).strip() or "Online"
                online_friends.append({"name": friend_name, "detail": clean_status, "in_game": False})

        online_only_names = [f["name"] for f in online_friends if not f["in_game"]]
        ingame_lines = [f"{info['name']} ({info['game']})" for info in ingame.values()]

        print("-" * 50)
        print(f"[Status] Total: {total_blocks} | Online: {len(online_friends)} | In-game: {len(ingame)}")
        print("  Online  :", ", ".join(online_only_names) if online_only_names else "")
        print("  In-game :", ", ".join(ingame_lines) if ingame_lines else "")

    except Exception as e:
        print(f"[Scraper Error] {e}")

    return ingame, total_blocks, online_friends


def append_status_fields(fields, online_friends, ingame_friends):
    if SHOW_STATUS_LISTS_IN_DISCORD:
        online_only_names = [f"`{f['name']}`" for f in online_friends if not f["in_game"]]
        ingame_items = [f"`{info['name']}` (*{info['game']}*)" for info in ingame_friends.values()]

        online_val = ", ".join(online_only_names) if online_only_names else "\u200b"
        ingame_val = "\n".join(ingame_items) if ingame_items else "\u200b"

        if len(online_val) > 1024:
            online_val = online_val[:1020] + "..."
        if len(ingame_val) > 1024:
            ingame_val = ingame_val[:1020] + "..."

        fields.append({"name": f"Online ({len(online_only_names)})", "value": online_val, "inline": False})
        fields.append({"name": f"In-Game ({len(ingame_items)})", "value": ingame_val, "inline": False})
    return fields


def run_check(active_sessions):
    ingame_friends, _, online_friends = fetch_friends_status()
    current_keys = set(ingame_friends.keys())
    changed = False

    # 1. Check newly started games or game switches
    for key, info in ingame_friends.items():
        name = info["name"]
        game_name = info["game"]
        profile_url = info["url"]
        account_display = f"[{name}]({profile_url})" if profile_url else name

        if key not in active_sessions:
            now = datetime.now()
            active_sessions[key] = {
                "name": name,
                "game": game_name,
                "url": profile_url,
                "start_time": now
            }
            changed = True
            time_str = now.strftime("%Y-%m-%d | %I:%M:%S %p")
            fields = [
                {"name": "Account", "value": account_display, "inline": True},
                {"name": "Game", "value": f"`{game_name}`", "inline": True},
                {"name": "Started At", "value": time_str, "inline": False}
            ]
            send_discord_embed(
                "🟢 Game Started",
                append_status_fields(fields, online_friends, ingame_friends),
                COLOR_GREEN
            )
            print(f"[+] {name} launched {game_name} at {time_str}")

        elif active_sessions[key]["game"] != game_name:
            old = active_sessions[key]
            now = datetime.now()
            duration = format_duration((now - old["start_time"]).total_seconds())
            time_str = now.strftime("%Y-%m-%d | %I:%M:%S %p")
            old_display = f"[{old['name']}]({old['url']})" if old["url"] else old["name"]

            end_fields = [
                {"name": "Account", "value": old_display, "inline": True},
                {"name": "Previous Game", "value": f"`{old['game']}`", "inline": True},
                {"name": "Approx. Duration", "value": f"`{duration}`", "inline": True},
                {"name": "Switched At", "value": time_str, "inline": False}
            ]
            send_discord_embed(
                "🟠 Game Closed (Switched)",
                append_status_fields(end_fields, online_friends, ingame_friends),
                COLOR_AMBER
            )

            active_sessions[key] = {
                "name": name,
                "game": game_name,
                "url": profile_url,
                "start_time": now
            }
            changed = True
            start_fields = [
                {"name": "Account", "value": account_display, "inline": True},
                {"name": "New Game", "value": f"`{game_name}`", "inline": True},
                {"name": "Started At", "value": time_str, "inline": False}
            ]
            send_discord_embed(
                "🟢 Game Started",
                append_status_fields(start_fields, online_friends, ingame_friends),
                COLOR_GREEN
            )
            print(f"[~] {name} switched from {old['game']} ({duration}) to {game_name}")

    # 2. Check closed games
    stopped_keys = set(active_sessions.keys()) - current_keys
    for key in stopped_keys:
        session = active_sessions.pop(key)
        changed = True
        now = datetime.now()
        duration = format_duration((now - session["start_time"]).total_seconds())
        time_str = now.strftime("%Y-%m-%d | %I:%M:%S %p")
        account_display = f"[{session['name']}]({session['url']})" if session["url"] else session["name"]

        fields = [
            {"name": "Account", "value": account_display, "inline": True},
            {"name": "Game", "value": f"`{session['game']}`", "inline": True},
            {"name": "Approx. Duration", "value": f"`{duration}`", "inline": True},
            {"name": "Closed At", "value": time_str, "inline": False}
        ]
        send_discord_embed(
            "🔴 Game Closed",
            append_status_fields(fields, online_friends, ingame_friends),
            COLOR_RED
        )
        print(f"[-] {session['name']} closed {session['game']} | Duration: {duration}")

    if changed:
        save_active_sessions(STATE_FILE, active_sessions)


def main():
    if not DISCORD_WEBHOOK_URL:
        print("[ERROR] DISCORD_WEBHOOK_URL is missing! Set it in your environment or secrets.")
        return

    active_sessions = load_active_sessions(STATE_FILE)

    if RUN_ONCE:
        run_check(active_sessions)
        return

    print(f"Started monitoring all Steam friends (every {CHECK_INTERVAL}s)...")
    while True:
        run_check(active_sessions)
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
