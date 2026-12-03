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

BOT_TOKEN = os.getenv("BOT_TOKEN", "9248008736:AAH4CG2wd7-GvQIJWgdknT-yWcN0fOGPyNE")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8356690949"))  # Укажите ваш числовой Telegram ID
WEBAPP_URL = os.getenv("RENDER_EXTERNAL_URL", "https://example.com")

CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "")
CRYPTO_TESTNET = os.getenv("CRYPTO_TESTNET", "true").lower() == "true"
CRYPTO_API_BASE = (
    "https://testnet-pay.crypt.bot/api"
    if CRYPTO_TESTNET
    else "https://pay.crypt.bot/api"
)

BASE_TAP_POWER = 0.0000001
BASE_AUTO_PER_SEC = 0.0000001
MAX_ENERGY_BASE = 1000
ENERGY_REGEN_PER_SEC = 3.0

MIN_WITHDRAW_GRAM = 50.0
REQUIRED_REFERRALS = 15

# Прокачка за игровой GRAM (стоимость растёт с уровнем)
GRAM_UPGRADES = {
    "drill_tap": {
        "id": "drill_tap",
        "title": "Алмазный бур",
        "desc": "Повышает добычу GRAM за каждый клик",
        "base_cost": 0.00005,
        "mult": 1.75,
        "add_power": 0.0000001,
        "add_auto": 0.0,
        "add_energy": 0,
    },
    "auto_rig": {
        "id": "auto_rig",
        "title": "Авто-ферма GRAM",
        "desc": "Увеличивает пассивную добычу в секунду",
        "base_cost": 0.0001,
        "mult": 1.85,
        "add_power": 0.0,
        "add_auto": 0.0000001,
        "add_energy": 0,
    },
    "core_cell": {
        "id": "core_cell",
        "title": "Ёмкость ядра",
        "desc": "Добавляет максимальный запас энергии",
        "base_cost": 0.00008,
        "mult": 1.7,
        "add_power": 0.0,
        "add_auto": 0.0,
        "add_energy": 250,
    },
}

# Ускорители за USDT через Crypto Pay
USDT_UPGRADES = {
    "rig_mk1": {
        "id": "rig_mk1",
        "title": "ASIC Rig v1",
        "desc": "Усиливает клик, автомайнинг и батарею",
        "price_usdt": 1.0,
        "add_power": 0.0000005,
        "add_auto": 0.0000005,
        "add_energy": 500,
    },
    "overclock_core": {
        "id": "overclock_core",
        "title": "Overclock Core",
        "desc": "Мощный разгон добычи GRAM",
        "price_usdt": 3.5,
        "add_power": 0.0000025,
        "add_auto": 0.0000020,
        "add_energy": 1000,
    },
    "quantum_cluster": {
        "id": "quantum_cluster",
        "title": "Quantum Cluster",
        "desc": "Максимальный буст добычи и энергии",
        "price_usdt": 10.0,
        "add_power": 0.0000100,
        "add_auto": 0.0000080,
        "add_energy": 2500,
    },
}

conn = sqlite3.connect("miner_v3.db", check_same_thread=False)
cur = conn.cursor()
cur.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    balance REAL DEFAULT 0.0,
    energy REAL DEFAULT 1000.0,
    max_energy INTEGER DEFAULT 1000,
    tap_power REAL DEFAULT 0.0000001,
    auto_per_sec REAL DEFAULT 0.0000001,
    total_taps INTEGER DEFAULT 0,
    referrals_count INTEGER DEFAULT 0,
    referred_by INTEGER,
    levels_json TEXT DEFAULT '{}',
    upgrades_json TEXT DEFAULT '{}',
    last_update REAL
)
""")
cur.execute("""
CREATE TABLE IF NOT EXISTS invoices (
    invoice_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    amount_usdt REAL NOT NULL,
    status TEXT DEFAULT 'active',
    fulfilled INTEGER DEFAULT 0,
    created_at REAL
)
""")
cur.execute("""
CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    amount_gram REAL NOT NULL,
    destination TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    created_at REAL
)
""")
conn.commit()


def calc_gram_upgrade_cost(up: dict, current_level: int) -> float:
    return round(float(up["base_cost"]) * (float(up["mult"]) ** max(0, current_level)), 10)


def get_user_dict(user_id: int):
    cur.execute(
        """SELECT user_id, username, balance, energy, max_energy, tap_power,
                  auto_per_sec, total_taps, referrals_count, levels_json, upgrades_json
           FROM users WHERE user_id = ?""",
        (user_id,),
    )
    r = cur.fetchone()
    if not r:
        return None
    levels = json.loads(r[9] or "{}")
    gram_costs = {}
    for k, up in GRAM_UPGRADES.items():
        lvl = int(levels.get(k, 0))
        gram_costs[k] = calc_gram_upgrade_cost(up, lvl)

    return {
        "user_id": r[0],
        "username": r[1],
        "balance": round(float(r[2]), 10),
        "energy": int(r[3]),
        "max_energy": int(r[4]),
        "tap_power": round(float(r[5]), 10),
        "auto_per_sec": round(float(r[6]), 10),
        "total_taps": int(r[7]),
        "referrals_count": int(r[8] or 0),
        "required_referrals": REQUIRED_REFERRALS,
        "min_withdraw": MIN_WITHDRAW_GRAM,
        "levels": levels,
        "gram_costs": gram_costs,
        "upgrades": json.loads(r[10] or "{}"),
    }


def sync_user(user_id: int, username: str = ""):
    now = time.time()
    cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    if not row:
        cur.execute(
            """INSERT INTO users (
                   user_id, username, balance, energy, max_energy,
                   tap_power, auto_per_sec, total_taps, referrals_count,
                   referred_by, levels_json, upgrades_json, last_update
               ) VALUES (?, ?, 0.0, ?, ?, ?, ?, 0, 0, NULL, '{}', '{}', ?)""",
            (
                user_id,
                username,
                MAX_ENERGY_BASE,
                MAX_ENERGY_BASE,
                BASE_TAP_POWER,
                BASE_AUTO_PER_SEC,
                now,
            ),
        )
        conn.commit()
        return get_user_dict(user_id)

    balance = float(row[2])
    energy = float(row[3])
    max_energy = int(row[4])
    auto_per_sec = float(row[6])
    last_update = float(row[12] or now)
    elapsed = max(0.0, now - last_update)

    new_energy = min(float(max_energy), energy + elapsed * ENERGY_REGEN_PER_SEC)
    new_balance = round(balance + elapsed * auto_per_sec, 10)

    cur.execute(
        """UPDATE users
           SET balance = ?, energy = ?, last_update = ?, username = COALESCE(NULLIF(?, ''), username)
           WHERE user_id = ?""",
        (new_balance, new_energy, now, username, user_id),
    )
    conn.commit()
    return get_user_dict(user_id)


def register_referral(new_user_id: int, new_username: str, referrer_id: int):
    if referrer_id == new_user_id:
        return
    sync_user(new_user_id, new_username)
    cur.execute("SELECT referred_by FROM users WHERE user_id = ?", (new_user_id,))
    row = cur.fetchone()
    if not row or row[0] is not None:
        return

    cur.execute("SELECT user_id FROM users WHERE user_id = ?", (referrer_id,))
    if not cur.fetchone():
        return

    cur.execute("UPDATE users SET referred_by = ? WHERE user_id = ?", (referrer_id, new_user_id))
    cur.execute(
        "UPDATE users SET referrals_count = COALESCE(referrals_count, 0) + 1 WHERE user_id = ?",
        (referrer_id,),
    )
    conn.commit()


def apply_paid_invoice(invoice_id: str) -> bool:
    cur.execute(
        "SELECT user_id, kind, item_id, fulfilled FROM invoices WHERE invoice_id = ?",
        (str(invoice_id),),
    )
    inv = cur.fetchone()
    if not inv:
        return False
    user_id, kind, item_id, fulfilled = int(inv[0]), str(inv[1]), str(inv[2]), int(inv[3])
    if fulfilled == 1:
        return True

    if kind == "upgrade":
        up = USDT_UPGRADES.get(item_id)
        if not up:
            return False
        sync_user(user_id)
        cur.execute(
            "SELECT tap_power, auto_per_sec, max_energy, upgrades_json FROM users WHERE user_id = ?",
            (user_id,),
        )
        u_row = cur.fetchone()
        if not u_row:
            return False

        new_power = round(float(u_row[0]) + float(up["add_power"]), 10)
        new_auto = round(float(u_row[1]) + float(up["add_auto"]), 10)
        new_max_energy = int(u_row[2]) + int(up["add_energy"])
        upgrades_map = json.loads(u_row[3] or "{}")
        upgrades_map[item_id] = int(upgrades_map.get(item_id, 0)) + 1

        cur.execute(
            """UPDATE users
               SET tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, upgrades_json = ?
               WHERE user_id = ?""",
            (new_power, new_auto, new_max_energy, float(new_max_energy), json.dumps(upgrades_map), user_id),
        )

    cur.execute(
        "UPDATE invoices SET status = 'paid', fulfilled = 1 WHERE invoice_id = ?",
        (str(invoice_id),),
    )
    conn.commit()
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


class CreateInvoicePayload(BaseModel):
    init_data: str
    upgrade_id: str


class DonatePayload(BaseModel):
    init_data: str
    amount_usdt: float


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
      --surface: rgba(15, 23, 42, 0.78);
      --border: rgba(148, 163, 184, 0.14);
      --border-hi: rgba(56, 189, 248, 0.36);
      --cyan: #38bdf8;
      --indigo: #818cf8;
      --emerald: #34d399;
      --usdt: #26a17b;
      --amber: #fbbf24;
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
        radial-gradient(ellipse 65% 35% at 90% 15%, rgba(129, 140, 248, 0.15), transparent 60%),
        var(--bg);
      color: var(--text);
      display: flex;
      flex-direction: column;
      padding: 12px 12px 24px;
      gap: 10px;
      user-select: none;
    }
    .mono { font-family: var(--num); font-variant-numeric: tabular-nums; }
    .header-card {
      background: linear-gradient(160deg, rgba(20, 30, 54, 0.9), rgba(9, 14, 26, 0.94));
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 13px 15px;
    }
    .header-top { display: flex; justify-content: space-between; align-items: center; }
    .brand { display: inline-flex; align-items: center; gap: 7px; font-size: 11px; font-weight: 800; letter-spacing: 0.08em; color: var(--muted); }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--emerald); box-shadow: 0 0 8px var(--emerald); }
    .auto-pill { font-size: 11px; font-weight: 700; color: #a5f3fc; background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.25); padding: 3px 9px; border-radius: 999px; }
    .bal-row { margin-top: 6px; font-size: 26px; font-weight: 800; }
    .bal-unit { font-size: 13px; color: var(--cyan); margin-left: 5px; }
    .metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--border); }
    .metric { background: rgba(2, 6, 23, 0.5); border-radius: 12px; padding: 7px 10px; }
    .metric-l { font-size: 10px; text-transform: uppercase; color: var(--muted); }
    .metric-v { font-size: 12px; font-weight: 700; margin-top: 2px; }

    .tabs {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 4px;
      background: rgba(11, 17, 32, 0.9);
      padding: 4px;
      border-radius: 15px;
      border: 1px solid var(--border);
    }
    .tab-btn {
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      padding: 9px 4px;
      border-radius: 11px;
      font-weight: 700;
      font-size: 11px;
      cursor: pointer;
    }
    .tab-btn.active { background: #1e293b; color: var(--text); border-color: var(--border-hi); }

    .panel { display: none; flex-direction: column; gap: 10px; flex: 1; }
    .panel.active { display: flex; }

    .hero-mine { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 18px; }
    .mine-wrap { position: relative; width: 214px; height: 214px; display: flex; align-items: center; justify-content: center; }
    .mine-btn {
      width: 196px; height: 196px; border-radius: 50%;
      border: 2px solid rgba(125, 211, 252, 0.55);
      background: radial-gradient(circle at 35% 25%, rgba(56, 189, 248, 0.28), transparent 58%), linear-gradient(160deg, #16233f, #070b14 78%);
      color: var(--text); cursor: pointer;
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 5px;
      box-shadow: 0 14px 36px rgba(2, 6, 23, 0.75);
      transition: transform 0.06s ease;
    }
    .mine-btn:active { transform: scale(0.94); }
    .mine-title { font-size: 17px; font-weight: 800; letter-spacing: 0.05em; }
    .mine-sub { font-size: 11px; font-weight: 700; color: #7dd3fc; background: rgba(56, 189, 248, 0.14); padding: 3px 9px; border-radius: 999px; }
    .float-gain { position: absolute; pointer-events: none; font-weight: 800; font-size: 12px; color: #7dd3fc; animation: floatUp 0.72s ease-out forwards; }
    @keyframes floatUp { 0% { opacity: 1; transform: translateY(0); } 100% { opacity: 0; transform: translateY(-72px); } }

    .card { background: var(--surface); border: 1px solid var(--border); border-radius: 17px; padding: 13px 14px; }
    .energy-card { width: 100%; max-width: 390px; }
    .energy-head { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); margin-bottom: 7px; font-weight: 600; }
    .bar { height: 9px; border-radius: 999px; background: rgba(2, 6, 23, 0.85); overflow: hidden; }
    .fill { height: 100%; width: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--cyan), var(--indigo)); transition: width 0.2s; }

    .item-card { background: rgba(18, 27, 46, 0.88); border: 1px solid var(--border); border-radius: 16px; padding: 12px 13px; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
    .item-title { font-weight: 800; font-size: 14px; }
    .badge { font-size: 10px; font-weight: 700; color: #cbd5e1; background: rgba(148, 163, 184, 0.16); padding: 2px 7px; border-radius: 999px; margin-left: 6px; }
    .item-desc { font-size: 11px; color: var(--muted); margin-top: 3px; }
    .item-stat { font-size: 11px; color: #7dd3fc; font-weight: 700; margin-top: 5px; }

    .btn-gram { border: none; border-radius: 12px; padding: 10px 12px; background: linear-gradient(135deg, #38bdf8, #2563eb); color: #fff; font-weight: 800; font-size: 11px; cursor: pointer; white-space: nowrap; }
    .btn-usdt { border: none; border-radius: 12px; padding: 10px 12px; background: linear-gradient(135deg, var(--usdt), #047857); color: #fff; font-weight: 800; font-size: 11px; cursor: pointer; white-space: nowrap; }
    .btn-sec { width: 100%; margin-top: 9px; border: 1px solid var(--border-hi); border-radius: 12px; padding: 10px; background: rgba(56, 189, 248, 0.12); color: #e0f2fe; font-weight: 700; font-size: 12px; cursor: pointer; }
    .btn-main { width: 100%; margin-top: 10px; border: none; border-radius: 12px; padding: 12px; background: linear-gradient(135deg, #38bdf8, #4f46e5); color: #fff; font-weight: 800; font-size: 13px; cursor: pointer; }

    .donate-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; margin-top: 8px; }
    .donate-preset { border: 1px solid rgba(52, 211, 153, 0.35); background: rgba(38, 161, 123, 0.14); color: #a7f3d0; border-radius: 12px; padding: 12px; font-weight: 800; font-size: 13px; cursor: pointer; }

    .input { width: 100%; margin-top: 8px; background: rgba(2, 6, 23, 0.75); border: 1px solid var(--border); border-radius: 11px; padding: 11px 12px; color: var(--text); font-size: 13px; }
    .ref-box { background: rgba(2, 6, 23, 0.75); border: 1px solid var(--border); border-radius: 11px; padding: 9px 11px; font-size: 11px; color: #93c5fd; word-break: break-all; margin-top: 8px; }
    .hint { font-size: 11px; color: var(--muted); margin-top: 5px; line-height: 1.4; }
    .ok { color: var(--emerald); font-weight: 700; }
    .warn { color: var(--amber); font-weight: 700; }
    .check-box { display: none; flex-direction: column; gap: 8px; background: rgba(38, 161, 123, 0.14); border: 1px solid rgba(52, 211, 153, 0.35); border-radius: 14px; padding: 11px; font-size: 12px; }
  </style>
</head>
<body>
  <div class="header-card">
    <div class="header-top">
      <div class="brand"><span class="dot"></span><span>GRAM MINER</span></div>
      <div class="auto-pill mono" id="autoBadge">+0.0000001/с</div>
    </div>
    <div class="bal-row mono"><span id="gramBalance">0.0000000</span><span class="bal-unit">GRAM</span></div>
    <div class="metrics">
      <div class="metric"><div class="metric-l">Клик</div><div class="metric-v mono" id="tapRate">+0.0000001</div></div>
      <div class="metric"><div class="metric-l">Рефералы</div><div class="metric-v mono" id="headerRefs">0 / 15</div></div>
    </div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" data-tab="mine">⛏ Шахта</button>
    <button class="tab-btn" data-tab="boosts">🚀 Прокачка</button>
    <button class="tab-btn" data-tab="ref">💸 Вывод</button>
    <button class="tab-btn" data-tab="donate">💚 Донат</button>
  </div>

  <div class="panel active" id="panel-mine">
    <div class="hero-mine">
      <div class="mine-wrap" id="mineWrap">
        <button class="mine-btn" id="mineBtn">
          <span style="font-size:26px;">⛏</span>
          <span class="mine-title">ДОБЫТЬ</span>
          <span class="mine-sub mono" id="mineSub">+0.0000001</span>
        </button>
      </div>
      <div class="card energy-card">
        <div class="energy-head"><span>⚡ Энергия</span><span class="mono" id="energyText">0 / 0</span></div>
        <div class="bar"><div class="fill" id="energyFill"></div></div>
      </div>
    </div>
  </div>

  <div class="panel" id="panel-boosts">
    <div class="check-box" id="pendingInvoiceBox">
      <div id="pendingInvoiceText">Счёт создан. Оплатите в CryptoBot и нажмите «Проверить оплату».</div>
      <button class="btn-gram" id="checkInvoiceBtn">Проверить оплату</button>
    </div>
    <div style="font-size:12px; font-weight:800; color:#bae6fd;">Прокачка за GRAM</div>
    <div id="gramUpgradesList" style="display:flex; flex-direction:column; gap:8px;"></div>
    <div style="font-size:12px; font-weight:800; color:#6ee7b7; margin-top:4px;">Ускорители за USDT</div>
    <div id="usdtUpgradesList" style="display:flex; flex-direction:column; gap:8px;"></div>
  </div>

  <div class="panel" id="panel-ref">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-weight:800; font-size:14px;">Рефералы</span>
        <span class="mono" style="color:var(--cyan); font-weight:800;" id="refProgress">0 / 15</span>
      </div>
      <div class="hint">Для вывода нужно <b>50 GRAM</b> и минимум <b>15 друзей</b>.</div>
      <div class="bar" style="margin-top:8px;"><div class="fill" id="refFill" style="width:0%;"></div></div>
      <div class="ref-box mono" id="refLinkBox">Загрузка ссылки...</div>
      <button class="btn-sec" id="copyRefBtn">Скопировать реферальную ссылку</button>
    </div>

    <div class="card">
      <div style="font-weight:800; font-size:14px;">Заявка на вывод (через админа)</div>
      <div class="hint" id="withdrawStatus">Проверка условий...</div>
      <input class="input mono" id="withdrawAmount" type="number" step="0.0000001" min="50" placeholder="Сумма GRAM (от 50)" />
      <input class="input" id="withdrawDest" type="text" placeholder="Кошелёк или @username" />
      <button class="btn-main" id="withdrawBtn">Отправить заявку администратору</button>
    </div>
  </div>

  <div class="panel" id="panel-donate">
    <div class="card">
      <div style="font-weight:800; font-size:14px;">Поддержать разработчика (USDT)</div>
      <div class="hint">Выберите сумму или введите свою. Счёт откроется через Crypto Pay на кошелёк администратора.</div>
      <div class="donate-grid">
        <button class="donate-preset mono" data-amt="1">1 USDT</button>
        <button class="donate-preset mono" data-amt="3">3 USDT</button>
        <button class="donate-preset mono" data-amt="5">5 USDT</button>
        <button class="donate-preset mono" data-amt="10">10 USDT</button>
      </div>
      <input class="input mono" id="customDonate" type="number" step="0.1" min="0.1" placeholder="Своя сумма в USDT (например, 2.5)" />
      <button class="btn-usdt" style="width:100%; margin-top:10px; padding:12px;" id="sendCustomDonate">Создать счёт на донат</button>
    </div>
  </div>

  <script>
    const tg = window.Telegram.WebApp;
    tg.expand();
    const API_URL = window.location.origin;
    const initData = tg.initData || "";

    const GRAM_ITEMS = [
      { id: "drill_tap", title: "Алмазный бур", desc: "Повышает добычу за клик", bonus: "+0.0000001 к клику" },
      { id: "auto_rig", title: "Авто-ферма GRAM", desc: "Повышает пассивную добычу", bonus: "+0.0000001/сек" },
      { id: "core_cell", title: "Ёмкость ядра", desc: "Увеличивает макс. энергию", bonus: "+250 энергии" }
    ];

    const USDT_ITEMS = [
      { id: "rig_mk1", title: "ASIC Rig v1", desc: "Клик +0.0000005 • Авто +0.0000005/с • +500⚡", price: 1.0 },
      { id: "overclock_core", title: "Overclock Core", desc: "Клик +0.0000025 • Авто +0.0000020/с • +1000⚡", price: 3.5 },
      { id: "quantum_cluster", title: "Quantum Cluster", desc: "Клик +0.0000100 • Авто +0.0000080/с • +2500⚡", price: 10.0 }
    ];

    let state = null;
    let botUsername = "bigstok_bot";
    let pendingTaps = 0;
    let activeInvoiceId = null;

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`panel-${btn.dataset.tab}`).classList.add("active");
      });
    });

    function spawnGain(x, y, txt) {
      const el = document.createElement("div");
      el.className = "float-gain mono";
      el.textContent = txt;
      el.style.left = `${x}px`;
      el.style.top = `${y}px`;
      document.getElementById("mineWrap").appendChild(el);
      setTimeout(() => el.remove(), 720);
    }

    function renderBoosts() {
      if (!state) return;
      const gList = document.getElementById("gramUpgradesList");
      gList.innerHTML = "";
      GRAM_ITEMS.forEach(item => {
        const lvl = (state.levels && state.levels[item.id]) || 0;
        const cost = (state.gram_costs && state.gram_costs[item.id]) || 0.00005;
        const card = document.createElement("div");
        card.className = "item-card";
        card.innerHTML = `
          <div>
            <div class="item-title">${item.title}<span class="badge mono">ур. ${lvl}</span></div>
            <div class="item-desc">${item.desc}</div>
            <div class="item-stat mono">${item.bonus}</div>
          </div>
          <button class="btn-gram mono">${Number(cost).toFixed(7)}<br/>GRAM</button>
        `;
        card.querySelector("button").addEventListener("click", () => buyGramUpgrade(item.id));
        gList.appendChild(card);
      });

      const uList = document.getElementById("usdtUpgradesList");
      uList.innerHTML = "";
      USDT_ITEMS.forEach(item => {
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
        card.querySelector("button").addEventListener("click", () => startUsdtUpgrade(item.id));
        uList.appendChild(card);
      });
    }

    function renderRefWithdraw() {
      if (!state) return;
      const refs = Number(state.referrals_count || 0);
      const reqRefs = Number(state.required_referrals || 15);
      const minW = Number(state.min_withdraw || 50);
      const bal = Number(state.balance || 0);

      document.getElementById("refProgress").textContent = `${refs} / ${reqRefs}`;
      document.getElementById("headerRefs").textContent = `${refs} / ${reqRefs}`;
      document.getElementById("refFill").style.width = `${Math.min(100, (refs / reqRefs) * 100)}%`;
      document.getElementById("refLinkBox").textContent = `https://t.me/${botUsername}?start=ref_${state.user_id}`;

      const refsOk = refs >= reqRefs;
      const balOk = bal >= minW;
      document.getElementById("withdrawStatus").innerHTML =
        `Баланс: <span class="mono ${balOk ? "ok" : "warn"}">${bal.toFixed(2)}</span> / ${minW} GRAM • ` +
        `Друзья: <span class="mono ${refsOk ? "ok" : "warn"}">${refs}</span> / ${reqRefs}`;
    }

    function render() {
      if (!state) return;
      const tapStr = Number(state.tap_power).toFixed(7);
      const autoStr = Number(state.auto_per_sec).toFixed(7);
      document.getElementById("gramBalance").textContent = Number(state.balance).toFixed(7);
      document.getElementById("tapRate").textContent = `+${tapStr}`;
      document.getElementById("autoBadge").textContent = `+${autoStr}/с`;
      document.getElementById("mineSub").textContent = `+${tapStr}`;
      document.getElementById("energyText").textContent = `${state.energy} / ${state.max_energy}`;
      document.getElementById("energyFill").style.width = `${Math.max(0, Math.min(100, (state.energy / Math.max(1, state.max_energy)) * 100))}%`;
      renderBoosts();
      renderRefWithdraw();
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
          state = await res.json();
          render();
        }
      } catch (e) {}
    }

    document.getElementById("mineBtn").addEventListener("click", (e) => {
      if (!state || state.energy <= 0) return;
      if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");
      state.energy -= 1;
      state.balance = Number(state.balance) + Number(state.tap_power);
      pendingTaps += 1;
      const rect = document.getElementById("mineWrap").getBoundingClientRect();
      const x = (e.clientX || rect.left + rect.width / 2) - rect.left + (Math.random() * 40 - 20);
      const y = (e.clientY || rect.top + rect.height / 2) - rect.top - 14;
      spawnGain(x, y, `+${Number(state.tap_power).toFixed(7)}`);
      render();
    });

    setInterval(() => {
      if (!state) return;
      state.balance = Number(state.balance) + Number(state.auto_per_sec || 0);
      state.energy = Math.min(state.max_energy, state.energy + 3);
      render();
    }, 1000);

    setInterval(async () => {
      if (!initData) return;
      if (pendingTaps > 0) {
        const sendCount = Math.min(pendingTaps, 50);
        pendingTaps -= sendCount;
        const res = await fetch(`${API_URL}/api/mine`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ init_data: initData, taps: sendCount })
        });
        if (res.ok) { state = await res.json(); render(); }
      } else if (state) {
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
      render();
    }

    function openPayUrl(url) {
      if (!url) return;
      if (tg.openTelegramLink && url.startsWith("https://t.me/")) tg.openTelegramLink(url);
      else tg.openLink(url);
    }

    async function startUsdtUpgrade(upgradeId) {
      const res = await fetch(`${API_URL}/api/create-usdt-invoice`, {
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
    }

    async function createDonate(amountUsdt) {
      const res = await fetch(`${API_URL}/api/create-donate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData, amount_usdt: amountUsdt })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Ошибка создания доната");
      openPayUrl(data.bot_invoice_url || data.pay_url);
    }

    document.querySelectorAll(".donate-preset").forEach(btn => {
      btn.addEventListener("click", () => createDonate(parseFloat(btn.dataset.amt)));
    });

    document.getElementById("sendCustomDonate").addEventListener("click", () => {
      const amt = parseFloat(document.getElementById("customDonate").value);
      if (isNaN(amt) || amt < 0.1) return tg.showAlert("Минимальный донат — 0.1 USDT");
      createDonate(amt);
    });

    document.getElementById("checkInvoiceBtn").addEventListener("click", async () => {
      if (!activeInvoiceId) return;
      const res = await fetch(`${API_URL}/api/check-usdt-invoice`, {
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
      const amount = parseFloat(document.getElementById("withdrawAmount").value);
      const dest = document.getElementById("withdrawDest").value.trim();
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

    cur.execute(
        """UPDATE users
           SET balance = ?, energy = ?, total_taps = ?, last_update = ?
           WHERE user_id = ?""",
        (new_balance, new_energy, new_total_taps, time.time(), uid),
    )
    conn.commit()
    return get_user_dict(uid)


@app.post("/api/buy-gram-upgrade")
def api_buy_gram_upgrade(payload: GramUpgradePayload):
    up = GRAM_UPGRADES.get(payload.upgrade_id)
    if not up:
        raise HTTPException(status_code=404, detail="Улучшение не найдено")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    levels = dict(user["levels"] or {})
    cur_lvl = int(levels.get(up["id"], 0))
    cost = calc_gram_upgrade_cost(up, cur_lvl)

    if float(user["balance"]) < cost:
        raise HTTPException(status_code=400, detail=f"Нужно {cost:.7f} GRAM")

    new_bal = round(float(user["balance"]) - cost, 10)
    new_power = round(float(user["tap_power"]) + float(up["add_power"]), 10)
    new_auto = round(float(user["auto_per_sec"]) + float(up["add_auto"]), 10)
    new_max_e = int(user["max_energy"]) + int(up["add_energy"])
    levels[up["id"]] = cur_lvl + 1

    cur.execute(
        """UPDATE users
           SET balance = ?, tap_power = ?, auto_per_sec = ?, max_energy = ?, energy = ?, levels_json = ?
           WHERE user_id = ?""",
        (new_bal, new_power, new_auto, new_max_e, float(new_max_e), json.dumps(levels), uid),
    )
    conn.commit()
    return get_user_dict(uid)


@app.post("/api/withdraw")
async def api_withdraw(payload: WithdrawPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    amount = float(payload.amount_gram)
    dest = (payload.destination or "").strip()
    refs = int(user["referrals_count"] or 0)
    bal = float(user["balance"])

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
    cur.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_balance, uid))
    cur.execute(
        """INSERT INTO withdrawals (user_id, amount_gram, destination, status, created_at)
           VALUES (?, ?, ?, 'pending', ?)""",
        (uid, amount, dest, time.time()),
    )
    wid = cur.lastrowid
    conn.commit()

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
                f"Сумма: <b>{amount:.7f} GRAM</b>\n"
                f"Реквизиты: <code>{dest}</code>\n"
                f"Рефералов: <b>{refs}</b>",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception:
            pass

    return {"ok": True, "withdrawal_id": wid, "user": get_user_dict(uid)}


@app.post("/api/create-usdt-invoice")
async def api_create_usdt_invoice(payload: CreateInvoicePayload):
    up = USDT_UPGRADES.get(payload.upgrade_id)
    if not up:
        raise HTTPException(status_code=404, detail="Улучшение не найдено")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    amount = float(up["price_usdt"])
    inv = await cryptopay_request(
        "createInvoice",
        {
            "asset": "USDT",
            "amount": str(amount),
            "description": f"Gram Miner: {up['title']}",
            "payload": json.dumps({"user_id": uid, "kind": "upgrade", "item_id": up["id"]}),
        },
    )
    invoice_id = str(inv["invoice_id"])
    cur.execute(
        """INSERT OR REPLACE INTO invoices (invoice_id, user_id, kind, item_id, amount_usdt, status, fulfilled, created_at)
           VALUES (?, ?, 'upgrade', ?, ?, ?, 0, ?)""",
        (invoice_id, uid, up["id"], amount, inv.get("status", "active"), time.time()),
    )
    conn.commit()

    return {
        "invoice_id": invoice_id,
        "amount_usdt": amount,
        "bot_invoice_url": inv.get("bot_invoice_url"),
        "pay_url": inv.get("pay_url"),
        "status": inv.get("status"),
    }


@app.post("/api/create-donate")
async def api_create_donate(payload: DonatePayload):
    amount = round(float(payload.amount_usdt), 2)
    if amount < 0.1:
        raise HTTPException(status_code=400, detail="Минимальный донат — 0.1 USDT")

    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    inv = await cryptopay_request(
        "createInvoice",
        {
            "asset": "USDT",
            "amount": str(amount),
            "description": f"Донат автору Gram Miner от @{uname or uid}",
            "payload": json.dumps({"user_id": uid, "kind": "donate"}),
        },
    )
    invoice_id = str(inv["invoice_id"])
    cur.execute(
        """INSERT OR REPLACE INTO invoices (invoice_id, user_id, kind, item_id, amount_usdt, status, fulfilled, created_at)
           VALUES (?, ?, 'donate', 'donation', ?, ?, 0, ?)""",
        (invoice_id, uid, amount, inv.get("status", "active"), time.time()),
    )
    conn.commit()

    return {
        "invoice_id": invoice_id,
        "amount_usdt": amount,
        "bot_invoice_url": inv.get("bot_invoice_url"),
        "pay_url": inv.get("pay_url"),
    }


@app.post("/api/check-usdt-invoice")
async def api_check_usdt_invoice(payload: CheckInvoicePayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    cur.execute("SELECT user_id, fulfilled FROM invoices WHERE invoice_id = ?", (str(payload.invoice_id),))
    row = cur.fetchone()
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
        f"• Клик: <b>+{BASE_TAP_POWER:.7f} GRAM</b>\n"
        f"• Автомайнинг: <b>+{BASE_AUTO_PER_SEC:.7f} GRAM/сек</b>\n"
        f"• Вывод: от <b>{MIN_WITHDRAW_GRAM:.0f} GRAM</b> и <b>{REQUIRED_REFERRALS} друзей</b>\n\n"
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
    cur.execute("SELECT user_id, amount_gram, status FROM withdrawals WHERE id = ?", (wid,))
    row = cur.fetchone()
    if not row:
        await call.answer("Заявка не найдена", show_alert=True)
        return

    uid, amt, status = int(row[0]), float(row[1]), str(row[2])
    if status != "pending":
        await call.answer(f"Заявка уже обработана ({status})", show_alert=True)
        return

    if action == "wd_ok":
        cur.execute("UPDATE withdrawals SET status = 'approved' WHERE id = ?", (wid,))
        conn.commit()
        try:
            await bot.send_message(uid, f"✅ Ваша заявка на вывод <b>{amt:.7f} GRAM</b> одобрена!", parse_mode="HTML")
        except Exception:
            pass
        await call.message.edit_text((call.message.text or "") + "\n\n✅ <b>ОДОБРЕНО</b>", parse_mode="HTML")
        await call.answer("Одобрено")
    else:
        cur.execute("UPDATE withdrawals SET status = 'rejected' WHERE id = ?", (wid,))
        cur.execute("UPDATE users SET balance = ROUND(balance + ?, 10) WHERE user_id = ?", (amt, uid))
        conn.commit()
        try:
            await bot.send_message(
                uid,
                f"❌ Заявка на вывод <b>{amt:.7f} GRAM</b> отклонена. Средства возвращены на баланс.",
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
