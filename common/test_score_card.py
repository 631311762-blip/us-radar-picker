# -*- coding: utf-8 -*-
"""八项决策评分卡单测：验证 score_card 计算口径。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import score_card as SC


def _sample(ret, excess, signal, code='000001'):
    return dict(ret=ret, excess=excess, signal=signal, code=code)


def test_all_pass():
    """全部达标的理想样本：8/8。"""
    samples = []
    # 200 条，每日最多 2 条，收益普遍为正且稳定
    for i in range(200):
        day = '2025-%02d-%02d' % (1 + i // 20, 1 + i % 20)
        ret = 3.0 if i % 3 else -0.5
        samples.append(_sample(ret, ret - 1.0, day, '0000%02d' % (i % 50)))
    sc = SC.score_card(samples, years=2.0, n_trials=30)
    assert sc['score'] >= 6, sc['score']
    assert sc['level'] in ('可实盘', '小仓观察')


def test_weak_market_calc():
    """弱市期望：bench = ret - excess <= 0 的样本。"""
    samples = [
        _sample(5.0, 3.0, '2025-01-02'),   # bench=2>0 强市
        _sample(-2.0, 1.0, '2025-01-03'),  # bench=-3<=0 弱市
        _sample(4.0, 6.0, '2025-01-06'),   # bench=-2<=0 弱市
    ]
    sc = SC.score_card(samples, years=1.0)
    assert sc['weak_n'] == 2, sc['weak_n']
    assert abs(sc['weak_exp'] - 1.0) < 1e-6, sc['weak_exp']  # (-2+4)/2


def test_day_share():
    """日信号占比：同日最大簇 / 总数。"""
    samples = [_sample(1.0, 0.0, '2025-01-02') for _ in range(3)]
    samples += [_sample(1.0, 0.0, '2025-01-03') for _ in range(7)]
    sc = SC.score_card(samples, years=1.0)
    assert abs(sc['day_share'] - 70.0) < 1e-6, sc['day_share']
    assert not sc['items'][2][3]  # 超过 15% → 不通过


def test_p05_and_top_cut():
    """p05 与去优 5%：极端收益应被剔除。"""
    samples = [_sample(-1.0, 0.0, '2025-01-%02d' % (1 + i % 28)) for i in range(95)]
    samples += [_sample(50.0, 0.0, '2025-02-%02d' % (1 + i % 5)) for i in range(5)]
    sc = SC.score_card(samples, years=1.0)
    assert sc['top_cut'] < 5.0, sc['top_cut']  # 去掉 5 条 +50% 后应接近 -1%
    assert abs(sc['top_cut'] - (-1.0)) < 0.51, sc['top_cut']


def test_t_threshold():
    """t 门槛随 n_trials 上升。"""
    assert abs(SC.t_threshold(1) - 1.96) < 0.01
    assert SC.t_threshold(10) > 3.0
    assert SC.t_threshold(30) > 5.0
    assert SC.t_threshold(30) < 5.2


def test_empty():
    sc = SC.score_card([], years=2.0)
    assert sc['score'] == 0 and sc['level'] == '暂缓'


def test_levels():
    """分级边界：6 分可实盘，4~5 小仓观察，<=3 暂缓。"""
    assert SC.LEVEL_OK == 6 and SC.LEVEL_WATCH == 4


if __name__ == '__main__':
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and callable(fn):
            fn()
            print('PASS', name)
    print('all score_card tests passed')
