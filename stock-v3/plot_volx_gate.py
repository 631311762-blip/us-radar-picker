# -*- coding: utf-8 -*-
"""vol_x>=3.5 硬门槛 修复前后对比图（2026-11-29）"""
import os, json, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np
for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
    if os.path.exists(fp):
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name(); break
plt.rcParams["axes.unicode_minus"] = False
HERE = os.path.dirname(os.path.abspath(__file__))
keep = json.load(open(os.path.join(HERE,"volx_keep.json"),encoding="utf-8"))
drop = json.load(open(os.path.join(HERE,"volx_removed.json"),encoding="utf-8"))
allrows = keep + drop

def g10mean(rows): return statistics.mean(x["g10"] for x in rows)
def crash(rows): return sum(x["crash"] for x in rows)/len(rows)*100

fig, ax = plt.subplots(figsize=(10, 6))
labels = ["修复前\n(全部1633)", "修复后\n(留存1590)", "被剔除\n(43只地雷)"]
g10 = [g10mean(allrows), g10mean(keep), g10mean(drop)]
cr = [crash(allrows), crash(keep), crash(drop)]
r10 = [statistics.mean(x["r10"] for x in rows if x["r10"] is not None) for rows in (allrows,keep,drop)]
x = np.arange(3); w = 0.35

b1 = ax.bar(x-w, g10, w, label="10日浮盈g10%(左)", color=["#95a5a6","#2980b9","#c0392b"])
for i,v in enumerate(g10): ax.text(i-w, v+0.15, f"{v:.2f}%", ha="center", fontsize=9, fontweight="bold")
ax2 = ax.twinx()
l2, = ax2.plot(x, cr, color="#e67e22", marker="o", lw=2.5, label="次日暴跌率%(右)")
for i,v in enumerate(cr): ax2.text(i, v+0.5, f"{v:.1f}%", ha="center", color="#e67e22", fontsize=9, fontweight="bold")
ax2.set_ylim(0, 26)
ax.set_xticks(x); ax.set_xticklabels(labels, fontsize=10)
ax.set_ylabel("10日浮盈g10%", color="#2980b9"); ax2.set_ylabel("次日暴跌率%", color="#e67e22")
ax.set_title("vol_x≥3.5 硬门槛效果（剔除放量过猛的地雷）\n次日暴跌率 20.9% vs 3.5%（z=5.83 极显著）", fontsize=12, fontweight="bold")
ax.legend(loc="upper left", fontsize=9); ax2.legend(loc="upper right", fontsize=9)
ax.grid(axis="y", alpha=.3)
plt.tight_layout()
outp = "/workspace/volx硬门槛_修复对比_2026-11-29.png"
plt.savefig(outp, dpi=130, bbox_inches="tight", facecolor="white")
print("saved", outp)
