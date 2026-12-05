"""Multi-account SQLite persistence for FF7FS Personal Multiplayer Server.

Stores all players, sessions, friends, friend requests, block lists, recently met
players, direct/group chat messages, read markers, and privacy options in
`data/multiplayer.db` (WAL mode, thread-safe).

Backward compatible with legacy single-player `data/player.json`:
if `player.json` exists on first boot, it is imported as player 100001 so zero
existing progress is lost.
"""
import copy
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
DATA_DIR = os.environ.get("FF7FS_USERDATA_DIR") or os.path.join(PROJECT_ROOT, "userdata")
DB_PATH = os.path.join(DATA_DIR, "multiplayer.db")
SERVER_CONFIG_PATH = os.path.join(DATA_DIR, "server_config.json")

DEFAULT_SERVER_CONFIG = {
    "server_name": "FF7FS Personal Server",
    "server_password": "",           # Empty = open LAN/personal server; non-empty = requires password
    "max_players": 32,
    "matching_wait_seconds": 30,     # Pre-battle virtual lobby wait time for 2+ human players
    "queue_wait_seconds": 5,         # Solo matchmaking queue window when 2+ players are online
    "host_boot_delay_sec": 3.5,      # Delay before Guests connect to Host's UE4 ListenServer (UDP 7777)
    "new_account_unlock_all": False, # Anti-gacha progression: Shop/Box unlocked, Season Pass earned by playing
    "public_host": "",               # Optional LAN/Tailscale/public IP advertised to remote UE4 clients
    "listen_host_ip": "",            # Optional override for UE4 ListenServer IP sent to Guests
}

_lock = threading.RLock()
_conn = None
_config_cache = None
_config_mtime = None


def _now() -> int:
    return int(time.time())


def get_server_config() -> dict:
    global _config_cache, _config_mtime
    with _lock:
        os.makedirs(DATA_DIR, exist_ok=True)
        if not os.path.exists(SERVER_CONFIG_PATH):
            with open(SERVER_CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_SERVER_CONFIG, f, ensure_ascii=False, indent=2)
        try:
            mt = os.stat(SERVER_CONFIG_PATH).st_mtime_ns
        except OSError:
            mt = None
        if _config_cache is None or mt != _config_mtime:
            cfg = dict(DEFAULT_SERVER_CONFIG)
            try:
                with open(SERVER_CONFIG_PATH, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except Exception:
                pass
            _config_cache = cfg
            _config_mtime = mt
        return dict(_config_cache)


def check_server_password(supplied: str) -> bool:
    expected = (get_server_config().get("server_password") or "").strip()
    if not expected:
        return True
    return secrets.compare_digest(str(supplied or "").strip(), expected)


def _db() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            os.makedirs(DATA_DIR, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15.0)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA synchronous=NORMAL")
            _init_schema(_conn)
        return _conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            player_id       INTEGER PRIMARY KEY,
            uuid            TEXT UNIQUE,
            account_name    TEXT,
            password_hash   TEXT DEFAULT '',
            state_json      TEXT NOT NULL,
            online_status   INTEGER DEFAULT 0,
            preferred_status INTEGER DEFAULT 1,
            battle_mode_id  INTEGER DEFAULT 0,
            party_id        TEXT DEFAULT '',
            last_logout_at  INTEGER DEFAULT 0,
            options_json    TEXT DEFAULT '{}',
            created_at      INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sessions (
            session_id          TEXT PRIMARY KEY,
            player_id           INTEGER NOT NULL,
            native_session_id   TEXT UNIQUE NOT NULL,
            shared_security_key TEXT NOT NULL,
            shared_token        TEXT NOT NULL,
            client_ip           TEXT DEFAULT '',
            created_at          INTEGER NOT NULL,
            last_seen           INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS friends (
            player_id   INTEGER NOT NULL,
            friend_id   INTEGER NOT NULL,
            memo        TEXT DEFAULT '',
            created_at  INTEGER NOT NULL,
            PRIMARY KEY (player_id, friend_id)
        );

        CREATE TABLE IF NOT EXISTS friend_requests (
            requester_id INTEGER NOT NULL,
            requested_id INTEGER NOT NULL,
            is_new       INTEGER DEFAULT 1,
            created_at   INTEGER NOT NULL,
            PRIMARY KEY (requester_id, requested_id)
        );

        CREATE TABLE IF NOT EXISTS blocks (
            player_id   INTEGER NOT NULL,
            blocked_id  INTEGER NOT NULL,
            created_at  INTEGER NOT NULL,
            PRIMARY KEY (player_id, blocked_id)
        );

        CREATE TABLE IF NOT EXISTS recent_players (
            player_id       INTEGER NOT NULL,
            met_player_id   INTEGER NOT NULL,
            met_at          INTEGER NOT NULL,
            PRIMARY KEY (player_id, met_player_id)
        );

        CREATE TABLE IF NOT EXISTS chat_messages (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            msg_type    TEXT NOT NULL,
            sender_id   INTEGER NOT NULL,
            target_id   TEXT NOT NULL,
            body        TEXT NOT NULL,
            ts          INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_chat_target ON chat_messages (msg_type, target_id, ts);

        CREATE TABLE IF NOT EXISTS chat_reads (
            player_id    INTEGER NOT NULL,
            channel_key  TEXT NOT NULL,
            last_read_ts INTEGER NOT NULL,
            PRIMARY KEY (player_id, channel_key)
        );
        """
    )
    conn.commit()


# =============================================================================
# Accounts & Saves
# =============================================================================

def has_account(player_id: int) -> bool:
    with _lock:
        row = _db().execute("SELECT 1 FROM accounts WHERE player_id = ?", (int(player_id),)).fetchone()
        return row is not None


def ensure_account_with_state(player_id: int, uuid: str, state: dict, account_name: str = "") -> int:
    with _lock:
        conn = _db()
        row = conn.execute("SELECT player_id FROM accounts WHERE player_id = ?", (int(player_id),)).fetchone()
        if row is not None:
            return int(row["player_id"])
        conn.execute(
            """INSERT INTO accounts (player_id, uuid, account_name, state_json, online_status,
               preferred_status, battle_mode_id, party_id, last_logout_at, options_json, created_at)
               VALUES (?, ?, ?, ?, 0, 1, 0, '', 0, '{}', ?)""",
            (
                int(player_id),
                uuid or f"legacy-{player_id}",
                account_name or state.get("name", f"SOLDIER_{player_id}"),
                json.dumps(state, ensure_ascii=False),
                _now(),
            ),
        )
        conn.commit()
        return int(player_id)


def get_or_create_account(uuid: str, default_state_factory, account_name: str = "", password: str = "") -> tuple[int, bool]:
    """Resolve an existing account by UUID (or account_name) or allocate a new player_id >= 100001.

    Returns (player_id, created_new).
    """
    uuid_clean = (uuid or "").strip()
    acct_clean = (account_name or "").strip()
    with _lock:
        conn = _db()
        # 1. Explicit named account login (Zomboid-style account switcher)
        if acct_clean:
            row = conn.execute(
                "SELECT player_id, password_hash FROM accounts WHERE LOWER(account_name) = LOWER(?)",
                (acct_clean,),
            ).fetchone()
            if row is not None:
                stored_hash = row["password_hash"] or ""
                if stored_hash and password:
                    pw_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
                    if not secrets.compare_digest(stored_hash, pw_hash):
                        raise PermissionError("Invalid account password")
                return int(row["player_id"]), False

        # 2. Match by device UUID
        if uuid_clean:
            row = conn.execute("SELECT player_id FROM accounts WHERE uuid = ?", (uuid_clean,)).fetchone()
            if row is not None:
                return int(row["player_id"]), False

            # Legacy migration case: if player 100001 was imported from player.json with placeholder
            # uuid 'legacy-100001', bind the first connecting device to 100001 so existing local saves
            # continue seamlessly!
            legacy = conn.execute(
                "SELECT player_id FROM accounts WHERE player_id = 100001 AND uuid = 'legacy-100001'"
            ).fetchone()
            if legacy is not None and not acct_clean:
                conn.execute("UPDATE accounts SET uuid = ? WHERE player_id = 100001", (uuid_clean,))
                conn.commit()
                return 100001, False

        # 3. Allocate next player_id starting at 100001
        row = conn.execute("SELECT MAX(player_id) AS m FROM accounts").fetchone()
        next_id = max(100001, (int(row["m"]) + 1) if (row and row["m"] is not None) else 100001)
        state = copy.deepcopy(default_state_factory(next_id))
        if acct_clean:
            state["name"] = acct_clean[:16]
        elif next_id > 100001 and state.get("name") == "SOLDIER":
            state["name"] = f"SOLDIER_{next_id - 100000}"
        pw_hash = hashlib.sha256(password.encode("utf-8")).hexdigest() if password else ""
        conn.execute(
            """INSERT INTO accounts (player_id, uuid, account_name, password_hash, state_json,
               online_status, preferred_status, battle_mode_id, party_id, last_logout_at,
               options_json, created_at)
               VALUES (?, ?, ?, ?, ?, 0, 1, 0, '', 0, '{}', ?)""",
            (
                next_id,
                uuid_clean or f"acct-{next_id}-{secrets.token_hex(4)}",
                acct_clean or state.get("name", f"SOLDIER_{next_id}"),
                pw_hash,
                json.dumps(state, ensure_ascii=False),
                _now(),
            ),
        )
        conn.commit()
        return next_id, True


def load_account_state(player_id: int) -> dict | None:
    with _lock:
        row = _db().execute("SELECT state_json FROM accounts WHERE player_id = ?", (int(player_id),)).fetchone()
        if row is None:
            return None
        return json.loads(row["state_json"])


def save_account_state(player_id: int, state: dict) -> None:
    with _lock:
        conn = _db()
        conn.execute(
            "UPDATE accounts SET state_json = ? WHERE player_id = ?",
            (json.dumps(state, ensure_ascii=False), int(player_id)),
        )
        conn.commit()


def list_all_accounts() -> list[dict]:
    with _lock:
        rows = _db().execute(
            """SELECT player_id, account_name, state_json, online_status, preferred_status,
                      battle_mode_id, party_id, last_logout_at
               FROM accounts ORDER BY player_id ASC"""
        ).fetchall()
        out = []
        for r in rows:
            st = json.loads(r["state_json"])
            out.append({
                "player_id": int(r["player_id"]),
                "name": st.get("name", r["account_name"] or f"SOLDIER_{r['player_id']}"),
                "online_status": int(r["online_status"]),
                "preferred_status": int(r["preferred_status"]),
                "battle_mode_id": int(r["battle_mode_id"]),
                "party_id": r["party_id"] or "",
                "last_logout_at": int(r["last_logout_at"]),
                "honor_item_id": int(st.get("honor_item_id", 0) or 0),
                "rating_id": _rating_id_from_state(st),
                "level": int(st.get("level", 1) or 1),
            })
        return out


def _rating_id_from_state(st: dict) -> int:
    ratings = st.get("ratings") or {}
    val = max(int(ratings.get("1", 1000) or 1000), int(ratings.get("3", 1000) or 1000))
    # Map rating points to RatingMaster IDs (1..26) safely
    if val >= 4000:
        return 21
    if val >= 2500:
        return 11
    return 1


def get_player_summary(player_id: int) -> dict | None:
    with _lock:
        r = _db().execute(
            """SELECT player_id, account_name, state_json, online_status, preferred_status,
                      battle_mode_id, party_id, last_logout_at
               FROM accounts WHERE player_id = ?""",
            (int(player_id),),
        ).fetchone()
        if r is None:
            return None
        st = json.loads(r["state_json"])
        status = int(r["online_status"])
        # Respect hidden offline privacy status if player chose HiddenStatus (8)
        if status != 0 and int(r["preferred_status"]) == 8:
            display_status = 0
        else:
            display_status = status
        return {
            "player_id": int(r["player_id"]),
            "name": st.get("name", r["account_name"] or f"SOLDIER_{r['player_id']}"),
            "online_status": display_status,
            "raw_online_status": status,
            "preferred_status": int(r["preferred_status"]),
            "battle_mode_id": int(r["battle_mode_id"]),
            "party_id": r["party_id"] or "",
            "last_logout_at": int(r["last_logout_at"]),
            "honor_item_id": int(st.get("honor_item_id", 0) or 0),
            "rating_id": _rating_id_from_state(st),
            "level": int(st.get("level", 1) or 1),
        }


# =============================================================================
# Sessions (per-client Ninja keys & cookies)
# =============================================================================

def create_session(player_id: int, native_session_id: str, shared_security_key: str, shared_token: str, client_ip: str = "") -> dict:
    now = _now()
    native_sid = native_session_id or f"ns_{player_id}_{secrets.token_hex(8)}"
    session_id = f"sess_{player_id}_{secrets.token_hex(12)}"
    with _lock:
        conn = _db()
        conn.execute(
            """INSERT INTO sessions (session_id, player_id, native_session_id,
               shared_security_key, shared_token, client_ip, created_at, last_seen)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (session_id, int(player_id), native_sid, shared_security_key, shared_token, client_ip, now, now),
        )
        # Keep only the 8 most recent sessions per player
        conn.execute(
            """DELETE FROM sessions WHERE player_id = ? AND session_id NOT IN (
                   SELECT session_id FROM sessions WHERE player_id = ? ORDER BY last_seen DESC LIMIT 8
               )""",
            (int(player_id), int(player_id)),
        )
        conn.commit()
    return {
        "session_id": session_id,
        "player_id": int(player_id),
        "native_session_id": native_sid,
        "shared_security_key": shared_security_key,
        "shared_token": shared_token,
        "client_ip": client_ip,
    }


def get_session(session_id: str) -> dict | None:
    if not session_id:
        return None
    with _lock:
        r = _db().execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        return dict(r) if r else None


def get_session_by_native_id(native_session_id: str) -> dict | None:
    if not native_session_id:
        return None
    with _lock:
        r = _db().execute("SELECT * FROM sessions WHERE native_session_id = ?", (native_session_id,)).fetchone()
        return dict(r) if r else None


def list_recent_sessions(limit: int = 32) -> list[dict]:
    with _lock:
        rows = _db().execute("SELECT * FROM sessions ORDER BY last_seen DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]


def touch_session(session_id: str, client_ip: str = "") -> None:
    if not session_id:
        return
    with _lock:
        conn = _db()
        if client_ip:
            conn.execute("UPDATE sessions SET last_seen = ?, client_ip = ? WHERE session_id = ?", (_now(), client_ip, session_id))
        else:
            conn.execute("UPDATE sessions SET last_seen = ? WHERE session_id = ?", (_now(), session_id))
        conn.commit()


# =============================================================================
# Presence & Privacy Options
# =============================================================================

def set_online_status(player_id: int, status: int, battle_mode_id: int | None = None) -> tuple[int, int]:
    """Update online_status (Define.FriendStatusType) and return (old_status, new_status)."""
    with _lock:
        conn = _db()
        row = conn.execute("SELECT online_status, preferred_status FROM accounts WHERE player_id = ?", (int(player_id),)).fetchone()
        old_status = int(row["online_status"]) if row else 0
        pref = int(row["preferred_status"]) if row else 1
        new_status = int(status)
        if new_status == 1 and pref in (6, 7):
            new_status = pref
        if new_status == 0:
            conn.execute(
                "UPDATE accounts SET online_status = 0, battle_mode_id = 0, last_logout_at = ? WHERE player_id = ?",
                (_now(), int(player_id)),
            )
        else:
            if battle_mode_id is not None:
                conn.execute(
                    "UPDATE accounts SET online_status = ?, battle_mode_id = ? WHERE player_id = ?",
                    (new_status, int(battle_mode_id), int(player_id)),
                )
            else:
                conn.execute(
                    "UPDATE accounts SET online_status = ? WHERE player_id = ?",
                    (new_status, int(player_id)),
                )
        conn.commit()
        return old_status, new_status


def set_preferred_status(player_id: int, preferred_status: int) -> None:
    with _lock:
        conn = _db()
        conn.execute(
            "UPDATE accounts SET preferred_status = ? WHERE player_id = ?",
            (int(preferred_status), int(player_id)),
        )
        conn.commit()


def set_player_party(player_id: int, party_id: str) -> None:
    with _lock:
        conn = _db()
        conn.execute(
            "UPDATE accounts SET party_id = ? WHERE player_id = ?",
            (str(party_id or ""), int(player_id)),
        )
        conn.commit()


def get_social_options(player_id: int) -> dict:
    with _lock:
        row = _db().execute("SELECT options_json, preferred_status FROM accounts WHERE player_id = ?", (int(player_id),)).fetchone()
        opts = {}
        pref = 1
        if row:
            try:
                opts = json.loads(row["options_json"] or "{}")
            except Exception:
                opts = {}
            pref = int(row["preferred_status"] or 1)
        return {"options": opts, "preferred_status": pref}


def set_social_option(player_id: int, option_type: int, enabled: bool) -> None:
    with _lock:
        conn = _db()
        cur = get_social_options(player_id)["options"]
        cur[str(int(option_type))] = bool(enabled)
        conn.execute("UPDATE accounts SET options_json = ? WHERE player_id = ?", (json.dumps(cur), int(player_id)))
        conn.commit()


# =============================================================================
# Friends, Requests, Blocks, Recently Met
# =============================================================================

def is_blocked(player_id: int, other_id: int) -> bool:
    with _lock:
        row = _db().execute(
            "SELECT 1 FROM blocks WHERE (player_id = ? AND blocked_id = ?) OR (player_id = ? AND blocked_id = ?)",
            (int(player_id), int(other_id), int(other_id), int(player_id)),
        ).fetchone()
        return row is not None


def is_friend(player_id: int, other_id: int) -> bool:
    with _lock:
        row = _db().execute(
            "SELECT 1 FROM friends WHERE player_id = ? AND friend_id = ?",
            (int(player_id), int(other_id)),
        ).fetchone()
        return row is not None


def has_sent_friend_request(requester_id: int, requested_id: int) -> bool:
    with _lock:
        row = _db().execute(
            "SELECT 1 FROM friend_requests WHERE requester_id = ? AND requested_id = ?",
            (int(requester_id), int(requested_id)),
        ).fetchone()
        return row is not None


def get_friends(player_id: int) -> list[dict]:
    with _lock:
        rows = _db().execute(
            "SELECT friend_id, memo FROM friends WHERE player_id = ? ORDER BY created_at DESC",
            (int(player_id),),
        ).fetchall()
        out = []
        for r in rows:
            s = get_player_summary(int(r["friend_id"]))
            if s:
                s["memo"] = r["memo"] or ""
                out.append(s)
        return out


def get_friend_ids(player_id: int) -> list[int]:
    with _lock:
        rows = _db().execute("SELECT friend_id FROM friends WHERE player_id = ?", (int(player_id),)).fetchall()
        return [int(r["friend_id"]) for r in rows]


def get_incoming_requests(player_id: int) -> list[dict]:
    with _lock:
        rows = _db().execute(
            "SELECT requester_id, is_new FROM friend_requests WHERE requested_id = ? ORDER BY created_at DESC",
            (int(player_id),),
        ).fetchall()
        out = []
        for r in rows:
            s = get_player_summary(int(r["requester_id"]))
            if s:
                s["is_new"] = bool(r["is_new"])
                out.append(s)
        return out


def get_incoming_request_count(player_id: int) -> int:
    with _lock:
        row = _db().execute(
            "SELECT COUNT(*) AS c FROM friend_requests WHERE requested_id = ?",
            (int(player_id),),
        ).fetchone()
        return int(row["c"]) if row else 0


def mark_requests_seen(player_id: int) -> None:
    with _lock:
        conn = _db()
        conn.execute("UPDATE friend_requests SET is_new = 0 WHERE requested_id = ?", (int(player_id),))
        conn.commit()


def send_friend_request(requester_id: int, requested_id: int) -> str:
    """Create a friend request (or auto-accept if reciprocal).

    Returns: 'sent', 'accepted_mutual', 'already_friend', 'already_sent', 'blocked', 'invalid'.
    """
    req_a, req_b = int(requester_id), int(requested_id)
    if req_a == req_b or not has_account(req_b):
        return "invalid"
    with _lock:
        if is_blocked(req_a, req_b):
            return "blocked"
        if is_friend(req_a, req_b):
            return "already_friend"
        if has_sent_friend_request(req_a, req_b):
            return "already_sent"
        # Mutual request -> immediately become friends!
        if has_sent_friend_request(req_b, req_a):
            accept_friend_request(req_a, req_b)
            return "accepted_mutual"
        conn = _db()
        conn.execute(
            "INSERT OR REPLACE INTO friend_requests (requester_id, requested_id, is_new, created_at) VALUES (?, ?, 1, ?)",
            (req_a, req_b, _now()),
        )
        conn.commit()
        return "sent"


def accept_friend_request(accepter_id: int, requester_id: int) -> bool:
    a, b = int(accepter_id), int(requester_id)
    if a == b or not has_account(b):
        return False
    with _lock:
        conn = _db()
        now = _now()
        conn.execute("DELETE FROM friend_requests WHERE (requester_id = ? AND requested_id = ?) OR (requester_id = ? AND requested_id = ?)", (b, a, a, b))
        conn.execute("INSERT OR IGNORE INTO friends (player_id, friend_id, memo, created_at) VALUES (?, ?, '', ?)", (a, b, now))
        conn.execute("INSERT OR IGNORE INTO friends (player_id, friend_id, memo, created_at) VALUES (?, ?, '', ?)", (b, a, now))
        conn.commit()
        return True


def reject_friend_request(rejecter_id: int, requester_id: int) -> None:
    with _lock:
        conn = _db()
        conn.execute("DELETE FROM friend_requests WHERE requester_id = ? AND requested_id = ?", (int(requester_id), int(rejecter_id)))
        conn.commit()


def delete_friend(player_id: int, friend_id: int) -> None:
    a, b = int(player_id), int(friend_id)
    with _lock:
        conn = _db()
        conn.execute("DELETE FROM friends WHERE (player_id = ? AND friend_id = ?) OR (player_id = ? AND friend_id = ?)", (a, b, b, a))
        conn.commit()


def set_friend_memo(player_id: int, friend_id: int, memo: str) -> None:
    with _lock:
        conn = _db()
        conn.execute(
            "UPDATE friends SET memo = ? WHERE player_id = ? AND friend_id = ?",
            (str(memo or "")[:64], int(player_id), int(friend_id)),
        )
        conn.commit()


def search_players(requester_id: int, query: str, limit: int = 30) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    q_low = q.lower()
    me = int(requester_id)
    results = []
    for acct in list_all_accounts():
        pid = acct["player_id"]
        if pid == me:
            continue
        if is_blocked(me, pid):
            continue
        if str(pid) == q or q_low in acct["name"].lower():
            s = get_player_summary(pid)
            if s:
                s["is_friend"] = is_friend(me, pid)
                s["is_friend_requesting"] = has_sent_friend_request(me, pid)
                results.append(s)
                if len(results) >= limit:
                    break
    return results


def get_blocks(player_id: int) -> list[dict]:
    with _lock:
        rows = _db().execute(
            "SELECT blocked_id FROM blocks WHERE player_id = ? ORDER BY created_at DESC",
            (int(player_id),),
        ).fetchall()
        out = []
        for r in rows:
            s = get_player_summary(int(r["blocked_id"]))
            if s:
                out.append(s)
        return out


def register_block(player_id: int, blocked_id: int) -> bool:
    a, b = int(player_id), int(blocked_id)
    if a == b or not has_account(b):
        return False
    with _lock:
        conn = _db()
        conn.execute("INSERT OR REPLACE INTO blocks (player_id, blocked_id, created_at) VALUES (?, ?, ?)", (a, b, _now()))
        conn.execute("DELETE FROM friends WHERE (player_id = ? AND friend_id = ?) OR (player_id = ? AND friend_id = ?)", (a, b, b, a))
        conn.execute("DELETE FROM friend_requests WHERE (requester_id = ? AND requested_id = ?) OR (requester_id = ? AND requested_id = ?)", (a, b, b, a))
        conn.commit()
        return True


def erase_block(player_id: int, blocked_id: int) -> None:
    with _lock:
        conn = _db()
        conn.execute("DELETE FROM blocks WHERE player_id = ? AND blocked_id = ?", (int(player_id), int(blocked_id)))
        conn.commit()


def record_recent_met(player_ids: list[int]) -> None:
    now = _now()
    ids = [int(p) for p in set(player_ids) if int(p) > 0]
    if len(ids) < 2:
        return
    with _lock:
        conn = _db()
        for a in ids:
            for b in ids:
                if a != b:
                    conn.execute(
                        "INSERT OR REPLACE INTO recent_players (player_id, met_player_id, met_at) VALUES (?, ?, ?)",
                        (a, b, now),
                    )
        conn.commit()


def get_recent_met(player_id: int, limit: int = 20) -> list[dict]:
    me = int(player_id)
    with _lock:
        rows = _db().execute(
            "SELECT met_player_id FROM recent_players WHERE player_id = ? ORDER BY met_at DESC LIMIT ?",
            (me, int(limit)),
        ).fetchall()
        out = []
        for r in rows:
            pid = int(r["met_player_id"])
            if pid == me or is_blocked(me, pid):
                continue
            s = get_player_summary(pid)
            if s:
                s["is_friend"] = is_friend(me, pid)
                s["is_friend_requesting"] = has_sent_friend_request(me, pid)
                out.append(s)
        return out


# =============================================================================
# Chat Messages & Unread Tracking (Direct Friend Chat + Party/Room MUC)
# =============================================================================

def _dm_channel(a: int, b: int) -> str:
    lo, hi = (int(a), int(b)) if int(a) <= int(b) else (int(b), int(a))
    return f"dm:{lo}:{hi}"


def _muc_channel(room_id: str) -> str:
    return f"muc:{room_id}"


def save_chat_message(msg_type: str, sender_id: int, target: str, body: str) -> dict:
    now = _now()
    text = str(body or "")[:240]
    if msg_type == "chat":
        peer_id = int(target)
        channel = _dm_channel(sender_id, peer_id)
    else:
        channel = _muc_channel(str(target))
    with _lock:
        conn = _db()
        cur = conn.execute(
            "INSERT INTO chat_messages (msg_type, sender_id, target_id, body, ts) VALUES (?, ?, ?, ?, ?)",
            (msg_type, int(sender_id), channel, text, now),
        )
        # Sender has automatically read up to their own message
        conn.execute(
            "INSERT OR REPLACE INTO chat_reads (player_id, channel_key, last_read_ts) VALUES (?, ?, ?)",
            (int(sender_id), channel, now),
        )
        conn.commit()
        return {
            "id": int(cur.lastrowid),
            "msg_type": msg_type,
            "sender_id": int(sender_id),
            "channel": channel,
            "target": str(target),
            "body": text,
            "ts": now,
        }


def get_chat_log(msg_type: str, player_id: int, target: str, limit: int = 80) -> list[dict]:
    channel = _dm_channel(player_id, int(target)) if msg_type == "chat" else _muc_channel(str(target))
    with _lock:
        rows = _db().execute(
            """SELECT id, msg_type, sender_id, body, ts FROM chat_messages
               WHERE msg_type = ? AND target_id = ?
               ORDER BY id DESC LIMIT ?""",
            (msg_type, channel, int(limit)),
        ).fetchall()
        # Return chronological order (oldest -> newest)
        return [
            {
                "id": int(r["id"]),
                "msg_type": r["msg_type"],
                "sender_id": int(r["sender_id"]),
                "body": r["body"],
                "ts": int(r["ts"]),
            }
            for r in reversed(rows)
        ]


def mark_chat_read(player_id: int, msg_type: str, target: str) -> None:
    channel = _dm_channel(player_id, int(target)) if msg_type == "chat" else _muc_channel(str(target))
    with _lock:
        conn = _db()
        conn.execute(
            "INSERT OR REPLACE INTO chat_reads (player_id, channel_key, last_read_ts) VALUES (?, ?, ?)",
            (int(player_id), channel, _now()),
        )
        conn.commit()


def get_dm_threads(player_id: int) -> list[dict]:
    """Return latest DM message per peer with unread flag for LobbyChatFriendTabPresenter."""
    me = int(player_id)
    with _lock:
        conn = _db()
        rows = conn.execute(
            """SELECT target_id, MAX(ts) AS last_ts, sender_id
               FROM chat_messages
               WHERE msg_type = 'chat' AND (target_id LIKE ? OR target_id LIKE ?)
               GROUP BY target_id
               ORDER BY last_ts DESC""",
            (f"dm:{me}:%", f"dm:%:{me}"),
        ).fetchall()
        out = []
        for r in rows:
            ch = r["target_id"]
            parts = ch.split(":")
            if len(parts) != 3:
                continue
            a, b = int(parts[1]), int(parts[2])
            peer = b if a == me else a
            last_row = conn.execute(
                "SELECT sender_id, body, ts FROM chat_messages WHERE msg_type = 'chat' AND target_id = ? ORDER BY id DESC LIMIT 1",
                (ch,),
            ).fetchone()
            read_row = conn.execute(
                "SELECT last_read_ts FROM chat_reads WHERE player_id = ? AND channel_key = ?",
                (me, ch),
            ).fetchone()
            last_read = int(read_row["last_read_ts"]) if read_row else 0
            last_ts = int(last_row["ts"]) if last_row else int(r["last_ts"])
            last_sender = int(last_row["sender_id"]) if last_row else 0
            is_unread = (last_sender != me) and (last_ts > last_read)
            out.append({
                "player_id": peer,
                "ts": last_ts,
                "is_unread": is_unread,
                "last_message": last_row["body"] if last_row else "",
            })
        return out


def get_muc_last_message(player_id: int, room_id: str) -> dict | None:
    if not room_id:
        return None
    me = int(player_id)
    ch = _muc_channel(room_id)
    with _lock:
        conn = _db()
        last_row = conn.execute(
            "SELECT sender_id, body, ts FROM chat_messages WHERE msg_type = 'groupchat' AND target_id = ? ORDER BY id DESC LIMIT 1",
            (ch,),
        ).fetchone()
        if not last_row:
            return None
        read_row = conn.execute(
            "SELECT last_read_ts FROM chat_reads WHERE player_id = ? AND channel_key = ?",
            (me, ch),
        ).fetchone()
        last_read = int(read_row["last_read_ts"]) if read_row else 0
        ts = int(last_row["ts"])
        sender = int(last_row["sender_id"])
        return {
            "room_id": room_id,
            "sender_id": sender,
            "body": last_row["body"],
            "ts": ts,
            "is_unread": (sender != me) and (ts > last_read),
        }
