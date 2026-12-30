# -*- coding: utf-8 -*-
"""八项决策评分卡（2026-12-30 用户确认纳入评分系统）

与 backtest_spec_v3 的「六条 + 三项验证」并行，回答一个不同的问题：
六条/三项验证是「能不能用」的门禁，评分卡是「有多硬」的分级。

分级：6~8 分 → 可实盘；4~5 分 → 小仓观察；<=3 分 → 暂缓。

八项全部可由 samples 的 ret / excess / signal 三个字段推导，不依赖额外行情：
  ① 胜率           >= 55%
  ② 弱市期望       > 0      弱市 = 同窗口基准收益 <= 0（bench = ret - excess）
  ③ 日信号占比     < 15%    同一 signal 日最大信号数 / 总样本，识别信号簇集
  ④ 组合年化       > 20%    年信号数 × 单笔期望 / 6 仓
  ⑤ 尾部风险 p05   > -8%    5% 分位单笔收益
  ⑥ 参数稳健(WF)   >= 2/3   按 signal 时序切三段，正期望段数
  ⑦ 多重检验校正 t > 阈值   t > 1.96*sqrt(2*ln(n_trials))，默认 n_trials=30
  ⑧ 去优 5% 后期望 > 0      剔除最高 5% 收益后仍为正（不靠妖股）

用法：
    import score_card
    sc = score_card.score_card(samples, years=2.0, n_trials=30)
    print(score_card.render(sc))
"""
import math
from collections import Counter

import numpy as np

# 判定门槛（2026-12-30 用户确认）
TH = dict(
    win_min=55.0,
    weak_exp_min=0.0,
    day_share_max=15.0,
    port_ann_min=20.0,
    p05_min=-8.0,
    wf_folds=3,
    wf_min_folds=2,
    n_trials=30,
    top_cut_min=0.0,
)
SLOTS = 6          # 组合等权仓位数
LEVEL_OK = 6       # >=6 可实盘
LEVEL_WATCH = 4    # 4~5 小仓观察


def t_threshold(n_trials=TH['n_trials']):
    """Bonferroni 近似校正后的 t 门槛：测的次数越多，门槛越高。"""
    if n_trials is None or n_trials <= 1:
        return 1.96
    return 1.96 * math.sqrt(2.0 * math.log(n_trials))


def _tstat(r):
    r = np.asarray(r, dtype=float)
    if len(r) < 2:
        return 0.0
    sd = float(np.std(r, ddof=1))
    return float(np.mean(r) / (sd / math.sqrt(len(r)))) if sd > 0 else 0.0


def _empty_result(reason):
    return dict(score=0, level='暂缓', reason=reason, items=[],
                n=0, win=0.0, exp=0.0, t=0.0, t_thr=t_threshold(),
                weak_exp=None, weak_n=0, weak_valid=False, day_share=0.0,
                port_ann=0.0, p05=0.0, wf_pos=0, wf_total=0, wf_exps=[],
                top_cut=0.0)


def score_card(samples, years=2.0, n_trials=TH['n_trials'], slots=SLOTS):
    """计算八项评分卡。samples 每条至少含 ret、excess、signal。"""
    if not samples:
        return _empty_result('无样本')
    n = len(samples)
    rets = np.array([s['ret'] for s in samples], dtype=float)
    # excess 缺省时按 0 处理（弱市判定会退化为整体期望）
    exs = np.array([s.get('excess', 0.0) for s in samples], dtype=float)
    signals = [s.get('signal') or s.get('S') or '' for s in samples]

    years = max(float(years), 0.5)
    t_thr = t_threshold(n_trials)

    # ① 胜率
    win = float(100.0 * (rets > 0).mean())

    # ② 弱市期望：bench = ret - excess，bench <= 0 即同窗口基准下跌
    # 弱市样本 <10 条时结论不可靠，退回整体期望并在文案里标注（避免小样本误伤）
    bench = rets - exs
    weak_mask = bench <= 0
    weak_rets = rets[weak_mask]
    weak_n = int(len(weak_rets))
    weak_valid = weak_n >= 10
    weak_exp = float(weak_rets.mean()) if weak_n else None
    weak_eval = weak_exp if weak_valid else float(rets.mean())

    # ③ 日信号占比
    by_day = Counter(signals)
    max_day = max(by_day.values()) if by_day else 0
    day_share = float(100.0 * max_day / n) if n else 0.0

    # ④ 组合年化：年信号数 × 单笔期望 / 6 仓
    exp = float(rets.mean())
    port_ann = float((n / years) * exp / slots)

    # ⑤ 尾部风险 p05
    srt = np.sort(rets)
    p05 = float(srt[int(len(srt) * 0.05)]) if len(srt) > 1 else float(srt[0])

    # ⑥ 参数稳健：按 signal 时序切三段
    order = sorted(range(n), key=lambda i: (signals[i], samples[i].get('code', '')))
    rets_ts = rets[order]
    k = n // TH['wf_folds']
    wf_exps = []
    if k >= 1:
        for i in range(TH['wf_folds']):
            seg = rets_ts[i * k:(i + 1) * k] if i < TH['wf_folds'] - 1 else rets_ts[i * k:]
            wf_exps.append(float(seg.mean()) if len(seg) else 0.0)
    wf_pos = sum(1 for v in wf_exps if v > 0)
    wf_total = len(wf_exps)

    # ⑦ 多重检验校正 t
    t = _tstat(rets)

    # ⑧ 去优 5% 后期望
    cut = int(len(srt) * 0.95)
    top_cut = float(srt[:cut].mean()) if cut > 0 else float(srt.mean())

    items = [
        ('① 胜率', '%.1f%%' % win, '>=%.0f%%' % TH['win_min'], win >= TH['win_min']),
        ('② 弱市期望',
         ('%+.2f%% (n=%d)' % (weak_exp, weak_n)) if weak_valid
         else ('%+.2f%% (弱市样本%d不足,按整体)' % (weak_eval, weak_n)),
         '>0', weak_eval > TH['weak_exp_min']),
        ('③ 日信号占比', '%.1f%%' % day_share, '<%.0f%%' % TH['day_share_max'],
         day_share < TH['day_share_max']),
        ('④ 组合年化', '%+.1f%%' % port_ann, '>%.0f%%' % TH['port_ann_min'],
         port_ann > TH['port_ann_min']),
        ('⑤ 尾部风险 p05', '%+.2f%%' % p05, '>%.0f%%' % TH['p05_min'],
         p05 > TH['p05_min']),
        ('⑥ 参数稳健(WF)', '%d/%d 折正' % (wf_pos, wf_total), '>=%d/%d' % (TH['wf_min_folds'], TH['wf_folds']),
         wf_total > 0 and wf_pos >= TH['wf_min_folds']),
        ('⑦ 校正后 t', '%.2f' % t, '>%.2f' % t_thr, t > t_thr),
        ('⑧ 去优后期望', '%+.2f%%' % top_cut, '>0', top_cut > TH['top_cut_min']),
    ]

    score = sum(1 for it in items if it[3])
    # 样本 <200 时统计不可靠（与 check_full_sample 同口径），结论降级标注
    sample_ok = n >= 200
    if score >= LEVEL_OK:
        level = '可实盘' if sample_ok else '可实盘(样本<200,仅供参考)'
    elif score >= LEVEL_WATCH:
        level = '小仓观察' if sample_ok else '小仓观察(样本<200)'
    else:
        level = '暂缓'

    return dict(score=score, level=level, reason='', items=items,
                n=n, sample_ok=sample_ok,
                win=win, exp=exp, t=t, t_thr=t_thr,
                weak_exp=weak_exp, weak_n=weak_n, weak_valid=weak_valid,
                day_share=day_share,
                port_ann=port_ann, p05=p05, wf_pos=wf_pos, wf_total=wf_total,
                wf_exps=wf_exps, top_cut=top_cut,
                judgment={k: v for k, _, _, v in [(a, b, c, d) for a, b, c, d in items]})


def render(sc, title=None):
    """把评分卡渲染成可读文本块。"""
    lines = []
    head = '八项决策评分卡' + ('：' + title if title else '')
    lines.append('=' * 68)
    lines.append(head)
    lines.append('=' * 68)
    if sc.get('reason'):
        lines.append('  %s' % sc['reason'])
        return '\n'.join(lines)
    lines.append('样本 %d | 胜率 %.1f%% | 期望 %+.2f%% | t %.2f(门槛%.2f) | 组合年化 %+.1f%%'
                 % (sc['n'], sc['win'], sc['exp'], sc['t'], sc['t_thr'], sc['port_ann']))
    lines.append('-' * 68)
    for name, actual, thr, ok in sc['items']:
        lines.append('%-18s%18s%12s   %s' % (name, actual, thr, '✅' if ok else '❌'))
    lines.append('-' * 68)
    lines.append('评分 %d/8 → %s' % (sc['score'], sc['level']))
    if not sc.get('sample_ok', True):
        lines.append('⚠ 样本 %d<200，t/年化等统计不可靠，评分仅供参考，不得单独作为上线依据'
                     % sc['n'])
    return '\n'.join(lines)
