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
old=json.load(open(os.path.join(HERE,"firstbreak_new.json"),encoding="utf-8"))  # new
removed=json.load(open(os.path.join(HERE,"firstbreak_removed.json"),encoding="utf-8"))

fig,ax=plt.subplots(figsize=(9,6))
labels=["修复前\n(全部2123)","修复后\n(留存1640)","被剔除\n(507只地雷)"]
# 手工填入对比数据
g5=[8.52,8.63,8.20]; r5=[-1.09,-0.79,-2.06]; win=[36.6,37.5,33.7]; hit10=[28.9,29.3,27.6]
x=range(3); w=0.35
b1=ax.bar([i-w for i in x],g5,w,label="g5均值%",color=["#95a5a6","#2980b9","#c0392b"])
ax2=ax.twinx()
l2,=ax2.plot(list(x),r5,color="#e67e22",marker="o",lw=2.5,label="r5实际收益%(右)")
for i,v in enumerate(g5): ax.text(i-w,v+0.2,f"{v}%",ha="center",fontsize=9)
for i,v in enumerate(r5): ax2.text(i,v+0.12,f"{v}%",ha="center",color="#e67e22",fontsize=9)
ax.set_xticks(list(x)); ax.set_xticklabels(labels,fontsize=10)
ax.set_ylabel("g5最大浮盈%",color="#2980b9"); ax2.set_ylabel("r5实际收益%",color="#e67e22")
ax.set_title("首日突破约束 修复前后对比（剔除非首次突破的第二波赶顶）",fontsize=12,fontweight="bold")
ax.legend(loc="upper left",fontsize=9); ax2.legend(loc="upper right",fontsize=9)
ax.text(0.5,0.05,"样本从2123→1640（-23%）｜ r5从-1.09%→-0.79% ｜ 胜率36.6%→37.5%",
        transform=ax.transAxes,ha="center",fontsize=9.5,bbox=dict(facecolor='#ecf0f1',alpha=0.9))
out=os.path.join(os.path.dirname(HERE),"首日突破约束_修复对比_2026-11-29.png")
plt.savefig(out,dpi=130,bbox_inches="tight"); print("图表已存:",out)
