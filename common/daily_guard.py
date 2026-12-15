#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日落盘自检（2026-12-15 用户要求）。

收盘后确认两件事，缺任一项即告警并让流水线变红（由 failure-notify 聚合成一条微信）：

  ① 行情库已落到当日
       common/state/market_daily 最新分片日期 == 北京今日
  ② 四大模型当天都有最新落盘（用「当日必写」的文件做证，避免 0 信号被误判成没跑）
       怡达 yida          common/state/recommendations/yida/<今日>.json
       莲花 lotus         common/state/recommendations/lotus/<今日>.json
       破位 powei         powei/state/summary.json 的 date == 今日
       奥雅 zhushanglang  stock-v3/今日推荐.json 的 base_date == 今日

未到 15:45（北京）或非交易日直接跳过 —— 15:30 莲花、15:40 主流水线都跑完之后才自检，
不会把「还没到点」误报成「没落盘」。

用法：
    python3 common/daily_guard.py                 # 流水线内调用
    python3 common/daily_guard.py --today 2026-12-15
    python3 common/daily_guard.py --no-push --force
"""
import os
import sys
import json
import argparse
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for _p in (REPO, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import common_lib as cm

RECO_DIR = os.path.join(cm.STATE_DIR, "recommendations")
POWEI_SUMMARY = os.path.join(REPO, "powei", "state", "summary.json")
OYA_SNAPSHOT = os.path.join(REPO, "stock-v3", "今日推荐.json")
GUARD_AFTER = (15, 45)          # 自检起点：确保各模型当天的收盘后运行都已完成


def _json_field(path, key):
    """读 JSON 顶层字段；缺失或损坏返回 None。"""
    try:
        with open(path, encoding="utf-8") as fh:
            return (json.load(fh) or {}).get(key)
    except (OSError, ValueError):
        return None


def check(today):
    """返回问题列表（空列表=当天全部正常）。"""
    problems = []

    # ① 行情库：最新分片必须是今天（收盘后那趟会把当日真实收盘写进来）
    last = (cm.MARKET_STORE.coverage() or {}).get("last_date")
    if last != today:
        problems.append("行情库未落到当日（最新分片 %s，应为 %s）" % (last, today))

    # ② 四模型当天落盘
    for label, model in (("怡达 yida", "yida"), ("莲花 lotus", "lotus")):
        f = os.path.join(RECO_DIR, model, "%s.json" % today)
        if not os.path.exists(f):
            problems.append("%s 当日台账缺失（%s）" % (label, os.path.relpath(f, REPO)))
    if _json_field(POWEI_SUMMARY, "date") != today:
        problems.append("破位 powei 当日状态缺失/过期（summary.date=%s）"
                        % _json_field(POWEI_SUMMARY, "date"))
    if _json_field(OYA_SNAPSHOT, "base_date") != today:
        problems.append("奥雅 zhushanglang 当日快照缺失/过期（base_date=%s）"
                        % _json_field(OYA_SNAPSHOT, "base_date"))
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", help="覆盖北京今日（回放用）")
    ap.add_argument("--no-push", action="store_true", help="只打印，不发微信")
    ap.add_argument("--force", action="store_true", help="跳过时间/交易日判断")
    args = ap.parse_args()

    now = datetime.now(cm.BJT)
    today = args.today or now.strftime("%Y-%m-%d")
    if not args.force:
        if (now.hour, now.minute) < GUARD_AFTER:
            print("[guard] 未到 %02d:%02d（北京），跳过每日落盘自检"
                  % GUARD_AFTER, flush=True)
            return 0
        is_td, qd, _ = cm.check_trading_day(verbose=False)
        if qd is None:
            print("[guard][ALERT] 行情源不可用：拿不到任何最新交易日，无法确认今日行情。",
                  flush=True)
            return 1
        if not is_td:
            print("[guard] 非交易日/行情未更新（最新交易日 %s，今日 %s），跳过自检"
                  % (qd, today), flush=True)
            return 0

    problems = check(today)
    lines = ["### 每日落盘自检 %s" % today,
             "- 行情库最新分片：%s" % ((cm.MARKET_STORE.coverage() or {}).get("last_date")),
             "- 四模型台账：%s" % ("全部到位" if not problems else "有缺口")]
    if problems:
        lines += ["", "#### 缺口明细"] + ["- %s" % p for p in problems]
    print("\n".join(lines), flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    if problems and not args.no_push:
        try:
            import notify
            notify.send_alert("每日落盘自检未通过（%s）" % today,
                              "\n".join(problems))
        except Exception as e:
            print("[guard] 告警发送失败（不影响判定）：%s" % e, flush=True)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
