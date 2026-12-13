# qq-ai-bot

[中文说明](README.md)

A QQ official bot with a tsundere persona, full group message support, and systemd deployment. Secrets are supplied via environment variables.

## Features

- A single `bot.py` plus a `.env` file connects a QQ official bot to any OpenAI-compatible LLM (only dependency: `aiohttp`; can even run on a phone under proot Ubuntu).
- Tsundere persona via `SYSTEM_PROMPT`, with built-in `/reset`, `/help` and `/ping` commands; per-group/DM context (10 turns, 2-hour expiry) persisted in SQLite (`data/history.sqlite3`).
- Official-API group @mentions and DMs, plus an optional OneBot v11 adapter (`onebot.py`, off by default) for all group messages; see RISK.md for the ban risk before enabling it.
- systemd deployment via `deploy.sh` (dedicated `qqbot` user, `/opt/qq-ai-bot`, venv, auto-restart), reconnect with backoff, `/health` endpoint, and `daemon.sh` for local background runs.
- Self-check with `python3 bot.py --check` and end-to-end tests in `tests/test_e2e.py`.

## Installation / Usage

Requirements: Python 3.10+, a QQ bot AppID/AppSecret from https://q.qq.com, and an LLM API key (any OpenAI-compatible provider).

```bash
git clone https://github.com/chuzhihang0215-ops/qq-ai-bot.git
cd qq-ai-bot
python3 setup_wizard.py   # interactive wizard, generates .env.local (gitignored)
./start.sh                # foreground run; use ./daemon.sh for background
```

Or copy `.env.example` to `.env` and fill in `QQ_APP_ID`, `QQ_CLIENT_SECRET`, `LLM_API_KEY`, `LLM_PROVIDER` (preset: `deepseek` / `moonshot` / `siliconflow` / `openai` / `custom`), `LLM_BASE_URL`, `LLM_MODEL`, `SYSTEM_PROMPT` and `BOT_NAME`, then run `./start.sh`. On the QQ developer platform, add the server IP to the whitelist, enable group @mention and DM message events, test with the sandbox bot, then publish. On a server, run `sudo bash deploy.sh`, then check `systemctl status qq-ai-bot` and `journalctl -u qq-ai-bot -f`.

## License

No LICENSE file is included in this repository yet.
