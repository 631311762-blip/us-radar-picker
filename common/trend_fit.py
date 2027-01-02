# -*- coding: utf-8 -*-
"""行业趋势拟合：把行业趋势模型的研判结论并入个股买卖决策。

用户 2027-01-02：行业趋势不再作为选股入口，但它的研判要体现在买卖策略里。
行业趋势自身的结论落在两处（都在本地，不联网）：

  industry_trend/state/last_push.txt      当日推送正文 → 【题材榜】段落
                                          每个题材带启动形态（渐进/脉冲）、5日涨幅、上涨天数，
                                          以及题材下龙头股的超额/量比/前置池/追高提示
  industry_trend/state/picks_ledger.json  推荐台账 {日期: [{code, theme, ...}]}

本模块只做两件事：
  fit(code, theme, date)   该股/该题材在行业趋势当日是否被认可
  board(date)              当日题材榜 {题材: 描述}
"""
import json
import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(BASE_DIR)
TREND_DIR = os.path.join(REPO_DIR, "industry_trend", "state")
LAST_PUSH = os.path.join(TREND_DIR, "last_push.txt")
LAST_JUDGE = os.path.join(TREND_DIR, "last_judge.txt")
LEDGER = os.path.join(TREND_DIR, "picks_ledger.json")

# 题材榜行：  · 📈渐进 数字水印 5日+7.3%·3/5天涨
_BOARD_RE = re.compile(
    r"·\s*(?:📈|📉|🔥|➡️)?\s*(渐进|脉冲|启动|共振)?\s*(\S+)\s+([^\n]*)")
_DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
_CACHE = {}


def _read_last_push():
    """优先读当日研判（last_judge.txt），回退已推送正文（last_push.txt）。

    2027-01-02：静默期/本地研判不推送时 last_push.txt 不更新，题材榜会停在旧日期，
    观察池共振因此匹配不到任何题材。研判文本每次运行都落盘，按正文日期择优。
    """
    best, best_date = "", ""
    for path in (LAST_JUDGE, LAST_PUSH):
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except Exception:
            continue
        d = _push_date(text)
        # 同日时保留先读的（研判），严格更新才覆盖，避免旧推送正文盖掉新研判
        if not best or (d and d > (best_date or "")):
            best, best_date = text, d
    return best


def _push_date(text):
    m = _DATE_RE.search(text or "")
    return m.group(1) if m else ""


def board(date=None):
    """当日题材榜 {题材: {form, desc}}；仅当正文日期与 date 一致时返回。"""
    key = ("board", date)
    if key in _CACHE:
        return _CACHE[key]
    text = _read_last_push()
    if not text:
        _CACHE[key] = {}
        return {}
    pushed = _push_date(text)
    if date and pushed and pushed != date:
        _CACHE[key] = {}
        return {}
    # 只取【题材榜】到下一个分隔/空推荐之间
    start = text.find("【题材榜】")
    if start < 0:
        _CACHE[key] = {}
        return {}
    seg = text[start:]
    out = {}
    for line in seg.splitlines():
        s = line.strip()
        # 2027-01-02：原实现按「②无达标龙头」整段截断，而该行紧跟在最后一个题材
        #   之后（无机推时尤其如此），会把第 2、3 个题材一起切掉。改为逐行扫描，
        #   遇到推荐段/无推荐行才停。
        if s.startswith("②") or s.startswith("⭐"):
            break
        # 题材行形如「· 📈渐进 数字水印 5日+7.3%·3/5天涨」；
        # 股票行是「1. 天融信(002212) ｜ 龙头·超额…」，靠行首区分
        if not s.startswith("·"):
            continue
        m = _BOARD_RE.search(s)
        if not m:
            continue
        form, theme, desc = m.group(1) or "", m.group(2), (m.group(3) or "").strip()
        if not theme or "(" in theme or any(ch in theme for ch in "+%｜·"):
            continue
        out[theme] = {"form": form, "desc": desc[:60]}
    _CACHE[key] = out
    return out


def _ledger():
    if "ledger" not in _CACHE:
        try:
            with open(LEDGER, encoding="utf-8") as fh:
                data = json.load(fh)
            _CACHE["ledger"] = data if isinstance(data, dict) else {}
        except Exception:
            _CACHE["ledger"] = {}
    return _CACHE["ledger"]


def picked(code, date=None, days=5):
    """该股是否在行业趋势近 days 个台账日被推荐过。"""
    led = _ledger()
    if not led:
        return None
    dates = sorted(led)
    if date:
        dates = [d for d in dates if d <= date][-days:]
    for d in reversed(dates):
        for row in led.get(d) or []:
            if str(row.get("code")) == str(code):
                return {"date": d, "theme": row.get("theme") or "",
                        "name": row.get("name") or ""}
    return None


def fit(code, theme=None, date=None):
    """综合判定：该股/其题材在行业趋势当日是否被认可。

    返回 {level, board, pick, text}
      level: both（题材在榜且个股被推荐）/ board（题材在榜）/ pick（个股被推荐过）/ none
    """
    card = board(date)
    hit = (card.get(theme) if theme else None) or None
    pk = picked(code, date=date)
    if hit and pk:
        level = "both"
    elif hit:
        level = "board"
    elif pk:
        level = "pick"
    else:
        level = "none"
    text = ""
    if hit:
        form = hit.get("form") or ""
        text = "行业趋势✓题材在榜%s %s" % (("(" + form + ")") if form else "",
                                   hit.get("desc") or "")
    if pk and not hit:
        text = "行业趋势✓该股 %s 已被推荐(%s)" % (pk["date"][5:], pk.get("theme") or "")
    elif pk and hit:
        text += "｜该股 %s 亦被推荐" % pk["date"][5:]
    return {"level": level, "board": hit, "pick": pk, "text": text.strip()}


def summary(date=None):
    """当日行业趋势题材榜摘要（供推送开头的行业趋势段）。"""
    card = board(date)
    if not card:
        return []
    rows = sorted(card.items(), key=lambda kv: kv[1].get("desc") or "")
    return ["%s（%s%s）" % (t, (v.get("form") or "") or "启动",
                           (" " + v["desc"]) if v.get("desc") else "")
            for t, v in rows[:6]]


if __name__ == "__main__":
    print("今日题材榜:", json.dumps(board("2026-12-31"), ensure_ascii=False))
    for c, t in (("002212", "数字水印"), ("300768", "数字水印"), ("000888", "自然景区")):
        print(c, t, "->", json.dumps(fit(c, t, "2026-12-31"), ensure_ascii=False))
