#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
theme_leader.py —— 第1关题材辅助：龙头强势时段 / 收益率 / 是否过气（2026-12-17）
================================================================================
用户口径（2026-12-17）：
  第1关题材判断时，补充"对应龙头最近的强势时间段及收益率"，方便判断是否过气。
  一个票是不是真龙头/题材还热不热，看龙头最近有没有涨停、连板、涨了多少、
  距今多久——比单看题材标签更直观。

功能：
  输入题材名 或 龙头代码，做两件事：
  1) 定位题材的当前龙头（从 theme_store.daily.json.gz 的 leaders 取，pct1/pct5/streak）
  2) 从行情库回溯龙头的"强势时段"：
     - 最近一组涨停簇（相邻涨停间隔≤CLUSTER_GAP 交易日算同一波）
     - 强势区间：该簇首个涨停前一日 → 末个涨停日
     - 区间累计收益率、涨停个数、最大连板数
     - 距今交易日数（新鲜度，相对 as_of）
     - 当前状态：🔥强势进行中 / ✅强势延续 / 🟡退潮观察 / 🔴过气
     - 涨停后表现：末个涨停之后到现在，是继续涨还是回落（判断资金是否撤离）

  支持 as_of 严格回放：只统计 as_of 及之前的行情，杜绝未来函数。

状态判定（阈值经真实龙头标定，见文末说明）：
  · 距今≤1日 且 末日仍涨停        → 🔥强势进行中
  · 距今≤3日                      → ✅强势延续
  · 距今 4~6日                    → 🟡退潮观察
  · 距今≥7日 或 涨停后已回落>5%   → 🔴过气

用法：
  python3 common/theme_leader.py --theme 人工智能
  python3 common/theme_leader.py --code 000818
  python3 common/theme_leader.py --theme 东数西算 --as-of 2026-12-14
  python3 common/theme_leader.py --code 300895 --as-of 2026-12-14   # 回放

  模块：
    from theme_leader import analyze_theme, analyze_code, format_leader_hint
    r = analyze_theme("人工智能", as_of="2026-12-16")
    r = analyze_code("000818", as_of="2026-12-16")
"""
import os
import sys
import json
import gzip
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import market_store as ms
import theme_store as ts
import common_lib as cm

CLUSTER_GAP = 3          # 相邻涨停间隔≤3交易日算同一波强势
LOOKBACK_DAYS = 120      # 回溯窗口（约半年）
STALE_DAYS = 7           # 距今≥7日判定过气
FADE_DAYS = 4            # 距今≥4日退潮观察
COOLING_DROP = 5.0       # 涨停后回落超5%也算过气信号


def _limit_threshold(code):
    """涨停阈值：科创板(688)/创业板(30) 20cm，其余 10cm。"""
    code = str(code).zfill(6)
    return 19.5 if code.startswith(("688", "30")) else 9.8


def _is_limit_up(chg, code):
    return chg >= _limit_threshold(code)


def _theme_leaders_from_daily(as_of=None):
    """从每日题材库取题材→leaders 映射。as_of 只影响是否用当日库（库为单文件，最新）。"""
    try:
        d = ts.load_daily()
        return d.get("themes", {}) or {}
    except Exception:
        return {}


def find_themes_of_leader(code):
    """某代码在哪些题材里是 leader → [(theme, leader_info, theme_info)]"""
    themes = _theme_leaders_from_daily()
    out = []
    for name, v in themes.items():
        for l in v.get("leaders", []) or []:
            if str(l.get("code", "")).zfill(6) == str(code).zfill(6):
                out.append((name, l, v))
                break
    return out


def find_leader_of_theme(theme):
    """题材名→龙头列表（按 pct5 排序）"""
    themes = _theme_leaders_from_daily()
    v = themes.get(theme)
    if not v:
        # 模糊匹配
        for name, vv in themes.items():
            if theme in name or name in theme:
                v = vv
                break
    if not v:
        return [], None
    leaders = sorted(v.get("leaders", []) or [],
                     key=lambda x: float(x.get("pct5") or 0), reverse=True)
    return leaders, v


def _analyze_bars(code, as_of=None):
    """回溯龙头行情，找最近涨停簇。返回分析 dict。"""
    # 性能优化：优先复用 shape_fit 预计算的收盘价矩阵（加载秒级），
    # 避开 MarketStore._build_index 每次重建全量索引的 35 秒开销。
    import shape_fit as sf
    cached = sf.load_matrix()
    if cached is not None:
        mat, idx = cached
        dates_all, codes_all = idx["dates"], idx["codes"]
        code6 = str(code).zfill(6)
        if code6 not in codes_all:
            return None
        j = codes_all.index(code6)
        series = np.asarray(mat[:, j], dtype=np.float64)
        # as_of 截断
        if as_of:
            keep = [i for i, d in enumerate(dates_all) if d[:10] <= as_of]
            if not keep:
                return None
            dates_all = [dates_all[i] for i in keep]
            series = series[keep]
        # 取回溯窗口内有值的部分
        valid = [i for i in range(len(series)) if np.isfinite(series[i])]
        if len(valid) < 5:
            return None
        valid = valid[-LOOKBACK_DAYS:]
        dates = [str(dates_all[i])[:10] for i in valid]
        close = series[valid]
    else:
        # 回退：矩阵缓存不存在才走 MarketStore（首次需 --build）
        s = ms.MarketStore()
        b = s.load_bars(code, start=None, end=as_of, count=None)
        if len(b) < 5:
            return None
        b = b[-LOOKBACK_DAYS:]
        dates = [str(x["date"])[:10] for x in b]
        close = np.array([float(x["close"]) for x in b], dtype=float)
    n = len(close)
    chg = np.zeros(n)
    chg[1:] = (close[1:] / close[:-1] - 1) * 100
    lu = [i for i in range(1, n) if _is_limit_up(chg[i], code)]
    last_date = dates[-1]

    result = {
        "code": str(code).zfill(6), "as_of": last_date,
        "bars": n, "current": round(float(close[-1]), 2),
        "limit_ups": [], "status": "", "status_level": "",
    }
    if not lu:
        result.update({"has_recent_lu": False, "days_since_lu": None,
                       "status": "近半年无涨停", "status_level": "cold"})
        return result

    # 涨停簇（相邻间隔≤CLUSTER_GAP）
    clusters, cur = [], [lu[0]]
    for i in lu[1:]:
        if i - cur[-1] <= CLUSTER_GAP:
            cur.append(i)
        else:
            clusters.append(cur)
            cur = [i]
    clusters.append(cur)
    recent = clusters[-1]                    # 最近一波强势
    first, last = recent[0], recent[-1]
    days_since = n - 1 - last                # 距今交易日数（相对 as_of）

    # 强势区间收益：首个涨停前一日 → 末个涨停日
    start = max(0, first - 1)
    ret = (close[last] / close[start] - 1) * 100

    # 最大连板数（末个涨停往前连续）
    lian, k = 0, last
    while k >= 1 and _is_limit_up(chg[k], code):
        lian += 1
        k -= 1

    # 涨停后表现：末个涨停日 → as_of
    after_ret = (close[-1] / close[last] - 1) * 100 if last < n - 1 else 0.0

    # 强势时段字符串
    period = "%s~%s" % (dates[start], dates[last])

    # 状态判定：涨停后回落幅度优先于天数（炸板/大跌=资金撤离，即使刚涨停过）
    last_is_lu = _is_limit_up(chg[-1], code)
    if days_since <= 1 and last_is_lu:
        # 明确标注涨停日，避免"当日"被误读成"今天"（行情库非实时，末日可能滞后）
        status, level = "🔥强势进行中（%s涨停）" % dates[last], "hot"
    elif after_ret <= -COOLING_DROP:
        # 涨停后已明显回落——这是最关键的"过气"信号，压倒天数
        status, level = "🔴过气/炸板（涨停后回落%.1f%%）" % after_ret, "stale"
    elif days_since <= 3:
        status, level = "✅强势延续（涨停后%d日/回落%.1f%%）" % (days_since, after_ret), "warm"
    elif days_since <= FADE_DAYS - 1:
        status, level = "🟡退潮观察（涨停后%d日/回落%.1f%%）" % (days_since, after_ret), "fade"
    elif days_since >= STALE_DAYS:
        status, level = "🔴过气（涨停后%d日/回落%.1f%%）" % (days_since, after_ret), "stale"
    else:
        status, level = "🟡退潮观察（涨停后%d日/回落%.1f%%）" % (days_since, after_ret), "fade"

    result.update({
        "has_recent_lu": True,
        "period": period,
        "period_start": dates[start],
        "period_end": dates[last],
        "days_since_lu": days_since,
        "lu_count": len(recent),
        "max_lian": lian,
        "period_ret": round(float(ret), 2),
        "after_lu_ret": round(float(after_ret), 2),
        "status": status,
        "status_level": level,
    })
    return result


def analyze_code(code, as_of=None, with_themes=False):
    """输入龙头代码 → 强势时段分析。

    with_themes=False（默认）：只回溯行情，秒级返回，用于诊断卡。
    with_themes=True：额外遍历题材库列出它所属题材（较慢，约30s），按需开启。
    """
    r = _analyze_bars(code, as_of)
    if r is None:
        return {"ok": False, "reason": "行情不足"}
    r["ok"] = True
    if with_themes:
        r["themes"] = [
            {"theme": name,
             "pct1": l.get("pct1"), "pct5": l.get("pct5"), "streak": l.get("streak"),
             "theme_strong": v.get("strong"), "theme_limit_up": v.get("limit_up")}
            for name, l, v in find_themes_of_leader(code)
        ]
    return r


def analyze_theme(theme, as_of=None):
    """输入题材名 → 龙头强势时段分析。"""
    leaders, tv = find_leader_of_theme(theme)
    if not leaders:
        return {"ok": False, "reason": "题材不存在或无龙头"}
    top = leaders[0]
    r = _analyze_bars(top.get("code"), as_of)
    if r is None:
        return {"ok": False, "reason": "龙头行情不足"}
    r["ok"] = True
    r["theme"] = theme
    r["leader_name"] = top.get("name")
    r["leader_pct1"] = top.get("pct1")
    r["leader_pct5"] = top.get("pct5")
    r["leader_streak"] = top.get("streak")
    r["theme_strong"] = tv.get("strong")
    r["theme_limit_up"] = tv.get("limit_up")
    r["theme_pct5"] = tv.get("pct5")
    return r


def format_leader_hint(r):
    """格式化成诊断卡第1关提示行。"""
    if not r.get("ok"):
        return "🏳️ 龙头分析：不可用（%s）" % r.get("reason", "未知")
    if not r.get("has_recent_lu"):
        return "🏳️ 龙头 %s：%s" % (r.get("code"), r.get("status"))
    lead = ("%s %s" % (r.get("leader_name", ""), r.get("code", ""))).strip()
    return ("🏳️ 龙头%s｜强势段%s 涨停%d个(最高%d连板) 区间%+.1f%%｜"
            "距今%d日 涨停后%+.1f%%｜%s"
            % (lead, r["period"], r["lu_count"], r["max_lian"], r["period_ret"],
               r["days_since_lu"], r["after_lu_ret"], r["status"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--theme", help="题材名")
    ap.add_argument("--code", help="龙头代码")
    ap.add_argument("--as-of", help="回放截止日 YYYY-MM-DD")
    args = ap.parse_args()
    if not args.theme and not args.code:
        print("用法: theme_leader.py --theme 人工智能 | --code 000818 [--as-of 2026-12-14]")
        return 0
    r = analyze_theme(args.theme, args.as_of) if args.theme else analyze_code(args.code, args.as_of)
    print("=" * 66)
    # 醒目提示数据截止日（行情库非实时，"距今"是相对数据末日而非今天）
    data_end = r.get("as_of") or r.get("period_end") or "?"
    try:
        import datetime as _dt
        today = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8))).strftime("%Y-%m-%d")
        if data_end != today:
            print("⚠️ 数据截止 %s（非今日 %s，行情库未更新到今天；下方'距今/状态'均以数据截止日为准）" %
                  (data_end, today))
    except Exception:
        pass
    print(format_leader_hint(r))
    if r.get("ok") and r.get("has_recent_lu"):
        print("  强势时段: %s (~%s) | 区间收益 %+.2f%%" %
              (r["period_start"], r["period_end"], r["period_ret"]))
        print("  涨停: %d个 / 最高%d连板 | 距今 %d 交易日 | 涨停后 %+.2f%%" %
              (r["lu_count"], r["max_lian"], r["days_since_lu"], r["after_lu_ret"]))
        print("  状态: %s" % r["status"])
        if args.theme:
            print("  题材: pct5=%s%% 涨停家数=%s strong=%s" %
                  (r.get("theme_pct5"), r.get("theme_limit_up"), r.get("theme_strong")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
