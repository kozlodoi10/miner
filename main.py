import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import time
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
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
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None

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

QUESTS = [
    {
        "id": "taps_100",
        "title": "Первая сотня кликов",
        "desc": "Совершите 100 кликов в шахте",
        "reward": 0.00001,
        "type": "taps",
        "target": 100,
    },
    {
        "id": "taps_500",
        "title": "Оператор ядра",
        "desc": "Совершите 500 кликов в шахте",
        "reward": 0.00004,
        "type": "taps",
        "target": 500,
    },
    {
        "id": "upgrade_3",
        "title": "Инженер фермы",
        "desc": "Купите суммарно 3 уровня прокачки за GRAM",
        "reward": 0.00005,
        "type": "gram_levels",
        "target": 3,
    },
    {
        "id": "refs_5",
        "title": "Разведка сети",
        "desc": "Пригласите 5 друзей по реферальной ссылке",
        "reward": 0.00015,
        "type": "refs",
        "target": 5,
    },
    {
        "id": "server_1",
        "title": "Свой сервер",
        "desc": "Купите любой сервер за USDT",
        "reward": 0.00025,
        "type": "usdt_servers",
        "target": 1,
    },
]

USE_PG = bool(DATABASE_URL)


class DBAdapter:
    def __init__(self):
        if USE_PG:
            if psycopg2 is None:
                raise RuntimeError("Установите psycopg2-binary в requirements.txt для работы с PostgreSQL")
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

    def upsert_invoice(self, invoice_id: str, user_id: int, kind: str, item_id: str, label: str, amount_usdt: float, status: str, created_at: float):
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

    def init_schema(self):
        id_col = "SERIAL PRIMARY KEY" if USE_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
        big_int = "BIGINT" if USE_PG else "INTEGER"
        self.execute(f"""
        CREATE TABLE IF NOT EXISTS users (
            user_id {big_int} PRIMARY KEY,
            username TEXT,
            balance DOUBLE PRECISION DEFAULT 0.0,
            energy DOUBLE PRECISION DEFAULT 1000.0,
            max_energy INTEGER DEFAULT 1000,
            tap_power DOUBLE PRECISION DEFAULT 0.00000005,
            auto_per_sec DOUBLE PRECISION DEFAULT 0.00000001,
            total_taps {big_int} DEFAULT 0,
            referrals_count INTEGER DEFAULT 0,
            referred_by {big_int},
            withdraw_unlocked INTEGER DEFAULT 0,
            levels_json TEXT DEFAULT '{{}}',
            upgrades_json TEXT DEFAULT '{{}}',
            claimed_quests_json TEXT DEFAULT '[]',
            created_at DOUBLE PRECISION,
            last_update DOUBLE PRECISION
        )
        """)
        self.execute(f"""
        CREATE TABLE IF NOT EXISTS invoices (
            invoice_id TEXT PRIMARY KEY,
            user_id {big_int} NOT NULL,
            kind TEXT NOT NULL,
            item_id TEXT NOT NULL,
            label TEXT DEFAULT '',
            amount_usdt DOUBLE PRECISION NOT NULL,
            status TEXT DEFAULT 'active',
            fulfilled INTEGER DEFAULT 0,
            created_at DOUBLE PRECISION
        )
        """)
        self.execute(f"""
        CREATE TABLE IF NOT EXISTS withdrawals (
            id {id_col},
            user_id {big_int} NOT NULL,
            amount_gram DOUBLE PRECISION NOT NULL,
            destination TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            created_at DOUBLE PRECISION
        )
        """)


db = DBAdapter()
db.init_schema()


def calc_cost(up: dict, current_level: int) -> float:
    return round(float(up["base_cost"]) * (float(up["mult"]) ** max(0, current_level)), 10)


def is_quest_completed(quest: dict, user_row: tuple) -> bool:
    total_taps = int(user_row[7] or 0)
    refs = int(user_row[8] or 0)
    levels = json.loads(user_row[11] or "{}")
    upgrades = json.loads(user_row[12] or "{}")

    qtype = quest["type"]
    target = quest["target"]
    if qtype == "taps":
        return total_taps >= int(target)
    if qtype == "gram_levels":
        return sum(int(v or 0) for v in levels.values()) >= int(target)
    if qtype == "refs":
        return refs >= int(target)
    if qtype == "usdt_servers":
        return sum(int(v or 0) for v in upgrades.values()) >= int(target)
    return False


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
    r = db.fetchone("SELECT * FROM users WHERE user_id = ?", (user_id,))
    if not r:
        return None
    levels = json.loads(r[11] or "{}")
    upgrades = json.loads(r[12] or "{}")
    claimed = json.loads(r[13] or "[]")

    gram_costs = {}
    for k, up in {**CLICK_UPGRADES, **GRAM_MINERS}.items():
        gram_costs[k] = calc_cost(up, int(levels.get(k, 0)))

    quests_state = []
    for q in QUESTS:
        done = is_quest_completed(q, r)
        is_claimed = q["id"] in claimed
        progress_val = 0
        if q["type"] == "taps":
            progress_val = min(int(q["target"]), int(r[7] or 0))
        elif q["type"] == "gram_levels":
            progress_val = min(int(q["target"]), sum(int(v or 0) for v in levels.values()))
        elif q["type"] == "refs":
            progress_val = min(int(q["target"]), int(r[8] or 0))
        elif q["type"] == "usdt_servers":
            progress_val = min(int(q["target"]), sum(int(v or 0) for v in upgrades.values()))

        quests_state.append(
            {
                "id": q["id"],
                "title": q["title"],
                "desc": q["desc"],
                "reward": q["reward"],
                "progress": progress_val,
                "target": q["target"],
                "completed": done,
                "claimed": is_claimed,
            }
        )

    history = get_user_history(user_id)
    global_stats = get_global_stats(user_id)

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
        "quests": quests_state,
        "created_at": float(r[14] or time.time()),
        "total_paid_usdt": history["total_paid_usdt"],
        "deposits": history["deposits"],
        "withdrawals": history["withdrawals"],
        "global_stats": global_stats,
        "storage_backend": "PostgreSQL" if USE_PG else "SQLite",
    }


def sync_user(user_id: int, username: str = ""):
    now = time.time()
    row = db.fetchone("SELECT * FROM users WHERE user_id = ?", (user_id,))
    if not row:
        db.execute(
            """INSERT INTO users (
                   user_id, username, balance, energy, max_energy,
                   tap_power, auto_per_sec, total_taps, referrals_count,
                   referred_by, withdraw_unlocked, levels_json, upgrades_json,
                   claimed_quests_json, created_at, last_update
               ) VALUES (?, ?, 0.0, ?, ?, ?, ?, 0, 0, NULL, 0, '{}', '{}', '[]', ?, ?)""",
            (
                user_id,
                username,
                MAX_ENERGY_BASE,
                MAX_ENERGY_BASE,
                BASE_TAP_POWER,
                BASE_AUTO_PER_SEC,
                now,
                now,
            ),
        )
        return get_user_dict(user_id)

    balance = float(row[2])
    energy = float(row[3])
    max_energy = int(row[4])
    auto_per_sec = float(row[6])
    last_update = float(row[15] or now)
    elapsed = max(0.0, now - last_update)

    new_energy = min(float(max_energy), energy + elapsed * ENERGY_REGEN_PER_SEC)
    new_balance = round(balance + elapsed * auto_per_sec, 10)

    db.execute(
        """UPDATE users
           SET balance = ?, energy = ?, last_update = ?, username = COALESCE(NULLIF(?, ''), username)
           WHERE user_id = ?""",
        (new_balance, new_energy, now, username, user_id),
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


class ClaimQuestPayload(BaseModel):
    init_data: str
    quest_id: str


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
      --bg: #050811;
      --surface: rgba(15, 23, 42, 0.84);
      --border: rgba(148, 163, 184, 0.14);
      --border-hi: rgba(56, 189, 248, 0.42);
      --cyan: #38bdf8;
      --indigo: #818cf8;
      --emerald: #34d399;
      --usdt: #26a17b;
      --amber: #fbbf24;
      --rose: #fb7185;
      --text: #f8fafc;
      --muted: #94a3b8;
      --num: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      margin: 0;
      min-height: 100vh;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", Roboto, sans-serif;
      background:
        radial-gradient(ellipse 85% 45% at 50% -8%, rgba(56, 189, 248, 0.24), transparent 65%),
        radial-gradient(ellipse 65% 35% at 88% 15%, rgba(129, 140, 248, 0.15), transparent 60%),
        var(--bg);
      color: var(--text);
      display: flex;
      flex-direction: column;
      padding: 12px 12px 26px;
      gap: 10px;
      user-select: none;
    }
    .mono { font-family: var(--num); font-variant-numeric: tabular-nums; }
    .header-card {
      background: linear-gradient(160deg, rgba(20, 30, 54, 0.94), rgba(9, 14, 26, 0.97));
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 13px 15px;
    }
    .header-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .profile-box { display: flex; align-items: center; gap: 10px; min-width: 0; }
    .avatar-wrap {
      width: 38px; height: 38px; border-radius: 50%;
      border: 1.5px solid rgba(125, 211, 252, 0.65);
      background: linear-gradient(135deg, #1e3a8a, #0f172a);
      display: flex; align-items: center; justify-content: center;
      font-weight: 800; font-size: 14px; color: #e0f2fe;
      overflow: hidden; flex-shrink: 0;
    }
    .avatar-wrap img { width: 100%; height: 100%; object-fit: cover; display: none; }
    .user-meta { display: flex; flex-direction: column; min-width: 0; }
    .user-name { font-size: 13px; font-weight: 800; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .brand { display: inline-flex; align-items: center; gap: 6px; font-size: 10px; font-weight: 700; letter-spacing: 0.04em; color: var(--muted); margin-top: 2px; }
    .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--emerald); box-shadow: 0 0 8px var(--emerald); }
    .auto-pill { font-size: 10px; font-weight: 700; color: #a5f3fc; background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.28); padding: 4px 8px; border-radius: 999px; white-space: nowrap; }

    .bal-row { margin-top: 8px; font-size: 25px; font-weight: 800; }
    .bal-unit { font-size: 12px; color: var(--cyan); margin-left: 5px; }
    .metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--border); }
    .metric { background: rgba(2, 6, 23, 0.52); border-radius: 12px; padding: 7px 10px; }
    .metric-l { font-size: 10px; text-transform: uppercase; color: var(--muted); }
    .metric-v { font-size: 11px; font-weight: 700; margin-top: 2px; }

    .tabs {
      display: grid;
      grid-template-columns: repeat(5, 1fr);
      gap: 3px;
      background: rgba(11, 17, 32, 0.92);
      padding: 4px;
      border-radius: 15px;
      border: 1px solid var(--border);
    }
    .tab-btn {
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      padding: 8px 2px;
      border-radius: 11px;
      font-weight: 700;
      font-size: 10px;
      cursor: pointer;
    }
    .tab-btn.active { background: #1e293b; color: var(--text); border-color: var(--border-hi); }

    .panel { display: none; flex-direction: column; gap: 10px; flex: 1; }
    .panel.active { display: flex; animation: panelIn 0.2s ease; }
    @keyframes panelIn { from { opacity: 0; transform: translateY(5px); } to { opacity: 1; transform: translateY(0); } }

    .hero-mine { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 18px; }
    .mine-wrap { position: relative; width: 224px; height: 224px; display: flex; align-items: center; justify-content: center; }
    .ripple {
      position: absolute; width: 196px; height: 196px; border-radius: 50%;
      border: 2px solid rgba(56, 189, 248, 0.65); pointer-events: none;
      animation: rippleOut 0.55s ease-out forwards;
    }
    @keyframes rippleOut { 0% { opacity: 0.85; transform: scale(0.96); } 100% { opacity: 0; transform: scale(1.24); } }
    .mine-btn {
      position: relative; z-index: 2; width: 198px; height: 198px; border-radius: 50%;
      border: 2px solid rgba(125, 211, 252, 0.6);
      background: radial-gradient(circle at 35% 25%, rgba(56, 189, 248, 0.3), transparent 58%), linear-gradient(160deg, #172544, #070b14 78%);
      color: var(--text); cursor: pointer;
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 5px;
      box-shadow: 0 14px 38px rgba(2, 6, 23, 0.8), inset 0 0 22px rgba(56, 189, 248, 0.14);
      transition: transform 0.06s ease;
    }
    .mine-btn:active, .mine-btn.tapped { transform: scale(0.93); }
    .mine-title { font-size: 17px; font-weight: 800; letter-spacing: 0.06em; }
    .mine-sub { font-size: 11px; font-weight: 700; color: #7dd3fc; background: rgba(56, 189, 248, 0.15); padding: 3px 10px; border-radius: 999px; }
    .float-gain { position: absolute; z-index: 5; pointer-events: none; font-weight: 800; font-size: 12px; color: #7dd3fc; text-shadow: 0 2px 10px rgba(0,0,0,0.85); animation: floatUp 0.72s ease-out forwards; }
    @keyframes floatUp { 0% { opacity: 1; transform: translateY(0) scale(0.95); } 100% { opacity: 0; transform: translateY(-76px) scale(1.08); } }

    .card { background: var(--surface); border: 1px solid var(--border); border-radius: 17px; padding: 13px 14px; }
    .energy-card { width: 100%; max-width: 390px; }
    .energy-head { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); margin-bottom: 7px; font-weight: 600; }
    .bar { height: 9px; border-radius: 999px; background: rgba(2, 6, 23, 0.85); overflow: hidden; }
    .fill { height: 100%; width: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--cyan), var(--indigo)); transition: width 0.2s ease; }

    .sec-head { font-size: 11px; font-weight: 800; letter-spacing: 0.05em; text-transform: uppercase; color: #cbd5e1; margin-top: 2px; }
    .item-card { background: rgba(18, 27, 46, 0.9); border: 1px solid var(--border); border-radius: 16px; padding: 12px 13px; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
    .item-title { font-weight: 800; font-size: 14px; }
    .badge { font-size: 10px; font-weight: 700; color: #e2e8f0; background: rgba(148, 163, 184, 0.16); padding: 2px 7px; border-radius: 999px; margin-left: 6px; }
    .item-desc { font-size: 11px; color: var(--muted); margin-top: 3px; }
    .item-stat { font-size: 11px; color: #7dd3fc; font-weight: 700; margin-top: 5px; }

    .btn-gram { border: none; border-radius: 12px; padding: 10px 11px; background: linear-gradient(135deg, #38bdf8, #2563eb); color: #fff; font-weight: 800; font-size: 10px; cursor: pointer; white-space: nowrap; }
    .btn-usdt { border: none; border-radius: 12px; padding: 10px 12px; background: linear-gradient(135deg, var(--usdt), #047857); color: #fff; font-weight: 800; font-size: 11px; cursor: pointer; white-space: nowrap; }
    .btn-claim { border: none; border-radius: 12px; padding: 10px 12px; background: linear-gradient(135deg, #34d399, #059669); color: #04130d; font-weight: 800; font-size: 11px; cursor: pointer; white-space: nowrap; }
    .btn-disabled { border: 1px solid var(--border); border-radius: 12px; padding: 10px 11px; background: rgba(30, 41, 59, 0.55); color: var(--muted); font-weight: 700; font-size: 10px; white-space: nowrap; }

    .btn-sec { width: 100%; margin-top: 9px; border: 1px solid var(--border-hi); border-radius: 12px; padding: 10px; background: rgba(56, 189, 248, 0.12); color: #e0f2fe; font-weight: 700; font-size: 12px; cursor: pointer; }
    .btn-main { width: 100%; margin-top: 10px; border: none; border-radius: 12px; padding: 12px; background: linear-gradient(135deg, #38bdf8, #4f46e5); color: #fff; font-weight: 800; font-size: 13px; cursor: pointer; }

    .input { width: 100%; margin-top: 8px; background: rgba(2, 6, 23, 0.75); border: 1px solid var(--border); border-radius: 11px; padding: 11px 12px; color: var(--text); font-size: 13px; }
    .ref-box { background: rgba(2, 6, 23, 0.75); border: 1px solid var(--border); border-radius: 11px; padding: 9px 11px; font-size: 11px; color: #93c5fd; word-break: break-all; margin-top: 8px; }
    .hint { font-size: 11px; color: var(--muted); margin-top: 5px; line-height: 1.4; }
    .ok { color: var(--emerald); font-weight: 700; }
    .warn { color: var(--amber); font-weight: 700; }
    .bad { color: var(--rose); font-weight: 700; }
    .check-box { display: none; flex-direction: column; gap: 8px; background: rgba(38, 161, 123, 0.14); border: 1px solid rgba(52, 211, 153, 0.35); border-radius: 14px; padding: 11px; font-size: 12px; }

    .stat-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }
    .stat-box { background: rgba(2, 6, 23, 0.55); border: 1px solid var(--border); border-radius: 12px; padding: 9px 10px; }
    .stat-k { font-size: 10px; color: var(--muted); text-transform: uppercase; }
    .stat-v { font-size: 12px; font-weight: 800; margin-top: 3px; color: #f1f5f9; }

    .hist-list { display: flex; flex-direction: column; gap: 7px; margin-top: 8px; max-height: 220px; overflow-y: auto; }
    .hist-row {
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      background: rgba(2, 6, 23, 0.52); border: 1px solid rgba(148, 163, 184, 0.1);
      border-radius: 12px; padding: 9px 11px; font-size: 11px;
    }
    .hist-title { font-weight: 700; color: #e2e8f0; }
    .hist-sub { font-size: 10px; color: var(--muted); margin-top: 2px; }
    .leader-row {
      display: flex; justify-content: space-between; align-items: center; gap: 8px;
      background: rgba(2, 6, 23, 0.52); border: 1px solid var(--border);
      border-radius: 12px; padding: 9px 11px; font-size: 11px;
    }
    .leader-row.me { border-color: rgba(56, 189, 248, 0.55); background: rgba(56, 189, 248, 0.1); }
  </style>
</head>
<body>
  <div class="header-card">
    <div class="header-top">
      <div class="profile-box">
        <div class="avatar-wrap" id="avatarWrap">
          <img id="avatarImg" alt="Avatar" />
          <span id="avatarFallback">G</span>
        </div>
        <div class="user-meta">
          <span class="user-name" id="userName">Майнер</span>
          <span class="brand"><span class="dot"></span><span id="saveStatus">Аккаунт сохранён • авто 0.00000001/с</span></span>
        </div>
      </div>
      <div class="auto-pill mono" id="autoBadge">+0.00000001/с</div>
    </div>
    <div class="bal-row mono"><span id="gramBalance">0.00000000</span><span class="bal-unit">GRAM</span></div>
    <div class="metrics">
      <div class="metric"><div class="metric-l">Сила клика</div><div class="metric-v mono" id="tapRate">+0.00000005</div></div>
      <div class="metric"><div class="metric-l">Рефералы</div><div class="metric-v mono" id="headerRefs">0 / 15</div></div>
    </div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" data-tab="mine">⛏ Майн</button>
    <button class="tab-btn" data-tab="farm">🖥 Ферма</button>
    <button class="tab-btn" data-tab="quests">📋 Задачи</button>
    <button class="tab-btn" data-tab="ref">💸 Вывод</button>
    <button class="tab-btn" data-tab="profile">👤 Профиль</button>
  </div>

  <div class="panel active" id="panel-mine">
    <div class="hero-mine">
      <div class="mine-wrap" id="mineWrap">
        <button class="mine-btn" id="mineBtn">
          <span style="font-size:28px;">⛏</span>
          <span class="mine-title">ДОБЫТЬ</span>
          <span class="mine-sub mono" id="mineSub">+0.00000005</span>
        </button>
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
      <button class="btn-gram" id="checkInvoiceBtn">Проверить оплату</button>
    </div>

    <div class="sec-head">Прокачка кликера (за GRAM)</div>
    <div id="clickUpgradesList" style="display:flex; flex-direction:column; gap:8px;"></div>

    <div class="sec-head">Автомайнеры и серверы (за GRAM)</div>
    <div id="gramMinersList" style="display:flex; flex-direction:column; gap:8px;"></div>

    <div class="sec-head">Серверы ускорения (за USDT)</div>
    <div id="usdtServersList" style="display:flex; flex-direction:column; gap:8px;"></div>
  </div>

  <div class="panel" id="panel-quests">
    <div class="sec-head">Задания с наградами в GRAM</div>
    <div id="questsList" style="display:flex; flex-direction:column; gap:8px;"></div>
  </div>

  <div class="panel" id="panel-ref">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">Рефералы</span>
        <span class="mono" style="color:var(--cyan); font-weight:800;" id="refProgress">0 / 15</span>
      </div>
      <div class="hint">Условия вывода: <b>50 GRAM</b>, <b>15 друзей</b> и взнос <b>1 USDT</b>.</div>
      <div class="bar" style="margin-top:8px;"><div class="fill" id="refFill" style="width:0%;"></div></div>
      <div class="ref-box mono" id="refLinkBox">Загрузка ссылки...</div>
      <button class="btn-sec" id="copyRefBtn">Скопировать реферальную ссылку</button>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">Взнос 1 USDT для вывода</div>
      <div class="hint" id="unlockStatus">Статус: <span class="warn">Не оплачен (1.00 USDT)</span></div>
      <button class="btn-usdt" style="width:100%; margin-top:9px; padding:11px;" id="unlockWithdrawBtn">Оплатить взнос 1.00 USDT</button>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">Заявка на вывод (через админа)</div>
      <div class="hint" id="withdrawStatus">Проверка условий...</div>
      <input class="input mono" id="withdrawAmount" type="number" step="0.0000001" min="50" placeholder="Сумма GRAM (от 50)" />
      <input class="input" id="withdrawDest" type="text" placeholder="Кошелёк или @username" />
      <button class="btn-main" id="withdrawBtn">Отправить заявку администратору</button>
    </div>
  </div>

  <div class="panel" id="panel-profile">
    <div class="card">
      <div style="font-weight:800; font-size:14px;">Профиль и личная статистика</div>
      <div class="hint" id="profileIdLine">ID: — • Взнос 1 USDT: не оплачен</div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">Всего кликов</div><div class="stat-v mono" id="stTaps">0</div></div>
        <div class="stat-box"><div class="stat-k">Внесено USDT</div><div class="stat-v mono" id="stPaidUsdt">0.00 USDT</div></div>
        <div class="stat-box"><div class="stat-k">Автомайнинг</div><div class="stat-v mono" id="stAuto">0.00000001/с</div></div>
        <div class="stat-box"><div class="stat-k">Приглашено</div><div class="stat-v mono" id="stRefs">0</div></div>
      </div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">История депозитов (USDT)</div>
      <div class="hist-list" id="depositsHistory"><div class="hint">Депозитов пока нет.</div></div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">История выводов (GRAM)</div>
      <div class="hist-list" id="withdrawalsHistory"><div class="hint">Заявок на вывод пока нет.</div></div>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">Общая статистика участников и топ</div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-k">Участников</div><div class="stat-v mono" id="glUsers">0</div></div>
        <div class="stat-box"><div class="stat-k">Баланс всех</div><div class="stat-v mono" id="glBalance">0.00000000</div></div>
        <div class="stat-box"><div class="stat-k">Кликов всего</div><div class="stat-v mono" id="glTaps">0</div></div>
        <div class="stat-box"><div class="stat-k">Общий авто/с</div><div class="stat-v mono" id="glAuto">0.00000000</div></div>
      </div>
      <div class="hist-list" id="leaderboardList" style="margin-top:10px;"><div class="hint">Загрузка рейтинга...</div></div>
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
      document.getElementById("avatarFallback").textContent = fullName.trim().charAt(0).toUpperCase() || "G";
      if (tgUser.photo_url) {
        const img = document.getElementById("avatarImg");
        img.src = tgUser.photo_url;
        img.style.display = "block";
        document.getElementById("avatarFallback").style.display = "none";
      }
    }

    const CLICK_ITEMS = [
      { id: "drill_mk1", title: "Ударный бур", desc: "Небольшой прирост ручного удара", bonus: "+0.00000005 к клику" },
      { id: "overdrive_tap", title: "Микро-импульс", desc: "Точечный разгон силы клика", bonus: "+0.00000015 к клику" },
      { id: "battery_cell", title: "Батарея ядра", desc: "Увеличивает макс. запас энергии", bonus: "+200 энергии" }
    ];

    const GRAM_SERVER_ITEMS = [
      { id: "mini_rig", title: "Автомайнер S1", desc: "Тихая фоновая добыча GRAM", bonus: "+0.00000001/сек" },
      { id: "server_rack", title: "Серверная стойка", desc: "Небольшой автомайнинг + батарея", bonus: "+0.00000005/сек • +150⚡" }
    ];

    const USDT_SERVER_ITEMS = [
      { id: "gpu_node", title: "GPU Node", desc: "Клик +0.00000020 • Авто +0.00000008/с • +400⚡", price: 1.0 },
      { id: "blade_server", title: "Blade Server", desc: "Клик +0.00000100 • Авто +0.00000030/с • +800⚡", price: 3.5 },
      { id: "datacenter_rack", title: "Datacenter Rack", desc: "Клик +0.00000400 • Авто +0.00000120/с • +2000⚡", price: 10.0 }
    ];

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
      quests: [],
      total_paid_usdt: 0,
      deposits: [],
      withdrawals: [],
      storage_backend: "",
      global_stats: {
        total_users: 0,
        total_balance_gram: 0,
        total_taps_all: 0,
        total_auto_per_sec: 0,
        leaderboard: []
      }
    };

    let botUsername = "bigstok_bot";
    let pendingTaps = 0;
    let activeInvoiceId = null;

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`panel-${btn.dataset.tab}`).classList.add("active");
        if (btn.dataset.tab === "profile") loadState();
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

    function renderGramList(containerId, items) {
      const el = document.getElementById(containerId);
      el.innerHTML = "";
      items.forEach(item => {
        const lvl = (state.levels && state.levels[item.id]) || 0;
        const cost = (state.gram_costs && state.gram_costs[item.id]) || 0.00004;
        const card = document.createElement("div");
        card.className = "item-card";
        card.innerHTML = `
          <div>
            <div class="item-title">${item.title}<span class="badge mono">ур. ${lvl}</span></div>
            <div class="item-desc">${item.desc}</div>
            <div class="item-stat mono">${item.bonus}</div>
          </div>
          <button class="btn-gram mono">${Number(cost).toFixed(8)}<br/>GRAM</button>
        `;
        card.querySelector("button").addEventListener("click", () => buyGramUpgrade(item.id));
        el.appendChild(card);
      });
    }

    function renderFarm() {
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
            <div class="item-title">${item.title}<span class="badge mono">x${cnt}</span></div>
            <div class="item-desc">${item.desc}</div>
          </div>
          <button class="btn-usdt mono">${item.price.toFixed(2)} USDT</button>
        `;
        card.querySelector("button").addEventListener("click", () => startServerInvoice(item.id));
        uEl.appendChild(card);
      });
    }

    function renderQuests() {
      const qEl = document.getElementById("questsList");
      qEl.innerHTML = "";
      (state.quests || []).forEach(q => {
        const card = document.createElement("div");
        card.className = "item-card";
        let btnHtml = `<button class="btn-disabled mono">${q.progress}/${q.target}</button>`;
        if (q.claimed) btnHtml = `<button class="btn-disabled mono">Получено</button>`;
        else if (q.completed) btnHtml = `<button class="btn-claim mono" data-qid="${q.id}">+${Number(q.reward).toFixed(5)}</button>`;
        card.innerHTML = `
          <div>
            <div class="item-title">${q.title}<span class="badge mono">${q.progress}/${q.target}</span></div>
            <div class="item-desc">${q.desc}</div>
            <div class="item-stat mono">Награда: +${Number(q.reward).toFixed(5)} GRAM</div>
          </div>
          ${btnHtml}
        `;
        const claimBtn = card.querySelector(".btn-claim");
        if (claimBtn) claimBtn.addEventListener("click", () => claimQuest(q.id));
        qEl.appendChild(card);
      });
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
        ? `Статус: <span class="ok">Оплачен (1.00 USDT) — доступ открыт</span>`
        : `Статус: <span class="warn">Не оплачен (нужен взнос 1.00 USDT)</span>`;

      const refsOk = refs >= reqRefs;
      const balOk = bal >= minW;
      document.getElementById("withdrawStatus").innerHTML =
        `GRAM: <span class="mono ${balOk ? "ok" : "warn"}">${bal.toFixed(2)}</span>/${minW} • ` +
        `Друзья: <span class="mono ${refsOk ? "ok" : "warn"}">${refs}</span>/${reqRefs} • ` +
        `Взнос: <span class="${unlocked ? "ok" : "warn"}">${unlocked ? "OK" : "1 USDT"}</span>`;
    }

    function renderProfileAndStats() {
      const uid = state.user_id || "—";
      const uname = state.username ? `@${state.username}` : "без @username";
      const unlocked = Boolean(state.withdraw_unlocked);
      const storeLabel = state.storage_backend ? ` • База: ${state.storage_backend}` : "";
      document.getElementById("profileIdLine").innerHTML =
        `ID: <span class="mono">${uid}</span> (${uname}) • Вывод: <span class="${unlocked ? "ok" : "warn"}">${unlocked ? "разблокирован" : "нужен 1 USDT"}</span>${storeLabel}`;

      document.getElementById("stTaps").textContent = String(state.total_taps || 0);
      document.getElementById("stPaidUsdt").textContent = `${Number(state.total_paid_usdt || 0).toFixed(2)} USDT`;
      document.getElementById("stAuto").textContent = `${Number(state.auto_per_sec || 0).toFixed(8)}/с`;
      document.getElementById("stRefs").textContent = String(state.referrals_count || 0);

      const depEl = document.getElementById("depositsHistory");
      const deps = state.deposits || [];
      if (!deps.length) {
        depEl.innerHTML = `<div class="hint">Депозитов пока нет.</div>`;
      } else {
        depEl.innerHTML = deps.map(d => {
          const stClass = d.status === "paid" ? "ok" : "warn";
          const stText = d.status === "paid" ? "Оплачен" : d.status;
          return `
            <div class="hist-row">
              <div>
                <div class="hist-title">${d.label}</div>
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
          let stText = "На проверке";
          if (w.status === "approved") { stClass = "ok"; stText = "Одобрено"; }
          else if (w.status === "rejected") { stClass = "bad"; stText = "Отклонено"; }
          return `
            <div class="hist-row">
              <div>
                <div class="hist-title mono">${Number(w.amount_gram).toFixed(6)} GRAM</div>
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
        lbEl.innerHTML = lb.map(item => `
          <div class="leader-row ${item.is_me ? "me" : ""}">
            <div>
              <span class="mono" style="font-weight:800; color:var(--cyan);">#${item.rank}</span>
              <span style="font-weight:700; margin-left:6px;">${item.name}</span>
              ${item.is_me ? '<span class="badge">ВЫ</span>' : ""}
            </div>
            <div class="mono" style="font-weight:800;">${Number(item.balance).toFixed(8)} GRAM</div>
          </div>
        `).join("");
      }
    }

    function render() {
      const tapStr = Number(state.tap_power).toFixed(8);
      const autoStr = Number(state.auto_per_sec).toFixed(8);
      document.getElementById("gramBalance").textContent = Number(state.balance).toFixed(8);
      document.getElementById("tapRate").textContent = `+${tapStr}`;
      document.getElementById("autoBadge").textContent = `+${autoStr}/с`;
      document.getElementById("mineSub").textContent = `+${tapStr}`;
      document.getElementById("energyText").textContent = `${Math.floor(state.energy)} / ${state.max_energy}`;
      document.getElementById("energyFill").style.width = `${Math.max(0, Math.min(100, (state.energy / Math.max(1, state.max_energy)) * 100))}%`;
      renderFarm();
      renderQuests();
      renderRefWithdraw();
      renderProfileAndStats();
    }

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
      if (!initData) return;
      try {
        const res = await fetch(`${API_URL}/api/state`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ init_data: initData })
        });
        if (res.ok) {
          const srv = await res.json();
          if (pendingTaps === 0) {
            state = srv;
            render();
          }
          document.getElementById("saveStatus").textContent = `Сохранено (${srv.storage_backend || "DB"})`;
        }
      } catch (e) {
        document.getElementById("saveStatus").textContent = "Оффлайн-режим (синхронизируем...)";
      }
    }

    const mineBtn = document.getElementById("mineBtn");
    mineBtn.addEventListener("pointerdown", (e) => {
      if (state.energy < 1) {
        if (tg.showAlert) tg.showAlert("Энергия закончилась — восстановление идёт по 1 ед./сек.");
        return;
      }
      if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");
      state.energy = Math.max(0, state.energy - 1);
      state.balance = Number(state.balance) + Number(state.tap_power);
      state.total_taps = Number(state.total_taps || 0) + 1;
      pendingTaps += 1;

      mineBtn.classList.add("tapped");
      setTimeout(() => mineBtn.classList.remove("tapped"), 90);
      spawnRipple();

      const rect = document.getElementById("mineWrap").getBoundingClientRect();
      const x = (e.clientX || rect.left + rect.width / 2) - rect.left + (Math.random() * 44 - 22);
      const y = (e.clientY || rect.top + rect.height / 2) - rect.top - 16;
      spawnGain(x, y, `+${Number(state.tap_power).toFixed(8)}`);
      render();
    });

    setInterval(() => {
      state.balance = Number(state.balance) + Number(state.auto_per_sec || 0);
      state.energy = Math.min(state.max_energy, state.energy + 1);
      render();
    }, 1000);

    setInterval(async () => {
      if (!initData) return;
      if (pendingTaps > 0) {
        const sendCount = Math.min(pendingTaps, 50);
        pendingTaps -= sendCount;
        try {
          const res = await fetch(`${API_URL}/api/mine`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ init_data: initData, taps: sendCount })
          });
          if (res.ok) {
            state = await res.json();
            render();
            document.getElementById("saveStatus").textContent = "Прогресс сохранён";
          }
        } catch (e) {}
      } else {
        await loadState();
      }
    }, 2000);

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
      tg.showAlert(`Награда +${Number(data.reward).toFixed(5)} GRAM начислена!`);
    }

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
      document.getElementById("panel-farm").classList.remove("active");
      document.getElementById("panel-mine").classList.remove("active");
      document.getElementById("panel-quests").classList.remove("active");
      document.getElementById("panel-profile").classList.remove("active");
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
    return {"status": "ok", "storage": "PostgreSQL" if USE_PG else "SQLite"}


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
    if payload.taps < 1 or payload.taps > 50:
        raise HTTPException(status_code=400, detail="Invalid taps count")
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    available_taps = min(payload.taps, int(user["energy"]))
    if available_taps <= 0:
        return user

    earned = available_taps * float(user["tap_power"])
    new_energy = max(0.0, float(user["energy"]) - available_taps)
    new_balance = round(float(user["balance"]) + earned, 10)
    new_total_taps = int(user["total_taps"]) + available_taps

    db.execute(
        """UPDATE users
           SET balance = ?, energy = ?, total_taps = ?, last_update = ?
           WHERE user_id = ?""",
        (new_balance, new_energy, new_total_taps, time.time(), uid),
    )
    return get_user_dict(uid)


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

    db.execute(
        """UPDATE users
           SET balance = ?, tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, levels_json = ?
           WHERE user_id = ?""",
        (new_bal, new_power, new_auto, new_max_e, float(new_max_e), json.dumps(levels), uid),
    )
    return get_user_dict(uid)


@app.post("/api/claim-quest")
def api_claim_quest(payload: ClaimQuestPayload):
    quest = next((q for q in QUESTS if q["id"] == payload.quest_id), None)
    if not quest:
        raise HTTPException(status_code=404, detail="Задание не найдено")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    row = db.fetchone("SELECT * FROM users WHERE user_id = ?", (uid,))
    if not row:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

    claimed = json.loads(row[13] or "[]")
    if quest["id"] in claimed:
        raise HTTPException(status_code=400, detail="Награда за это задание уже получена")

    if not is_quest_completed(quest, row):
        raise HTTPException(status_code=400, detail="Условия задания ещё не выполнены")

    reward = float(quest["reward"])
    new_bal = round(float(row[2]) + reward, 10)
    claimed.append(quest["id"])

    db.execute(
        "UPDATE users SET balance = ?, claimed_quests_json = ? WHERE user_id = ?",
        (new_bal, json.dumps(claimed), uid),
    )
    return {"ok": True, "reward": reward, "user": get_user_dict(uid)}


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
        inline_keyboard=[[InlineKeyboardButton(text="⛏ Открыть Gram Miner", web_app=WebAppInfo(url=app_url))]]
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
        db.execute("UPDATE users SET balance = ROUND((balance + ?)::numeric, 10)::double precision WHERE user_id = ?", (amt, uid)) if USE_PG else db.execute("UPDATE users SET balance = ROUND(balance + ?, 10) WHERE user_id = ?", (amt, uid))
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
