#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
破位 3日确认策略（V3）· 全样本 v3.0 回测
==========================================
策略：旧版破位收复日 T（假破位+长阳收复）→ 观察 T+1~T+3 开盘跳空、
上下影线、成交量、振幅 → T+3 收盘按六分支确认生成新提示日 S=T+3 →
S+1 开盘买、S+3 收盘卖、扣费 0.16%。

口径（common/BACKTEST_SPEC_v3.md）：
  · 样本池：common/state/universe.json 全市场（剔北交所，与生产一致）
  · 行情：common/state/market_daily/<年>/<日>.csv.gz
  · 基准：common/state/hs300_daily.json（沪深300，同窗口 S+1开盘→S+3收盘）
  · 规则：直接调用生产 powei.run.detect_confirmed()，与实盘判定一致
  · 全量信号：区间内所有满足条件的确认日全部计入，不截断
  · 回撤：6仓等权组合（满仓跳过，按卖出日结算）
  · 区间：2024-2026（约2.6年）；另附 2025-01~2026-12 子区间
  · 回归：原始黄金5样本 + 破位重点1/重点2黄金（确保未受主榜调整影响）

运行: python3 powei/backtest_powei_confirm.py
输出: powei/powei_confirm_v3_result.json
"""
import glob
import gzip
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
END = "2026-12-18"
SUB_START = "2025-01-01"
GOLDEN = [
    ("688306", "2026-10-20", "均普智能"),
    ("300528", "2026-11-02", "幸福蓝海"),
    ("301395", "2026-11-04", "仁信新材"),
    ("301049", "2026-11-11", "超越科技"),
    ("688531", "2026-04-08", "日联科技"),
]


def load_market(codes=None):
    rows = []
    for y in ("2024", "2025", "2026"):
        for f in sorted(glob.glob(os.path.join(REPO, "common/state/market_daily", y, "*.csv.gz"))):
            d = os.path.basename(f)[:10]
            if d > END:
                continue
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                df = pd.read_csv(fh, dtype={"code": str},
                                 usecols=["code", "date", "open", "high", "low", "close", "volume"])
            df["code"] = df["code"].astype(str).str.zfill(6)
            if codes is not None:
                df = df[df["code"].isin(codes)]
            rows.append(df)
    df = pd.concat(rows, ignore_index=True)
    return df.drop_duplicates(["code", "date"]).sort_values(["code", "date"])


def worker(args):
    codes, names, hs_open, hs_close, trade_dates = args
    os.environ["POWEI_READONLY"] = "1"
    for p in (os.path.join(REPO, "powei"), os.path.join(REPO, "common"),
              os.path.join(REPO, "stock-v3"), REPO):
        if p not in sys.path:
            sys.path.insert(0, p)
    global pd
    import pandas as pd
    import run as pw
    tindex = {d: i for i, d in enumerate(trade_dates)}
    df = load_market(set(codes))
    out = []
    for code, g in df.groupby("code", sort=False):
        name = names.get(code, "")
        dates = g["date"].tolist()
        bars = pw._norm([dict(day=r.date, open=float(r.open), high=float(r.high), low=float(r.low),
                              close=float(r.close), volume=float(r.volume)) for r in g.itertuples()])
        n = len(bars)
        if n < 80:
            continue
        idxmap = {b["day"]: i for i, b in enumerate(bars)}
        bar_idx = idxmap
        evs = pw.detect(bars, code=code, name=name)
        seen = set()
        for ev in evs:
            tday = ev["sig_day"]
            if tday in seen:
                continue
            seen.add(tday)
            t = idxmap.get(tday)
            if t is None or t < 60 or t + 6 >= n:
                continue
            s_idx = t + 3
            # 先复用全量事件做分支快筛（仅501只通过）；再按截至S的截断数据因果复核
            if not pw.detect_confirmed(bars, code=code, name=name, s_idx=s_idx, events=evs):
                continue
            ce = pw.detect_confirmed(bars, code=code, name=name, s_idx=s_idx, events=None)
            if not ce:
                continue
            # 防前视前缀不变性：截断到确认日S收盘重算，必须仍命中同一分支
            try:
                _pre = pw.detect_confirmed(bars[:s_idx + 1], code=code, name=name,
                                           s_idx=s_idx, events=None)
                prefix_ok = bool(
                    _pre and _pre.get("conf_S") == ce.get("conf_S")
                    and _pre.get("conf_T") == ce.get("conf_T")
                    and set(_pre.get("conf_branches") or []) == set(ce.get("conf_branches") or []))
            except Exception:
                prefix_ok = False
            # 2026-12-31 修复：买卖日按全市场交易日历推进(S+1/S+3)，而非个股K线下标；
            # 个股在买卖日停牌(无K线)则无法按口径成交，直接跳过该信号。
            s_day = bars[s_idx]["day"]
            ti = tindex.get(s_day)
            if ti is None or ti + 3 >= len(trade_dates):
                continue
            bd, sd = trade_dates[ti + 1], trade_dates[ti + 3]
            bi, si = bar_idx.get(bd), bar_idx.get(sd)
            if bi is None or si is None or si - bi != 2:
                continue
            if bd not in hs_open or sd not in hs_close or bars[bi]["open"] <= 0:
                continue
            ret = (bars[si]["close"] / bars[bi]["open"] - 1) * 100 - 0.16
            bench = (hs_close[sd] / hs_open[bd] - 1) * 100
            out.append(dict(
                code=code, name=name, T=tday, S=ce["conf_S"], buy_date=bd, sell_date=sd,
                ret=round(float(ret), 4), excess=round(float(ret - bench), 4),
                support=ce.get("support"), break_day=ce.get("break_day"),
                break_to_sig=ce.get("break_to_sig"), vol_ratio=ce.get("vol_ratio"),
                sig_chg=ce.get("sig_chg"), body=ce.get("body"), upper=ce.get("upper"),
                sealed=bool(ce.get("sealed")), conf_branch=ce["conf_branch"],
                conf_branches=ce["conf_branches"], prefix_ok=prefix_ok,
                feats={k: ce.get(k) for k in (
                    "conf_gap1", "conf_gap2", "conf_gap3", "conf_body1", "conf_body2",
                    "conf_body3", "conf_upper1", "conf_lower2", "conf_lower3",
                    "conf_cl1", "conf_cl2", "conf_cl3", "conf_amp1", "conf_amp2",
                    "conf_amp3", "conf_vr1", "conf_vr2", "conf_vr3")},
            ))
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


def evaluate(rows, years, universe_count, verbose=True, validate=False, trade_dates=None):
    samples = [{"ret": r["ret"], "excess": r["excess"], "signal": r["S"],
                "code": r["code"], "buy_date": r["buy_date"], "sell_date": r["sell_date"],
                "prefix_ok": r.get("prefix_ok"), "branch": r.get("conf_branch")}
               for r in rows]
    mdd, acc = portfolio_mdd(rows)
    res = spec.evaluate(samples, years=years, universe_count=universe_count,
                        max_dd_override=mdd, verbose=verbose,
                        require_validation=validate, hold_days=3, trade_dates=trade_dates)
    res["mdd_slots"] = 6
    res["mdd_accepted"] = acc
    return res


def main():
    global pd, spec
    import numpy as np
    import pandas as pd
    for p in (os.path.join(REPO, "powei"), os.path.join(REPO, "common"),
              os.path.join(REPO, "stock-v3"), REPO):
        if p not in sys.path:
            sys.path.insert(0, p)
    os.environ["POWEI_READONLY"] = "1"
    import backtest_spec_v3 as spec
    t0 = time.time()
    uni = json.load(open(os.path.join(REPO, "common/state/universe.json"), encoding="utf-8"))
    names = {str(u["code"]).zfill(6): u.get("name", "") for u in uni}
    codes = []
    for u in uni:
        c = str(u["code"]).zfill(6)
        if "北交所" in str(u.get("board", "")) or c.startswith(("8", "920")):
            continue
        codes.append(c)
    hs = json.load(open(os.path.join(REPO, "common/state/hs300_daily.json"), encoding="utf-8"))["data"]
    hs_open = {x["date"]: x["open"] for x in hs}
    hs_close = {x["date"]: x["close"] for x in hs}
    print("universe codes", len(codes), flush=True)
    trade_dates = sorted(os.path.basename(f)[:10]
                         for y in ("2024", "2025", "2026")
                         for f in glob.glob(os.path.join(REPO, "common/state/market_daily", y, "*.csv.gz"))
                         if os.path.basename(f)[:10] <= END)
    half = len(codes) // 2
    chunks = [codes[:half], codes[half:]]
    rows = []
    with ProcessPoolExecutor(max_workers=2) as ex:
        for i, res in enumerate(ex.map(worker, [(ch, names, hs_open, hs_close, trade_dates) for ch in chunks])):
            rows.extend(res)
            print("chunk", i + 1, "/ 2", len(res), "total", len(rows),
                  "%.1fs" % (time.time() - t0), flush=True)
    rows.sort(key=lambda r: (r["S"], r["code"]))
    print("confirmed signals", len(rows), "%.1fs" % (time.time() - t0), flush=True)

    first_s, last_s = rows[0]["S"], rows[-1]["S"]
    years = round((pd.Timestamp(last_s) - pd.Timestamp(first_s)).days / 365.25, 2)
    full = evaluate(rows, max(2.0, years), len(codes), validate=True, trade_dates=trade_dates)
    sub = evaluate([r for r in rows if r["S"] >= SUB_START], 2.0, len(codes))
    branch = {}
    for b in ("GW", "GB", "GC", "GE", "P5"):
        br = [r for r in rows if b in r["conf_branches"]]
        if br:
            e = evaluate(br, max(2.0, years), len(codes), verbose=False)
            branch[b] = {"n": len(br), "win": round(e["win"], 2), "exp": round(e["exp"], 3),
                         "t": round(e["t"], 2), "max_dd": round(e["max_dd"], 2),
                         "qualified": e["qualified"]}
    yearly = {}
    for y in ("2024", "2025", "2026"):
        yr = [r for r in rows if r["S"].startswith(y)]
        if yr:
            arr = np.array([r["ret"] for r in yr])
            yearly[y] = {"n": len(yr), "win": round(float((arr > 0).mean() * 100), 2),
                         "exp": round(float(arr.mean()), 3), "t": round(spec.tstat(arr), 2)}
    monthly = defaultdict(list)
    for r in rows:
        monthly[r["S"][:7]].append(r["ret"])
    worst = sorted(((k, len(v), round(float(np.mean(v)), 2)) for k, v in monthly.items()),
                   key=lambda x: x[2])[:6]

    # 黄金样本回归（直接调用生产 detect_confirmed，events=None 走实时因果路径）
    import run as pw
    df_direct = load_market()
    by_codet = {(r["code"], r["T"]): r for r in rows}
    gold = []
    for code, tday, nm in GOLDEN:
        g = df_direct[df_direct["code"] == code].sort_values("date")
        bars = pw._norm([dict(day=r.date, open=float(r.open), high=float(r.high), low=float(r.low),
                              close=float(r.close), volume=float(r.volume)) for r in g.itertuples()])
        ds = [b["day"] for b in bars]
        hit = None
        if tday in ds and ds.index(tday) + 3 < len(bars):
            ti = ds.index(tday)
            hit = pw.detect_confirmed(bars, code=code, name=nm, s_idx=ti + 3)
        r = by_codet.get((code, tday))
        # 2026-12-31: 区分「信号命中」(生产函数判定) 与「可成交」(S+1买/S+3卖无停牌)
        #   如日联科技04-15~04-28停牌, 信号命中GE但按严格交易日历不可成交, 不属模型漏检。
        gold.append({
            "代码": code, "名称": nm, "原始提示日T": tday,
            "规则直接命中": bool(hit),
            "确认分支": hit["conf_branch"] if hit else None,
            "确认日S": hit["conf_S"] if hit else None,
            "全样本命中": bool(hit),
            "可成交": bool(r),
            "停牌不可成交": bool(hit) and not bool(r),
            "净收益": r["ret"] if r else None,
            "买入日": r["buy_date"] if r else None,
            "卖出日": r["sell_date"] if r else None,
        })
    # 重点1/重点2 回归（生产函数原样未改）
    focus = []
    for code, nm, gd_day, expect_sig in [("000158", "常山北明", "2026-11-25", "2026-11-18"),
                                        ("600467", "好当家", "2026-11-19", "2026-11-12"),
                                        ("300812", "易天股份", "2026-11-25", "2026-11-20")]:
        g = df_direct[df_direct["code"] == code].sort_values("date")
        bars = pw._norm([dict(day=r.date, open=float(r.open), high=float(r.high), low=float(r.low),
                              close=float(r.close), volume=float(r.volume)) for r in g.itertuples()])
        gi = next((i for i, b in enumerate(bars) if b["day"] == gd_day), None)
        hit = pw.detect_gapdown_washout(bars[:gi + 1], code=code, name=nm) if gi is not None else None
        focus.append({"类型": "重点1", "代码": code, "名称": nm, "低开日": gd_day,
                      "预期提示日": expect_sig, "命中": bool(hit),
                      "实际提示日": hit["sig_day"] if hit else None})
    g = df_direct[df_direct["code"] == "600444"].sort_values("date")
    bars = pw._norm([dict(day=r.date, open=float(r.open), high=float(r.high), low=float(r.low),
                          close=float(r.close), volume=float(r.volume)) for r in g.itertuples()])
    gi = next((i for i, b in enumerate(bars) if b["day"] == "2026-12-16"), None)
    hit = pw.detect_focus2(bars[:gi + 1], code="600444", name="国机通用") if gi is not None else None
    focus.append({"类型": "重点2", "代码": "600444", "名称": "国机通用", "确认日": "2026-12-16",
                  "预期提示日": "2026-12-14", "命中": bool(hit),
                  "实际提示日": hit["sig_day"] if hit else None})

    out = {
        "模型": "破位", "版本": "V3-3日确认（2026-12-19）",
        "脚本": "powei/backtest_powei_confirm.py",
        "生产函数": "run.detect_confirmed (powei/run.py)",
        "规范": "common/BACKTEST_SPEC_v3.md + common/backtest_spec_v3.py（2026-12-19修正标准）",
        "策略说明": {
            "基础信号": "旧版破位收复日 T（假破位+长阳收复，detect() 已做暴跌V反硬过滤）",
            "确认日": "S=T+3 收盘确认（使用T+1~T+3开盘跳空/上下影线/成交量/振幅）",
            "交易口径": "S+1开盘买、S+3收盘卖、扣费0.16%；基准沪深300同窗口",
            "分支": {
                "GW": "深阴洗盘+长影确认：T+2实体≤-4.0% 且 收复日实体≥10.8% 且 (T+3下影≥2.3% 或 T+1上影≥3.9%)",
                "GB": "上影蓄势+高位收强：T+1上影≥3.9% 且 T+3收盘位置≥0.86 且 T+3量比≥1.37",
                "GC": "跳空续强：T+2实体≥3.3% 且 T+3跳空≥1.5% 且 T+3实体≥3.4%",
                "GE": "缩量强阳：T+1量比≤0.6 且 T+3实体≥2.5% 且 收复日涨幅≥10.0%",
                "P5": "窄幅蓄势：T+1振幅≤1.9% 且 破位→收复间隔≤1日",
            },
            "参数": pw.CONFIRM_PARAMS,
        },
        "数据口径": {
            "样本池": "common/state/universe.json 全市场%d只（剔北交所）" % len(codes),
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
        "重点1重点2回归": focus,
        "重点1重点2通过": sum(1 for f in focus if f["命中"]),
    }
    path = os.path.join(REPO, "powei", "powei_confirm_v3_result.json")
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved", path, "golden", out["黄金样本通过"], "/", len(GOLDEN),
          "focus", out["重点1重点2通过"], "/", len(focus), flush=True)


if __name__ == "__main__":
    main()
