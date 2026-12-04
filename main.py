import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlparse
import requests

# SteamID64 الخاص بحسابك
STEAM_ID = "76561199633006628"

STEAM_API_KEY = os.environ.get("STEAM_API_KEY", "").strip()
WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
RUN_ONCE = os.environ.get("RUN_ONCE", "").strip().lower() in ("1", "true", "yes")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "300"))
STATE_FILE = "state.json"

FRIEND_LIST_URL = "https://api.steampowered.com/ISteamUser/GetFriendList/v0001/"
PLAYER_SUMMARIES_URL = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v0002/"


def now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d | %I:%M:%S %p UTC")


def load_state() -> dict:
    default_state = {
        "active_games": {},
        "online_users": [],
        "online_in_game_names": [],
        "online_message_id": None,
    }
    if not os.path.exists(STATE_FILE):
        return default_state
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return default_state
        data.setdefault("active_games", {})
        data.setdefault("online_users", [])
        data.setdefault("online_in_game_names", [])
        data.setdefault("online_message_id", None)
        return data
    except Exception:
        return default_state


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def chunked(items: list[str], size: int = 100):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def fetch_friends_status() -> dict:
    if not STEAM_API_KEY:
        raise RuntimeError("STEAM_API_KEY is missing in environment variables.")

    resp = requests.get(
        FRIEND_LIST_URL,
        params={
            "key": STEAM_API_KEY,
            "steamid": STEAM_ID,
            "relationship": "friend",
        },
        timeout=20,
    )
    if resp.status_code == 401:
        raise RuntimeError("Invalid STEAM_API_KEY (401 Unauthorized).")
    if resp.status_code == 403:
        raise RuntimeError("Friends list is private or forbidden (403). Make sure Friends List is Public.")
    if resp.status_code == 429:
        print("[Steam Warning] Rate limited (429).")
        return {"total": 0, "online": [], "in_game": {}}
    resp.raise_for_status()

    friends_payload = resp.json().get("friendslist", {}).get("friends", [])
    friend_ids = [str(f.get("steamid")).strip() for f in friends_payload if f.get("steamid")]

    if not friend_ids:
        print("[Steam Info] Friend list is empty or private.")
        return {"total": 0, "online": [], "in_game": {}}

    players = []
    for batch in chunked(friend_ids, 100):
        s_resp = requests.get(
            PLAYER_SUMMARIES_URL,
            params={
                "key": STEAM_API_KEY,
                "steamids": ",".join(batch),
            },
            timeout=20,
        )
        if s_resp.status_code == 429:
            print("[Steam Warning] Player summaries rate limited (429).")
            break
        s_resp.raise_for_status()
        batch_players = s_resp.json().get("response", {}).get("players", [])
        players.extend(batch_players)

    total = len(friend_ids)
    online = []
    in_game = {}

    for p in players:
        sid = str(p.get("steamid", "")).strip()
        if not sid:
            continue
        name = (p.get("personaname") or sid).strip()
        game_name = (p.get("gameextrainfo") or "").strip()
        persona_state = int(p.get("personastate", 0) or 0)

        if game_name:
            in_game[sid] = {
                "name": name,
                "game": game_name,
            }
        elif persona_state != 0:
            # personastate > 0 يعني Online / Busy / Away / Snooze / Looking to trade / play
            online.append(name)

    online = sorted(set(online), key=lambda x: x.lower())
    return {"total": total, "online": online, "in_game": in_game}


def build_game_embed(
    title: str,
    color: int,
    account: str,
    game: str,
    timestamp_label: str,
    timestamp_val: str,
    online_list: list[str],
    in_game_map: dict,
) -> dict:
    online_preview = ", ".join(f"`{u}`" for u in online_list[:12])
    if len(online_list) > 12:
        online_preview += f" +{len(online_list) - 12} more"
    if not online_preview:
        online_preview = "—"

    in_game_lines = [
        f"`{info['name']}` (*{info['game']}*)"
        for info in in_game_map.values()
    ]
    in_game_preview = "\n".join(in_game_lines[:10]) if in_game_lines else "—"

    return {
        "username": "steam-logs",
        "embeds": [
            {
                "title": title,
                "color": color,
                "fields": [
                    {"name": "Account", "value": f"`{account}`", "inline": True},
                    {"name": "Game", "value": f"`{game}`", "inline": True},
                    {"name": timestamp_label, "value": timestamp_val, "inline": False},
                    {"name": f"Online ({len(online_list)})", "value": online_preview, "inline": False},
                    {"name": f"In-Game ({len(in_game_map)})", "value": in_game_preview, "inline": False},
                ],
                "footer": {"text": "Steam Friends Activity Monitor"},
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ],
    }


def build_online_roster_embed(online_list: list[str], in_game_map: dict, total: int, updated_at: str) -> dict:
    if online_list:
        roster_text = "\n".join(f"🔹 `{name}`" for name in online_list)
    else:
        roster_text = "*No friends currently idle online.*"

    playing_text = (
        ", ".join(f"`{info['name']}`" for info in in_game_map.values())
        if in_game_map
        else "None"
    )

    return {
        "username": "steam-logs",
        "embeds": [
            {
                "author": {"name": "LIVE PRESENCE SNAPSHOT"},
                "title": f"📡 Online Now ({len(online_list)}/{total})",
                "description": roster_text,
                "color": 0x38BDF8,
                "fields": [
                    {"name": "Currently In-Game", "value": playing_text, "inline": False},
                    {"name": "Last Sync", "value": f"`{updated_at}`", "inline": False},
                ],
                "footer": {"text": "Auto-edited every 5m • No alert spam"},
            }
        ],
    }


def post_new_webhook(payload: dict) -> dict | None:
    if not WEBHOOK_URL:
        print("[Info] DISCORD_WEBHOOK_URL is not set; skipping Discord POST.")
        return None
    sep = "&" if "?" in urlparse(WEBHOOK_URL).query else "?"
    url = f"{WEBHOOK_URL}{sep}wait=true"
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()
    try:
        return resp.json()
    except Exception:
        return None


def edit_webhook_message(message_id: str, payload: dict) -> bool:
    if not WEBHOOK_URL or not message_id:
        return False
    base_url = WEBHOOK_URL.split("?")[0].rstrip("/")
    edit_url = f"{base_url}/messages/{message_id}"
    body = {
        "embeds": payload.get("embeds", []),
        "components": [],
    }
    resp = requests.patch(edit_url, json=body, timeout=15)
    if resp.status_code == 404:
        return False
    resp.raise_for_status()
    return True


def sync_online_message(state: dict, online_list: list[str], in_game_map: dict, total: int, ts: str) -> bool:
    prev_online = state.get("online_users", [])
    prev_in_game_names = state.get("online_in_game_names", [])
    curr_in_game_names = sorted(
        {f"{info['name']} ({info['game']})" for info in in_game_map.values()},
        key=lambda x: x.lower(),
    )
    msg_id = state.get("online_message_id")
    changed = (prev_online != online_list) or (prev_in_game_names != curr_in_game_names)

    if not changed and msg_id:
        return False

    payload = build_online_roster_embed(online_list, in_game_map, total, ts)

    if msg_id:
        edited = edit_webhook_message(msg_id, payload)
        if edited:
            state["online_users"] = online_list
            state["online_in_game_names"] = curr_in_game_names
            print(f"[Discord] Edited online roster message ({msg_id}).")
            return True

    created = post_new_webhook(payload)
    if created and created.get("id"):
        state["online_message_id"] = str(created["id"])
        state["online_users"] = online_list
        state["online_in_game_names"] = curr_in_game_names
        print(f"[Discord] Created new online roster message ({state['online_message_id']}).")
        return True

    return False


def run_check() -> None:
    state = load_state()
    prev_games = state.get("active_games", {})
    status = fetch_friends_status()

    total = status["total"]
    online_list = status["online"]
    in_game_map = status["in_game"]
    ts = now_str()

    online_str = ", ".join(online_list) if online_list else ""
    in_game_str = ", ".join(f"{v['name']} ({v['game']})" for v in in_game_map.values())

    print("-" * 55)
    print(f"[Status] Total: {total} | Online: {len(online_list)} | In-game: {len(in_game_map)}")
    print(f"  Online  : {online_str}")
    print(f"  In-game : {in_game_str}")

    state_dirty = False

    # 1) تحديث رسالة المتصلين (تعديل فقط، بدون إرسال رسالة تنبيه جديدة)
    if sync_online_message(state, online_list, in_game_map, total, ts):
        state_dirty = True

    new_active_games = {}

    # 2) إرسال إشعارات الألعاب فقط لمن بدأ لعبة أو بدّل لعبة
    for friend_key, info in in_game_map.items():
        name = info["name"]
        game = info["game"]
        prev_entry = prev_games.get(friend_key)

        if not prev_entry:
            started_at = ts
            new_active_games[friend_key] = {
                "name": name,
                "game": game,
                "started_at": started_at,
            }
            payload = build_game_embed(
                title="🟢 Game Started",
                color=0x57F287,
                account=name,
                game=game,
                timestamp_label="Started At",
                timestamp_val=started_at,
                online_list=online_list,
                in_game_map=in_game_map,
            )
            post_new_webhook(payload)
            state_dirty = True

        elif prev_entry.get("game") != game:
            started_at = ts
            new_active_games[friend_key] = {
                "name": name,
                "game": game,
                "started_at": started_at,
            }
            payload = build_game_embed(
                title="🔄 Game Switched",
                color=0xFEE75C,
                account=name,
                game=game,
                timestamp_label="Switched At",
                timestamp_val=started_at,
                online_list=online_list,
                in_game_map=in_game_map,
            )
            post_new_webhook(payload)
            state_dirty = True
        else:
            new_active_games[friend_key] = prev_entry

    # 3) إرسال إشعار إغلاق اللعبة لمن خرج من اللعبة
    for friend_key, prev_entry in prev_games.items():
        if friend_key not in in_game_map:
            payload = build_game_embed(
                title="🔴 Game Closed",
                color=0xED4245,
                account=prev_entry.get("name", friend_key),
                game=prev_entry.get("game", "Unknown Game"),
                timestamp_label="Closed At",
                timestamp_val=ts,
                online_list=online_list,
                in_game_map=in_game_map,
            )
            post_new_webhook(payload)
            state_dirty = True

    if new_active_games != prev_games:
        state["active_games"] = new_active_games
        state_dirty = True

    if state_dirty or not os.path.exists(STATE_FILE):
        save_state(state)
        print("[State] state.json updated.")


def main() -> None:
    if RUN_ONCE:
        run_check()
        return

    while True:
        try:
            run_check()
        except Exception as e:
            print(f"[ERROR] {e}")
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
