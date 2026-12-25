# -*- coding: utf-8 -*-
"""
f10 概念题材「启动状态 + 个股潜在龙头」精简标签（四大模型共用）
=====================================================================
由 theme_attr.tag_codes() 自动附加到每只样本票的题材标签后，
四个模型（怡达/奥雅/破位/莲花）零改动即可生效。

设计原则（与 theme_attr 一致）：
  1. 完全基于仓库内共享K线 + f10 题材库，零外网请求，云端/本地一致。
  2. 按天缓存 common/state/theme_attr/YYYY-MM-DD.radar.json，四模型只算一次。
  3. 失败安全：任何异常返回空标签，绝不阻断选股与推送。

题材库：kaizhong/state/f10.json 的 concepts（过滤交易属性噪音后 399 真题材）。
实证依据（题材龙头最早识别研究 2026-12-08）：
  - 题材启动：涨停占比≥8%、超大盘≥3pct、上涨占比≥80%（概念题材比行业分散，门槛略高）
  - 早期龙头信号：缩量封板（封板质量正 + 量比负，越小越好），连板高度负向
  - 命中率：缩量封板单因子 Top1 命中 25.4%（随机 10.9%）

标签格式（拼在票后）：
  {题材}·{启动状态}·{个股定位}
  例：算力概念·✅启动确认·🔥潜龙①(缩量封板)
      机器人概念·⚡今日启动·未封板
  平静题材不显示（返回空），避免刷屏。

独立运行：
  python3 common/theme_radar.py 000158 300339 --date 2026-12-07
"""
import os
import sys
import json
import argparse
from collections import defaultdict
from datetime import datetime

import numpy as np

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _REPO)
sys.path.insert(0, os.path.join(_REPO, "common"))

try:
    import market_store as mstore
    _CM = mstore.MarketStore()
except Exception as _e:
    _CM = None
    print("[theme_radar] MarketStore 初始化失败: %s" % _e, file=sys.stderr)

F10_PATH = os.path.join(_REPO, "kaizhong", "state", "f10.json")
CACHE_DIR = os.path.join(_REPO, "common", "state", "theme_attr")
LOOKBACK = 30

# 交易属性噪音（与 leader_early.py 完全一致）
NOISE_PAT = ['融资融券', '深股通', '沪股通', '京股通', '机构重仓', '基金重仓', '基金减仓', '基金增仓',
    'QFII', '社保重仓', '险资', '保险重仓', '券商重仓', '私募重仓', '私募新进', 'HS300', '深成500',
    '中证500', '上证380', '富时罗素', '标准普尔', 'MSCI', '创业板综', '深证100R', '上证50', '中证1000',
    '科创50', '破净', '破发', '破增发', '连续亏损', '微利股', '预增', '预减', '首亏', '扭亏', '价值股',
    '成长股', '大盘股', '中盘股', '小盘股', '微盘股', '低市盈率', '低市净率', '高市盈率', '高市净率',
    '昨日', '最近多板', '连板', '涨停', '东方财富热股', '题材股', '趋势股', '新股', '次新股', '转债标的',
    'AH股', 'AB股', 'B股', 'H股', '红筹', '注册制', '股权激励', '回购', '增持', '减持', '质押', '解禁',
    '举牌', '风格', '行业龙头', '专精特新', '一带一路', '西部大开发', '长江三角', '粤港', '雄安',
    '京津冀', '成渝', '东北振兴', '自贸', '特区', '小盘成长', '小盘价值', '中盘成长', '中盘价值',
    '低价股', '高价股', '超跌股', 'ST股', '低价', '股权分散', '破净股', '长期破净']

# 启动阈值（概念题材口径）
LU_PCT_MIN = 8.0     # 题材涨停占比 ≥8%
EX_LU_MIN = 3.0      # 超额涨停占比 ≥3pct
UP_RATIO_MIN = 80.0  # 上涨占比 ≥80%
MIN_MEMBERS = 15     # 题材最少成分股


def is_noise(c):
    return any(p in c for p in NOISE_PAT)


def _code(x):
    code = str(x).strip()
    if code.startswith(("sh", "sz", "bj")):
        code = code[2:]
    return code.zfill(6)


_F10 = {}


def _load_themes():
    """从 f10.json 反查 {题材: [codes]}（过滤噪音、≥15只成分），f10 只加载一次"""
    global _F10
    try:
        with open(F10_PATH, encoding="utf-8") as f:
            _F10 = json.load(f)
    except Exception as e:
        print("[theme_radar] f10 加载失败: %s" % e, file=sys.stderr)
        _F10 = {}
        return {}
    theme_codes = defaultdict(list)
    for code, row in _F10.items():
        for c in (row.get("concepts", "") or "").split(","):
            c = c.strip()
            if c and not is_noise(c):
                theme_codes[c].append(_code(code))
    return {t: cs for t, cs in theme_codes.items() if len(cs) >= MIN_MEMBERS}


THEMES = _load_themes()


def _stock_themes(code):
    """单只票的真题材列表（从内存 f10 反查，过滤噪音）"""
    row = _F10.get(code, {})
    return [c.strip() for c in (row.get("concepts", "") or "").split(",")
            if c.strip() and not is_noise(c) and c.strip() in THEMES]


def _cache_path(date):
    return os.path.join(CACHE_DIR, (date or "latest") + ".radar.json")


def _load_cache(date):
    try:
        with open(_cache_path(date), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cache(date, data):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_path(date) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _cache_path(date))
    except Exception as e:
        print("[theme_radar] 缓存写入失败(不影响判定): %s" % e, file=sys.stderr)


def _lim(code):
    # 2026-12-25 修订：北交所(8/4/92 开头)涨停幅度为 30%，旧版误用 9.5%
    # 导致北交所占炸板退潮事件 13.9%(1672条)。主板 9.5%、双创 19.5% 不变。
    if code.startswith(("30", "68")):
        return 19.5
    if code.startswith(("8", "4", "92")):
        return 29.5
    return 9.5


def _load_market(date):
    """全市场最近 LOOKBACK 日 bar，返回 (by_date, dates)。
    只读最近 LOOKBACK 个分片（而非 2024 年至今全量），避免拖慢四模型推送。"""
    if _CM is None:
        return {}, []
    try:
        all_dates = _CM._dates(end=date)
        start = all_dates[-LOOKBACK] if len(all_dates) > LOOKBACK else (all_dates[0] if all_dates else None)
        bars = _CM.load_many(None, start=start, end=date)
    except Exception as e:
        print("[theme_radar] 行情加载失败: %s" % e, file=sys.stderr)
        return {}, []
    by_date = {}
    all_dates = set()
    for c, seq in bars.items():
        m = {str(b.get("date", ""))[:10]: b for b in seq}
        by_date[c] = m
        all_dates.update(m)
    return by_date, sorted(all_dates)


def _prev_close(code, d, dates):
    m = _MARKET.get(code, {})
    k = dates.index(d) if d in dates else -1
    for j in range(k - 1, -1, -1):
        b = m.get(dates[j])
        if b and float(b["close"]) > 0:
            return float(b["close"])
    return None


def _streak(code, d, dates):
    """截至 d 日的连续涨停天数"""
    m = _MARKET.get(code, {})
    k = dates.index(d) if d in dates else -1
    s = 0
    for j in range(k, -1, -1):
        pc = _prev_close(code, dates[j], dates)
        b = m.get(dates[j])
        if not b or not pc or j == 0:
            break
        chg = (float(b["close"]) / pc - 1) * 100
        if chg >= _lim(code):
            s += 1
        else:
            break
    return s


def _theme_state(theme, asof, dates, base_lu):
    """题材当日状态：涨停占比/超额/上涨占比/连板高度 + 启动判定"""
    codes = [c for c in THEMES.get(theme, []) if c in _MARKET]
    lu_codes, ups = [], []
    for c in codes:
        pc = _prev_close(c, asof, dates)
        b = _MARKET[c].get(asof)
        if not b or not pc or pc <= 0:
            continue
        chg = (float(b["close"]) / pc - 1) * 100
        ups.append(chg > 0)
        if chg >= _lim(c):
            lu_codes.append(c)
    if len(ups) < 10:
        return None
    lu_pct = len(lu_codes) / len(codes) * 100
    up = float(np.mean(ups)) * 100
    ex_lu = lu_pct - base_lu
    ms = max([_streak(c, asof, dates) for c in lu_codes], default=0)
    started = lu_pct >= LU_PCT_MIN and ex_lu >= EX_LU_MIN and up >= UP_RATIO_MIN
    # 延续排除：前一日涨停占比已达当日 80%（非首日）
    continued = False
    if started:
        k = dates.index(asof)
        if k > 0:
            pd = dates[k - 1]
            p_lu = 0
            for c in codes:
                pc = _prev_close(c, pd, dates)
                b = _MARKET[c].get(pd)
                if pc and b and pc > 0 and (float(b["close"]) / pc - 1) * 100 >= _lim(c):
                    p_lu += 1
            if p_lu / len(codes) * 100 >= lu_pct * 0.8:
                continued = True
    return dict(lu_pct=lu_pct, ex_lu=ex_lu, up=up, ms=ms,
                lu_codes=lu_codes, started=started, continued=continued,
                n=len(codes))


def _features(code, asof, dates):
    """封板质量/一字板/量比（缩量封板核心信号）"""
    m = _MARKET.get(code, {})
    b = m.get(asof)
    if not b:
        return None
    k = dates.index(asof) if asof in dates else -1
    if k < 3:
        return None
    o, h, l, c = (float(b[x]) for x in ("open", "high", "low", "close"))
    v = float(b["volume"])
    rng = h - l
    seal = (c - l) / rng if rng > 0 else 1.0
    one_word = 1.0 if (abs(o - h) < 1e-6 and abs(l - h) < 1e-6) else 0.0
    v_hist = []
    for j in range(k - 5, k):
        bb = m.get(dates[j])
        if bb:
            v_hist.append(float(bb["volume"]))
    v5 = float(np.mean(v_hist)) if v_hist else v
    vol_ratio = v / v5 if v5 > 0 else 1.0
    return dict(seal=seal, one_word=one_word, vol_ratio=vol_ratio)


def _rank(vals):
    a = np.asarray(vals, dtype=float)
    if len(a) <= 1:
        return np.zeros(len(a))
    return np.argsort(np.argsort(a)).astype(float)


def _candidate_rank(theme, st, asof, dates):
    """题材当日涨停候选的缩量封板评分排名 {code: (名次, 总数)}"""
    cands = st["lu_codes"]
    if len(cands) < 2:
        return {}
    feats = {}
    for c in cands:
        f = _features(c, asof, dates)
        if f:
            feats[c] = f
    if not feats:
        return {}
    codes = list(feats)
    # 最优组合：封板质量正 + 量比负（缩量好）；早期连板高度负向，不纳入
    seal_r = _rank([feats[c]["seal"] for c in codes])
    vol_r = _rank([feats[c]["vol_ratio"] for c in codes])
    score = seal_r - vol_r
    order = np.argsort(-score)
    return {codes[i]: (int(list(order).index(i)) + 1, len(codes)) for i in range(len(codes))}


def _position(code, theme, st, asof, dates, rank_cache):
    """个股在该题材的定位标签"""
    pc = _prev_close(code, asof, dates)
    b = _MARKET.get(code, {}).get(asof)
    if not b or not pc or pc <= 0:
        return ""
    chg = (float(b["close"]) / pc - 1) * 100
    if chg < _lim(code):
        return "未封板"
    if not st["started"]:
        return "涨停"
    if theme not in rank_cache:
        rank_cache[theme] = _candidate_rank(theme, st, asof, dates)
    rk = rank_cache[theme].get(code)
    if not rk:
        return "涨停"
    rank, total = rk
    if rank == 1:
        return "🔥潜龙①(缩量封板)"
    if rank <= 3:
        return "🔥候补T%d" % rank
    return "跟风涨停"


_MARKET = {}
_DATES = []
_BASE_LU = 0.0
_STATE_CACHE = {}
_RANK_CACHE = {}


def radar_tags(codes, date=None):
    """主接口：{code: 精简雷达标签}。失败安全，无信号返回空。"""
    global _MARKET, _DATES, _BASE_LU, _STATE_CACHE, _RANK_CACHE
    if _CM is None or not THEMES:
        return {}
    codes = [_code(c) for c in codes if str(c).strip()]
    if not codes:
        return {}
    date = date or datetime.now().strftime("%Y-%m-%d")
    cache = _load_cache(date)
    need = [c for c in codes if c not in cache]
    if not need:
        return {c: cache[c] for c in codes if c in cache and cache[c]}

    _MARKET, dates = _load_market(date)
    if not dates:
        return {}
    asof = min(date, dates[-1])
    if asof not in dates[-5:]:
        asof = dates[-1]
    _DATES = dates
    # 全市场当日涨停占比基准
    lu = tot = 0
    for c, m in _MARKET.items():
        b = m.get(asof)
        pc = _prev_close(c, asof, dates)
        if b and pc and pc > 0:
            tot += 1
            if (float(b["close"]) / pc - 1) * 100 >= _lim(c):
                lu += 1
    _BASE_LU = lu / tot * 100 if tot else 0
    _STATE_CACHE = {}
    _RANK_CACHE = {}

    def get_state(t):
        if t not in _STATE_CACHE:
            _STATE_CACHE[t] = _theme_state(t, asof, dates, _BASE_LU)
        return _STATE_CACHE[t]

    for c in need:
        themes = _stock_themes(c)
        if not themes:
            cache[c] = ""
            continue
        # 该票当日是否涨停
        pc = _prev_close(c, asof, dates)
        b = _MARKET.get(c, {}).get(asof)
        is_lu = bool(b and pc and pc > 0 and
                     (float(b["close"]) / pc - 1) * 100 >= _lim(c))

        # 只看真正启动的题材（严格门槛），不标"偏热"避免刷屏
        started = []
        for t in themes:
            st = get_state(t)
            if st and st["started"]:
                started.append((t, st))
        if not started:
            cache[c] = ""
            continue

        # 二级确认：昨日已启动、今日延续为'启动确认'（题材级，取超额最大者）
        cont_themes = [(t, st) for t, st in started if st["continued"]]

        if is_lu:
            # 涨停票：在其启动题材中，取缩量封板排名最靠前者（最能反映龙头地位）
            ranked_picks = []
            for t, st in started:
                if t not in _RANK_CACHE:
                    _RANK_CACHE[t] = _candidate_rank(t, st, asof, dates)
                rk = _RANK_CACHE[t].get(c)
                if rk:
                    ranked_picks.append((rk[0], t, st, rk[1]))
            if ranked_picks:
                # 排名升序；同名次时优先成分股更多的题材（更有含金量）
                ranked_picks.sort(key=lambda x: (x[0], -x[3]))
                rank, t, st, total = ranked_picks[0]
                state_label = "✅启动确认" if st["continued"] and st["ms"] >= 2 else "⚡今日启动"
                if rank == 1:
                    pos = "🔥潜龙①(缩量封板)"
                elif rank <= 3:
                    pos = "🔥候补T%d" % rank
                else:
                    pos = "跟风涨停"
                cache[c] = "%s·%s·%s(封板T%d/%d)" % (t, state_label, pos, rank, total)
            else:
                cache[c] = ""
        else:
            # 未涨停票：取超额最大的启动题材，标为跟随/未封板
            t, st = max(started, key=lambda x: x[1]["ex_lu"])
            state_label = "✅启动确认" if st["continued"] and st["ms"] >= 2 else "⚡今日启动"
            cache[c] = "%s·%s·未封板跟随" % (t, state_label)

    _save_cache(date, cache)
    return {c: cache[c] for c in codes if c in cache and cache[c]}


def _follow_cache_path(date):
    """历史跟踪段标签的独立缓存（与当日段 *.radar.json 隔离，互不污染）"""
    return os.path.join(CACHE_DIR, (date or "latest") + ".radar-follow.json")


def _load_follow_cache(date):
    try:
        with open(_follow_cache_path(date), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_follow_cache(date, data):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _follow_cache_path(date) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _follow_cache_path(date))
    except Exception as e:
        print("[theme_radar] 跟踪段缓存写入失败(不影响判定): %s" % e, file=sys.stderr)


def radar_follow_tags(codes, date=None):
    """历史跟踪段专用：用【当天】行情重算题材状态+龙头定位（每天刷新）。

    与 radar_tags（当日新信号段）的区别：
      1. 独立缓存（*.radar-follow.json），不污染当日段；
      2. 新增退潮枚举：触板未封=⚠️炸板退潮、题材熄火且收跌=↘题材退潮；
      3. 封板票按当天缩量封板排名重新定位——故"跟风缩量转强"会自动升级为潜龙。

    失败安全：无信号返回空串，异常不抛出。返回 {code: label}。"""
    global _MARKET, _DATES, _BASE_LU, _STATE_CACHE, _RANK_CACHE
    if _CM is None or not THEMES:
        return {}
    codes = [_code(c) for c in codes if str(c).strip()]
    if not codes:
        return {}
    date = date or datetime.now().strftime("%Y-%m-%d")
    # 兼容 "12-08" 短日期，统一补成当年完整日期（保证缓存 key 一致）
    if len(date) < 10:
        date = datetime.now().strftime("%Y-") + date
    cache = _load_follow_cache(date)
    need = [c for c in codes if c not in cache]
    if not need:
        return {c: cache[c] for c in codes if c in cache and cache[c]}

    # 行情加载：若当日段已加载过同一天则复用，避免二次 IO
    if not (_DATES and _DATES[-1] >= date[:10]):
        _MARKET, dates = _load_market(date)
        _DATES = dates
    dates = _DATES
    if not dates:
        return {}
    asof = min(date, dates[-1])
    if asof not in dates[-5:]:
        asof = dates[-1]
    # 全市场当日涨停占比基准（跟踪段独立算，不依赖当日段状态）
    lu = tot = 0
    for c0, m in _MARKET.items():
        b = m.get(asof)
        pc = _prev_close(c0, asof, dates)
        if b and pc and pc > 0:
            tot += 1
            if (float(b["close"]) / pc - 1) * 100 >= _lim(c0):
                lu += 1
    base_lu = lu / tot * 100 if tot else 0
    state_cache = {}

    def get_state(t):
        if t not in state_cache:
            state_cache[t] = _theme_state(t, asof, dates, base_lu)
        return state_cache[t]

    rank_cache = {}
    for c in need:
        themes = _stock_themes(c)
        b = _MARKET.get(c, {}).get(asof)
        pc = _prev_close(c, asof, dates)
        if not b or not pc or pc <= 0:
            cache[c] = ""
            continue
        chg = (float(b["close"]) / pc - 1) * 100
        hi_chg = (float(b["high"]) / pc - 1) * 100
        lim = _lim(c)
        started = [(t, get_state(t)) for t in themes
                   if get_state(t) and get_state(t)["started"]]

        # ① 题材仍启动 + 个股封板 → 用当天排名重新定位（缩量转强自动升级）
        if started and chg >= lim:
            ranked = []
            for t, st in started:
                if t not in rank_cache:
                    rank_cache[t] = _candidate_rank(t, st, asof, dates)
                rk = rank_cache[t].get(c)
                if rk:
                    ranked.append((rk[0], t, st, rk[1]))
            if ranked:
                ranked.sort(key=lambda x: (x[0], -x[3]))
                rank, t, st, total = ranked[0]
                state_label = "✅启动确认" if st["continued"] and st["ms"] >= 2 else "⚡今日启动"
                if rank == 1:
                    pos = "🔥潜龙①(缩量封板)"
                elif rank <= 3:
                    pos = "🔥候补T%d" % rank
                else:
                    pos = "跟风涨停"
                cache[c] = "%s·%s·%s(封板T%d/%d)" % (t, state_label, pos, rank, total)
                continue
        # ② 炸板退潮：盘中触及涨停但收盘未封住
        if hi_chg >= lim - 0.2 and chg < lim - 0.2:
            cache[c] = "⚠️炸板退潮(触板未封 收%.1f%%)" % chg
            continue
        # ③ 题材熄火 + 个股收跌 → 题材退潮
        if not started and chg < 0:
            cache[c] = "↘题材退潮(收%.1f%%)" % chg
            continue
        # ④ 题材仍启动但个股未封板 → 未封板跟随（当天刷新）
        if started:
            t, st = max(started, key=lambda x: x[1]["ex_lu"])
            state_label = "✅启动确认" if st["continued"] and st["ms"] >= 2 else "⚡今日启动"
            cache[c] = "%s·%s·未封板跟随" % (t, state_label)
            continue
        cache[c] = ""

    _save_follow_cache(date, cache)
    return {c: cache[c] for c in codes if c in cache and cache[c]}


def main():
    ap = argparse.ArgumentParser(description="f10 题材启动+龙头标签")
    ap.add_argument("codes", nargs="+")
    ap.add_argument("--date")
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    tags = radar_tags(args.codes, date=date)
    for c in args.codes:
        print("%s  %s" % (_code(c), tags.get(_code(c), "—")))


if __name__ == "__main__":
    main()
