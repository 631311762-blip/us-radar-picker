import json, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import oya_score as SC
from collections import defaultdict

for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
    try:
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name()
        break
    except Exception:
        pass
plt.rcParams["axes.unicode_minus"] = False

RED, GREEN, GRAY, BLUE, ORANGE = "#d62728", "#2ca02c", "#888", "#1f77b4", "#ff7f0e"
model = json.load(open(SC.MODEL_F, encoding="utf-8"))
rows = json.load(open(SC.FEAT_F, encoding="utf-8"))
for r in rows:
    ft = {k: r[k] for k in model["features"] if k in r}
    r["_score"], _ = SC.score_row(ft, model)
byday = defaultdict(list)
for r in rows:
    byday[r["date"]].append(r)
top6, ctrl = [], []
for d, items in byday.items():
    items = sorted(items, key=lambda x: -x["_score"])
    top6 += items[:6]; ctrl += items[6:]

fig, axes = plt.subplots(2, 2, figsize=(14, 9))
fig.suptitle("评分Top6推送 + 对照组统计（2026-11-30 上线口径验证）", fontsize=16, fontweight="bold")

# 图1：Top6 vs 对照组 收益对比
ax = axes[0][0]
labels = ["评分Top6\n(推送)", "对照组\n(未入选)"]
g5 = [statistics.mean(x["g5"] for x in top6), statistics.mean(x["g5"] for x in ctrl)]
hit = [sum(1 for x in sub if x["g5"] > 10)/len(sub)*100 for sub in [top6, ctrl]]
x = [0, 1]
b = ax.bar([i-0.18 for i in x], g5, 0.36, color=[GREEN, GRAY], label="g5均值%")
ax2 = ax.twinx()
b2 = ax2.bar([i+0.18 for i in x], hit, 0.36, color=[BLUE, ORANGE], alpha=.75, label=">10%命中%")
for i,v in enumerate(g5): ax.text(i-0.18,v+0.2,f"{v:.2f}%",ha="center",fontsize=10,color=GREEN if i==0 else GRAY)
for i,v in enumerate(hit): ax2.text(i+0.18,v+0.7,f"{v:.1f}%",ha="center",fontsize=10,color=BLUE if i==0 else ORANGE)
ax.set_xticks(x); ax.set_xticklabels(labels,fontsize=10)
ax.set_ylabel("g5均值%",color=GREEN); ax2.set_ylabel(">10%命中%",color=BLUE)
ax.set_title(f"① Top6(n={len(top6)}) vs 对照组(n={len(ctrl)})：评分有效，分层清晰",fontsize=11,fontweight="bold")
ax.grid(alpha=.3,axis="y")

# 图2：被漏掉的大牛股 g5 Top12
ax = axes[0][1]
big = sorted([x for x in ctrl if x["g5"] > 30], key=lambda x: -x["g5"])[:12]
names = [(x.get("name") or x["code"])[:6] for x in big]
vals = [x["g5"] for x in big]
b = ax.barh(range(len(big)), vals, color=RED)
for i,v in enumerate(vals): ax.text(v+1,i,f"{v:.0f}%",va="center",fontsize=8)
ax.set_yticks(range(len(big))); ax.set_yticklabels(names,fontsize=8)
ax.invert_yaxis()
ax.set_title(f"② 对照组里被评分漏掉的大牛股（g5>30%，共{sum(1 for x in ctrl if x['g5']>30)}只）",fontsize=11,fontweight="bold")
ax.set_xlabel("5日最大浮盈%"); ax.grid(alpha=.3,axis="x")

# 图3：漏掉牛股 vs Top6 特征差异
ax = axes[1][0]
ctrl_big = [x for x in ctrl if x["g5"] > 30]
feats = ["oya_break","sig_chg","box_amp","pos_in_box","probe_vr","probe_gap"]
a = [statistics.mean(x[f] for x in ctrl_big) for f in feats]
bb = [statistics.mean(x[f] for x in top6) for f in feats]
x = range(len(feats))
ax.bar([i-0.18 for i in x], bb, 0.36, color=GREEN, label="Top6")
ax.bar([i+0.18 for i in x], a, 0.36, color=RED, label="漏掉牛股")
ax.set_xticks(list(x)); ax.set_xticklabels(feats, fontsize=9, rotation=15)
ax.set_title("③ 评分盲区：漏掉牛股突破幅度仅3%（Top6为7.6%）",fontsize=11,fontweight="bold")
ax.legend(fontsize=9); ax.grid(alpha=.3,axis="y")

# 图4：突破幅度分档 → 大牛股命中率（指导迭代）
ax = axes[1][1]
allrows = rows
seg = [(0,2,"<2%"),(2,4,"2-4%"),(4,7,"4-7%"),(7,10,"7-10%"),(10,99,">=10%")]
hr=[];lb=[]
for lo,hi,l in seg:
    sub=[x for x in allrows if lo<=x["oya_break"]<hi]
    if not sub: continue
    lb.append(l)
    hr.append(sum(1 for x in sub if x["g5"]>30)/len(sub)*100)
    print(f"突破{l}: n={len(sub)} 大牛股率={hr[-1]:.1f}%")
ax.bar(lb,hr,color=[RED if v<5 else GREEN for v in hr])
for i,v in enumerate(hr): ax.text(i,v+0.15,f"{v:.1f}%",ha="center",fontsize=9)
ax.set_title("④ 突破幅度 vs 大牛股率：小突破(<4%)也藏牛股，评分偏重突破",fontsize=11,fontweight="bold")
ax.set_ylabel("g5>30%比例%"); ax.grid(alpha=.3,axis="y")

plt.tight_layout(rect=[0,0,1,0.96])
out="/workspace/评分Top6与对照组统计_2026-11-30.png"
plt.savefig(out,dpi=130,bbox_inches="tight")
print("saved:",out)
