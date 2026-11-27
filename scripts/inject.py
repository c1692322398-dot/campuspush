#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 GitHub Secrets 里的推送通道注入 config.json（只在 Actions 里跑）。"""
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.abspath(os.path.join(HERE, "..", "config.json"))

ENV_MAP = {
    "wecom": "WECOM",
    "serverchan": "SERVERCHAN",
    "pushplus": "PUSHPLUS",
}

with open(CONFIG, "r", encoding="utf-8-sig") as f:
    cfg = json.load(f)

channels = cfg.setdefault("channels", {})
for name, env in ENV_MAP.items():
    val = os.environ.get(env, "").strip()
    if val:
        channels[name] = val

with open(CONFIG, "w", encoding="utf-8") as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)

print("通道状态：" + "，".join(
    "%s=%s" % (n, "已填" if channels.get(n) else "空") for n in ENV_MAP))
if not any(channels.get(n) for n in ENV_MAP):
    print("提醒：一个通道都没填，这次只会抓取、不会推送。去 Settings → Secrets 里加。")
