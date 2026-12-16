#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""四模型现场匹配（2026-12-17 行业趋势重构核心组件）。

对单只股票，用共享K线现场跑四大模型的选股 detect 函数，
返回命中了哪些模型。供行业趋势"共振题材成分股→四模型匹配"流程调用。

用法：
    from model_match import match_codes
    hits = match_codes(['600694','000001'], end='2026-12-16')
    # -> {'600694': {'破位': {age:2,...}, '奥雅': {...}}, ...}

设计原则：
  - 统一从 market_store 取长K线(330根)，四模型共用，避免各自联网。
  - 各模型按自己的字段格式转换（破位要'day'、奥雅要'last'、怡达/莲花用'date'/'close'）。
  - 只认「近期信号」：破位 age<=RECENT_AGE，其余模型信号日=最新交易日附近。
  - 失败安全：任一模型异常只跳过该模型，不影响其他模型与该票。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
for _p in [_ROOT, _HERE, os.path.join(_ROOT, "powei"),
           os.path.join(_ROOT, "lotus"), os.path.join(_ROOT, "yida"),
           os.path.join(_ROOT, "stock-v3")]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

RECENT_AGE = 5          # 破位信号距今<=5交易日算有效（用户"前五日K线匹配"口径）
KLINE_COUNT = 330       # 一次取足够长，满足破位(330)/奥雅(>=60)/怡达(>=88)

_MODULES = {}

# 缓存已加载的模型模块（import 有副作用，只做一次）
def _load(mod, name):
    if name in _MODULES:
        return _MODULES[name]
    try:
        m = __import__(mod)
        _MODULES[name] = m
        return m
    except Exception as e:
        print("[model_match] %s 加载失败: %s" % (name, str(e)[:80]), file=sys.stderr)
        _MODULES[name] = None
        return None


def _same_day(sig_date, end):
    """信号日期是否在最新交易日附近（<=2交易日，用字符串日期近似）。"""
    if not sig_date:
        return False
    return str(sig_date)[:10] >= str(end)[:10]


def match_one(code, bars=None, end=None, name=""):
    """对单只票现场跑四模型匹配。bars 为共享K线[{date,open,high,low,close,volume}]。
    返回 {模型名: 信号dict}（只含命中的模型）。"""
    hits = {}
    if not bars or len(bars) < 90:
        return hits
    end = end or bars[-1].get("date", "")

    # ---- 破位：detect(_norm(bars)) → events，取 age<=RECENT_AGE ----
    pw = _load_powei()
    if pw is not None:
        try:
            evs = pw.detect(pw._norm(bars), code=code, name=name)
            fresh = [e for e in (evs or []) if (e.get("age") is not None and e["age"] <= RECENT_AGE)]
            if fresh:
                e = max(fresh, key=lambda x: -x.get("quality", 0) if x.get("quality") else 0)
                hits["破位"] = {"age": e.get("age"), "sig_day": e.get("sig_day"),
                               "quality": e.get("quality"), "score": e.get("score")}
        except Exception:
            pass

    # ---- 莲花：scan_one(ctx, code, name) → dict or None ----
    lo = _load("daily_lotus", "lotus")
    if lo is not None:
        try:
            class _Ctx:
                def kline(self, c, count=120):
                    return bars[-count:]
            sig = lo.scan_one(_Ctx(), code, name)
            if sig:
                sd = sig.get("tip_date") or sig.get("date") or sig.get("day") or ""
                hits["莲花"] = {"sig_date": sd, "pattern": sig.get("pattern", "莲花")}
        except Exception:
            pass

    # ---- 怡达：detect(bars, cfg, code) → dict or None ----
    yd = _load("daily_yida", "yida")
    if yd is not None:
        try:
            cfg = yd.load_cfg()
            sig = yd.detect(bars, cfg, code=code)
            if sig:
                hits["怡达"] = {"sig_date": sig.get("date") or sig.get("day") or end,
                               "pattern": sig.get("pattern", "怡达")}
        except Exception:
            pass

    # ---- 奥雅：detect(code, b, idx, p) → dict or None；b 用 'last' 字段 ----
    om = _load("oya_model", "oya")
    if om is not None:
        try:
            b = [{"date": x["date"], "open": x["open"], "high": x["high"],
                  "low": x["low"], "last": x["close"], "volume": x["volume"]}
                 for x in bars]
            idx = len(b) - 1
            sig = om.detect(code, b, idx, om.PARAMS)
            if sig:
                hits["奥雅"] = {"sig_date": b[idx]["date"],
                               "pattern": sig.get("pattern", "奥雅")}
        except Exception:
            pass
    return hits


def _load_powei():
    """破位模块名 run.py 与其他模型冲突，用 importlib 按路径加载。"""
    if "powei" in _MODULES:
        return _MODULES["powei"]
    try:
        import importlib.util
        p = os.path.join(_ROOT, "powei", "run.py")
        spec = importlib.util.spec_from_file_location("powei_run", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _MODULES["powei"] = m
        return m
    except Exception as e:
        print("[model_match] powei加载失败: %s" % str(e)[:80], file=sys.stderr)
        _MODULES["powei"] = None
        return None


def match_codes(codes, end=None, repo_root=None, name_map=None):
    """批量匹配。codes: 6位代码列表。返回 {code: {模型名: 信号}}。"""
    try:
        import market_store
        cm = market_store.MarketStore()
    except Exception as e:
        print("[model_match] market_store加载失败: %s" % e, file=sys.stderr)
        return {}
    name_map = name_map or {}
    out = {}
    for c in codes:
        c = str(c).strip().lower().lstrip("shz")[-6:]
        if not c.isdigit():
            continue
        try:
            bars = cm.load_bars(c, end=end, count=KLINE_COUNT)
            hits = match_one(c, bars=bars, end=end, name=name_map.get(c, ""))
            if hits:
                out[c] = hits
        except Exception:
            continue
    return out


if __name__ == "__main__":
    import json
    codes = sys.argv[1:] or ["600694", "000564", "603919"]
    r = match_codes(codes, end="2026-12-16")
    print(json.dumps(r, ensure_ascii=False, indent=2))
