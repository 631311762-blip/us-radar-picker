import json, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import datafetch

for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
    try:
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name()
        break
    except Exception:
        pass
plt.rcParams["axes.unicode_minus"] = False

RED, GREEN, GRAY, BLUE = "#d62728", "#2ca02c", "#888", "#1f77b4"
CACHE = datafetch.load_market_cache(count=520)
rows = json.load(open("score_features.json", encoding="utf-8"))

# 构建序列
S = []
for r in rows:
    b = CACHE.get(r["code"])
    if not b: continue
    idxs = [i for i, z in enumerate(b) if z["date"] == r["date"]]
    if not idxs: continue
    idx = idxs[0]
    if idx + 11 >= len(b): continue
    buy = b[idx+1]["open"]
    closes = [b[idx+k]["last"] for k in range(1, 11)]
    S.append(dict(closes=closes, pre=[b[idx-j]["last"] for j in range(9,0,-1)], buy=buy))

fig, axes = plt.subplots(2, 2, figsize=(14, 9))
fig.suptitle("奥雅提示后持有期价格演变与卖出策略研究（2026 · 1577样本）",
             fontsize=16, fontweight="bold")

# --- 图1：分组累计收益路径 ---
ax = axes[0][0]
paths = {
    "巨亏<=-15%": lambda v: v<=-15,
    "大亏-15~-5%": lambda v: -15<v<=-5,
    "持平-5~5%": lambda v: -5<v<5,
    "盈利5~20%": lambda v: 5<=v<20,
    "大赚>=20%": lambda v: v>=20,
}
colors = [RED, "#ff7f0e", GRAY, "#7dbf5a", GREEN]
ret_base = [(s["closes"][9]/s["buy"]-1)*100 for s in S]
for (lab, fn), col in zip(paths.items(), colors):
    idx = [i for i, v in enumerate(ret_base) if fn(v)]
    if not idx: continue
    cum = [0]*10
    for i in idx:
        c = 0
        for k in range(10):
            c = (1+c/100)*(S[i]["closes"][k]/(S[i]["closes"][k-1] if k>0 else S[i]["buy"]))*100-100
            cum[k] += c
    ax.plot(range(1,11), [x/len(idx) for x in cum], marker="o", lw=2, label=f"{lab}(n={len(idx)})", color=col)
ax.axhline(0, color="k", lw=0.6, ls="--")
ax.set_title("① 分组累计收益路径：巨亏股买入首日即见顶持续阴跌", fontsize=11, fontweight="bold")
ax.set_xlabel("持有第N日"); ax.set_ylabel("相对买入价累计%")
ax.legend(fontsize=8, loc="lower left"); ax.grid(alpha=0.3)

# --- 图2：早期信号 → 巨亏率 ---
ax = axes[0][1]
sig = [
    ("全体基准", 25.4),
    ("D1收阴", 30.3),
    ("D1跌>2%", 33.8),
    ("2日累计<-3%", 44.2),
    ("2日累计<-5%", 55.4),
    ("3日累计<-5%", 52.3),
]
names = [x[0] for x in sig]; vals = [x[1] for x in sig]
bars = ax.bar(names, vals, color=[GRAY, "#ffb084", "#ff8c42", "#ff5722", RED, RED])
for b, v in zip(bars, vals):
    ax.text(b.get_x()+b.get_width()/2, v+1, f"{v}%", ha="center", fontsize=9)
ax.set_title("② 早期反转信号 → 最终巨亏率（2日累计<-5%达55%）", fontsize=11, fontweight="bold")
ax.set_ylabel("最终亏<-10%比例%"); ax.tick_params(axis="x", rotation=20)
ax.grid(alpha=0.3, axis="y")

# --- 图3：止损策略对比（收益 vs 巨亏率）---
ax = axes[1][0]
strat = [
    ("死拿10日", -1.64, 12.3),
    ("固定-7%", -1.14, 0.8),
    ("移动-3%", -0.17, 0.9),
    ("破MA5", -0.73, 2.3),
    ("固定7%+移动3%", -0.12, 0.3),
]
x = range(len(strat))
ret = [s[1] for s in strat]; huge = [s[2] for s in strat]
b1 = ax.bar([i-0.18 for i in x], ret, 0.36, color=BLUE, label="平均收益%")
ax2 = ax.twinx()
b2 = ax2.bar([i+0.18 for i in x], huge, 0.36, color=RED, alpha=0.75, label="巨亏率%<=-15")
for i, v in enumerate(ret):
    ax.text(i-0.18, v-0.08 if v<0 else v+0.05, f"{v:.2f}", ha="center", fontsize=8, color=BLUE)
for i, v in enumerate(huge):
    ax2.text(i+0.18, v+0.3, f"{v}%", ha="center", fontsize=8, color=RED)
ax.set_xticks(list(x)); ax.set_xticklabels([s[0] for s in strat], fontsize=8)
ax.set_ylabel("平均收益%", color=BLUE); ax2.set_ylabel("巨亏率%", color=RED)
ax.set_title("③ 卖出策略：组合策略兼顾收益与防巨亏", fontsize=11, fontweight="bold")
ax.grid(alpha=0.3, axis="y")

# --- 图4：移动止损3% 分月改善 ---
ax = axes[1][1]
months = ["01","02","03","04","05","06","07","08","09","10","11"]
improve = [-0.67,0.85,3.11,-2.02,3.76,3.55,0.29,0.63,1.96,1.47,11.93]
cols = [GREEN if v>0 else RED for v in improve]
bars = ax.bar(months, improve, color=cols)
for b, v in zip(bars, improve):
    ax.text(b.get_x()+b.get_width()/2, v+(0.3 if v>=0 else -0.6), f"{v:+.1f}", ha="center", fontsize=8)
ax.axhline(0, color="k", lw=0.6)
ax.set_title("④ 卖出策略分月改善：弱势月保护显著（11月+11.9%）", fontsize=11, fontweight="bold")
ax.set_xlabel("2026年月份"); ax.set_ylabel("相对死拿的收益改善%")
ax.grid(alpha=0.3, axis="y")

plt.tight_layout(rect=[0,0,1,0.96])
out = "/workspace/提示后持有期与卖出策略_2026-11-30.png"
plt.savefig(out, dpi=130, bbox_inches="tight")
print("saved:", out)