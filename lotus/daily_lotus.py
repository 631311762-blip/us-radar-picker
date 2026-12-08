#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
莲花模型 · 每日选股推送（统一流水线版 · 三段式）
==================================================
按仓库共同前置层契约接入，与其他模型（yida/kaizhong/low_shadow 等）一致：
  · 样本池：读 common/state/universe.json（已剔除 ST/立信/监管立案/次新）
  · K线：读 common/state/klines 共享缓存（ctx.kline，严格离线）
  · 台账：ctx.record() 落盘，自动进入次日统一回溯（条件④）
  · 推送：复用 common/notify.py（PushPlus，token 从 PUSHPLUS_TOKEN 环境变量读）

三段式微信推送：
  第一段【当日推送】  —— 当日莲花精选池（V1.5 四闸门·方案2放宽），主策略不进微信
  第二段【历史样本观察】—— 最近已推精选池样本的后续表现（统一复盘口径）
  第三段【莲花重点1】  —— 江南化工式二次买点：从历史莲花样本里找"今日缩量不跌日"

两段选股逻辑：
  A. 原始买点：大涨突破后3~6日下探实体中位线并回升（黄金坑），提示日=下探回升当日；
     主策略V1.2 + 精选池V1.5四闸门（方案2：实体≥0.3、萎缩比<1.8）；T+1开盘买、T+2高点卖。
  B. 莲花重点1（江南化工式二次买点）：历史莲花提示日后走出≥10%趋势，
     今日出现缩量不跌日（量比<0.7、跌幅>-3%、收盘≥提示日收盘）→ 当日提示二次上车点。

运行：
  python3 lotus/daily_lotus.py                # 正式：选股+落台账+推送
  python3 lotus/daily_lotus.py --no-push      # 调试：只选股落台账，不推送
"""
import os
import sys
import json
import argparse
import numpy as np

# 仓库 common 层在上级目录
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "common"))

import kit
import notify as common_notify
try:
    import theme_attr   # 通用题材归属判定（共享K线+按天缓存，四模型共用）
except Exception as _e:
    theme_attr = None
    print("[lotus] 题材归属模块加载失败(不影响推送): %s" % _e, flush=True)

# ---- 参数（与 lotus/config.json 保持一致）----
P_BASE = dict(cv=0.09, amp=0.30, brk=9.0, vr=1.5, gap=(3, 6), vcv=0.50)
# V1.5（方案2·獐子岛类并入精选池）：实体下限0.5→0.3，萎缩上限1.0→1.8（避开≥2.0危险区）
P_LEAN = dict(body_min=0.3, depth_lo=20, depth_hi=150, tip_lo=-2, tip_hi=3)
P_WANE = dict(amp15=28.0, cv15=5.0, shrink=1.8)
# 莲花重点1：江南化工式二次买点（宽松两条件 + 缩量不跌日起算）
P_RETRACE = dict(trend_days=5, trend_up=10.0, vr_s=0.70,
                 drop_floor=-3.0, lookback=12)
MIN_BARS = 45


def load_cfg():
    path = os.path.join(os.path.dirname(__file__), "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _load_bars(ctx, code, count):
    bars = ctx.kline(code, count=count)
    if not bars or len(bars) < MIN_BARS:
        return None
    return sorted(bars, key=lambda b: b.get("date", ""))


def _arrays(bars):
    n = len(bars)
    c = np.array([b["close"] for b in bars], dtype=float)
    o = np.array([b["open"] for b in bars], dtype=float)
    h = np.array([b["high"] for b in bars], dtype=float)
    l = np.array([b["low"] for b in bars], dtype=float)
    v = np.array([b["volume"] for b in bars], dtype=float)
    dates = [b["date"] for b in bars]
    with np.errstate(divide="ignore", invalid="ignore"):
        pct = np.divide(np.diff(c, prepend=c[0]), c, out=np.zeros(n), where=c != 0) * 100
        vma5 = np.convolve(v, np.ones(5) / 5, mode="full")[:n]
        vma5[0:4] = np.nan
        vr = v / vma5
    return n, c, o, h, l, v, dates, pct, vr


def scan_one(ctx, code, name):
    """【第一段】当日莲花原始买点：返回命中信号 dict 或 None。"""
    bars = _load_bars(ctx, code, 120)
    if not bars:
        return None
    n, c, o, h, l, v, dates, pct, vr = _arrays(bars)
    target = dates[-1]
    for b in range(20, n):
        if not (pct[b] >= P_BASE["brk"] and vr[b] >= P_BASE["vr"]):
            continue
        body = abs(c[b] - o[b])
        if body <= 0:
            continue
        mid = (o[b] + c[b]) / 2
        w = c[b - 20:b]
        if len(w) < 20:
            continue
        if w.std() / w.mean() > P_BASE["cv"]:
            continue
        if (w.max() - w.min()) / w.min() > P_BASE["amp"]:
            continue
        for t in range(b + 3, b + 7):
            if t >= n:
                continue
            if dates[t] != target:
                continue
            depth = (mid - l[t]) / body * 100
            if depth < 0 or not (c[t] >= o[t]):
                continue
            m = v[b + 1:t + 1]
            if len(m) < 3 or (m.std() / m.mean() if m.mean() > 0 else 9) > P_BASE["vcv"]:
                continue
            tpct = (c[t] / c[t - 1] - 1) * 100
            w15h, w15l = h[b - 15:b], l[b - 15:b]
            w15c, w15v = c[b - 15:b], v[b - 15:b]
            amp15 = (w15h.max() - w15l.min()) / w15l.min() * 100
            cv15 = w15c.std() / w15c.mean() * 100
            shrink = w15v[-5:].mean() / w15v[:5].mean() if w15v[:5].mean() > 0 else 9
            g1 = P_LEAN["tip_lo"] <= tpct <= P_LEAN["tip_hi"]
            g2 = body >= P_LEAN["body_min"]
            g3 = P_LEAN["depth_lo"] <= depth <= P_LEAN["depth_hi"]
            g4 = (amp15 <= P_WANE["amp15"] and cv15 <= P_WANE["cv15"]
                  and shrink < P_WANE["shrink"])
            is_lean = g1 and g2 and g3 and g4
            return dict(
                code=code, name=name,
                big_day=dates[b], big_pct=round(float(pct[b]), 1), vr=round(float(vr[b]), 2),
                gap=t - b, depth=round(float(depth), 1), body=round(float(body), 2),
                tip_pct=round(float(tpct), 2), tip_close=round(float(c[t]), 2),
                amp15=round(float(amp15), 1), cv15=round(float(cv15), 2),
                shrink=round(float(shrink), 3), tip_date=dates[t],
                level="精选池" if is_lean else "主策略",
                gates="".join("过" if x else "拦" for x in (g1, g2, g3, g4)),
            )
    return None


def _is_lotus_tip(c, o, h, l, v, pct, vr, b, t, n):
    """判定 t 是否为有效莲花提示日（主策略V1.2，depth>=0），供二次买点回溯复用。"""
    if not (pct[b] >= P_BASE["brk"] and vr[b] >= P_BASE["vr"]):
        return False
    body = abs(c[b] - o[b])
    if body <= 0:
        return False
    mid = (o[b] + c[b]) / 2
    if t < b + 3 or t > b + 6 or t >= n:
        return False
    depth = (mid - l[t]) / body * 100
    if depth < 0 or not (c[t] >= o[t]):
        return False
    m = v[b + 1:t + 1]
    if len(m) < 3 or (m.std() / m.mean() if m.mean() > 0 else 9) > P_BASE["vcv"]:
        return False
    return True


def scan_retrace(ctx, code, name):
    """【莲花重点1】江南化工式二次买点：今日=缩量不跌日S，回看历史莲花提示日T。

    条件（严格复刻 retrace_trend.py 用户确认口径，且不偷看未来）：
      1) 存在历史莲花提示日 T（主策略V1.2），T 在 [s-12, s-1] 内；
      2) T 后 trend_days 日内收盘累计涨幅 >= trend_up%（趋势确立，仅用截至今日的数据）；
      3) 今日 S 为缩量不跌日：量比 < vr_s、当日跌幅 > drop_floor、收盘 >= T日收盘。
    命中返回 dict（含买点=今日收盘价）或 None。
    """
    bars = _load_bars(ctx, code, 160)
    if not bars:
        return None
    n, c, o, h, l, v, dates, pct, vr = _arrays(bars)
    s = n - 1  # 今日 = 最新交易日
    if s < 1:
        return None
    # ③ 今日必须缩量不跌
    drop = (c[s] / c[s - 1] - 1) * 100
    if not (vr[s] < P_RETRACE["vr_s"] and drop > P_RETRACE["drop_floor"]):
        return None
    # 回看历史莲花提示日 T（窗口内、在今日之前）
    lo = max(20, s - P_RETRACE["lookback"])
    for t in range(lo, s):
        # 找以 t 为提示日的成立形态：大涨日 b ∈ [t-6, t-3]
        tip_ok = False
        for b in range(t - P_BASE["gap"][1], t - P_BASE["gap"][0] + 1):
            if b < 20:
                continue
            if _is_lotus_tip(c, o, h, l, v, pct, vr, b, t, n):
                tip_ok = True
                break
        if not tip_ok:
            continue
        # ② 趋势确立：T 后 trend_days 日内累计涨 >= trend_up%（只用截至今日数据）
        up_max = 0.0
        for k in range(t + 1, min(t + 1 + P_RETRACE["trend_days"], s + 1)):
            up_max = max(up_max, (c[k] / c[t] - 1) * 100)
        if up_max < P_RETRACE["trend_up"]:
            continue
        # ③ 收盘 >= 提示日收盘（趋势未破坏）
        if c[s] < c[t]:
            continue
        return dict(
            code=code, name=name,
            tip_date=dates[t], s_date=dates[s],
            tip_close=round(float(c[t]), 2), buy=round(float(c[s]), 2),
            up_max=round(float(up_max), 2), hold=s - t,
            vr_s=round(float(vr[s]), 2), drop_s=round(float(drop), 2),
        )
    return None


def build_history_observe(ctx, max_rows=3):
    """【第二段】历史样本观察：从统一台账复盘已推精选池样本近期表现。

    胜率统一用【3日收盘 R>3%】口径，与表格展示口径完全一致（不再混用
    kit.review 的 5日/1日/10日混合 win_rate）。表格只列达标样本，最多3行；
    总体样本数/达标数/均值用 stat 一行交代，避免大表格刷屏、也不误导。"""
    try:
        rv = ctx.review(save=False)
    except Exception:
        return [], None
    details = rv.get("details", []) if isinstance(rv, dict) else []
    all_rows = []
    for d in details:
        r3 = d.get("t3_close")
        if r3 is None:
            continue
        all_rows.append(dict(date=d.get("date", ""), code=d.get("code", ""),
                             name=d.get("name", ""), ret3=round(float(r3) * 100, 2)))
    if not all_rows:
        return [], None
    n = len(all_rows)
    win_rows = [r for r in all_rows if r["ret3"] > 3]
    stat = dict(n=n, win=len(win_rows),
                wr=round(len(win_rows) / n * 100, 1),
                avg=round(sum(r["ret3"] for r in all_rows) / n, 2))
    # 表格只列达标(✅)样本，最多 max_rows 行；全貌由 stat 汇总交代
    return win_rows[-max_rows:], stat


def build_push(ctx, picks, universe_n, tip_date, retrace_hits, hist_rows, hist_stat):
    """生成三段式微信推送（瘦身版·PushPlus html 友好）。
    第一段当日精选池；第二段历史样本观察；第三段莲花重点1。
    每段最多3行、紧凑文本呈现，避免大表格刷屏与内容截断。"""
    lean = [p for p in picks if p["level"] == "精选池"]
    # 题材归属标签（共享K线+按天缓存，失败不影响推送）
    tt = {}
    if theme_attr is not None:
        try:
            tt = theme_attr.tag_codes([p["code"] for p in picks] +
                                      [r["code"] for r in retrace_hits], date=tip_date)
        except Exception as _e:
            print("[lotus] 题材标签生成失败(不影响推送): %s" % _e, flush=True)

    def _theme(code):
        return ("｜" + tt[code]) if tt.get(code) else ""

    # 历史样本观察段：每天用当天行情重算雷达标签（2026-12-09）
    tf = {}
    if theme_attr is not None and hist_rows:
        try:
            tf = theme_attr.follow_tags([r["code"] for r in hist_rows], date=tip_date)
        except Exception as _e:
            print("[lotus] 历史段雷达标签失败(不影响推送): %s" % _e, flush=True)
    def _follow(code):
        return ("｜" + tf[code]) if tf.get(code) else ""

    title = "莲花模型 · %s 精选池%d｜莲花重点%d" % (tip_date, len(lean), len(retrace_hits))
    lines = ["<b>莲花模型 · %s</b>｜样本池 %d｜T+1开盘买" % (tip_date, universe_n), ""]

    # ===== 第一段：当日推送（最多3行）=====
    lines.append("<b>【一、当日推送】精选池 V1.5 · %s</b>" % tip_date)
    if lean:
        for p in lean[:3]:
            lines.append("%s %s｜涨幅%+.2f%% 深度%.0f%% 萎缩比%.2f%s" % (
                p["code"], p["name"], p["tip_pct"], p["depth"], p["shrink"], _theme(p["code"])))
        if len(lean) > 3:
            lines.append("…等%d只（详见台账）" % len(lean))
    else:
        lines.append("今日无标的。四闸门全过者稀少，空仓也是一种操作。")
    lines.append("")

    # ===== 第二段：历史样本观察（最多3行，胜率统一3日收盘口径）=====
    lines.append("<b>【二、历史样本观察】近期精选池（3日收盘口径 R&gt;3%）</b>")
    if hist_stat and hist_stat.get("n"):
        s = hist_stat
        head = "近%d只 · 达标%d只 · 胜率<b>%.1f%%</b> · 均值%+.2f%%" % (
            s["n"], s["win"], s["wr"], s["avg"])
        lines.append(head)
        for r in (hist_rows or [])[:3]:
            lines.append("✅ %s %s %s %+.2f%%%s" % (
                r["date"], r["code"], r["name"], r["ret3"], _follow(r["code"])))
    else:
        lines.append("暂无历史推荐记录，自本期起开始跟踪。")
    lines.append("")

    # ===== 第三段：莲花重点1（最多3行）=====
    lines.append("<b>【三、莲花重点1】江南化工式二次买点</b>")
    if retrace_hits:
        for r in retrace_hits[:3]:
            lines.append("%s %s｜提示日%s 累涨%.0f%% 今量比%.2f 今收买%s" % (
                r["code"], r["name"], r["tip_date"], r["up_max"], r["vr_s"], _theme(r["code"])))
        if len(retrace_hits) > 3:
            lines.append("…等%d只" % len(retrace_hits))
        lines.append("回溯975样本：理想卖52.31%／现实收盘37.23%。")
    else:
        lines.append("今日无缩量不跌标的。")
    lines.append("")

    lines.append("📈操作：T+1开盘买，+5~6%止盈、不超3日、破买入价-5%止损；最高价为理想卖点、实盘打折，快出优于死拿。")
    lines.append("历史形态统计，不构成投资建议。")
    return title, "<br>".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true", help="只选股落台账，不推送")
    args = ap.parse_args()

    cfg = load_cfg()
    ctx = kit.ModelContext("lotus")
    print("[lotus] 莲花模型每日流程启动(三段式)，日期=%s" % ctx.today, flush=True)

    universe = ctx.universe()
    print("[lotus] 共同样本池 %d 只" % len(universe), flush=True)

    picks = []
    retrace_hits = []
    for x in universe:
        code = str(x.get("code", "")).zfill(6)
        name = x.get("name", "")
        if not code or code == "000000":
            continue
        # 第一段：当日原始买点
        try:
            sig = scan_one(ctx, code, name)
            if sig:
                picks.append(sig)
        except Exception as e:
            print("[lotus] %s 原始买点扫描异常: %s" % (code, e), flush=True)
        # 第三段：莲花重点1 江南化工式二次买点
        try:
            rh = scan_retrace(ctx, code, name)
            if rh:
                retrace_hits.append(rh)
        except Exception as e:
            print("[lotus] %s 二次买点扫描异常: %s" % (code, e), flush=True)

    # 精选池优先，其次按下探深度
    picks.sort(key=lambda p: (0 if p["level"] == "精选池" else 1, -p["depth"]))
    retrace_hits.sort(key=lambda r: -r["up_max"])
    n_lean = sum(1 for p in picks if p["level"] == "精选池")
    print("[lotus] 原始买点命中 %d（精选池%d/主策略%d）；莲花重点1命中 %d" % (
        len(picks), n_lean, len(picks) - n_lean, len(retrace_hits)), flush=True)

    # 落台账（仅原始买点，保持统一回溯口径；莲花重点1摘要放 extra）
    tip_date = picks[0]["tip_date"] if picks else ctx.today
    ctx.record(picks, date=tip_date,
               extra={"model_version": cfg.get("版本", "V1.5"),
                      "莲花重点1": [{"code": r["code"], "name": r["name"],
                                  "tip_date": r["tip_date"], "s_date": r["s_date"]}
                                 for r in retrace_hits]})

    # 第二段：历史样本观察
    hist_rows, hist_stat = build_history_observe(ctx)

    # 推送
    if not args.no_push:
        title, content = build_push(ctx, picks, len(universe), tip_date,
                                    retrace_hits, hist_rows, hist_stat)
        ok, detail = common_notify.send_alert(title, content)
        print("[lotus] 推送结果: %s (%s)" % (ok, detail), flush=True)
    else:
        title, content = build_push(ctx, picks, len(universe), tip_date,
                                    retrace_hits, hist_rows, hist_stat)
        print("[lotus] --no-push，跳过推送。标题=%s" % title, flush=True)

    print("[lotus] 完成", flush=True)


if __name__ == "__main__":
    main()
