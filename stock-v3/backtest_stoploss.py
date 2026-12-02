import json, statistics
import datafetch
CACHE=datafetch.load_market_cache(count=520)
rows=json.load(open('score_features.json',encoding='utf-8'))

# 构建：T+1开盘买入，逐日收盘/最高/最低
S=[]
for r in rows:
    b=CACHE.get(r['code'])
    if not b: continue
    idxs=[i for i,z in enumerate(b) if z['date']==r['date']]
    if not idxs: continue
    idx=idxs[0]
    if idx+11>=len(b): continue
    buy=b[idx+1]['open']
    closes=[b[idx+k]['last'] for k in range(1,11)]
    highs=[b[idx+k]['high'] for k in range(1,11)]
    lows=[b[idx+k]['low'] for k in range(1,11)]
    S.append(dict(code=r['code'],name=r['name'],date=r['date'],buy=buy,
                  closes=closes,highs=highs,lows=lows))

def simulate(stop_fn,label):
    """stop_fn(day_idx, buy, closes, highs, lows) -> 卖出价 or None持有; 返回最终收益%"""
    rets=[]; sell_days=[]
    for s in S:
        sell=None
        for k in range(10):
            sp=stop_fn(k,s['buy'],s['closes'],s['highs'],s['lows'])
            if sp is not None:
                sell=(k+1,sp); break
        if sell:
            ret=(sell[1]/s['buy']-1)*100
            sell_days.append(sell[0])
        else:
            ret=(s['closes'][9]/s['buy']-1)*100
            sell_days.append(10)
        rets.append(ret)
    n=len(rets)
    huge=sum(1 for r in rets if r<=-15)/n*100
    bigloss=sum(1 for r in rets if r<=-10)/n*100
    win=sum(1 for r in rets if r>0)/n*100
    print(f"{label:<28} 收益均值={statistics.mean(rets):+6.2f}% 中位={statistics.median(rets):+6.2f}% "
          f"胜率={win:5.1f}% 亏<-10%={bigloss:5.1f}% 亏<-15%={huge:5.1f}% 均卖日={statistics.mean(sell_days):.1f}")
    return rets

print(f"样本:{len(S)}  基准:一直持有到D10")
print("="*130)
# 基准
simulate(lambda k,b,c,h,l: None,"①无止损(死拿10日)")

print("\n--- 固定回撤止损（收盘跌破买入价X%即当日收盘卖）---")
for X in [3,5,7,10,15]:
    def fn(k,b,c,h,l,X=X):
        if c[k] <= b*(1-X/100): return c[k]
        return None
    simulate(fn,f"②固定止损 跌破买入价-{X}%")

print("\n--- 移动止盈/追踪止损（收盘跌破 持有期最高收盘 的X%即卖）---")
for X in [3,5,7,10]:
    def fn(k,b,c,h,l,X=X):
        peak=max(c[:k+1])
        if c[k] <= peak*(1-X/100) and k>=1: return c[k]
        return None
    simulate(fn,f"③移动止损 最高收盘回撤-{X}%")

print("\n--- 早期止损（买入后N日累计跌幅）---")
for N,X in [(2,3),(2,5),(3,5),(3,7)]:
    def fn(k,b,c,h,l,N=N,X=X):
        if k==N-1 and c[k] <= b*(1-X/100): return c[k]
        return None
    simulate(fn,f"④ early: 第{N}日累计<-{X}%卖")

print("\n--- 组合：移动止损7% + 固定止损10%(取先触发) ---")
def combo(k,b,c,h,l):
    peak=max(c[:k+1])
    if k>=1 and c[k]<=peak*0.93: return c[k]
    if c[k]<=b*0.90: return c[k]
    return None
simulate(combo,"⑤移动7%+固定10%")
