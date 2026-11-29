import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import time
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
import httpx
import uvicorn

BOT_TOKEN = "9248008736:AAH4CG2wd7-GvQIJWgdknT-yWcN0fOGPyNE"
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

USDT_UPGRADES = {
    "rig_mk1": {
        "id": "rig_mk1",
        "title": "ASIC Rig v1",
        "desc": "Увеличивает клик, автомайнинг и запас энергии",
        "price_usdt": 1.0,
        "add_power": 0.0000005,
        "add_auto": 0.0000005,
        "add_energy": 500,
    },
    "overclock_core": {
        "id": "overclock_core",
        "title": "Overclock Core",
        "desc": "Ускоряет ручную и пассивную добычу GRAM",
        "price_usdt": 3.5,
        "add_power": 0.0000025,
        "add_auto": 0.0000020,
        "add_energy": 1000,
    },
    "quantum_cluster": {
        "id": "quantum_cluster",
        "title": "Quantum Cluster",
        "desc": "Топовый кластер добычи GRAM и батарея",
        "price_usdt": 10.0,
        "add_power": 0.0000100,
        "add_auto": 0.0000080,
        "add_energy": 2500,
    },
}

conn = sqlite3.connect("miner.db", check_same_thread=False)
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
    upgrades_json TEXT DEFAULT '{}',
    last_update REAL
)
""")
cur.execute("""
CREATE TABLE IF NOT EXISTS invoices (
    invoice_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    upgrade_id TEXT NOT NULL,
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


def get_user_dict(user_id: int):
    cur.execute(
        """SELECT user_id, username, balance, energy, max_energy, tap_power,
                  auto_per_sec, total_taps, referrals_count, upgrades_json
           FROM users WHERE user_id = ?""",
        (user_id,),
    )
    r = cur.fetchone()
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
        "upgrades": json.loads(r[9] or "{}"),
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
                   referred_by, upgrades_json, last_update
               ) VALUES (?, ?, 0.0, ?, ?, ?, ?, 0, 0, NULL, '{}', ?)""",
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
    last_update = float(row[11] or now)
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


def apply_paid_upgrade(invoice_id: str) -> bool:
    cur.execute(
        "SELECT user_id, upgrade_id, fulfilled FROM invoices WHERE invoice_id = ?",
        (str(invoice_id),),
    )
    inv = cur.fetchone()
    if not inv:
        return False
    user_id, upgrade_id, fulfilled = int(inv[0]), str(inv[1]), int(inv[2])
    if fulfilled == 1:
        return True

    up = USDT_UPGRADES.get(upgrade_id)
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
    upgrades_map[upgrade_id] = int(upgrades_map.get(upgrade_id, 0)) + 1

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


class CreateInvoicePayload(BaseModel):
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
      --surface: rgba(15, 23, 42, 0.72);
      --surface-2: rgba(30, 41, 59, 0.65);
      --border: rgba(148, 163, 184, 0.14);
      --border-hi: rgba(56, 189, 248, 0.35);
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
        radial-gradient(ellipse 80% 45% at 50% -5%, rgba(56, 189, 248, 0.24), transparent 65%),
        radial-gradient(ellipse 60% 35% at 90% 15%, rgba(129, 140, 248, 0.14), transparent 60%),
        var(--bg);
      color: var(--text);
      display: flex;
      flex-direction: column;
      padding: 14px 14px 22px;
      gap: 12px;
      user-select: none;
    }
    .mono { font-family: var(--num); font-variant-numeric: tabular-nums; }

    .header-card {
      background: linear-gradient(160deg, rgba(20, 30, 54, 0.85), rgba(10, 15, 28, 0.9));
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 14px 16px;
      backdrop-filter: blur(16px);
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
    }
    .header-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }
    .brand {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--muted);
    }
    .live-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--emerald);
      box-shadow: 0 0 8px var(--emerald);
      animation: pulse 2s infinite;
    }
    @keyframes pulse {
      0%, 100% { opacity: 1; transform: scale(1); }
      50% { opacity: 0.45; transform: scale(0.85); }
    }
    .auto-badge {
      font-size: 11px;
      font-weight: 700;
      color: #a5f3fc;
      background: rgba(56, 189, 248, 0.12);
      border: 1px solid rgba(56, 189, 248, 0.25);
      padding: 3px 9px;
      border-radius: 999px;
    }
    .balance-main {
      margin-top: 6px;
      font-size: 27px;
      font-weight: 800;
      letter-spacing: -0.02em;
      background: linear-gradient(90deg, #ffffff, #7dd3fc 70%, #a5b4fc);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }
    .balance-unit {
      font-size: 13px;
      font-weight: 700;
      color: var(--cyan);
      -webkit-text-fill-color: var(--cyan);
      margin-left: 4px;
    }
    .metrics-strip {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid var(--border);
    }
    .metric-item {
      background: rgba(2, 6, 23, 0.45);
      border: 1px solid rgba(148, 163, 184, 0.08);
      border-radius: 12px;
      padding: 8px 10px;
    }
    .metric-k { font-size: 10px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
    .metric-v { font-size: 12px; font-weight: 700; color: #e2e8f0; margin-top: 2px; }

    .tabs {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 5px;
      background: rgba(11, 17, 32, 0.88);
      padding: 4px;
      border-radius: 16px;
      border: 1px solid var(--border);
    }
    .tab-btn {
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      padding: 10px 6px;
      border-radius: 12px;
      font-weight: 700;
      font-size: 12px;
      cursor: pointer;
      transition: all 0.18s ease;
    }
    .tab-btn.active {
      background: linear-gradient(145deg, rgba(30, 41, 59, 0.95), rgba(15, 23, 42, 0.95));
      color: var(--text);
      border-color: var(--border-hi);
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
    }

    .panel { display: none; flex-direction: column; gap: 12px; flex: 1; }
    .panel.active { display: flex; animation: fadeIn 0.2s ease; }
    @keyframes fadeIn {
      from { opacity: 0; transform: translateY(4px); }
      to { opacity: 1; transform: translateY(0); }
    }

    .hero-mine {
      flex: 1;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 20px;
      padding: 6px 0;
    }
    .mine-wrap {
      position: relative;
      width: 224px;
      height: 224px;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .ring-glow {
      position: absolute;
      inset: 4px;
      border-radius: 50%;
      background: conic-gradient(from 0deg, rgba(56, 189, 248, 0.55), rgba(129, 140, 248, 0.15), rgba(56, 189, 248, 0.55));
      filter: blur(10px);
      opacity: 0.65;
      animation: spinSlow 9s linear infinite;
      pointer-events: none;
    }
    @keyframes spinSlow {
      to { transform: rotate(360deg); }
    }
    .mine-btn {
      position: relative;
      width: 204px;
      height: 204px;
      border-radius: 50%;
      border: 1.5px solid rgba(125, 211, 252, 0.55);
      background:
        radial-gradient(circle at 35% 25%, rgba(56, 189, 248, 0.28), transparent 58%),
        radial-gradient(circle at 75% 80%, rgba(129, 140, 248, 0.22), transparent 60%),
        linear-gradient(160deg, #16233f, #070b14 78%);
      color: var(--text);
      cursor: pointer;
      box-shadow:
        0 16px 40px rgba(2, 6, 23, 0.75),
        inset 0 1px 1px rgba(255, 255, 255, 0.25),
        inset 0 -10px 24px rgba(56, 189, 248, 0.12);
      transition: transform 0.06s ease, box-shadow 0.15s ease;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 6px;
    }
    .mine-btn:active {
      transform: scale(0.94);
      box-shadow:
        0 8px 24px rgba(56, 189, 248, 0.35),
        inset 0 0 28px rgba(56, 189, 248, 0.25);
    }
    .mine-icon { font-size: 28px; line-height: 1; }
    .mine-title { font-size: 18px; font-weight: 800; letter-spacing: 0.06em; }
    .mine-sub {
      font-size: 12px;
      font-weight: 700;
      color: #7dd3fc;
      background: rgba(56, 189, 248, 0.12);
      padding: 3px 10px;
      border-radius: 999px;
    }

    .float-gain {
      position: absolute;
      pointer-events: none;
      font-weight: 800;
      font-size: 13px;
      color: #7dd3fc;
      text-shadow: 0 2px 12px rgba(56, 189, 248, 0.55);
      animation: floatUp 0.72s cubic-bezier(0.16, 1, 0.3, 1) forwards;
    }
    @keyframes floatUp {
      0% { opacity: 1; transform: translateY(0) scale(0.95); }
      100% { opacity: 0; transform: translateY(-76px) scale(1.06); }
    }

    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 14px 15px;
      backdrop-filter: blur(12px);
    }
    .energy-card { width: 100%; max-width: 390px; }
    .energy-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 12px;
      font-weight: 600;
      color: var(--muted);
      margin-bottom: 8px;
    }
    .energy-track {
      height: 10px;
      border-radius: 999px;
      background: rgba(2, 6, 23, 0.85);
      border: 1px solid rgba(148, 163, 184, 0.12);
      overflow: hidden;
    }
    .energy-fill {
      height: 100%;
      width: 100%;
      border-radius: 999px;
      background: linear-gradient(90deg, var(--cyan), var(--indigo));
      box-shadow: 0 0 14px rgba(56, 189, 248, 0.45);
      transition: width 0.22s ease;
    }

    .upgrade-card {
      background: linear-gradient(155deg, rgba(18, 27, 46, 0.88), rgba(10, 15, 28, 0.92));
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 14px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }
    .upgrade-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .upgrade-title { font-weight: 800; font-size: 15px; color: var(--text); }
    .count-pill {
      font-size: 11px;
      font-weight: 700;
      color: #cbd5e1;
      background: rgba(148, 163, 184, 0.14);
      padding: 2px 8px;
      border-radius: 999px;
    }
    .upgrade-desc { font-size: 12px; color: var(--muted); margin-top: 4px; line-height: 1.35; }
    .upgrade-bonus { font-size: 11px; color: #7dd3fc; margin-top: 7px; font-weight: 700; }
    .buy-btn {
      border: none;
      border-radius: 13px;
      padding: 12px 14px;
      background: linear-gradient(135deg, var(--usdt), #047857);
      color: #ffffff;
      font-weight: 800;
      font-size: 12px;
      cursor: pointer;
      white-space: nowrap;
      box-shadow: 0 6px 18px rgba(38, 161, 123, 0.28);
      transition: transform 0.08s ease;
    }
    .buy-btn:active { transform: scale(0.96); }

    .check-box {
      display: none;
      flex-direction: column;
      gap: 9px;
      background: rgba(38, 161, 123, 0.14);
      border: 1px solid rgba(52, 211, 153, 0.38);
      border-radius: 16px;
      padding: 13px;
      font-size: 13px;
      line-height: 1.4;
    }
    .check-btn {
      border: none;
      border-radius: 11px;
      padding: 10px 12px;
      background: linear-gradient(135deg, #38bdf8, #0284c7);
      color: #04101d;
      font-weight: 800;
      font-size: 13px;
      cursor: pointer;
    }

    .section-title { font-weight: 800; font-size: 15px; }
    .ref-top { display: flex; justify-content: space-between; align-items: center; }
    .ref-counter { font-size: 14px; font-weight: 800; color: var(--cyan); }
    .ref-bar-wrap { margin-top: 10px; }
    .ref-link-box {
      background: rgba(2, 6, 23, 0.75);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 10px 12px;
      font-size: 12px;
      color: #93c5fd;
      word-break: break-all;
      margin-top: 10px;
    }
    .sec-btn {
      width: 100%;
      margin-top: 10px;
      border: 1px solid var(--border-hi);
      border-radius: 12px;
      padding: 11px;
      background: rgba(56, 189, 248, 0.12);
      color: #e0f2fe;
      font-weight: 700;
      font-size: 13px;
      cursor: pointer;
    }
    .input-field {
      width: 100%;
      margin-top: 10px;
      background: rgba(2, 6, 23, 0.75);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 13px;
      color: var(--text);
      font-size: 14px;
      outline: none;
    }
    .input-field:focus { border-color: var(--cyan); }
    .withdraw-btn {
      width: 100%;
      margin-top: 12px;
      border: none;
      border-radius: 13px;
      padding: 13px;
      background: linear-gradient(135deg, #38bdf8, #4f46e5);
      color: #ffffff;
      font-weight: 800;
      font-size: 14px;
      cursor: pointer;
      box-shadow: 0 8px 22px rgba(56, 189, 248, 0.25);
    }
    .hint { font-size: 12px; color: var(--muted); margin-top: 6px; line-height: 1.45; }
    .ok-tag { color: var(--emerald); font-weight: 700; }
    .warn-tag { color: var(--amber); font-weight: 700; }
  </style>
</head>
<body>
  <div class="header-card">
    <div class="header-top">
      <div class="brand">
        <span class="live-dot"></span>
        <span>GRAM MINER</span>
      </div>
      <div class="auto-badge mono" id="autoBadge">+0.0000001/с</div>
    </div>
    <div class="balance-main mono">
      <span id="gramBalance">0.0000000</span><span class="balance-unit">GRAM</span>
    </div>
    <div class="metrics-strip">
      <div class="metric-item">
        <div class="metric-k">Сила тапа</div>
        <div class="metric-v mono" id="tapRate">+0.0000001</div>
      </div>
      <div class="metric-item">
        <div class="metric-k">Рефералы</div>
        <div class="metric-v mono" id="headerRefs">0 / 15</div>
      </div>
    </div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" data-tab="mine">⛏ Майнинг</button>
    <button class="tab-btn" data-tab="usdt">💎 Бусты</button>
    <button class="tab-btn" data-tab="ref">👥 Рефы / Вывод</button>
  </div>

  <div class="panel active" id="panel-mine">
    <div class="hero-mine">
      <div class="mine-wrap" id="mineWrap">
        <div class="ring-glow"></div>
        <button class="mine-btn" id="mineBtn">
          <span class="mine-icon">⛏</span>
          <span class="mine-title">ДОБЫТЬ</span>
          <span class="mine-sub mono" id="mineSub">+0.0000001</span>
        </button>
      </div>
      <div class="card energy-card">
        <div class="energy-head">
          <span>⚡ Энергия ядра</span>
          <span class="mono" id="energyText">0 / 0</span>
        </div>
        <div class="energy-track">
          <div class="energy-fill" id="energyFill"></div>
        </div>
      </div>
    </div>
  </div>

  <div class="panel" id="panel-usdt">
    <div class="check-box" id="pendingInvoiceBox">
      <div id="pendingInvoiceText">Счёт создан. Оплатите в CryptoBot и нажмите «Проверить оплату».</div>
      <button class="check-btn" id="checkInvoiceBtn">Проверить оплату</button>
    </div>
    <div id="upgradesList" style="display:flex; flex-direction:column; gap:10px;"></div>
  </div>

  <div class="panel" id="panel-ref">
    <div class="card">
      <div class="ref-top">
        <div class="section-title">Реферальная программа</div>
        <div class="ref-counter mono" id="refProgress">0 / 15</div>
      </div>
      <div class="hint">Пригласите минимум <b>15 друзей</b>, чтобы открыть доступ к выводу GRAM.</div>
      <div class="ref-bar-wrap">
        <div class="energy-track">
          <div class="energy-fill" id="refFill" style="width: 0%;"></div>
        </div>
      </div>
      <div class="ref-link-box mono" id="refLinkBox">Загрузка ссылки...</div>
      <button class="sec-btn" id="copyRefBtn">Скопировать реферальную ссылку</button>
    </div>

    <div class="card">
      <div class="section-title">Вывод GRAM</div>
      <div class="hint" id="withdrawReqStatus">Минимум: 50 GRAM и 15 друзей.</div>
      <input class="input-field mono" id="withdrawAmount" type="number" step="0.0000001" min="50" placeholder="Сумма GRAM (от 50)" />
      <input class="input-field" id="withdrawDest" type="text" placeholder="Кошелёк или @username для вывода" />
      <button class="withdraw-btn" id="withdrawBtn">Отправить заявку на вывод</button>
    </div>
  </div>

  <script>
    const tg = window.Telegram.WebApp;
    tg.expand();
    const API_URL = window.location.origin;
    const initData = tg.initData;

    const UPGRADES = [
      { id: "rig_mk1", title: "ASIC Rig v1", desc: "Увеличивает клик, автомайнинг и запас энергии", price: 1.0, addPower: "+0.0000005", addAuto: "+0.0000005", addEnergy: "+500" },
      { id: "overclock_core", title: "Overclock Core", desc: "Ускоряет ручную и пассивную добычу GRAM", price: 3.5, addPower: "+0.0000025", addAuto: "+0.0000020", addEnergy: "+1000" },
      { id: "quantum_cluster", title: "Quantum Cluster", desc: "Топовый кластер добычи GRAM и батарея", price: 10.0, addPower: "+0.0000100", addAuto: "+0.0000080", addEnergy: "+2500" }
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

    function spawnFloatingText(x, y, text) {
      const el = document.createElement("div");
      el.className = "float-gain mono";
      el.textContent = text;
      el.style.left = `${x}px`;
      el.style.top = `${y}px`;
      document.getElementById("mineWrap").appendChild(el);
      setTimeout(() => el.remove(), 720);
    }

    function renderUpgrades() {
      if (!state) return;
      const list = document.getElementById("upgradesList");
      list.innerHTML = "";
      UPGRADES.forEach(u => {
        const count = (state.upgrades && state.upgrades[u.id]) || 0;
        const card = document.createElement("div");
        card.className = "upgrade-card";
        card.innerHTML = `
          <div>
            <div class="upgrade-head">
              <span class="upgrade-title">${u.title}</span>
              <span class="count-pill mono">x${count}</span>
            </div>
            <div class="upgrade-desc">${u.desc}</div>
            <div class="upgrade-bonus mono">Клик ${u.addPower} • Авто ${u.addAuto}/с • Энергия ${u.addEnergy}</div>
          </div>
          <button class="buy-btn mono" data-id="${u.id}">${u.price.toFixed(2)} USDT</button>
        `;
        card.querySelector(".buy-btn").addEventListener("click", () => startUsdtPurchase(u.id));
        list.appendChild(card);
      });
    }

    function renderRefAndWithdraw() {
      if (!state) return;
      const refs = Number(state.referrals_count || 0);
      const reqRefs = Number(state.required_referrals || 15);
      const minW = Number(state.min_withdraw || 50);
      const bal = Number(state.balance || 0);

      document.getElementById("refProgress").textContent = `${refs} / ${reqRefs}`;
      document.getElementById("headerRefs").textContent = `${refs} / ${reqRefs}`;
      const refPct = Math.max(0, Math.min(100, (refs / Math.max(1, reqRefs)) * 100));
      document.getElementById("refFill").style.width = `${refPct}%`;

      const refLink = `https://t.me/${botUsername}?start=ref_${state.user_id}`;
      document.getElementById("refLinkBox").textContent = refLink;

      const refsOk = refs >= reqRefs;
      const balOk = bal >= minW;
      document.getElementById("withdrawReqStatus").innerHTML =
        `Минимум: <b>${minW} GRAM</b> (<span class="mono ${balOk ? "ok-tag" : "warn-tag"}">${bal.toFixed(2)}</span>) • ` +
        `Друзей: <b>${reqRefs}</b> (<span class="mono ${refsOk ? "ok-tag" : "warn-tag"}">${refs}/${reqRefs}</span>)`;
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
      const pct = Math.max(0, Math.min(100, (state.energy / Math.max(1, state.max_energy)) * 100));
      document.getElementById("energyFill").style.width = `${pct}%`;
      renderUpgrades();
      renderRefAndWithdraw();
    }

    async function loadMeta() {
      try {
        const res = await fetch(`${API_URL}/api/meta`);
        if (res.ok) {
          const m = await res.json();
          if (m.bot_username) botUsername = m.bot_username;
          renderRefAndWithdraw();
        }
      } catch (e) {}
    }

    async function loadState() {
      const res = await fetch(`${API_URL}/api/state`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      if (res.ok) {
        state = await res.json();
        render();
      }
    }

    document.getElementById("mineBtn").addEventListener("click", (e) => {
      if (!state || state.energy <= 0) return;
      if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");
      state.energy -= 1;
      state.balance = Number(state.balance) + Number(state.tap_power);
      pendingTaps += 1;

      const rect = document.getElementById("mineWrap").getBoundingClientRect();
      const x = (e.clientX || rect.left + rect.width / 2) - rect.left + (Math.random() * 44 - 22);
      const y = (e.clientY || rect.top + rect.height / 2) - rect.top - 16;
      spawnFloatingText(x, y, `+${Number(state.tap_power).toFixed(7)}`);
      render();
    });

    setInterval(() => {
      if (!state) return;
      state.balance = Number(state.balance) + Number(state.auto_per_sec || 0);
      state.energy = Math.min(state.max_energy, state.energy + 3);
      render();
    }, 1000);

    setInterval(async () => {
      if (pendingTaps > 0) {
        const sendCount = Math.min(pendingTaps, 50);
        pendingTaps -= sendCount;
        const res = await fetch(`${API_URL}/api/mine`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ init_data: initData, taps: sendCount })
        });
        if (res.ok) {
          state = await res.json();
          render();
        }
      } else if (state) {
        await loadState();
      }
    }, 2000);

    async function startUsdtPurchase(upgradeId) {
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

      const payUrl = data.bot_invoice_url || data.pay_url;
      if (payUrl) {
        if (tg.openTelegramLink && payUrl.startsWith("https://t.me/")) {
          tg.openTelegramLink(payUrl);
        } else {
          tg.openLink(payUrl);
        }
      }
    }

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
        if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
        render();
        tg.showAlert("Оплата подтверждена! Улучшение активировано.");
      } else {
        tg.showAlert(`Статус счёта: ${data.status}. Завершите оплату в CryptoBot.`);
      }
    });

    document.getElementById("copyRefBtn").addEventListener("click", async () => {
      const text = document.getElementById("refLinkBox").textContent;
      try {
        await navigator.clipboard.writeText(text);
        tg.showAlert("Реферальная ссылка скопирована!");
      } catch (e) {
        tg.showAlert(text);
      }
    });

    document.getElementById("withdrawBtn").addEventListener("click", async () => {
      const amount = parseFloat(document.getElementById("withdrawAmount").value);
      const dest = document.getElementById("withdrawDest").value.trim();
      if (isNaN(amount) || amount < 50) {
        return tg.showAlert("Минимальная сумма вывода — 50 GRAM");
      }
      if (!dest) {
        return tg.showAlert("Укажите кошелёк или @username");
      }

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
      if (tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      render();
      tg.showAlert(`Заявка #${data.withdrawal_id} на вывод ${amount} GRAM создана!`);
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


@app.get("/api/meta")
async def api_meta():
    me = await bot.get_me()
    return {
        "bot_username": me.username or "bigstok_bot",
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


@app.post("/api/withdraw")
def api_withdraw(payload: WithdrawPayload):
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
        raise HTTPException(
            status_code=400,
            detail=f"Минимальная сумма вывода — {MIN_WITHDRAW_GRAM} GRAM",
        )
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
    withdrawal_id = cur.lastrowid
    conn.commit()

    return {
        "ok": True,
        "withdrawal_id": withdrawal_id,
        "user": get_user_dict(uid),
    }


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
            "payload": json.dumps({"user_id": uid, "upgrade_id": up["id"]}),
        },
    )
    invoice_id = str(inv["invoice_id"])
    cur.execute(
        """INSERT OR REPLACE INTO invoices (invoice_id, user_id, upgrade_id, amount_usdt, status, fulfilled, created_at)
           VALUES (?, ?, ?, ?, ?, 0, ?)""",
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


@app.post("/api/check-usdt-invoice")
async def api_check_usdt_invoice(payload: CheckInvoicePayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    sync_user(uid, uname)

    cur.execute(
        "SELECT user_id, fulfilled FROM invoices WHERE invoice_id = ?",
        (str(payload.invoice_id),),
    )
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
        apply_paid_upgrade(str(payload.invoice_id))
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
            apply_paid_upgrade(str(inv_id))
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

    me = await bot.get_me()
    ref_link = f"https://t.me/{me.username}?start=ref_{uid}"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⛏ Открыть Gram Miner", web_app=WebAppInfo(url=WEBAPP_URL))]
        ]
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


async def start_services():
    port = int(os.getenv("PORT", 8000))
    config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info")
    server = uvicorn.Server(config)
    await asyncio.gather(
        dp.start_polling(bot),
        server.serve(),
    )


if __name__ == "__main__":
    asyncio.run(start_services())
