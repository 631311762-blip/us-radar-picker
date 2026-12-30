#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成交量量纲前置门禁（2026-12-31 用户定：先检查，没问题才能筛选样本）。

背景：2026-12-19 起统一行情库标准单位为「手」，前置层已有入库守卫
market_store._guard_volumes，但它只做"入库存档"这一条路径；回溯缓存、
外部下载分片、单只 K 线仍可能混入「股」（100 倍）或反向量纲，过去靠
事后人工发现，导致 12 月下旬回扫误判为"行情单位变了"。

本模块把所有样本筛选入口挡在前面：
  · check_bars(bars)       —— 单只股票 K 线序列体检（可自动换算到「手」）
  · check_dataset(by_code) —— 全市场/回溯缓存体检
  · check_store(...)       —— 统一行情库分片体检，失败返回 False 阻断流水线

判定金标准（不依赖人工假设）：
  implied_lots = turnover / (close * 100)          # 成交额反推手数
  r = volume / implied_lots
  r≈1（0.5~2.0）      → 单位正确（手）
  r∈[20, 500]         → 写成「股」，÷100
  r∈[0.002, 0.05]     → 缩小了 100 倍，×100
  其余               → 可疑，不自动修，直接判失败（禁止筛选样本）

无成交额时（历史 K 线）退回相邻日连续性检查：同票相邻交易日量能比值
落在 50~200 或 1/200~1/50 → 量纲断层，标记待核，不静默放行。
"""
import csv
import glob
import gzip
import json
import os
import statistics
import sys
from collections import defaultdict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(BASE_DIR, "state", "market_daily")
AUDIT = os.path.join(BASE_DIR, "state", "volume_gate.json")

STANDARD_UNIT = "手"
OK_LO, OK_HI = 0.5, 2.0          # 成交额反推手数 vs volume 的正常区间
BIG_LO, BIG_HI = 20.0, 500.0     # 写成「股」→ ÷100
SMALL_LO, SMALL_HI = 0.002, 0.05 # 缩小 100 倍 → ×100
GAP_LO, GAP_HI = 50.0, 200.0     # 无成交额时相邻日量纲断层区间
# 全市场每日 volume 中位数的合理区间（手）；异常大/小说明整日量纲错
DAY_MED_LO, DAY_MED_HI = 2000.0, 2_000_000.0


def _f(v):
    try:
        x = float(v)
        return x if x > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def implied_lots(bar):
    """用成交额反推标准手数；缺成交额返回 0。"""
    amt = _f(bar.get("turnover"))
    close = _f(bar.get("close"))
    return amt / (close * 100.0) if amt > 0 and close > 0 else 0.0


def classify(bar):
    """返回 (状态码, 缩放系数)。状态码：ok / div100 / mul100 / suspect / no_amount。"""
    vol = _f(bar.get("volume"))
    imp = implied_lots(bar)
    if vol <= 0:
        return "suspect", 1.0
    if imp <= 0:
        return "no_amount", 1.0
    r = vol / imp
    if OK_LO <= r <= OK_HI:
        return "ok", 1.0
    if BIG_LO <= r <= BIG_HI:
        return "div100", 0.01
    if SMALL_LO <= r <= SMALL_HI:
        return "mul100", 100.0
    return "suspect", 1.0


def check_bars(bars, label="", auto_fix=False):
    """体检一只股票（或回溯拼接后）的 K 线；auto_fix=True 时换算为「手」。

    返回 dict：ok / unit / checked / ok_rows / fixed_rows / suspect_rows /
    problems / bars（换算后的 K 线副本，仅 auto_fix=True 时给出）。
    ok=False 时调用方必须拒绝筛选样本。
    """
    out = {"label": label, "unit": STANDARD_UNIT, "checked": len(bars or []),
           "ok_rows": 0, "fixed_rows": 0, "suspect_rows": 0, "problems": [],
           "ok": True, "bars": None}
    if not bars:
        out["ok"] = False
        out["problems"].append("空K线")
        return out

    fixed = [dict(b) for b in bars]
    amt_rows = 0
    by_date = {}
    for i, bar in enumerate(fixed):
        st, scale = classify(bar)
        if st == "no_amount":
            continue
        amt_rows += 1
        d = str(bar.get("date") or i)
        if st == "ok":
            out["ok_rows"] += 1
            continue
        if st in ("div100", "mul100"):
            out["fixed_rows"] += 1
            by_date[d] = st
            if auto_fix:
                bar["volume"] = float(bar["volume"]) * scale
            continue
        out["suspect_rows"] += 1
        if len(out["problems"]) < 6:
            imp = implied_lots(bar)
            r = _f(bar.get("volume")) / imp if imp > 0 else -1.0
            out["problems"].append("成交额佐证异常 %s %s ratio=%.3f" % (d, label, r))

    # 无成交额的行：相邻日连续性检查（量纲断层）
    if amt_rows == 0:
        prev = None
        for i, bar in enumerate(fixed):
            vol = _f(bar.get("volume"))
            d = str(bar.get("date") or i)
            if prev and vol > 0 and prev[1] > 0:
                r = vol / prev[1]
                if GAP_LO <= r <= GAP_HI or (1 / GAP_HI) <= r <= (1 / GAP_LO):
                    out["suspect_rows"] += 1
                    if len(out["problems"]) < 6:
                        out["problems"].append(
                            "相邻日量纲断层 %s %s ratio=%.4f" % (d, label, r))
            if vol > 0:
                prev = (d, vol)

    out["ok"] = (out["suspect_rows"] == 0 and
                 (auto_fix or out["fixed_rows"] == 0))
    if out["fixed_rows"] and not auto_fix:
        out["problems"].append("发现 %d 行量纲错（需 auto_fix 换算后放行）" % out["fixed_rows"])
    if auto_fix:
        out["bars"] = fixed
    return out


def check_dataset(by_code, label="dataset", auto_fix=False, audit_path=None):
    """体检一份全市场/回溯缓存 {code: DataFrame 或 bars}。

    DataFrame 需含 date/close/volume 列，可选 turnover。
    除逐票成交量核对外，还检查全市场每日 volume 中位数是否有整日断层。
    """
    report = {"label": label, "unit": STANDARD_UNIT,
              "codes": len(by_code), "ok": True,
              "bad_codes": [], "fixed_rows": 0, "suspect_rows": 0,
              "day_meds": {}, "problems": [],
              "fixed_data": {} if auto_fix else None}
    day_vol = defaultdict(list)
    for code, ds in by_code.items():
        if hasattr(ds, "to_dict"):
            bars = ds.to_dict("records")
        else:
            bars = list(ds)
        res = check_bars(bars, label=code, auto_fix=auto_fix)
        report["fixed_rows"] += res["fixed_rows"]
        report["suspect_rows"] += res["suspect_rows"]
        if not res["ok"]:
            report["bad_codes"].append({"code": code, "problems": res["problems"]})
            if len(report["problems"]) < 10:
                report["problems"].extend(res["problems"][:2])
        if auto_fix and res["bars"] is not None:
            report["fixed_data"][code] = res["bars"]
        rows = res["bars"] if auto_fix else bars
        for b in rows:
            v = _f(b.get("volume"))
            if v > 0:
                day_vol[str(b.get("date"))[:10]].append(v)

    prev_med = None
    for d in sorted(day_vol):
        arr = day_vol[d]
        if len(arr) < 50:
            continue
        med = statistics.median(arr)
        report["day_meds"][d] = round(med, 1)
        if not DAY_MED_LO <= med <= DAY_MED_HI:
            report["ok"] = False
            report["problems"].append("全市场量能中位数异常 %s = %.1f（手）" % (d, med))
        if prev_med and prev_med > 0:
            r = med / prev_med
            if GAP_LO <= r <= GAP_HI or (1 / GAP_HI) <= r <= (1 / GAP_LO):
                report["ok"] = False
                report["problems"].append(
                    "全市场量能断层 %s：%.1f → %.1f（%.3f 倍）" % (d, prev_med, med, r))
        prev_med = med
    if report["bad_codes"]:
        report["ok"] = False
    if audit_path:
        os.makedirs(os.path.dirname(audit_path) or ".", exist_ok=True)
        with open(audit_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    return report


def _read_shard(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _write_shard(path, rows):
    import market_store as ms
    ms._atomic_bytes(path, ms._gzip_csv(rows))


def check_store(days=10, apply=False, store=STORE, audit_path=AUDIT):
    """统一行情库分片体检；发现量纲错时 apply=True 自动换算，否则阻断。

    days=None 表示全库扫描；默认最近 10 个交易日，兼顾速度与当日门禁。
    返回 dict：ok / checked_days / fixed_days / bad_days / problems。
    """
    paths = sorted(glob.glob(os.path.join(store, "[0-9]" * 4, "*.csv.gz")))
    if days is not None:
        paths = paths[-days:]
    report = {"unit": STANDARD_UNIT, "mode": "all" if days is None else "last_%d_days" % days,
              "apply": apply, "checked_days": len(paths), "fixed_days": 0,
              "fixed_rows": 0, "bad_days": [], "problems": [], "ok": True}
    prev_med = None
    for path in paths:
        date = os.path.basename(path)[:10]
        rows = _read_shard(path)
        if not rows:
            report["bad_days"].append(date)
            report["problems"].append("%s 空分片" % date)
            continue
        vols = [v for v in (_f(r.get("volume")) for r in rows) if v > 0]
        med = statistics.median(vols) if vols else 0.0
        amt_ratios = []
        for r in rows:
            st, _ = classify(r)
            imp = implied_lots(r)
            vol = _f(r.get("volume"))
            if imp > 0 and vol > 0:
                amt_ratios.append(vol / imp)
        rr = statistics.median(amt_ratios) if amt_ratios else None
        # 金标准：成交额反推手数
        scale = 1.0
        action = ""
        if rr is not None:
            if OK_LO <= rr <= OK_HI:
                pass
            elif BIG_LO <= rr <= BIG_HI:
                scale, action = 0.01, "div100"
            elif SMALL_LO <= rr <= SMALL_HI:
                scale, action = 100.0, "mul100"
            else:
                report["bad_days"].append(date)
                report["problems"].append("%s 成交额佐证比值异常 %.3f" % (date, rr))
                continue
        elif prev_med and med > 0:
            ratio = med / prev_med
            if GAP_LO <= ratio <= GAP_HI:
                scale, action = 0.01, "div100"
            elif (1 / GAP_HI) <= ratio <= (1 / GAP_LO):
                scale, action = 100.0, "mul100"
        if not DAY_MED_LO <= med * scale <= DAY_MED_HI:
            report["bad_days"].append(date)
            report["problems"].append("%s 换算后全市场量能中位数 %.1f 越界" % (date, med * scale))
            continue
        if action:
            report["fixed_days"] += 1
            report["fixed_rows"] += len(rows)
            if apply:
                for r in rows:
                    v = _f(r.get("volume"))
                    if v > 0:
                        r["volume"] = "%.0f" % (v * scale)
                _write_shard(path, rows)
            else:
                report["bad_days"].append(date)
                report["problems"].append("%s 需 %s（%d 行）" % (date, action, len(rows)))
        med *= scale
        prev_med = med
    report["ok"] = not report["bad_days"]
    if audit_path:
        os.makedirs(os.path.dirname(audit_path) or ".", exist_ok=True)
        with open(audit_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    return report


def main():
    import argparse
    ap = argparse.ArgumentParser(description="成交量量纲前置门禁")
    ap.add_argument("--apply", action="store_true", help="把检出的量纲错自动换算为「手」")
    ap.add_argument("--all", action="store_true", help="扫描全库（默认最近10个交易日）")
    ap.add_argument("--days", type=int, default=10)
    args = ap.parse_args()
    r = check_store(days=None if args.all else args.days, apply=args.apply)
    print("[volume_gate] 体检 %d 日，修正 %d 日/%d 行，异常 %d 日，通过=%s"
          % (r["checked_days"], r["fixed_days"], r["fixed_rows"],
             len(r["bad_days"]), r["ok"]), flush=True)
    for p in r["problems"][:20]:
        print("  !", p, flush=True)
    if not r["ok"]:
        print("[volume_gate] 门禁未通过：禁止筛选样本 / 运行模型", flush=True)
        return 1
    print("[volume_gate] 门禁通过：成交量单位统一为「手」，允许筛选样本", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
