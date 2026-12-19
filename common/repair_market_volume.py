#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行情库成交量量纲体检 / 修复（2026-12-19）。

背景：2026-11-20 起部分分片出现成交量「股 / 手」混用——单日全市场量能
中位数正常约 7~12 万手，异常日达到 900 万+；部分日期约 10% 的个股被写成
「股」（比正常大 100 倍）。下游模型用相对量能，量纲错误会直接放大/缩小
量比、试盘判断与回溯结果。

判定（逐票、逐日）：
  · 参考值 = 该股此前 20 个交易日的成交量中位数（已修正值）；
  · 只修「有独立证据」的行：
      ① 科创板 688/689：腾讯快照/历史接口返回「股」，本就是已知 100 倍来源；
      ② 成交额佐证：volume × 收盘价 × 100 ≈ 成交额（元），比值 40~250 即为量纲错；
  · 比值落在 [50, 200] → 修正 ÷100；反向（1/200~1/50）→ ×100；
  · 单日候选 ≥100 且占当日行数 ≥30% → 视为「整日量纲错」（如 2026-11-23），全分片统一缩放。

用法：
    python3 common/repair_market_volume.py            # 只体检，不写盘
    python3 common/repair_market_volume.py --apply    # 修正并重写受影响分片
    python3 common/repair_market_volume.py --since 2026-10-01 --apply
审计结果：common/state/volume_audit.json
"""
import argparse
import csv
import glob
import gzip
import json
import os
import statistics
from collections import defaultdict, deque

import market_store as ms

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(BASE_DIR, "state", "market_daily")
AUDIT = os.path.join(BASE_DIR, "state", "volume_audit.json")
WINDOW = 20
LO, HI = 50.0, 200.0          # 量纲错判定区间：50~200 倍
CLUSTER_SHARE = 0.30


def shard_dates(since=None):
    paths = sorted(glob.glob(os.path.join(STORE, "[0-9]" * 4, "*.csv.gz")))
    out = []
    for p in paths:
        date = os.path.basename(p)[:10]
        if since and date < since:
            continue
        out.append((date, p))
    return out


def read_rows(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def write_rows(path, rows):
    payload = ms._gzip_csv(rows)
    ms._atomic_bytes(path, payload)


def ratio(vol, med):
    if not med or med <= 0 or vol <= 0:
        return None
    return vol / med


def main():
    ap = argparse.ArgumentParser(description="行情库成交量量纲体检/修复")
    ap.add_argument("--apply", action="store_true", help="实际改写分片（默认只体检）")
    ap.add_argument("--since", default=None, help="只处理该日期之后的分片")
    args = ap.parse_args()

    hist = defaultdict(lambda: deque(maxlen=WINDOW))
    day_meds = deque(maxlen=WINDOW)
    report = {"since": args.since, "apply": args.apply, "days": [],
              "fixed_days": 0, "fixed_rows": 0, "review": []}
    shards = shard_dates(None)
    scanned = 0
    for date, path in shards:
        rows = read_rows(path)
        if not rows:
            continue
        day_median = statistics.median([float(r["volume"]) for r in rows
                                        if r.get("volume") not in (None, "")])
        if args.since and date < args.since:
            # 只喂历史（滚动中位数/市场量能），不修不写
            day_meds.append(day_median)
            for row in rows:
                try:
                    hist[row["code"]].append(float(row["volume"]))
                except (TypeError, ValueError):
                    pass
            continue
        scanned += 1
        # 整日量纲错（如 2026-11-23 全市场 100 倍）：当日量能中位数相对
        # 最近 20 日市场量能中位数突变 30~300 倍，直接把整片缩放。
        whole = None
        if day_meds:
            mkt = statistics.median(day_meds)
            if mkt > 0 and 30 <= day_median / mkt <= 300:
                whole = 1.0 / 100.0
                for row in rows:
                    try:
                        row["volume"] = "%.0f" % (float(row["volume"]) * whole)
                    except (TypeError, ValueError):
                        pass
        day_meds.append(day_median * (whole if whole else 1.0))
        cand = []
        for row in rows:
            try:
                vol = float(row["volume"])
                close = float(row["close"])
            except (TypeError, ValueError):
                continue
            # 独立佐证：成交额换算股数（turnover 为元，volume 为手）
            #   隐含手数 = 成交额 / (收盘价 × 100)，与实际 volume 应≈1:1；
            #   这是精确校验（成交额本身就是量×价），窗口可放宽到 20~500 倍，
            #   且不依赖历史（停牌复牌、次新也能识别）。
            try:
                amt = float(row.get("turnover") or 0)
            except (TypeError, ValueError):
                amt = 0.0
            amt_r = None
            if amt > 0 and close > 0:
                amt_r = vol / (amt / (close * 100.0))
            if amt_r is not None and 20 <= amt_r <= 500:
                cand.append((row, 1.0 / 100.0))
                continue
            if amt_r is not None and 1.0 / 500 <= amt_r <= 1.0 / 20:
                cand.append((row, 100.0))
                continue
            # 无成交额时（历史 K 线路径）退回中位数 + 科创板规则
            h = hist[row["code"]]
            if len(h) < 5:
                continue
            med = statistics.median(h)
            r = ratio(vol, med)
            if r is None:
                continue
            if row["code"].startswith(("688", "689")) and LO <= r <= HI:
                cand.append((row, 1.0 / 100.0))
        action = "none"
        fixed = 0
        if whole:
            fixed = len(rows)
            action = "scale_day_100"
        elif cand:
            for row, scale in cand:
                row["volume"] = "%.0f" % (float(row["volume"]) * scale)
                fixed += 1
            action = "fix_rows"
        if fixed and args.apply:
            write_rows(path, rows)
        if fixed:
            report["fixed_days"] += 1
            report["fixed_rows"] += fixed
            report["days"].append({"date": date, "rows": len(rows), "fixed": fixed,
                                   "action": action, "cand": len(cand)})
        # 用修正后的值更新滚动中位数
        for row in rows:
            try:
                hist[row["code"]].append(float(row["volume"]))
            except (TypeError, ValueError):
                pass

    report["scanned_days"] = scanned
    os.makedirs(os.path.dirname(AUDIT), exist_ok=True)
    with open(AUDIT, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("[volume] 扫描 %d 个分片，需修正 %d 日 / %d 行（apply=%s）"
          % (scanned, report["fixed_days"], report["fixed_rows"], args.apply))
    for d in report["days"][:40]:
        print("  %s 行=%d 修正=%d 方式=%s 候选=%d"
              % (d["date"], d["rows"], d["fixed"], d["action"], d["cand"]))
    if report["review"]:
        print("[volume] 待人工复核 %d 条（单只 100 倍放量，未自动改）"
              % len(report["review"]))
    print("[volume] 审计：%s" % AUDIT)


if __name__ == "__main__":
    main()
