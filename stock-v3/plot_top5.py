# -*- coding: utf-8 -*-
"""2026 奥雅模型 Top5 收益 + 特征归因图"""
import os, json, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

# 中文字体
for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
           "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"]:
    if os.path.exists(fp):
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name()
        break
plt.rcParams["axes.unicode_minus"] = False

HERE = os.path.dirname(os.path.abspath(__file__))
rows = json.load(open(os.path.join(HERE, "top5_first.json"), encoding="utf-8"))
ORDER = sorted(rows, key=lambda x: -x["g5"])
top5 = ORDER[:5]

fig = plt.figure(figsize=(15, 11))
gs = fig.add_gridspec(3, 2, hspace=0.38, wspace=0.25)
RED, GREEN, BLUE = "#d62728", "#2ca02c", "#1f77b4"

# 1) Top5 g5 柱状
ax = fig.add_subplot(gs[0, :])
labels = [(x["name"] or x["code"]) + "\n" + x["date"] for x in top5]
vals = [x["g5"] for x in top5]
bars = ax.bar(labels, vals, color=["#c0392b", "#e74c3c", "#e67e22", "#f39c12", "#f1c40f"])
for b, v in zip(bars, vals):
    ax.text(b.get_x() + b.get_width()/2, v + 2, f"{v:.1f}%", ha="center", fontsize=10, fontweight="bold")
ax.set_title("2026 奥雅模型 5日最大浮盈(g5) Top5（首推去重，全市场2123条）", fontsize=13, fontweight="bold")
ax.set_ylabel("g5 (%)")
ax.axhline(statistics.mean(x["g5"] for x in rows), color=BLUE, ls="--", lw=1.5,
           label=f"全体均值 {statistics.mean(x['g5'] for x in rows):.1f}%")
ax.legend()

# 2) 次日量比分档
ax = fig.add_subplot(gs[1, 0])
edges=[0.8,1.0,1.3,1.8,2.2,99]; labs=["<0.8","0.8-1.0","1.0-1.3","1.3-1.8","1.8-2.2",">=2.2"]
groups=[[] for _ in edges]
for x in rows:
    v=x["nxt_ratio"] if x["nxt_ratio"] is not None else 0
    for i,e in enumerate(edges):
        if v<e: groups[i].append(x); break
means=[statistics.mean([y["g5"] for y in g]) if g else 0 for g in groups]
hits=[sum(1 for y in g if y["g5"]>=20)/len(g)*100 if g else 0 for g in groups]
ax.bar(labs, means, color=[GREEN if m<8 else RED for m in means])
ax2=ax.twinx(); ax2.plot(labs,hits,color=BLUE,marker="o",lw=2)
ax.set_title("次日量比分档 → g5均值(柱) / 命中率(线)",fontsize=11)
ax.set_ylabel("g5均值%"); ax2.set_ylabel("g5≥20%命中率%",color=BLUE)
ax.tick_params(axis="x",rotation=30)

# 3) 突破力度分档
ax = fig.add_subplot(gs[1, 1])
edges=[1,3,5,8,99]; labs=["<1%","1-3%","3-5%","5-8%",">=8%"]
groups=[[] for _ in edges]
for x in rows:
    for i,e in enumerate(edges):
        if x["oya_break"]<e: groups[i].append(x); break
means=[statistics.mean([y["g5"] for y in g]) if g else 0 for g in groups]
ax.bar(labs,means,color=[GREEN if m<9 else RED for m in means])
for i,m in enumerate(means): ax.text(i,m+0.2,f"{m:.1f}",ha="center",fontsize=9)
ax.set_title("突破力度分档 → g5均值",fontsize=11); ax.set_ylabel("g5均值%")

# 4) 过滤方案：缩样本 vs 保留高收益
ax = fig.add_subplot(gs[2, :])
plans=[
    ("基准(全样本)",0,100,8.52),
    ("缩量比≤0.53",44.6,59,8.55),
    ("突破≥8%或涨停",44.8,70,9.89),
    ("涨停",68.9,52,11.17),
    ("次日量比1.0-2.0(T+1)",69.1,47,12.67),
    ("高弹性+次日量比1-2",88.3,27,16.32),
]
xs=range(len(plans))
shrink=[p[1] for p in plans]; recall=[p[2] for p in plans]; g5v=[p[3] for p in plans]
ax.bar([i-0.2 for i in xs],shrink,width=0.4,label="样本缩减%",color="#5b9bd5")
ax.bar([i+0.2 for i in xs],recall,width=0.4,label="高收益召回%",color="#ed7d31")
for i,p in enumerate(plans):
    ax.text(i-0.2,p[1]+1,f"{p[1]:.0f}",ha="center",fontsize=8)
    ax.text(i+0.2,p[2]+1,f"{p[2]:.0f}",ha="center",fontsize=8)
ax.set_xticks(list(xs)); ax.set_xticklabels([p[0] for p in plans],rotation=12,fontsize=9)
ax.set_title("过滤方案对比：缩减样本 vs 保住高收益(召回) —— 两者难以兼得",fontsize=11)
ax.legend()
for i,p in enumerate(plans):
    ax.text(i,-13,f"g5={p[3]:.1f}%",ha="center",fontsize=8,color=RED)

out=os.path.join(os.path.dirname(HERE),"奥雅2026_Top5收益与特征归因_2026-11-27.png")
plt.savefig(out,dpi=130,bbox_inches="tight")
print("图表已保存:",out)
