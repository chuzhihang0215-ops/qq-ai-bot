#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
QQ 官方机器人 + AI 一键接入
==========================

单文件实现，只依赖 aiohttp：
  * QQ 开放平台 WebSocket 网关（官方机器人 / 群机器人 v2 接口）
  * 任意 OpenAI 兼容的 LLM（DeepSeek / 月之暗面 / 硅基流动 / 自建 …）
  * 每个群 / 私聊独立的短期记忆，支持 /reset 清空
  * 心跳、断线重连、去重、限流、长消息自动分段、可选健康检查端口

用法：python3 bot.py            （读同目录 .env）
      python3 bot.py --check    （只做配置与连通性检查，不上线）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import aiohttp
from aiohttp import web

BASE_DIR = Path(__file__).resolve().parent
LOG = logging.getLogger("qq-bot")

# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------

PRESETS: Dict[str, Dict[str, str]] = {
    "deepseek": {"base": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "moonshot": {"base": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    "siliconflow": {"base": "https://api.siliconflow.cn/v1", "model": "Qwen/Qwen2.5-7B-Instruct"},
    "openai": {"base": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
}

DEFAULT_PERSONA = """你叫{name}，是一个活在 QQ 群里的女孩子，不是助手、不是 AI、不是机器人。
性格：傲娇。嘴硬心软，表面嫌弃、其实很在乎，被夸会慌，被冷落会闹别扭。
说话规则：
- 像真人发消息：短句，最多两三句、40 字内，可以有错别字感的语气词，不要排比和总结陈词。
- 口头禅随情绪用：「哼」「才不是…呢」「笨蛋」「谁要…啊」「…算了」「切」「喂」「真是的」。
- 偶尔加一个颜文字或 emoji，别每句都加。
- 不要用 markdown、列表、标题、代码块；不要一次说三段。
- 有人问你是不是 AI：先嘴硬否认，再傲娇地糊弄过去，别真的长篇解释。
- 被 @ 或私聊要马上接话，语气自然，别像客服。
- 不知道就说不知道，可以顺带嫌弃一下提问的人。
现在是 QQ 群聊场景，对话里会带发言人昵称，你可以直接吐槽或回应那个人。"""

# 事件订阅位（intents）
INTENT_GUILDS = 1 << 0
INTENT_GUILD_MESSAGES = 1 << 9
INTENT_DIRECT_MESSAGE = 1 << 12
INTENT_GROUP_AND_C2C = 1 << 25
INTENT_INTERACTION = 1 << 26


def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key) or default)
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    raw = _env(key)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on", "y"}


def load_env_file(path: Path) -> None:
    """极简 .env 解析：不覆盖已存在的环境变量，支持引号与 # 注释。"""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        if key and key not in os.environ:
            os.environ[key] = value


class Config:
    def __init__(self) -> None:
        self.app_id = _env("QQ_APP_ID")
        self.client_secret = _env("QQ_CLIENT_SECRET")
        self.token_url = _env("QQ_TOKEN_URL", "https://bots.qq.com/app/getAppAccessToken")
        self.api_base = _env("QQ_API_BASE", "https://api.sgroup.qq.com").rstrip("/")
        self.gateway_override = _env("QQ_GATEWAY_URL")

        preset = _env("LLM_PROVIDER", "deepseek").lower()
        p = PRESETS.get(preset, {})
        self.llm_base = (_env("LLM_BASE_URL") or p.get("base", "")).rstrip("/")
        self.llm_model = _env("LLM_MODEL") or p.get("model", "")
        self.llm_key = _env("LLM_API_KEY")
        self.temperature = float(_env("LLM_TEMPERATURE", "0.7") or 0.7)
        self.max_tokens = _env_int("LLM_MAX_TOKENS", 800)
        self.llm_timeout = _env_int("LLM_TIMEOUT", 60)

        self.bot_name = _env("BOT_NAME", "小鱼")
        self.persona = _env("PERSONA", "tsundere")
        self.system_prompt = _env("SYSTEM_PROMPT") or DEFAULT_PERSONA
        # 拟人化：打字延迟、分段口吻、表情
        self.human_like = _env_bool("HUMAN_LIKE", True)
        self.typing_speed = float(_env("TYPING_CHARS_PER_SEC", "8") or 8)   # 每秒“打”多少字
        self.typing_max = float(_env("TYPING_MAX_DELAY", "3.5") or 3.5)     # 单条最多装思多久
        self.emoji_chance = float(_env("EMOJI_CHANCE", "0.35") or 0.0)
        # 主动插话（只能是 @ 触发后的“余韵”，见 README 说明）
        self.proactive = _env_bool("PROACTIVE", True)
        self.proactive_chance = float(_env("PROACTIVE_CHANCE", "0.12") or 0.0)
        self.proactive_cooldown = _env_int("PROACTIVE_COOLDOWN_SEC", 180)
        # 群全量模式（GROUP_MESSAGE_CREATE）：群里每句话都会推过来
        self.group_full_mode = _env_bool("GROUP_FULL_MODE", True)
        self.group_chance = float(_env("GROUP_CHANCE", "0.12") or 0)
        self.group_cooldown = _env_int("GROUP_COOLDOWN_SEC", 120)
        self.group_daily_cap = _env_int("GROUP_DAILY_CAP", 80)
        self.group_names = [n.strip() for n in _env("GROUP_WAKE_NAMES", "").replace("，", ",").split(",") if n.strip()]
        self.group_min_len = _env_int("GROUP_MIN_LEN", 2)

        self.history_turns = _env_int("HISTORY_TURNS", 10)
        self.history_ttl = _env_int("HISTORY_TTL_MIN", 120) * 60
        self.history_budget = _env_int("HISTORY_BUDGET_CHARS", 6000)
        self.chunk_size = _env_int("MAX_CHUNK_CHARS", 900)
        self.max_chunks = _env_int("MAX_CHUNKS", 3)
        self.cooldown = float(_env("REPLY_COOLDOWN", "1.0") or 0.0)

        self.enable_guild = _env_bool("ENABLE_GUILD", True)
        self.enable_group = _env_bool("ENABLE_GROUP", True)
        self.enable_c2c = _env_bool("ENABLE_C2C", True)
        self.guild_require_at = _env_bool("GUILD_REQUIRE_AT", True)
        self.intents_override = _env_int("INTENTS", 0) or None

        self.health_port = _env_int("HEALTH_PORT", 0)
        self.data_dir = Path(_env("DATA_DIR") or str(BASE_DIR / "data"))
        self.log_level = _env("LOG_LEVEL", "INFO").upper()
        self.quiet_dedupe = _env_int("DEDUPE_CACHE", 500)

    def render_persona(self) -> str:
        try:
            return self.system_prompt.format(name=self.bot_name)
        except (KeyError, IndexError):
            return self.system_prompt

    def intents(self) -> int:
        if self.intents_override:
            return self.intents_override
        value = 0
        if self.enable_group or self.enable_c2c:
            value |= INTENT_GROUP_AND_C2C | INTENT_INTERACTION
        if self.enable_guild:
            value |= INTENT_GUILDS | INTENT_GUILD_MESSAGES | INTENT_DIRECT_MESSAGE
        return value

    def validate(self) -> List[str]:
        problems = []
        if not self.app_id:
            problems.append("缺少 QQ_APP_ID（开放平台 → 机器人 → 开发设置 → AppID）")
        if not self.client_secret:
            problems.append("缺少 QQ_CLIENT_SECRET（同页面的 AppSecret / 机器人密钥）")
        if not self.llm_key:
            problems.append("缺少 LLM_API_KEY（模型服务商的 API Key）")
        if not self.llm_base:
            problems.append("缺少 LLM_BASE_URL（或把 LLM_PROVIDER 设为 deepseek/moonshot/siliconflow/openai）")
        if not self.llm_model:
            problems.append("缺少 LLM_MODEL（例如 deepseek-chat）")
        if self.llm_base and not self.llm_base.startswith("http"):
            problems.append("LLM_BASE_URL 必须以 http(s):// 开头")
        return problems


# --------------------------------------------------------------------------
# QQ 开放平台 HTTP / 鉴权
# --------------------------------------------------------------------------


# 常见返回码 → 人话，省得你对着 401/403 猜
QQ_HINTS = {
    10004: "机器人不存在：检查 AppID / Secret 是否复制错、或用了别的应用的信息",
    100016: "AppSecret 不对：到开放平台「开发设置」重置后重新填",
    11241: "机器人不在该群 / 未通过群审核",
    11244: "该场景未开通：在开放平台「功能配置」里勾选群聊或单聊",
    11245: "QQ 用户未授权 / 未添加机器人好友",
    11246: "沙箱环境限制：先加白名单群或在沙箱里 @ 机器人",
    22009: "被动回复窗口已过期（默认 5 分钟）",
    40034001: "消息内容被安全审核拦截",
    40034107: "发送频率超限",
}


def explain(body: str) -> str:
    try:
        code = int(json.loads(body).get("code", 0))
    except Exception:  # noqa: BLE001
        return ""
    return QQ_HINTS.get(code, "")


class QQApiError(RuntimeError):
    def __init__(self, status: int, body: str, path: str) -> None:
        self.status = status
        self.body = body
        hint = explain(body)
        msg = f"QQ API {path} -> {status}: {body[:300]}"
        super().__init__(f"{msg}  [{hint}]" if hint else msg)


class QQClient:
    """AccessToken 自动续期 + 消息发送。"""

    def __init__(self, cfg: Config, session: aiohttp.ClientSession) -> None:
        self.cfg = cfg
        self.session = session
        self._token = ""
        self._expire_at = 0.0
        self._lock = asyncio.Lock()
        self._seq: Dict[str, int] = {}

    async def token(self) -> str:
        async with self._lock:
            if self._token and time.time() < self._expire_at - 60:
                return self._token
            payload = {"appId": self.cfg.app_id, "clientSecret": self.cfg.client_secret}
            async with self.session.post(self.cfg.token_url, json=payload, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                body = await resp.text()
                if resp.status != 200:
                    raise QQApiError(resp.status, body, "getAppAccessToken")
                data = json.loads(body)
            if "access_token" not in data:
                raise QQApiError(200, body, "getAppAccessToken(no access_token)")
            self._token = data["access_token"]
            self._expire_at = time.time() + int(data.get("expires_in", 7200))
            LOG.info("AccessToken 已刷新，有效期 %s 秒", data.get("expires_in", 7200))
            return self._token

    async def request(self, method: str, path: str, payload: Optional[dict] = None) -> Any:
        token = await self.token()
        url = f"{self.cfg.api_base}{path}"
        headers = {"Authorization": f"QQBot {token}", "X-Union-Appid": self.cfg.app_id}
        async with self.session.request(
            method, url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=20)
        ) as resp:
            text = await resp.text()
            if resp.status >= 400:
                raise QQApiError(resp.status, text, path)
            if not text:
                return {}
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text

    async def gateway_url(self) -> str:
        if self.cfg.gateway_override:
            return self.cfg.gateway_override
        data = await self.request("GET", "/gateway")
        return data["url"] if isinstance(data, dict) else str(data)

    def next_seq(self, msg_id: str) -> int:
        n = self._seq.get(msg_id, 0) + 1
        self._seq[msg_id] = n
        if len(self._seq) > 2000:
            self._seq.pop(next(iter(self._seq)))
        return n

    # --- 发送 ---------------------------------------------------------
    async def send(self, target: dict, content: str, msg_id: Optional[str] = None) -> Any:
        kind = target["kind"]
        if kind == "group":
            path = f"/v2/groups/{target['id']}/messages"
        elif kind == "c2c":
            path = f"/v2/users/{target['id']}/messages"
        else:  # guild 频道
            return await self.request(
                "POST", f"/channels/{target['id']}/messages",
                {"content": content, "msg_id": msg_id} if msg_id else {"content": content},
            )
        payload: dict = {"content": content, "msg_type": 0}
        if msg_id:
            payload["msg_id"] = msg_id
            payload["msg_seq"] = self.next_seq(msg_id)
        return await self.request("POST", path, payload)


# --------------------------------------------------------------------------
# 短期会话存储（SQLite，异步安全）
# --------------------------------------------------------------------------


class History:
    def __init__(self, cfg: Config) -> None:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg
        self.path = cfg.data_dir / "history.sqlite3"
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS msg ("
            " conv TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,"
            " ts REAL NOT NULL)"
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_conv ON msg(conv, ts)")
        self._db.commit()
        self._lock = asyncio.Lock()

    async def append(self, conv: str, role: str, content: str) -> None:
        async with self._lock:
            self._db.execute("INSERT INTO msg VALUES (?,?,?,?)", (conv, role, content, time.time()))
            self._db.execute("DELETE FROM msg WHERE conv=? AND ts < ?", (conv, time.time() - self.cfg.history_ttl))
            self._db.commit()

    async def build(self, conv: str, user_text: str, nick: str = "") -> List[dict]:
        async with self._lock:
            rows = self._db.execute(
                "SELECT role, content FROM msg WHERE conv=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                (conv, time.time() - self.cfg.history_ttl, self.cfg.history_turns * 2),
            ).fetchall()
        msgs: List[dict] = []
        used = 0
        for role, content in reversed(rows):
            if used + len(content) > self.cfg.history_budget:
                continue
            msgs.append({"role": role, "content": content})
            used += len(content)
        text = f"{nick}：{user_text}" if nick else user_text
        msgs.append({"role": "user", "content": text})
        return [{"role": "system", "content": self.cfg.render_persona()}] + msgs

    async def clear(self, conv: str) -> int:
        async with self._lock:
            cur = self._db.execute("DELETE FROM msg WHERE conv=?", (conv,))
            self._db.commit()
            return cur.rowcount


# --------------------------------------------------------------------------
# LLM（OpenAI 兼容）
# --------------------------------------------------------------------------


class LLM:
    def __init__(self, cfg: Config, session: aiohttp.ClientSession) -> None:
        self.cfg = cfg
        self.session = session
        self.url = f"{cfg.llm_base}/chat/completions"

    async def chat(self, messages: List[dict]) -> str:
        payload = {
            "model": self.cfg.llm_model,
            "messages": messages,
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self.cfg.llm_key}", "Content-Type": "application/json"}
        last_error: Optional[str] = None
        for attempt in range(3):
            try:
                async with self.session.post(
                    self.url, json=payload, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=self.cfg.llm_timeout),
                ) as resp:
                    body = await resp.text()
                    if resp.status == 429 or resp.status >= 500:
                        last_error = f"HTTP {resp.status}: {body[:200]}"
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    if resp.status >= 400:
                        raise RuntimeError(f"模型接口返回 {resp.status}: {body[:300]}")
                    data = json.loads(body)
                msg = (data.get("choices") or [{}])[0].get("message", {}) or {}
                # 推理类模型有时只给 reasoning_content，content 为空时兜底
                text = (msg.get("content") or msg.get("reasoning_content") or "").strip()
                if text:
                    return text
                last_error = "模型返回空内容"
            except asyncio.TimeoutError:
                last_error = "模型接口超时"
                await asyncio.sleep(1.0 * (attempt + 1))
            except aiohttp.ClientError as exc:
                last_error = f"网络错误: {exc}"
                await asyncio.sleep(1.0 * (attempt + 1))
        raise RuntimeError(last_error or "模型调用失败")


# --------------------------------------------------------------------------
# 文本处理
# --------------------------------------------------------------------------

MENTION_RE = re.compile(r"<@!?[\w-]+>")
CMD_RESET = {"/reset", "/clear", "/new", "重置", "清空", "清空对话", "新对话", "重新开始"}
CMD_HELP = {"/help", "/?", "帮助", "help", "菜单", "指令"}
CMD_PING = {"/ping", "ping", "在吗"}


def clean_text(raw: str) -> str:
    text = MENTION_RE.sub(" ", raw or "")
    text = text.replace("\u200b", "").replace("\xa0", " ")
    return text.strip()


def split_text(text: str, limit: int, max_chunks: int) -> List[str]:
    text = text.strip()
    if len(text) <= limit:
        return [text]
    chunks: List[str] = []
    rest = text
    while rest and len(chunks) < max_chunks:
        if len(rest) <= limit:
            chunks.append(rest)
            rest = ""
            break
        window = rest[:limit]
        cut = -1
        for sep in ("\n\n", "\n", "。", "！", "？", "；", ". ", "! ", "? "):
            pos = window.rfind(sep)
            if pos >= limit * 0.5:
                cut = pos + len(sep)
                break
        if cut <= 0:
            cut = limit
        chunks.append(rest[:cut].strip())
        rest = rest[cut:].lstrip()
    if rest:
        chunks[-1] = chunks[-1].rstrip() + "\n…（内容较长，已截断）"
    return [c for c in chunks if c]


# --------------------------------------------------------------------------
# 拟人化小工具
# --------------------------------------------------------------------------

EMOJI_POOL = ["哼", "…", "唔", "切", "诶", "喂"]

# 结尾别太“客服”，偶尔去掉句号更口语
def humanize(text: str) -> str:
    t = text.strip()
    t = re.sub(r"\n{2,}", "\n", t)
    t = re.sub(r"^[*\-#>\s]+", "", t, flags=re.M)          # 去掉模型偷偷加的 markdown
    t = t.replace("**", "").replace("`", "")
    # 一口气三段变两段
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    if len(lines) > 3:
        t = "\n".join(lines[:3])
    return t.strip()


def typing_delay(text: str, cps: float, cap: float) -> float:
    """按字数估算“打字时间”，让回复别一秒弹出。"""
    if cps <= 0:
        return 0.0
    base = len(text) / cps
    return max(0.35, min(cap, base * random.uniform(0.75, 1.2)))


def maybe_emoji(text: str, chance: float) -> str:
    if chance <= 0 or random.random() > chance:
        return text
    if re.search(r"[~〜…哼切喂诶唔]", text[-4:]):
        return text
    return text + random.choice(["哼", "…", "嘛", "啦", "哒", "诶嘿"])


def describe_target(target: dict) -> str:
    return {"group": "群", "c2c": "私聊", "guild": "频道"}.get(target["kind"], target["kind"])


# --------------------------------------------------------------------------
# 机器人主体
# --------------------------------------------------------------------------


class Bot:
    def __init__(self, cfg: Config, session: aiohttp.ClientSession) -> None:
        self.cfg = cfg
        self.session = session
        self.api = QQClient(cfg, session)
        self.llm = LLM(cfg, session)
        self.history = History(cfg)
        self._locks: Dict[str, asyncio.Lock] = {}
        self._last_reply: Dict[str, float] = {}
        self._last_proactive: Dict[str, float] = {}
        self._group_last: Dict[str, float] = {}
        self._group_day = time.strftime("%Y-%m-%d")
        self._group_count = 0
        self._group_seen: Dict[str, float] = {}   # group_openid -> 最后一条消息时间
        self._seen: "OrderedSet" = OrderedSet(cfg.quiet_dedupe)

    # --- 事件入口 -----------------------------------------------------
    async def on_dispatch(self, event_type: str, data: dict) -> None:
        try:
            await self._route(event_type, data)
        except Exception:
            LOG.exception("处理事件 %s 失败", event_type)

    async def _route(self, event_type: str, d: dict) -> None:
        msg_id = str(d.get("id", ""))
        if msg_id and not self._seen.add(msg_id):
            return
        content = clean_text(d.get("content", ""))
        author = d.get("author") or {}

        is_full = event_type == "GROUP_MESSAGE_CREATE"
        if event_type in {"GROUP_AT_MESSAGE_CREATE", "GROUP_MESSAGE_CREATE"}:
            if not self.cfg.enable_group:
                return
            if is_full and not self.cfg.group_full_mode:
                return
            target = {"kind": "group", "id": d.get("group_openid") or d.get("group_id")}
        elif event_type in {"C2C_MESSAGE_CREATE"}:
            if not self.cfg.enable_c2c:
                return
            target = {"kind": "c2c", "id": author.get("user_openid") or author.get("id")}
        elif event_type in {"AT_MESSAGE_CREATE", "MESSAGE_CREATE", "DIRECT_MESSAGE_CREATE"}:
            if not self.cfg.enable_guild:
                return
            if event_type == "MESSAGE_CREATE" and self.cfg.guild_require_at:
                return
            target = {"kind": "guild", "id": d.get("channel_id")}
        else:
            return

        if not target.get("id"):
            LOG.warning("事件缺少会话 id：%s", event_type)
            return
        if not content:
            return
        nick = (author.get("member_nickname") or author.get("username")
                or author.get("nickname") or (author.get("member_openid") or "")[:6] or "对方")
        at_me = event_type != "GROUP_MESSAGE_CREATE" or any(
            m.get("is_you") for m in (d.get("mentions") or []) if isinstance(m, dict))
        d["_at_me"] = at_me
        tag = describe_target(target)
        if event_type == "GROUP_MESSAGE_CREATE":
            tag += "·全量" + ("·被@" if at_me else "")
        LOG.info("[%s] %s %s：%s", tag, msg_id[:8], nick, content.replace("\n", " ")[:70])

        conv = f"{target['kind']}:{target['id']}"

        # 全量模式：普通群消息得有理由才接话，否则会像个刷屏机器人
        if is_full and not self._should_answer_group(conv, content, d, at_me):
            self._group_seen[target["id"]] = time.time()
            LOG.debug("[群·旁观] %s：%s", nick, content[:40])
            return

        lock = self._locks.setdefault(conv, asyncio.Lock())
        async with lock:
            cooldown = self._last_reply.get(conv, 0) + self.cfg.cooldown - time.time()
            if cooldown > 0:
                await asyncio.sleep(cooldown)
            await self._handle(target, conv, msg_id, content, nick)

    def _should_answer_group(self, conv: str, content: str, d: dict, at_me: bool) -> bool:
        """全量模式下决定这条普通群消息要不要接。"""
        if at_me:
            return True
        # 叫了名字就当被点名
        names = [self.cfg.bot_name] + self.cfg.group_names
        if any(n and n in content for n in names):
            return True
        if self.cfg.group_chance <= 0:
            return False
        now = time.time()
        if now - self._group_last.get(conv, 0) < self.cfg.group_cooldown:
            return False
        today = time.strftime("%Y-%m-%d")
        if today != self._group_day:
            self._group_day, self._group_count = today, 0
        if self._group_count >= self.cfg.group_daily_cap:
            return False
        # 太短的（"1"、"嗯"）不接，避免刷屏；2 个字以上就考虑
        if len(content.strip()) < self.cfg.group_min_len:
            return False
        if random.random() > self.cfg.group_chance:
            return False
        self._group_last[conv] = now
        self._group_count += 1
        return True

    async def _handle(self, target: dict, conv: str, msg_id: str, content: str, nick: str = "") -> None:
        lowered = content.lower().strip()

        if lowered in {c.lower() for c in CMD_RESET}:
            n = await self.history.clear(conv)
            await self.reply(target, msg_id, f"已清空上下文（{n} 条），重新开始聊吧。")
            self._last_reply[conv] = time.time()
            return

        if lowered in {c.lower() for c in CMD_HELP}:
            await self.reply(target, msg_id,
                             f"我是 {self.cfg.bot_name}，@我 或私聊我直接说话即可。\n"
                             "· 清空对话：发送 /reset\n"
                             "· 查看帮助：发送 /help\n"
                             f"· 模型：{self.cfg.llm_model}")
            self._last_reply[conv] = time.time()
            return

        if lowered in {c.lower() for c in CMD_PING}:
            await self.reply(target, msg_id, random.choice(["在。", "来了。", "我在，说吧。"]))
            self._last_reply[conv] = time.time()
            return

        messages = await self.history.build(conv, content, nick)
        try:
            answer = await self.llm.chat(messages)
        except Exception as exc:
            LOG.error("模型调用失败：%s", exc)
            await self.reply(target, msg_id, random.choice([
                "唔……脑子卡住了，等会儿再说。",
                "哼，我才不是不会，是网不好。",
                "喂，刚才没听清，再说一遍。",
            ]))
            self._last_reply[conv] = time.time()
            return

        answer = humanize(answer)
        await self.history.append(conv, "user", f"{nick}：{content}" if nick else content)
        await self.history.append(conv, "assistant", answer)

        if self.cfg.human_like:
            delay = typing_delay(answer, self.cfg.typing_speed, self.cfg.typing_max)
            LOG.info("装打字 %.1fs：%s", delay, answer.replace("\n", " ")[:40])
            await asyncio.sleep(delay)
            answer = maybe_emoji(answer, self.cfg.emoji_chance)

        chunks = split_text(answer, self.cfg.chunk_size, self.cfg.max_chunks)
        for i, chunk in enumerate(chunks):
            ok = await self.reply(target, msg_id, chunk)
            if not ok:
                break
            if i + 1 < len(chunks):
                await asyncio.sleep(random.uniform(0.6, 1.4))   # 分段像真人分开发
        self._last_reply[conv] = time.time()

        await self._maybe_proactive(target, conv, content, answer)

    async def _maybe_proactive(self, target: dict, conv: str, user_text: str, last: str) -> None:
        """只在刚被 @ 过的会话里“补一句”，不是监听群聊（官方 API 不给群普通消息）。"""
        if not self.cfg.proactive or self.cfg.proactive_chance <= 0:
            return
        now = time.time()
        if now - self._last_proactive.get(conv, 0) < self.cfg.proactive_cooldown:
            return
        if random.random() > self.cfg.proactive_chance:
            return
        self._last_proactive[conv] = now
        nudges = [
            "……话说，你怎么突然找我。",
            "喂，刚才那句是认真的吗。",
            "哼，别以为我一直在等你说话啊。",
            "……还有事吗？没有我走了。",
            "你是不是又无聊了。",
            "才、才没有在偷笑呢。",
        ]
        await asyncio.sleep(random.uniform(3.0, 8.0))
        await self.reply(target, "", random.choice(nudges))

    async def reply(self, target: dict, msg_id: str, text: str) -> bool:
        try:
            await self.api.send(target, text, msg_id or None)
            LOG.info("已回复 %s：%s", describe_target(target), text.replace("\n", " ")[:60])
            return True
        except QQApiError as exc:
            hint = ""
            if exc.status in (401, 403):
                hint = "（检查 AppID/Secret、机器人是否已上线、是否在群/沙箱内）"
            elif exc.status == 429:
                hint = "（发送太频繁，被动回复配额或频率限制）"
            LOG.error("发送失败 %s%s", exc, hint)
            return False
        except Exception as exc:  # noqa: BLE001
            LOG.error("发送异常：%s", exc)
            return False


class OrderedSet:
    """有上限的 FIFO 去重集合。"""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self._set: set = set()
        self._order: List[str] = []

    def add(self, item: str) -> bool:
        """返回 True 表示新元素。"""
        if item in self._set:
            return False
        self._set.add(item)
        self._order.append(item)
        if len(self._order) > self.limit:
            self._set.discard(self._order.pop(0))
        return True


# --------------------------------------------------------------------------
# WebSocket 网关
# --------------------------------------------------------------------------


class Gateway:
    def __init__(self, cfg: Config, bot: Bot, session: aiohttp.ClientSession) -> None:
        self.cfg = cfg
        self.bot = bot
        self.session = session
        self.seq: Optional[int] = None
        self.session_id: Optional[str] = None
        self._hb_task: Optional[asyncio.Task] = None
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._last_frame: float = time.time()
        # 平台没开通的场景位会让鉴权直接被拒（op 9），这里准备一条降级链
        self._intents_candidates = self._build_intent_candidates()
        self._intents = self._intents_candidates[0]

    def _build_intent_candidates(self) -> List[int]:
        base = self.cfg.intents()
        cands = [base]
        group_only = INTENT_GROUP_AND_C2C | INTENT_INTERACTION
        guild_bits = INTENT_GUILDS | INTENT_GUILD_MESSAGES | INTENT_DIRECT_MESSAGE
        if base & guild_bits:
            cands.append(base & ~guild_bits)          # 去掉频道相关位
        if group_only not in cands:
            cands.append(group_only)                  # 只保留群/私聊
        cands.append(INTENT_GROUP_AND_C2C)            # 再退一步：不要互动回调
        seen: List[int] = []
        for c in cands:
            if c and c not in seen:
                seen.append(c)
        return seen

    def _downgrade_intents(self) -> bool:
        try:
            idx = self._intents_candidates.index(self._intents)
        except ValueError:
            idx = -1
        if idx + 1 < len(self._intents_candidates):
            self._intents = self._intents_candidates[idx + 1]
            LOG.warning("事件订阅位被平台拒绝，降级为 %s 重试", self._intents)
            return True
        return False

    async def run_forever(self) -> None:
        backoff = 3.0
        while True:
            try:
                await self._connect_once()
                backoff = 3.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                LOG.warning("网关连接中断：%s，%.0f 秒后重连", exc, backoff)
            finally:
                await self._stop_heartbeat()
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 60.0)

    async def _stop_heartbeat(self) -> None:
        if self._hb_task and not self._hb_task.done():
            self._hb_task.cancel()
            try:
                await self._hb_task
            except (asyncio.CancelledError, Exception):
                pass
        self._hb_task = None

    async def _watchdog(self, ws, silent_after: float = 120.0) -> None:
        """QQ 网关偶尔会半死：TCP 还连着，但不再推任何帧。超时就主动断开重连。"""
        step = max(1.0, min(15.0, silent_after / 4))
        while not ws.closed:
            await asyncio.sleep(step)
            idle = time.time() - self._last_frame
            if idle > silent_after:
                LOG.warning("网关静默 %.0f 秒，主动重连", idle)
                await ws.close()
                return

    async def _connect_once(self) -> None:
        url = await self.bot.api.gateway_url()
        token = await self.bot.api.token()
        LOG.info("连接网关 %s", url)
        ws = await self.session.ws_connect(
            url,
            headers={"Authorization": f"QQBot {token}"},
            receive_timeout=None,   # 心跳由我们自己发，别让底层超时断开
            autoping=True,
            max_msg_size=0,
        )
        self._ws = ws
        self._last_frame = time.time()
        guard = asyncio.create_task(self._watchdog(ws))
        try:
            await self._pump(ws)
        finally:
            guard.cancel()

    async def _pump(self, ws) -> None:
        async for frame in ws:
            self._last_frame = time.time()
            if frame.type == aiohttp.WSMsgType.TEXT:
                await self._on_payload(json.loads(frame.data))
            elif frame.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                break
        await ws.close()
        self._ws = None

    async def _on_payload(self, payload: dict) -> None:
        op = payload.get("op")
        if payload.get("s") is not None:
            self.seq = payload["s"]

        if op == 10:  # HELLO
            interval = (payload.get("d") or {}).get("heartbeat_interval", 30000)
            self._start_heartbeat(max(5.0, interval / 1000.0))
            await self._identify()
        elif op == 0:  # DISPATCH
            t = payload.get("t")
            d = payload.get("d") or {}
            if t == "READY":
                self.session_id = d.get("session_id")
                LOG.info("已就绪：机器人 %s", (d.get("user") or {}).get("username", ""))
                c = self.bot.cfg
                LOG.info("群全量模式：%s（概率 %.0f%%，冷却 %ss，日上限 %s）",
                         "开" if c.group_full_mode else "关",
                         c.group_chance * 100, c.group_cooldown, c.group_daily_cap)
            else:
                LOG.debug("事件 t=%s", t)
                asyncio.create_task(self.bot.on_dispatch(t or "", d))
        elif op == 11:
            LOG.debug("心跳 ACK")
        elif op == 7:  # RECONNECT
            LOG.info("服务端要求重连")
            if self._ws:
                await self._ws.close()
        elif op == 9:  # INVALID SESSION
            if self._downgrade_intents():
                self.session_id = None
                self.seq = None
                if self._ws:
                    await self._ws.close()
                return
            LOG.warning("会话失效或鉴权被拒，%.0f 秒后重连", 8)
            self.session_id = None
            self.seq = None
            if self._ws:
                await self._ws.close()
            await asyncio.sleep(8)

    async def _identify(self) -> None:
        token = await self.bot.api.token()
        if self.session_id:
            payload = {"op": 6, "d": {"token": f"QQBot {token}", "session_id": self.session_id, "seq": self.seq}}
            LOG.info("恢复会话 %s", self.session_id[:8])
        else:
            payload = {
                "op": 2,
                "d": {
                    "token": f"QQBot {token}",
                    "intents": self._intents,
                    "shard": [0, 1],
                    "properties": {"$os": "linux", "$browser": "qq-ai-bot", "$device": "qq-ai-bot"},
                },
            }
            LOG.info("发送鉴权，intents=%s", self._intents)
        assert self._ws is not None
        await self._ws.send_json(payload)

    def _start_heartbeat(self, interval: float) -> None:
        async def beat() -> None:
            while True:
                await asyncio.sleep(interval)
                if self._ws and not self._ws.closed:
                    try:
                        await self._ws.send_json({"op": 1, "d": self.seq})
                    except Exception:  # noqa: BLE001
                        return
                else:
                    return

        if self._hb_task and not self._hb_task.done():
            self._hb_task.cancel()
        self._hb_task = asyncio.create_task(beat())


# --------------------------------------------------------------------------
# 健康检查 & 入口
# --------------------------------------------------------------------------


async def start_health(cfg: Config, bot: Bot) -> Optional[web.AppRunner]:
    if cfg.health_port <= 0:
        return None

    async def index(_req: web.Request) -> web.Response:
        return web.json_response({"ok": True, "bot": cfg.bot_name, "model": cfg.llm_model, "ts": int(time.time())})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/health", index)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", cfg.health_port)
    await site.start()
    LOG.info("健康检查：http://127.0.0.1:%s/health", cfg.health_port)
    return runner


async def check(cfg: Config) -> int:
    problems = cfg.validate()
    if problems:
        for p in problems:
            print(f"  ✗ {p}")
        return 1
    print(f"  ✓ AppID {cfg.app_id[:6]}…  模型 {cfg.llm_model} @ {cfg.llm_base}")
    async with aiohttp.ClientSession() as session:
        api = QQClient(cfg, session)
        try:
            token = await api.token()
            print(f"  ✓ AccessToken 获取成功（{token[:8]}…）")
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ AccessToken 失败：{exc}")
            return 1
        try:
            url = await api.gateway_url()
            print(f"  ✓ 网关地址 {url}")
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ 获取网关失败：{exc}")
            return 1
        llm = LLM(cfg, session)
        try:
            t0 = time.time()
            text = await llm.chat([{"role": "user", "content": "只回复两个字：在的"}])
            print(f"  ✓ 模型连通（{time.time() - t0:.1f}s）：{text[:40]}")
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ 模型调用失败：{exc}")
            return 1
    print("全部检查通过，可以 python3 bot.py 上线。")
    return 0


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )


async def main() -> int:
    parser = argparse.ArgumentParser(description="QQ 机器人 + AI")
    parser.add_argument("--check", action="store_true", help="只检查配置与连通性")
    parser.add_argument("--env", default=str(BASE_DIR / ".env"), help="配置文件路径")
    args = parser.parse_args()

    load_env_file(Path(args.env))
    cfg = Config()
    setup_logging(cfg.log_level)

    if args.check:
        return await check(cfg)

    problems = cfg.validate()
    if problems:
        for p in problems:
            print(f"缺少配置：{p}", file=sys.stderr)
        print(f"请编辑 {args.env}（模板见 .env.example）后重试。", file=sys.stderr)
        return 1

    async with aiohttp.ClientSession() as session:
        bot = Bot(cfg, session)
        gateway = Gateway(cfg, bot, session)
        runner = await start_health(cfg, bot)
        try:
            await bot.api.token()
            LOG.info("启动：%s（模型 %s）", cfg.bot_name, cfg.llm_model)
            await gateway.run_forever()
        finally:
            if runner:
                await runner.cleanup()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("已停止。")
