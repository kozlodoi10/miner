import asyncio
import hashlib
import hmac
import json
import logging
import os
import random
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

try:
    import psycopg2
except Exception:
    psycopg2 = None

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("gram_miner")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN")

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SQLITE_PATH = os.getenv("SQLITE_PATH", "gram_miner.db").strip()
BACKUP_CHAT_ID = int(os.getenv("BACKUP_CHAT_ID", "0") or "0")
BACKUP_INTERVAL_SEC = int(os.getenv("BACKUP_INTERVAL_SEC", "180") or "180")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://miner-g6xq.onrender.com").strip()

CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
CRYPTO_API_BASE = os.getenv("CRYPTO_API_BASE", "https://pay.crypt.bot/api").strip().rstrip("/")
GRAM_PAY_ASSET = os.getenv("GRAM_PAY_ASSET", "USDT").strip().upper()
PAYOUT_ASSET = os.getenv("PAYOUT_ASSET", "USDT").strip().upper()
GRAM_TO_PAY_ASSET_RATE = float(os.getenv("GRAM_TO_PAY_ASSET_RATE", "1.0") or "1.0")
GRAM_TO_PAYOUT_RATE = float(os.getenv("GRAM_TO_PAYOUT_RATE", "0.0") or "0.0")
GRAM_TO_TON_RATE = float(os.getenv("GRAM_TO_TON_RATE", "0.0") or "0.0")

TON_SENDER_MNEMONIC = os.getenv("TON_SENDER_MNEMONIC", "").strip()
TONAPI_KEY = os.getenv("TONAPI_KEY", "").strip()
TONAPI_BASE = os.getenv("TONAPI_BASE", "https://tonapi.io").strip().rstrip("/")

MIN_WITHDRAW_GRAM = float(os.getenv("MIN_WITHDRAW_GRAM", "50.0") or "50.0")
REQUIRED_REFERRALS = int(os.getenv("REQUIRED_REFERRALS", "15") or "15")
WITHDRAW_ENTRY_USDT = float(os.getenv("WITHDRAW_ENTRY_USDT", "1.0") or "1.0")

MAX_ENERGY_BASE = 1000
BASE_TAP_POWER = 0.00000005
BASE_AUTO_PER_SEC = 0.00000001
ENERGY_REGEN_PER_SEC = 1.0
OFFLINE_CAP_SECONDS = 8 * 3600

REFILL_COOLDOWN_SEC = 300
TURBO_COOLDOWN_SEC = 600
TURBO_DURATION_SEC = 20
TURBO_MULT = 3.0

MAX_TAPS_PER_REQUEST = 25
MIN_MINE_INTERVAL_SEC = 0.15
MAX_BURST_WINDOW_SEC = 5.0
MAX_TAPS_PER_SEC = 16.0

HEAT_PER_TAP = 2.2
HEAT_COOL_PER_SEC = 3.5
HEAT_COOL_COST_ENERGY = 60.0
HEAT_OVERHEAT_PENALTY_ENERGY = 80.0

SURGE_SPAWN_INTERVAL_SEC = 90
SURGE_DURATION_SEC = 25
SURGE_REWARD_GRAM = 0.000025

GROUP_QUEST_TAPS_TARGET = 10000
GROUP_QUEST_REWARD_GRAM = 0.0005
GROUP_TRANSFER_FEE_RATE = 0.05

RATE_REFRESH_INTERVAL_SEC = 60

_live_rates_cache = {
    "usdt_usd": 0.9988,
    "gram_usdt": GRAM_TO_PAY_ASSET_RATE,
    "updated_at": 0.0,
}

_PENALTY_ENERGY = 120.0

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

_db_dirty = False
_backup_lock = asyncio.Lock()


def mark_db_dirty():
    global _db_dirty
    if not USE_PG and BACKUP_CHAT_ID:
        _db_dirty = True


def _is_admin(user_id: int) -> bool:
    return bool(ADMIN_ID) and int(user_id) == int(ADMIN_ID)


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


def _fmt_crypto_amount(val: float) -> str:
    return f"{max(0.000001, round(val, 6)):.6f}".rstrip("0").rstrip(".")


def get_effective_gram_to_usdt_rate() -> float:
    base_rate = float(_live_rates_cache.get("gram_usdt") or GRAM_TO_PAY_ASSET_RATE)
    usdt_usd = float(_live_rates_cache.get("usdt_usd") or 1.0)
    return round(base_rate / max(1e-9, usdt_usd), 8)


class DBAdapter:
    def __init__(self):
        if USE_PG:
            if psycopg2 is None:
                raise RuntimeError("Установите psycopg2-binary в requirements.txt для работы с БД")
            self.conn = psycopg2.connect(DATABASE_URL, sslmode="require")
            self.conn.autocommit = True
        else:
            parent_dir = os.path.dirname(os.path.abspath(SQLITE_PATH))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            self.conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False)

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
        mark_db_dirty()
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
        mark_db_dirty()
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
        mark_db_dirty()
        return int(cur.lastrowid)

    def insert_gram_deposit(self, user_id: int, amount_gram: float, tx_hash: str, created_at: float) -> int:
        self._ensure_conn()
        if USE_PG:
            with self.conn.cursor() as c:
                c.execute(
                    """INSERT INTO gram_deposits (user_id, amount_gram, tx_hash, status, created_at)
                       VALUES (%s, %s, %s, 'pending', %s) RETURNING id""",
                    (user_id, amount_gram, tx_hash, created_at),
                )
                return int(c.fetchone()[0])
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO gram_deposits (user_id, amount_gram, tx_hash, status, created_at)
               VALUES (?, ?, ?, 'pending', ?)""",
            (user_id, amount_gram, tx_hash, created_at),
        )
        self.conn.commit()
        mark_db_dirty()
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
            streak_reward_day TEXT DEFAULT '',
            heat {flt} DEFAULT 0.0,
            last_heat_ts {flt} DEFAULT 0.0,
            gram_deposited {flt} DEFAULT 0.0,
            gram_withdrawn {flt} DEFAULT 0.0,
            gram_withdraw_address TEXT DEFAULT ''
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
            f"heat {flt} DEFAULT 0.0",
            f"last_heat_ts {flt} DEFAULT 0.0",
            f"gram_deposited {flt} DEFAULT 0.0",
            f"gram_withdrawn {flt} DEFAULT 0.0",
            "gram_withdraw_address TEXT DEFAULT ''",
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
        CREATE TABLE IF NOT EXISTS gram_deposits (
            id {id_col},
            user_id {big_int} NOT NULL,
            amount_gram {flt} NOT NULL,
            tx_hash TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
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


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def _build_sqlite_snapshot_bytes() -> bytes:
    tmp_path = f"{SQLITE_PATH}.backup_tmp"
    if os.path.exists(tmp_path):
        os.remove(tmp_path)
    src = sqlite3.connect(SQLITE_PATH)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    try:
        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


async def restore_db_from_telegram():
    if USE_PG or not BACKUP_CHAT_ID:
        return
    try:
        chat = await bot.get_chat(BACKUP_CHAT_ID)
        pinned = getattr(chat, "pinned_message", None)
        doc = getattr(pinned, "document", None) if pinned else None
        if not doc or not doc.file_id:
            logger.info("Закреплённый бэкап SQLite в канале %s не найден", BACKUP_CHAT_ID)
            return
        tg_file = await bot.get_file(doc.file_id)
        buf = await bot.download_file(tg_file.file_path)
        data = buf.read() if hasattr(buf, "read") else bytes(buf)
        if not data:
            return
        parent_dir = os.path.dirname(os.path.abspath(SQLITE_PATH))
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        with open(SQLITE_PATH, "wb") as f:
            f.write(data)
        logger.info("База %s восстановлена из Telegram (%s байт)", SQLITE_PATH, len(data))
    except Exception as e:
        logger.warning("Не удалось восстановить базу из Telegram: %s", e)


async def push_db_to_telegram(force: bool = False) -> bool:
    global _db_dirty
    if USE_PG or not BACKUP_CHAT_ID or not os.path.exists(SQLITE_PATH):
        return False
    async with _backup_lock:
        if not _db_dirty and not force:
            return False
        try:
            snap = await asyncio.to_thread(_build_sqlite_snapshot_bytes)
            filename = os.path.basename(SQLITE_PATH) or "gram_miner.db"
            caption = f"💾 Бэкап БД • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
            msg = await bot.send_document(
                chat_id=BACKUP_CHAT_ID,
                document=BufferedInputFile(snap, filename=filename),
                caption=caption,
                disable_notification=True,
            )
            try:
                await bot.pin_chat_message(
                    chat_id=BACKUP_CHAT_ID,
                    message_id=msg.message_id,
                    disable_notification=True,
                )
            except Exception as e:
                logger.warning("Не удалось закрепить бэкап в канале: %s", e)
            _db_dirty = False
            logger.info("Бэкап %s отправлен в Telegram", filename)
            return True
        except Exception as e:
            logger.warning("Ошибка отправки бэкапа в Telegram: %s", e)
            return False


async def db_backup_loop():
    while True:
        try:
            await push_db_to_telegram(force=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Ошибка цикла бэкапа БД: %s", e)
        await asyncio.sleep(BACKUP_INTERVAL_SEC)


db: DBAdapter | None = None


def calc_cost(up: dict, current_level: int) -> float:
    return round(float(up["base_cost"]) * (float(up["mult"]) ** max(0, current_level)), 10)


def calc_streak_bonus(streak_days: int) -> float:
    return round(min(0.0005, 0.000015 * max(1, int(streak_days))), 10)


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
    rows = db.fetchall("SELECT user_id, damage FROM boss_contributions WHERE raid_id = ?", (int(raid_id),))
    if not rows:
        return
    app_url = WEBAPP_URL if WEBAPP_URL.startswith("https://") else "https://miner-g6xq.onrender.com"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="💎 Забрать награду", web_app=WebAppInfo(url=app_url))]]
    )
    for r in rows:
        uid = int(r[0])
        dmg = float(r[1] or 0.0)
        if dmg >= float(min_contrib):
            text = (
                f"🏆 <b>Рейд #{round_num}: {boss_name} повержен!</b>\n"
                f"Ваш вклад: <b>{int(dmg)}</b> урона — порог выполнен!\n"
                f"Награда <b>+{reward_gram:.8f} GRAM</b> доступна в приложении."
            )
        else:
            text = (
                f"👾 <b>Рейд #{round_num}: {boss_name} повержен!</b>\n"
                f"Ваш вклад: <b>{int(dmg)}</b> / <b>{int(min_contrib)}</b> урона."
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
    turbo_mult = TURBO_MULT if is_turbo else 1.0
    raw_dmg = float(taps_count) * rage_mult * turbo_mult
    applied_dmg = min(cur_hp, raw_dmg)
    new_hp = max(0.0, round(cur_hp - applied_dmg, 4))
    new_status = "defeated" if new_hp <= 0 else "active"

    db.execute("UPDATE boss_raids SET current_hp = ?, status = ? WHERE raid_id = ?", (new_hp, new_status, raid_id))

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
        "reward_gram": round(reward_gram, 8),
        "min_contrib": int(min_contrib),
        "status": status,
        "my_damage": int(my_dmg),
        "my_claimed": my_claimed,
        "can_claim": can_claim,
        "top_attackers": top_attackers,
    }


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


def get_admin_overview_payload() -> dict:
    agg = db.fetchone(
        """SELECT COUNT(*), COALESCE(SUM(balance), 0.0),
                  COALESCE(SUM(total_taps), 0), COALESCE(SUM(auto_per_sec), 0.0)
           FROM users"""
    ) or (0, 0.0, 0, 0.0)
    grp_cnt = (db.fetchone("SELECT COUNT(*) FROM groups") or (0,))[0]

    wd_rows = db.fetchall(
        """SELECT w.id, w.user_id, u.username, w.amount_gram, w.destination, w.status, w.created_at
           FROM withdrawals w
           LEFT JOIN users u ON u.user_id = w.user_id
           ORDER BY CASE WHEN w.status = 'pending' THEN 0 ELSE 1 END, w.id DESC
           LIMIT 20"""
    )
    withdrawals = [
        {
            "id": int(r[0]),
            "user_id": int(r[1]),
            "username": str(r[2] or ""),
            "amount_gram": round(float(r[3] or 0.0), 8),
            "destination": str(r[4] or ""),
            "status": str(r[5] or "pending"),
            "created_at": float(r[6] or 0.0),
        }
        for r in wd_rows
    ]

    dep_rows = db.fetchall(
        """SELECT d.id, d.user_id, u.username, d.amount_gram, d.tx_hash, d.status, d.created_at
           FROM gram_deposits d
           LEFT JOIN users u ON u.user_id = d.user_id
           ORDER BY CASE WHEN d.status = 'pending' THEN 0 ELSE 1 END, d.id DESC
           LIMIT 15"""
    )
    deposits = [
        {
            "id": int(r[0]),
            "user_id": int(r[1]),
            "username": str(r[2] or ""),
            "amount_gram": round(float(r[3] or 0.0), 8),
            "tx_hash": str(r[4] or ""),
            "status": str(r[5] or "pending"),
            "created_at": float(r[6] or 0.0),
        }
        for r in dep_rows
    ]

    return {
        "total_users": int(agg[0] or 0),
        "total_groups": int(grp_cnt or 0),
        "total_balance_gram": round(float(agg[1] or 0.0), 8),
        "total_taps_all": int(agg[2] or 0),
        "backup_enabled": bool(not USE_PG and BACKUP_CHAT_ID),
        "withdrawals": withdrawals,
        "deposits": deposits,
    }


def get_admin_user_payload(target_id: int) -> dict:
    r = db.fetchone(
        """SELECT user_id, username, balance, total_taps, referrals_count,
                  withdraw_unlocked, group_id, tap_power, auto_per_sec
           FROM users WHERE user_id = ?""",
        (int(target_id),),
    )
    if not r:
        raise HTTPException(status_code=404, detail="Игрок не найден")
    return {
        "user_id": int(r[0]),
        "username": str(r[1] or ""),
        "balance": round(float(r[2] or 0.0), 10),
        "total_taps": int(r[3] or 0),
        "referrals_count": int(r[4] or 0),
        "withdraw_unlocked": bool(int(r[5] or 0)),
        "group_id": int(r[6]) if r[6] is not None else None,
        "tap_power": round(float(r[7] or 0.0), 10),
        "auto_per_sec": round(float(r[8] or 0.0), 10),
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
    last_surge_claimed = str(r[35] if len(r) > 35 and r[35] else "")
    streak_reward_day = str(r[36] if len(r) > 36 and r[36] else "")
    heat_val, heat_mult = compute_heat_state(
        float(r[37] if len(r) > 37 and r[37] is not None else 0.0),
        float(r[38] if len(r) > 38 and r[38] is not None else now),
        now,
    )
    gram_deposited = round(float(r[39] if len(r) > 39 and r[39] is not None else 0.0), 10)
    gram_withdrawn = round(float(r[40] if len(r) > 40 and r[40] is not None else 0.0), 10)
    gram_withdraw_address = str(r[41] if len(r) > 41 and r[41] else "")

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
        "is_admin": _is_admin(int(r[0])),
        "balance": round(float(r[2]), 10),
        "gram_deposited": gram_deposited,
        "gram_withdrawn": gram_withdrawn,
        "gram_withdraw_address": gram_withdraw_address,
        "gram_pay_asset": GRAM_PAY_ASSET,
        "gram_to_pay_asset_rate": get_effective_gram_to_usdt_rate(),
        "rates": dict(_live_rates_cache),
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
        "heat": heat_val,
        "heat_mult": heat_mult,
        "boss": get_boss_payload(int(r[0]), now),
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
                   offline_vault, streak_days, last_streak_day, heat, last_heat_ts
               ) VALUES (?, ?, 0.0, ?, ?, ?, ?, 0, 0, NULL, 0, '{}', '{}', '{}', ?, ?, NULL, ?, ?, ?, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 1, ?, 0.0, ?)""",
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
                now,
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
    cooled_heat, _ = compute_heat_state(
        float(row[37] if len(row) > 37 and row[37] is not None else 0.0),
        float(row[38] if len(r := row) > 38 and r[38] is not None else now),
        now,
    )

    db.execute(
        """UPDATE users
           SET energy = ?, offline_vault = ?, last_update = ?,
               heat = ?, last_heat_ts = ?,
               username = COALESCE(NULLIF(?, ''), username)
           WHERE user_id = ?""",
        (new_energy, new_vault, now, cooled_heat, now, username, user_id),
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


def apply_paid_invoice(invoice_id: str, payload_data: dict | None = None) -> bool:
    inv = db.fetchone(
        "SELECT user_id, kind, item_id, amount_usdt, fulfilled FROM invoices WHERE invoice_id = ?",
        (str(invoice_id),),
    )
    if not inv:
        return False
    user_id, kind, item_id, inv_amt, fulfilled = int(inv[0]), str(inv[1]), str(inv[2]), float(inv[3] or 0.0), int(inv[4])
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
    elif kind == "gram_deposit":
        amt_gram = 0.0
        if payload_data and payload_data.get("amount_gram") is not None:
            amt_gram = float(payload_data["amount_gram"])
        if amt_gram <= 0:
            amt_gram = inv_amt
        if amt_gram > 0:
            db.execute(
                """UPDATE users
                   SET balance = ROUND(balance + ?, 10),
                       gram_deposited = ROUND(COALESCE(gram_deposited, 0) + ?, 10)
                   WHERE user_id = ?""",
                (amt_gram, amt_gram, user_id),
            )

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


def require_admin_user(init_data: str) -> tuple[int, str]:
    data = verify_telegram_webapp_data(init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    if not _is_admin(uid):
        raise HTTPException(status_code=403, detail="Доступ разрешён только администратору")
    return uid, uname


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


async def cryptopay_transfer(user_id: int, amount: float, spend_id: str, comment: str = "") -> dict:
    if not CRYPTO_PAY_TOKEN:
        raise RuntimeError("Не задан CRYPTO_PAY_TOKEN")
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    params = {
        "user_id": int(user_id),
        "asset": PAYOUT_ASSET,
        "amount": f"{amount:.8f}".rstrip("0").rstrip("."),
        "spend_id": spend_id,
    }
    if comment:
        params["comment"] = comment[:1024]
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(f"{CRYPTO_API_BASE}/transfer", headers=headers, json=params)
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Crypto Pay transfer error: {data.get('error')}")
        return data["result"]


def _is_ton_address(addr: str) -> bool:
    s = (addr or "").strip()
    return len(s) >= 40 and (s.startswith("EQ") or s.startswith("UQ") or s.startswith("0:"))


def _parse_tg_user_id(destination: str) -> int | None:
    s = (destination or "").strip()
    if s.isdigit():
        return int(s)
    if s.lower().startswith("tg:"):
        tail = s[3:].strip()
        if tail.isdigit():
            return int(tail)
    return None


async def send_ton_payout(to_address: str, ton_amount: float, comment: str = "") -> str:
    if not TON_SENDER_MNEMONIC:
        raise RuntimeError("Не задан TON_SENDER_MNEMONIC")
    if not _is_ton_address(to_address):
        raise RuntimeError(f"Некорректный TON-адрес: {to_address}")

    nano_amount = int(round(ton_amount * 1_000_000_000))
    if nano_amount <= 0:
        raise RuntimeError("Сумма в TON слишком мала")

    headers = {"Content-Type": "application/json"}
    if TONAPI_KEY:
        headers["Authorization"] = f"Bearer {TONAPI_KEY}"

    payload = {
        "mnemonic": TON_SENDER_MNEMONIC.split(),
        "messages": [
            {
                "address": to_address.strip(),
                "amount": str(nano_amount),
                "text": comment[:200],
            }
        ],
    }

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(f"{TONAPI_BASE}/v2/wallet/send", headers=headers, json=payload)
        data = resp.json() if resp.content else {}
        if resp.status_code >= 400 or data.get("error"):
            raise RuntimeError(f"TonAPI error: {data.get('error') or resp.text}")
        return str(data.get("message_hash") or data.get("hash") or "sent")


async def process_withdrawal_decision(wid: int, approve: bool) -> tuple[bool, str]:
    row = db.fetchone("SELECT user_id, amount_gram, destination, status FROM withdrawals WHERE id = ?", (wid,))
    if not row:
        return False, "Заявка не найдена"
    uid, amt, dest, status = int(row[0]), float(row[1]), str(row[2] or ""), str(row[3])
    if status != "pending":
        return False, f"Заявка уже обработана ({status})"

    if approve:
        payout_note = ""
        if TON_SENDER_MNEMONIC and GRAM_TO_TON_RATE > 0 and _is_ton_address(dest):
            ton_amt = round(amt * GRAM_TO_TON_RATE, 6)
            try:
                tx_hash = await send_ton_payout(
                    to_address=dest,
                    ton_amount=ton_amt,
                    comment=f"Gram Miner #{wid}",
                )
                payout_note = f"\n⛓️ Отправлено в TON: <b>{ton_amt} TON</b> (<code>{tx_hash}</code>)"
            except Exception as e:
                return False, f"Ошибка отправки TON: {e}"
        elif CRYPTO_PAY_TOKEN and GRAM_TO_PAYOUT_RATE > 0:
            payout_amt = round(amt * GRAM_TO_PAYOUT_RATE, 8)
            target_tg_id = _parse_tg_user_id(dest) or uid
            if payout_amt > 0:
                try:
                    tx = await cryptopay_transfer(
                        user_id=target_tg_id,
                        amount=payout_amt,
                        spend_id=f"wd_{wid}_{uuid.uuid4().hex[:8]}",
                        comment=f"Gram Miner: вывод #{wid} ({amt:.8f} GRAM)",
                    )
                    tx_id = tx.get("transfer_id", "")
                    payout_note = f"\n💸 Автоперевод: <b>{payout_amt} {PAYOUT_ASSET}</b> (ID <code>{tx_id}</code>)"
                except Exception as e:
                    return False, f"Ошибка автоперевода: {e}"

        db.execute("UPDATE withdrawals SET status = 'approved' WHERE id = ?", (wid,))
        try:
            await bot.send_message(
                uid,
                f"✅ Ваша заявка на вывод <b>{amt:.8f} GRAM</b> одобрена!{payout_note}",
                parse_mode="HTML",
            )
        except Exception:
            pass
        return True, f"Заявка #{wid} одобрена"

    db.execute("UPDATE withdrawals SET status = 'rejected' WHERE id = ?", (wid,))
    db.execute(
        "UPDATE users SET balance = ROUND(balance + ?, 10), gram_withdrawn = ROUND(GREATEST(0, COALESCE(gram_withdrawn, 0) - ?), 10) WHERE user_id = ?"
        if USE_PG
        else "UPDATE users SET balance = ROUND(balance + ?, 10), gram_withdrawn = ROUND(MAX(0, COALESCE(gram_withdrawn, 0) - ?), 10) WHERE user_id = ?",
        (amt, amt, uid),
    )
    try:
        await bot.send_message(
            uid,
            f"❌ Заявка на вывод <b>{amt:.8f} GRAM</b> отклонена. Средства возвращены на баланс.",
            parse_mode="HTML",
        )
    except Exception:
        pass
    return True, f"Заявка #{wid} отклонена, GRAM возвращены"


async def process_deposit_decision(dep_id: int, approve: bool) -> tuple[bool, str]:
    row = db.fetchone("SELECT user_id, amount_gram, status FROM gram_deposits WHERE id = ?", (dep_id,))
    if not row:
        return False, "Заявка не найдена"
    uid, amt, status = int(row[0]), float(row[1]), str(row[2])
    if status != "pending":
        return False, f"Заявка уже обработана ({status})"

    if approve:
        db.execute("UPDATE gram_deposits SET status = 'approved' WHERE id = ?", (dep_id,))
        db.execute(
            "UPDATE users SET balance = ROUND(balance + ?, 10), gram_deposited = ROUND(COALESCE(gram_deposited, 0) + ?, 10) WHERE user_id = ?",
            (amt, amt, uid),
        )
        try:
            await bot.send_message(uid, f"✅ Ваш депозит <b>{amt:.8f} GRAM</b> подтверждён и зачислен!", parse_mode="HTML")
        except Exception:
            pass
        return True, f"Депозит #{dep_id} зачислен"

    db.execute("UPDATE gram_deposits SET status = 'rejected' WHERE id = ?", (dep_id,))
    try:
        await bot.send_message(uid, f"❌ Заявка на депозит <b>{amt:.8f} GRAM</b> отклонена.", parse_mode="HTML")
    except Exception:
        pass
    return True, f"Депозит #{dep_id} отклонён"


async def refresh_market_rates_once() -> dict:
    usdt_usd = _live_rates_cache["usdt_usd"]
    gram_usdt = _live_rates_cache["gram_usdt"]

    if CRYPTO_PAY_TOKEN:
        try:
            rates = await cryptopay_request("getExchangeRates")
            if isinstance(rates, list):
                for r in rates:
                    src = str(r.get("source", "")).upper()
                    tgt = str(r.get("target", "")).upper()
                    val = r.get("rate")
                    if val is None:
                        continue
                    rate_num = float(val)
                    if rate_num <= 0:
                        continue
                    if src == "USDT" and tgt == "USD":
                        usdt_usd = rate_num
                    elif src == "GRAM" and tgt == "USDT":
                        gram_usdt = rate_num
        except Exception as e:
            logger.warning("Не удалось обновить курс через Crypto Pay: %s", e)

    _live_rates_cache["usdt_usd"] = round(usdt_usd, 6)
    _live_rates_cache["gram_usdt"] = round(gram_usdt, 8)
    _live_rates_cache["updated_at"] = time.time()
    return dict(_live_rates_cache)


async def rates_poller_loop():
    while True:
        try:
            await refresh_market_rates_once()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Ошибка цикла обновления курсов: %s", e)
        await asyncio.sleep(RATE_REFRESH_INTERVAL_SEC)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db
    await restore_db_from_telegram()
    db = DBAdapter()
    db.init_schema()
    ensure_active_boss(time.time())
    await refresh_market_rates_once()
    poll_task = asyncio.create_task(dp.start_polling(bot))
    rates_task = asyncio.create_task(rates_poller_loop())
    backup_task = asyncio.create_task(db_backup_loop())
    try:
        yield
    finally:
        backup_task.cancel()
        rates_task.cancel()
        poll_task.cancel()
        for t in (backup_task, rates_task, poll_task):
            try:
                await t
            except asyncio.CancelledError:
                pass
        await push_db_to_telegram(force=False)
        await bot.session.close()


app = FastAPI(lifespan=lifespan)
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


class CreateGramDepositInvoicePayload(BaseModel):
    init_data: str
    amount_gram: float


class CheckInvoicePayload(BaseModel):
    init_data: str
    invoice_id: str


class WithdrawPayload(BaseModel):
    init_data: str
    amount_gram: float
    destination: str


class GramActionPayload(BaseModel):
    init_data: str
    action: str
    amount: float
    address: str = ""
    tx_hash: str = ""


class AdminLookupUserPayload(BaseModel):
    init_data: str
    target_user_id: int


class AdminBalancePayload(BaseModel):
    init_data: str
    target_user_id: int
    mode: str = "delta"
    amount: float


class AdminRequestActionPayload(BaseModel):
    init_data: str
    request_id: int
    approve: bool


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
      --border: rgba(148, 163, 184, 0.18);
      --border-hi: rgba(56, 189, 248, 0.52);
      --cyan: #38bdf8;
      --emerald: #34d399;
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
      overflow: hidden; flex-shrink: 0;
    }
    .avatar-wrap img { width: 100%; height: 100%; object-fit: cover; display: none; }
    .user-meta { display: flex; flex-direction: column; min-width: 0; }
    .user-name { font-size: 13px; font-weight: 800; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .brand { display: inline-flex; align-items: center; gap: 6px; font-size: 10px; font-weight: 700; color: var(--muted); margin-top: 2px; }
    .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--emerald); box-shadow: 0 0 10px var(--emerald); }
    .auto-pill {
      font-size: 10px; font-weight: 800; color: #e0f2fe;
      background: linear-gradient(135deg, rgba(56, 189, 248, 0.24), rgba(129, 140, 248, 0.2));
      border: 1px solid rgba(125, 211, 252, 0.36);
      padding: 5px 9px; border-radius: 999px; white-space: nowrap;
    }
    .bal-row { margin-top: 8px; font-size: 26px; font-weight: 900; letter-spacing: -0.02em; }
    .bal-unit { font-size: 12px; color: var(--cyan); margin-left: 6px; font-weight: 800; }
    .metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(148, 163, 184, 0.14); }
    .metric {
      background: linear-gradient(180deg, rgba(15, 23, 42, 0.75), rgba(2, 6, 23, 0.65));
      border: 1px solid rgba(148, 163, 184, 0.12);
      border-radius: 13px; padding: 8px 10px;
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
    }
    .tabs.has-admin {
      grid-template-columns: repeat(7, 1fr);
    }
    .tab-btn {
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      padding: 8px 2px;
      border-radius: 12px;
      font-weight: 800;
      font-size: 8px;
      line-height: 1.25;
      cursor: pointer;
    }
    .tab-btn.active {
      background: linear-gradient(145deg, rgba(56, 189, 248, 0.24), rgba(99, 102, 241, 0.25));
      color: var(--text);
      border-color: rgba(125, 211, 252, 0.5);
    }
    .panel { display: none; flex-direction: column; gap: 10px; flex: 1; }
    .panel.active { display: flex; animation: panelIn 0.2s ease; }
    @keyframes panelIn { from { opacity: 0; transform: translateY(5px); } to { opacity: 1; transform: translateY(0); } }
    .hero-mine { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; }
    .surge-banner {
      width: 100%; max-width: 390px;
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      background: linear-gradient(135deg, rgba(251, 191, 36, 0.22), rgba(56, 189, 248, 0.14));
      border: 1px solid rgba(251, 191, 36, 0.52);
      border-radius: 16px; padding: 10px 12px; font-size: 11px;
    }
    .surge-banner.idle {
      background: linear-gradient(160deg, rgba(20, 30, 52, 0.85), rgba(10, 16, 30, 0.92));
      border-color: var(--border);
      color: var(--muted);
    }
    .mine-wrap { position: relative; width: 214px; height: 214px; display: flex; align-items: center; justify-content: center; }
    .orbit-ring {
      position: absolute; width: 202px; height: 202px; border-radius: 50%;
      border: 1.5px dashed rgba(125, 211, 252, 0.48);
      animation: spinRing 14s linear infinite; pointer-events: none;
    }
    .orbit-ring.turbo { border-color: rgba(251, 191, 36, 0.9); animation: spinRing 3.5s linear infinite; }
    @keyframes spinRing { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
    .ripple {
      position: absolute; width: 186px; height: 186px; border-radius: 50%;
      border: 2px solid rgba(56, 189, 248, 0.72); pointer-events: none;
      animation: rippleOut 0.55s ease-out forwards;
    }
    @keyframes rippleOut { 0% { opacity: 0.85; transform: scale(0.96); } 100% { opacity: 0; transform: scale(1.24); } }
    .mine-btn {
      position: relative; z-index: 2; width: 186px; height: 186px; border-radius: 50%;
      border: 2px solid rgba(125, 211, 252, 0.72);
      background:
        radial-gradient(circle at 32% 22%, rgba(125, 211, 252, 0.36), transparent 54%),
        linear-gradient(160deg, #1d325c, #070c18 80%);
      color: var(--text); cursor: pointer;
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 5px;
      transition: transform 0.06s ease;
    }
    .mine-btn:active, .mine-btn.tapped { transform: scale(0.93); }
    .mine-title { font-size: 16px; font-weight: 900; letter-spacing: 0.07em; }
    .mine-sub {
      font-size: 11px; font-weight: 800; color: #e0f2fe;
      background: rgba(56, 189, 248, 0.22); border: 1px solid rgba(125, 211, 252, 0.35);
      padding: 3px 10px; border-radius: 999px;
    }
    .float-gain { position: absolute; z-index: 5; pointer-events: none; font-weight: 800; font-size: 12px; color: #bae6fd; animation: floatUp 0.72s ease-out forwards; }
    @keyframes floatUp { 0% { opacity: 1; transform: translateY(0) scale(0.95); } 100% { opacity: 0; transform: translateY(-76px) scale(1.08); } }
    .card {
      background: linear-gradient(165deg, rgba(21, 32, 56, 0.92), rgba(10, 16, 29, 0.96));
      border: 1px solid var(--border);
      border-radius: 19px;
      padding: 13px 14px;
    }
    .energy-card { width: 100%; max-width: 390px; }
    .energy-head { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); margin-bottom: 7px; font-weight: 700; }
    .bar { height: 10px; border-radius: 999px; background: rgba(2, 6, 23, 0.9); overflow: hidden; }
    .fill { height: 100%; width: 100%; border-radius: 999px; background: linear-gradient(90deg, #38bdf8, #818cf8, #c084fc); transition: width 0.2s ease; }
    .mini-prog { height: 5px; border-radius: 999px; background: rgba(2, 6, 23, 0.85); overflow: hidden; margin-top: 6px; }
    .mini-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, #38bdf8, #34d399); }
    .boost-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; width: 100%; max-width: 390px; }
    .boost-btn {
      border: 1px solid rgba(125, 211, 252, 0.42); border-radius: 14px; padding: 10px;
      background: linear-gradient(160deg, rgba(28, 42, 74, 0.95), rgba(12, 19, 36, 0.98));
      color: var(--text); font-size: 11px; font-weight: 800; cursor: pointer;
    }
    .vault-row {
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      width: 100%; max-width: 390px;
      background: linear-gradient(160deg, rgba(22, 34, 60, 0.94), rgba(11, 17, 32, 0.98));
      border: 1px solid rgba(125, 211, 252, 0.24); border-radius: 16px; padding: 10px 13px;
    }
    .sec-head { font-size: 11px; font-weight: 800; letter-spacing: 0.05em; text-transform: uppercase; color: #e2e8f0; margin-top: 4px; }
    .item-card {
      background: linear-gradient(160deg, rgba(22, 33, 58, 0.94), rgba(11, 17, 32, 0.98));
      border: 1px solid var(--border); border-radius: 17px; padding: 12px 13px;
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
    }
    .item-card.affordable { border-color: rgba(52, 211, 153, 0.5); }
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
    }
    .btn-usdt {
      border: none; border-radius: 13px; padding: 10px 12px;
      background: linear-gradient(135deg, #26a17b, #047857);
      color: #fff; font-weight: 800; font-size: 11px; cursor: pointer; white-space: nowrap;
    }
    .btn-claim {
      border: none; border-radius: 13px; padding: 10px 12px;
      background: linear-gradient(135deg, #34d399, #059669);
      color: #04130d; font-weight: 900; font-size: 11px; cursor: pointer; white-space: nowrap;
    }
    .btn-reject {
      border: 1px solid rgba(251, 113, 133, 0.45); border-radius: 11px; padding: 7px 10px;
      background: rgba(251, 113, 133, 0.16); color: #fecdd3; font-weight: 800; font-size: 10px; cursor: pointer; white-space: nowrap;
    }
    .btn-approve {
      border: none; border-radius: 11px; padding: 7px 10px;
      background: linear-gradient(135deg, #34d399, #059669); color: #04130d; font-weight: 900; font-size: 10px; cursor: pointer; white-space: nowrap;
    }
    .btn-disabled {
      border: 1px solid var(--border); border-radius: 13px; padding: 10px 11px;
      background: rgba(30, 41, 59, 0.55); color: var(--muted); font-weight: 700; font-size: 10px; white-space: nowrap;
    }
    .btn-sec {
      width: 100%; margin-top: 8px; border: 1px solid var(--border-hi); border-radius: 13px; padding: 10px;
      background: linear-gradient(145deg, rgba(56, 189, 248, 0.18), rgba(79, 70, 229, 0.16));
      color: #e0f2fe; font-weight: 800; font-size: 12px; cursor: pointer;
    }
    .btn-main {
      width: 100%; margin-top: 8px; border: none; border-radius: 13px; padding: 11px;
      background: linear-gradient(135deg, #38bdf8, #4f46e5);
      color: #fff; font-weight: 800; font-size: 12px; cursor: pointer;
    }
    .row-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }
    .row-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-top: 8px; }
    .input, .select {
      width: 100%; margin-top: 7px;
      background: rgba(2, 6, 23, 0.85); border: 1px solid var(--border); border-radius: 12px;
      padding: 10px 12px; color: var(--text); font-size: 12px;
    }
    .ref-box { background: rgba(2, 6, 23, 0.78); border: 1px solid var(--border); border-radius: 12px; padding: 9px 11px; font-size: 11px; color: #93c5fd; word-break: break-all; margin-top: 8px; }
    .hint { font-size: 11px; color: var(--muted); margin-top: 5px; line-height: 1.4; }
    .ok { color: var(--emerald); font-weight: 700; }
    .warn { color: var(--amber); font-weight: 700; }
    .check-box { display: none; flex-direction: column; gap: 8px; background: rgba(38, 161, 123, 0.16); border: 1px solid rgba(52, 211, 153, 0.4); border-radius: 15px; padding: 11px; font-size: 12px; }
    .stat-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }
    .stat-box {
      background: linear-gradient(180deg, rgba(15, 23, 42, 0.8), rgba(2, 6, 23, 0.68));
      border: 1px solid rgba(148, 163, 184, 0.14); border-radius: 13px; padding: 9px 10px;
    }
    .stat-k { font-size: 10px; color: var(--muted); text-transform: uppercase; font-weight: 700; }
    .stat-v { font-size: 12px; font-weight: 800; margin-top: 3px; color: #f1f5f9; }
    .hist-list { display: flex; flex-direction: column; gap: 7px; margin-top: 8px; max-height: 220px; overflow-y: auto; }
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
      display: none; position: fixed; inset: 0; z-index: 50;
      background: rgba(2, 6, 23, 0.86); backdrop-filter: blur(8px);
      align-items: center; justify-content: center; padding: 16px;
    }
    .roulette-modal.open { display: flex; }
    .roulette-box {
      width: 100%; max-width: 400px;
      background: linear-gradient(165deg, rgba(22, 34, 62, 0.98), rgba(7, 11, 22, 0.99));
      border: 1px solid rgba(125, 211, 252, 0.52); border-radius: 22px; padding: 16px;
    }
    .roulette-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
    .roulette-title { font-size: 14px; font-weight: 800; }
    .roulette-stage {
      position: relative; height: 112px; border-radius: 16px;
      background: rgba(2, 6, 23, 0.94); border: 1px solid rgba(148, 163, 184, 0.24); overflow: hidden;
    }
    .roulette-pointer {
      position: absolute; top: 0; bottom: 0; left: 50%; width: 2px; transform: translateX(-50%);
      background: linear-gradient(180deg, #fbbf24, #38bdf8, #fbbf24); z-index: 4; pointer-events: none;
    }
    .roulette-track { display: flex; align-items: center; height: 100%; gap: 8px; will-change: transform; transform: translate3d(0, 0, 0); }
    .reel-card {
      flex: 0 0 92px; height: 88px; border-radius: 13px;
      border: 1px solid rgba(148, 163, 184, 0.24); background: rgba(15, 23, 42, 0.96);
      display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 6px; gap: 4px;
    }
    .reel-card.rare { border-color: rgba(251, 191, 36, 0.6); }
    .reel-card.won { transform: scale(1.06); border-color: #fbbf24; }
    .reel-icon { font-size: 20px; }
    .reel-label { font-size: 9px; font-weight: 800; line-height: 1.2; color: #f8fafc; }
    .roulette-result { margin-top: 12px; min-height: 20px; text-align: center; font-size: 12px; font-weight: 800; color: var(--amber); }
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
          <span class="brand"><span class="dot"></span><span id="saveStatus">🔥 Стрик 1д • Сеть активна</span></span>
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

  <div class="tabs" id="tabsBar">
    <button class="tab-btn active" data-tab="mine">🪩 Майн</button>
    <button class="tab-btn" data-tab="farm">🚀 Ферма</button>
    <button class="tab-btn" data-tab="quests">🎯 Задачи</button>
    <button class="tab-btn" data-tab="groups">🛡️ Группы</button>
    <button class="tab-btn" data-tab="ref">💰 Вывод и пополнение</button>
    <button class="tab-btn" data-tab="profile">🌟 Профиль</button>
    <button class="tab-btn" data-tab="admin" id="adminTabBtn" style="display:none;">🛠️ Админ</button>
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
          <span style="font-size:28px;">💎</span>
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

      <div class="card energy-card" id="heatCard">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <div>
            <div style="font-size:12px; font-weight:800;" id="heatTitle">🌡️ Нагрев ядра: 0%</div>
            <div class="mono" style="font-size:10px; color:var(--muted); margin-top:2px;" id="heatMultText">Множитель: 1.00x</div>
          </div>
          <button type="button" class="btn-sec mono" id="coolCoreBtn" style="width:auto; margin-top:0; padding:6px 10px; font-size:10px;">❄️ Сброс (-60⚡)</button>
        </div>
        <div class="bar" style="margin-top:8px;"><div class="fill" id="heatFill" style="width:0%;"></div></div>
      </div>

      <div class="card energy-card" id="bossRaidCard">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <div>
            <div style="font-size:12px; font-weight:800;" id="bossTitle">👾 Рейд #1 • Квантовый Страж</div>
            <div class="mono" style="font-size:10px; color:var(--muted); margin-top:2px;" id="bossHpText">HP: 50000 / 50000</div>
          </div>
          <span class="badge mono" id="bossRewardBadge">+0.000500 GRAM</span>
        </div>
        <div class="bar" style="margin-top:8px;"><div class="fill" id="bossHpFill" style="width:100%;"></div></div>
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:8px;">
          <div class="mono" style="font-size:10px; color:#bae6fd;" id="bossContribText">Ваш урон: 0 / 25</div>
          <button type="button" class="btn-claim mono" id="claimBossBtn" style="display:none; padding:6px 10px; font-size:10px;">🏆 Забрать награду</button>
        </div>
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
    <div class="sec-head">☀️ Ежедневные задачи</div>
    <div id="dailyQuestsList" style="display:flex; flex-direction:column; gap:8px;"></div>
    <div class="sec-head">🏆 Недельные задачи</div>
    <div id="weeklyQuestsList" style="display:flex; flex-direction:column; gap:8px;"></div>
    <div class="sec-head">👑 Месячные задачи</div>
    <div id="monthlyQuestsList" style="display:flex; flex-direction:column; gap:8px;"></div>
  </div>

  <div class="panel" id="panel-groups">
    <div class="card" id="noGroupCard">
      <div style="font-weight:800; font-size:14px;">🛡️ Объединение в группу</div>
      <div class="hint">Создайте группу или вступите по ID для обмена <b>GRAM</b> (комиссия 5%) и <b>серверами</b>.</div>
      <input class="input" id="newGroupName" type="text" maxlength="40" placeholder="Название новой группы" />
      <button class="btn-main" id="createGroupBtn">✨ Создать группу</button>
      <input class="input mono" id="joinGroupId" type="number" min="1" placeholder="ID существующей группы" />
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
        <div class="stat-box"><div class="stat-k">👑 Роль</div><div class="stat-v" id="grpRole">Участник</div></div>
      </div>
      <div class="item-card" style="margin-top:10px;">
        <div>
          <div class="item-title">🎯 Цель группы недели</div>
          <div class="item-desc">10 000 недельных кликов всех участников</div>
          <div class="item-stat mono" id="grpQuestProg">0 / 10000 • +0.0005 GRAM</div>
        </div>
        <button class="btn-disabled mono" id="claimGrpQuestBtn">0/10000</button>
      </div>
      <button class="btn-sec" id="leaveGroupBtn">🚪 Покинуть группу</button>
    </div>

    <div class="card" id="groupTradeCard" style="display:none;">
      <div style="font-weight:800; font-size:14px;">🔄 Обмен GRAM и серверами</div>
      <select class="select" id="tradeRecipientSelect"></select>
      <input class="input mono" id="sendGramAmount" type="number" step="0.00000001" min="0.00000001" placeholder="Сколько GRAM отправить (+5% комиссия)" />
      <button class="btn-gram" style="width:100%; margin-top:7px; padding:10px; font-size:12px;" id="sendGramBtn">💸 Отправить GRAM</button>
      <select class="select" id="sendServerSelect"></select>
      <button class="btn-usdt" style="width:100%; margin-top:7px; padding:10px; font-size:12px;" id="sendServerBtn">📦 Передать сервер</button>
    </div>

    <div class="card" id="groupMembersCard" style="display:none;">
      <div style="font-weight:800; font-size:14px;">🏅 Участники и передачи</div>
      <div class="hist-list" id="groupMembersList"></div>
      <div class="hist-list" id="groupTransfersList"><div class="hint">Обменов пока нет.</div></div>
    </div>
  </div>

  <div class="panel" id="panel-ref">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">💎 Депозит GRAM</span>
        <span class="badge mono" id="gramBalBadge">0.000000 GRAM</span>
      </div>
      <div class="hint mono" id="gramStats">Депозиты: 0.000000 • Выводы: 0.000000 GRAM</div>
      <div class="hint mono" id="gramRateInfo">Курс: загрузка...</div>
      <input class="input mono" id="gramAmountInput" type="number" step="0.000001" placeholder="Сумма GRAM" />
      <button type="button" class="btn-claim" style="width:100%; margin-top:8px;" id="gramDepositBtn">➕ Депозит GRAM</button>
    </div>

    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">👥 Рефералы</span>
        <span class="mono" style="color:var(--cyan); font-weight:800;" id="refProgress">0 / 15</span>
      </div>
      <div class="hint">Условия вывода через заявку: <b>50 GRAM</b>, <b>15 друзей</b> и взнос <b>1 USDT</b>.</div>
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
      <div class="hint" id="profileIdLine">ID: —</div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">⚡ Всего кликов</div><div class="stat-v mono" id="stTaps">0</div></div>
        <div class="stat-box"><div class="stat-k">🔥 Стрик дней</div><div class="stat-v mono" id="stStreak">1 дн.</div></div>
        <div class="stat-box"><div class="stat-k">💵 Внесено USDT</div><div class="stat-v mono" id="stPaidUsdt">0.00 USDT</div></div>
        <div class="stat-box"><div class="stat-k">⚙️ Автомайнинг</div><div class="stat-v mono" id="stAuto">0.00000001/с</div></div>
      </div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">💳 История депозитов</div>
      <div class="hist-list" id="depositsHistory"><div class="hint">Депозитов пока нет.</div></div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">📤 История выводов (GRAM)</div>
      <div class="hist-list" id="withdrawalsHistory"><div class="hint">Заявок на вывод пока нет.</div></div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">🌐 Общая статистика и топ игроков</div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">👥 Участников</div><div class="stat-v mono" id="glUsers">0</div></div>
        <div class="stat-box"><div class="stat-k">💎 Баланс всех</div><div class="stat-v mono" id="glBalance">0.00000000</div></div>
        <div class="stat-box"><div class="stat-k">⚡ Кликов всего</div><div class="stat-v mono" id="glTaps">0</div></div>
        <div class="stat-box"><div class="stat-k">⚙️ Общий авто/с</div><div class="stat-v mono" id="glAuto">0.00000000</div></div>
      </div>
      <div class="hist-list" id="leaderboardList" style="margin-top:10px;"><div class="hint">Загрузка рейтинга...</div></div>
    </div>
  </div>

  <div class="panel" id="panel-admin">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">🛠️ Панель администратора</span>
        <button type="button" class="btn-sec mono" id="adminRefreshBtn" style="width:auto; margin-top:0; padding:6px 10px; font-size:10px;">🔄 Обновить</button>
      </div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">👥 Игроков</div><div class="stat-v mono" id="admUsers">0</div></div>
        <div class="stat-box"><div class="stat-k">🛡️ Групп</div><div class="stat-v mono" id="admGroups">0</div></div>
        <div class="stat-box"><div class="stat-k">💎 Сумма GRAM</div><div class="stat-v mono" id="admBalance">0.00000000</div></div>
        <div class="stat-box"><div class="stat-k">⚡ Кликов всего</div><div class="stat-v mono" id="admTaps">0</div></div>
      </div>
      <button type="button" class="btn-sec" id="adminBackupBtn">💾 Сохранить бэкап БД в Telegram</button>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">👤 Управление игроком</div>
      <div style="display:flex; gap:8px; margin-top:7px;">
        <input class="input mono" id="adminTargetId" type="number" placeholder="Telegram ID игрока" style="margin-top:0;" />
        <button type="button" class="btn-gram" id="adminFindUserBtn">Найти</button>
      </div>
      <div class="hint mono" id="adminUserCard">Введите ID игрока и нажмите «Найти».</div>
      <input class="input mono" id="adminBalValue" type="number" step="any" placeholder="Сумма GRAM (дельта или новый баланс)" />
      <div class="row-3">
        <button type="button" class="btn-claim mono" id="adminAddBalBtn">+ Дельта</button>
        <button type="button" class="btn-reject mono" id="adminSubBalBtn">- Дельта</button>
        <button type="button" class="btn-gram mono" id="adminSetBalBtn">Задать</button>
      </div>
      <div class="row-3">
        <button type="button" class="btn-sec mono" style="margin-top:0; padding:7px;" data-quick-delta="10">+10</button>
        <button type="button" class="btn-sec mono" style="margin-top:0; padding:7px;" data-quick-delta="50">+50</button>
        <button type="button" class="btn-sec mono" style="margin-top:0; padding:7px;" data-quick-delta="-10">-10</button>
      </div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">📤 Заявки на вывод GRAM</div>
      <div class="hist-list" id="adminWithdrawsList"><div class="hint">Загрузка заявок...</div></div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">📥 Заявки на депозит GRAM</div>
      <div class="hist-list" id="adminDepositsList"><div class="hint">Загрузка депозитов...</div></div>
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
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : {
      initData: "", initDataUnsafe: {}, expand: () => {}, showAlert: (m) => alert(m), HapticFeedback: null
    };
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
    const CASE_ICONS = { scout_crate: "🎁", reactor_crate: "⚛️" };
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
      is_admin: false,
      balance: 0.0,
      gram_deposited: 0.0,
      gram_withdrawn: 0.0,
      gram_withdraw_address: "",
      gram_pay_asset: "USDT",
      gram_to_pay_asset_rate: 1.0,
      rates: { usdt_usd: 0.9988, gram_usdt: 1.0, updated_at: 0 },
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
      heat: 0,
      heat_mult: 1.0,
      boss: null,
      boosts: { refill_cd_left: 0, turbo_cd_left: 0, turbo_active_left: 0, turbo_mult: 3.0 },
      quests: [],
      period_keys: { daily: "", weekly: "", monthly: "" },
      period_stats: { daily_taps: 0, weekly_taps: 0, monthly_taps: 0, daily_gram_spent: 0, weekly_gram_spent: 0, monthly_gram_spent: 0 },
      group: null,
      total_paid_usdt: 0,
      deposits: [],
      withdrawals: [],
      global_stats: { total_users: 0, total_balance_gram: 0, total_taps_all: 0, total_auto_per_sec: 0, leaderboard: [] }
    };

    let botUsername = "bigstok_bot";
    let pendingTaps = 0;
    let activeInvoiceId = null;
    let rouletteSpinning = false;
    let pendingRouletteUser = null;
    let adminOverview = null;
    let adminFoundUser = null;

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`panel-${btn.dataset.tab}`).classList.add("active");
        if (btn.dataset.tab === "admin") loadAdminOverview();
        else if (["profile", "groups", "quests", "farm", "ref"].includes(btn.dataset.tab)) loadState();
      });
    });

    function formatTs(ts) {
      if (!ts) return "";
      return new Date(ts * 1000).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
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

    function getHeatMult(heatPct) {
      if (heatPct >= 85) return 1.8;
      if (heatPct >= 55) return 1.45;
      if (heatPct >= 30) return 1.2;
      return 1.0;
    }

    function currentTapPower() {
      const turboAct = Number((state.boosts && state.boosts.turbo_active_left) || 0) > 0;
      const mult = (turboAct ? Number((state.boosts && state.boosts.turbo_mult) || 3.0) : 1.0) * getHeatMult(Number(state.heat || 0));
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
        const card = document.createElement("div");
        card.className = `item-card ${canAfford ? "affordable" : ""}`;
        card.innerHTML = `
          <div>
            <div class="item-title">${CASE_ICONS[c.id] || "🎁"} ${c.title}</div>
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
      stBtn.className = stClaimed ? "btn-disabled mono" : "btn-claim mono";
      stBtn.textContent = stClaimed ? "✅ Получено" : "🎁 Забрать";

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
      if (gq.claimed) { gqBtn.className = "btn-disabled mono"; gqBtn.textContent = "✅ Получено"; }
      else if (gq.completed) { gqBtn.className = "btn-claim mono"; gqBtn.textContent = "🎁 Забрать"; }
      else { gqBtn.className = "btn-disabled mono"; gqBtn.textContent = `${gq.progress}/${gq.target}`; }

      const selRec = document.getElementById("tradeRecipientSelect");
      const others = (grp.members || []).filter(m => !m.is_me);
      selRec.innerHTML = others.length
        ? others.map(m => `<option value="${m.user_id}">${m.name} (ID ${m.user_id})</option>`).join("")
        : `<option value="">Нет других участников</option>`;

      const selSrv = document.getElementById("sendServerSelect");
      const mySrvs = state.my_servers || [];
      selSrv.innerHTML = mySrvs.length
        ? mySrvs.map(s => `<option value="${s.id}">${s.title} (доступно: ${s.count})</option>`).join("")
        : `<option value="">Нет серверов для передачи</option>`;

      document.getElementById("groupMembersList").innerHTML = (grp.members || []).map((m, idx) => `
        <div class="hist-row">
          <div>
            <div class="hist-title">#${idx + 1} ${m.name} ${m.is_me ? '<span class="badge">ВЫ</span>' : ""}</div>
            <div class="hist-sub mono">⚡ Неделя: ${Number(m.weekly_taps || 0)} тапов</div>
          </div>
          <div class="mono" style="font-weight:800;">💎 ${Number(m.balance).toFixed(8)}</div>
        </div>
      `).join("");

      const trs = grp.transfers || [];
      document.getElementById("groupTransfersList").innerHTML = trs.length
        ? trs.map(tr => `<div class="hist-row"><div class="hist-title">🔄 ${tr.desc}</div><div class="hist-sub mono">${formatTs(tr.created_at)}</div></div>`).join("")
        : `<div class="hint">Обменов пока нет.</div>`;
    }

    function renderRefWithdraw() {
      const gBal = Number(state.balance || 0);
      const gDep = Number(state.gram_deposited || 0);
      const gWd = Number(state.gram_withdrawn || 0);
      const payAsset = state.gram_pay_asset || "USDT";
      const rate = Number(state.gram_to_pay_asset_rate || 1.0);
      const usdtUsd = Number((state.rates && state.rates.usdt_usd) || 0.9988);

      document.getElementById("gramBalBadge").textContent = `${gBal.toFixed(6)} GRAM`;
      document.getElementById("gramStats").textContent = `Депозиты: ${gDep.toFixed(6)} • Выводы: ${gWd.toFixed(6)} GRAM`;
      document.getElementById("gramRateInfo").textContent =
        `Курс: 1 GRAM ≈ ${rate} ${payAsset} • USDT/USD: ${usdtUsd.toFixed(4)} (обновление каждую минуту)`;

      const refs = Number(state.referrals_count || 0);
      const reqRefs = Number(state.required_referrals || 15);
      const minW = Number(state.min_withdraw || 50);
      const unlocked = Boolean(state.withdraw_unlocked);

      document.getElementById("refProgress").textContent = `${refs} / ${reqRefs}`;
      document.getElementById("headerRefs").textContent = `${refs} / ${reqRefs}`;
      document.getElementById("refFill").style.width = `${Math.min(100, (refs / reqRefs) * 100)}%`;
      document.getElementById("refLinkBox").textContent = state.user_id
        ? `https://t.me/${botUsername}?start=ref_${state.user_id}`
        : `https://t.me/${botUsername}`;

      document.getElementById("unlockStatus").innerHTML = unlocked
        ? `Статус: <span class="ok">✅ Оплачен (1.00 USDT)</span>`
        : `Статус: <span class="warn">⏳ Не оплачен (нужен взнос 1.00 USDT)</span>`;

      document.getElementById("withdrawStatus").innerHTML =
        `💎 GRAM: <span class="mono ${gBal >= minW ? "ok" : "warn"}">${gBal.toFixed(2)}</span>/${minW} • ` +
        `👥 Друзья: <span class="mono ${refs >= reqRefs ? "ok" : "warn"}">${refs}</span>/${reqRefs} • ` +
        `💳 Взнос: <span class="${unlocked ? "ok" : "warn"}">${unlocked ? "OK" : "1 USDT"}</span>`;
    }

    function renderProfileAndStats() {
      const uid = state.user_id || "—";
      const uname = state.username ? `@${state.username}` : "без @username";
      document.getElementById("profileIdLine").innerHTML = `🆔 ID: <span class="mono">${uid}</span> (${uname})`;
      document.getElementById("stTaps").textContent = String(state.total_taps || 0);
      document.getElementById("stStreak").textContent = `${Number(state.streak_days || 1)} дн.`;
      document.getElementById("stPaidUsdt").textContent = `${Number(state.total_paid_usdt || 0).toFixed(2)} USDT`;
      document.getElementById("stAuto").textContent = `${Number(state.auto_per_sec || 0).toFixed(8)}/с`;

      const deps = state.deposits || [];
      document.getElementById("depositsHistory").innerHTML = deps.length
        ? deps.map(d => `<div class="hist-row"><div><div class="hist-title">💳 ${d.label}</div><div class="hist-sub mono">#${d.invoice_id} • ${d.status}</div></div><div class="mono">${Number(d.amount_usdt).toFixed(4)} ${state.gram_pay_asset || "USDT"}</div></div>`).join("")
        : `<div class="hint">Депозитов пока нет.</div>`;

      const wds = state.withdrawals || [];
      document.getElementById("withdrawalsHistory").innerHTML = wds.length
        ? wds.map(w => `<div class="hist-row"><div><div class="hist-title mono">💎 ${Number(w.amount_gram).toFixed(6)} GRAM</div><div class="hist-sub">${w.destination}</div></div><div class="warn">#${w.id} • ${w.status}</div></div>`).join("")
        : `<div class="hint">Заявок на вывод пока нет.</div>`;

      const gl = state.global_stats || {};
      document.getElementById("glUsers").textContent = String(gl.total_users || 0);
      document.getElementById("glBalance").textContent = Number(gl.total_balance_gram || 0).toFixed(8);
      document.getElementById("glTaps").textContent = String(gl.total_taps_all || 0);
      document.getElementById("glAuto").textContent = `${Number(gl.total_auto_per_sec || 0).toFixed(8)}/с`;

      const lb = gl.leaderboard || [];
      document.getElementById("leaderboardList").innerHTML = lb.length
        ? lb.map(item => `<div class="leader-row ${item.is_me ? "me" : ""}"><div><span class="mono" style="color:var(--cyan);">#${item.rank}</span> <b>${item.name}</b></div><div class="mono">💎 ${Number(item.balance).toFixed(8)}</div></div>`).join("")
        : `<div class="hint">Участников пока нет.</div>`;
    }

    function renderAdminPanel() {
      const isAdm = Boolean(state.is_admin);
      const tabBtn = document.getElementById("adminTabBtn");
      const tabsBar = document.getElementById("tabsBar");
      tabBtn.style.display = isAdm ? "block" : "none";
      tabsBar.className = isAdm ? "tabs has-admin" : "tabs";
      if (!isAdm) return;

      const ov = adminOverview || {};
      document.getElementById("admUsers").textContent = String(ov.total_users || 0);
      document.getElementById("admGroups").textContent = String(ov.total_groups || 0);
      document.getElementById("admBalance").textContent = Number(ov.total_balance_gram || 0).toFixed(8);
      document.getElementById("admTaps").textContent = String(ov.total_taps_all || 0);
      document.getElementById("adminBackupBtn").style.display = ov.backup_enabled ? "block" : "none";

      if (adminFoundUser) {
        document.getElementById("adminUserCard").innerHTML =
          `#${adminFoundUser.user_id} (${adminFoundUser.username ? "@" + adminFoundUser.username : "без юзернейма"}) • ` +
          `Баланс: <b>${Number(adminFoundUser.balance).toFixed(8)} GRAM</b> • ` +
          `Кликов: ${adminFoundUser.total_taps} • Друзей: ${adminFoundUser.referrals_count} • ` +
          `Взнос: ${adminFoundUser.withdraw_unlocked ? "да" : "нет"}`;
      }

      const wds = ov.withdrawals || [];
      const wdEl = document.getElementById("adminWithdrawsList");
      wdEl.innerHTML = wds.length ? "" : `<div class="hint">Заявок на вывод нет.</div>`;
      wds.forEach(w => {
        const row = document.createElement("div");
        row.className = "hist-row";
        const isPending = w.status === "pending";
        row.innerHTML = `
          <div style="min-width:0;">
            <div class="hist-title mono">#${w.id} • ID ${w.user_id} • <b>${Number(w.amount_gram).toFixed(4)} GRAM</b></div>
            <div class="hist-sub">${w.destination || "—"} • <span class="${isPending ? "warn" : "ok"}">${w.status}</span></div>
          </div>
          <div style="display:flex; gap:6px; flex-shrink:0;">
            ${isPending
              ? `<button type="button" class="btn-approve" data-act="ok">✅</button><button type="button" class="btn-reject" data-act="no">❌</button>`
              : `<span class="badge">${w.status}</span>`}
          </div>
        `;
        if (isPending) {
          row.querySelector('[data-act="ok"]').addEventListener("click", () => decideWithdraw(w.id, true));
          row.querySelector('[data-act="no"]').addEventListener("click", () => decideWithdraw(w.id, false));
        }
        wdEl.appendChild(row);
      });

      const deps = ov.deposits || [];
      const depEl = document.getElementById("adminDepositsList");
      depEl.innerHTML = deps.length ? "" : `<div class="hint">Заявок на депозит нет.</div>`;
      deps.forEach(d => {
        const row = document.createElement("div");
        row.className = "hist-row";
        const isPending = d.status === "pending";
        row.innerHTML = `
          <div style="min-width:0;">
            <div class="hist-title mono">#${d.id} • ID ${d.user_id} • <b>${Number(d.amount_gram).toFixed(6)} GRAM</b></div>
            <div class="hist-sub">${d.tx_hash || "без хэша"} • <span class="${isPending ? "warn" : "ok"}">${d.status}</span></div>
          </div>
          <div style="display:flex; gap:6px; flex-shrink:0;">
            ${isPending
              ? `<button type="button" class="btn-approve" data-act="ok">✅</button><button type="button" class="btn-reject" data-act="no">❌</button>`
              : `<span class="badge">${d.status}</span>`}
          </div>
        `;
        if (isPending) {
          row.querySelector('[data-act="ok"]').addEventListener("click", () => decideDeposit(d.id, true));
          row.querySelector('[data-act="no"]').addEventListener("click", () => decideDeposit(d.id, false));
        }
        depEl.appendChild(row);
      });
    }

    function renderHeatAndBoss() {
      const h = Math.max(0, Math.min(100, Number(state.heat || 0)));
      document.getElementById("heatTitle").textContent = `🌡️ Нагрев ядра: ${Math.round(h)}%`;
      document.getElementById("heatMultText").textContent = `Множитель: ${getHeatMult(h).toFixed(2)}x`;
      document.getElementById("heatFill").style.width = `${h}%`;

      const b = state.boss;
      if (b) {
        document.getElementById("bossTitle").textContent = b.status === "defeated"
          ? `🏆 Рейд #${b.round_num} • ${b.boss_name} повержен!`
          : `👾 Рейд #${b.round_num} • ${b.boss_name}${b.in_rage ? " 🔥 ЯРОСТЬ x2" : ""}`;
        document.getElementById("bossHpText").textContent = `HP: ${b.current_hp} / ${b.max_hp} (${b.hp_pct}%)`;
        document.getElementById("bossRewardBadge").textContent = `+${Number(b.reward_gram).toFixed(6)} GRAM`;
        document.getElementById("bossHpFill").style.width = `${b.hp_pct}%`;
        document.getElementById("bossContribText").textContent = `Ваш урон: ${b.my_damage} / ${b.min_contrib}`;
        document.getElementById("claimBossBtn").style.display = b.can_claim ? "inline-block" : "none";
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

      const s = state.surge || {};
      const banner = document.getElementById("surgeBanner");
      const btn = document.getElementById("claimSurgeBtn");
      if (s.active && !s.claimed) {
        banner.className = "surge-banner";
        document.getElementById("surgeTitle").textContent = "⚡ Выброс потока в ядре!";
        document.getElementById("surgeSub").textContent = `Бонус +${Number(s.reward_gram || 0.000025).toFixed(6)} GRAM • ${s.seconds_left || 0}с`;
        btn.style.display = "inline-block";
      } else {
        banner.className = "surge-banner idle";
        document.getElementById("surgeTitle").textContent = "✨ Мониторинг потока ядра";
        document.getElementById("surgeSub").textContent = `Следующий выброс через ${s.next_in_sec || 0}с`;
        btn.style.display = "none";
      }

      renderHeatAndBoss();
      renderFarm();
      renderQuests();
      renderGroups();
      renderRefWithdraw();
      renderProfileAndStats();
      renderAdminPanel();
    }

    function runCaseRoulette(caseId, winLabel, caseTitle, nextUserState) {
      const modal = document.getElementById("rouletteModal");
      const stage = document.getElementById("rouletteStage");
      const track = document.getElementById("rouletteTrack");
      const statusEl = document.getElementById("rouletteStatus");
      const resultEl = document.getElementById("rouletteResult");
      const closeBtn = document.getElementById("closeRouletteBtn");

      rouletteSpinning = true;
      pendingRouletteUser = nextUserState;
      document.getElementById("rouletteCaseTitle").textContent = `🎁 ${caseTitle || "Кейс"}`;
      statusEl.textContent = "КРУТИМ...";
      resultEl.textContent = "Определяем дроп...";
      closeBtn.style.display = "none";

      const pool = CASE_REEL_POOLS[caseId] || CASE_REEL_POOLS.scout_crate;
      const totalCards = 32;
      const winIndex = 26;
      const cards = Array.from({ length: totalCards }, (_, i) =>
        i === winIndex ? { icon: "🎁", label: winLabel, rare: true } : pool[Math.floor(Math.random() * pool.length)]
      );

      track.style.transition = "none";
      track.style.transform = "translate3d(0px, 0px, 0px)";
      track.innerHTML = cards.map((c, idx) => `
        <div class="reel-card ${c.rare ? "rare" : ""}" data-idx="${idx}">
          <div class="reel-icon">${c.icon}</div>
          <div class="reel-label mono">${c.label}</div>
        </div>
      `).join("");
      modal.classList.add("open");

      const step = 100;
      const stageCenter = stage.clientWidth / 2;
      const targetOffset = (winIndex * step) + 46 - stageCenter;
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          track.style.transition = "transform 2.6s cubic-bezier(0.11, 0.89, 0.18, 1)";
          track.style.transform = `translate3d(${-targetOffset}px, 0px, 0px)`;
        });
      });

      setTimeout(() => {
        const wonEl = track.querySelector(`.reel-card[data-idx="${winIndex}"]`);
        if (wonEl) wonEl.classList.add("won");
        statusEl.textContent = "ГОТОВО";
        resultEl.textContent = `🎁 Выпало: ${winLabel}`;
        closeBtn.style.display = "block";
        rouletteSpinning = false;
      }, 2650);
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

    async function loadAdminOverview() {
      if (!initData || !state.is_admin) return;
      try {
        const res = await fetch(`${API_URL}/api/admin/overview`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ init_data: initData })
        });
        if (res.ok) {
          adminOverview = await res.json();
          renderAdminPanel();
        }
      } catch (e) {}
    }

    async function adminFindUser() {
      const targetId = parseInt(document.getElementById("adminTargetId").value, 10);
      if (!targetId) return tg.showAlert("Введите корректный ID игрока");
      const res = await fetch(`${API_URL}/api/admin/user`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, target_user_id: targetId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Игрок не найден");
      adminFoundUser = data.target_user;
      renderAdminPanel();
    }

    async function adminChangeBalance(mode, customAmount) {
      const targetId = parseInt(document.getElementById("adminTargetId").value, 10);
      const amt = customAmount !== undefined ? Number(customAmount) : parseFloat(document.getElementById("adminBalValue").value);
      if (!targetId) return tg.showAlert("Сначала укажите ID игрока");
      if (isNaN(amt)) return tg.showAlert("Введите сумму GRAM");
      const res = await fetch(`${API_URL}/api/admin/balance`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, target_user_id: targetId, mode, amount: amt })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка изменения баланса");
      adminFoundUser = data.target_user;
      if (data.user) state = data.user;
      await loadAdminOverview();
      render();
      tg.showAlert(data.message || "Баланс обновлён");
    }

    async function decideWithdraw(requestId, approve) {
      const res = await fetch(`${API_URL}/api/admin/withdraw-action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, request_id: requestId, approve })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка обработки заявки");
      if (data.user) state = data.user;
      await loadAdminOverview();
      render();
      tg.showAlert(data.message || "Готово");
    }

    async function decideDeposit(requestId, approve) {
      const res = await fetch(`${API_URL}/api/admin/deposit-action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, request_id: requestId, approve })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка обработки депозита");
      if (data.user) state = data.user;
      await loadAdminOverview();
      render();
      tg.showAlert(data.message || "Готово");
    }

    const mineBtn = document.getElementById("mineBtn");
    mineBtn.addEventListener("pointerdown", (e) => {
      if (state.energy < 1 || pendingTaps >= 12) return;
      const gain = currentTapPower();
      state.energy = Math.max(0, state.energy - 1);
      state.balance = Number(state.balance) + gain;
      state.total_taps = Number(state.total_taps || 0) + 1;
      state.heat = Math.min(100, Number(state.heat || 0) + 2.2);
      pendingTaps += 1;
      mineBtn.classList.add("tapped");
      setTimeout(() => mineBtn.classList.remove("tapped"), 90);
      spawnRipple();
      const rect = document.getElementById("mineWrap").getBoundingClientRect();
      spawnGain((e.clientX || rect.left + 90) - rect.left, (e.clientY || rect.top + 90) - rect.top - 16, `+${gain.toFixed(8)}`);
      render();
    });

    setInterval(() => {
      state.energy = Math.min(state.max_energy, state.energy + 1);
      state.heat = Math.max(0, Number(state.heat || 0) - 3.5);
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
          }
        } catch (e) {}
      } else {
        await loadState();
      }
    }, 1200);

    setInterval(() => {
      if (!rouletteSpinning) loadState();
    }, 60000);

    async function postAction(path, body, onSuccessMsg) {
      const res = await fetch(`${API_URL}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, ...body })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка");
      if (data.user) state = data.user;
      else if (data.balance !== undefined) state = data;
      render();
      if (onSuccessMsg) tg.showAlert(typeof onSuccessMsg === "function" ? onSuccessMsg(data) : onSuccessMsg);
      return data;
    }

    document.getElementById("claimSurgeBtn").addEventListener("click", () => postAction("/api/claim-event", {}, d => `+${Number(d.reward_gram).toFixed(6)} GRAM`));
    document.getElementById("claimVaultBtn").addEventListener("click", () => postAction("/api/claim-vault", {}, d => `Собрано: +${Number(d.claimed_gram).toFixed(8)} GRAM`));
    document.getElementById("refillBtn").addEventListener("click", () => postAction("/api/boost/refill", {}, "Энергия пополнена!"));
    document.getElementById("turboBtn").addEventListener("click", () => postAction("/api/boost/turbo", {}, "Турбо x3 активировано!"));
    document.getElementById("coolCoreBtn").addEventListener("click", () => postAction("/api/cool-core", {}, "Ядро охлаждено!"));
    document.getElementById("claimBossBtn").addEventListener("click", () => postAction("/api/claim-boss-reward", {}, d => `Награда босса: +${Number(d.reward_gram).toFixed(6)} GRAM`));
    document.getElementById("claimStreakBtn").addEventListener("click", () => postAction("/api/claim-streak", {}, d => `Бонус стрика: +${Number(d.reward).toFixed(8)} GRAM`));
    document.getElementById("claimGrpQuestBtn").addEventListener("click", () => postAction("/api/groups/claim-quest", {}, d => `Награда группы: +${Number(d.reward).toFixed(6)} GRAM`));

    document.getElementById("adminRefreshBtn").addEventListener("click", loadAdminOverview);
    document.getElementById("adminFindUserBtn").addEventListener("click", adminFindUser);
    document.getElementById("adminAddBalBtn").addEventListener("click", () => adminChangeBalance("delta"));
    document.getElementById("adminSubBalBtn").addEventListener("click", () => {
      const raw = parseFloat(document.getElementById("adminBalValue").value);
      adminChangeBalance("delta", isNaN(raw) ? NaN : -Math.abs(raw));
    });
    document.getElementById("adminSetBalBtn").addEventListener("click", () => adminChangeBalance("set"));
    document.querySelectorAll("[data-quick-delta]").forEach(btn => {
      btn.addEventListener("click", () => adminChangeBalance("delta", parseFloat(btn.dataset.quickDelta)));
    });
    document.getElementById("adminBackupBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/admin/backup-now`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка бэкапа");
      tg.showAlert(data.message || "Бэкап отправлен в Telegram");
    });

    async function buyGramUpgrade(upgradeId) {
      await postAction("/api/buy-gram-upgrade", { upgrade_id: upgradeId });
    }
    async function claimQuest(questId) {
      await postAction("/api/claim-quest", { quest_id: questId }, d => `Награда: +${Number(d.reward).toFixed(6)} GRAM`);
    }
    async function openCase(caseId) {
      if (rouletteSpinning) return;
      const res = await fetch(`${API_URL}/api/open-case`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, case_id: caseId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка кейса");
      const caseObj = (state.cases || []).find(c => c.id === caseId);
      runCaseRoulette(caseId, data.drop_label, caseObj ? caseObj.title : "Кейс", data.user);
    }

    document.getElementById("createGroupBtn").addEventListener("click", async () => {
      const name = document.getElementById("newGroupName").value.trim();
      if (name.length < 2) return tg.showAlert("Введите название от 2 символов");
      await postAction("/api/groups/create", { name }, "Группа создана!");
      document.getElementById("newGroupName").value = "";
    });
    document.getElementById("joinGroupBtn").addEventListener("click", async () => {
      const group_id = parseInt(document.getElementById("joinGroupId").value, 10);
      await postAction("/api/groups/join", { group_id }, "Вы вступили в группу!");
      document.getElementById("joinGroupId").value = "";
    });
    document.getElementById("leaveGroupBtn").addEventListener("click", () => postAction("/api/groups/leave", {}, "Вы покинули группу"));
    document.getElementById("sendGramBtn").addEventListener("click", async () => {
      const recipient_id = parseInt(document.getElementById("tradeRecipientSelect").value, 10);
      const amount_gram = parseFloat(document.getElementById("sendGramAmount").value);
      await postAction("/api/groups/send-gram", { recipient_id, amount_gram }, "GRAM отправлен (комиссия 5%)!");
      document.getElementById("sendGramAmount").value = "";
    });
    document.getElementById("sendServerBtn").addEventListener("click", () => {
      const recipient_id = parseInt(document.getElementById("tradeRecipientSelect").value, 10);
      const server_id = document.getElementById("sendServerSelect").value;
      postAction("/api/groups/send-server", { recipient_id, server_id }, "Сервер передан!");
    });

    function openPayUrl(url) {
      if (!url) return;
      if (tg.openTelegramLink && url.startsWith("https://t.me/")) tg.openTelegramLink(url);
      else if (tg.openLink) tg.openLink(url);
    }

    document.getElementById("gramDepositBtn").addEventListener("click", async () => {
      const amount_gram = parseFloat(document.getElementById("gramAmountInput").value);
      if (isNaN(amount_gram) || amount_gram <= 0) return tg.showAlert("Введите сумму GRAM больше нуля");
      const res = await fetch(`${API_URL}/api/create-gram-deposit-invoice`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, amount_gram })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка создания счёта");
      activeInvoiceId = String(data.invoice_id);
      document.getElementById("pendingInvoiceBox").style.display = "flex";
      document.getElementById("pendingInvoiceText").textContent =
        `Счёт #${activeInvoiceId} на ${data.pay_amount} ${data.asset} (за ${data.amount_gram} GRAM) создан.`;
      openPayUrl(data.bot_invoice_url || data.pay_url);
      await loadState();
    });

    async function startServerInvoice(upgradeId) {
      const res = await fetch(`${API_URL}/api/create-server-invoice`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, upgrade_id: upgradeId })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка счёта");
      activeInvoiceId = String(data.invoice_id);
      document.getElementById("pendingInvoiceBox").style.display = "flex";
      document.getElementById("pendingInvoiceText").textContent = `Счёт #${activeInvoiceId} на ${data.amount_usdt} USDT создан.`;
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
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка счёта");
      activeInvoiceId = String(data.invoice_id);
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
        render();
        tg.showAlert("Оплата подтверждена!");
      } else {
        tg.showAlert(`Статус: ${data.status}`);
      }
    });

    document.getElementById("copyRefBtn").addEventListener("click", async () => {
      const text = document.getElementById("refLinkBox").textContent;
      try { await navigator.clipboard.writeText(text); tg.showAlert("Ссылка скопирована!"); }
      catch (e) { tg.showAlert(text); }
    });

    document.getElementById("withdrawBtn").addEventListener("click", async () => {
      const amount_gram = parseFloat(document.getElementById("withdrawAmount").value);
      const destination = document.getElementById("withdrawDest").value.trim();
      await postAction("/api/withdraw", { amount_gram, destination }, d => `Заявка #${d.withdrawal_id} отправлена!`);
      document.getElementById("withdrawAmount").value = "";
      document.getElementById("withdrawDest").value = "";
    });

    render();
    loadMeta();
    loadState().then(() => {
      if (state.is_admin) loadAdminOverview();
    });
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
        "rates": dict(_live_rates_cache),
    }


@app.post("/api/state")
def api_state(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    return sync_user(uid, uname)


@app.post("/api/admin/overview")
def api_admin_overview(payload: AuthPayload):
    require_admin_user(payload.init_data)
    return get_admin_overview_payload()


@app.post("/api/admin/user")
def api_admin_user(payload: AdminLookupUserPayload):
    require_admin_user(payload.init_data)
    target = get_admin_user_payload(int(payload.target_user_id))
    return {"ok": True, "target_user": target}


@app.post("/api/admin/balance")
def api_admin_balance(payload: AdminBalancePayload):
    admin_uid, admin_uname = require_admin_user(payload.init_data)
    target_id = int(payload.target_user_id)
    r = db.fetchone("SELECT balance FROM users WHERE user_id = ?", (target_id,))
    if not r:
        raise HTTPException(status_code=404, detail="Игрок не найден")
    cur_bal = float(r[0] or 0.0)
    amt = float(payload.amount)
    if payload.mode == "set":
        new_bal = max(0.0, round(amt, 10))
        msg = f"Баланс #{target_id}: {new_bal:.8f} GRAM"
    else:
        new_bal = max(0.0, round(cur_bal + amt, 10))
        sign = "+" if amt >= 0 else ""
        msg = f"Баланс #{target_id} изменён ({sign}{amt}): {new_bal:.8f} GRAM"
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, target_id))
    return {
        "ok": True,
        "message": msg,
        "target_user": get_admin_user_payload(target_id),
        "user": get_user_dict(admin_uid),
    }


@app.post("/api/admin/withdraw-action")
async def api_admin_withdraw_action(payload: AdminRequestActionPayload):
    admin_uid, _ = require_admin_user(payload.init_data)
    ok, msg = await process_withdrawal_decision(int(payload.request_id), bool(payload.approve))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {
        "ok": True,
        "message": msg,
        "overview": get_admin_overview_payload(),
        "user": get_user_dict(admin_uid),
    }


@app.post("/api/admin/deposit-action")
async def api_admin_deposit_action(payload: AdminRequestActionPayload):
    admin_uid, _ = require_admin_user(payload.init_data)
    ok, msg = await process_deposit_decision(int(payload.request_id), bool(payload.approve))
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {
        "ok": True,
        "message": msg,
        "overview": get_admin_overview_payload(),
        "user": get_user_dict(admin_uid),
    }


@app.post("/api/admin/backup-now")
async def api_admin_backup_now(payload: AuthPayload):
    require_admin_user(payload.init_data)
    if USE_PG or not BACKUP_CHAT_ID:
        raise HTTPException(status_code=400, detail="Бэкап SQLite в Telegram доступен при SQLite и заданном BACKUP_CHAT_ID")
    sent = await push_db_to_telegram(force=True)
    if not sent:
        raise HTTPException(status_code=500, detail="Не удалось отправить бэкап в Telegram")
    return {"ok": True, "message": "Бэкап БД отправлен и закреплён в канале"}


@app.post("/api/mine")
def api_mine(payload: TapPayload):
    if payload.taps < 1 or payload.taps > MAX_TAPS_PER_REQUEST:
        raise HTTPException(status_code=400, detail=f"За один запрос разрешено не более {MAX_TAPS_PER_REQUEST} кликов")
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    now = time.time()
    row = db.fetchone(
        "SELECT last_mine_at, turbo_until, suspicious_hits, heat, last_heat_ts FROM users WHERE user_id = ?",
        (uid,),
    )
    last_mine = float((row[0] if row else 0.0) or 0.0)
    turbo_until = float((row[1] if row else 0.0) or 0.0)
    suspicious = int((row[2] if row else 0) or 0)

    allowed_taps = payload.taps
    if last_mine > 0:
        dt = max(0.0, now - last_mine)
        if dt < MIN_MINE_INTERVAL_SEC:
            db.execute("UPDATE users SET suspicious_hits = COALESCE(suspicious_hits, 0) + 1 WHERE user_id = ?", (uid,))
            raise HTTPException(status_code=429, detail="Слишком частые запросы кликов")
        effective_dt = min(dt, MAX_BURST_WINDOW_SEC)
        max_allowed = max(2, int(effective_dt * MAX_TAPS_PER_SEC) + 2)
        if payload.taps > max_allowed:
            suspicious += 1
            db.execute("UPDATE users SET suspicious_hits = ? WHERE user_id = ?", (suspicious, uid))
            if suspicious >= 5 and payload.taps > max_allowed * 2:
                raise HTTPException(status_code=429, detail="Обнаружен высокий темп автокликера")
            allowed_taps = max_allowed

    available_taps = min(int(allowed_taps), int(user["energy"]))
    if available_taps <= 0:
        db.execute("UPDATE users SET last_mine_at = ? WHERE user_id = ?", (now, uid))
        return get_user_dict(uid)

    is_turbo = now < turbo_until
    cur_heat, heat_mult = compute_heat_state(
        float((row[3] if row else 0.0) or 0.0),
        float((row[4] if row else now) or now),
        now,
    )
    next_heat = cur_heat + available_taps * (HEAT_PER_TAP * (1.2 if is_turbo else 1.0))
    penalty_energy = 0.0
    if next_heat >= 100.0:
        next_heat = 25.0
        penalty_energy = HEAT_OVERHEAT_PENALTY_ENERGY

    mult = (TURBO_MULT if is_turbo else 1.0) * heat_mult
    earned = available_taps * float(user["tap_power"]) * mult
    new_energy = max(0.0, float(user["energy"]) - available_taps - penalty_energy)
    new_balance = round(float(user["balance"]) + earned, 10)
    new_total_taps = int(user["total_taps"]) + available_taps

    p_stats = user.get("period_stats") or {}
    db.execute(
        """UPDATE users
           SET balance = ?, energy = ?, total_taps = ?,
               daily_taps = ?, weekly_taps = ?, monthly_taps = ?,
               heat = ?, last_heat_ts = ?, last_mine_at = ?, last_update = ?
           WHERE user_id = ?""",
        (
            new_balance,
            new_energy,
            new_total_taps,
            int(p_stats.get("daily_taps", 0)) + available_taps,
            int(p_stats.get("weekly_taps", 0)) + available_taps,
            int(p_stats.get("monthly_taps", 0)) + available_taps,
            round(next_heat, 2),
            now,
            now,
            now,
            uid,
        ),
    )
    apply_boss_damage(uid, available_taps, is_turbo=is_turbo, now_ts=now)
    return get_user_dict(uid)


@app.post("/api/cool-core")
def api_cool_core(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    now = time.time()
    if float(user.get("energy", 0)) < HEAT_COOL_COST_ENERGY:
        raise HTTPException(status_code=400, detail=f"Нужно минимум {int(HEAT_COOL_COST_ENERGY)} энергии")
    new_e = max(0.0, round(float(user["energy"]) - HEAT_COOL_COST_ENERGY, 2))
    db.execute("UPDATE users SET energy = ?, heat = 10.0, last_heat_ts = ? WHERE user_id = ?", (new_e, now, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/claim-boss-reward")
def api_claim_boss_reward(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    boss = ensure_active_boss(time.time())
    raid_id = int(boss[0])
    if str(boss[7]) != "defeated":
        raise HTTPException(status_code=400, detail="Босс ещё не повержен")
    contrib = db.fetchone("SELECT damage, claimed FROM boss_contributions WHERE raid_id = ? AND user_id = ?", (raid_id, uid))
    if not contrib or float(contrib[0] or 0.0) < float(boss[6]):
        raise HTTPException(status_code=400, detail=f"Нужно минимум {int(boss[6])} урона")
    if int(contrib[1] or 0) == 1:
        raise HTTPException(status_code=400, detail="Награда уже получена")
    reward = float(boss[5] or 0.0)
    db.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (reward, uid))
    db.execute("UPDATE boss_contributions SET claimed = 1 WHERE raid_id = ? AND user_id = ?", (raid_id, uid))
    ensure_active_boss(time.time())
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/gram/action")
async def api_gram_action(payload: GramActionPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    act = (payload.action or "").strip().lower()
    amt = float(payload.amount or 0.0)
    if amt <= 0:
        raise HTTPException(status_code=400, detail="Сумма GRAM должна быть больше нуля")

    if act == "deposit":
        tx_note = (payload.tx_hash or payload.address or "").strip()
        dep_id = db.insert_gram_deposit(uid, amt, tx_note, time.time())
        if ADMIN_ID:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="✅ Зачислить", callback_data=f"gd_ok:{dep_id}"),
                    InlineKeyboardButton(text="❌ Отклонить", callback_data=f"gd_no:{dep_id}"),
                ]]
            )
            try:
                await bot.send_message(
                    ADMIN_ID,
                    f"📥 <b>Заявка на депозит GRAM #{dep_id}</b>\n"
                    f"Игрок: <code>{uid}</code> (@{uname or '—'})\n"
                    f"Сумма: <b>{amt:.8f} GRAM</b>\n"
                    f"Хэш/комментарий: <code>{tx_note or 'не указан'}</code>",
                    reply_markup=kb,
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return {
            "ok": True,
            "deposit_id": dep_id,
            "message": f"Заявка на депозит #{dep_id} ({amt:.6f} GRAM) отправлена на проверку администратору",
            "user": get_user_dict(uid),
        }

    if act == "withdraw":
        return await api_withdraw(WithdrawPayload(init_data=payload.init_data, amount_gram=amt, destination=payload.address))

    raise HTTPException(status_code=400, detail="Неизвестное действие GRAM")


@app.post("/api/claim-event")
def api_claim_event(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    surge = get_surge_state(time.time())
    if not surge["active"]:
        raise HTTPException(status_code=400, detail="Сейчас нет активного выброса потока")
    row = db.fetchone("SELECT balance, last_surge_claimed FROM users WHERE user_id = ?", (uid,))
    if str(row[1] or "") == surge["cycle_id"]:
        raise HTTPException(status_code=400, detail="Вы уже забрали бонус с этого выброса")
    reward = float(SURGE_REWARD_GRAM)
    db.execute("UPDATE users SET balance = ?, last_surge_claimed = ? WHERE user_id = ?", (round(float(row[0] or 0.0) + reward, 10), surge["cycle_id"], uid))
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
    chosen = random.choices(pool, weights=[int(p["weight"]) for p in pool], k=1)[0]
    new_bal = round(bal - cost, 10)
    new_power = float(user["tap_power"])
    new_auto = float(user["auto_per_sec"])
    new_energy = float(user["energy"])
    if chosen["type"] == "gram":
        new_bal = round(new_bal + float(chosen["value"]), 10)
    elif chosen["type"] == "energy_full":
        new_energy = float(user["max_energy"])
    elif chosen["type"] == "power_boost":
        new_power = round(new_power + float(chosen["value"]), 10)
    elif chosen["type"] == "auto_boost":
        new_auto = round(new_auto + float(chosen["value"]), 10)
    p_stats = user.get("period_stats") or {}
    db.execute(
        """UPDATE users
           SET balance = ?, tap_power = ?, auto_per_sec = ?, energy = ?,
               daily_gram_spent = ?, weekly_gram_spent = ?, monthly_gram_spent = ?
           WHERE user_id = ?""",
        (
            new_bal,
            new_power,
            new_auto,
            new_energy,
            round(float(p_stats.get("daily_gram_spent", 0.0)) + cost, 10),
            round(float(p_stats.get("weekly_gram_spent", 0.0)) + cost, 10),
            round(float(p_stats.get("monthly_gram_spent", 0.0)) + cost, 10),
            uid,
        ),
    )
    return {"ok": True, "drop_label": chosen["label"], "user": get_user_dict(uid)}


@app.post("/api/claim-streak")
def api_claim_streak(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    d_key, _, _ = get_period_keys(time.time())
    row = db.fetchone("SELECT balance, streak_days, streak_reward_day FROM users WHERE user_id = ?", (uid,))
    if str(row[2] or "") == d_key:
        raise HTTPException(status_code=400, detail="Бонус за стрик сегодня уже получен")
    reward = calc_streak_bonus(int(row[1] or 1))
    db.execute("UPDATE users SET balance = ?, streak_reward_day = ? WHERE user_id = ?", (round(float(row[0] or 0.0) + reward, 10), d_key, uid))
    return {"ok": True, "reward": reward, "user": get_user_dict(uid)}


@app.post("/api/claim-vault")
def api_claim_vault(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    row = db.fetchone("SELECT balance, offline_vault FROM users WHERE user_id = ?", (uid,))
    vault_val = round(float(row[1] or 0.0), 10)
    if vault_val <= 0:
        raise HTTPException(status_code=400, detail="Офлайн-сейф пока пуст")
    db.execute("UPDATE users SET balance = ?, offline_vault = 0.0 WHERE user_id = ?", (round(float(row[0] or 0.0) + vault_val, 10), uid))
    return {"ok": True, "claimed_gram": vault_val, "user": get_user_dict(uid)}


@app.post("/api/boost/refill")
def api_boost_refill(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    now = time.time()
    row = db.fetchone("SELECT max_energy, last_refill_at FROM users WHERE user_id = ?", (uid,))
    if now - float(row[1] or 0.0) < REFILL_COOLDOWN_SEC:
        raise HTTPException(status_code=400, detail=f"Подождите ещё {int(REFILL_COOLDOWN_SEC - (now - float(row[1] or 0.0)))} сек.")
    db.execute("UPDATE users SET energy = ?, last_refill_at = ? WHERE user_id = ?", (float(row[0] or MAX_ENERGY_BASE), now, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/boost/turbo")
def api_boost_turbo(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)
    now = time.time()
    row = db.fetchone("SELECT last_turbo_at FROM users WHERE user_id = ?", (uid,))
    if now - float(row[0] or 0.0) < TURBO_COOLDOWN_SEC:
        raise HTTPException(status_code=400, detail=f"Турбо будет доступно через {int(TURBO_COOLDOWN_SEC - (now - float(row[0] or 0.0)))} сек.")
    db.execute("UPDATE users SET last_turbo_at = ?, turbo_until = ? WHERE user_id = ?", (now, now + TURBO_DURATION_SEC, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/buy-gram-upgrade")
def api_buy_gram_upgrade(payload: GramUpgradePayload):
    up = {**CLICK_UPGRADES, **GRAM_MINERS}.get(payload.upgrade_id)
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
    levels[up["id"]] = cur_lvl + 1
    new_max_e = int(user["max_energy"]) + int(up["add_energy"])
    p_stats = user.get("period_stats") or {}
    db.execute(
        """UPDATE users
           SET balance = ?, tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?,
               levels_json = ?, daily_gram_spent = ?, weekly_gram_spent = ?, monthly_gram_spent = ?
           WHERE user_id = ?""",
        (
            round(float(user["balance"]) - cost, 10),
            round(float(user["tap_power"]) + float(up["add_power"]), 10),
            round(float(user["auto_per_sec"]) + float(up["add_auto"]), 10),
            new_max_e,
            float(new_max_e),
            json.dumps(levels),
            round(float(p_stats.get("daily_gram_spent", 0.0)) + cost, 10),
            round(float(p_stats.get("weekly_gram_spent", 0.0)) + cost, 10),
            round(float(p_stats.get("monthly_gram_spent", 0.0)) + cost, 10),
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
    row = _refresh_period_and_streak(db.fetchone("SELECT * FROM users WHERE user_id = ?", (uid,)), time.time())
    claimed_raw = json.loads(row[13] or "{}")
    claimed_map = claimed_raw if isinstance(claimed_raw, dict) else {"daily": [], "weekly": [], "monthly": []}
    period = quest["period"]
    if quest["id"] in set(claimed_map.get(period, [])):
        raise HTTPException(status_code=400, detail="Награда уже получена")
    if _quest_metric_value(quest, row) < float(quest["target"]):
        raise HTTPException(status_code=400, detail="Условия задания ещё не выполнены")
    reward = float(quest["reward"])
    claimed_map.setdefault(period, []).append(quest["id"])
    db.execute("UPDATE users SET balance = ?, claimed_quests_json = ? WHERE user_id = ?", (round(float(row[2]) + reward, 10), json.dumps(claimed_map), uid))
    return {"ok": True, "reward": reward, "user": get_user_dict(uid)}


@app.post("/api/groups/create")
def api_groups_create(payload: CreateGroupPayload):
    name = (payload.name or "").strip()
    if len(name) < 2 or len(name) > 40:
        raise HTTPException(status_code=400, detail="Название от 2 до 40 символов")
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    if user.get("group"):
        raise HTTPException(status_code=400, detail="Вы уже состоите в группе")
    gid = db.insert_group(name, uid, time.time())
    db.execute("UPDATE users SET group_id = ? WHERE user_id = ?", (gid, uid))
    return {"ok": True, "group_id": gid, "user": get_user_dict(uid)}


@app.post("/api/groups/join")
def api_groups_join(payload: JoinGroupPayload):
    gid = int(payload.group_id)
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)
    if user.get("group"):
        raise HTTPException(status_code=400, detail="Вы уже состоите в группе")
    if not db.fetchone("SELECT id FROM groups WHERE id = ?", (gid,)):
        raise HTTPException(status_code=404, detail="Группа не найдена")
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
    if str(row[1] or "") == cur_w_key:
        raise HTTPException(status_code=400, detail="Награда уже получена")
    if not (grp.get("group_quest") or {}).get("completed"):
        raise HTTPException(status_code=400, detail="Цель группы ещё не достигнута")
    db.execute("UPDATE users SET balance = ?, group_quest_claimed_week = ? WHERE user_id = ?", (round(float(row[0] or 0.0) + GROUP_QUEST_REWARD_GRAM, 10), cur_w_key, uid))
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
        raise HTTPException(status_code=400, detail="Нельзя отправить самому себе")
    sender = sync_user(uid, uname)
    s_group = sender.get("group")
    if not s_group:
        raise HTTPException(status_code=400, detail="Вы не состоите в группе")
    gid = int(s_group["id"])
    rec_row = db.fetchone("SELECT group_id, balance FROM users WHERE user_id = ?", (rec_id,))
    if not rec_row or rec_row[0] is None or int(rec_row[0]) != gid:
        raise HTTPException(status_code=400, detail="Получатель не в вашей группе")
    fee = round(amt * GROUP_TRANSFER_FEE_RATE, 10)
    total_debit = round(amt + fee, 10)
    if float(sender["balance"]) < total_debit:
        raise HTTPException(status_code=400, detail=f"Нужно {total_debit:.8f} GRAM (с комиссией 5%)")
    now = time.time()
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (round(float(sender["balance"]) - total_debit, 10), uid))
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (round(float(rec_row[1] or 0.0) + amt, 10), rec_id))
    db.execute(
        "INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at) VALUES (?, ?, ?, 'gram', 'GRAM', ?, ?)",
        (gid, uid, rec_id, amt, now),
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
        raise HTTPException(status_code=400, detail="Нельзя передать самому себе")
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
        raise HTTPException(status_code=400, detail="Получатель не в вашей группе")

    s_upgrades = dict(sender["upgrades"] or {})
    s_levels = dict(sender["levels"] or {})
    if meta["source"] == "usdt":
        if int(s_upgrades.get(srv_id, 0)) < 1:
            raise HTTPException(status_code=400, detail="Нет сервера для передачи")
        s_upgrades[srv_id] = int(s_upgrades[srv_id]) - 1
    else:
        if int(s_levels.get(srv_id, 0)) < 1:
            raise HTTPException(status_code=400, detail="Нет сервера для передачи")
        s_levels[srv_id] = int(s_levels[srv_id]) - 1

    add_p, add_a, add_e = float(meta["add_power"]), float(meta["add_auto"]), int(meta["add_energy"])
    r_upgrades = json.loads(rec_row[5] or "{}")
    r_levels = json.loads(rec_row[6] or "{}")
    if meta["source"] == "usdt":
        r_upgrades[srv_id] = int(r_upgrades.get(srv_id, 0)) + 1
    else:
        r_levels[srv_id] = int(r_levels.get(srv_id, 0)) + 1

    db.execute(
        "UPDATE users SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, upgrades_json = ?, levels_json = ? WHERE user_id = ?",
        (
            max(BASE_TAP_POWER, round(float(sender["tap_power"]) - add_p, 10)),
            max(BASE_AUTO_PER_SEC, round(float(sender["auto_per_sec"]) - add_a, 10)),
            max(MAX_ENERGY_BASE, int(sender["max_energy"]) - add_e),
            float(sender["energy"]),
            json.dumps(s_upgrades),
            json.dumps(s_levels),
            uid,
        ),
    )
    db.execute(
        "UPDATE users SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, upgrades_json = ?, levels_json = ? WHERE user_id = ?",
        (
            round(float(rec_row[1] or BASE_TAP_POWER) + add_p, 10),
            round(float(rec_row[2] or BASE_AUTO_PER_SEC) + add_a, 10),
            int(rec_row[3] or MAX_ENERGY_BASE) + add_e,
            float(rec_row[4] or MAX_ENERGY_BASE) + add_e,
            json.dumps(r_upgrades),
            json.dumps(r_levels),
            rec_id,
        ),
    )
    db.execute(
        "INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at) VALUES (?, ?, ?, 'server', ?, 1.0, ?)",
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
    if not user["withdraw_unlocked"]:
        raise HTTPException(status_code=400, detail=f"Сначала внесите взнос {WITHDRAW_ENTRY_USDT:.2f} USDT")
    if refs < REQUIRED_REFERRALS:
        raise HTTPException(status_code=400, detail=f"Нужно минимум {REQUIRED_REFERRALS} друзей")
    if amount < MIN_WITHDRAW_GRAM:
        raise HTTPException(status_code=400, detail=f"Минимум для вывода — {MIN_WITHDRAW_GRAM} GRAM")
    if bal < amount:
        raise HTTPException(status_code=400, detail="Недостаточно GRAM")
    if len(dest) < 3:
        raise HTTPException(status_code=400, detail="Укажите корректные реквизиты")
    db.execute(
        "UPDATE users SET balance = ?, gram_withdrawn = ROUND(COALESCE(gram_withdrawn, 0) + ?, 10), gram_withdraw_address = ? WHERE user_id = ?",
        (round(bal - amount, 10), amount, dest, uid),
    )
    wid = db.insert_withdrawal(uid, amount, dest, time.time())
    if ADMIN_ID:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(text="✅ Одобрить", callback_data=f"wd_ok:{wid}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"wd_no:{wid}"),
            ]]
        )
        try:
            await bot.send_message(
                ADMIN_ID,
                f"📤 <b>Заявка на вывод #{wid}</b>\nИгрок: <code>{uid}</code> (@{uname or '—'})\nСумма: <b>{amount:.8f} GRAM</b>\nРеквизиты: <code>{dest}</code>",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception:
            pass
    return {"ok": True, "withdrawal_id": wid, "user": get_user_dict(uid)}


@app.post("/api/create-gram-deposit-invoice")
async def api_create_gram_deposit_invoice(payload: CreateGramDepositInvoicePayload):
    amt_gram = float(payload.amount_gram or 0.0)
    if amt_gram <= 0:
        raise HTTPException(status_code=400, detail="Сумма GRAM должна быть больше нуля")
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    rate = get_effective_gram_to_usdt_rate()
    pay_amount = round(amt_gram * rate, 6)
    amount_str = _fmt_crypto_amount(pay_amount)

    inv = await cryptopay_request(
        "createInvoice",
        {
            "asset": GRAM_PAY_ASSET,
            "amount": amount_str,
            "description": f"Gram Miner: депозит {amt_gram:.8f} GRAM ({amount_str} {GRAM_PAY_ASSET})",
            "payload": json.dumps({
                "user_id": uid,
                "kind": "gram_deposit",
                "item_id": "gram_deposit",
                "amount_gram": amt_gram,
                "pay_amount": pay_amount,
                "pay_asset": GRAM_PAY_ASSET,
            }),
        },
    )
    invoice_id = str(inv["invoice_id"])
    db.upsert_invoice(
        invoice_id=invoice_id,
        user_id=uid,
        kind="gram_deposit",
        item_id="gram_deposit",
        label=f"Депозит {amt_gram:.6f} GRAM ({amount_str} {GRAM_PAY_ASSET})",
        amount_usdt=pay_amount if GRAM_PAY_ASSET == "USDT" else amt_gram,
        status=inv.get("status", "active"),
        created_at=time.time(),
    )
    return {
        "invoice_id": invoice_id,
        "amount_gram": amt_gram,
        "pay_amount": pay_amount,
        "asset": GRAM_PAY_ASSET,
        "rate": rate,
        "rates": dict(_live_rates_cache),
        "bot_invoice_url": inv.get("bot_invoice_url"),
        "pay_url": inv.get("pay_url"),
        "status": inv.get("status"),
    }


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
    db.upsert_invoice(invoice_id, uid, "server_upgrade", up["id"], f"Сервер: {up['title']}", amount, inv.get("status", "active"), time.time())
    return {"invoice_id": invoice_id, "amount_usdt": amount, "bot_invoice_url": inv.get("bot_invoice_url"), "pay_url": inv.get("pay_url"), "status": inv.get("status")}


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
    db.upsert_invoice(invoice_id, uid, "withdraw_unlock", "unlock_1usdt", "Взнос на вывод (1 USDT)", WITHDRAW_ENTRY_USDT, inv.get("status", "active"), time.time())
    return {"invoice_id": invoice_id, "amount_usdt": WITHDRAW_ENTRY_USDT, "bot_invoice_url": inv.get("bot_invoice_url"), "pay_url": inv.get("pay_url"), "status": inv.get("status")}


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
    item = items[0]
    status = item.get("status")
    payload_data = None
    if item.get("payload"):
        try:
            payload_data = json.loads(item["payload"])
        except Exception:
            payload_data = None
    if status == "paid":
        apply_paid_invoice(str(payload.invoice_id), payload_data=payload_data)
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
        parsed_meta = None
        if inv_payload.get("payload"):
            try:
                parsed_meta = json.loads(inv_payload["payload"])
            except Exception:
                parsed_meta = None
        if inv_id is not None:
            apply_paid_invoice(str(inv_id), payload_data=parsed_meta)
    return {"ok": True}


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
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="💎 Открыть Gram Miner", web_app=WebAppInfo(url=app_url))]],
        resize_keyboard=True,
    )
    await message.answer(
        f"Добро пожаловать в <b>Gram Miner</b>!\n"
        f"• Клик: <b>+{BASE_TAP_POWER:.8f} GRAM</b>\n"
        f"• Автомайнинг: <b>+{BASE_AUTO_PER_SEC:.8f} GRAM/сек</b>\n"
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
    agg = db.fetchone("SELECT COUNT(*), COALESCE(SUM(balance), 0.0), COALESCE(SUM(total_taps), 0) FROM users") or (0, 0.0, 0)
    grp_cnt = (db.fetchone("SELECT COUNT(*) FROM groups") or (0,))[0]
    await message.answer(
        f"📊 <b>Статистика проекта</b>\n• Игроков: <b>{int(agg[0])}</b>\n• Групп: <b>{int(grp_cnt)}</b>\n• Балансов: <b>{float(agg[1]):.8f} GRAM</b>\n• Кликов: <b>{int(agg[2])}</b>",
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
    r = db.fetchone(
        "SELECT user_id, username, balance, total_taps, referrals_count, withdraw_unlocked, group_id FROM users WHERE user_id = ?",
        (int(parts[1].strip()),),
    )
    if not r:
        await message.answer("Игрок не найден.")
        return
    await message.answer(
        f"👤 <b>Игрок #{r[0]}</b> (@{r[1] or '—'})\n• Баланс: <b>{float(r[2] or 0.0):.8f} GRAM</b>\n• Кликов: <b>{int(r[3] or 0)}</b> • Друзей: <b>{int(r[4] or 0)}</b>\n• Взнос 1 USDT: <b>{'да' if int(r[5] or 0) else 'нет'}</b> • Группа: <b>{r[6] or '—'}</b>",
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
    delta = float(parts[2].replace(",", "."))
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
    val = max(0.0, round(float(parts[2].replace(",", ".")), 10))
    if not db.fetchone("SELECT balance FROM users WHERE user_id = ?", (target_id,)):
        await message.answer("Игрок не найден.")
        return
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (val, target_id))
    await message.answer(f"✅ Установлен баланс #{target_id}: <b>{val:.8f} GRAM</b>", parse_mode="HTML")


@dp.message(Command("withdraws"))
async def cmd_withdraws(message: Message):
    if not _is_admin(message.from_user.id):
        return
    rows = db.fetchall("SELECT id, user_id, amount_gram, destination, status FROM withdrawals ORDER BY id DESC LIMIT 10")
    if not rows:
        await message.answer("Заявок на вывод пока нет.")
        return
    lines = [f"#{r[0]} • ID <code>{r[1]}</code> • <b>{float(r[2]):.4f} GRAM</b> • {r[4]} • <code>{r[3]}</code>" for r in rows]
    await message.answer("📋 <b>Последние заявки:</b>\n" + "\n".join(lines), parse_mode="HTML")


@dp.callback_query(F.data.startswith("gd_ok:") | F.data.startswith("gd_no:"))
async def cb_gram_deposit_decision(call: CallbackQuery):
    if ADMIN_ID and call.from_user.id != ADMIN_ID:
        await call.answer("Нет прав администратора", show_alert=True)
        return
    action, dep_str = call.data.split(":", 1)
    dep_id = int(dep_str)
    ok, msg = await process_deposit_decision(dep_id, approve=(action == "gd_ok"))
    if not ok:
        await call.answer(msg, show_alert=True)
        return
    mark = "\n\n✅ <b>ЗАЧИСЛЕНО</b>" if action == "gd_ok" else "\n\n❌ <b>ОТКЛОНЕНО</b>"
    await call.message.edit_text((call.message.text or "") + mark, parse_mode="HTML")
    await call.answer(msg)


@dp.callback_query(F.data.startswith("wd_ok:") | F.data.startswith("wd_no:"))
async def cb_withdraw_decision(call: CallbackQuery):
    if ADMIN_ID and call.from_user.id != ADMIN_ID:
        await call.answer("Нет прав администратора", show_alert=True)
        return
    action, wid_str = call.data.split(":", 1)
    wid = int(wid_str)
    ok, msg = await process_withdrawal_decision(wid, approve=(action == "wd_ok"))
    if not ok:
        await call.answer(msg, show_alert=True)
        if action == "wd_ok":
            await call.message.reply(
                f"⚠️ <b>Не удалось одобрить заявку #{wid}:</b>\n<code>{msg}</code>\n"
                f"Заявка оставлена в статусе <b>pending</b>.",
                parse_mode="HTML",
            )
        return
    mark = "\n\n✅ <b>ОДОБРЕНО</b>" if action == "wd_ok" else "\n\n❌ <b>ОТКЛОНЕНО</b>"
    await call.message.edit_text((call.message.text or "") + mark, parse_mode="HTML")
    await call.answer(msg)
