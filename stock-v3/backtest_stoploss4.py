import json, statistics
import datafetch
CACHE=datafetch.load_market_cache(count=520)
rows=json.load(open('score_features.json',encoding='utf-8'))
S=[]
for r in rows:
    b=CACHE.get(r['code'])
    if not b: continue
    idxs=[i for i,z in enumerate(b) if z['date']==r['date']]
    if not idxs: continue
    idx=idxs[0]
    if idx+11>=len(b): continue
    buy=b[idx+1]['open']
    S.append(dict(code=r['code'],name=r['name'],date=r['date'],buy=buy,
                  closes=[b[idx+k]['last'] for k in range(1,11)],
                  pre=[b[idx-j]['last'] for j in range(9,0,-1)]))
def run(fn):
    out=[]
    for s in S:
        sell=None
        for k in range(10):
            sp=fn(k,s['buy'],s['closes'],s['pre'])
            if sp is not None: sell=(k+1,sp);break
        ret=(sell[1]/s['buy']-1)*100 if sell else (s['closes'][9]/s['buy']-1)*100
        out.append((ret,sell[0] if sell else 10))
    return out
def stat(out,lab):
    r=[x[0] for x in out]; n=len(r)
    print(f"{lab:<34} 均{statistics.mean(r):+6.2f}% 中{statistics.median(r):+6.2f}% 胜{sum(1 for v in r if v>0)/len(r)*100:5.1f}% "
          f"亏<-10%={sum(1 for v in r if v<=-10)/len(r)*100:5.1f}% 亏<-15%={sum(1 for v in r if v<=-15)/len(r)*100:5.1f}%")

print("=== 最终组合策略对比 ===")
stat(run(lambda k,b,c,p:None),"基准:死拿10日")
# 策略1: 固定止损-7%（保命线）
def s1(k,b,c,p):
    if c[k]<=b*0.93: return c[k]
    return None
stat(run(s1),"策略1: 固定止损-7%")
# 策略2: 移动止损-3%
def s2(k,b,c,p):
    if k>=1 and c[k]<=max(c[:k+1])*0.97: return c[k]
    return None
stat(run(s2),"策略2: 移动止损-3%")
# 策略3: 跌破MA5
def s3(k,b,c,p):
    allc=p+c[:k+1]
    if k>=2 and c[k]<statistics.mean(allc[-5:]): return c[k]
    return None
stat(run(s3),"策略3: 跌破MA5")
# 策略4: 固定-7% + 移动-3%
def s4(k,b,c,p):
    if c[k]<=b*0.93: return c[k]
    if k>=1 and c[k]<=max(c[:k+1])*0.97: return c[k]
    return None
stat(run(s4),"策略4: 固定-7% + 移动-3%")
# 策略5: 固定-7% + 移动-3% + 跌破MA5
def s5(k,b,c,p):
    if c[k]<=b*0.93: return c[k]
    if k>=1 and c[k]<=max(c[:k+1])*0.97: return c[k]
    allc=p+c[:k+1]
    if k>=2 and c[k]<statistics.mean(allc[-5:]): return c[k]
    return None
stat(run(s5),"策略5: 固定-7%+移动-3%+破MA5")
# 策略6: 移动-3% + 跌破MA5 (不设固定)
def s6(k,b,c,p):
    if k>=1 and c[k]<=max(c[:k+1])*0.97: return c[k]
    allc=p+c[:k+1]
    if k>=2 and c[k]<statistics.mean(allc[-5:]): return c[k]
    return None
stat(run(s6),"策略6: 移动-3% + 破MA5")

print("\n=== 分情景：不同市场阶段下策略6 vs 死拿（看稳健性）===")
b6=run(s6); bb=run(lambda k,b,c,p:None)
from collections import defaultdict
byq=defaultdict(list)
for i,s in enumerate(S):
    q=s['date'][:7]
    byq[q].append(i)
for q in sorted(byq):
    idx=byq[q]
    if len(idx)<15: continue
    b=statistics.mean(bb[i][0] for i in idx); s=statistics.mean(b6[i][0] for i in idx)
    print(f"  {q}: 死拿{b:+6.2f}% → 策略6{s:+6.2f}%  改善{s-b:+5.2f}% (n={len(idx)})")
