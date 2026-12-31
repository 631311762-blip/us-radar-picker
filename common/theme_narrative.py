# -*- coding: utf-8 -*-
"""题材叙事画像（2026-12-31 用户提出）

现有题材库只有涨跌/龙头标签，缺「为什么涨」的事件逻辑与「会不会一日游」的判断。
本模块给每个强势题材补一段结构化叙事，字段分两类：

  自动量化（从 daily.json.gz 算，每天可复算）：
    breadth   上涨占比，≥80% 为「普涨」，<40% 为「只有龙头在撑」
    lu_share  涨停家数占成分比，≥5% 为「有梯队」，=0 为「情绪虚」
    stage     启动/发酵/高潮/退潮，由龙头连板+rank 变化推断
    persist   pct5 vs pct20，判断是单日脉冲还是连续多日
    one_day   是否疑似一日游：pct5≤1% 且涨停集中在龙头

  人工维护（事件逻辑，存在 narrative.json，需人工写）：
    trigger   事件起因（一句话）
    why_now   为什么是现在（催化链条）
    breadth_desc  广泛性：波及哪些行业/板块，是否跨主题
    sustains  为什么不会一日游（订单/政策/业绩兑现路径）
    risks     证伪信号（什么情况说明题材结束）
    side      受益侧面（密码/安全/数字金融 等多空分支）

调用：
    import theme_narrative as tn
    card = tn.card('网络安全')           # 自动量化 + 人工描述合并
    print(tn.format_card(card))
"""
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "state", "themes")
DAILY_GZ = os.path.join(STATE, "daily.json.gz")
NARRATIVE_JSON = os.path.join(STATE, "narrative.json")

# 自动量化阈值（与 theme_radar 的强势判定保持一致）
BREADTH_WIDE = 80.0      # 上涨占比 ≥80% 才算普涨
LU_SHARE_TEAM = 5.0       # 涨停占成分 ≥5% 才算有梯队
PERSIST_5D = 1.5         # pct5 ≥1.5% 才算连续多日而非单日脉冲


def _load_daily():
    import gzip
    if not os.path.exists(DAILY_GZ):
        return None
    return json.load(gzip.open(DAILY_GZ, "rt"))


def _load_narrative():
    if not os.path.exists(NARRATIVE_JSON):
        return {}
    return json.load(open(NARRATIVE_JSON, encoding="utf-8"))


def auto_metrics(theme, daily=None):
    """从 daily.json.gz 计算自动量化画像。"""
    daily = daily or _load_daily()
    if not daily:
        return None
    tv = (daily.get("themes") or {}).get(theme)
    if not tv:
        return None
    count = int(tv.get("count") or 0)
    lu = int(tv.get("limit_up") or 0)
    breadth = float(tv.get("up_ratio") or 0.0)
    pct1 = float(tv.get("pct1") or 0.0)
    pct5 = float(tv.get("pct5") or 0.0)
    pct20 = float(tv.get("pct20") or 0.0)
    rank = int(tv.get("rank") or 999)
    leaders = tv.get("leaders") or []
    max_streak = max([int(l.get("streak") or 0) for l in leaders] or [0])
    lu_share = (100.0 * lu / count) if count else 0.0

    # 阶段推断
    if max_streak >= 2 and breadth < 50 and lu >= 5:
        stage = "高潮分化(龙头%d连板/上涨占比仅%.0f%%)" % (max_streak, breadth)
    elif max_streak >= 3 and rank <= 20:
        stage = "高潮(龙头连板%d)" % max_streak
    elif lu >= 5 and rank <= 40:
        stage = "发酵(涨停%d家)" % lu
    elif breadth >= BREADTH_WIDE and rank <= 60:
        stage = "启动(普涨)"
    elif pct5 < 0 or (pct1 < -1 and rank > 80):
        stage = "退潮"
    else:
        stage = "震荡"

    # 持续性 / 一日游判断
    persist = pct5 >= PERSIST_5D
    one_day = (pct5 < 1.0) and (lu <= 2)

    return dict(
        date=daily.get("date"), count=count, limit_up=lu,
        breadth=breadth, lu_share=lu_share, rank=rank,
        pct1=pct1, pct5=pct5, pct20=pct20,
        max_streak=max_streak, stage=stage, persist=persist, one_day=one_day,
        wide=breadth >= BREADTH_WIDE, has_team=lu_share >= LU_SHARE_TEAM,
    )


def card(theme):
    """合并自动量化 + 人工叙事。"""
    m = auto_metrics(theme)
    narr = _load_narrative().get(theme, {})
    return dict(theme=theme, metrics=m, narrative=narr)


def format_card(c):
    """渲染一张题材叙事卡。"""
    theme = c.get("theme", "?")
    m, n = c.get("metrics"), c.get("narrative") or {}
    lines = ["━━ 题材叙事：%s ━━" % theme]
    if not m:
        lines.append("  (行情库无该题材数据)")
        return "\n".join(lines)
    lines.append("  数据日 %s | 成分 %d 家 | 涨停 %d 家(占比%.1f%%) | 排名 #%d"
                 % (m["date"], m["count"], m["limit_up"], m["lu_share"], m["rank"]))
    lines.append("  涨跌：今日 %+.2f%%  5日 %+.2f%%  20日 %+.2f%%  上涨占比 %.0f%%"
                 % (m["pct1"], m["pct5"], m["pct20"], m["breadth"]))
    lines.append("  阶段推断：%s | 持续性：%s | 疑似一日游：%s"
                 % (m["stage"], "✅连续多日" if m["persist"] else "⚠️单日脉冲",
                    "是" if m["one_day"] else "否"))
    if m["breadth"] < BREADTH_WIDE and m["limit_up"] <= 3:
        lines.append("  ⚠️ 广度不足：上涨占比%.0f%%、涨停仅%d家，是龙头行情而非板块性机会"
                     % (m["breadth"], m["limit_up"]))
    # 人工叙事
    if n:
        for key, label in (("trigger", "事件起因"), ("why_now", "为什么是现在"),
                           ("breadth_desc", "广泛性"), ("sustains", "为何不一日游"),
                           ("side", "受益侧面"), ("risks", "证伪信号")):
            if n.get(key):
                lines.append("  %s：%s" % (label, n[key]))
    else:
        lines.append("  (尚无人工事件逻辑，需补 narrative.json)")
    return "\n".join(lines)


def push_line(theme):
    """推送用精简叙事行（一行一个题材），供行业趋势模型挂在「②最佳题材」后。

    只保留决策最关键的：阶段 + 持续性 + 事件起因一句话 + 证伪信号一句话。
    无人工叙事时回退为自动量化行。
    """
    m = auto_metrics(theme)
    narr = _load_narrative().get(theme, {})
    if not m and not narr:
        return None
    head = []
    if m:
        head.append("%s" % m["stage"])
        head.append("连续多日" if m["persist"] else "单日脉冲")
        if m["one_day"]:
            head.append("⚠️疑似一日游")
        head.append("上涨占比%.0f%%" % m["breadth"])
    seg = "｜".join(head)
    trigger = narr.get("trigger") or ""
    risks = narr.get("risks") or ""
    # 截断长句，保持推送可读
    if trigger:
        trigger = "起因:" + (trigger[:60] + "…") if len(trigger) > 60 else "起因:" + trigger
    if risks:
        risks = "证伪:" + (risks[:50] + "…") if len(risks) > 50 else "证伪:" + risks
    parts = ["【%s】%s" % (theme, seg)]
    if trigger:
        parts.append(trigger)
    if risks:
        parts.append(risks)
    return "；".join(parts)


def strong_themes(min_rank=30):
    """列出当前强势题材（rank <= min_rank）及其叙事卡。"""
    daily = _load_daily()
    if not daily:
        return []
    out = []
    for name, tv in (daily.get("themes") or {}).items():
        if int(tv.get("rank") or 999) <= min_rank:
            out.append((name, int(tv.get("rank") or 999)))
    out.sort(key=lambda x: x[1])
    return [name for name, _ in out]


if __name__ == "__main__":
    import sys
    t = sys.argv[1] if len(sys.argv) > 1 else "网络安全"
    print(format_card(card(t)))
