#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日收盘后「一条」微信推送（2026-12-16 用户要求）。
========================================================================
用户口径：每天收盘后（下午四~五点）只收 **一条** 消息，内容 = 四大模型
（怡达 / 莲花 / 破位 / 奥雅）+ 低位上影线2（low_shadow2，2026-12-18 重新上线）
+ 峨眉模型（emei，2026-12-31 新增）+ 当日行情趋势；其它时间、其它模型的推送全部停掉。

做法：
  1) 各模型自己的 push 入口统一走 common/push_guard.py 的时间窗 + 静默闸门，
     窗口外只算不发（选股 / 台账 / 回溯 / 入库完全不受影响）。
  2) 本脚本把「行情趋势 + 四模型当日结论 + 当日异常」拼成一条消息，在
     工作日 16:00–17:30（北京）发送；同一自然日只发一次（push_guard 去重）。
  3) 异常来源：prefilter 的 meta.json alerts / 降级、每日落盘自检缺口、
     failure-notify 当日失败计数 —— 全部收敛进同一条，不再单独推送。

用法：
    python3 common/daily_digest.py                 # 窗口内发送（流水线/定时用）
    python3 common/daily_digest.py --dry-run       # 只打印正文，不发送
    python3 common/daily_digest.py --force         # 忽略时间窗/去重（人工补发）
    python3 common/daily_digest.py --wait-window 600   # 未到 16:00 时最多等 10 分钟
    python3 common/daily_digest.py --date 2026-12-16   # 指定日期（回放）
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for _p in (REPO, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import push_guard                       # noqa: E402
import notify                           # noqa: E402

STATE = os.path.join(HERE, "state")
RECO = os.path.join(STATE, "recommendations")
POWEI_SUMMARY = os.path.join(REPO, "powei", "state", "summary.json")
POWEI_HOLDINGS = os.path.join(REPO, "powei", "state", "holdings.json")
OYA_SNAPSHOT = os.path.join(REPO, "stock-v3", "今日推荐.json")
INDEX_DAILY = os.path.join(STATE, "index_daily.json")
META = os.path.join(STATE, "meta.json")
FAILURE_FILE = os.path.join(REPO, "state", "failure_notify.json")
SAMPLE_SUMMARY = os.path.join(STATE, "sample_guard", "summary.json")

INDEX_LABELS = (("sh", "上证指数"), ("cyb", "创业板指"), ("kc", "科创50"))
TOP_N = 5                               # 每个模型最多展示的标的数


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _digits(code):
    return "".join(ch for ch in str(code) if ch.isdigit())[-6:]


def _pick_line(p):
    """统一成「名称(代码) 关键分」一行；字段缺失也能降级展示。"""
    name = str(p.get("name") or p.get("名称") or "").strip()
    code = _digits(p.get("code") or p.get("symbol") or p.get("代码") or "")
    score = p.get("score")
    tail = ""
    if isinstance(score, (int, float)):
        tail = " 分%.0f" % score
    return "%s(%s)%s" % (name or "-", code or "-", tail)


# ---------------------------------------------------------------- 行情趋势
def market_section(today):
    lines = ["**行情趋势**"]
    d = _load(INDEX_DAILY) or {}
    data = d.get("data") or {}
    latest = None
    for key, label in INDEX_LABELS:
        series = data.get(key) or []
        if len(series) < 2:
            lines.append("- %s：暂无数据" % label)
            continue
        last, prev = series[-1], series[-2]
        try:
            close = float(last.get("close"))
            base = float(prev.get("close"))
        except (TypeError, ValueError):
            lines.append("- %s：数据异常" % label)
            continue
        chg = (close / base - 1) * 100 if base else 0.0
        latest = max(latest or last.get("day", ""), last.get("day", ""))
        lines.append("- %s %s 收 %.2f（%+.2f%%）" % (label, last.get("day", "-"), close, chg))
    if latest and latest != today:
        lines.append("- 注意：指数最新交易日为 %s，今日（%s）行情尚未落库" % (latest, today))
    return lines, latest


# ---------------------------------------------------------------- 四模型
def _rec_model(model, today, label):
    f = os.path.join(RECO, model, "%s.json" % today)
    d = _load(f)
    if not isinstance(d, dict):
        return ["- **%s**：未落盘（当日台账缺失，可能未运行/仍在跑）" % label]
    picks = d.get("picks") or []
    # 2026-12-21 老逻辑停用：莲花汇总只展示 V4.0 双分支(放量/缩量)，
    # 兼容当日及历史台账里已落盘的洗盘坑/二次买点等老逻辑票。
    if model == "lotus":
        picks = [p for p in picks
                 if (p.get("raw") or {}).get("branch") in ("放量", "缩量")
                 and (p.get("raw") or {}).get("level") == "主策略"]
    count = len(picks)
    if not picks:
        return ["- **%s**：今日无信号（0 只）" % label]
    shown = "、".join(_pick_line(p) for p in picks[:TOP_N])
    more = "（另有 %d 只）" % (len(picks) - TOP_N) if len(picks) > TOP_N else ""
    return ["- **%s**：%d 只｜%s%s" % (label, count, shown, more)]


def _powei(today, label):
    # 2026-12-21 修复：summary.json 的 top 是近 max_age 交易日全部候选（含旧信号），
    # 不能直接当「当日信号」推送（电投能源/廊坊发展 12-16/12-17 已推过却反复出现）。
    # 当日真正推送的票 = powei/state/holdings.json 中 start_date==today 的记录
    # （由 _push_report 的 top_picks 经近N日去重后 _add_holdings 写入）。
    hd = _load(POWEI_HOLDINGS) or {}
    today_pos = [p for p in (hd.get("positions") or [])
                 if p.get("start_date") == today]
    today_codes = {str(p.get("code")) for p in today_pos}
    d = _load(POWEI_SUMMARY)
    if not isinstance(d, dict) or d.get("date") != today:
        return ["- **%s**：未落盘（summary.date=%s）"
                % (label, (d or {}).get("date") if isinstance(d, dict) else "-")]
    # 只保留当日真正推送的 code，并附 summary 的评分等信息
    top = [e for e in (d.get("top") or []) if str(e.get("code")) in today_codes]
    if not top and today_codes:
        top = [{"code": p.get("code"), "name": p.get("name")} for p in today_pos]
    if not top:
        return ["- **%s**：今日无信号（0 只）" % label]
    shown = "、".join(_pick_line(p) for p in top[:TOP_N])
    more = "（另有 %d 只）" % (len(top) - TOP_N) if len(top) > TOP_N else ""
    return ["- **%s**：%d 只｜%s%s" % (label, len(top), shown, more)]


def _oya(today, label):
    d = _load(OYA_SNAPSHOT)
    if not isinstance(d, dict) or d.get("base_date") != today:
        return ["- **%s**：未落盘（base_date=%s）"
                % (label, (d or {}).get("base_date") if isinstance(d, dict) else "-")]
    picks = d.get("PICKS") or []
    if not picks:
        return ["- **%s**：今日无主推（0 只）" % label]
    shown = "、".join(_pick_line(p) for p in picks[:TOP_N])
    more = "（另有 %d 只）" % (len(picks) - TOP_N) if len(picks) > TOP_N else ""
    return ["- **%s**：%d 只｜%s%s" % (label, len(picks), shown, more)]


def model_section(today):
    lines = ["", "**模型信号**"]
    lines += _rec_model("yida", today, "怡达")
    lines += _rec_model("lotus", today, "莲花")
    lines += _powei(today, "破位")
    lines += _oya(today, "奥雅")
    lines += _rec_model("low_shadow2", today, "低位上影线2")
    lines += _rec_model("emei", today, "峨眉")
    return lines


# ---------------------------------------------------------------- 当日异常
def alert_section(today, market_latest):
    items = []

    meta = _load(META) or {}
    if str(meta.get("date") or "")[:10] == today:
        if meta.get("degraded"):
            items.append("前置层降级运行（行情/快照数据不完整）")
        for a in meta.get("alerts") or []:
            items.append("%s：%s" % (a.get("title", "告警"),
                                    str(a.get("content", "")).replace("\n", " ")))
        gate = meta.get("model_gate") or {}
        if gate and not gate.get("ready") and gate.get("reason"):
            items.append("模型放行未通过：%s" % gate.get("reason"))

    if market_latest and market_latest != today:
        items.append("行情库未落到当日（指数最新 %s）" % market_latest)

    for label, model in (("怡达", "yida"), ("莲花", "lotus"),
                         ("低位上影线2", "low_shadow2"), ("峨眉", "emei")):
        if not os.path.exists(os.path.join(RECO, model, "%s.json" % today)):
            items.append("%s 当日台账缺失" % label)
    pw = _load(POWEI_SUMMARY) or {}
    if pw.get("date") != today:
        items.append("破位 当日状态缺失/过期")
    oy = _load(OYA_SNAPSHOT) or {}
    if oy.get("base_date") != today:
        items.append("奥雅 当日快照缺失/过期")

    fail = _load(FAILURE_FILE) or {}
    rec = fail.get(today) if isinstance(fail, dict) else None
    if isinstance(rec, dict) and rec.get("count"):
        wf = "、".join(rec.get("workflows") or []) or "未知"
        items.append("今日 Actions 失败 %d 次（%s）" % (int(rec["count"]), wf))

    # 样本失败强制回溯（common/sample_guard.py，2026-12-25）
    sg = _load(SAMPLE_SUMMARY) or {}
    if str(sg.get("date") or "")[:10] == today:
        fs = sg.get("fails") or []
        if fs:
            names = "、".join("%s(%s)" % (f.get("name") or f.get("code"), f.get("code")) for f in fs[:6])
            extra = "，本次新增 %d 只" % sg["new_fail_n"] if sg.get("new_fail_n") else ""
            items.append("样本失败 %d 只：%s（已生成强制回溯 review_%s.md%s）"
                         % (len(fs), names, today, extra))
        g = sg.get("gate") or {}
        if g.get("active"):
            items.append("【样本保护】%s，至 %s：今日新信号只观察、不新开仓"
                         % ("；".join(x.get("desc", "") for x in g.get("guards") or []), g.get("until")))

    if not items:
        return ["", "**当日状态**：正常（无异常）"]
    return ["", "**当日异常**"] + ["- %s" % x for x in items]


# ---------------------------------------------------------------- 组装 / 发送
def build(today):
    market, latest = market_section(today)
    lines = ["**收盘速递 %s（北京时间）**" % today, ""]
    lines += market
    lines += model_section(today)
    lines += alert_section(today, latest)
    lines += ["", "—— 模型信号，非投资建议；每日仅此一条推送。"]
    return "\n".join(lines), latest


def _seconds_to_window(now):
    """距离当日窗口开启还有多少秒；已开启/周末/已过 = 0。"""
    if now.weekday() >= 5:
        return 0
    start = now.replace(hour=push_guard.PUSH_WINDOW_START[0],
                        minute=push_guard.PUSH_WINDOW_START[1],
                        second=0, microsecond=0)
    return max(0, int((start - now).total_seconds()))


def main():
    ap = argparse.ArgumentParser(description="每日收盘后一条：四大模型 + 行情趋势")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD（默认北京今日）")
    ap.add_argument("--dry-run", action="store_true", help="只打印正文，不发送")
    ap.add_argument("--force", action="store_true",
                    help="忽略时间窗/静默/按天去重（人工补发用）")
    ap.add_argument("--wait-window", type=int, default=0,
                    help="未到窗口时最多等待的秒数（流水线内用，默认不等）")
    args = ap.parse_args()

    now = datetime.now(push_guard.BJT)
    today = args.date or now.strftime("%Y-%m-%d")

    # 流水线常在 15:50~16:00 收尾：允许有限等待，避免「差几分钟」漏发。
    if args.wait_window and not args.force:
        left = _seconds_to_window(now)
        if 0 < left <= args.wait_window:
            print("[digest] 距推送窗口还有 %d 秒，等待中…" % left, flush=True)
            time.sleep(left)
            now = datetime.now(push_guard.BJT)

    ok, reason = push_guard.allow("digest", force=args.force)
    if not ok:
        print("[digest] 本次不推送：%s" % push_guard.REASON_TEXT.get(reason, reason),
              flush=True)
        return 0

    # 非交易日（仅流水线内 meta.json 可用时判断）：无收盘数据，不打扰。
    meta = _load(META) or {}
    if (not args.force and str(meta.get("date") or "")[:10] == today
            and meta.get("trading_day") is False):
        print("[digest] 今日非交易日（meta.trading_day=false），不推送", flush=True)
        return 0

    body, _latest = build(today)
    title = "收盘速递 %s｜四大模型+低位上影线2+峨眉 + 行情趋势" % today
    print("---- %s ----" % title, flush=True)
    print(body, flush=True)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("### %s\n\n%s\n" % (title, body))
        except OSError:
            pass

    if args.dry_run:
        print("[digest] dry-run：跳过实际推送", flush=True)
        return 0

    sent, detail = notify.send_alert(title, body, bypass_gate=True)
    print("SEND_OK=%d DETAIL=%s" % (1 if sent else 0, detail), flush=True)
    if sent:
        push_guard.mark_pushed("digest", note=title)
    return 0


if __name__ == "__main__":
    sys.exit(main())
