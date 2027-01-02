#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""山石观察版 V2.1 压力线统一口径对照回测（2025-01-01~2026-12-18，T+1开盘→T+3收盘）"""
import json
import os
import sys
import time
from multiprocessing import Pool

import numpy as np

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _d in ["", "common", "emei", "shanshi"]:
    sys.path.insert(0, os.path.join(REPO, _d))

import backtest_emei as bt        # noqa: E402
import backtest_spec_v3 as spec   # noqa: E402
import shanshi_obs_model as so    # noqa: E402
import level_lines as ll          # noqa: E402

START, END = "2025-01-01", "2026-12-18"
RECENT = None
CAL = None
HS_OPEN = None
HS_CLOSE = None
MODE = 0


def _anchor_unified(f, a, P):
    res = float(ll._pressure(f["h"], f["c"], a, 60))
    return res if res > 0 else None


def _work(item):
    code, name, bars = item
    try:
        sigs = so.scan_recent(bars, code, name, RECENT)
    except Exception:
        return []
    out = []
    for s in sigs:
        T = s.get("tip_date") or s.get("T")
        if T not in CAL:
            continue
        i = CAL.index(T)
        if i + 3 >= len(CAL):
            continue
        bd, sd = CAL[i + 1], CAL[i + 3]
        # 从 bars 找买卖价
        mp = {b["date"]: b for b in bars}
        if bd not in mp or sd not in mp or mp[bd]["open"] <= 0:
            continue
        ret = float(spec.net_return(float(mp[bd]["open"]), float(mp[sd]["close"]), spec.FEE))
        bench = ((HS_CLOSE[sd] / HS_OPEN[bd] - 1) * 100) if (bd in HS_OPEN and sd in HS_CLOSE) else None
        out.append({"code": code, "T": T, "ret": ret,
                    "excess": (ret - bench) if bench is not None else None})
    return out


def _stats(rows):
    r = [x["ret"] for x in rows if x["ret"] is not None]
    e = [x["excess"] for x in rows if x["excess"] is not None]
    if not r:
        return {}
    win = sum(1 for x in r if x > 0) / len(r) * 100
    exp = float(np.mean(r)); ex = float(np.mean(e)) if e else 0.0
    t = exp / (float(np.std(r, ddof=1)) / np.sqrt(len(r))) if len(r) > 1 and np.std(r, ddof=1) > 0 else 0.0
    return {"n": len(rows), "win": round(win, 2), "exp": round(exp, 3),
            "excess": round(ex, 3), "t": round(t, 3)}


def _run(items):
    with Pool(2) as p:
        packed = p.map(_work, items, chunksize=30)
    return [x for row in packed for x in row]


def main():
    global RECENT, CAL, HS_OPEN, HS_CLOSE
    t0 = time.time()
    df, codes = bt.load_data()
    HS_OPEN, HS_CLOSE, _ = bt.load_benchmark()
    CAL = sorted(df["date"].unique())
    RECENT = [d for d in CAL if START <= d <= END]
    items = [(c, codes.get(c, ""), bt._to_bars(g)) for c, g in df.groupby("code", sort=False)]
    base_rows = _run(items)
    so._anchor_res = _anchor_unified
    uni_rows = _run(items)
    out = {"baseline": _stats(base_rows), "unified": _stats(uni_rows),
           "spec": "V2.1 观察版 T+1开盘→T+3收盘 扣费0.16%，2025-01-01~2026-12-18",
           "elapsed_sec": round(time.time() - t0, 1)}
    path = os.path.join(REPO, "common", "state", "shanshi_obs_unified.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print("山石观察版 V2.1 对照：")
    print("  基线  :", out["baseline"])
    print("  统一后:", out["unified"])
    print("  存档  :", path, "(%.1fs)" % out["elapsed_sec"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
