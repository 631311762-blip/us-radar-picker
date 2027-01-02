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
import ths_import                       # noqa: E402 同花顺批量添加分组代码块（2027-01-02）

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

# 推送分两包（2026-12-31 用户定）：组1 微信(pushplus)、组2 方糖(Server酱)
GROUPS = {
    "wx": dict(label="微信", channel="digest_wx",
               models=[("yida", "怡达"), ("lotus", "莲花"),
                       ("powei", "破位"), ("xinghuan", "星环")]),
    "ft": dict(label="方糖", channel="digest_ft",
               models=[("oya", "奥雅"), ("emei", "峨眉")]),
}


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _digits(code):
    return "".join(ch for ch in str(code) if ch.isdigit())[-6:]


def _pick_line(p, date=None):
    """统一成「名称(代码) 关键分 强弱标识」一行；字段缺失也能降级展示。"""
    name = str(p.get("name") or p.get("名称") or "").strip()
    code = _digits(p.get("code") or p.get("symbol") or p.get("代码") or "")
    score = p.get("score")
    tail = ""
    if isinstance(score, (int, float)):
        tail = " 分%.0f" % score
    tag = ""
    try:
        import strength_tag as _st
        tag = _st.four_tier(code, date)
    except Exception:
        tag = ""
    return "%s(%s)%s%s" % (name or "-", code or "-", tail, (" " + tag) if tag else "")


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
    shown = "、".join(_pick_line(p, today) for p in picks[:TOP_N])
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
    shown = "、".join(_pick_line(p, today) for p in top[:TOP_N])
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
    shown = "、".join(_pick_line(p, today) for p in picks[:TOP_N])
    more = "（另有 %d 只）" % (len(picks) - TOP_N) if len(picks) > TOP_N else ""
    return ["- **%s**：%d 只｜%s%s" % (label, len(picks), shown, more)]


def model_section(today, group="wx"):
    """按组渲染模型信号段（2026-12-31 用户定：打包成两条推送）。"""
    lines = ["", "**模型信号**"]
    for m, label in GROUPS[group]["models"]:
        if m == "powei":
            lines += _powei(today, label)
        elif m in ("oya", "zhushanglang"):
            lines += _oya(today, label)
        else:
            lines += _rec_model(m, today, label)
    return lines


def focus_section(today, group="wx"):
    """重点样本段：破位重点1/2、怡达建模原型、台账标记，当日命中才显示。"""
    try:
        import push_history as _ph
        labels = {m: lb for m, lb in GROUPS[group]["models"]}
        rows = _ph.focus_rows(today, labels)
    except Exception:
        rows = []
    if not rows:
        return []
    return ["", "**⭐ 重点样本**"] + ["- " + x for x in rows]


def history_section(today, group="wx"):
    """历史推送跟踪：T+1开盘买，按各模型各自的跟踪期结算。"""
    try:
        import push_history as _ph
    except Exception:
        return []
    dates = []
    for f in sorted(os.listdir(os.path.join(RECO, "yida"))) if os.path.isdir(os.path.join(RECO, "yida")) else []:
        if f.endswith(".json"):
            dates.append(f[:10])
    dates = [d for d in dates if d <= today][-6:]
    names = {}
    out = []
    for m, label in GROUPS[group]["models"]:
        picks_by_date = []
        for d in dates:
            ps = _picks_of(m, d)
            if ps:
                picks_by_date.append((d, ps))
        rows = _ph.track_rows(m, picks_by_date, today, names, limit=3)
        if rows:
            out.append("- **%s**(跟踪%d日)：%s" % (label, _ph.TRACK.get(m, 3), " ｜ ".join(rows[:3])))
    if not out:
        return []
    return ["", "**📌 历史推送跟踪（T+1开盘买，按各模型跟踪期）**"] + out


def _picks_of(model, date):
    """取某模型某日推送标的（供历史跟踪/汇总行）。

    返回 None = 台账缺失（未运行/未落盘）；[] = 已落盘但无信号。
    """
    if model == "powei":
        hd = _load(POWEI_HOLDINGS)
        if not isinstance(hd, dict):
            return None
        return [dict(code=str(p.get("code")), name=p.get("name"))
                for p in (hd.get("positions") or []) if p.get("start_date") == date]
    if model in ("oya", "zhushanglang"):
        d = _load(OYA_SNAPSHOT)
        if not isinstance(d, dict) or d.get("base_date") != date:
            return None
        return [dict(code=str(p.get("code")), name=p.get("name")) for p in (d.get("PICKS") or [])]
    f = os.path.join(RECO, model, "%s.json" % date)
    if not os.path.exists(f):
        return None
    d = _load(f)
    if not isinstance(d, dict):
        return None
    ps = d.get("picks") or []
    if model == "lotus":
        ps = [p for p in ps if (p.get("raw") or {}).get("branch") in ("放量", "缩量")
              and (p.get("raw") or {}).get("level") == "主策略"]
    return [dict(code=str(p.get("code")), name=p.get("name")) for p in ps]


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


# ---------------------------------------------------------------- 同花顺分组 / 观察组
SIX_MODELS = [("yida", "怡达"), ("lotus", "莲花"), ("powei", "破位"),
              ("xinghuan", "星环"), ("oya", "奥雅"), ("emei", "峨眉")]
OBS_DIR = os.path.join(STATE, "observe_group")


def _obs_file(model, today):
    d = _load(os.path.join(OBS_DIR, "%s_%s.json" % (model, today)))
    return d if isinstance(d, dict) else None


def _universe_allowed():
    """前置层共同样本池（当前 runner 有产出且非空时返回 code 集合，用于复核过滤；否则 None）。
    universe.json 在前置层 prefilter 产出，已剔除 ST/退市/次新/立信/监管/解禁等。"""
    try:
        d = _load(os.path.join(STATE, "universe.json")) or []
        codes = set()
        for x in d:
            if isinstance(x, dict):
                dig = "".join(ch for ch in str(x.get("code") or "") if ch.isdigit())[-6:]
                if len(dig) == 6:
                    codes.add(dig)
        return codes or None
    except Exception:
        return None


OBS_POOL_MAX_DAYS = 5    # 存续池进观察组的最长存续交易日（2027-01-02 用户定：只取≤5日；破位LT已被模型剔除）


def _obs_codes(today):
    """观察组代码 = 当日新增（峨眉 R4.1 全部 + 山石今日）+ 峨眉存续池≤5日（S/L1/L2）。
    2027-01-02 用户定（二次收紧）：存续只看 5 日（pool_days ≤ 5）；且**收盘跌破 LT
    即破位、模型 classify_observe_pool 已返回 None 直接移出**（L3），破位票不再给。
    山石只取今日（前五日仅推送明细展示、不进观察组代码）。"""
    em = _obs_file("emei", today) or {}
    sh = _obs_file("shanshi", today) or {}
    em_codes = []
    for g in em.get("r41") or []:
        em_codes += ths_import.codes_of([g])
    for tier in ("S", "L1", "L2", "L0"):
        for g in (em.get("pool") or {}).get(tier) or []:
            try:
                days = int(g.get("pool_days") or 0)
            except (TypeError, ValueError):
                days = 0
            if days <= OBS_POOL_MAX_DAYS:
                em_codes += ths_import.codes_of([g])
    sh_codes = []
    for g in sh.get("today") or []:
        sh_codes += ths_import.codes_of([g])
    return ths_import.merge_codes(em_codes, sh_codes)


def ths_groups(today):
    """同花顺两组代码：推荐组（六实盘模型合并）、观察组（峨眉观察+山石观察）。
    所有代码再过一遍前置层样本池（universe.json 可用时），确保满足前置层要求。"""
    allowed = _universe_allowed()
    rec = []
    for m, _lb in SIX_MODELS:
        rec += ths_import.codes_of(_picks_of(m, today))
    rec = ths_import.merge_codes(rec)
    obs = ths_import.merge_codes(_obs_codes(today))
    if allowed is not None:
        rec = [c for c in rec if c in allowed]
        obs = [c for c in obs if c in allowed]
    recset = set(rec)
    obs = [c for c in obs if c not in recset]     # 已在推荐组的，不重复进观察组
    return [(ths_import.GROUP_RECO, rec), (ths_import.GROUP_OBS, obs)]


def ths_section(today, group=None):
    """同花顺「批量添加」代码块（推荐组 + 观察组）。"""
    try:
        return ths_import.render_groups(ths_groups(today))
    except Exception:
        return []


def observe_section(today):
    """观察组明细段：峨眉观察池（R4.1+动态分层）+ 山石观察（今日+前五日）。"""
    em = _obs_file("emei", today)
    sh = _obs_file("shanshi", today)
    if not em and not sh:
        return []

    allowed = _universe_allowed()

    def _filt(arr):
        out = []
        for g in (arr or []):
            cs = ths_import.codes_of([g])
            if allowed is None or (cs and cs[0] in allowed) or not cs:
                out.append(g)
        return out

    def _fmt(arr, limit=6):
        arr = _filt(arr)
        parts = []
        for g in arr[:limit]:
            cs = ths_import.codes_of([g])
            parts.append("%s %s" % (cs[0] if cs else "?", g.get("name") or ""))
        s = "、".join(parts)
        more = " 等%d只" % len(arr) if len(arr) > limit else ""
        return s + more

    out = ["", "**👁 观察组（仅观察，非买入）**"]
    if em:
        c = em.get("counts") or {}
        pool = em.get("pool") or {}
        r41 = em.get("r41") or []
        n_r41 = int(c.get("r41") or len(r41))
        n_branch = len([g for g in r41 if g.get("branch")])

        def _recent(arr):
            o = []
            for g in arr or []:
                try:
                    days = int(g.get("pool_days") or 0)
                except (TypeError, ValueError):
                    days = 0
                if days <= OBS_POOL_MAX_DAYS:
                    o.append(g)
            return o

        ps, pl1, pl2, pl0 = (_recent(pool.get("S")), _recent(pool.get("L1")),
                             _recent(pool.get("L2")), _recent(pool.get("L0")))
        out.append("- **峨眉观察**：R4.1 %d只（未入主榜分支 %d只）｜存续≤%d日：S %d / L1 %d / L2 %d / L0待确认 %d（收盘破LT已移出，>%d日不再给）" % (
            n_r41, max(0, n_r41 - n_branch), OBS_POOL_MAX_DAYS,
            len(ps), len(pl1), len(pl2), len(pl0), OBS_POOL_MAX_DAYS))
        for label, arr in (("S蓄势升级", ps), ("L1强势承接", pl1), ("L0待确认", pl0)):
            if arr:
                out.append("  · %s：%s" % (label, _fmt(arr)))
    else:
        out.append("- **峨眉观察**：今日未落盘")
    if sh:
        tday = _filt(sh.get("today") or [])
        out.append("- **山石观察**：今日 %d只%s" % (
            len(tday), ("（%s）" % _fmt(tday)) if tday else ""))
    else:
        out.append("- **山石观察**：今日未落盘")
    return out


def export_ths_files(today):
    """落盘当日分组代码（common/state/ths_import/），失败不影响推送。"""
    try:
        ths_import.write_files(today, ths_groups(today))
    except Exception:
        pass


# ---------------------------------------------------------------- 组装 / 发送
def build(today, group="wx"):
    g = GROUPS[group]
    market, latest = market_section(today)
    head = "【%s·收盘信号】%s" % ("+".join(lb for _, lb in g["models"]), today)
    counts = []
    for m, lb in g["models"]:
        ps = _picks_of(m, today)
        counts.append("%s %s" % (lb, "未落盘" if ps is None else "%d只" % len(ps)))
    lines = [head, "　".join(counts), ""]
    if group == "wx":
        lines += market          # 行情趋势只放微信组，方糖组保持精简
    lines += model_section(today, group)
    lines += focus_section(today, group)
    lines += history_section(today, group)
    lines += observe_section(today)
    lines += ths_section(today, group)
    if group == "wx":
        lines += alert_section(today, latest)
    lines += ["", "—— 模型信号，非投资建议；同组每日仅一条。"]
    body = "\n".join(lines).replace("**", "")     # 纯文本输出（pushplus 用 txt 模板，不渲染 markdown）
    return body, latest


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
    ap.add_argument("--only", choices=["wx", "ft", "both"], default="both",
                    help="只推某一组：wx=微信组，ft=方糖组，both=两组（默认）")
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

    # 闸门按组独立判断（2026-12-31）：两组各有去重 tag，互不影响
    # 时间窗/静默仍统一，在下方各发送前分别 allow。

    # 非交易日（仅流水线内 meta.json 可用时判断）：无收盘数据，不打扰。
    meta = _load(META) or {}
    if (not args.force and str(meta.get("date") or "")[:10] == today
            and meta.get("trading_day") is False):
        print("[digest] 今日非交易日（meta.trading_day=false），不推送", flush=True)
        return 0

    want_wx = args.only in ("wx", "both")
    want_ft = args.only in ("ft", "both")
    body = body_ft = ""
    title = title_ft = ""

    if want_wx:
        body, _latest = build(today, "wx")
        title = "【怡达+莲花+破位+星环·收盘信号】%s" % today
        print("---- %s ----" % title, flush=True)
        print(body, flush=True)

    if want_ft:
        body_ft, _ = build(today, "ft")
        title_ft = "【奥雅+峨眉·收盘信号】%s" % today
        print("\n---- %s ----" % title_ft, flush=True)
        print(body_ft, flush=True)

    export_ths_files(today)      # 落盘当日同花顺分组代码（PC/文件导入用）

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("### %s\n\n%s\n\n### %s\n\n%s\n" % (title, body, title_ft, body_ft))
        except OSError:
            pass

    if args.dry_run:
        print("[digest] dry-run：跳过实际推送", flush=True)
        return 0

    # 组1 微信（pushplus 优先）：走统一告警通道
    if not want_wx:
        print("SEND_WX=跳过(--only=%s)" % args.only, flush=True)
    else:
        ok_wx, r_wx = push_guard.allow("digest_wx", force=args.force)
        if ok_wx:
            sent1, detail1 = notify.send_alert(title, body, bypass_gate=True)
            print("SEND_WX=%d DETAIL=%s" % (1 if sent1 else 0, detail1), flush=True)
            if sent1:
                push_guard.mark_pushed("digest_wx", note=title)
        else:
            print("SEND_WX=0 拦截(%s)" % push_guard.REASON_TEXT.get(r_wx, r_wx), flush=True)

    # 组2 方糖（Server酱，独立去重 tag）
    if not want_ft:
        print("SEND_FT=跳过(--only=%s)" % args.only, flush=True)
    else:
        ok_ft, r_ft = push_guard.allow("digest_ft", force=args.force)
        if ok_ft:
            try:
                sent2, detail2 = notify.serverchan(title_ft, body_ft, bypass_gate=True)
            except Exception as exc:
                sent2, detail2 = False, "异常 %s" % exc
            print("SEND_FT=%d DETAIL=%s" % (1 if sent2 else 0, detail2), flush=True)
            if sent2:
                push_guard.mark_pushed("digest_ft", note=title_ft)
        else:
            print("SEND_FT=0 拦截(%s)" % push_guard.REASON_TEXT.get(r_ft, r_ft), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
