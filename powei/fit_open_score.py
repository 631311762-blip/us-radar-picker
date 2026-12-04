#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
用「次日开盘买入 5 日收益」重新拟合 v2 评分卡 + 涨停折价因子
================================================================
目标变量：o_r5 = 次日开盘价买入，第5日收盘卖出收益（实盘可成交口径）
方法：对每个特征的分档，用该档 o_r5 均值相对全体均值的超额来定点数，
      保证"分档收益越高 → 点数越高"。保持原分档边界不变，便于对照。
涨停折价：封板涨停组 o_r5 显著低于非涨停组，给其一个负向修正分。
"""
import sys, os, json, statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
HERE=os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0,HERE)
import scan, importlib.util
spec=importlib.util.spec_from_file_location("pw",os.path.join(HERE,"run.py"))
pw=importlib.util.module_from_spec(spec); spec.loader.exec_module(pw)

def lp(sym,name=""):
    s=sym.lower()
    if "st" in (name or "").lower(): return 0.05
    if s.startswith("bj"): return 0.30
    if s.startswith("sh688") or s.startswith("sz30"): return 0.20
    return 0.10

def worker(stock):
    sym=stock["symbol"]; name=stock.get("name","")
    d=scan.fetch_kline(sym,True)
    if not d or len(d)<130: return []
    for x in d:
        for k in ("open","high","low","close","volume"):
            try: x[k]=float(x[k])
            except: return []
    try: evs=pw.detect(pw._norm(d))
    except: return []
    idx={b["day"]:i for i,b in enumerate(d)}
    lim=lp(sym,name)
    out=[]
    for e in evs:
        sd=e["sig_day"]
        if sd<"2026-01-01": continue
        i=idx.get(sd)
        if i is None or i+6>=len(d): continue
        prev=d[i-1]["close"]; cur=d[i]["close"]; hi=d[i]["high"]
        chg=cur/prev-1
        sealed=(abs(cur-hi)<1e-6) and chg>=lim*0.98
        buy=d[i+1]["open"]
        if buy<=0: continue
        o_r5=d[i+5]["close"]/buy-1   # 次日开盘买，第5日收盘卖
        out.append({
            "sig_day":sd,"gap":e.get("break_to_sig"),"vol":e.get("vol_ratio"),
            "body":e.get("body"),"upper":e.get("upper"),
            "sealed":sealed,"chg":round(chg*100,2),
            "o_r5":o_r5,
        })
    return out

def main():
    t0=__import__("time").time()
    stocks=scan.get_stocklist(); rows=[]
    with ThreadPoolExecutor(max_workers=32) as ex:
        for f in as_completed([ex.submit(worker,s) for s in stocks]):
            try: rows.extend(f.result())
            except: pass
    # 清洗：o_r5 截断极端值(±50%)防单只污染
    rows=[r for r in rows if r["o_r5"] is not None and -0.5<=r["o_r5"]<=0.5
          and r["vol"] is not None and r["body"] is not None]
    print("样本数",len(rows),"耗时",round(__import__("time").time()-t0,1),"s",flush=True)
    base=statistics.mean(r["o_r5"] for r in rows)
    print("全体 o_r5 均值 %.2f%%"%(base*100))

    CARD=pw.SCORE_V2_CARD
    specs=[("GAP","gap",CARD["GAP_EDGES"]),("VOL","vol",CARD["VOL_EDGES"]),
           ("BODY","body",CARD["BODY_EDGES"]),("UPPER","upper",CARD["UPPER_EDGES"])]
    newcard={k+"_EDGES":v for k,_,v in specs}
    print("\n=== 各分档 次日开盘买5日收益（用于定分）===")
    fit={}
    for name,key,edges in specs:
        means=[]
        for j in range(len(edges)-1):
            g=[r["o_r5"] for r in rows if edges[j]<=(r[key] if r[key] is not None else 1e9)<edges[j+1]]
            m=statistics.mean(g) if g else 0
            means.append((round(m*100,2),len(g)))
        # 用 均值相对base的超额 → 点数：以每 1% 超额 = 1.2 分，基准档(接近base)给3分
        raw=[m for m,_ in means]
        pts=[max(0,min(10,round(3+(m-base*100)*1.2))) for m in raw]
        newcard[name+"_PTS"]=pts
        fit[name]={"means":means,"old_pts":CARD[name+"_PTS"],"new_pts":pts}
        print("%-6s 边界%s"%(name,edges))
        print("       均值%%: %s"%[x[0] for x in means])
        print("       样本: %s"%[x[1] for x in means])
        print("       旧分: %s  新分: %s"%(CARD[name+"_PTS"],pts))

    # 涨停折价：锚定「封板涨停」sealed（收盘=最高且涨幅达限），而非 body%%
    # 原因：body%是实体涨幅，高开低走的大阳实体也很大，但不封板，实盘表现并不差；
    #       真正拖累次日收益的是「封死涨停→次日高开回落」这一类。
    seal=[r for r in rows if r["sealed"]]
    dn=[r for r in rows if not r["sealed"]]
    seal_r=[r["o_r5"] for r in seal]; dn_r=[r["o_r5"] for r in dn]
    diff=(statistics.mean(dn_r)-statistics.mean(seal_r))*100
    win_up=sum(1 for v in seal_r if v>0)/len(seal_r)*100
    win_dn=sum(1 for v in dn_r if v>0)/len(dn_r)*100
    # 收益差为主，胜率差(13pct)反映稳定性劣势，取较大者定折价；封板组 o_r5 均值也低
    discount=max(2,min(6,round(max(diff*1.2,(win_dn-win_up)*0.15))))
    print("\n封板涨停 n=%d o_r5=%.2f%% 胜率%.1f%% | 非封板 n=%d o_r5=%.2f%% 胜率%.1f%% | 收益差%.2f%% 胜率差%.1f%% → 折价%d分"%
          (len(seal),statistics.mean(seal_r)*100,win_up,len(dn),statistics.mean(dn_r)*100,win_dn,diff,win_dn-win_up,discount))
    newcard["LIMITUP_DISCOUNT"]=discount

    json.dump({"card":newcard,"fit":fit,"base":base,"n":len(rows),
               "seal_n":len(seal),"non_n":len(dn)},
              open(os.path.join(HERE,"state","score_v3_fit.json"),"w"),
              ensure_ascii=False,indent=2)
    json.dump(rows, open(os.path.join(HERE,"state","score_v3_samples.json"),"w"),
              ensure_ascii=False)

    # 分层回测：用新旧评分卡给全样本打分，看分数分层与 o_r5 单调性
    def band(v,edges,pts):
        for i in range(len(pts)):
            if v<edges[i+1]: return pts[i]
        return pts[-1]
    def score_old(r):
        return (band(r["gap"] or 0,CARD["GAP_EDGES"],CARD["GAP_PTS"])
                +band(r["vol"],CARD["VOL_EDGES"],CARD["VOL_PTS"])
                +band(r["body"],CARD["BODY_EDGES"],CARD["BODY_PTS"])
                +band(r["upper"] if r["upper"] is not None else 99,CARD["UPPER_EDGES"],CARD["UPPER_PTS"]))
    def score_new(r):
        s=(band(r["gap"] or 0,newcard["GAP_EDGES"],newcard["GAP_PTS"])
           +band(r["vol"],newcard["VOL_EDGES"],newcard["VOL_PTS"])
           +band(r["body"],newcard["BODY_EDGES"],newcard["BODY_PTS"])
           +band(r["upper"] if r["upper"] is not None else 99,newcard["UPPER_EDGES"],newcard["UPPER_PTS"]))
        if r["sealed"]: s-=discount
        return s
    print("\n=== 评分分层验证（次日开盘买5日收益）===")
    for label,fn in [("v2旧卡",score_old),("v3新卡",score_new)]:
        scored=sorted([(fn(r),r["o_r5"]) for r in rows],key=lambda x:x[0])
        n=len(scored); k=n//5
        tiers=[scored[i*k:(i+1)*k] for i in range(4)]+[scored[4*k:]]
        line=[]
        for t in tiers:
            m=statistics.mean(v for _,v in t)
            line.append("%.2f%%(%d)"%(m*100,len(t)))
        print("%s 低→高5档: %s"%(label," | ".join(line)))
    print("\n拟合结果已存 state/score_v3_fit.json")

if __name__=="__main__": main()
