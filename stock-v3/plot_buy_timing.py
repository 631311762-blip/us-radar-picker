# -*- coding: utf-8 -*-
import os, json, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
    if os.path.exists(fp):
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"]=font_manager.FontProperties(fname=fp).get_name(); break
plt.rcParams["axes.unicode_minus"]=False
HERE=os.path.dirname(os.path.abspath(__file__))
import datafetch
CACHE=datafetch.load_market_cache(count=520)
rows=json.load(open(os.path.join(HERE,"score_features.json"),encoding="utf-8"))
data=[]
for r in rows:
    b=CACHE[r['code']]; idx=[i for i,z in enumerate(b) if z['date']==r['date']][0]
    if idx+5>=len(b): continue
    c0=b[idx]['last']; o1=b[idx+1]['open']; c1=b[idx+1]['last']
    data.append(dict(gap=(o1/c0-1)*100, day1=(c1/o1-1)*100,
                     ret_open=(b[idx+5]['last']/o1-1)*100))

RED="#c0392b"; GREEN="#27ae60"; BLUE="#2980b9"
fig=plt.figure(figsize=(15,10)); gs=fig.add_gridspec(2,2,hspace=0.4,wspace=0.26)

# 1) 缺口分组：亏损率 + ret5
ax=fig.add_subplot(gs[0,0]); ax2=ax.twinx()
edges=[-99,-5,-3,-1,1,3,99]; labs=['低开>5%','低开3-5%','低开1-3%','平开±1%','高开1-3%','高开>3%']
loss=[]; ret=[]
for i in range(len(edges)-1):
    grp=[x for x in data if edges[i]<=x['gap']<edges[i+1]]
    loss.append(sum(1 for x in grp if x['ret_open']<0)/len(grp)*100)
    ret.append(statistics.mean(x['ret_open'] for x in grp))
b=ax.bar(range(6),loss,color=[RED if v>60 else GREEN for v in loss],alpha=0.75,width=0.5)
l2,=ax2.plot(range(6),ret,color=BLUE,marker='o',lw=2.5,label="开盘买ret5")
for i,v in enumerate(ret): ax2.text(i,v+(0.2 if v>0 else -0.4),f"{v:.1f}%",ha="center",color=BLUE,fontsize=9)
ax.set_xticks(range(6)); ax.set_xticklabels(labs,rotation=20,fontsize=9)
ax.set_ylabel("亏损率%",color=RED); ax2.set_ylabel("ret5均值%",color=BLUE); ax2.set_ylim(-6,2)
ax.set_title("T+1开盘缺口分组：低开越深亏损率越高（证实你的观察）",fontsize=11,fontweight="bold")
ax.legend([b],["亏损率"],loc="upper left",fontsize=8)

# 2) T+1当日阴阳：开盘买 vs 影响
ax=fig.add_subplot(gs[0,1])
grp_y=[x['ret_open'] for x in data if x['day1']>0]
grp_n=[x['ret_open'] for x in data if x['day1']<0]
ax.bar([0,1],[statistics.mean(grp_y),statistics.mean(grp_n)],color=[GREEN,RED],width=0.5)
ax.text(0,statistics.mean(grp_y)+0.3,f"{statistics.mean(grp_y):.2f}%",ha="center",fontsize=11,fontweight="bold")
ax.text(1,statistics.mean(grp_n)+0.3,f"{statistics.mean(grp_n):.2f}%",ha="center",fontsize=11,fontweight="bold")
ax.set_xticks([0,1]); ax.set_xticklabels(["T+1当日收阳\n(开→收涨)","T+1当日收阴\n(开→收跌)"])
ax.axhline(0,color='k',lw=0.8)
ax.set_ylabel("T+1开盘买入后ret5%")
ax.set_title("真正的分水岭：T+1当天能否收阳（差7个百分点）",fontsize=11,fontweight="bold")

# 3) 组合矩阵：缺口×当日阴阳 → ret5
ax=fig.add_subplot(gs[1,0])
combos=[("大低开+阳",lambda x:x['gap']<-3 and x['day1']>0),
        ("大低开+阴",lambda x:x['gap']<-3 and x['day1']<0),
        ("小低开+阳",lambda x:-3<=x['gap']<-1 and x['day1']>0),
        ("平开+阳",lambda x:-1<=x['gap']<1 and x['day1']>0),
        ("平开+阴",lambda x:-1<=x['gap']<1 and x['day1']<0),
        ("高开+阳",lambda x:x['gap']>=1 and x['day1']>0)]
vals=[]; names=[]
for nm,fn in combos:
    g=[x['ret_open'] for x in data if fn(x)]
    if g: vals.append(statistics.mean(g)); names.append(nm)
cols=[GREEN if v>0 else RED for v in vals]
ax.barh(names,vals,color=cols)
ax.axvline(0,color='k',lw=0.8)
for i,v in enumerate(vals): ax.text(v+(0.12 if v>0 else -0.12),i,f"{v:.2f}%",va="center",ha="left" if v>0 else "right",fontsize=9)
ax.set_xlim(-6.5,5)
ax.set_title("缺口×当日走势 组合（开盘买入ret5）",fontsize=11)
ax.set_xlabel("ret5%")

# 4) 奥雅案例
ax=fig.add_subplot(gs[1,1])
ax.axis('off')
txt=("奥雅股份 2026-10-21 提示 → T+1(10-22)买入\n\n"
     "T日收盘 24.68\n"
     "T+1开盘 24.68（缺口 0.00%，平开）\n"
     "T+1收盘 25.34（当日 +2.67% 收阳）\n\n"
     "→ 属于「平开+当日收阳」，开盘买入ret5=+3.39%（甜区）\n\n"
     "策略结论：\n"
     "• 低开不是绝对回避——低开高走仍可赚(+0.71%)\n"
     "• 大低开且续跌才最差(-5.59%)\n"
     "• 核心买点：T+1开盘介入，当日收阳则持有")
ax.text(0.05,0.95,txt,transform=ax.transAxes,va="top",fontsize=11,
        bbox=dict(facecolor='#ecf0f1',alpha=0.9,boxstyle='round'))
ax.set_title("奥雅案例与次日买入策略",fontsize=11,fontweight="bold")

out=os.path.join(os.path.dirname(HERE),"次日买入策略_缺口分析_2026-11-29.png")
plt.savefig(out,dpi=130,bbox_inches="tight"); print("图表已存:",out)
