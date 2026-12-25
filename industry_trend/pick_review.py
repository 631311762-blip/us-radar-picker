#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行业趋势 · 投后复盘与失败拉黑机制（2026-12-25 用户定稿）。

用户口径：
  1) 前5个交易日已推送过的票，若【连续两天合计跌 ≥ 8%】→ 触发「提示日合理性回顾」
     + 模型修正诊断（回看提示日的涨幅/量比/上影/连涨/超额，定位当初为何该拦下）；
  2) 推荐后【5日内累计跌幅 > 10%】→ 判失败，总结推送合理性，永久拉黑、之后不再推；
  3) 推荐【超过5个交易日】→ 停止推送/退出跟踪。

数据：只读本地台账 industry_trend/state/picks_ledger.json 与行情库 common/state/market_daily。
黑名单：industry_trend/state/failed_blacklist.json（失败票 code → 失败原因与复盘摘要）。
复盘日志：industry_trend/state/review_log.json（历史触发记录，供持续修正模型）。

接口：
    evaluate_picks(asof=None, repo_root=None) -> dict   扫描台账，返回复盘/失败/过期明细
    update_blacklist(asof=None, repo_root=None) -> dict 落盘失败票黑名单 + 复盘日志
    failed_codes(repo_root=None) -> set                 被拉黑的 code 集合（供 leader_pipeline 剔除）
    build_review_text(asof=None, repo_root=None) -> str 生成推送「⚠️投后复盘」段
"""
import os
import sys
import json

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
for _p in [_ROOT, os.path.join(_ROOT, "common")]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

LEDGER = os.path.join(_HERE, "state", "picks_ledger.json")
BLACKLIST = os.path.join(_HERE, "state", "failed_blacklist.json")
REVIEW_LOG = os.path.join(_HERE, "state", "review_log.json")

# 用户定稿阈值
CONSEC_DROP_PCT = 8.0     # 连续两天合计跌幅 ≥8% → 触发提示日合理性回顾
FAIL_CUM_DROP_PCT = 10.0  # 5日内累计跌幅 >10% → 判失败并拉黑
TRACK_DAYS = 5            # 跟踪/推送窗口（交易日），超过即停止推送

# 模型修正后的深跌风险阈值（2026 全样本 1906 归因回测，见 PRODUCTION_MODELS.md 第六节）
#   基线失败率32.4%/T+1净期望+1.207% → 加此过滤后失败率20.6%/T+1胜率61.2%/净期望+1.597%/t8.83
RISK_TIP_CHG_MAX = 10.0   # 提示日个股涨幅 ≥10% → 深跌风险高（失败率58.8%）
RISK_UP_SHADOW_MAX = 3.0  # 提示日上影 ≥3% → 抛压重（≥5%失败率49%）
RISK_UP_STREAK_MAX = 2    # 连涨≥5%天数 ≥3 → 涨透支（失败率58.8%）


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else default
    except Exception:
        return default


def _save(path, d):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _cm():
    import market_store
    return market_store.MarketStore()


def _trading_dates(cm):
    """全局交易日序列（取台账涉及个股的K线日期并集）。"""
    led = _load(LEDGER, {})
    dates = set()
    for day, rows in led.items():
        for r in rows or []:
            c = str(r.get("code", "")).zfill(6)[-6:]
            if not c:
                continue
            for b in cm.load_bars(c, count=30):
                dates.add(str(b.get("date", ""))[:10])
    return sorted(d for d in dates if d)


def _tip_day_features(cm, code, day):
    """回看提示日形态特征，用于合理性诊断。"""
    bars = cm.load_bars(code, count=20)
    pos = next((k for k, b in enumerate(bars) if str(b.get("date", ""))[:10] == day), None)
    if pos is None or pos < 1:
        return {}
    t = bars[pos]
    prev = bars[pos - 1]
    tip_chg = (t["close"] / prev["close"] - 1) * 100 if prev["close"] > 0 else 0
    up_sh = (t["high"] - max(t["open"], t["close"])) / t["close"] * 100 if t["close"] > 0 else 0
    v1 = float(t.get("volume") or 0)
    v0 = float(prev.get("volume") or 0)
    vr = v1 / v0 if v0 > 0 else None
    streak = 0
    for k in range(pos, max(-1, pos - 5), -1):
        if k > 0 and bars[k - 1]["close"] > 0 and (bars[k]["close"] / bars[k - 1]["close"] - 1) * 100 >= 5:
            streak += 1
        else:
            break
    return {"tip_chg": round(tip_chg, 1), "up_shadow": round(up_sh, 1),
            "vol_ratio": round(vr, 2) if vr else None, "up_streak": streak}


def diagnose_tip_day(feat):
    """根据提示日特征给出「当初合理性」诊断与模型修正命中项。"""
    hits = []
    if feat.get("tip_chg", 0) >= RISK_TIP_CHG_MAX:
        hits.append("提示日涨%.1f%%≥%.0f%%(追高透支)" % (feat["tip_chg"], RISK_TIP_CHG_MAX))
    if feat.get("up_shadow", 0) >= RISK_UP_SHADOW_MAX:
        hits.append("上影%.1f%%≥%.0f%%(抛压重)" % (feat["up_shadow"], RISK_UP_SHADOW_MAX))
    if feat.get("up_streak", 0) > RISK_UP_STREAK_MAX:
        hits.append("连涨≥5%%达%d天> %d天(涨透支)" % (feat["up_streak"], RISK_UP_STREAK_MAX))
    if feat.get("vol_ratio") and feat["vol_ratio"] > 4.0:
        hits.append("量比%.1f倍>4倍(放量出货)" % feat["vol_ratio"])
    return hits


def evaluate_picks(asof=None, repo_root=None):
    """扫描台账所有已推票，返回 {consec_drop, failed, expired, asof, trading_dates}。"""
    cm = _cm()
    led = _load(LEDGER, {})
    tdates = _trading_dates(cm)
    asof = asof or (tdates[-1] if tdates else "")
    pos = {d: i for i, d in enumerate(tdates)}

    consec_drop, failed, expired = [], [], []
    # 每只票取最早推荐日作为跟踪起点（同一票多次推按最早算累计跌幅）
    seen = {}
    for day in sorted(led.keys()):
        for r in led.get(day, []) or []:
            c = str(r.get("code", "")).zfill(6)[-6:]
            if c and c not in seen:
                seen[c] = (day, r)

    for c, (day, r) in seen.items():
        if day not in pos:
            continue
        base = r.get("base_close")
        bars = cm.load_bars(c, count=30)
        seq = {str(b.get("date", ""))[:10]: b for b in bars}
        later = [d for d in tdates if d > day and d <= asof][:TRACK_DAYS]
        if not later:
            continue
        # 逐日涨跌 + 累计跌幅（相对 base_close）
        daily = []
        prev = base
        cum_min = 0.0
        for d in later:
            cl = seq.get(d, {}).get("close")
            if cl is None or not prev:
                daily.append(None)
                continue
            chg = (cl / prev - 1) * 100
            daily.append(round(chg, 2))
            cum = (cl / base - 1) * 100
            cum_min = min(cum_min, cum)
            prev = cl
        # 连续两天合计跌幅 ≥ 8%
        c2 = False
        c2_detail = None
        for k in range(len(daily) - 1):
            if daily[k] is None or daily[k + 1] is None:
                continue
            two = ((1 + daily[k] / 100) * (1 + daily[k + 1] / 100) - 1) * 100
            if two <= -CONSEC_DROP_PCT:
                c2 = True
                c2_detail = (later[k], later[k + 1], round(two, 1))
                break
        feat = _tip_day_features(cm, c, day)
        diag = diagnose_tip_day(feat)
        rec = {"code": c, "name": r.get("name", ""), "theme": r.get("theme", ""),
               "tip_date": day, "base_close": base, "daily": daily, "dates": later,
               "cum_min": round(cum_min, 1), "feat": feat, "diag": diag}
        if c2:
            rec["consec"] = c2_detail
            consec_drop.append(rec)
        if cum_min < -FAIL_CUM_DROP_PCT:
            failed.append(rec)
        # 超过5个交易日（推荐日已过去>TRACK_DAYS个交易日）
        if pos.get(asof, len(tdates)) - pos[day] > TRACK_DAYS:
            expired.append(rec)
    consec_drop.sort(key=lambda x: (x["consec"][2] if x.get("consec") else 0))
    failed.sort(key=lambda x: x["cum_min"])
    return {"asof": asof, "consec_drop": consec_drop, "failed": failed,
            "expired": expired, "trading_dates": tdates}


def failed_codes(repo_root=None):
    """被拉黑的失败票 code 集合。"""
    bl = _load(BLACKLIST, {})
    return set(str(c).zfill(6)[-6:] for c in (bl.get("codes") or {}).keys())


def update_blacklist(asof=None, repo_root=None):
    """落盘失败票黑名单与复盘日志；返回本次评估结果。"""
    res = evaluate_picks(asof, repo_root)
    bl = _load(BLACKLIST, {"codes": {}, "updated": ""})
    codes = bl.setdefault("codes", {})
    new_fail = []
    for rec in res["failed"]:
        c = rec["code"]
        if c not in codes:
            codes[c] = {"name": rec["name"], "theme": rec["theme"],
                        "tip_date": rec["tip_date"], "cum_min": rec["cum_min"],
                        "reason": "5日内累计跌%.1f%%>%.0f%%" % (rec["cum_min"], FAIL_CUM_DROP_PCT),
                        "diag": rec["diag"], "blacklisted_at": res["asof"]}
            new_fail.append(rec)
    bl["updated"] = res["asof"]
    _save(BLACKLIST, bl)

    # 复盘日志：记录连续两日大跌的触发（按 tip_date+code 去重）
    log = _load(REVIEW_LOG, {"events": []})
    events = log.setdefault("events", [])
    known = set((e.get("tip_date"), e.get("code")) for e in events)
    new_review = []
    for rec in res["consec_drop"]:
        key = (rec["tip_date"], rec["code"])
        if key in known:
            continue
        events.append({"asof": res["asof"], "tip_date": rec["tip_date"],
                       "code": rec["code"], "name": rec["name"], "theme": rec["theme"],
                       "consec": rec["consec"], "cum_min": rec["cum_min"],
                       "feat": rec["feat"], "diag": rec["diag"]})
        new_review.append(rec)
    if new_review:
        _save(REVIEW_LOG, log)
    res["new_failed"] = new_fail
    res["new_review"] = new_review
    return res


def build_review_text(asof=None, repo_root=None):
    """生成推送「⚠️投后复盘」段（连续两日大跌回顾 + 失败拉黑 + 修正后口径）。"""
    res = evaluate_picks(asof, repo_root)
    lines = []
    if res["consec_drop"]:
        lines.append("⚠️【投后复盘 · 连续两日大跌】")
        for r in res["consec_drop"][:6]:
            d1, d2, two = r["consec"]
            feat = r["feat"]
            diag = "；".join(r["diag"]) if r["diag"] else "提示日形态无明显异常"
            lines.append("  • %s(%s) %s｜%s→%s合计%+.1f%%｜提示日涨%.1f%%/上影%.1f%%/量比%s｜诊断：%s" % (
                r["name"], r["code"], r["tip_date"][5:], d1[5:], d2[5:], two,
                feat.get("tip_chg", 0), feat.get("up_shadow", 0),
                ("%.1f倍" % feat["vol_ratio"]) if feat.get("vol_ratio") else "?",
                diag))
        lines.append("  → 修正：已启用深跌风险过滤(提示日涨幅<%.0f%%·上影<%.0f%%·连涨≥5%%≤%d天)，失败率32.4%%→20.6%%" % (
            RISK_TIP_CHG_MAX, RISK_UP_SHADOW_MAX, RISK_UP_STREAK_MAX))
    if res["failed"]:
        lines.append("🚫【失败拉黑 · 5日内累计跌>%.0f%%】%d只（之后不再推送）：%s" % (
            FAIL_CUM_DROP_PCT, len(res["failed"]),
            "、".join("%s(%s·%.1f%%)" % (r["name"], r["code"], r["cum_min"])
                     for r in res["failed"][:8])))
    if res["expired"]:
        exp = [r for r in res["expired"] if r["code"] not in set(x["code"] for x in res["failed"])]
        if exp:
            lines.append("🕒【超5日停止跟踪】%d只：%s" % (
                len(exp), "、".join("%s(%s)" % (r["name"], r["code"]) for r in exp[:8])))
    return "\n".join(lines)


if __name__ == "__main__":
    print(build_review_text())
