#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
破位提示日次日「阴包阳」后续走势回测
=====================================
用户提问：风光股份12-3提示日大阳线(+9.2%)，12-4大阴线回吐(-8%)，
         这种"阴包阳/大阴吞阳"后续怎么走？

口径：
  - 信号 = run.py detect 的破位收复日(sig_day)，2026年。
  - 提示日必须是阳线(close>open)；次日T+1必须是阴线(close<open)。
  - 分三个口径判定阴包阳：
      严格: T+1开盘>=提示日收盘 且 T+1收盘<=提示日开盘 (阴线实体完全包住阳线实体)
      实体吞没>=100%: 阴线实体长度 >= 阳线实体长度(不论开收位置)
      实体吞没>=80%: 阴线实体 >= 阳线实体*0.8 (风光股份属这档)
  - 后续收益(实盘口径: T+1收盘买 / T+2开盘买，买入次日起算卖):
      d2/d3/d5/d10收盘相对买入价收益、胜率；
      反包概率: 买入后N日内最高收盘 >= 阴线开盘价(回到起跌点)。
  - 对照组: 次日收阴但未达吞没80% 的样本。
"""
import sys, os, json, time, statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,HERE)
import scan, importlib.util
spec=importlib.util.spec_from_file_location("pw",os.path.join(HERE,"run.py"))
pw=importlib.util.module_from_spec(spec); spec.loader.exec_module(pw)
YEAR_START="2026-01-01"

def worker(stock):
    sym=stock["symbol"]; name=stock.get("name","")
    d=scan.fetch_kline(sym,use_cache=True)
    if not d or len(d)<130: return []
    for x in d:
        for k in ("open","high","low","close","volume"):
            try: x[k]=float(x[k])
            except: return []
    try: evs=pw.detect(pw._norm(d))
    except Exception: return []
    if not evs: return []
    idxmap={b["day"]:i for i,b in enumerate(d)}
    rows=[]
    for e in evs:
        sd=e["sig_day"]
        if sd<YEAR_START: continue
        i=idxmap.get(sd)
        if i is None or i+10>=len(d): continue
        sig=d[i]; t1=d[i+1]
        sig_body=sig["close"]-sig["open"]
        t1_body=t1["open"]-t1["close"]   # 阴线实体(正=阴)
        if sig_body<=0 or t1_body<=0: continue   # 提示日阳线 + 次日阴线
        engulf=t1_body/sig_body
        strict = (t1["open"]>=sig["close"] and t1["close"]<=sig["open"])
        # 后续收益: T+1收盘买 / T+2开盘买
        def fwd(buy_idx,buy,N):
            sell=buy_idx+N
            if sell>=len(d): return None
            return d[sell]["close"]/buy-1
        def rebound(buy_idx,buy,N,ref):
            seg=d[buy_idx+1:buy_idx+N+1]
            if not seg: return None
            return 1 if max(x["close"] for x in seg)>=ref else 0
        rows.append({
            "code":sym,"name":name,"sig_day":sd,
            "sig_body":round(sig_body/sig["open"]*100,2),
            "t1_body":round(t1_body/t1["open"]*100,2),
            "engulf":round(engulf,2),"strict":strict,
            "t1_close":round(t1["close"],2),
            # T+1收盘买
            "c2":fwd(i+1,t1["close"],1),"c3":fwd(i+1,t1["close"],2),
            "c5":fwd(i+1,t1["close"],4),"c10":fwd(i+1,t1["close"],9),
            # T+2开盘买
            "o2":fwd(i+2,d[i+2]["open"],0),
            "o3":fwd(i+2,d[i+2]["open"],1),"o5":fwd(i+2,d[i+2]["open"],3),
            "o10":fwd(i+2,d[i+2]["open"],8),
            # 反包(T+1收盘买后N日内收盘回到阴线开盘)
            "rb5":rebound(i+1,t1["close"],4,t1["open"]),
            "rb10":rebound(i+1,t1["close"],9,t1["open"]),
        })
    return rows

def agg(vals):
    v=[x for x in vals if x is not None]
    if not v: return None
    return (len(v),round(statistics.mean(v)*100,2),
            round(sum(1 for x in v if x>0)/len(v)*100,1))

def show(label,grp):
    print("\n### %s (n=%d)"%(label,len(grp)))
    for k in ["c2","c3","c5","c10","o3","o5","o10"]:
        a=agg([r[k] for r in grp])
        if a: print("  %-4s 均%+6.2f%% 胜率%5.1f%% (n=%d)"%(k,a[1],a[2],a[0]))
    for k in ["rb5","rb10"]:
        a=agg([r[k] for r in grp])
        if a: print("  %-4s 反包概率%5.1f%% (n=%d)"%(k,a[1],a[0]))

def main():
    t0=time.time(); stocks=scan.get_stocklist()
    print("全市场",len(stocks),flush=True)
    allrows=[]
    with ThreadPoolExecutor(max_workers=32) as ex:
        futs={ex.submit(worker,s):s for s in stocks}
        for n,f in enumerate(as_completed(futs),1):
            try: allrows.extend(f.result())
            except Exception: pass
            if n%1500==0: print("  进度",n,"/",len(stocks),"阴样本",len(allrows),flush=True)
    seen=set(); uniq=[]
    for r in allrows:
        k=(r["code"],r["sig_day"])
        if k in seen: continue
        seen.add(k); uniq.append(r)
    print("次日收阴样本:",len(uniq),"耗时",round(time.time()-t0,1),flush=True)

    strict=[r for r in uniq if r["strict"]]
    ge100=[r for r in uniq if r["engulf"]>=1.0]
    ge80=[r for r in uniq if r["engulf"]>=0.8]
    ctrl=[r for r in uniq if r["engulf"]<0.8]
    print("\n严格阴包阳:%d 实体吞没>=100%%:%d >=80%%:%d 对照(吞没<80%%):%d"%(
        len(strict),len(ge100),len(ge80),len(ctrl)),flush=True)
    show("严格阴包阳(完全包住)",strict)
    show("实体吞没>=100%",ge100)
    show("实体吞没>=80%(风光所在档)",ge80)
    show("对照:阴线吞没<80%",ctrl)
    show("全部次日收阴",uniq)

    # 风光股份位置
    print("\n=== 风光股份12-3提示日 ===",flush=True)
    for r in uniq:
        if "301100" in r["code"] and r["sig_day"]=="2026-12-03":
            print(json.dumps(r,ensure_ascii=False),flush=True)

    out=os.path.join(HERE,"state","yinbao_yang_backtest.json")
    json.dump({"total":len(uniq),"strict":len(strict),"ge80":len(ge80),"signals":uniq},
              open(out,"w"),ensure_ascii=False,indent=1)
    print("\n明细已存",out,flush=True)

if __name__=="__main__": main()
