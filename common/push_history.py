# -*- coding: utf-8 -*-
"""推送辅助：历史跟踪（按各模型跟踪期）+ 重点样本汇总（2026-12-31）

track_rows: T+1 开盘买入 → 跟踪期内最新收盘，输出「持有x/y日」或「到期」。
focus_rows: 当日重点样本（破位重点1/2 流水 + 怡达建模原型命中 + 台账 raw.focus 标记）。
全部本地只读。
"""
import csv
import gzip
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(BASE)
MARKET = os.path.join(BASE, "state", "market_daily")
RECO = os.path.join(BASE, "state", "recommendations")

# 各模型跟踪期（交易日），与 common/pick_rules.HISTORY_DAYS 对齐。
# 星环=上影锚点A→T=A+2确认，T+1开盘买/T+3收盘卖（3 日）。
TRACK = {"yida": 3, "lotus": 3, "powei": 5, "xinghuan": 3,
         "zhushanglang": 5, "oya": 5, "emei": 5}

# 怡达建模原型（与 yida/daily_yida._GOLDEN_SAMPLES 同源，固化便于轻量引用）
YIDA_GOLDEN = {"000823": "超声电子", "301591": "肯特股份",
               "300721": "怡达股份", "300940": "南极光"}

_cache = {}


def _dates(today):
    key = "dates:" + today
    if key in _cache:
        return _cache[key]
    out = []
    for y in sorted(os.listdir(MARKET)) if os.path.isdir(MARKET) else []:
        p = os.path.join(MARKET, y)
        if not os.path.isdir(p):
            continue
        for f in os.listdir(p):
            if f.endswith(".csv.gz"):
                d = f[:10]
                if d <= today:
                    out.append(d)
    out = sorted(set(out))
    _cache[key] = out
    return out


def _bar(date):
    """返回 (open_map, close_map)。"""
    key = "bar:" + date
    if key in _cache:
        return _cache[key]
    o, c = {}, {}
    f = os.path.join(MARKET, date[:4], date + ".csv.gz")
    if os.path.exists(f):
        try:
            with gzip.open(f, "rt") as fh:
                for r in csv.DictReader(fh):
                    try:
                        k = r["code"].zfill(6)
                        o[k] = float(r["open"])
                        c[k] = float(r["close"])
                    except Exception:
                        pass
        except Exception:
            pass
    _cache[key] = (o, c)
    return o, c


def track_rows(model, pick_dates, today, names, limit=3):
    """按该模型跟踪期计算历史推送表现。

    pick_dates: [(date, [{code,name}...])] 降序或升序均可。
    返回 ["12-24 名称(代码) -15.9%(到期)"] 列表。
    """
    win = TRACK.get(model, 3)
    tds = _dates(today)
    out = []
    for d, picks in pick_dates:
        nxt = next((t for t in tds if t > d), None)
        for p in picks[:limit]:
            code = str(p.get("code") or "").zfill(6)
            nm = p.get("name") or names.get(code, "-")
            if not nxt:
                out.append("%s %s(%s) 待开盘" % (d[5:], nm, code))
                continue
            buy = _bar(nxt)[0].get(code)
            if not buy:
                continue
            held = [t for t in tds if nxt <= t <= today][:win]
            if not held:
                continue
            due = len(held) >= win
            px = _bar(held[-1])[1].get(code)
            if not px:
                continue
            ret = (px / buy - 1) * 100
            out.append("%s %s(%s) %+.1f%%(%s)" % (
                d[5:], nm, code, ret, "到期" if due else "持有%d/%d日" % (len(held), win)))
    return out


def focus_rows(today, models_label):
    """当日重点样本命中。

    models_label: {model_key: 中文名}
    来源：powei/state/focus1.jsonl 当日 + 台账 picks 里的 raw.focus/重点标记
          + 怡达建模原型（若当日推荐里出现）。
    返回 ["【破位重点1】常山北明(000158)"] 列表。
    """
    out = []
    # 1) 破位重点1 流水
    f1 = os.path.join(REPO, "powei", "state", "focus1.jsonl")
    if os.path.exists(f1):
        try:
            for ln in open(f1, encoding="utf-8"):
                try:
                    r = json.loads(ln)
                except Exception:
                    continue
                if str(r.get("date") or "")[:10] == today:
                    out.append("【破位重点1·常山式低开洗盘】%s(%s)" % (
                        r.get("name") or "-", r.get("code") or "-"))
        except Exception:
            pass
    # 2) 台账里的重点标记（若模型落盘时写了 raw.focus / focus_type）
    for model, label in models_label.items():
        fp = os.path.join(RECO, model, "%s.json" % today)
        if not os.path.exists(fp):
            continue
        try:
            picks = json.load(open(fp, encoding="utf-8")).get("picks") or []
        except Exception:
            continue
        for p in picks:
            raw = p.get("raw") or {}
            ft = raw.get("focus") or raw.get("focus_type") or p.get("focus")
            if ft:
                out.append("【%s·%s】%s(%s)" % (label, ft, p.get("name") or "-", p.get("code") or "-"))
            code = str(p.get("code") or "").zfill(6)
            if model == "yida" and code in YIDA_GOLDEN:
                out.append("【怡达·建模原型】%s(%s)" % (YIDA_GOLDEN[code], code))
    # 去重保序
    seen = set()
    uniq = []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq
