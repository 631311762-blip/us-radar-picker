# -*- coding: utf-8 -*-
"""2026奥雅模型最差样本分析图"""
import os, json, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
    if os.path.exists(fp):
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name(); break
plt.rcParams["axes.unicode_minus"] = False

HERE=os.path.dirname(os.path.abspath(__file__))
rows=json.load(open(os.path.join(HERE,"score_features.json"),encoding="utf-8"))
import datafetch
CACHE=datafetch.load_market_cache(count=520)
for r in rows:
    b=CACHE[r['code']]; idx=[i for i,z in enumerate(b) if z['date']==r['date']][0]
    if idx+1<len(b): r['_nxtr']=round((b[idx+1]['last']/b[idx]['last']-1)*100,2)
    else: r['_nxtr']=None

srt=sorted(rows,key=lambda x:x['g5']); worst10=srt[:10]
worst=srt[:int(len(rows)*0.1)]; best=srt[-int(len(rows)*0.1):]
RED="#c0392b"; GREEN="#27ae60"; BLUE="#2980b9"

fig=plt.figure(figsize=(15,10))
gs=fig.add_gridspec(2,2,hspace=0.38,wspace=0.26)

# 1) 最差10只 g5
ax=fig.add_subplot(gs[0,0])
labs=[(r['name'] or r['code'])+'\n'+r['date'][5:] for r in worst10]
vals=[r['g5'] for r in worst10]
ax.barh(range(10),vals,color=RED)
ax.set_yticks(range(10)); ax.set_yticklabels(labs,fontsize=8)
ax.invert_yaxis()
for i,v in enumerate(vals): ax.text(v-0.15,i,f"{v}%",va="center",ha="right",fontsize=8,color='white')
ax.axvline(0,color='k',lw=0.8)
ax.set_title("2026 奥雅模型 5日最大浮盈(g5) 最差10只",fontsize=12,fontweight="bold")
ax.set_xlabel("g5 (%)")

# 2) 最差10% vs 最好10% 特征对比
ax=fig.add_subplot(gs[0,1])
feats=['vol_x','sig_chg','oya_break','pos_in_box','probe_fall','box_amp','bd_pct']
w=[abs(statistics.mean(x[f] if f!='bd_pct' else -x[f] for x in worst)) for f in feats]
b=[abs(statistics.mean(x[f] if f!='bd_pct' else -x[f] for x in best)) for f in feats]
# 用相对全体归一化便于展示
wn=[statistics.mean(x[f] for x in worst)/statistics.mean(x[f] for x in rows)*100 for f in feats]
bn=[statistics.mean(x[f] for x in best)/statistics.mean(x[f] for x in rows)*100 for f in feats]
yv=range(len(feats))
ax.barh([i+0.18 for i in yv],wn,height=0.35,label="最差10%",color=RED)
ax.barh([i-0.18 for i in yv],bn,height=0.35,label="最好10%",color=GREEN)
ax.set_yticks(list(yv)); ax.set_yticklabels(feats,fontsize=9)
ax.axvline(100,color='k',ls='--',lw=1)
ax.set_title("最差组 vs 最好组（相对全体=100）",fontsize=11)
ax.legend(fontsize=9); ax.set_xlabel("相对全体均值")

# 3) 次日涨跌：最差10只 vs 最好10只
ax=fig.add_subplot(gs[1,0])
wnx=[r['_nxtr'] for r in worst10 if r['_nxtr'] is not None]
bnx=[r['_nxtr'] for r in best if r['_nxtr'] is not None and r in srt[-10:]]
ax.bar(range(len(wnx)),wnx,color=RED,label="最差10只")
ax.axhline(0,color='k',lw=0.8)
ax.set_title("突破日后【次日涨跌】——最差10只全线下跌",fontsize=11)
ax.set_xlabel("样本序号"); ax.set_ylabel("次日涨跌%")
ax.text(0.5,0.9,"最差10只次日全部 -8%~-15.5%\n且多为缩量(承接不足)",transform=ax.transAxes,
        fontsize=10,color=RED,va="top",bbox=dict(facecolor='white',alpha=0.8))

# 4) vol_x 分档：次日暴跌率 vs g5（双刃剑）
ax=fig.add_subplot(gs[1,1])
edges=[0,1.5,2,3,99]; labs=['<1.5','1.5-2','2-3','>=3']
cr=[]; g5s=[]
for i in range(len(edges)-1):
    grp=[r for r in rows if edges[i]<=r['vol_x']<edges[i+1] and r['_nxtr'] is not None]
    cr.append(sum(1 for r in grp if r['_nxtr']<=-8)/len(grp)*100)
    g5s.append(statistics.mean(r['g5'] for r in grp))
ax2=ax.twinx()
ax.bar(range(4),g5s,color=[GREEN if v>8.5 else '#95a5a6' for v in g5s],label="g5均值",width=0.5)
l2,=ax2.plot(range(4),cr,color=RED,marker='o',lw=2.5,label="次日暴跌率")
for i,v in enumerate(cr): ax2.text(i,v+0.5,f"{v:.1f}%",ha='center',color=RED,fontsize=9)
ax.set_xticks(range(4)); ax.set_xticklabels(labs)
ax.set_ylabel("g5均值%",color=GREEN); ax2.set_ylabel("次日暴跌率%",color=RED)
ax.set_title("放量越猛：次日暴跌率↑ 但g5也↑（双刃剑，不能简单剔除）",fontsize=11)

out=os.path.join(os.path.dirname(HERE),"奥雅2026最差样本分析_2026-11-29.png")
plt.savefig(out,dpi=130,bbox_inches="tight"); print("图表已存:",out)
