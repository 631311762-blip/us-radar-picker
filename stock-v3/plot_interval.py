# -*- coding: utf-8 -*-
"""试盘→提示间隔 与 5-10日收益关系（2026-11-29）"""
import os, json, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import datafetch
for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
    if os.path.exists(fp):
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name()
        break
plt.rcParams["axes.unicode_minus"] = False

CACHE = datafetch.load_market_cache(count=520)
rows = json.load(open("score_features.json", encoding="utf-8"))
out = []
for r in rows:
    b = CACHE[r["code"]]; idx = [i for i, z in enumerate(b) if z["date"] == r["date"]][0]
    if idx + 11 >= len(b):
        continue
    c0 = b[idx]["last"]
    out.append(dict(gap=r["probe_gap"],
                    g5=(max(z["high"] for z in b[idx+1:idx+6])/c0-1)*100,
                    g10=(max(z["high"] for z in b[idx+1:idx+11])/c0-1)*100))

fig, axes = plt.subplots(2, 2, figsize=(13, 9))
BLUE, RED, GRAY = "#2c3e50", "#c0392b", "#7f8c8d"

# 1. 间隔分档 g5/g10
ax = axes[0][0]
bins = [(3,6,"3-5"),(6,9,"6-8"),(9,13,"9-12"),(13,18,"13-17"),(18,26,"18-25"),(26,46,"26-45")]
xs, g5s, g10s, ns = [], [], [], []
for lo,hi,lab in bins:
    sub=[x for x in out if lo<=x["gap"]<hi]
    xs.append(lab); g5s.append(statistics.mean(x["g5"] for x in sub))
    g10s.append(statistics.mean(x["g10"] for x in sub)); ns.append(len(sub))
import numpy as np
xpos=np.arange(len(xs)); w=0.38
ax.bar(xpos-w/2,g5s,w,label="5日浮盈g5",color="#5dade2")
ax.bar(xpos+w/2,g10s,w,label="10日浮盈g10",color=BLUE)
for i in range(len(xs)):
    ax.text(i-w/2,g5s[i]+0.3,f"{g5s[i]:.1f}",ha="center",fontsize=8)
    ax.text(i+w/2,g10s[i]+0.3,f"{g10s[i]:.1f}",ha="center",fontsize=8)
ax.set_xticks(xpos); ax.set_xticklabels([f"{x}\nn{n}" for x,n in zip(xs,ns)])
ax.set_ylabel("最大浮盈%"); ax.set_title("① 间隔分档：5日/10日浮盈无明显单调关系",fontsize=11,fontweight="bold")
ax.legend(fontsize=8); ax.grid(axis="y",alpha=.3)

# 2. 相关系数
ax = axes[0][1]
labels=["g5","g10"]
# 计算相关
def corr(xs_,ys_):
    mx,my=statistics.mean(xs_),statistics.mean(ys_)
    cov=sum((a-mx)*(b-my) for a,b in zip(xs_,ys_))
    den=(sum((a-mx)**2 for a in xs_)*sum((b-my)**2 for b in ys_))**.5
    return cov/den if den else 0
gaps=[x["gap"] for x in out]
vals=[corr(gaps,[x["g5"] for x in out]),corr(gaps,[x["g10"] for x in out])]
bars=ax.bar(labels,vals,color=[GRAY,GRAY])
for b_,v in zip(bars,vals):
    ax.text(b_.get_x()+b_.get_width()/2,v+(0.01 if v>=0 else -0.03),f"r={v:+.3f}",ha="center",fontsize=10,fontweight="bold")
ax.axhline(0,color="k",lw=.8); ax.set_ylim(-0.15,0.15)
ax.set_title("② 间隔与收益相关系数≈0（几乎无关）",fontsize=11,fontweight="bold")
ax.grid(axis="y",alpha=.3)

# 3. 中线头部20只间隔分布
ax = axes[1][0]
top20=sorted(out,key=lambda x:-x["g10"])[:20]
short=sum(1 for x in top20 if x["gap"]<=7); longn=sum(1 for x in top20 if x["gap"]>17)
allshort=sum(1 for x in out if x["gap"]<=7)/len(out)*100
cats=["头部20只\n短间隔≤7","头部20只\n长间隔>17","全体\n短间隔≤7"]
vs=[short/20*100,longn/20*100,allshort]
cols=[RED,BLUE,GRAY]
bars=ax.bar(cats,vs,color=cols)
for b_,v in zip(bars,vs):
    ax.text(b_.get_x()+b_.get_width()/2,v+1,f"{v:.0f}%",ha="center",fontsize=10,fontweight="bold")
ax.set_ylabel("占比%"); ax.set_ylim(0,100)
ax.set_title("③ 大牛股略偏长间隔：短间隔仅10% vs 全体24%",fontsize=11,fontweight="bold")

# 4. 中线持有增量
ax = axes[1][1]
incs=[]
for lo,hi,lab in bins:
    sub=[x for x in out if lo<=x["gap"]<hi]
    incs.append(statistics.mean(x["g10"]-x["g5"] for x in sub))
bars=ax.bar(xs,incs,color="#52be80")
for b_,v in zip(bars,incs):
    ax.text(b_.get_x()+b_.get_width()/2,v+0.05,f"+{v:.2f}%",ha="center",fontsize=9,fontweight="bold")
ax.axhline(statistics.mean(incs),color=RED,ls="--",lw=1.2,label=f"均值+{statistics.mean(incs):.2f}%")
ax.set_ylabel("5→10日追加浮盈%"); ax.set_ylim(0,4)
ax.set_title("④ 持有到10日稳定多赚约+3%（与间隔无关）",fontsize=11,fontweight="bold")
ax.legend(fontsize=8); ax.grid(axis="y",alpha=.3)

plt.suptitle("试盘→提示间隔 与 中线(5-10日)收益关系｜2026全样本1603条",fontsize=14,fontweight="bold",y=1.0)
plt.tight_layout()
outp="/workspace/试盘提示间隔_中线收益分析_2026-11-29.png"
plt.savefig(outp,dpi=130,bbox_inches="tight",facecolor="white")
print("saved",outp)
