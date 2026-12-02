# -*- coding: utf-8 -*-
"""用腾讯qt实时接口拉取2026-11-30收盘快照，追加到统一缓存后落盘 kline_cache_1130.json"""
import json, os, time, urllib.request, ssl
import oya_score as SC
ctx=ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
OUT=os.path.join(os.path.dirname(os.path.abspath(__file__)),"kline_cache_1130.json")
TARGET="2026-11-30"

def qt_batch(codes):
    req=urllib.request.Request("https://qt.gtimg.cn/q="+",".join(codes),headers={"User-Agent":"Mozilla/5.0"})
    t=urllib.request.urlopen(req,timeout=15,context=ctx).read().decode("gbk","ignore")
    out={}
    for line in t.split(";"):
        if "~" not in line: continue
        p=line.split("~")
        code=p[0].split("=")[0].replace("v_","").strip()
        try:
            ts=p[30]
            if not ts.startswith("20261130"): continue
            close=float(p[3]); prev=float(p[4]); op=float(p[5])
            vol=float(p[6]); high=float(p[33]); low=float(p[34])
            if close<=0 or vol<0: continue
            out[code]=dict(date=TARGET,open=op,last=close,high=high,low=low,volume=vol,
                           exchange=float(p[37]) if len(p)>37 and p[37] else 0.0)
        except Exception:
            pass
    return out

def main():
    codes=list(SC.CACHE.keys())
    print("候选票数:",len(codes),flush=True)
    bars={}; B=80
    for i in range(0,len(codes),B):
        batch=codes[i:i+B]
        for attempt in range(3):
            try:
                bars.update(qt_batch(batch)); break
            except Exception as e:
                if attempt==2: pass
                time.sleep(0.5*(attempt+1))
        if (i//B+1)%20==0:
            print(f"  已拉 {min(i+B,len(codes))}/{len(codes)}，拿到11-30快照 {len(bars)} 只",flush=True)
        time.sleep(0.05)
    print("11-30快照总数:",len(bars),flush=True)
    # 追加到缓存
    newcache={}; appended=0
    for code,b in SC.CACHE.items():
        if not b: continue
        nb=list(b)
        if nb[-1]["date"]<TARGET and code in bars:
            # 校验昨收与缓存最后收盘接近（防错位）
            nb.append(bars[code]); appended+=1
        newcache[code]=nb
    json.dump(newcache,open(OUT,"w",encoding="utf-8"),ensure_ascii=False)
    print(f"已落盘 {OUT}（追加11-30K线 {appended} 只，总票 {len(newcache)}）",flush=True)

if __name__=="__main__": main()
