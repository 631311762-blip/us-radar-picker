#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hold_exit.py —— 行业趋势「持仓 3/5 日资金流出止盈」跟踪提示（2026-12-26 用户定稿）。

设计原则：
  1. 只做持仓期决策标注，不改选股/排序/台账/买卖状态——失败安全，异常返回空串。
  2. 与选股链路解耦：读 industry_trend/state/picks_ledger.json（推荐日 T0 收盘基准），
     持仓 T+1..T+5 逐日观察「资金流出」信号；触发于持仓日收盘可见，次日开盘离场。
  3. 口径来自全A等权超额回测（2025-2026，线上量比闸+题材量能延续闸之上，次日开盘卖）：
     - 持仓3日：拿满基线 +3.888%/t3.40 已最优，任何止盈规则均无法超越 → 3日不加止盈。
     - 持仓5日：拿满 +2.809%/t2.30（2025牛 −0.417%）；加「个股放量跌 OR 题材跌>2.5%」
       次日开盘离场 → +3.611%/t3.12，2025转正(+0.191%)、2026 +4.894%/t3.38；
       阈值 2.0 / 2.5 两档均优于基线，非单点过拟合。
     - 反直觉边界：涨停潮/爆天量不是强势延续而是见顶；题材单日转跌(>2.5%)才是资金撤离信号。
  4. 因果边界：D2~D5 资金流出只能用于持仓期止盈，不可进选股信号（会引入未来函数）。

规则（持仓第 h=1..4 日收盘判定，第5日已到期末不触发）：
  🔴止盈离场：个股当日量/前日量 ≥ EXIT_STK_VR 且 个股收跌，或 题材指数当日跌 ≤ EXIT_THEME_DROP
             → 次日开盘离场
  🟢继续持有：未触发且持仓未满5日

接口：
  evaluate_exit(repo_root=None, asof=None, lookback=5) -> dict
  build_exit_text(repo_root=None, asof=None, lookback=5) -> str

独立测试：python3 industry_trend/hold_exit.py
"""
import os, sys, gzip, json

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
for _p in [_HERE, _ROOT, os.path.join(_ROOT, "common")]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

LEDGER = os.path.join(_HERE, "state", "picks_ledger.json")
IDX_CACHE = os.path.join(_HERE, "concept_index_cache.json.gz")
EXIT_HOLD_DAYS = 5          # 持仓跟踪 5 日（T+1..T+5）
EXIT_STK_VR = 1.2           # 个股放量下跌：当日量/前日量 ≥ 1.2 且 收跌
EXIT_THEME_DROP = -2.5      # 题材资金撤离：题材指数当日跌幅 ≤ -2.5%


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _load_idx():
    try:
        with gzip.open(IDX_CACHE, "rt", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _norm_date(s):
    """日期统一 YYYY-MM-DD（兼容概念缓存 20261229 无横杠与 2026-12-29 带横杠两种格式）。"""
    s = str(s or "").strip()[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return s[:4] + "-" + s[4:6] + "-" + s[6:8]
    return s


def _num(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def evaluate_exit(repo_root=None, asof=None, lookback=5):
    """逐批次逐票评估持仓资金流出止盈状态。返回 {date_key: [ {code,name,theme,status,reason,day,ret} ]}。"""
    d = _load_json(LEDGER, {})
    if not d:
        return {}
    try:
        import market_store
        cm = market_store.MarketStore()
    except Exception:
        return {}
    idx = _load_idx()
    idx_day = {(t, _norm_date(b.get("d", ""))): b for t, info in idx.items() for b in info.get("bars", [])}
    # 全局交易日：以行情库按日分片为准（题材指数缓存可能落后数日，避免近期批次跟踪断档）
    dates = set()
    mdir = os.path.join(_ROOT, "common", "state", "market_daily")
    for yr in os.listdir(mdir) if os.path.isdir(mdir) else []:
        yp = os.path.join(mdir, yr)
        if os.path.isdir(yp):
            for f in os.listdir(yp):
                if f.endswith(".csv.gz"):
                    dates.add(f[:-7])
    all_dates = sorted(dates)
    cur = asof or (all_dates[-1] if all_dates else "")
    out = {}
    for date_key in sorted(d.keys(), reverse=True)[:lookback]:
        entries = d.get(date_key, [])
        if not entries:
            continue
        t_dates = [x for x in all_dates if x > date_key][:EXIT_HOLD_DAYS]
        if not t_dates:
            continue
        batch = []
        for e in entries:
            code = e.get("code", "")
            theme = e.get("theme", "")
            base = _num(e.get("base_close"), 0)
            try:
                bars = cm.load_bars(code, count=30)
            except Exception:
                bars = None
            if not bars:
                continue
            seq = {str(b.get("date", ""))[:10]: b for b in bars}
            if not base:
                base = _num(seq.get(date_key, {}).get("close"), 0)
            if base <= 0:
                continue
            # 只评估 <= cur 的持仓日
            seen = [x for x in t_dates if x <= cur]
            if not seen:
                continue
            status, reason, hit_day, last_ret = "🟢拿", "", "", None
            for h, td in enumerate(seen, start=1):
                if td in seq:
                    last_ret = (_num(seq[td].get("close")) / base - 1) * 100
                if h >= EXIT_HOLD_DAYS:      # 第5日已到期末，不触发止盈
                    continue
                # 个股放量下跌
                b = seq.get(td); pb = seq.get(seen[h - 2]) if h >= 2 else None
                stk_out = False
                if b and pb:
                    v, pv = _num(b.get("volume")), _num(pb.get("volume"))
                    c, pc = _num(b.get("close")), _num(pb.get("close"))
                    if pv > 0 and pc > 0 and (v / pv) >= EXIT_STK_VR and c < pc:
                        stk_out = True
                # 题材资金撤离
                th_out, th_chg = False, 0.0
                ib = idx_day.get((theme, td)); ipb = idx_day.get((theme, seen[h - 2])) if h >= 2 else None
                if ib and ipb and _num(ipb.get("c")) > 0:
                    th_chg = (_num(ib.get("c")) / _num(ipb.get("c")) - 1) * 100
                    if th_chg <= EXIT_THEME_DROP:
                        th_out = True
                if stk_out or th_out:
                    status = "🔴止盈"
                    hit_day = td
                    reason = ("个股放量跌" if stk_out else "") + ("、" if stk_out and th_out else "") + \
                             ("题材跌%.1f%%" % th_chg if th_out else "")
                    break
            batch.append(dict(code=code, name=e.get("name") or code, theme=theme,
                              status=status, reason=reason, hit_day=hit_day,
                              ret=last_ret, days=len(seen)))
        if batch:
            out[date_key] = batch
    return out


def build_exit_text(repo_root=None, asof=None, lookback=5):
    """生成持仓资金流出止盈推送段（仅当有持仓中的票时输出）。"""
    res = evaluate_exit(repo_root=repo_root, asof=asof, lookback=lookback)
    if not res:
        return ""
    lines, shown, hits = [], 0, 0
    for date_key in sorted(res.keys(), reverse=True):
        batch = res[date_key]
        if not batch:
            continue
        sig = [x for x in batch if x["status"] == "🔴止盈"]
        # 未满持仓期的批次才需要提示（已满5日且无止盈信号则不再播报）
        active = [x for x in batch if x["days"] < EXIT_HOLD_DAYS or x["status"] == "🔴止盈"]
        if not active:
            continue
        if shown == 0:
            lines.append("💼【持仓资金流出止盈·5日】")
        lines.append("  · %s推荐（持仓T+1~T+%d）：" % (date_key[5:], min(EXIT_HOLD_DAYS, max(x["days"] for x in active))))
        for x in active:
            ret_s = ("%+.1f%%" % x["ret"]) if x["ret"] is not None else "--"
            if x["status"] == "🔴止盈":
                hits += 1
                lines.append("    🔴 %s(%s) %s | 持仓%+.1f%% | %s(次日开盘离场)" % (
                    x["name"], x["code"], x["theme"], _num(x["ret"]), x["reason"]))
            else:
                lines.append("    🟢 %s(%s) %s | 持仓%s | 未现资金流出" % (
                    x["name"], x["code"], x["theme"], ret_s))
        shown += 1
    if not lines:
        return ""
    lines.append("  （规则：个股放量跌(量≥前日%.1f倍且收跌)或题材单日跌≤%.1f%% → 次日开盘离场；3日持有不加止盈、拿满更优）" % (
        EXIT_STK_VR, EXIT_THEME_DROP))
    return "\n".join(lines)


if __name__ == "__main__":
    print(build_exit_text() or "（无持仓中推荐票）")
