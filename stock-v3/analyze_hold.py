import json, statistics
import datafetch
CACHE=datafetch.load_market_cache(count=520)
rows=json.load(open('score_features.json',encoding='utf-8'))

# 构建持有期序列：T(提示日) + T+1..T+10
series=[]
for r in rows:
    b=CACHE.get(r['code'])
    if not b: continue
    idxs=[i for i,z in enumerate(b) if z['date']==r['date']]
    if not idxs: continue
    idx=idxs[0]
    if idx+11>=len(b): continue
    # 买入价=T+1开盘（延续买入研究口径）
    buy=b[idx+1]['open']
    c0=b[idx]['last']  # 提示日收盘
    daily=[]  # T+1..T+10 每日相对前收涨跌
    for k in range(1,11):
        prev=b[idx+k-1]['last']
        cur=b[idx+k]['last']
        daily.append(round((cur/prev-1)*100,2))
    ret10=(b[idx+10]['last']/buy-1)*100
    # 持有期内最大浮盈、最大回撤（相对买入价）
    highs=[b[idx+k]['high'] for k in range(1,11)]
    lows=[b[idx+k]['low'] for k in range(1,11)]
    maxup=(max(highs)/buy-1)*100
    maxdd=(min(lows)/buy-1)*100
    series.append(dict(code=r['code'],name=r['name'],date=r['date'],
                       buy=round(buy,2), c0=c0, daily=daily, ret10=round(ret10,2),
                       maxup=round(maxup,2), maxdd=round(maxdd,2),
                       g10=round((max(highs)/c0-1)*100,2)))
print("有效序列:",len(series))

# 按最终收益分组
def grp(s):
    if s['ret10']<=-15: return '①巨亏<=-15%'
    if s['ret10']<=-5: return '②大亏-15~-5%'
    if s['ret10']<5: return '③持平-5~5%'
    if s['ret10']<20: return '④盈利5~20%'
    return '⑤大赚>=20%'
from collections import defaultdict
G=defaultdict(list)
for s in series: G[grp(s)].append(s)

print("\n=== 各组每日涨跌均值序列 (T+1..T+10，单位%) ===")
print(f"{'分组':<14}{'n':>5}",end='')
for k in range(1,11): print(f"{'D'+str(k):>7}",end='')
print()
for g in sorted(G):
    sub=G[g]
    print(f"{g:<14}{len(sub):>5}",end='')
    for k in range(10):
        v=statistics.mean(s['daily'][k] for s in sub)
        print(f"{v:>7.2f}",end='')
    print()

print("\n=== 各组累计收益路径（以T+1开盘买入=0，每日末相对买入价%）===")
print(f"{'分组':<14}{'n':>5}{'maxup':>8}{'maxdd':>8}",end='')
for k in range(1,11): print(f"{'D'+str(k):>7}",end='')
print()
for g in sorted(G):
    sub=G[g]
    print(f"{g:<14}{len(sub):>5}{statistics.mean(s['maxup'] for s in sub):>8.1f}{statistics.mean(s['maxdd'] for s in sub):>8.1f}",end='')
    for k in range(1,11):
        v=statistics.mean((__import__('functools').reduce(lambda a,b:a*b,[1+0] ) ) for _ in [0]) if False else 0
    # 逐日累计（几何）
    acc=[0]*10
    for s in sub:
        cum=0
        for k in range(10):
            cum=(1+cum/100)*(1+s['daily'][k]/100)*100-100
            acc[k]+=cum
    for k in range(10): print(f"{acc[k]/len(sub):>7.2f}",end='')
    print()
