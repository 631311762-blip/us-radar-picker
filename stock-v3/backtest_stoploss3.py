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
    # 含提示日前10日收盘用于算MA
    pre=[b[idx-j]['last'] for j in range(0,10)][::-1]
    S.append(dict(code=r['code'],name=r['name'],date=r['date'],buy=buy,
                  closes=[b[idx+k]['last'] for k in range(1,11)],
                  pre=pre))
def run(fn):
    out=[]
    for s in S:
        sell=None
        for k in range(10):
            sp=fn(k,s['buy'],s['closes'],s['pre'])
            if sp is not None: sell=(k+1,sp);break
        ret=(sell[1]/s['buy']-1)*100 if sell else (s['closes'][9]/s['buy']-1)*100
        out.append((ret,sell[0] if sell else 10,s['code'],s['date']))
    return out
def stat(out,lab):
    r=[x[0] for x in out]; n=len(r)
    # 误杀：卖出价 < 最终价 且 最终高于卖出价3%以上
    mis=0; tot=0
    for i,(ret,sd,_,__) in enumerate(out):
        if sd<10:
            tot+=1
            sp=ret/100*S[i]['buy']+S[i]['buy']
            if S[i]['closes'][9]>sp*1.03: mis+=1
    print(f"{lab:<32} 均{statistics.mean(r):+6.2f}% 胜{sum(1 for v in r if v>0)/len(r)*100:5.1f}% "
          f"<-10%={sum(1 for v in r if v<=-10)/len(r)*100:5.1f}% <-15%={sum(1 for v in r if v<=-15)/len(r)*100:5.1f}% "
          f"误杀率={mis/tot*100 if tot else 0:5.1f}%")

print("=== 趋势确认型卖出规则 ===")
stat(run(lambda k,b,c,p:None),"基准死拿10日")
# 连续N日阴跌
for N in [2,3,4]:
    def fn(k,b,c,p,N=N):
        if k>=N-1 and all(c[j]<c[j-1] for j in range(k-N+1,k+1)): return c[k]  # 连续N日收盘下跌
        return None
    stat(run(fn),f"连续{N}日阴跌卖出")
# 连续N日阴跌 且 累计跌幅>X%
for N,X in [(2,4),(3,5),(3,7),(2,6)]:
    def fn(k,b,c,p,N=N,X=X):
        if k>=N-1 and all(c[j]<c[j-1] for j in range(k-N+1,k+1)):
            if c[k]<=b*(1-X/100): return c[k]
        return None
    stat(run(fn),f"连续{N}阴跌且累计<-{X}%卖")
# 跌破买入价X% 且 连续2日收不回
for X in [5,7]:
    def fn(k,b,c,p,X=X):
        if k>=1 and c[k]<b*(1-X/100) and c[k-1]<b*(1-X/100): return c[k]
        return None
    stat(run(fn),f"跌破买入-{X}%连续2日卖")
# 跌破MA5（收盘价5日均线）
for X in [0,2]:
    def fn(k,b,c,p,X=X):
        # MA5 of持仓期收盘（含前期）
        allc=p+c[:k+1]
        ma5=statistics.mean(allc[-5:])
        if k>=2 and c[k]<ma5*(1-X/100): return c[k]
        return None
    stat(run(fn),f"收盘跌破MA5{'下'+str(X)+'%' if X else ''}卖")
