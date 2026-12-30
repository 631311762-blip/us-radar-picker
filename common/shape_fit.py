#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
shape_fit.py —— 第三关附加提示：买入日前30日K线形态「市场基线」（2026-12-17；2026-12-31 口径改造）
================================================================================
用户口径（2026-12-17）：
  用买入日前 30 日 K 线，在全行情库里拟合走势，找形态相似的历史样本，
  统计这些样本未来 3 日 / 5 日的准确率（胜率）和收益率，作为提示附带。
  用法：作为第三关的【提示附带】，不硬性拦截。

2026-12-31 审计与口径改造（用户拍板 B+C）：
  · 审计发现旧口径 verdict 系统性偏差：corr≥0.8 几乎无筛选力（任何票恒定约990样本），
    统计的是全市场绝对收益基线；近20日全市场5日中位 -1.34%，导致「偏多」几乎不可达、
    几乎所有票判「偏空」，且严格回放显示旧 verdict 方向反向（判偏空组未来超额反而最高）。
  · 改造：① 相似度阈值 0.80 → 0.90；② 主要统计改为【相对同期全市场超额收益】
    （绝对收益仍保留作参考字段）；③ verdict 改名「市场基线·偏强/中性/偏弱」，按超额
    中位数+超额胜率分层校准。
  · 严格回测（99个决策日×多目标票×4阈值，as_of 截断）：超额口径 IC 随阈值单调改善
    (0.80:+0.022 → 0.90:+0.050 → 0.95:+0.059)，样本外分层单调，但全样本 p=0.135
    未达显著 → **仅作市场基线展示，绝不作为买卖依据或拦截条件**。

三个已确认设计点：
  ① 拟合口径 = 30日归一化收盘形态的 Pearson 相关系数 ≥ 0.90（原0.80）
  ② 检索范围 = 全市场 5582 只票（行情库 390 万行 / 726 交易日）
  ③ 仅提示，不拦截——历史相似不代表未来必重复，避免误杀

技术实现：
  · 预计算缓存：把全市场收盘价对齐成 (交易日, 股票) 矩阵 float32 ≈ 16MB，
    存 state/shape_matrix.npy + shape_index.json.gz（代码/日期索引）。
    缓存失效条件：行情库 last_date 与矩阵构建时的 market_last 不一致 →
    predict() 自动重建矩阵，杜绝静默回退到旧行情（2026-12-31 修复）。
  · 查询：用 numpy stride 滑动窗口向量化算 Pearson，按股票分批控制内存，
    只保留 corr≥阈值 的样本，统计未来 3/5 日收益均值 + 胜率。
  · 排除自匹配：目标票自身在目标日 ±EXCLUDE_WINDOW 交易日内的样本剔除，
    防止形态重叠造成的虚假高相似与潜在未来函数泄漏。

产物：
  state/shape_matrix.npy     收盘价矩阵 (D, S) float32，缺失为 nan
  state/shape_index.json.gz  {"dates":[...], "codes":[...], "built":"..."}

用法：
  python3 common/shape_fit.py --build                  # 构建/刷新矩阵缓存
  python3 common/shape_fit.py 002017 2026-12-03        # 拟合预测(买入日=首板日)
  python3 common/shape_fit.py 600682 2026-12-11 --top 10

  模块调用：
    from shape_fit import predict
    r = predict("002017", "2026-12-03")
    r = {"ok":True, "target_shape":..., "samples":33, "sim_threshold":0.8,
         "d3":{"win_rate":0.67,"avg_ret":6.15,...}, "d5":{...}, "verdict":"..."}
"""
import os
import sys
import json
import gzip
import argparse
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import market_store as ms
import common_lib as cm

STATE = cm.STATE_DIR
MATRIX_NPY = os.path.join(STATE, "shape_matrix.npy")
INDEX_GZ = os.path.join(STATE, "shape_index.json.gz")

WINDOW = 30                 # 形态窗口：买入日前30日
HORIZONS = (3, 5)           # 未来3日/5日
SIM_DEFAULT = 0.90          # 拟合度阈值（2026-12-31 由0.80提高，回测IC随阈值单调改善）
BASE_STRONG_MED = 0.30      # 市场基线偏强：相对同期超额中位 > +0.30%
BASE_STRONG_WIN = 55.0      # 且超额胜率 ≥ 55%
BASE_WEAK_MED = -0.30       # 市场基线偏弱：相对同期超额中位 < -0.30%
BASE_WEAK_WIN = 48.0        # 且超额胜率 ≤ 48%
EXCLUDE_WINDOW = 40         # 目标票自身前后排除的交易日数
BATCH = 400                 # 每批处理的股票数（控制内存）
MIN_SAMPLES = 5             # 少于该样本数则判定"样本不足"
PER_DAY = 2                 # 每个交易日最多保留的相似样本数（去重板块效应）
LOOKBACK_DAYS = 500         # 只检索近500个交易日(约2年)，避开过时市场风格


def _today_str():
    return cm.BJT.localize(datetime.datetime.utcnow()).strftime("%Y-%m-%d") if False else \
           datetime.datetime.now(cm.BJT).strftime("%Y-%m-%d")


# ----------------------------------------------------------- 缓存构建
def build_matrix(verbose=True):
    """扫描全市场行情库，构建 (交易日, 股票) 收盘价矩阵并落盘。"""
    s = ms.MarketStore()
    cov = s.coverage()
    dates = list(s._dates())          # 有序交易日
    allbars = s.load_many(start=cov.get("start_date"), end=cov.get("last_date"))
    codes = sorted(allbars.keys())
    di = {d: i for i, d in enumerate(dates)}
    ci = {c: j for j, c in enumerate(codes)}
    mat = np.full((len(dates), len(codes)), np.nan, dtype=np.float32)
    for code, bars in allbars.items():
        j = ci[code]
        for b in bars:
            i = di.get(str(b.get("date", ""))[:10])
            if i is not None:
                v = b.get("close")
                if v is not None:
                    try:
                        mat[i, j] = float(v)
                    except (TypeError, ValueError):
                        pass
    np.save(MATRIX_NPY, mat)
    idx = {"dates": dates, "codes": codes, "built": _today_str(),
           "market_last": cov.get("last_date"), "rows": int(np.isfinite(mat).sum())}
    tmp = INDEX_GZ + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(idx, fh, ensure_ascii=False)
    os.replace(tmp, INDEX_GZ)
    if verbose:
        print("[shape_fit] 矩阵缓存已构建：%d 交易日 × %d 股票 = %d 有效价，"
              "行情库末日 %s → %s"
              % (len(dates), len(codes), idx["rows"], cov.get("last_date"), MATRIX_NPY))
    return idx


def load_matrix(verbose=False):
    if not (os.path.exists(MATRIX_NPY) and os.path.exists(INDEX_GZ)):
        return None
    try:
        mat = np.load(MATRIX_NPY, mmap_mode="r")
        with gzip.open(INDEX_GZ, "rt", encoding="utf-8") as fh:
            idx = json.load(fh)
        return mat, idx
    except Exception as e:
        if verbose:
            print("[shape_fit] 缓存读取失败：%s" % e)
        return None


def cache_stale(idx):
    """行情库末日晚于矩阵构建时的市场末日 → 缓存过期。"""
    try:
        s = ms.MarketStore()
        return s.coverage().get("last_date", "") != idx.get("market_last", "")
    except Exception:
        return False


# ----------------------------------------------------------- 相似度检索
def _shape(series, end_i, window=WINDOW):
    """归一化形态：窗口内收盘 / 首日收盘。返回 (window,) 或 None。"""
    seg = series[end_i - window + 1: end_i + 1]
    if seg.shape[0] != window or not np.isfinite(seg).all() or seg[0] <= 0:
        return None
    return seg / seg[0]


def _batch_corr(target, mats):
    """target:(W,) 与 mats:(N,W) 的逐行 Pearson 相关 → (N,)。"""
    t = target - target.mean()
    m = mats - mats.mean(axis=1, keepdims=True)
    num = m @ t
    den = np.sqrt((m * m).sum(axis=1) * (t * t).sum())
    with np.errstate(divide="ignore", invalid="ignore"):
        return num / den


def predict(code, buy_date, window=WINDOW, sim_threshold=SIM_DEFAULT,
            horizons=HORIZONS, top=5, verbose=False, _cache=None, as_of=None):
    """主接口：拟合预测。

    code: 6位代码；buy_date: 买入日 YYYY-MM-DD（用该日及之前30日形态）
    as_of: 严格回放截止日——历史相似样本的"未来收益窗口"必须全部落在 as_of
           及之前，杜绝用 as_of 之后的走势偷看未来（用于历史复盘检验策略）。
           例如回放 12-10 当天，设 as_of="2026-12-10"，则只统计那些在 12-10
           之前就已走完未来3/5日的样本。不设则用全库最新（实盘当日预测）。
    返回 dict；失败返回 {"ok":False,"reason":...}，绝不抛异常给调用方。
    """
    code = str(code).zfill(6)
    loaded = _cache if _cache is not None else load_matrix(verbose)
    cache_rebuilt = False
    # 2026-12-31 修复：缓存不存在 或 行情库已更新 → 自动重建，
    # 杜绝模块调用静默回退到旧行情矩阵（此前 12-18 缓存被静默用到 12-30）。
    if loaded is None or cache_stale(loaded[1]):
        if verbose:
            print("[shape_fit] 矩阵缓存不存在或行情库已更新，自动构建中（约35秒）...")
        try:
            build_matrix(verbose=verbose)
            loaded = load_matrix(verbose)
        except Exception as e:
            return {"ok": False, "reason": "矩阵缓存构建失败：%s" % e}
        if loaded is None:
            return {"ok": False, "reason": "矩阵缓存构建后仍不可用"}
        cache_rebuilt = True
    mat, idx = loaded
    dates, codes = idx["dates"], idx["codes"]
    di = {d: i for i, d in enumerate(dates)}
    ci = {c: j for j, c in enumerate(codes)}
    if code not in ci:
        return {"ok": False, "reason": "代码不在行情库"}
    if buy_date not in di:
        # 非交易日：取不晚于 buy_date 的最近交易日
        cand = [d for d in dates if d <= buy_date]
        if not cand:
            return {"ok": False, "reason": "买入日早于行情库起始"}
        buy_date = cand[-1]
    end_i = di[buy_date]
    if end_i < window:
        return {"ok": False, "reason": "历史不足%d日" % window}

    j_target = ci[code]
    target = _shape(np.asarray(mat[:, j_target], dtype=np.float64), end_i, window)
    if target is None:
        return {"ok": False, "reason": "目标形态含缺失值"}

    # 同期全市场基准：每个历史交易日全体有效个股未来 h 日绝对收益的中位数。
    # 样本超额 = 个股未来收益 - 该样本日的同期全市场基准，剥离市场整体涨跌，
    # 避免把"全市场5日偏弱"错当成"这个形态看空"。
    mkt_base = {}
    for h in horizons:
        with np.errstate(divide="ignore", invalid="ignore"):
            fwd = (mat[h:, :] / mat[:-h, :] - 1.0) * 100.0
        b = np.full(mat.shape[0], np.nan, dtype=np.float64)
        b[:mat.shape[0] - h] = np.nanmedian(fwd, axis=1)
        mkt_base[h] = b

    # 逐股票分批检索滑动窗口
    hits = []                     # (corr, code, end_i, f3, f5, e3, e5)
    n_dates = mat.shape[0]
    max_end = n_dates - 1 - max(horizons)
    # 严格回放：样本的"未来收益窗口"(end+horizon)必须 ≤ as_of，杜绝偷看未来
    if as_of:
        as_of = str(as_of)[:10]
        if as_of in di:
            max_end = min(max_end, di[as_of] - max(horizons))
        else:
            cand = [d for d in dates if d <= as_of]
            if cand:
                max_end = min(max_end, di[cand[-1]] - max(horizons))
    min_end = max(window - 1, end_i - LOOKBACK_DAYS)   # 只检索近2年，避免过时风格
    exclude_lo, exclude_hi = end_i - EXCLUDE_WINDOW, end_i + EXCLUDE_WINDOW
    tstart = end_i - window + 1

    for b0 in range(0, len(codes), BATCH):
        b1 = min(b0 + BATCH, len(codes))
        block = np.asarray(mat[:, b0:b1], dtype=np.float64)   # (D, batch)
        for end in range(min_end, max_end + 1):
            # 该批所有股票在窗口 [end-window+1, end] 的形态矩阵 (batch, window)
            seg = block[end - window + 1: end + 1, :].T
            corr = _batch_corr(target, seg)                   # (batch,)
            ok = np.isfinite(corr) & (corr >= sim_threshold)
            if not ok.any():
                continue
            cols = np.where(ok)[0]
            for cc in cols:
                gj = b0 + cc                      # 全局股票索引（用于目标票判断）
                if gj == j_target and (exclude_lo <= end <= exclude_hi):
                    continue
                base = block[end, cc]             # 批次内局部列索引（访问 block 用 cc）
                if not np.isfinite(base) or base <= 0:
                    continue
                fut = {}
                good = True
                for h in horizons:
                    fv = block[end + h, cc]
                    if not np.isfinite(fv):
                        good = False
                        break
                    fut[h] = (fv / base - 1.0) * 100.0
                if good:
                    exc = {}
                    for h in horizons:
                        b = mkt_base[h][end]
                        exc[h] = (fut[h] - b) if np.isfinite(b) else None
                    hits.append((float(corr[cc]), codes[gj], dates[end],
                                 fut.get(3), fut.get(5), exc.get(3), exc.get(5)))

    raw_samples = len(hits)
    # ---- 按交易日去重：同一天的多只相似票高度相关（板块效应），
    # 只保留相似度最高的 PER_DAY 只，避免某几天的集体行情主导统计。
    # 这样统计的是"这种形态出现过的独立时刻"之后的走势，更有预测意义。
    from collections import defaultdict
    by_day = defaultdict(list)
    for h in hits:
        by_day[h[2]].append(h)
    deduped = []
    for day, group in by_day.items():
        group.sort(key=lambda x: x[0], reverse=True)
        deduped.extend(group[:PER_DAY])
    hits = deduped

    if len(hits) < MIN_SAMPLES:
        return {"ok": True, "samples": len(hits), "raw_samples": raw_samples,
                "enough": False, "sim_threshold": sim_threshold,
                "reason": "去重后高相似样本不足%d个，预测不可靠" % MIN_SAMPLES}

    corrs = np.array([h[0] for h in hits])
    result = {
        "ok": True, "enough": True,
        "code": code, "buy_date": buy_date,
        "window": window, "sim_threshold": sim_threshold,
        "samples": len(hits), "raw_samples": raw_samples,
        "dedup": "按交易日去重(每日最多%d只)" % PER_DAY,
        "avg_similarity": round(float(corrs.mean()), 3),
        "target_30d_ret": round((float(target[-1]) - 1) * 100, 2),
        "matrix_market_last": idx.get("market_last"),
        "matrix_built": idx.get("built"),
        "cache_rebuilt": cache_rebuilt,
        "d3": {}, "d5": {},
    }
    for h, key in ((3, "d3"), (5, "d5")):
        ai, ei = (3, 5) if h == 3 else (4, 6)
        # 按该周期绝对收益排序的样本（含相似度/代码/日期/超额），用于最优/最差分组
        hv = [(float(x[ai]), x[0], x[1], x[2], x[ei])
              for x in hits if np.isfinite(x[ai])]
        vals = np.array([v[0] for v in hv], dtype=float)
        evals = np.array([v[4] for v in hv if v[4] is not None], dtype=float)
        bm = [float(mkt_base[h][di[x[2]]]) for x in hits
              if x[2] in di and np.isfinite(mkt_base[h][di[x[2]]])]
        if vals.size == 0:
            result[key] = {"n": 0}
            continue
        win = float((vals > 0).mean() * 100)
        avg = float(vals.mean())
        med = float(np.median(vals))
        n50 = min(50, vals.size // 2)  # 前/后各50，样本不足时取一半

        def _group(rows):
            if not rows:
                return {}
            v = np.array([r[0] for r in rows])
            return {
                "n": len(rows),
                "avg_ret": round(float(v.mean()), 2),
                "best": round(float(v.max()), 2),
                "worst": round(float(v.min()), 2),
                "pct_of_all": round(len(rows) / vals.size * 100, 1),
            }

        by_ret_desc = sorted(hv, key=lambda x: x[0], reverse=True)
        best50 = by_ret_desc[:n50]
        worst50 = by_ret_desc[-n50:]
        result[key] = {
            "n": int(vals.size),
            "win_rate": round(win, 1),
            "avg_ret": round(avg, 2),
            "median_ret": round(med, 2),
            "p25": round(float(np.percentile(vals, 25)), 2),
            "p75": round(float(np.percentile(vals, 75)), 2),
            "loss_rate": round(float((vals <= -3).mean() * 100), 1),
            # 用户要求：总数量 + 最优前50 + 最差前50 + 中位数情况
            "best50": _group(best50),
            "worst50": _group(worst50),
            "median_sample": {
                "ret": round(med, 2),
            },
            # 2026-12-31 新增：相对同期全市场超额口径（剥离市场整体涨跌）
            "market_base_ret": round(float(np.mean(bm)), 2) if bm else None,
            "avg_excess_ret": round(float(evals.mean()), 2) if evals.size else None,
            "median_excess_ret": round(float(np.median(evals)), 2) if evals.size else None,
            "excess_win_rate": round(float((evals > 0).mean() * 100), 1) if evals.size else None,
        }
    # 市场基线判定（2026-12-31 口径改造，经99决策日严格回放校准）
    # 基于【相对同期全市场超额】的中位数 + 超额胜率分层，不再用绝对收益判"偏多/偏空"。
    # ⚠️ 全样本 IC≈0.05 (p=0.135) 未达显著，仅作市场基线参考，绝不作为买卖依据/拦截。
    d5 = result["d5"]
    e_med5 = d5.get("median_excess_ret") or 0.0
    e_win5 = d5.get("excess_win_rate") or 50.0
    if e_med5 > BASE_STRONG_MED and e_win5 >= BASE_STRONG_WIN:
        result["verdict"] = "市场基线·偏强（相对同期超额中位%+.2f%%/超额胜率%.0f%%）" % (e_med5, e_win5)
    elif e_med5 < BASE_WEAK_MED and e_win5 <= BASE_WEAK_WIN:
        result["verdict"] = "市场基线·偏弱（相对同期超额中位%+.2f%%/超额胜率%.0f%%）" % (e_med5, e_win5)
    else:
        result["verdict"] = "市场基线·中性（相对同期超额中位%+.2f%%/超额胜率%.0f%%）" % (e_med5, e_win5)
    result["verdict_role"] = "市场基线参考（仅提示不拦截；全样本IC≈0.05未达显著，不构成买卖预测）"
    # top 相似样本
    hits_sorted = sorted(hits, reverse=True)[:top]
    result["top_samples"] = [
        {"sim": round(h[0], 3), "code": h[1], "date": h[2],
         "d3": round(h[3], 2) if h[3] is not None else None,
         "d5": round(h[4], 2) if h[4] is not None else None,
         "e3": round(h[5], 2) if h[5] is not None else None,
         "e5": round(h[6], 2) if h[6] is not None else None}
        for h in hits_sorted
    ]
    return result


def format_hint(r):
    """把 predict 结果格式化成诊断卡提示行（2026-12-31 改称「市场基线」）。"""
    if not r.get("ok"):
        return "📐 市场基线：不可用（%s）" % r.get("reason", "未知")
    if not r.get("enough"):
        return "📐 市场基线：高相似样本仅%d个，不足（阈值%.2f）" % (
            r.get("samples", 0), r.get("sim_threshold", SIM_DEFAULT))
    d3, d5 = r["d3"], r["d5"]
    raw = r.get("raw_samples")
    ns = ("%d(去重前%d)" % (r["samples"], raw)) if raw and raw != r["samples"] else str(r["samples"])
    def _dist(key):
        d = r[key]
        b, w = d.get("best50", {}), d.get("worst50", {})
        if not b or not w:
            return ""
        return (" [优50 %+.1f%% / 差50 %+.1f%% / 中位 %+.1f%%]"
                % (b.get("avg_ret", 0), w.get("avg_ret", 0),
                   d.get("median_ret", 0)))
    def _exc(key):
        d = r[key]
        return (" ｜ 相对同期超额 均%+.2f%% 中位%+.2f%% 胜%.0f%%"
                % (d.get("avg_excess_ret") or 0,
                   d.get("median_excess_ret") or 0,
                   d.get("excess_win_rate") or 0))
    return ("📐 市场基线(前30日/相似≥%.2f/样本%s·仅参考不拦截)：\n"
            "  未来3日 绝对 胜率%.0f%% 均%+.2f%%%s%s\n"
            "  未来5日 绝对 胜率%.0f%% 均%+.2f%%%s%s（同期全市场中位%+.2f%%）\n"
            "  → %s"
            % (r["sim_threshold"], ns,
               d3.get("win_rate", 0), d3.get("avg_ret", 0), _dist("d3"), _exc("d3"),
               d5.get("win_rate", 0), d5.get("avg_ret", 0), _dist("d5"), _exc("d5"),
               d5.get("market_base_ret") or 0,
               r.get("verdict", "")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code", nargs="?", help="6位股票代码")
    ap.add_argument("date", nargs="?", help="买入日 YYYY-MM-DD")
    ap.add_argument("--build", action="store_true", help="构建/刷新矩阵缓存")
    ap.add_argument("--window", type=int, default=WINDOW)
    ap.add_argument("--sim", type=float, default=SIM_DEFAULT)
    ap.add_argument("--top", type=int, default=5)
    args = ap.parse_args()

    if args.build or not os.path.exists(MATRIX_NPY):
        build_matrix()
        if not args.code:
            return 0
    if not args.code or not args.date:
        print("用法: python3 shape_fit.py <代码> <买入日> [--sim %.2f] [--top 5]" % SIM_DEFAULT)
        return 0
    loaded = load_matrix()
    if loaded and cache_stale(loaded[1]):
        print("[shape_fit][INFO] 行情库有新数据，predict 将自动重建矩阵缓存（杜绝静默回退）。")
    r = predict(args.code, args.date, window=args.window,
                sim_threshold=args.sim, top=args.top, _cache=loaded)
    print("=" * 64)
    print(format_hint(r))
    if r.get("ok") and r.get("enough"):
        print("  目标形态前30日涨幅: %+.2f%% ｜ 平均相似度: %.3f" %
              (r["target_30d_ret"], r["avg_similarity"]))
        for h, key in ((3, "d3"), (5, "d5")):
            d = r[key]
            b, w = d.get("best50", {}), d.get("worst50", {})
            print("  ── 未来%d日 ──" % h)
            print("    总样本: %d 个 ｜ 绝对 平均%+.2f%% 中位%+.2f%% 胜率%.1f%% 亏>3%%占%.1f%% ｜ 同期全市场中位%+.2f%%" %
                  (d.get("n", 0), d.get("avg_ret", 0), d.get("median_ret", 0),
                   d.get("win_rate", 0), d.get("loss_rate", 0), d.get("market_base_ret") or 0))
            print("    相对同期超额: 均%+.2f%% 中位%+.2f%% 超额胜率%.1f%%" %
                  (d.get("avg_excess_ret") or 0, d.get("median_excess_ret") or 0,
                   d.get("excess_win_rate") or 0))
            if b and w:
                print("    最优前%d(占%.0f%%): 均%+.2f%% ｜ 区间 %+.2f%%~%+.2f%%" %
                      (b.get("n", 0), b.get("pct_of_all", 0), b.get("avg_ret", 0),
                       b.get("worst", 0), b.get("best", 0)))
                print("    最差前%d(占%.0f%%): 均%+.2f%% ｜ 区间 %+.2f%%~%+.2f%%" %
                      (w.get("n", 0), w.get("pct_of_all", 0), w.get("avg_ret", 0),
                       w.get("worst", 0), w.get("best", 0)))
                print("    中位数样本: %+.2f%%（一半样本好于此，一半差于此）" %
                      d.get("median_ret", 0))
        print("  最相似样本:")
        for s in r["top_samples"]:
            print("    sim%.3f %s@%s → 绝对3日%+.2f%%/5日%+.2f%% ｜ 超额3日%+.2f%%/5日%+.2f%%" %
                  (s["sim"], s["code"], s["date"], s["d3"] or 0, s["d5"] or 0,
                   s.get("e3") or 0, s.get("e5") or 0))
        print("  矩阵末日: %s (built %s) ｜ 位置: %s" %
              (r.get("matrix_market_last"), r.get("matrix_built"), r.get("verdict_role")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
