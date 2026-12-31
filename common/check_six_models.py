#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_six_models.py —— 六大生产模型统一核查（2026-12-31 定稿）
================================================================================
【铁律】每次个股诊断/买前备查/持仓复核，必须跑全六模型，缺一不可：
  1. 怡达 V3.1-3日确认      daily_yida.detect_confirmed              S+1开盘买→S+3收盘卖
  2. 破位 V3-3日确认        run.detect + 3个 detect_*（共4函数）      S+1开盘买→S+3收盘卖
  3. 奥雅 V2.1-3日确认含强势延续 oya_model.detect_confirmed          S+1开盘买→S+3收盘卖
  4. 莲花 V4.3 双分支       daily_lotus.scan_one（含墓碑线/跌停拦截/B日量比≥1.1） T+1开盘买→T+3收盘卖
  5. 峨眉 V1.1             emei_model.detect_at                     T+1开盘买→T+5收盘卖
  6. 星环 V4a              xinghuan_model.detect_at                 T+1开盘买→T+3收盘卖

口径：全按扣费 0.16% 收盘口径；任一模型命中即「有信号」，六模型全无才判「无信号」。
严禁只跑其中 1~4 个就下「无模型信号」结论（防错 E6/E9）。

用法：
  python3 common/check_six_models.py 300339                         # 行情末日收盘核查
  python3 common/check_six_models.py 300339 2026-12-30              # 指定历史日严格回放
  python3 common/check_six_models.py 300339 2026-12-31 --intraday 32.84,33.40,32.78,33.23,5801
  python3 common/check_six_models.py 300339 --json                  # 机器可读输出
"""
import argparse
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _d in ["", "common", "yida", "powei", "stock-v3", "lotus", "emei", "xinghuan"]:
    sys.path.insert(0, os.path.join(REPO, _d))

from common.kit import ModelContext  # noqa: E402
import daily_yida as yida            # noqa: E402
import run as powei                  # noqa: E402
import oya_model as oya              # noqa: E402
import daily_lotus as lotus          # noqa: E402
import emei_model as emei            # noqa: E402
import xinghuan_model as xinghuan    # noqa: E402
import daily_emei as emei_daily      # noqa: E402

WINDOWS = {
    "怡达": "S+1开盘买→S+3收盘卖",
    "破位": "S+1开盘买→S+3收盘卖",
    "奥雅": "S+1开盘买→S+3收盘卖",
    "莲花": "T+1开盘买→T+3收盘卖",
    "峨眉": "T+1开盘买→T+5收盘卖",
    "星环": "T+1开盘买→T+3收盘卖",
}


class _BarsCtx:
    """让 scan_one 类接口读取指定（含盘中临时K线）的 bars。"""
    def __init__(self, base, bars):
        self._base = base
        self._bars = bars

    def kline(self, code, count=None, fallback=False):
        b = self._bars if count is None else self._bars[-count:]
        return list(b)

    def __getattr__(self, k):
        return getattr(self._base, k)


def _brief(rec, keys):
    if not rec:
        return None
    if isinstance(rec, dict):
        return {k: rec.get(k) for k in keys if k in rec}
    return str(rec)


def check(code, name="", target=None, intraday=None):
    code = str(code).zfill(6)
    ctx = ModelContext("powei")
    bars = sorted(ctx.kline(code, count=260), key=lambda b: b.get("date", ""))
    if not bars:
        return {"ok": False, "error": "无K线数据", "code": code}
    if intraday:
        o, h, l, c, v = intraday
        d = target or "2026-12-31"
        if bars[-1]["date"] == d:
            bars = bars[:-1]
        bars.append({"date": d, "open": o, "high": h, "low": l,
                     "close": c, "volume": v, "turnover": v * c})
    target = target or bars[-1]["date"]
    if target < bars[-1]["date"]:
        bars = [b for b in bars if b["date"] <= target]   # 严格回放：截断到目标日
    if not bars or bars[-1]["date"] != target:
        return {"ok": False, "error": "末日%s≠目标日%s（需补当日K线或--intraday）" % (bars[-1]["date"] if bars else "无", target),
                "code": code, "target": target}
    s = len(bars) - 1
    pctx = _BarsCtx(ctx, bars)
    out = {"ok": True, "code": code, "name": name, "target": target,
           "close": bars[-1]["close"], "models": {}, "windows": WINDOWS}

    # 1 怡达 V3.1
    r = yida.detect_confirmed(bars, code=code, s_idx=s)
    out["models"]["怡达"] = {"version": "V3.1-3日确认", "hit": bool(r),
                           "detail": _brief(r, ["signal", "confirm_T", "confirm_S", "confirm_branch", "buy"])}

    # 2 破位 V3（全 4 函数）
    pbars = powei._norm(bars)
    events = powei.detect(pbars, code=code, name=name)
    # detect 是基础事件池（历次破位事件仍在），仅近3日新事件算当前命中，避免历史旧事件误报
    latest_age = events[-1].get("age", 99) if events else None
    per = {"detect": {"hit": bool(events) and latest_age is not None and latest_age <= 3,
                      "n": len(events),
                      "latest": _brief(events[-1], ["sig_day", "age", "conf_S", "conf_branch"]) if events else None}}
    for fn in ["detect_confirmed", "detect_gapdown_washout", "detect_focus2"]:
        rr = getattr(powei, fn)(pbars, **({"code": code, "name": name, "s_idx": s} if fn == "detect_confirmed"
                                           else {"code": code, "name": name, "events": events}))
        per[fn] = {"hit": bool(rr), "detail": _brief(rr, ["sig_day", "conf_T", "conf_S", "conf_branch", "age", "reason"])}
    out["models"]["破位"] = {"version": "V3-3日确认(全4函数)", "hit": any(x["hit"] for x in per.values()), "detail": per}

    # 3 奥雅 V2.1
    obars = [dict(b, last=b["close"]) for b in bars]
    r = oya.detect_confirmed(code, obars, s)
    out["models"]["奥雅"] = {"version": "V2.1-3日确认含强势延续", "hit": bool(r),
                           "detail": _brief(r, ["signal", "conf_T_date", "conf_S_date", "conf_branch"])}

    # 4 莲花 V4.3（含墓碑线出货 + V4.2 跌停精准拦截 + V4.3 B日量比≥1.1/振幅≤32%）
    r = lotus.scan_one(pctx, code, name)
    out["models"]["莲花"] = {"version": "V4.3双分支(含墓碑线/跌停拦截/B日量比≥1.1)", "hit": bool(r),
                           "detail": _brief(r, ["B", "T", "branch", "body_tip", "vol_avg_B"])}

    # 5 峨眉 V1.1（沪深300近20日基准严格按 target 截断）
    hs, hs_date = emei_daily.hs300_ret20_at(target)
    r = emei.detect_at(bars, code, name, hs)
    out["models"]["峨眉"] = {"version": "V1.1", "hit": bool(r),
                           "hs300_ret20": round(hs, 2) if hs is not None else None,
                           "hs300_date": hs_date,
                           "detail": _brief(r, ["B", "T", "gap", "hs_ret20"])}

    # 6 星环 V4a
    r = xinghuan.detect_at(bars, code=code, name=name, target=target)
    out["models"]["星环"] = {"version": "V4a", "hit": bool(r),
                           "detail": _brief(r, ["A", "T", "vol3_min", "anchor_date"])}

    # 7 流水线题材标识（统一用 theme_attr 标识系统：题材·R·涨段/退潮段直白标签·强弱势）
    try:
        import theme_attr as _ta
        _tags = _ta.display_tag_codes([code], date=target) or {}
        _dets = _ta.detail_codes([code], date=target) or {}
        _d = _dets.get(code) or {}
        out["theme_tag"] = {
            "text": _tags.get(code, ""),
            "theme": _d.get("题材"), "corr": _d.get("相关"),
            "role": _d.get("定位"), "style": _d.get("风格"),
            "up_excess": _d.get("爆发超额"), "dn_excess": _d.get("退潮超额"),
            "label": _d.get("标签"),
        }
    except Exception as _e:
        out["theme_tag"] = {"error": str(_e)}

    out["any_hit"] = [k for k, v in out["models"].items() if v["hit"]]
    out["conclusion"] = ("有信号：" + "/".join(out["any_hit"])) if out["any_hit"] else "六模型全无信号"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("date", nargs="?", default=None)
    ap.add_argument("--name", default="")
    ap.add_argument("--intraday", help="O,H,L,C,volume 盘中临时K线")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    intra = None
    if args.intraday:
        p = [float(x) for x in args.intraday.split(",")]
        if len(p) != 5:
            ap.error("--intraday 需要 O,H,L,C,volume 五个逗号分隔数")
        intra = tuple(p)
    r = check(args.code, args.name, args.date, intra)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print("=" * 72)
    print("六大模型统一核查 | %s %s | 目标日 %s | 收 %s" % (r.get("code"), r.get("name", ""), r.get("target"), r.get("close")))
    if not r.get("ok"):
        print("❌", r.get("error"))
        return 1
    for k, v in r["models"].items():
        print("  %-4s %-28s %s  %s" % (k, v["version"], "🟢命中" if v["hit"] else "⚪无信号",
                                       json.dumps(v["detail"], ensure_ascii=False)[:220]))
    tt = r.get("theme_tag") or {}
    if tt.get("text"):
        print("🏷️ 题材标识：%s ｜ 定位=%s ｜ 爆发超额=%s 退潮超额=%s" % (
            tt["text"], tt.get("role"), tt.get("up_excess"), tt.get("dn_excess")))
    print("→ 结论：%s" % r["conclusion"])
    print("口径：%s" % " / ".join("%s %s" % (k, v) for k, v in WINDOWS.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
