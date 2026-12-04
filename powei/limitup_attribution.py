#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
归因分析：破位提示日「涨停 vs 非涨停」的后续收益对比
================================================================
问题：用户观察到破位提示日很多是涨停股，怀疑高收益全靠涨停股贡献，
      非涨停股收益反而没那么好。本脚本回溯 2026 年全市场信号验证。

口径：
  - 用 run.py 的权威 detect（与推送一致），全市场 5578 只。
  - 信号 = 2026-01-01 起、收复日(sig_day)在 2026 年的破位收复事件。
  - 涨停判定：提示日(sig_day) 涨幅 >= 阈值 且 收盘==当日最高(封板)。
      主板 10%、创业板/科创板 20%、北交所 30%（按代码前缀）。
      另记录「准涨停」(涨幅≥阈值*0.9 但未必封板) 做稳健性对照。
  - 收益基准（2026-12-04 统一为实盘严格口径，与 fit_open_score.py 的 o_r5 一致）：
      * 买入价 = 提示日后【次日开盘价】 d[i+1]["open"]（实盘可成交，非收盘价）；
      * 当天不能同时买卖（T+1）：卖出/计收益最早从买入次日 d[i+2] 起；
      * o3/o5/o10/o20 = 第3/5/10/20日【收盘】/买入价 - 1；
      * pk5/pk10/pk20 = 买入次日起到窗口末的【每日收盘价最大值】/买入价 - 1
        （不再用 high，杜绝"买入当天按最高价卖出"的高估）；
      * 胜率 = 正收益占比。
  - 无未来函数：所有收益均为买入日及之后的数据。
"""
import sys, os, json, time, statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scan, importlib.util

# 用 run.py 的权威 detect
spec = importlib.util.spec_from_file_location("pw", os.path.join(HERE,"run.py"))
pw = importlib.util.module_from_spec(spec); spec.loader.exec_module(pw)

YEAR_START = "2026-01-01"

def limit_pct(symbol, name=""):
    s = symbol.lower()
    if "st" in (name or "").lower(): return 0.05
    if s.startswith("bj"): return 0.30
    if s.startswith("sh688") or s.startswith("sz30"): return 0.20
    return 0.10

def worker(stock):
    sym = stock["symbol"]; name = stock.get("name","")
    d = scan.fetch_kline(sym, use_cache=True)
    if not d or len(d) < 130: return []
    for x in d:
        for k in ("open","high","low","close","volume"):
            try: x[k]=float(x[k])
            except: return []
    try:
        evs = pw.detect(pw._norm(d))
    except Exception:
        return []
    if not evs: return []
    idxmap = {b["day"]: i for i,b in enumerate(d)}
    lp = limit_pct(sym, name)
    rows=[]
    for e in evs:
        sd = e["sig_day"]
        if sd < YEAR_START: continue
        i = idxmap.get(sd)
        if i is None or i < 1: continue
        prev = d[i-1]["close"]; cur = d[i]["close"]; hi = d[i]["high"]
        chg = cur/prev - 1
        sealed = (abs(cur-hi) < 1e-6) and (chg >= lp*0.98)   # 封板涨停
        near = chg >= lp*0.90                                 # 准涨停(含封板)
        # 严格口径：次日开盘买入；买入当天不能卖，最早买入次日卖出
        if i + 1 >= len(d):
            continue
        buy = d[i+1]["open"]
        if buy <= 0:
            continue
        def fwd(n):
            j = min(i+n, len(d)-1)
            return (d[j]["close"]/buy - 1) if j >= i+2 else None
        def peak(n):
            # 买入次日起(d[i+2])到窗口末的每日收盘最大值；不含买入当天
            seg = d[i+2:i+n+1]
            return (max(x["close"] for x in seg)/buy - 1) if seg else None
        rows.append({
            "code":sym,"name":name,"sig_day":sd,"chg":round(chg*100,2),
            "limit_pct":round(lp*100,1),"sealed":sealed,"near":near,
            "vol_ratio":e.get("vol_ratio"),"gap":e.get("break_to_sig"),
            "buy":round(buy,2),
            "r3":fwd(3),"r5":fwd(5),"r10":fwd(10),"r20":fwd(20),
            "pk5":peak(5),"pk10":peak(10),"pk20":peak(20),
            "support":e.get("support"),"age":e.get("age"),
        })
    return rows

def agg(rows, key):
    vals=[r[key] for r in rows if r.get(key) is not None]
    if not vals: return None
    up=sum(1 for v in vals if v>0)
    return {"n":len(vals), "mean":round(statistics.mean(vals)*100,2),
            "median":round(statistics.median(vals)*100,2),
            "win":round(up/len(vals)*100,1)}

def main():
    t0=time.time()
    stocks=scan.get_stocklist()
    print("全市场股票:",len(stocks),flush=True)
    allrows=[]
    with ThreadPoolExecutor(max_workers=32) as ex:
        futs={ex.submit(worker,s):s for s in stocks}
        for n,f in enumerate(as_completed(futs),1):
            try: allrows.extend(f.result())
            except Exception: pass
            if n%1000==0: print("  进度",n,"/",len(stocks),"信号累计",len(allrows),flush=True)
    # 去重(同code同sig_day)
    seen=set(); uniq=[]
    for r in allrows:
        k=(r["code"],r["sig_day"])
        if k in seen: continue
        seen.add(k); uniq.append(r)
    print("2026年信号总数:",len(uniq),"耗时",round(time.time()-t0,1),"s",flush=True)

    g_seal=[r for r in uniq if r["sealed"]]
    g_near=[r for r in uniq if r["near"] and not r["sealed"]]
    g_non=[r for r in uniq if not r["near"]]
    print("\n=== 分组规模 ===")
    print("封板涨停:",len(g_seal)," 准涨停(未封板):",len(g_near)," 非涨停:",len(g_non),
          " 涨停占比(封板):",round(len(g_seal)/len(uniq)*100,1),"%",flush=True)

    def report(label,grp):
        print("\n### %s (n=%d)"%(label,len(grp)))
        for k in ["r3","r5","r10","r20","pk5","pk10","pk20"]:
            a=agg(grp,k)
            if a: print("  %-5s 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%% (n=%d)"%
                        (k,a["mean"],a["median"],a["win"],a["n"]))
    report("封板涨停组",g_seal)
    report("准涨停未封板组",g_near)
    report("非涨停组",g_non)
    report("全部信号",uniq)

    out=os.path.join(HERE,"state","limitup_attribution_2026.json")
    json.dump({"total":len(uniq),"sealed":len(g_seal),"near":len(g_near),"non":len(g_non),
               "signals":uniq}, open(out,"w"), ensure_ascii=False, indent=1)
    print("\n明细已存:",out,flush=True)

if __name__=="__main__":
    main()
