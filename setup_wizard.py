#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交互式配置向导：把三项关键信息写进 .env。

支持三种填法：
  1. 逐项回答
  2. 一次性粘贴：AppID Secret Key（空格/逗号/换行分隔，顺序随意）
  3. 带标签粘贴：appid=1020xxxx secret=xxxx key=sk-xxxx model=deepseek-chat
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ENV = BASE / ".env"
EXAMPLE = BASE / ".env.example"

PROVIDERS = {
    "1": ("deepseek", "https://api.deepseek.com/v1", "deepseek-chat", "platform.deepseek.com"),
    "2": ("moonshot", "https://api.moonshot.cn/v1", "moonshot-v1-8k", "platform.moonshot.cn"),
    "3": ("siliconflow", "https://api.siliconflow.cn/v1", "Qwen/Qwen2.5-7B-Instruct", "cloud.siliconflow.cn"),
    "4": ("openai", "https://api.openai.com/v1", "gpt-4o-mini", "platform.openai.com"),
    "5": ("custom", "", "", "你的中转 / 自建服务"),
}

LABELS = {
    "appid": "QQ_APP_ID", "app_id": "QQ_APP_ID",
    "secret": "QQ_CLIENT_SECRET", "appsecret": "QQ_CLIENT_SECRET",
    "app_secret": "QQ_CLIENT_SECRET", "clientsecret": "QQ_CLIENT_SECRET",
    "key": "LLM_API_KEY", "apikey": "LLM_API_KEY", "api_key": "LLM_API_KEY",
    "token": "LLM_API_KEY",
    "model": "LLM_MODEL", "base": "LLM_BASE_URL", "url": "LLM_BASE_URL",
    "prompt": "SYSTEM_PROMPT", "name": "BOT_NAME",
}


def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        sys.exit(1)


def read_env() -> dict:
    data: dict[str, str] = {}
    if ENV.is_file():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                data[k.strip()] = v.strip()
    return data


def write_env(values: dict) -> None:
    template = EXAMPLE.read_text(encoding="utf-8") if EXAMPLE.is_file() else ""
    lines: list[str] = []
    known: set[str] = set()
    for line in template.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            known.add(key)
            lines.append(f"{key}={values.get(key, '')}")
        else:
            lines.append(line)
    for key, val in values.items():
        if key not in known and val:
            lines.append(f"{key}={val}")
    ENV.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    ENV.chmod(0o600)


def parse_bulk(text: str) -> dict:
    """从一段粘贴文本里抠出 appid / secret / key。"""
    found: dict[str, str] = {}
    for label, key in LABELS.items():
        m = re.search(rf"(?i)\b{label}\s*[:=：]\s*([^\s,;，；]+)", text)
        if m and key not in found:
            found[key] = m.group(1).strip().strip("\"'")
    if found:
        return found
    for tok in (t for t in re.split(r"[\s,;，；]+", text) if t):
        if tok.startswith("sk-"):
            found.setdefault("LLM_API_KEY", tok)
        elif tok.isdigit() and len(tok) >= 6:
            found.setdefault("QQ_APP_ID", tok)
        elif len(tok) >= 16:
            # 非 sk-、非纯数字的长串：第一个当 Secret，第二个当 API Key
            if "QQ_CLIENT_SECRET" not in found:
                found["QQ_CLIENT_SECRET"] = tok
            else:
                found.setdefault("LLM_API_KEY", tok)
    return found


def main() -> int:
    print("=== QQ 机器人 + AI 配置向导 ===")
    cur = read_env()
    if all(cur.get(k) for k in ("QQ_APP_ID", "QQ_CLIENT_SECRET", "LLM_API_KEY")):
        print(f"{ENV} 已配置好，跳过。要改就直接编辑它。")
        return 0

    print("三项信息可以一次粘进来（AppID、Secret、API Key，空格或换行隔开；直接回车则逐项问）")
    bulk = ask("> ")
    values = parse_bulk(bulk) if bulk else {}

    if "QQ_APP_ID" not in values:
        values["QQ_APP_ID"] = ask("QQ AppID：")
    if "QQ_CLIENT_SECRET" not in values:
        values["QQ_CLIENT_SECRET"] = ask("QQ AppSecret：")

    print("\n选一个模型服务：")
    for k, (name, _base, model, site) in PROVIDERS.items():
        print(f"  {k}) {name:<12} {model or '（自己填）':<28} {site}")
    choice = ask("序号（回车 = 1 deepseek）：") or "1"
    name, _base, model, _ = PROVIDERS.get(choice, PROVIDERS["1"])
    values["LLM_PROVIDER"] = name

    if name == "custom" and "LLM_BASE_URL" not in values:
        values["LLM_BASE_URL"] = ask("接口地址（到 /v1 为止）：")
    if "LLM_MODEL" not in values:
        default_model = model or "deepseek-chat"
        values["LLM_MODEL"] = ask(f"模型名（回车 = {default_model}）：") or default_model
    if "LLM_API_KEY" not in values:
        values["LLM_API_KEY"] = ask("API Key：")

    missing = [k for k in ("QQ_APP_ID", "QQ_CLIENT_SECRET", "LLM_API_KEY") if not values.get(k)]
    if missing:
        print("以下必填项为空：" + "、".join(missing))
        return 1

    merged = read_env()
    merged.update({k: v for k, v in values.items() if v})
    write_env(merged)
    print(f"\n已写入 {ENV}（权限 600）。下一步：./start.sh")
    return 0


if __name__ == "__main__":
    sys.exit(main())
