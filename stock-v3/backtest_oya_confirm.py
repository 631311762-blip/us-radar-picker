#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
奥雅 3日确认策略（V2）· 全样本 v3.0 回测
==========================================
策略：提示日 T（奥雅形态）→ 观察 T+1~T+3 的开盘跳空、上下影线、成交量、振幅 →
T+3 收盘确认生成新提示日 S=T+3 → S+1 开盘买、S+3 收盘卖、扣费 0.16%。
V2.1（2026-12-19）：新增 C 强势延续分支（T+1跳空≥4% 且 T+3跳空≥1% 且 T+3实体≥2%），
覆盖光线传媒/合富中国/志特新材等主升加速样本；并附 5 只新增强势样本回归诊断
（志特新材因 lixin_exclude 立信审计名单不在全市场样本池，仅做规则直接验证）。

口径（common/BACKTEST_SPEC_v3.md）：
  · 样本池：common/state/universe.json 全市场（已剔 ST/立信/监管/次新）
  · 行情：common/state/market_daily/<年>/<日>.csv.gz
  · 基准：common/state/hs300_daily.json（沪深300，同窗口 S+1开盘→S+3收盘）
  · 规则：直接调用生产 oya_model.detect_confirmed()，与实盘判定完全一致
  · 全量信号：区间内所有满足条件的确认日全部计入，不截断
  · 回撤：6仓等权组合（满仓跳过，按卖出日结算）
  · 区间：2024-04~2026-12（约2.6年）；另附 2025-01~2026-12 子区间

运行: python3 stock-v3/backtest_oya_confirm.py
输出: stock-v3/oya_confirm_v2_result.json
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

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "stock-v3"))
sys.path.insert(0, os.path.join(REPO, "common"))
sys.path.insert(0, REPO)

import oya_model as om            # noqa: E402
import backtest_spec_v3 as spec   # noqa: E402

START = "2024-01-01"
END = "2026-12-18"
SUB_START = "2025-01-01"
GOLDEN = [
    ("300949", "2026-10-21", "奥雅股份"),
    ("000530", "2026-10-13", "冰山冷热"),
    ("301052", "2026-10-12", "果麦文化"),
]
# 新增强势样本（20日最高浮盈 +218%~+264%，2026-12-19 用户补充）
STRONG = [
    ("300251", "2025-02-05", "光线传媒"),
    ("603122", "2025-10-28", "合富中国"),
    ("300986", "2026-01-05", "志特新材"),
    ("920725", "2026-05-25", "惠丰钻石"),
    ("920576", "2025-12-08", "天力复合"),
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
    for code, g in df.groupby("code", sort=False):
        dates = g["date"].tolist()
        o = g["open"].values.astype(float); h = g["high"].values.astype(float)
        l = g["low"].values.astype(float); c = g["close"].values.astype(float)
        v = g["volume"].values.astype(float)
        n = len(dates)
        if n < 70:
            continue
        bars = [dict(date=dates[i], open=float(o[i]), high=float(h[i]), low=float(l[i]),
                     last=float(c[i]), close=float(c[i]), volume=float(v[i])) for i in range(n)]
        ma = om.volma20(bars)
        P = om.PARAMS
        cps = {"sig_chg", "sig_vr"}
        for t in range(60, n - 6):
            if c[t - 1] <= 0 or ma[t] <= 0:
                continue
            if (c[t] / c[t - 1] - 1) * 100 < P["sig_chg"]:
                continue
            if v[t] / ma[t] < P["sig_vr"]:
                continue
            s = t + om.CONFIRM_PARAMS.get("lag_days", 3)
            ev = om.detect_confirmed(code, bars, s)
            if not ev:
                continue
            # 防前视前缀不变性：截断到确认日S收盘重算，必须仍命中同一分支
            try:
                _pre = om.detect_confirmed(code, bars[:s + 1], s)
                prefix_ok = bool(
                    _pre and _pre.get("conf_S_date") == ev.get("conf_S_date")
                    and _pre.get("conf_T_date") == ev.get("conf_T_date")
                    and set(_pre.get("conf_branches") or []) == set(ev.get("conf_branches") or []))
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
                conf_branch=ev["conf_branch"], conf_branches=ev["conf_branches"],
                prefix_ok=prefix_ok,
                is_limit_up=ev.get("is_limit_up", 0),
                feats={k: ev.get(k) for k in (
                    "conf_gap1", "conf_gap2", "conf_gap3", "conf_upper1", "conf_lower2",
                    "conf_lower3", "conf_body3", "conf_amp2", "conf_amp3", "conf_cl2",
                    "conf_vr1", "conf_vr3")},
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
    for b in ("A", "B", "C", "M1", "M2", "M3"):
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

    by_gold_t = {(r["code"], r["T"]): r for r in rows}
    gold = []
    for code, tday, nm in GOLDEN:
        r = by_gold_t.get((code, tday))
        gold.append({"代码": code, "名称": nm, "原始提示日T": tday, "命中": bool(r),
                     "确认日S": r["S"] if r else None, "买入日": r["buy_date"] if r else None,
                     "卖出日": r["sell_date"] if r else None,
                     "确认分支": r["conf_branch"] if r else None,
                     "净收益": r["ret"] if r else None})
    got_s = {(r["code"], r["S"]) for r in rows}
    for g in gold:
        if g["命中"]:
            g["确认日命中"] = (g["代码"], g["确认日S"]) in got_s

    # 新增强势样本回归诊断（含池外样本直接验证生产 detect_confirmed）
    by_code_t = {(r["code"], r["T"]): r for r in rows}
    strong = []
    for code, tday, nm in STRONG:
        g = df_all[df_all["code"] == code].sort_values("date")
        bars_s = [dict(date=r.date, open=float(r.open), high=float(r.high), low=float(r.low),
                       last=float(r.close), close=float(r.close), volume=float(r.volume))
                  for r in g.itertuples()]
        direct = None
        if tday in [z["date"] for z in bars_s]:
            ti = [z["date"] for z in bars_s].index(tday)
            if ti + 3 < len(bars_s):
                direct = om.detect_confirmed(code, bars_s, ti + 3)
        r = by_code_t.get((code, tday))
        item = {
            "代码": code, "名称": nm, "原始提示日T": tday,
            "在样本池": code in codes,
            "规则直接命中": bool(direct),
            "确认分支": direct["conf_branch"] if direct else None,
            "确认日S": direct["conf_S_date"] if direct else None,
        }
        if r:
            item.update({"净收益": r["ret"], "买入日": r["buy_date"], "卖出日": r["sell_date"]})
        if direct and "确认日S" in item and item["确认日S"] in [z["date"] for z in bars_s]:
            si = [z["date"] for z in bars_s].index(item["确认日S"])
            if si + 3 < len(bars_s) and bars_s[si + 1]["open"] > 0:
                item["净收益"] = round(
                    (bars_s[si + 3]["last"] / bars_s[si + 1]["open"] - 1) * 100 - spec.FEE * 100, 4)
                item["买入日"] = bars_s[si + 1]["date"]
                item["卖出日"] = bars_s[si + 3]["date"]
        if not item["在样本池"]:
            item["说明"] = "不在 universe.json（lixin_exclude 立信审计名单剔除），仅规则直接验证，不计入全样本"
        strong.append(item)

    monthly = defaultdict(list)
    for r in rows:
        monthly[r["S"][:7]].append(r["ret"])
    worst = sorted(((k, len(v), round(float(np.mean(v)), 2)) for k, v in monthly.items()),
                   key=lambda x: x[2])[:6]

    out = {
        "模型": "奥雅式突破", "版本": "V2.1-3日确认含强势延续（2026-12-19）",
        "脚本": "stock-v3/backtest_oya_confirm.py",
        "生产函数": "oya_model.detect_confirmed (stock-v3/oya_model.py)",
        "规范": "common/BACKTEST_SPEC_v3.md + common/backtest_spec_v3.py（2026-12-19修正标准）",
        "策略说明": {
            "基础信号": "奥雅形态提示日T（试盘→破位→放量突破）",
            "确认日": "S=T+3 收盘确认（使用T+1~T+3开盘跳空/上下影线/成交量/振幅）",
            "交易口径": "S+1开盘买、S+3收盘卖、扣费0.16%；基准沪深300同窗口",
            "分支": {
                "A": "T日量比≤1.4 且 T+3实体≥11.0%",
                "B": "T+2下影线≤1.0% 且 T+3振幅≥14.5% 且 T+3开盘跳空≤1.5% 且 T+3量比(T+3/T+2)≥0.5",
                "C": "T+1开盘跳空≥4.0% 且 T+3开盘跳空≥1.0% 且 T+3实体≥2.0%（强势延续）",
                "M1": "T+2振幅≤4.6% 且 T+3下影线≤0.29% 且 T+1上影线≥0.5%",
                "M2": "T+2振幅≤3.72% 且 T+1量比(T+1/T)≤0.67 且 T+2下影线≥0.71%",
                "M3": "T+2振幅≤3.2% 且 T+1量比(T+1/T)≤0.53 且 T+2收盘位置≤0.55",
            },
            "参数": om.CONFIRM_PARAMS,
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
        "黄金样本通过": sum(1 for g in gold if g["命中"]),
        "强势样本回归": strong,
        "强势样本规则命中": sum(1 for g in strong if g["规则直接命中"]),
    }
    path = os.path.join(REPO, "stock-v3/oya_confirm_v2_result.json")
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved", path, "golden", out["黄金样本通过"], "/", len(GOLDEN),
          "strong", out["强势样本规则命中"], "/", len(STRONG))


if __name__ == "__main__":
    main()
