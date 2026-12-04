import asyncio
import json
import os
import time
from aiohttp import web

HTML_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>GRAM MINER — BOT TOKEN</title>
  <style>
    :root {
      --bg-app: #06080e;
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
      padding-bottom: 94px;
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
      padding: 6px 4px;
    }

    .topbar-left {
      display: flex;
      align-items: center;
      gap: 12px;
    }

    .app-title {
      font-size: 16px;
      font-weight: 700;
      letter-spacing: 0.04em;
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
      flex-shrink: 0;
    }

    .profile-meta {
      display: flex;
      flex-direction: column;
      gap: 5px;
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

    .hot-left {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 14px;
      font-weight: 600;
      color: var(--text-primary);
    }

    .hot-flame {
      color: var(--accent-amber);
      display: flex;
    }

    .hot-timer {
      font-size: 14px;
      font-weight: 700;
      color: #fbbf24;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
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

    .claim-btn.claimed {
      background: rgba(16, 185, 129, 0.16);
      color: #6ee7b7;
      box-shadow: none;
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
      gap: 6px;
      cursor: pointer;
      position: relative;
      overflow: hidden;
      transition: transform 0.1s ease;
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

    .bottom-dock {
      position: fixed;
      left: 50%;
      bottom: 10px;
      transform: translateX(-50%);
      width: calc(100% - 20px);
      max-width: 420px;
      background: rgba(13, 18, 32, 0.94);
      backdrop-filter: blur(14px);
      border: 1px solid var(--border-subtle);
      border-radius: 22px;
      padding: 6px;
      display: grid;
      grid-template-columns: repeat(6, 1fr);
      gap: 2px;
      z-index: 20;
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
    </defs>
  </svg>

  <main class="app">
    <header class="topbar">
      <div class="topbar-left">
        <span class="avatar" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24"><use href="#ic-gem" /></svg>
        </span>
        <div>
          <div class="app-title">BOT TOKEN</div>
          <div class="status-row">
            <span class="status-dot"></span>
            <span>GRAM MINER</span>
          </div>
        </div>
      </div>
    </header>

    <section class="card profile-card">
      <div class="profile-left">
        <div class="profile-meta">
          <div class="rank-line">
            <span class="leaf"><svg width="14" height="14" viewBox="0 0 24 24"><use href="#ic-spark" /></svg></span>
            <span>Стажёр</span>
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

    <section class="hot-banner">
      <div class="hot-left">
        <span class="hot-flame" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24"><use href="#ic-flame" /></svg>
        </span>
        <span>Следующий горячий час</span>
      </div>
      <span class="hot-timer" id="hotTimer">8м 14с</span>
    </section>

    <section class="streak-card" aria-label="Ежедневная серия">
      <div class="streak-header">
        <div>
          <h1 class="streak-title" id="streakTitle">Серия: 1 дн. (День 1/7)</h1>
          <p class="streak-subtitle">Награда дня: <strong id="streakReward">+0.000015 GRAM</strong></p>
        </div>
        <button class="claim-btn" id="claimStreakBtn" type="button">Забрать</button>
      </div>

      <div class="streak-scroll-wrap">
        <div class="streak-track" id="streakTrack">
          <div class="day-tile is-active">
            <span class="day-label">Д1</span>
            <span class="day-reward">+0.000015</span>
            <span class="day-bonus bonus-cyan">Старт</span>
          </div>
          <div class="day-tile">
            <span class="day-label">Д2</span>
            <span class="day-reward">+0.000025</span>
            <span class="day-bonus bonus-green">+66%</span>
          </div>
          <div class="day-tile">
            <span class="day-label">Д3</span>
            <span class="day-reward">+0.00004</span>
            <span class="day-bonus">100% NRG</span>
          </div>
          <div class="day-tile">
            <span class="day-label">Д4</span>
            <span class="day-reward">+0.00006</span>
            <span class="day-bonus bonus-green">Буст x1.5</span>
          </div>
          <div class="day-tile">
            <span class="day-label">Д5</span>
            <span class="day-reward">+0.00009</span>
            <span class="day-bonus bonus-cyan">Энергия</span>
          </div>
          <div class="day-tile">
            <span class="day-label">Д6</span>
            <span class="day-reward">+0.00014</span>
            <span class="day-bonus bonus-green">Бонус</span>
          </div>
          <div class="day-tile">
            <span class="day-label">Д7</span>
            <span class="day-reward">+0.00025</span>
            <span class="day-bonus">Финал x2</span>
          </div>
        </div>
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

    <section class="card mine-hero">
      <span class="balance-label">Баланс GRAM</span>
      <div class="balance-value" id="balanceDisplay">0.000000</div>
      <div class="mine-ring-wrap">
        <div class="mine-ring"></div>
        <button class="mine-btn" id="mineBtn" type="button">
          <svg width="34" height="34" viewBox="0 0 24 24"><use href="#ic-gem" /></svg>
          <span style="font-size:12px;font-weight:700;letter-spacing:0.04em;">ТАП</span>
        </button>
      </div>
    </section>

    <section class="card">
      <h2 class="cycles-title">Циклы заданий</h2>
      <p class="cycles-meta">
        День: 2026-12-04 <span class="dot">•</span> Неделя: 2026-W49 <span class="dot">•</span> Месяц: 2026-12
      </p>
    </section>

    <h2 class="section-heading">Ежедневные задания</h2>

    <section class="card task-card">
      <div class="task-body">
        <h3 class="task-title">Разминка дня</h3>
        <p class="task-desc">Сделайте 100 кликов сегодня</p>
        <p class="task-reward-line" id="task1Line">Прогресс: 0 / 100 • Награда: +0.00005 GRAM</p>
        <div class="progress-bar"><div class="progress-fill" id="task1Bar"></div></div>
      </div>
      <span class="counter-pill" id="task1Pill">0/100</span>
    </section>

    <section class="card task-card">
      <div class="task-body">
        <h3 class="task-title">Активный сменщик</h3>
        <p class="task-desc">Сделайте 500 кликов сегодня</p>
        <p class="task-reward-line" id="task2Line">Прогресс: 0 / 500 • Награда: +0.00018 GRAM</p>
        <div class="progress-bar"><div class="progress-fill" id="task2Bar"></div></div>
      </div>
      <span class="counter-pill" id="task2Pill">0/500</span>
    </section>
  </main>

  <nav class="bottom-dock" aria-label="Навигация">
    <button class="nav-item" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-gem" /></svg>
      <span>Майн</span>
    </button>
    <button class="nav-item" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-cpu" /></svg>
      <span>Ферма</span>
    </button>
    <button class="nav-item active" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-target" /></svg>
      <span>Задачи</span>
    </button>
    <button class="nav-item" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-shield" /></svg>
      <span>Группы</span>
    </button>
    <button class="nav-item" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-wallet" /></svg>
      <span>Вывод</span>
    </button>
    <button class="nav-item" type="button">
      <svg width="20" height="20" viewBox="0 0 24 24"><use href="#ic-user" /></svg>
      <span>Профиль</span>
    </button>
  </nav>

  <script>
    let state = {
      balance: 0,
      clicks: 0,
      streakClaimed: false,
      streakDay: 1,
      referrals: 0,
      referralGoal: 15,
      hotSecondsLeft: 8 * 60 + 14,
    };

    const stepReward = 0.000001;
    const dayRewards = {
      1: 0.000015,
      2: 0.000025,
      3: 0.00004,
      4: 0.00006,
      5: 0.00009,
      6: 0.00014,
      7: 0.00025,
    };

    const balanceEl = document.getElementById("balanceDisplay");
    const mineBtn = document.getElementById("mineBtn");
    const claimBtn = document.getElementById("claimStreakBtn");
    const streakTitleEl = document.getElementById("streakTitle");
    const streakRewardEl = document.getElementById("streakReward");
    const refCounterEl = document.getElementById("refCounter");
    const hotTimerEl = document.getElementById("hotTimer");
    const task1Pill = document.getElementById("task1Pill");
    const task2Pill = document.getElementById("task2Pill");
    const task1Bar = document.getElementById("task1Bar");
    const task2Bar = document.getElementById("task2Bar");
    const task1Line = document.getElementById("task1Line");
    const task2Line = document.getElementById("task2Line");

    function formatHotTimer(totalSeconds) {
      const safe = Math.max(0, totalSeconds);
      const mins = Math.floor(safe / 60);
      const secs = safe % 60;
      return `${mins}м ${secs}с`;
    }

    function renderStats() {
      balanceEl.textContent = Number(state.balance || 0).toFixed(6);
      const c1 = Math.min(state.clicks || 0, 100);
      const c2 = Math.min(state.clicks || 0, 500);
      task1Pill.textContent = `${c1}/100`;
      task2Pill.textContent = `${c2}/500`;
      task1Bar.style.width = `${(c1 / 100) * 100}%`;
      task2Bar.style.width = `${(c2 / 500) * 100}%`;
      task1Line.textContent = `Прогресс: ${c1} / 100 • Награда: +0.00005 GRAM`;
      task2Line.textContent = `Прогресс: ${c2} / 500 • Награда: +0.00018 GRAM`;

      const d = state.streakDay || 1;
      const rew = dayRewards[d] || 0.000015;
      streakTitleEl.textContent = `Серия: ${d} дн. (День ${d}/7)`;
      streakRewardEl.textContent = `+${rew} GRAM`;
      refCounterEl.textContent = `${state.referrals || 0} / ${state.referralGoal || 15}`;
      hotTimerEl.textContent = formatHotTimer(state.hotSecondsLeft);

      if (claimBtn) {
        if (state.streakClaimed) {
          claimBtn.classList.add("claimed");
          claimBtn.textContent = "Забрано";
        } else {
          claimBtn.classList.remove("claimed");
          claimBtn.textContent = "Забрать";
        }
      }
    }

    async function syncState(payload = {}) {
      try {
        const res = await fetch("/api/state", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (res.ok) {
          state = await res.json();
          renderStats();
        }
      } catch (_) {}
    }

    async function loadInitialState() {
      try {
        const res = await fetch("/api/state");
        if (res.ok) {
          state = await res.json();
          renderStats();
        }
      } catch (_) {
        renderStats();
      }
    }

    if (mineBtn) {
      mineBtn.addEventListener("click", (e) => {
        state.clicks = (state.clicks || 0) + 1;
        state.balance = Number(((state.balance || 0) + stepReward).toFixed(8));
        renderStats();
        syncState({ action: "tap" });

        const rect = mineBtn.getBoundingClientRect();
        const size = Math.max(rect.width, rect.height);
        const ripple = document.createElement("span");
        ripple.className = "ripple";
        ripple.style.width = ripple.style.height = `${size}px`;
        ripple.style.left = `${e.clientX - rect.left - size / 2}px`;
        ripple.style.top = `${e.clientY - rect.top - size / 2}px`;
        mineBtn.appendChild(ripple);
        setTimeout(() => ripple.remove(), 560);
      });
    }

    if (claimBtn) {
      claimBtn.addEventListener("click", () => {
        if (!state.streakClaimed) {
          const d = state.streakDay || 1;
          const rew = dayRewards[d] || 0.000015;
          state.balance = Number(((state.balance || 0) + rew).toFixed(8));
          state.streakClaimed = true;
          renderStats();
          syncState({ action: "claim_streak" });
        }
      });
    }

    setInterval(() => {
      if (state.hotSecondsLeft > 0) {
        state.hotSecondsLeft -= 1;
        hotTimerEl.textContent = formatHotTimer(state.hotSecondsLeft);
      }
    }, 1000);

    loadInitialState();
  </script>
</body>
</html>
"""

STATE_FILE = os.environ.get("STATE_FILE", "gram_miner_state.json")
DAY_REWARDS = {
    1: 0.000015,
    2: 0.000025,
    3: 0.00004,
    4: 0.00006,
    5: 0.00009,
    6: 0.00014,
    7: 0.00025,
}

DEFAULT_STATE = {
    "balance": 0.0,
    "clicks": 0,
    "streakClaimed": False,
    "streakDay": 1,
    "referrals": 0,
    "referralGoal": 15,
    "hotSecondsLeft": 8 * 60 + 14,
    "updatedAt": int(time.time()),
}

_state_lock = asyncio.Lock()


def _load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                merged = dict(DEFAULT_STATE)
                merged.update(data)
                return merged
        except Exception:
            pass
    return dict(DEFAULT_STATE)


def _save_state(data: dict) -> None:
    data["updatedAt"] = int(time.time())
    tmp_path = f"{STATE_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, STATE_FILE)


async def index(request: web.Request) -> web.Response:
    return web.Response(text=HTML_PAGE, content_type="text/html")


async def get_state(request: web.Request) -> web.Response:
    async with _state_lock:
        state = _load_state()
    return web.json_response(state)


async def post_state(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    action = payload.get("action")
    async with _state_lock:
        state = _load_state()
        if action == "tap":
            state["clicks"] = int(state.get("clicks", 0)) + 1
            state["balance"] = round(float(state.get("balance", 0.0)) + 0.000001, 8)
        elif action == "claim_streak":
            if not state.get("streakClaimed", False):
                day = int(state.get("streakDay", 1))
                reward = DAY_REWARDS.get(day, 0.000015)
                state["balance"] = round(float(state.get("balance", 0.0)) + reward, 8)
                state["streakClaimed"] = True
        _save_state(state)

    return web.json_response(state)


def create_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/state", get_state)
    app.router.add_post("/api/state", post_state)
    return app


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    web.run_app(create_app(), host=host, port=port)
