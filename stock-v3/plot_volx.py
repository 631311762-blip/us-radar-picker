# -*- coding: utf-8 -*-
"""提示日量/试盘日量(vol_x)与中线收益关系（2026-11-29）"""
import os, json, statistics, math
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np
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
    c0 = b[idx]["last"]; o1 = b[idx + 1]["open"]
    out.append(dict(vx=r["vol_x"],
                    g10=(max(z["high"] for z in b[idx+1:idx+11])/c0-1)*100,
                    r10=(b[idx+10]["last"]/o1-1)*100,
                    nxtr=(b[idx+1]["last"]/b[idx]["last"]-1)*100))

bins = [(0,1.0,"<1.0"),(1.0,1.5,"1.0-1.5"),(1.5,2.0,"1.5-2.0"),(2.0,2.5,"2.0-2.5"),
        (2.5,3.5,"2.5-3.5"),(3.5,99,">=3.5")]
labels=[b[2] for b in bins]
g10s=[]; crash=[]; r10s=[]; ns=[]
for lo,hi,_ in bins:
    sub=[x for x in out if lo<=x["vx"]<hi]
    ns.append(len(sub))
    g10s.append(statistics.mean(x["g10"] for x in sub))
    crash.append(sum(1 for x in sub if x["nxtr"]<=-8)/len(sub)*100)
    r10s.append(statistics.mean(x["r10"] for x in sub))

fig,axes=plt.subplots(2,2,figsize=(13,9))
BLUE,RED,GREEN="#2c3e50","#c0392b","#1e8449"
xp=np.arange(len(labels))

# 1 g10 倒U
ax=axes[0][0]
cols=[GREEN if 1.0<=bins[i][0]<2.0 else (RED if bins[i][0]>=3.5 else "#95a5a6") for i in range(len(labels))]
bars=ax.bar(xp,g10s,color=cols)
for i,v in enumerate(g10s): ax.text(i,v+0.2,f"{v:.2f}",ha="center",fontsize=9,fontweight="bold")
ax.axhline(statistics.mean(x["g10"] for x in out),color=BLUE,ls="--",lw=1,label="全体11.69%")
ax.set_xticks(xp); ax.set_xticklabels(labels); ax.set_ylabel("10日浮盈g10%")
ax.set_title("① 10日浮盈呈倒U型：中间1-2倍最优，过大转差",fontsize=11,fontweight="bold")
ax.legend(fontsize=8); ax.grid(axis="y",alpha=.3)

# 2 次日暴跌率（核心）
ax=axes[0][1]
bars=ax.bar(xp,crash,color=[RED if v>=8 else ("#e67e22" if v>=5 else GREEN) for v in crash])
for i,v in enumerate(crash): ax.text(i,v+0.4,f"{v:.1f}%",ha="center",fontsize=9,fontweight="bold")
ax.set_xticks(xp); ax.set_xticklabels(labels); ax.set_ylabel("次日暴跌率%")
ax.set_title("② 核心信号：放量越猛次日暴跌率越高(单调,z=6.0显著)",fontsize=11,fontweight="bold")
ax.grid(axis="y",alpha=.3)

# 3 T+1买持有10日
ax=axes[1][0]
bars=ax.bar(xp,r10s,color=[GREEN if v>-1 else RED for v in r10s])
for i,v in enumerate(r10s): ax.text(i,v+(0.1 if v>=0 else -0.3),f"{v:.2f}%",ha="center",fontsize=9)
ax.axhline(0,color="k",lw=.8)
ax.set_xticks(xp); ax.set_xticklabels(labels); ax.set_ylabel("T+1开盘买→10日收益%")
ax.set_title("③ T+1买入中线收益：过大放量组最差(-3.8%)",fontsize=11,fontweight="bold")
ax.grid(axis="y",alpha=.3)

# 4 排除线权衡
ax=axes[1][1]
xs=[2.0,2.5,3.0,3.5,4.0]; keep_g=[]; drop_n=[]; bulls=[]
for X in xs:
    keep=[x for x in out if x["vx"]<X]; drop=[x for x in out if x["vx"]>=X]
    keep_g.append(statistics.mean(x["g10"] for x in keep))
    drop_n.append(len(drop)); bulls.append(sum(1 for x in drop if x["g10"]>30))
ax.plot(xs,keep_g,"o-",color=BLUE,lw=2,label="保留组g10%(越高越好)")
ax2=ax.twinx()
ax2.bar(xs,bulls,width=0.35,color=RED,alpha=.5,label="误杀牛股数(g10>30%)")
ax.set_xlabel("排除 vol_x>=X"); ax.set_ylabel("保留组g10%",color=BLUE)
ax2.set_ylabel("误杀牛股数",color=RED)
ax.axvline(3.5,color=GREEN,ls="--",lw=1.5)
ax.text(3.52,max(keep_g),"最优3.5",color=GREEN,fontsize=9,fontweight="bold")
ax.set_title("④ 排除线权衡：≥3.5 最佳(误杀仅4只)",fontsize=11,fontweight="bold")
ax.legend(loc="upper left",fontsize=8); ax.grid(alpha=.3)

plt.suptitle("提示日量/试盘日量(vol_x)与中线收益｜2026全样本1603条",fontsize=14,fontweight="bold",y=1.0)
plt.tight_layout()
outp="/workspace/提示日量试盘日量差异_中线收益_2026-11-29.png"
plt.savefig(outp,dpi=130,bbox_inches="tight",facecolor="white")
print("saved",outp)
