# -*- coding: utf-8 -*-
r"""高点回撤停止跟踪阈值研究（用户2026-12-07提出：飞利信从高点4.75回撤12.8%）。
问题：命中后持有期内，价格从最高点回撤多少，后续基本就没戏了、该停止跟踪？
方法：对每个2026命中样本，跟踪T+1~T+10逐日价格，找首次「收盘相对此前最高价回撤≥X%」的时点，
      统计触发后：收复前高概率、继续持有到窗口末的真实收益、触发后最大反弹。
      对X=3/5/7/8/10/12/15%做敏感性，找"收复率骤降+继续持有期望转负"的拐点。
用法：python backtest_drawdown.py
"""
import os, sys, json, statistics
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
        if last and (IDX.get(r["date"], 0) - IDX.get(last, 0)) <= 5:   # 5日去重，与线上一致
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
            # 持有窗口 T+1..T+10 逐日（T+1开盘可买）
            o1 = b[idx + 1]["open"]
            seq = [dict(date=b[j]["date"], open=b[j]["open"], close=b[j]["last"],
                        high=b[j]["high"], low=b[j]["low"]) for j in range(idx + 1, idx + 11)]
            out.append(dict(code=code, name=NAME.get(code, ""), date=d,
                            c0=b[idx]["last"], o1=o1, seq=seq))
    return dedup(out)

def analyze(rows, X):
    """返回触发样本的统计。触发=收盘相对此前最高价回撤<=-X%"""
    n_trig = 0; fwd = []; maxup = []; recover = 0; peakdd = []; at_buy = []
    for r in rows:
        peak = -1; k_trig = None; peak_at = None
        for k, z in enumerate(r["seq"]):
            peak = max(peak, z["high"])
            dd = (z["close"] / peak - 1) * 100
            if dd <= -X:
                k_trig = k; peak_at = peak; break
        if k_trig is None: continue
        n_trig += 1
        zt = r["seq"][k_trig]
        at_buy.append((zt["close"] / r["o1"] - 1) * 100)   # 触发时相对买入价已亏多少
        rest = r["seq"][k_trig + 1:]
        fwd.append((r["seq"][-1]["close"] / zt["close"] - 1) * 100)  # 继续持有到窗口末
        maxup.append((max((z["high"] for z in rest), default=zt["close"]) / zt["close"] - 1) * 100)
        recover += 1 if any(z["high"] >= peak_at for z in rest) else 0
    if not n_trig: return None
    return dict(X=X, n=n_trig, trig_rate=n_trig / len(rows) * 100,
                recover=recover / n_trig * 100,
                fwd=statistics.mean(fwd), fwd_med=statistics.median(fwd),
                fwd_win=sum(1 for v in fwd if v > 0) / n_trig * 100,
                fwd_loss5=sum(1 for v in fwd if v <= -5) / n_trig * 100,
                maxup=statistics.mean(maxup),
                at_buy=statistics.mean(at_buy))

print("扫描2026全量命中并跟踪持有期峰值...", flush=True)
rows = scan()
print(f"全量命中(5日去重) {len(rows)} 条", flush=True)
json.dump(rows, open(os.path.join(HERE, "drawdown_rows.json"), "w", encoding="utf-8"), ensure_ascii=False)

print("\n=== 从持有期最高价回撤X% → 触发后表现 ===")
print(f"{'阈值':>5}{'触发数':>7}{'触发率':>8}{'收复前高':>9}{'续持收益':>9}{'中位':>8}{'续持胜率':>9}{'续持亏>5%':>10}{'最大反弹':>9}{'触发时已亏':>11}")
for X in (3, 5, 7, 8, 10, 12, 15):
    s = analyze(rows, X)
    if s:
        print(f"{X:>4}%{s['n']:>7}{s['trig_rate']:>7.1f}%{s['recover']:>8.1f}%{s['fwd']:>8.2f}%{s['fwd_med']:>7.2f}%"
              f"{s['fwd_win']:>8.1f}%{s['fwd_loss5']:>9.1f}%{s['maxup']:>8.2f}%{s['at_buy']:>10.2f}%")

# 基准：全程未触及5%回撤的样本，继续持有到窗口末收益
base = []
for r in rows:
    peak = -1; touched = False
    for z in r["seq"]:
        peak = max(peak, z["high"])
        if (z["close"] / peak - 1) * 100 <= -5: touched = True; break
    if not touched:
        base.append((r["seq"][-1]["close"] / r["o1"] - 1) * 100)
if base:
    print(f"\n基准：全程未回撤5%的样本 n={len(base)} 持有到窗口末平均收益={statistics.mean(base):.2f}% "
          f"胜率={sum(1 for v in base if v>0)/len(base)*100:.1f}%")

# 飞利信案例定位
fx = [r for r in rows if r["code"] == "sz300287" and r["date"] == "2026-11-27"]
if not fx:
    # 命中台账口径：直接构造
    b = CACHE.get("sz300287", [])
    idx = [k for k, z in enumerate(b) if z["date"] == "2026-11-27"]
    if idx:
        i = idx[0]; seq = [dict(date=b[j]["date"], high=b[j]["high"], close=b[j]["last"])
                           for j in range(i + 1, len(b))]
        peak = -1
        print("\n=== 飞利信11-27命中后逐日峰值回撤 ===")
        for z in seq:
            peak = max(peak, z["high"])
            dd = (z["close"] / peak - 1) * 100
            print(f"  {z['date']} 收{z['close']:.2f} 峰值{peak:.2f} 回撤{dd:+.2f}%")
