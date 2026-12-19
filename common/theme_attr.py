#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
theme_attr.py —— 通用个股题材归属判定（四大模型共用）
=========================================================
给定一批信号票 code，回答：跟谁走（题材池相关系数）、是强是弱（爆发期/退潮期超额）。
产出「每只票一行精简标签」，直接拼进各模型微信推送。

设计原则：
  1. 完全基于共享K线（MarketStore），不访问外网，云端/本地一致。
  2. 按天缓存到 common/state/theme_attr/YYYY-MM-DD.json，四个模型只算一次。
  3. 失败安全：任何异常返回空标签，绝不阻断选股与推送主流程。

接口：
  from theme_attr import tag_codes
  tags = tag_codes(["000628","002077"], date="2026-12-07")   # -> {code: "鸿蒙/华为·r0.69弱势跟随"}
  标签文本 = tags.get(code, "")

独立运行：
  python3 common/theme_attr.py 000628 002077 --date 2026-12-07
"""
import os
import sys
import json
import gzip
import glob
import csv
import argparse
from datetime import datetime, timedelta

import numpy as np

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _REPO)
sys.path.insert(0, os.path.join(_REPO, "common"))

try:
    import market_store as mstore
    _CM = mstore.MarketStore()
except Exception as _e:
    _CM = None
    print("[theme_attr] MarketStore 初始化失败: %s" % _e, file=sys.stderr)

CACHE_DIR = os.path.join(_REPO, "common", "state", "theme_attr")
MIN_DAYS = 8
LOOKBACK = 30            # 回溯交易日数
CACHE_VERSION = 11       # v11：涨段/跌段超额改为最近5交易日滚动计算(取代题材峰值切段)，修复"涨停却判涨少"；v10=真龙头豁免R门槛；v9=统一标签格式+取消不同步清退

try:
    import theme_store as _TS
except Exception as _e:      # 题材库未就绪时回退到内置 POOLS
    _TS = None
    print("[theme_attr] theme_store 加载失败，回退内置题材池: %s" % _e, file=sys.stderr)

# 题材归属门槛（防止"矮子里拔将军"硬套：r 落在噪声区时，最高者也不代表真实题材）
# 1) 相关系数必须在强相关区，否则走势相似 ≠ 题材归属（如安琪酵母→证券 r0.45）
# 2) 第一名必须显著领先第二名，否则多个题材 r 接近，属于挑不出代表的情况
R_MIN = 0.60             # 题材相关性硬门槛，低于此值不显示题材标签
LEAD_MIN = 0.10          # 第一名 r 需领先第二名的幅度，不足视为噪声并列
HIGH_CORR_EXEMPT = 0.75  # r 高于此值直接判定强相关，豁免领先度校验（鸿蒙/算力池共享成分股，高 r 时天然难拉开差距）

# ============ 题材对标池（新浪6位代码，与本地工具一致） ============
POOLS = {
    "算力/AI算力": ["600839", "002261", "000158", "300339", "301236", "000977", "603019"],
    "鸿蒙/华为":  ["300339", "000158", "002261", "688609", "003096"],
    "人工智能":   ["002230", "300418", "601360", "300459", "688787"],
    "功率半导体": ["600460", "688347", "300373", "603290", "605111"],
    "半导体设计": ["688981", "002049", "603501", "300661", "688008"],
    "机器人":     ["300124", "688017", "002747", "002050", "603728"],
    "光伏":       ["601012", "600438", "300274", "002459", "688599"],
    "锂电":       ["300750", "300014", "002460", "002466", "002074"],
    "军工":       ["600760", "002179", "600893", "600150", "000768"],
    "医药/创新药": ["600276", "603259", "600196", "688235", "300760"],
    "白酒消费":   ["600519", "000858", "000568", "002304", "600809"],
    "证券":       ["600030", "300059", "601688", "601211", "002736"],
    "建筑施工":   ["601668", "600039", "000498", "600820", "600502"],
    "数据要素":   ["603881", "300212", "002368", "000032", "002401"],
    "有色资源":   ["601899", "603993", "601600", "600111", "000630"],
    "房地产":     ["000002", "600048", "001979", "601155", "600606"],
}


def _code(x):
    return str(x).strip().zfill(6)


def _library_ready():
    if _TS is None:
        return False
    try:
        return bool(_TS.load_membership().get("stock_themes"))
    except Exception:
        return False


def _all_pools():
    """同花顺全题材成员；库未就绪时回退内置 16 个题材池。"""
    if _library_ready():
        try:
            members = _TS.theme_members()
            pools = {name: item["codes"] for name, item in members.items()
                     if item.get("codes")}
            if pools:
                return pools
        except Exception as e:
            print("[theme_attr] 题材库读取失败，回退内置池: %s" % e, file=sys.stderr)
    return POOLS


def _pools_for(code):
    """只返回该股票实际所属的题材，避免对全部 300+ 题材做相关性计算。"""
    if not _library_ready():
        return POOLS
    try:
        names = (_TS.load_membership().get("stock_themes") or {}).get(_code(code), [])
        pools = _all_pools()
        return {n: pools[n] for n in names if n in pools}
    except Exception:
        return {}


def _cache_path(date):
    return os.path.join(CACHE_DIR, (date or "latest") + ".json")


def _load_cache(date):
    try:
        with open(_cache_path(date), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _save_cache(date, data):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_path(date) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _cache_path(date))
    except Exception as e:
        print("[theme_attr] 缓存写入失败(不影响判定): %s" % e, file=sys.stderr)


# 一次性批量加载缓存：避免对题材池每只票逐只调用 load_bars（后者每次全量扫描
# 全部日分片，80只 × 25s 会跑到 workflow 超时）。由 _load_batch() 填充。
_BATCH_CACHE = {}
_BATCH_END = None


def _bars_to_series(bars):
    out = []
    for b in bars or []:
        try:
            out.append((str(b.get("date", ""))[:10], float(b["close"])))
        except Exception:
            continue
    return out


def _load_batch(codes, end, count=LOOKBACK):
    """一次性从共享K线批量加载所有票的收盘序列，只扫描一次分片。"""
    global _BATCH_CACHE, _BATCH_END
    if _CM is None or not codes:
        return
    if _BATCH_END != end:
        _BATCH_CACHE = {}
        _BATCH_END = end
    try:
        # 只扫描近 90 天分片：题材相关性只需 30 根，避免每次全历史解压。
        start = (datetime.strptime(end, "%Y-%m-%d")
                 - timedelta(days=90)).strftime("%Y-%m-%d")
        many = _CM.load_many([_code(c) for c in codes], start=start,
                             end=end, count=count)
    except Exception as e:
        print("[theme_attr] 批量加载失败: %s" % e, file=sys.stderr)
        return
    for c, bars in (many or {}).items():
        _BATCH_CACHE[c] = dict(_bars_to_series(bars))


def _close_series(code, end, count=LOOKBACK):
    """从共享K线取收盘价序列 [(date_str, close)]，优先读批量缓存。"""
    c = _code(code)
    if c in _BATCH_CACHE:
        return list(_BATCH_CACHE[c].items())
    if _CM is None:
        return []
    try:
        bars = _CM.load_bars(code, end=end, count=count)
    except Exception:
        return []
    return _bars_to_series(bars)


def _series_map(codes, end, count=LOOKBACK):
    return {c: dict(_close_series(c, end, count)) for c in codes}


def _corr(da, db):
    """按共同日期对齐算日收益皮尔逊"""
    common = sorted(set(da) & set(db))
    if len(common) < MIN_DAYS:
        return None
    ra, rb = [], []
    for i in range(1, len(common)):
        p0, p1 = common[i - 1], common[i]
        if da[p0] <= 0 or db[p0] <= 0:
            continue
        ra.append(da[p1] / da[p0] - 1)
        rb.append(db[p1] / db[p0] - 1)
    if len(ra) < MIN_DAYS - 1:
        return None
    a, b = np.array(ra), np.array(rb)
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


# v11 滚动超额窗口（交易日）。2026-12-15 用户定：跟涨/退潮强弱一律看最近窗口，
#   不再用题材历史峰值切段——峰值切段会把最新暴涨（涨停）永远划进"退潮段"，
#   导致"涨停却判涨少/跟涨弱"的误判（联芸科技、贵州燃气均踩坑）。
ROLL_WIN = 5


def _seg(da, db):
    """滚动超额归因（v11，全模型统一）：up/dn 都取自最近 ROLL_WIN 个交易日。

    up（涨段）= 近N日 个股涨幅 − 题材池涨幅：正=跟涨强(龙头/领涨)，负=涨少。
    dn（跌段）= 近N日中"题材池下跌日"的（个股日收益 − 池日收益）均值：
                正=退潮抗跌，负=退潮跌多；若近N日池未跌过，退化为最近3日整体超额。
    这样最新一天的涨停/大跌都会立即反映在标签里，不再被历史峰值日绑架。
    """
    common = sorted(set(da) & set(db))
    if len(common) < MIN_DAYS:
        return None
    pa, pb = [da[d] for d in common], [db[d] for d in common]
    n = min(ROLL_WIN, len(common) - 1)
    i0 = len(common) - 1 - n
    # 涨段：最近 n 日累计涨幅超额
    pool_up = (pb[-1] / pb[i0] - 1) * 100
    stock_up = (pa[-1] / pa[i0] - 1) * 100
    up = stock_up - pool_up
    # 跌段：最近 n 日中池下跌日的个股超额均值
    dn_vals = []
    for k in range(i0 + 1, len(common)):
        pr = pb[k] / pb[k - 1] - 1
        if pr < 0:
            sr = pa[k] / pa[k - 1] - 1
            dn_vals.append((sr - pr) * 100)
    if dn_vals:
        dn = float(np.mean(dn_vals))
    else:
        # 池近 n 日未跌：用最近3日整体超额作为观察（弱信号）
        j0 = max(0, len(common) - 4)
        dn = ((pa[-1] / pa[j0] - 1) - (pb[-1] / pb[j0] - 1)) * 100
    return {"up": up, "dn": dn, "peak": common[-1]}


def _level(corr, seg):
    if corr is None:
        return "数据不足", ""
    if corr < 0.30:
        return "独立", "r%.2f" % corr
    if corr < 0:
        return "反向", "r%.2f" % corr
    if seg is None:
        return "同步", "r%.2f" % corr
    up, dn = seg["up"], seg["dn"]
    if up > 5 and dn > -3:
        return "领涨", "r%.2f" % corr
    if up > 5:
        return "高弹性", "r%.2f" % corr
    if up < -6 or dn < -5:
        return "弱势", "r%.2f" % corr
    return "同步", "r%.2f" % corr


def _plain_two_stage(seg):
    """直白两段式标签（复用 plain_label 统一词库，避免漂移）。
    基于分段归因的爆发期超额(up)、退潮期超额(dn)；无 seg 返回 "走势不明"。"""
    if not seg:
        return "走势不明"
    lab = plain_label(seg.get("up"), seg.get("dn"))
    return lab or "走势不明"


def _tag_text(theme, level, meta, corr=None, seg=None, style=None):
    """统一标签（2026-12-09 用户定稿）：题材·R数值·直白两段式。
    例：有机硅概念·R0.78·跟涨持平·退潮抗跌
    - 题材：最匹配题材（相关性最高的实际所属题材）
    - R数值：题材池相关系数，R大写+两位小数
    - 直白标签：涨段·跌段（领涨/跟涨持平/涨少 · 退潮抗跌/持平/跌多）
    兼容：无 corr 时退回旧格式。"""
    rtxt = ("R%.2f" % corr) if corr is not None else meta
    plain = _plain_two_stage(seg)
    return "%s·%s·%s" % (theme, rtxt, plain)


_DISPLAY_STYLES = ("龙头", "同步", "同步(抗跌)", "不同步",
                   "跟风", "强相关", "弱势题材")


def _is_display_style(style):
    """是否作为推送定位展示的风格标签（含劣跟风等龙头比较子类）。"""
    if not style:
        return False
    return (style in _DISPLAY_STYLES
            or style.startswith("跟风") or style.startswith("劣跟风"))


def _theme_style(code, theme, end, stock_pct1=None):
    """判定个股在该题材中的定位，供四模型推送标注。

    优先采用 leader_compare 与题材龙头的横向比较结论：
      同步 / 同步(抗跌) / 跟风(涨少) / 跟风(跌多) / 劣跟风(涨少跌多) / 不同步；
    无法比较（数据不足/无龙头/无每日行情）时，回退到题材强弱判定：
      龙头 / 跟风 / 强相关 / 弱势题材。
    """
    if not _library_ready():
        return ""
    try:
        rec = _TS.theme_info(theme)
        if not rec:
            return ""
        # v8修正(2026-12-09)：龙头=近期题材行情最强者，只认当日动态第一(leaders[0])。
        # 旧逻辑 is_theme_leader() 把同花顺静态行业地位标签(ths_leaders)也算龙头并直接返回，
        # 导致"龙头当天不涨"错配（如株冶集团靠静态标签标龙头，金属锌当日第一实为京蓝科技）。
        # 静态标签不再算龙头；其余票继续走 leader_compare 横向比较，该判跟风/同步就判跟风/同步。
        dynamic = rec.get("leaders") or []
        if dynamic and _code(dynamic[0].get("code")) == _code(code):
            return "龙头"
        cmp = _TS.leader_compare(code, theme=theme, date=end)
        if cmp:
            label = cmp.get("label") or ""
            if label and label != "无法比较":
                return "龙头" if label == "龙头本身" else label
        strong = bool(rec.get("strong"))
        if strong and stock_pct1 is not None and stock_pct1 < rec.get("pct1", 0):
            return "跟风"
        if strong:
            return "强相关"
        if rec.get("pct5", 0) < 0:
            return "弱势题材"
    except Exception:
        pass
    return ""


def analyze_one(code, end, pool_series, pools=None):
    """单只票判定，返回 {题材,相关,定位,标签}"""
    da = _close_series(code, end)
    if len(da) < MIN_DAYS:
        return None
    ds = dict(da)
    scored = []
    pools = pools if pools is not None else _pools_for(code)
    for theme, members in pools.items():
        # 题材池等权价格 = 成员归一化收盘均值
        member_maps = [pool_series.get(m) for m in members]
        member_maps = [m for m in member_maps if m]
        if not member_maps:
            continue
        dates = sorted(set(ds) & set.intersection(*[set(m) for m in member_maps]))
        if len(dates) < MIN_DAYS:
            continue
        eq = {}
        for d in dates:
            vals = [m[d] for m in member_maps if d in m and m[d] > 0]
            if vals:
                eq[d] = float(np.mean(vals))
        if len(eq) < MIN_DAYS:
            continue
        c = _corr(ds, eq)
        if c is None:
            continue
        scored.append((c, theme, eq))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    corr, theme, eq = scored[0]
    # 双门槛：r 低于强相关区、或第一名未显著领先第二名，均视为噪声，不硬套题材。
    # 同花顺成员库已先按「该股实际所属题材」过滤，此时不再额外要求领先度：
    # 387 个题材高度重叠（AI应用/AI智能体等），r0.648 vs r0.636 仍是有效归属。
    lead = corr - scored[1][0] if len(scored) > 1 else 1.0
    need_lead = (not _library_ready()) and corr < HIGH_CORR_EXEMPT
    if corr < R_MIN or (need_lead and lead < LEAD_MIN):
        # 2026-12-10 用户定稿：真龙头往往独立走妖、与题材相关系数不高（如常山北明
        #   R0.59 却是领涨龙头）。R 不达标时先算爆发超额，若≥10%（独立领涨）强制识别
        #   为龙头，不受 R 门槛限制。避免"高R≠强、真龙头被R卡掉"。
        t0 = scored[0][1]
        _seg_low = _seg(ds, eq)
        _up_low = _seg_low.get("up") if _seg_low else None
        _dn_low = _seg_low.get("dn") if _seg_low else None
        if _up_low is not None and _up_low >= 10:
            lab = plain_label(_up_low, _dn_low)
            return {"题材": t0, "相关": round(corr, 3), "定位": "龙头",
                    "标签": "%s·R%.2f·%s" % (t0, corr, lab),
                    "爆发超额": round(_up_low, 1), "退潮超额": round(_dn_low, 1) if _dn_low is not None else None,
                    "原因": "R低于%.2f但爆发超额%+.1f%%≥10%%,独立领涨强制认龙头" % (R_MIN, _up_low),
                    "风格": "龙头",
                    "全排名": [{"题材": t, "r": round(c, 3)} for c, t, _ in scored]}
        return {"题材": t0, "相关": round(corr, 3), "定位": "弱相关",
                "标签": "%s·R%.2f·题材联动弱" % (t0, corr),
                "爆发超额": None, "退潮超额": None,
                "原因": "r低于%.2f(保留弱相关)" % R_MIN,
                "全排名": [{"题材": t, "r": round(c, 3)} for c, t, _ in scored]}
    seg = _seg(ds, eq)
    level, meta = _level(corr, seg)
    dates_all = sorted(ds)
    stock_pct1 = None
    if len(dates_all) >= 2 and ds[dates_all[-2]] > 0:
        stock_pct1 = (ds[dates_all[-1]] / ds[dates_all[-2]] - 1) * 100
    style = _theme_style(code, theme, end, stock_pct1)
    # 2026-12-09 用户定稿：取消"不同步清退"。所有票都显示「最匹配题材·R·直白两段式」，
    #   不同步/弱势靠两段式自然体现（如"涨少·退潮跌多"），不清空、不隐瞒。
    #   题材与 R 一律取相关性最高的最匹配题材（与莲花模型共用 theme_attr 口径）。
    pos = style if _is_display_style(style) else level
    return {"题材": theme, "相关": round(corr, 3), "定位": pos,
            "标签": _tag_text(theme, pos, meta, corr=corr, seg=seg, style=style),
            "风格": style or level,
            "爆发超额": round(seg["up"], 1) if seg else None,
            "退潮超额": round(seg["dn"], 1) if seg else None,
            "全排名": [{"题材": t, "r": round(c, 3)} for c, t, _ in scored]}


def _as_label(v):
    """缓存里存的是完整判定dict，对外主接口只暴露精简标签字符串"""
    if isinstance(v, dict):
        return v.get("标签", "")
    return str(v) if v else ""


def _attach_radar(result, codes, date):
    """附加 f10 题材「启动状态+龙头」标签（2026-12-08，四模型共用）。
    失败安全：雷达模块异常时静默返回原标签，绝不阻断推送。"""
    try:
        import theme_radar
        radar = theme_radar.radar_tags(codes, date=date)
        for c, rtag in radar.items():
            if rtag and c in result:
                result[c] = (result[c] + "｜" + rtag) if result[c] else rtag
    except Exception as e:
        print("[theme_attr] 雷达标签附加失败(不影响推送): %s" % e, file=sys.stderr)
    return result


def follow_tags(codes, date=None):
    """历史跟踪段标签：每天用当天行情重算「启动状态+龙头定位+退潮」（四模型共用）。
    返回 {code: 雷达标签}，失败安全。与 tag_codes 的当日段标签完全隔离。"""
    try:
        import theme_radar
        return theme_radar.radar_follow_tags(codes, date=date)
    except Exception as e:
        print("[theme_attr] 跟踪段雷达标签失败(不影响推送): %s" % e, file=sys.stderr)
        return {}


def tag_codes(codes, date=None):
    """主接口：{code: 精简标签字符串}。失败安全，任何异常都返回已算出的部分。"""
    codes = [_code(c) for c in codes if str(c).strip()]
    if not codes:
        return {}
    date = date or datetime.now().strftime("%Y-%m-%d")
    cache = _load_cache(date) or {}
    if cache.get("version") != CACHE_VERSION:
        cache = {}
    cached = cache.get("tags", {})
    need = [c for c in codes if c not in cached]
    if not need:
        return _attach_radar({c: _as_label(cached[c]) for c in codes if c in cached}, codes, date)

    # 只加载「待判定票实际所属题材」的成员，避免对 300+ 题材全量算相关。
    pools_by_code = {c: _pools_for(c) for c in need}
    pool_codes = sorted({m for pools in pools_by_code.values()
                         for members in pools.values() for m in members})
    all_codes = sorted(set(need) | set(pool_codes))
    _load_batch(all_codes, end=date)
    try:
        pool_series = _series_map(pool_codes, end=date)
    except Exception as e:
        print("[theme_attr] 题材池数据加载失败: %s" % e, file=sys.stderr)
        pool_series = {}

    for c in need:
        try:
            r = analyze_one(c, date, pool_series, pools=pools_by_code.get(c))
            if r:
                cached[c] = r
        except Exception as e:
            print("[theme_attr] %s 判定异常: %s" % (c, e), file=sys.stderr)

    _save_cache(date, {"date": date, "version": CACHE_VERSION, "tags": cached})
    return _attach_radar({c: _as_label(cached[c]) for c in codes if c in cached and cached[c]}, codes, date)


def detail_codes(codes, date=None):
    """返回完整判定明细（供报告用）"""
    codes = [_code(c) for c in codes if str(c).strip()]
    date = date or datetime.now().strftime("%Y-%m-%d")
    cache = _load_cache(date) or {}
    if cache.get("version") != CACHE_VERSION:
        return {c: None for c in codes}
    cached = cache.get("tags", {})
    return {c: cached.get(c) for c in codes}


# ===== 统一标识格式（四模型共用）：题材·R0.xx·直白标签 =====
# 用户定版 2026-12-09：所有推荐/历史跟踪票统一为
#   「最匹配题材 · R数值 · 直白标签」，直白标签 = 涨阶段超额 + 退潮阶段超额 两段直白描述。
#   例：有机硅概念·R0.78·跟涨持平·退潮抗跌
# 判定口径与莲花模型(lotus/daily_lotus.py::_plain_label)逐字一致，阈值±2%滤噪。
def plain_label(up, dn):
    """直白两段式（全模型统一口径，2026-12-09 用户定稿）：
    涨段 up（用户2026-12-09重定，以本口径为准）：
        ≥+10 龙头 / +5~+10 领涨 / 0~+5 跟涨持平 / ≤0 涨少
    跌段 dn: ≥+2 退潮抗跌 / -2~+2 退潮持平 / <-2 退潮跌多
    例：龙头·退潮抗跌、领涨·退潮持平。"""
    parts = []
    if up is not None:
        if up >= 10:
            parts.append("龙头")
        elif up >= 5:
            parts.append("领涨")
        elif up > 0:
            parts.append("跟涨持平")
        else:
            parts.append("涨少")
    if dn is not None:
        parts.append("退潮抗跌" if dn >= 2 else ("退潮跌多" if dn <= -2 else "退潮持平"))
    return "·".join(parts) if parts else ""


def display_tag_codes(codes, date=None, with_strength=True):
    """统一标识：题材·R0.xx·直白标签（涨维度·退潮维度）·强弱势标注。

    自包含：先确保缓存生成，再读爆发/退潮超额组装。题材被清退(不同步)则不显示。
    与莲花模型 _theme() 口径一致，确保四模型推荐/历史票列式统一。

    2026-12-19 修复：内置「回调抗跌强弱势标注」（↗强势/↗偏强/↘弱势），
    格式如 `旅游概念·R0.61·涨少·退潮持平·↘弱势`。此前强弱势靠各模型自己拼，
    一旦某处漏拼就丢标注——改为共享函数统一产出，杜绝遗漏。
    with_strength=False 可关闭（兼容特殊调用）。
    """
    codes = [_code(c) for c in codes if str(c).strip()]
    tags = tag_codes(codes, date=date)          # 确保缓存就绪
    dets = detail_codes(codes, date=date)
    # 回调抗跌强弱势标注（共享，四模型统一）
    strength = {}
    if with_strength and codes:
        try:
            import pullback_strength as _PBSTR
            for _r in _PBSTR.judge_codes(codes, end=date):
                _c = str(_r["code"]).lstrip("shsz")[-6:]
                strength[_c] = {"★强势": "↗强势", "准强势": "↗偏强",
                                "×弱势": "↘弱势"}.get(_r.get("tag"), "")
        except Exception as _e:
            print("[theme_attr] 强弱势标注失败(不影响推送): %s" % _e, file=sys.stderr)
    out = {}
    for c in codes:
        d = dets.get(c) or {}
        theme = d.get("题材") or (tags.get(c) or "").split("·")[0]
        if not theme:
            continue
        corr = d.get("相关")
        seg = ("%s·R%.2f" % (theme, corr)) if corr is not None else theme
        lab = plain_label(d.get("爆发超额"), d.get("退潮超额"))
        base = (seg + "·" + lab) if lab else seg
        st = strength.get(c, "")
        out[c] = (base + "·" + st) if st else base
    return out


def main():
    ap = argparse.ArgumentParser(description="通用个股题材归属判定（共享K线）")
    ap.add_argument("codes", nargs="+", help="股票代码")
    ap.add_argument("--date", help="截止日期 YYYY-MM-DD，默认今天")
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    tags = tag_codes(args.codes, date=date)
    details = detail_codes(args.codes, date=date)
    for c in args.codes:
        c = _code(c)
        d = details.get(c)
        if d:
            print("%s  %s  | 爆发期超额%s%% 退潮期超额%s%%" %
                  (c, d["标签"], d.get("爆发超额"), d.get("退潮超额")))
        elif c in tags:
            print("%s  %s" % (c, tags[c]))
        else:
            print("%s  数据不足" % c)


if __name__ == "__main__":
    main()
