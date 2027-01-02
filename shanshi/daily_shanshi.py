#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""山石模型 V2.1（观察版）· 每日选股与微信推送（今日 + 前五个交易日）

统一接入 common/kit.py：
  · 样本池：common/state/universe.json（已剔除 ST/立信/监管/次新），仅保留双创板（30xxxx/688xxx）
  · K线：ctx.kline 共享行情库（严格离线，取数只在 ensure_market_fresh / prefilter）
  · 台账：ctx.record() 落入 common/state/recommendations/shasnhi/
  · 推送：与怡达一致 —— common/notify.py（PushPlus 主通道 + Server酱兜底），
          走 common/push_guard.py 的 16:00–17:30 时间窗

推送内容：
  一、今日命中（提示日 T = 最新交易日）
  二、前五个交易日样本（最近 5 个交易日，不含今日，附跟踪表现）

运行：
  python3 shanshi/daily_shanshi.py                    # 正式：扫描+台账+推送
  python3 shanshi/daily_shanshi.py --no-push          # 调试：只扫描+台账
  python3 shanshi/daily_shanshi.py --date 2026-12-31 --no-push  # 指定日期回放调试
"""
import argparse
import datetime
import glob
import json
import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "common"))
sys.path.insert(0, os.path.dirname(__file__))

import kit                         # noqa: E402
import notify as common_notify     # noqa: E402
import shanshi_obs_model as sm     # noqa: E402
FEE_PCT = 0.16


def is_double_innovation(code):
    """双创板：创业板(30xxxx) + 科创板(688xxx)。"""
    c = str(code).zfill(6)
    return c.startswith(("30", "688"))


def load_cfg():
    path = os.path.join(os.path.dirname(__file__), "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def recent_trade_dates(target, n=6):
    """返回 <= target 的最近 n 个交易日（含 target）。"""
    root = os.path.join(REPO_ROOT, "common", "state", "market_daily")
    dates = []
    ty = int(str(target)[:4])
    for y in (str(ty - 1), str(ty)):
        for f in sorted(glob.glob(os.path.join(root, y, "*.csv.gz"))):
            d = os.path.basename(f)[:10]
            if d <= target:
                dates.append(d)
    dates = sorted(set(dates))
    if not dates:
        return [target]
    if target not in dates and target > dates[-1]:
        dates.append(target)
    return dates[-n:]


def _track(sig, bars, target):
    """按 T+1 开盘买、目标日收盘卖出口径计算跟踪表现（扣费 0.16%）。"""
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: str(b.get("date", "")))
    dates = [str(b["date"]) for b in bars]
    T = sig["tip_date"]
    if T not in dates:
        return None
    ti = dates.index(T)
    last = None
    for k, d in enumerate(dates):
        if d <= target:
            last = k
        else:
            break
    if last is None or last <= ti:
        return {"days": 0, "ret": None, "last_date": dates[last] if last is not None else ""}
    buy = float(bars[ti + 1].get("open") or 0)
    close = float(bars[last].get("close") or 0)
    if buy <= 0 or close <= 0:
        return None
    ret = (close / buy - 1.0) * 100.0 - FEE_PCT
    return {"days": int(last - ti), "ret": round(ret, 2), "last_date": dates[last]}


def _fmt_pick(p, with_track=False):
    tag = ""
    if with_track and p.get("track"):
        tr = p["track"]
        if tr.get("ret") is None:
            tag = " ｜ 跟踪：待T+1"
        else:
            tag = " ｜ 跟踪：T+1开盘买→%s收盘 %+.2f%%（%d日，扣费）" % (
                tr["last_date"][5:], tr["ret"], tr["days"])
    return ("`%s` %s ｜ A%s→T%s(%d日) ｜ 压力%.2f 回调%.2f%% 止跌%d日 ｜ "
            "T涨%+.2f%% 量比%.2f/较前日%.2f ｜ 近MA10 %.2f%%/破%d日%s" % (
                p["code"], p.get("name", ""), p["anchor_date"][5:], p["tip_date"][5:],
                p["gap"], p["resistance"], p["pullback_depth"], p["after_days"],
                p["tip_pct"], p["tip_vr"], p["tip_vprev"],
                p["near_close"], p["below_days"], tag))


def build_push(target, today_picks, prev_picks, universe_n, prev_dates, cfg):
    mmdd = target[5:]
    lines = []
    lines.append("📌【山石模型 %s · %s】今日 + 前五个交易日观察样本" % (sm.VERSION, target))
    lines.append("双创板样本池 %d 只｜今日命中 **%d** 只｜前五日（%s~%s）**%d** 只" % (
        universe_n, len(today_picks), prev_dates[0][5:] if prev_dates else "-",
        prev_dates[-1][5:] if prev_dates else "-", len(prev_picks)))
    lines.append("")
    lines.append("【一、今日命中 %s · %d只】" % (mmdd, len(today_picks)))
    if today_picks:
        for p in today_picks:
            lines.append(_fmt_pick(p))
    else:
        lines.append("今日无新命中。")
    lines.append("")
    lines.append("【二、前五个交易日样本 · %d只】" % len(prev_picks))
    if prev_picks:
        for p in sorted(prev_picks, key=lambda x: (x["tip_date"], x["code"]), reverse=True):
            lines.append(_fmt_pick(p, with_track=True))
    else:
        lines.append("前五个交易日无样本。")
    lines.append("")
    lines.append("口径：A放量(量比≥1.5/涨≥5%) → A或A+1触及0.97×前30日压力线 → "
                 "缩量稳定 → 8~12日后放量突破（T）→ 贴10日线且跌破3日内收复。")
    lines.append("跟踪：T+1开盘买、T+3收盘卖（扣费0.16%）；"
                 "2025-2026全市场观察回测1469条：胜率44.79%/净期望+0.166%/t0.77/"
                 "6仓回撤-28.5%，未通过六条实盘标准（V2.0同口径1236条/-0.258%）。")
    lines.append("⚠️ 本模型为观察版，仅供观察，不构成投资建议。")
    lines.append("📏 支撑/压力线统一口径：common/level_lines.py（R=起涨前60日非冲高回落最高价，S=有效突破前10日双触及回踩平台；型A缩量回踩/型B洗盘后收复确认压力转支撑）；个股诊断一律以此为准。")
    title = "山石模型 %s 今日%d只·前五日%d只" % (mmdd, len(today_picks), len(prev_picks))
    return title, "\n".join(lines)



def write_observe_group(target, today_picks, prev_picks, universe_n):
    """落盘山石观察数据（供 daily_digest「观察组」/同花顺观察组使用）。
    来自前置层共同样本池（ctx.universe，已 ST/立信/监管/次新剔除）→ 双创后筛选。"""
    try:
        def _s(p):
            return {"code": str(p.get("code")), "name": p.get("name", ""),
                    "tip_date": p.get("tip_date", "")}
        data = {
            "date": str(target), "model": "shanshi",
            "universe_n": int(universe_n or 0),
            "today": [_s(p) for p in (today_picks or [])],
            "prev5": [_s(p) for p in (prev_picks or [])],
            "counts": {"today": len(today_picks or []), "prev5": len(prev_picks or [])},
            "written_at": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        outdir = os.path.join(REPO_ROOT, "common", "state", "observe_group")
        os.makedirs(outdir, exist_ok=True)
        with open(os.path.join(outdir, "shanshi_%s.json" % target), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except Exception as e:
        print("[shanshi] 观察组落盘失败(不影响主流程): %s" % e, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true", help="只选股落台账，不推送")
    ap.add_argument("--date", default="", help="调试用：指定行情日 YYYY-MM-DD")
    ap.add_argument("--no-record", action="store_true", help="回放用：跳过推荐台账落盘")
    args = ap.parse_args()

    cfg = load_cfg()
    ctx = kit.ModelContext(sm.MODEL_KEY)
    today = datetime.datetime.now(kit.cm.BJT).strftime("%Y-%m-%d")
    target = args.date.strip()
    if not target:
        try:
            target = str(kit.cm.latest_quote_date_fast() or ctx.today)
        except Exception:
            target = ctx.today

    if not args.date and target != today:
        print("[shanshi] 行情库最新日 %s ≠ 今日 %s（非交易日或数据未更新），跳过推送"
              % (target, today), flush=True)
        return

    recent_dates = recent_trade_dates(target, 6)
    prev_dates = [d for d in recent_dates if d < target][-5:]
    print("[shanshi] 山石模型 %s 每日扫描启动，日期=%s，窗口=%s" % (
        sm.VERSION, target, ",".join(recent_dates)), flush=True)

    all_universe = ctx.universe()
    double_n = sum(1 for x in all_universe if is_double_innovation(x.get("code", "")))
    print("[shanshi] 共同样本池 %d 只（双创板 %d 只），先全市场扫描、后筛选双创板" % (
        len(all_universe), double_n), flush=True)

    today_all, prev_all = [], []
    for x in all_universe:
        code = str(x.get("code", "")).zfill(6)
        name = x.get("name", "")
        if not code or code == "000000":
            continue
        try:
            bars = ctx.kline(code, count=sm.KLINE_COUNT)
            if not bars:
                continue
            sigs = sm.scan_recent(bars, code, name, recent_dates)
            for s in sigs:
                if s["tip_date"] == target:
                    s["board"] = x.get("board", "")
                    today_all.append(s)
                elif s["tip_date"] in prev_dates:
                    s["board"] = x.get("board", "")
                    s["track"] = _track(s, bars, target)
                    prev_all.append(s)
        except Exception as e:
            print("[shanshi] %s 扫描异常: %s" % (code, e), flush=True)

    # 流水线要求：先全市场扫描，再按双创板（创业板30xxxx + 科创板688xxx）后筛选
    today_picks = [p for p in today_all if is_double_innovation(p["code"])]
    prev_picks = [p for p in prev_all if is_double_innovation(p["code"])]
    print("[shanshi] 全市场命中 今日%d/前五%d → 双创板后筛选 今日%d/前五%d" % (
        len(today_all), len(prev_all), len(today_picks), len(prev_picks)), flush=True)
    today_picks.sort(key=lambda p: (-float(p.get("tip_vr") or 0), p.get("code", "")))
    prev_picks.sort(key=lambda p: (p["tip_date"], p["code"]), reverse=True)
    print("[shanshi] 今日命中 %d 只，前五日样本 %d 只" % (len(today_picks), len(prev_picks)), flush=True)
    for p in today_picks:
        print("[shanshi] 今日 %s %s A=%s T=%s 间隔%d 压力%.2f 回调%.2f%% T涨%+.2f%% 量比%.2f" % (
            p["code"], p["name"], p["anchor_date"], p["tip_date"], p["gap"],
            p["resistance"], p["pullback_depth"], p["tip_pct"], p["tip_vr"]), flush=True)
    for p in prev_picks:
        tr = p.get("track") or {}
        print("[shanshi] 前五 %s %s A=%s T=%s 跟踪=%s" % (
            p["code"], p["name"], p["anchor_date"], p["tip_date"],
            ("%+.2f%%(%d日)" % (tr["ret"], tr["days"])) if tr.get("ret") is not None else "待T+1"),
            flush=True)

    # 台账只登记今日新信号，避免前五日样本重复入账；15:00后且行情日=今日才写
    write_observe_group(target, today_picks, prev_picks, double_n)
    if not args.no_record:
        ctx.record(today_picks, date=target, extra={"model_version": sm.VERSION,
                                                    "mode": "observation"})

    title, content = build_push(target, today_picks, prev_picks, double_n, prev_dates, cfg)
    print("[shanshi] ===PUSH_TITLE=== %s" % title, flush=True)
    print("[shanshi] ===PUSH_BODY_START===\n%s\n===PUSH_BODY_END===" % content, flush=True)
    if args.no_push:
        print("[shanshi] --no-push，跳过推送。", flush=True)
        return
    ok, detail = common_notify.send_alert(title, content)
    print("[shanshi] 推送：%s %s" % ("成功" if ok else "失败", detail), flush=True)
    print("[shanshi] 完成", flush=True)


if __name__ == "__main__":
    main()
