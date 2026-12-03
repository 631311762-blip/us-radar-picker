# -*- coding: utf-8 -*-
r"""时效性回测：提示日「前几日累计涨幅/连涨天数」与后续收益的关系。
目的：验证「连涨N天/提前涨太多才推」是否真的收益更差，用于设定时效闸门阈值。
用法：python backtest_timeliness.py
"""
import os, sys, json, statistics, math
from collections import defaultdict
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import oya_model as O
import datafetch

CACHE = datafetch.load_market_cache(count=520)
NAME = {}
for f in ("predictions.json", "score_features.json", "top5_first.json"):
    p = os.path.join(HERE, f)
    if os.path.exists(p):
        for d in json.load(open(p, encoding="utf-8")):
            if d.get("code") and d.get("name"): NAME.setdefault(d["code"], d["name"])
_up = os.path.join(HERE, "universe_cache.json")
if os.path.exists(_up):
    for s in json.load(open(_up, encoding="utf-8"))["stocks"]:
        if s.get("code"): NAME[s["code"]] = s["name"]

def dedup(records):
    records = sorted(records, key=lambda x: (x["code"], x["date"]))
    ref = max((b for b in CACHE.values() if b), key=lambda b: len(b))
    IDX = {z["date"]: i for i, z in enumerate(ref)}
    seen, out = {}, []
    for r in records:
        last = seen.get(r["code"])
        if last and (IDX.get(r["date"], 0) - IDX.get(last, 0)) <= 30:
            continue
        seen[r["code"]] = r["date"]; out.append(r)
    return out

def pre_runup(b, idx):
    """提示日前连续上涨天数 & 前5日累计涨幅"""
    run = 0; j = idx - 1
    while j > 0 and b[j]["last"] > b[j - 1]["last"]:
        run += 1; j -= 1
    r5 = (b[idx - 1]["last"] / b[idx - 6]["last"] - 1) * 100 if idx - 6 >= 0 else 0.0
    return run, round(r5, 2)

def scan():
    p = dict(O.PARAMS)
    out = []
    for code, b in CACHE.items():
        if not b or len(b) < 200: continue
        ma = O.volma20(b)
        for idx in range(60, len(b) - 1):
            d = b[idx]["date"]
            if d < "2026-01-01" or idx + 6 >= len(b): continue
            try: ev = O.detect(code, b, idx, p, ma)
            except: ev = None
            if not ev: continue
            c0 = b[idx]["last"]; o1 = b[idx + 1]["open"]
            seg5 = b[idx + 1:idx + 6]; seg10 = b[idx + 1:idx + 11] if idx + 11 <= len(b) else seg5
            g5 = (max(x["high"] for x in seg5) / c0 - 1) * 100
            g10 = (max(x["high"] for x in seg10) / c0 - 1) * 100
            r5 = (b[idx + 5]["last"] / c0 - 1) * 100
            nxtr = (b[idx + 1]["last"] / c0 - 1) * 100
            run, r5pre = pre_runup(b, idx)
            out.append(dict(code=code, name=NAME.get(code, ""), date=d,
                            run=run, pre=r5pre,
                            g5=round(g5, 2), g10=round(g10, 2), r5=round(r5, 2),
                            nxtr=round(nxtr, 2), crash=1 if nxtr <= -8 else 0))
    return dedup(out)

def stat(rows, label):
    if not rows: return None
    g5 = [x["g5"] for x in rows]; g10 = [x["g10"] for x in rows]; r5 = [x["r5"] for x in rows]
    return dict(label=label, n=len(rows),
                g5=round(statistics.mean(g5), 2), g10=round(statistics.mean(g10), 2),
                hit10=round(sum(1 for v in g10 if v > 10) / len(g10) * 100, 1),
                r5=round(statistics.mean(r5), 2),
                win=round(sum(1 for v in r5 if v > 0) / len(r5) * 100, 1),
                crash=round(sum(x["crash"] for x in rows) / len(rows) * 100, 1))

print("扫描2026全量命中...", flush=True)
allrows = scan()
print(f"全量命中(去重后) {len(allrows)} 条", flush=True)

print("\n=== 按「提示日前连涨天数」分组 ===")
for k in range(0, 6):
    rows = [x for x in allrows if x["run"] == k]
    s = stat(rows, f"前连涨{k}日")
    if s:
        print(f"  {s['label']:<10} n={s['n']:4d} g5={s['g5']:6.2f}% g10={s['g10']:6.2f}% "
              f"g10>10%={s['hit10']:5.1f}% r5={s['r5']:6.2f}% 胜率={s['win']:5.1f}% 次日暴跌={s['crash']:5.1f}%")

print("\n=== 按「提示日前连涨≥N日」二分 ===")
for N in (2, 3, 4):
    lo = [x for x in allrows if x["run"] < N]; hi = [x for x in allrows if x["run"] >= N]
    a = stat(lo, f"连涨<{N}"); b = stat(hi, f"连涨>={N}")
    if a and b:
        print(f"  N={N}: <{N}(n={a['n']}) g5={a['g5']}% r5={a['r5']}% crash={a['crash']}%  |  "
              f">={N}(n={b['n']}) g5={b['g5']}% r5={b['r5']}% crash={b['crash']}%")

print("\n=== 按「提示日前5日累计涨幅」分档 ===")
bins = [(-999, 5), (5, 10), (10, 15), (15, 20), (20, 999)]
for lo, hi in bins:
    rows = [x for x in allrows if lo <= x["pre"] < hi]
    s = stat(rows, f"前5日涨{lo}~{hi}%")
    if s:
        print(f"  {s['label']:<18} n={s['n']:4d} g5={s['g5']:6.2f}% r5={s['r5']:6.2f}% "
              f"胜率={s['win']:5.1f}% 次日暴跌={s['crash']:5.1f}%")

# 西典新能定位
xd = [x for x in allrows if x["code"] == "sh603312" and x["date"] == "2026-12-02"]
print("\n=== 西典新能 12-02 定位 ===")
for x in xd:
    print(f"  {x['name']} {x['date']} 提示日前连涨{x['run']}日 前5日累计{x['pre']}% "
          f"g5={x['g5']}% r5={x['r5']}%")

json.dump(allrows, open(os.path.join(HERE, "timeliness_rows.json"), "w", encoding="utf-8"), ensure_ascii=False)
print("\n已落盘 timeliness_rows.json")
