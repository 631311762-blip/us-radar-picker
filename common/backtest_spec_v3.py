# -*- coding: utf-8 -*-
"""回溯口径与实盘资格规范 v3.0 —— 所有模型强制通用。
提供：统一的收益口径、六指标计算、实盘资格判定、全样本校验。
任何模型回测应 import 本模块，用 evaluate() 产出标准结论。

铁律一：全样本强制（禁止小样本/子集下结论）
铁律二：六条标准全达标才可实盘
2026-12-26 增补（common/backtest_validation.py）：
  铁律三 防过拟合 / 铁律四 防前视 / 铁律五 股票统计学规律。
  模型更新时 evaluate(..., require_validation=True) 后，必须看 production_qualified。
"""
import numpy as np
from collections import defaultdict

FEE = 0.0016          # 扣费0.16%往返
HOLD = 3              # 默认持有3日(D+3收盘卖)
# 实盘达标门槛（2026-12-19 修正：取消胜率/净期望上限，按用户确认标准）
GATE = dict(
    win_lo=55.0,                  # ① 扣费后胜率 >55%（无上限）
    exp_lo=0.3,                   # ② 单笔净期望 ≥+0.3%（无上限）
    t_min=2.0,                    # ③ t统计 >2
    ann_excess_min=10.0,          # ⑤ 年化超额 >10%
    # ④ 跨月稳定：正期望月占比≥60%（最差月与月胜率标准差作参考输出）
    # ⑥ 最大回撤：组合口径 >-20%
)

def net_return(buy, sell, fee=FEE):
    """净收益率(%)，扣费后。buy/sell 为价格。"""
    return ((sell - buy) / buy - fee) * 100

def tstat(r):
    r = np.asarray(r, dtype=float)
    return float(np.mean(r) / (np.std(r, ddof=1) / np.sqrt(len(r)))) if len(r) >= 2 else 0.0

def max_drawdown(rets):
    """信号时序累计回撤(%)。组合口径回撤需单独计算后传入 override。"""
    cum = np.cumsum(np.asarray(rets, dtype=float))
    peak = np.maximum.accumulate(cum)
    return float((cum - peak).min()) if len(cum) else 0.0

def check_full_sample(sample_count, universe_count, signals_per_code=None, years=1):
    """铁律一校验：全样本？返回 (是否合规, 原因列表)。
    sample_count     : 回测信号条数
    universe_count   : 全市场标的数
    signals_per_code : 可选，每只票信号数（检测是否被截断为1）
    years            : 覆盖年数
    """
    problems = []
    if years < 2:
        problems.append("区间不足2年(当前%.1f年)，必须跨弱市+强市" % years)
    if signals_per_code is not None:
        if max(signals_per_code) <= 1:
            problems.append("每只票仅1个信号，疑似break截断，必须用全量信号")
    if sample_count < 200:
        problems.append("信号数%d<200，样本过小，t统计不可靠" % sample_count)
    return (len(problems) == 0, problems)

def evaluate(samples, years=2, universe_count=None, signals_per_code=None,
             max_dd_override=None, ann_excess_override=None, verbose=True,
             require_validation=False, hold_days=3, trade_dates=None,
             n_trials=1, n_params=None, with_score_card=True,
             score_card_trials=30):
    """按v3标准评估一批信号，产出六指标 + 实盘资格判定。
    samples: list of dict，每条至少含 'ret'(净收益%) 和 'excess'(超额%)、'signal'(日期YYYY-MM-DD)。
    2026-12-26：require_validation=True 时额外执行三项补充验证
      （防前视/防过拟合/股票统计规律，见 common/backtest_validation.py），
      最终实盘资格看 production_qualified（六条 + 三项验证全过）。
    """
    rets = np.array([s['ret'] for s in samples], dtype=float)
    exs = np.array([s['excess'] for s in samples], dtype=float)

    # 全样本校验
    ok, problems = check_full_sample(len(samples), universe_count or len(samples),
                                     signals_per_code, years)

    # 六指标
    win = float(100 * (rets > 0).mean())
    exp = float(rets.mean())
    t = tstat(rets)
    ex_mean = float(exs.mean())
    # 年化超额: 单笔超额 × 年均信号数
    ann_excess = ann_excess_override if ann_excess_override is not None else ex_mean * (len(samples) / years)
    mdd = max_dd_override if max_dd_override is not None else max_drawdown(rets)

    # 跨月稳定
    monthly = defaultdict(list)
    for s in samples:
        monthly[s['signal'][:7]].append(s['ret'])
    mw = [100 * np.mean(np.array(v) > 0) for v in monthly.values()]
    m_pos = sum(1 for v in monthly.values() if np.mean(v) > 0)
    mw_std = float(np.std(mw)) if mw else 0.0
    worst_month = min((np.mean(v) for v in monthly.values()), default=0.0)

    # 逐条达标判定
    j = {}
    j['①胜率'] = win > GATE['win_lo']
    j['②净期望'] = exp >= GATE['exp_lo']
    j['③t统计'] = t > GATE['t_min']
    j['④跨月稳定'] = (m_pos >= 0.6 * len(monthly)) if monthly else False
    j['⑤年化超额'] = ann_excess > GATE['ann_excess_min']
    j['⑥最大回撤'] = mdd > -20.0   # 可控：组合口径回撤不深于-20%

    qualified = all(j.values()) and ok

    validation = None
    validation_ok = None
    production_qualified = qualified
    if require_validation:
        try:
            import backtest_validation as bv
            validation = bv.validate_all(
                samples, years=years, hold_days=hold_days, trade_dates=trade_dates,
                n_trials=n_trials, n_params=n_params)
        except Exception as _e:  # 验证脚本异常按不通过处理，绝不放行
            validation = {"ok": False, "problems": ["补充验证执行异常: %s" % _e]}
        validation_ok = bool(validation.get("ok"))
        production_qualified = bool(qualified and validation_ok)

    # 八项决策评分卡（2026-12-30 纳入评分系统）
    sc = None
    if with_score_card:
        try:
            import score_card as _sc
            sc = _sc.score_card(samples, years=years, n_trials=score_card_trials)
        except Exception as _e:
            sc = {"score": 0, "level": "暂缓", "reason": "评分卡执行异常: %s" % _e,
                  "items": [], "n": len(samples)}

    if verbose:
        print('=' * 68)
        print('回溯规范 v3.1 · 实盘资格评估（六条 + 防过拟合/防前视/统计规律）')
        print('=' * 68)
        print('样本数 %d | 区间 %d年 | 全样本校验: %s' % (len(samples), years, '✓合规' if ok else '✗作废'))
        for p in problems:
            print('   ✗', p)
        print('① 扣费后胜率 : %.2f%%  [%s] 门槛>55%%' % (win, '✓' if j['①胜率'] else '✗'))
        print('② 单笔净期望 : %+.3f%% [%s] 门槛≥+0.3%%' % (exp, '✓' if j['②净期望'] else '✗'))
        print('③ t统计      : %.3f  [%s] 门槛>2' % (t, '✓' if j['③t统计'] else '✗'))
        print('④ 跨月稳定   : 正期望月%d/%d 最差月%.2f%% [%s]' % (m_pos, len(monthly), worst_month, '✓' if j['④跨月稳定'] else '✗'))
        print('⑤ 年化超额   : %+.2f%% [%s] 门槛>10%%' % (ann_excess, '✓' if j['⑤年化超额'] else '✗'))
        print('⑥ 最大回撤   : %.2f%% [%s] 门槛>-20%%' % (mdd, '✓' if j['⑥最大回撤'] else '✗'))
        if validation is not None:
            print('-' * 68)
            print('三项补充验证: %s' % ('✓全过' if validation_ok else '✗未通过'))
            for label, key in (('防前视', 'lookahead'), ('防过拟合', 'overfit'), ('统计规律', 'statistics')):
                sub = validation.get(key) or {}
                print('  %-6s : %s' % (label, '✓' if sub.get('ok') else '✗'))
            for p in validation.get('problems', []):
                print('   ✗', p)
        print('-' * 68)
        if require_validation:
            print('最终判定:', '✅ 可实盘（六条+三项验证全过）' if production_qualified
                  else '❌ 不可实盘/不可用于更新（六条=%s 三项验证=%s）'
                  % ('✓' if qualified else '✗', '✓' if validation_ok else '✗'))
        else:
            print('判定:', '✅ 可实盘（六条全达标）' if qualified else '❌ 不可实盘')
        if not ok:
            print('   ⚠ 全样本校验未通过，以上指标一律作废，不作为结论')
        if sc is not None:
            import score_card as _scmod
            print(_scmod.render(sc))

    return dict(qualified=qualified, full_sample_ok=ok, problems=problems,
                win=win, exp=exp, t=t, ann_excess=ann_excess, max_dd=mdd,
                mw_std=mw_std, m_pos=m_pos, m_total=len(monthly),
                worst_month=worst_month, judgments=j,
                validation=validation, validation_ok=validation_ok,
                production_qualified=production_qualified,
                score_card=sc,
                score_card_score=(sc or {}).get('score', 0),
                score_card_level=(sc or {}).get('level', '暂缓'),
                # 最终可交易：生产资格 + 评分卡 >=6/8 双门槛
                tradable=bool(production_qualified and (sc or {}).get('score', 0) >= 6))
