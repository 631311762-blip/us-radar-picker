# -*- coding: utf-8 -*-
"""选股模型统一回测引擎（BACKTEST_SPEC_v2 口径）。

用法：
  python3 replay.py --model lotus --start 2026-01-01 [--end 2026-11-27]
  python3 replay.py --model all  --start 2026-01-01
  分片并行：S0=0 S1=60000 TAG=_a python3 replay.py --model powei

信号检测只喂 bars[:i+1]（无未来函数）；收益计算复用 common/backtest_spec_v2.py。
新增模型：在 ADAPTERS 注册 scan(STK, lo, hi) -> [(code, date)] 即可。
"""
import argparse, glob, gzip, importlib.util, json, os, sys, time
import numpy as np
import pandas as pd

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
MD = os.path.join(ROOT, "common/state/market_daily")
OUT = "/workspace/bt_out"
sys.path.insert(0, os.path.join(ROOT, "common"))
import backtest_spec_v2 as SPEC

T0 = time.time()
S0 = int(os.environ.get("S0", "0")); S1 = int(os.environ.get("S1", "0"))
TAG = os.environ.get("TAG", "")


def log(*a):
    print("[%6.0fs]" % (time.time() - T0), *a, flush=True)


def load_panel(years=("2024", "2025", "2026"), since2024="2024-06-01"):
    uni = json.load(open(os.path.join(ROOT, "common/state/universe.json"), encoding="utf-8"))
    codes = {str(x.get("code")).zfill(6) for x in uni} if isinstance(uni, list) else set()
    rows = []
    for y in years:
        for f in sorted(glob.glob(os.path.join(MD, y, "*.csv.gz"))):
            d = os.path.basename(f)[:10]
            if y == "2024" and d < since2024:
                continue
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                g = pd.read_csv(fh, dtype={"code": str})
            g["code"] = g.code.str.zfill(6)
            g = g[g.code.isin(codes)]
            if len(g):
                g["date"] = d
                rows.append(g[["code", "date", "open", "high", "low", "close", "volume"]])
    raw = pd.concat(rows, ignore_index=True)
    STK = {}
    for code, g in raw.groupby("code"):
        g = g.sort_values("date")
        g = g[(g.open > 0) & (g.close > 0)]
        if len(g) < 90:
            continue
        STK[code] = dict(dates=g.date.tolist(), o=g.open.to_numpy(float), h=g.high.to_numpy(float),
                         l=g.low.to_numpy(float), c=g.close.to_numpy(float), v=g.volume.to_numpy(float))
    all_dates = sorted(raw.date.unique())
    log("面板：股票", len(STK), "交易日", len(all_dates))
    return STK, all_dates


_BARS = {}
def bars_of(STK, code):
    """收益计算用的完整 bars（dict list），按需构建并缓存。"""
    if code in _BARS:
        return _BARS[code]
    s = STK[code]
    b = [{"date": s["dates"][k], "open": float(s["o"][k]), "high": float(s["h"][k]),
          "low": float(s["l"][k]), "close": float(s["c"][k]), "volume": float(s["v"][k])}
         for k in range(len(s["c"]))]
    _BARS[code] = b
    return b


def load_mod(name, relpath):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, relpath))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ---------------- 各模型扫描 adapter ----------------
def scan_yida(STK, lo, hi):
    sys.path.insert(0, os.path.join(ROOT, "yida"))
    Y = load_mod("yida_mod", "yida/daily_yida.py")
    cfg = Y.load_cfg()
    out = []
    for code, s in STK.items():
        v = s["v"]
        base = pd.Series(v).rolling(20).mean().shift(2).to_numpy()
        with np.errstate(invalid="ignore"):
            m = v >= 2.0 * base
        m[:25] = False
        for i in np.where(m)[0]:
            d = s["dates"][i]
            if not (lo <= d <= hi):
                continue
            bars = [{"date": s["dates"][k], "open": s["o"][k], "high": s["h"][k], "low": s["l"][k],
                     "close": s["c"][k], "volume": s["v"][k]} for k in range(max(0, i - 119), i + 1)]
            try:
                sig = Y.detect(bars, cfg, code)
            except Exception:
                continue
            if sig and sig.get("signal") == d:
                out.append((code, d))
    return out


def scan_oya(STK, lo, hi):
    sys.path.insert(0, os.path.join(ROOT, "stock-v3"))
    OYA = load_mod("oya_mod", "stock-v3/oya_model.py")
    OP = OYA.PARAMS
    out = []
    for code, s in STK.items():
        c, v = s["c"], s["v"]
        chg = c / np.concatenate([[np.nan], c[:-1]]) - 1
        ma20 = pd.Series(v).shift(1).rolling(20).mean().to_numpy()
        with np.errstate(invalid="ignore"):
            m = (chg * 100 >= OP["sig_chg"]) & (v / ma20 >= OP["sig_vr"])
        m[:61] = False
        for i in np.where(m)[0]:
            d = s["dates"][i]
            if not (lo <= d <= hi):
                continue
            b = [{"date": s["dates"][k], "open": s["o"][k], "high": s["h"][k], "low": s["l"][k],
                  "last": s["c"][k], "volume": s["v"][k]} for k in range(i + 1)]
            try:
                if OYA.detect(code, b, i, OP, ma=OYA.volma20(b)):
                    out.append((code, d))
            except Exception:
                pass
    return out


P_BASE = dict(cv=0.09, amp=0.30, brk=9.0, vr=1.5, vcv=0.50)
P_LEAN = dict(body_min=0.5, depth_lo=20, depth_hi=150, tip_lo=-2, tip_hi=3)
P_WANE = dict(amp15=28.0, cv15=5.0, shrink=1.0)
def scan_lotus(STK, lo, hi):
    out = []
    for code, s in STK.items():
        o, h, l, c, v = s["o"], s["h"], s["l"], s["c"], s["v"]; n = len(c)
        with np.errstate(divide="ignore", invalid="ignore"):
            pct = np.divide(np.diff(c, prepend=c[0]), c, out=np.zeros(n), where=c != 0) * 100
            vma5 = np.convolve(v, np.ones(5) / 5, mode="full")[:n]; vma5[:4] = np.nan
            vr = v / vma5
        C = pd.Series(c)
        cv20 = (C.rolling(20).std() / C.rolling(20).mean()).shift(1).to_numpy()
        amp20 = ((C.rolling(20).max() - C.rolling(20).min()) / C.rolling(20).min()).shift(1).to_numpy()
        big = (pct >= P_BASE["brk"]) & (vr >= P_BASE["vr"]) & (np.abs(c - o) > 0) & (cv20 <= P_BASE["cv"]) & (amp20 <= P_BASE["amp"])
        big[:20] = False
        bidx = np.where(big)[0]
        for t in range(23, n):
            d = s["dates"][t]
            if not (lo <= d <= hi) or c[t] < o[t]:
                continue
            for b in bidx:
                if b > t - 3:
                    break
                if b < t - 6:
                    continue
                body = abs(c[b] - o[b]); mid = (o[b] + c[b]) / 2
                if (mid - l[t]) / body * 100 < 0:
                    continue
                mv = v[b + 1:t + 1]
                if len(mv) < 3 or (mv.std() / mv.mean() if mv.mean() > 0 else 9) > P_BASE["vcv"]:
                    continue
                depth = (mid - l[t]) / body * 100
                tpct = (c[t] / c[t - 1] - 1) * 100 if t > 0 else 0
                w15h, w15l, w15c, w15v = h[b - 15:b], l[b - 15:b], c[b - 15:b], v[b - 15:b]
                amp15 = (w15h.max() - w15l.min()) / w15l.min() * 100 if len(w15h) == 15 else 999
                cv15 = w15c.std() / w15c.mean() * 100 if len(w15c) == 15 and w15c.mean() > 0 else 999
                shrink = (w15v[-5:].mean() / w15v[:5].mean()) if len(w15v) == 15 and w15v[:5].mean() > 0 else 9
                lean = (P_LEAN["tip_lo"] <= tpct <= P_LEAN["tip_hi"] and body >= P_LEAN["body_min"]
                        and P_LEAN["depth_lo"] <= depth <= P_LEAN["depth_hi"]
                        and amp15 <= P_WANE["amp15"] and cv15 <= P_WANE["cv15"] and shrink < P_WANE["shrink"])
                out.append((code, d, "精选池" if lean else "主策略"))
                break
    return out


def scan_powei(STK, lo, hi):
    PW = load_mod("pw_mod", "powei/run.py")
    cand = []
    for code, s in STK.items():
        o, c, h, l = s["o"], s["c"], s["h"], s["l"]
        rng = np.where(h > l, h - l, np.nan)
        with np.errstate(invalid="ignore"):
            m = ((c - o) / o >= 0.03) & ((h - np.maximum(o, c)) / rng <= 0.40)
        m[:70] = False
        for i in np.where(m)[0]:
            if lo <= s["dates"][i] <= hi:
                cand.append((code, i))
    cand = cand[S0:(S1 or len(cand))]
    log("破位候选", len(cand))
    out = []
    for n, (code, i) in enumerate(cand):
        s = STK[code]
        bars = [{"day": s["dates"][k], "open": s["o"][k], "high": s["h"][k], "low": s["l"][k],
                 "close": s["c"][k], "volume": s["v"][k]} for k in range(max(0, i - 84), i + 1)]
        try:
            evs = PW.detect(bars)
        except Exception:
            continue
        d = s["dates"][i]
        if any(e.get("sig_day") == d for e in evs):
            out.append((code, d))
        if n % 20000 == 19999:
            log("  进度", n + 1, "信号", len(out))
    return out


ADAPTERS = {"yida": scan_yida, "oya": scan_oya, "lotus": scan_lotus, "powei": scan_powei}


# ---------------- 统计 ----------------
def report(name, signals, STK, trade_days):
    ncol = len(signals[0]) if signals else 2
    df = pd.DataFrame(signals, columns=["code", "date", "level"][:ncol]).drop_duplicates()
    df = df[(df.date >= trade_days[0]) & (df.date <= trade_days[-1])]
    if "level" in df.columns:
        print("莲花：主策略 %d → 精选池 %d（默认统计精选池，与微信推送一致）" % (len(df), int((df.level == "精选池").sum())))
        df = df[df.level == "精选池"].copy()
    nday = len(trade_days)
    g = df.groupby("date").size().reindex(trade_days, fill_value=0)
    nz = g[g > 0]
    print("\n======== 【%s】样本量 ========" % name)
    print("总信号 %d | 覆盖 %d/%d 日(%.0f%%) | 日均(全年) %.1f | 日均(活跃) %.1f | 中位 %d | 最多 %d(%s)" % (
        len(df), len(nz), nday, len(nz) / nday * 100, len(df) / nday,
        len(df) / len(nz) if len(nz) else 0, int(nz.median()) if len(nz) else 0,
        int(g.max()), g.idxmax()))
    df2 = df.copy(); df2["mo"] = df2.date.str[:7]
    print("分月:", " ".join("%s:%d" % (m, n) for m, n in df2.groupby("mo").size().items()))

    recs = []
    for code, d in zip(df.code, df.date):
        bars = bars_of(STK, code)
        r = SPEC.evaluate_signal(d, code, bars)
        if r:
            recs.append(r)
    s = SPEC.summarize(recs)
    print("-------- 【%s】BACKTEST_SPEC_v2 七组指标（胜率=R>3%%） --------" % name)
    for k, v in s.items():
        print("  %-10s n=%-5d 胜率=%-6s 平均收益=%s" % (k, v["n"], v["win_rate"], v["avg_ret"]))
    os.makedirs(OUT, exist_ok=True)
    df.to_csv(os.path.join(OUT, "sig_%s%s.csv" % (name, TAG)), index=False)
    pd.DataFrame(recs).to_csv(os.path.join(OUT, "ret_%s%s.csv" % (name, TAG)), index=False)
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="all")
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default=None)
    a = ap.parse_args()
    STK, all_dates = load_panel()
    hi = a.end or all_dates[-1]
    trade_days = [d for d in all_dates if a.start <= d <= hi]
    log("信号窗口", trade_days[0], "→", trade_days[-1], "共", len(trade_days), "交易日")
    models = list(ADAPTERS) if a.model == "all" else [a.model]
    for m in models:
        if m not in ADAPTERS:
            print("未知模型", m, "可选", list(ADAPTERS)); continue
        log("开始扫描", m)
        sigs = ADAPTERS[m](STK, a.start, hi)
        log(m, "信号", len(sigs))
        report(m, sigs, STK, trade_days)
    log("完成")


if __name__ == "__main__":
    main()
