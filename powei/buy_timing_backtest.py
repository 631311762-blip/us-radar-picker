#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
最优买入时点回溯：提示日后两天内(T+1/T+2)何时买入收益最高
================================================================
用户口径（2026-12-04）：
  - 提示日(sig_day=收复日)当天不能买，买点只能在提示日后两天：T+1 / T+2。
  - 四个候选买点：T+1开盘 / T+1收盘 / T+2开盘 / T+2收盘。
  - 提示日收盘只作基准价(base)，不参与买入。
  - 严格 T+1：买入当天不能卖，卖出/收益从买入次日起算。

分析三块：
  A. 四个买点配对比较：同一批信号各自在四个买点的 r3/r5/r10/r20、峰值收益、胜率——
     配对消除样本差异，直接看"哪个时点买收益最高"。
  B. D1/D2 变动分档：按提示日后第1天(D1)的开盘缺口/收阴收阳/量能分档，
     看各档下四个买点谁更优——回答"什么形态该在哪天买"。
  C. 高收益样本归因：取峰值收益 top 20% 样本，统计其 D1/D2 路径特征，
     归纳最佳买入节奏。

数据源：scan 缓存(5500只日线) + run.py 权威 detect，与每日推送一致。
"""
import sys, os, json, time, statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scan, importlib.util
spec = importlib.util.spec_from_file_location("pw", os.path.join(HERE,"run.py"))
pw = importlib.util.module_from_spec(spec); spec.loader.exec_module(pw)

YEAR_START = "2026-01-01"
HOLD = [3, 5, 10, 20]

def limit_pct(symbol, name=""):
    s = symbol.lower()
    if "st" in (name or "").lower(): return 0.05
    if s.startswith("bj"): return 0.30
    if s.startswith("sh688") or s.startswith("sz30"): return 0.20
    return 0.10

def buy_metrics(d, buy_idx, buy):
    """给定买点索引与买入价，算各持有期收益与峰值(买入次日起,当天不能卖)。"""
    n = len(d)
    out = {}
    if buy <= 0:
        return None
    for N in HOLD:
        sell = buy_idx + N
        if sell >= n:
            out["r%d"%N] = None
            out["pk%d"%N] = None
            continue
        out["r%d"%N] = d[sell]["close"]/buy - 1
        seg = d[buy_idx+1:sell+1]  # 买入次日起,不含买入当天(T+1)
        out["pk%d"%N] = (max(x["close"] for x in seg)/buy - 1) if seg else None
    return out

def day_move(d, i, base):
    """提示日后某日的变动：相对前收的日涨跌 + 相对提示日收盘base的位置。"""
    if i >= len(d): return None
    prev = d[i-1]["close"]
    b = d[i]
    op_gap = b["open"]/prev - 1            # 当日开盘缺口(相对前收)
    chg = b["close"]/prev - 1              # 当日涨跌(相对前收)
    close_vs_base = b["close"]/base - 1    # 相对提示日收盘
    low_vs_base = b["low"]/base - 1
    high_vs_base = b["high"]/base - 1
    body = abs(b["close"]-b["open"])
    upper = b["high"] - max(b["open"], b["close"])
    return {
        "day": b["day"],
        "open_gap": round(op_gap*100,2),
        "chg": round(chg*100,2),
        "close_vs_base": round(close_vs_base*100,2),
        "low_vs_base": round(low_vs_base*100,2),
        "high_vs_base": round(high_vs_base*100,2),
        "is_green": b["close"] < b["open"],
        "upper_ratio": round(upper/b["open"]*100,2) if b["open"] else 0,
        "amp": round((b["high"]-b["low"])/prev*100,2),
        "vol": round(b["volume"],0),
    }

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
        if i is None or i+2 >= len(d): continue   # 必须能覆盖 T+2 买点
        base = d[i]["close"]
        prev = d[i-1]["close"]
        chg = base/prev - 1
        sealed = (abs(base-d[i]["high"])<1e-6) and (chg >= lp*0.98)
        sig_vol = d[i]["volume"]

        # 四个买点（提示日不可买）
        candidates = {
            "t1o": (i+1, d[i+1]["open"]),
            "t1c": (i+1, d[i+1]["close"]),
            "t2o": (i+2, d[i+2]["open"]),
            "t2c": (i+2, d[i+2]["close"]),
        }
        buys={}
        ok=True
        for tag,(bi,buy) in candidates.items():
            m = buy_metrics(d, bi, buy)
            if m is None: ok=False; break
            m["buy"]=round(buy,2)
            buys[tag]=m
        if not ok: continue

        # D1/D2 变动 + 量比(相对提示日量)
        d1 = day_move(d, i+1, base)
        d2 = day_move(d, i+2, base)
        if not d1 or not d2: continue
        d1["vol_ratio"] = round(d[i+1]["volume"]/sig_vol,2) if sig_vol else None
        d2["vol_ratio"] = round(d[i+2]["volume"]/sig_vol,2) if sig_vol else None

        rows.append({
            "code":sym,"name":name,"sig_day":sd,
            "base":round(base,2),"chg":round(chg*100,2),"sealed":sealed,
            "vol_ratio":e.get("vol_ratio"),"gap":e.get("break_to_sig"),
            "d1":d1,"d2":d2,"buys":buys,
        })
    return rows

def agg(vals, scale=100):
    """scale=100: 输入是小数(如buy_metrics的r5), 转成百分数显示;
       scale=1: 输入已是百分数(如day_move的chg/open_gap, 写入时已*100), 直接显示。"""
    v=[x for x in vals if x is not None]
    if not v: return None
    return {"n":len(v),"mean":round(statistics.mean(v)*scale,2),
            "median":round(statistics.median(v)*scale,2),
            "win":round(sum(1 for x in v if x>0)/len(v)*100,1)}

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
    seen=set(); uniq=[]
    for r in allrows:
        k=(r["code"],r["sig_day"])
        if k in seen: continue
        seen.add(k); uniq.append(r)
    print("2026年可用信号:",len(uniq),"耗时",round(time.time()-t0,1),"s",flush=True)

    TAGS=["t1o","t1c","t2o","t2c"]
    LABEL={"t1o":"T+1开盘","t1c":"T+1收盘","t2o":"T+2开盘","t2c":"T+2收盘"}

    # ===== A. 四买点配对比较 =====
    print("\n===== A. 四个买点配对比较（同一批信号 n=%d）====="%len(uniq),flush=True)
    print("%-10s %-28s %-28s %-28s"%("买点","r3(均/胜)","r5(均/胜)","r10(均/胜)"),flush=True)
    summary={}
    for tag in TAGS:
        summary[tag]={}
        cells=[]
        for N in [3,5,10,20]:
            a=agg([r["buys"][tag]["r%d"%N] for r in uniq])
            summary[tag]["r%d"%N]=a
            if N in [3,5,10]:
                cells.append("%+6.2f%%/%4.1f%%"%(a["mean"],a["win"]))
        print("%-10s %-28s %-28s %-28s"%(LABEL[tag],cells[0],cells[1],cells[2]),flush=True)
    print("\n--- 峰值收益 pk10（买入次日起到+10日收盘最高，当天不能卖）---",flush=True)
    for tag in TAGS:
        a=agg([r["buys"][tag]["pk10"] for r in uniq])
        summary[tag]["pk10"]=a
        print("  %-8s 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%%"%(LABEL[tag],a["mean"],a["median"],a["win"]),flush=True)
    # 最优买点分布（按 r5）
    print("\n--- 每个信号 r5 最高的买点分布 ---",flush=True)
    cnt={t:0 for t in TAGS}
    for r in uniq:
        best=max(TAGS, key=lambda t:(r["buys"][t]["r5"] if r["buys"][t]["r5"] is not None else -9))
        cnt[best]+=1
    for t in TAGS:
        print("  %-8s %5d (%.1f%%)"%(LABEL[t],cnt[t],cnt[t]/len(uniq)*100),flush=True)

    # ===== B. D1/D2 变动分档 =====
    print("\n===== B. D1 变动分档 → 各买点 r5 均值 =====",flush=True)
    def band_report(title, bands):
        print("\n  "+title,flush=True)
        print("  %-16s %-6s %-10s %-10s %-10s %-10s"%("档","n","T+1开","T+1收","T+2开","T+2收"),flush=True)
        for name,fn in bands:
            grp=[r for r in uniq if fn(r)]
            if len(grp)<30: continue
            cells=[]
            for t in TAGS:
                a=agg([r["buys"][t]["r5"] for r in grp])
                cells.append("%+6.2f%%"%a["mean"] if a else "   -   ")
            print("  %-16s %-6d %-10s %-10s %-10s %-10s"%(name,len(grp),*cells),flush=True)

    band_report("按 D1 开盘缺口",[
        ("低开<-2%",lambda r:r["d1"]["open_gap"]<-2),
        ("平开±2%",lambda r:-2<=r["d1"]["open_gap"]<=2),
        ("高开>2%",lambda r:r["d1"]["open_gap"]>2),
    ])
    band_report("按 D1 收阴/收阳",[
        ("D1收阴",lambda r:r["d1"]["is_green"]),
        ("D1收阳",lambda r:not r["d1"]["is_green"]),
    ])
    band_report("按 D1 相对提示日收盘位置",[
        ("D1跌破base",lambda r:r["d1"]["close_vs_base"]<0),
        ("D1在base上方",lambda r:r["d1"]["close_vs_base"]>=0),
    ])
    band_report("按 D1 量能(vs提示日)",[
        ("D1缩量<0.7",lambda r:r["d1"]["vol_ratio"] is not None and r["d1"]["vol_ratio"]<0.7),
        ("D1放量>=1.0",lambda r:r["d1"]["vol_ratio"] is not None and r["d1"]["vol_ratio"]>=1.0),
    ])
    band_report("按 D1 上影线",[
        ("D1长上影>=1.5%",lambda r:r["d1"]["upper_ratio"]>=1.5),
        ("D1无上影<0.5%",lambda r:r["d1"]["upper_ratio"]<0.5),
    ])

    # D1/D2 整体变动分布
    print("\n--- D1/D2 整体变动（均值/中位）---",flush=True)
    for key,lab in [("open_gap","开盘缺口"),("chg","当日涨跌"),("close_vs_base","相对提示日收盘")]:
        for day in ["d1","d2"]:
            a=agg([r[day][key] for r in uniq], scale=1)  # day_move 写入时已*100
            print("  %s %-12s 均%+6.2f%% 中位%+6.2f%%"%(day,lab,a["mean"],a["median"]),flush=True)

    # ===== C. 高收益样本归因 =====
    print("\n===== C. 高收益样本归因（pk10 top 20%）=====",flush=True)
    for tag in TAGS:
        ranked=sorted(uniq, key=lambda r:(r["buys"][tag]["pk10"] if r["buys"][tag]["pk10"] is not None else -9), reverse=True)
        top=ranked[:max(50,len(ranked)//5)]
        green=sum(1 for r in top if r["d1"]["is_green"])/len(top)*100
        lowopen=sum(1 for r in top if r["d1"]["open_gap"]<-2)/len(top)*100
        below=sum(1 for r in top if r["d1"]["close_vs_base"]<0)/len(top)*100
        d2up=sum(1 for r in top if r["d2"]["chg"]>0)/len(top)*100
        a1=agg([r["d1"]["chg"] for r in top], scale=1); a2=agg([r["d2"]["chg"] for r in top], scale=1)
        a_pb=agg([r["d1"]["close_vs_base"] for r in top], scale=1)
        print("  [%s] top%d: D1收阴%.0f%% D1低开%.0f%% D1破base%.0f%% | D1涨跌%+5.2f%% D1vs base%+5.2f%% D2涨跌%+5.2f%% D2收阳%.0f%%"%(
            LABEL[tag],len(top),green,lowopen,below,a1["mean"],a_pb["mean"],a2["mean"],d2up),flush=True)

    # 存明细
    out=os.path.join(HERE,"state","buy_timing_backtest_2026.json")
    json.dump({"total":len(uniq),"summary":summary,"signals":uniq},open(out,"w"),ensure_ascii=False,indent=1)
    print("\n明细已存:",out,flush=True)

if __name__=="__main__":
    main()
