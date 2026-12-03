import asyncio
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
import urllib.parse
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

try:
    import psycopg
except Exception:
    psycopg = None

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("gram_miner")

BOT_TOKEN = os.getenv("BOT_TOKEN", "9248008736:AAGH2JCj10I9m5zYVCqVQKlYgrTtv3sRcxA").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://miner-g6xq.onrender.com").strip().rstrip("/")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SQLITE_PATH = os.getenv("SQLITE_PATH", "gram_miner.db").strip()

_admin_raw = os.getenv("ADMIN_ID", "8356690949").strip()
ADMIN_ID = int(_admin_raw) if _admin_raw.isdigit() else 8356690949

BASE_REWARD_PER_TAP = 0.00000001
MAX_ENERGY_BASE = 1000
ENERGY_REGEN_PER_SEC = 1.0
OFFLINE_CAP_SECONDS = 28800

REF_BONUS_SHARE = 0.10
REF_WELCOME_GRAM = 0.00001

TURBO_DURATION_SEC = 20.0
TURBO_COOLDOWN_SEC = 120.0
REFILL_MAX_CHARGES = 3
REFILL_RESET_SEC = 3600.0
DAILY_REWARD_BASE_GRAM = 0.00005
DAILY_REWARD_STEP_GRAM = 0.00001

HEAT_PER_TAP = 2.2
HEAT_COOL_PER_SEC = 3.5
HEAT_COOL_COST_ENERGY = 60.0
HEAT_OVERHEAT_PENALTY_ENERGY = 120.0

ANOMALY_WINDOW_SEC = 180
ANOMALY_ACTIVE_SEC = 14
ANOMALY_REWARD_GRAM = 0.00004
ANOMALY_TEMPLATES = [
    {"code": "crystal_rift", "icon": "💠", "title": "Кристальный разлом", "desc": "Мгновенный выброс GRAM"},
    {"code": "mag_pulse", "icon": "🌀", "title": "Магнитный импульс", "desc": "Сверхплотный поток энергии"},
    {"code": "quantum_spark", "icon": "✨", "title": "Квантовая вспышка", "desc": "Редкий сгусток в ядре"},
]

BOSS_MIN_CONTRIBUTION = 25
BOSS_BASE_HP = 50000
BOSS_HP_STEP = 25000
BOSS_BASE_REWARD_GRAM = 0.0005
BOSS_REWARD_STEP_GRAM = 0.00025
BOSS_RAGE_THRESHOLD = 0.20
BOSS_RAGE_MULT = 2.0
BOSS_NAMES = [
    "Квантовый Страж",
    "Хранитель Реактора",
    "Кибер-Левиафан",
    "Сингулярный Титан",
]

GRAM_UPGRADES = [
    {"id": "core_lv1", "name": "Улучшенное ядро I", "cost": 0.00002, "tap_add": 0.00000001, "cap_add": 200},
    {"id": "core_lv2", "name": "Улучшенное ядро II", "cost": 0.00008, "tap_add": 0.00000002, "cap_add": 500},
    {"id": "auto_rig", "name": "Авто-майнер I", "cost": 0.00015, "auto_add": 0.00000003},
    {"id": "auto_rig2", "name": "Авто-майнер II", "cost": 0.0005, "auto_add": 0.00000008},
]


def _is_admin(uid: int) -> bool:
    return bool(ADMIN_ID) and int(uid) == int(ADMIN_ID)


def _utc_day_str(now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _adapt_query(sql: str, is_pg: bool) -> str:
    if not is_pg:
        return sql
    out = []
    in_str = False
    for ch in sql:
        if ch == "'":
            in_str = not in_str
            out.append(ch)
        elif ch == "?" and not in_str:
            out.append("%s")
        else:
            out.append(ch)
    return "".join(out)


class DBAdapter:
    def __init__(self, pg_url: str = "", sqlite_path: str = "gram_miner.db"):
        self.pg_url = pg_url
        self.sqlite_path = sqlite_path
        self.is_pg = bool(pg_url and pg_url.startswith("postgres") and psycopg is not None)
        self._conn = None
        self._connect()
        self.init_schema()

    def _connect(self):
        if self.is_pg:
            self._conn = psycopg.connect(self.pg_url, autocommit=True)
        else:
            self._conn = sqlite3.connect(self.sqlite_path, check_same_thread=False)
            self._conn.isolation_level = None

    def _ensure_conn(self):
        if self.is_pg:
            try:
                if self._conn is None or self._conn.closed:
                    self._connect()
            except Exception:
                self._connect()

    def execute(self, sql: str, params: tuple = ()):
        self._ensure_conn()
        q = _adapt_query(sql, self.is_pg)
        if self.is_pg:
            with self._conn.cursor() as cur:
                cur.execute(q, params)
                return cur
        else:
            cur = self._conn.cursor()
            cur.execute(q, params)
            return cur

    def fetchone(self, sql: str, params: tuple = ()):
        cur = self.execute(sql, params)
        return cur.fetchone()

    def fetchall(self, sql: str, params: tuple = ()):
        cur = self.execute(sql, params)
        return cur.fetchall()

    def _add_column_if_missing(self, table: str, col_def: str):
        col_name = col_def.split()[0]
        if self.is_pg:
            row = self.fetchone(
                "SELECT 1 FROM information_schema.columns WHERE table_name = ? AND column_name = ?",
                (table, col_name),
            )
            if not row:
                self.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")
        else:
            cols = [r[1] for r in self.fetchall(f"PRAGMA table_info({table})")]
            if col_name not in cols:
                self.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")

    def init_schema(self):
        big_int = "BIGINT" if self.is_pg else "INTEGER"
        flt = "DOUBLE PRECISION" if self.is_pg else "REAL"
        id_col = "SERIAL PRIMARY KEY" if self.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS users (
            user_id {big_int} PRIMARY KEY,
            username TEXT DEFAULT '',
            balance {flt} DEFAULT 0.0,
            energy {flt} DEFAULT {MAX_ENERGY_BASE},
            max_energy INTEGER DEFAULT {MAX_ENERGY_BASE},
            reward_per_tap {flt} DEFAULT {BASE_REWARD_PER_TAP},
            auto_per_sec {flt} DEFAULT 0.0,
            total_taps {big_int} DEFAULT 0,
            referrer_id {big_int},
            ref_count INTEGER DEFAULT 0,
            ref_earned {flt} DEFAULT 0.0,
            purchased_upgrades TEXT DEFAULT '[]',
            daily_claim_date TEXT DEFAULT '',
            daily_streak INTEGER DEFAULT 0,
            period_key TEXT DEFAULT '',
            period_taps {big_int} DEFAULT 0,
            last_update {flt} DEFAULT 0.0,
            last_daily_bonus_ts {flt} DEFAULT 0.0,
            turbo_until {flt} DEFAULT 0.0,
            refill_charges INTEGER DEFAULT 3,
            refill_reset_ts {flt} DEFAULT 0.0,
            usdt_balance {flt} DEFAULT 0.0,
            usdt_deposited {flt} DEFAULT 0.0,
            usdt_withdrawn {flt} DEFAULT 0.0,
            group_id INTEGER,
            group_role TEXT DEFAULT '',
            vault_gram {flt} DEFAULT 0.0,
            last_anomaly_claimed TEXT DEFAULT '',
            heat {flt} DEFAULT 0.0,
            last_heat_ts {flt} DEFAULT 0.0,
            gram_deposited {flt} DEFAULT 0.0,
            gram_withdrawn {flt} DEFAULT 0.0,
            gram_withdraw_address TEXT DEFAULT ''
        )
        """)

        self._add_column_if_missing("users", "last_anomaly_claimed TEXT DEFAULT ''")
        self._add_column_if_missing("users", f"heat {flt} DEFAULT 0.0")
        self._add_column_if_missing("users", f"last_heat_ts {flt} DEFAULT 0.0")
        self._add_column_if_missing("users", f"gram_deposited {flt} DEFAULT 0.0")
        self._add_column_if_missing("users", f"gram_withdrawn {flt} DEFAULT 0.0")
        self._add_column_if_missing("users", "gram_withdraw_address TEXT DEFAULT ''")

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS boss_raids (
            raid_id {id_col},
            round_num INTEGER NOT NULL,
            boss_name TEXT NOT NULL,
            max_hp {flt} NOT NULL,
            current_hp {flt} NOT NULL,
            reward_gram {flt} NOT NULL,
            min_contrib {flt} NOT NULL,
            status TEXT DEFAULT 'active',
            notified_defeated INTEGER DEFAULT 0,
            created_at {flt}
        )
        """)
        self._add_column_if_missing("boss_raids", "notified_defeated INTEGER DEFAULT 0")

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS boss_contributions (
            raid_id INTEGER NOT NULL,
            user_id {big_int} NOT NULL,
            damage {flt} DEFAULT 0.0,
            claimed INTEGER DEFAULT 0,
            PRIMARY KEY (raid_id, user_id)
        )
        """)

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS event_logs (
            log_id {id_col},
            user_id {big_int} NOT NULL,
            icon TEXT DEFAULT '✨',
            title TEXT NOT NULL,
            delta_text TEXT DEFAULT '',
            created_at {flt} NOT NULL
        )
        """)


db = DBAdapter(pg_url=DATABASE_URL, sqlite_path=SQLITE_PATH)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def log_user_event(user_id: int, icon: str, title: str, delta_text: str = "", now_ts: float | None = None):
    ts = time.time() if now_ts is None else now_ts
    try:
        db.execute(
            "INSERT INTO event_logs (user_id, icon, title, delta_text, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(user_id), icon, title, delta_text, ts),
        )
    except Exception:
        pass


def get_recent_events(user_id: int, limit: int = 8) -> list[dict]:
    rows = db.fetchall(
        "SELECT icon, title, delta_text, created_at FROM event_logs WHERE user_id = ? ORDER BY log_id DESC LIMIT ?",
        (int(user_id), int(limit)),
    )
    out = []
    for r in rows:
        ts = float(r[3] or 0.0)
        tm = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M") if ts > 0 else "--:--"
        out.append(
            {
                "icon": str(r[0] or "✨"),
                "title": str(r[1] or ""),
                "delta": str(r[2] or ""),
                "time": tm,
            }
        )
    return out


def verify_telegram_webapp_data(init_data: str, bot_token: str) -> dict:
    if not init_data:
        raise HTTPException(status_code=401, detail="Отсутствуют данные авторизации Telegram")
    parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Некорректный init_data: нет hash")
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=403, detail="Подпись Telegram WebApp не прошла проверку")
    user_raw = parsed.get("user")
    if not user_raw:
        raise HTTPException(status_code=401, detail="Нет данных пользователя")
    try:
        return json.loads(user_raw)
    except Exception:
        raise HTTPException(status_code=401, detail="Ошибка чтения профиля пользователя")


def extract_user_id(user_obj: dict) -> tuple[int, str]:
    uid = int(user_obj["id"])
    uname = (user_obj.get("username") or user_obj.get("first_name") or "").strip()
    return uid, uname


def compute_heat_state(heat_val: float, last_ts: float, now_ts: float) -> tuple[float, float]:
    elapsed = max(0.0, now_ts - float(last_ts or now_ts))
    cooled = max(0.0, float(heat_val or 0.0) - elapsed * HEAT_COOL_PER_SEC)
    if cooled >= 85.0:
        mult = 1.8
    elif cooled >= 55.0:
        mult = 1.45
    elif cooled >= 30.0:
        mult = 1.2
    else:
        mult = 1.0
    return round(cooled, 2), mult


def get_anomaly_state(now_ts: float) -> dict:
    window_idx = int(now_ts // ANOMALY_WINDOW_SEC)
    window_start = window_idx * ANOMALY_WINDOW_SEC
    spawn_offset = 45
    elapsed = now_ts - window_start
    active = (elapsed >= spawn_offset) and (elapsed <= spawn_offset + ANOMALY_ACTIVE_SEC)
    left_sec = max(0, int((spawn_offset + ANOMALY_ACTIVE_SEC) - elapsed)) if active else 0
    tpl = ANOMALY_TEMPLATES[window_idx % len(ANOMALY_TEMPLATES)]
    return {
        "anomaly_id": f"anom_{window_idx}",
        "active": active,
        "seconds_left": left_sec,
        "icon": tpl["icon"],
        "title": tpl["title"],
        "desc": tpl["desc"],
        "reward_gram": ANOMALY_REWARD_GRAM,
    }


def ensure_active_boss(now_ts: float | None = None) -> tuple:
    ts = time.time() if now_ts is None else now_ts
    row = db.fetchone(
        """SELECT raid_id, round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, created_at
           FROM boss_raids ORDER BY raid_id DESC LIMIT 1"""
    )
    if not row:
        max_hp = float(BOSS_BASE_HP)
        reward = float(BOSS_BASE_REWARD_GRAM)
        name = BOSS_NAMES[0]
        db.execute(
            """INSERT INTO boss_raids (round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, notified_defeated, created_at)
               VALUES (1, ?, ?, ?, ?, ?, 'active', 0, ?)""",
            (name, max_hp, max_hp, reward, float(BOSS_MIN_CONTRIBUTION), ts),
        )
        return db.fetchone(
            """SELECT raid_id, round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, created_at
               FROM boss_raids ORDER BY raid_id DESC LIMIT 1"""
        )

    if str(row[7]) == "defeated":
        unclaimed = db.fetchone(
            "SELECT 1 FROM boss_contributions WHERE raid_id = ? AND damage >= ? AND claimed = 0 LIMIT 1",
            (int(row[0]), float(row[6])),
        )
        if not unclaimed:
            next_round = int(row[1]) + 1
            next_hp = float(BOSS_BASE_HP + (next_round - 1) * BOSS_HP_STEP)
            next_reward = round(float(BOSS_BASE_REWARD_GRAM + (next_round - 1) * BOSS_REWARD_STEP_GRAM), 8)
            next_name = BOSS_NAMES[(next_round - 1) % len(BOSS_NAMES)]
            db.execute(
                """INSERT INTO boss_raids (round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, notified_defeated, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'active', 0, ?)""",
                (next_round, next_name, next_hp, next_hp, next_reward, float(BOSS_MIN_CONTRIBUTION), ts),
            )
            return db.fetchone(
                """SELECT raid_id, round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, created_at
                   FROM boss_raids ORDER BY raid_id DESC LIMIT 1"""
            )
    return row


async def notify_boss_defeated(raid_id: int, round_num: int, boss_name: str, reward_gram: float, min_contrib: float):
    rows = db.fetchall(
        "SELECT user_id, damage FROM boss_contributions WHERE raid_id = ?",
        (int(raid_id),),
    )
    if not rows:
        return

    app_url = WEBAPP_URL if WEBAPP_URL.startswith("https://") else "https://miner-g6xq.onrender.com"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💎 Забрать награду", web_app=WebAppInfo(url=app_url))]
        ]
    )

    for r in rows:
        uid = int(r[0])
        dmg = float(r[1] or 0.0)
        if dmg >= float(min_contrib):
            text = (
                f"🏆 <b>Рейд #{round_num}: {boss_name} повержен!</b>\n"
                f"Ваш вклад: <b>{int(dmg)}</b> урона — порог выполнен!\n"
                f"Награда <b>+{reward_gram:.8f} GRAM</b> уже доступна для получения в приложении."
            )
        else:
            text = (
                f"👾 <b>Рейд #{round_num}: {boss_name} повержен!</b>\n"
                f"Ваш вклад: <b>{int(dmg)}</b> / <b>{int(min_contrib)}</b> урона.\n"
                f"Награду можно получить при вкладе от {int(min_contrib)} ед. — новый босс уже готов!"
            )
        try:
            await bot.send_message(uid, text, reply_markup=kb, parse_mode="HTML")
            await asyncio.sleep(0.05)
        except Exception:
            pass


def apply_boss_damage(user_id: int, taps_count: int, is_turbo: bool = False, now_ts: float | None = None):
    if taps_count <= 0:
        return
    ts = time.time() if now_ts is None else now_ts
    boss = ensure_active_boss(ts)
    if not boss or str(boss[7]) != "active":
        return

    raid_id = int(boss[0])
    max_hp = float(boss[3] or 1.0)
    cur_hp = float(boss[4] or 0.0)
    if cur_hp <= 0:
        return

    in_rage = (cur_hp / max(1.0, max_hp)) <= BOSS_RAGE_THRESHOLD
    rage_mult = BOSS_RAGE_MULT if in_rage else 1.0
    turbo_mult = 2.0 if is_turbo else 1.0
    raw_dmg = float(taps_count) * rage_mult * turbo_mult
    applied_dmg = min(cur_hp, raw_dmg)
    new_hp = max(0.0, round(cur_hp - applied_dmg, 4))
    new_status = "defeated" if new_hp <= 0 else "active"

    db.execute(
        "UPDATE boss_raids SET current_hp = ?, status = ? WHERE raid_id = ?",
        (new_hp, new_status, raid_id),
    )

    existing = db.fetchone(
        "SELECT damage FROM boss_contributions WHERE raid_id = ? AND user_id = ?",
        (raid_id, int(user_id)),
    )
    if existing:
        db.execute(
            "UPDATE boss_contributions SET damage = damage + ? WHERE raid_id = ? AND user_id = ?",
            (applied_dmg, raid_id, int(user_id)),
        )
    else:
        db.execute(
            "INSERT INTO boss_contributions (raid_id, user_id, damage, claimed) VALUES (?, ?, ?, 0)",
            (raid_id, int(user_id), applied_dmg),
        )

    if new_status == "defeated":
        log_user_event(int(user_id), "🏆", f"Босс {boss[2]} повержен!", f"+{float(boss[5] or 0):.6f} GRAM", ts)
        flag_row = db.fetchone(
            "SELECT notified_defeated, round_num, boss_name, reward_gram, min_contrib FROM boss_raids WHERE raid_id = ?",
            (raid_id,),
        )
        if flag_row and int(flag_row[0] or 0) == 0:
            db.execute("UPDATE boss_raids SET notified_defeated = 1 WHERE raid_id = ?", (raid_id,))
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(
                    notify_boss_defeated(
                        raid_id=raid_id,
                        round_num=int(flag_row[1]),
                        boss_name=str(flag_row[2]),
                        reward_gram=float(flag_row[3] or 0.0),
                        min_contrib=float(flag_row[4] or BOSS_MIN_CONTRIBUTION),
                    )
                )
            except RuntimeError:
                pass


def get_boss_payload(user_id: int, now_ts: float | None = None) -> dict:
    boss = ensure_active_boss(now_ts)
    raid_id = int(boss[0])
    round_num = int(boss[1])
    boss_name = str(boss[2])
    max_hp = float(boss[3] or 1.0)
    cur_hp = float(boss[4] or 0.0)
    reward_gram = float(boss[5] or 0.0)
    min_contrib = float(boss[6] or BOSS_MIN_CONTRIBUTION)
    status = str(boss[7] or "active")

    contrib_row = db.fetchone(
        "SELECT damage, claimed FROM boss_contributions WHERE raid_id = ? AND user_id = ?",
        (raid_id, int(user_id)),
    )
    my_dmg = float(contrib_row[0] or 0.0) if contrib_row else 0.0
    my_claimed = bool(int(contrib_row[1] or 0)) if contrib_row else False

    top_rows = db.fetchall(
        """SELECT bc.user_id, u.username, bc.damage
           FROM boss_contributions bc
           LEFT JOIN users u ON u.user_id = bc.user_id
           WHERE bc.raid_id = ?
           ORDER BY bc.damage DESC LIMIT 8""",
        (raid_id,),
    )
    top_attackers = []
    for idx, r in enumerate(top_rows, start=1):
        uid = int(r[0])
        uname = (r[1] or "").strip()
        top_attackers.append(
            {
                "rank": idx,
                "name": f"@{uname}" if uname else f"Игрок #{uid}",
                "damage": int(float(r[2] or 0.0)),
                "is_me": uid == int(user_id),
            }
        )

    hp_pct = max(0.0, min(100.0, (cur_hp / max(1.0, max_hp)) * 100.0))
    in_rage = (status == "active") and (cur_hp > 0) and ((cur_hp / max(1.0, max_hp)) <= BOSS_RAGE_THRESHOLD)
    can_claim = (status == "defeated") and (my_dmg >= min_contrib) and (not my_claimed)

    return {
        "raid_id": raid_id,
        "round_num": round_num,
        "boss_name": boss_name,
        "max_hp": int(max_hp),
        "current_hp": int(cur_hp),
        "hp_pct": round(hp_pct, 2),
        "in_rage": in_rage,
        "rage_mult": BOSS_RAGE_MULT if in_rage else 1.0,
        "reward_gram": round(reward_gram, 8),
        "min_contrib": int(min_contrib),
        "status": status,
        "my_damage": int(my_dmg),
        "my_claimed": my_claimed,
        "can_claim": can_claim,
        "top_attackers": top_attackers,
    }


def sync_user(user_id: int, username: str = "", referrer_id: int | None = None) -> tuple:
    now = time.time()
    row = db.fetchone(
        """SELECT user_id, username, balance, energy, max_energy, reward_per_tap, auto_per_sec,
                  total_taps, referrer_id, ref_count, ref_earned, purchased_upgrades,
                  daily_claim_date, daily_streak, period_key, period_taps, last_update,
                  last_daily_bonus_ts, turbo_until, refill_charges, refill_reset_ts,
                  usdt_balance, usdt_deposited, usdt_withdrawn, group_id, group_role, vault_gram,
                  last_anomaly_claimed, heat, last_heat_ts, gram_deposited, gram_withdrawn, gram_withdraw_address
           FROM users WHERE user_id = ?""",
        (int(user_id),),
    )
    if not row:
        valid_ref = int(referrer_id) if (referrer_id and int(referrer_id) != int(user_id)) else None
        init_bal = REF_WELCOME_GRAM if valid_ref else 0.0
        db.execute(
            """INSERT INTO users (user_id, username, balance, energy, max_energy, reward_per_tap, auto_per_sec,
                                  total_taps, referrer_id, ref_count, ref_earned, purchased_upgrades,
                                  daily_claim_date, daily_streak, period_key, period_taps, last_update,
                                  last_daily_bonus_ts, turbo_until, refill_charges, refill_reset_ts,
                                  usdt_balance, usdt_deposited, usdt_withdrawn, group_id, group_role, vault_gram,
                                  last_anomaly_claimed, heat, last_heat_ts, gram_deposited, gram_withdrawn, gram_withdraw_address)
               VALUES (?, ?, ?, ?, ?, ?, 0.0, 0, ?, 0, 0.0, '[]', '', 0, '', 0, ?, 0.0, 0.0, ?, ?,
                       0.0, 0.0, 0.0, NULL, '', 0.0, '', 0.0, ?, 0.0, 0.0, '')""",
            (
                int(user_id),
                username,
                init_bal,
                MAX_ENERGY_BASE,
                MAX_ENERGY_BASE,
                BASE_REWARD_PER_TAP,
                valid_ref,
                now,
                REFILL_MAX_CHARGES,
                now + REFILL_RESET_SEC,
                now,
            ),
        )
        if valid_ref:
            ref_exists = db.fetchone("SELECT user_id FROM users WHERE user_id = ?", (valid_ref,))
            if ref_exists:
                db.execute("UPDATE users SET ref_count = COALESCE(ref_count, 0) + 1 WHERE user_id = ?", (valid_ref,))
                log_user_event(valid_ref, "👥", "Новый реферал присоединился", f"ID {int(user_id)}", now)
        log_user_event(int(user_id), "⛏️", "Регистрация в Gram Miner", f"+{init_bal:.6f} GRAM", now)
        row = db.fetchone(
            """SELECT user_id, username, balance, energy, max_energy, reward_per_tap, auto_per_sec,
                      total_taps, referrer_id, ref_count, ref_earned, purchased_upgrades,
                      daily_claim_date, daily_streak, period_key, period_taps, last_update,
                      last_daily_bonus_ts, turbo_until, refill_charges, refill_reset_ts,
                      usdt_balance, usdt_deposited, usdt_withdrawn, group_id, group_role, vault_gram,
                      last_anomaly_claimed, heat, last_heat_ts, gram_deposited, gram_withdrawn, gram_withdraw_address
               FROM users WHERE user_id = ?""",
            (int(user_id),),
        )

    max_energy = int(row[4] or MAX_ENERGY_BASE)
    energy = max(0.0, min(float(max_energy), float(row[3] or 0.0)))
    auto_per_sec = float(row[6] or 0.0)
    last_update = float(row[16] or now)
    elapsed = max(0.0, now - last_update)
    capped_elapsed = min(elapsed, OFFLINE_CAP_SECONDS)

    if energy < max_energy:
        new_energy = min(float(max_energy), energy + elapsed * ENERGY_REGEN_PER_SEC)
    else:
        new_energy = float(max_energy)

    vault_gain = round(capped_elapsed * auto_per_sec, 10)
    new_vault = round(float(row[26] or 0.0) + vault_gain, 10)

    refill_charges = int(row[19] if row[19] is not None else REFILL_MAX_CHARGES)
    refill_reset_ts = float(row[20] or 0.0)
    if refill_reset_ts <= 0.0 or now >= refill_reset_ts:
        refill_charges = REFILL_MAX_CHARGES
        refill_reset_ts = now + REFILL_RESET_SEC

    cooled_heat, _ = compute_heat_state(float(row[28] or 0.0), float(row[29] or now), now)
    clean_uname = username if username else str(row[1] or "")

    db.execute(
        """UPDATE users
           SET username = ?, energy = ?, last_update = ?, vault_gram = ?,
               refill_charges = ?, refill_reset_ts = ?, heat = ?, last_heat_ts = ?
           WHERE user_id = ?""",
        (clean_uname, new_energy, now, new_vault, refill_charges, refill_reset_ts, cooled_heat, now, int(user_id)),
    )

    return db.fetchone(
        """SELECT user_id, username, balance, energy, max_energy, reward_per_tap, auto_per_sec,
                  total_taps, referrer_id, ref_count, ref_earned, purchased_upgrades,
                  daily_claim_date, daily_streak, period_key, period_taps, last_update,
                  last_daily_bonus_ts, turbo_until, refill_charges, refill_reset_ts,
                  usdt_balance, usdt_deposited, usdt_withdrawn, group_id, group_role, vault_gram,
                  last_anomaly_claimed, heat, last_heat_ts, gram_deposited, gram_withdrawn, gram_withdraw_address
           FROM users WHERE user_id = ?""",
        (int(user_id),),
    )


def get_user_dict(user_id: int) -> dict:
    now = time.time()
    r = sync_user(user_id)
    try:
        purchased = json.loads(r[11] or "[]")
    except Exception:
        purchased = []
    turbo_until = float(r[18] or 0.0)
    turbo_left = max(0.0, turbo_until - now)
    turbo_cd_left = max(0.0, (turbo_until + TURBO_COOLDOWN_SEC) - now) if turbo_left <= 0 else 0.0
    heat_val, heat_mult = compute_heat_state(float(r[28] or 0.0), float(r[29] or now), now)

    anom = get_anomaly_state(now)
    anom["claimed"] = str(r[27] or "") == anom["anomaly_id"]

    today_str = _utc_day_str(now)
    claimed_today = str(r[12] or "") == today_str
    streak = int(r[13] or 0)
    next_streak_preview = streak + 1 if not claimed_today else max(1, streak)
    daily_reward_preview = round(DAILY_REWARD_BASE_GRAM + (next_streak_preview - 1) * DAILY_REWARD_STEP_GRAM, 8)

    bot_username = ""
    try:
        bot_username = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
    except Exception:
        bot_username = ""
    ref_link = (
        f"https://t.me/{bot_username}?start={int(r[0])}"
        if bot_username
        else f"{WEBAPP_URL}?ref={int(r[0])}"
    )

    return {
        "user_id": int(r[0]),
        "username": str(r[1] or ""),
        "is_admin": _is_admin(int(r[0])),
        "balance": round(float(r[2] or 0.0), 10),
        "gram_deposited": round(float(r[30] or 0.0), 10),
        "gram_withdrawn": round(float(r[31] or 0.0), 10),
        "gram_withdraw_address": str(r[32] or ""),
        "energy": round(float(r[3] or 0.0), 2),
        "max_energy": int(r[4] or MAX_ENERGY_BASE),
        "reward_per_tap": round(float(r[5] or BASE_REWARD_PER_TAP), 10),
        "auto_per_sec": round(float(r[6] or 0.0), 10),
        "total_taps": int(r[7] or 0),
        "referrer_id": int(r[8]) if r[8] else None,
        "ref_count": int(r[9] or 0),
        "ref_earned": round(float(r[10] or 0.0), 10),
        "ref_link": ref_link,
        "purchased_upgrades": purchased,
        "vault_gram": round(float(r[26] or 0.0), 10),
        "usdt_balance": round(float(r[21] or 0.0), 4),
        "usdt_deposited": round(float(r[22] or 0.0), 4),
        "usdt_withdrawn": round(float(r[23] or 0.0), 4),
        "daily": {
            "claimed_today": claimed_today,
            "streak": streak,
            "reward_gram": daily_reward_preview,
        },
        "heat": heat_val,
        "heat_mult": heat_mult,
        "boosts": {
            "turbo_active_left": round(turbo_left, 1),
            "turbo_cooldown_left": round(turbo_cd_left, 1),
            "refill_charges": int(r[19] if r[19] is not None else REFILL_MAX_CHARGES),
            "refill_max": REFILL_MAX_CHARGES,
            "refill_reset_left": max(0, int(float(r[20] or 0.0) - now)),
        },
        "upgrades_catalog": GRAM_UPGRADES,
        "anomaly": anom,
        "boss": get_boss_payload(int(r[0]), now),
        "events": get_recent_events(int(r[0]), 8),
    }


def resolve_user_row_by_target(target: str):
    cleaned = (target or "").strip()
    if not cleaned:
        return None
    if cleaned.isdigit():
        return db.fetchone("SELECT user_id, username, balance FROM users WHERE user_id = ?", (int(cleaned),))
    uname = cleaned.lstrip("@").strip()
    if not uname:
        return None
    return db.fetchone(
        "SELECT user_id, username, balance FROM users WHERE LOWER(username) = LOWER(?)",
        (uname,),
    )


async def apply_admin_gram_change(target_row: tuple, amount_gram: float, mode: str = "add") -> tuple[float, str]:
    target_uid = int(target_row[0])
    target_uname = str(target_row[1] or "")
    cur_bal = float(target_row[2] or 0.0)
    amt = float(amount_gram)

    if mode == "set":
        new_bal = max(0.0, round(amt, 10))
        added_delta = round(new_bal - cur_bal, 10)
        status_msg = f"Установлен баланс {new_bal:.8f} GRAM"
    else:
        new_bal = max(0.0, round(cur_bal + amt, 10))
        added_delta = round(new_bal - cur_bal, 10)
        sign = "+" if amt >= 0 else ""
        status_msg = f"Начислено {sign}{amt:.8f} GRAM (итого {new_bal:.8f} GRAM)"

    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, target_uid))
    log_user_event(target_uid, "🛡️", "Корректировка баланса админом", f"{added_delta:+.8f} GRAM")

    if added_delta > 0:
        try:
            await bot.send_message(
                target_uid,
                f"🎁 <b>Администратор начислил вам GRAM!</b>\n"
                f"• Получено: <b>+{added_delta:.8f} GRAM</b>\n"
                f"• Текущий баланс: <b>{new_bal:.8f} GRAM</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass

    label = f"@{target_uname}" if target_uname else f"ID {target_uid}"
    return new_bal, f"{status_msg} для {label}"


class AuthPayload(BaseModel):
    init_data: str


class MinePayload(BaseModel):
    init_data: str
    taps: int = 1


class BoostPayload(BaseModel):
    init_data: str
    boost_type: str


class BuyUpgradePayload(BaseModel):
    init_data: str
    upgrade_id: str


class ClaimAnomalyPayload(BaseModel):
    init_data: str
    anomaly_id: str = ""


class GramActionPayload(BaseModel):
    init_data: str
    action: str
    amount: float
    address: str = ""


class UsdtActionPayload(BaseModel):
    init_data: str
    action: str
    amount: float
    address: str = ""


class AdminGramPayload(BaseModel):
    init_data: str
    target: str
    amount_gram: float
    mode: str = "add"


app = FastAPI(title="Gram Miner")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_active_boss(time.time())
    poll_task = asyncio.create_task(dp.start_polling(bot))
    try:
        yield
    finally:
        poll_task.cancel()
        try:
            await poll_task
        except asyncio.CancelledError:
            pass
        await bot.session.close()


app.router.lifespan_context = lifespan


@app.post("/api/state")
def api_state(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/mine")
def api_mine(payload: MinePayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)

    now = time.time()
    req_taps = max(1, min(int(payload.taps or 1), 30))
    energy = float(r[3] or 0.0)
    tap_reward = float(r[5] or BASE_REWARD_PER_TAP)
    total_taps = int(r[7] or 0)
    turbo_until = float(r[18] or 0.0)
    is_turbo = now < turbo_until

    available_taps = min(req_taps, int(energy))
    if available_taps <= 0:
        raise HTTPException(status_code=400, detail="Недостаточно энергии")

    cur_heat, heat_mult = compute_heat_state(float(r[28] or 0.0), float(r[29] or now), now)
    next_heat = cur_heat + available_taps * (HEAT_PER_TAP * (1.2 if is_turbo else 1.0))
    overheated = False
    penalty_energy = 0.0

    if next_heat >= 100.0:
        overheated = True
        next_heat = 25.0
        penalty_energy = HEAT_OVERHEAT_PENALTY_ENERGY

    turbo_mult = 2.0 if is_turbo else 1.0
    earned = round(available_taps * tap_reward * turbo_mult * heat_mult, 10)
    new_energy = max(0.0, round(energy - available_taps - penalty_energy, 2))
    new_bal = round(float(r[2] or 0.0) + earned, 10)
    new_total_taps = total_taps + available_taps

    db.execute(
        """UPDATE users
           SET balance = ?, energy = ?, total_taps = ?, last_update = ?, heat = ?, last_heat_ts = ?
           WHERE user_id = ?""",
        (new_bal, new_energy, new_total_taps, now, round(next_heat, 2), now, uid),
    )

    if overheated:
        log_user_event(uid, "🔥", "Перегрев ядра! Сброс до 25%", f"-{int(penalty_energy)} ⚡", now)

    apply_boss_damage(uid, available_taps, is_turbo=is_turbo, now_ts=now)

    return {
        "ok": True,
        "earned": earned,
        "overheated": overheated,
        "user": get_user_dict(uid),
    }


@app.post("/api/boost")
def api_boost(payload: BoostPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)
    now = time.time()
    btype = (payload.boost_type or "").strip().lower()

    if btype == "turbo":
        turbo_until = float(r[18] or 0.0)
        if now < turbo_until:
            raise HTTPException(status_code=400, detail="Турбо уже активно")
        cd_until = turbo_until + TURBO_COOLDOWN_SEC
        if turbo_until > 0 and now < cd_until:
            left = int(cd_until - now)
            raise HTTPException(status_code=400, detail=f"Турбо на перезарядке ({left}с)")
        new_turbo_until = round(now + TURBO_DURATION_SEC, 2)
        db.execute("UPDATE users SET turbo_until = ? WHERE user_id = ?", (new_turbo_until, uid))
        log_user_event(uid, "🚀", "Активирован буст Турбо (x2)", f"{int(TURBO_DURATION_SEC)}с", now)
        return {"ok": True, "user": get_user_dict(uid)}

    if btype == "refill":
        charges = int(r[19] if r[19] is not None else REFILL_MAX_CHARGES)
        max_e = float(r[4] or MAX_ENERGY_BASE)
        if charges <= 0:
            raise HTTPException(status_code=400, detail="Заряды пополнения энергии закончились")
        if float(r[3] or 0.0) >= max_e - 1:
            raise HTTPException(status_code=400, detail="Энергия уже почти полная")
        new_charges = charges - 1
        db.execute("UPDATE users SET energy = ?, refill_charges = ? WHERE user_id = ?", (max_e, new_charges, uid))
        log_user_event(uid, "🔋", "Быстрое пополнение энергии", f"Осталось зарядов: {new_charges}", now)
        return {"ok": True, "user": get_user_dict(uid)}

    raise HTTPException(status_code=400, detail="Неизвестный тип буста")


@app.post("/api/daily-claim")
def api_daily_claim(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)
    now = time.time()
    today_str = _utc_day_str(now)
    last_date = str(r[12] or "")
    cur_streak = int(r[13] or 0)

    if last_date == today_str:
        raise HTTPException(status_code=400, detail="Ежедневный бонус уже получен сегодня")

    yesterday_str = _utc_day_str(now - 86400.0)
    next_streak = (cur_streak + 1) if last_date == yesterday_str else 1
    reward = round(DAILY_REWARD_BASE_GRAM + (next_streak - 1) * DAILY_REWARD_STEP_GRAM, 8)
    new_bal = round(float(r[2] or 0.0) + reward, 10)

    db.execute(
        "UPDATE users SET balance = ?, daily_claim_date = ?, daily_streak = ?, last_daily_bonus_ts = ? WHERE user_id = ?",
        (new_bal, today_str, next_streak, now, uid),
    )
    log_user_event(uid, "🎁", f"Ежедневный бонус (день {next_streak})", f"+{reward:.6f} GRAM", now)
    return {"ok": True, "reward_gram": reward, "streak": next_streak, "user": get_user_dict(uid)}


@app.post("/api/claim-vault")
def api_claim_vault(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)
    now = time.time()
    vault = float(r[26] or 0.0)
    if vault <= 0.0:
        raise HTTPException(status_code=400, detail="Хранилище пока пустое")

    new_bal = round(float(r[2] or 0.0) + vault, 10)
    db.execute("UPDATE users SET balance = ?, vault_gram = 0.0 WHERE user_id = ?", (new_bal, uid))
    log_user_event(uid, "🏦", "Собран доход из хранилища", f"+{vault:.8f} GRAM", now)
    return {"ok": True, "claimed_gram": vault, "user": get_user_dict(uid)}


@app.post("/api/cool-core")
def api_cool_core(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)

    now = time.time()
    cur_energy = float(r[3] or 0.0)
    cur_heat, _ = compute_heat_state(float(r[28] or 0.0), float(r[29] or now), now)

    if cur_heat <= 10.0:
        raise HTTPException(status_code=400, detail="Ядро уже охлаждено")
    if cur_energy < HEAT_COOL_COST_ENERGY:
        raise HTTPException(
            status_code=400,
            detail=f"Нужно минимум {int(HEAT_COOL_COST_ENERGY)} энергии для сброса тепла",
        )

    new_energy = max(0.0, round(cur_energy - HEAT_COOL_COST_ENERGY, 2))
    db.execute(
        "UPDATE users SET energy = ?, heat = 10.0, last_heat_ts = ? WHERE user_id = ?",
        (new_energy, now, uid),
    )
    log_user_event(uid, "❄️", "Ручное охлаждение ядра", f"-{int(HEAT_COOL_COST_ENERGY)} ⚡", now)
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/claim-anomaly")
def api_claim_anomaly(payload: ClaimAnomalyPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    now = time.time()
    anom = get_anomaly_state(now)
    if not anom["active"]:
        raise HTTPException(status_code=400, detail="Аномалия уже рассеялась")
    if payload.anomaly_id and payload.anomaly_id != anom["anomaly_id"]:
        raise HTTPException(status_code=400, detail="Эта аномалия уже неактуальна")

    row = db.fetchone("SELECT balance, last_anomaly_claimed FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    if str(row[1] or "") == anom["anomaly_id"]:
        raise HTTPException(status_code=400, detail="Вы уже собрали бонус этой аномалии")

    reward = float(ANOMALY_REWARD_GRAM)
    new_bal = round(float(row[0] or 0.0) + reward, 10)
    db.execute(
        "UPDATE users SET balance = ?, last_anomaly_claimed = ? WHERE user_id = ?",
        (new_bal, anom["anomaly_id"], uid),
    )
    log_user_event(uid, anom["icon"], f"Аномалия: {anom['title']}", f"+{reward:.6f} GRAM", now)
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/claim-boss-reward")
def api_claim_boss_reward(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    boss = ensure_active_boss(time.time())
    raid_id = int(boss[0])
    status = str(boss[7])
    reward = float(boss[5] or 0.0)
    min_contrib = float(boss[6] or BOSS_MIN_CONTRIBUTION)

    if status != "defeated":
        raise HTTPException(status_code=400, detail="Босс ещё не повержен общими силами")

    contrib = db.fetchone(
        "SELECT damage, claimed FROM boss_contributions WHERE raid_id = ? AND user_id = ?",
        (raid_id, uid),
    )
    if not contrib or float(contrib[0] or 0.0) < min_contrib:
        raise HTTPException(
            status_code=400,
            detail=f"Нужно нанести минимум {int(min_contrib)} урона в этом рейде",
        )
    if int(contrib[1] or 0) == 1:
        raise HTTPException(status_code=400, detail="Награда за этот рейд уже получена")

    u_row = db.fetchone("SELECT balance FROM users WHERE user_id = ?", (uid,))
    new_bal = round(float((u_row[0] if u_row else 0.0) or 0.0) + reward, 10)
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, uid))
    db.execute(
        "UPDATE boss_contributions SET claimed = 1 WHERE raid_id = ? AND user_id = ?",
        (raid_id, uid),
    )
    log_user_event(uid, "🏆", f"Награда за рейд #{boss[1]}", f"+{reward:.6f} GRAM")
    ensure_active_boss(time.time())
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/buy-gram-upgrade")
def api_buy_gram_upgrade(payload: BuyUpgradePayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)

    upg = next((u for u in GRAM_UPGRADES if u["id"] == payload.upgrade_id), None)
    if not upg:
        raise HTTPException(status_code=404, detail="Улучшение не найдено")

    bal = float(r[2] or 0.0)
    cost = float(upg["cost"])
    if bal < cost:
        raise HTTPException(status_code=400, detail="Недостаточно GRAM")

    try:
        purchased = json.loads(r[11] or "[]")
    except Exception:
        purchased = []
    if upg["id"] in purchased:
        raise HTTPException(status_code=400, detail="Улучшение уже куплено")

    purchased.append(upg["id"])
    new_bal = round(bal - cost, 10)
    new_tap = round(float(r[5] or BASE_REWARD_PER_TAP) + float(upg.get("tap_add", 0.0)), 10)
    new_auto = round(float(r[6] or 0.0) + float(upg.get("auto_add", 0.0)), 10)
    new_max_e = int(r[4] or MAX_ENERGY_BASE) + int(upg.get("cap_add", 0))

    db.execute(
        """UPDATE users
           SET balance = ?, reward_per_tap = ?, auto_per_sec = ?, max_energy = ?, purchased_upgrades = ?
           WHERE user_id = ?""",
        (new_bal, new_tap, new_auto, new_max_e, json.dumps(purchased), uid),
    )
    log_user_event(uid, "🛒", f"Куплено: {upg['name']}", f"-{cost:.6f} GRAM")

    ref_id = int(r[8]) if r[8] else None
    if ref_id and ref_id != uid:
        ref_bonus = round(cost * REF_BONUS_SHARE, 10)
        if ref_bonus > 0:
            db.execute(
                """UPDATE users
                   SET balance = COALESCE(balance, 0.0) + ?,
                       ref_earned = COALESCE(ref_earned, 0.0) + ?
                   WHERE user_id = ?""",
                (ref_bonus, ref_bonus, ref_id),
            )
            log_user_event(ref_id, "👥", "Бонус с улучшения реферала", f"+{ref_bonus:.8f} GRAM")

    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/gram/action")
def api_gram_action(payload: GramActionPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)

    act = (payload.action or "").strip().lower()
    amt = float(payload.amount or 0.0)
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Сумма GRAM должна быть больше нуля")

    bal = float(r[2] or 0.0)
    g_dep = float(r[30] or 0.0)
    g_wd = float(r[31] or 0.0)
    cur_addr = str(r[32] or "")

    if act == "deposit":
        new_bal = round(bal + amt, 10)
        new_dep = round(g_dep + amt, 10)
        db.execute(
            "UPDATE users SET balance = ?, gram_deposited = ? WHERE user_id = ?",
            (new_bal, new_dep, uid),
        )
        log_user_event(uid, "💎", "Депозит GRAM", f"+{amt:.6f} GRAM")
        return {"ok": True, "message": f"Депозит +{amt:.6f} GRAM зачислен на баланс", "user": get_user_dict(uid)}

    if act == "withdraw":
        addr = (payload.address or cur_addr or "").strip()
        if len(addr) < 6:
            raise HTTPException(status_code=400, detail="Укажите корректный адрес кошелька для вывода GRAM")
        if bal < amt:
            raise HTTPException(status_code=400, detail="Недостаточно GRAM на балансе")
        new_bal = round(bal - amt, 10)
        new_wd = round(g_wd + amt, 10)
        db.execute(
            "UPDATE users SET balance = ?, gram_withdrawn = ?, gram_withdraw_address = ? WHERE user_id = ?",
            (new_bal, new_wd, addr, uid),
        )
        log_user_event(uid, "💸", "Вывод GRAM", f"-{amt:.6f} GRAM")
        return {"ok": True, "message": f"Заявка на вывод {amt:.6f} GRAM оформлена", "user": get_user_dict(uid)}

    raise HTTPException(status_code=400, detail="Неизвестное действие GRAM")


@app.post("/api/usdt/action")
def api_usdt_action(payload: UsdtActionPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    r = sync_user(uid, uname)

    act = (payload.action or "").strip().lower()
    amt = float(payload.amount or 0.0)
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Сумма должна быть больше нуля")

    usdt_bal = float(r[21] or 0.0)
    usdt_dep = float(r[22] or 0.0)
    usdt_wd = float(r[23] or 0.0)

    if act == "deposit":
        new_bal = round(usdt_bal + amt, 4)
        new_dep = round(usdt_dep + amt, 4)
        db.execute(
            "UPDATE users SET usdt_balance = ?, usdt_deposited = ? WHERE user_id = ?",
            (new_bal, new_dep, uid),
        )
        log_user_event(uid, "💵", "Пополнение USDT", f"+{amt:.2f} USDT")
        return {"ok": True, "message": f"Пополнено +{amt:.2f} USDT", "user": get_user_dict(uid)}

    if act == "withdraw":
        addr = (payload.address or "").strip()
        if len(addr) < 6:
            raise HTTPException(status_code=400, detail="Укажите корректный адрес кошелька")
        if usdt_bal < amt:
            raise HTTPException(status_code=400, detail="Недостаточно USDT на балансе")
        new_bal = round(usdt_bal - amt, 4)
        new_wd = round(usdt_wd + amt, 4)
        db.execute(
            "UPDATE users SET usdt_balance = ?, usdt_withdrawn = ? WHERE user_id = ?",
            (new_bal, new_wd, uid),
        )
        log_user_event(uid, "📤", "Вывод USDT", f"-{amt:.2f} USDT")
        return {"ok": True, "message": f"Заявка на вывод {amt:.2f} USDT оформлена", "user": get_user_dict(uid)}

    raise HTTPException(status_code=400, detail="Неизвестное действие USDT")


@app.post("/api/admin/gram")
async def api_admin_gram(payload: AdminGramPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    admin_uid, admin_uname = extract_user_id(data)
    sync_user(admin_uid, admin_uname)

    if not _is_admin(admin_uid):
        raise HTTPException(status_code=403, detail="Доступ разрешён только администратору")

    target_row = resolve_user_row_by_target(payload.target)
    if not target_row:
        raise HTTPException(status_code=404, detail="Участник не найден в базе")

    _, msg = await apply_admin_gram_change(target_row, payload.amount_gram, payload.mode)
    return {
        "ok": True,
        "message": msg,
        "user": get_user_dict(admin_uid),
    }


@dp.message(CommandStart())
async def cmd_start(message: Message):
    uid = message.from_user.id
    uname = message.from_user.username or message.from_user.first_name or ""
    parts = (message.text or "").split(maxsplit=1)
    ref_id = None
    if len(parts) > 1 and parts[1].strip().isdigit():
        ref_id = int(parts[1].strip())
    sync_user(uid, uname, referrer_id=ref_id)
    app_url = WEBAPP_URL if WEBAPP_URL.startswith("https://") else "https://miner-g6xq.onrender.com"
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⛏️ Открыть Gram Miner", web_app=WebAppInfo(url=app_url))]],
        resize_keyboard=True,
    )
    await message.answer(
        "Добро пожаловать в <b>Gram Miner</b>! Тапайте ядро, ловите аномалии и побеждайте боссов в рейде.",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.message(Command("addgram"))
async def cmd_addgram(message: Message):
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Формат: <code>/addgram &lt;id_или_@username&gt; &lt;gram&gt;</code>", parse_mode="HTML")
        return
    target_row = resolve_user_row_by_target(parts[1])
    if not target_row:
        await message.answer("Участник не найден.")
        return
    try:
        delta = float(parts[2].replace(",", "."))
    except ValueError:
        await message.answer("Некорректная сумма.")
        return
    new_bal, _ = await apply_admin_gram_change(target_row, delta, "add")
    await message.answer(
        f"✅ Баланс участника <code>{int(target_row[0])}</code> обновлён: <b>{new_bal:.8f} GRAM</b>",
        parse_mode="HTML",
    )


@dp.message(Command("setgram"))
async def cmd_setgram(message: Message):
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Формат: <code>/setgram &lt;id_или_@username&gt; &lt;gram&gt;</code>", parse_mode="HTML")
        return
    target_row = resolve_user_row_by_target(parts[1])
    if not target_row:
        await message.answer("Участник не найден.")
        return
    try:
        val = float(parts[2].replace(",", "."))
    except ValueError:
        await message.answer("Некорректная сумма.")
        return
    new_bal, _ = await apply_admin_gram_change(target_row, val, "set")
    await message.answer(
        f"✅ Установлен баланс участника <code>{int(target_row[0])}</code>: <b>{new_bal:.8f} GRAM</b>",
        parse_mode="HTML",
    )


HTML_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>Gram Miner</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #070b14;
      --card: rgba(15, 23, 42, 0.84);
      --border: rgba(148, 163, 184, 0.18);
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent2: #818cf8;
      --green: #34d399;
      --amber: #fbbf24;
      --danger: #fb7185;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #132238 0%, var(--bg) 62%);
      color: var(--text);
      min-height: 100vh;
      padding: 12px 12px 88px;
    }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    .header-card, .card, .item-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 22px;
      padding: 13px;
      box-shadow: 0 12px 28px rgba(2, 6, 23, 0.45);
    }
    .header-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .balance-val { font-size: 24px; font-weight: 900; margin-top: 4px; color: #7dd3fc; }
    .auto-pill {
      padding: 6px 10px;
      border-radius: 13px;
      background: rgba(56, 189, 248, 0.14);
      border: 1px solid rgba(125, 211, 252, 0.3);
      font-size: 11px;
      font-weight: 700;
    }
    .ios-icon {
      width: 34px;
      height: 34px;
      border-radius: 12px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: 17px;
      flex-shrink: 0;
      background: linear-gradient(145deg, rgba(125, 211, 252, 0.24), rgba(129, 140, 248, 0.16));
      border: 1px solid rgba(255, 255, 255, 0.14);
      box-shadow: 0 6px 14px rgba(2, 6, 23, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.22);
    }
    .ios-icon.violet {
      background: linear-gradient(145deg, rgba(192, 132, 252, 0.28), rgba(139, 92, 246, 0.14));
      border-color: rgba(216, 180, 254, 0.3);
    }
    .sound-btn {
      width: 34px;
      height: 34px;
      border-radius: 12px;
      border: 1px solid rgba(125, 211, 252, 0.35);
      background: linear-gradient(145deg, rgba(30, 41, 59, 0.9), rgba(15, 23, 42, 0.95));
      color: var(--text);
      font-size: 14px;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .sound-btn.muted { opacity: 0.55; }
    .panel { display: none; margin-top: 12px; }
    .panel.active { display: flex; flex-direction: column; align-items: center; gap: 10px; }
    .mine-zone { display: flex; flex-direction: column; align-items: center; margin: 6px 0; }
    .mine-btn {
      width: 176px;
      height: 176px;
      border-radius: 52px;
      border: 2px solid rgba(125, 211, 252, 0.48);
      background: radial-gradient(circle at 30% 25%, #38bdf8, #2563eb 62%, #1e1b4b);
      color: #fff;
      font-size: 54px;
      cursor: pointer;
      box-shadow: 0 18px 42px rgba(37, 99, 235, 0.42), inset 0 2px 10px rgba(255, 255, 255, 0.35);
      transition: transform 0.08s ease;
    }
    .mine-btn:active { transform: scale(0.95); }
    .energy-card, .heat-card, .anomaly-card { width: 100%; max-width: 420px; }
    .bar {
      width: 100%;
      height: 10px;
      border-radius: 999px;
      background: rgba(30, 41, 59, 0.9);
      overflow: hidden;
      border: 1px solid rgba(148, 163, 184, 0.16);
    }
    .fill { height: 100%; border-radius: 999px; transition: width 0.15s ease; }
    .heat-card.danger {
      border-color: rgba(239, 68, 68, 0.72);
      box-shadow: 0 10px 26px rgba(239, 68, 68, 0.22);
    }
    .anomaly-card {
      display: none;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 11px 13px;
      border-radius: 20px;
      background: linear-gradient(135deg, rgba(192, 132, 252, 0.24), rgba(56, 189, 248, 0.18));
      border: 1px solid rgba(216, 180, 254, 0.65);
    }
    .anomaly-card.visible { display: flex; }
    .boss-rage-card {
      border-color: rgba(251, 146, 60, 0.72) !important;
      box-shadow: 0 12px 30px rgba(234, 88, 12, 0.24) !important;
    }
    .rage-badge {
      background: linear-gradient(135deg, rgba(239, 68, 68, 0.35), rgba(251, 191, 36, 0.32));
      border-color: rgba(251, 191, 36, 0.65);
      color: #fef08a;
      animation: ragePulse 1.1s ease-in-out infinite;
    }
    @keyframes ragePulse {
      0%, 100% { transform: scale(1); }
      50% { transform: scale(1.05); }
    }
    .badge {
      font-size: 10px;
      font-weight: 800;
      padding: 3px 8px;
      border-radius: 10px;
      background: rgba(148, 163, 184, 0.16);
      border: 1px solid rgba(148, 163, 184, 0.25);
    }
    .hint { font-size: 11px; color: var(--muted); margin-top: 4px; }
    .item-card { width: 100%; max-width: 420px; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center; gap: 10px; }
    .btn-claim, .btn-sec, .boost-btn {
      border-radius: 15px;
      border: 1px solid rgba(125, 211, 252, 0.35);
      background: linear-gradient(135deg, #0284c7, #4f46e5);
      color: #fff;
      font-weight: 800;
      padding: 9px 12px;
      cursor: pointer;
    }
    .btn-sec { background: rgba(30, 41, 59, 0.9); color: var(--text); margin-top: 8px; }
    .boost-btn { background: rgba(30, 41, 59, 0.85); font-size: 11px; padding: 7px 8px; }
    .input {
      width: 100%;
      margin-top: 8px;
      padding: 10px 12px;
      border-radius: 14px;
      border: 1px solid var(--border);
      background: rgba(2, 6, 23, 0.65);
      color: var(--text);
      font-size: 13px;
    }
    .hist-list { display: flex; flex-direction: column; gap: 6px; }
    .hist-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 11px;
      padding: 6px 8px;
      border-radius: 12px;
      background: rgba(2, 6, 23, 0.45);
    }
    .bottom-nav {
      position: fixed;
      left: 10px;
      right: 10px;
      bottom: 10px;
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 4px;
      padding: 6px;
      border-radius: 20px;
      background: rgba(15, 23, 42, 0.94);
      border: 1px solid var(--border);
      backdrop-filter: blur(12px);
    }
    .tab-btn {
      border: 0;
      border-radius: 14px;
      padding: 9px 4px;
      background: transparent;
      color: var(--muted);
      font-weight: 800;
      font-size: 11px;
      cursor: pointer;
    }
    .tab-btn.active { background: rgba(56, 189, 248, 0.18); color: #fff; }
  </style>
</head>
<body>
  <div class="header-card">
    <div class="header-top">
      <div style="display:flex; align-items:center; gap:8px;">
        <span class="ios-icon">💎</span>
        <span style="font-size:12px; font-weight:800; color:var(--muted);">БАЛАНС GRAM</span>
      </div>
      <div style="display:flex; align-items:center; gap:6px;">
        <button type="button" class="sound-btn" id="soundToggleBtn" title="Звук">🔊</button>
        <div class="auto-pill mono" id="autoBadge">⚙️ +0.00000000/с</div>
      </div>
    </div>
    <div class="balance-val mono" id="balanceVal">0.00000000</div>
  </div>

  <section class="panel active" id="panel-mine">
    <div class="anomaly-card" id="anomalyCard">
      <div style="display:flex; align-items:center; gap:9px; min-width:0;">
        <span class="ios-icon violet" id="anomalyIcon">💠</span>
        <div style="min-width:0;">
          <div style="font-size:12px; font-weight:800;" id="anomalyTitle">Кристальный разлом</div>
          <div class="mono" style="font-size:10px; color:#e9d5ff; margin-top:2px;" id="anomalySub">+0.000040 GRAM • 14с</div>
        </div>
      </div>
      <button type="button" class="btn-claim mono" id="claimAnomalyBtn" style="padding:8px 11px; font-size:10px;">✨ Собрать</button>
    </div>

    <div class="mine-zone">
      <button type="button" class="mine-btn" id="mineBtn">⚛️</button>
    </div>

    <div class="card energy-card">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-size:12px; font-weight:800;">⚡ Энергия ядра</span>
        <span class="mono" style="font-size:11px;" id="energyText">1000 / 1000</span>
      </div>
      <div class="bar" style="margin-top:8px;">
        <div class="fill" id="energyFill" style="width:100%; background:linear-gradient(90deg, #38bdf8, #34d399);"></div>
      </div>
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:6px; margin-top:8px;">
        <button type="button" class="boost-btn mono" id="turboBoostBtn">🚀 Турбо x2</button>
        <button type="button" class="boost-btn mono" id="refillBoostBtn">🔋 Пополнить (3/3)</button>
      </div>
    </div>

    <div class="heat-card" id="heatCard">
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <div>
          <div style="font-size:12px; font-weight:800;" id="heatTitle">🌡️ Нагрев ядра: 0%</div>
          <div class="mono" style="font-size:10px; color:var(--muted); margin-top:2px;" id="heatMultText">Множитель: 1.00x • Риск перегрева: низкий</div>
        </div>
        <button type="button" class="btn-sec mono" id="coolCoreBtn" style="margin-top:0; padding:6px 10px; font-size:10px;">❄️ Сброс (-60⚡)</button>
      </div>
      <div class="bar" style="margin-top:8px;">
        <div class="fill" id="heatFill" style="width:0%; background:linear-gradient(90deg, #38bdf8, #fbbf24, #ef4444);"></div>
      </div>
    </div>

    <div class="card energy-card">
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <div>
          <div style="font-size:12px; font-weight:800;">🏦 Хранилище авто-дохода</div>
          <div class="mono" style="font-size:10px; color:var(--muted); margin-top:2px;" id="vaultText">Накоплено: 0.00000000 GRAM</div>
        </div>
        <button type="button" class="btn-claim mono" id="claimVaultBtn" style="padding:7px 10px; font-size:10px;">💎 Забрать</button>
      </div>
    </div>

    <div class="card energy-card" id="bossRaidCard">
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <div>
          <div style="font-size:12px; font-weight:800;" id="bossTitle">👾 Рейд #1 • Квантовый Страж</div>
          <div class="mono" style="font-size:10px; color:var(--muted); margin-top:2px;" id="bossHpText">HP: 50000 / 50000</div>
        </div>
        <span class="badge mono" id="bossRewardBadge">+0.000500 GRAM</span>
      </div>
      <div class="bar" style="margin-top:8px;">
        <div class="fill" id="bossHpFill" style="width:100%; background:linear-gradient(90deg, #fb7185, #fbbf24);"></div>
      </div>
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:8px;">
        <div class="mono" style="font-size:10px; color:#bae6fd;" id="bossContribText">Ваш урон: 0 / 25</div>
        <button type="button" class="btn-claim mono" id="claimBossBtn" style="display:none; padding:6px 10px; font-size:10px;">🏆 Забрать награду</button>
      </div>
      <div class="hist-list" id="bossTopList" style="max-height:110px; margin-top:8px;"></div>
    </div>
  </section>

  <section class="panel" id="panel-shop">
    <div id="upgradesList" style="width:100%; max-width:420px;"></div>
  </section>

  <section class="panel" id="panel-usdt">
    <div class="card" style="width:100%; max-width:420px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">💎 Депозит и вывод GRAM</span>
        <span class="badge mono" id="gramBalBadge">0.000000 GRAM</span>
      </div>
      <div class="hint mono" id="gramStats">Депозиты: 0.000000 • Выводы: 0.000000 GRAM</div>
      <input class="input mono" id="gramAmountInput" type="number" step="0.000001" placeholder="Сумма GRAM (например, 0.01)" />
      <input class="input mono" id="gramAddressInput" type="text" placeholder="Адрес кошелька для вывода GRAM" />
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:8px;">
        <button type="button" class="btn-claim" id="gramDepositBtn">➕ Депозит GRAM</button>
        <button type="button" class="btn-sec" style="margin-top:0;" id="gramWithdrawBtn">💸 Вывод GRAM</button>
      </div>
    </div>

    <div class="card" style="width:100%; max-width:420px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">💵 Баланс USDT</span>
        <span class="badge mono" id="usdtBalBadge">0.00 USDT</span>
      </div>
      <div class="hint mono" id="usdtStats">Пополнено: 0.00 • Выведено: 0.00 USDT</div>
      <input class="input mono" id="usdtAmountInput" type="number" step="0.01" placeholder="Сумма USDT (например, 10)" />
      <input class="input mono" id="usdtAddressInput" type="text" placeholder="Адрес кошелька для вывода (TON / TRC20)" />
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:8px;">
        <button type="button" class="btn-claim" id="usdtDepositBtn">➕ Пополнить</button>
        <button type="button" class="btn-sec" style="margin-top:0;" id="usdtWithdrawBtn">📤 Вывести</button>
      </div>
    </div>
  </section>

  <section class="panel" id="panel-profile">
    <div class="card" style="width:100%; max-width:420px;">
      <div style="font-weight:800; font-size:14px;" id="profileName">Игрок</div>
      <div class="hint mono" id="profileStats">Тапов: 0 • За клик: 0.00000001 GRAM</div>
    </div>

    <div class="card" style="width:100%; max-width:420px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">🎁 Ежедневный бонус</span>
        <span class="badge mono" id="dailyStreakBadge">Серия: 0 дн.</span>
      </div>
      <div class="hint mono" id="dailyHint">Награда: +0.000050 GRAM</div>
      <button type="button" class="btn-claim" style="width:100%; margin-top:8px;" id="dailyClaimBtn">Забрать бонус дня</button>
    </div>

    <div class="card" style="width:100%; max-width:420px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">👥 Реферальная система</span>
        <span class="badge mono" id="refCountBadge">Друзей: 0</span>
      </div>
      <div class="hint mono" id="refEarnedText">Заработано с рефералов: 0.00000000 GRAM (10% с улучшений)</div>
      <input class="input mono" id="refLinkInput" type="text" readonly />
      <button type="button" class="btn-sec" id="copyRefBtn">📋 Скопировать реферальную ссылку</button>
    </div>

    <div class="card" style="width:100%; max-width:420px;">
      <div style="font-weight:800; font-size:14px; margin-bottom:6px;">📜 Журнал событий</div>
      <div class="hist-list" id="eventsList" style="max-height:150px;"></div>
    </div>

    <div class="card" id="adminPanelCard" style="width:100%; max-width:420px; display:none; border-color: rgba(251, 191, 36, 0.45);">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">🛡️ Админ-панель • Выдача GRAM</span>
        <span class="badge mono">ADMIN</span>
      </div>
      <div class="hint">Начислите или спишите GRAM участнику по его Telegram ID или <code>@username</code>.</div>
      <input class="input mono" id="adminTargetInput" type="text" placeholder="ID участника или @username" />
      <input class="input mono" id="adminGramAmount" type="number" step="0.00000001" placeholder="Сумма GRAM (например, 0.5 или -0.1)" />
      <div style="display:grid; grid-template-columns:repeat(3, 1fr); gap:6px; margin-top:8px;">
        <button type="button" class="boost-btn mono" data-add-gram="0.01">+0.01</button>
        <button type="button" class="boost-btn mono" data-add-gram="0.1">+0.1</button>
        <button type="button" class="boost-btn mono" data-add-gram="1.0">+1.0</button>
      </div>
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:8px;">
        <button type="button" class="btn-claim" id="adminAddGramBtn">➕ Начислить GRAM</button>
        <button type="button" class="btn-sec" style="margin-top:0;" id="adminSetGramBtn">🎯 Задать баланс</button>
      </div>
    </div>
  </section>

  <nav class="bottom-nav">
    <button type="button" class="tab-btn active" data-tab="mine">⛏️ Майнинг</button>
    <button type="button" class="tab-btn" data-tab="shop">🛒 Улучшения</button>
    <button type="button" class="tab-btn" data-tab="usdt">💵 Кошелёк</button>
    <button type="button" class="tab-btn" data-tab="profile">👤 Профиль</button>
  </nav>

  <script>
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : {
      initData: "",
      expand: () => {},
      ready: () => {},
      showAlert: (m) => alert(m),
      HapticFeedback: null
    };
    tg.ready();
    tg.expand();

    const API_URL = window.location.origin;
    const initData = tg.initData || "";
    let state = null;
    let pendingTaps = 0;
    let flushTimer = null;

    let soundEnabled = localStorage.getItem("gram_sound_enabled") !== "0";
    let audioCtx = null;

    function getAudioCtx() {
      if (!soundEnabled) return null;
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return null;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
      return audioCtx;
    }

    function updateSoundBtn() {
      const btn = document.getElementById("soundToggleBtn");
      if (!btn) return;
      btn.textContent = soundEnabled ? "🔊" : "🔇";
      btn.classList.toggle("muted", !soundEnabled);
    }

    document.getElementById("soundToggleBtn").addEventListener("click", () => {
      soundEnabled = !soundEnabled;
      localStorage.setItem("gram_sound_enabled", soundEnabled ? "1" : "0");
      updateSoundBtn();
      if (soundEnabled) playTapSound(false);
    });
    updateSoundBtn();

    function playTapSound(isTurbo = false) {
      const ctx = getAudioCtx();
      if (!ctx) return;
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = isTurbo ? "triangle" : "sine";
      const baseFreq = isTurbo ? 340 : 210;
      osc.frequency.setValueAtTime(baseFreq, now);
      osc.frequency.exponentialRampToValueAtTime(baseFreq * 1.85, now + 0.055);
      gain.gain.setValueAtTime(0.001, now);
      gain.gain.linearRampToValueAtTime(isTurbo ? 0.11 : 0.08, now + 0.008);
      gain.gain.exponentialRampToValueAtTime(0.0008, now + 0.065);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.07);
    }

    function playWinSound(isRare = false) {
      const ctx = getAudioCtx();
      if (!ctx) return;
      const notes = isRare ? [523.25, 659.25, 783.99, 1046.5] : [440, 554.37, 659.25];
      notes.forEach((freq, idx) => {
        const start = ctx.currentTime + idx * 0.075;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "triangle";
        osc.frequency.setValueAtTime(freq, start);
        gain.gain.setValueAtTime(0.001, start);
        gain.gain.linearRampToValueAtTime(0.09, start + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0008, start + 0.24);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(start);
        osc.stop(start + 0.25);
      });
    }

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`panel-${btn.dataset.tab}`).classList.add("active");
      });
    });

    function getHeatMult(heatPct) {
      if (heatPct >= 85) return 1.8;
      if (heatPct >= 55) return 1.45;
      if (heatPct >= 30) return 1.2;
      return 1.0;
    }

    function renderHeat() {
      if (!state) return;
      const clamped = Math.max(0, Math.min(100, Number(state.heat || 0)));
      const mult = getHeatMult(clamped);
      const card = document.getElementById("heatCard");
      const titleEl = document.getElementById("heatTitle");
      const subEl = document.getElementById("heatMultText");
      const fillEl = document.getElementById("heatFill");
      if (card) card.classList.toggle("danger", clamped >= 75);
      if (titleEl) titleEl.textContent = `🌡️ Нагрев ядра: ${Math.round(clamped)}%`;
      if (fillEl) fillEl.style.width = `${clamped}%`;
      const risk = clamped >= 80 ? "КРИТИЧЕСКИЙ" : clamped >= 50 ? "высокий" : "низкий";
      if (subEl) subEl.textContent = `Множитель: ${mult.toFixed(2)}x • Риск перегрева: ${risk}`;
    }

    function renderBoostsAndVault() {
      if (!state) return;
      const b = state.boosts || {};
      const turboLeft = Number(b.turbo_active_left || 0);
      const turboCd = Number(b.turbo_cooldown_left || 0);
      const turboBtn = document.getElementById("turboBoostBtn");
      if (turboLeft > 0) {
        turboBtn.textContent = `🚀 Турбо x2 (${Math.ceil(turboLeft)}с)`;
        turboBtn.disabled = true;
      } else if (turboCd > 0) {
        turboBtn.textContent = `⏳ Турбо (${Math.ceil(turboCd)}с)`;
        turboBtn.disabled = true;
      } else {
        turboBtn.textContent = "🚀 Турбо x2";
        turboBtn.disabled = false;
      }

      const charges = Number(b.refill_charges || 0);
      const maxCharges = Number(b.refill_max || 3);
      const refillBtn = document.getElementById("refillBoostBtn");
      refillBtn.textContent = `🔋 Пополнить (${charges}/${maxCharges})`;
      refillBtn.disabled = charges <= 0;

      const vaultVal = Number(state.vault_gram || 0);
      document.getElementById("vaultText").textContent = `Накоплено: ${vaultVal.toFixed(8)} GRAM`;
      document.getElementById("claimVaultBtn").disabled = vaultVal <= 0;
    }

    function renderAnomaly() {
      if (!state) return;
      const a = state.anomaly;
      const card = document.getElementById("anomalyCard");
      if (!card) return;
      if (a && a.active && !a.claimed && Number(a.seconds_left || 0) > 0) {
        card.classList.add("visible");
        document.getElementById("anomalyIcon").textContent = a.icon || "💠";
        document.getElementById("anomalyTitle").textContent = a.title || "Редкая аномалия";
        document.getElementById("anomalySub").textContent =
          `+${Number(a.reward_gram || 0.00004).toFixed(6)} GRAM • осталось ${a.seconds_left}с`;
      } else {
        card.classList.remove("visible");
      }
    }

    function renderBoss() {
      if (!state || !state.boss) return;
      const b = state.boss;
      const card = document.getElementById("bossRaidCard");
      const isDefeated = b.status === "defeated";
      const inRage = !isDefeated && Number(b.hp_pct || 100) <= 20;
      if (card) card.classList.toggle("boss-rage-card", inRage);
      const rageTag = inRage ? ` <span class="badge mono rage-badge">🔥 ЯРОСТЬ x2</span>` : "";
      document.getElementById("bossTitle").innerHTML = isDefeated
        ? `🏆 Рейд #${b.round_num} • ${b.boss_name} повержен!`
        : `👾 Рейд #${b.round_num} • ${b.boss_name}${rageTag}`;
      document.getElementById("bossHpText").textContent = `HP: ${b.current_hp} / ${b.max_hp} (${b.hp_pct}%)`;
      document.getElementById("bossRewardBadge").textContent = `+${Number(b.reward_gram).toFixed(6)} GRAM`;
      const fillEl = document.getElementById("bossHpFill");
      fillEl.style.width = `${b.hp_pct}%`;
      fillEl.style.background = inRage
        ? "linear-gradient(90deg, #ef4444, #f97316, #fbbf24)"
        : "linear-gradient(90deg, #fb7185, #fbbf24)";

      const contribEl = document.getElementById("bossContribText");
      contribEl.textContent = b.my_claimed
        ? `Ваш урон: ${b.my_damage} • Награда получена`
        : `Ваш урон: ${b.my_damage} / ${b.min_contrib} (порог)`;

      const claimBtn = document.getElementById("claimBossBtn");
      claimBtn.style.display = b.can_claim ? "inline-block" : "none";

      const topEl = document.getElementById("bossTopList");
      const attackers = b.top_attackers || [];
      topEl.innerHTML = attackers.length
        ? attackers.map(a => `
            <div class="hist-row">
              <div><span class="mono" style="color:var(--amber);">#${a.rank}</span> <b>${a.name}</b> ${a.is_me ? '<span class="badge">ВЫ</span>' : ""}</div>
              <div class="mono" style="font-weight:800;">⚔️ ${a.damage}</div>
            </div>
          `).join("")
        : `<div class="hint">Атакуйте ядро, чтобы нанести первый урон боссу.</div>`;
    }

    function renderUpgrades() {
      if (!state) return;
      const list = document.getElementById("upgradesList");
      const purchased = state.purchased_upgrades || [];
      const catalog = state.upgrades_catalog || [];
      list.innerHTML = catalog.map(u => {
        const bought = purchased.includes(u.id);
        return `
          <div class="item-card">
            <div>
              <div style="font-weight:800; font-size:13px;">${u.name}</div>
              <div class="hint mono">Цена: ${Number(u.cost).toFixed(6)} GRAM</div>
            </div>
            <button type="button" class="btn-claim mono" data-buy="${u.id}" ${bought ? "disabled" : ""}>
              ${bought ? "Куплено" : "Купить"}
            </button>
          </div>
        `;
      }).join("");

      list.querySelectorAll("[data-buy]").forEach(btn => {
        btn.addEventListener("click", async () => {
          const res = await fetch(`${API_URL}/api/buy-gram-upgrade`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ init_data: initData, upgrade_id: btn.dataset.buy })
          });
          const data = await res.json();
          if (!res.ok) return tg.showAlert(data.detail || "Ошибка покупки");
          state = data.user;
          playWinSound(false);
          render();
        });
      });
    }

    function renderDailyAndEvents() {
      if (!state) return;
      const d = state.daily || {};
      const claimed = Boolean(d.claimed_today);
      document.getElementById("dailyStreakBadge").textContent = `Серия: ${Number(d.streak || 0)} дн.`;
      document.getElementById("dailyHint").textContent = `Награда: +${Number(d.reward_gram || 0.00005).toFixed(6)} GRAM`;
      const dBtn = document.getElementById("dailyClaimBtn");
      dBtn.disabled = claimed;
      dBtn.textContent = claimed ? "Получено сегодня" : "Забрать бонус дня";

      const evList = document.getElementById("eventsList");
      const events = state.events || [];
      evList.innerHTML = events.length
        ? events.map(ev => `
            <div class="hist-row">
              <div><span>${ev.icon}</span> <b>${ev.title}</b> <span class="mono" style="color:var(--muted);">${ev.time}</span></div>
              <div class="mono" style="color:#7dd3fc;">${ev.delta}</div>
            </div>
          `).join("")
        : `<div class="hint">Событий пока нет.</div>`;
    }

    function renderUsdtAndRefs() {
      if (!state) return;
      const gBal = Number(state.balance || 0);
      const gDep = Number(state.gram_deposited || 0);
      const gWd = Number(state.gram_withdrawn || 0);
      document.getElementById("gramBalBadge").textContent = `${gBal.toFixed(6)} GRAM`;
      document.getElementById("gramStats").textContent = `Депозиты: ${gDep.toFixed(6)} • Выводы: ${gWd.toFixed(6)} GRAM`;
      const gAddrEl = document.getElementById("gramAddressInput");
      if (gAddrEl && !gAddrEl.value && state.gram_withdraw_address) {
        gAddrEl.value = state.gram_withdraw_address;
      }

      const uBal = Number(state.usdt_balance || 0);
      const uDep = Number(state.usdt_deposited || 0);
      const uWd = Number(state.usdt_withdrawn || 0);
      document.getElementById("usdtBalBadge").textContent = `${uBal.toFixed(2)} USDT`;
      document.getElementById("usdtStats").textContent = `Пополнено: ${uDep.toFixed(2)} • Выведено: ${uWd.toFixed(2)} USDT`;

      document.getElementById("refCountBadge").textContent = `Друзей: ${Number(state.ref_count || 0)}`;
      document.getElementById("refEarnedText").textContent =
        `Заработано с рефералов: ${Number(state.ref_earned || 0).toFixed(8)} GRAM (10% с улучшений)`;
      document.getElementById("refLinkInput").value = state.ref_link || "";
    }

    function render() {
      if (!state) return;
      document.getElementById("balanceVal").textContent = Number(state.balance || 0).toFixed(8);
      document.getElementById("autoBadge").textContent = `⚙️ +${Number(state.auto_per_sec || 0).toFixed(8)}/с`;
      const e = Number(state.energy || 0);
      const maxE = Number(state.max_energy || 1000);
      document.getElementById("energyText").textContent = `${Math.floor(e)} / ${maxE}`;
      document.getElementById("energyFill").style.width = `${Math.max(0, Math.min(100, (e / Math.max(1, maxE)) * 100))}%`;
      document.getElementById("profileName").textContent = state.username ? `@${state.username}` : `Игрок #${state.user_id}`;
      document.getElementById("profileStats").textContent =
        `Тапов: ${state.total_taps || 0} • За клик: ${Number(state.reward_per_tap || 0).toFixed(8)} GRAM`;
      document.getElementById("adminPanelCard").style.display = state.is_admin ? "block" : "none";
      renderHeat();
      renderBoostsAndVault();
      renderAnomaly();
      renderBoss();
      renderUpgrades();
      renderDailyAndEvents();
      renderUsdtAndRefs();
    }

    async function flushTaps() {
      flushTimer = null;
      if (!initData || pendingTaps <= 0) return;
      const count = Math.min(pendingTaps, 25);
      pendingTaps = Math.max(0, pendingTaps - count);
      try {
        const res = await fetch(`${API_URL}/api/mine`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ init_data: initData, taps: count })
        });
        const data = await res.json();
        if (res.ok && data.user) {
          state = data.user;
          if (data.overheated) {
            if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("warning");
            tg.showAlert("🔥 Перегрев ядра! Тепло сброшено до 25%, применен штраф энергии.");
          }
          render();
        }
      } catch (_) {}
    }

    function flushPendingTapsKeepalive() {
      if (!initData || pendingTaps <= 0) return;
      const sendCount = Math.min(pendingTaps, 12);
      pendingTaps = Math.max(0, pendingTaps - sendCount);
      fetch(`${API_URL}/api/mine`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, taps: sendCount }),
        keepalive: true
      }).catch(() => {});
    }

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) flushPendingTapsKeepalive();
    });
    window.addEventListener("pagehide", flushPendingTapsKeepalive);

    const HEAT_PER_TAP_CLIENT = 2.2;

    document.getElementById("mineBtn").addEventListener("pointerdown", () => {
      if (!state) return;
      if (Number(state.energy || 0) < 1) return;

      const turboAct = Number((state.boosts && state.boosts.turbo_active_left) || 0) > 0;
      playTapSound(turboAct);
      if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");

      state.energy = Math.max(0, Number(state.energy) - 1);
      state.total_taps = Number(state.total_taps || 0) + 1;
      state.heat = Math.min(100, Number(state.heat || 0) + HEAT_PER_TAP_CLIENT);
      const mult = getHeatMult(state.heat) * (turboAct ? 2 : 1);
      state.balance = Number(state.balance || 0) + Number(state.reward_per_tap || 0) * mult;

      if (state.boss && state.boss.status === "active" && Number(state.boss.current_hp || 0) > 0) {
        const curPct = (Number(state.boss.current_hp) / Math.max(1, Number(state.boss.max_hp || 1))) * 100;
        const rageMult = curPct <= 20 ? 2 : 1;
        const hitDmg = Math.min(Number(state.boss.current_hp), rageMult * (turboAct ? 2 : 1));
        state.boss.current_hp = Math.max(0, Number(state.boss.current_hp) - hitDmg);
        state.boss.hp_pct = Number(((state.boss.current_hp / Math.max(1, Number(state.boss.max_hp || 1))) * 100).toFixed(2));
        state.boss.my_damage = Number(state.boss.my_damage || 0) + hitDmg;
      }

      pendingTaps += 1;
      if (!flushTimer) flushTimer = setTimeout(flushTaps, 260);
      render();
    });

    async function activateBoost(boostType) {
      const res = await fetch(`${API_URL}/api/boost`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, boost_type: boostType })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Буст недоступен");
      state = data.user;
      playWinSound(false);
      render();
    }

    document.getElementById("turboBoostBtn").addEventListener("click", () => activateBoost("turbo"));
    document.getElementById("refillBoostBtn").addEventListener("click", () => activateBoost("refill"));

    document.getElementById("claimVaultBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/claim-vault`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Хранилище пустое");
      state = data.user;
      playWinSound(false);
      render();
      tg.showAlert(`Собрано из хранилища: +${Number(data.claimed_gram).toFixed(8)} GRAM!`);
    });

    document.getElementById("dailyClaimBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/daily-claim`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Бонус недоступен");
      state = data.user;
      playWinSound(true);
      render();
      tg.showAlert(`Ежедневный бонус (день ${data.streak}): +${Number(data.reward_gram).toFixed(6)} GRAM!`);
    });

    document.getElementById("coolCoreBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/cool-core`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Не удалось охладить ядро");
      state = data.user;
      playTapSound(false);
      render();
    });

    document.getElementById("claimAnomalyBtn").addEventListener("click", async () => {
      const a = state && state.anomaly ? state.anomaly : {};
      const res = await fetch(`${API_URL}/api/claim-anomaly`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, anomaly_id: a.anomaly_id || "" })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Аномалия недоступна");
      state = data.user;
      playWinSound(true);
      if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      render();
      tg.showAlert(`Аномалия поймана: +${Number(data.reward_gram).toFixed(6)} GRAM!`);
    });

    document.getElementById("claimBossBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/claim-boss-reward`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Награда недоступна");
      state = data.user;
      playWinSound(true);
      if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      render();
      tg.showAlert(`Награда за рейд получена: +${Number(data.reward_gram).toFixed(6)} GRAM!`);
    });

    async function handleGramAction(action) {
      const amount = parseFloat(document.getElementById("gramAmountInput").value);
      const address = document.getElementById("gramAddressInput").value.trim();
      if (isNaN(amount) || amount <= 0) return tg.showAlert("Введите сумму GRAM больше нуля");
      const res = await fetch(`${API_URL}/api/gram/action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, action, amount, address })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка операции GRAM");
      state = data.user;
      playWinSound(false);
      render();
      tg.showAlert(data.message || "Операция GRAM выполнена");
    }

    document.getElementById("gramDepositBtn").addEventListener("click", () => handleGramAction("deposit"));
    document.getElementById("gramWithdrawBtn").addEventListener("click", () => handleGramAction("withdraw"));

    async function handleUsdtAction(action) {
      const amount = parseFloat(document.getElementById("usdtAmountInput").value);
      const address = document.getElementById("usdtAddressInput").value.trim();
      if (isNaN(amount) || amount <= 0) return tg.showAlert("Введите сумму USDT больше нуля");
      const res = await fetch(`${API_URL}/api/usdt/action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, action, amount, address })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка операции USDT");
      state = data.user;
      playWinSound(false);
      render();
      tg.showAlert(data.message || "Операция выполнена");
    }

    document.getElementById("usdtDepositBtn").addEventListener("click", () => handleUsdtAction("deposit"));
    document.getElementById("usdtWithdrawBtn").addEventListener("click", () => handleUsdtAction("withdraw"));

    document.getElementById("copyRefBtn").addEventListener("click", () => {
      const inp = document.getElementById("refLinkInput");
      if (!inp || !inp.value) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(inp.value).catch(() => {});
      }
      inp.select();
      tg.showAlert("Реферальная ссылка скопирована!");
    });

    document.querySelectorAll("[data-add-gram]").forEach(btn => {
      btn.addEventListener("click", () => {
        const cur = parseFloat(document.getElementById("adminGramAmount").value) || 0;
        const step = parseFloat(btn.dataset.addGram) || 0;
        document.getElementById("adminGramAmount").value = (cur + step).toFixed(8).replace(/\.?0+$/, "");
      });
    });

    async function sendAdminGramAction(mode) {
      const target = document.getElementById("adminTargetInput").value.trim();
      const amount = parseFloat(document.getElementById("adminGramAmount").value);
      if (!target) return tg.showAlert("Укажите ID участника или @username");
      if (isNaN(amount)) return tg.showAlert("Введите корректную сумму GRAM");
      const res = await fetch(`${API_URL}/api/admin/gram`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, target, amount_gram: amount, mode })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка выполнения действия");
      if (data.user) state = data.user;
      playWinSound(false);
      render();
      tg.showAlert(data.message || "Баланс обновлён!");
    }

    document.getElementById("adminAddGramBtn").addEventListener("click", () => sendAdminGramAction("add"));
    document.getElementById("adminSetGramBtn").addEventListener("click", () => sendAdminGramAction("set"));

    setInterval(() => {
      if (!state) return;
      const maxE = Number(state.max_energy || 1000);
      if (Number(state.energy || 0) < maxE) {
        state.energy = Math.min(maxE, Number(state.energy || 0) + 1);
      }
      if (Number(state.auto_per_sec || 0) > 0) {
        state.balance = Number(state.balance || 0) + Number(state.auto_per_sec || 0);
        state.vault_gram = Number(state.vault_gram || 0) + Number(state.auto_per_sec || 0);
      }
      if (state.boosts) {
        if (Number(state.boosts.turbo_active_left || 0) > 0) {
          state.boosts.turbo_active_left = Math.max(0, Number(state.boosts.turbo_active_left) - 1);
        } else if (Number(state.boosts.turbo_cooldown_left || 0) > 0) {
          state.boosts.turbo_cooldown_left = Math.max(0, Number(state.boosts.turbo_cooldown_left) - 1);
        }
      }
      state.heat = Math.max(0, Number(state.heat || 0) - 3.5);
      if (state.anomaly && state.anomaly.active && !state.anomaly.claimed) {
        state.anomaly.seconds_left = Math.max(0, Number(state.anomaly.seconds_left || 0) - 1);
        if (state.anomaly.seconds_left === 0) state.anomaly.active = false;
      }
      render();
    }, 1000);

    async function initApp() {
      if (!initData) {
        render();
        return;
      }
      const res = await fetch(`${API_URL}/api/state`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (res.ok && data.user) {
        state = data.user;
        render();
      }
    }

    initApp();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(content=HTML_PAGE)
