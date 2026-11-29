# -*- coding: utf-8 -*-
r"""
首日突破约束 修复前后对比回测（2026全年）
修复：提示日必须是试盘后首次放量站上压力线的日子，剔除已突破后的第二波赶顶。
用法：python backtest_firstbreak.py
"""
import os, sys, json, statistics
from collections import defaultdict
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,HERE)
import oya_model as O
import datafetch

CACHE=datafetch.load_market_cache(count=520)
NAME={}
for f in ("predictions.json","score_features.json","top5_first.json"):
    p=os.path.join(HERE,f)
    if os.path.exists(p):
        for d in json.load(open(p,encoding="utf-8")):
            if d.get("code") and d.get("name"): NAME.setdefault(d["code"],d["name"])
_up=os.path.join(HERE,"universe_cache.json")
if os.path.exists(_up):
    for s in json.load(open(_up,encoding="utf-8"))["stocks"]:
        if s.get("code"): NAME[s["code"]]=s["name"]
CODES=list(CACHE.keys())

def dedup(records):
    records=sorted(records,key=lambda x:(x["code"],x["date"]))
    ref=max((b for b in CACHE.values() if b),key=lambda b:len(b))
    IDX={z["date"]:i for i,z in enumerate(ref)}
    seen,out={},[]
    for r in records:
        last=seen.get(r["code"])
        if last and (IDX.get(r["date"],0)-IDX.get(last,0))<=30: continue
        seen[r["code"]]=r["date"]; out.append(r)
    return out

def scan(first_break):
    p=dict(O.PARAMS); p["require_first_break"]=first_break
    out=[]
    for code,b in CACHE.items():
        if not b or len(b)<200: continue
        ma=O.volma20(b)
        for idx in range(60,len(b)-1):
            d=b[idx]["date"]
            if d<"2026-01-01" or idx+5>=len(b): continue
            try: ev=O.detect(code,b,idx,p,ma)
            except: ev=None
            if not ev: continue
            c0=b[idx]["last"]
            g5=(max(x["high"] for x in b[idx+1:idx+6])/c0-1)*100
            stop=b[idx]["low"]*0.96; sell=None
            for j in range(idx+1,idx+6):
                if b[j]["last"]<stop: sell=b[j]["last"]; break
            r5=((sell if sell else b[idx+5]["last"])/c0-1)*100
            out.append(dict(code=code,name=NAME.get(code,""),date=d,g5=round(g5,2),r5=round(r5,2)))
    return dedup(out)

def stat(rows,label):
    g=[x["g5"] for x in rows]; r=[x["r5"] for x in rows]
    return dict(label=label,n=len(rows),g5=round(statistics.mean(g),2),
                hit10=round(sum(1 for v in g if v>10)/len(g)*100,1),
                r5=round(statistics.mean(r),2),win=round(sum(1 for v in r if v>0)/len(r)*100,1))

print("扫描修复前（无首日约束）...",flush=True)
old=scan(False)
print("扫描修复后（有首日约束）...",flush=True)
new=scan(True)
so,sn=stat(old,"修复前"),stat(new,"修复后")
print("\n=== 修复前后整体对比（首推去重）===")
for s in (so,sn):
    print(f"  {s['label']}: n={s['n']} g5={s['g5']}% hit10={s['hit10']}% r5={s['r5']}% 胜率={s['win']}%")

# 被剔除的样本表现
newset={(x["code"],x["date"]) for x in new}
removed=[x for x in old if (x["code"],x["date"]) not in newset]
sr=stat(removed,"被剔除样本")
print(f"  {sr['label']}: n={sr['n']} g5={sr['g5']}% hit10={sr['hit10']}% r5={sr['r5']}% 胜率={sr['win']}%")

# 有方科技是否还在
print("\n有方科技(sh688159) 1-30 是否还在修复后名单:", any(x['code']=='sh688159' and x['date']=='2026-01-30' for x in new))
json.dump(new,open(os.path.join(HERE,"firstbreak_new.json"),"w",encoding="utf-8"),ensure_ascii=False)
json.dump(removed,open(os.path.join(HERE,"firstbreak_removed.json"),"w",encoding="utf-8"),ensure_ascii=False)
