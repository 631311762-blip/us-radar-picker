# -*- coding: utf-8 -*-
"""题材决策卡：把「题材」从标签升级为买卖决策依据。

用户 2027-01-02 定稿：行业趋势不再作为选股入口，改为个股买卖决策的关键一栏。
每只推荐股附带三段题材信息：

  1) 题材背景与启动状态
     - 广泛度：题材内上涨占比、涨停家数、成分数
     - 持续性：近 5 日上涨天数、5 日/20 日涨幅、排名
     - K线趋势：题材等权指数的实体、量比、均线位置
     - 前置层：实体 ≥4% 且 当日量 ≥ 前3日均量×1.3（吸收行业趋势 big_yang 口径）
     - 是否龙头：个股在题材中的位置（龙头/领涨/跟风）
  2) 题材龙头股与近期表现（含是否可买：涨停/连板）
  3) 历史季节性：该题材在当月的历年表现（评分/均值/胜率/样本年数）

数据来源全部本地：
  common/state/themes/daily.json.gz            题材当日行情、广度、动态龙头
  common/state/themes/membership.json.gz       题材成分（用于自建等权指数历史）
  common/state/market_daily                    全市场日线（算指数历史/量比/均线）
  common/state/themes/narrative.json           题材事件叙事（可选）
  industry_trend/concept_seasonality.json      题材月度季节性（长样本）
"""
import datetime
import gzip
import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(BASE_DIR)
STATE_DIR = os.path.join(BASE_DIR, "state")
THEME_DIR = os.path.join(STATE_DIR, "themes")
NARRATIVE_JSON = os.path.join(THEME_DIR, "narrative.json")
SEASON_JSON = os.path.join(REPO_DIR, "industry_trend", "concept_seasonality.json")

# 前置层门槛（与行业趋势 big_yang 口径一致，作为"题材已启动"的确认）
PRE_BODY = 4.0        # 题材指数实体 ≥ 4%
PRE_VOL_MULT = 1.3    # 当日量 ≥ 前3日均量 × 1.3
HIST_DAYS = 45        # 题材指数回看日历天数（覆盖 20 日均线与 5 日持续性）

_CACHE = {}


def _load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default if default is not None else {}


def _load_gz(path, default=None):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default if default is not None else {}


def _norm_code(code):
    text = str(code or "").strip()
    if text.startswith(("sh", "sz", "bj")):
        text = text[2:]
    text = text.zfill(6)
    return text if text.isdigit() and len(text) == 6 else ""


def _store():
    if "store" not in _CACHE:
        try:
            import market_store as ms
            _CACHE["store"] = ms.MarketStore()
        except Exception:
            _CACHE["store"] = None
    return _CACHE["store"]


def _theme_store():
    if "ts" not in _CACHE:
        try:
            import theme_store as ts
            _CACHE["ts"] = ts
        except Exception:
            _CACHE["ts"] = None
    return _CACHE["ts"]


# ------------------------------------------------------------------ 题材指数
def theme_bars(theme, date=None, days=HIST_DAYS):
    """题材等权指数 OHLCV（按成分股相对前收的等权平均合成）。

    返回 [{d,o,h,l,c,v}]，严格只用 ≤date 的数据。失败返回 []。
    """
    ts = _theme_store()
    store = _store()
    if ts is None or store is None:
        return []
    key = ("bars", theme, date, days)
    if key in _CACHE:
        return _CACHE[key]
    members = ts.theme_members().get(theme) or {}
    codes = members.get("codes") or []
    if len(codes) < 3:
        _CACHE[key] = []
        return []
    target = date or datetime.datetime.now().strftime("%Y-%m-%d")
    start = (datetime.datetime.strptime(target, "%Y-%m-%d")
             - datetime.timedelta(days=days + 30)).strftime("%Y-%m-%d")
    many = store.load_many(codes, start=start, count=days)
    by_date = {}
    for code, seq in many.items():
        for b in seq:
            if b.get("date", "") > target:
                continue
            by_date.setdefault(b["date"], {})[code] = b
    out = []
    prev_close = {}
    nav = 1.0
    for d in sorted(by_date):
        rows = by_date[d]
        ro, rh, rl, rc, vol = [], [], [], [], 0.0
        for code, b in rows.items():
            pc = prev_close.get(code)
            try:
                c = float(b["close"])
            except (TypeError, ValueError, KeyError):
                continue
            if c <= 0:
                continue
            if pc and pc > 0:
                ro.append(float(b.get("open", c)) / pc - 1)
                rh.append(float(b.get("high", c)) / pc - 1)
                rl.append(float(b.get("low", c)) / pc - 1)
                rc.append(c / pc - 1)
                vol += float(b.get("volume", 0) or 0)
        for code, b in rows.items():
            try:
                prev_close[code] = float(b["close"])
            except (TypeError, ValueError, KeyError):
                pass
        if len(rc) < 3:
            continue
        prev_nav = nav
        nav = nav * (1 + sum(rc) / len(rc))
        out.append({
            "d": d, "o": prev_nav * (1 + sum(ro) / len(ro)),
            "h": prev_nav * (1 + sum(rh) / len(rh)),
            "l": prev_nav * (1 + sum(rl) / len(rl)),
            "c": nav, "v": vol, "n": len(rc),
        })
    _CACHE[key] = out
    return out


def _ma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def _hist_metrics(theme, date=None):
    """题材指数近期量价与均线状态。"""
    bars = theme_bars(theme, date=date)
    if len(bars) < 6:
        return {}
    c = [b["c"] for b in bars]
    o = [b["o"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    v = [b["v"] for b in bars]
    last = bars[-1]
    body = (last["c"] - last["o"]) / last["o"] * 100 if last["o"] > 0 else None
    v3 = [x for x in v[-4:-1] if x > 0]
    vr = (v[-1] / (sum(v3) / len(v3))) if v3 and v[-1] > 0 else None
    ma5, ma10, ma20 = _ma(c, 5), _ma(c, 10), _ma(c, 20)
    up5 = sum(1 for i in range(len(c) - 5, len(c)) if c[i] > c[i - 1])
    return {
        "body": round(body, 2) if body is not None else None,
        "vol_ratio": round(vr, 2) if vr else None,
        "pct5_self": round((c[-1] / c[-6] - 1) * 100, 2) if len(c) >= 6 else None,
        "pct20_self": round((c[-1] / c[-21] - 1) * 100, 2) if len(c) >= 21 else None,
        "up5": up5,
        "ma_bull": bool(ma5 and ma10 and ma20 and ma5 > ma10 > ma20),
        "dist_ma20": round((c[-1] / ma20 - 1) * 100, 2) if ma20 else None,
        "dist_hi20": round((c[-1] / max(h[-21:]) - 1) * 100, 2) if len(h) >= 21 else None,
        "close_pos": round((c[-1] - l[-1]) / max(h[-1] - l[-1], 1e-9) * 100, 1),
        "pre_ok": bool(body is not None and vr is not None
                       and body >= PRE_BODY and vr >= PRE_VOL_MULT),
        "pre_recent": _pre_recent(bars),
        # 渐进式启动：连续小阳推进，单日实体不足 4% 但累计已强
        "prog_ok": bool(len(c) >= 6 and (c[-1] / c[-6] - 1) * 100 >= 5.0
                        and up5 >= 3),
    }


def _pre_recent(bars, lookback=3):
    """近 lookback 日内最近一次满足前置层的日期（持续性题材当日量比会回落）。"""
    for k in range(1, min(lookback, len(bars) - 4) + 1):
        i = len(bars) - k
        row = bars[i]
        o, c = row["o"], row["c"]
        if o <= 0:
            continue
        body = (c - o) / o * 100
        vs = [b["v"] for b in bars[max(0, i - 3):i] if b["v"] > 0]
        vr = (row["v"] / (sum(vs) / len(vs))) if vs and row["v"] > 0 else None
        if body >= PRE_BODY and vr and vr >= PRE_VOL_MULT:
            return {"date": row["d"], "days": k, "body": round(body, 2),
                    "vol_ratio": round(vr, 2)}
    return None


# ------------------------------------------------------------------ 季节性
_SEASON_ALIAS = {
    "pcb": "印制电路板", "topcon电池": "topcon电池", "hjt电池": "hjt电池",
    "wifi6": "wifi", "5g": "5g概念", "6g": "6g概念",
}


def _norm_theme(name):
    """题材名归一化：去后缀/去括号/小写，用于跨库（同花顺季节性 ↔ 东财题材）匹配。"""
    text = str(name or "").strip().lower()
    for ch in (" ", "\u3000", "（", "）", "(", ")"):
        text = text.replace(ch, "")
    for suf in ("概念", "板块", "指数", "Ⅲ", "Ⅱ"):
        if text.endswith(suf.lower()) and len(text) > len(suf) + 1:
            text = text[: -len(suf)]
    return _SEASON_ALIAS.get(text, text)


def _season_map():
    """返回 {month: {归一化名: row}}；保留原名便于展示。"""
    if "season" not in _CACHE:
        data = _load_json(SEASON_JSON, {})
        top = data.get("season_top") or {}
        idx = {}
        for m, rows in top.items():
            table = {}
            for i, r in enumerate(rows, 1):
                key = _norm_theme(r.get("题材"))
                if key and key not in table:
                    table[key] = dict(r, rank=i, total=len(rows))
            idx[m] = table
        _CACHE["season"] = idx
    return _CACHE["season"]


def season_of(theme, month=None):
    """该题材在当月的历年季节性：排名/评分/均值/胜率/样本年数（名字做归一化匹配）。"""
    month = month or datetime.datetime.now().month
    table = _season_map().get(str(month)) or {}
    r = table.get(_norm_theme(theme))
    if not r:
        return None
    return {"month": month, "rank": r["rank"], "total": r["total"],
            "score": r.get("评分"), "avg": r.get("均值"),
            "win": r.get("胜率"), "years": r.get("样本")}


# ------------------------------------------------------------------ 决策卡
def _trend_fit(code, theme, date, names=None):
    """行业趋势研判是否认可该股/该题材。

    先按主题材匹配，再退到该股所属全部题材（主题材按热度选，
    可能不是行业趋势当日在榜的那个，如天融信主流题材是 VPN、
    但行业趋势在榜的是数字水印）。
    """
    try:
        import trend_fit as tf
    except Exception:
        return None
    try:
        res = tf.fit(code, theme=theme, date=date)
        if res.get("level") in ("both", "board"):
            return res
        for n in (names or []):
            if n == theme:
                continue
            alt = tf.fit(code, theme=n, date=date)
            if alt.get("level") in ("both", "board"):
                alt["matched_theme"] = n
                return alt
        return res
    except Exception:
        return None


def _narrative_map():
    if "narr" not in _CACHE:
        _CACHE["narr"] = _load_json(NARRATIVE_JSON, {})
    return _CACHE["narr"]


def _limit_pct(code):
    if code.startswith(("30", "68")):
        return 19.5
    if code.startswith(("8", "4", "92")):
        return 29.5
    return 9.5


def stock_pre(code, date=None):
    """个股自身的前置层状态：实体 ≥4% 且 当日量 ≥ 前3日均量×1.3。"""
    store = _store()
    code = _norm_code(code)
    if store is None or not code:
        return {}
    key = ("spre", code, date)
    if key in _CACHE:
        return _CACHE[key]
    target = date or datetime.datetime.now().strftime("%Y-%m-%d")
    start = (datetime.datetime.strptime(target, "%Y-%m-%d")
             - datetime.timedelta(days=45)).strftime("%Y-%m-%d")
    seq = (store.load_many([code], start=start, count=20).get(code) or [])
    seq = [b for b in seq if b.get("date", "") <= target]
    out = {}
    if len(seq) >= 5:
        last = seq[-1]
        try:
            o, c = float(last["open"]), float(last["close"])
            v = [float(b.get("volume", 0) or 0) for b in seq[-4:-1]]
            v = [x for x in v if x > 0]
            body = (c - o) / o * 100 if o > 0 else None
            vr = (float(last.get("volume", 0)) / (sum(v) / len(v))) if v and v else None
            out = {"body": round(body, 2) if body is not None else None,
                   "vol_ratio": round(vr, 2) if vr else None,
                   "pre_ok": bool(body is not None and vr is not None
                                  and body >= PRE_BODY and vr >= PRE_VOL_MULT)}
        except (TypeError, ValueError, KeyError):
            out = {}
    _CACHE[key] = out
    return out


def _season_candidates(names, month):
    """在该股所属题材里找当月季节性最好的一个（用于提示"顺季节性"）。"""
    best = None
    for n in names:
        s = season_of(n, month=month)
        if not s:
            continue
        if s.get("rank", 999) <= 25 and (s.get("win") or 0) >= 60:
            if best is None or s["rank"] < best["rank"]:
                best = dict(s, theme=n)
    return best


def _pick_theme(code, names, themes, info):
    """主题材选择：优先「该股本身是龙头」的题材，其次热度最高。

    只按 hot 排序会选到与该股主营关联弱的高热题材（如轴承股被归到人工智能），
    导致"是否龙头/龙头股"栏整体错位，故先按龙头身份筛一轮。
    """
    pool = [(n, themes[n]) for n in names if n in themes]
    if not pool:
        return "", None
    lead = []
    for n, rec in pool:
        dyn = (rec.get("leaders") or [])
        if dyn and _norm_code(dyn[0].get("code")) == code:
            lead.append((n, rec))
        elif code in {_norm_code(x.get("code")) for x in (rec.get("ths_leaders") or [])}:
            lead.append((n, rec))
    src = lead or pool
    src.sort(key=lambda kv: kv[1].get("hot", 0), reverse=True)
    return src[0][0], src[0][1]


def build(code, date=None, theme=None):
    """生成单只股票的题材决策卡；任何环节失败都降级，不抛异常。"""
    code = _norm_code(code)
    ts = _theme_store()
    empty = {"code": code, "theme": "", "ok": False}
    if not code or ts is None:
        return empty
    daily = ts.load_daily()
    themes = daily.get("themes") or {}
    try:
        info = ts.match(code, date=date)
    except Exception:
        info = {}
    names = (ts.load_membership().get("stock_themes") or {}).get(code) or []
    if theme:
        best, rec = theme, themes.get(theme)
    else:
        best, rec = _pick_theme(code, names, themes, info)
    if not best or not rec:
        return empty
    hm = _hist_metrics(best, date=date)
    # 龙头身份按最终选定的题材重判，避免与 match 的 best_theme 不一致
    dyn = rec.get("leaders") or []
    is_leader = bool(dyn and _norm_code(dyn[0].get("code")) == code)
    if not is_leader and code in {_norm_code(x.get("code"))
                                  for x in (rec.get("ths_leaders") or [])}:
        is_leader = True
    # 季节性按「行情日期」的月份算：12-31 的行情归 12 月，而不是跨年后的 1 月
    quote_date = daily.get("date") or date
    try:
        month = int(str(quote_date)[5:7])
    except (TypeError, ValueError):
        month = datetime.datetime.now().month
    # 广度：当日题材内上涨占比 + 涨停家数（来自 theme_store 每日计算）
    card = {
        "code": code, "theme": best, "ok": True, "month": month,
        "quote_date": quote_date,
        "rank": rec.get("rank"), "total": daily.get("theme_count") or len(themes),
        "pct1": rec.get("pct1"), "pct5": rec.get("pct5"), "pct20": rec.get("pct20"),
        "up_ratio": rec.get("up_ratio"), "limit_up": rec.get("limit_up"),
        "count": rec.get("count"), "strong": rec.get("strong"),
        "leaders": (rec.get("leaders") or [])[:3],
        "is_leader": is_leader, "style": info.get("style"),
        "stock_pct1": info.get("stock_pct1"),
        "narrative": _narrative_map().get(best),
        "season": season_of(best, month=month),
        "season_alt": _season_candidates(names, month),
        "trend_fit": _trend_fit(code, best, quote_date, names),
    }
    card.update(hm)
    card["pre_ok"] = bool(hm.get("pre_ok"))
    return card


def _fmt_pct(x, nd=1):
    return "—" if x is None else ("%+.*f%%" % (nd, x))


def _state_text(card):
    """题材启动状态：脉冲（前置层放量大阳）> 渐进（连续小阳）> 未启动。"""
    if card.get("pre_ok"):
        return "✓脉冲启动(当日放量阳线)"
    if card.get("pre_recent"):
        r = card["pre_recent"]
        return "✓脉冲启动(%d日前放量%s)" % (r["days"], _fmt_pct(r["body"]))
    if card.get("prog_ok"):
        return "✓渐进启动(5日%s·连涨%d/5)" % (_fmt_pct(card.get("pct5_self")),
                                         card.get("up5") or 0)
    return "✗未启动"


def render_lines(card, max_leader=2, with_narrative=True, brief=False):
    """渲染成推送用文本行。brief=True 只出 1 行（题材名/排名/广度/启动状态/身份）。"""
    if not card or not card.get("ok"):
        return []
    if brief:
        bits = ["第%s" % (card.get("rank") or "-")]
        if card.get("up_ratio") is not None:
            bits.append("广度%.0f%%" % card["up_ratio"])
        if card.get("limit_up"):
            bits.append("涨停%d" % card["limit_up"])
        st = _state_text(card)
        mark = "龙头" if card.get("is_leader") else (card.get("style") or "")
        tail = (" · %s" % mark) if mark else ""
        return ["题材 %s %s %s%s" % (card["theme"], " ".join(bits), st, tail)]
    lines = []
    # ① 题材背景与启动状态
    bits = ["第%s/%s" % (card.get("rank") or "-", card.get("total") or "-")]
    if card.get("up_ratio") is not None:
        bits.append("广度%.0f%%" % card["up_ratio"])
    if card.get("limit_up"):
        bits.append("涨停%d" % card["limit_up"])
    if card.get("pct5") is not None:
        bits.append("5日%s" % _fmt_pct(card["pct5"]))
    if card.get("body") is not None:
        seg = "实体%s" % _fmt_pct(card["body"])
        if card.get("vol_ratio"):
            seg += " 量比%.1f" % card["vol_ratio"]
        bits.append(seg)
    if card.get("up5") is not None:
        bits.append("连涨%d/5" % card["up5"])
    pre = _state_text(card)
    mark = "龙头" if card.get("is_leader") else (card.get("style") or "")
    head = "题材 %s（%s）%s" % (card["theme"], " · ".join(bits), pre)
    if mark:
        head += " · %s" % mark
    lines.append(head)
    # ② 龙头股与近期表现（附其自身是否达到前置层）
    if card.get("leaders"):
        segs = []
        for ld in card["leaders"][:max_leader]:
            c = _norm_code(ld.get("code"))
            p1 = ld.get("pct1")
            tag = ""
            if p1 is not None:
                tag = " %.1f%%" % p1
                if p1 >= _limit_pct(c):
                    tag += "涨停(不可买)"
                elif ld.get("streak"):
                    tag += " %d板" % ld["streak"]
            sp = stock_pre(c, date=card.get("quote_date"))
            if sp.get("pre_ok"):
                tag += " 前置层✓"
            segs.append("%s(%s)%s" % (ld.get("name") or "-", c, tag))
        lines.append("龙头 " + " · ".join(segs))
    # ③ 历史季节性（当月）；若该股另有季节性明显更优的题材，一并提示
    s = card.get("season")
    if s:
        lines.append("季节性 %d月 第%d/%d 评分%.1f 均值%s 胜率%s%% 样本%d年"
                     % (s["month"], s["rank"], s["total"], s.get("score") or 0,
                        _fmt_pct(s.get("avg")), s.get("win"), s.get("years") or 0))
    alt = card.get("season_alt")
    if alt and alt.get("theme") != card.get("theme"):
        lines.append("季节性顺风 %s：%d月 第%d/%d 胜率%s%% 均值%s（%d年）"
                     % (alt["theme"], alt["month"], alt["rank"], alt["total"],
                        alt.get("win"), _fmt_pct(alt.get("avg")),
                        alt.get("years") or 0))
    # ④ 行业趋势是否认可（题材在榜 / 个股已被推荐）
    tf = card.get("trend_fit") or {}
    if tf.get("text"):
        lines.append(tf["text"])
    # 叙事（有则加，控制长度）
    if with_narrative and card.get("narrative"):
        n = card["narrative"]
        why = (n.get("why_now") or n.get("trigger") or "").strip()
        broad = (n.get("breadth_desc") or "").strip()
        text = why[:88] + ("……" if len(why) > 88 else "")
        if broad:
            text += "｜广泛度：" + broad[:40] + ("…" if len(broad) > 40 else "")
        if text:
            lines.append("叙事 " + text)
    return lines


def text(code, date=None, theme=None):
    """快捷入口：直接返回多行文本（推送用）。"""
    return "\n".join(render_lines(build(code, date=date, theme=theme)))


if __name__ == "__main__":
    import sys
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    date = None
    for a in args:
        if len(a) == 10 and a[4] == "-":
            date = a
    codes = [a for a in args if a != date] or ["300721", "603069"]
    for c in codes:
        print("=" * 60)
        print("股票 %s @ %s" % (c, date or "latest"))
        print(text(c, date=date) or "（无题材信息）")
