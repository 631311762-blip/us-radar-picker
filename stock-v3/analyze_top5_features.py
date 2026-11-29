# -*- coding: utf-8 -*-
r"""
Top5 高收益共同特征归因 + 缩小样本量方案验证
基于 top5_first.json（2026 首推去重 2123 条），对候选过滤条件做：
  - 分档统计 g5 均值 / g5≥20%命中率 / r5 / 样本数
  - 计算该条件能否"缩小样本"且"保留高收益"（召回率：Top高收益组被保留的比例）
只读分析，不改模型。
"""
import os, json, statistics

HERE = os.path.dirname(os.path.abspath(__file__))
rows = json.load(open(os.path.join(HERE, "top5_first.json"), encoding="utf-8"))
N = len(rows)


def board_of(code):
    if code.startswith("bj"):
        return "北交所"
    if code.startswith("sz30"):
        return "创业板"
    if code.startswith("sh688"):
        return "科创板"
    return "主板"


def dist(sub):
    if not sub:
        return "n=0"
    g = [x["g5"] for x in sub]; r = [x["r5"] for x in sub]
    return (f"n={len(sub):4d} g5={statistics.mean(g):6.2f}% "
            f"hit20={sum(1 for v in g if v>=20)/len(g)*100:5.1f}% "
            f"r5={statistics.mean(r):6.2f}% 胜={sum(1 for v in r if v>0)/len(r)*100:4.1f}%")


# 高收益基准组：g5 top 5%（作为"不能误杀"的目标）
ORDER = sorted(rows, key=lambda x: -x["g5"])
TOPK = max(1, int(N * 0.05))
top_set = set((x["code"], x["date"]) for x in ORDER[:TOPK])


def recall(sub):
    """该子集保留了多少 top5% 高收益样本"""
    kept = sum(1 for x in sub if (x["code"], x["date"]) in top_set)
    return f"召回 {kept}/{TOPK} ({kept/TOPK*100:.0f}%)"


print(f"全样本 N={N} | 基准：{dist(rows)}")
print(f"高收益目标组 g5 Top5% = {TOPK} 条（g5≥{ORDER[TOPK-1]['g5']}%）\n")

# ===== 单特征分档 =====
def buckets(name, keyfn, edges, labels=None):
    print(f"\n### {name}")
    groups = [[] for _ in range(len(edges) + 1)]
    for x in rows:
        v = keyfn(x)
        placed = False
        for i, e in enumerate(edges):
            if v < e:
                groups[i].append(x); placed = True; break
        if not placed:
            groups[-1].append(x)
    labs = labels or [f"<{e}" for e in edges] + [f">={edges[-1]}"]
    for lab, sub in zip(labs, groups):
        print(f"  {lab:<14} {dist(sub)}  {recall(sub)}")


buckets("缩量比 mid_vs_probe（试盘后均量/试盘量，越低越缩）",
        lambda x: x["mid_vs_probe"] if x["mid_vs_probe"] is not None else 9,
        [0.3, 0.45, 0.6, 0.8, 1.0])

buckets("试盘量比 probe_vr",
        lambda x: x["probe_vr"] if x["probe_vr"] is not None else 0,
        [2.5, 3.0, 4.0, 5.0])

buckets("突破力度 oya_break (%)",
        lambda x: x["oya_break"],
        [1, 3, 5, 8])

buckets("量/试盘 vol_x",
        lambda x: x["vol_x"],
        [1.0, 1.3, 1.8, 2.5])

buckets("箱体振幅 box_amp (%)",
        lambda x: x["box_amp"],
        [12, 18, 24])

buckets("破位幅度 bd_pct (%)（负数=跌破支撑，越深洗越狠）",
        lambda x: x["bd_pct"] if x["bd_pct"] is not None else 0,
        [-20, -12, -6, -3])

buckets("次日量比 nxt_ratio",
        lambda x: x["nxt_ratio"] if x["nxt_ratio"] is not None else 9,
        [0.8, 1.0, 1.3, 1.8, 2.2])

print("\n### 是否涨停 is_limit_up")
for v in (True, False):
    sub = [x for x in rows if x["is_limit_up"] == v]
    print(f"  {'涨停' if v else '非涨停':<14} {dist(sub)}  {recall(sub)}")

print("\n### 板块")
for bd in ("主板", "创业板", "科创板", "北交所"):
    sub = [x for x in rows if board_of(x["code"]) == bd]
    print(f"  {bd:<14} {dist(sub)}  {recall(sub)}")

print("\n### 月份")
for m in range(1, 12):
    sub = [x for x in rows if x["date"][5:7] == f"{m:02d}"]
    print(f"  {m:02d}月{'':<11} {dist(sub)}  {recall(sub)}")

# ===== 组合条件验证（针对 Top5 特征）=====
print("\n" + "=" * 90)
print("组合过滤方案验证（目标：缩小样本量，同时保住高收益）")
print("=" * 90)

def filt(label, fn):
    sub = [x for x in rows if fn(x)]
    kept = sum(1 for x in sub if (x["code"], x["date"]) in top_set)
    shrink = (1 - len(sub) / N) * 100
    # Top5(g5) 是否保留
    top5 = sorted(rows, key=lambda x: -x["g5"])[:5]
    kept5 = sum(1 for x in top5 if fn(x))
    print(f"{label:<48} {dist(sub)} | 缩量{shrink:4.1f}% 召回{kept/TOPK*100:3.0f}% Top5保留{kept5}/5")

filt("基准（无过滤）", lambda x: True)
filt("缩量比≤0.53", lambda x: x["mid_vs_probe"] is not None and x["mid_vs_probe"] <= 0.53)
filt("试盘量比≥2.3", lambda x: x["probe_vr"] and x["probe_vr"] >= 2.3)
filt("缩量比≤0.53 且 试盘量比≥2.3",
     lambda x: x["mid_vs_probe"] is not None and x["mid_vs_probe"] <= 0.53 and x["probe_vr"] and x["probe_vr"] >= 2.3)
filt("缩量比≤0.6 且 试盘量比≥2.3",
     lambda x: x["mid_vs_probe"] is not None and x["mid_vs_probe"] <= 0.6 and x["probe_vr"] and x["probe_vr"] >= 2.3)
filt("缩量比≤0.6 且 试盘量比≥2.3 且 破位≤-6%",
     lambda x: x["mid_vs_probe"] is not None and x["mid_vs_probe"] <= 0.6 and x["probe_vr"] and x["probe_vr"] >= 2.3
     and x["bd_pct"] is not None and x["bd_pct"] <= -6)
filt("缩量比≤0.7 且 试盘量比≥2.3 且 突破≥1%",
     lambda x: x["mid_vs_probe"] is not None and x["mid_vs_probe"] <= 0.7 and x["probe_vr"] and x["probe_vr"] >= 2.3
     and x["oya_break"] >= 1)
