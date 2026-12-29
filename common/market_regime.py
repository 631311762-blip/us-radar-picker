# -*- coding: utf-8 -*-
"""
大盘斜率环境提示（四模型每日推送顶部统一提示行，2026-12-22 固化）

口径：上证指数(sh)提示日及之前 N=20 个交易日收盘价线性回归斜率，
      折算为「20日累计趋势幅度%」。严格只用 ≤ 提示日数据，无前视。
数据源：common/state/index_daily.json（共用前置层每日刷新，零外网、云端/本地一致）。
实证依据：/workspace/大盘斜率环境与四大模型准确率关系_2026-12-22.md
          （25-26 扣费后收盘>0胜率 + t统计，四模型三闸已PASS）
"""
import json
import os

_COMMON = os.path.dirname(os.path.abspath(__file__))
INDEX_F = os.path.join(_COMMON, "state", "index_daily.json")

# 各档位下的模型分工 + 25-26 该档实证（胜率/净期望/t）
PLAN = {
    "强上升":   dict(attack="奥雅",             avoid="怡达/破位/莲花", note="过热不追高"),
    "温和上升": dict(attack="怡达/奥雅/莲花",   avoid="破位",           note="健康趋势"),
    "震荡":     dict(attack="怡达/破位",        avoid="无（奥雅/莲花轻仓）", note="结构行情"),
    "温和下降": dict(attack="破位/莲花",        avoid="奥雅",           note="回调低吸"),
    "强下降":   dict(attack="怡达/奥雅/莲花",   avoid="破位（轻仓）",   note="超跌反弹·S+3必走"),
}
MODEL_STAT = {
    "强上升":   {"怡达": ("回避", "57.1%/-1.63%/t-0.87"), "破位": ("回避", "69.0%/+0.45%/t0.55"),
                 "奥雅": ("主攻", "62.3%/+2.14%/t2.90"), "莲花": ("回避", "44.4%/+1.43%/t0.52")},
    "温和上升": {"怡达": ("主攻", "66.0%/+3.47%/t3.15"), "破位": ("回避", "51.6%/+0.52%/t0.44"),
                 "奥雅": ("主攻", "55.1%/+2.08%/t3.79"), "莲花": ("主攻", "66.7%/+2.50%/t3.10")},
    "震荡":     {"怡达": ("主攻", "57.7%/+1.44%/t2.10"), "破位": ("主攻", "63.6%/+2.09%/t2.01"),
                 "奥雅": ("轻仓", "49.4%/+0.74%/t1.12"), "莲花": ("轻仓", "62.0%/+1.28%/t1.37")},
    "温和下降": {"怡达": ("轻仓", "52.1%/+2.50%/t1.57"), "破位": ("主攻", "61.4%/+2.00%/t2.76"),
                 "奥雅": ("回避", "44.7%/-0.63%/t-0.55"), "莲花": ("主攻", "57.9%/+2.48%/t2.21")},
    "强下降":   {"怡达": ("主攻", "62.2%/+3.15%/t3.28"), "破位": ("轻仓", "62.0%/+1.37%/t1.65"),
                 "奥雅": ("主攻", "76.0%/+4.00%/t3.21"), "莲花": ("主攻", "61.1%/+2.16%/t2.45")},
}


def _load_sh():
    try:
        with open(INDEX_F, encoding="utf-8") as f:
            d = json.load(f)
        rows = d.get("data", {}).get("sh") or []
        rows = sorted([r for r in rows if r.get("day") and r.get("close") is not None],
                      key=lambda x: x["day"])
        return rows
    except Exception:
        return []


def slope_pct(date=None, n=20):
    """返回 (斜率%, 使用末日)；只用 ≤ date 的收盘价。失败返回 (None, None)"""
    rows = _load_sh()
    if not rows:
        return None, None
    if date:
        rows = [r for r in rows if r["day"] <= date]
    if len(rows) < n:
        return None, None
    sub = rows[-n:]
    ys = [float(r["close"]) for r in sub]
    xs = list(range(n))
    mx = my = sum(xs) / n
    my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None, None
    k = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    return round(k * (n - 1) / ys[0] * 100, 2), sub[-1]["day"]


def regime_of(s):
    if s is None:
        return "数据不足"
    if s > 5.0:
        return "强上升"
    if s >= 1.5:
        return "温和上升"
    if s > -1.5:
        return "震荡"
    if s > -5.0:
        return "温和下降"
    return "强下降"


WARN_WEAK_FOLLOW = "⚠️跟风弱票·降权"


def weak_follow_warn(tag):
    """高相关(R>0.8) + ↘弱势 → 返回醒目标注串，否则空串。
    2026-12-29 修复：按『｜』分段判定，避免跨题材误配（主标签R值来自题材A、
    ↘弱势来自题材B时误标）；同时排除含『龙头/领涨』的强势段。
    只做标注、不删信号；仅作用于推送正文，不碰标签缓存和选股逻辑。"""
    try:
        t = str(tag or "")
        import re
        for seg in re.split(r"[｜|]", t):
            m = re.search(r"R\s*0\.(\d+)", seg)
            r = int(m.group(1)) / 100.0 if m else 0.0
            if r > 0.8 and "↘弱势" in seg and not any(k in seg for k in ("龙头", "领涨")):
                return " " + WARN_WEAK_FOLLOW
    except Exception:
        pass
    return ""


def regime_lines(date=None, model=None):
    """返回推送顶部环境提示行列表（1~2行）。任何异常返回空列表，绝不影响推送。"""
    try:
        s, used = slope_pct(date, 20)
        if s is None:
            return []
        reg = regime_of(s)
        p = PLAN.get(reg)
        if not p:
            return []
        line = ("📊 大盘环境：20日斜率 %+.2f%% · %s（%s）｜主攻 %s ｜ 回避 %s"
                % (s, reg, p["note"], p["attack"], p["avoid"]))
        out = [line]
        if model and reg in MODEL_STAT and model in MODEL_STAT[reg]:
            st, ev = MODEL_STAT[reg][model]
            out.append("🎯 %s当前环境：%s（该档25-26扣费胜率/期望/t = %s）" % (model, st, ev))
        return out
    except Exception:
        return []
