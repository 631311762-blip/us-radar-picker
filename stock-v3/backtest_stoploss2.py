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
                  highs=[b[idx+k]['high'] for k in range(1,11)]))
def run(fn):
    out=[]
    for s in S:
        sell=None
        for k in range(10):
            sp=fn(k,s['buy'],s['closes'],s['highs'])
            if sp is not None: sell=(k+1,sp); break
        ret=(sell[1]/s['buy']-1)*100 if sell else (s['closes'][9]/s['buy']-1)*100
        out.append((ret,sell[0] if sell else 10, s['code'],s['date']))
    return out
def stat(out,lab):
    r=[x[0] for x in out]
    print(f"{lab:<30} 均{statistics.mean(r):+6.2f}% 中{statistics.median(r):+6.2f}% 胜{sum(1 for v in r if v>0)/len(r)*100:5.1f}% "
          f"<-10%={sum(1 for v in r if v<=-10)/len(r)*100:5.1f}% <-15%={sum(1 for v in r if v<=-15)/len(r)*100:5.1f}%")

print("=== 移动止损参数精细扫描（收盘跌破最高收盘X%）===")
stat(run(lambda k,b,c,h:None),"基准死拿")
for X in [2,2.5,3,3.5,4,5]:
    def fn(k,b,c,h,X=X):
        if k>=1 and c[k]<=max(c[:k+1])*(1-X/100): return c[k]
        return None
    stat(run(fn),f"移动止损 -{X}%")

print("\n=== 盈利后启动移动止损（浮盈>3%才启用，避免一买就跌被反复砍）===")
for X in [3,4,5]:
    def fn(k,b,c,h,X=X):
        peak=max(c[:k+1])
        if k>=1 and peak>b*1.03 and c[k]<=peak*(1-X/100): return c[k]
        return None
    stat(run(fn),f"浮盈>3%后移动止损-{X}%")

print("\n=== 移动止损3% 对巨亏股/大赚股的影响 ===")
def mv3(k,b,c,h):
    if k>=1 and c[k]<=max(c[:k+1])*0.97: return c[k]
    return None
base=run(lambda k,b,c,h:None); stop=run(mv3)
# 按基准表现分组
for lab,cond in [('基准巨亏<=-15%',lambda v:v<=-15),('基准大亏-15~-10%',lambda v:-15<v<=-10),
                 ('基准持平',lambda v:-10<v<10),('基准盈利10~20%',lambda v:10<=v<20),('基准大赚>=20%',lambda v:v>=20)]:
    idx=[i for i,x in enumerate(base) if cond(x[0])]
    if not idx: continue
    b=statistics.mean(base[i][0] for i in idx); s=statistics.mean(stop[i][0] for i in idx)
    print(f"  {lab:<16} n={len(idx):4d} 死拿均{b:+7.2f}% → 止损后均{s:+7.2f}%  变化{s-b:+6.2f}%")

print("\n=== 移动止损3%卖出后，若继续持有到D10的'误杀'评估 ===")
# 对止损卖出的票，看卖出后到D10价格变化
worse=0; better=0; total=0
for i,(ret,sd,code,date) in enumerate(stop):
    if sd<10:
        s=S[i]; sell_price=ret/100*s['buy']+s['buy']
        final=s['closes'][9]
        if final>sell_price: better+=1  # 卖了之后还涨=误杀
        else: worse+=1  # 卖了之后确实继续跌=正确
        total+=1
print(f"止损卖出{total}笔: 卖后继续涨(误杀)={better}({better/total*100:.1f}%) 卖后确实跌(正确)={worse}({worse/total*100:.1f}%)")
