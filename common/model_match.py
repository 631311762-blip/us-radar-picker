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


FRESH_DAYS = 5   # 四模型统一：信号日须在基准日往前5个交易日内（2026-12-17 用户定稿）


def _fresh_ok(sig_date, trade_dates):
    """信号日期是否在最近 FRESH_DAYS 个交易日内。trade_dates 为升序交易日列表。
    信号日须>=倒数第(FRESH_DAYS+1)个交易日；日期缺失/格式异常时保守返回 False。"""
    if not sig_date or not trade_dates:
        return False
    sd = str(sig_date)[:10]
    cutoff = trade_dates[-(FRESH_DAYS + 1)] if len(trade_dates) > FRESH_DAYS else trade_dates[0]
    return sd >= cutoff


def match_one(code, bars=None, end=None, name=""):
    """对单只票现场跑四模型匹配。bars 为共享K线[{date,open,high,low,close,volume}]。
    返回 {模型名: 信号dict}（只含命中的模型）。四模型信号统一卡最近5交易日新鲜度。"""
    hits = {}
    if not bars or len(bars) < 90:
        return hits
    end = end or bars[-1].get("date", "")
    trade_dates = [x["date"] for x in bars]   # 升序交易日，用于统一新鲜度判定

    # ---- 破位：detect_confirmed 3日确认主榜（2026-12-19 升级）----
    # 主榜口径已由旧单日 detect 切换为 detect_confirmed：S=T+3确认日，取更
    # 新确认日的命中事件（age=距最新交易日），不再用旧 detect 事件直接命中。
    pw = _load_powei()
    if pw is not None:
        try:
            nb = pw._norm(bars)
            evs = pw.detect(nb, code=code, name=name)
            confirmed = []
            for _s in range(max(0, len(nb) - 1 - RECENT_AGE), len(nb)):
                ce = pw.detect_confirmed(nb, code=code, name=name,
                                         s_idx=_s, events=evs if _s == len(nb) - 1 else None)
                if ce:
                    ce["age"] = (len(nb) - 1) - _s
                    confirmed.append(ce)
            fresh = [e for e in confirmed if _fresh_ok(e.get("sig_day"), trade_dates)]
            if fresh:
                e = min(fresh, key=lambda x: x.get("age", 99))
                hits["破位"] = {"age": e.get("age"), "sig_day": e.get("sig_day"),
                               "conf_branch": e.get("conf_branch"), "score": e.get("score")}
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
                if _fresh_ok(sd, trade_dates):
                    hits["莲花"] = {"sig_date": sd, "pattern": sig.get("pattern", "莲花")}
        except Exception:
            pass

    # ---- 怡达：detect_confirmed 3日确认主榜（2026-12-19 升级）----
    yd = _load("daily_yida", "yida")
    if yd is not None:
        try:
            cfg = yd.load_cfg()
            sig = yd.detect_confirmed(bars, cfg, code=code)
            if sig:
                # detect_confirmed 的 signal 已是确认日 S；confirm_T 为原始 T 日。
                sd = sig.get("signal") or sig.get("confirm_S") or ""
                if _fresh_ok(sd, trade_dates):
                    hits["怡达"] = {"sig_date": sd, "confirm_T": sig.get("confirm_T"),
                                   "conf_branch": sig.get("confirm_branch"),
                                   "pattern": sig.get("pattern", "怡达")}
        except Exception:
            pass

    # ---- 奥雅：detect_confirmed 3日确认主榜（2026-12-19 升级）----
    om = _load("oya_model", "oya")
    if om is not None:
        try:
            b = [{"date": x["date"], "open": x["open"], "high": x["high"],
                  "low": x["low"], "last": x["close"], "volume": x["volume"]}
                 for x in bars]
            idx = len(b) - 1
            sig = om.detect_confirmed(code, b, idx, om.PARAMS)
            if sig:
                sd = sig.get("conf_S_date") or b[idx]["date"]   # 确认日 S
                if _fresh_ok(sd, trade_dates):
                    hits["奥雅"] = {"sig_date": sd, "conf_T_date": sig.get("conf_T_date"),
                                   "conf_branch": sig.get("conf_branch"),
                                   "pattern": sig.get("pattern", "奥雅")}
        except Exception:
            pass
    return hits


def _load_powei():
    """破位模块名 run.py 与其他模型冲突，用 importlib 按路径加载。
    只读模式：设 POWEI_READONLY=1 防止 import 回写 powei/params.json（2026-12-17）。"""
    if "powei" in _MODULES:
        return _MODULES["powei"]
    try:
        import importlib.util
        _old = os.environ.get("POWEI_READONLY", "")
        os.environ["POWEI_READONLY"] = "1"
        try:
            p = os.path.join(_ROOT, "powei", "run.py")
            spec = importlib.util.spec_from_file_location("powei_run", p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
        finally:
            if _old:
                os.environ["POWEI_READONLY"] = _old
            else:
                os.environ.pop("POWEI_READONLY", None)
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
