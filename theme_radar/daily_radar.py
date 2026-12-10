# -*- coding: utf-8 -*-
"""
全题材启动雷达 · 每日生产脚本
=====================================================================
用途：收盘后扫描 33 个题材，识别「像算力租赁那样、可能不是一日游」的新启动，
      按两级确认推微信：
        ① 今日刚启动  -> 「⚠️疑似启动·待明日确认」（一级预警）
        ② 昨日启动 + 今日确认持续 -> 「✅启动确认」（二级，可操作）

判别规则（来自 197 次历史脉冲回测，确认组后续3日超额 +1.02%/胜率66%，
          疑一日游组 −1.09%/胜率39%）：
  · 启动日：题材涨停占比≥5% 且 超额涨停占比（vs 全市场）≥2pct 且 上涨占比≥80%
  · 排除延续：前一日涨停占比已达当日 80%（说明不是首日）
  · 次日确认：龙头连板增高 或 (题材超额>0.5% 且 次日涨停占比≥3%)

数据源（全部仓库内，零额外网络请求）：
  common/state/market_daily/2026/*.csv.gz   qfq 日线
  common/state/themes/                      同花顺全题材成员（约 380+，周六刷新）
  industry_trend/sector_members.json        33 行业板块（题材库未就绪时的回退）
  common/state/universe.json                股票代码->名称
推送：复用 common/notify.py 的 pushplus（PushPlus），无 token 时仅打印（dry-run 友好）。

用法：
  python3 theme_radar/daily_radar.py --dry-run          # 本地验证，不推送
  python3 theme_radar/daily_radar.py                     # 生产：有信号才推送
  python3 theme_radar/daily_radar.py --asof 2026-11-27  # 以某日为「今日」回测
"""
import os
import sys
import json
import gzip
import glob
import argparse
from datetime import datetime

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "common"))

LOOKBACK = 40          # 回看交易日数（算连板/基准足够）
WINDOW = 2             # 检测窗口：最近 2 个交易日的新启动
STATE_FILE = os.path.join(ROOT, "theme_radar", "state", "pushed.json")

# 启动阈值
LU_PCT_MIN = 5.0       # 题材涨停占比 ≥5%
EX_LU_MIN = 2.0        # 超额涨停占比 ≥2pct（强于大盘）
UP_RATIO_MIN = 80.0    # 上涨占比 ≥80%
CONT_EX_MIN = 0.5      # 次日题材超额 ≥0.5%
CONT_LU_MIN = 3.0      # 次日涨停占比 ≥3%

# ===== 广度持续性 + 蓄势预警（2026-12-10 用户定稿）=====
# 广泛启动 vs 一日游：真启动上涨占比接近全题材(≥90%)且启动后能维持；
# 单日脉冲次日上涨占比骤降(<50%)=一日游，剔除。
BREADTH_START_MIN = 90.0    # 启动日上涨占比 ≥90% 才算"广泛启动"
BREADTH_KEEP_MIN  = 70.0    # 启动后2日上涨占比均值 ≥70% = 广度维持
BREADTH_FADE_MAX  = 50.0    # 启动后次日上涨占比 <50% = 一日游
# 蓄势预警：启动前1-2天上涨占比逐步抬升、龙头提前异动，但还没到启动阈值 → 提前1天提示
WATCH_UP_LO = 40.0          # 蓄势首日上涨占比 ≥40%
WATCH_UP_HI = 70.0          # 蓄势次日上涨占比 ≥70%（抬升）
WATCH_RISE_MIN = 15.0       # 两日上涨占比抬升幅度 ≥15pct

# ===== 普涨日相对口径（2026-12-10 用户定稿）=====
# 全市场上涨占比≥80% 视为普涨日：绝对"上涨占比≥80%"门槛失效(水涨船高)，
# 改用相对口径筛真启动：题材涨幅明显跑赢大盘 + 龙头有连板高度。
BULL_UP_DAY = 80.0          # 全市场上涨占比≥该值 = 普涨日
BULL_EX_AVG_MIN = 2.5       # 普涨日题材均涨需超大盘≥2.5pct（明显跑赢，滤普涨跟风）
BULL_LU_PCT_MIN = 8.0       # 普涨日题材涨停占比需≥8%(比平时5%高)
BULL_LU_EX_MIN = 4.0        # 普涨日涨停占比需超大盘≥4pct
BULL_MS_MIN = 2             # 普涨日龙头需≥2连板(有资金真攻击)


def log(msg):
    print("[radar] %s" % msg)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_bars(store):
    """按股票聚合日线（分片是按天存的全市场）"""
    data = {}
    for fp in sorted(glob.glob(os.path.join(store, "*.csv.gz"))):
        with gzip.open(fp, "rt", encoding="utf-8") as f:
            next(f, None)  # 跳表头
            for line in f:
                p = line.rstrip("\n").split(",")
                if len(p) < 7:
                    continue
                try:
                    data.setdefault(p[0], []).append(
                        (p[1], float(p[5]))  # (date, close)
                    )
                except ValueError:
                    pass
    for c in data:
        data[c].sort(key=lambda x: x[0])
    return data


def build_stock_metrics(data):
    """每只股票: 涨幅 / 涨停标记 / 连板高度（按日期索引）"""
    stock = {}
    for c, seq in data.items():
        if c.startswith(("30", "68")):
            lim = 19.5
        elif c.startswith(("8", "4", "92")):
            lim = 29.5
        else:
            lim = 9.5
        chg, luv, streak = {}, {}, {}
        s = 0
        for i in range(1, len(seq)):
            dt = seq[i][0]
            ch = (seq[i][1] / seq[i - 1][1] - 1) * 100
            islu = ch >= lim
            chg[dt] = ch
            luv[dt] = islu
            s = s + 1 if islu else 0
            streak[dt] = s
        stock[c] = dict(chg=chg, luv=luv, streak=streak)
    return stock


def scan(asof=None, apply_dedup=True, use_concept=False):
    """【可复用接口】扫描题材启动信号，返回结构化结果（不推送）。

    use_concept=True 时题材成分改用同花顺375概念（concept_members.json），
    供行业趋势模型概念模式调用；默认 False 仍用33行业，不影响独立雷达 workflow。

    供行业趋势模型作为第三块信号现场调用。返回 dict：
      {"ok": bool, "asof": 日期,
       "primary": [{"theme","leader","leader_name","ms","lu_pct","ex_lu","up"}],
       "secondary": [{"theme","leader","leader_name","ms","lu_pct","ex_lu","up","key"}],
       "themes": [所有启动题材名(primary+secondary)],
       "leader_codes": [所有龙头股代码], "error": ""}
    """
    out = {"ok": False, "asof": "", "primary": [], "secondary": [],
           "themes": [], "leader_codes": [], "error": ""}
    try:
        year = datetime.now().year
        store = os.path.join(ROOT, "common", "state", "market_daily", str(year))
        member_file = ("concept_members.json" if use_concept else "sector_members.json")
        sec = load_json(os.path.join(ROOT, "industry_trend", member_file), {})
        if not sec:
            # 行业趋势自带的同花顺概念文件缺失时，回退到统一题材库；
            # 再缺失才回退 33 个行业板块，保证雷达始终可运行。
            try:
                import theme_store as ts
                sec = ts.theme_members()
            except Exception:
                sec = {}
            if not sec:
                sec = load_json(os.path.join(ROOT, "industry_trend",
                                             "sector_members.json"), {})
        uni = load_json(os.path.join(ROOT, "common", "state", "universe.json"), [])
        name_map = {x["code"]: x["name"] for x in uni} if isinstance(uni, list) else {}
        data = load_bars(store)
        if not data:
            out["error"] = "无行情数据"
            return out
        dates = sorted({d for seq in data.values() for d, _ in seq})
        if asof:
            if asof not in dates:
                out["error"] = "指定日期 %s 不在数据中" % asof
                return out
            use_asof = asof
        else:
            use_asof = dates[-1]
        result = _scan_core(data, sec, name_map, dates, use_asof, apply_dedup)
        result["asof"] = use_asof
        result["ok"] = True
        return result
    except Exception as e:
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:100])
        return out


def _scan_core(data, sec, name_map, dates, asof, apply_dedup=True):
    """核心扫描逻辑（从原 main 抽出），返回结构化 dict。"""
    di = dates.index(asof)
    # 检测窗口：asof 及前一日（用于两级确认）
    window_dates = dates[max(0, di - WINDOW + 1): di + 1]
    log("今日=%s 检测窗口=%s 题材数=%d" % (asof, window_dates, len(sec)))

    stock = build_stock_metrics(data)

    # 全市场基准：每日涨停占比 & 平均涨幅（仅窗口+相邻日，够用）
    calc_dates = dates[max(0, di - LOOKBACK): di + 1]
    base_lu, base_avg, base_up = {}, {}, {}
    for dt in calc_dates:
        chs = [(c, s["chg"][dt]) for c, s in stock.items() if dt in s["chg"]]
        if not chs:
            base_lu[dt], base_avg[dt], base_up[dt] = 0.0, 0.0, 0.0
            continue
        lu = sum(1 for c, ch in chs if stock[c]["luv"].get(dt, False))
        base_lu[dt] = lu / len(chs) * 100
        base_avg[dt] = float(np.mean([ch for _, ch in chs]))
        base_up[dt] = sum(1 for _, ch in chs if ch > 0) / len(chs) * 100
    # 普涨日判定（用于 is_start 切换相对口径）
    is_bull = base_up.get(asof, 0) >= BULL_UP_DAY
    log("当日全市场: 上涨%.0f%% 均涨%+.2f%% 涨停%.1f%% → %s" % (
        base_up.get(asof, 0), base_avg.get(asof, 0), base_lu.get(asof, 0),
        "普涨日(相对口径)" if is_bull else "常态(绝对口径)"))

    # 各题材每日热度（仅窗口日 + 相邻，用于确认与排除延续）
    need_dates = set(window_dates)
    for dt in window_dates:
        k = dates.index(dt)
        if k > 0:
            need_dates.add(dates[k - 1])
        if k + 1 < len(dates):
            need_dates.add(dates[k + 1])  # 今日无次日，确认用不到，但无妨

    def heat_on(name, dt):
        codes = sec[name].get("codes", [])
        chs = [(c, stock[c]["chg"][dt]) for c in codes
               if c in stock and dt in stock[c]["chg"]]
        if not chs:
            return None
        lu = sum(1 for c, ch in chs if stock[c]["luv"].get(dt, False))
        lu_pct = lu / len(chs) * 100
        up = float((np.array([ch for _, ch in chs]) > 0).mean() * 100)
        avg = float(np.mean([ch for _, ch in chs]))
        leaders = [(c, stock[c]["streak"].get(dt, 0), ch) for c, ch in chs
                   if stock[c]["luv"].get(dt, False)]
        leader, ms = None, 0
        if leaders:
            leaders.sort(key=lambda x: (-x[1], -x[2]))
            leader, ms = leaders[0][0], leaders[0][1]
        return dict(dt=dt, lu=lu, lu_pct=lu_pct, up=up, avg=avg,
                    ex=avg - base_avg.get(dt, 0), ms=ms, leader=leader,
                    n=len(chs))

    def is_start(name, dt):
        """启动日判定；返回热度 dict 或 None"""
        if dt not in need_dates:
            return None
        h = heat_on(name, dt)
        if not h:
            return None
        ex_lu = h["lu_pct"] - base_lu.get(dt, 0)
        ex_avg = h["avg"] - base_avg.get(dt, 0)   # 题材涨幅超额(vs大盘)
        bull_day = base_up.get(dt, 0) >= BULL_UP_DAY
        if bull_day:
            # 普涨日口径：绝对上涨占比失效，改看涨幅超额 + 涨停超额 + 龙头连板高度
            ok = (ex_avg >= BULL_EX_AVG_MIN and
                  h["lu_pct"] >= BULL_LU_PCT_MIN and ex_lu >= BULL_LU_EX_MIN and
                  h["ms"] >= BULL_MS_MIN)
            if not ok:
                return None
            h["bull"] = True   # 标记普涨日相对口径命中
        else:
            if h["lu_pct"] < LU_PCT_MIN or ex_lu < EX_LU_MIN or h["up"] < UP_RATIO_MIN:
                return None
        # 排除延续：前一日涨停占比已达当日 80%
        k = dates.index(dt)
        if k > 0:
            prev_k = heat_on(name, dates[k - 1])
            if prev_k and prev_k["lu_pct"] >= h["lu_pct"] * 0.8:
                return None
        h["ex_lu"] = ex_lu
        return h

    def confirmed(name, start_dt, ms, start_leader=None):
        """次日确认（2026-12-10 修正）：龙头连板增高 或 (题材超额>0.5 且涨停占比≥3)。
        返回 (ok, h, confirm_leader)：confirm_leader=次日真实涨停龙头代码。
        启动龙头破板但题材仍有新票涨停时，确认龙头切换为新票（如粤宏远破板→卧龙新能）。"""
        k = dates.index(start_dt)
        if k + 1 >= len(dates):
            return False, None, None
        nx = dates[k + 1]
        h = heat_on(name, nx)
        if not h:
            return False, None, None
        ok = (h["ms"] > ms) or (h["ex"] > CONT_EX_MIN and h["lu_pct"] >= CONT_LU_MIN)
        # 确认龙头 = 次日真实涨停票（heat_on 已按连板高度选出）
        confirm_leader = h.get("leader") or start_leader
        return ok, h, confirm_leader

    def breadth_check(name, start_dt):
        """广度持续性（2026-12-10）：区分"广泛启动"vs"一日游"。
        启动日上涨占比≥90% 是前提。启动后：
          - 任一日上涨占比≥70% → 广度维持过(broad)，即使次日回踩也算广泛启动
          - 连续2日上涨占比<50% → 持续走弱(fade，一日游)
          - 只有1日数据且<50% → pending(回踩待确认，不急着判死)
        返回 (kind, detail)：kind ∈ broad/fade/pending。"""
        k = dates.index(start_dt)
        h0 = heat_on(name, start_dt)
        if not h0:
            return "pending", None
        follow_ups = []
        for j in range(1, 3):
            if k + j >= len(dates):
                break
            h = heat_on(name, dates[k + j])
            if h:
                follow_ups.append(h["up"])
        detail = {"start_up": round(h0["up"], 1), "follow_ups": [round(x, 1) for x in follow_ups]}
        start_broad = h0["up"] >= BREADTH_START_MIN
        if not follow_ups:
            return "pending", detail
        # 任一日广度维持≥70% → 广泛启动（启动后曾维持高位）
        if start_broad and max(follow_ups) >= BREADTH_KEEP_MIN:
            return "broad", detail
        # 连续2日都<50% → 持续走弱，一日游
        if len(follow_ups) >= 2 and all(x < BREADTH_FADE_MAX for x in follow_ups):
            return "fade", detail
        # 单日回踩<50%但只有1天数据 → 待确认
        return "pending", detail

    def watch_check(name, dt):
        """蓄势预警（2026-12-10）：启动前提前1天识别广泛性聚集。
        当日上涨占比在 40~70% 且较前一日抬升≥15pct，龙头有异动(连板或涨停)，
        但还没到启动阈值 → 提前预警(watch)。返回 detail 或 None。"""
        k = dates.index(dt)
        if k < 1:
            return None
        h = heat_on(name, dt)
        hp = heat_on(name, dates[k - 1])
        if not h or not hp:
            return None
        # 还没到启动阈值（否则就是 primary 了）
        h_ex_lu = h["lu_pct"] - base_lu.get(dt, 0)
        if h["lu_pct"] >= LU_PCT_MIN and h_ex_lu >= EX_LU_MIN and h["up"] >= UP_RATIO_MIN:
            return None
        rising = h["up"] - hp["up"]
        if (h["up"] >= WATCH_UP_LO and h["up"] <= WATCH_UP_HI
                and rising >= WATCH_RISE_MIN and h["up"] < UP_RATIO_MIN):
            ld = h.get("leader")
            return {"theme": name, "up": round(h["up"], 1), "prev_up": round(hp["up"], 1),
                    "rising": round(rising, 1), "leader": ld or "",
                    "leader_name": name_map.get(ld, ld or "-"), "ms": h["ms"]}
        return None

    # 读取去重 state（apply_dedup=False 时不去重，供行业趋势看全量）
    state = load_json(STATE_FILE, {"pushed": []})
    pushed = set(state.get("pushed", [])) if apply_dedup else set()

    primary = []   # 一级：今日刚启动
    secondary = [] # 二级：昨日启动 + 今日确认
    watchlist = []  # 蓄势预警（启动前1天）
    breadth_map = {}  # {theme: (kind, detail)} 广度持续性判定
    for name in sec:
        # 今日启动
        h0 = is_start(name, asof)
        if h0:
            primary.append((name, h0))
        # 昨日启动 -> 今日确认（只回看前一日，两级链条严格相邻）
        k = dates.index(asof)
        if k > 0:
            sd = dates[k - 1]
            hp = is_start(name, sd)
            if hp:
                ok, hn, cfm_ld = confirmed(name, sd, hp["ms"], start_leader=hp.get("leader"))
                key = "%s|%s" % (name, sd)
                if ok and key not in pushed:
                    if hn is not None:
                        hn["confirm_leader"] = cfm_ld   # 次日真实涨停龙头(可能已换)
                    secondary.append((name, hp, hn, key))
                    # 广度持续性：广泛启动 vs 一日游
                    bk, bd = breadth_check(name, sd)
                    breadth_map[name] = {"kind": bk, **(bd or {})}
        # 蓄势预警：今日上涨占比抬升但未到启动阈值 → 提前1天提示
        wt = watch_check(name, asof)
        if wt:
            watchlist.append(wt)
    # 蓄势预警按抬升幅度排序
    watchlist.sort(key=lambda x: -x["rising"])
    log("广度判定: 广泛%d/一日游%d; 蓄势预警%d个" % (
        sum(1 for v in breadth_map.values() if v["kind"] == "broad"),
        sum(1 for v in breadth_map.values() if v["kind"] == "fade"),
        len(watchlist)))

    # 构造推送文本
    lines = []
    if secondary:
        lines.append("【题材启动·确认】")
        for name, hp, hn, key in sorted(secondary, key=lambda x: -x[1]["ex_lu"]):
            ld = hp["leader"]
            lname = name_map.get(ld, ld or "-")
            lines.append("· %s（%s启动）" % (name, hp["dt"][5:]))
            lines.append("  涨停占比%.1f%%（超大盘%+.1fpct）上涨%.0f%%" %
                         (hp["lu_pct"], hp["ex_lu"], hp["up"]))
            # 2026-12-10 修复"龙头连板误报"：
            # 原文本把"启动日龙头名"与"次日题材最高连板数"拼接，若启动龙头次日破板、
            # 而是另一个票涨停，会错误显示成"启动龙头→今日N连板"（如粤宏远12-09跌2.9%
            # 却显示2连板）。改为分别标注启动龙头次日状态 + 次日真实涨停龙头。
            start_ld_next_lu = bool(ld and hn and hn.get("leader") == ld)
            if start_ld_next_lu:
                # 启动龙头自己继续涨停
                lines.append("  龙头：%s %d连板 → 今日%d连板确认" %
                             (lname, hp["ms"], hn["ms"] if hn else hp["ms"]))
            else:
                # 启动龙头次日未涨停(破板/换龙头)
                chg_note = ""
                if ld and hn is not None:
                    # 次日该龙头实际涨幅
                    try:
                        chg_note = " 收%+.1f%%" % stock[ld]["chg"].get(hn["dt"], 0)
                    except Exception:
                        pass
                lines.append("  龙头：%s %d连板 → 今日未涨停%s(破板/换龙头)" %
                             (lname, hp["ms"], chg_note))
                nl = hn.get("leader") if hn else None
                if nl and nl != ld:
                    # 新龙头作为该题材的推荐标的列出（带代码，便于直接关注）
                    lines.append("  ✅新龙头推荐：%s(%s) %d连板（接替破板龙头）" %
                                 (name_map.get(nl, nl), nl, hn["ms"]))
            lines.append("  操作：主升初期可跟龙头，破板即退潮")
    if primary:
        if lines:
            lines.append("")
        lines.append("【疑似启动·待明日确认】")
        for name, h0 in sorted(primary, key=lambda x: -x[1]["ex_lu"]):
            ld = h0["leader"]
            lname = name_map.get(ld, ld or "-")
            lines.append("· %s（今日启动）涨停占比%.1f%%（超大盘%+.1fpct）" %
                         (name, h0["lu_pct"], h0["ex_lu"]))
            lines.append("  龙头：%s %d连板；明日确认持续再介入" % (lname, h0["ms"]))

    # 蓄势预警（提前1天，广泛性聚集但未启动）
    if watchlist:
        if lines:
            lines.append("")
        lines.append("【蓄势预警·明日可能启动】")
        for wt in watchlist[:10]:
            lines.append("· %s 上涨占比%.0f%%(前日%.0f%%,+%.0fpct) 龙头:%s" % (
                wt["theme"], wt["up"], wt["prev_up"], wt["rising"], wt["leader_name"]))
            lines.append("  广度聚集但未达启动阈值，明日确认放量再介入")

    # 广度持续性标注（广泛启动 vs 一日游）
    fades = [n for n, v in breadth_map.items() if v["kind"] == "fade"]
    if fades:
        if lines:
            lines.append("")
        lines.append("⚠️【一日游预警·广度未维持】%s" % "、".join(fades[:8]))

    log("一级预警 %d 个, 二级确认 %d 个" % (len(primary), len(secondary)))

    # ===== 结构化结果（供行业趋势第三块信号调用）=====
    def pack_primary(item):
        name, h = item
        return {"theme": name, "leader": h.get("leader") or "",
                "leader_name": name_map.get(h.get("leader"), h.get("leader") or "-"),
                "ms": h["ms"], "lu_pct": round(h["lu_pct"], 2),
                "ex_lu": round(h["ex_lu"], 2), "up": round(h["up"], 1)}

    def pack_secondary(item):
        name, hp, hn, key = item
        bd = breadth_map.get(name, {})
        cfm = (hn or {}).get("confirm_leader") or hp.get("leader") or ""
        return {"theme": name, "leader": hp.get("leader") or "",
                "leader_name": name_map.get(hp.get("leader"), hp.get("leader") or "-"),
                "confirm_leader": cfm,
                "confirm_leader_name": name_map.get(cfm, cfm or "-"),
                "leader_changed": bool(cfm and cfm != hp.get("leader")),
                "ms": hp["ms"], "ms_next": (hn["ms"] if hn else hp["ms"]),
                "lu_pct": round(hp["lu_pct"], 2), "ex_lu": round(hp["ex_lu"], 2),
                "up": round(hp["up"], 1), "key": key,
                "breadth": bd.get("kind", "pending"),
                "breadth_detail": bd}

    prim = [pack_primary(x) for x in sorted(primary, key=lambda x: -x[1]["ex_lu"])]
    seco = [pack_secondary(x) for x in sorted(secondary, key=lambda x: -x[1]["ex_lu"])]
    themes = sorted({x["theme"] for x in prim + seco})
    # leader_codes 同时含启动龙头与确认龙头（换龙头时新票也能被行业趋势识别推荐）
    leaders = sorted({x["leader"] for x in prim + seco if x["leader"]} |
                     {x.get("confirm_leader") for x in seco if x.get("confirm_leader")})

    return {"primary": prim, "secondary": seco, "themes": themes,
            "leader_codes": leaders, "text": "\n".join(lines),
            "watchlist": watchlist, "breadth_map": breadth_map,
            "broad_themes": sorted([n for n, v in breadth_map.items() if v["kind"] == "broad"]),
            "fade_themes": sorted([n for n, v in breadth_map.items() if v["kind"] == "fade"]),
            "pushed_state": state, "new_keys": [x[3] for x in secondary]}


def format_radar_text(res):
    """从 scan() 的结构化结果生成推送文本（保持原有格式）。"""
    return res.get("text", "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="不推送，仅打印")
    ap.add_argument("--asof", default=None, help='以某日为"今日"回测')
    args = ap.parse_args()

    res = scan(asof=args.asof, apply_dedup=True)
    if not res.get("ok"):
        log("%s，静默退出" % res.get("error", "扫描失败"))
        return
    text = format_radar_text(res)
    if not text:
        log("无新题材启动信号，静默退出")
        return

    asof = res["asof"]
    title = "题材启动雷达 · %s" % asof[5:]
    log("\n" + "=" * 60)
    log(title)
    log(text)
    log("=" * 60)

    if args.dry_run:
        log("[dry-run] 不推送、不写去重状态")
        return

    from common.notify import pushplus
    ok, msg = pushplus(title, text)
    log("推送结果: %s %s" % ("成功" if ok else "失败", msg))

    # 去重回写：仅推送成功后写入，失败则下次重试（宁可重复不漏推）
    if ok:
        state = res.get("pushed_state", {"pushed": []})
        pushed = set(state.get("pushed", []))
        for key in res.get("new_keys", []):
            pushed.add(key)
        state["pushed"] = sorted(pushed)[-500:]  # 保留最近500条
        state["last_run"] = asof
        save_json(STATE_FILE, state)
        log("去重状态已写入 %d 条" % len(state["pushed"]))
    else:
        log("推送失败，未写去重状态，下次运行将重试")


if __name__ == "__main__":
    main()
