#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
怡达 3日确认策略（V3）· 全样本 v3.0 回测
==========================================
策略：D2 提示日 T（阴跌+连续放量）→ 观察 T+1~T+3 的开盘跳空、上下影线、
成交量、振幅 → T+3 收盘按五分支确认生成新提示日 S=T+3 →
S+1 开盘买、S+3 收盘卖、扣费 0.16%。

口径（common/BACKTEST_SPEC_v3.md）：
  · 样本池：common/state/universe.json 全市场（已剔 ST/立信/监管/次新）
  · 行情：common/state/market_daily/<年>/<日>.csv.gz
  · 基准：common/state/hs300_daily.json（沪深300，同窗口 S+1开盘→S+3收盘）
  · 规则：直接调用生产 daily_yida.detect_confirmed()，与实盘判定一致
  · 全量信号：区间内所有满足条件的确认日全部计入，不截断
  · 回撤：6仓等权组合（满仓跳过，按卖出日结算）
  · 区间：2024-04~2026-12（约2.6年）；另附 2025-01~2026-12 子区间

运行: python3 yida/backtest_yida_confirm.py
输出: yida/yida_confirm_v3_result.json
"""
import glob
import gzip
import json
import os
import sys
import time
from collections import defaultdict

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "common"))
sys.path.insert(0, os.path.join(REPO, "stock-v3"))
sys.path.insert(0, REPO)

import daily_yida as dy           # noqa: E402
import backtest_spec_v3 as spec   # noqa: E402

CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
START = "2024-01-01"
END = "2026-12-18"
SUB_START = "2025-01-01"
GOLDEN = [
    ("000823", "2026-09-09", "超声电子"),
    ("301591", "2026-08-24", "肯特股份"),
    ("301591", "2026-08-25", "肯特股份(二次)"),
    ("300721", "2026-11-18", "怡达股份"),
    ("300940", "2026-11-19", "南极光"),
]


def load_all():
    rows = []
    for y in ("2024", "2025", "2026"):
        for f in sorted(glob.glob(os.path.join(REPO, "common/state/market_daily", y, "*.csv.gz"))):
            d = os.path.basename(f)[:10]
            if d > END:
                continue
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                df = pd.read_csv(fh, dtype={"code": str},
                                 usecols=["code", "date", "open", "high", "low", "close", "volume"])
            rows.append(df)
    df = pd.concat(rows, ignore_index=True)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df = df.drop_duplicates(["code", "date"]).sort_values(["code", "date"])
    uni = json.load(open(os.path.join(REPO, "common/state/universe.json"), encoding="utf-8"))
    codes = {str(u["code"]).zfill(6): u.get("name", "") for u in uni}
    return df, codes


def scan_all(df, codes, hs_open, hs_close):
    out = []
    lb, bw = CFG["lookback"], CFG["base_win"]
    cp = dy.CONFIRM_PARAMS
    lag = cp.get("lag_days", 3)
    for code, g in df.groupby("code", sort=False):
        dates = g["date"].tolist()
        o = g["open"].values.astype(float); h = g["high"].values.astype(float)
        l = g["low"].values.astype(float); c = g["close"].values.astype(float)
        v = g["volume"].values.astype(float)
        n = len(dates)
        if n < 100:
            continue
        base = np.array([np.mean(v[i - bw:i]) if i >= bw else np.nan for i in range(n)])
        ma60 = np.array([np.mean(c[i - lb:i]) if i >= lb else np.nan for i in range(n)])
        peak = np.array([np.max(h[i - lb:i]) if i >= lb else np.nan for i in range(n)])
        bars = [dict(date=dates[k], open=float(o[k]), high=float(h[k]), low=float(l[k]),
                     close=float(c[k]), volume=float(v[k])) for k in range(n)]
        for t in range(lb + bw + 1, n - 6):
            i = t - 1
            b = base[i]
            if not np.isfinite(b) or b <= 0 or not np.isfinite(peak[i]):
                continue
            if (c[i - 1] / peak[i] - 1) > -CFG.get("accel_decline_min", 0.25):
                continue
            if c[i - 1] >= ma60[i]:
                continue
            lim_up = dy._limit_up_threshold(code, CFG)
            d1_lu = c[i] / c[i - 1] - 1 >= lim_up
            if not ((d1_lu or v[i] / b >= CFG["vol_lo"]) and v[t] / b >= CFG["vol_lo"]):
                continue
            s = t + lag
            ev = dy.detect_confirmed(bars, CFG, code=code, s_idx=s)
            if not ev:
                continue
            # 防前视前缀不变性：把K线截断到信号日S收盘重算，必须仍命中同一分支
            try:
                _pre = dy.detect_confirmed(bars[:s + 1], CFG, code=code, s_idx=s)
                prefix_ok = bool(
                    _pre and _pre.get("confirm_S") == dates[s]
                    and _pre.get("confirm_T") == ev.get("confirm_T")
                    and set(_pre.get("confirm_branches") or []) == set(ev.get("confirm_branches") or []))
            except Exception:
                prefix_ok = False
            buy_i, sell_i = s + 1, s + 3
            if sell_i >= n:
                continue
            bd, sd = dates[buy_i], dates[sell_i]
            if bd not in hs_open or sd not in hs_close or o[buy_i] <= 0:
                continue
            ret = (c[sell_i] / o[buy_i] - 1) * 100 - spec.FEE * 100
            bench = (hs_close[sd] / hs_open[bd] - 1) * 100
            out.append(dict(
                code=code, name=codes.get(code, ""), T=dates[t], S=dates[s],
                buy_date=bd, sell_date=sd,
                ret=round(float(ret), 4), excess=round(float(ret - bench), 4),
                pattern=ev.get("pattern"), tier=ev.get("tier"),
                decline=ev.get("decline"), vol_mult=ev.get("vol_mult"),
                d2_vol_ratio=ev.get("d2_vol_ratio"), d1_chg=ev.get("d1_chg"),
                conf_branch=ev["confirm_branch"], conf_branches=ev["confirm_branches"],
                prefix_ok=prefix_ok,
                feats={k: ev.get(k) for k in (
                    "conf_gap1", "conf_gap2", "conf_gap3", "conf_body1", "conf_body2",
                    "conf_body3", "conf_cl1", "conf_cl2", "conf_cl3", "conf_amp2",
                    "conf_upper1", "conf_lower2", "conf_lower3", "conf_vr1", "conf_vr2", "conf_vr3")},
            ))
    out.sort(key=lambda r: (r["S"], r["code"]))
    return out


def portfolio_mdd(rows, slots=6):
    s = sorted(rows, key=lambda r: (r["S"], r["code"]))
    active, trades = [], []
    for r in s:
        b = r["buy_date"]
        active = [a for a in active if a[0] > b]
        if len(active) >= slots:
            continue
        active.append((r["sell_date"], r["ret"]))
        trades.append((r["sell_date"], r["ret"]))
    eq = peak = 1.0
    mdd = 0.0
    for _, ret in sorted(trades, key=lambda x: x[0]):
        eq += eq * (1.0 / slots) * ret / 100.0
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1.0)
    return round(mdd * 100.0, 2), len(trades)


def evaluate(rows, years, universe_count, verbose=False, validate=False, trade_dates=None):
    samples = [{"ret": r["ret"], "excess": r["excess"], "signal": r["S"],
                "code": r["code"], "buy_date": r["buy_date"], "sell_date": r["sell_date"],
                "prefix_ok": r.get("prefix_ok"), "branch": r.get("conf_branch")}
               for r in rows]
    mdd, acc = portfolio_mdd(rows)
    res = spec.evaluate(samples, years=years, universe_count=universe_count,
                        max_dd_override=mdd, verbose=verbose,
                        require_validation=validate, hold_days=3, trade_dates=trade_dates)
    res["judgments"] = {k: bool(v) for k, v in res["judgments"].items()}
    res["problems"] = list(res["problems"])
    res = {k: (round(float(v), 4) if isinstance(v, (int, float, np.floating)) and not isinstance(v, bool) else v)
           for k, v in res.items()}
    res["qualified"] = bool(res["qualified"])
    res["full_sample_ok"] = bool(res["full_sample_ok"])
    res["mdd_slots"] = 6
    res["mdd_accepted"] = acc
    return res


def main():
    t0 = time.time()
    df_all, codes = load_all()
    df = df_all[df_all["code"].isin(codes)]
    hs = json.load(open(os.path.join(REPO, "common/state/hs300_daily.json"), encoding="utf-8"))["data"]
    hs_open = {x["date"]: x["open"] for x in hs}
    hs_close = {x["date"]: x["close"] for x in hs}
    print("loaded %d rows, universe=%d (%.1fs)" % (len(df), len(codes), time.time() - t0), flush=True)
    rows = scan_all(df, codes, hs_open, hs_close)
    print("confirmed signals=%d (%.1fs)" % (len(rows), time.time() - t0), flush=True)

    first_s, last_s = rows[0]["S"], rows[-1]["S"]
    years = round((pd.Timestamp(last_s) - pd.Timestamp(first_s)).days / 365.25, 2)
    trade_dates = sorted(df_all["date"].unique())
    full = evaluate(rows, max(2.0, years), len(codes), verbose=True,
                    validate=True, trade_dates=trade_dates)
    sub_rows = [r for r in rows if r["S"] >= SUB_START]
    sub = evaluate(sub_rows, 2.0, len(codes), verbose=True)

    branch = {}
    for b in ("G", "B1", "B2", "B4", "B8"):
        br = [r for r in rows if b in r["conf_branches"]]
        if br:
            branch[b] = evaluate(br, max(2.0, years), len(codes))
    yearly = {}
    for y in ("2024", "2025", "2026"):
        yr = [r for r in rows if r["S"].startswith(y)]
        if yr:
            arr = np.array([r["ret"] for r in yr])
            yearly[y] = {"n": len(yr), "win": round(float((arr > 0).mean() * 100), 2),
                         "exp": round(float(arr.mean()), 3), "t": round(spec.tstat(arr), 2)}

    # 黄金样本回归（直接调用生产 detect_confirmed）
    by_code_t = {(r["code"], r["T"]): r for r in rows}
    gold = []
    for code, tday, nm in GOLDEN:
        g = df_all[df_all["code"] == code].sort_values("date")
        bars_s = [dict(date=r.date, open=float(r.open), high=float(r.high), low=float(r.low),
                       close=float(r.close), volume=float(r.volume)) for r in g.itertuples()]
        direct = None
        if tday in [z["date"] for z in bars_s]:
            ti = [z["date"] for z in bars_s].index(tday)
            if ti + 3 < len(bars_s):
                direct = dy.detect_confirmed(bars_s, CFG, code=code, s_idx=ti + 3)
        r = by_code_t.get((code, tday))
        item = {
            "代码": code, "名称": nm, "原始提示日T": tday,
            "规则直接命中": bool(direct),
            "确认分支": direct["confirm_branch"] if direct else None,
            "确认日S": direct["confirm_S"] if direct else None,
            "全样本命中": bool(r),
            "净收益": r["ret"] if r else None,
            "买入日": r["buy_date"] if r else None,
            "卖出日": r["sell_date"] if r else None,
        }
        gold.append(item)

    monthly = defaultdict(list)
    for r in rows:
        monthly[r["S"][:7]].append(r["ret"])
    worst = sorted(((k, len(v), round(float(np.mean(v)), 2)) for k, v in monthly.items()),
                   key=lambda x: x[2])[:6]

    out = {
        "模型": "怡达", "版本": "V3-3日确认（2026-12-19）",
        "脚本": "yida/backtest_yida_confirm.py",
        "生产函数": "daily_yida.detect_confirmed (yida/daily_yida.py)",
        "规范": "common/BACKTEST_SPEC_v3.md + common/backtest_spec_v3.py（2026-12-19修正标准）",
        "策略说明": {
            "基础信号": "怡达 D2 提示日 T（阴跌≥25% + 连续放量）",
            "确认日": "S=T+3 收盘确认（使用T+1~T+3开盘跳空/上下影线/成交量/振幅）",
            "交易口径": "S+1开盘买、S+3收盘卖、扣费0.16%；基准沪深300同窗口",
            "分支": {
                "G": "T+1跳空≤-0.9% 且 T+1实体≥5.4% 且 T+1量比(vs T)≥1.0 且 T+2实体≥3.8%（低开高走两连阳，覆盖黄金5样本）",
                "B1": "T+1跳空≤-3.7% 且 T+3实体≤-4.5%（深低开弱回踩）",
                "B2": "T+2收盘位置≤0.05 且 D2/D1量比≤0.8（T+2低位+量能平稳）",
                "B4": "T+1收盘位置≤0.05 且 T+3收盘位置≥0.9（先弱后强收复）",
                "B8": "T+2振幅≤2.8% 且 D1+D2平均量比≥4.8（T+2窄幅+高量能）",
            },
            "参数": dy.CONFIRM_PARAMS,
        },
        "数据口径": {
            "样本池": "common/state/universe.json 全市场%d只" % len(codes),
            "行情": "common/state/market_daily (2024-01~2026-12)",
            "基准": "沪深300 common/state/hs300_daily.json 同窗口",
            "买入": "确认日S后第1个交易日开盘", "卖出": "S+3收盘", "费用": "0.16%往返",
            "回撤口径": "6仓等权组合（满仓跳过，按卖出日结算）",
        },
        "区间": "%s~%s (%.2f年)" % (first_s, last_s, years),
        "全样本": full,
        "子区间_2025-01_2026-12": sub,
        "分支": branch,
        "分年": yearly,
        "最差月前6": [{"月": k, "n": n, "均净收益": m} for k, n, m in worst],
        "黄金样本回归": gold,
        "黄金样本通过": sum(1 for g in gold if g["规则直接命中"]),
    }
    path = os.path.join(HERE, "yida_confirm_v3_result.json")
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved", path, "golden", out["黄金样本通过"], "/", len(GOLDEN))


if __name__ == "__main__":
    main()
