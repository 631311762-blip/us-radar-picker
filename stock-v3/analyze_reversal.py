import json, statistics
import datafetch
CACHE=datafetch.load_market_cache(count=520)
rows=json.load(open('score_features.json',encoding='utf-8'))

# 构建持有期序列（T+1开盘买入）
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
    daily=[(closes[k]/closes[k-1]-1)*100 if k>0 else (closes[0]/b[idx]['last']-1)*100 for k in range(10)]
    ret10=(closes[9]/buy-1)*100
    # 见顶日（持有期最高收盘在第几日）与见顶后回撤
    peak_i=max(range(10),key=lambda k:closes[k])
    peak=closes[peak_i]
    trough_after=min(lows[peak_i+1:]) if peak_i<9 else closes[9]
    dd_from_peak=(trough_after/peak-1)*100
    # 从买入价的最大浮盈/最大回撤
    maxup=(max(highs)/buy-1)*100
    S.append(dict(code=r['code'],name=r['name'],date=r['date'],buy=buy,
                  closes=[round(x,2) for x in closes],daily=[round(x,2) for x in daily],
                  ret10=round(ret10,2),peak_i=peak_i+1,dd_from_peak=round(dd_from_peak,2),
                  maxup=round(maxup,2),
                  d1=daily[0],d2=daily[1],cum2=(closes[1]/buy-1)*100,
                  cum3=(closes[2]/buy-1)*100))
print("样本:",len(S))

# ===== 1. 早期信号对"最终巨亏(ret10<=-10%)"的预测力 =====
def evaluate(sig_fn,label):
    yes=[s for s in S if sig_fn(s)]   # 信号触发
    no=[s for s in S if not sig_fn(s)]
    if not yes: return
    huge=lambda sub: sum(1 for s in sub if s['ret10']<=-10)/len(sub)*100
    print(f"{label:<30} 触发n={len(yes):4d} 触发组巨亏率={huge(yes):5.1f}% vs 未触发组={huge(no):5.1f}% "
          f"触发组ret10={statistics.mean(s['ret10'] for s in yes):6.2f}%")

print("\n=== 早期反转信号 → 最终巨亏(ret10<=-10%)预测力 ===")
print(f"全体巨亏率: {sum(1 for s in S if s['ret10']<=-10)/len(S)*100:.1f}%")
evaluate(lambda s:s['d1']<0,"D1收阴(买入首日跌)")
evaluate(lambda s:s['d1']<-2,"D1跌超2%")
evaluate(lambda s:s['cum2']<-3,"买入2日累计<-3%")
evaluate(lambda s:s['cum2']<-5,"买入2日累计<-5%")
evaluate(lambda s:s['cum3']<-5,"买入3日累计<-5%")
evaluate(lambda s:s['daily'][0]<0 and s['daily'][1]<0,"D1D2连续阴跌")
evaluate(lambda s:sum(1 for d in s['daily'][:3] if d<0)>=2,"前3日中2日阴跌")
evaluate(lambda s:sum(1 for d in s['daily'][:4] if d<0)>=3,"前4日中3日阴跌")

# ===== 2. 巨亏股见顶回撤过程 =====
print("\n=== 巨亏股(ret10<=-15%)见顶回撤过程 ===")
huge=[s for s in S if s['ret10']<=-15]
print("巨亏股数:",len(huge))
print("见顶日分布(持有第几日见最高):")
from collections import Counter
pc=Counter(s['peak_i'] for s in huge)
for k in sorted(pc): print(f"  第{k}日见顶: {pc[k]}只 ({pc[k]/len(huge)*100:.0f}%)")
print(f"见顶后平均回撤(到最低): {statistics.mean(s['dd_from_peak'] for s in huge):.1f}%")
print(f"持有期曾浮盈>3%的巨亏股: {sum(1 for s in huge if s['maxup']>3)}/{len(huge)} = {sum(1 for s in huge if s['maxup']>3)/len(huge)*100:.0f}%")
print(f"持有期曾浮盈>5%的巨亏股: {sum(1 for s in huge if s['maxup']>5)}/{len(huge)} = {sum(1 for s in huge if s['maxup']>5)/len(huge)*100:.0f}%")

# ===== 3. 单日最大跌幅分布（巨亏 vs 全体）=====
print("\n=== 单日暴跌事件（持有期内单日跌>5%出现比例）===")
for lab,sub in [('巨亏<=-15%',huge),('全体',S),('大赚>=20%',[s for s in S if s['ret10']>=20])]:
    ev=sum(1 for s in sub if any(d<-5 for d in s['daily']))
    ev3=sum(1 for s in sub if any(d<-3 for d in s['daily']))
    print(f"  {lab:<12} n={len(sub):4d} 现单日跌>5%: {ev/len(sub)*100:5.1f}%  跌>3%: {ev3/len(sub)*100:5.1f}%")
