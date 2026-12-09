#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OneBot v11 协议端适配器（可选，风险自负）
=========================================

作用：让「小鱼」能听见群里的**普通消息**，而不只是 @ 她的那些。
原理：NapCat / Lagrange 这类协议端以 QQ 号登录，把全部群消息通过 OneBot v11
      推给我们，我们挑一部分接话。

⚠️ 这不是官方接口。腾讯 2025 年起明确把「自动回复」列为红线（见 README 风险页），
   可能被限权或封号。默认关闭，必须 ENABLE_ONEBOT=true 且填了群白名单才会工作。

用法：
  python3 onebot.py            # 读 .env，监听反向 WS
  NapCat 侧配置：WebSocket 客户端 → ws://127.0.0.1:3001/onebot/v11/ws
                 （token 填 ONE BOT_ACCESS_TOKEN 的值）

只接群消息，不接私聊；只回白名单群；有频率上限；默认还要 @ 或叫名字才一定回，
其余靠概率插话，避免刷屏触发风控。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from pathlib import Path
from typing import Dict, Optional, Set

import aiohttp
from aiohttp import web

import bot as core

LOG = logging.getLogger("qq-bot.onebot")
BASE_DIR = Path(__file__).resolve().parent


class OneBotConfig:
    def __init__(self, cfg: core.Config) -> None:
        self.enabled = core._env_bool("ENABLE_ONEBOT", False)
        self.port = core._env_int("ONEBOT_PORT", 3001)
        # 正向 WS：我们主动连协议端（手机没公网 IP 时用这个）
        self.ws_url = core._env("ONEBOT_WS_URL")
        self.token = core._env("ONEBOT_ACCESS_TOKEN")
        self.groups: Set[int] = {
            int(g) for g in core._env("ONEBOT_GROUPS").replace("，", ",").split(",")
            if g.strip().isdigit()
        }
        self.self_id = core._env("ONEBOT_SELF_ID")
        self.require_at = core._env_bool("ONEBOT_REQUIRE_AT", False)
        self.chance = float(core._env("ONEBOT_CHANCE", "0.15") or 0)
        self.cooldown = core._env_int("ONEBOT_COOLDOWN_SEC", 90)
        self.daily_cap = core._env_int("ONEBOT_DAILY_CAP", 120)
        self.names = [n for n in core._env("ONEBOT_NAMES", cfg.bot_name).split(",") if n.strip()]

    def problems(self) -> list:
        out = []
        if not self.enabled:
            out.append("ENABLE_ONEBOT 未开启（这是高风险路径，想用请显式设为 true）")
        if not self.groups:
            out.append("ONEBOT_GROUPS 为空：必须填要接话的群号，避免到处插嘴被封")
        return out


class OneBotBridge:
    """反向 WS：我们做服务端，NapCat 主动连进来。"""

    def __init__(self, cfg: core.Config, ob: OneBotConfig, engine: core.Bot) -> None:
        self.cfg = cfg
        self.ob = ob
        self.engine = engine
        self.ws: Optional[web.WebSocketResponse] = None
        self.echo_waiters: Dict[str, asyncio.Future] = {}
        self._echo = 0
        self._last_speak: Dict[int, float] = {}
        self._today = time.strftime("%Y-%m-%d")
        self._count = 0
        self._inflight: Set[int] = set()
        self.dry_run = False

    # --- WS 入口 ------------------------------------------------------
    async def handle(self, req: web.Request) -> web.WebSocketResponse:
        auth = req.headers.get("Authorization", "")
        token = auth.replace("Bearer", "").strip() or req.query.get("access_token", "")
        if self.ob.token and token != self.ob.token:
            LOG.warning("拒绝未授权连接：%s", req.remote)
            return web.Response(status=401, text="unauthorized")

        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(req)
        self.ws = ws
        LOG.info("协议端已连接（反向 WS）：%s", req.remote)
        await self._pump(ws)
        self.ws = None
        LOG.warning("协议端断开")
        return ws

    async def _pump(self, ws) -> None:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                if msg.type in (web.WSMsgType.CLOSED, web.WSMsgType.ERROR):
                    return
                continue
            try:
                data = json.loads(msg.data)
            except json.JSONDecodeError:
                continue
            echo = data.get("echo")
            if echo and echo in self.echo_waiters:
                fut = self.echo_waiters.pop(echo)
                if not fut.done():
                    fut.set_result(data)
                continue
            if data.get("post_type") == "message" and data.get("message_type") == "group":
                asyncio.create_task(self._on_group_message(data))

    async def forward_loop(self, session: aiohttp.ClientSession) -> None:
        """主动连协议端的正向 WS，断了自动重连。"""
        headers = {}
        if self.ob.token:
            headers["Authorization"] = f"Bearer {self.ob.token}"
        backoff = 3.0
        while True:
            try:
                LOG.info("连接协议端 %s", self.ob.ws_url)
                async with session.ws_connect(self.ob.ws_url, headers=headers,
                                              receive_timeout=None, max_msg_size=0) as ws:
                    self.ws = ws
                    LOG.info("协议端已连接（正向 WS）")
                    backoff = 3.0
                    await self._pump(ws)
                self.ws = None
                LOG.warning("协议端断开")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.ws = None
                LOG.warning("连不上协议端：%s，%.0f 秒后重试", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)

    # --- 调用协议端 ---------------------------------------------------
    async def call(self, action: str, params: dict, timeout: float = 10) -> dict:
        if not self.ws or self.ws.closed:
            raise RuntimeError("协议端未连接")
        self._echo += 1
        echo = f"e{self._echo}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.echo_waiters[echo] = fut
        await self.ws.send_json({"action": action, "params": params, "echo": echo})
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.echo_waiters.pop(echo, None)

    async def speak(self, group_id: int, text: str, reply_to: Optional[int] = None) -> bool:
        if self.dry_run:
            LOG.info("[DRY-RUN] 本想对群 %s 说：%s", group_id, text)
            return True
        msg = text
        if reply_to:
            msg = f"[CQ:reply,id={reply_to}]" + text
        try:
            await self.call("send_group_msg", {"group_id": group_id, "message": msg})
            LOG.info("群里说了句：%s", text[:50])
            return True
        except Exception as exc:  # noqa: BLE001
            LOG.error("发送失败：%s", exc)
            return False

    # --- 消息处理 -----------------------------------------------------
    def _should_reply(self, text: str, group_id: int, at_me: bool) -> bool:
        if at_me:
            return True
        if any(n and n in text for n in self.ob.names):
            return True
        if self.ob.require_at:
            return False
        if time.time() - self._last_speak.get(group_id, 0) < self.ob.cooldown:
            return False
        if self._count >= self.ob.daily_cap:
            return False
        return random.random() < self.ob.chance

    async def _on_group_message(self, d: dict) -> None:
        try:
            gid = int(d.get("group_id", 0))
            if gid not in self.ob.groups:
                return
            if str(d.get("user_id")) == str(d.get("self_id")):
                return
            raw = d.get("raw_message") or d.get("message") or ""
            if isinstance(raw, list):  # 数组格式
                raw = "".join(str(seg.get("data", {}).get("text", "")) for seg in raw
                              if isinstance(seg, dict) and seg.get("type") == "text")
            text = core.clean_text(str(raw))
            if not text:
                return
            at_me = f"[CQ:at,qq={d.get('self_id')}]" in str(d.get("raw_message", "")) or "小鱼" in text
            if not self._should_reply(text, gid, at_me):
                return
            if gid in self._inflight:
                return
            self._inflight.add(gid)
            try:
                today = time.strftime("%Y-%m-%d")
                if today != self._today:
                    self._today, self._count = today, 0
                self._count += 1
                self._last_speak[gid] = time.time()

                nick = (d.get("sender") or {}).get("card") or (d.get("sender") or {}).get("nickname") or "群友"
                conv = f"group:{gid}"
                msgs = await self.engine.history.build(conv, text, nick)
                answer = core.humanize(await self.engine.llm.chat(msgs))
                await self.engine.history.append(conv, "user", f"{nick}：{text}")
                await self.engine.history.append(conv, "assistant", answer)

                delay = core.typing_delay(answer, self.cfg.typing_speed, self.cfg.typing_max)
                await asyncio.sleep(delay)
                answer = core.maybe_emoji(answer, self.cfg.emoji_chance)
                msg_id = d.get("message_id")
                await self.speak(gid, answer, reply_to=int(msg_id) if at_me and msg_id else None)
            finally:
                self._inflight.discard(gid)
        except Exception:  # noqa: BLE001
            LOG.exception("处理群消息出错")


async def main(argv: list | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="OneBot v11 协议端适配器")
    ap.add_argument("--groups", help="接话的群号，逗号分隔（覆盖 .env）")
    ap.add_argument("--ws", help="正向 WS：主动连接协议端，如 ws://192.168.1.5:3001/onebot/v11/ws")
    ap.add_argument("--listen", type=int, help="反向 WS 端口（覆盖 .env）")
    ap.add_argument("--token", help="Access Token（覆盖 .env）")
    ap.add_argument("--require-at", action="store_true", help="只回 @ 或叫名字的消息")
    ap.add_argument("--dry-run", action="store_true", help="只打印会接哪些话，不真的发")
    args = ap.parse_args(argv)
    if args.groups:
        os.environ["ONEBOT_GROUPS"] = args.groups
    if args.ws:
        os.environ["ONEBOT_WS_URL"] = args.ws
    if args.listen:
        os.environ["ONEBOT_PORT"] = str(args.listen)
    if args.token:
        os.environ["ONEBOT_ACCESS_TOKEN"] = args.token
    if args.require_at:
        os.environ["ONEBOT_REQUIRE_AT"] = "true"

    core.load_env_file(BASE_DIR / ".env")
    if args.groups:
        os.environ["ONEBOT_GROUPS"] = args.groups   # .env 可能又覆盖回去
    if args.ws:
        os.environ["ONEBOT_WS_URL"] = args.ws
    if args.listen:
        os.environ["ONEBOT_PORT"] = str(args.listen)
    if args.token:
        os.environ["ONEBOT_ACCESS_TOKEN"] = args.token
    if args.require_at:
        os.environ["ONEBOT_REQUIRE_AT"] = "true"
    cfg = core.Config()
    core.setup_logging(cfg.log_level)
    ob = OneBotConfig(cfg)
    problems = ob.problems()
    if problems:
        for p in problems:
            print(f"  ✗ {p}")
        print("参考 .env 里的 ONEBOT_* 配置。")
        return 1

    async with aiohttp.ClientSession() as session:
        engine = core.Bot(cfg, session)
        bridge = OneBotBridge(cfg, ob, engine)
        if args.dry_run:
            bridge.dry_run = True
            LOG.info("DRY-RUN 模式：只打印不发送")
        app = web.Application()
        app.router.add_get("/onebot/v11/ws", bridge.handle)
        app.router.add_get("/", lambda _r: web.json_response({"ok": True, "onebot": True}))
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", ob.port).start()
        if ob.ws_url:
            LOG.info("正向模式：主动连接 %s（反向 WS 仍监听 127.0.0.1:%s）", ob.ws_url, ob.port)
            asyncio.create_task(bridge.forward_loop(session))
        else:
            LOG.info("反向模式：请让协议端连接 ws://127.0.0.1:%s/onebot/v11/ws", ob.port)
        LOG.info("接话群：%s  必回条件：@ 或叫名字  概率插话：%.0f%%  冷却 %ss",
                 sorted(ob.groups), ob.chance * 100, ob.cooldown)
        LOG.warning("提醒：这是非官方接口，腾讯把自动回复列为红线，请自行评估封号风险")
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()
    return 0


if __name__ == "__main__":
    import sys
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("已停止。")
