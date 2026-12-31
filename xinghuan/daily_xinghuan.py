#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""星环模型 · 每日选股（V4a 双黄金·结构版，版本读取 xinghuan_model.VERSION）

统一接入 common/kit.py：
  · 样本池：common/state/universe.json（已剔除 ST/立信/监管/次新）
  · K线：ctx.kline 共享行情库（严格离线，取数只在 ensure_market_fresh / prefilter）
  · 台账：ctx.record() 落 common/state/recommendations/xinghuan/
  · 推送：与怡达模型同一通道 —— common/notify.py（PushPlus 主通道 + Server酱兜底），
          走 common/push_guard.py 的 16:00–17:30 时间窗 + xinghuan 当日去重

运行：
  python3 xinghuan/daily_xinghuan.py              # 正式：扫描+台账+推送
  python3 xinghuan/daily_xinghuan.py --no-push    # 调试：只扫描+台账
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

import kit                       # noqa: E402
import notify as common_notify   # noqa: E402
import push_guard as pg          # noqa: E402
import xinghuan_model as xh      # noqa: E402

HOLD_DAYS = 3   # T+1 开盘买，T+3 收盘卖


def load_cfg():
    path = os.path.join(os.path.dirname(__file__), "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _today_bjt():
    return datetime.datetime.now(kit.cm.BJT).strftime("%Y-%m-%d")


def _load_reco_signals(ctx):
    """读取本模型历史台账，返回 {(code, signal): item}（不含行情）。"""
    out = {}
    for f in sorted(glob.glob(os.path.join(ctx.reco_dir, "*.json"))):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        for pk in d.get("picks", []) or []:
            raw = dict(pk.get("raw") or {})
            code = str(pk.get("code") or raw.get("code") or "").zfill(6)
            sig = raw.get("signal") or ""
            if not code or code == "000000" or not sig:
                continue
            raw.setdefault("code", code)
            raw.setdefault("name", pk.get("name", ""))
            out[(code, sig)] = raw
    return out


def _track(sig, bars, target):
    """按 T+1 开盘买入、T+3 收盘卖出口径跟踪单条历史信号。

    返回 dict(held, buy, ret, ...) 或 None（尚未到买入日/已过观察期/数据缺失）。
    """
    dates = [str(b["date"]) for b in bars]
    if sig not in dates:
        return None
    s = dates.index(sig)
    last = None
    for k, dt in enumerate(dates):
        if dt <= target:
            last = k
        else:
            break
    if last is None or last < s + 1:
        return None
    held = last - s            # 1 = T+1（买入日）
    if held < 1 or held > HOLD_DAYS:
        return None
    buy_open = float(bars[s + 1].get("open") or 0)
    if buy_open <= 0:
        return None
    cur_close = float(bars[last].get("close") or 0)
    if cur_close <= 0:
        return None
    ret = (cur_close / buy_open - 1.0) * 100.0
    return dict(held=int(held), buy=round(buy_open, 2),
                ret=round(ret, 2), last_date=dates[last], done=bool(held >= HOLD_DAYS))


def build_push(target, picks, seg2, universe_n, stale, cfg):
    mmdd = target[5:]
    ev = (cfg.get("evaluation") or {})
    lines = []
    lines.append("**星环模型 %s · %s提示** ｜ 样本%d ｜ 上影锚点A → T=A+2 放量确认" % (
        xh.VERSION, mmdd, universe_n))
    lines.append("")
    if stale:
        lines.append("> 🚨 **行情数据断供警告**：行情库最新日 **%s** 未更新到今日（工作日），今日不推送新信号。" % target)
        lines.append("")
    lines.append("【当天提示 %s · %d只】" % (mmdd, len(picks)))
    if not picks:
        lines.append("当日无新提示")
    for p in sorted(picks, key=lambda z: (-float(z.get("score") or 0), z.get("code", ""))):
        lines.append("`%s` %s ｜ 锚点%s 上影%.2f%% 量比%.2f ｜ 大涨%s(+%.1f%%) 试盘%s ｜ 确认量比%.2f" % (
            p["code"], p.get("name", ""), str(p.get("anchor", ""))[5:],
            p.get("upper_pct", 0.0), p.get("vol_ratio", 0.0),
            str(p.get("big_day", ""))[5:], p.get("big_pct", 0.0),
            str(p.get("trial_day", ""))[5:], p.get("min_vol_ratio30", 0.0)))
    lines.append("")
    lines.append("【历史跟踪 · 持有中 %d只（T+1开盘买→T+3收盘卖）】" % len(seg2))
    if not seg2:
        lines.append("无")
    for x in sorted(seg2, key=lambda z: (z.get("signal", ""), z.get("code", "")), reverse=True):
        tag = "今日T+3收盘卖" if x.get("done") else "观察%d/%d日" % (x.get("held", 0), HOLD_DAYS)
        lines.append("`%s` %s ｜ %s提示 买%.2f %s %+.2f%%" % (
            x["code"], x.get("name", ""), str(x.get("signal", ""))[5:],
            x.get("buy", 0.0), tag, x.get("ret", 0.0)))
    lines.append("")
    foot = ("📌【星环模型 %s】锚点A=长上影(阳阴均可) → T=A+2 放量确认提示 ｜ T+1开盘买 → T+3收盘卖 ｜ "
            "扣费0.16%% ｜ 全市场%s条胜率%s%%/净期望%+.2f%%/t=%s/正期望月%s/6仓回撤%s%%（评分卡%s）"
            % (xh.VERSION, ev.get("samples", "-"), ev.get("win", 0), ev.get("exp_net", 0),
               ev.get("t_stat", 0), ev.get("positive_months", ""),
               ev.get("max_drawdown_6slot", 0), ev.get("scorecard", "-")))
    lines.append(foot)
    lines.append("⚠️非投资建议")
    title = "星环模型 %s %s · 新提示%d 跟踪中%d" % (xh.VERSION, mmdd, len(picks), len(seg2))
    return title, "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true", help="只选股落台账，不推送")
    args = ap.parse_args()

    cfg = load_cfg()
    ctx = kit.ModelContext(xh.MODEL_KEY)
    today = _today_bjt()
    target = today
    try:
        qd = kit.cm.latest_quote_date_fast()
        if qd:
            target = str(qd)
    except Exception:
        pass
    stale = (target != today)

    universe = ctx.universe()
    print("[xinghuan] 星环模型 %s 每日扫描启动，日期=%s，样本池 %d 只%s" % (
        xh.VERSION, target, len(universe), "（行情未更新，stale）" if stale else ""), flush=True)

    picks = []
    for x in universe:
        code = str(x.get("code", "")).zfill(6)
        name = x.get("name", "")
        if not code or code == "000000":
            continue
        try:
            sig = xh.scan_one(ctx, code, name, target=target)
            if sig:
                sig["board"] = x.get("board", "")
                picks.append(sig)
        except Exception as e:
            print("[xinghuan] %s 扫描异常: %s" % (code, e), flush=True)

    picks.sort(key=lambda p: (-float(p.get("score") or 0), p.get("code", "")))
    print("[xinghuan] 命中 %d 只" % len(picks), flush=True)
    for p in picks:
        print("[xinghuan] %s %s 锚点=%s 提示=%s 上影%.2f%% 量比%.2f 确认量比%.2f" % (
            p["code"], p["name"], p["anchor"], p["signal"], p["upper_pct"],
            p["vol_ratio"], p["min_vol_ratio30"]), flush=True)

    if stale:
        print("[xinghuan] 行情库最新日 %s ≠ 今日 %s（非交易日或数据未更新），跳过台账登记与推送"
              % (target, today), flush=True)
        return

    # 台账（自动进入统一回溯；仅交易日15:00后经 gate 允许）
    ctx.record(picks, date=target, extra={"model_version": xh.VERSION})
    try:
        ctx.review(save=True)
    except Exception as e:
        print("[xinghuan] 回溯结算跳过：%s" % e, flush=True)

    # 历史跟踪段（来自本模型真实推送过的台账）
    history = _load_reco_signals(ctx)
    seg2 = []
    for (code, sig_date), sig in history.items():
        if sig_date >= target:
            continue
        bars = ctx.kline(code, count=xh.KLINE_COUNT)
        if not bars:
            continue
        st = _track(sig_date, bars, target)
        if not st:
            continue
        item = dict(sig)
        item.update(st)
        seg2.append(item)

    if args.no_push:
        print("[xinghuan] --no-push，跳过推送", flush=True)
        return

    allowed, reason = pg.allow(xh.MODEL_KEY)
    if not allowed:
        print("[xinghuan] 推送已拦截：%s（%s）" % (pg.REASON_TEXT.get(reason, reason), reason), flush=True)
        return
    title, body = build_push(target, picks, seg2, len(universe), stale, cfg)
    print("[xinghuan] ===PUSH_BODY_START===\n%s\n%s\n===PUSH_BODY_END===" % (title, body), flush=True)
    ok, detail = common_notify.send_alert(title, body)
    print("[xinghuan] 推送结果: %s (%s)" % (ok, detail), flush=True)
    if ok:
        pg.mark_pushed(xh.MODEL_KEY, note=title)


if __name__ == "__main__":
    main()
