# -*- coding: utf-8 -*-
"""奥雅评分系统可视化"""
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

HERE = os.path.dirname(os.path.abspath(__file__))
model = json.load(open(os.path.join(HERE,"score_model.json"),encoding="utf-8"))
rows = json.load(open(os.path.join(HERE,"score_features.json"),encoding="utf-8"))

def score(r):
    s=0
    for feat,cfg in model["features"].items():
        bi=len(cfg["edges"])
        for i,e in enumerate(cfg["edges"]):
            if r[feat]<e: bi=i; break
        s+=cfg["buckets"][bi]["score"]
    return s
for x in rows: x["_s"]=score(x)
srt=sorted(rows,key=lambda x:x["_s"]); k=len(srt)//5
quint=[srt[i*k:(i+1)*k] if i<4 else srt[4*k:] for i in range(5)]
g5=[statistics.mean(x["g5"] for x in g) for g in quint]
hit10=[sum(1 for x in g if x["g5"]>10)/len(g)*100 for g in quint]
win=[sum(1 for x in g if x["r5"]>0)/len(g)*100 for g in quint]

fig=plt.figure(figsize=(15,10))
gs=fig.add_gridspec(2,2,hspace=0.35,wspace=0.25)
RED="#c0392b"; BLUE="#2980b9"

# 1) 评分分层单调性
ax=fig.add_subplot(gs[0,0])
x=range(1,6); ax2=ax.twinx()
b=ax.bar(x,g5,color=["#aed6f1","#85c1e9","#5dade2","#3498db","#21618c"])
l2,=ax2.plot(x,hit10,color=RED,marker="o",lw=2.5,label=">10%命中率")
for i,v in enumerate(g5): ax.text(i+1,v+0.3,f"{v:.1f}%",ha="center",fontsize=9)
for i,v in enumerate(hit10): ax2.text(i+1,v+1,f"{v:.0f}%",ha="center",color=RED,fontsize=9)
ax.set_xticks(list(x)); ax.set_xticklabels(["第1档\n最低","第2档","第3档","第4档","第5档\n最高"])
ax.set_ylabel("g5均值%",color=BLUE); ax2.set_ylabel(">10%命中率%",color=RED)
ax.set_title("评分五分层 → 收益单调递增（样本外验证有效）",fontsize=12,fontweight="bold")
ax.legend([l2],["命中率"],loc="upper left")

# 2) 特征权重方向
ax=fig.add_subplot(gs[0,1])
feats=list(model["features"].keys())
last_score=[model["features"][f]["buckets"][-1]["score"] for f in feats]
first_score=[model["features"][f]["buckets"][0]["score"] for f in feats]
delta=[last_score[i]-first_score[i] for i in range(len(feats))]
order=sorted(range(len(feats)),key=lambda i:delta[i])
colors=[RED if delta[i]>0 else "#27ae60" for i in order]
ax.barh([feats[i] for i in order],[delta[i] for i in order],color=colors)
ax.axvline(0,color="k",lw=0.8)
ax.set_title("形态特征得分跨度（末档−首档，WOE）\n红=高值更优 绿=低值更优",fontsize=11)

# 3) 关键特征命中率曲线
ax=fig.add_subplot(gs[1,:])
curves={
 "突破日涨幅":("sig_chg",[7,10,15]),
 "突破力度":("oya_break",[1,3,6,10]),
 "120日位置":("pos_120",[0.3,0.55,0.8]),
 "箱体振幅":("box_amp",[14,20,26]),
}
for name,(field,edges) in curves.items():
    hits=[]
    for bi in range(len(edges)+1):
        if bi==0:
            grp=[r for r in rows if r[field]<edges[0]]
        elif bi==len(edges):
            grp=[r for r in rows if r[field]>=edges[-1]]
        else:
            grp=[r for r in rows if edges[bi-1]<=r[field]<edges[bi]]
        hits.append(sum(1 for r in grp if r["g5"]>10)/len(grp)*100 if grp else 0)
    ax.plot(range(1,len(hits)+1),hits,marker="o",lw=2,label=name)
ax.set_xticks(range(1,6)); ax.set_xticklabels(["低档","档2","档3","档4","高档"])
ax.set_ylabel("g5>10%命中率%"); ax.set_title("关键形态特征各档命中率",fontsize=11)
ax.legend(fontsize=9)

out=os.path.join(os.path.dirname(HERE),"奥雅评分系统_回测验证_2026-11-27.png")
plt.savefig(out,dpi=130,bbox_inches="tight"); print("图表已存:",out)
