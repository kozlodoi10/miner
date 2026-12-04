import asyncio
import hashlib
import hmac
import json
import os
import random
import sqlite3
import tempfile
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import httpx
import uvicorn
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
CRYPTO_PAY_API_URL = os.getenv("CRYPTO_PAY_API_URL", "https://pay.crypt.bot/api").rstrip("/")
WEBAPP_URL = os.getenv("WEBAPP_URL", "").rstrip("/")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_PG = bool(DATABASE_URL and psycopg is not None)
SQLITE_PATH = os.getenv("SQLITE_PATH", "data/gram_miner.db")

ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
BACKUP_CHAT_ID = int(os.getenv("BACKUP_CHAT_ID", "0") or 0)
BACKUP_INTERVAL_SEC = int(os.getenv("BACKUP_INTERVAL_SEC", "1800") or 1800)

GRAM_PAY_ASSET = os.getenv("GRAM_PAY_ASSET", "USDT").strip() or "USDT"
GRAM_RATE_MODE = os.getenv("GRAM_RATE_MODE", "pegged_usdt").strip()
GRAM_TO_PAY_ASSET_RATE = float(os.getenv("GRAM_TO_PAY_ASSET_RATE", "1.0") or 1.0)
RATES_REFRESH_SEC = 120

MAX_ENERGY_BASE = 1000
BASE_TAP_POWER = 0.00000005
BASE_AUTO_PER_SEC = 0.00000001
OFFLINE_CAP_SEC = 6 * 3600

REQUIRED_REFERRALS = 15
REF_START_BONUS_GRAM = 0.00002
MIN_WITHDRAW_GRAM = 0.01
WITHDRAW_ENTRY_USDT = 1.5

REFILL_COOLDOWN_SEC = 300
TURBO_COOLDOWN_SEC = 600
TURBO_DURATION_SEC = 20
TURBO_MULT = 3.0

SURGE_PERIOD_SEC = 180
SURGE_WINDOW_SEC = 25
SURGE_REWARD_GRAM = 0.00005

HEAT_PER_TAP = 0.35
HEAT_DECAY_PER_SEC = 1.2
HEAT_COOL_ENERGY_COST = 150

HAPPY_HOUR_WINDOW_SEC = 900

PRESTIGE_STEP_MULT = 0.15
PRESTIGE_MIN_TAPS = 10000
PRESTIGE_MIN_BALANCE = 0.005

ACTIVITY_WHEEL_COOLDOWN_SEC = 3600
ACTIVITY_WHEEL_MIN_DAILY_TAPS = 50

BOSS_NAMES = [
    "Страж Узла",
    "Реакторный Голем",
    "Хранитель Блока",
    "Титан Хешрейта",
    "Архитектор Ядра",
]
BOSS_BASE_HP = 5000
BOSS_HP_STEP = 2500
BOSS_BASE_REWARD_GRAM = 0.0008
BOSS_REWARD_STEP = 0.0003
BOSS_MIN_CONTRIB = 25

STREAK_7_REWARDS = [
    {"day": 1, "gram": 0.000015, "energy_full": False, "tag": "Старт"},
    {"day": 2, "gram": 0.000025, "energy_full": False, "tag": "+66%"},
    {"day": 3, "gram": 0.000040, "energy_full": True, "tag": "100% NRG"},
    {"day": 4, "gram": 0.000060, "energy_full": False, "tag": "Буст x1.5"},
    {"day": 5, "gram": 0.000090, "energy_full": False, "tag": "Энергия"},
    {"day": 6, "gram": 0.000140, "energy_full": False, "tag": "Бонус"},
    {"day": 7, "gram": 0.000250, "energy_full": True, "tag": "Финал x2"},
]

REFERRAL_MILESTONES = [
    {"id": "ref_3", "title": "Разгон команды", "target": 3, "reward_gram": 0.00010, "add_auto": 0.00000001, "label": "+0.00010 GRAM и +0.00000001/с"},
    {"id": "ref_7", "title": "Сетевой оператор", "target": 7, "reward_gram": 0.00030, "add_auto": 0.00000002, "label": "+0.00030 GRAM и +0.00000002/с"},
    {"id": "ref_15", "title": "Архитектор вывода", "target": 15, "reward_gram": 0.00080, "add_auto": 0.00000005, "label": "+0.00080 GRAM и +0.00000005/с"},
]

MINER_RANKS = [
    {"min_taps": 0, "code": "trainee", "title": "Стажёр", "badge": "Стажёр"},
    {"min_taps": 1500, "code": "operator", "title": "Оператор", "badge": "Оператор"},
    {"min_taps": 8000, "code": "engineer", "title": "Инженер", "badge": "Инженер"},
    {"min_taps": 25000, "code": "architect", "title": "Архитектор", "badge": "Архитектор"},
]

GROUP_QUEST_TARGET_TAPS = 10000
GROUP_QUEST_REWARD_GRAM = 0.0005
GROUP_TRANSFER_FEE_RATE = 0.05
GROUP_SPARK_COOLDOWN_SEC = 1800
GROUP_SPARK_ENERGY = 250

_live_rates_cache: Dict[str, Any] = {
    "usdt_usd": 0.9988,
    "gram_usdt": GRAM_TO_PAY_ASSET_RATE,
    "updated_at": 0.0,
}
_last_backup_ts = 0.0
_last_backup_file_id = ""


def _fmt_crypto_amount(val: float) -> str:
    s = f"{float(val):.6f}".rstrip("0").rstrip(".")
    return s if s else "0.01"


async def refresh_market_rates_once() -> None:
    now = time.time()
    if now - float(_live_rates_cache.get("updated_at") or 0.0) < RATES_REFRESH_SEC:
        return
    usdt_usd = float(_live_rates_cache.get("usdt_usd") or 0.9988)
    gram_usdt = float(_live_rates_cache.get("gram_usdt") or GRAM_TO_PAY_ASSET_RATE or 1.0)
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": "tether", "vs_currencies": "usd"},
            )
            if r.status_code == 200:
                j = r.json()
                v = float(((j or {}).get("tether") or {}).get("usd") or 0.0)
                if 0.8 <= v <= 1.2:
                    usdt_usd = round(v, 6)
    except Exception:
        pass
    if GRAM_RATE_MODE == "pegged_usdt":
        gram_usdt = round(GRAM_TO_PAY_ASSET_RATE, 6)
    _live_rates_cache["usdt_usd"] = usdt_usd
    _live_rates_cache["gram_usdt"] = gram_usdt
    _live_rates_cache["updated_at"] = now


def get_effective_gram_to_usdt_rate() -> float:
    return max(0.000001, float(_live_rates_cache.get("gram_usdt") or GRAM_TO_PAY_ASSET_RATE or 1.0))


def get_prestige_multiplier(level: int) -> float:
    return round(1.0 + max(0, int(level or 0)) * PRESTIGE_STEP_MULT, 4)


def get_miner_rank(total_taps: int) -> Dict[str, Any]:
    t = max(0, int(total_taps or 0))
    cur = MINER_RANKS[0]
    for rk in MINER_RANKS:
        if t >= int(rk["min_taps"]):
            cur = rk
    return dict(cur)


def get_streak_7_entry(streak_days: int) -> Dict[str, Any]:
    day_slot = ((max(1, int(streak_days or 1)) - 1) % 7) + 1
    for item in STREAK_7_REWARDS:
        if int(item["day"]) == day_slot:
            return dict(item)
    return dict(STREAK_7_REWARDS[0])


def get_happy_hour_state(now_ts: Optional[float] = None) -> Dict[str, Any]:
    now = float(now_ts if now_ts is not None else time.time())
    two_hour_sec = 7200.0
    pos_in_2h = now % two_hour_sec
    if pos_in_2h < HAPPY_HOUR_WINDOW_SEC:
        return {
            "active": True,
            "seconds_left": int(HAPPY_HOUR_WINDOW_SEC - pos_in_2h),
            "next_in_sec": 0,
            "boss_mult": 1.5,
            "heat_mult": 0.7,
        }
    next_in = int(two_hour_sec - pos_in_2h)
    return {
        "active": False,
        "seconds_left": 0,
        "next_in_sec": next_in,
        "boss_mult": 1.0,
        "heat_mult": 1.0,
    }


CLICK_UPGRADES: Dict[str, Dict[str, Any]] = {
    "drill_mk1": {
        "id": "drill_mk1",
        "title": "Ударный бур",
        "base_cost": 0.00004,
        "growth": 1.42,
        "add_power": 0.00000005,
        "add_auto": 0.0,
        "add_energy": 0,
    },
    "overdrive_tap": {
        "id": "overdrive_tap",
        "title": "Микро-импульс",
        "base_cost": 0.00014,
        "growth": 1.48,
        "add_power": 0.00000015,
        "add_auto": 0.0,
        "add_energy": 0,
    },
    "battery_cell": {
        "id": "battery_cell",
        "title": "Батарея ядра",
        "base_cost": 0.00009,
        "growth": 1.40,
        "add_power": 0.0,
        "add_auto": 0.0,
        "add_energy": 200,
    },
}

GRAM_MINERS: Dict[str, Dict[str, Any]] = {
    "mini_rig": {
        "id": "mini_rig",
        "title": "Автомайнер S1",
        "base_cost": 0.00006,
        "growth": 1.44,
        "add_power": 0.0,
        "add_auto": 0.00000001,
        "add_energy": 0,
    },
    "server_rack": {
        "id": "server_rack",
        "title": "Серверная стойка",
        "base_cost": 0.00025,
        "growth": 1.50,
        "add_power": 0.0,
        "add_auto": 0.00000005,
        "add_energy": 150,
    },
}

USDT_SERVERS: Dict[str, Dict[str, Any]] = {
    "gpu_node": {
        "id": "gpu_node",
        "title": "GPU Node",
        "price_usdt": 1.0,
        "add_power": 0.00000020,
        "add_auto": 0.00000008,
        "add_energy": 400,
    },
    "blade_server": {
        "id": "blade_server",
        "title": "Blade Server",
        "price_usdt": 3.5,
        "add_power": 0.00000100,
        "add_auto": 0.00000030,
        "add_energy": 800,
    },
    "datacenter_rack": {
        "id": "datacenter_rack",
        "title": "Datacenter Rack",
        "price_usdt": 10.0,
        "add_power": 0.00000400,
        "add_auto": 0.00000120,
        "add_energy": 2000,
    },
}

CASES: Dict[str, Dict[str, Any]] = {
    "scout_crate": {
        "id": "scout_crate",
        "title": "Кейс Разведчика",
        "desc": "Шанс дропа GRAM, буста клика или полного заряда энергии",
        "cost_gram": 0.00008,
        "pool": [
            {"label": "+0.00006000 GRAM", "type": "gram", "value": 0.00006, "weight": 48},
            {"label": "Крит-дроп +0.00025000 GRAM!", "type": "gram", "value": 0.00025, "weight": 12},
            {"label": "Полный заряд энергии", "type": "energy_full", "value": 1, "weight": 22},
            {"label": "Прошивка +0.00000002 к клику", "type": "power_boost", "value": 0.00000002, "weight": 18},
        ],
    },
    "reactor_crate": {
        "id": "reactor_crate",
        "title": "Кейс Реактора",
        "desc": "Повышенный шанс крупного GRAM и прироста автомайнинга",
        "cost_gram": 0.00035,
        "pool": [
            {"label": "+0.00030000 GRAM", "type": "gram", "value": 0.00030, "weight": 45},
            {"label": "Джекпот +0.00120000 GRAM!", "type": "gram", "value": 0.00120, "weight": 10},
            {"label": "Модуль автомайнинга +0.00000001/с", "type": "auto_boost", "value": 0.00000001, "weight": 20},
            {"label": "Ядро +0.00000006 к клику", "type": "power_boost", "value": 0.00000006, "weight": 25},
        ],
    },
}

TRANSFERABLE_SERVERS: Dict[str, Dict[str, Any]] = {
    "gpu_node": {
        "id": "gpu_node",
        "source": "usdt",
        "title": "GPU Node",
        "add_power": 0.00000020,
        "add_auto": 0.00000008,
        "add_energy": 400,
    },
    "blade_server": {
        "id": "blade_server",
        "source": "usdt",
        "title": "Blade Server",
        "add_power": 0.00000100,
        "add_auto": 0.00000030,
        "add_energy": 800,
    },
    "datacenter_rack": {
        "id": "datacenter_rack",
        "source": "usdt",
        "title": "Datacenter Rack",
        "add_power": 0.00000400,
        "add_auto": 0.00000120,
        "add_energy": 2000,
    },
    "mini_rig": {
        "id": "mini_rig",
        "source": "gram",
        "title": "Автомайнер S1",
        "add_power": 0.0,
        "add_auto": 0.00000001,
        "add_energy": 0,
    },
    "server_rack": {
        "id": "server_rack",
        "source": "gram",
        "title": "Серверная стойка",
        "add_power": 0.0,
        "add_auto": 0.00000005,
        "add_energy": 150,
    },
}

ALL_QUESTS: List[Dict[str, Any]] = [
    {"id": "d_taps_100", "period": "daily", "metric": "taps", "title": "Разминка дня", "desc": "Сделайте 100 кликов сегодня", "target": 100, "reward": 0.00005},
    {"id": "d_taps_500", "period": "daily", "metric": "taps", "title": "Активный сменщик", "desc": "Сделайте 500 кликов сегодня", "target": 500, "reward": 0.00018},
    {"id": "d_spend_100", "period": "daily", "metric": "gram_spent", "title": "Инвестиция дня", "desc": "Потратьте 0.000100 GRAM на апгрейды/кейсы", "target": 0.00010, "reward": 0.00008},
    {"id": "w_taps_2500", "period": "weekly", "metric": "taps", "title": "Недельный спринт", "desc": "Сделайте 2 500 кликов за неделю", "target": 2500, "reward": 0.00060},
    {"id": "w_refs_2", "period": "weekly", "metric": "refs", "title": "Рекрутёр недели", "desc": "Пригласите 2 друзей по реферальной ссылке", "target": 2, "reward": 0.00050},
    {"id": "w_spend_500", "period": "weekly", "metric": "gram_spent", "title": "Магнат недели", "desc": "Потратьте 0.000500 GRAM за неделю", "target": 0.00050, "reward": 0.00040},
    {"id": "m_taps_10000", "period": "monthly", "metric": "taps", "title": "Марафон месяца", "desc": "Сделайте 10 000 кликов за месяц", "target": 10000, "reward": 0.00250},
    {"id": "m_refs_15", "period": "monthly", "metric": "refs", "title": "Лидер сети", "desc": "Пригласите 15 друзей по реферальной ссылке", "target": 15, "reward": 0.00300},
]


def calc_cost(upgrade: Dict[str, Any], level: int) -> float:
    return round(float(upgrade["base_cost"]) * (float(upgrade["growth"]) ** int(level)), 8)


def get_best_roi_upgrade_id(levels: Dict[str, int], gram_costs: Dict[str, float]) -> str:
    best_id = "drill_mk1"
    best_score = -1.0
    for up_id, up in {**CLICK_UPGRADES, **GRAM_MINERS}.items():
        cost = max(1e-9, float(gram_costs.get(up_id) or up["base_cost"]))
        gain_value = float(up["add_power"]) * 2.0 + float(up["add_auto"]) * 60.0 + float(up["add_energy"]) * 0.0000000002
        score = gain_value / cost
        if score > best_score:
            best_score = score
            best_id = up_id
    return best_id


class DB:
    def __init__(self):
        self.use_pg = USE_PG
        if self.use_pg:
            self._init_pg()
        else:
            os.makedirs(os.path.dirname(SQLITE_PATH) or ".", exist_ok=True)
            self._init_sqlite()

    def _pg_conn(self):
        return psycopg.connect(DATABASE_URL, autocommit=True)

    def _sql(self, query: str) -> str:
        return query.replace("?", "%s") if self.use_pg else query

    def execute(self, query: str, params: Tuple[Any, ...] = ()) -> None:
        q = self._sql(query)
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(q, params)
        else:
            with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
                conn.execute(q, params)
                conn.commit()

    def fetchone(self, query: str, params: Tuple[Any, ...] = ()) -> Optional[Tuple[Any, ...]]:
        q = self._sql(query)
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(q, params)
                    return cur.fetchone()
        else:
            with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
                cur = conn.execute(q, params)
                return cur.fetchone()

    def fetchall(self, query: str, params: Tuple[Any, ...] = ()) -> List[Tuple[Any, ...]]:
        q = self._sql(query)
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(q, params)
                    return cur.fetchall()
        else:
            with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
                cur = conn.execute(q, params)
                return cur.fetchall()

    def _init_sqlite(self) -> None:
        with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT DEFAULT '',
                    balance REAL DEFAULT 0.0,
                    energy REAL DEFAULT 1000.0,
                    max_energy INTEGER DEFAULT 1000,
                    tap_power REAL DEFAULT 0.00000005,
                    auto_per_sec REAL DEFAULT 0.00000001,
                    total_taps INTEGER DEFAULT 0,
                    referred_by INTEGER,
                    referrals_count INTEGER DEFAULT 0,
                    withdraw_unlocked INTEGER DEFAULT 0,
                    total_paid_usdt REAL DEFAULT 0.0,
                    levels_json TEXT DEFAULT '{}',
                    upgrades_json TEXT DEFAULT '{}',
                    claimed_quests_json TEXT DEFAULT '{}',
                    claimed_ref_milestones_json TEXT DEFAULT '[]',
                    prestige_level INTEGER DEFAULT 0,
                    last_wheel_at REAL DEFAULT 0.0,
                    last_update REAL DEFAULT 0.0,
                    last_mine_at REAL DEFAULT 0.0,
                    last_refill_at REAL DEFAULT 0.0,
                    last_turbo_at REAL DEFAULT 0.0,
                    turbo_until REAL DEFAULT 0.0,
                    suspicious_hits INTEGER DEFAULT 0,
                    offline_vault REAL DEFAULT 0.0,
                    streak_days INTEGER DEFAULT 1,
                    last_active_day TEXT DEFAULT '',
                    streak_reward_day TEXT DEFAULT '',
                    daily_day_key TEXT DEFAULT '',
                    weekly_day_key TEXT DEFAULT '',
                    monthly_day_key TEXT DEFAULT '',
                    daily_taps INTEGER DEFAULT 0,
                    weekly_taps INTEGER DEFAULT 0,
                    monthly_taps INTEGER DEFAULT 0,
                    daily_gram_spent REAL DEFAULT 0.0,
                    weekly_gram_spent REAL DEFAULT 0.0,
                    monthly_gram_spent REAL DEFAULT 0.0,
                    last_surge_claimed TEXT DEFAULT '',
                    heat REAL DEFAULT 0.0,
                    last_heat_ts REAL DEFAULT 0.0,
                    group_id INTEGER,
                    group_quest_claimed_week TEXT DEFAULT '',
                    last_spark_sent_at REAL DEFAULT 0.0,
                    gram_deposited REAL DEFAULT 0.0,
                    gram_withdrawn REAL DEFAULT 0.0,
                    gram_withdraw_address TEXT DEFAULT ''
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    owner_id INTEGER NOT NULL,
                    created_at REAL DEFAULT 0.0
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS invoices (
                    invoice_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    amount_usdt REAL NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL DEFAULT 0.0
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS withdrawals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    amount_gram REAL NOT NULL,
                    destination TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL DEFAULT 0.0
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS gram_deposits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    amount_gram REAL NOT NULL,
                    tx_hash TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    created_at REAL DEFAULT 0.0
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS boss_raids (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    boss_name TEXT NOT NULL,
                    max_hp INTEGER NOT NULL,
                    current_hp INTEGER NOT NULL,
                    reward_gram REAL NOT NULL,
                    min_contrib INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    started_at REAL DEFAULT 0.0
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS boss_contributions (
                    raid_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    damage INTEGER DEFAULT 0,
                    claimed INTEGER DEFAULT 0,
                    PRIMARY KEY (raid_id, user_id)
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS group_transfers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id INTEGER NOT NULL,
                    sender_id INTEGER NOT NULL,
                    recipient_id INTEGER NOT NULL,
                    transfer_type TEXT NOT NULL,
                    item_code TEXT NOT NULL,
                    amount_value REAL NOT NULL,
                    created_at REAL DEFAULT 0.0
                )"""
            )
            cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
            migrations = [
                ("claimed_ref_milestones_json", "TEXT DEFAULT '[]'"),
                ("prestige_level", "INTEGER DEFAULT 0"),
                ("last_wheel_at", "REAL DEFAULT 0.0"),
                ("last_spark_sent_at", "REAL DEFAULT 0.0"),
                ("gram_deposited", "REAL DEFAULT 0.0"),
                ("gram_withdrawn", "REAL DEFAULT 0.0"),
                ("gram_withdraw_address", "TEXT DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")
            conn.commit()

    def _init_pg(self) -> None:
        with self._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS users (
                        user_id BIGINT PRIMARY KEY,
                        username TEXT DEFAULT '',
                        balance DOUBLE PRECISION DEFAULT 0.0,
                        energy DOUBLE PRECISION DEFAULT 1000.0,
                        max_energy INTEGER DEFAULT 1000,
                        tap_power DOUBLE PRECISION DEFAULT 0.00000005,
                        auto_per_sec DOUBLE PRECISION DEFAULT 0.00000001,
                        total_taps BIGINT DEFAULT 0,
                        referred_by BIGINT,
                        referrals_count INTEGER DEFAULT 0,
                        withdraw_unlocked INTEGER DEFAULT 0,
                        total_paid_usdt DOUBLE PRECISION DEFAULT 0.0,
                        levels_json TEXT DEFAULT '{}',
                        upgrades_json TEXT DEFAULT '{}',
                        claimed_quests_json TEXT DEFAULT '{}',
                        claimed_ref_milestones_json TEXT DEFAULT '[]',
                        prestige_level INTEGER DEFAULT 0,
                        last_wheel_at DOUBLE PRECISION DEFAULT 0.0,
                        last_update DOUBLE PRECISION DEFAULT 0.0,
                        last_mine_at DOUBLE PRECISION DEFAULT 0.0,
                        last_refill_at DOUBLE PRECISION DEFAULT 0.0,
                        last_turbo_at DOUBLE PRECISION DEFAULT 0.0,
                        turbo_until DOUBLE PRECISION DEFAULT 0.0,
                        suspicious_hits INTEGER DEFAULT 0,
                        offline_vault DOUBLE PRECISION DEFAULT 0.0,
                        streak_days INTEGER DEFAULT 1,
                        last_active_day TEXT DEFAULT '',
                        streak_reward_day TEXT DEFAULT '',
                        daily_day_key TEXT DEFAULT '',
                        weekly_day_key TEXT DEFAULT '',
                        monthly_day_key TEXT DEFAULT '',
                        daily_taps BIGINT DEFAULT 0,
                        weekly_taps BIGINT DEFAULT 0,
                        monthly_taps BIGINT DEFAULT 0,
                        daily_gram_spent DOUBLE PRECISION DEFAULT 0.0,
                        weekly_gram_spent DOUBLE PRECISION DEFAULT 0.0,
                        monthly_gram_spent DOUBLE PRECISION DEFAULT 0.0,
                        last_surge_claimed TEXT DEFAULT '',
                        heat DOUBLE PRECISION DEFAULT 0.0,
                        last_heat_ts DOUBLE PRECISION DEFAULT 0.0,
                        group_id BIGINT,
                        group_quest_claimed_week TEXT DEFAULT '',
                        last_spark_sent_at DOUBLE PRECISION DEFAULT 0.0,
                        gram_deposited DOUBLE PRECISION DEFAULT 0.0,
                        gram_withdrawn DOUBLE PRECISION DEFAULT 0.0,
                        gram_withdraw_address TEXT DEFAULT ''
                    )"""
                )
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS groups (
                        id BIGSERIAL PRIMARY KEY,
                        name TEXT NOT NULL,
                        owner_id BIGINT NOT NULL,
                        created_at DOUBLE PRECISION DEFAULT 0.0
                    )"""
                )
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS invoices (
                        invoice_id TEXT PRIMARY KEY,
                        user_id BIGINT NOT NULL,
                        kind TEXT NOT NULL,
                        item_id TEXT NOT NULL,
                        label TEXT NOT NULL,
                        amount_usdt DOUBLE PRECISION NOT NULL,
                        status TEXT NOT NULL,
                        created_at DOUBLE PRECISION DEFAULT 0.0
                    )"""
                )
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS withdrawals (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL,
                        amount_gram DOUBLE PRECISION NOT NULL,
                        destination TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at DOUBLE PRECISION DEFAULT 0.0
                    )"""
                )
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS gram_deposits (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL,
                        amount_gram DOUBLE PRECISION NOT NULL,
                        tx_hash TEXT DEFAULT '',
                        status TEXT NOT NULL,
                        created_at DOUBLE PRECISION DEFAULT 0.0
                    )"""
                )
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS boss_raids (
                        id BIGSERIAL PRIMARY KEY,
                        round_num INTEGER NOT NULL,
                        boss_name TEXT NOT NULL,
                        max_hp INTEGER NOT NULL,
                        current_hp INTEGER NOT NULL,
                        reward_gram DOUBLE PRECISION NOT NULL,
                        min_contrib INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        started_at DOUBLE PRECISION DEFAULT 0.0
                    )"""
                )
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS boss_contributions (
                        raid_id BIGINT NOT NULL,
                        user_id BIGINT NOT NULL,
                        damage INTEGER DEFAULT 0,
                        claimed INTEGER DEFAULT 0,
                        PRIMARY KEY (raid_id, user_id)
                    )"""
                )
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS group_transfers (
                        id BIGSERIAL PRIMARY KEY,
                        group_id BIGINT NOT NULL,
                        sender_id BIGINT NOT NULL,
                        recipient_id BIGINT NOT NULL,
                        transfer_type TEXT NOT NULL,
                        item_code TEXT NOT NULL,
                        amount_value DOUBLE PRECISION NOT NULL,
                        created_at DOUBLE PRECISION DEFAULT 0.0
                    )"""
                )
                pg_migrations = [
                    ("claimed_ref_milestones_json", "TEXT DEFAULT '[]'"),
                    ("prestige_level", "INTEGER DEFAULT 0"),
                    ("last_wheel_at", "DOUBLE PRECISION DEFAULT 0.0"),
                    ("last_spark_sent_at", "DOUBLE PRECISION DEFAULT 0.0"),
                    ("gram_deposited", "DOUBLE PRECISION DEFAULT 0.0"),
                    ("gram_withdrawn", "DOUBLE PRECISION DEFAULT 0.0"),
                    ("gram_withdraw_address", "TEXT DEFAULT ''"),
                ]
                for col_name, col_def in pg_migrations:
                    cur.execute(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {col_name} {col_def}")

    def insert_group(self, name: str, owner_id: int, created_at: float) -> int:
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO groups (name, owner_id, created_at) VALUES (%s, %s, %s) RETURNING id", (name, owner_id, created_at))
                    return int(cur.fetchone()[0])
        with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
            cur = conn.execute("INSERT INTO groups (name, owner_id, created_at) VALUES (?, ?, ?)", (name, owner_id, created_at))
            conn.commit()
            return int(cur.lastrowid)

    def insert_withdrawal(self, user_id: int, amount_gram: float, destination: str, created_at: float) -> int:
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO withdrawals (user_id, amount_gram, destination, status, created_at) VALUES (%s, %s, %s, 'pending', %s) RETURNING id",
                        (user_id, amount_gram, destination, created_at),
                    )
                    return int(cur.fetchone()[0])
        with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
            cur = conn.execute(
                "INSERT INTO withdrawals (user_id, amount_gram, destination, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
                (user_id, amount_gram, destination, created_at),
            )
            conn.commit()
            return int(cur.lastrowid)

    def insert_gram_deposit(self, user_id: int, amount_gram: float, tx_hash: str, created_at: float) -> int:
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO gram_deposits (user_id, amount_gram, tx_hash, status, created_at) VALUES (%s, %s, %s, 'pending', %s) RETURNING id",
                        (user_id, amount_gram, tx_hash, created_at),
                    )
                    return int(cur.fetchone()[0])
        with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
            cur = conn.execute(
                "INSERT INTO gram_deposits (user_id, amount_gram, tx_hash, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
                (user_id, amount_gram, tx_hash, created_at),
            )
            conn.commit()
            return int(cur.lastrowid)

    def insert_boss_raid(self, round_num: int, boss_name: str, max_hp: int, reward_gram: float, min_contrib: int, started_at: float) -> int:
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO boss_raids (round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, started_at) VALUES (%s, %s, %s, %s, %s, %s, 'active', %s) RETURNING id",
                        (round_num, boss_name, max_hp, max_hp, reward_gram, min_contrib, started_at),
                    )
                    return int(cur.fetchone()[0])
        with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
            cur = conn.execute(
                "INSERT INTO boss_raids (round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, started_at) VALUES (?, ?, ?, ?, ?, ?, 'active', ?)",
                (round_num, boss_name, max_hp, max_hp, reward_gram, min_contrib, started_at),
            )
            conn.commit()
            return int(cur.lastrowid)

    def upsert_invoice(self, invoice_id: str, user_id: int, kind: str, item_id: str, label: str, amount_usdt: float, status: str, created_at: float) -> None:
        if self.use_pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """INSERT INTO invoices (invoice_id, user_id, kind, item_id, label, amount_usdt, status, created_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                           ON CONFLICT (invoice_id) DO UPDATE SET status = EXCLUDED.status""",
                        (invoice_id, user_id, kind, item_id, label, amount_usdt, status, created_at),
                    )
            return
        with sqlite3.connect(SQLITE_PATH, timeout=30) as conn:
            conn.execute(
                """INSERT INTO invoices (invoice_id, user_id, kind, item_id, label, amount_usdt, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(invoice_id) DO UPDATE SET status = excluded.status""",
                (invoice_id, user_id, kind, item_id, label, amount_usdt, status, created_at),
            )
            conn.commit()


db = DB()


def _is_admin(uid: int) -> bool:
    return bool(ADMIN_ID and int(uid) == int(ADMIN_ID))


def verify_telegram_webapp_data(init_data: str, bot_token: str) -> Dict[str, Any]:
    if not init_data:
        raise HTTPException(status_code=401, detail="Missing initData")
    parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", "")
    if not received_hash:
        raise HTTPException(status_code=401, detail="Missing hash")
    data_check_string = "\n".join(f"{k}={parsed[k]}" for k in sorted(parsed.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed_hash, received_hash):
        raise HTTPException(status_code=401, detail="Invalid initData signature")
    try:
        auth_date = int(parsed.get("auth_date", "0"))
    except ValueError:
        auth_date = 0
    if auth_date and abs(time.time() - auth_date) > 86400:
        raise HTTPException(status_code=401, detail="initData expired")
    user_raw = parsed.get("user")
    if not user_raw:
        raise HTTPException(status_code=401, detail="Missing user in initData")
    return json.loads(user_raw)


def extract_user_id(user_obj: Dict[str, Any]) -> Tuple[int, str]:
    uid = int(user_obj.get("id") or 0)
    if not uid:
        raise HTTPException(status_code=400, detail="Invalid user id")
    uname = str(user_obj.get("username") or "")
    return uid, uname


def require_admin_user(init_data: str) -> Tuple[int, str]:
    data = verify_telegram_webapp_data(init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    if not _is_admin(uid):
        raise HTTPException(status_code=403, detail="Доступ разрешён только администратору")
    return uid, uname


def get_period_keys(now_ts: float) -> Tuple[str, str, str]:
    t = time.gmtime(now_ts)
    day_key = time.strftime("%Y-%m-%d", t)
    iso_y, iso_w, _ = time.gmtime(now_ts).tm_year, int(time.strftime("%V", t)), 0
    week_key = f"{iso_y}-W{iso_w:02d}"
    month_key = time.strftime("%Y-%m", t)
    return day_key, week_key, month_key


def get_surge_state(now_ts: float) -> Dict[str, Any]:
    now = float(now_ts)
    cycle_num = int(now // SURGE_PERIOD_SEC)
    pos = now % SURGE_PERIOD_SEC
    active = pos < SURGE_WINDOW_SEC
    if active:
        return {
            "active": True,
            "cycle_id": f"surge_{cycle_num}",
            "seconds_left": max(1, int(SURGE_WINDOW_SEC - pos)),
            "next_in_sec": 0,
            "reward_gram": SURGE_REWARD_GRAM,
        }
    return {
        "active": False,
        "cycle_id": f"surge_{cycle_num}",
        "seconds_left": 0,
        "next_in_sec": max(1, int(SURGE_PERIOD_SEC - pos)),
        "reward_gram": SURGE_REWARD_GRAM,
    }


def compute_heat_state(heat_val: float, last_heat_ts: float, now_ts: float) -> Tuple[float, float]:
    h = max(0.0, min(100.0, float(heat_val or 0.0)))
    dt = max(0.0, float(now_ts) - float(last_heat_ts or now_ts))
    h = max(0.0, h - dt * HEAT_DECAY_PER_SEC)
    if h >= 85.0:
        mult = 1.8
    elif h >= 55.0:
        mult = 1.45
    elif h >= 30.0:
        mult = 1.2
    else:
        mult = 1.0
    return round(h, 2), mult


def ensure_active_boss(now_ts: float) -> Tuple[Any, ...]:
    row = db.fetchone(
        "SELECT id, round_num, boss_name, max_hp, current_hp, reward_gram, min_contrib, status, started_at FROM boss_raids WHERE status = 'active' ORDER BY id DESC LIMIT 1"
    )
    if row:
        return row
    last = db.fetchone("SELECT round_num, status FROM boss_raids ORDER BY id DESC LIMIT 1")
    next_round = (int(last[0]) + 1) if last else 1
    boss_name = BOSS_NAMES[(next_round - 1) % len(BOSS_NAMES)]
    max_hp = BOSS_BASE_HP + (next_round - 1) * BOSS_HP_STEP
    reward_gram = round(BOSS_BASE_REWARD_GRAM + (next_round - 1) * BOSS_REWARD_STEP, 6)
    raid_id = db.insert_boss_raid(next_round, boss_name, max_hp, reward_gram, BOSS_MIN_CONTRIB, now_ts)
    return (raid_id, next_round, boss_name, max_hp, max_hp, reward_gram, BOSS_MIN_CONTRIB, "active", now_ts)


def apply_boss_damage(user_id: int, taps_count: int, is_turbo: bool = False, now_ts: Optional[float] = None) -> None:
    if taps_count <= 0:
        return
    now = float(now_ts if now_ts is not None else time.time())
    boss = ensure_active_boss(now)
    if str(boss[7]) != "active":
        return
    raid_id = int(boss[0])
    cur_hp = int(boss[4])
    max_hp = int(boss[3])
    hh = get_happy_hour_state(now)
    in_rage = cur_hp <= max_hp * 0.35
    mult = (2.0 if in_rage else 1.0) * (1.5 if is_turbo else 1.0) * float(hh["boss_mult"])
    dmg = max(1, int(round(taps_count * mult)))
    applied = min(cur_hp, dmg)
    new_hp = max(0, cur_hp - applied)
    db.execute("UPDATE boss_raids SET current_hp = ? WHERE id = ?", (new_hp, raid_id))
    existing = db.fetchone("SELECT damage FROM boss_contributions WHERE raid_id = ? AND user_id = ?", (raid_id, user_id))
    if existing:
        db.execute("UPDATE boss_contributions SET damage = damage + ? WHERE raid_id = ? AND user_id = ?", (applied, raid_id, user_id))
    else:
        db.execute("INSERT INTO boss_contributions (raid_id, user_id, damage, claimed) VALUES (?, ?, ?, 0)", (raid_id, user_id, applied))
    if new_hp <= 0:
        db.execute("UPDATE boss_raids SET status = 'defeated' WHERE id = ?", (raid_id,))


def sync_user(uid: int, uname: str = "") -> Dict[str, Any]:
    now = time.time()
    d_key, w_key, m_key = get_period_keys(now)
    row = db.fetchone(
        """SELECT user_id, username, balance, energy, max_energy, tap_power, auto_per_sec,
                  total_taps, referred_by, referrals_count, withdraw_unlocked, total_paid_usdt,
                  levels_json, upgrades_json, claimed_quests_json, claimed_ref_milestones_json,
                  prestige_level, last_wheel_at, last_update, offline_vault, streak_days,
                  last_active_day, streak_reward_day, daily_day_key, weekly_day_key, monthly_day_key,
                  daily_taps, weekly_taps, monthly_taps, daily_gram_spent, weekly_gram_spent, monthly_gram_spent,
                  last_surge_claimed, heat, last_heat_ts, group_id, group_quest_claimed_week,
                  last_spark_sent_at, gram_deposited, gram_withdrawn, gram_withdraw_address
           FROM users WHERE user_id = ?""",
        (uid,),
    )
    if not row:
        db.execute(
            """INSERT INTO users (user_id, username, balance, energy, max_energy, tap_power, auto_per_sec,
                                  last_update, last_active_day, daily_day_key, weekly_day_key, monthly_day_key, last_heat_ts)
               VALUES (?, ?, 0.0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uid, uname, float(MAX_ENERGY_BASE), MAX_ENERGY_BASE, BASE_TAP_POWER, BASE_AUTO_PER_SEC, now, d_key, d_key, w_key, m_key, now),
        )
        return get_user_dict(uid)

    (_, old_uname, bal, energy, max_e, tap_p, auto_p, total_taps, _, _, _, _,
     _, _, _, _, prestige_lvl, _, last_upd, vault, streak_days, last_day, _,
     d_k, w_k, m_k, d_taps, w_taps, m_taps, d_sp, w_sp, m_sp, _, heat, last_heat_ts, _, _, _, _, _, _) = row

    new_uname = uname or (old_uname or "")
    dt = max(0.0, now - float(last_upd or now))
    eff_dt = min(dt, OFFLINE_CAP_SEC)
    p_mult = get_prestige_multiplier(int(prestige_lvl or 0))
    accrued_vault = float(vault or 0.0) + eff_dt * float(auto_p or 0.0) * p_mult
    regen_energy = min(float(max_e or MAX_ENERGY_BASE), float(energy or 0.0) + dt * 1.0)
    new_heat, _ = compute_heat_state(float(heat or 0.0), float(last_heat_ts or now), now)

    new_streak = int(streak_days or 1)
    if last_day and last_day != d_key:
        try:
            prev_ts = time.mktime(time.strptime(last_day, "%Y-%m-%d"))
            cur_ts = time.mktime(time.strptime(d_key, "%Y-%m-%d"))
            diff_days = round((cur_ts - prev_ts) / 86400.0)
            new_streak = (new_streak + 1) if diff_days == 1 else 1
        except Exception:
            new_streak = 1

    nd_taps = int(d_taps or 0) if d_k == d_key else 0
    nw_taps = int(w_taps or 0) if w_k == w_key else 0
    nm_taps = int(m_taps or 0) if m_k == m_key else 0
    nd_sp = float(d_sp or 0.0) if d_k == d_key else 0.0
    nw_sp = float(w_sp or 0.0) if w_k == w_key else 0.0
    nm_sp = float(m_sp or 0.0) if m_k == m_key else 0.0

    db.execute(
        """UPDATE users
           SET username = ?, energy = ?, offline_vault = ?, streak_days = ?, last_active_day = ?,
               daily_day_key = ?, weekly_day_key = ?, monthly_day_key = ?,
               daily_taps = ?, weekly_taps = ?, monthly_taps = ?,
               daily_gram_spent = ?, weekly_gram_spent = ?, monthly_gram_spent = ?,
               heat = ?, last_heat_ts = ?, last_update = ?
           WHERE user_id = ?""",
        (new_uname, regen_energy, round(accrued_vault, 10), new_streak, d_key,
         d_key, w_key, m_key, nd_taps, nw_taps, nm_taps, nd_sp, nw_sp, nm_sp,
         new_heat, now, now, uid),
    )
    return get_user_dict(uid)


def register_referral(uid: int, uname: str, referrer_id: int) -> None:
    if referrer_id == uid:
        sync_user(uid, uname)
        return
    sync_user(uid, uname)
    ref_exists = db.fetchone("SELECT user_id FROM users WHERE user_id = ?", (referrer_id,))
    if not ref_exists:
        return
    u_row = db.fetchone("SELECT referred_by, balance FROM users WHERE user_id = ?", (uid,))
    if u_row and u_row[0] is None:
        db.execute(
            "UPDATE users SET referred_by = ?, balance = ROUND(COALESCE(balance, 0) + ?, 10) WHERE user_id = ?",
            (referrer_id, REF_START_BONUS_GRAM, uid),
        )
        cnt_row = db.fetchone("SELECT COUNT(*) FROM users WHERE referred_by = ?", (referrer_id,))
        real_cnt = int((cnt_row[0] if cnt_row else 0) or 0)
        db.execute("UPDATE users SET referrals_count = ? WHERE user_id = ?", (real_cnt, referrer_id))


def get_group_payload(group_id: Optional[int], viewer_id: int) -> Optional[Dict[str, Any]]:
    if not group_id:
        return None
    g = db.fetchone("SELECT id, name, owner_id, created_at FROM groups WHERE id = ?", (int(group_id),))
    if not g:
        return None
    gid = int(g[0])
    now = time.time()
    _, cur_w_key, _ = get_period_keys(now)
    rows = db.fetchall(
        "SELECT user_id, username, balance, total_taps, weekly_taps, weekly_day_key FROM users WHERE group_id = ? ORDER BY balance DESC",
        (gid,),
    )
    members = []
    total_bal = 0.0
    total_taps = 0
    weekly_grp_taps = 0
    for r in rows:
        m_uid = int(r[0])
        m_bal = float(r[2] or 0.0)
        m_taps = int(r[3] or 0)
        m_wtaps = int(r[4] or 0) if str(r[5] or "") == cur_w_key else 0
        rk = get_miner_rank(m_taps)
        total_bal += m_bal
        total_taps += m_taps
        weekly_grp_taps += m_wtaps
        members.append({
            "user_id": m_uid,
            "name": f"@{r[1]}" if r[1] else f"Игрок {m_uid}",
            "balance": round(m_bal, 8),
            "total_taps": m_taps,
            "weekly_taps": m_wtaps,
            "rank_badge": rk["badge"],
            "is_me": m_uid == viewer_id,
        })

    viewer_row = db.fetchone("SELECT group_quest_claimed_week, last_spark_sent_at FROM users WHERE user_id = ?", (viewer_id,))
    gq_claimed = bool(viewer_row and str(viewer_row[0] or "") == cur_w_key)
    spark_cd = max(0, int(GROUP_SPARK_COOLDOWN_SEC - (now - float((viewer_row[1] if viewer_row else 0.0) or 0.0))))

    tr_rows = db.fetchall(
        "SELECT sender_id, recipient_id, transfer_type, item_code, amount_value, created_at FROM group_transfers WHERE group_id = ? ORDER BY id DESC LIMIT 12",
        (gid,),
    )
    transfers = []
    for tr in tr_rows:
        s_id, r_id, t_type, item_c, amt_v, c_at = int(tr[0]), int(tr[1]), str(tr[2]), str(tr[3]), float(tr[4] or 0.0), float(tr[5] or 0.0)
        if t_type == "gram":
            desc = f"#{s_id} -> #{r_id}: {amt_v:.6f} GRAM"
        elif t_type == "spark":
            desc = f"#{s_id} -> #{r_id}: +{int(amt_v)} NRG"
        else:
            s_title = (TRANSFERABLE_SERVERS.get(item_c) or {}).get("title", item_c)
            desc = f"#{s_id} -> #{r_id}: сервер {s_title}"
        transfers.append({"desc": desc, "created_at": c_at})

    return {
        "id": gid,
        "name": str(g[1]),
        "owner_id": int(g[2]),
        "members_count": len(members),
        "total_balance_gram": round(total_bal, 8),
        "total_taps": total_taps,
        "spark_cd_left": spark_cd,
        "group_quest": {
            "progress": weekly_grp_taps,
            "target": GROUP_QUEST_TARGET_TAPS,
            "reward": GROUP_QUEST_REWARD_GRAM,
            "completed": weekly_grp_taps >= GROUP_QUEST_TARGET_TAPS,
            "claimed": gq_claimed,
        },
        "members": members,
        "transfers": transfers,
    }


def get_user_dict(uid: int) -> Dict[str, Any]:
    now = time.time()
    d_key, w_key, m_key = get_period_keys(now)
    row = db.fetchone(
        """SELECT user_id, username, balance, energy, max_energy, tap_power, auto_per_sec,
                  total_taps, referred_by, referrals_count, withdraw_unlocked, total_paid_usdt,
                  levels_json, upgrades_json, claimed_quests_json, claimed_ref_milestones_json,
                  prestige_level, last_wheel_at, offline_vault, streak_days, streak_reward_day,
                  daily_day_key, weekly_day_key, monthly_day_key,
                  daily_taps, weekly_taps, monthly_taps, daily_gram_spent, weekly_gram_spent, monthly_gram_spent,
                  last_surge_claimed, heat, last_heat_ts, turbo_until, last_refill_at, last_turbo_at,
                  group_id, gram_deposited, gram_withdrawn
           FROM users WHERE user_id = ?""",
        (uid,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="User not found")

    (_, uname, bal, energy, max_e, tap_p, auto_p, total_taps, _, _, unlocked, paid_usdt,
     levels_raw, upgrades_raw, claimed_raw, claimed_milestones_raw, prestige_lvl, last_wheel_at,
     vault, streak_days, streak_reward_day, d_k, w_k, m_k,
     d_taps, w_taps, m_taps, d_sp, w_sp, m_sp, last_surge, heat, last_heat_ts,
     turbo_until, last_refill, last_turbo, group_id, gram_dep, gram_wd) = row

    levels = json.loads(levels_raw or "{}")
    upgrades = json.loads(upgrades_raw or "{}")
    claimed_milestones = json.loads(claimed_milestones_raw or "[]")
    p_level = int(prestige_lvl or 0)
    p_mult = get_prestige_multiplier(p_level)
    miner_rank = get_miner_rank(int(total_taps or 0))

    ref_cnt_row = db.fetchone("SELECT COUNT(*) FROM users WHERE referred_by = ?", (uid,))
    ref_count = int((ref_cnt_row[0] if ref_cnt_row else 0) or 0)

    friends_rows = db.fetchall("SELECT user_id, username, total_taps FROM users WHERE referred_by = ? ORDER BY total_taps DESC LIMIT 20", (uid,))
    friends_list = [
        {
            "user_id": int(fr[0]),
            "name": f"@{fr[1]}" if fr[1] else f"Игрок {fr[0]}",
            "total_taps": int(fr[2] or 0),
        }
        for fr in friends_rows
    ]
    milestones_payload = []
    for m in REFERRAL_MILESTONES:
        milestones_payload.append({
            **m,
            "completed": ref_count >= int(m["target"]),
            "claimed": m["id"] in claimed_milestones,
        })

    p_stats = {
        "daily_taps": int(d_taps or 0) if d_k == d_key else 0,
        "weekly_taps": int(w_taps or 0) if w_k == w_key else 0,
        "monthly_taps": int(m_taps or 0) if m_k == m_key else 0,
        "daily_gram_spent": float(d_sp or 0.0) if d_k == d_key else 0.0,
        "weekly_gram_spent": float(w_sp or 0.0) if w_k == w_key else 0.0,
        "monthly_gram_spent": float(m_sp or 0.0) if m_k == m_key else 0.0,
    }

    claimed_obj = json.loads(claimed_raw or "{}")
    if isinstance(claimed_obj, list):
        claimed_map = {"daily": [], "weekly": [], "monthly": []}
    else:
        claimed_map = {
            "daily": list(claimed_obj.get("daily") or []),
            "weekly": list(claimed_obj.get("weekly") or []),
            "monthly": list(claimed_obj.get("monthly") or []),
        }

    quests_out = []
    for q in ALL_QUESTS:
        period = q["period"]
        metric = q["metric"]
        if metric == "taps":
            prog = p_stats["daily_taps"] if period == "daily" else (p_stats["weekly_taps"] if period == "weekly" else p_stats["monthly_taps"])
        elif metric == "gram_spent":
            raw_sp = p_stats["daily_gram_spent"] if period == "daily" else (p_stats["weekly_gram_spent"] if period == "weekly" else p_stats["monthly_gram_spent"])
            prog = round(raw_sp, 6)
        else:
            prog = ref_count
        target = q["target"]
        completed = prog >= target
        is_claimed = q["id"] in claimed_map.get(period, [])
        quests_out.append({
            **q,
            "progress": prog,
            "completed": completed,
            "claimed": is_claimed,
        })

    cur_heat, heat_mult = compute_heat_state(float(heat or 0.0), float(last_heat_ts or now), now)
    surge = get_surge_state(now)
    surge["claimed"] = str(last_surge or "") == surge["cycle_id"]
    hh = get_happy_hour_state(now)

    boss = ensure_active_boss(now)
    raid_id = int(boss[0])
    b_max_hp = max(1, int(boss[3]))
    b_cur_hp = max(0, int(boss[4]))
    b_status = str(boss[7])
    b_min_contrib = int(boss[6])
    c_row = db.fetchone("SELECT damage, claimed FROM boss_contributions WHERE raid_id = ? AND user_id = ?", (raid_id, uid))
    my_dmg = int((c_row[0] if c_row else 0) or 0)
    my_b_claimed = bool(c_row and int(c_row[1] or 0) == 1)
    can_claim_boss = (b_status == "defeated") and (my_dmg >= b_min_contrib) and (not my_b_claimed)

    my_servers = []
    for s_id, s_meta in TRANSFERABLE_SERVERS.items():
        cnt = int((upgrades if s_meta["source"] == "usdt" else levels).get(s_id, 0) or 0)
        if cnt > 0:
            my_servers.append({"id": s_id, "title": s_meta["title"], "count": cnt})

    gram_costs: Dict[str, float] = {}
    for up_id, up in {**CLICK_UPGRADES, **GRAM_MINERS}.items():
        gram_costs[up_id] = calc_cost(up, int(levels.get(up_id, 0) or 0))
    best_roi_id = get_best_roi_upgrade_id(levels, gram_costs)

    wheel_cd_left = max(0, int(ACTIVITY_WHEEL_COOLDOWN_SEC - (now - float(last_wheel_at or 0.0))))
    wheel_ready = (wheel_cd_left == 0) and (p_stats["daily_taps"] >= ACTIVITY_WHEEL_MIN_DAILY_TAPS)

    streak_entry = get_streak_7_entry(int(streak_days or 1))
    streak_grid = [
        {"day": item["day"], "gram": item["gram"], "energy_full": item["energy_full"], "tag": item["tag"]}
        for item in STREAK_7_REWARDS
    ]

    all_bal_rows = db.fetchall("SELECT user_id, username, balance, total_taps FROM users ORDER BY balance DESC, total_taps DESC")
    total_users = len(all_bal_rows)
    my_rank = 1
    gap_to_next_gram = 0.0
    for idx, r_item in enumerate(all_bal_rows):
        if int(r_item[0]) == uid:
            my_rank = idx + 1
            if idx > 0:
                above_bal = float(all_bal_rows[idx - 1][2] or 0.0)
                gap_to_next_gram = max(0.0, round(above_bal - float(bal or 0.0), 8))
            break

    leaderboard = []
    for idx, r_item in enumerate(all_bal_rows[:15]):
        l_uid = int(r_item[0])
        l_rk = get_miner_rank(int(r_item[3] or 0))
        leaderboard.append({
            "rank": idx + 1,
            "user_id": l_uid,
            "name": f"@{r_item[1]}" if r_item[1] else f"Игрок {l_uid}",
            "balance": round(float(r_item[2] or 0.0), 8),
            "rank_badge": l_rk["badge"],
            "is_me": l_uid == uid,
        })

    week_rows = db.fetchall(
        "SELECT user_id, username, weekly_taps, weekly_day_key, total_taps FROM users ORDER BY weekly_taps DESC, total_taps DESC LIMIT 50"
    )
    active_week_entries = []
    for r_item in week_rows:
        if str(r_item[3] or "") == w_key and int(r_item[2] or 0) > 0:
            active_week_entries.append(r_item)
    weekly_leaderboard = []
    for idx, r_item in enumerate(active_week_entries[:10]):
        w_uid = int(r_item[0])
        w_rk = get_miner_rank(int(r_item[4] or 0))
        weekly_leaderboard.append({
            "rank": idx + 1,
            "user_id": w_uid,
            "name": f"@{r_item[1]}" if r_item[1] else f"Игрок {w_uid}",
            "weekly_taps": int(r_item[2] or 0),
            "rank_badge": w_rk["badge"],
            "is_me": w_uid == uid,
        })

    g_stats_row = db.fetchone("SELECT COUNT(*), COALESCE(SUM(balance), 0), COALESCE(SUM(total_taps), 0), COALESCE(SUM(auto_per_sec), 0) FROM users")
    dep_rows = db.fetchall("SELECT invoice_id, label, amount_usdt, status, created_at FROM invoices WHERE user_id = ? ORDER BY created_at DESC LIMIT 15", (uid,))
    wd_rows = db.fetchall("SELECT id, amount_gram, destination, status, created_at FROM withdrawals WHERE user_id = ? ORDER BY id DESC LIMIT 15", (uid,))

    return {
        "user_id": uid,
        "username": uname or "",
        "is_admin": _is_admin(uid),
        "miner_rank": miner_rank,
        "balance": round(float(bal or 0.0), 8),
        "gram_deposited": round(float(gram_dep or 0.0), 6),
        "gram_withdrawn": round(float(gram_wd or 0.0), 6),
        "gram_pay_asset": GRAM_PAY_ASSET,
        "gram_to_pay_asset_rate": get_effective_gram_to_usdt_rate(),
        "rates": dict(_live_rates_cache),
        "energy": float(energy or 0.0),
        "max_energy": int(max_e or MAX_ENERGY_BASE),
        "tap_power": float(tap_p or BASE_TAP_POWER),
        "auto_per_sec": float(auto_p or BASE_AUTO_PER_SEC),
        "total_taps": int(total_taps or 0),
        "referrals_count": ref_count,
        "required_referrals": REQUIRED_REFERRALS,
        "referrals_details": {"friends": friends_list, "milestones": milestones_payload},
        "min_withdraw": MIN_WITHDRAW_GRAM,
        "withdraw_entry_usdt": WITHDRAW_ENTRY_USDT,
        "withdraw_unlocked": bool(unlocked),
        "levels": levels,
        "gram_costs": gram_costs,
        "best_roi_upgrade_id": best_roi_id,
        "upgrades": upgrades,
        "my_servers": my_servers,
        "cases": [
            {"id": c["id"], "title": c["title"], "desc": c["desc"], "cost_gram": c["cost_gram"]}
            for c in CASES.values()
        ],
        "activity_wheel": {
            "cd_left": wheel_cd_left,
            "daily_taps": p_stats["daily_taps"],
            "min_daily_taps": ACTIVITY_WHEEL_MIN_DAILY_TAPS,
            "ready": wheel_ready,
        },
        "happy_hour": hh,
        "prestige": {
            "level": p_level,
            "multiplier": p_mult,
            "next_multiplier": get_prestige_multiplier(p_level + 1),
            "min_taps": PRESTIGE_MIN_TAPS,
            "min_balance": PRESTIGE_MIN_BALANCE,
            "can_prestige": (int(total_taps or 0) >= PRESTIGE_MIN_TAPS) and (float(bal or 0.0) >= PRESTIGE_MIN_BALANCE),
        },
        "surge": surge,
        "streak_bonus_gram": float(streak_entry["gram"]),
        "streak_day_slot": int(streak_entry["day"]),
        "streak_grid": streak_grid,
        "streak_reward_claimed": str(streak_reward_day or "") == d_key,
        "offline_vault": round(float(vault or 0.0), 8),
        "streak_days": int(streak_days or 1),
        "heat": cur_heat,
        "heat_mult": heat_mult,
        "boss": {
            "id": raid_id,
            "round_num": int(boss[1]),
            "boss_name": str(boss[2]),
            "max_hp": b_max_hp,
            "current_hp": b_cur_hp,
            "hp_pct": round((b_cur_hp / b_max_hp) * 100.0, 1),
            "reward_gram": float(boss[5]),
            "min_contrib": b_min_contrib,
            "status": b_status,
            "in_rage": b_cur_hp <= b_max_hp * 0.35,
            "my_damage": my_dmg,
            "can_claim": can_claim_boss,
        },
        "boosts": {
            "refill_cd_left": max(0, int(REFILL_COOLDOWN_SEC - (now - float(last_refill or 0.0)))),
            "turbo_cd_left": max(0, int(TURBO_COOLDOWN_SEC - (now - float(last_turbo or 0.0)))),
            "turbo_active_left": max(0, int(float(turbo_until or 0.0) - now)),
            "turbo_mult": TURBO_MULT,
        },
        "quests": quests_out,
        "period_keys": {"daily": d_key, "weekly": w_key, "monthly": m_key},
        "period_stats": p_stats,
        "group": get_group_payload(group_id, uid),
        "total_paid_usdt": round(float(paid_usdt or 0.0), 2),
        "deposits": [
            {"invoice_id": r[0], "label": r[1], "amount_usdt": r[2], "status": r[3], "created_at": r[4]}
            for r in dep_rows
        ],
        "withdrawals": [
            {"id": r[0], "amount_gram": r[1], "destination": r[2], "status": r[3], "created_at": r[4]}
            for r in wd_rows
        ],
        "global_stats": {
            "total_users": int((g_stats_row[0] if g_stats_row else 0) or 0),
            "total_balance_gram": round(float((g_stats_row[1] if g_stats_row else 0.0) or 0.0), 8),
            "total_taps_all": int((g_stats_row[2] if g_stats_row else 0) or 0),
            "total_auto_per_sec": round(float((g_stats_row[3] if g_stats_row else 0.0) or 0.0), 8),
            "my_rank": my_rank,
            "gap_to_next_gram": gap_to_next_gram,
            "leaderboard": leaderboard,
            "weekly_leaderboard": weekly_leaderboard,
        },
    }


def get_admin_user_payload(target_user_id: int) -> Dict[str, Any]:
    r = db.fetchone(
        "SELECT user_id, username, balance, total_taps, referrals_count, withdraw_unlocked, total_paid_usdt FROM users WHERE user_id = ?",
        (int(target_user_id),),
    )
    if not r:
        raise HTTPException(status_code=404, detail="Игрок с таким ID не найден")
    return {
        "user_id": int(r[0]),
        "username": str(r[1] or ""),
        "balance": round(float(r[2] or 0.0), 8),
        "total_taps": int(r[3] or 0),
        "referrals_count": int(r[4] or 0),
        "withdraw_unlocked": bool(r[5]),
        "total_paid_usdt": round(float(r[6] or 0.0), 2),
    }


def get_admin_overview_payload() -> Dict[str, Any]:
    u_row = db.fetchone("SELECT COUNT(*), COALESCE(SUM(balance), 0), COALESCE(SUM(total_taps), 0) FROM users")
    g_row = db.fetchone("SELECT COUNT(*) FROM groups")
    wd_rows = db.fetchall(
        """SELECT id, user_id, amount_gram, destination, status, created_at
           FROM withdrawals
           ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC
           LIMIT 25"""
    )
    dep_rows = db.fetchall(
        """SELECT id, user_id, amount_gram, tx_hash, status, created_at
           FROM gram_deposits
           ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC
           LIMIT 25"""
    )
    return {
        "total_users": int((u_row[0] if u_row else 0) or 0),
        "total_groups": int((g_row[0] if g_row else 0) or 0),
        "total_balance_gram": round(float((u_row[1] if u_row else 0.0) or 0.0), 8),
        "total_taps_all": int((u_row[2] if u_row else 0) or 0),
        "backup_enabled": bool((not USE_PG) and BACKUP_CHAT_ID),
        "withdrawals": [
            {
                "id": int(r[0]),
                "user_id": int(r[1]),
                "amount_gram": float(r[2] or 0.0),
                "destination": str(r[3] or ""),
                "status": str(r[4] or "pending"),
                "created_at": float(r[5] or 0.0),
            }
            for r in wd_rows
        ],
        "deposits": [
            {
                "id": int(r[0]),
                "user_id": int(r[1]),
                "amount_gram": float(r[2] or 0.0),
                "tx_hash": str(r[3] or ""),
                "status": str(r[4] or "pending"),
                "created_at": float(r[5] or 0.0),
            }
            for r in dep_rows
        ],
    }


async def process_deposit_decision(dep_id: int, approve: bool) -> Tuple[bool, str]:
    row = db.fetchone("SELECT user_id, amount_gram, status FROM gram_deposits WHERE id = ?", (dep_id,))
    if not row:
        return False, "Заявка на депозит не найдена"
    if str(row[2]) != "pending":
        return False, f"Заявка уже обработана ({row[2]})"
    uid = int(row[0])
    amt = float(row[1] or 0.0)
    if approve:
        db.execute("UPDATE gram_deposits SET status = 'approved' WHERE id = ?", (dep_id,))
        db.execute(
            "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), gram_deposited = ROUND(COALESCE(gram_deposited, 0) + ?, 10) WHERE user_id = ?",
            (amt, amt, uid),
        )
        try:
            await bot.send_message(uid, f"Ваш депозит <b>{amt:.6f} GRAM</b> подтверждён и зачислен на баланс!", parse_mode="HTML")
        except Exception:
            pass
        return True, f"Депозит #{dep_id} зачислен (+{amt:.6f} GRAM)"
    db.execute("UPDATE gram_deposits SET status = 'rejected' WHERE id = ?", (dep_id,))
    try:
        await bot.send_message(uid, f"Заявка на депозит <b>{amt:.6f} GRAM</b> (#{dep_id}) отклонена.", parse_mode="HTML")
    except Exception:
        pass
    return True, f"Депозит #{dep_id} отклонён"


async def process_withdrawal_decision(wid: int, approve: bool) -> Tuple[bool, str]:
    row = db.fetchone("SELECT user_id, amount_gram, destination, status FROM withdrawals WHERE id = ?", (wid,))
    if not row:
        return False, "Заявка на вывод не найдена"
    if str(row[3]) != "pending":
        return False, f"Заявка уже обработана ({row[3]})"
    uid = int(row[0])
    amt = float(row[1] or 0.0)
    dest = str(row[2] or "")
    if approve:
        db.execute("UPDATE withdrawals SET status = 'approved' WHERE id = ?", (wid,))
        try:
            await bot.send_message(uid, f"Ваша заявка на вывод <b>{amt:.6f} GRAM</b> (#{wid}) на <code>{dest}</code> одобрена!", parse_mode="HTML")
        except Exception:
            pass
        return True, f"Вывод #{wid} одобрен"
    db.execute("UPDATE withdrawals SET status = 'rejected' WHERE id = ?", (wid,))
    db.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10) WHERE user_id = ?", (amt, uid))
    try:
        await bot.send_message(uid, f"Заявка на вывод <b>{amt:.6f} GRAM</b> (#{wid}) отклонена. Средства возвращены на баланс.", parse_mode="HTML")
    except Exception:
        pass
    return True, f"Вывод #{wid} отклонён, средства возвращены"


def apply_paid_invoice(invoice_id: str, meta: Optional[Dict[str, Any]] = None) -> None:
    inv_row = db.fetchone("SELECT user_id, kind, item_id, amount_usdt, status FROM invoices WHERE invoice_id = ?", (invoice_id,))
    if not inv_row:
        return
    uid = int(inv_row[0])
    kind = str(inv_row[1])
    item_id = str(inv_row[2])
    amount_usdt = float(inv_row[3] or 0.0)
    status = str(inv_row[4])
    if status == "paid":
        return

    db.execute("UPDATE invoices SET status = 'paid' WHERE invoice_id = ?", (invoice_id,))
    db.execute("UPDATE users SET total_paid_usdt = ROUND(COALESCE(total_paid_usdt, 0) + ?, 4) WHERE user_id = ?", (amount_usdt, uid))

    if kind == "withdraw_unlock":
        db.execute("UPDATE users SET withdraw_unlocked = 1 WHERE user_id = ?", (uid,))
    elif kind == "server_upgrade":
        srv = USDT_SERVERS.get(item_id)
        if srv:
            u_row = db.fetchone("SELECT tap_power, auto_per_sec, max_energy, energy, upgrades_json FROM users WHERE user_id = ?", (uid,))
            if u_row:
                up_map = json.loads(u_row[4] or "{}")
                up_map[item_id] = int(up_map.get(item_id, 0) or 0) + 1
                new_max_e = int(u_row[2] or MAX_ENERGY_BASE) + int(srv["add_energy"])
                db.execute(
                    "UPDATE users SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, upgrades_json = ? WHERE user_id = ?",
                    (
                        round(float(u_row[0] or BASE_TAP_POWER) + float(srv["add_power"]), 10),
                        round(float(u_row[1] or BASE_AUTO_PER_SEC) + float(srv["add_auto"]), 10),
                        new_max_e,
                        min(float(new_max_e), float(u_row[3] or 0.0) + float(srv["add_energy"])),
                        json.dumps(up_map),
                        uid,
                    ),
                )
    elif kind == "gram_deposit":
        amt_gram = float((meta or {}).get("amount_gram") or 0.0)
        if amt_gram <= 0:
            amt_gram = round(amount_usdt / get_effective_gram_to_usdt_rate(), 8)
        db.execute(
            "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), gram_deposited = ROUND(COALESCE(gram_deposited, 0) + ?, 10) WHERE user_id = ?",
            (amt_gram, amt_gram, uid),
        )


async def cryptopay_request(method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not CRYPTO_PAY_TOKEN:
        raise HTTPException(status_code=503, detail="CRYPTO_PAY_TOKEN не настроен")
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(f"{CRYPTO_PAY_API_URL}/{method}", headers=headers, json=params or {})
        data = resp.json()
    if not data.get("ok"):
        raise HTTPException(status_code=502, detail=f"Crypto Pay error: {data.get('error')}")
    return data.get("result") or {}


async def push_db_to_telegram(force: bool = False) -> bool:
    global _last_backup_ts, _last_backup_file_id
    if USE_PG or not BACKUP_CHAT_ID or not os.path.exists(SQLITE_PATH):
        return False
    now = time.time()
    if (not force) and (now - _last_backup_ts < BACKUP_INTERVAL_SEC):
        return False
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            tmp_path = tf.name
        with sqlite3.connect(SQLITE_PATH, timeout=30) as src, sqlite3.connect(tmp_path, timeout=30) as dst:
            src.backup(dst)
        from aiogram.types import FSInputFile
        msg = await bot.send_document(
            BACKUP_CHAT_ID,
            FSInputFile(tmp_path, filename="gram_miner_backup.db"),
            caption=f"Автобэкап БД • {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(now))}",
        )
        try:
            await bot.pin_chat_message(BACKUP_CHAT_ID, msg.message_id, disable_notification=True)
        except Exception:
            pass
        if msg.document:
            _last_backup_file_id = msg.document.file_id
        _last_backup_ts = now
        return True
    except Exception:
        return False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


async def background_loops() -> None:
    while True:
        try:
            await refresh_market_rates_once()
            await push_db_to_telegram(force=False)
        except Exception:
            pass
        await asyncio.sleep(30)


class AuthPayload(BaseModel):
    init_data: str

class TapPayload(BaseModel):
    init_data: str
    taps: int

class GramUpgradePayload(BaseModel):
    init_data: str
    upgrade_id: str

class ClaimQuestPayload(BaseModel):
    init_data: str
    quest_id: str

class ClaimRefMilestonePayload(BaseModel):
    init_data: str
    milestone_id: str

class OpenCasePayload(BaseModel):
    init_data: str
    case_id: str

class CreateGroupPayload(BaseModel):
    init_data: str
    name: str

class JoinGroupPayload(BaseModel):
    init_data: str
    group_id: int

class SendSparkPayload(BaseModel):
    init_data: str
    recipient_id: int

class SendGramPayload(BaseModel):
    init_data: str
    recipient_id: int
    amount_gram: float

class SendServerPayload(BaseModel):
    init_data: str
    recipient_id: int
    server_id: str

class CreateGramDepositInvoicePayload(BaseModel):
    init_data: str
    amount_gram: float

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

class GramActionPayload(BaseModel):
    init_data: str
    action: str
    amount: float
    address: Optional[str] = ""
    tx_hash: Optional[str] = ""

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


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
app = FastAPI(title="Gram Miner")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_bot_task: Optional[asyncio.Task] = None
_bg_task: Optional[asyncio.Task] = None


@app.on_event("startup")
async def on_startup() -> None:
    global _bot_task, _bg_task
    await refresh_market_rates_once()
    _bot_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    _bg_task = asyncio.create_task(background_loops())


@app.on_event("shutdown")
async def on_shutdown() -> None:
    global _bot_task, _bg_task
    for t in (_bot_task, _bg_task):
        if t and not t.done():
            t.cancel()
    try:
        await bot.session.close()
    except Exception:
        pass


HTML_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>GRAM MINER — BOT TOKEN</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg-app: #06080e;
      --bg-elev: rgba(13, 18, 32, 0.94);
      --bg-card: #0d1220;
      --bg-card-elevated: #12192c;
      --bg-tile: rgba(255, 255, 255, 0.035);
      --border-subtle: rgba(255, 255, 255, 0.08);
      --border-active: #38bdf8;
      --text-primary: #f1f5f9;
      --text-secondary: #94a3b8;
      --text-muted: #64748b;
      --accent-green: #10b981;
      --accent-green-bg: rgba(16, 185, 129, 0.15);
      --accent-cyan: #38bdf8;
      --accent-cyan-bg: rgba(56, 189, 248, 0.14);
      --accent-amber: #f59e0b;
      --accent-amber-bg: rgba(245, 158, 11, 0.14);
      --accent-purple: #a855f7;
      --accent-indigo: #818cf8;
      --accent-red: #fb7185;
      --radius-lg: 20px;
      --radius-md: 14px;
      --radius-sm: 10px;
      --radius-pill: 999px;
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      -webkit-tap-highlight-color: transparent;
    }

    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Arial, sans-serif;
      background: radial-gradient(circle at top, #131d36 0%, var(--bg-app) 58%);
      color: var(--text-primary);
      min-height: 100vh;
      display: flex;
      justify-content: center;
      padding-bottom: 96px;
      overflow-x: hidden;
    }

    .mono {
      font-variant-numeric: tabular-nums;
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }

    .app {
      width: 100%;
      max-width: 440px;
      padding: 14px 14px 24px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }

    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 6px 4px;
    }

    .topbar-left {
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
    }

    .app-title {
      font-size: 16px;
      font-weight: 700;
      letter-spacing: 0.04em;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .card {
      background: var(--bg-card);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-lg);
      padding: 16px;
    }

    .profile-card {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }

    .profile-left {
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
    }

    .avatar {
      width: 52px;
      height: 52px;
      border-radius: var(--radius-md);
      background: linear-gradient(135deg, #38bdf8 0%, #a855f7 100%);
      display: grid;
      place-items: center;
      color: #ffffff;
      font-weight: 800;
      flex-shrink: 0;
      overflow: hidden;
    }

    .avatar img {
      width: 100%;
      height: 100%;
      object-fit: cover;
    }

    .profile-meta {
      display: flex;
      flex-direction: column;
      gap: 5px;
      min-width: 0;
    }

    .status-row {
      display: flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      color: var(--text-secondary);
    }

    .status-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--accent-green);
      box-shadow: 0 0 8px rgba(16, 185, 129, 0.7);
      flex-shrink: 0;
    }

    .rank-line {
      display: flex;
      align-items: center;
      gap: 6px;
      font-size: 14px;
      font-weight: 600;
      color: var(--text-primary);
      white-space: nowrap;
    }

    .rank-line .leaf {
      color: var(--accent-green);
      display: flex;
    }

    .rank-line .muted {
      color: var(--text-muted);
    }

    .ref-pill {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 8px 14px;
      border-radius: var(--radius-pill);
      background: var(--bg-card-elevated);
      border: 1px solid var(--border-subtle);
      color: var(--text-primary);
      font-size: 14px;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
      flex-shrink: 0;
    }

    .hot-banner {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 13px 16px;
      border-radius: var(--radius-md);
      background: linear-gradient(90deg, rgba(245, 158, 11, 0.12) 0%, rgba(18, 25, 44, 0.92) 100%);
      border: 1px solid rgba(245, 158, 11, 0.24);
    }

    .hot-banner.is-hot {
      background: linear-gradient(90deg, rgba(251, 113, 133, 0.18) 0%, rgba(245, 158, 11, 0.18) 100%);
      border-color: rgba(251, 191, 36, 0.5);
    }

    .hot-left {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 13.5px;
      font-weight: 600;
      color: var(--text-primary);
    }

    .hot-flame {
      color: var(--accent-amber);
      display: flex;
      flex-shrink: 0;
    }

    .hot-timer {
      font-size: 14px;
      font-weight: 700;
      color: #fbbf24;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .pending-banner {
      display: none;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      background: rgba(245, 158, 11, 0.14);
      border: 1px solid rgba(245, 158, 11, 0.45);
      border-radius: var(--radius-md);
      padding: 11px 14px;
      font-size: 12.5px;
    }

    .streak-card {
      background: linear-gradient(160deg, rgba(16, 185, 129, 0.09) 0%, var(--bg-card) 48%);
      border: 1px solid rgba(16, 185, 129, 0.22);
      border-radius: var(--radius-lg);
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }

    .streak-header {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 12px;
    }

    .streak-title {
      font-size: 17px;
      font-weight: 700;
      line-height: 1.25;
      color: var(--text-primary);
    }

    .streak-subtitle {
      margin-top: 5px;
      font-size: 13px;
      color: var(--text-secondary);
      font-variant-numeric: tabular-nums;
    }

    .streak-subtitle strong {
      color: #34d399;
      font-weight: 600;
    }

    .claim-btn {
      padding: 10px 18px;
      border-radius: var(--radius-pill);
      border: none;
      background: linear-gradient(135deg, #10b981 0%, #059669 100%);
      color: #ffffff;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
      box-shadow: 0 6px 18px rgba(16, 185, 129, 0.28);
      white-space: nowrap;
      flex-shrink: 0;
      transition: transform 0.12s ease, opacity 0.15s ease;
    }

    .claim-btn:active {
      transform: scale(0.97);
    }

    .claim-btn.claimed,
    .claim-btn:disabled.claimed {
      background: rgba(16, 185, 129, 0.16);
      color: #6ee7b7;
      box-shadow: none;
      cursor: default;
    }

    .streak-scroll-wrap {
      position: relative;
      margin: 0 -4px;
    }

    .streak-track {
      display: flex;
      gap: 8px;
      overflow-x: auto;
      scroll-snap-type: x proximity;
      padding: 2px 4px 6px;
      scrollbar-width: none;
    }

    .streak-track::-webkit-scrollbar {
      display: none;
    }

    .day-tile {
      flex: 0 0 calc((100% - 24px) / 4);
      min-width: 84px;
      min-height: 82px;
      scroll-snap-align: start;
      background: var(--bg-tile);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-md);
      padding: 9px 7px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: space-between;
      text-align: center;
      transition: border-color 0.15s ease, background 0.15s ease;
    }

    .day-tile.is-active {
      background: linear-gradient(180deg, rgba(56, 189, 248, 0.16) 0%, rgba(16, 185, 129, 0.08) 100%);
      border: 1.5px solid var(--accent-cyan);
      box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.14), inset 0 1px 0 rgba(255, 255, 255, 0.12);
    }

    .day-label {
      font-size: 12px;
      font-weight: 700;
      color: var(--text-secondary);
      letter-spacing: 0.02em;
    }

    .day-tile.is-active .day-label {
      color: #7dd3fc;
    }

    .day-reward {
      font-size: 11px;
      font-weight: 700;
      color: var(--text-primary);
      font-variant-numeric: tabular-nums;
      letter-spacing: -0.02em;
      white-space: nowrap;
    }

    .day-bonus {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 2px 6px;
      border-radius: var(--radius-pill);
      font-size: 9.5px;
      font-weight: 700;
      letter-spacing: 0.02em;
      text-transform: uppercase;
      background: var(--accent-amber-bg);
      color: #fbbf24;
      border: 1px solid rgba(245, 158, 11, 0.25);
      white-space: nowrap;
    }

    .day-bonus.bonus-cyan {
      background: var(--accent-cyan-bg);
      color: #7dd3fc;
      border-color: rgba(56, 189, 248, 0.28);
    }

    .day-bonus.bonus-green {
      background: var(--accent-green-bg);
      color: #6ee7b7;
      border-color: rgba(16, 185, 129, 0.28);
    }

    .streak-footer {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      font-size: 11.5px;
      color: var(--text-muted);
    }

    .streak-dots {
      display: flex;
      align-items: center;
      gap: 5px;
    }

    .streak-dot {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: rgba(148, 163, 184, 0.25);
    }

    .streak-dot.active {
      width: 14px;
      border-radius: var(--radius-pill);
      background: var(--accent-cyan);
    }

    .mine-hero {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 14px;
      padding: 18px 16px;
      position: relative;
    }

    .balance-label {
      font-size: 12px;
      color: var(--text-secondary);
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }

    .balance-value {
      font-size: 28px;
      font-weight: 800;
      font-variant-numeric: tabular-nums;
      background: linear-gradient(90deg, #38bdf8, #a855f7);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }

    .mine-ring-wrap {
      position: relative;
      width: 156px;
      height: 156px;
      display: grid;
      place-items: center;
    }

    .mine-ring {
      position: absolute;
      inset: 0;
      border-radius: 50%;
      background: conic-gradient(from 0deg, rgba(56, 189, 248, 0.7), rgba(168, 85, 247, 0.7), rgba(16, 185, 129, 0.5), rgba(56, 189, 248, 0.7));
      -webkit-mask: radial-gradient(farthest-side, transparent calc(100% - 3px), #000 calc(100% - 2px));
      mask: radial-gradient(farthest-side, transparent calc(100% - 3px), #000 calc(100% - 2px));
      animation: spinRing 9s linear infinite;
      pointer-events: none;
    }

    @keyframes spinRing {
      to { transform: rotate(360deg); }
    }

    .mine-btn {
      width: 136px;
      height: 136px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.14);
      background: radial-gradient(circle at 30% 25%, #1e2d4d 0%, #0b101d 75%);
      color: var(--text-primary);
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 5px;
      cursor: pointer;
      position: relative;
      overflow: hidden;
      transition: transform 0.1s ease;
      user-select: none;
      touch-action: manipulation;
    }

    .mine-btn:active {
      transform: scale(0.95);
    }

    .ripple {
      position: absolute;
      border-radius: 50%;
      background: rgba(56, 189, 248, 0.35);
      transform: scale(0);
      animation: rippleAnim 0.55s ease-out forwards;
      pointer-events: none;
    }

    @keyframes rippleAnim {
      to {
        transform: scale(2.6);
        opacity: 0;
      }
    }

    .float-gain {
      position: absolute;
      pointer-events: none;
      font-weight: 800;
      font-size: 13px;
      color: #7dd3fc;
      text-shadow: 0 2px 10px rgba(0, 0, 0, 0.85);
      animation: floatUp 0.72s ease-out forwards;
      z-index: 6;
    }

    @keyframes floatUp {
      0% { transform: translateY(0); opacity: 1; }
      100% { transform: translateY(-46px); opacity: 0; }
    }

    .cycles-title {
      font-size: 17px;
      font-weight: 700;
      margin-bottom: 8px;
    }

    .cycles-meta {
      font-size: 13.5px;
      line-height: 1.5;
      color: var(--text-secondary);
      font-variant-numeric: tabular-nums;
    }

    .cycles-meta .dot {
      margin: 0 5px;
      color: var(--text-muted);
    }

    .section-heading {
      font-size: 18px;
      font-weight: 700;
      margin-top: 4px;
      padding-left: 2px;
    }

    .task-card {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }

    .task-body {
      display: flex;
      flex-direction: column;
      gap: 5px;
      min-width: 0;
      flex: 1;
    }

    .task-title {
      font-size: 16px;
      font-weight: 700;
      color: var(--text-primary);
    }

    .task-desc {
      font-size: 13.5px;
      color: var(--text-secondary);
    }

    .task-reward-line {
      font-size: 13px;
      font-weight: 600;
      color: #60a5fa;
      font-variant-numeric: tabular-nums;
      line-height: 1.4;
    }

    .progress-bar {
      margin-top: 4px;
      height: 4px;
      width: 100%;
      border-radius: var(--radius-pill);
      background: rgba(255, 255, 255, 0.08);
      overflow: hidden;
    }

    .progress-fill {
      height: 100%;
      width: 0%;
      border-radius: var(--radius-pill);
      background: var(--accent-cyan);
      transition: width 0.2s ease;
    }

    .counter-pill {
      padding: 8px 14px;
      border-radius: var(--radius-pill);
      background: var(--bg-card-elevated);
      border: 1px solid var(--border-subtle);
      color: var(--text-secondary);
      font-size: 13.5px;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
      flex-shrink: 0;
    }

    .panel {
      display: none;
      flex-direction: column;
      gap: 12px;
    }

    .panel.active {
      display: flex;
      animation: fadeIn 0.16s ease;
    }

    @keyframes fadeIn {
      from { opacity: 0; transform: translateY(3px); }
      to { opacity: 1; transform: translateY(0); }
    }

    .bar-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 12.5px;
      color: var(--text-secondary);
      margin-bottom: 7px;
      gap: 8px;
    }

    .bar {
      height: 8px;
      border-radius: var(--radius-pill);
      background: rgba(255, 255, 255, 0.08);
      overflow: hidden;
    }

    .fill {
      height: 100%;
      background: linear-gradient(90deg, var(--accent-cyan), var(--accent-indigo), var(--accent-purple));
      transition: width 0.2s ease;
    }

    .fill-hp {
      height: 100%;
      background: linear-gradient(90deg, var(--accent-red), var(--accent-amber));
      transition: width 0.25s ease;
    }

    .fill-heat {
      height: 100%;
      background: linear-gradient(90deg, var(--accent-green), var(--accent-amber), var(--accent-red));
      transition: width 0.2s ease;
    }

    .boost-row {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      margin-top: 10px;
    }

    .btn-boost {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      border: 1px solid var(--border-subtle);
      background: var(--bg-card-elevated);
      color: var(--text-primary);
      border-radius: var(--radius-md);
      padding: 10px;
      font-weight: 700;
      font-size: 12px;
      cursor: pointer;
    }

    .btn-main {
      width: 100%;
      border: 0;
      border-radius: var(--radius-md);
      padding: 11px;
      font-weight: 700;
      font-size: 13.5px;
      background: linear-gradient(135deg, var(--accent-cyan), var(--accent-indigo), var(--accent-purple));
      color: #ffffff;
      cursor: pointer;
      margin-top: 8px;
    }

    .btn-sec {
      width: 100%;
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-md);
      padding: 10px;
      font-weight: 700;
      font-size: 12.5px;
      background: var(--bg-card-elevated);
      color: var(--text-primary);
      cursor: pointer;
      margin-top: 8px;
    }

    .btn-disabled {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border: 0;
      border-radius: var(--radius-pill);
      padding: 8px 13px;
      font-weight: 700;
      font-size: 12px;
      background: var(--bg-card-elevated);
      color: var(--text-muted);
      cursor: not-allowed;
      flex-shrink: 0;
    }

    .btn-gram {
      border: 0;
      border-radius: var(--radius-md);
      padding: 9px 11px;
      font-weight: 800;
      font-size: 11.5px;
      background: linear-gradient(135deg, var(--accent-cyan), #0284c7);
      color: #041018;
      cursor: pointer;
      flex-shrink: 0;
      min-width: 94px;
    }

    .btn-usdt {
      border: 0;
      border-radius: var(--radius-md);
      padding: 9px 11px;
      font-weight: 800;
      font-size: 11.5px;
      background: linear-gradient(135deg, var(--accent-amber), #d97706);
      color: #170e02;
      cursor: pointer;
      flex-shrink: 0;
      min-width: 94px;
    }

    .badge {
      display: inline-flex;
      align-items: center;
      padding: 2px 8px;
      border-radius: var(--radius-pill);
      font-size: 10.5px;
      font-weight: 700;
      background: rgba(148, 163, 184, 0.14);
      color: #e2e8f0;
      margin-left: 5px;
    }

    .badge-roi {
      display: inline-flex;
      align-items: center;
      padding: 2px 8px;
      border-radius: var(--radius-pill);
      font-size: 10.5px;
      font-weight: 800;
      background: var(--accent-green-bg);
      color: #6ee7b7;
      border: 1px solid rgba(52, 211, 153, 0.35);
      margin-left: 5px;
    }

    .item-card {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      background: var(--bg-card);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-lg);
      padding: 13px 14px;
      margin-bottom: 8px;
    }

    .item-card.affordable {
      border-color: rgba(56, 189, 248, 0.45);
    }

    .item-title {
      font-weight: 700;
      font-size: 14.5px;
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 4px;
    }

    .item-desc {
      font-size: 12px;
      color: var(--text-secondary);
      margin-top: 3px;
    }

    .item-stat {
      font-size: 12px;
      color: var(--accent-cyan);
      margin-top: 4px;
    }

    .mini-prog {
      height: 4px;
      border-radius: var(--radius-pill);
      background: rgba(255, 255, 255, 0.08);
      overflow: hidden;
      margin-top: 7px;
    }

    .mini-fill {
      height: 100%;
      background: linear-gradient(90deg, var(--accent-cyan), var(--accent-green));
    }

    .input {
      width: 100%;
      background: var(--bg-card-elevated);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-md);
      padding: 10px 12px;
      color: var(--text-primary);
      font-size: 13px;
      margin-top: 7px;
      outline: none;
    }

    .input:focus {
      border-color: var(--accent-cyan);
    }

    .stat-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      margin-top: 10px;
    }

    .stat-box {
      background: var(--bg-card-elevated);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-md);
      padding: 10px 12px;
    }

    .stat-k {
      font-size: 11px;
      color: var(--text-secondary);
    }

    .stat-v {
      font-size: 15px;
      font-weight: 800;
      margin-top: 3px;
    }

    .hist-list {
      display: flex;
      flex-direction: column;
      gap: 7px;
      margin-top: 8px;
    }

    .hist-row,
    .leader-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      background: var(--bg-card-elevated);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-md);
      padding: 9px 11px;
      font-size: 12px;
    }

    .leader-row.me {
      border-color: rgba(56, 189, 248, 0.55);
      background: rgba(56, 189, 248, 0.1);
    }

    .hist-title { font-weight: 700; }
    .hist-sub { font-size: 10.5px; color: var(--text-secondary); margin-top: 2px; }
    .ok { color: var(--accent-green); }
    .warn { color: var(--accent-amber); }
    .hint { font-size: 11.5px; color: var(--text-secondary); line-height: 1.45; margin-top: 6px; }
    .ref-box {
      background: var(--bg-card-elevated);
      border: 1px dashed rgba(56, 189, 248, 0.45);
      border-radius: var(--radius-md);
      padding: 10px 12px;
      font-size: 12px;
      word-break: break-all;
      margin-top: 8px;
      color: #bae6fd;
    }

    .bottom-dock {
      position: fixed;
      left: 50%;
      bottom: 10px;
      transform: translateX(-50%);
      width: calc(100% - 20px);
      max-width: 420px;
      background: var(--bg-elev);
      backdrop-filter: blur(14px);
      border: 1px solid var(--border-subtle);
      border-radius: 22px;
      padding: 6px;
      display: grid;
      grid-template-columns: repeat(6, 1fr);
      gap: 2px;
      z-index: 20;
    }

    .bottom-dock.has-admin {
      grid-template-columns: repeat(7, 1fr);
    }

    .nav-item {
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 3px;
      padding: 7px 2px;
      border-radius: 16px;
      border: none;
      background: transparent;
      color: var(--text-secondary);
      font-size: 10.5px;
      font-weight: 500;
      cursor: pointer;
    }

    .nav-item.active {
      background: rgba(255, 255, 255, 0.08);
      color: var(--text-primary);
      font-weight: 600;
    }

    .roulette-modal {
      position: fixed;
      inset: 0;
      background: rgba(3, 6, 14, 0.85);
      backdrop-filter: blur(8px);
      display: none;
      align-items: center;
      justify-content: center;
      z-index: 60;
      padding: 14px;
    }

    .roulette-modal.open { display: flex; }

    .roulette-box {
      width: 100%;
      max-width: 420px;
      background: var(--bg-elev);
      border: 1px solid rgba(56, 189, 248, 0.38);
      border-radius: var(--radius-lg);
      padding: 15px;
    }

    .roulette-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
    }

    .roulette-title { font-weight: 800; font-size: 15px; }

    .roulette-stage {
      position: relative;
      height: 114px;
      border-radius: 15px;
      overflow: hidden;
      background: #050913;
      border: 1px solid var(--border-subtle);
    }

    .roulette-pointer {
      position: absolute;
      top: 0;
      bottom: 0;
      left: 50%;
      width: 2px;
      transform: translateX(-50%);
      background: var(--accent-amber);
      z-index: 4;
      pointer-events: none;
    }

    .roulette-track {
      display: flex;
      align-items: center;
      height: 100%;
      gap: 8px;
      padding: 0 6px;
      will-change: transform;
    }

    .reel-card {
      width: 92px;
      height: 90px;
      border-radius: 13px;
      flex-shrink: 0;
      background: var(--bg-card-elevated);
      border: 1px solid var(--border-subtle);
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      padding: 6px;
    }

    .reel-card.rare {
      border-color: rgba(168, 85, 247, 0.6);
    }

    .reel-card.won {
      border-color: var(--accent-green);
      transform: scale(1.04);
    }

    .reel-icon { font-size: 16px; font-weight: 800; line-height: 1.1; }
    .reel-label { font-size: 10px; font-weight: 700; margin-top: 5px; line-height: 1.2; }
    .roulette-result { text-align: center; margin-top: 11px; min-height: 20px; font-size: 13px; font-weight: 800; color: var(--accent-cyan); }

    .row-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-top: 8px; }
    .btn-approve {
      border: 0; border-radius: 10px; padding: 7px 9px; font-weight: 800; font-size: 11px;
      background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.45); cursor: pointer;
    }
    .btn-reject {
      border: 0; border-radius: 10px; padding: 7px 9px; font-weight: 800; font-size: 11px;
      background: rgba(251, 113, 133, 0.2); color: #fda4af; border: 1px solid rgba(251, 113, 133, 0.45); cursor: pointer;
    }
  </style>
</head>
<body>
  <svg width="0" height="0" style="position:absolute;visibility:hidden" aria-hidden="true">
    <defs>
      <g id="ic-gem" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
        <path d="M6 3h12l4 6-10 12L2 9l4-6z" />
        <path d="M2 9h20M12 21L8.5 9 12 3l3.5 6L12 21z" />
      </g>
      <g id="ic-cpu" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
        <rect x="7" y="7" width="10" height="10" rx="2" />
        <path d="M9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4" />
      </g>
      <g id="ic-target" fill="none" stroke="currentColor" stroke-width="1.8">
        <circle cx="12" cy="12" r="9" />
        <circle cx="12" cy="12" r="5" />
        <circle cx="12" cy="12" r="1.5" fill="currentColor" />
      </g>
      <g id="ic-shield" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
        <path d="M12 3l8 3.5v5.5c0 5-3.4 8.7-8 10-4.6-1.3-8-5-8-10V6.5L12 3z" />
      </g>
      <g id="ic-wallet" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
        <rect x="3" y="6" width="18" height="13" rx="2.5" />
        <path d="M16 12.5h5v2h-5z" />
      </g>
      <g id="ic-user" fill="none" stroke="currentColor" stroke-width="1.8">
        <circle cx="12" cy="8" r="4" />
        <path d="M5 20a7 7 0 0 1 14 0" />
      </g>
      <g id="ic-users" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
        <circle cx="9" cy="7" r="4" />
        <path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75" />
      </g>
      <g id="ic-flame" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M12 3c.132 0 .263 0 .393 0a7.5 7.5 0 0 0 7.92 12.446a9 9 0 1 1 -8.313 -12.454z" />
      </g>
      <g id="ic-spark" fill="currentColor">
        <path d="M12 2l2.2 6.8L21 11l-6.8 2.2L12 20l-2.2-6.8L3 11l6.8-2.2L12 2z" />
      </g>
      <g id="ic-bolt" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z" />
      </g>
      <g id="ic-rocket" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z" />
        <path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z" />
      </g>
    </defs>
  </svg>

  <main class="app">
    <header class="topbar">
      <div class="topbar-left">
        <span class="avatar" id="avatarBox" aria-hidden="true">
          <span id="avatarFallback"><svg width="24" height="24" viewBox="0 0 24 24"><use href="#ic-gem" /></svg></span>
          <img id="avatarImg" style="display:none;" alt="" />
        </span>
        <div style="min-width:0;">
          <div class="app-title" id="userName">BOT TOKEN</div>
          <div class="status-row">
            <span class="status-dot"></span>
            <span id="saveStatus">GRAM MINER</span>
          </div>
        </div>
      </div>
    </header>

    <section class="card profile-card">
      <div class="profile-left">
        <div class="profile-meta">
          <div class="rank-line">
            <span class="leaf"><svg width="14" height="14" viewBox="0 0 24 24"><use href="#ic-spark" /></svg></span>
            <span id="rankLabel">Стажёр</span>
            <span class="muted">•</span>
            <span>Онлайн</span>
          </div>
        </div>
      </div>
      <div class="ref-pill">
        <svg width="16" height="16" viewBox="0 0 24 24"><use href="#ic-users" /></svg>
        <span id="refCounter">0 / 15</span>
      </div>
    </section>

    <section class="hot-banner" id="hotBanner">
      <div class="hot-left">
        <span class="hot-flame" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24"><use href="#ic-flame" /></svg>
        </span>
        <span id="hhTitle">Следующий горячий час</span>
      </div>
      <span class="hot-timer" id="hhTimer">8м 14с</span>
    </section>

    <div class="pending-banner" id="pendingInvoiceBox">
      <span id="pendingInvoiceText">Есть неоплаченный счёт</span>
      <button class="claim-btn" style="padding:7px 14px; font-size:12px;" id="checkInvoiceBtn" type="button">Проверить</button>
    </div>

    <!-- Главная вкладка: Задачи / Майн -->
    <div class="panel active" id="panel-quests">
      <section class="streak-card" aria-label="Ежедневная серия">
        <div class="streak-header">
          <div>
            <h1 class="streak-title" id="streakTitle">Серия: 1 дн. (День 1/7)</h1>
            <p class="streak-subtitle">Награда дня: <strong id="streakReward">+0.000015 GRAM</strong></p>
          </div>
          <button class="claim-btn" id="claimStreakBtn" type="button">Забрать</button>
        </div>

        <div class="streak-scroll-wrap">
          <div class="streak-track" id="streakTrack"></div>
        </div>

        <div class="streak-footer">
          <span>Листайте дни Д1–Д7</span>
          <div class="streak-dots" aria-hidden="true">
            <span class="streak-dot active"></span>
            <span class="streak-dot"></span>
            <span class="streak-dot"></span>
            <span class="streak-dot"></span>
          </div>
        </div>
      </section>

      <section class="card mine-hero" id="mineWrap">
        <span class="balance-label">Баланс GRAM</span>
        <div class="balance-value" id="balanceDisplay">0.000000</div>
        <div style="font-size:12px; color:var(--text-secondary);" class="mono">
          <span id="tapRate">+0.00000005</span>/тап • <span id="autoRate">+0.00000001</span>/с
        </div>
        <div class="mine-ring-wrap">
          <div class="mine-ring"></div>
          <button class="mine-btn" id="mineBtn" type="button">
            <svg width="32" height="32" viewBox="0 0 24 24"><use href="#ic-gem" /></svg>
            <span style="font-size:12px;font-weight:700;letter-spacing:0.04em;">ТАП</span>
            <span class="mono" style="font-size:10px;color:#7dd3fc;" id="mineSub">+0.00000005</span>
          </button>
        </div>
        <div style="width:100%;">
          <div class="bar-top">
            <span>Энергия</span>
            <span class="mono" id="energyText">1000 / 1000</span>
          </div>
          <div class="bar"><div class="fill" id="energyFill" style="width:100%;"></div></div>
          <div class="boost-row">
            <button class="btn-boost mono" id="refillBtn" type="button">Заряд (5м)</button>
            <button class="btn-boost mono" id="turboBtn" type="button">Турбо x3 (10м)</button>
          </div>
        </div>
      </section>

      <section class="card" id="surgeBanner">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:10px;">
          <div>
            <div style="font-weight:700; font-size:14px;" id="surgeTitle">Мониторинг потока ядра</div>
            <div class="hint mono" id="surgeSub">Следующий выброс через 60с</div>
          </div>
          <button class="claim-btn" style="padding:8px 14px; font-size:12px; display:none;" id="claimSurgeBtn" type="button">Забрать</button>
        </div>
      </section>

      <section class="card">
        <div class="bar-top">
          <span id="heatTitle">Нагрев ядра: 0%</span>
          <span class="mono" style="color:var(--accent-amber);" id="heatMultText">Множитель: 1.00x</span>
        </div>
        <div class="bar"><div class="fill-heat" id="heatFill" style="width:0%;"></div></div>
        <button class="btn-sec" id="coolCoreBtn" type="button">Охладить ядро (150 энергии)</button>
      </section>

      <section class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <span style="font-weight:700; font-size:14px;" id="bossTitle">Рейд на босса</span>
          <span class="badge mono" id="bossRewardBadge">+0.000800 GRAM</span>
        </div>
        <div class="bar-top" style="margin-top:7px;">
          <span class="mono" id="bossHpText">HP: 0 / 0</span>
          <span class="mono" id="bossContribText">Ваш урон: 0</span>
        </div>
        <div class="bar"><div class="fill-hp" id="bossHpFill" style="width:100%;"></div></div>
        <button class="btn-main" id="claimBossBtn" style="display:none;" type="button">Забрать награду за босса</button>
      </section>

      <section class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:10px;">
          <div>
            <div style="font-size:12px; color:var(--text-secondary);">Офлайн-сейф (до 6ч)</div>
            <div class="mono" style="font-size:16px; font-weight:800; margin-top:3px;" id="vaultAmount">0.00000000 GRAM</div>
          </div>
          <button class="claim-btn" style="padding:8px 14px; font-size:12px;" id="claimVaultBtn" type="button">Собрать</button>
        </div>
      </section>

      <section class="card">
        <h2 class="cycles-title">Циклы заданий</h2>
        <p class="cycles-meta" id="questPeriodsInfo">
          День: 2026-12-04 <span class="dot">•</span> Неделя: 2026-W49 <span class="dot">•</span> Месяц: 2026-12
        </p>
      </section>

      <h2 class="section-heading">Ежедневные задания</h2>
      <div id="dailyQuestsList"></div>

      <h2 class="section-heading">Еженедельные задания</h2>
      <div id="weeklyQuestsList"></div>

      <h2 class="section-heading">Ежемесячные задания</h2>
      <div id="monthlyQuestsList"></div>
    </div>

    <!-- Вкладка: Ферма -->
    <div class="panel" id="panel-farm">
      <section class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:10px;">
          <div>
            <div style="font-weight:700; font-size:15px;">Колесо активности</div>
            <div class="hint mono" id="wheelStat">Прогресс: 0 / 50 кликов</div>
          </div>
          <button class="btn-disabled mono" id="spinWheelBtn" type="button">Крутить</button>
        </div>
      </section>

      <h2 class="section-heading">Кейсы за GRAM</h2>
      <div id="casesList"></div>

      <h2 class="section-heading">Прокачка клика и энергии</h2>
      <div id="clickUpgradesList"></div>

      <h2 class="section-heading">Автомайнеры</h2>
      <div id="gramMinersList"></div>

      <h2 class="section-heading">Серверы за USDT (Crypto Pay)</h2>
      <div id="usdtServersList"></div>

      <section class="card">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span style="font-weight:700; font-size:15px;">Престиж ядра</span>
          <span class="badge mono" id="prestigeBadge">Ур. 0 (x1.00)</span>
        </div>
        <div class="hint">Сбрасывает GRAM-баланс и GRAM-уровни ради постоянного множителя добычи (серверы за USDT сохраняются).</div>
        <div class="hint mono" id="prestigeReq">Требуется: 10000 кликов и 0.005 GRAM</div>
        <button class="btn-sec" id="prestigeBtn" type="button">Активировать Престиж</button>
      </section>
    </div>

    <!-- Вкладка: Группы -->
    <div class="panel" id="panel-groups">
      <section class="card" id="noGroupCard">
        <div style="font-weight:700; font-size:16px;">Группы майнеров</div>
        <div class="hint">Создайте группу или вступите по ID, чтобы копить общий рейтинг, дарить энергию и передавать GRAM/серверы.</div>
        <input class="input" id="newGroupName" type="text" maxlength="40" placeholder="Название новой группы (2–40 символов)" />
        <button class="btn-main" id="createGroupBtn" type="button">Создать группу</button>
        <input class="input mono" id="joinGroupId" type="number" placeholder="ID группы для вступления" />
        <button class="btn-sec" id="joinGroupBtn" type="button">Вступить в группу</button>
      </section>

      <section class="card" id="hasGroupCard" style="display:none;">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span style="font-weight:700; font-size:16px;" id="groupTitleBox">Группа</span>
          <span class="badge mono" id="groupIdBadge">ID #0</span>
        </div>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-k">Участников</div><div class="stat-v mono" id="grpMembersCount">0</div></div>
          <div class="stat-box"><div class="stat-k">Баланс группы</div><div class="stat-v mono" id="grpTotalBal">0.00000000</div></div>
          <div class="stat-box"><div class="stat-k">Кликов группы</div><div class="stat-v mono" id="grpTotalTaps">0</div></div>
          <div class="stat-box"><div class="stat-k">Роль</div><div class="stat-v" id="grpRole">Участник</div></div>
        </div>
        <div class="card" style="margin-top:10px; background:var(--bg-card-elevated);">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
            <div>
              <div style="font-weight:700; font-size:13.5px;">Цель группы на неделю (10 000 тапов)</div>
              <div class="hint mono" id="grpQuestProg">0 / 10000 • +0.0005 GRAM</div>
            </div>
            <button class="btn-disabled mono" id="claimGrpQuestBtn" type="button">0/10000</button>
          </div>
        </div>
        <button class="btn-sec" id="leaveGroupBtn" type="button">Выйти из группы</button>
      </section>

      <section class="card" id="groupTradeCard" style="display:none;">
        <div style="font-weight:700; font-size:15px;">Передачи внутри группы</div>
        <div class="hint">Комиссия на перевод GRAM — 5%.</div>
        <select class="input" id="tradeRecipientSelect"></select>
        <button class="btn-sec" id="sendSparkBtn" type="button">Подарить +250 энергии</button>
        <input class="input mono" id="sendGramAmount" type="number" step="0.000001" placeholder="Сумма GRAM для перевода" />
        <button class="btn-gram" style="width:100%; margin-top:7px;" id="sendGramBtn" type="button">Перевести GRAM (-5%)</button>
        <select class="input" id="sendServerSelect"></select>
        <button class="btn-usdt" style="width:100%; margin-top:7px;" id="sendServerBtn" type="button">Передать 1 сервер</button>
        <div class="sec-title">Журнал передач</div>
        <div class="hist-list" id="groupTransfersList"><div class="hint">Обменов пока нет.</div></div>
      </section>

      <section class="card" id="groupMembersCard" style="display:none;">
        <div style="font-weight:700; font-size:15px;">Участники группы</div>
        <div class="hist-list" id="groupMembersList"></div>
      </section>
    </div>

    <!-- Вкладка: Вывод -->
    <div class="panel" id="panel-ref">
      <section class="card">
        <div style="font-weight:700; font-size:16px;">Реферальная программа</div>
        <div class="hint">Пригласите минимум <b>15 друзей</b> и откройте доступ к выводу (входной платёж <b>1.5 USDT</b>).</div>
        <div class="ref-box mono" id="refLinkBox">Загрузка ссылки...</div>
        <button class="btn-main" id="copyRefBtn" type="button">Скопировать ссылку</button>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-k">Приглашено</div><div class="stat-v mono" id="refCountBox">0 / 15</div></div>
          <div class="stat-box"><div class="stat-k">Доступ к выводу</div><div class="stat-v" id="unlockStatusBox">Закрыт</div></div>
        </div>
        <button class="btn-main" id="unlockWithdrawBtn" style="display:none;" type="button">Открыть вывод (1.5 USDT)</button>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:15px;">Реферальные этапы</div>
        <div class="hist-list" id="milestonesList"></div>
        <div class="sec-title">Ваши рефералы</div>
        <div class="hist-list" id="friendsList"><div class="hint">Пока нет приглашённых друзей.</div></div>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:16px;">Пополнение и вывод GRAM</div>
        <div class="hint mono" id="withdrawInfo">Минимум для вывода: 0.01 GRAM • Курс: 1 GRAM ≈ 1.00 USDT</div>
        <div class="sec-title">Пополнить баланс GRAM</div>
        <input class="input mono" id="depositGramInput" type="number" step="0.001" placeholder="Сколько GRAM пополнить (например, 0.05)" />
        <button class="btn-gram" style="width:100%; margin-top:7px;" id="cryptoPayDepositBtn" type="button">Пополнить через Crypto Pay</button>
        <input class="input mono" id="manualTxHashInput" type="text" placeholder="TX hash / комментарий перевода" />
        <button class="btn-sec" id="manualDepositBtn" type="button">Отправить заявку на пополнение</button>
        <div class="sec-title">Вывести GRAM</div>
        <input class="input mono" id="withdrawAmount" type="number" step="0.001" placeholder="Сумма GRAM (мин. 0.01)" />
        <input class="input mono" id="withdrawDest" type="text" placeholder="Кошелёк или @username" />
        <button class="btn-main" id="withdrawBtn" type="button">Отправить заявку на вывод</button>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:15px;">История операций</div>
        <div class="sec-title">Пополнения</div>
        <div class="hist-list" id="depositsHistory"><div class="hint">Пополнений пока нет.</div></div>
        <div class="sec-title">Выводы</div>
        <div class="hist-list" id="withdrawalsHistory"><div class="hint">Заявок на вывод пока нет.</div></div>
      </section>
    </div>

    <!-- Вкладка: Профиль -->
    <div class="panel" id="panel-profile">
      <section class="card">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span style="font-weight:700; font-size:16px;">Профиль и статистика</span>
          <span class="badge" id="minerRankBadge">Стажёр</span>
        </div>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-k">Баланс</div><div class="stat-v mono" id="profBalance">0.00000000</div></div>
          <div class="stat-box"><div class="stat-k">Место в топе</div><div class="stat-v mono" id="profRank">#1</div></div>
          <div class="stat-box"><div class="stat-k">Всего кликов</div><div class="stat-v mono" id="profTaps">0</div></div>
          <div class="stat-box"><div class="stat-k">Серия дней</div><div class="stat-v mono" id="profStreak">1 дн.</div></div>
          <div class="stat-box"><div class="stat-k">Пополнено GRAM</div><div class="stat-v mono" id="profDeposited">0.000000</div></div>
          <div class="stat-box"><div class="stat-k">Выведено GRAM</div><div class="stat-v mono" id="profWithdrawn">0.000000</div></div>
        </div>
        <div class="hint mono" id="profGapNext">До следующего места в топе: 0.00000000 GRAM</div>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:15px;">Топ-15 игроков по балансу GRAM</div>
        <div class="hist-list" id="leaderboardList"></div>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:15px;">Недельный турнир по кликам (Топ-10)</div>
        <div class="hist-list" id="weeklyLeaderboardList"></div>
      </section>
    </div>

    <!-- Вкладка: Админ -->
    <div class="panel" id="panel-admin">
      <section class="card">
        <div style="font-weight:700; font-size:16px;">Панель администратора</div>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-k">Игроков</div><div class="stat-v mono" id="admTotalUsers">0</div></div>
          <div class="stat-box"><div class="stat-k">Групп</div><div class="stat-v mono" id="admTotalGroups">0</div></div>
          <div class="stat-box"><div class="stat-k">Сумма GRAM</div><div class="stat-v mono" id="admTotalBal">0</div></div>
          <div class="stat-box"><div class="stat-k">Всего кликов</div><div class="stat-v mono" id="admTotalTaps">0</div></div>
        </div>
        <button class="btn-sec" id="admBackupBtn" type="button">Создать бэкап БД в Telegram</button>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:15px;">Управление балансом игрока</div>
        <input class="input mono" id="admTargetUid" type="number" placeholder="Telegram ID игрока" />
        <button class="btn-sec" id="admLookupBtn" type="button">Найти игрока</button>
        <div class="hint mono" id="admUserInfo">Игрок не выбран</div>
        <input class="input mono" id="admAmountInput" type="number" step="0.000001" placeholder="Сумма GRAM (например, 0.01 или -0.005)" />
        <div class="row-3">
          <button class="btn-gram" id="admAddBalBtn" type="button">+ Добавить</button>
          <button class="btn-usdt" id="admSetBalBtn" type="button">= Задать</button>
          <button class="btn-reject" id="admZeroBalBtn" type="button">Обнулить</button>
        </div>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:15px;">Заявки на пополнение GRAM</div>
        <div class="hist-list" id="admDepositsList"><div class="hint">Заявок нет.</div></div>
      </section>

      <section class="card">
        <div style="font-weight:700; font-size:15px;">Заявки на вывод GRAM</div>
        <div class="hist-list" id="admWithdrawalsList"><div class="hint">Заявок нет.</div></div>
      </section>
    </div>
  </main>

  <nav class="bottom-dock" id="tabsBar" aria-label="Навигация">
    <button class="nav-item" data-tab="quests" data-focus="mine" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-gem" /></svg>
      <span>Майн</span>
    </button>
    <button class="nav-item" data-tab="farm" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-cpu" /></svg>
      <span>Ферма</span>
    </button>
    <button class="nav-item active" data-tab="quests" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-target" /></svg>
      <span>Задачи</span>
    </button>
    <button class="nav-item" data-tab="groups" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-shield" /></svg>
      <span>Группы</span>
    </button>
    <button class="nav-item" data-tab="ref" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-wallet" /></svg>
      <span>Вывод</span>
    </button>
    <button class="nav-item" data-tab="profile" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-user" /></svg>
      <span>Профиль</span>
    </button>
    <button class="nav-item" id="adminTabBtn" data-tab="admin" style="display:none;" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-cpu" /></svg>
      <span>Админ</span>
    </button>
  </nav>

  <div class="roulette-modal" id="rouletteModal">
    <div class="roulette-box">
      <div class="roulette-head">
        <div class="roulette-title" id="rouletteTitle">Рулетка</div>
        <button class="btn-sec" style="width:auto; margin:0; padding:5px 10px;" id="closeRouletteBtn" type="button">Закрыть</button>
      </div>
      <div class="roulette-stage">
        <div class="roulette-pointer"></div>
        <div class="roulette-track" id="rouletteTrack"></div>
      </div>
      <div class="roulette-result mono" id="rouletteResult">Вращение...</div>
    </div>
  </div>

  <script>
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    if (tg) { tg.ready(); tg.expand(); }

    const initData = tg ? (tg.initData || "") : "";
    const tgUser = tg && tg.initDataUnsafe ? tg.initDataUnsafe.user : null;

    let state = null;
    let pendingTaps = 0;
    let tapTimer = null;
    let isSpinning = false;
    let lastInvoiceId = localStorage.getItem("gram_last_invoice_id") || "";
    let lastInvoiceLabel = localStorage.getItem("gram_last_invoice_label") || "";

    const CASE_REELS = {
      scout_crate: [
        { icon: "GRAM", label: "+0.00006 GRAM", rare: false },
        { icon: "NRG", label: "Полный заряд", rare: false },
        { icon: "CRIT", label: "+0.00025 GRAM", rare: true },
        { icon: "TAP+", label: "+0.00000002/тап", rare: false },
      ],
      reactor_crate: [
        { icon: "GRAM", label: "+0.00030 GRAM", rare: false },
        { icon: "JACK", label: "+0.00120 GRAM", rare: true },
        { icon: "AUTO", label: "+0.00000001/с", rare: true },
        { icon: "CORE", label: "+0.00000006/тап", rare: false },
      ],
    };
    const WHEEL_REELS = [
      { icon: "GRAM", label: "+0.00004 GRAM", rare: false },
      { icon: "NRG", label: "+300 энергии", rare: false },
      { icon: "x3", label: "Турбо 45с", rare: true },
      { icon: "BIG", label: "+0.00015 GRAM", rare: true },
      { icon: "COOL", label: "Охлаждение", rare: false },
    ];

    function notify(msg) {
      if (tg && tg.showPopup) {
        try { tg.showPopup({ title: "Gram Miner", message: msg, buttons: [{ type: "ok" }] }); return; } catch (e) {}
      }
      alert(msg);
    }

    function fmtNum(v, d = 8) { return Number(v || 0).toFixed(d); }
    function fmtTime(sec) {
      sec = Math.max(0, Math.floor(sec || 0));
      const m = Math.floor(sec / 60), s = sec % 60;
      return m > 0 ? `${m}м ${s}с` : `${s}с`;
    }

    async function api(path, body = {}) {
      const res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, ...body }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Ошибка запроса");
      return data;
    }

    function setPendingInvoice(invoiceId, label) {
      lastInvoiceId = invoiceId || "";
      lastInvoiceLabel = label || "";
      if (lastInvoiceId) {
        localStorage.setItem("gram_last_invoice_id", lastInvoiceId);
        localStorage.setItem("gram_last_invoice_label", lastInvoiceLabel);
      } else {
        localStorage.removeItem("gram_last_invoice_id");
        localStorage.removeItem("gram_last_invoice_label");
      }
      renderPendingInvoiceBanner();
    }

    function renderPendingInvoiceBanner() {
      const box = document.getElementById("pendingInvoiceBox");
      const txt = document.getElementById("pendingInvoiceText");
      if (!lastInvoiceId) { box.style.display = "none"; return; }
      box.style.display = "flex";
      txt.textContent = `Счёт: ${lastInvoiceLabel || lastInvoiceId}`;
    }

    function initUserHeader() {
      const nameEl = document.getElementById("userName");
      const fbEl = document.getElementById("avatarFallback");
      const imgEl = document.getElementById("avatarImg");
      if (tgUser) {
        const fullName = [tgUser.first_name, tgUser.last_name].filter(Boolean).join(" ") || tgUser.username || "BOT TOKEN";
        nameEl.textContent = fullName;
        if (tgUser.photo_url) {
          imgEl.src = tgUser.photo_url;
          imgEl.style.display = "block";
          fbEl.style.display = "none";
        } else {
          fbEl.textContent = fullName.slice(0, 2).toUpperCase();
        }
      }
    }

    function playRouletteAnimation(title, reels, resultText, onDone) {
      const modal = document.getElementById("rouletteModal");
      const titleEl = document.getElementById("rouletteTitle");
      const track = document.getElementById("rouletteTrack");
      const resEl = document.getElementById("rouletteResult");
      const closeBtn = document.getElementById("closeRouletteBtn");

      isSpinning = true;
      closeBtn.disabled = true;
      titleEl.textContent = title;
      resEl.textContent = "Крутим барабан...";
      track.style.transition = "none";
      track.style.transform = "translateX(0px)";
      track.innerHTML = "";

      const totalCards = 28;
      const winIndex = 22;
      const winCardData = { icon: "WIN", label: resultText, rare: true };
      const cards = [];
      for (let i = 0; i < totalCards; i++) {
        const item = i === winIndex ? winCardData : reels[i % reels.length];
        const el = document.createElement("div");
        el.className = "reel-card" + (item.rare ? " rare" : "");
        el.innerHTML = `<div class="reel-icon mono">${item.icon}</div><div class="reel-label">${item.label}</div>`;
        track.appendChild(el);
        cards.push(el);
      }
      modal.classList.add("open");

      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          const stageWidth = track.parentElement.clientWidth || 360;
          const cardStep = 100;
          const targetCenter = winIndex * cardStep + 46;
          const offset = Math.max(0, targetCenter - stageWidth / 2);
          track.style.transition = "transform 2.1s cubic-bezier(0.12, 0.82, 0.2, 1)";
          track.style.transform = `translateX(-${offset}px)`;
        });
      });

      setTimeout(() => {
        if (cards[winIndex]) cards[winIndex].classList.add("won");
        resEl.textContent = `Выпало: ${resultText}`;
        closeBtn.disabled = false;
        isSpinning = false;
        if (typeof onDone === "function") onDone();
      }, 2200);
    }

    document.getElementById("closeRouletteBtn").addEventListener("click", () => {
      if (!isSpinning) document.getElementById("rouletteModal").classList.remove("open");
    });

    function renderAll() {
      if (!state) return;
      document.getElementById("rankLabel").textContent = state.miner_rank.badge;
      document.getElementById("refCounter").textContent = `${state.referrals_count} / ${state.required_referrals}`;

      const adminTabBtn = document.getElementById("adminTabBtn");
      const tabsBar = document.getElementById("tabsBar");
      if (state.is_admin) {
        adminTabBtn.style.display = "flex";
        tabsBar.classList.add("has-admin");
      } else {
        adminTabBtn.style.display = "none";
        tabsBar.classList.remove("has-admin");
      }

      const hh = state.happy_hour || {};
      const hotBanner = document.getElementById("hotBanner");
      if (hh.active) {
        hotBanner.classList.add("is-hot");
        document.getElementById("hhTitle").textContent = "Горячий час (Босс x1.5, Нагрев x0.7)";
        document.getElementById("hhTimer").textContent = fmtTime(hh.seconds_left);
      } else {
        hotBanner.classList.remove("is-hot");
        document.getElementById("hhTitle").textContent = "Следующий горячий час";
        document.getElementById("hhTimer").textContent = fmtTime(hh.next_in_sec);
      }

      const pMult = (state.prestige && state.prestige.multiplier) ? state.prestige.multiplier : 1.0;
      const isTurbo = (state.boosts && state.boosts.turbo_active_left > 0);
      const turboMult = isTurbo ? (state.boosts.turbo_mult || 3) : 1;
      const heatMult = Number(state.heat_mult || 1.0);
      const effTap = state.tap_power * pMult * turboMult * heatMult;
      const effAuto = state.auto_per_sec * pMult;

      document.getElementById("balanceDisplay").textContent = fmtNum(state.balance, 6);
      document.getElementById("tapRate").textContent = `+${fmtNum(effTap, 8)}`;
      document.getElementById("autoRate").textContent = `+${fmtNum(effAuto, 8)}`;
      document.getElementById("mineSub").textContent = `+${fmtNum(effTap, 8)}${isTurbo ? " • x3" : ""}${heatMult > 1 ? ` • x${heatMult.toFixed(2)}` : ""}`;

      const surge = state.surge || {};
      const surgeBtn = document.getElementById("claimSurgeBtn");
      if (surge.active) {
        document.getElementById("surgeTitle").textContent = `Выброс ядра! +${fmtNum(surge.reward_gram, 6)} GRAM`;
        document.getElementById("surgeSub").textContent = `Окно открыто ещё ${fmtTime(surge.seconds_left)}`;
        if (surge.claimed) {
          surgeBtn.style.display = "none";
        } else {
          surgeBtn.style.display = "inline-flex";
          surgeBtn.textContent = `Забрать +${fmtNum(surge.reward_gram, 6)}`;
        }
      } else {
        surgeBtn.style.display = "none";
        document.getElementById("surgeTitle").textContent = "Мониторинг потока ядра";
        document.getElementById("surgeSub").textContent = `Следующий выброс через ${fmtTime(surge.next_in_sec)}`;
      }

      const heatVal = Number(state.heat || 0);
      document.getElementById("heatTitle").textContent = `Нагрев ядра: ${heatVal.toFixed(0)}%`;
      document.getElementById("heatMultText").textContent = `Множитель: ${heatMult.toFixed(2)}x`;
      document.getElementById("heatFill").style.width = `${Math.min(100, Math.max(0, heatVal))}%`;

      const boss = state.boss || {};
      document.getElementById("bossTitle").textContent = `Раунд #${boss.round_num || 1}: ${boss.boss_name || "Босс"}${boss.in_rage ? " • ЯРОСТЬ x2" : ""}`;
      document.getElementById("bossRewardBadge").textContent = `+${fmtNum(boss.reward_gram || 0, 6)} GRAM`;
      document.getElementById("bossHpText").textContent = `HP: ${boss.current_hp || 0} / ${boss.max_hp || 0} (${boss.hp_pct || 0}%)`;
      document.getElementById("bossContribText").textContent = `Ваш урон: ${boss.my_damage || 0} (мин. ${boss.min_contrib || 25})`;
      document.getElementById("bossHpFill").style.width = `${Math.min(100, Math.max(0, boss.hp_pct || 0))}%`;
      const claimBossBtn = document.getElementById("claimBossBtn");
      if (boss.can_claim) {
        claimBossBtn.style.display = "block";
        claimBossBtn.textContent = `Забрать награду за босса (+${fmtNum(boss.reward_gram || 0, 6)} GRAM)`;
      } else {
        claimBossBtn.style.display = "none";
      }

      const maxE = state.max_energy || 1000;
      const curE = Math.max(0, Math.min(maxE, state.energy || 0));
      document.getElementById("energyText").textContent = `${Math.floor(curE)} / ${maxE}`;
      document.getElementById("energyFill").style.width = `${(curE / maxE) * 100}%`;

      const refillBtn = document.getElementById("refillBtn");
      const turboBtn = document.getElementById("turboBtn");
      refillBtn.textContent = state.boosts.refill_cd_left > 0 ? `Заряд (${fmtTime(state.boosts.refill_cd_left)})` : "Полный заряд";
      turboBtn.textContent = state.boosts.turbo_active_left > 0
        ? `Турбо (${fmtTime(state.boosts.turbo_active_left)})`
        : (state.boosts.turbo_cd_left > 0 ? `Турбо (${fmtTime(state.boosts.turbo_cd_left)})` : "Турбо x3 (20с)");

      document.getElementById("vaultAmount").textContent = `${fmtNum(state.offline_vault, 8)} GRAM`;

      const wheel = state.activity_wheel || {};
      const spinWheelBtn = document.getElementById("spinWheelBtn");
      if (wheel.cd_left > 0) {
        document.getElementById("wheelStat").textContent = `Перезарядка: ${fmtTime(wheel.cd_left)}`;
        spinWheelBtn.className = "btn-disabled mono";
        spinWheelBtn.textContent = fmtTime(wheel.cd_left);
      } else {
        document.getElementById("wheelStat").textContent = `Кликов сегодня: ${wheel.daily_taps || 0} / ${wheel.min_daily_taps || 50}`;
        spinWheelBtn.className = wheel.ready ? "claim-btn mono" : "btn-disabled mono";
        spinWheelBtn.textContent = wheel.ready ? "Крутить" : `${wheel.daily_taps || 0}/${wheel.min_daily_taps || 50}`;
      }

      renderCases();
      renderGramUpgrades("clickUpgradesList", [
        { id: "drill_mk1", title: "Ударный бур", desc: "+0.00000005 GRAM за клик" },
        { id: "overdrive_tap", title: "Микро-импульс", desc: "+0.00000015 GRAM за клик" },
        { id: "battery_cell", title: "Батарея ядра", desc: "+200 к макс. энергии" },
      ]);
      renderGramUpgrades("gramMinersList", [
        { id: "mini_rig", title: "Автомайнер S1", desc: "+0.00000001 GRAM/сек" },
        { id: "server_rack", title: "Серверная стойка", desc: "+0.00000005 GRAM/сек и +150 энергии" },
      ]);
      renderUsdtServers();

      const pr = state.prestige || {};
      document.getElementById("prestigeBadge").textContent = `Ур. ${pr.level || 0} (x${Number(pr.multiplier || 1).toFixed(2)})`;
      document.getElementById("prestigeReq").textContent = `Нужно: ${pr.min_taps || 10000} кликов и ${pr.min_balance || 0.005} GRAM • Далее: x${Number(pr.next_multiplier || 1.15).toFixed(2)}`;
      const prBtn = document.getElementById("prestigeBtn");
      prBtn.disabled = !pr.can_prestige;
      prBtn.style.opacity = pr.can_prestige ? "1" : "0.55";

      renderStreakCalendar();
      renderQuests();
      renderGroups();
      renderReferralAndWithdraw();
      renderProfile();
      if (state.is_admin) refreshAdminData().catch(() => {});
    }

    function renderCases() {
      const box = document.getElementById("casesList");
      box.innerHTML = "";
      (state.cases || []).forEach((c) => {
        const canAfford = state.balance >= c.cost_gram;
        const row = document.createElement("div");
        row.className = "item-card" + (canAfford ? " affordable" : "");
        row.innerHTML = `
          <div>
            <div class="item-title">${c.title}</div>
            <div class="item-desc">${c.desc}</div>
          </div>
          <button class="btn-gram mono" data-case="${c.id}" type="button">Открыть<br>${fmtNum(c.cost_gram, 5)}</button>
        `;
        row.querySelector("button").addEventListener("click", () => openCase(c.id));
        box.appendChild(row);
      });
    }

    function renderGramUpgrades(containerId, list) {
      const box = document.getElementById(containerId);
      box.innerHTML = "";
      list.forEach((up) => {
        const lvl = Number((state.levels && state.levels[up.id]) || 0);
        const cost = Number((state.gram_costs && state.gram_costs[up.id]) || 0.0001);
        const pct = Math.min(100, Math.max(0, (state.balance / Math.max(1e-9, cost)) * 100));
        const isBestRoi = state.best_roi_upgrade_id === up.id;
        const row = document.createElement("div");
        row.className = "item-card" + (state.balance >= cost ? " affordable" : "");
        row.innerHTML = `
          <div style="min-width:0; flex:1;">
            <div class="item-title">${up.title} <span class="badge mono">Ур. ${lvl}</span>${isBestRoi ? '<span class="badge-roi">ТОП ROI</span>' : ""}</div>
            <div class="item-desc">${up.desc}</div>
            <div class="mini-prog"><div class="mini-fill" style="width:${pct.toFixed(1)}%;"></div></div>
          </div>
          <button class="btn-gram mono" data-up="${up.id}" type="button">${fmtNum(cost, 6)}<br>GRAM</button>
        `;
        row.querySelector("button").addEventListener("click", () => buyGramUpgrade(up.id));
        box.appendChild(row);
      });
    }

    function renderUsdtServers() {
      const box = document.getElementById("usdtServersList");
      box.innerHTML = "";
      const servers = [
        { id: "gpu_node", title: "GPU Node", price: 1.0, desc: "+0.00000020/тап, +0.00000008/с, +400 энергии" },
        { id: "blade_server", title: "Blade Server", price: 3.5, desc: "+0.00000100/тап, +0.00000030/с, +800 энергии" },
        { id: "datacenter_rack", title: "Datacenter Rack", price: 10.0, desc: "+0.00000400/тап, +0.00000120/с, +2000 энергии" },
      ];
      servers.forEach((srv) => {
        const cnt = Number((state.upgrades && state.upgrades[srv.id]) || 0);
        const row = document.createElement("div");
        row.className = "item-card";
        row.innerHTML = `
          <div>
            <div class="item-title">${srv.title} <span class="badge mono">Куплено: ${cnt}</span></div>
            <div class="item-desc">${srv.desc}</div>
          </div>
          <button class="btn-usdt mono" data-srv="${srv.id}" type="button">${srv.price.toFixed(2)}<br>USDT</button>
        `;
        row.querySelector("button").addEventListener("click", () => createServerInvoice(srv.id));
        box.appendChild(row);
      });
    }

    function renderStreakCalendar() {
      const track = document.getElementById("streakTrack");
      track.innerHTML = "";
      const slot = Number(state.streak_day_slot || 1);
      (state.streak_grid || []).forEach((d, idx) => {
        const isToday = Number(d.day) === slot;
        const tile = document.createElement("div");
        tile.className = "day-tile" + (isToday ? " is-active" : "");
        const bonusCls = idx % 3 === 0 ? "bonus-cyan" : (idx % 2 === 1 ? "bonus-green" : "");
        tile.innerHTML = `
          <span class="day-label">Д${d.day}</span>
          <span class="day-reward">+${Number(d.gram).toFixed(6).replace(/0+$/, "").replace(/\.$/, "")}</span>
          <span class="day-bonus ${bonusCls}">${d.tag || "Бонус"}</span>
        `;
        track.appendChild(tile);
      });
      document.getElementById("streakTitle").textContent = `Серия: ${state.streak_days || 1} дн. (День ${slot}/7)`;
      document.getElementById("streakReward").textContent = `+${fmtNum(state.streak_bonus_gram || 0.000015, 6)} GRAM`;
      const btn = document.getElementById("claimStreakBtn");
      if (state.streak_reward_claimed) {
        btn.className = "claim-btn claimed";
        btn.textContent = "Забрано";
        btn.disabled = true;
      } else {
        btn.className = "claim-btn";
        btn.textContent = "Забрать";
        btn.disabled = false;
      }
    }

    function renderQuests() {
      const pk = state.period_keys || {};
      document.getElementById("questPeriodsInfo").innerHTML =
        `День: ${pk.daily || "-"} <span class="dot">•</span> Неделя: ${pk.weekly || "-"} <span class="dot">•</span> Месяц: ${pk.monthly || "-"}`;
      const buckets = {
        daily: document.getElementById("dailyQuestsList"),
        weekly: document.getElementById("weeklyQuestsList"),
        monthly: document.getElementById("monthlyQuestsList"),
      };
      Object.values(buckets).forEach((b) => { b.innerHTML = ""; });
      (state.quests || []).forEach((q) => {
        const targetBox = buckets[q.period] || buckets.daily;
        const pct = Math.min(100, Math.max(0, (Number(q.progress || 0) / Math.max(1e-9, Number(q.target || 1))) * 100));
        const row = document.createElement("section");
        row.className = "card task-card";
        let rightHtml = `<span class="counter-pill">${q.progress}/${q.target}</span>`;
        if (q.claimed) rightHtml = `<span class="counter-pill">Готово</span>`;
        else if (q.completed) rightHtml = `<button class="claim-btn" style="padding:8px 14px; font-size:12px;" data-qid="${q.id}" type="button">+${fmtNum(q.reward, 5)}</button>`;
        row.innerHTML = `
          <div class="task-body">
            <h3 class="task-title">${q.title}</h3>
            <p class="task-desc">${q.desc}</p>
            <p class="task-reward-line">Прогресс: ${q.progress} / ${q.target} • Награда: +${fmtNum(q.reward, 5)} GRAM</p>
            <div class="progress-bar"><div class="progress-fill" style="width:${pct.toFixed(1)}%;"></div></div>
          </div>
          ${rightHtml}
        `;
        const b = row.querySelector("button[data-qid]");
        if (b) b.addEventListener("click", () => claimQuest(q.id));
        targetBox.appendChild(row);
      });
    }

    function renderGroups() {
      const grp = state.group;
      const noGrp = document.getElementById("noGroupCard");
      const hasGrp = document.getElementById("hasGroupCard");
      const tradeCard = document.getElementById("groupTradeCard");
      const memCard = document.getElementById("groupMembersCard");
      if (!grp) {
        noGrp.style.display = "block";
        hasGrp.style.display = "none";
        tradeCard.style.display = "none";
        memCard.style.display = "none";
        return;
      }
      noGrp.style.display = "none";
      hasGrp.style.display = "block";
      tradeCard.style.display = "block";
      memCard.style.display = "block";

      document.getElementById("groupTitleBox").textContent = grp.name;
      document.getElementById("groupIdBadge").textContent = `ID #${grp.id}`;
      document.getElementById("grpMembersCount").textContent = String(grp.members_count || 0);
      document.getElementById("grpTotalBal").textContent = fmtNum(grp.total_balance_gram || 0, 8);
      document.getElementById("grpTotalTaps").textContent = String(grp.total_taps || 0);
      document.getElementById("grpRole").textContent = Number(grp.owner_id) === Number(state.user_id) ? "Создатель" : "Участник";

      const gq = grp.group_quest || {};
      document.getElementById("grpQuestProg").textContent = `${gq.progress || 0} / ${gq.target || 10000} • +${fmtNum(gq.reward || 0.0005, 4)} GRAM`;
      const gqBtn = document.getElementById("claimGrpQuestBtn");
      if (gq.claimed) {
        gqBtn.className = "btn-disabled mono"; gqBtn.textContent = "Получено"; gqBtn.disabled = true;
      } else if (gq.completed) {
        gqBtn.className = "claim-btn mono"; gqBtn.textContent = "Забрать"; gqBtn.disabled = false;
      } else {
        gqBtn.className = "btn-disabled mono"; gqBtn.textContent = `${gq.progress || 0}/${gq.target || 10000}`; gqBtn.disabled = true;
      }

      const sparkBtn = document.getElementById("sendSparkBtn");
      sparkBtn.textContent = grp.spark_cd_left > 0
        ? `Подарить +250 энергии (${fmtTime(grp.spark_cd_left)})`
        : "Подарить +250 энергии";

      const recSel = document.getElementById("tradeRecipientSelect");
      recSel.innerHTML = "";
      (grp.members || []).filter((m) => !m.is_me).forEach((m) => {
        const opt = document.createElement("option");
        opt.value = String(m.user_id);
        opt.textContent = `${m.name} (#${m.user_id})`;
        recSel.appendChild(opt);
      });
      if (!recSel.options.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "В группе пока нет других участников";
        recSel.appendChild(opt);
      }

      const srvSel = document.getElementById("sendServerSelect");
      srvSel.innerHTML = "";
      (state.my_servers || []).forEach((s) => {
        const opt = document.createElement("option");
        opt.value = s.id;
        opt.textContent = `${s.title} (доступно: ${s.count})`;
        srvSel.appendChild(opt);
      });
      if (!srvSel.options.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "Нет доступных серверов для передачи";
        srvSel.appendChild(opt);
      }

      const memBox = document.getElementById("groupMembersList");
      memBox.innerHTML = "";
      (grp.members || []).forEach((m, idx) => {
        const row = document.createElement("div");
        row.className = "leader-row" + (m.is_me ? " me" : "");
        row.innerHTML = `
          <div>
            <div class="hist-title">#${idx + 1} ${m.name} ${m.rank_badge || ""}</div>
            <div class="hist-sub mono">Тапов всего: ${m.total_taps} • За неделю: ${m.weekly_taps}</div>
          </div>
          <div class="mono" style="font-weight:800; color:var(--accent-cyan);">${fmtNum(m.balance, 6)}</div>
        `;
        memBox.appendChild(row);
      });

      const trBox = document.getElementById("groupTransfersList");
      if (!grp.transfers || !grp.transfers.length) {
        trBox.innerHTML = '<div class="hint">Обменов пока нет.</div>';
      } else {
        trBox.innerHTML = "";
        grp.transfers.forEach((tr) => {
          const row = document.createElement("div");
          row.className = "hist-row";
          row.innerHTML = `<div class="hist-title mono">${tr.desc}</div>`;
          trBox.appendChild(row);
        });
      }
    }

    function renderReferralAndWithdraw() {
      const botUsername = (tg && tg.initDataUnsafe && tg.initDataUnsafe.receiver && tg.initDataUnsafe.receiver.username) || "gram_miner_bot";
      document.getElementById("refLinkBox").textContent = `https://t.me/${botUsername}?start=ref_${state.user_id}`;
      document.getElementById("refCountBox").textContent = `${state.referrals_count} / ${state.required_referrals}`;
      const unlockEl = document.getElementById("unlockStatusBox");
      const unlockBtn = document.getElementById("unlockWithdrawBtn");
      if (state.withdraw_unlocked) {
        unlockEl.textContent = "Открыт"; unlockEl.className = "stat-v ok"; unlockBtn.style.display = "none";
      } else {
        unlockEl.textContent = "Закрыт"; unlockEl.className = "stat-v warn";
        unlockBtn.style.display = state.referrals_count >= state.required_referrals ? "block" : "none";
      }

      const msBox = document.getElementById("milestonesList");
      msBox.innerHTML = "";
      ((state.referrals_details && state.referrals_details.milestones) || []).forEach((m) => {
        const row = document.createElement("div");
        row.className = "item-card";
        let btnHtml = `<button class="btn-disabled mono" disabled type="button">${state.referrals_count}/${m.target}</button>`;
        if (m.claimed) btnHtml = `<button class="btn-disabled mono" disabled type="button">Получено</button>`;
        else if (m.completed) btnHtml = `<button class="claim-btn mono" style="padding:8px 14px; font-size:12px;" data-ms="${m.id}" type="button">Забрать</button>`;
        row.innerHTML = `
          <div>
            <div class="item-title">${m.title} (${m.target} реф.)</div>
            <div class="item-desc mono">${m.label}</div>
          </div>
          ${btnHtml}
        `;
        const b = row.querySelector("button[data-ms]");
        if (b) b.addEventListener("click", () => claimRefMilestone(m.id));
        msBox.appendChild(row);
      });

      const frBox = document.getElementById("friendsList");
      const friends = (state.referrals_details && state.referrals_details.friends) || [];
      if (!friends.length) {
        frBox.innerHTML = '<div class="hint">Пока нет приглашённых друзей.</div>';
      } else {
        frBox.innerHTML = "";
        friends.forEach((fr) => {
          const row = document.createElement("div");
          row.className = "hist-row";
          row.innerHTML = `<div class="hist-title">${fr.name}</div><div class="mono" style="color:var(--accent-cyan);">${fr.total_taps} тапов</div>`;
          frBox.appendChild(row);
        });
      }

      const rate = Number(state.gram_to_pay_asset_rate || 1.0);
      document.getElementById("withdrawInfo").textContent = `Минимум для вывода: ${state.min_withdraw} GRAM • Курс: 1 GRAM ≈ ${rate.toFixed(4)} USDT`;

      const depBox = document.getElementById("depositsHistory");
      if (!state.deposits || !state.deposits.length) {
        depBox.innerHTML = '<div class="hint">Пополнений пока нет.</div>';
      } else {
        depBox.innerHTML = "";
        state.deposits.forEach((d) => {
          const isPaid = d.status === "paid";
          const row = document.createElement("div");
          row.className = "hist-row";
          row.innerHTML = `
            <div>
              <div class="hist-title">${d.label}</div>
              <div class="hist-sub mono">${Number(d.amount_usdt || 0).toFixed(2)} USDT</div>
            </div>
            <div class="mono ${isPaid ? "ok" : "warn"}">${isPaid ? "Оплачено" : "Ожидает"}</div>
          `;
          depBox.appendChild(row);
        });
      }

      const wdBox = document.getElementById("withdrawalsHistory");
      if (!state.withdrawals || !state.withdrawals.length) {
        wdBox.innerHTML = '<div class="hint">Заявок на вывод пока нет.</div>';
      } else {
        wdBox.innerHTML = "";
        state.withdrawals.forEach((w) => {
          const st = w.status === "approved" ? '<span class="ok">Одобрено</span>' : (w.status === "rejected" ? '<span style="color:var(--accent-red);">Отклонено</span>' : '<span class="warn">На проверке</span>');
          const row = document.createElement("div");
          row.className = "hist-row";
          row.innerHTML = `
            <div>
              <div class="hist-title mono">${fmtNum(w.amount_gram, 6)} GRAM</div>
              <div class="hist-sub mono">${w.destination}</div>
            </div>
            <div class="mono">${st}</div>
          `;
          wdBox.appendChild(row);
        });
      }
    }

    function renderProfile() {
      const gs = state.global_stats || {};
      document.getElementById("minerRankBadge").textContent = state.miner_rank.badge;
      document.getElementById("profBalance").textContent = fmtNum(state.balance, 8);
      document.getElementById("profRank").textContent = `#${gs.my_rank || 1} / ${gs.total_users || 1}`;
      document.getElementById("profTaps").textContent = String(state.total_taps || 0);
      document.getElementById("profStreak").textContent = `${state.streak_days || 1} дн.`;
      document.getElementById("profDeposited").textContent = fmtNum(state.gram_deposited || 0, 6);
      document.getElementById("profWithdrawn").textContent = fmtNum(state.gram_withdrawn || 0, 6);
      document.getElementById("profGapNext").textContent = (gs.my_rank || 1) > 1
        ? `До следующего места в топе: ${fmtNum(gs.gap_to_next_gram || 0, 8)} GRAM`
        : "Вы на 1-м месте в глобальном рейтинге!";

      const lbBox = document.getElementById("leaderboardList");
      lbBox.innerHTML = "";
      (gs.leaderboard || []).forEach((item) => {
        const row = document.createElement("div");
        row.className = "leader-row" + (item.is_me ? " me" : "");
        row.innerHTML = `
          <div><span class="mono" style="color:var(--accent-amber); font-weight:800;">#${item.rank}</span> <b>${item.name}</b> <span class="badge">${item.rank_badge}</span></div>
          <div class="mono" style="font-weight:800; color:var(--accent-cyan);">${fmtNum(item.balance, 6)}</div>
        `;
        lbBox.appendChild(row);
      });

      const wlbBox = document.getElementById("weeklyLeaderboardList");
      const wlb = gs.weekly_leaderboard || [];
      if (!wlb.length) {
        wlbBox.innerHTML = '<div class="hint">На этой неделе кликов пока нет.</div>';
      } else {
        wlbBox.innerHTML = "";
        wlb.forEach((item) => {
          const row = document.createElement("div");
          row.className = "leader-row" + (item.is_me ? " me" : "");
          row.innerHTML = `
            <div><span class="mono" style="color:var(--accent-amber); font-weight:800;">#${item.rank}</span> <b>${item.name}</b> <span class="badge">${item.rank_badge}</span></div>
            <div class="mono" style="font-weight:800; color:var(--accent-green);">${item.weekly_taps} тапов</div>
          `;
          wlbBox.appendChild(row);
        });
      }
    }

    async function refreshAdminData() {
      if (!state || !state.is_admin) return;
      const ov = await api("/api/admin/overview");
      document.getElementById("admTotalUsers").textContent = String(ov.total_users || 0);
      document.getElementById("admTotalGroups").textContent = String(ov.total_groups || 0);
      document.getElementById("admTotalBal").textContent = fmtNum(ov.total_balance_gram || 0, 6);
      document.getElementById("admTotalTaps").textContent = String(ov.total_taps_all || 0);

      const depBox = document.getElementById("admDepositsList");
      if (!ov.deposits || !ov.deposits.length) {
        depBox.innerHTML = '<div class="hint">Заявок на пополнение нет.</div>';
      } else {
        depBox.innerHTML = "";
        ov.deposits.forEach((d) => {
          const isPending = d.status === "pending";
          const row = document.createElement("div");
          row.className = "hist-row";
          row.innerHTML = `
            <div>
              <div class="hist-title mono">#${d.id} • UID ${d.user_id} • +${fmtNum(d.amount_gram, 6)} GRAM</div>
              <div class="hist-sub mono">Статус: ${d.status}${d.tx_hash ? ` • ${d.tx_hash}` : ""}</div>
            </div>
            ${isPending ? `<div style="display:flex; gap:5px;"><button class="btn-approve" data-act="app" data-id="${d.id}" type="button">OK</button><button class="btn-reject" data-act="rej" data-id="${d.id}" type="button">NO</button></div>` : `<span class="mono">${d.status}</span>`}
          `;
          row.querySelectorAll("button").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const res = await api("/api/admin/deposit/decision", { request_id: Number(btn.dataset.id), approve: btn.dataset.act === "app" });
              notify(res.message || "Готово");
              await refreshAdminData();
            });
          });
          depBox.appendChild(row);
        });
      }

      const wdBox = document.getElementById("admWithdrawalsList");
      if (!ov.withdrawals || !ov.withdrawals.length) {
        wdBox.innerHTML = '<div class="hint">Заявок на вывод нет.</div>';
      } else {
        wdBox.innerHTML = "";
        ov.withdrawals.forEach((w) => {
          const isPending = w.status === "pending";
          const row = document.createElement("div");
          row.className = "hist-row";
          row.innerHTML = `
            <div>
              <div class="hist-title mono">#${w.id} • UID ${w.user_id} • ${fmtNum(w.amount_gram, 6)} GRAM</div>
              <div class="hist-sub mono">${w.destination} • ${w.status}</div>
            </div>
            ${isPending ? `<div style="display:flex; gap:5px;"><button class="btn-approve" data-act="app" data-id="${w.id}" type="button">OK</button><button class="btn-reject" data-act="rej" data-id="${w.id}" type="button">NO</button></div>` : `<span class="mono">${w.status}</span>`}
          `;
          row.querySelectorAll("button").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const res = await api("/api/admin/withdrawal/decision", { request_id: Number(btn.dataset.id), approve: btn.dataset.act === "app" });
              notify(res.message || "Готово");
              await refreshAdminData();
            });
          });
          wdBox.appendChild(row);
        });
      }
    }

    function spawnTapEffects(clientX, clientY, gainText) {
      const wrap = document.getElementById("mineWrap");
      const btn = document.getElementById("mineBtn");

      const rectBtn = btn.getBoundingClientRect();
      const size = Math.max(rectBtn.width, rectBtn.height);
      const rip = document.createElement("span");
      rip.className = "ripple";
      rip.style.width = rip.style.height = `${size}px`;
      rip.style.left = clientX ? `${clientX - rectBtn.left - size / 2}px` : "0px";
      rip.style.top = clientY ? `${clientY - rectBtn.top - size / 2}px` : "0px";
      btn.appendChild(rip);
      setTimeout(() => rip.remove(), 560);

      const rectWrap = wrap.getBoundingClientRect();
      const x = clientX ? clientX - rectWrap.left : rectWrap.width / 2;
      const y = clientY ? clientY - rectWrap.top : rectWrap.height / 2;
      const fl = document.createElement("div");
      fl.className = "float-gain mono";
      fl.textContent = gainText;
      fl.style.left = `${x}px`;
      fl.style.top = `${y}px`;
      wrap.appendChild(fl);
      setTimeout(() => fl.remove(), 740);
    }

    async function flushTaps() {
      if (pendingTaps <= 0) return;
      const batch = pendingTaps;
      pendingTaps = 0;
      try {
        const res = await api("/api/tap", { taps: batch });
        if (res.user) { state = res.user; renderAll(); }
      } catch (e) {
        if (e.message && e.message.includes("cooldown")) {
          setTimeout(flushTaps, 600);
        }
      }
    }

    document.getElementById("mineBtn").addEventListener("pointerdown", (e) => {
      if (!state || state.energy < 1) return;
      state.energy = Math.max(0, state.energy - 1);
      state.total_taps = (state.total_taps || 0) + 1;
      state.heat = Math.min(100, Number(state.heat || 0) + 0.35);
      const pMult = (state.prestige && state.prestige.multiplier) ? state.prestige.multiplier : 1.0;
      const turboMult = (state.boosts && state.boosts.turbo_active_left > 0) ? (state.boosts.turbo_mult || 3) : 1;
      const heatMult = Number(state.heat_mult || 1.0);
      const gain = state.tap_power * pMult * turboMult * heatMult;
      state.balance = Number(state.balance || 0) + gain;
      pendingTaps += 1;
      spawnTapEffects(e.clientX, e.clientY, `+${fmtNum(gain, 7)}`);
      document.getElementById("balanceDisplay").textContent = fmtNum(state.balance, 6);
      document.getElementById("energyText").textContent = `${Math.floor(state.energy)} / ${state.max_energy}`;
      document.getElementById("energyFill").style.width = `${(state.energy / state.max_energy) * 100}%`;
      clearTimeout(tapTimer);
      tapTimer = setTimeout(flushTaps, 220);
    });

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        const tab = btn.dataset.tab;
        const panel = document.getElementById(`panel-${tab}`);
        panel.classList.add("active");
        if (btn.dataset.focus === "mine") {
          document.getElementById("mineWrap").scrollIntoView({ behavior: "smooth", block: "center" });
        } else {
          window.scrollTo({ top: 0, behavior: "smooth" });
        }
        if (tab === "admin") refreshAdminData().catch(() => {});
      });
    });

    document.getElementById("claimSurgeBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/surge/claim");
        state = res.user; renderAll();
        notify(`Получен выброс ядра: +${fmtNum(res.reward_gram, 6)} GRAM!`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("coolCoreBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/heat/cool");
        state = res.user; renderAll();
        notify("Ядро охлаждено!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("claimBossBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/boss/claim");
        state = res.user; renderAll();
        notify(`Награда за босса получена: +${fmtNum(res.reward_gram, 6)} GRAM!`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("refillBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/boost/refill");
        state = res.user; renderAll();
        notify("Энергия полностью восстановлена!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("turboBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/boost/turbo");
        state = res.user; renderAll();
        notify("Турбо x3 активировано на 20 секунд!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("claimVaultBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/vault/claim");
        state = res.user; renderAll();
        notify(`Собрано из сейфа: +${fmtNum(res.claimed_gram, 8)} GRAM`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("spinWheelBtn").addEventListener("click", async () => {
      if (isSpinning) return;
      try {
        const res = await api("/api/wheel/spin");
        state = res.user; renderAll();
        playRouletteAnimation("Колесо активности", WHEEL_REELS, res.reward_label || "Приз!");
      } catch (e) { notify(e.message); }
    });

    async function openCase(caseId) {
      if (isSpinning) return;
      try {
        const res = await api("/api/cases/open", { case_id: caseId });
        state = res.user; renderAll();
        const reels = CASE_REELS[caseId] || CASE_REELS.scout_crate;
        playRouletteAnimation("Открытие кейса", reels, res.reward_label || "Дроп!");
      } catch (e) { notify(e.message); }
    }

    async function buyGramUpgrade(upgradeId) {
      try {
        const res = await api("/api/upgrade/gram", { upgrade_id: upgradeId });
        state = res.user; renderAll();
      } catch (e) { notify(e.message); }
    }

    document.getElementById("prestigeBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/prestige");
        state = res.user; renderAll();
        notify(`Престиж активирован! Новый множитель: x${Number(res.multiplier || 1).toFixed(2)}`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("claimStreakBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/streak/claim");
        state = res.user; renderAll();
        notify(`Награда дня получена: +${fmtNum(res.reward_gram, 6)} GRAM!`);
      } catch (e) { notify(e.message); }
    });

    async function claimQuest(questId) {
      try {
        const res = await api("/api/quests/claim", { quest_id: questId });
        state = res.user; renderAll();
        notify(`Задание выполнено! +${fmtNum(res.reward_gram, 6)} GRAM`);
      } catch (e) { notify(e.message); }
    }

    async function claimRefMilestone(milestoneId) {
      try {
        const res = await api("/api/referrals/milestone/claim", { milestone_id: milestoneId });
        state = res.user; renderAll();
        notify(`Этап получен: ${res.label || ""}`);
      } catch (e) { notify(e.message); }
    }

    document.getElementById("createGroupBtn").addEventListener("click", async () => {
      const name = (document.getElementById("newGroupName").value || "").trim();
      try {
        const res = await api("/api/groups/create", { name });
        state = res.user; renderAll();
        notify(`Группа «${name}» создана!`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("joinGroupBtn").addEventListener("click", async () => {
      const gid = Number(document.getElementById("joinGroupId").value || 0);
      try {
        const res = await api("/api/groups/join", { group_id: gid });
        state = res.user; renderAll();
        notify("Вы вступили в группу!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("leaveGroupBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/groups/leave");
        state = res.user; renderAll();
        notify("Вы вышли из группы.");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("claimGrpQuestBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/groups/quest/claim");
        state = res.user; renderAll();
        notify(`Награда группы получена: +${fmtNum(res.reward_gram, 4)} GRAM!`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("sendSparkBtn").addEventListener("click", async () => {
      const recId = Number(document.getElementById("tradeRecipientSelect").value || 0);
      try {
        const res = await api("/api/groups/spark", { recipient_id: recId });
        state = res.user; renderAll();
        notify("Энергия подарена!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("sendGramBtn").addEventListener("click", async () => {
      const recId = Number(document.getElementById("tradeRecipientSelect").value || 0);
      const amt = Number(document.getElementById("sendGramAmount").value || 0);
      try {
        const res = await api("/api/groups/send-gram", { recipient_id: recId, amount_gram: amt });
        state = res.user; renderAll();
        notify(`Переведено ${fmtNum(amt, 6)} GRAM (комиссия 5%)`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("sendServerBtn").addEventListener("click", async () => {
      const recId = Number(document.getElementById("tradeRecipientSelect").value || 0);
      const srvId = document.getElementById("sendServerSelect").value || "";
      try {
        const res = await api("/api/groups/send-server", { recipient_id: recId, server_id: srvId });
        state = res.user; renderAll();
        notify("Сервер передан участнику группы!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("copyRefBtn").addEventListener("click", () => {
      const txt = document.getElementById("refLinkBox").textContent || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(txt).then(() => notify("Ссылка скопирована!")).catch(() => notify(txt));
      } else {
        notify(txt);
      }
    });

    async function openInvoiceLink(payUrl, invoiceId, label) {
      setPendingInvoice(invoiceId, label);
      if (tg && tg.openLink) tg.openLink(payUrl);
      else window.open(payUrl, "_blank");
    }

    document.getElementById("unlockWithdrawBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/pay/unlock-withdraw");
        if (res.pay_url) openInvoiceLink(res.pay_url, res.invoice_id, "Разблокировка вывода (1.5 USDT)");
      } catch (e) { notify(e.message); }
    });

    async function createServerInvoice(upgradeId) {
      try {
        const res = await api("/api/pay/create-server-invoice", { upgrade_id: upgradeId });
        if (res.pay_url) openInvoiceLink(res.pay_url, res.invoice_id, res.label || "Покупка сервера");
      } catch (e) { notify(e.message); }
    }

    document.getElementById("cryptoPayDepositBtn").addEventListener("click", async () => {
      const amt = Number(document.getElementById("depositGramInput").value || 0);
      try {
        const res = await api("/api/pay/create-gram-deposit", { amount_gram: amt });
        if (res.pay_url) openInvoiceLink(res.pay_url, res.invoice_id, `Пополнение ${amt} GRAM`);
      } catch (e) { notify(e.message); }
    });

    document.getElementById("manualDepositBtn").addEventListener("click", async () => {
      const amt = Number(document.getElementById("depositGramInput").value || 0);
      const txHash = (document.getElementById("manualTxHashInput").value || "").trim();
      try {
        const res = await api("/api/gram/action", { action: "deposit", amount: amt, tx_hash: txHash });
        state = res.user; renderAll();
        notify(res.message || "Заявка на пополнение отправлена!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("checkInvoiceBtn").addEventListener("click", async () => {
      if (!lastInvoiceId) return;
      try {
        const res = await api("/api/pay/check-invoice", { invoice_id: lastInvoiceId });
        if (res.paid) {
          setPendingInvoice("", "");
          state = res.user; renderAll();
          notify("Оплата подтверждена! Награда зачислена.");
        } else {
          notify("Счёт ещё не оплачен. Завершите оплату в Crypto Pay и проверьте снова.");
        }
      } catch (e) { notify(e.message); }
    });

    document.getElementById("withdrawBtn").addEventListener("click", async () => {
      const amt = Number(document.getElementById("withdrawAmount").value || 0);
      const dest = (document.getElementById("withdrawDest").value || "").trim();
      try {
        const res = await api("/api/withdraw", { amount_gram: amt, destination: dest });
        state = res.user; renderAll();
        notify(res.message || "Заявка на вывод создана!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("admBackupBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/admin/backup");
        notify(res.message || "Бэкап отправлен!");
      } catch (e) { notify(e.message); }
    });

    document.getElementById("admLookupBtn").addEventListener("click", async () => {
      const uid = Number(document.getElementById("admTargetUid").value || 0);
      try {
        const res = await api("/api/admin/user/lookup", { target_user_id: uid });
        const u = res.target_user;
        document.getElementById("admUserInfo").textContent = `UID ${u.user_id} (@${u.username || "-"}) • Баланс: ${fmtNum(u.balance, 8)} GRAM • Кликов: ${u.total_taps}`;
      } catch (e) { notify(e.message); }
    });

    async function applyAdminBalance(mode, amountOverride = null) {
      const uid = Number(document.getElementById("admTargetUid").value || 0);
      const amt = amountOverride !== null ? amountOverride : Number(document.getElementById("admAmountInput").value || 0);
      try {
        const res = await api("/api/admin/user/balance", { target_user_id: uid, mode, amount: amt });
        if (res.user) { state = res.user; renderAll(); }
        if (res.target_user) {
          const u = res.target_user;
          document.getElementById("admUserInfo").textContent = `UID ${u.user_id} (@${u.username || "-"}) • Баланс: ${fmtNum(u.balance, 8)} GRAM`;
        }
        await refreshAdminData();
        notify(res.message || "Баланс обновлён!");
      } catch (e) { notify(e.message); }
    }

    document.getElementById("admAddBalBtn").addEventListener("click", () => applyAdminBalance("delta"));
    document.getElementById("admSetBalBtn").addEventListener("click", () => applyAdminBalance("set"));
    document.getElementById("admZeroBalBtn").addEventListener("click", () => applyAdminBalance("set", 0));

    async function boot() {
      initUserHeader();
      renderPendingInvoiceBanner();
      try {
        const res = await api("/api/auth");
        state = res.user;
        renderAll();
      } catch (e) {
        document.getElementById("saveStatus").textContent = "Ошибка авторизации";
      }
      setInterval(async () => {
        if (pendingTaps > 0) await flushTaps();
        try {
          const res = await api("/api/auth");
          if (res.user) { state = res.user; renderAll(); }
        } catch (e) {}
      }, 15000);
    }

    boot();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def index_page() -> HTMLResponse:
    return HTMLResponse(content=HTML_PAGE)


@app.post("/api/auth")
async def api_auth(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    user = sync_user(uid, uname)
    return {"ok": True, "user": user}


@app.post("/api/tap")
async def api_tap(payload: TapPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    taps = max(1, min(100, int(payload.taps or 1)))
    now = time.time()

    row = db.fetchone(
        """SELECT balance, energy, max_energy, tap_power, total_taps, prestige_level,
                  turbo_until, heat, last_heat_ts, daily_taps, weekly_taps, monthly_taps, last_mine_at
           FROM users WHERE user_id = ?""",
        (uid,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="User not found")

    bal, energy, max_e, tap_p, total_taps, p_lvl, turbo_until, heat, last_heat_ts, d_taps, w_taps, m_taps, last_mine = row
    if now - float(last_mine or 0.0) < 0.08:
        raise HTTPException(status_code=429, detail="tap cooldown")

    eff_taps = min(taps, int(float(energy or 0.0)))
    if eff_taps <= 0:
        return {"ok": True, "user": get_user_dict(uid)}

    cur_heat, heat_mult = compute_heat_state(float(heat or 0.0), float(last_heat_ts or now), now)
    hh = get_happy_hour_state(now)
    new_heat = min(100.0, cur_heat + eff_taps * HEAT_PER_TAP * float(hh["heat_mult"]))
    is_turbo = float(turbo_until or 0.0) > now
    turbo_mult = TURBO_MULT if is_turbo else 1.0
    p_mult = get_prestige_multiplier(int(p_lvl or 0))
    gain = round(eff_taps * float(tap_p or BASE_TAP_POWER) * p_mult * turbo_mult * heat_mult, 10)

    new_energy = max(0.0, float(energy or 0.0) - eff_taps)
    db.execute(
        """UPDATE users
           SET balance = ROUND(COALESCE(balance, 0) + ?, 10),
               energy = ?,
               total_taps = COALESCE(total_taps, 0) + ?,
               daily_taps = COALESCE(daily_taps, 0) + ?,
               weekly_taps = COALESCE(weekly_taps, 0) + ?,
               monthly_taps = COALESCE(monthly_taps, 0) + ?,
               heat = ?,
               last_heat_ts = ?,
               last_mine_at = ?
           WHERE user_id = ?""",
        (gain, new_energy, eff_taps, eff_taps, eff_taps, eff_taps, new_heat, now, now, uid),
    )
    apply_boss_damage(uid, eff_taps, is_turbo=is_turbo, now_ts=now)
    return {"ok": True, "gained": gain, "user": get_user_dict(uid)}


@app.post("/api/surge/claim")
async def api_surge_claim(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    now = time.time()
    surge = get_surge_state(now)
    if not surge["active"]:
        raise HTTPException(status_code=400, detail="Выброс ядра сейчас неактивен")
    row = db.fetchone("SELECT last_surge_claimed FROM users WHERE user_id = ?", (uid,))
    if row and str(row[0] or "") == surge["cycle_id"]:
        raise HTTPException(status_code=400, detail="Вы уже забрали этот выброс")
    reward = float(surge["reward_gram"])
    db.execute(
        "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), last_surge_claimed = ? WHERE user_id = ?",
        (reward, surge["cycle_id"], uid),
    )
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/heat/cool")
async def api_heat_cool(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    row = db.fetchone("SELECT energy FROM users WHERE user_id = ?", (uid,))
    if not row or float(row[0] or 0.0) < HEAT_COOL_ENERGY_COST:
        raise HTTPException(status_code=400, detail=f"Нужно минимум {HEAT_COOL_ENERGY_COST} энергии")
    db.execute(
        "UPDATE users SET energy = energy - ?, heat = 0.0, last_heat_ts = ? WHERE user_id = ?",
        (HEAT_COOL_ENERGY_COST, time.time(), uid),
    )
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/boss/claim")
async def api_boss_claim(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    now = time.time()
    boss = ensure_active_boss(now)
    raid_id, _, _, _, _, reward_gram, min_contrib, status, _ = boss
    if str(status) != "defeated":
        raise HTTPException(status_code=400, detail="Босс ещё не побеждён")
    c_row = db.fetchone("SELECT damage, claimed FROM boss_contributions WHERE raid_id = ? AND user_id = ?", (int(raid_id), uid))
    if not c_row or int(c_row[0] or 0) < int(min_contrib):
        raise HTTPException(status_code=400, detail="Недостаточный вклад в рейд")
    if int(c_row[1] or 0) == 1:
        raise HTTPException(status_code=400, detail="Награда уже получена")
    reward = float(reward_gram)
    db.execute("UPDATE boss_contributions SET claimed = 1 WHERE raid_id = ? AND user_id = ?", (int(raid_id), uid))
    db.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10) WHERE user_id = ?", (reward, uid))
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/boost/refill")
async def api_boost_refill(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    now = time.time()
    row = db.fetchone("SELECT max_energy, last_refill_at FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    cd_left = REFILL_COOLDOWN_SEC - (now - float(row[1] or 0.0))
    if cd_left > 0:
        raise HTTPException(status_code=400, detail=f"Перезарядка ещё {int(cd_left)} сек.")
    db.execute("UPDATE users SET energy = ?, last_refill_at = ? WHERE user_id = ?", (float(row[0] or MAX_ENERGY_BASE), now, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/boost/turbo")
async def api_boost_turbo(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    now = time.time()
    row = db.fetchone("SELECT last_turbo_at FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    cd_left = TURBO_COOLDOWN_SEC - (now - float(row[0] or 0.0))
    if cd_left > 0:
        raise HTTPException(status_code=400, detail=f"Перезарядка ещё {int(cd_left)} сек.")
    db.execute("UPDATE users SET last_turbo_at = ?, turbo_until = ? WHERE user_id = ?", (now, now + TURBO_DURATION_SEC, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/vault/claim")
async def api_vault_claim(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    row = db.fetchone("SELECT offline_vault FROM users WHERE user_id = ?", (uid,))
    vault = float((row[0] if row else 0.0) or 0.0)
    if vault <= 0:
        raise HTTPException(status_code=400, detail="Сейф пуст")
    db.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), offline_vault = 0.0 WHERE user_id = ?", (vault, uid))
    return {"ok": True, "claimed_gram": vault, "user": get_user_dict(uid)}


@app.post("/api/wheel/spin")
async def api_wheel_spin(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    now = time.time()
    row = db.fetchone("SELECT last_wheel_at, daily_taps, energy, max_energy, turbo_until FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    cd_left = ACTIVITY_WHEEL_COOLDOWN_SEC - (now - float(row[0] or 0.0))
    if cd_left > 0:
        raise HTTPException(status_code=400, detail=f"Колесо будет доступно через {int(cd_left)} сек.")
    if int(row[1] or 0) < ACTIVITY_WHEEL_MIN_DAILY_TAPS:
        raise HTTPException(status_code=400, detail=f"Нужно минимум {ACTIVITY_WHEEL_MIN_DAILY_TAPS} кликов за сегодня")

    prizes = [
        {"label": "+0.00004 GRAM", "type": "gram", "value": 0.00004, "weight": 35},
        {"label": "+300 энергии", "type": "energy", "value": 300, "weight": 30},
        {"label": "Турбо 45с", "type": "turbo", "value": 45, "weight": 15},
        {"label": "+0.00015 GRAM", "type": "gram", "value": 0.00015, "weight": 10},
        {"label": "Охлаждение", "type": "cool", "value": 1, "weight": 10},
    ]
    chosen = random.choices(prizes, weights=[p["weight"] for p in prizes], k=1)[0]
    db.execute("UPDATE users SET last_wheel_at = ? WHERE user_id = ?", (now, uid))

    if chosen["type"] == "gram":
        db.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10) WHERE user_id = ?", (chosen["value"], uid))
    elif chosen["type"] == "energy":
        new_e = min(float(row[3] or MAX_ENERGY_BASE), float(row[2] or 0.0) + float(chosen["value"]))
        db.execute("UPDATE users SET energy = ? WHERE user_id = ?", (new_e, uid))
    elif chosen["type"] == "turbo":
        new_t = max(now, float(row[4] or 0.0)) + float(chosen["value"])
        db.execute("UPDATE users SET turbo_until = ? WHERE user_id = ?", (new_t, uid))
    elif chosen["type"] == "cool":
        db.execute("UPDATE users SET heat = 0.0, last_heat_ts = ? WHERE user_id = ?", (now, uid))

    return {"ok": True, "reward_label": chosen["label"], "user": get_user_dict(uid)}


@app.post("/api/cases/open")
async def api_cases_open(payload: OpenCasePayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    case = CASES.get(payload.case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Кейс не найден")
    cost = float(case["cost_gram"])
    row = db.fetchone("SELECT balance, max_energy, tap_power, auto_per_sec FROM users WHERE user_id = ?", (uid,))
    if not row or float(row[0] or 0.0) < cost:
        raise HTTPException(status_code=400, detail="Недостаточно GRAM для открытия кейса")

    pool = case["pool"]
    drop = random.choices(pool, weights=[p["weight"] for p in pool], k=1)[0]
    db.execute(
        """UPDATE users
           SET balance = ROUND(balance - ?, 10),
               daily_gram_spent = ROUND(COALESCE(daily_gram_spent, 0) + ?, 10),
               weekly_gram_spent = ROUND(COALESCE(weekly_gram_spent, 0) + ?, 10),
               monthly_gram_spent = ROUND(COALESCE(monthly_gram_spent, 0) + ?, 10)
           WHERE user_id = ?""",
        (cost, cost, cost, cost, uid),
    )

    if drop["type"] == "gram":
        db.execute("UPDATE users SET balance = ROUND(balance + ?, 10) WHERE user_id = ?", (float(drop["value"]), uid))
    elif drop["type"] == "energy_full":
        db.execute("UPDATE users SET energy = ? WHERE user_id = ?", (float(row[1] or MAX_ENERGY_BASE), uid))
    elif drop["type"] == "power_boost":
        db.execute("UPDATE users SET tap_power = ROUND(tap_power + ?, 10) WHERE user_id = ?", (float(drop["value"]), uid))
    elif drop["type"] == "auto_boost":
        db.execute("UPDATE users SET auto_per_sec = ROUND(auto_per_sec + ?, 10) WHERE user_id = ?", (float(drop["value"]), uid))

    return {"ok": True, "reward_label": drop["label"], "user": get_user_dict(uid)}


@app.post("/api/upgrade/gram")
async def api_upgrade_gram(payload: GramUpgradePayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    all_ups = {**CLICK_UPGRADES, **GRAM_MINERS}
    up = all_ups.get(payload.upgrade_id)
    if not up:
        raise HTTPException(status_code=404, detail="Улучшение не найдено")

    row = db.fetchone("SELECT balance, tap_power, auto_per_sec, max_energy, energy, levels_json FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    levels = json.loads(row[5] or "{}")
    cur_lvl = int(levels.get(payload.upgrade_id, 0) or 0)
    cost = calc_cost(up, cur_lvl)
    if float(row[0] or 0.0) < cost:
        raise HTTPException(status_code=400, detail="Недостаточно GRAM")

    levels[payload.upgrade_id] = cur_lvl + 1
    new_max_e = int(row[3] or MAX_ENERGY_BASE) + int(up["add_energy"])
    new_e = min(float(new_max_e), float(row[4] or 0.0) + float(up["add_energy"]))
    db.execute(
        """UPDATE users
           SET balance = ROUND(balance - ?, 10),
               tap_power = ROUND(tap_power + ?, 10),
               auto_per_sec = ROUND(auto_per_sec + ?, 10),
               max_energy = ?,
               energy = ?,
               levels_json = ?,
               daily_gram_spent = ROUND(COALESCE(daily_gram_spent, 0) + ?, 10),
               weekly_gram_spent = ROUND(COALESCE(weekly_gram_spent, 0) + ?, 10),
               monthly_gram_spent = ROUND(COALESCE(monthly_gram_spent, 0) + ?, 10)
           WHERE user_id = ?""",
        (cost, float(up["add_power"]), float(up["add_auto"]), new_max_e, new_e, json.dumps(levels), cost, cost, cost, uid),
    )
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/prestige")
async def api_prestige(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    row = db.fetchone("SELECT balance, total_taps, prestige_level, upgrades_json FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    bal, total_taps, p_lvl, up_raw = float(row[0] or 0.0), int(row[1] or 0), int(row[2] or 0), row[3]
    if total_taps < PRESTIGE_MIN_TAPS or bal < PRESTIGE_MIN_BALANCE:
        raise HTTPException(status_code=400, detail="Условия для Престижа ещё не выполнены")

    up_map = json.loads(up_raw or "{}")
    base_p = BASE_TAP_POWER
    base_a = BASE_AUTO_PER_SEC
    base_e = MAX_ENERGY_BASE
    for srv_id, srv in USDT_SERVERS.items():
        cnt = int(up_map.get(srv_id, 0) or 0)
        if cnt > 0:
            base_p += cnt * float(srv["add_power"])
            base_a += cnt * float(srv["add_auto"])
            base_e += cnt * int(srv["add_energy"])

    new_lvl = p_lvl + 1
    db.execute(
        """UPDATE users
           SET balance = 0.0,
               offline_vault = 0.0,
               levels_json = '{}',
               tap_power = ?,
               auto_per_sec = ?,
               max_energy = ?,
               energy = ?,
               prestige_level = ?
           WHERE user_id = ?""",
        (round(base_p, 10), round(base_a, 10), base_e, float(base_e), new_lvl, uid),
    )
    return {"ok": True, "multiplier": get_prestige_multiplier(new_lvl), "user": get_user_dict(uid)}


@app.post("/api/streak/claim")
async def api_streak_claim(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    d_key, _, _ = get_period_keys(time.time())
    row = db.fetchone("SELECT streak_days, streak_reward_day, max_energy FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    if str(row[1] or "") == d_key:
        raise HTTPException(status_code=400, detail="Награда за сегодня уже получена")
    entry = get_streak_7_entry(int(row[0] or 1))
    reward = float(entry["gram"])
    if entry.get("energy_full"):
        db.execute(
            "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), energy = ?, streak_reward_day = ? WHERE user_id = ?",
            (reward, float(row[2] or MAX_ENERGY_BASE), d_key, uid),
        )
    else:
        db.execute(
            "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), streak_reward_day = ? WHERE user_id = ?",
            (reward, d_key, uid),
        )
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/quests/claim")
async def api_quests_claim(payload: ClaimQuestPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    user = sync_user(uid, uname)
    q_item = next((q for q in user["quests"] if q["id"] == payload.quest_id), None)
    if not q_item:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    if q_item["claimed"]:
        raise HTTPException(status_code=400, detail="Награда уже получена")
    if not q_item["completed"]:
        raise HTTPException(status_code=400, detail="Задание ещё не выполнено")

    row = db.fetchone("SELECT claimed_quests_json FROM users WHERE user_id = ?", (uid,))
    raw_c = json.loads((row[0] if row else "{}") or "{}")
    if not isinstance(raw_c, dict):
        raw_c = {"daily": [], "weekly": [], "monthly": []}
    period = q_item["period"]
    raw_c.setdefault(period, [])
    if payload.quest_id not in raw_c[period]:
        raw_c[period].append(payload.quest_id)
    reward = float(q_item["reward"])
    db.execute(
        "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), claimed_quests_json = ? WHERE user_id = ?",
        (reward, json.dumps(raw_c), uid),
    )
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


@app.post("/api/referrals/milestone/claim")
async def api_ref_milestone_claim(payload: ClaimRefMilestonePayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    user = sync_user(uid, uname)
    ms = next((m for m in REFERRAL_MILESTONES if m["id"] == payload.milestone_id), None)
    if not ms:
        raise HTTPException(status_code=404, detail="Этап не найден")
    if int(user["referrals_count"]) < int(ms["target"]):
        raise HTTPException(status_code=400, detail="Недостаточно рефералов")
    row = db.fetchone("SELECT claimed_ref_milestones_json FROM users WHERE user_id = ?", (uid,))
    claimed = json.loads((row[0] if row else "[]") or "[]")
    if payload.milestone_id in claimed:
        raise HTTPException(status_code=400, detail="Этап уже получен")
    claimed.append(payload.milestone_id)
    db.execute(
        """UPDATE users
           SET balance = ROUND(COALESCE(balance, 0) + ?, 10),
               auto_per_sec = ROUND(COALESCE(auto_per_sec, 0) + ?, 10),
               claimed_ref_milestones_json = ?
           WHERE user_id = ?""",
        (float(ms["reward_gram"]), float(ms["add_auto"]), json.dumps(claimed), uid),
    )
    return {"ok": True, "label": ms["label"], "user": get_user_dict(uid)}


@app.post("/api/groups/create")
async def api_groups_create(payload: CreateGroupPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    name = (payload.name or "").strip()
    if len(name) < 2 or len(name) > 40:
        raise HTTPException(status_code=400, detail="Название должно быть от 2 до 40 символов")
    row = db.fetchone("SELECT group_id FROM users WHERE user_id = ?", (uid,))
    if row and row[0]:
        raise HTTPException(status_code=400, detail="Вы уже состоите в группе")
    gid = db.insert_group(name, uid, time.time())
    db.execute("UPDATE users SET group_id = ? WHERE user_id = ?", (gid, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/groups/join")
async def api_groups_join(payload: JoinGroupPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    gid = int(payload.group_id or 0)
    g = db.fetchone("SELECT id FROM groups WHERE id = ?", (gid,))
    if not g:
        raise HTTPException(status_code=404, detail="Группа не найдена")
    db.execute("UPDATE users SET group_id = ? WHERE user_id = ?", (gid, uid))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/groups/leave")
async def api_groups_leave(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    db.execute("UPDATE users SET group_id = NULL WHERE user_id = ?", (uid,))
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/groups/quest/claim")
async def api_groups_quest_claim(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    user = sync_user(uid, uname)
    grp = user.get("group")
    if not grp:
        raise HTTPException(status_code=400, detail="Вы не состоите в группе")
    gq = grp["group_quest"]
    if gq["claimed"]:
        raise HTTPException(status_code=400, detail="Награда за эту неделю уже получена")
    if not gq["completed"]:
        raise HTTPException(status_code=400, detail="Групповая цель ещё не выполнена")
    _, w_key, _ = get_period_keys(time.time())
    reward = float(gq["reward"])
    db.execute(
        "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10), group_quest_claimed_week = ? WHERE user_id = ?",
        (reward, w_key, uid),
    )
    return {"ok": True, "reward_gram": reward, "user": get_user_dict(uid)}


def _validate_same_group(sender_id: int, recipient_id: int) -> int:
    if sender_id == recipient_id:
        raise HTTPException(status_code=400, detail="Нельзя отправить самому себе")
    s_row = db.fetchone("SELECT group_id FROM users WHERE user_id = ?", (sender_id,))
    r_row = db.fetchone("SELECT group_id FROM users WHERE user_id = ?", (recipient_id,))
    if not s_row or not s_row[0]:
        raise HTTPException(status_code=400, detail="Вы не состоите в группе")
    if not r_row or int(r_row[0] or 0) != int(s_row[0]):
        raise HTTPException(status_code=400, detail="Получатель должен быть в вашей группе")
    return int(s_row[0])


@app.post("/api/groups/spark")
async def api_groups_spark(payload: SendSparkPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    rec_id = int(payload.recipient_id or 0)
    gid = _validate_same_group(uid, rec_id)
    now = time.time()
    s_row = db.fetchone("SELECT last_spark_sent_at FROM users WHERE user_id = ?", (uid,))
    cd_left = GROUP_SPARK_COOLDOWN_SEC - (now - float((s_row[0] if s_row else 0.0) or 0.0))
    if cd_left > 0:
        raise HTTPException(status_code=400, detail=f"Подарок энергии доступен через {int(cd_left)} сек.")
    r_row = db.fetchone("SELECT energy, max_energy FROM users WHERE user_id = ?", (rec_id,))
    new_e = min(float(r_row[1] or MAX_ENERGY_BASE), float(r_row[0] or 0.0) + GROUP_SPARK_ENERGY)
    db.execute("UPDATE users SET last_spark_sent_at = ? WHERE user_id = ?", (now, uid))
    db.execute("UPDATE users SET energy = ? WHERE user_id = ?", (new_e, rec_id))
    db.execute(
        "INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at) VALUES (?, ?, ?, 'spark', 'energy', ?, ?)",
        (gid, uid, rec_id, float(GROUP_SPARK_ENERGY), now),
    )
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/groups/send-gram")
async def api_groups_send_gram(payload: SendGramPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    rec_id = int(payload.recipient_id or 0)
    gid = _validate_same_group(uid, rec_id)
    amt = round(float(payload.amount_gram or 0.0), 8)
    if amt <= 0.000001:
        raise HTTPException(status_code=400, detail="Слишком маленькая сумма")
    s_row = db.fetchone("SELECT balance FROM users WHERE user_id = ?", (uid,))
    if not s_row or float(s_row[0] or 0.0) < amt:
        raise HTTPException(status_code=400, detail="Недостаточно GRAM")
    net_amt = round(amt * (1.0 - GROUP_TRANSFER_FEE_RATE), 8)
    now = time.time()
    db.execute("UPDATE users SET balance = ROUND(balance - ?, 10) WHERE user_id = ?", (amt, uid))
    db.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 10) WHERE user_id = ?", (net_amt, rec_id))
    db.execute(
        "INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at) VALUES (?, ?, ?, 'gram', 'GRAM', ?, ?)",
        (gid, uid, rec_id, net_amt, now),
    )
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/groups/send-server")
async def api_groups_send_server(payload: SendServerPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    rec_id = int(payload.recipient_id or 0)
    gid = _validate_same_group(uid, rec_id)
    srv = TRANSFERABLE_SERVERS.get(payload.server_id)
    if not srv:
        raise HTTPException(status_code=404, detail="Сервер не найден")

    s_row = db.fetchone("SELECT tap_power, auto_per_sec, max_energy, energy, levels_json, upgrades_json FROM users WHERE user_id = ?", (uid,))
    r_row = db.fetchone("SELECT tap_power, auto_per_sec, max_energy, energy, levels_json, upgrades_json FROM users WHERE user_id = ?", (rec_id,))
    is_usdt = srv["source"] == "usdt"
    s_map = json.loads((s_row[5] if is_usdt else s_row[4]) or "{}")
    if int(s_map.get(payload.server_id, 0) or 0) <= 0:
        raise HTTPException(status_code=400, detail="У вас нет такого сервера")

    s_map[payload.server_id] = int(s_map[payload.server_id]) - 1
    r_map = json.loads((r_row[5] if is_usdt else r_row[4]) or "{}")
    r_map[payload.server_id] = int(r_map.get(payload.server_id, 0) or 0) + 1

    s_max_e = max(MAX_ENERGY_BASE, int(s_row[2] or MAX_ENERGY_BASE) - int(srv["add_energy"]))
    r_max_e = int(r_row[2] or MAX_ENERGY_BASE) + int(srv["add_energy"])
    col_name = "upgrades_json" if is_usdt else "levels_json"

    db.execute(
        f"UPDATE users SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = LEAST(energy, ?), {col_name} = ? WHERE user_id = ?",
        (
            max(BASE_TAP_POWER, round(float(s_row[0] or BASE_TAP_POWER) - float(srv["add_power"]), 10)),
            max(BASE_AUTO_PER_SEC, round(float(s_row[1] or BASE_AUTO_PER_SEC) - float(srv["add_auto"]), 10)),
            s_max_e,
            float(s_max_e),
            json.dumps(s_map),
            uid,
        ),
    )
    db.execute(
        f"UPDATE users SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = energy + ?, {col_name} = ? WHERE user_id = ?",
        (
            round(float(r_row[0] or BASE_TAP_POWER) + float(srv["add_power"]), 10),
            round(float(r_row[1] or BASE_AUTO_PER_SEC) + float(srv["add_auto"]), 10),
            r_max_e,
            float(srv["add_energy"]),
            json.dumps(r_map),
            rec_id,
        ),
    )
    db.execute(
        "INSERT INTO group_transfers (group_id, sender_id, recipient_id, transfer_type, item_code, amount_value, created_at) VALUES (?, ?, ?, 'server', ?, 1, ?)",
        (gid, uid, rec_id, payload.server_id, time.time()),
    )
    return {"ok": True, "user": get_user_dict(uid)}


@app.post("/api/pay/unlock-withdraw")
async def api_pay_unlock_withdraw(payload: AuthPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    user = sync_user(uid, uname)
    if int(user["referrals_count"]) < REQUIRED_REFERRALS:
        raise HTTPException(status_code=400, detail=f"Нужно минимум {REQUIRED_REFERRALS} рефералов")
    if user["withdraw_unlocked"]:
        raise HTTPException(status_code=400, detail="Вывод уже открыт")

    amt_str = _fmt_crypto_amount(WITHDRAW_ENTRY_USDT)
    res = await cryptopay_request("createInvoice", {
        "asset": GRAM_PAY_ASSET,
        "amount": amt_str,
        "description": "Разблокировка вывода GRAM Miner",
        "payload": json.dumps({"uid": uid, "kind": "withdraw_unlock"}),
    })
    inv_id = str(res.get("invoice_id") or "")
    pay_url = str(res.get("pay_url") or "")
    db.upsert_invoice(inv_id, uid, "withdraw_unlock", "unlock", "Разблокировка вывода", float(amt_str), "active", time.time())
    return {"ok": True, "invoice_id": inv_id, "pay_url": pay_url, "label": "Разблокировка вывода"}


@app.post("/api/pay/create-server-invoice")
async def api_pay_create_server_invoice(payload: CreateServerInvoicePayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    srv = USDT_SERVERS.get(payload.upgrade_id)
    if not srv:
        raise HTTPException(status_code=404, detail="Сервер не найден")
    amt_str = _fmt_crypto_amount(float(srv["price_usdt"]))
    res = await cryptopay_request("createInvoice", {
        "asset": GRAM_PAY_ASSET,
        "amount": amt_str,
        "description": f"Сервер {srv['title']}",
        "payload": json.dumps({"uid": uid, "kind": "server_upgrade", "item_id": srv["id"]}),
    })
    inv_id = str(res.get("invoice_id") or "")
    pay_url = str(res.get("pay_url") or "")
    db.upsert_invoice(inv_id, uid, "server_upgrade", srv["id"], f"Сервер: {srv['title']}", float(amt_str), "active", time.time())
    return {"ok": True, "invoice_id": inv_id, "pay_url": pay_url, "label": f"Сервер {srv['title']}"}


@app.post("/api/pay/create-gram-deposit")
async def api_pay_create_gram_deposit(payload: CreateGramDepositInvoicePayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    amt_gram = float(payload.amount_gram or 0.0)
    if amt_gram < 0.001:
        raise HTTPException(status_code=400, detail="Минимальное пополнение: 0.001 GRAM")
    await refresh_market_rates_once()
    usdt_amount = round(amt_gram * get_effective_gram_to_usdt_rate(), 4)
    amt_str = _fmt_crypto_amount(max(0.01, usdt_amount))
    res = await cryptopay_request("createInvoice", {
        "asset": GRAM_PAY_ASSET,
        "amount": amt_str,
        "description": f"Пополнение {amt_gram} GRAM",
        "payload": json.dumps({"uid": uid, "kind": "gram_deposit", "amount_gram": amt_gram}),
    })
    inv_id = str(res.get("invoice_id") or "")
    pay_url = str(res.get("pay_url") or "")
    db.upsert_invoice(inv_id, uid, "gram_deposit", "gram", f"Пополнение {amt_gram} GRAM", float(amt_str), "active", time.time())
    return {"ok": True, "invoice_id": inv_id, "pay_url": pay_url, "label": f"Пополнение {amt_gram} GRAM"}


@app.post("/api/pay/check-invoice")
async def api_pay_check_invoice(payload: CheckInvoicePayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    inv_id = (payload.invoice_id or "").strip()
    if not inv_id:
        raise HTTPException(status_code=400, detail="Не указан invoice_id")
    res = await cryptopay_request("getInvoices", {"invoice_ids": inv_id})
    items = (res or {}).get("items") or []
    if not items:
        return {"ok": True, "paid": False, "user": get_user_dict(uid)}
    inv = items[0]
    if str(inv.get("status")) == "paid":
        meta: Dict[str, Any] = {}
        try:
            meta = json.loads(str(inv.get("payload") or "{}"))
        except Exception:
            meta = {}
        apply_paid_invoice(inv_id, meta=meta)
        return {"ok": True, "paid": True, "user": get_user_dict(uid)}
    return {"ok": True, "paid": False, "user": get_user_dict(uid)}


@app.post("/cryptopay/webhook")
async def cryptopay_webhook(request: Request) -> Dict[str, Any]:
    raw_body = await request.body()
    sig = request.headers.get("crypto-pay-api-signature", "")
    if CRYPTO_PAY_TOKEN and sig:
        secret = hashlib.sha256(CRYPTO_PAY_TOKEN.encode()).digest()
        expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise HTTPException(status_code=401, detail="Invalid signature")
    data = json.loads(raw_body.decode() or "{}")
    if str(data.get("update_type")) == "invoice_paid":
        p = data.get("payload") or {}
        inv_id = str(p.get("invoice_id") or "")
        meta: Dict[str, Any] = {}
        try:
            meta = json.loads(str(p.get("payload") or "{}"))
        except Exception:
            meta = {}
        if inv_id:
            apply_paid_invoice(inv_id, meta=meta)
    return {"ok": True}


@app.post("/api/gram/action")
async def api_gram_action(payload: GramActionPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    sync_user(uid, uname)
    act = (payload.action or "").strip().lower()
    amt = float(payload.amount or 0.0)
    if amt < 0.001:
        raise HTTPException(status_code=400, detail="Минимальная сумма: 0.001 GRAM")
    if act == "deposit":
        tx_h = (payload.tx_hash or "").strip()
        dep_id = db.insert_gram_deposit(uid, round(amt, 6), tx_h, time.time())
        if ADMIN_ID:
            try:
                await bot.send_message(
                    ADMIN_ID,
                    f"Новая заявка на пополнение GRAM #<b>{dep_id}</b>\nИгрок: <code>{uid}</code> (@{uname or '-'})\nСумма: <b>{amt:.6f} GRAM</b>\nTX: <code>{tx_h or '-'}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return {"ok": True, "message": f"Заявка #{dep_id} на пополнение {amt:.6f} GRAM отправлена на проверку.", "user": get_user_dict(uid)}
    raise HTTPException(status_code=400, detail="Неизвестное действие")


@app.post("/api/withdraw")
async def api_withdraw(payload: WithdrawPayload) -> Dict[str, Any]:
    u_obj = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(u_obj)
    user = sync_user(uid, uname)
    amt = round(float(payload.amount_gram or 0.0), 6)
    dest = (payload.destination or "").strip()
    if amt < MIN_WITHDRAW_GRAM:
        raise HTTPException(status_code=400, detail=f"Минимальный вывод: {MIN_WITHDRAW_GRAM} GRAM")
    if len(dest) < 3:
        raise HTTPException(status_code=400, detail="Укажите корректный адрес или @username")
    if int(user["referrals_count"]) < REQUIRED_REFERRALS:
        raise HTTPException(status_code=400, detail=f"Для вывода нужно минимум {REQUIRED_REFERRALS} рефералов")
    if not user["withdraw_unlocked"]:
        raise HTTPException(status_code=400, detail="Сначала откройте доступ к выводу (1.5 USDT)")
    row = db.fetchone("SELECT balance FROM users WHERE user_id = ?", (uid,))
    if not row or float(row[0] or 0.0) < amt:
        raise HTTPException(status_code=400, detail="Недостаточно GRAM на балансе")

    db.execute(
        "UPDATE users SET balance = ROUND(balance - ?, 10), gram_withdrawn = ROUND(COALESCE(gram_withdrawn, 0) + ?, 10), gram_withdraw_address = ? WHERE user_id = ?",
        (amt, amt, dest, uid),
    )
    wid = db.insert_withdrawal(uid, amt, dest, time.time())
    if ADMIN_ID:
        try:
            await bot.send_message(
                ADMIN_ID,
                f"Новая заявка на вывод GRAM #<b>{wid}</b>\nИгрок: <code>{uid}</code> (@{uname or '-'})\nСумма: <b>{amt:.6f} GRAM</b>\nРеквизиты: <code>{dest}</code>",
                parse_mode="HTML",
            )
        except Exception:
            pass
    return {"ok": True, "message": f"Заявка #{wid} на вывод {amt:.6f} GRAM создана!", "user": get_user_dict(uid)}


@app.post("/api/admin/overview")
async def api_admin_overview(payload: AuthPayload) -> Dict[str, Any]:
    require_admin_user(payload.init_data)
    return {"ok": True, **get_admin_overview_payload()}


@app.post("/api/admin/backup")
async def api_admin_backup(payload: AuthPayload) -> Dict[str, Any]:
    require_admin_user(payload.init_data)
    ok = await push_db_to_telegram(force=True)
    if not ok:
        raise HTTPException(status_code=400, detail="Не удалось отправить бэкап (проверьте BACKUP_CHAT_ID и SQLite)")
    return {"ok": True, "message": "Бэкап базы данных отправлен в Telegram!"}


@app.post("/api/admin/user/lookup")
async def api_admin_user_lookup(payload: AdminLookupUserPayload) -> Dict[str, Any]:
    require_admin_user(payload.init_data)
    target = get_admin_user_payload(int(payload.target_user_id))
    return {"ok": True, "target_user": target}


@app.post("/api/admin/user/balance")
async def api_admin_user_balance(payload: AdminBalancePayload) -> Dict[str, Any]:
    admin_uid, _ = require_admin_user(payload.init_data)
    target_uid = int(payload.target_user_id)
    cur = get_admin_user_payload(target_uid)
    mode = (payload.mode or "delta").strip().lower()
    amt = float(payload.amount or 0.0)
    if mode == "set":
        new_bal = max(0.0, round(amt, 8))
    else:
        new_bal = max(0.0, round(float(cur["balance"]) + amt, 8))
    db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, target_uid))
    updated = get_admin_user_payload(target_uid)
    return {
        "ok": True,
        "message": f"Баланс UID {target_uid}: {new_bal:.8f} GRAM",
        "target_user": updated,
        "user": get_user_dict(admin_uid),
    }


@app.post("/api/admin/deposit/decision")
async def api_admin_deposit_decision(payload: AdminRequestActionPayload) -> Dict[str, Any]:
    admin_uid, _ = require_admin_user(payload.init_data)
    _, msg = await process_deposit_decision(int(payload.request_id), bool(payload.approve))
    return {"ok": True, "message": msg, "user": get_user_dict(admin_uid)}


@app.post("/api/admin/withdrawal/decision")
async def api_admin_withdrawal_decision(payload: AdminRequestActionPayload) -> Dict[str, Any]:
    admin_uid, _ = require_admin_user(payload.init_data)
    _, msg = await process_withdrawal_decision(int(payload.request_id), bool(payload.approve))
    return {"ok": True, "message": msg, "user": get_user_dict(admin_uid)}


def build_start_keyboard(bot_username: str, uid: int) -> InlineKeyboardMarkup:
    ref_link = f"https://t.me/{bot_username}?start=ref_{uid}" if bot_username else ""
    rows: List[List[InlineKeyboardButton]] = []
    if WEBAPP_URL:
        rows.append([InlineKeyboardButton(text="Открыть Gram Miner", web_app=WebAppInfo(url=WEBAPP_URL))])
    if ref_link:
        rows.append([InlineKeyboardButton(text="Поделиться реферальной ссылкой", url=f"https://t.me/share/url?url={urllib.parse.quote(ref_link)}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if not message.from_user:
        return
    uid = int(message.from_user.id)
    uname = str(message.from_user.username or "")
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if arg.startswith("ref_"):
        try:
            ref_id = int(arg.replace("ref_", "", 1))
            register_referral(uid, uname, ref_id)
        except ValueError:
            sync_user(uid, uname)
    else:
        sync_user(uid, uname)

    me = await bot.get_me()
    bot_uname = str(me.username or "")
    ref_link = f"https://t.me/{bot_uname}?start=ref_{uid}" if bot_uname else f"ref_{uid}"
    text = (
        "<b>Gram Miner</b> — майнинг GRAM, ферма, кейсы, рейды на боссов, группы и задания.\n\n"
        f"Ваша реферальная ссылка:\n<code>{ref_link}</code>"
    )
    await message.answer(text, parse_mode="HTML", reply_markup=build_start_keyboard(bot_uname, uid))


@dp.message(Command("id"))
async def cmd_id(message: Message) -> None:
    if not message.from_user:
        return
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")


@dp.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if not message.from_user or not _is_admin(int(message.from_user.id)):
        return
    ov = get_admin_overview_payload()
    text = (
        "<b>Админ-панель Gram Miner</b>\n"
        f"Игроков: <b>{ov['total_users']}</b> • Групп: <b>{ov['total_groups']}</b>\n"
        f"Суммарный баланс: <b>{ov['total_balance_gram']:.6f} GRAM</b>\n"
        f"Всего кликов: <b>{ov['total_taps_all']}</b>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Бэкап БД", callback_data="adm_backup")],
    ])
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@dp.callback_query(F.data == "adm_backup")
async def cb_adm_backup(callback: CallbackQuery) -> None:
    if not callback.from_user or not _is_admin(int(callback.from_user.id)):
        await callback.answer("Нет доступа", show_alert=True)
        return
    ok = await push_db_to_telegram(force=True)
    await callback.answer("Бэкап отправлен!" if ok else "Ошибка бэкапа", show_alert=True)


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is required")
    port = int(os.getenv("PORT", "8000") or 8000)
    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
