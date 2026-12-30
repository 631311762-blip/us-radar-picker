#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""确保统一行情库为最新，再放模型运行。

2026-12-16 用户定：
  · 四大模型的运行与回溯只读统一行情库，联网取数只允许发生在前置层；
  · 行情库不新时，优先把行情库更新到最新（跑前置层），而不是拿旧行情出榜；
  · 交易日更新后仍不新 → 直接失败退出，绝不静默降级。

用法（兜底工作流在运行模型前调用）：
    python3 common/ensure_market_fresh.py
"""
import json
import os
import subprocess
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "common"))
import common_lib as cm          # noqa: E402


def _store_last():
    try:
        return (cm.MARKET_STORE.coverage() or {}).get("last_date") or ""
    except Exception:
        return ""


def _meta():
    try:
        with open(os.path.join(cm.STATE_DIR, "meta.json"), encoding="utf-8") as fh:
            return json.load(fh) or {}
    except (OSError, ValueError):
        return {}


def _volume_gate():
    """成交量量纲前置门禁（2026-12-31 用户定：先检查，没问题才能筛选样本）。"""
    try:
        import volume_gate as vg
        r = vg.check_store(days=10)
        if not r["ok"]:
            print("[fresh] 错误：成交量量纲门禁未通过（%s），禁止筛选样本/运行模型"
                  % r["problems"][:3], flush=True)
            return False
        print("[fresh] 成交量量纲门禁通过（最近%d日，单位统一「手」）"
              % r["checked_days"], flush=True)
        return True
    except Exception as e:
        print("[fresh] 错误：成交量量纲门禁异常 %s，禁止筛选样本" % e, flush=True)
        return False


def main():
    today = datetime.now(cm.BJT).strftime("%Y-%m-%d")
    last = _store_last()
    print("[fresh] 行情库末日=%s 今日=%s" % (last or "-", today), flush=True)
    if last == today:
        print("[fresh] 行情库已是当日，模型直接离线运行", flush=True)
        return 0 if _volume_gate() else 1

    print("[fresh] 行情库不新 → 先跑前置层更新（唯一取数点）", flush=True)
    subprocess.call([sys.executable,
                     os.path.join(BASE, "common", "prefilter.py")])
    last = _store_last()
    if last == today:
        print("[fresh] 更新完成，行情库末日=%s" % last, flush=True)
        return 0 if _volume_gate() else 1

    if bool(_meta().get("trading_day")):
        print("[fresh] 错误：交易日行情库仍停在 %s（≠%s），停止运行模型，"
              "避免用旧行情出榜" % (last or "-", today), flush=True)
        return 1

    print("[fresh] 非交易日，按最近交易日 %s 离线运行" % (last or "-"), flush=True)
    return 0 if _volume_gate() else 1


if __name__ == "__main__":
    sys.exit(main())
