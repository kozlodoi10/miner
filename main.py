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
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
import uvicorn

BOT_TOKEN = "9248008736:AAH4CG2wd7-GvQIJWgdknT-yWcN0fOGPyNE"
WEBAPP_URL = os.getenv("RENDER_EXTERNAL_URL", "https://example.com")

MAX_ENERGY_BASE = 500
ENERGY_REGEN_PER_SEC = 2.0

conn = sqlite3.connect("miner.db", check_same_thread=False)
cur = conn.cursor()
cur.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    balance REAL DEFAULT 0.0,
    energy REAL DEFAULT 500.0,
    max_energy INTEGER DEFAULT 500,
    tap_power REAL DEFAULT 1.0,
    boost_level INTEGER DEFAULT 1,
    last_update REAL
)
""")
conn.commit()


def get_user_dict(user_id: int):
    cur.execute(
        "SELECT user_id, username, balance, energy, max_energy, tap_power, boost_level FROM users WHERE user_id = ?",
        (user_id,),
    )
    r = cur.fetchone()
    return {
        "user_id": r[0],
        "username": r[1],
        "balance": round(r[2], 4),
        "energy": int(r[3]),
        "max_energy": r[4],
        "tap_power": r[5],
        "boost_level": r[6],
    }


def sync_user(user_id: int, username: str = ""):
    now = time.time()
    cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    if not row:
        cur.execute(
            """INSERT INTO users (user_id, username, balance, energy, max_energy, tap_power, boost_level, last_update)
               VALUES (?, ?, 0.0, ?, ?, 1.0, 1, ?)""",
            (user_id, username, MAX_ENERGY_BASE, MAX_ENERGY_BASE, now),
        )
        conn.commit()
        return get_user_dict(user_id)

    _, _, _, energy, max_energy, _, _, last_update = row
    elapsed = max(0.0, now - (last_update or now))
    new_energy = min(float(max_energy), float(energy) + elapsed * ENERGY_REGEN_PER_SEC)

    cur.execute(
        """UPDATE users SET energy = ?, last_update = ?, username = COALESCE(NULLIF(?, ''), username)
           WHERE user_id = ?""",
        (new_energy, now, username, user_id),
    )
    conn.commit()
    return get_user_dict(user_id)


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


HTML_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, user-scalable=no" />
  <title>Gram Miner</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    body {
      font-family: system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at top, #1e293b, #090d16);
      color: #f8fafc;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      min-height: 100vh;
      margin: 0;
      gap: 18px;
      user-select: none;
    }
    .balance { font-size: 36px; font-weight: 800; color: #38bdf8; }
    .mine-btn {
      width: 190px; height: 190px; border-radius: 50%;
      border: 5px solid #38bdf8; background: linear-gradient(145deg, #1e293b, #0f172a);
      color: #fff; font-size: 22px; font-weight: 800; cursor: pointer;
      box-shadow: 0 0 35px rgba(56, 189, 248, 0.35);
      transition: transform 0.06s;
    }
    .mine-btn:active { transform: scale(0.94); }
    .upgrade-btn {
      padding: 14px 24px; border-radius: 14px; border: none;
      background: #22c55e; color: #052e16; font-size: 16px; font-weight: 700; cursor: pointer;
    }
    .meta { color: #94a3b8; font-size: 15px; }
  </style>
</head>
<body>
  <div class="balance" id="balance">0.00 GRAM</div>
  <div class="meta" id="energy">Энергия: 0 / 0</div>
  <button class="mine-btn" id="mineBtn">⛏ МАЙНИТЬ</button>
  <button class="upgrade-btn" id="upgradeBtn">Прокачать буст</button>
  <div class="meta" id="stats">Сила: +1 | Уровень: 1</div>

  <script>
    const tg = window.Telegram.WebApp;
    tg.expand();
    const API_URL = window.location.origin;
    const initData = tg.initData;

    let state = null;
    let pendingTaps = 0;

    function render() {
      if (!state) return;
      document.getElementById("balance").textContent = `${state.balance.toFixed(2)} GRAM`;
      document.getElementById("energy").textContent = `⚡ Энергия: ${state.energy} / ${state.max_energy}`;
      const cost = (25 * Math.pow(1.6, state.boost_level - 1)).toFixed(2);
      document.getElementById("upgradeBtn").textContent = `🚀 Буст (${cost} GRAM)`;
      document.getElementById("stats").textContent = `Сила клика: +${state.tap_power} | Уровень: ${state.boost_level}`;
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

    document.getElementById("mineBtn").addEventListener("click", () => {
      if (!state || state.energy <= 0) return;
      if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");
      state.energy -= 1;
      state.balance += state.tap_power;
      pendingTaps += 1;
      render();
    });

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
    }, 1000);

    document.getElementById("upgradeBtn").addEventListener("click", async () => {
      const res = await fetch(`${API_URL}/api/upgrade`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData })
      });
      const data = await res.json();
      if (!res.ok) return tg.showAlert(data.detail || "Недостаточно GRAM");
      state = data;
      render();
    });

    loadState();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def serve_index():
    return HTML_PAGE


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

    earned = available_taps * user["tap_power"]
    new_energy = max(0.0, user["energy"] - available_taps)
    new_balance = user["balance"] + earned

    cur.execute(
        "UPDATE users SET balance = ?, energy = ?, last_update = ? WHERE user_id = ?",
        (new_balance, new_energy, time.time(), uid),
    )
    conn.commit()
    return get_user_dict(uid)


@app.post("/api/upgrade")
def api_upgrade(payload: AuthPayload):
    data = verify_telegram_webapp_data(payload.init_data, BOT_TOKEN)
    uid, uname = extract_user_id(data)
    user = sync_user(uid, uname)

    cost = round(25.0 * (1.6 ** (user["boost_level"] - 1)), 2)
    if user["balance"] < cost:
        raise HTTPException(status_code=400, detail=f"Нужно {cost} GRAM")

    new_level = user["boost_level"] + 1
    new_tap_power = round(user["tap_power"] + 0.5, 2)
    new_max_energy = user["max_energy"] + 100
    new_balance = user["balance"] - cost

    cur.execute(
        """UPDATE users
           SET balance = ?, boost_level = ?, tap_power = ?, max_energy = ?, energy = ?
           WHERE user_id = ?""",
        (new_balance, new_level, new_tap_power, new_max_energy, float(new_max_energy), uid),
    )
    conn.commit()
    return get_user_dict(uid)


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⛏ Открыть Gram Miner", web_app=WebAppInfo(url=WEBAPP_URL))]
        ]
    )
    await message.answer(
        "Добро пожаловать в <b>Gram Miner</b>! Жми кнопку ниже и добывай GRAM.",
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
