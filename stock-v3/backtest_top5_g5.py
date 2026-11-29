# -*- coding: utf-8 -*-
r"""
回溯 2026 全年：正式奥雅模型(V5)提示日 → 5日收益率 Top5 + 共同特征归因
=====================================================================
口径完全对齐 oya_model.detect / PARAMS（正式推送模型），非实验方案。
  g5 = 其后5日最高价相对提示日收盘的最大浮盈%（衡量爆发力）
  r5 = 持有5日实际收益（跌破突破日最低×0.96 止损，否则第5日收盘卖出）
首推去重：同一只票 30 日内只保留首次提示日（与正式推送一致）。
特征归因：Top 高收益组 vs 全体，找区分度高的条件，看能否缩小样本量。
只读，不改任何模型权重 / 状态文件。
"""
import os, sys, json, statistics
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import oya_model as O
import datafetch

CACHE = datafetch.load_market_cache(count=520)
NAME = {}
_up = os.path.join(HERE, "universe_cache.json")
if not os.path.exists(_up):
    _up = os.path.join(os.path.dirname(HERE), "universe_cache.json")
if os.path.exists(_up):
    NAME = {p["code"]: p["name"] for p in json.load(open(_up, encoding="utf-8"))["stocks"]}

CODES = list(CACHE.keys())
P = O.PARAMS


def scan_code(code):
    """扫描单只票 2026 全年提示日，返回信号+5日收益列表"""
    b = CACHE[code]
    if not b or len(b) < 200:
        return []
    ma = O.volma20(b)
    out = []
    for idx in range(60, len(b) - 1):
        d = b[idx]["date"]
        if d < "2026-01-01":
            continue
        if idx + 5 >= len(b):   # 无完整5日观察窗
            continue
        try:
            ev = O.detect(code, b, idx, P, ma)
        except Exception:
            ev = None
        if not ev:
            continue
        c0 = b[idx]["last"]
        seg5 = b[idx + 1:idx + 6]
        g5 = (max(x["high"] for x in seg5) / c0 - 1) * 100
        # 5日实际收益（止损口径：突破日最低×0.96）
        stop = b[idx]["low"] * 0.96
        sell = None
        for j in range(idx + 1, idx + 6):
            if b[j]["last"] < stop:
                sell = b[j]["last"]
                break
        r5 = ((sell if sell else b[idx + 5]["last"]) / c0 - 1) * 100
        # 次日量比（跟踪确认）
        nxt = round(b[idx + 1]["volume"] / b[idx]["volume"], 2) if b[idx]["volume"] else None
        out.append(dict(
            code=code, name=NAME.get(code, ""), date=d, idx=idx,
            close=round(c0, 2), chg=round((c0 / b[idx - 1]["last"] - 1) * 100, 2),
            g5=round(g5, 2), r5=round(r5, 2),
            probe_date=ev["oya_probe_date"], pressure=ev["oya_pressure"],
            oya_break=ev["oya_break"], vol_x=ev["oya_vol_x"],
            probe_vr=ev["oya_probe_vr"], box_amp=ev["oya_box_amp"],
            breakdown=ev["oya_breakdown"], bd_pct=ev["oya_bd_pct"],
            is_limit_up=ev["is_limit_up"],
            mid_vr=ev["oya_mid_vr"], mid_vs_probe=ev["oya_mid_vs_probe"],
            low_ratio=ev["oya_low_ratio"], nxt_ratio=nxt,
        ))
    return out


def dedup_first(records):
    """30日内同票只留首次提示日（与正式推送首推去重一致）"""
    records = sorted(records, key=lambda x: (x["code"], x["date"]))
    # 用交易日序号算间隔
    ref = max((b for b in CACHE.values() if b), key=lambda b: len(b))
    IDX = {x["date"]: i for i, x in enumerate(ref)}
    seen, out = {}, []
    for r in records:
        last = seen.get(r["code"])
        if last and (IDX.get(r["date"], 0) - IDX.get(last, 0)) <= 30:
            continue
        seen[r["code"]] = r["date"]
        out.append(r)
    return out


def stat_group(rows, label):
    if not rows:
        return dict(label=label, n=0)
    g = [x["g5"] for x in rows]; r = [x["r5"] for x in rows]
    return dict(label=label, n=len(rows),
                g5=round(statistics.mean(g), 2), r5=round(statistics.mean(r), 2),
                win5=round(sum(1 for x in r if x > 0) / len(r) * 100, 1),
                g5_ge20=round(sum(1 for x in g if x >= 20) / len(g) * 100, 1))


def main():
    print("扫描 2026 全市场奥雅提示日（单进程，避免 fork 复制大缓存）...", flush=True)
    allsig = []
    for k, code in enumerate(CODES):
        allsig.extend(scan_code(code))
        if (k + 1) % 800 == 0:
            print(f"  已扫 {k+1}/{len(CODES)} 只，累积信号 {len(allsig)}", flush=True)
    print(f"全信号 {len(allsig)} 条（含无完整5日窗已排除）", flush=True)

    first = dedup_first(allsig)
    print(f"首推去重后 {len(first)} 条", flush=True)

    json.dump(allsig, open(os.path.join(HERE, "top5_all_sig.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    json.dump(first, open(os.path.join(HERE, "top5_first.json"), "w", encoding="utf-8"),
              ensure_ascii=False)

    # ===== Top5（首推去重口径，按 g5 排序）=====
    top5 = sorted(first, key=lambda x: -x["g5"])[:5]
    print("\n=== 5日最大浮盈(g5) Top5（首推去重）===")
    for i, r in enumerate(top5, 1):
        print(f"{i}. {r['name']} {r['code']} 提示日{r['date']} 收盘{r['close']} "
              f"g5={r['g5']}% r5={r['r5']}% 试盘{r['probe_date']} "
              f"突破{r['oya_break']}% 量/试盘{r['vol_x']} 试盘量比{r['probe_vr']} "
              f"箱振{r['box_amp']}% 破位{r['breakdown']}/{r['bd_pct']}% "
              f"涨停{r['is_limit_up']} 缩量比{r['mid_vs_probe']} 次日量比{r['nxt_ratio']}")

    # ===== Top5（按 r5 实际收益）=====
    top5r = sorted(first, key=lambda x: -x["r5"])[:5]
    print("\n=== 5日实际收益(r5) Top5（首推去重）===")
    for i, r in enumerate(top5r, 1):
        print(f"{i}. {r['name']} {r['code']} 提示日{r['date']} r5={r['r5']}% g5={r['g5']}%")

    # ===== 全信号口径 Top5（不过滤同票）=====
    top5all = sorted(allsig, key=lambda x: -x["g5"])[:5]
    print("\n=== 5日最大浮盈(g5) Top5（全信号不去重）===")
    for i, r in enumerate(top5all, 1):
        print(f"{i}. {r['name']} {r['code']} 提示日{r['date']} g5={r['g5']}% r5={r['r5']}%")

    print("\n=== 整体分布 ===")
    print(stat_group(first, "首推全体"))


if __name__ == "__main__":
    main()
