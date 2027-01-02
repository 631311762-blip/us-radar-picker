#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
industry_trend_signal.py —— 行业趋势「第七通道」核查（2027-01-01 用户定稿）
================================================================================
用户 2027-01-01 定：买点除了六模型确认，**行业趋势推送正文里出现的票也算符合**。

口径（用户 01-01 选定）：
  · 范围（用户 01-01 选"推送正文里出现的都算"）：当日推送正文**展示段**里出现的个股都算——
    含今日推荐名单、📋题材榜（⭐大阳线/📈渐进 每题材前二龙头，含⚠️提示）、加分/观察标记等；
    仅两段不计：「📈历史推荐跟踪」（过往推荐的回溯，避免同一只票无限续期）与
    「🧹剔除段」（量比闸/量能延续闸把票自己否掉了，如"剔除 4 只：三六零…"）。
  · 买点：推荐日 R 的**次日（T+1）开盘**
  · 卖点：**T+3 收盘**（与怡达/星环等一致，扣费 0.16%）
  · 窗口：T+1~T+3；R+2/R+3 仍算 E12「窗口内合理买点」（非最优·剩余持有期缩短）
  · 当日在正文中 → 今日推荐，明日 T+1 开盘买（R+1）。

数据来源：industry_trend/行业趋势模型.py
  · leader_pipeline(radar={}, radar_ok=False, asof=date) → blocks/meta
  · build_leader_push(blocks, meta) → 推送正文（与微信推送同源，不含跟踪/止盈附录）
缓存：common/state/industry_trend_reco/{date}.json（每次生成约 25~35s）

接口：
  check(code, date, lookback=3) -> dict
  reco_of(date, refresh=False) -> {"date","codes":{code:[line,...]}}
"""
import os
import re
import sys
import json
import time
import importlib

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
IT_DIR = os.path.join(REPO, "industry_trend")
CACHE_DIR = os.path.join(HERE, "state", "industry_trend_reco")
for _p in [HERE, REPO, IT_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_TRACK_MARK = "📈【历史推荐跟踪"
_CUT_MARKS = ["📈【历史推荐跟踪", "🧹【"]   # 历史跟踪段/剔除段不算「推荐」（剔除=模型自己否掉）


def _cache_path(date):
    return os.path.join(CACHE_DIR, "%s.json" % date)


def _extract_codes(text):
    """按行提取 6 位股票代码 → 所在行（推送正文口径：出现即算）。"""
    out = {}
    for line in (text or "").splitlines():
        for c in _CODE_RE.findall(line):
            if c.startswith(("00", "30", "60", "68", "92", "43", "83", "87", "20")):
                out.setdefault(c, []).append(line.strip()[:220])
    return out


def reco_of(date, refresh=False):
    """当日行业趋势推送正文（严格 asof=date 回放）及其出现个股。"""
    date = str(date)[:10]
    fp = _cache_path(date)
    if not refresh and os.path.exists(fp):
        try:
            with open(fp, encoding="utf-8") as f:
                d = json.load(f)
            if d.get("codes") is not None:
                return d
        except Exception:
            pass
    t0 = time.time()
    itm = importlib.import_module("行业趋势模型")
    blocks, meta = itm.leader_pipeline(radar={}, radar_ok=False, radar_err="skip", asof=date)
    text = itm.build_leader_push(blocks, meta)
    today_text = text
    for _m in _CUT_MARKS:
        today_text = today_text.split(_m)[0]
    codes = _extract_codes(today_text)
    d = {"date": date, "codes": codes,
         "picks": [{"code": b.get("code"), "name": b.get("name"), "theme": b.get("theme"),
                    "hit": b.get("hit_count"), "role": b.get("us") or b.get("role"),
                    "rel": b.get("rel_level")} for b in (blocks or [])],
         "themes": meta.get("etf_themes"), "total": meta.get("total"),
         "cache_stale": meta.get("cache_stale"),
         "text": today_text, "built_sec": round(time.time() - t0, 1)}
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, fp)
    except Exception:
        pass
    return d


def check(code, date, lookback=3, trade_dates=None, refresh=False):
    """核查 code 在 date（含前 lookback 交易日）是否出现在行业趋势推送正文。

    trade_dates: 交易日升序列表（含 date 及之前）；缺省用行业趋势自己的行情库日期兜底。
    返回 {"hit":bool,"signal":推荐日,"buy_date":T+1,"sell_date":T+3,"offset":持有第几日,...}
    """
    code = str(code).zfill(6)[-6:]
    date = str(date)[:10]
    if not trade_dates:
        trade_dates = _trade_dates(date)
    trade_dates = [str(x)[:10] for x in trade_dates]
    if date not in trade_dates:
        trade_dates = [d for d in trade_dates if d <= date]
    elif trade_dates[-1] != date:
        trade_dates = [d for d in trade_dates if d <= date]
    out = {"hit": False, "signal": None, "buy_date": None, "sell_date": None,
           "offset": None, "where": [], "picks": [], "themes": None, "checked": [],
           "note": ""}
    if date not in trade_dates:
        out["note"] = "交易日历缺少 %s" % date
        return out
    ti = trade_dates.index(date)
    hit_date = None
    for k in range(0, min(lookback, ti) + 1):
        d = trade_dates[ti - k]
        try:
            r = reco_of(d, refresh=refresh)
        except Exception as e:
            out["checked"].append({"date": d, "err": str(e)[:120]})
            continue
        lines = (r.get("codes") or {}).get(code)
        src = "推送正文" if lines else None
        if not lines:
            _lg = _ledger_lines(d, code)
            if _lg:
                lines, src = _lg, "推荐台账"
        out["checked"].append({"date": d, "in": bool(lines), "src": src})
        if lines and hit_date is None:
            hit_date, off = d, k
            out.update({"hit": True, "signal": d, "offset": k, "source": src,
                        "where": lines[:3], "themes": r.get("themes"),
                        "picks": [p for p in (r.get("picks") or []) if str(p.get("code")) == code],
                        "cache_stale": r.get("cache_stale")})
            _cal = _trade_dates(None) or []
            if d in _cal:
                ri = _cal.index(d)
                out["buy_date"] = _cal[ri + 1] if ri + 1 < len(_cal) else _roll_workday(d, 1) + "（推算）"
                out["sell_date"] = _cal[ri + 3] if ri + 3 < len(_cal) else _roll_workday(d, 3) + "（推算）"
            else:
                ri = trade_dates.index(d)
                out["buy_date"] = trade_dates[ri + 1] if ri + 1 < len(trade_dates) else "T+1（行情未到）"
                out["sell_date"] = trade_dates[ri + 3] if ri + 3 < len(trade_dates) else "T+3（行情未到）"
    if out["hit"]:
        out["note"] = ("今日推送正文出现 → 明日(T+1)开盘买，%s 收盘卖" % out["sell_date"]) if out["offset"] == 0 \
            else "T+%d 窗口内（E12 合理买点·非最优）｜卖点 %s 收盘" % (out["offset"], out["sell_date"])
    else:
        out["note"] = "近%d交易日行业趋势推送正文未出现" % lookback
    return out


# 已知休市日（仅列可确定的；其余法定节假日待交易所日历公布后补充）
_KNOWN_HOLIDAYS = {"2027-01-01"}


def _roll_workday(d, n):
    """日历未收录未来交易日时的兜底：跳过周末与已知休市日推算第 n 个交易日。"""
    import datetime
    dt = datetime.date.fromisoformat(str(d)[:10])
    step = 0
    while step < n:
        dt += datetime.timedelta(days=1)
        if dt.weekday() < 5 and dt.isoformat() not in _KNOWN_HOLIDAYS:
            step += 1
    return dt.isoformat()


def _ledger_lines(date, code):
    """兜底：推送正文缓存缺失/为空时，读行业趋势真实推送台账 picks_ledger.json。

    （2027-01-02 补：12-25 等日期正文缓存重建后为空，但台账与 last_push 均确证当日推荐过。）"""
    try:
        with open(os.path.join(IT_DIR, "state", "picks_ledger.json"), encoding="utf-8") as fh:
            led = json.load(fh)
        rows = led.get(str(date)) or []
        out = []
        for p in rows:
            if str(p.get("code")) == str(code):
                out.append("台账：%s(%s) %s 推荐日 %s · 基准收盘 %s" % (
                    p.get("name", ""), p.get("code", ""), p.get("theme", ""),
                    p.get("base_date", date), p.get("base_close", "")))
        return out
    except Exception:
        return []


def _trade_dates(date=None):
    """交易日列表：优先全市场日线库（最新），并合并概念指数缓存与已生成正文缓存的日期。

    概念指数缓存会停更（见 2026-12-31 缓存停更修复），若只用它会缺最新交易日，
    导致「交易日历缺少当日」误判不命中（2027-01-01 修复）。"""
    ds = set()
    try:
        import market_store as _ms
        for d in _ms.MarketStore()._dates():
            ds.add(str(d)[:10])
    except Exception:
        pass
    try:
        import gzip
        with gzip.open(os.path.join(IT_DIR, "concept_index_cache.json.gz"), "rt", encoding="utf-8") as f:
            cache = json.load(f)
        for v in cache.values():
            for b in (v.get("bars") or []):
                s = str(b.get("d", ""))[:10]
                if len(s) >= 8 and s[:8].isdigit():
                    ds.add(s[:4] + "-" + s[4:6] + "-" + s[6:8] if "-" not in s[:8] else s)
    except Exception:
        pass
    try:
        for fn in os.listdir(CACHE_DIR):
            if fn.endswith(".json") and len(fn) == 15:
                ds.add(fn[:10])
    except Exception:
        pass
    ds = sorted(ds if date is None else (d for d in ds if d <= str(date)))
    return ds


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("date", nargs="?", default=None)
    ap.add_argument("--lookback", type=int, default=3)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--text", action="store_true", help="打印当日推送正文")
    a = ap.parse_args()
    d = a.date
    if not d:
        ds = _trade_dates("2099-12-31")
        d = ds[-1] if ds else ""
    if a.text:
        print(reco_of(d, refresh=a.refresh).get("text", ""))
        return 0
    from common.kit import ModelContext
    ctx = ModelContext("powei")
    bars = sorted(ctx.kline(str(a.code).zfill(6), count=260), key=lambda b: b.get("date", ""))
    dates = [str(b["date"]) for b in bars if str(b["date"]) <= d]
    r = check(a.code, d, a.lookback, trade_dates=dates, refresh=a.refresh)
    print("🏭 行业趋势推荐核查 | %s @ %s" % (a.code, d))
    if r["hit"]:
        print("  🟢 命中：推荐日 %s（T+%d）｜买点 %s 开盘 → 卖点 %s 收盘" % (
            r["signal"], r["offset"], r["buy_date"], r["sell_date"]))
        for x in r["where"]:
            print("     正文：%s" % x)
    else:
        print("  ⚪ 未命中：%s" % r["note"])
    for c in r["checked"]:
        print("     检查 %s → %s" % (c["date"], "出现" if c.get("in") else (c.get("err") or "无")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
