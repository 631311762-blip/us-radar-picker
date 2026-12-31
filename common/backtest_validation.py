# -*- coding: utf-8 -*-
"""回溯补充验证（2026-12-26）—— 防过拟合 / 防前视 / 股票统计学规律。

配合 common/BACKTEST_SPEC_v3.md 与 common/backtest_spec_v3.py 使用：
  · 实盘六条标准（胜率/期望/t/跨月/超额/回撤）只是“必要条件”；
  · 本模块三项验证全部通过，才允许把新版本判定为“可实盘”：
      1) validate_overfit     —— 不是过拟合版本（样本外/滚动/集中度/参数数量/多重检验）
      2) validate_lookahead   —— 不是前视版本（时序因果 + 前缀不变性 prefix_ok）
      3) validate_statistics  —— 符合股票统计学规律（涨跌停边界/胜率分布/单票单日集中/
                                  牛熊基准分段/收益分布形态）
  · 所有检查只依赖标准 samples（每条至少含 ret/excess/signal，
    前视与统计检查还需要 code/buy_date/sell_date/prefix_ok）。

用法（模型回测脚本）：
    import backtest_spec_v3 as spec
    res = spec.evaluate(samples, years=..., universe_count=...,
                        require_validation=True, hold_days=3,
                        trade_dates=trade_dates, n_trials=1, n_params=...)
    print(res["validation"])
    assert res["production_qualified"]
"""
from collections import defaultdict
from statistics import NormalDist

import numpy as np

FEE = 0.0016

# 补充验证门槛（2026-12-26 用户定：除实盘标准外，还必须过这三类验证）
VAL_GATE = dict(
    # 防过拟合
    oos_win_min=50.0,           # 样本外胜率≥50%
    oos_exp_min=0.0,            # 样本外净期望>0
    oos_t_min=1.0,              # 样本外t≥1
    split_half_exp_min=0.0,     # 前后半段净期望均>0
    wf_pos_folds_min=2,         # 3段滚动至少2段正期望
    wf_worst_exp_min=-1.0,      # 最差滚动段净期望≥-1%
    yearly_pos_ratio=0.6,       # 有效年份正期望占比≥60%
    yearly_worst_exp_min=-1.0,  # 最差年份净期望≥-1%
    bootstrap_p_min=0.95,       # 月块bootstrap 95%置信下界>0
    concentration_top_frac=0.05,  # 去掉收益最高5%交易后仍正期望
    complexity_min_samples_per_param=10,  # 样本数/参数数≥10
    # 防前视
    require_prefix=True,        # 必须逐信号做“截断到信号日重算”前缀不变性验证
    # 股票统计规律
    max_single_code_share=0.15, # 单票信号占比≤15%
    max_single_day_share=0.15,  # 单日信号占比≤15%
    min_distinct_codes=50,      # 至少覆盖50只票
    min_distinct_months=12,     # 至少覆盖12个月
    win_max=90.0,               # 胜率>90%异常（疑似前视/数据错误）
    win_min=10.0,               # 胜率<10%异常
    sharpe_max=1.0,             # 单笔净期望/标准差>1.0异常偏高
    down_mkt_exp_min=-1.0,      # 基准下跌窗口净期望≥-1%（不能只靠牛市）
)


def _stats(samples):
    if not samples:
        return dict(n=0, win=0.0, exp=0.0, t=0.0, std=0.0, median=0.0)
    r = np.asarray([float(s["ret"]) for s in samples], dtype=float)
    r = r[np.isfinite(r)]
    n = len(r)
    if n == 0:
        return dict(n=0, win=0.0, exp=0.0, t=0.0, std=0.0, median=0.0)
    sd = float(np.std(r, ddof=1)) if n >= 2 else 0.0
    t = float(r.mean() / (sd / np.sqrt(n))) if n >= 2 and sd > 0 else 0.0
    return dict(n=n, win=float((r > 0).mean() * 100), exp=float(r.mean()),
                t=t, std=sd, median=float(np.median(r)))


def _native(obj):
    """递归转为 JSON 可序列化的原生类型。"""
    if isinstance(obj, dict):
        return {str(k): _native(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_native(v) for v in obj]
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.ndarray,)):
        return [_native(v) for v in obj.tolist()]
    return obj


def _round_stats(st, nd=4):
    return {k: (round(float(v), nd) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
            for k, v in st.items()}


# ============================ 1) 防过拟合 ============================
def validate_overfit(samples, years, n_trials=1, n_params=None):
    """样本外/滚动/分半/分年/收益集中度/bootstrap/多重检验/复杂度。"""
    problems = []
    checks = {}
    n = len(samples)
    if n < 100:
        problems.append("样本数%d<100，无法完成过拟合验证" % n)
    ordered = sorted(samples, key=lambda s: (str(s.get("signal", "")), str(s.get("code", ""))))
    full = _stats(ordered)
    checks["full"] = _round_stats(full)

    # 1) 样本外：按时间前70%内、后30%外
    split = int(n * 0.7)
    is_s = ordered[:split]
    oos_s = ordered[split:]
    if len(oos_s) < 30:
        problems.append("样本外样本%d<30，无法验证" % len(oos_s))
        checks["oos"] = _round_stats(_stats(oos_s))
        checks["oos_ok"] = False
    else:
        oos = _stats(oos_s)
        checks["oos"] = _round_stats(oos)
        oos_ok = (oos["win"] >= VAL_GATE["oos_win_min"]
                  and oos["exp"] > VAL_GATE["oos_exp_min"]
                  and oos["t"] >= VAL_GATE["oos_t_min"])
        checks["oos_ok"] = bool(oos_ok)
        if not oos_ok:
            problems.append("样本外不达标：胜率%.2f%%/期望%+.3f%%/t%.2f（要求胜率≥%.0f%%、期望>0、t≥%.1f）"
                            % (oos["win"], oos["exp"], oos["t"],
                               VAL_GATE["oos_win_min"], VAL_GATE["oos_t_min"]))

    # 2) 前后半段（时间顺序）均须正期望
    mid = n // 2
    h1, h2 = _stats(ordered[:mid]), _stats(ordered[mid:])
    checks["split_half"] = {"first": _round_stats(h1), "second": _round_stats(h2)}
    half_ok = (h1["n"] >= 20 and h2["n"] >= 20
               and h1["exp"] > VAL_GATE["split_half_exp_min"]
               and h2["exp"] > VAL_GATE["split_half_exp_min"])
    checks["split_half_ok"] = bool(half_ok)
    if not half_ok:
        problems.append("前后半段不稳定：前段%+.3f%%/后段%+.3f%%（要求均>0）"
                        % (h1["exp"], h2["exp"]))

    # 3) 滚动3段（时间顺序）：至少2段正期望、最差段不深于-1%
    folds = []
    if n >= 60:
        idx = np.array_split(np.arange(n), 3)
        for i, ix in enumerate(idx):
            st = _stats([ordered[j] for j in ix])
            folds.append(st)
        pos = sum(1 for st in folds if st["exp"] > 0)
        worst = min(st["exp"] for st in folds)
        wf_ok = (pos >= VAL_GATE["wf_pos_folds_min"]
                 and worst >= VAL_GATE["wf_worst_exp_min"])
        checks["walk_forward"] = {
            "folds": [_round_stats(st) for st in folds],
            "positive_folds": pos, "worst_exp": round(worst, 4), "ok": bool(wf_ok)}
        if not wf_ok:
            problems.append("滚动3段不稳定：正期望段%d/3，最差段%+.3f%%（要求≥2段正期望且最差≥-1%%）"
                            % (pos, worst))
    else:
        wf_ok = False
        checks["walk_forward"] = {"ok": False, "note": "样本不足60"}
        problems.append("样本数<60，无法做滚动3段验证")

    # 4) 分年稳定
    yearly = defaultdict(list)
    for s in ordered:
        yearly[str(s.get("signal", ""))[:4]].append(s)
    yearly_stats = {}
    for y, arr in sorted(yearly.items()):
        if len(arr) >= 20:
            yearly_stats[y] = _round_stats(_stats(arr))
    if yearly_stats:
        pos_y = sum(1 for st in yearly_stats.values() if st["exp"] > 0)
        need = max(1, int(np.ceil(len(yearly_stats) * VAL_GATE["yearly_pos_ratio"])))
        worst_y = min(st["exp"] for st in yearly_stats.values())
        yearly_ok = (pos_y >= need and worst_y >= VAL_GATE["yearly_worst_exp_min"])
        checks["yearly"] = {"years": yearly_stats, "positive": pos_y,
                            "need": need, "worst_exp": round(worst_y, 4), "ok": bool(yearly_ok)}
        if not yearly_ok:
            problems.append("分年不稳定：正期望年%d/%d（需≥%d），最差年%+.3f%%（需≥-1%%）"
                            % (pos_y, len(yearly_stats), need, worst_y))
    else:
        checks["yearly"] = {"ok": False, "note": "无单年≥20样本的年份"}
        problems.append("无单年≥20样本的年份，无法验证分年稳定")

    # 5) 收益集中度：去掉最高5%交易、最好月份、最好个股后仍须正期望
    rets = np.asarray([float(s["ret"]) for s in ordered], dtype=float)
    k = max(1, int(round(n * VAL_GATE["concentration_top_frac"])))
    rest = np.sort(rets)[:-k] if n > k else np.array([])
    rest_exp = float(rest.mean()) if len(rest) else 0.0
    by_month = defaultdict(list)
    by_code = defaultdict(list)
    for s in ordered:
        by_month[str(s.get("signal", ""))[:7]].append(float(s["ret"]))
        by_code[str(s.get("code", ""))].append(float(s["ret"]))
    def _drop_best(group):
        if len(group) <= 1:
            return []
        best_key = max(group.items(), key=lambda kv: sum(kv[1]))[0]
        return [x for k2, v in group.items() if k2 != best_key for x in v]
    month_rest = _drop_best(by_month)
    code_rest = _drop_best(by_code)
    m_rest_exp = float(np.mean(month_rest)) if month_rest else 0.0
    c_rest_exp = float(np.mean(code_rest)) if code_rest else 0.0
    conc_ok = (rest_exp > 0 and m_rest_exp > 0 and c_rest_exp > 0)
    checks["concentration"] = {
        "top5pct_removed_exp": round(rest_exp, 4),
        "best_month_removed_exp": round(m_rest_exp, 4),
        "best_code_removed_exp": round(c_rest_exp, 4),
        "ok": bool(conc_ok)}
    if not conc_ok:
        problems.append("收益过度集中：去掉最高5%%交易后%+.3f%%/去掉最好月份后%+.3f%%/去掉最好个股后%+.3f%%（需均>0）"
                        % (rest_exp, m_rest_exp, c_rest_exp))

    # 6) 月块 bootstrap：按月份整块重采样，95%置信下界>0
    month_blocks = [np.asarray(v, dtype=float) for v in by_month.values() if len(v)]
    if len(month_blocks) >= 6:
        rng = np.random.default_rng(20261226)
        means = []
        for _ in range(1000):
            pick = rng.integers(0, len(month_blocks), size=len(month_blocks))
            cat = np.concatenate([month_blocks[i] for i in pick])
            means.append(float(cat.mean()))
        lo = float(np.percentile(means, 5))
        boot_ok = lo > 0
        checks["bootstrap"] = {"months": len(month_blocks), "p05_mean": round(lo, 4),
                               "prob_mean_pos": round(float(np.mean(np.asarray(means) > 0)), 4),
                               "ok": bool(boot_ok)}
        if not boot_ok:
            problems.append("月块bootstrap 95%%置信下界%+.3f%%≤0，统计不稳健" % lo)
    else:
        checks["bootstrap"] = {"ok": False, "note": "有效月份<6"}
        problems.append("有效月份<6，无法做月块bootstrap")

    # 7) 多重检验校正（披露本轮尝试次数 n_trials；未披露按1处理）
    nt = max(1, int(n_trials or 1))
    t_thr = NormalDist().inv_cdf(1 - 0.025 / nt)
    mt_ok = full["t"] > t_thr
    checks["multiple_testing"] = {"n_trials": nt, "t": round(full["t"], 3),
                                  "t_threshold": round(float(t_thr), 3), "ok": bool(mt_ok)}
    if not mt_ok:
        problems.append("多重检验未过：t=%.2f ≤ 校正阈值%.2f（尝试%d次）"
                        % (full["t"], t_thr, nt))

    # 8) 复杂度：样本数/参数数
    if n_params is not None and n_params > 0:
        ratio = n / float(n_params)
        cx_ok = ratio >= VAL_GATE["complexity_min_samples_per_param"]
        checks["complexity"] = {"n_params": int(n_params), "samples_per_param": round(ratio, 1),
                                "ok": bool(cx_ok)}
        if not cx_ok:
            problems.append("参数过多：样本/参数=%.1f < %d，过拟合风险高"
                            % (ratio, VAL_GATE["complexity_min_samples_per_param"]))
    else:
        checks["complexity"] = {"ok": True, "note": "未提供 n_params（建议在更新记录披露）"}

    return _native({"ok": not problems, "problems": problems, "checks": checks,
                    "gate": {k: VAL_GATE[k] for k in (
                        "oos_win_min", "oos_exp_min", "oos_t_min",
                        "concentration_top_frac", "complexity_min_samples_per_param")}})


def validate_param_perturbation(variants, min_pass_ratio=0.8,
                                win_min=50.0, exp_min=0.0, t_min=1.0):
    """参数扰动稳定性（防过拟合）：对核心阈值做 ±10% 扰动后各版本结果汇总。

    variants: list of dict，每个元素为一个扰动版本的评估结果，
              至少含 win/exp/t（如 {"param": "B2_cl2_max+10%", "win": 55.2, "exp": 0.8, "t": 2.1}）。
    判定：至少 min_pass_ratio 的扰动版本满足 胜率≥win_min、净期望>exp_min、t≥t_min。
    """
    if not variants:
        return {"ok": False, "problems": ["未提供参数扰动结果（至少3个核心参数±10%）"],
                "checks": {"variants": []}}
    passed = 0
    detail = []
    for v in variants:
        ok = (float(v.get("win", 0)) >= win_min
              and float(v.get("exp", -9)) > exp_min
              and float(v.get("t", 0)) >= t_min)
        passed += int(ok)
        detail.append({"param": v.get("param", ""), "win": v.get("win"),
                       "exp": v.get("exp"), "t": v.get("t"), "ok": bool(ok)})
    ratio = passed / float(len(variants))
    problems = []
    if len(variants) < 3:
        problems.append("参数扰动版本<3个（至少3个核心参数）")
    if ratio < min_pass_ratio:
        problems.append("参数扰动通过率%.0f%%<%.0f%%（多数扰动版本指标崩塌=过拟合）"
                        % (ratio * 100, min_pass_ratio * 100))
    return _native({"ok": not problems, "problems": problems,
                    "checks": {"n": len(variants), "passed": passed,
                               "pass_ratio": round(ratio, 3),
                               "threshold": {"win_min": win_min, "exp_min": exp_min,
                                             "t_min": t_min, "min_pass_ratio": min_pass_ratio},
                               "variants": detail}})


# ============================ 2) 防前视 ============================
def validate_lookahead(samples, hold_days=3, trade_dates=None, require_prefix=True):
    """时序因果 + 前缀不变性（截断到信号日重算，结果必须一致）。"""
    problems = []
    n = len(samples)
    if n == 0:
        return {"ok": False, "problems": ["无样本"], "checks": {}}
    missing_dates = bad_order = bad_hold = missing_excess = 0
    prefix_false = prefix_none = prefix_true = 0
    tindex = {str(d): i for i, d in enumerate(trade_dates)} if trade_dates else None
    bad_prefix_codes = []
    for s in samples:
        sig = s.get("signal")
        bd = s.get("buy_date")
        sd = s.get("sell_date")
        if not sig or not bd or not sd:
            missing_dates += 1
        else:
            if not (str(sig) < str(bd) < str(sd)):
                bad_order += 1
            if tindex is not None and str(sig) in tindex and str(bd) in tindex and str(sd) in tindex:
                if (tindex[str(bd)] - tindex[str(sig)] != 1
                        or tindex[str(sd)] - tindex[str(sig)] != int(hold_days)):
                    bad_hold += 1
        if s.get("excess") is None:
            missing_excess += 1
        p = s.get("prefix_ok")
        if p is True:
            prefix_true += 1
        elif p is False:
            prefix_false += 1
            if len(bad_prefix_codes) < 10:
                bad_prefix_codes.append("%s@%s" % (s.get("code", ""), sig))
        else:
            prefix_none += 1
    checks = {
        "n": n,
        "timing_missing": missing_dates,
        "timing_order_violations": bad_order,
        "hold_days_violations": bad_hold,
        "hold_days_checked": tindex is not None,
        "missing_excess": missing_excess,
        "prefix_ok_true": prefix_true,
        "prefix_ok_false": prefix_false,
        "prefix_ok_missing": prefix_none,
        "prefix_false_examples": bad_prefix_codes,
        "hold_days": int(hold_days),
    }
    if missing_dates:
        problems.append("缺失 signal/buy_date/sell_date %d 条" % missing_dates)
    if bad_order:
        problems.append("时序违规 signal<buy<sell 不成立 %d 条" % bad_order)
    if bad_hold:
        problems.append("持有窗口违规：买入非S+1或卖出非S+%d %d 条" % (hold_days, bad_hold))
    if missing_excess:
        problems.append("缺失 excess %d 条" % missing_excess)
    if prefix_false:
        problems.append("前缀不变性失败 %d 条（示例 %s）" % (prefix_false, ", ".join(bad_prefix_codes)))
    if require_prefix and prefix_none:
        problems.append("缺少前缀不变性验证 prefix_ok %d 条（必须在信号日截断K线重算生产函数并比对）"
                        % prefix_none)
    return _native({"ok": not problems, "problems": problems, "checks": checks})


# ============================ 3) 股票统计学规律 ============================
def _limit_pct(code):
    c = str(code or "")[-6:]
    if c.startswith(("30", "688")):
        return 0.20
    if c.startswith(("8", "4", "920")):
        return 0.30
    return 0.10


def validate_statistics(samples, hold_days=3):
    """涨跌停边界/胜率/单笔夏普/集中度/牛熊分段/收益分布形态。"""
    problems = []
    n = len(samples)
    if n == 0:
        return {"ok": False, "problems": ["无样本"], "checks": {}}
    rets = np.asarray([float(s.get("ret", np.nan)) for s in samples], dtype=float)
    if not np.all(np.isfinite(rets)):
        problems.append("存在NaN/Inf收益 %d 条" % int((~np.isfinite(rets)).sum()))
    r = rets[np.isfinite(rets)]
    st = _stats([{"ret": x} for x in r])

    # 1) 单笔收益必须在板块涨跌停理论边界内（防数据错误/前视）
    # 2026-12-31 修正：买入价为 T+1 开盘价，T+1 开盘可在 ±L 内跳空，
    # 故理论上限 = (1+L)^hold_days/(1-L) - 1（最极端：T+1 跌停开盘后连板），
    # 下限 = (1-L)^hold_days/(1+L) - 1（最极端：T+1 涨停开盘后连跌）。
    # 旧式 ((1+L)^3-1) 以信号日收盘起算，会误杀「T+1 低开买入+三连板」的
    # 真实样本（如 600371 万向德农 2026-08-24：低开 7.72→10.49，+35.72%）。
    over = []
    for s in samples:
        ret = float(s.get("ret", 0.0))
        L = _limit_pct(s.get("code"))
        max_ret = ((1 + L) ** hold_days / (1 - L) - 1) * 100
        min_ret = ((1 - L) ** hold_days / (1 + L) - 1) * 100 - FEE * 100
        if ret > max_ret + 0.5 or ret < min_ret - 0.5:
            over.append({"code": s.get("code", ""), "signal": s.get("signal", ""),
                         "ret": round(ret, 2), "limit_pct": L * 100,
                         "range": [round(min_ret, 2), round(max_ret, 2)]})
    checks = {"n": n, "return_bounds_violations": len(over),
              "return_bounds_examples": over[:5]}
    if over:
        problems.append("单笔收益超出板块%s日涨跌停理论边界 %d 条（疑似数据错误/前视）"
                        % (hold_days, len(over)))

    # 2) 胜率与单笔夏普异常
    win = st["win"]
    checks["win_rate"] = round(win, 2)
    if n >= 50 and (win > VAL_GATE["win_max"] or win < VAL_GATE["win_min"]):
        problems.append("胜率%.2f%%异常（正常区间%.0f%%~%.0f%%，>90%%疑似前视/数据错误）"
                        % (win, VAL_GATE["win_min"], VAL_GATE["win_max"]))
    sharpe = (st["exp"] / st["std"]) if st["std"] > 0 else 0.0
    checks["per_trade_exp_over_std"] = round(sharpe, 3)
    if n >= 50 and sharpe > VAL_GATE["sharpe_max"]:
        problems.append("单笔净期望/标准差=%.2f>%.1f，异常偏高（疑似前视/口径虚高）"
                        % (sharpe, VAL_GATE["sharpe_max"]))

    # 3) 单票/单日集中度
    code_cnt = defaultdict(int)
    day_cnt = defaultdict(int)
    for s in samples:
        code_cnt[str(s.get("code", ""))] += 1
        day_cnt[str(s.get("signal", ""))[:10]] += 1
    max_code_share = max(code_cnt.values()) / n if code_cnt else 0.0
    max_day_share = max(day_cnt.values()) / n if day_cnt else 0.0
    checks["distinct_codes"] = len(code_cnt)
    checks["distinct_days"] = len(day_cnt)
    checks["distinct_months"] = len({str(s.get("signal", ""))[:7] for s in samples})
    checks["max_single_code_share"] = round(max_code_share, 4)
    checks["max_single_day_share"] = round(max_day_share, 4)
    if max_code_share > VAL_GATE["max_single_code_share"]:
        problems.append("单票信号占比%.1f%%>%.0f%%（样本不均衡）"
                        % (max_code_share * 100, VAL_GATE["max_single_code_share"] * 100))
    if max_day_share > VAL_GATE["max_single_day_share"]:
        problems.append("单日信号占比%.1f%%>%.0f%%（信号簇集/可能同一天批量形态）"
                        % (max_day_share * 100, VAL_GATE["max_single_day_share"] * 100))
    if n >= 100 and len(code_cnt) < VAL_GATE["min_distinct_codes"]:
        problems.append("覆盖个股%d<%.0f只（样本代表性不足）"
                        % (len(code_cnt), VAL_GATE["min_distinct_codes"]))
    if len({str(s.get("signal", ""))[:7] for s in samples}) < VAL_GATE["min_distinct_months"]:
        problems.append("覆盖月份<%.0f个月（跨月不足）" % VAL_GATE["min_distinct_months"])

    # 4) 牛熊基准分段（用 bench = ret - excess 推断同窗口沪深300收益）
    up, down = [], []
    for s in samples:
        if s.get("excess") is None:
            continue
        bench = float(s["ret"]) - float(s["excess"])
        (up if bench > 0 else down).append(s)
    up_st, down_st = _stats(up), _stats(down)
    checks["benchmark_up"] = _round_stats(up_st)
    checks["benchmark_down"] = _round_stats(down_st)
    if up_st["n"] >= 20 and down_st["n"] >= 20:
        if up_st["exp"] <= 0:
            problems.append("基准上涨窗口净期望%+.3f%%≤0（策略不赚钱）" % up_st["exp"])
        if down_st["exp"] < VAL_GATE["down_mkt_exp_min"]:
            problems.append("基准下跌窗口净期望%+.3f%%<%.1f%%（只靠牛市/单边行情）"
                            % (down_st["exp"], VAL_GATE["down_mkt_exp_min"]))
    else:
        checks["benchmark_note"] = "上涨/下跌窗口任一样本<20，仅作展示"

    # 5) 收益分布形态（报告，不硬性否决；极端值已由涨跌停边界拦截）
    if st["std"] > 0 and len(r) >= 20:
        z = (r - r.mean()) / st["std"]
        skew = float(np.mean(z ** 3))
        kurt = float(np.mean(z ** 4) - 3.0)
    else:
        skew = kurt = 0.0
    checks["distribution"] = {
        "mean": round(st["exp"], 4), "median": round(st["median"], 4),
        "std": round(st["std"], 4), "skew": round(skew, 3),
        "excess_kurtosis": round(kurt, 3),
        "p05": round(float(np.percentile(r, 5)), 3) if len(r) else 0.0,
        "p95": round(float(np.percentile(r, 95)), 3) if len(r) else 0.0,
    }

    return _native({"ok": not problems, "problems": problems, "checks": checks})


# ============================ 汇总 ============================
def validate_all(samples, years, hold_days=3, trade_dates=None,
                 n_trials=1, n_params=None, require_prefix=True):
    """三项补充验证汇总；任意一项不通过即 production_qualified=False。"""
    look = validate_lookahead(samples, hold_days=hold_days,
                              trade_dates=trade_dates, require_prefix=require_prefix)
    over = validate_overfit(samples, years=years, n_trials=n_trials, n_params=n_params)
    stat = validate_statistics(samples, hold_days=hold_days)
    problems = []
    for name, res in (("防前视", look), ("防过拟合", over), ("统计规律", stat)):
        for p in res.get("problems", []):
            problems.append("[%s] %s" % (name, p))
    return _native({
        "ok": bool(look["ok"] and over["ok"] and stat["ok"]),
        "problems": problems,
        "lookahead": look,
        "overfit": over,
        "statistics": stat,
        "gates": {k: VAL_GATE[k] for k in (
            "oos_win_min", "oos_exp_min", "oos_t_min",
            "concentration_top_frac", "max_single_code_share",
            "max_single_day_share", "win_max", "sharpe_max",
            "down_mkt_exp_min", "require_prefix")},
    })
