#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_six_models.py —— 六模型（实盘，含峨眉 R4.2） + 观察(山石) + 行业趋势 统一核查（2027-01-02 口径）
================================================================================
【2027-01-02 用户定稿】买点判断 = 六模型确认（怡达/破位/奥雅/莲花/星环/峨眉R4.2）或 行业趋势推荐；山石为观察模型，只看不买。
  【买点·五模型】
    1. 怡达 V3.1-3日确认      daily_yida.detect_confirmed              S+1开盘买→S+3收盘卖
    2. 破位 V3-3日确认        run.detect + 3个 detect_*（共4函数）      S+1开盘买→S+3收盘卖
    3. 奥雅 V2.1-3日确认含强势延续 oya_model.detect_confirmed          S+1开盘买→S+3收盘卖
    4. 莲花 V4.4 三分支       daily_lotus.scan_one（含墓碑线/跌停拦截/B日量比≥1.1/浅踩+次日确认） T+1开盘买→T+3收盘卖
    5. 星环 V4a              xinghuan_model.detect_at                 T+1开盘买→T+3收盘卖
  【买点·第七通道】
    6. 行业趋势推荐           industry_trend_signal.check              R+1开盘买→R+3收盘卖
  【实盘·峨眉（2027-01-02 起升为实盘）】
    🟢 峨眉 R4.2             emei_model.detect_r42（A9+B2_9 404条方案）        T+1开盘买→T+5收盘卖
  【观察·不构成买点（2027-01-02 起）】
    👁 山石 V2.2-观察版       shanshi_obs_model.detect_at（未过六条实盘标准）    T+1开盘买→T+3收盘卖

口径：全按扣费 0.16% 收盘口径；五模型**确认命中**即「有信号」；五模型全无时，**行业趋势推荐**
（2027-01-01 用户定第七通道：推送正文展示段出现即算，剔除段/历史跟踪段不算）命中同样算「有信号」。
观察模型（山石）只展示、**不计入 any_signal、不得作为买入依据**。
严禁只跑其中 1~4 个就下「无模型信号」结论（防错 E6/E9）。

【第七通道 · 行业趋势（2027-01-01）】
  · 范围：当日 industry_trend 推送正文展示段出现的个股（推荐名单/📋题材榜/观察标记，含⚠️标注）
  · 买点：推荐日 R 的次日 T+1 开盘 ｜ 卖点：R+3 收盘 ｜ 窗口 R+1~R+3（E12）
  · ⚠️ 2027-01-01 回测：该通道只有 D0 尾盘 14:50 买才显著，次日开盘买超额归零 → 仅作补充通道、不可重仓

【E11 双口径（2026-12-31 华蓝集团 301027 漏报后固化）】
  · 破位 `detect` 只是基础事件池，「近3日新事件」≠ 生产确认信号：必须与
    `detect_confirmed / detect_gapdown_washout / detect_focus2` 三确认分开。
    三确认全 false 时只报「⚠️待确认基础事件」，不得计入命中、不得据此给买点。
  · 星环等模型为「锚点 A → T=A+2 确认」，确认日可能早于核查日。除当日命中外，
    必须严格回放前 5 个交易日，找出仍在 T+1~T+win 持有窗口内的**已确认信号**
    （如 301027 星环 A=12-28 → T=12-30 确认 → 12-31 为 T+1 买点日），
    避免「确认日已过、当日无新确认」造成漏报。

用法：
  python3 common/check_six_models.py 300339                         # 行情末日收盘核查
  python3 common/check_six_models.py 300339 2026-12-30              # 指定历史日严格回放
  python3 common/check_six_models.py 300339 2026-12-31 --intraday 32.84,33.40,32.78,33.23,5801
  python3 common/check_six_models.py 300339 --json                  # 机器可读输出
"""
import argparse
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _d in ["", "common", "yida", "powei", "stock-v3", "lotus", "emei", "xinghuan", "shanshi"]:
    sys.path.insert(0, os.path.join(REPO, _d))

from common.kit import ModelContext  # noqa: E402
import daily_yida as yida            # noqa: E402
import run as powei                  # noqa: E402
import oya_model as oya              # noqa: E402
import daily_lotus as lotus          # noqa: E402
import emei_model as emei            # noqa: E402
import xinghuan_model as xinghuan    # noqa: E402
import daily_emei as emei_daily      # noqa: E402
import industry_trend_signal as its  # noqa: E402 第七通道：行业趋势推荐（2027-01-01 用户定）
import level_lines as ll          # noqa: E402 支撑/压力线与缩量回踩（2027-01-02 用户定，辅助）
import shanshi_obs_model as shanshi   # noqa: E402 观察模型·山石V2.2（2027-01-02 起，只看不买）

PROD_MODELS = ["怡达", "破位", "奥雅", "莲花", "星环", "峨眉"]   # 六模型（生产·买点，2027-01-02 起含峨眉R4.2）
OBS_MODELS = ["山石"]                                    # 观察模型（只看不买，2027-01-02 起）
WINDOWS = {
    "怡达": "S+1开盘买→S+3收盘卖",
    "破位": "S+1开盘买→S+3收盘卖",
    "奥雅": "S+1开盘买→S+3收盘卖",
    "莲花": "T+1开盘买→T+3收盘卖",
    "星环": "T+1开盘买→T+3收盘卖",
    "峨眉": "T+1开盘买→T+5收盘卖",
    "山石": "T+1开盘买→T+3收盘卖（观察）",
    "行业趋势": "R+1开盘买→R+3收盘卖",
}
# 持有窗口只统计生产六模型（观察模型不构成买点，不参与 E11 窗口回溯）
HOLD_DAYS = {"怡达": 3, "破位": 3, "奥雅": 3, "莲花": 3, "星环": 3, "峨眉": 5}
ACTIVE_LOOKBACK = 5   # 严格回看前 N 个交易日，捕捉仍在持有窗口内的已确认信号
IT_WINDOW = 3         # 行业趋势：R 日推荐 → T+1 开盘买 / T+3 收盘卖（2027-01-01 用户定）


class _BarsCtx:
    """让 scan_one 类接口读取指定（含盘中临时K线）的 bars。"""
    def __init__(self, base, bars):
        self._base = base
        self._bars = bars

    def kline(self, code, count=None, fallback=False):
        b = self._bars if count is None else self._bars[-count:]
        return list(b)

    def __getattr__(self, k):
        return getattr(self._base, k)


def _brief(rec, keys):
    if not rec:
        return None
    if isinstance(rec, dict):
        return {k: rec.get(k) for k in keys if k in rec}
    return str(rec)


def _eval_models(bars, code, name, target, ctx=None):
    """对截止 target 的 bars 做六模型**确认口径**判定（不含题材标识，严格因果）。"""
    s = len(bars) - 1
    models = {}

    # 1 怡达 V3.1
    r = yida.detect_confirmed(bars, code=code, s_idx=s)
    models["怡达"] = {"version": "V3.1-3日确认", "hit": bool(r),
                     "detail": _brief(r, ["signal", "confirm_T", "confirm_S", "confirm_branch", "buy"])}

    # 2 破位 V3（全 4 函数；detect 基础事件与三确认严格分开，E11）
    pbars = powei._norm(bars)
    events = powei.detect(pbars, code=code, name=name)
    latest_age = events[-1].get("age", 99) if events else None
    pending = bool(events) and latest_age is not None and latest_age <= 3
    per = {}
    for fn in ["detect_confirmed", "detect_gapdown_washout", "detect_focus2"]:
        rr = getattr(powei, fn)(pbars, **({"code": code, "name": name, "s_idx": s} if fn == "detect_confirmed"
                                           else {"code": code, "name": name, "events": events}))
        per[fn] = {"hit": bool(rr), "detail": _brief(rr, ["sig_day", "conf_T", "conf_S", "conf_branch", "age", "reason"])}
    confirmed_hit = any(x["hit"] for x in per.values())
    pending_event = None
    if pending and not confirmed_hit:
        ev = events[-1]
        op = ev.get("op") or {}
        pending_event = {
            "sig_day": ev.get("sig_day"), "support": ev.get("support"),
            "break_day": ev.get("break_day"), "age": ev.get("age"),
            "sig_chg": ev.get("sig_chg"), "vol_ratio": ev.get("vol_ratio"),
            "trigger": op.get("trigger"), "note": op.get("note"),
        }
    models["破位"] = {"version": "V3-3日确认(全4函数)", "hit": confirmed_hit, "detail": per,
                     "pending_event": pending_event}

    # 3 奥雅 V2.1
    obars = [dict(b, last=b["close"]) for b in bars]
    r = oya.detect_confirmed(code, obars, s)
    models["奥雅"] = {"version": "V2.1-3日确认含强势延续", "hit": bool(r),
                     "detail": _brief(r, ["signal", "conf_T_date", "conf_S_date", "conf_branch"])}

    # 4 莲花 V4.4 三分支（放量/缩量回踩/浅踩+次日确认；含墓碑线、跌停拦截、B日量比≥1.1）
    pctx = _BarsCtx(ctx, bars) if ctx is not None else None
    r = lotus.scan_one(pctx, code, name) if pctx is not None else None
    models["莲花"] = {"version": "V4.4三分支(含墓碑线/跌停拦截/B日量比≥1.1/浅踩确认)", "hit": bool(r),
                     "detail": _brief(r, ["B", "T", "branch", "body_tip", "vol_avg_B"])}

    # 5 峨眉 R4.2（实盘·A9/B2 404方案；2027-01-02 用户定升为实盘）
    hs, hs_date = emei_daily.hs300_ret20_at(target)
    r = emei.detect_r42(bars, code, name)
    models["峨眉"] = {"version": "R4.2（实盘·A9/B2 404方案）", "hit": bool(r),
                     "hs300_ret20": round(hs, 2) if hs is not None else None,
                     "hs300_date": hs_date,
                     "detail": _brief(r, ["tip_date", "r42_branch", "r42_branch_label",
                                          "pressure", "high", "close", "vr", "upper", "LT"])}

    # 6 星环 V4a
    r = xinghuan.detect_at(bars, code=code, name=name, target=target)
    models["星环"] = {"version": "V4a", "hit": bool(r),
                     "detail": _brief(r, ["A", "T", "vol3_min", "anchor_date", "anchor", "signal",
                                          "min_vol_ratio30", "period_high"])}

    # 7 观察模型·山石 V2.0（2027-01-02 起只看不买；未过六条实盘标准）
    try:
        r = shanshi.detect_at(bars, code=code, name=name, target=target)
    except Exception as _e:
        r = None
    models["山石"] = {"version": "V2.0-观察版（非买点）", "hit": bool(r), "role": "observe",
                     "detail": _brief(r, ["A", "B", "T", "anchor_date", "tip_date", "close", "score"])}
    return models


def _active_signals(bars, code, name, target, ctx, today_models):
    """严格回放前 ACTIVE_LOOKBACK 个交易日，找出仍在 T+1~T+win 持有窗口内的已确认信号（E11）。"""
    dates = [str(b["date"]) for b in bars]
    if target not in dates:
        return []
    ti = dates.index(target)
    out = []
    seen_models = set()
    for k in range(1, min(ACTIVE_LOOKBACK, ti) + 1):
        if len(seen_models) == len(HOLD_DAYS):
            break
        d = dates[ti - k]
        seg = [b for b in bars if b["date"] <= d]
        if len(seg) < 20:
            continue
        dm = _eval_models(seg, code, name, d, ctx)
        for m, win in HOLD_DAYS.items():
            if m in seen_models or k > win or not dm[m]["hit"]:
                continue
            if today_models.get(m, {}).get("hit"):
                seen_models.add(m)
                continue
            sell_idx = (ti - k) + win
            out.append({
                "model": m, "version": dm[m]["version"], "signal": d,
                "buy_date": dates[ti - k + 1],
                "sell_date": dates[sell_idx] if sell_idx < len(dates) else "T+%d（行情未到）" % win,
                "held": "持有%d/%d日" % (k, win),
                "detail": dm[m]["detail"],
            })
            seen_models.add(m)
    # 按信号日倒序展示
    out.sort(key=lambda x: x["signal"], reverse=True)
    return out


def check(code, name="", target=None, intraday=None, with_trend=True):
    code = str(code).zfill(6)
    ctx = ModelContext("powei")
    bars = sorted(ctx.kline(code, count=260), key=lambda b: b.get("date", ""))
    if not bars:
        return {"ok": False, "error": "无K线数据", "code": code}
    if intraday:
        o, h, l, c, v = intraday
        d = target or "2026-12-31"
        if bars[-1]["date"] == d:
            bars = bars[:-1]
        bars.append({"date": d, "open": o, "high": h, "low": l,
                     "close": c, "volume": v, "turnover": v * c})
    target = target or bars[-1]["date"]
    if target < bars[-1]["date"]:
        bars = [b for b in bars if b["date"] <= target]   # 严格回放：截断到目标日
    if not bars or bars[-1]["date"] != target:
        return {"ok": False, "error": "末日%s≠目标日%s（需补当日K线或--intraday）" % (bars[-1]["date"] if bars else "无", target),
                "code": code, "target": target}
    out = {"ok": True, "code": code, "name": name, "target": target,
           "close": bars[-1]["close"], "models": {}, "windows": WINDOWS,
           "active_signals": []}

    out["models"] = _eval_models(bars, code, name, target, ctx)
    out["active_signals"] = _active_signals(bars, code, name, target, ctx, out["models"])

    # 7 流水线题材标识（统一用 theme_attr 标识系统：题材·R·涨段/退潮段直白标签·强弱势）
    try:
        import theme_attr as _ta
        _tags = _ta.display_tag_codes([code], date=target) or {}
        _dets = _ta.detail_codes([code], date=target) or {}
        _d = _dets.get(code) or {}
        out["theme_tag"] = {
            "text": _tags.get(code, ""),
            "theme": _d.get("题材"), "corr": _d.get("相关"),
            "role": _d.get("定位"), "style": _d.get("风格"),
            "up_excess": _d.get("爆发超额"), "dn_excess": _d.get("退潮超额"),
            "label": _d.get("标签"),
        }
    except Exception as _e:
        out["theme_tag"] = {"error": str(_e)}

    # 支撑/压力线 + 显著缩量回踩确认（2027-01-02 用户定；辅助展示，不替代准入判定）
    try:
        out["level_lines"] = ll.analyze(bars, out.get("target"))
    except Exception as _e:
        out["level_lines"] = {"ok": False, "note": "支撑/压力线计算异常:%s" % str(_e)[:120]}

    out["any_hit"] = [k for k in PROD_MODELS if out["models"].get(k, {}).get("hit")]
    out["obs_hit"] = [k for k in OBS_MODELS if out["models"].get(k, {}).get("hit")]
    out["pending_events"] = [k for k, v in out["models"].items() if v.get("pending_event")]

    # 8 第七通道：行业趋势推荐（推送正文出现即算；R+1 开盘买 → R+3 收盘卖）
    if with_trend:
        try:
            _dates = [str(b["date"]) for b in bars]
            out["industry_trend"] = its.check(code, target, lookback=IT_WINDOW, trade_dates=_dates)
        except Exception as _e:
            out["industry_trend"] = {"hit": False, "error": str(_e)[:200], "note": "行业趋势核查异常"}
    else:
        out["industry_trend"] = {"hit": False, "skipped": True, "note": "本次跳过行业趋势核查"}

    out["conclusion"] = ("有信号：" + "/".join(out["any_hit"])) if out["any_hit"] else "六模型全无信号"
    if out["active_signals"]:
        out["conclusion"] += "；持有窗口内已确认：" + "/".join(
            "%s(%s确认)" % (x["model"], x["signal"][5:]) for x in out["active_signals"])
    _it = out.get("industry_trend") or {}
    if _it.get("hit"):
        out["conclusion"] += "；行业趋势推荐（%s·T+%d）" % (_it.get("signal"), _it.get("offset"))
    if out["obs_hit"]:
        out["conclusion"] += "；👁观察模型命中(非买点)：" + "/".join(out["obs_hit"])
    out["any_signal"] = bool(out["any_hit"] or out["active_signals"] or _it.get("hit"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("date", nargs="?", default=None)
    ap.add_argument("--name", default="")
    ap.add_argument("--intraday", help="O,H,L,C,volume 盘中临时K线")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-industry-trend", action="store_true", help="跳过行业趋势推荐核查（默认跑）")
    args = ap.parse_args()
    intra = None
    if args.intraday:
        p = [float(x) for x in args.intraday.split(",")]
        if len(p) != 5:
            ap.error("--intraday 需要 O,H,L,C,volume 五个逗号分隔数")
        intra = tuple(p)
    r = check(args.code, args.name, args.date, intra, with_trend=not args.no_industry_trend)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print("=" * 72)
    print("六模型（含峨眉R4.2）+观察山石+行业趋势 统一核查 | %s %s | 目标日 %s | 收 %s" % (r.get("code"), r.get("name", ""), r.get("target"), r.get("close")))
    if not r.get("ok"):
        print("❌", r.get("error"))
        return 1
    for k, v in r["models"].items():
        extra = ""
        if v.get("pending_event"):
            pe = v["pending_event"]
            extra = "  ⚠️待确认基础事件(%s %s，%s，非生产信号)" % (
                pe.get("sig_day"), pe.get("trigger") or "-", pe.get("note") or "-")
        mark = "👁观察" if v.get("role") == "observe" else "生产"
        flag = ("🟢命中" if v.get("role") != "observe" else "👁命中(非买点)") if v["hit"] else "⚪无信号"
        print("  %-4s[%s] %-24s %s  %s%s" % (k, mark, v["version"], flag,
                                           json.dumps(v["detail"], ensure_ascii=False)[:220], extra))
    if r["active_signals"]:
        print("⏳ 持有窗口内已确认信号（E11 回溯前5交易日）：")
        for x in r["active_signals"]:
            print("   %s %s｜%s确认 买点%s开盘 → %s收盘卖｜%s" % (
                x["model"], x["version"], x["signal"], x["buy_date"], x["sell_date"], x["held"]))
    tt = r.get("theme_tag") or {}
    if tt.get("text"):
        print("🏷️ 题材标识：%s ｜ 定位=%s ｜ 爆发超额=%s 退潮超额=%s" % (
            tt["text"], tt.get("role"), tt.get("up_excess"), tt.get("dn_excess")))
    _it = r.get("industry_trend") or {}
    if _it.get("skipped"):
        print("🏭 行业趋势：%s" % _it.get("note"))
    elif _it.get("hit"):
        print("🏭 行业趋势：🟢 推荐日 %s（T+%d）｜买点 %s 开盘 → 卖点 %s 收盘 ｜ %s" % (
            _it.get("signal"), _it.get("offset"), _it.get("buy_date"), _it.get("sell_date"), _it.get("note")))
        for ln in (_it.get("where") or [])[:2]:
            print("     正文：%s" % ln)
    else:
        print("🏭 行业趋势：⚪ %s%s" % (_it.get("note") or "", ("（异常:%s）" % _it.get("error")) if _it.get("error") else ""))
    print(ll.format_line(r.get("level_lines") or {"ok": False, "note": "无"}))
    print("→ 结论：%s" % r["conclusion"])
    print("口径：%s" % " / ".join("%s %s" % (k, v) for k, v in WINDOWS.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
