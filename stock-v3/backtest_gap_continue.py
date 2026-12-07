# -*- coding: utf-8 -*-
r"""跳空低开后「继续上涨概率」回测（用户2026-12-07提出：飞利信今日低开-2.67%当天跌8%）。
与 backtest_gapdown.py 区别：那个只算"低开后2日收益"；本脚本专门回答"低开后继续上涨/反包/收复的概率"：
  · 低开当日能否翻红收涨（收盘≥前收）
  · 低开后 N 日(1/2/3/5)能否收复低开日开盘价（买入视角）
  · 低开后 N 日能否创出持有期新高（真正走强）
  · 低开当天是"低开低走"(收盘<开盘)还是"低开高走"，两者后续差异
用法：python backtest_gap_continue.py
"""
import os, sys, json, statistics
from collections import Counter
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

def dedup(records):
    records = sorted(records, key=lambda x: (x["code"], x["date"]))
    ref = max((b for b in CACHE.values() if b), key=lambda b: len(b))
    IDX = {z["date"]: i for i, z in enumerate(ref)}
    seen, out = {}, []
    for r in records:
        last = seen.get(r["code"])
        if last and (IDX.get(r["date"], 0) - IDX.get(last, 0)) <= 5:
            continue
        seen[r["code"]] = r["date"]; out.append(r)
    return out

def scan():
    p = dict(O.PARAMS)
    out = []
    for code, b in CACHE.items():
        if not b or len(b) < 200: continue
        ma = O.volma20(b)
        for idx in range(60, len(b) - 1):
            d = b[idx]["date"]
            if d < "2026-01-01" or idx + 11 >= len(b): continue
            try: ev = O.detect(code, b, idx, p, ma)
            except: ev = None
            if not ev: continue
            out.append(dict(code=code, name=NAME.get(code, ""), date=d, idx=idx))
    return dedup(out)

TH = -2.0        # 跳空低开阈值（飞利信今日-2.67%）
HOLDS = (1, 2, 3, 5)

def evaluate(hits, th=TH):
    """统计命中后窗口内首次跳空低开，低开后继续上涨的各种概率"""
    rows = []
    for h in hits:
        b = CACHE.get(h["code"])
        if not b: continue
        i = h["idx"]
        # 持有窗口 T+1..T+10 内找首次跳空低开
        for j in range(i + 1, min(i + 11, len(b))):
            prev = b[j - 1]["last"]
            gap = (b[j]["open"] / prev - 1) * 100
            if gap > th: continue          # 未达低开阈值，继续找
            # 找到低开日 j
            o_d = b[j]["open"]; c_d = b[j]["last"]; c_prev = prev
            day_up = 1 if c_d >= c_prev else 0         # 低开当日翻红收涨
            intraday_up = 1 if c_d >= o_d else 0       # 低开高走(收盘≥开盘)
            rec = dict(code=h["code"], name=h["name"], hit=h["date"],
                       gap_date=b[j]["date"], gap=round(gap, 2), lag=j - i,
                       day_ret=round((c_d / c_prev - 1) * 100, 2),
                       day_up=day_up, intraday_up=intraday_up,
                       peak=b[j]["high"])
            # 低开后N日：相对低开日收盘的收益 & 是否收复低开日开盘 & 是否创新高
            for N in HOLDS:
                k = j + N
                if k >= len(b): rec[f"r{N}"] = None; continue
                rec[f"r{N}"] = round((b[k]["last"] / c_d - 1) * 100, 2)
                rec[f"up{N}"] = 1 if b[k]["last"] >= o_d else 0       # 收复低开日开盘价
                seg_hi = max(x["high"] for x in b[j + 1:k + 1])
                rec[f"newhigh{N}"] = 1 if seg_hi > rec["peak"] else 0  # 创出持有期新高
            rows.append(rec)
            break
    return rows

def pct(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals) * 100, 1) if vals else None

def avg(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.mean(vals), 2) if vals else None

print("扫描2026全量命中...", flush=True)
hits = scan()
print(f"全量命中(5日去重) {len(hits)} 条", flush=True)
rows = evaluate(hits)
print(f"命中后跳空低开≤{TH}% 样本 {len(rows)} 个", flush=True)
json.dump(rows, open(os.path.join(HERE, "gap_continue_rows.json"), "w", encoding="utf-8"), ensure_ascii=False)

print("\n=== 低开当日走势 ===")
print(f"  低开当日翻红收涨(收盘≥前收): {pct([r['day_up'] for r in rows])}%")
print(f"  低开高走(收盘≥开盘): {pct([r['intraday_up'] for r in rows])}%")
print(f"  低开当日平均涨跌: {avg([r['day_ret'] for r in rows])}%")

print("\n=== 低开后继续上涨概率（相对低开日收盘买入）===")
print(f"{'持有':>5}{'样本':>7}{'平均收益':>10}{'上涨概率':>10}{'收复开盘价':>12}{'创持有新高':>12}")
for N in HOLDS:
    sub = [r for r in rows if r.get(f"r{N}") is not None]
    print(f"  +{N}日{len(sub):>7}{avg([r[f'r{N}'] for r in sub]):>9.2f}%{pct([1 if r[f'r{N}']>0 else 0 for r in sub]):>9.1f}%"
          f"{pct([r[f'up{N}'] for r in sub]):>11.1f}%{pct([r[f'newhigh{N}'] for r in sub]):>11.1f}%")

print("\n=== 按低开当日走势分组（低开低走 vs 低开高走）===")
for lab, cond in [("低开低走(收盘<开盘)", lambda r: r["intraday_up"] == 0),
                  ("低开高走(收盘≥开盘)", lambda r: r["intraday_up"] == 1),
                  ("低开深跌(当日≤-5%)", lambda r: r["day_ret"] <= -5),
                  ("低开浅跌(当日>-5%)", lambda r: r["day_ret"] > -5)]:
    sub = [r for r in rows if cond(r)]
    if not sub: continue
    sub2 = [r for r in sub if r.get("r2") is not None]
    print(f"  {lab:<22} n={len(sub):4d} 低开当日{avg([r['day_ret'] for r in sub]):+6.2f}% "
          f"→ 后2日收益{avg([r['r2'] for r in sub2]):+6.2f}% 上涨概率{pct([1 if r['r2']>0 else 0 for r in sub2]):5.1f}% "
          f"创持有新高{pct([r['newhigh2'] for r in sub2]):5.1f}%")

print("\n=== 按低开深度分组 ===")
for lab, lo, hi in [("浅低开-2~-3%", -3, -2), ("中低开-3~-5%", -5, -3), ("深低开<-5%", -99, -5)]:
    sub = [r for r in rows if lo <= r["gap"] < hi]
    sub2 = [r for r in sub if r.get("r2") is not None]
    if sub2:
        print(f"  {lab:<16} n={len(sub2):4d} 后2日收益{avg([r['r2'] for r in sub2]):+6.2f}% "
              f"上涨概率{pct([1 if r['r2']>0 else 0 for r in sub2]):5.1f}%")

# 对照组：命中后窗口内无低开
nogap = []
for h in hits:
    b = CACHE.get(h["code"])
    if not b: continue
    i = h["idx"]
    if i + 11 >= len(b): continue
    has_gap = any((b[j]["open"] / b[j-1]["last"] - 1) * 100 <= TH for j in range(i+1, i+11))
    if not has_gap:
        nogap.append((b[i+3]["last"] / b[i+1]["open"] - 1) * 100)
print(f"\n=== 对照组：命中后无低开 n={len(nogap)} T+1开盘买持有2日 ===")
print(f"  平均收益{avg(nogap):+.2f}% 上涨概率{pct([1 if v>0 else 0 for v in nogap]):.1f}%")

# 飞利信12-07案例（在线补数）
print("\n=== 飞利信12-07案例（低开-2.67%当日-8%）===")
fl = [r for r in rows if r["code"] == "sz300287" and r["gap_date"] == "2026-12-07"]
if fl:
    for r in fl: print("  ", {k: r[k] for k in r if k.startswith(('gap','day','r','up','newhigh'))})
else:
    print("  飞利信12-07不在共享库窗口（共享库到12-03），需在线单独算")
