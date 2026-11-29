# -*- coding: utf-8 -*-
r"""
放量过猛硬门槛(vol_x<3.5) 效果回测（2026全年）
单次扫描：关闭 vol_x 门槛得到全量命中，再按 oya_vol_x 分留存/剔除两组对比。
同时验证门槛在「首日突破约束已开启」的新模型之上叠加的效果。
用法：python backtest_volx_gate.py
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
CODES = list(CACHE.keys())
MAXVX = O.PARAMS["max_vol_x"]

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

def scan():
    """关闭 vol_x 门槛扫全量命中，记录 vol_x 与各收益"""
    p = dict(O.PARAMS); p["max_vol_x"] = 99   # 关闭门槛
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
            c0 = b[idx]["last"]; o1 = b[idx+1]["open"]
            seg5 = b[idx+1:idx+6]; seg10 = b[idx+1:idx+11] if idx+11 <= len(b) else seg5
            g5 = (max(x["high"] for x in seg5)/c0-1)*100
            g10 = (max(x["high"] for x in seg10)/c0-1)*100
            r5 = (b[idx+5]["last"]/c0-1)*100
            r10 = (b[idx+10]["last"]/o1-1)*100 if idx+11 <= len(b) else None
            nxtr = (b[idx+1]["last"]/c0-1)*100
            out.append(dict(code=code, name=NAME.get(code,""), date=d,
                            vx=ev["oya_vol_x"], g5=round(g5,2), g10=round(g10,2),
                            r5=round(r5,2), r10=(round(r10,2) if r10 is not None else None),
                            nxtr=round(nxtr,2), crash=1 if nxtr<=-8 else 0))
    return dedup(out)

def stat(rows, label):
    if not rows: return None
    g5 = [x["g5"] for x in rows]; g10 = [x["g10"] for x in rows]; r5 = [x["r5"] for x in rows]
    r10 = [x["r10"] for x in rows if x["r10"] is not None]
    return dict(label=label, n=len(rows),
                g5=round(statistics.mean(g5),2), g10=round(statistics.mean(g10),2),
                hit10=round(sum(1 for v in g10 if v>10)/len(g10)*100,1),
                r5=round(statistics.mean(r5),2),
                r10=round(statistics.mean(r10),2) if r10 else None,
                win=round(sum(1 for v in r5 if v>0)/len(r5)*100,1),
                crash=round(sum(x["crash"] for x in rows)/len(rows)*100,1))

print(f"扫描全量命中（门槛关闭，MAXVX对照={MAXVX}）...", flush=True)
allrows = scan()
print(f"全量命中 {len(allrows)} 条", flush=True)

keep = [x for x in allrows if x["vx"] < MAXVX]
drop = [x for x in allrows if x["vx"] >= MAXVX]
s_all = stat(allrows, f"修复前(无vol_x门槛)")
s_keep = stat(keep, f"修复后(vol_x<{MAXVX})")
s_drop = stat(drop, f"被剔除(vol_x>={MAXVX})")

print("\n=== vol_x 硬门槛效果对比（首推去重口径）===")
for s in (s_all, s_keep, s_drop):
    print(f"  {s['label']:<22} n={s['n']:4d} g5={s['g5']}% g10={s['g10']}% g10>10%={s['hit10']}% "
          f"r5={s['r5']}% r10={s['r10']}% 次日暴跌={s['crash']}%")

# 显著性
a = [x["g10"] for x in keep]; b = [x["g10"] for x in drop]
if len(b) > 2:
    t = (statistics.mean(a)-statistics.mean(b))/math.sqrt(statistics.stdev(a)**2/len(a)+statistics.stdev(b)**2/len(b))
    print(f"\n  g10 t检验: t={t:+.2f} ({'显著' if abs(t)>1.96 else '不显著'})")
# 次日暴跌率 z 检验
p1 = sum(x["crash"] for x in drop)/len(drop); p2 = sum(x["crash"] for x in keep)/len(keep)
pool = (p1*len(drop)+p2*len(keep))/(len(drop)+len(keep))
se = math.sqrt(pool*(1-pool)*(1/len(drop)+1/keep.__len__()))
z = (p1-p2)/se
print(f"  次日暴跌率: {p1*100:.1f}% vs {p2*100:.1f}%  z={z:+.2f} ({'极显著' if abs(z)>2.58 else '显著' if abs(z)>1.96 else '不显著'})")

# 误杀牛股核查
bulls = [x for x in drop if x["g10"] > 30]
print(f"\n  被剔除中的中线牛股(g10>30%): {len(bulls)}只")
for x in sorted(bulls, key=lambda x:-x["g10"])[:8]:
    print(f"    {x['name']}({x['code']}) {x['date']} vol_x={x['vx']} g10={x['g10']}%")

json.dump(keep, open(os.path.join(HERE,"volx_keep.json"),"w",encoding="utf-8"), ensure_ascii=False)
json.dump(drop, open(os.path.join(HERE,"volx_removed.json"),"w",encoding="utf-8"), ensure_ascii=False)
print("\n已落盘 volx_keep.json / volx_removed.json")
