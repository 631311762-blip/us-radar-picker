# -*- coding: utf-8 -*-
"""次日买入决策记忆卡（2026-11-29），强化用户实盘记忆。"""
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

from matplotlib import font_manager
for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
    if os.path.exists(fp):
        font_manager.fontManager.addfont(fp)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name()
        break
plt.rcParams["axes.unicode_minus"] = False

RED, GREEN, GRAY = "#c0392b", "#1e8449", "#555"
fig, ax = plt.subplots(figsize=(11, 7.2))
ax.set_xlim(0, 10); ax.set_ylim(0, 10); ax.axis("off")

ax.text(5, 9.6, "次日（T+1）买入决策记忆卡", ha="center", fontsize=20, fontweight="bold", color="#222")
ax.text(5, 9.05, "买点 = 提示日次日开盘价｜2026 全样本 1640 条验证｜决策单调有效",
        ha="center", fontsize=11, color=GRAY)

cards = [
    ("② 优选", "平开 / ±3%内 + 当日收阳", "重点买", "+3.53% / 胜60%", "#1e8449", "强正"),
    ("③ 可买", "低开>3% 但盘中翻红", "可买·控仓", "+0.47% / 胜46%", "#7d9c1e", "弱正"),
    ("⑤ 观察", "缺口不大 但当日收阴走弱", "暂不介入", "-3.53% / 胜27%", "#b7950b", "偏负"),
    ("① 不追", "高开 >3%", "不追·等回踩", "-1.41% / 胜33%", "#ca6f1e", "负"),
    ("④ 回避", "低开>3% 且续跌", "回避·放弃", "-5.59% / 胜20%", "#c0392b", "最差"),
]
y0 = 8.3
for i, (tag, cond, act, stat, color, _) in enumerate(cards):
    y = y0 - i * 1.42
    box = FancyBboxPatch((0.5, y - 1.05), 9, 1.18,
                         boxstyle="round,pad=0.02,rounding_size=0.12",
                         linewidth=1.4, edgecolor=color, facecolor="#fafafa")
    ax.add_patch(box)
    ax.add_patch(FancyBboxPatch((0.5, y - 1.05), 1.55, 1.18,
                                boxstyle="round,pad=0.02,rounding_size=0.12",
                                linewidth=0, facecolor=color))
    ax.text(1.28, y - 0.46, tag, ha="center", va="center", fontsize=13, fontweight="bold", color="white")
    ax.text(2.35, y - 0.38, cond, ha="left", va="center", fontsize=12.5, color="#222")
    ax.text(2.35, y - 0.78, "→ " + act, ha="left", va="center", fontsize=11.5, color=color, fontweight="bold")
    ax.text(9.1, y - 0.46, stat, ha="right", va="center", fontsize=12, color=color, fontweight="bold")

ax.text(5, 0.72, "口诀：低开看翻红、平开收阳最优、高开不追、低开续跌必避　｜　止损：跌破买入价-5% / 突破日最低×0.96",
        ha="center", fontsize=11, color="#222", fontweight="bold")
ax.text(5, 0.22, "注：为概率规律（最优档胜率约60%），非必胜；务必配止损、单票≤1/5仓。统计研究，不构成投资建议。",
        ha="center", fontsize=9, color=GRAY)

out = "/workspace/次日买入决策记忆卡_2026-11-29.png"
plt.savefig(out, dpi=130, bbox_inches="tight", facecolor="white")
print("saved", out)
