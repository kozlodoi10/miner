import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import random
import sqlite3
import time
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
import httpx
import uvicorn

try:
    import psycopg2
except ImportError:
    psycopg2 = None

BOT_TOKEN = os.getenv("BOT_TOKEN", "9248008736:AAH4CG2wd7-GvQIJWgdknT-yWcN0fOGPyNE")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
WEBAPP_URL = os.getenv("RENDER_EXTERNAL_URL", "https://example.com")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "")
CRYPTO_TESTNET = os.getenv("CRYPTO_TESTNET", "true").lower() == "true"
CRYPTO_API_BASE = (
    "https://testnet-pay.crypt.bot/api"
    if CRYPTO_TESTNET
    else "https://pay.crypt.bot/api"
)

BASE_TAP_POWER = 0.00000005
BASE_AUTO_PER_SEC = 0.00000001
MAX_ENERGY_BASE = 1000
ENERGY_REGEN_PER_SEC = 1.0

OFFLINE_CAP_SECONDS = 8 * 3600
REFILL_COOLDOWN_SEC = 1800
TURBO_DURATION_SEC = 20
TURBO_COOLDOWN_SEC = 120
TURBO_MULT = 3.0

MAX_TAPS_PER_REQUEST = 15
MAX_TAPS_PER_SEC = 14.0
MIN_MINE_INTERVAL_SEC = 0.45
MAX_BURST_WINDOW_SEC = 2.0

SURGE_SPAWN_INTERVAL_SEC = 75
SURGE_DURATION_SEC = 16
SURGE_REWARD_GRAM = 0.000025

GROUP_TRANSFER_FEE_RATE = 0.05
GROUP_QUEST_TAPS_TARGET = 10000
GROUP_QUEST_REWARD_GRAM = 0.0005

MIN_WITHDRAW_GRAM = 50.0
REQUIRED_REFERRALS = 15
WITHDRAW_ENTRY_USDT = 1.0

CLICK_UPGRADES = {
    "drill_mk1": {
        "id": "drill_mk1",
        "title": "Ударный бур",
        "desc": "Небольшой прирост ручного удара по ядру",
        "base_cost": 0.00004,
        "mult": 1.7,
        "add_power": 0.00000005,
        "add_auto": 0.0,
        "add_energy": 0,
    },
    "overdrive_tap": {
        "id": "overdrive_tap",
        "title": "Микро-импульс",
        "desc": "Точечный разгон силы клика",
        "base_cost": 0.00015,
        "mult": 1.85,
        "add_power": 0.00000015,
        "add_auto": 0.0,
        "add_energy": 0,
    },
    "battery_cell": {
        "id": "battery_cell",
        "title": "Батарея ядра",
        "desc": "Увеличивает максимальный запас энергии",
        "base_cost": 0.00007,
        "mult": 1.75,
        "add_power": 0.0,
        "add_auto": 0.0,
        "add_energy": 200,
    },
}

GRAM_MINERS = {
    "mini_rig": {
        "id": "mini_rig",
        "title": "Автомайнер S1",
        "desc": "Очень скромная фоновая добыча GRAM/сек",
        "base_cost": 0.00012,
        "mult": 1.9,
        "add_power": 0.0,
        "add_auto": 0.00000001,
        "add_energy": 0,
    },
    "server_rack": {
        "id": "server_rack",
        "title": "Серверная стойка",
        "desc": "Небольшой автомайнинг + батарея",
        "base_cost": 0.00045,
        "mult": 2.0,
        "add_power": 0.0,
        "add_auto": 0.00000005,
        "add_energy": 150,
    },
}

USDT_SERVERS = {
    "gpu_node": {
        "id": "gpu_node",
        "title": "GPU Node",
        "desc": "Клик +0.00000020 • Авто +0.00000008/с • +400⚡",
        "price_usdt": 1.0,
        "add_power": 0.00000020,
        "add_auto": 0.00000008,
        "add_energy": 400,
    },
    "blade_server": {
        "id": "blade_server",
        "title": "Blade Server",
        "desc": "Клик +0.00000100 • Авто +0.00000030/с • +800⚡",
        "price_usdt": 3.5,
        "add_power": 0.00000100,
        "add_auto": 0.00000030,
        "add_energy": 800,
    },
    "datacenter_rack": {
        "id": "datacenter_rack",
        "title": "Datacenter Rack",
        "desc": "Клик +0.00000400 • Авто +0.00000120/с • +2000⚡",
        "price_usdt": 10.0,
        "add_power": 0.00000400,
        "add_auto": 0.00000120,
        "add_energy": 2000,
    },
}

CASES = {
    "scout_crate": {
        "id": "scout_crate",
        "title": "Контейнер разведчика",
        "desc": "Быстрый дроп: GRAM, энергия или разгон клика",
        "cost_gram": 0.00015,
        "pool": [
            {"type": "gram", "value": 0.00006, "label": "+0.00006000 GRAM", "weight": 35},
            {"type": "gram", "value": 0.00025, "label": "Крит-дроп +0.00025000 GRAM!", "weight": 15},
            {"type": "energy_full", "value": 1.0, "label": "Полный заряд энергии ⚡", "weight": 25},
            {"type": "power_boost", "value": 0.00000002, "label": "Прошивка +0.00000002 к клику", "weight": 25},
        ],
    },
    "reactor_crate": {
        "id": "reactor_crate",
        "title": "Ядро реактора",
        "desc": "Повышенный шанс на крупные GRAM и фоновый автомайнинг",
        "cost_gram": 0.0006,
        "pool": [
            {"type": "gram", "value": 0.0003, "label": "+0.00030000 GRAM", "weight": 30},
            {"type": "gram", "value": 0.0012, "label": "Джекпот +0.00120000 GRAM!", "weight": 12},
            {"type": "auto_boost", "value": 0.00000001, "label": "Модуль автомайнинга +0.00000001/с", "weight": 28},
            {"type": "power_boost", "value": 0.00000006, "label": "Ядро +0.00000006 к клику", "weight": 30},
        ],
    },
}

TRANSFERABLE_SERVERS = {
    **{
        k: {
            "id": k,
            "title": v["title"],
            "source": "usdt",
            "add_power": float(v["add_power"]),
            "add_auto": float(v["add_auto"]),
            "add_energy": int(v["add_energy"]),
        }
        for k, v in USDT_SERVERS.items()
    },
    **{
        k: {
            "id": k,
            "title": v["title"],
            "source": "gram",
            "add_power": float(v["add_power"]),
            "add_auto": float(v["add_auto"]),
            "add_energy": int(v["add_energy"]),
        }
        for k, v in GRAM_MINERS.items()
    },
}

DAILY_QUESTS = [
    {
        "id": "daily_taps_250",
        "period": "daily",
        "title": "Дневная смена",
        "desc": "Сделайте 250 кликов за сегодня",
        "reward": 0.000015,
        "metric": "taps",
        "target": 250,
    },
    {
        "id": "daily_taps_800",
        "period": "daily",
        "title": "Ударный ритм дня",
        "desc": "Сделайте 800 кликов за сегодня",
        "reward": 0.000045,
        "metric": "taps",
        "target": 800,
    },
    {
        "id": "daily_gram_spent",
        "period": "daily",
        "title": "Инвестиция дня",
        "desc": "Потратьте 0.00015 GRAM на улучшения за сегодня",
        "reward": 0.00005,
        "metric": "gram_spent",
        "target": 0.00015,
    },
]

WEEKLY_QUESTS = [
    {
        "id": "weekly_taps_15000",
        "period": "weekly",
        "title": "Недельный марафон ядра",
        "desc": "Сложная цель: 15 000 кликов за текущую неделю",
        "reward": 0.0012,
        "metric": "taps",
        "target": 15000,
    },
    {
        "id": "weekly_gram_spent_002",
        "period": "weekly",
        "title": "Масштабная модернизация",
        "desc": "Сложная цель: потратьте 0.0025 GRAM на прокачку за неделю",
        "reward": 0.0018,
        "metric": "gram_spent",
        "target": 0.0025,
    },
    {
        "id": "weekly_refs_8",
        "period": "weekly",
        "title": "Сетевой вербовщик",
        "desc": "Сложная цель: всего 8+ приглашённых друзей",
        "reward": 0.0025,
        "metric": "total_refs",
        "target": 8,
    },
]

MONTHLY_QUESTS = [
    {
        "id": "monthly_taps_100000",
        "period": "monthly",
        "title": "Титан добычи месяца",
        "desc": "Экстремальная цель: 100 000 кликов за месяц",
        "reward": 0.01,
        "metric": "taps",
        "target": 100000,
    },
    {
        "id": "monthly_gram_spent_02",
        "period": "monthly",
        "title": "Главный архитектор фермы",
        "desc": "Экстремальная цель: потратьте 0.02 GRAM на прокачку за месяц",
        "reward": 0.015,
        "metric": "gram_spent",
        "target": 0.02,
    },
    {
        "id": "monthly_refs_15",
        "period": "monthly",
        "title": "Альянс из 15 участников",
        "desc": "Экстремальная цель: пригласите 15 друзей",
        "reward": 0.025,
        "metric": "total_refs",
        "target": 15,
    },
]

ALL_QUESTS = DAILY_QUESTS + WEEKLY_QUESTS + MONTHLY_QUESTS
USE_PG = bool(DATABASE_URL)


def get_period_keys(now_ts: float | None = None) -> tuple[str, str, str]:
    dt = datetime.fromtimestamp(time.time() if now_ts is None else now_ts, tz=timezone.utc)
    daily_key = dt.strftime("%Y-%m-%d")
    iso_y, iso_w, _ = dt.isocalendar()
    weekly_key = f"{iso_y}-W{iso_w:02d}"
    monthly_key = dt.strftime("%Y-%m")
    return daily_key, weekly_key, monthly_key


def get_surge_state(now_ts: float) -> dict:
    cycle_idx = int(now_ts // SURGE_SPAWN_INTERVAL_SEC)
    cycle_start = cycle_idx * SURGE_SPAWN_INTERVAL_SEC
    elapsed = now_ts - cycle_start
    active = elapsed <= SURGE_DURATION_SEC
    left = max(0, int(SURGE_DURATION_SEC - elapsed)) if active else 0
    next_in = 0 if active else max(0, int(SURGE_SPAWN_INTERVAL_SEC - elapsed))
    return {
        "cycle_id": f"surge_{cycle_idx}",
        "active": active,
        "seconds_left": left,
        "next_in_sec": next_in,
        "reward_gram": SURGE_REWARD_GRAM,
    }


class DBAdapter:
    def __init__(self):
        if USE_PG:
            if psycopg2 is None:
                raise RuntimeError("Установите psycopg2-binary в requirements.txt для работы с БД")
            self.conn = psycopg2.connect(DATABASE_URL, sslmode="require")
            self.conn.autocommit = True
        else:
            self.conn = sqlite3.connect("miner_v6.db", check_same_thread=False)

    def _sql(self, query: str) -> str:
        return query.replace("?", "%s") if USE_PG else query

    def _ensure_conn(self):
        if not USE_PG:
            return
        try:
            with self.conn.cursor() as c:
                c.execute("SELECT 1")
        except Exception:
            self.conn = psycopg2.connect(DATABASE_URL, sslmode="require")
            self.conn.autocommit = True

    def execute(self, query: str, params: tuple = ()):
        self._ensure_conn()
        sql = self._sql(query)
        if USE_PG:
            with self.conn.cursor() as c:
                c.execute(sql, params)
                return None
        cur = self.conn.cursor()
        cur.execute(sql, params)
        self.conn.commit()
        return cur

    def fetchone(self, query: str, params: tuple = ()):
        self._ensure_conn()
        sql = self._sql(query)
        if USE_PG:
            with self.conn.cursor() as c:
                c.execute(sql, params)
                return c.fetchone()
        cur = self.conn.cursor()
        cur.execute(sql, params)
        return cur.fetchone()

    def fetchall(self, query: str, params: tuple = ()):
        self._ensure_conn()
        sql = self._sql(query)
        if USE_PG:
            with self.conn.cursor() as c:
                c.execute(sql, params)
                return c.fetchall()
        cur = self.conn.cursor()
        cur.execute(sql, params)
        return cur.fetchall()

    def insert_group(self, name: str, owner_id: int, created_at: float) -> int:
        self._ensure_conn()
        if USE_PG:
            with self.conn.cursor() as c:
                c.execute(
                    """INSERT INTO groups (name, owner_id, created_at)
                       VALUES (%s, %s, %s) RETURNING id""",
                    (name, owner_id, created_at),
                )
                return int(c.fetchone()[0])
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO groups (name, owner_id, created_at)
               VALUES (?, ?, ?)""",
            (name, owner_id, created_at),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def insert_withdrawal(self, user_id: int, amount_gram: float, destination: str, created_at: float) -> int:
        self._ensure_conn()
        if USE_PG:
            with self.conn.cursor() as c:
                c.execute(
                    """INSERT INTO withdrawals (user_id, amount_gram, destination, status, created_at)
                       VALUES (%s, %s, %s, 'pending', %s) RETURNING id""",
                    (user_id, amount_gram, destination, created_at),
                )
                return int(c.fetchone()[0])
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO withdrawals (user_id, amount_gram, destination, status, created_at)
               VALUES (?, ?, ?, 'pending', ?)""",
            (user_id, amount_gram, destination, created_at),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def upsert_invoice(
        self,
        invoice_id: str,
        user_id: int,
        kind: str,
        item_id: str,
        label: str,
        amount_usdt: float,
        status: str,
        created_at: float,
    ):
        self._ensure_conn()
        if USE_PG:
            with self.conn.cursor() as c:
                c.execute(
                    """INSERT INTO invoices (invoice_id, user_id, kind, item_id, label, amount_usdt, status, fulfilled, created_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, 0, %s)
                       ON CONFLICT (invoice_id) DO UPDATE SET
                         user_id = EXCLUDED.user_id,
                         kind = EXCLUDED.kind,
                         item_id = EXCLUDED.item_id,
                         label = EXCLUDED.label,
                         amount_usdt = EXCLUDED.amount_usdt,
                         status = EXCLUDED.status,
                         created_at = EXCLUDED.created_at""",
                    (invoice_id, user_id, kind, item_id, label, amount_usdt, status, created_at),
                )
            return
        self.execute(
            """INSERT OR REPLACE INTO invoices (invoice_id, user_id, kind, item_id, label, amount_usdt, status, fulfilled, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (invoice_id, user_id, kind, item_id, label, amount_usdt, status, created_at),
        )

    def _add_column_if_missing(self, table: str, col_def: str):
        col_name = col_def.split()[0]
        try:
            if USE_PG:
                self.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col_def}")
            else:
                rows = self.fetchall(f"PRAGMA table_info({table})")
                existing = {str(r[1]) for r in rows}
                if col_name not in existing:
                    self.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")
        except Exception:
            pass

    def init_schema(self):
        id_col = "SERIAL PRIMARY KEY" if USE_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
        big_int = "BIGINT" if USE_PG else "INTEGER"
        flt = "DOUBLE PRECISION" if USE_PG else "REAL"

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS users (
            user_id {big_int} PRIMARY KEY,
            username TEXT,
            balance {flt} DEFAULT 0.0,
            energy {flt} DEFAULT 1000.0,
            max_energy INTEGER DEFAULT 1000,
            tap_power {flt} DEFAULT 0.00000005,
            auto_per_sec {flt} DEFAULT 0.00000001,
            total_taps {big_int} DEFAULT 0,
            referrals_count INTEGER DEFAULT 0,
            referred_by {big_int},
            withdraw_unlocked INTEGER DEFAULT 0,
            levels_json TEXT DEFAULT '{{}}',
            upgrades_json TEXT DEFAULT '{{}}',
            claimed_quests_json TEXT DEFAULT '{{}}',
            created_at {flt},
            last_update {flt},
            group_id INTEGER,
            daily_key TEXT DEFAULT '',
            weekly_key TEXT DEFAULT '',
            monthly_key TEXT DEFAULT '',
            daily_taps {big_int} DEFAULT 0,
            weekly_taps {big_int} DEFAULT 0,
            monthly_taps {big_int} DEFAULT 0,
            daily_gram_spent {flt} DEFAULT 0.0,
            weekly_gram_spent {flt} DEFAULT 0.0,
            monthly_gram_spent {flt} DEFAULT 0.0,
            offline_vault {flt} DEFAULT 0.0,
            streak_days INTEGER DEFAULT 1,
            last_streak_day TEXT DEFAULT '',
            last_refill_at {flt} DEFAULT 0.0,
            last_turbo_at {flt} DEFAULT 0.0,
            turbo_until {flt} DEFAULT 0.0,
            last_mine_at {flt} DEFAULT 0.0,
            group_quest_claimed_week TEXT DEFAULT '',
            suspicious_hits {big_int} DEFAULT 0,
            last_surge_claimed TEXT DEFAULT '',
            streak_reward_day TEXT DEFAULT ''
        )
        """)

        for col in [
            "group_id INTEGER",
            "daily_key TEXT DEFAULT ''",
            "weekly_key TEXT DEFAULT ''",
            "monthly_key TEXT DEFAULT ''",
            f"daily_taps {big_int} DEFAULT 0",
            f"weekly_taps {big_int} DEFAULT 0",
            f"monthly_taps {big_int} DEFAULT 0",
            f"daily_gram_spent {flt} DEFAULT 0.0",
            f"weekly_gram_spent {flt} DEFAULT 0.0",
            f"monthly_gram_spent {flt} DEFAULT 0.0",
            f"offline_vault {flt} DEFAULT 0.0",
            "streak_days INTEGER DEFAULT 1",
            "last_streak_day TEXT DEFAULT ''",
            f"last_refill_at {flt} DEFAULT 0.0",
            f"last_turbo_at {flt} DEFAULT 0.0",
            f"turbo_until {flt} DEFAULT 0.0",
            f"last_mine_at {flt} DEFAULT 0.0",
            "group_quest_claimed_week TEXT DEFAULT ''",
            f"suspicious_hits {big_int} DEFAULT 0",
            "last_surge_claimed TEXT DEFAULT ''",
            "streak_reward_day TEXT DEFAULT ''",
        ]:
            self._add_column_if_missing("users", col)

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS groups (
            id {id_col},
            name TEXT NOT NULL,
            owner_id {big_int} NOT NULL,
            created_at {flt}
        )
        """)

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS group_transfers (
            id {id_col},
            group_id INTEGER NOT NULL,
            sender_id {big_int} NOT NULL,
            recipient_id {big_int} NOT NULL,
            transfer_type TEXT NOT NULL,
            item_code TEXT NOT NULL,
            amount_value {flt} NOT NULL,
            created_at {flt}
        )
        """)

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS invoices (
            invoice_id TEXT PRIMARY KEY,
            user_id {big_int} NOT NULL,
            kind TEXT NOT NULL,
            item_id TEXT NOT NULL,
            label TEXT DEFAULT '',
            amount_usdt {flt} NOT NULL,
            status TEXT DEFAULT 'active',
            fulfilled INTEGER DEFAULT 0,
            created_at {flt}
        )
        """)

        self.execute(f"""
        CREATE TABLE IF NOT EXISTS withdrawals (
            id {id_col},
            user_id {big_int} NOT NULL,
            amount_gram {flt} NOT NULL,
            destination TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            created_at {flt}
        )
        """)


db = DBAdapter()
db.init_schema()


def calc_cost(up: dict, current_level: int) -> float:
    return round(float(up["base_cost"]) * (float(up["mult"]) ** max(0, current_level)), 10)


def calc_streak_bonus(streak_days: int) -> float:
    return round(min(0.0005, 0.000015 * max(1, int(streak_days))), 10)


def _refresh_period_and_streak(row: tuple, now_ts: float) -> tuple:
    d_key, w_key, m_key = get_period_keys(now_ts)
    cur_d = str(row[17] or "")
    cur_w = str(row[18] or "")
    cur_m = str(row[19] or "")

    d_taps = int(row[20] or 0) if cur_d == d_key else 0
    w_taps = int(row[21] or 0) if cur_w == w_key else 0
    m_taps = int(row[22] or 0) if cur_m == m_key else 0

    d_spent = float(row[23] or 0.0) if cur_d == d_key else 0.0
    w_spent = float(row[24] or 0.0) if cur_w == w_key else 0.0
    m_spent = float(row[25] or 0.0) if cur_m == m_key else 0.0

    claimed_raw = json.loads(row[13] or "{}")
    if isinstance(claimed_raw, list):
        claimed_map = {
            "daily": [x for x in claimed_raw if str(x).startswith("daily_")],
            "weekly": [x for x in claimed_raw if str(x).startswith("weekly_")],
            "monthly": [x for x in claimed_raw if str(x).startswith("monthly_")],
        }
    else:
        claimed_map = {
            "daily": list(claimed_raw.get("daily") or []),
            "weekly": list(claimed_raw.get("weekly") or []),
            "monthly": list(claimed_raw.get("monthly") or []),
        }

    if cur_d != d_key:
        claimed_map["daily"] = []
    if cur_w != w_key:
        claimed_map["weekly"] = []
    if cur_m != m_key:
        claimed_map["monthly"] = []

    streak_days = int(row[27] or 1)
    last_streak_day = str(row[28] or "")
    yesterday_key = (datetime.fromtimestamp(now_ts, tz=timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")

    if not last_streak_day:
        streak_days = 1
        last_streak_day = d_key
    elif last_streak_day == d_key:
        pass
    elif last_streak_day == yesterday_key:
        streak_days += 1
        last_streak_day = d_key
    else:
        streak_days = 1
        last_streak_day = d_key

    if (
        cur_d != d_key
        or cur_w != w_key
        or cur_m != m_key
        or not isinstance(claimed_raw, dict)
        or str(row[28] or "") != last_streak_day
        or int(row[27] or 1) != streak_days
    ):
        db.execute(
            """UPDATE users
               SET daily_key = ?, weekly_key = ?, monthly_key = ?,
                   daily_taps = ?, weekly_taps = ?, monthly_taps = ?,
                   daily_gram_spent = ?, weekly_gram_spent = ?, monthly_gram_spent = ?,
                   claimed_quests_json = ?, streak_days = ?, last_streak_day = ?
               WHERE user_id = ?""",
            (
                d_key,
                w_key,
                m_key,
                d_taps,
                w_taps,
                m_taps,
                d_spent,
                w_spent,
                m_spent,
                json.dumps(claimed_map),
                streak_days,
                last_streak_day,
                int(row[0]),
            ),
        )
        return db.fetchone("SELECT * FROM users WHERE user_id = ?", (int(row[0]),))
    return row


def _quest_metric_value(quest: dict, row: tuple) -> float:
    metric = quest["metric"]
    period = quest["period"]
    refs = int(row[8] or 0)
    if metric == "total_refs":
        return float(refs)
    if metric == "taps":
        if period == "daily":
            return float(row[20] or 0)
        if period == "weekly":
            return float(row[21] or 0)
        return float(row[22] or 0)
    if metric == "gram_spent":
        if period == "daily":
            return float(row[23] or 0.0)
        if period == "weekly":
            return float(row[24] or 0.0)
        return float(row[25] or 0.0)
    return 0.0


def build_quests_state(row: tuple) -> list[dict]:
    claimed_raw = json.loads(row[13] or "{}")
    if isinstance(claimed_raw, list):
        claimed_map = {
            "daily": [x for x in claimed_raw if str(x).startswith("daily_")],
            "weekly": [x for x in claimed_raw if str(x).startswith("weekly_")],
            "monthly": [x for x in claimed_raw if str(x).startswith("monthly_")],
        }
    else:
        claimed_map = {
            "daily": list(claimed_raw.get("daily") or []),
            "weekly": list(claimed_raw.get("weekly") or []),
            "monthly": list(claimed_raw.get("monthly") or []),
        }

    out = []
    for q in ALL_QUESTS:
        period = q["period"]
        target = float(q["target"])
        val = _quest_metric_value(q, row)
        done = val >= target
        is_claimed = q["id"] in set(claimed_map.get(period, []))
        if q["metric"] == "gram_spent":
            prog_disp = round(min(target, val), 6)
            targ_disp = round(target, 6)
        else:
            prog_disp = int(min(target, val))
            targ_disp = int(target)

        out.append(
            {
                "id": q["id"],
                "period": period,
                "metric": q["metric"],
                "title": q["title"],
                "desc": q["desc"],
                "reward": float(q["reward"]),
                "progress": prog_disp,
                "target": targ_disp,
                "completed": done,
                "claimed": is_claimed,
            }
        )
    return out


def get_group_payload(group_id: int | None, current_user_id: int, user_claimed_week: str = "") -> dict | None:
    if not group_id:
        return None
    g = db.fetchone("SELECT id, name, owner_id, created_at FROM groups WHERE id = ?", (int(group_id),))
    if not g:
        return None

    gid = int(g[0])
    members_rows = db.fetchall(
        """SELECT user_id, username, balance, total_taps, weekly_taps, upgrades_json, levels_json
           FROM users WHERE group_id = ? ORDER BY weekly_taps DESC, balance DESC""",
        (gid,),
    )

    members = []
    total_bal = 0.0
    total_taps = 0
    group_weekly_taps = 0
    for r in members_rows:
        uid = int(r[0])
        uname = (r[1] or "").strip()
        bal = float(r[2] or 0.0)
        taps = int(r[3] or 0)
        w_taps = int(r[4] or 0)
        upgrades = json.loads(r[5] or "{}")
        levels = json.loads(r[6] or "{}")

        owned_servers = []
        for sid, meta in TRANSFERABLE_SERVERS.items():
            cnt = int(upgrades.get(sid, 0)) if meta["source"] == "usdt" else int(levels.get(sid, 0))
            if cnt > 0:
                owned_servers.append({"id": sid, "title": meta["title"], "count": cnt})

        total_bal += bal
        total_taps += taps
        group_weekly_taps += w_taps
        members.append(
            {
                "user_id": uid,
                "name": f"@{uname}" if uname else f"Игрок #{uid}",
                "balance": round(bal, 8),
                "total_taps": taps,
                "weekly_taps": w_taps,
                "servers": owned_servers,
                "is_me": uid == int(current_user_id),
            }
        )

    _, cur_w_key, _ = get_period_keys(time.time())
    tr_rows = db.fetchall(
        """SELECT id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at
           FROM group_transfers WHERE group_id = ? ORDER BY id DESC LIMIT 20""",
        (gid,),
    )
    name_by_id = {m["user_id"]: m["name"] for m in members}
    transfers = []
    for tr in tr_rows:
        s_id = int(tr[1])
        r_id = int(tr[2])
        ttype = str(tr[3])
        icode = str(tr[4])
        aval = float(tr[5] or 0.0)
        s_name = name_by_id.get(s_id, f"#{s_id}")
        r_name = name_by_id.get(r_id, f"#{r_id}")
        if ttype == "gram":
            desc = f"{s_name} → {r_name}: {aval:.8f} GRAM"
        elif ttype == "gram_fee":
            desc = f"Комиссия группы (5%): {aval:.8f} GRAM сожжено"
        else:
            srv_title = TRANSFERABLE_SERVERS.get(icode, {}).get("title", icode)
            desc = f"{s_name} → {r_name}: сервер «{srv_title}»"
        transfers.append(
            {
                "id": int(tr[0]),
                "desc": desc,
                "created_at": float(tr[6] or 0.0),
            }
        )

    return {
        "id": gid,
        "name": str(g[1]),
        "owner_id": int(g[2]),
        "members_count": len(members),
        "total_balance_gram": round(total_bal, 8),
        "total_taps": total_taps,
        "group_quest": {
            "progress": min(GROUP_QUEST_TAPS_TARGET, group_weekly_taps),
            "target": GROUP_QUEST_TAPS_TARGET,
            "reward": GROUP_QUEST_REWARD_GRAM,
            "completed": group_weekly_taps >= GROUP_QUEST_TAPS_TARGET,
            "claimed": user_claimed_week == cur_w_key,
        },
        "members": members,
        "transfers": transfers,
    }


def get_user_history(user_id: int) -> dict:
    inv_rows = db.fetchall(
        """SELECT invoice_id, kind, item_id, label, amount_usdt, status, created_at
           FROM invoices WHERE user_id = ? ORDER BY created_at DESC LIMIT 25""",
        (user_id,),
    )
    deposits = []
    total_paid_usdt = 0.0
    for r in inv_rows:
        amt = float(r[4] or 0.0)
        st = str(r[5] or "active")
        if st == "paid":
            total_paid_usdt = round(total_paid_usdt + amt, 4)
        deposits.append(
            {
                "invoice_id": str(r[0]),
                "kind": str(r[1]),
                "label": str(r[3] or r[2]),
                "amount_usdt": amt,
                "status": st,
                "created_at": float(r[6] or 0.0),
            }
        )

    wd_rows = db.fetchall(
        """SELECT id, amount_gram, destination, status, created_at
           FROM withdrawals WHERE user_id = ? ORDER BY id DESC LIMIT 25""",
        (user_id,),
    )
    withdrawals = [
        {
            "id": int(r[0]),
            "amount_gram": round(float(r[1] or 0.0), 8),
            "destination": str(r[2] or ""),
            "status": str(r[3] or "pending"),
            "created_at": float(r[4] or 0.0),
        }
        for r in wd_rows
    ]

    return {
        "total_paid_usdt": total_paid_usdt,
        "deposits": deposits,
        "withdrawals": withdrawals,
    }


def get_global_stats(current_user_id: int) -> dict:
    agg = db.fetchone(
        """SELECT COUNT(*), COALESCE(SUM(balance), 0.0),
                  COALESCE(SUM(total_taps), 0), COALESCE(SUM(auto_per_sec), 0.0)
           FROM users"""
    ) or (0, 0.0, 0, 0.0)

    top_rows = db.fetchall(
        """SELECT user_id, username, balance, total_taps
           FROM users ORDER BY balance DESC LIMIT 15"""
    )
    leaderboard = []
    for idx, r in enumerate(top_rows, start=1):
        uid = int(r[0])
        uname = (r[1] or "").strip()
        disp = f"@{uname}" if uname else f"Игрок #{uid}"
        leaderboard.append(
            {
                "rank": idx,
                "user_id": uid,
                "name": disp,
                "balance": round(float(r[2] or 0.0), 8),
                "total_taps": int(r[3] or 0),
                "is_me": uid == int(current_user_id),
            }
        )

    return {
        "total_users": int(agg[0] or 0),
        "total_balance_gram": round(float(agg[1] or 0.0), 8),
        "total_taps_all": int(agg[2] or 0),
        "total_auto_per_sec": round(float(agg[3] or 0.0), 8),
        "leaderboard": leaderboard,
    }


def get_user_dict(user_id: int):
    now = time.time()
    r = db.fetchone("SELECT * FROM users WHERE user_id = ?", (user_id,))
    if not r:
        return None
    r = _refresh_period_and_streak(r, now)
    if not r:
        return None

    levels = json.loads(r[11] or "{}")
    upgrades = json.loads(r[12] or "{}")

    gram_costs = {}
    for k, up in {**CLICK_UPGRADES, **GRAM_MINERS}.items():
        gram_costs[k] = calc_cost(up, int(levels.get(k, 0)))

    my_servers = []
    for sid, meta in TRANSFERABLE_SERVERS.items():
        cnt = int(upgrades.get(sid, 0)) if meta["source"] == "usdt" else int(levels.get(sid, 0))
        if cnt > 0:
            my_servers.append({"id": sid, "title": meta["title"], "count": cnt})

    d_key, w_key, m_key = get_period_keys(now)
    quests_state = build_quests_state(r)
    history = get_user_history(user_id)
    global_stats = get_global_stats(user_id)
    group_id = int(r[16]) if r[16] is not None else None
    claimed_week = str(r[33] or "")
    group_data = get_group_payload(group_id, user_id, claimed_week)

    last_refill = float(r[29] or 0.0)
    last_turbo = float(r[30] or 0.0)
    turbo_until = float(r[31] or 0.0)
    streak_days = int(r[27] or 1)
    streak_reward_day = str(r[36] if len(r) > 36 and r[36] else "")
    last_surge_claimed = str(r[35] if len(r) > 35 and r[35] else "")

    surge = get_surge_state(now)
    surge["claimed"] = last_surge_claimed == surge["cycle_id"]

    cases_payload = [
        {
            "id": c["id"],
            "title": c["title"],
            "desc": c["desc"],
            "cost_gram": float(c["cost_gram"]),
        }
        for c in CASES.values()
    ]

    return {
        "user_id": r[0],
        "username": r[1] or "",
        "balance": round(float(r[2]), 10),
        "energy": int(r[3]),
        "max_energy": int(r[4]),
        "tap_power": round(float(r[5]), 10),
        "auto_per_sec": round(float(r[6]), 10),
        "total_taps": int(r[7] or 0),
        "referrals_count": int(r[8] or 0),
        "required_referrals": REQUIRED_REFERRALS,
        "min_withdraw": MIN_WITHDRAW_GRAM,
        "withdraw_entry_usdt": WITHDRAW_ENTRY_USDT,
        "withdraw_unlocked": bool(int(r[10] or 0)),
        "levels": levels,
        "gram_costs": gram_costs,
        "upgrades": upgrades,
        "my_servers": my_servers,
        "cases": cases_payload,
        "surge": surge,
        "streak_bonus_gram": calc_streak_bonus(streak_days),
        "streak_reward_claimed": streak_reward_day == d_key,
        "offline_vault": round(float(r[26] or 0.0), 10),
        "streak_days": streak_days,
        "boosts": {
            "refill_cd_left": max(0, int(REFILL_COOLDOWN_SEC - (now - last_refill))),
            "turbo_cd_left": max(0, int(TURBO_COOLDOWN_SEC - (now - last_turbo))),
            "turbo_active_left": max(0, int(turbo_until - now)),
            "turbo_mult": TURBO_MULT,
        },
        "quests": quests_state,
        "period_keys": {"daily": d_key, "weekly": w_key, "monthly": m_key},
        "period_stats": {
            "daily_taps": int(r[20] or 0),
            "weekly_taps": int(r[21] or 0),
            "monthly_taps": int(r[22] or 0),
            "daily_gram_spent": round(float(r[23] or 0.0), 8),
            "weekly_gram_spent": round(float(r[24] or 0.0), 8),
            "monthly_gram_spent": round(float(r[25] or 0.0), 8),
        },
        "group": group_data,
        "created_at": float(r[14] or now),
        "total_paid_usdt": history["total_paid_usdt"],
        "deposits": history["deposits"],
        "withdrawals": history["withdrawals"],
        "global_stats": global_stats,
    }


def sync_user(user_id: int, username: str = ""):
    now = time.time()
    d_key, w_key, m_key = get_period_keys(now)
    row = db.fetchone("SELECT * FROM users WHERE user_id = ?", (user_id,))
    if not row:
        db.execute(
            """INSERT INTO users (
                   user_id, username, balance, energy, max_energy,
                   tap_power, auto_per_sec, total_taps, referrals_count,
                   referred_by, withdraw_unlocked, levels_json, upgrades_json,
                   claimed_quests_json, created_at, last_update,
                   group_id, daily_key, weekly_key, monthly_key,
                   daily_taps, weekly_taps, monthly_taps,
                   daily_gram_spent, weekly_gram_spent, monthly_gram_spent,
                   offline_vault, streak_days, last_streak_day
               ) VALUES (?, ?, 0.0, ?, ?, ?, ?, 0, 0, NULL, 0, '{}', '{}', '{}', ?, ?, NULL, ?, ?, ?, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 1, ?)""",
            (
                user_id,
                username,
                MAX_ENERGY_BASE,
                MAX_ENERGY_BASE,
                BASE_TAP_POWER,
                BASE_AUTO_PER_SEC,
                now,
                now,
                d_key,
                w_key,
                m_key,
                d_key,
            ),
        )
        return get_user_dict(user_id)

    row = _refresh_period_and_streak(row, now)
    energy = float(row[3])
    max_energy = int(row[4])
    auto_per_sec = float(row[6])
    last_update = float(row[15] or now)
    elapsed = max(0.0, now - last_update)
    capped_elapsed = min(elapsed, OFFLINE_CAP_SECONDS)

    new_energy = min(float(max_energy), energy + elapsed * ENERGY_REGEN_PER_SEC)
    vault_gain = round(capped_elapsed * auto_per_sec, 10)
    new_vault = round(float(row[26] or 0.0) + vault_gain, 10)

    db.execute(
        """UPDATE users
           SET energy = ?, offline_vault = ?, last_update = ?,
               username = COALESCE(NULLIF(?, ''), username)
           WHERE user_id = ?""",
        (new_energy, new_vault, now, username, user_id),
    )
    return get_user_dict(user_id)


def register_referral(new_user_id: int, new_username: str, referrer_id: int):
    if referrer_id == new_user_id:
        return
    sync_user(new_user_id, new_username)
    row = db.fetchone("SELECT referred_by FROM users WHERE user_id = ?", (new_user_id,))
    if not row or row[0] is not None:
        return

    if not db.fetchone("SELECT user_id FROM users WHERE user_id = ?", (referrer_id,)):
        return

    db.execute("UPDATE users SET referred_by = ? WHERE user_id = ?", (referrer_id, new_user_id))
    db.execute(
        "UPDATE users SET referrals_count = COALESCE(referrals_count, 0) + 1 WHERE user_id = ?",
        (referrer_id,),
    )


def apply_paid_invoice(invoice_id: str) -> bool:
    inv = db.fetchone(
        "SELECT user_id, kind, item_id, fulfilled FROM invoices WHERE invoice_id = ?",
        (str(invoice_id),),
    )
    if not inv:
        return False
    user_id, kind, item_id, fulfilled = int(inv[0]), str(inv[1]), str(inv[2]), int(inv[3])
    if fulfilled == 1:
        return True

    sync_user(user_id)

    if kind == "server_upgrade":
        up = USDT_SERVERS.get(item_id)
        if not up:
            return False
        u_row = db.fetchone(
            "SELECT tap_power, auto_per_sec, max_energy, upgrades_json FROM users WHERE user_id = ?",
            (user_id,),
        )
        if not u_row:
            return False

        new_power = round(float(u_row[0]) + float(up["add_power"]), 10)
        new_auto = round(float(u_row[1]) + float(up["add_auto"]), 10)
        new_max_energy = int(u_row[2]) + int(up["add_energy"])
        upgrades_map = json.loads(u_row[3] or "{}")
        upgrades_map[item_id] = int(upgrades_map.get(item_id, 0)) + 1

        db.execute(
            """UPDATE users
               SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, upgrades_json = ?
               WHERE user_id = ?""",
            (new_power, new_auto, new_max_energy, float(new_max_energy), json.dumps(upgrades_map), user_id),
        )
    elif kind == "withdraw_unlock":
        db.execute("UPDATE users SET withdraw_unlocked = 1 WHERE user_id = ?", (user_id,))

    db.execute(
        "UPDATE invoices SET status = 'paid', fulfilled = 1 WHERE invoice_id = ?",
        (str(invoice_id),),
    )
    return True


def verify_telegram_webapp_data(init_data: str, bot_token: str) -> dict:
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Missing hash")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=401, detail="Invalid initData signature")
    return parsed


def extract_user_id(data: dict) -> tuple[int, str]:
    user_raw = data.get("user")
    if not user_raw:
        raise HTTPException(status_code=400, detail="No user in initData")
    u = json.loads(user_raw)
    return int(u["id"]), u.get("username", "")


async def cryptopay_request(method: str, params: dict | None = None) -> dict:
    if not CRYPTO_PAY_TOKEN:
        raise HTTPException(status_code=500, detail="Не задан CRYPTO_PAY_TOKEN на сервере")
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    async with httpx.AsyncClient(timeout=10.0) as client:
        if params is None:
            resp = await client.get(f"{CRYPTO_API_BASE}/{method}", headers=headers)
        else:
            resp = await client.post(f"{CRYPTO_API_BASE}/{method}", headers=headers, json=params)
        data = resp.json()
        if not data.get("ok"):
            raise HTTPException(status_code=400, detail=f"Crypto Pay error: {data.get('error')}")
        return data["result"]


app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class AuthPayload(BaseModel):
    init_data: str


class TapPayload(BaseModel):
    init_data: str
    taps: int = 1


class GramUpgradePayload(BaseModel):
    init_data: str
    upgrade_id: str


class OpenCasePayload(BaseModel):
    init_data: str
    case_id: str


class ClaimQuestPayload(BaseModel):
    init_data: str
    quest_id: str


class CreateGroupPayload(BaseModel):
    init_data: str
    name: str


class JoinGroupPayload(BaseModel):
    init_data: str
    group_id: int


class SendGramPayload(BaseModel):
    init_data: str
    recipient_id: int
    amount_gram: float


class SendServerPayload(BaseModel):
    init_data: str
    recipient_id: int
    server_id: str


class CreateServerInvoicePayload(BaseModel):
    init_data: str
    upgrade_id: str


class CheckInvoicePayload(BaseModel):
    init_data: str
    invoice_id: str


class WithdrawPayload(BaseModel):
    init_data: str
    amount_gram: float
    destination: str


HTML_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>Gram Miner</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: var(--tg-theme-bg-color, #040711);
      --surface: var(--tg-theme-secondary-bg-color, rgba(16, 25, 46, 0.9));
      --border: rgba(148, 163, 184, 0.18);
      --border-hi: rgba(56, 189, 248, 0.52);
      --cyan: #38bdf8;
      --indigo: #818cf8;
      --violet: #c084fc;
      --emerald: #34d399;
      --usdt: #26a17b;
      --amber: #fbbf24;
      --rose: #fb7185;
      --text: var(--tg-theme-text-color, #f8fafc);
      --muted: var(--tg-theme-hint-color, #94a3b8);
      --num: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      margin: 0;
      min-height: 100vh;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", Roboto, sans-serif;
      background:
        radial-gradient(ellipse 90% 48% at 50% -10%, rgba(56, 189, 248, 0.28), transparent 65%),
        radial-gradient(ellipse 70% 38% at 90% 14%, rgba(192, 132, 252, 0.18), transparent 60%),
        radial-gradient(ellipse 65% 35% at 10% 35%, rgba(52, 211, 153, 0.1), transparent 60%),
        var(--bg);
      color: var(--text);
      display: flex;
      flex-direction: column;
      padding: 12px 12px 28px;
      gap: 10px;
      user-select: none;
    }
    .mono { font-family: var(--num); font-variant-numeric: tabular-nums; }
    .header-card {
      background: linear-gradient(160deg, rgba(24, 36, 66, 0.96), rgba(8, 13, 25, 0.98));
      border: 1px solid rgba(125, 211, 252, 0.24);
      border-radius: 22px;
      padding: 14px 15px;
      box-shadow: 0 14px 34px rgba(2, 6, 23, 0.72), inset 0 1px 0 rgba(255, 255, 255, 0.08);
    }
    .header-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .profile-box { display: flex; align-items: center; gap: 10px; min-width: 0; }
    .avatar-wrap {
      width: 40px; height: 40px; border-radius: 50%;
      border: 1.5px solid rgba(125, 211, 252, 0.75);
      background: linear-gradient(135deg, #2563eb, #7c3aed, #0f172a);
      display: flex; align-items: center; justify-content: center;
      font-weight: 800; font-size: 14px; color: #f8fafc;
      box-shadow: 0 6px 16px rgba(56, 189, 248, 0.28);
      overflow: hidden; flex-shrink: 0;
    }
    .avatar-wrap img { width: 100%; height: 100%; object-fit: cover; display: none; }
    .user-meta { display: flex; flex-direction: column; min-width: 0; }
    .user-name { font-size: 13px; font-weight: 800; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .brand { display: inline-flex; align-items: center; gap: 6px; font-size: 10px; font-weight: 700; letter-spacing: 0.04em; color: var(--muted); margin-top: 2px; }
    .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--emerald); box-shadow: 0 0 10px var(--emerald); }
    .auto-pill {
      font-size: 10px; font-weight: 800; color: #e0f2fe;
      background: linear-gradient(135deg, rgba(56, 189, 248, 0.24), rgba(129, 140, 248, 0.2));
      border: 1px solid rgba(125, 211, 252, 0.36);
      padding: 5px 9px; border-radius: 999px; white-space: nowrap;
      box-shadow: 0 4px 12px rgba(2, 6, 23, 0.45);
    }

    .bal-row { margin-top: 8px; font-size: 26px; font-weight: 900; letter-spacing: -0.02em; }
    .bal-unit { font-size: 12px; color: var(--cyan); margin-left: 6px; font-weight: 800; }
    .metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(148, 163, 184, 0.14); }
    .metric {
      background: linear-gradient(180deg, rgba(15, 23, 42, 0.75), rgba(2, 6, 23, 0.65));
      border: 1px solid rgba(148, 163, 184, 0.12);
      border-radius: 13px; padding: 8px 10px;
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.05);
    }
    .metric-l { font-size: 10px; text-transform: uppercase; color: var(--muted); font-weight: 700; }
    .metric-v { font-size: 11px; font-weight: 800; margin-top: 2px; color: #f1f5f9; }

    .tabs {
      display: grid;
      grid-template-columns: repeat(6, 1fr);
      gap: 4px;
      background: linear-gradient(180deg, rgba(15, 23, 42, 0.94), rgba(8, 13, 24, 0.96));
      padding: 4px;
      border-radius: 16px;
      border: 1px solid rgba(148, 163, 184, 0.18);
      box-shadow: 0 10px 24px rgba(2, 6, 23, 0.6);
    }
    .tab-btn {
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      padding: 8px 2px;
      border-radius: 12px;
      font-weight: 800;
      font-size: 9px;
      cursor: pointer;
      transition: all 0.16s ease;
    }
    .tab-btn.active {
      background: linear-gradient(145deg, rgba(56, 189, 248, 0.24), rgba(99, 102, 241, 0.25));
      color: var(--text);
      border-color: rgba(125, 211, 252, 0.5);
      box-shadow: 0 4px 14px rgba(56, 189, 248, 0.2), inset 0 1px 0 rgba(255, 255, 255, 0.14);
    }

    .panel { display: none; flex-direction: column; gap: 10px; flex: 1; }
    .panel.active { display: flex; animation: panelIn 0.2s ease; }
    @keyframes panelIn { from { opacity: 0; transform: translateY(5px); } to { opacity: 1; transform: translateY(0); } }

    .hero-mine { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; }
    .surge-banner {
      width: 100%; max-width: 390px;
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      background: linear-gradient(135deg, rgba(251, 191, 36, 0.22), rgba(56, 189, 248, 0.14));
      border: 1px solid rgba(251, 191, 36, 0.52);
      border-radius: 16px; padding: 10px 12px; font-size: 11px;
      box-shadow: 0 8px 22px rgba(251, 191, 36, 0.12), inset 0 1px 0 rgba(255, 255, 255, 0.12);
    }
    .surge-banner.idle {
      background: linear-gradient(160deg, rgba(20, 30, 52, 0.85), rgba(10, 16, 30, 0.92));
      border-color: var(--border);
      color: var(--muted);
      box-shadow: 0 6px 18px rgba(2, 6, 23, 0.45);
    }
    .mine-wrap { position: relative; width: 224px; height: 224px; display: flex; align-items: center; justify-content: center; }
    .orbit-ring {
      position: absolute; width: 212px; height: 212px; border-radius: 50%;
      border: 1.5px dashed rgba(125, 211, 252, 0.48);
      box-shadow: 0 0 22px rgba(56, 189, 248, 0.15);
      animation: spinRing 14s linear infinite; pointer-events: none;
    }
    .orbit-ring.turbo {
      border-color: rgba(251, 191, 36, 0.9);
      box-shadow: 0 0 28px rgba(251, 191, 36, 0.32);
      animation: spinRing 3.5s linear infinite;
    }
    @keyframes spinRing { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
    .ripple {
      position: absolute; width: 194px; height: 194px; border-radius: 50%;
      border: 2px solid rgba(56, 189, 248, 0.72); pointer-events: none;
      animation: rippleOut 0.55s ease-out forwards;
    }
    @keyframes rippleOut { 0% { opacity: 0.85; transform: scale(0.96); } 100% { opacity: 0; transform: scale(1.24); } }
    .mine-btn {
      position: relative; z-index: 2; width: 194px; height: 194px; border-radius: 50%;
      border: 2px solid rgba(125, 211, 252, 0.72);
      background:
        radial-gradient(circle at 32% 22%, rgba(125, 211, 252, 0.36), transparent 54%),
        radial-gradient(circle at 75% 80%, rgba(129, 140, 248, 0.22), transparent 60%),
        linear-gradient(160deg, #1d325c, #070c18 80%);
      color: var(--text); cursor: pointer;
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 5px;
      box-shadow:
        0 18px 42px rgba(2, 6, 23, 0.88),
        0 0 28px rgba(56, 189, 248, 0.22),
        inset 0 2px 6px rgba(255, 255, 255, 0.18),
        inset 0 -10px 24px rgba(2, 6, 23, 0.75);
      transition: transform 0.06s ease;
    }
    .mine-btn.turbo-mode {
      border-color: rgba(251, 191, 36, 0.95);
      box-shadow:
        0 18px 44px rgba(2, 6, 23, 0.9),
        0 0 36px rgba(251, 191, 36, 0.42),
        inset 0 2px 8px rgba(254, 240, 138, 0.35);
    }
    .mine-btn:active, .mine-btn.tapped { transform: scale(0.93); }
    .mine-title { font-size: 17px; font-weight: 900; letter-spacing: 0.07em; text-shadow: 0 2px 10px rgba(0,0,0,0.6); }
    .mine-sub {
      font-size: 11px; font-weight: 800; color: #e0f2fe;
      background: rgba(56, 189, 248, 0.22); border: 1px solid rgba(125, 211, 252, 0.35);
      padding: 3px 10px; border-radius: 999px;
    }
    .float-gain { position: absolute; z-index: 5; pointer-events: none; font-weight: 800; font-size: 12px; color: #bae6fd; text-shadow: 0 2px 12px rgba(0,0,0,0.9); animation: floatUp 0.72s ease-out forwards; }
    @keyframes floatUp { 0% { opacity: 1; transform: translateY(0) scale(0.95); } 100% { opacity: 0; transform: translateY(-76px) scale(1.08); } }

    .card {
      background: linear-gradient(165deg, rgba(21, 32, 56, 0.92), rgba(10, 16, 29, 0.96));
      border: 1px solid var(--border);
      border-radius: 19px;
      padding: 13px 14px;
      box-shadow: 0 12px 28px rgba(2, 6, 23, 0.62), inset 0 1px 0 rgba(255, 255, 255, 0.06);
    }
    .energy-card { width: 100%; max-width: 390px; }
    .energy-head { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); margin-bottom: 7px; font-weight: 700; }
    .bar {
      height: 10px; border-radius: 999px;
      background: rgba(2, 6, 23, 0.9);
      border: 1px solid rgba(148, 163, 184, 0.14);
      overflow: hidden;
      box-shadow: inset 0 2px 5px rgba(0, 0, 0, 0.65);
    }
    .fill {
      height: 100%; width: 100%; border-radius: 999px;
      background: linear-gradient(90deg, #38bdf8, #818cf8, #c084fc);
      box-shadow: 0 0 12px rgba(56, 189, 248, 0.45);
      transition: width 0.2s ease;
    }
    .mini-prog { height: 5px; border-radius: 999px; background: rgba(2, 6, 23, 0.85); overflow: hidden; margin-top: 6px; }
    .mini-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, #38bdf8, #34d399); }

    .boost-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; width: 100%; max-width: 390px; }
    .boost-btn {
      border: 1px solid rgba(125, 211, 252, 0.42); border-radius: 14px; padding: 10px 10px;
      background: linear-gradient(160deg, rgba(28, 42, 74, 0.95), rgba(12, 19, 36, 0.98));
      color: var(--text); font-size: 11px; font-weight: 800; cursor: pointer;
      box-shadow: 0 8px 20px rgba(2, 6, 23, 0.65), inset 0 1px 0 rgba(255, 255, 255, 0.1);
    }
    .boost-btn:active { transform: translateY(1px); }
    .vault-row {
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      width: 100%; max-width: 390px;
      background: linear-gradient(160deg, rgba(22, 34, 60, 0.94), rgba(11, 17, 32, 0.98));
      border: 1px solid rgba(125, 211, 252, 0.24); border-radius: 16px; padding: 10px 13px;
      box-shadow: 0 10px 24px rgba(2, 6, 23, 0.62), inset 0 1px 0 rgba(255, 255, 255, 0.07);
    }

    .sec-head { font-size: 11px; font-weight: 800; letter-spacing: 0.05em; text-transform: uppercase; color: #e2e8f0; margin-top: 4px; }
    .item-card {
      background: linear-gradient(160deg, rgba(22, 33, 58, 0.94), rgba(11, 17, 32, 0.98));
      border: 1px solid var(--border); border-radius: 17px; padding: 12px 13px;
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      box-shadow: 0 10px 24px rgba(2, 6, 23, 0.6), inset 0 1px 0 rgba(255, 255, 255, 0.06);
    }
    .item-card.affordable {
      border-color: rgba(52, 211, 153, 0.5);
      box-shadow: 0 10px 26px rgba(16, 185, 129, 0.14), inset 0 1px 0 rgba(255, 255, 255, 0.08);
    }
    .item-title { font-weight: 800; font-size: 13px; }
    .badge {
      font-size: 10px; font-weight: 800; color: #f8fafc;
      background: rgba(148, 163, 184, 0.2); border: 1px solid rgba(255, 255, 255, 0.08);
      padding: 2px 7px; border-radius: 999px; margin-left: 6px;
    }
    .item-desc { font-size: 11px; color: var(--muted); margin-top: 3px; }
    .item-stat { font-size: 11px; color: #7dd3fc; font-weight: 700; margin-top: 5px; }

    .btn-gram {
      border: none; border-radius: 13px; padding: 10px 12px;
      background: linear-gradient(135deg, #38bdf8, #2563eb);
      color: #fff; font-weight: 800; font-size: 10px; cursor: pointer; white-space: nowrap;
      box-shadow: 0 6px 16px rgba(37, 99, 235, 0.4), inset 0 1px 0 rgba(255, 255, 255, 0.25);
    }
    .btn-usdt {
      border: none; border-radius: 13px; padding: 10px 12px;
      background: linear-gradient(135deg, #26a17b, #047857);
      color: #fff; font-weight: 800; font-size: 11px; cursor: pointer; white-space: nowrap;
      box-shadow: 0 6px 16px rgba(5, 150, 105, 0.38), inset 0 1px 0 rgba(255, 255, 255, 0.22);
    }
    .btn-claim {
      border: none; border-radius: 13px; padding: 10px 12px;
      background: linear-gradient(135deg, #34d399, #059669);
      color: #04130d; font-weight: 900; font-size: 11px; cursor: pointer; white-space: nowrap;
      box-shadow: 0 6px 16px rgba(52, 211, 153, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.35);
    }
    .btn-disabled {
      border: 1px solid var(--border); border-radius: 13px; padding: 10px 11px;
      background: rgba(30, 41, 59, 0.55); color: var(--muted); font-weight: 700; font-size: 10px; white-space: nowrap;
    }

    .btn-sec {
      width: 100%; margin-top: 8px; border: 1px solid var(--border-hi); border-radius: 13px; padding: 10px;
      background: linear-gradient(145deg, rgba(56, 189, 248, 0.18), rgba(79, 70, 229, 0.16));
      color: #e0f2fe; font-weight: 800; font-size: 12px; cursor: pointer;
      box-shadow: 0 6px 16px rgba(2, 6, 23, 0.5), inset 0 1px 0 rgba(255, 255, 255, 0.12);
    }
    .btn-main {
      width: 100%; margin-top: 8px; border: none; border-radius: 13px; padding: 11px;
      background: linear-gradient(135deg, #38bdf8, #4f46e5);
      color: #fff; font-weight: 800; font-size: 12px; cursor: pointer;
      box-shadow: 0 8px 20px rgba(79, 70, 229, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.25);
    }

    .input, .select {
      width: 100%; margin-top: 7px;
      background: rgba(2, 6, 23, 0.85); border: 1px solid var(--border); border-radius: 12px;
      padding: 10px 12px; color: var(--text); font-size: 12px;
      box-shadow: inset 0 2px 5px rgba(0, 0, 0, 0.55);
    }
    .ref-box { background: rgba(2, 6, 23, 0.78); border: 1px solid var(--border); border-radius: 12px; padding: 9px 11px; font-size: 11px; color: #93c5fd; word-break: break-all; margin-top: 8px; }
    .hint { font-size: 11px; color: var(--muted); margin-top: 5px; line-height: 1.4; }
    .ok { color: var(--emerald); font-weight: 700; }
    .warn { color: var(--amber); font-weight: 700; }
    .bad { color: var(--rose); font-weight: 700; }
    .check-box { display: none; flex-direction: column; gap: 8px; background: rgba(38, 161, 123, 0.16); border: 1px solid rgba(52, 211, 153, 0.4); border-radius: 15px; padding: 11px; font-size: 12px; }

    .stat-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }
    .stat-box {
      background: linear-gradient(180deg, rgba(15, 23, 42, 0.8), rgba(2, 6, 23, 0.68));
      border: 1px solid rgba(148, 163, 184, 0.14); border-radius: 13px; padding: 9px 10px;
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.05);
    }
    .stat-k { font-size: 10px; color: var(--muted); text-transform: uppercase; font-weight: 700; }
    .stat-v { font-size: 12px; font-weight: 800; margin-top: 3px; color: #f1f5f9; }

    .hist-list { display: flex; flex-direction: column; gap: 7px; margin-top: 8px; max-height: 210px; overflow-y: auto; }
    .hist-row {
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      background: rgba(2, 6, 23, 0.56); border: 1px solid rgba(148, 163, 184, 0.12);
      border-radius: 12px; padding: 9px 11px; font-size: 11px;
    }
    .hist-title { font-weight: 700; color: #e2e8f0; }
    .hist-sub { font-size: 10px; color: var(--muted); margin-top: 2px; }
    .leader-row {
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      background: rgba(2, 6, 23, 0.56); border: 1px solid var(--border);
      border-radius: 12px; padding: 9px 11px; font-size: 11px;
    }
    .leader-row.me { border-color: rgba(56, 189, 248, 0.6); background: rgba(56, 189, 248, 0.12); }

    .roulette-modal {
      display: none;
      position: fixed;
      inset: 0;
      z-index: 50;
      background: rgba(2, 6, 23, 0.86);
      backdrop-filter: blur(8px);
      align-items: center;
      justify-content: center;
      padding: 16px;
    }
    .roulette-modal.open {
      display: flex;
      animation: panelIn 0.2s ease;
    }
    .roulette-box {
      width: 100%;
      max-width: 400px;
      background: linear-gradient(165deg, rgba(22, 34, 62, 0.98), rgba(7, 11, 22, 0.99));
      border: 1px solid rgba(125, 211, 252, 0.52);
      border-radius: 22px;
      padding: 16px;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.88), 0 0 32px rgba(56, 189, 248, 0.18);
    }
    .roulette-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
    }
    .roulette-title {
      font-size: 14px;
      font-weight: 800;
    }
    .roulette-stage {
      position: relative;
      height: 112px;
      border-radius: 16px;
      background: rgba(2, 6, 23, 0.94);
      border: 1px solid rgba(148, 163, 184, 0.24);
      box-shadow: inset 0 3px 12px rgba(0, 0, 0, 0.85);
      overflow: hidden;
    }
    .roulette-stage::before,
    .roulette-stage::after {
      content: "";
      position: absolute;
      top: 0;
      bottom: 0;
      width: 44px;
      z-index: 3;
      pointer-events: none;
    }
    .roulette-stage::before {
      left: 0;
      background: linear-gradient(90deg, rgba(2, 6, 23, 0.96), transparent);
    }
    .roulette-stage::after {
      right: 0;
      background: linear-gradient(270deg, rgba(2, 6, 23, 0.96), transparent);
    }
    .roulette-pointer {
      position: absolute;
      top: 0;
      bottom: 0;
      left: 50%;
      width: 2px;
      transform: translateX(-50%);
      background: linear-gradient(180deg, #fbbf24, #38bdf8, #fbbf24);
      box-shadow: 0 0 14px rgba(251, 191, 36, 0.9);
      z-index: 4;
      pointer-events: none;
    }
    .roulette-pointer::before {
      content: "▼";
      position: absolute;
      top: -3px;
      left: 50%;
      transform: translateX(-50%);
      font-size: 11px;
      color: #fbbf24;
      text-shadow: 0 0 10px rgba(251, 191, 36, 0.95);
    }
    .roulette-track {
      display: flex;
      align-items: center;
      height: 100%;
      gap: 8px;
      padding: 0;
      will-change: transform;
      transform: translate3d(0, 0, 0);
    }
    .reel-card {
      flex: 0 0 92px;
      height: 88px;
      border-radius: 13px;
      border: 1px solid rgba(148, 163, 184, 0.24);
      background: linear-gradient(160deg, rgba(30, 41, 59, 0.92), rgba(15, 23, 42, 0.96));
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      padding: 6px;
      gap: 4px;
      box-shadow: 0 6px 14px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.08);
      transition: transform 0.25s ease, border-color 0.25s ease, box-shadow 0.25s ease;
    }
    .reel-card.rare {
      border-color: rgba(251, 191, 36, 0.6);
      background: linear-gradient(160deg, rgba(146, 64, 14, 0.45), rgba(15, 23, 42, 0.96));
    }
    .reel-card.won {
      transform: scale(1.06);
      border-color: #fbbf24;
      box-shadow: 0 0 24px rgba(251, 191, 36, 0.5);
    }
    .reel-icon { font-size: 20px; line-height: 1; }
    .reel-label { font-size: 9px; font-weight: 800; line-height: 1.2; color: #f8fafc; word-break: break-word; }
    .roulette-result {
      margin-top: 12px;
      min-height: 20px;
      text-align: center;
      font-size: 12px;
      font-weight: 800;
      color: var(--amber);
    }
  </style>
</head>
<body>
  <div class="header-card">
    <div class="header-top">
      <div class="profile-box">
        <div class="avatar-wrap" id="avatarWrap">
          <img id="avatarImg" alt="Avatar" />
          <span id="avatarFallback">💎</span>
        </div>
        <div class="user-meta">
          <span class="user-name" id="userName">Майнер</span>
          <span class="brand"><span class="dot"></span><span id="saveStatus">✨ Стрик 1д • Сеть активна</span></span>
        </div>
      </div>
      <div class="auto-pill mono" id="autoBadge">⚙️ +0.00000001/с</div>
    </div>
    <div class="bal-row mono"><span id="gramBalance">0.00000000</span><span class="bal-unit">💎 GRAM</span></div>
    <div class="metrics">
      <div class="metric"><div class="metric-l">⚡ Сила клика</div><div class="metric-v mono" id="tapRate">+0.00000005</div></div>
      <div class="metric"><div class="metric-l">👥 Рефералы</div><div class="metric-v mono" id="headerRefs">0 / 15</div></div>
    </div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" data-tab="mine">🪩 Майн</button>
    <button class="tab-btn" data-tab="farm">🚀 Ферма</button>
    <button class="tab-btn" data-tab="quests">🎯 Задачи</button>
    <button class="tab-btn" data-tab="groups">🛡️ Группы</button>
    <button class="tab-btn" data-tab="ref">💰 Вывод</button>
    <button class="tab-btn" data-tab="profile">🌟 Профиль</button>
  </div>

  <div class="panel active" id="panel-mine">
    <div class="hero-mine">
      <div class="surge-banner idle" id="surgeBanner">
        <div>
          <div style="font-weight:800;" id="surgeTitle">✨ Поток ядра стабилен</div>
          <div class="mono" style="font-size:10px;" id="surgeSub">Следующий выброс через 75с</div>
        </div>
        <button class="btn-claim mono" id="claimSurgeBtn" style="display:none;">🎁 Забрать</button>
      </div>

      <div class="vault-row">
        <div>
          <div style="font-size:11px; font-weight:800;">🏦 Офлайн-сейф (до 8ч)</div>
          <div class="mono" style="font-size:12px; color:var(--cyan); margin-top:2px;" id="vaultAmount">0.00000000 GRAM</div>
        </div>
        <button class="btn-claim" id="claimVaultBtn">💎 Забрать</button>
      </div>

      <div class="mine-wrap" id="mineWrap">
        <div class="orbit-ring" id="orbitRing"></div>
        <button class="mine-btn" id="mineBtn">
          <span style="font-size:30px;">💎</span>
          <span class="mine-title">ДОБЫТЬ</span>
          <span class="mine-sub mono" id="mineSub">⚡ +0.00000005</span>
        </button>
      </div>

      <div class="boost-row">
        <button class="boost-btn mono" id="refillBtn">🔋 Полная энергия</button>
        <button class="boost-btn mono" id="turboBtn">🚀 Турбо x3 (20с)</button>
      </div>

      <div class="card energy-card">
        <div class="energy-head"><span>⚡ Энергия (+1/сек)</span><span class="mono" id="energyText">1000 / 1000</span></div>
        <div class="bar"><div class="fill" id="energyFill"></div></div>
      </div>
    </div>
  </div>

  <div class="panel" id="panel-farm">
    <div class="check-box" id="pendingInvoiceBox">
      <div id="pendingInvoiceText">Счёт создан. Оплатите в CryptoBot и нажмите «Проверить оплату».</div>
      <button class="btn-gram" id="checkInvoiceBtn">✅ Проверить оплату</button>
    </div>

    <div class="sec-head">🎁 Кейсы за GRAM</div>
    <div id="casesList" style="display:flex; flex-direction:column; gap:8px;"></div>

    <div class="sec-head">⚡ Прокачка кликера (за GRAM)</div>
    <div id="clickUpgradesList" style="display:flex; flex-direction:column; gap:8px;"></div>

    <div class="sec-head">🎛️ Автомайнеры и серверы (за GRAM)</div>
    <div id="gramMinersList" style="display:flex; flex-direction:column; gap:8px;"></div>

    <div class="sec-head">🚀 Серверы ускорения (за USDT)</div>
    <div id="usdtServersList" style="display:flex; flex-direction:column; gap:8px;"></div>
  </div>

  <div class="panel" id="panel-quests">
    <div class="item-card affordable">
      <div>
        <div class="item-title" id="streakTitle">🔥 Бонус стрика (1 дн.)</div>
        <div class="item-desc">Ежедневная награда за непрерывную активность</div>
        <div class="item-stat mono" id="streakRewardText">💎 +0.00001500 GRAM</div>
      </div>
      <button class="btn-claim mono" id="claimStreakBtn">🎁 Забрать</button>
    </div>

    <div class="hint" id="questPeriodsInfo">Ежедневные обновляются раз в сутки (00:00 UTC). Недельные и месячные — очень сложные.</div>
    <div class="sec-head">☀️ Ежедневные задачи (раз в день)</div>
    <div id="dailyQuestsList" style="display:flex; flex-direction:column; gap:8px;"></div>

    <div class="sec-head">🏆 Недельные задачи (сложные)</div>
    <div id="weeklyQuestsList" style="display:flex; flex-direction:column; gap:8px;"></div>

    <div class="sec-head">👑 Месячные задачи (очень сложные)</div>
    <div id="monthlyQuestsList" style="display:flex; flex-direction:column; gap:8px;"></div>
  </div>

  <div class="panel" id="panel-groups">
    <div class="card" id="noGroupCard">
      <div style="font-weight:800; font-size:14px;">🛡️ Объединение в группу (сообщество)</div>
      <div class="hint">Создайте новую группу или вступите по ID, чтобы обмениваться <b>GRAM</b> (комиссия 5%) и <b>серверами</b> с участниками.</div>
      <input class="input" id="newGroupName" type="text" maxlength="40" placeholder="Название новой группы" />
      <button class="btn-main" id="createGroupBtn">✨ Создать группу</button>

      <input class="input mono" id="joinGroupId" type="number" min="1" placeholder="ID существующей группы (например, 1)" />
      <button class="btn-sec" id="joinGroupBtn">🔗 Вступить в группу по ID</button>
    </div>

    <div class="card" id="hasGroupCard" style="display:none;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;" id="groupTitleBox">Группа</span>
        <span class="badge mono" id="groupIdBadge">ID #—</span>
      </div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">👥 Участников</div><div class="stat-v mono" id="grpMembersCount">0</div></div>
        <div class="stat-box"><div class="stat-k">💎 Баланс группы</div><div class="stat-v mono" id="grpTotalBal">0.00000000</div></div>
        <div class="stat-box"><div class="stat-k">⚡ Кликов группы</div><div class="stat-v mono" id="grpTotalTaps">0</div></div>
        <div class="stat-box"><div class="stat-k">👑 Ваша роль</div><div class="stat-v" id="grpRole">Участник</div></div>
      </div>

      <div class="item-card" style="margin-top:10px;">
        <div>
          <div class="item-title">🎯 Цель группы недели</div>
          <div class="item-desc">10 000 недельных кликов всех участников группы</div>
          <div class="item-stat mono" id="grpQuestProg">0 / 10000 • +0.0005 GRAM</div>
        </div>
        <button class="btn-disabled mono" id="claimGrpQuestBtn">0/10000</button>
      </div>

      <button class="btn-sec" id="leaveGroupBtn">🚪 Покинуть группу</button>
    </div>

    <div class="card" id="groupTradeCard" style="display:none;">
      <div style="font-weight:800; font-size:14px;">🔄 Обмен GRAM и серверами внутри группы</div>
      <div class="hint">При переводе GRAM удерживается комиссия <b>5%</b>. Сервер передаётся целиком со своими бонусами.</div>

      <select class="select" id="tradeRecipientSelect"></select>

      <div class="sec-head" style="margin-top:10px;">💎 Передать GRAM (+5% комиссия)</div>
      <input class="input mono" id="sendGramAmount" type="number" step="0.00000001" min="0.00000001" placeholder="Сколько GRAM отправить" />
      <button class="btn-gram" style="width:100%; margin-top:7px; padding:10px; font-size:12px;" id="sendGramBtn">💸 Отправить GRAM участнику</button>

      <div class="sec-head" style="margin-top:12px;">🖥️ Передать сервер</div>
      <select class="select" id="sendServerSelect"></select>
      <button class="btn-usdt" style="width:100%; margin-top:7px; padding:10px; font-size:12px;" id="sendServerBtn">📦 Передать выбранный сервер</button>
    </div>

    <div class="card" id="groupMembersCard" style="display:none;">
      <div style="font-weight:800; font-size:14px;">🏅 Недельный спринт и участники</div>
      <div class="hist-list" id="groupMembersList"></div>
      <div class="sec-head" style="margin-top:10px;">📜 Последние передачи в группе</div>
      <div class="hist-list" id="groupTransfersList"><div class="hint">Обменов пока нет.</div></div>
    </div>
  </div>

  <div class="panel" id="panel-ref">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">👥 Рефералы</span>
        <span class="mono" style="color:var(--cyan); font-weight:800;" id="refProgress">0 / 15</span>
      </div>
      <div class="hint">Условия вывода: <b>50 GRAM</b>, <b>15 друзей</b> и взнос <b>1 USDT</b>.</div>
      <div class="bar" style="margin-top:8px;"><div class="fill" id="refFill" style="width:0%;"></div></div>
      <div class="ref-box mono" id="refLinkBox">Загрузка ссылки...</div>
      <button class="btn-sec" id="copyRefBtn">📋 Скопировать реферальную ссылку</button>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">🔐 Взнос 1 USDT для вывода</div>
      <div class="hint" id="unlockStatus">Статус: <span class="warn">Не оплачен (1.00 USDT)</span></div>
      <button class="btn-usdt" style="width:100%; margin-top:9px; padding:11px;" id="unlockWithdrawBtn">💳 Оплатить взнос 1.00 USDT</button>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">💸 Заявка на вывод (через админа)</div>
      <div class="hint" id="withdrawStatus">Проверка условий...</div>
      <input class="input mono" id="withdrawAmount" type="number" step="0.0000001" min="50" placeholder="Сумма GRAM (от 50)" />
      <input class="input" id="withdrawDest" type="text" placeholder="Кошелёк или @username" />
      <button class="btn-main" id="withdrawBtn">🚀 Отправить заявку администратору</button>
    </div>
  </div>

  <div class="panel" id="panel-profile">
    <div class="card">
      <div style="font-weight:800; font-size:14px;">🌟 Профиль и личная статистика</div>
      <div class="hint" id="profileIdLine">ID: — • Взнос 1 USDT: не оплачен</div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">⚡ Всего кликов</div><div class="stat-v mono" id="stTaps">0</div></div>
        <div class="stat-box"><div class="stat-k">🔥 Стрик дней</div><div class="stat-v mono" id="stStreak">1 дн.</div></div>
        <div class="stat-box"><div class="stat-k">💵 Внесено USDT</div><div class="stat-v mono" id="stPaidUsdt">0.00 USDT</div></div>
        <div class="stat-box"><div class="stat-k">⚙️ Автомайнинг</div><div class="stat-v mono" id="stAuto">0.00000001/с</div></div>
      </div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">💳 История депозитов (USDT)</div>
      <div class="hist-list" id="depositsHistory"><div class="hint">Депозитов пока нет.</div></div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">📤 История выводов (GRAM)</div>
      <div class="hist-list" id="withdrawalsHistory"><div class="hint">Заявок на вывод пока нет.</div></div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">🌐 Общая статистика участников и топ</div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">👥 Участников</div><div class="stat-v mono" id="glUsers">0</div></div>
        <div class="stat-box"><div class="stat-k">💎 Баланс всех</div><div class="stat-v mono" id="glBalance">0.00000000</div></div>
        <div class="stat-box"><div class="stat-k">⚡ Кликов всего</div><div class="stat-v mono" id="glTaps">0</div></div>
        <div class="stat-box"><div class="stat-k">⚙️ Общий авто/с</div><div class="stat-v mono" id="glAuto">0.00000000</div></div>
      </div>
      <div class="hist-list" id="leaderboardList" style="margin-top:10px;"><div class="hint">Загрузка рейтинга...</div></div>
    </div>
  </div>

  <div class="roulette-modal" id="rouletteModal">
    <div class="roulette-box">
      <div class="roulette-head">
        <span class="roulette-title" id="rouletteCaseTitle">🎁 Открытие кейса</span>
        <span class="badge mono" id="rouletteStatus">КРУТИМ...</span>
      </div>
      <div class="roulette-stage" id="rouletteStage">
        <div class="roulette-pointer"></div>
        <div class="roulette-track" id="rouletteTrack"></div>
      </div>
      <div class="roulette-result mono" id="rouletteResult">Определяем дроп...</div>
      <button class="btn-main" id="closeRouletteBtn" style="display:none;">✨ Забрать и продолжить</button>
    </div>
  </div>

  <script>
    const tg = window.Telegram.WebApp;
    tg.expand();
    const API_URL = window.location.origin;
    const initData = tg.initData || "";

    const tgUser = (tg.initDataUnsafe && tg.initDataUnsafe.user) || null;
    if (tgUser) {
      const fullName = [tgUser.first_name, tgUser.last_name].filter(Boolean).join(" ") || tgUser.username || "Майнер";
      document.getElementById("userName").textContent = fullName;
      document.getElementById("avatarFallback").textContent = fullName.trim().charAt(0).toUpperCase() || "💎";
      if (tgUser.photo_url) {
        const img = document.getElementById("avatarImg");
        img.src = tgUser.photo_url;
        img.style.display = "block";
        document.getElementById("avatarFallback").style.display = "none";
      }
    }

    const CLICK_ITEMS = [
      { id: "drill_mk1", icon: "⛏️", title: "Ударный бур", desc: "Небольшой прирост ручного удара", bonus: "+0.00000005 к клику" },
      { id: "overdrive_tap", icon: "⚡", title: "Микро-импульс", desc: "Точечный разгон силы клика", bonus: "+0.00000015 к клику" },
      { id: "battery_cell", icon: "🔋", title: "Батарея ядра", desc: "Увеличивает макс. запас энергии", bonus: "+200 энергии" }
    ];

    const GRAM_SERVER_ITEMS = [
      { id: "mini_rig", icon: "🎛️", title: "Автомайнер S1", desc: "Тихая фоновая добыча GRAM", bonus: "+0.00000001/сек" },
      { id: "server_rack", icon: "🖥️", title: "Серверная стойка", desc: "Небольшой автомайнинг + батарея", bonus: "+0.00000005/сек • +150⚡" }
    ];

    const USDT_SERVER_ITEMS = [
      { id: "gpu_node", icon: "💠", title: "GPU Node", desc: "Клик +0.00000020 • Авто +0.00000008/с • +400⚡", price: 1.0 },
      { id: "blade_server", icon: "🚀", title: "Blade Server", desc: "Клик +0.00000100 • Авто +0.00000030/с • +800⚡", price: 3.5 },
      { id: "datacenter_rack", icon: "👑", title: "Datacenter Rack", desc: "Клик +0.00000400 • Авто +0.00000120/с • +2000⚡", price: 10.0 }
    ];

    const CASE_ICONS = {
      scout_crate: "🎁",
      reactor_crate: "⚛️"
    };

    const CASE_REEL_POOLS = {
      scout_crate: [
        { icon: "💎", label: "+0.00006000 GRAM", rare: false },
        { icon: "🔥", label: "Крит-дроп +0.00025000 GRAM!", rare: true },
        { icon: "⚡", label: "Полный заряд энергии ⚡", rare: false },
        { icon: "🔧", label: "Прошивка +0.00000002 к клику", rare: false }
      ],
      reactor_crate: [
        { icon: "💎", label: "+0.00030000 GRAM", rare: false },
        { icon: "👑", label: "Джекпот +0.00120000 GRAM!", rare: true },
        { icon: "🖥️", label: "Модуль автомайнинга +0.00000001/с", rare: true },
        { icon: "⚡", label: "Ядро +0.00000006 к клику", rare: false }
      ]
    };

    let state = {
      user_id: tgUser ? tgUser.id : 0,
      username: tgUser ? (tgUser.username || "") : "",
      balance: 0.0,
      energy: 1000,
      max_energy: 1000,
      tap_power: 0.00000005,
      auto_per_sec: 0.00000001,
      total_taps: 0,
      referrals_count: 0,
      required_referrals: 15,
      min_withdraw: 50,
      withdraw_entry_usdt: 1.0,
      withdraw_unlocked: false,
      levels: {},
      gram_costs: {},
      upgrades: {},
      my_servers: [],
      cases: [],
      surge: { active: false, seconds_left: 0, next_in_sec: 75, reward_gram: 0.000025, claimed: false },
      streak_bonus_gram: 0.000015,
      streak_reward_claimed: false,
      offline_vault: 0.0,
      streak_days: 1,
      boosts: { refill_cd_left: 0, turbo_cd_left: 0, turbo_active_left: 0, turbo_mult: 3.0 },
      quests: [],
      period_keys: { daily: "", weekly: "", monthly: "" },
      period_stats: {
        daily_taps: 0, weekly_taps: 0, monthly_taps: 0,
        daily_gram_spent: 0, weekly_gram_spent: 0, monthly_gram_spent: 0
      },
      group: null,
      total_paid_usdt: 0,
      deposits: [],
      withdrawals: [],
      global_stats: {
        total_users: 0, total_balance_gram: 0, total_taps_all: 0, total_auto_per_sec: 0, leaderboard: []
      }
    };

    let botUsername = "bigstok_bot";
    let pendingTaps = 0;
    let activeInvoiceId = null;
    let rouletteSpinning = false;
    let pendingRouletteUser = null;

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`panel-${btn.dataset.tab}`).classList.add("active");
        if (["profile", "groups", "quests", "farm"].includes(btn.dataset.tab)) loadState();
      });
    });

    function formatTs(ts) {
      if (!ts) return "";
      const d = new Date(ts * 1000);
      return d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    }

    function spawnRipple() {
      const wrap = document.getElementById("mineWrap");
      const r = document.createElement("div");
      r.className = "ripple";
      wrap.appendChild(r);
      setTimeout(() => r.remove(), 550);
    }

    function spawnGain(x, y, txt) {
      const el = document.createElement("div");
      el.className = "float-gain mono";
      el.textContent = txt;
      el.style.left = `${x}px`;
      el.style.top = `${y}px`;
      document.getElementById("mineWrap").appendChild(el);
      setTimeout(() => el.remove(), 720);
    }

    function currentTapPower() {
      const turboAct = Number((state.boosts && state.boosts.turbo_active_left) || 0) > 0;
      const mult = turboAct ? Number((state.boosts && state.boosts.turbo_mult) || 3.0) : 1.0;
      return Number(state.tap_power || 0) * mult;
    }

    function renderGramList(containerId, items) {
      const el = document.getElementById(containerId);
      el.innerHTML = "";
      const bal = Number(state.balance || 0);
      items.forEach(item => {
        const lvl = (state.levels && state.levels[item.id]) || 0;
        const cost = Number((state.gram_costs && state.gram_costs[item.id]) || 0.00004);
        const canAfford = bal >= cost;
        const pct = Math.max(0, Math.min(100, (bal / Math.max(1e-12, cost)) * 100));
        const lack = Math.max(0, cost - bal);

        const card = document.createElement("div");
        card.className = `item-card ${canAfford ? "affordable" : ""}`;
        card.innerHTML = `
          <div style="flex:1; min-width:0;">
            <div class="item-title">${item.icon || "⚡"} ${item.title}<span class="badge mono">ур. ${lvl}</span></div>
            <div class="item-desc">${item.desc}</div>
            <div class="item-stat mono">${item.bonus} • ${canAfford ? '<span class="ok">Хватает GRAM</span>' : `Нужно ещё ${lack.toFixed(8)}`}</div>
            <div class="mini-prog"><div class="mini-fill" style="width:${pct.toFixed(1)}%;"></div></div>
          </div>
          <button class="btn-gram mono">${cost.toFixed(8)}<br/>GRAM</button>
        `;
        card.querySelector("button").addEventListener("click", () => buyGramUpgrade(item.id));
        el.appendChild(card);
      });
    }

    function renderFarm() {
      const cEl = document.getElementById("casesList");
      cEl.innerHTML = "";
      const bal = Number(state.balance || 0);
      (state.cases || []).forEach(c => {
        const cost = Number(c.cost_gram || 0);
        const canAfford = bal >= cost;
        const cIcon = CASE_ICONS[c.id] || "🎁";
        const card = document.createElement("div");
        card.className = `item-card ${canAfford ? "affordable" : ""}`;
        card.innerHTML = `
          <div>
            <div class="item-title">${cIcon} ${c.title}</div>
            <div class="item-desc">${c.desc}</div>
          </div>
          <button class="btn-claim mono">${cost.toFixed(6)}<br/>🎰 Крутить</button>
        `;
        card.querySelector("button").addEventListener("click", () => openCase(c.id));
        cEl.appendChild(card);
      });

      renderGramList("clickUpgradesList", CLICK_ITEMS);
      renderGramList("gramMinersList", GRAM_SERVER_ITEMS);

      const uEl = document.getElementById("usdtServersList");
      uEl.innerHTML = "";
      USDT_SERVER_ITEMS.forEach(item => {
        const cnt = (state.upgrades && state.upgrades[item.id]) || 0;
        const card = document.createElement("div");
        card.className = "item-card";
        card.innerHTML = `
          <div>
            <div class="item-title">${item.icon || "🚀"} ${item.title}<span class="badge mono">x${cnt}</span></div>
            <div class="item-desc">${item.desc}</div>
          </div>
          <button class="btn-usdt mono">${item.price.toFixed(2)} USDT</button>
        `;
        card.querySelector("button").addEventListener("click", () => startServerInvoice(item.id));
        uEl.appendChild(card);
      });
    }

    function renderQuestGroup(containerId, items) {
      const el = document.getElementById(containerId);
      el.innerHTML = "";
      items.forEach(q => {
        const qIcon = q.period === "daily" ? "☀️" : (q.period === "weekly" ? "🏆" : "👑");
        const card = document.createElement("div");
        card.className = "item-card";
        let btnHtml = `<button class="btn-disabled mono">${q.progress}/${q.target}</button>`;
        if (q.claimed) btnHtml = `<button class="btn-disabled mono">✅ Готово</button>`;
        else if (q.completed) btnHtml = `<button class="btn-claim mono" data-qid="${q.id}">🎁 +${Number(q.reward).toFixed(6)}</button>`;
        card.innerHTML = `
          <div>
            <div class="item-title">${qIcon} ${q.title}<span class="badge mono">${q.progress}/${q.target}</span></div>
            <div class="item-desc">${q.desc}</div>
            <div class="item-stat mono">💎 Награда: +${Number(q.reward).toFixed(6)} GRAM</div>
          </div>
          ${btnHtml}
        `;
        const claimBtn = card.querySelector(".btn-claim");
        if (claimBtn) claimBtn.addEventListener("click", () => claimQuest(q.id));
        el.appendChild(card);
      });
    }

    function renderQuests() {
      const streak = Number(state.streak_days || 1);
      const stBonus = Number(state.streak_bonus_gram || 0.000015);
      const stClaimed = Boolean(state.streak_reward_claimed);
      document.getElementById("streakTitle").textContent = `🔥 Бонус стрика (${streak} дн.)`;
      document.getElementById("streakRewardText").textContent = `💎 +${stBonus.toFixed(8)} GRAM`;
      const stBtn = document.getElementById("claimStreakBtn");
      if (stClaimed) {
        stBtn.className = "btn-disabled mono";
        stBtn.textContent = "✅ Получено";
      } else {
        stBtn.className = "btn-claim mono";
        stBtn.textContent = "🎁 Забрать";
      }

      const pk = state.period_keys || {};
      document.getElementById("questPeriodsInfo").textContent =
        `☀️ День: ${pk.daily || "—"} • 🏆 Неделя: ${pk.weekly || "—"} • 👑 Месяц: ${pk.monthly || "—"}`;
      const all = state.quests || [];
      renderQuestGroup("dailyQuestsList", all.filter(q => q.period === "daily"));
      renderQuestGroup("weeklyQuestsList", all.filter(q => q.period === "weekly"));
      renderQuestGroup("monthlyQuestsList", all.filter(q => q.period === "monthly"));
    }

    function renderGroups() {
      const grp = state.group;
      const noCard = document.getElementById("noGroupCard");
      const hasCard = document.getElementById("hasGroupCard");
      const tradeCard = document.getElementById("groupTradeCard");
      const memCard = document.getElementById("groupMembersCard");

      if (!grp) {
        noCard.style.display = "block";
        hasCard.style.display = "none";
        tradeCard.style.display = "none";
        memCard.style.display = "none";
        return;
      }

      noCard.style.display = "none";
      hasCard.style.display = "block";
      tradeCard.style.display = "block";
      memCard.style.display = "block";

      document.getElementById("groupTitleBox").textContent = `🛡️ ${grp.name}`;
      document.getElementById("groupIdBadge").textContent = `ID #${grp.id}`;
      document.getElementById("grpMembersCount").textContent = String(grp.members_count || 0);
      document.getElementById("grpTotalBal").textContent = Number(grp.total_balance_gram || 0).toFixed(8);
      document.getElementById("grpTotalTaps").textContent = String(grp.total_taps || 0);
      document.getElementById("grpRole").textContent = Number(grp.owner_id) === Number(state.user_id) ? "👑 Создатель" : "⚡ Участник";

      const gq = grp.group_quest || { progress: 0, target: 10000, reward: 0.0005, completed: false, claimed: false };
      document.getElementById("grpQuestProg").textContent = `${gq.progress} / ${gq.target} • +${Number(gq.reward).toFixed(4)} GRAM`;
      const gqBtn = document.getElementById("claimGrpQuestBtn");
      if (gq.claimed) {
        gqBtn.className = "btn-disabled mono";
        gqBtn.textContent = "✅ Получено";
      } else if (gq.completed) {
        gqBtn.className = "btn-claim mono";
        gqBtn.textContent = "🎁 Забрать";
      } else {
        gqBtn.className = "btn-disabled mono";
        gqBtn.textContent = `${gq.progress}/${gq.target}`;
      }

      const selRec = document.getElementById("tradeRecipientSelect");
      const prevRec = selRec.value;
      const others = (grp.members || []).filter(m => !m.is_me);
      if (!others.length) {
        selRec.innerHTML = `<option value="">Пока нет других участников в группе</option>`;
      } else {
        selRec.innerHTML = others.map(m => `<option value="${m.user_id}">${m.name} (ID ${m.user_id})</option>`).join("");
        if (prevRec && others.some(m => String(m.user_id) === String(prevRec))) selRec.value = prevRec;
      }

      const selSrv = document.getElementById("sendServerSelect");
      const prevSrv = selSrv.value;
      const mySrvs = state.my_servers || [];
      if (!mySrvs.length) {
        selSrv.innerHTML = `<option value="">У вас нет серверов для передачи</option>`;
      } else {
        selSrv.innerHTML = mySrvs.map(s => `<option value="${s.id}">${s.title} (доступно: ${s.count})</option>`).join("");
        if (prevSrv && mySrvs.some(s => s.id === prevSrv)) selSrv.value = prevSrv;
      }

      const mList = document.getElementById("groupMembersList");
      mList.innerHTML = (grp.members || []).map((m, idx) => {
        const medal = idx === 0 ? "🥇" : (idx === 1 ? "🥈" : (idx === 2 ? "🥉" : `#${idx + 1}`));
        const srvText = (m.servers || []).map(s => `${s.title} x${s.count}`).join(", ") || "серверов нет";
        return `
          <div class="hist-row">
            <div>
              <div class="hist-title"><span class="mono" style="color:var(--amber);">${medal}</span> ${m.name} ${m.is_me ? '<span class="badge">ВЫ</span>' : ""}</div>
              <div class="hist-sub mono">⚡ Неделя: ${Number(m.weekly_taps || 0)} тапов • ${srvText}</div>
            </div>
            <div class="mono" style="font-weight:800; text-align:right;">💎 ${Number(m.balance).toFixed(8)}</div>
          </div>
        `;
      }).join("");

      const tList = document.getElementById("groupTransfersList");
      const trs = grp.transfers || [];
      if (!trs.length) {
        tList.innerHTML = `<div class="hint">Обменов пока нет.</div>`;
      } else {
        tList.innerHTML = trs.map(tr => `
          <div class="hist-row">
            <div class="hist-title">🔄 ${tr.desc}</div>
            <div class="hist-sub mono">${formatTs(tr.created_at)}</div>
          </div>
        `).join("");
      }
    }

    function renderRefWithdraw() {
      const refs = Number(state.referrals_count || 0);
      const reqRefs = Number(state.required_referrals || 15);
      const minW = Number(state.min_withdraw || 50);
      const bal = Number(state.balance || 0);
      const unlocked = Boolean(state.withdraw_unlocked);

      document.getElementById("refProgress").textContent = `${refs} / ${reqRefs}`;
      document.getElementById("headerRefs").textContent = `${refs} / ${reqRefs}`;
      document.getElementById("refFill").style.width = `${Math.min(100, (refs / reqRefs) * 100)}%`;
      document.getElementById("refLinkBox").textContent = state.user_id
        ? `https://t.me/${botUsername}?start=ref_${state.user_id}`
        : `https://t.me/${botUsername}`;

      document.getElementById("unlockStatus").innerHTML = unlocked
        ? `Статус: <span class="ok">✅ Оплачен (1.00 USDT) — доступ открыт</span>`
        : `Статус: <span class="warn">⏳ Не оплачен (нужен взнос 1.00 USDT)</span>`;

      const refsOk = refs >= reqRefs;
      const balOk = bal >= minW;
      document.getElementById("withdrawStatus").innerHTML =
        `💎 GRAM: <span class="mono ${balOk ? "ok" : "warn"}">${bal.toFixed(2)}</span>/${minW} • ` +
        `👥 Друзья: <span class="mono ${refsOk ? "ok" : "warn"}">${refs}</span>/${reqRefs} • ` +
        `💳 Взнос: <span class="${unlocked ? "ok" : "warn"}">${unlocked ? "OK" : "1 USDT"}</span>`;
    }

    function renderProfileAndStats() {
      const uid = state.user_id || "—";
      const uname = state.username ? `@${state.username}` : "без @username";
      const unlocked = Boolean(state.withdraw_unlocked);
      document.getElementById("profileIdLine").innerHTML =
        `🆔 ID: <span class="mono">${uid}</span> (${uname}) • Вывод: <span class="${unlocked ? "ok" : "warn"}">${unlocked ? "разблокирован" : "нужен 1 USDT"}</span>`;

      document.getElementById("stTaps").textContent = String(state.total_taps || 0);
      document.getElementById("stStreak").textContent = `${Number(state.streak_days || 1)} дн.`;
      document.getElementById("stPaidUsdt").textContent = `${Number(state.total_paid_usdt || 0).toFixed(2)} USDT`;
      document.getElementById("stAuto").textContent = `${Number(state.auto_per_sec || 0).toFixed(8)}/с`;

      const depEl = document.getElementById("depositsHistory");
      const deps = state.deposits || [];
      if (!deps.length) {
        depEl.innerHTML = `<div class="hint">Депозитов пока нет.</div>`;
      } else {
        depEl.innerHTML = deps.map(d => {
          const stClass = d.status === "paid" ? "ok" : "warn";
          const stText = d.status === "paid" ? "✅ Оплачен" : `⏳ ${d.status}`;
          return `
            <div class="hist-row">
              <div>
                <div class="hist-title">💳 ${d.label}</div>
                <div class="hist-sub mono">#${d.invoice_id} • ${formatTs(d.created_at)}</div>
              </div>
              <div style="text-align:right;">
                <div class="mono" style="font-weight:800;">${Number(d.amount_usdt).toFixed(2)} USDT</div>
                <div class="${stClass}">${stText}</div>
              </div>
            </div>
          `;
        }).join("");
      }

      const wdEl = document.getElementById("withdrawalsHistory");
      const wds = state.withdrawals || [];
      if (!wds.length) {
        wdEl.innerHTML = `<div class="hint">Заявок на вывод пока нет.</div>`;
      } else {
        wdEl.innerHTML = wds.map(w => {
          let stClass = "warn";
          let stText = "⏳ На проверке";
          if (w.status === "approved") { stClass = "ok"; stText = "✅ Одобрено"; }
          else if (w.status === "rejected") { stClass = "bad"; stText = "❌ Отклонено"; }
          return `
            <div class="hist-row">
              <div>
                <div class="hist-title mono">💎 ${Number(w.amount_gram).toFixed(6)} GRAM</div>
                <div class="hist-sub">${w.destination} • ${formatTs(w.created_at)}</div>
              </div>
              <div class="${stClass}">#${w.id} • ${stText}</div>
            </div>
          `;
        }).join("");
      }

      const gl = state.global_stats || {};
      document.getElementById("glUsers").textContent = String(gl.total_users || 0);
      document.getElementById("glBalance").textContent = Number(gl.total_balance_gram || 0).toFixed(8);
      document.getElementById("glTaps").textContent = String(gl.total_taps_all || 0);
      document.getElementById("glAuto").textContent = `${Number(gl.total_auto_per_sec || 0).toFixed(8)}/с`;

      const lbEl = document.getElementById("leaderboardList");
      const lb = gl.leaderboard || [];
      if (!lb.length) {
        lbEl.innerHTML = `<div class="hint">Участников пока нет.</div>`;
      } else {
        lbEl.innerHTML = lb.map(item => {
          const rankIcon = item.rank === 1 ? "🥇" : (item.rank === 2 ? "🥈" : (item.rank === 3 ? "🥉" : `#${item.rank}`));
          return `
            <div class="leader-row ${item.is_me ? "me" : ""}">
              <div>
                <span class="mono" style="font-weight:800; color:var(--cyan);">${rankIcon}</span>
                <span style="font-weight:700; margin-left:6px;">${item.name}</span>
                ${item.is_me ? '<span class="badge">ВЫ</span>' : ""}
              </div>
              <div class="mono" style="font-weight:800;">💎 ${Number(item.balance).toFixed(8)}</div>
            </div>
          `;
        }).join("");
      }
    }

    function renderSurge() {
      const s = state.surge || {};
      const banner = document.getElementById("surgeBanner");
      const title = document.getElementById("surgeTitle");
      const sub = document.getElementById("surgeSub");
      const btn = document.getElementById("claimSurgeBtn");

      if (s.active && !s.claimed) {
        banner.className = "surge-banner";
        title.textContent = "⚡ Выброс потока в ядре!";
        sub.textContent = `Бонус +${Number(s.reward_gram || 0.000025).toFixed(6)} GRAM • осталось ${s.seconds_left || 0}с`;
        btn.style.display = "inline-block";
      } else if (s.active && s.claimed) {
        banner.className = "surge-banner idle";
        title.textContent = "✨ Выброс собран";
        sub.textContent = `Следующий через ~${s.next_in_sec || 60}с`;
        btn.style.display = "none";
      } else {
        banner.className = "surge-banner idle";
        title.textContent = "✨ Мониторинг потока ядра";
        sub.textContent = `Следующий выброс через ${s.next_in_sec || 0}с`;
        btn.style.display = "none";
      }
    }

    function render() {
      const effTap = currentTapPower();
      const tapStr = Number(effTap).toFixed(8);
      const autoStr = Number(state.auto_per_sec).toFixed(8);
      const streak = Number(state.streak_days || 1);
      const turboAct = Number((state.boosts && state.boosts.turbo_active_left) || 0) > 0;

      document.getElementById("gramBalance").textContent = Number(state.balance).toFixed(8);
      document.getElementById("tapRate").textContent = turboAct ? `+${tapStr} (x3)` : `+${tapStr}`;
      document.getElementById("autoBadge").textContent = `⚙️ +${autoStr}/с`;
      document.getElementById("mineSub").textContent = turboAct ? `🚀 +${tapStr}` : `⚡ +${tapStr}`;
      document.getElementById("vaultAmount").textContent = `${Number(state.offline_vault || 0).toFixed(8)} GRAM`;
      document.getElementById("energyText").textContent = `${Math.floor(state.energy)} / ${state.max_energy}`;
      document.getElementById("energyFill").style.width = `${Math.max(0, Math.min(100, (state.energy / Math.max(1, state.max_energy)) * 100))}%`;
      document.getElementById("saveStatus").textContent = `🔥 Стрик ${streak}д • Сеть активна`;

      const ring = document.getElementById("orbitRing");
      const mBtn = document.getElementById("mineBtn");
      ring.classList.toggle("turbo", turboAct);
      mBtn.classList.toggle("turbo-mode", turboAct);

      const refCd = Number((state.boosts && state.boosts.refill_cd_left) || 0);
      const turbCd = Number((state.boosts && state.boosts.turbo_cd_left) || 0);
      const turbActLeft = Number((state.boosts && state.boosts.turbo_active_left) || 0);
      document.getElementById("refillBtn").textContent = refCd > 0 ? `🔋 ${refCd}с` : "🔋 Полная энергия";
      document.getElementById("turboBtn").textContent = turbActLeft > 0
        ? `🚀 Активно ${turbActLeft}с`
        : (turbCd > 0 ? `🚀 КД ${turbCd}с` : "🚀 Турбо x3 (20с)");

      renderSurge();
      renderFarm();
      renderQuests();
      renderGroups();
      renderRefWithdraw();
      renderProfileAndStats();
    }

    function detectDropIcon(label) {
      if (!label) return "🎁";
      if (label.includes("Джекпот") || label.includes("Крит")) return "👑";
      if (label.includes("энергии")) return "⚡";
      if (label.includes("клику") || label.includes("Ядро")) return "🔧";
      if (label.includes("автомайнинга")) return "🖥️";
      return "💎";
    }

    function runCaseRoulette(caseId, winLabel, caseTitle, nextUserState) {
      const modal = document.getElementById("rouletteModal");
      const stage = document.getElementById("rouletteStage");
      const track = document.getElementById("rouletteTrack");
      const titleEl = document.getElementById("rouletteCaseTitle");
      const statusEl = document.getElementById("rouletteStatus");
      const resultEl = document.getElementById("rouletteResult");
      const closeBtn = document.getElementById("closeRouletteBtn");

      rouletteSpinning = true;
      pendingRouletteUser = nextUserState;
      titleEl.textContent = `🎁 ${caseTitle || "Кейс"}`;
      statusEl.textContent = "РАЗГОН...";
      resultEl.textContent = "Лента набирает обороты...";
      closeBtn.style.display = "none";

      const pool = CASE_REEL_POOLS[caseId] || CASE_REEL_POOLS.scout_crate;
      const totalCards = 36;
      const winIndex = 29;
      const isRareWin = winLabel.includes("Джекпот") || winLabel.includes("Крит") || winLabel.includes("автомайнинга");

      const cards = [];
      for (let i = 0; i < totalCards; i++) {
        if (i === winIndex) {
          cards.push({ icon: detectDropIcon(winLabel), label: winLabel, rare: isRareWin });
        } else {
          const rnd = pool[Math.floor(Math.random() * pool.length)];
          cards.push(rnd);
        }
      }

      track.style.transition = "none";
      track.style.transform = "translate3d(0px, 0px, 0px)";
      track.innerHTML = cards.map((c, idx) => `
        <div class="reel-card ${c.rare ? "rare" : ""}" data-idx="${idx}">
          <div class="reel-icon">${c.icon}</div>
          <div class="reel-label mono">${c.label}</div>
        </div>
      `).join("");

      modal.classList.add("open");

      const cardWidth = 92;
      const gap = 8;
      const step = cardWidth + gap;
      const stageCenter = stage.clientWidth / 2;
      const jitter = Math.floor(Math.random() * 24) - 12;
      const targetOffset = (winIndex * step) + (cardWidth / 2) - stageCenter + jitter;

      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          track.style.transition = "transform 3.5s cubic-bezier(0.11, 0.89, 0.18, 1)";
          track.style.transform = `translate3d(${-targetOffset}px, 0px, 0px)`;
        });
      });

      const startTs = performance.now();
      const durationMs = 3500;
      let lastTickIndex = -1;

      function tickLoop(now) {
        const elapsed = now - startTs;
        const t = Math.min(1, elapsed / durationMs);
        const eased = 1 - Math.pow(1 - t, 3.4);
        const curX = eased * targetOffset;
        const centerCardIdx = Math.floor((curX + stageCenter) / step);

        if (centerCardIdx !== lastTickIndex && centerCardIdx >= 0 && centerCardIdx < totalCards) {
          lastTickIndex = centerCardIdx;
          if (t < 0.78 && tg.HapticFeedback) {
            tg.HapticFeedback.selectionChanged();
          }
          if (t > 0.65) statusEl.textContent = "ТОРМОЗИМ...";
        }

        if (t < 1) {
          requestAnimationFrame(tickLoop);
        } else {
          const wonEl = track.querySelector(`.reel-card[data-idx="${winIndex}"]`);
          if (wonEl) wonEl.classList.add("won");
          statusEl.textContent = "ГОТОВО";
          resultEl.textContent = `🎁 Выпало: ${winLabel}`;
          closeBtn.style.display = "block";
          rouletteSpinning = false;
          if (tg.HapticFeedback) {
            tg.HapticFeedback.notificationOccurred(isRareWin ? "success" : "warning");
          }
        }
      }

      requestAnimationFrame(tickLoop);
    }

    document.getElementById("closeRouletteBtn").addEventListener("click", () => {
      if (rouletteSpinning) return;
      document.getElementById("rouletteModal").classList.remove("open");
      if (pendingRouletteUser) {
        state = pendingRouletteUser;
        pendingRouletteUser = null;
        render();
      }
    });

    async function loadMeta() {
      try {
        const res = await fetch(`${API_URL}/api/meta`);
        if (res.ok) {
          const m = await res.json();
          if (m.bot_username) botUsername = m.bot_username;
          renderRefWithdraw();
        }
      } catch (e) {}
    }

    async function loadState() {
      if (!initData || rouletteSpinning) return;
      try {
        const res = await fetch(`${API_URL}/api/state`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ init_data: initData })
        });
        if (res.ok) {
          const srv = await res.json();
          if (pendingTaps === 0 && !rouletteSpinning) {
            state = srv;
            render();
          }
        }
      } catch (e) {}
    }

    const mineBtn = document.getElementById("mineBtn");
    mineBtn.addEventListener("pointerdown", (e) => {
      if (state.energy < 1) {
        if (tg.showAlert) tg.showAlert("Энергия закончилась — восстановление идёт по 1 ед./сек.");
        return;
      }
      if (pendingTaps >= 12) return;
      if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");
      const gain = currentTapPower();
      state.energy = Math.max(0, state.energy - 1);
      state.balance = Number(state.balance) + gain;
      state.total_taps = Number(state.total_taps || 0) + 1;
      if (state.period_stats) {
        state.period_stats.daily_taps = Number(state.period_stats.daily_taps || 0) + 1;
        state.period_stats.weekly_taps = Number(state.period_stats.weekly_taps || 0) + 1;
        state.period_stats.monthly_taps = Number(state.period_stats.monthly_taps || 0) + 1;
      }
      pendingTaps += 1;

      mineBtn.classList.add("tapped");
      setTimeout(() => mineBtn.classList.remove("tapped"), 90);
      spawnRipple();

      const rect = document.getElementById("mineWrap").getBoundingClientRect();
      const x = (e.clientX || rect.left + rect.width / 2) - rect.left + (Math.random() * 44 - 22);
      const y = (e.clientY || rect.top + rect.height / 2) - rect.top - 16;
      spawnGain(x, y, `+${gain.toFixed(8)}`);
      render();
    });

    setInterval(() => {
      state.energy = Math.min(state.max_energy, state.energy + 1);
      const capSec = 8 * 3600;
      const curVault = Number(state.offline_vault || 0);
      const maxVault = Number(state.auto_per_sec || 0) * capSec;
      state.offline_vault = Math.min(maxVault, curVault + Number(state.auto_per_sec || 0));
      if (state.boosts) {
        if (state.boosts.refill_cd_left > 0) state.boosts.refill_cd_left -= 1;
        if (state.boosts.turbo_cd_left > 0) state.boosts.turbo_cd_left -= 1;
        if (state.boosts.turbo_active_left > 0) state.boosts.turbo_active_left -= 1;
      }
      if (state.surge) {
        if (state.surge.active) {
          state.surge.seconds_left = Math.max(0, Number(state.surge.seconds_left || 0) - 1);
          if (state.surge.seconds_left === 0) {
            state.surge.active = false;
            state.surge.next_in_sec = 59;
          }
        } else {
          state.surge.next_in_sec = Math.max(0, Number(state.surge.next_in_sec || 0) - 1);
        }
      }
      if (!rouletteSpinning) render();
    }, 1000);

    setInterval(async () => {
      if (!initData || rouletteSpinning) return;
      if (pendingTaps > 0) {
        const sendCount = Math.min(pendingTaps, 12);
        pendingTaps = 0;
        try {
          const res = await fetch(`${API_URL}/api/mine`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ init_data: initData, taps: sendCount })
          });
          if (res.ok && !rouletteSpinning) {
            state = await res.json();
            render();
          } else if (res.status === 429) {
            await loadState();
          }
        } catch (e) {}
      } else {
        await loadState();
      }
    }, 1200);

    document.getElementById("claimSurgeBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/claim-event`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Выброс недоступен");
      state = data.user;
      if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      render();
      tg.showAlert(`Собрано с выброса: +${Number(data.reward_gram).toFixed(6)} GRAM!`);
    });

    document.getElementById("claimVaultBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/claim-vault`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Сейф пуст");
      state = data.user;
      render();
      tg.showAlert(`Собрано из сейфа: +${Number(data.claimed_gram).toFixed(8)} GRAM`);
    });

    document.getElementById("refillBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/boost/refill`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Буст на перезарядке");
      state = data.user;
      render();
      tg.showAlert("Энергия полностью восстановлена!");
    });

    document.getElementById("turboBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/boost/turbo`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Турбо на перезарядке");
      state = data.user;
      render();
      tg.showAlert("Турбо x3 активировано на 20 секунд!");
    });

    async function openCase(caseId) {
      if (rouletteSpinning) return;
      const res = await fetch(`${API_URL}/api/open-case`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, case_id: caseId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Не удалось открыть кейс");
      const caseObj = (state.cases || []).find(c => c.id === caseId);
      runCaseRoulette(caseId, data.drop_label, caseObj ? caseObj.title : "Кейс", data.user);
    }

    async function buyGramUpgrade(upgradeId) {
      const res = await fetch(`${API_URL}/api/buy-gram-upgrade`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, upgrade_id: upgradeId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Недостаточно GRAM");
      state = data;
      if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      render();
    }

    document.getElementById("claimStreakBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/claim-streak`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Награда за стрик уже получена");
      state = data.user;
      if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      render();
      tg.showAlert(`Бонус стрика +${Number(data.reward).toFixed(8)} GRAM получен!`);
    });

    async function claimQuest(questId) {
      const res = await fetch(`${API_URL}/api/claim-quest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, quest_id: questId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Задание ещё не выполнено");
      state = data.user;
      if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      render();
      tg.showAlert(`Награда +${Number(data.reward).toFixed(6)} GRAM начислена!`);
    }

    document.getElementById("claimGrpQuestBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/groups/claim-quest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Цель группы ещё не достигнута");
      state = data.user;
      render();
      tg.showAlert(`Награда группы +${Number(data.reward).toFixed(6)} GRAM получена!`);
    });

    document.getElementById("createGroupBtn").addEventListener("click", async () => {
      const name = document.getElementById("newGroupName").value.trim();
      if (name.length < 2) return tg.showAlert("Введите название группы (от 2 символов)");
      const res = await fetch(`${API_URL}/api/groups/create`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, name })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка создания группы");
      state = data.user;
      document.getElementById("newGroupName").value = "";
      render();
      tg.showAlert(`Группа «${name}» создана!`);
    });

    document.getElementById("joinGroupBtn").addEventListener("click", async () => {
      const gid = parseInt(document.getElementById("joinGroupId").value, 10);
      if (!gid || gid < 1) return tg.showAlert("Введите корректный ID группы");
      const res = await fetch(`${API_URL}/api/groups/join`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, group_id: gid })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка вступления");
      state = data.user;
      document.getElementById("joinGroupId").value = "";
      render();
      tg.showAlert("Вы вступили в группу!");
    });

    document.getElementById("leaveGroupBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/groups/leave`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка выхода");
      state = data.user;
      render();
      tg.showAlert("Вы покинули группу.");
    });

    document.getElementById("sendGramBtn").addEventListener("click", async () => {
      const recId = parseInt(document.getElementById("tradeRecipientSelect").value, 10);
      const amt = parseFloat(document.getElementById("sendGramAmount").value);
      if (!recId) return tg.showAlert("Выберите получателя из группы");
      if (isNaN(amt) || amt <= 0) return tg.showAlert("Введите сумму GRAM больше 0");
      const res = await fetch(`${API_URL}/api/groups/send-gram`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, recipient_id: recId, amount_gram: amt })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка перевода GRAM");
      state = data.user;
      document.getElementById("sendGramAmount").value = "";
      render();
      tg.showAlert(`Переведено ${amt} GRAM (комиссия 5% удержана)!`);
    });

    document.getElementById("sendServerBtn").addEventListener("click", async () => {
      const recId = parseInt(document.getElementById("tradeRecipientSelect").value, 10);
      const srvId = document.getElementById("sendServerSelect").value;
      if (!recId) return tg.showAlert("Выберите получателя из группы");
      if (!srvId) return tg.showAlert("Выберите сервер для передачи");
      const res = await fetch(`${API_URL}/api/groups/send-server`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, recipient_id: recId, server_id: srvId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка передачи сервера");
      state = data.user;
      render();
      tg.showAlert("Сервер успешно передан участнику группы!");
    });

    function openPayUrl(url) {
      if (!url) return;
      if (tg.openTelegramLink && url.startsWith("https://t.me/")) tg.openTelegramLink(url);
      else tg.openLink(url);
    }

    async function startServerInvoice(upgradeId) {
      const res = await fetch(`${API_URL}/api/create-server-invoice`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, upgrade_id: upgradeId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка создания счёта");
      activeInvoiceId = String(data.invoice_id);
      document.getElementById("pendingInvoiceBox").style.display = "flex";
      document.getElementById("pendingInvoiceText").textContent =
        `Счёт #${activeInvoiceId} на ${data.amount_usdt} USDT создан. Оплатите и нажмите «Проверить оплату».`;
      openPayUrl(data.bot_invoice_url || data.pay_url);
      await loadState();
    }

    document.getElementById("unlockWithdrawBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/create-unlock-invoice`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка создания счёта");
      activeInvoiceId = String(data.invoice_id);
      document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
      document.getElementById("panel-ref").classList.add("active");
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === "ref"));
      tg.showAlert(`Счёт #${activeInvoiceId} на 1.00 USDT создан. Оплатите в CryptoBot и проверьте статус.`);
      openPayUrl(data.bot_invoice_url || data.pay_url);
      await loadState();
    });

    document.getElementById("checkInvoiceBtn").addEventListener("click", async () => {
      if (!activeInvoiceId) return;
      const res = await fetch(`${API_URL}/api/check-invoice`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, invoice_id: activeInvoiceId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка проверки");
      if (data.paid) {
        activeInvoiceId = null;
        document.getElementById("pendingInvoiceBox").style.display = "none";
        state = data.user;
        if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
        render();
        tg.showAlert("Оплата подтверждена!");
      } else {
        await loadState();
        tg.showAlert(`Статус: ${data.status}`);
      }
    });

    document.getElementById("copyRefBtn").addEventListener("click", async () => {
      const text = document.getElementById("refLinkBox").textContent;
      try { await navigator.clipboard.writeText(text); tg.showAlert("Ссылка скопирована!"); }
      catch (e) { tg.showAlert(text); }
    });

    document.getElementById("withdrawBtn").addEventListener("click", async () => {
      const amount = parseFloat(document.getElementById("withdrawAmount").value);
      const dest = document.getElementById("withdrawDest").value.trim();
      if (!state.withdraw_unlocked) return tg.showAlert("Сначала внесите минимальный взнос 1.00 USDT.");
      if (isNaN(amount) || amount < 50) return tg.showAlert("Минимум для вывода — 50 GRAM");
      if (!dest) return tg.showAlert("Укажите кошелёк или @username");

      const res = await fetch(`${API_URL}/api/withdraw`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, amount_gram: amount, destination: dest })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка вывода");
      state = data.user;
      document.getElementById("withdrawAmount").value = "";
      document.getElementById("withdrawDest").value = "";
      render();
      tg.showAlert(`Заявка #${data.withdrawal_id} отправлена администратору!`);
    });

    render();
    loadMeta();
    loadState();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def serve_index():
    return HTML_PAGE


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/meta")
async def api_meta():
    username = "bigstok_bot"
    try:
        me = await bot.get_me()
        if me.username:
            username = me.username
    except Exception:
        pass
    return {
        "bot_username": username,
        "min_withdraw_gram": MIN_WITHDRAW_GRAM,
        "required_referrals": REQUIRED_REFERRALS,
        "withdraw_entry_usdt": WITHDRAW_ENTRY_USDT,
    }


@app.post("/api/state")
def api_state(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    return sync_user(uid, uname)


@app.post("/api/mine")
def api_mine(payload: TapPayload):
    if payload.taps < 1 or payload.taps > MAX_TAPS_PER_REQUEST:
        raise HTTPException(
            status_code=400,
            detail=f"За один запрос разрешено не более {MAX_TAPS_PER_REQUEST} кликов",
        )
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    now = time.time()
    row = db.fetchone(
        "SELECT last_mine_at, turbo_until, suspicious_hits FROM users WHERE user_id = ?",
        (uid,),
    )
    last_mine = float((row[0] if row else 0.0) or 0.0)
    turbo_until = float((row[1] if row else 0.0) or 0.0)
    suspicious = int((row[2] if row else 0) or 0)

    allowed_taps = payload.taps
    if last_mine > 0:
        dt = max(0.0, now - last_mine)
        if dt < MIN_MINE_INTERVAL_SEC:
            db.execute(
                "UPDATE users SET suspicious_hits = COALESCE(suspicious_hits, 0) + 1 WHERE user_id = ?",
                (uid,),
            )
            raise HTTPException(
                status_code=429,
                detail="Слишком частые запросы кликов — сработал антикликер",
            )

        effective_dt = min(dt, MAX_BURST_WINDOW_SEC)
        max_allowed = max(2, int(effective_dt * MAX_TAPS_PER_SEC) + 2)
        if payload.taps > max_allowed:
            suspicious += 1
            db.execute(
                "UPDATE users SET suspicious_hits = ? WHERE user_id = ?",
                (suspicious, uid),
            )
            if suspicious >= 5 and payload.taps > max_allowed * 2:
                raise HTTPException(
                    status_code=429,
                    detail="Обнаружен высокий темп автокликера (100+ кликов/сек заблокированы)",
                )
            allowed_taps = max_allowed

    available_taps = min(int(allowed_taps), int(user["energy"]))
    if available_taps <= 0:
        db.execute("UPDATE users SET last_mine_at = ? WHERE user_id = ?", (now, uid))
        return get_user_dict(uid)

    mult = TURBO_MULT if now < turbo_until else 1.0
    earned = available_taps * float(user["tap_power"]) * mult
    new_energy = max(0.0, float(user["energy"]) - available_taps)
    new_balance = round(float(user["balance"]) + earned, 10)
    new_total_taps = int(user["total_taps"]) + available_taps

    p_stats = user.get("period_stats") or {}
    new_d_taps = int(p_stats.get("daily_taps", 0)) + available_taps
    new_w_taps = int(p_stats.get("weekly_taps", 0)) + available_taps
    new_m_taps = int(p_stats.get("monthly_taps", 0)) + available_taps

    db.execute(
        """UPDATE users
           SET balance = ?, energy = ?, total_taps = ?,
               daily_taps = ?, weekly_taps = ?, monthly_taps = ?,
               last_mine_at = ?, last_update = ?
           WHERE user_id = ?""",
        (new_balance, new_energy, new_total_taps, new_d_taps, new_w_taps, new_m_taps, now, now, uid),
    )
    return get_user_dict(uid)


@app.post("/api/claim-event")
def api_claim_event(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    now = time.time()
    surge = get_surge_state(now)
    if not surge["active"]:
        raise HTTPException(status_code=400, detail="Сейчас нет активного выброса потока")

    row = db.fetchone("SELECT balance, last_surge_claimed FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    if str(row[1] or "") == surge["cycle_id"]:
        raise HTTPException(status_code=400, detail="Вы уже забрали бонус с этого выброса")

    reward = float(SURGE_REWARD_GRAM)
    new_bal = round(float(row[0] or 0.0) + reward, 10)
    db.execute(
        "UPDATE users SET balance = ?, last_surge_claimed = ? WHERE user_id = ?",
        (new_bal, surge["cycle_id"], uid),
    )
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/open-case")
def api_open_case(payload: OpenCasePayload):
    box = CASES.get(payload.case_id)
    if not box:
        raise HTTPException(status_code=404, detail="Кейс не найден")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    cost = float(box["cost_gram"])
    bal = float(user["balance"] or 0.0)
    if bal < cost:
        raise HTTPException(status_code=400, detail=f"Нужно {cost:.6f} GRAM для открытия кейса")

    pool = box["pool"]
    weights = [int(p["weight"]) for p in pool]
    chosen = random.choices(pool, weights=weights, k=1)[0]

    new_bal = round(bal - cost, 10)
    new_power = float(user["tap_power"])
    new_auto = float(user["auto_per_sec"])
    new_energy = float(user["energy"])
    max_e = int(user["max_energy"])

    p_stats = user.get("period_stats") or {}
    new_d_spent = round(float(p_stats.get("daily_gram_spent", 0.0)) + cost, 10)
    new_w_spent = round(float(p_stats.get("weekly_gram_spent", 0.0)) + cost, 10)
    new_m_spent = round(float(p_stats.get("monthly_gram_spent", 0.0)) + cost, 10)

    if chosen["type"] == "gram":
        new_bal = round(new_bal + float(chosen["value"]), 10)
    elif chosen["type"] == "energy_full":
        new_energy = float(max_e)
    elif chosen["type"] == "power_boost":
        new_power = round(new_power + float(chosen["value"]), 10)
    elif chosen["type"] == "auto_boost":
        new_auto = round(new_auto + float(chosen["value"]), 10)

    db.execute(
        """UPDATE users
           SET balance = ?, tap_power = ?, auto_per_sec = ?, energy = ?,
               daily_gram_spent = ?, weekly_gram_spent = ?, monthly_gram_spent = ?
           WHERE user_id = ?""",
        (new_bal, new_power, new_auto, new_energy, new_d_spent, new_w_spent, new_m_spent, uid),
    )
    return {"ok": True, "drop_label": chosen["label"], "user": get_user_dict(uid)}


@app.post("/api/claim-streak")
def api_claim_streak(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    d_key, _, _ = get_period_keys(time.time())

    row = db.fetchone("SELECT balance, streak_days, streak_reward_day FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    if str(row[2] or "") == d_key:
        raise HTTPException(status_code=400, detail="Бонус за стрик сегодня уже получен")

    reward = calc_streak_bonus(int(row[1] or 1))
    new_bal = round(float(row[0] or 0.0) + reward, 10)
    db.execute(
        "UPDATE users SET balance = ?, streak_reward_day = ? WHERE user_id = ?",
        (new_bal, d_key, uid),
    )
    return {"ok": True, "reward": reward, "user": get_user_dict(uid)}


@app.post("/api/claim-vault")
def api_claim_vault(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    row = db.fetchone("SELECT balance, offline_vault FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    vault_val = round(float(row[1] or 0.0), 10)
    if vault_val <= 0:
        raise HTTPException(status_code=400, detail="Офлайн-сейф пока пуст")
    new_bal = round(float(row[0] or 0.0) + vault_val, 10)
    db.execute("UPDATE users SET balance = ?, offline_vault = 0.0 WHERE user_id = ?", (new_bal, uid))
    return {"ok": True, "claimed_gram": vault_val, "user": get_user_dict(uid)}


@app.post("/api/boost/refill")
def api_boost_refill(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    now = time.time()
    row = db.fetchone("SELECT max_energy, last_refill_at FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    max_e = int(row[0] or MAX_ENERGY_BASE)
    last_ref = float(row[1] or 0.0)
    if now - last_ref < REFILL_COOLDOWN_SEC:
        left = int(REFILL_COOLDOWN_SEC - (now - last_ref))
        raise HTTPException(status_code=400, detail=f"Подождите ещё {left} сек.")
    db.execute("UPDATE users SET energy = ?, last_refill_at = ? WHERE user_id = ?", (float(max_e), now, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/boost/turbo")
def api_boost_turbo(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    now = time.time()
    row = db.fetchone("SELECT last_turbo_at FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    last_turb = float(row[0] or 0.0)
    if now - last_turb < TURBO_COOLDOWN_SEC:
        left = int(TURBO_COOLDOWN_SEC - (now - last_turb))
        raise HTTPException(status_code=400, detail=f"Турбо будет доступно через {left} сек.")
    turbo_until = now + TURBO_DURATION_SEC
    db.execute("UPDATE users SET last_turbo_at = ?, turbo_until = ? WHERE user_id = ?", (now, turbo_until, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/buy-gram-upgrade")
def api_buy_gram_upgrade(payload: GramUpgradePayload):
    all_gram = {**CLICK_UPGRADES, **GRAM_MINERS}
    up = all_gram.get(payload.upgrade_id)
    if not up:
        raise HTTPException(status_code=404, detail="Улучшение не найдено")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    levels = dict(user["levels"] or {})
    cur_lvl = int(levels.get(up["id"], 0))
    cost = calc_cost(up, cur_lvl)

    if float(user["balance"]) < cost:
        raise HTTPException(status_code=400, detail=f"Нужно {cost:.8f} GRAM")

    new_bal = round(float(user["balance"]) - cost, 10)
    new_power = round(float(user["tap_power"]) + float(up["add_power"]), 10)
    new_auto = round(float(user["auto_per_sec"]) + float(up["add_auto"]), 10)
    new_max_e = int(user["max_energy"]) + int(up["add_energy"])
    levels[up["id"]] = cur_lvl + 1

    p_stats = user.get("period_stats") or {}
    new_d_spent = round(float(p_stats.get("daily_gram_spent", 0.0)) + cost, 10)
    new_w_spent = round(float(p_stats.get("weekly_gram_spent", 0.0)) + cost, 10)
    new_m_spent = round(float(p_stats.get("monthly_gram_spent", 0.0)) + cost, 10)

    db.execute(
        """UPDATE users
           SET balance = ?, tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?,
               levels_json = ?, daily_gram_spent = ?, weekly_gram_spent = ?, monthly_gram_spent = ?
           WHERE user_id = ?""",
        (
            new_bal,
            new_power,
            new_auto,
            new_max_e,
            float(new_max_e),
            json.dumps(levels),
            new_d_spent,
            new_w_spent,
            new_m_spent,
            uid,
        ),
    )
    return get_user_dict(uid)


@app.post("/api/claim-quest")
def api_claim_quest(payload: ClaimQuestPayload):
    quest = next((q for q in ALL_QUESTS if q["id"] == payload.quest_id), None)
    if not quest:
        raise HTTPException(status_code=404, detail="Задание не найдено")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    row = db.fetchone("SELECT * FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    row = _refresh_period_and_streak(row, time.time())

    claimed_raw = json.loads(row[13] or "{}")
    if isinstance(claimed_raw, list):
        claimed_map = {
            "daily": [x for x in claimed_raw if str(x).startswith("daily_")],
            "weekly": [x for x in claimed_raw if str(x).startswith("weekly_")],
            "monthly": [x for x in claimed_raw if str(x).startswith("monthly_")],
        }
    else:
        claimed_map = {
            "daily": list(claimed_raw.get("daily") or []),
            "weekly": list(claimed_raw.get("weekly") or []),
            "monthly": list(claimed_raw.get("monthly") or []),
        }

    period = quest["period"]
    if quest["id"] in set(claimed_map.get(period, [])):
        raise HTTPException(status_code=400, detail="Награда за это задание уже получена")

    if _quest_metric_value(quest, row) < float(quest["target"]):
        raise HTTPException(status_code=400, detail="Условия задания ещё не выполнены")

    reward = float(quest["reward"])
    new_bal = round(float(row[2]) + reward, 10)
    claimed_map.setdefault(period, []).append(quest["id"])

    db.execute(
        "UPDATE users SET balance = ?, claimed_quests_json = ? WHERE user_id = ?",
        (new_bal, json.dumps(claimed_map), uid),
    )
    return {"ok": True, "reward": reward, "user": get_user_dict(uid)}


@app.post("/api/groups/create")
def api_groups_create(payload: CreateGroupPayload):
    name = (payload.name or "").strip()
    if len(name) < 2 or len(name) > 40:
        raise HTTPException(status_code=400, detail="Название группы должно быть от 2 до 40 символов")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    if user.get("group"):
        raise HTTPException(status_code=400, detail="Вы уже состоите в группе. Сначала выйдите из текущей.")

    gid = db.insert_group(name, uid, time.time())
    db.execute("UPDATE users SET group_id = ? WHERE user_id = ?", (gid, uid))
    return {"ok": True, "group_id": gid, "user": get_user_dict(uid)}


@app.post("/api/groups/join")
def api_groups_join(payload: JoinGroupPayload):
    gid = int(payload.group_id)
    if gid <= 0:
        raise HTTPException(status_code=400, detail="Некорректный ID группы")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    if user.get("group"):
        raise HTTPException(status_code=400, detail="Вы уже состоите в группе")

    grp = db.fetchone("SELECT id FROM groups WHERE id = ?", (gid,))
    if not grp:
        raise HTTPException(status_code=404, detail="Группа с таким ID не найдена")

    db.execute("UPDATE users SET group_id = ? WHERE user_id = ?", (gid, uid))
    return {"ok": True, "group_id": gid, "user": get_user_dict(uid)}


@app.post("/api/groups/leave")
def api_groups_leave(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    db.execute("UPDATE users SET group_id = NULL WHERE user_id = ?", (uid,))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/groups/claim-quest")
def api_groups_claim_quest(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    grp = user.get("group")
    if not grp:
        raise HTTPException(status_code=400, detail="Вы не состоите в группе")

    _, cur_w_key, _ = get_period_keys(time.time())
    row = db.fetchone("SELECT balance, group_quest_claimed_week FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    if str(row[1] or "") == cur_w_key:
        raise HTTPException(status_code=400, detail="Награда группы на этой неделе уже получена")

    gq = grp.get("group_quest") or {}
    if not gq.get("completed"):
        raise HTTPException(status_code=400, detail="Группа ещё не набрала 10 000 недельных кликов")

    new_bal = round(float(row[0] or 0.0) + GROUP_QUEST_REWARD_GRAM, 10)
    db.execute(
        "UPDATE users SET balance = ?, group_quest_claimed_week = ? WHERE user_id = ?",
        (new_bal, cur_w_key, uid),
    )
    return {"ok": True, "reward": GROUP_QUEST_REWARD_GRAM, "user": get_user_dict(uid)}


@app.post("/api/groups/send-gram")
def api_groups_send_gram(payload: SendGramPayload):
    amt = float(payload.amount_gram)
    rec_id = int(payload.recipient_id)
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Сумма должна быть больше 0")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    if uid == rec_id:
        raise HTTPException(status_code=400, detail="Нельзя отправить GRAM самому себе")

    sender = sync_user(uid, uname)
    s_group = sender.get("group")
    if not s_group:
        raise HTTPException(status_code=400, detail="Вы не состоите в группе")

    gid = int(s_group["id"])
    rec_row = db.fetchone("SELECT group_id, balance FROM users WHERE user_id = ?", (rec_id,))
    if not rec_row or rec_row[0] is None or int(rec_row[0]) != gid:
        raise HTTPException(status_code=400, detail="Получатель не состоит в вашей группе")

    fee = round(amt * GROUP_TRANSFER_FEE_RATE, 10)
    total_debit = round(amt + fee, 10)
    if float(sender["balance"]) < total_debit:
        raise HTTPException(status_code=400, detail=f"Нужно {total_debit:.8f} GRAM (с учётом комиссии 5%)")

    now = time.time()
    new_s_bal = round(float(sender["balance"]) - total_debit, 10)
    new_r_bal = round(float(rec_row[1] or 0.0) + amt, 10)

    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_s_bal, uid))
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_r_bal, rec_id))
    db.execute(
        """INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at)
           VALUES (?, ?, ?, 'gram', 'GRAM', ?, ?)""",
        (gid, uid, rec_id, amt, now),
    )
    if fee > 0:
        db.execute(
            """INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at)
               VALUES (?, ?, ?, 'gram_fee', 'FEE_5PCT', ?, ?)""",
            (gid, uid, rec_id, fee, now),
        )
    return {"ok": True, "fee": fee, "user": get_user_dict(uid)}


@app.post("/api/groups/send-server")
def api_groups_send_server(payload: SendServerPayload):
    rec_id = int(payload.recipient_id)
    srv_id = str(payload.server_id or "").strip()
    meta = TRANSFERABLE_SERVERS.get(srv_id)
    if not meta:
        raise HTTPException(status_code=404, detail="Сервер не найден")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    if uid == rec_id:
        raise HTTPException(status_code=400, detail="Нельзя передать сервер самому себе")

    sender = sync_user(uid, uname)
    s_group = sender.get("group")
    if not s_group:
        raise HTTPException(status_code=400, detail="Вы не состоите в группе")

    gid = int(s_group["id"])
    rec_row = db.fetchone(
        "SELECT group_id, tap_power, auto_per_sec, max_energy, energy, upgrades_json, levels_json FROM users WHERE user_id = ?",
        (rec_id,),
    )
    if not rec_row or rec_row[0] is None or int(rec_row[0]) != gid:
        raise HTTPException(status_code=400, detail="Получатель не состоит в вашей группе")

    s_upgrades = dict(sender["upgrades"] or {})
    s_levels = dict(sender["levels"] or {})

    if meta["source"] == "usdt":
        if int(s_upgrades.get(srv_id, 0)) < 1:
            raise HTTPException(status_code=400, detail="У вас нет этого сервера для передачи")
        s_upgrades[srv_id] = int(s_upgrades[srv_id]) - 1
    else:
        if int(s_levels.get(srv_id, 0)) < 1:
            raise HTTPException(status_code=400, detail="У вас нет этого сервера для передачи")
        s_levels[srv_id] = int(s_levels[srv_id]) - 1

    add_p = float(meta["add_power"])
    add_a = float(meta["add_auto"])
    add_e = int(meta["add_energy"])

    new_s_p = max(BASE_TAP_POWER, round(float(sender["tap_power"]) - add_p, 10))
    new_s_a = max(BASE_AUTO_PER_SEC, round(float(sender["auto_per_sec"]) - add_a, 10))
    new_s_max_e = max(MAX_ENERGY_BASE, int(sender["max_energy"]) - add_e)
    new_s_e = min(float(new_s_max_e), float(sender["energy"]))

    r_upgrades = json.loads(rec_row[5] or "{}")
    r_levels = json.loads(rec_row[6] or "{}")
    if meta["source"] == "usdt":
        r_upgrades[srv_id] = int(r_upgrades.get(srv_id, 0)) + 1
    else:
        r_levels[srv_id] = int(r_levels.get(srv_id, 0)) + 1

    new_r_p = round(float(rec_row[1] or BASE_TAP_POWER) + add_p, 10)
    new_r_a = round(float(rec_row[2] or BASE_AUTO_PER_SEC) + add_a, 10)
    new_r_max_e = int(rec_row[3] or MAX_ENERGY_BASE) + add_e
    new_r_e = min(float(new_r_max_e), float(rec_row[4] or MAX_ENERGY_BASE) + add_e)

    db.execute(
        """UPDATE users
           SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, upgrades_json = ?, levels_json = ?
           WHERE user_id = ?""",
        (new_s_p, new_s_a, new_s_max_e, new_s_e, json.dumps(s_upgrades), json.dumps(s_levels), uid),
    )
    db.execute(
        """UPDATE users
           SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, upgrades_json = ?, levels_json = ?
           WHERE user_id = ?""",
        (new_r_p, new_r_a, new_r_max_e, new_r_e, json.dumps(r_upgrades), json.dumps(r_levels), rec_id),
    )
    db.execute(
        """INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at)
           VALUES (?, ?, ?, 'server', ?, 1.0, ?)""",
        (gid, uid, rec_id, srv_id, time.time()),
    )
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/withdraw")
async def api_withdraw(payload: WithdrawPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    amount = float(payload.amount_gram)
    dest = (payload.destination or "").strip()
    refs = int(user["referrals_count"] or 0)
    bal = float(user["balance"])
    unlocked = bool(user["withdraw_unlocked"])

    if not unlocked:
        raise HTTPException(
            status_code=400,
            detail=f"Сначала внесите минимальный взнос {WITHDRAW_ENTRY_USDT:.2f} USDT",
        )
    if refs < REQUIRED_REFERRALS:
        raise HTTPException(
            status_code=400,
            detail=f"Нужно пригласить минимум {REQUIRED_REFERRALS} друзей (сейчас: {refs})",
        )
    if amount < MIN_WITHDRAW_GRAM:
        raise HTTPException(status_code=400, detail=f"Минимум для вывода — {MIN_WITHDRAW_GRAM} GRAM")
    if bal < amount:
        raise HTTPException(status_code=400, detail="Недостаточно GRAM на балансе")
    if len(dest) < 3:
        raise HTTPException(status_code=400, detail="Укажите корректный адрес или @username")

    new_balance = round(bal - amount, 10)
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_balance, uid))
    wid = db.insert_withdrawal(uid, amount, dest, time.time())

    if ADMIN_ID:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Одобрить", callback_data=f"wd_ok:{wid}"),
                    InlineKeyboardButton(text="❌ Отклонить", callback_data=f"wd_no:{wid}"),
                ]
            ]
        )
        try:
            await bot.send_message(
                ADMIN_ID,
                f"📤 <b>Новая заявка на вывод #{wid}</b>\n"
                f"Игрок: <code>{uid}</code> (@{uname or 'без_ника'})\n"
                f"Сумма: <b>{amount:.8f} GRAM</b>\n"
                f"Реквизиты: <code>{dest}</code>\n"
                f"Рефералов: <b>{refs}</b> • Взнос 1 USDT: <b>оплачен</b>",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception:
            pass

    return {"ok": True, "withdrawal_id": wid, "user": get_user_dict(uid)}


@app.post("/api/create-server-invoice")
async def api_create_server_invoice(payload: CreateServerInvoicePayload):
    up = USDT_SERVERS.get(payload.upgrade_id)
    if not up:
        raise HTTPException(status_code=404, detail="Сервер не найден")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    amount = float(up["price_usdt"])
    inv = await cryptopay_request(
        "createInvoice",
        {
            "asset": "USDT",
            "amount": str(amount),
            "description": f"Gram Miner Server: {up['title']}",
            "payload": json.dumps({"user_id": uid, "kind": "server_upgrade", "item_id": up["id"]}),
        },
    )
    invoice_id = str(inv["invoice_id"])
    db.upsert_invoice(
        invoice_id,
        uid,
        "server_upgrade",
        up["id"],
        f"Сервер: {up['title']}",
        amount,
        inv.get("status", "active"),
        time.time(),
    )

    return {
        "invoice_id": invoice_id,
        "amount_usdt": amount,
        "bot_invoice_url": inv.get("bot_invoice_url"),
        "pay_url": inv.get("pay_url"),
        "status": inv.get("status"),
    }


@app.post("/api/create-unlock-invoice")
async def api_create_unlock_invoice(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    inv = await cryptopay_request(
        "createInvoice",
        {
            "asset": "USDT",
            "amount": str(WITHDRAW_ENTRY_USDT),
            "description": "Gram Miner: взнос для разблокировки вывода",
            "payload": json.dumps({"user_id": uid, "kind": "withdraw_unlock", "item_id": "unlock_1usdt"}),
        },
    )
    invoice_id = str(inv["invoice_id"])
    db.upsert_invoice(
        invoice_id,
        uid,
        "withdraw_unlock",
        "unlock_1usdt",
        "Взнос на вывод (1 USDT)",
        WITHDRAW_ENTRY_USDT,
        inv.get("status", "active"),
        time.time(),
    )

    return {
        "invoice_id": invoice_id,
        "amount_usdt": WITHDRAW_ENTRY_USDT,
        "bot_invoice_url": inv.get("bot_invoice_url"),
        "pay_url": inv.get("pay_url"),
        "status": inv.get("status"),
    }


@app.post("/api/check-invoice")
async def api_check_invoice(payload: CheckInvoicePayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    row = db.fetchone("SELECT user_id, fulfilled FROM invoices WHERE invoice_id = ?", (str(payload.invoice_id),))
    if not row or int(row[0]) != uid:
        raise HTTPException(status_code=404, detail="Счёт не найден")

    if int(row[1]) == 1:
        return {"paid": True, "status": "paid", "user": get_user_dict(uid)}

    res = await cryptopay_request("getInvoices", {"invoice_ids": str(payload.invoice_id)})
    items = res.get("items") or []
    if not items:
        return {"paid": False, "status": "not_found"}

    status = items[0].get("status")
    if status == "paid":
        apply_paid_invoice(str(payload.invoice_id))
        return {"paid": True, "status": "paid", "user": get_user_dict(uid)}

    db.execute("UPDATE invoices SET status = ? WHERE invoice_id = ?", (str(status), str(payload.invoice_id)))
    return {"paid": False, "status": status}


@app.post("/webhook/cryptopay")
async def webhook_cryptopay(request: Request):
    raw_body = await request.body()
    sig = request.headers.get("crypto-pay-api-signature", "")
    if CRYPTO_PAY_TOKEN:
        secret = hashlib.sha256(CRYPTO_PAY_TOKEN.encode()).digest()
        expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise HTTPException(status_code=401, detail="Invalid signature")

    body = json.loads(raw_body.decode("utf-8"))
    if body.get("update_type") == "invoice_paid":
        inv_payload = body.get("payload") or {}
        inv_id = inv_payload.get("invoice_id")
        if inv_id is not None:
            apply_paid_invoice(str(inv_id))
    return {"ok": True}


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def _is_admin(user_id: int) -> bool:
    return bool(ADMIN_ID) and int(user_id) == int(ADMIN_ID)


@dp.message(CommandStart())
async def cmd_start(message: Message):
    uid = message.from_user.id
    uname = message.from_user.username or ""
    sync_user(uid, uname)

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_"):
        ref_raw = parts[1].replace("ref_", "", 1).strip()
        if ref_raw.isdigit():
            register_referral(uid, uname, int(ref_raw))

    bot_uname = "bigstok_bot"
    try:
        me = await bot.get_me()
        if me.username:
            bot_uname = me.username
    except Exception:
        pass

    ref_link = f"https://t.me/{bot_uname}?start=ref_{uid}"
    app_url = WEBAPP_URL if WEBAPP_URL.startswith("https://") else "https://example.com"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="💎 Открыть Gram Miner", web_app=WebAppInfo(url=app_url))]]
    )
    await message.answer(
        f"Добро пожаловать в <b>Gram Miner</b>!\n"
        f"• Клик: <b>+{BASE_TAP_POWER:.8f} GRAM</b>\n"
        f"• Автомайнинг: <b>+{BASE_AUTO_PER_SEC:.8f} GRAM/сек</b>\n"
        f"• Энергия: <b>+{ENERGY_REGEN_PER_SEC:.0f}/сек</b>\n"
        f"• Вывод: от <b>{MIN_WITHDRAW_GRAM:.0f} GRAM</b>, <b>{REQUIRED_REFERRALS} друзей</b> и взнос <b>{WITHDRAW_ENTRY_USDT:.0f} USDT</b>\n\n"
        f"Ваша реферальная ссылка:\n<code>{ref_link}</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.message(Command("admin"))
async def cmd_admin(message: Message):
    if not _is_admin(message.from_user.id):
        return
    await message.answer(
        "🛠️ <b>Админ-команды Gram Miner:</b>\n"
        "• /stats — общая статистика\n"
        "• /user &lt;id&gt; — данные игрока\n"
        "• /addbal &lt;id&gt; &lt;gram&gt; — выдать или списать GRAM\n"
        "• /setbal &lt;id&gt; &lt;gram&gt; — задать баланс GRAM\n"
        "• /withdraws — последние 10 заявок на вывод",
        parse_mode="HTML",
    )


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    if not _is_admin(message.from_user.id):
        return
    agg = db.fetchone(
        "SELECT COUNT(*), COALESCE(SUM(balance), 0.0), COALESCE(SUM(total_taps), 0) FROM users"
    ) or (0, 0.0, 0)
    grp_cnt = (db.fetchone("SELECT COUNT(*) FROM groups") or (0,))[0]
    await message.answer(
        f"📊 <b>Статистика проекта</b>\n"
        f"• Игроков: <b>{int(agg[0])}</b>\n"
        f"• Групп: <b>{int(grp_cnt)}</b>\n"
        f"• Сумма балансов: <b>{float(agg[1]):.8f} GRAM</b>\n"
        f"• Всего кликов: <b>{int(agg[2])}</b>",
        parse_mode="HTML",
    )


@dp.message(Command("user"))
async def cmd_user_info(message: Message):
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("Формат: /user &lt;user_id&gt;", parse_mode="HTML")
        return
    target_id = int(parts[1].strip())
    r = db.fetchone(
        "SELECT user_id, username, balance, total_taps, referrals_count, withdraw_unlocked, group_id, suspicious_hits FROM users WHERE user_id = ?",
        (target_id,),
    )
    if not r:
        await message.answer("Игрок не найден.")
        return
    await message.answer(
        f"👤 <b>Игрок #{r[0]}</b> (@{r[1] or '—'})\n"
        f"• Баланс: <b>{float(r[2] or 0.0):.8f} GRAM</b>\n"
        f"• Кликов: <b>{int(r[3] or 0)}</b> • Друзей: <b>{int(r[4] or 0)}</b>\n"
        f"• Взнос 1 USDT: <b>{'да' if int(r[5] or 0) else 'нет'}</b> • Группа: <b>{r[6] or '—'}</b>\n"
        f"• Античит срабатываний: <b>{int(r[7] or 0)}</b>",
        parse_mode="HTML",
    )


@dp.message(Command("addbal"))
async def cmd_addbal(message: Message):
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer("Формат: /addbal &lt;user_id&gt; &lt;gram&gt;", parse_mode="HTML")
        return
    target_id = int(parts[1])
    try:
        delta = float(parts[2].replace(",", "."))
    except ValueError:
        await message.answer("Некорректная сумма.")
        return
    r = db.fetchone("SELECT balance FROM users WHERE user_id = ?", (target_id,))
    if not r:
        await message.answer("Игрок не найден.")
        return
    new_bal = max(0.0, round(float(r[0] or 0.0) + delta, 10))
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, target_id))
    await message.answer(f"✅ Новый баланс #{target_id}: <b>{new_bal:.8f} GRAM</b>", parse_mode="HTML")


@dp.message(Command("setbal"))
async def cmd_setbal(message: Message):
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer("Формат: /setbal &lt;user_id&gt; &lt;gram&gt;", parse_mode="HTML")
        return
    target_id = int(parts[1])
    try:
        val = max(0.0, round(float(parts[2].replace(",", ".")), 10))
    except ValueError:
        await message.answer("Некорректная сумма.")
        return
    r = db.fetchone("SELECT balance FROM users WHERE user_id = ?", (target_id,))
    if not r:
        await message.answer("Игрок не найден.")
        return
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (val, target_id))
    await message.answer(f"✅ Установлен баланс #{target_id}: <b>{val:.8f} GRAM</b>", parse_mode="HTML")


@dp.message(Command("withdraws"))
async def cmd_withdraws(message: Message):
    if not _is_admin(message.from_user.id):
        return
    rows = db.fetchall(
        "SELECT id, user_id, amount_gram, destination, status FROM withdrawals ORDER BY id DESC LIMIT 10"
    )
    if not rows:
        await message.answer("Заявок на вывод пока нет.")
        return
    lines = [f"#{r[0]} • ID <code>{r[1]}</code> • <b>{float(r[2]):.4f} GRAM</b> • {r[4]} • <code>{r[3]}</code>" for r in rows]
    await message.answer("📋 <b>Последние заявки:</b>\n" + "\n".join(lines), parse_mode="HTML")


@dp.callback_query(F.data.startswith("wd_ok:") | F.data.startswith("wd_no:"))
async def cb_withdraw_decision(call: CallbackQuery):
    if ADMIN_ID and call.from_user.id != ADMIN_ID:
        await call.answer("Нет прав администратора", show_alert=True)
        return

    action, wid_str = call.data.split(":", 1)
    wid = int(wid_str)
    row = db.fetchone("SELECT user_id, amount_gram, status FROM withdrawals WHERE id = ?", (wid,))
    if not row:
        await call.answer("Заявка не найдена", show_alert=True)
        return

    uid, amt, status = int(row[0]), float(row[1]), str(row[2])
    if status != "pending":
        await call.answer(f"Заявка уже обработана ({status})", show_alert=True)
        return

    if action == "wd_ok":
        db.execute("UPDATE withdrawals SET status = 'approved' WHERE id = ?", (wid,))
        try:
            await bot.send_message(uid, f"✅ Ваша заявка на вывод <b>{amt:.8f} GRAM</b> одобрена!", parse_mode="HTML")
        except Exception:
            pass
        await call.message.edit_text((call.message.text or "") + "\n\n✅ <b>ОДОБРЕНО</b>", parse_mode="HTML")
        await call.answer("Одобрено")
    else:
        db.execute("UPDATE withdrawals SET status = 'rejected' WHERE id = ?", (wid,))
        if USE_PG:
            db.execute("UPDATE users SET balance = ROUND((balance + ?)::numeric, 10)::double precision WHERE user_id = ?", (amt, uid))
        else:
            db.execute("UPDATE users SET balance = ROUND(balance + ?, 10) WHERE user_id = ?", (amt, uid))
        try:
            await bot.send_message(
                uid,
                f"❌ Заявка на вывод <b>{amt:.8f} GRAM</b> отклонена. Средства возвращены на баланс.",
                parse_mode="HTML",
            )
        except Exception:
            pass
        await call.message.edit_text((call.message.text or "") + "\n\n❌ <b>ОТКЛОНЕНО (средства возвращены)</b>", parse_mode="HTML")
        await call.answer("Отклонено, баланс возвращён")


async def bot_loop():
    while True:
        try:
            await dp.start_polling(bot)
        except Exception as e:
            print(f"Bot polling error: {e}")
            await asyncio.sleep(5)


@app.on_event("startup")
async def on_startup():
    asyncio.create_task(bot_loop())


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
