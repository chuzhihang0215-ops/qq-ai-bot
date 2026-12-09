#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端自测：本地假 QQ 开放平台 + 假 LLM，验证收发链路。

运行：python3 tests/test_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP = Path(tempfile.mkdtemp(prefix="qqbot-test-"))
os.environ.update({
    "QQ_APP_ID": "102000000",
    "QQ_CLIENT_SECRET": "testsecret",
    "LLM_PROVIDER": "deepseek",
    "LLM_BASE_URL": "http://127.0.0.1:18081/v1",
    "LLM_MODEL": "fake-model",
    "LLM_API_KEY": "sk-test",
    "DATA_DIR": str(TMP),
    "REPLY_COOLDOWN": "0",
    "LOG_LEVEL": "WARNING",
    "HUMAN_LIKE": "false",
    "PROACTIVE": "false",
    "EMOJI_CHANCE": "0",
    "GROUP_CHANCE": "1",
    "GROUP_COOLDOWN_SEC": "0",
    "GROUP_DAILY_CAP": "99",
})

import bot as botmod  # noqa: E402

SENT: list = []
LLM_CALLS: list = []
WS_BOT = None


async def handler_token(req: web.Request) -> web.Response:
    return web.json_response({"access_token": "fake-token", "expires_in": "7200"})


async def handler_gateway(req: web.Request) -> web.Response:
    return web.json_response({"url": "ws://127.0.0.1:18081/websocket"})


async def handler_send(req: web.Request) -> web.Response:
    SENT.append({"path": req.path, "body": await req.json()})
    return web.json_response({"id": "msg-1", "timestamp": "2026-01-01T00:00:00Z"})


async def handler_chat(req: web.Request) -> web.Response:
    body = await req.json()
    LLM_CALLS.append(body)
    n = len(LLM_CALLS)
    last = body["messages"][-1]["content"]
    content = ("这是第%d次回复。" % n) + ("长内容测试" * 200 if last.endswith("长") else "你好呀。")
    return web.json_response({"choices": [{"message": {"role": "assistant", "content": content}}]})


async def handler_ws(req: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    await ws.send_json({"op": 10, "d": {"heartbeat_interval": 2000}})
    async for msg in ws:
        if msg.type != web.WSMsgType.TEXT:
            continue
        data = json.loads(msg.data)
        op = data.get("op")
        if op == 2:  # identify
            await ws.send_json({"op": 0, "s": 1, "t": "READY",
                                "d": {"session_id": "sess-1", "user": {"username": "测试机器人"}}})
            await ws.send_json({"op": 0, "s": 2, "t": "GROUP_AT_MESSAGE_CREATE", "d": {
                "id": "gmsg-1", "content": " <@!123> 你好", "group_openid": "G1",
                "author": {"member_openid": "U1"}}})
            await ws.send_json({"op": 0, "s": 3, "t": "C2C_MESSAGE_CREATE", "d": {
                "id": "cmsg-1", "content": "再来一句", "author": {"user_openid": "U2"}}})
            await ws.send_json({"op": 0, "s": 4, "t": "GROUP_AT_MESSAGE_CREATE", "d": {
                "id": "gmsg-2", "content": " <@!123> /reset", "group_openid": "G1",
                "author": {"member_openid": "U1"}}})
            await ws.send_json({"op": 0, "s": 5, "t": "GROUP_AT_MESSAGE_CREATE", "d": {
                "id": "gmsg-3", "content": " <@!123> 长", "group_openid": "G1",
                "author": {"member_openid": "U1"}}})
            await ws.send_json({"op": 0, "s": 8, "t": "GROUP_MESSAGE_CREATE", "d": {
                "id": "gfull-1", "content": "今天天气真好大家都出去玩了", "group_openid": "G2",
                "author": {"member_openid": "U9", "member_nickname": "路人甲"}, "mentions": []}})
            await ws.send_json({"op": 0, "s": 9, "t": "GROUP_MESSAGE_CREATE", "d": {
                "id": "gfull-2", "content": "小鱼你在干嘛呢", "group_openid": "G2",
                "author": {"member_openid": "U9", "member_nickname": "路人甲"}, "mentions": []}})
            await ws.send_json({"op": 0, "s": 10, "t": "GROUP_MESSAGE_CREATE", "d": {
                "id": "gfull-3", "content": "1", "group_openid": "G3",
                "author": {"member_openid": "U8"}, "mentions": []}})
            await ws.send_json({"op": 0, "s": 6, "t": "GROUP_AT_MESSAGE_CREATE", "d": {
                "id": "gmsg-4", "content": " <@!123> 你还记得吗", "group_openid": "G1",
                "author": {"member_openid": "U1"}}})
            await ws.send_json({"op": 0, "s": 7, "t": "GROUP_AT_MESSAGE_CREATE", "d": {
                "id": "gmsg-1", "content": " <@!123> 重复投递", "group_openid": "G1",
                "author": {"member_openid": "U1"}}})
        elif op == 1:
            await ws.send_json({"op": 11})
    return ws


async def main() -> int:
    app = web.Application()
    app.router.add_post("/app/getAppAccessToken", handler_token)
    app.router.add_get("/gateway", handler_gateway)
    app.router.add_post("/v2/groups/{gid}/messages", handler_send)
    app.router.add_post("/v2/users/{uid}/messages", handler_send)
    app.router.add_post("/v1/chat/completions", handler_chat)
    app.router.add_get("/websocket", handler_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 18081).start()

    cfg = botmod.Config()
    cfg.api_base = "http://127.0.0.1:18081"
    cfg.token_url = "http://127.0.0.1:18081/app/getAppAccessToken"
    cfg.gateway_override = "ws://127.0.0.1:18081/websocket"

    ok = True
    async with aiohttp.ClientSession() as session:  # noqa: F821
        bot = botmod.Bot(cfg, session)
        gw = botmod.Gateway(cfg, bot, session)
        task = asyncio.create_task(gw.run_forever())
        await asyncio.sleep(3.5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        def check(name: str, cond: bool, extra: str = "") -> None:
            nonlocal ok
            ok = ok and cond
            print(f"  {'✓' if cond else '✗'} {name}{'' if cond else ' ' + extra}")

        paths = [s["path"] for s in SENT]
        print("发送记录：", paths)
        group_replies = [s["body"]["content"] for s in SENT if s["path"].startswith("/v2/groups")]
        c2c_replies = [s["body"]["content"] for s in SENT if s["path"].startswith("/v2/users")]

        check("群消息有回复", any("你好呀" in c for c in group_replies), str(group_replies))
        check("私聊消息有回复", any("你好呀" in c for c in c2c_replies), str(c2c_replies))
        check("@ 前缀与 <@!id> 已被剥离", all("<@!" not in c for c in group_replies))
        check("/reset 生效", any("已清空上下文" in c for c in group_replies))
        check("重复消息未重复回复", sum(1 for s in SENT if "重复投递" in s["body"]["content"]) == 0)
        check("被动回复带 msg_id + msg_seq",
              all("msg_id" in s["body"] and "msg_seq" in s["body"] for s in SENT))
        long_parts = [s["body"]["content"] for s in SENT if "长内容测试" in s["body"]["content"]]
        check("长消息被分段", len(long_parts) > 1, f"{len(long_parts)} 段")
        check("分段不超过上限", all(len(c) <= cfg.chunk_size + 40 for c in long_parts))
        check("上下文记忆带上历史",
              len(LLM_CALLS) >= 4 and len(LLM_CALLS[-1]["messages"]) > 3,
              str([len(c["messages"]) for c in LLM_CALLS]))
        g2 = [x["body"]["content"] for x in SENT if x["path"].startswith("/v2/groups/G2")]
        check("全量模式：普通群消息也接话", len(g2) >= 1, str(g2))
        g3 = [x for x in SENT if x["path"].startswith("/v2/groups/G3")]
        check("全量模式：过短消息(1)不接", len(g3) == 0)
        # 第二条 "小鱼你在干嘛呢" 属于点名，必须回（即使概率只给一次）
        g2_msgs = [c for c in LLM_CALLS if any("小鱼你在干嘛" in m.get("content", "")
                                               for m in c["messages"])]
        check("名字被叫到必回", len(g2_msgs) >= 1)
        check("reset 前历史被丢弃",
              any(len(c["messages"]) == 2 for c in LLM_CALLS))
        check("system prompt 注入", LLM_CALLS[0]["messages"][0]["role"] == "system")

    # 纯函数用例
    print("纯函数：")
    pieces = botmod.split_text("第一段。第二段。" * 100, 100, 2)
    check("split_text 限量", len(pieces) == 2 and pieces[-1].endswith("已截断）"))
    check("clean_text", botmod.clean_text(" <@!abc>  你好\u200b ") == "你好")
    check("intents 含群消息位", cfg.intents() & botmod.INTENT_GROUP_AND_C2C)
    check("OrderedSet 去重", (lambda s: (s.add("a"), s.add("a"), s.add("b")))(botmod.OrderedSet(2)) == (True, False, True))

    await runner.cleanup()
    print("\n结果：", "全部通过" if ok else "有失败项")
    return 0 if ok else 1


if __name__ == "__main__":
    import aiohttp
    sys.exit(asyncio.run(main()))
