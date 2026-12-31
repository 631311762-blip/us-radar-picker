# -*- coding: utf-8 -*-
"""四档强弱标识（2026-12-31 用户定稿）

🔥龙头    该股在所属最强题材的 leaders 名单里
↗领涨     当日涨幅跑赢题材均值 ≥ +3pp
↗涨多跌少 近5日累计上涨，且当日跌幅小于题材（抗跌）
↘弱势     当日涨幅跑输题材均值 ≥ 3pp

数据源：themes/daily.json.gz（题材涨跌+龙头）、themes/membership.json.gz（个股→题材）、
       market_daily（个股涨跌）。全部本地只读，无网络。
"""
import csv
import gzip
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
THEME_DIR = os.path.join(BASE, "state", "themes")
MARKET = os.path.join(BASE, "state", "market_daily")

LEAD_PP = 3.0      # 跑赢题材多少 pp 算领涨
WEAK_PP = -3.0     # 跑输题材多少 pp 算弱势
UP5_MIN = 0.0      # 近5日累计涨幅门槛

_cache = {}


def _load_gz(path, key=None):
    if path in _cache:
        return _cache[path]
    try:
        d = json.load(gzip.open(path, "rt"))
        if key:
            d = d.get(key) or {}
    except Exception:
        d = {}
    _cache[path] = d
    return d


def _themes():
    return _load_gz(os.path.join(THEME_DIR, "daily.json.gz"))


def _members():
    return _load_gz(os.path.join(THEME_DIR, "membership.json.gz"), "stock_themes")


def _dates():
    out = []
    for y in sorted(os.listdir(MARKET)) if os.path.isdir(MARKET) else []:
        p = os.path.join(MARKET, y)
        if not os.path.isdir(p):
            continue
        for f in os.listdir(p):
            if f.endswith(".csv.gz"):
                out.append(f[:10])
    return sorted(set(out))


def _close_map(date):
    key = "cm:" + date
    if key in _cache:
        return _cache[key]
    f = os.path.join(MARKET, date[:4], date + ".csv.gz")
    m = {}
    if os.path.exists(f):
        try:
            with gzip.open(f, "rt") as fh:
                for r in csv.DictReader(fh):
                    try:
                        m[r["code"].zfill(6)] = float(r["close"])
                    except Exception:
                        pass
        except Exception:
            pass
    _cache[key] = m
    return m


def _chg(code, date, n=6):
    """返回 (当日涨幅%, 近5日涨幅%)；数据不足返回 (None, None)。"""
    ds = [d for d in _dates() if d <= date][-n:]
    if not ds or ds[-1] != date:
        return None, None
    closes = [_close_map(d).get(code) for d in ds]
    if closes[-1] is None or len(closes) < 2 or closes[-2] in (None, 0):
        return None, None
    d1 = (closes[-1] / closes[-2] - 1) * 100
    d5 = None
    if closes[0]:
        d5 = (closes[-1] / closes[0] - 1) * 100
    return d1, d5


def _best_theme(code):
    """取该股所属题材中最强（rank 最小）的一个，返回 (name, tv) 或 (None, None)。"""
    th = _themes().get("themes") or {}
    names = _members().get(code) or []
    best = (None, None)
    best_rank = 99999
    for nm in names:
        tv = th.get(nm)
        if not tv:
            continue
        r = int(tv.get("rank") or 99999)
        if r < best_rank:
            best_rank, best = r, (nm, tv)
    return best


def four_tier(code, date=None):
    """返回 '🔥龙头' / '↗领涨' / '↗涨多跌少' / '↘弱势' / ''（中性不标）。"""
    code = str(code).zfill(6)
    d = _themes().get("date") if not date else date
    if not d:
        return ""
    nm, tv = _best_theme(code)
    if not tv:
        return ""
    # 🔥龙头：在最强题材的 leaders 名单
    leaders = tv.get("leaders") or []
    if any(str(l.get("code", "")).zfill(6) == code for l in leaders):
        return "🔥龙头"
    t_pct = float(tv.get("pct1") or 0.0)
    d1, d5 = _chg(code, d)
    if d1 is None:
        return ""
    diff = d1 - t_pct
    if diff >= LEAD_PP:
        return "↗领涨"
    if diff <= WEAK_PP:
        return "↘弱势"
    if d5 is not None and d5 > UP5_MIN and d1 >= t_pct:
        return "↗涨多跌少"
    return ""


def tag_many(codes, date=None):
    """批量：{code: 四档标签}。"""
    return {str(c).zfill(6): four_tier(c, date) for c in codes}


if __name__ == "__main__":
    import sys
    for c in sys.argv[1:] or ["603122", "001326"]:
        print(c, four_tier(c))
