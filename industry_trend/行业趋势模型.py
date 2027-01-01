# -*- coding: utf-8 -*-
"""
行业趋势模型（周线共振版 · 2026-11-27）
=========================================
定位：行业层面的"周度共振判断 + 个股二次确认"过滤器，不独立选股。

两大功能：
  【A】行业周线共振分析（每周更新）
       - 对 33 个主流行业主题的代表 ETF 做周线分析：
         周线向上（本周收盘>上周 且 周MA5>周MA10）+ 周成交量放大（>近5周均量×1.2）
         → 判定为【强共振行业】（周线向上=趋势，放量=资金流入）。
       - 结合近 1 个月（约20交易日）涨幅作为"历史月份行业表现"辅助因子。
       - 输出强共振行业清单 + 对应 ETF。

  【B】三模型选股按强行业过滤（每周推送强调）
       - 读取破位/奥雅/怡达最近选股台账，按行业成分映射归类；
         落在共振行业（强共振 或 趋势向上）的个股进入候选，再经个股MA5金叉MA10二次确认后标【行业共振·重点】。

  【C】个股二次确认（保留原接口）
       - confirm/batch_confirm/filter_focus：对单只个股做 MA5金叉MA10 确认（MA20仅参考，不作门槛）。

  【G】三块信号研判（2026-12-08 · 按用户宗旨定义）
       三块均是对「题材」的研判；候选个股来自四大模型，不再做个股金叉。
       ① 历史行业经验：该题材在当前月份的历史炒作季节性（2020-2026月度规律）
          → 用 etf_seasonality.json：当前月该题材历史均值/胜率/排名靠前即命中
       ② 题材ETF趋势：对应题材ETF的 MA5 金叉 MA10（题材层面，非个股）
          → ETF金叉/多头排列，说明题材有上升趋势，个股更易上涨
       ③ 题材启动雷达：现场调用 theme_radar/daily_radar.scan()
          → 判断题材是否有持续性（非一日游）、识别龙头与跟风弱势票
       三块为「或」关系（满足一个即推荐）；三块全中 → 🔥绝佳（最高优先级）。
       雷达失败/无信号时自动降级为①②两块，不影响主流程。

数据源：
  - ETF 周线：akshare fund_etf_hist_em(adjust='qfq') 抓日线 → 聚合周线。
    （ETF 暂不在共享行情表；如需纳入，运行 backfill_etf_to_store.py）
  - 行业成分映射：industry_trend/sector_members.json（akshare 东财行业板块，本地缓存）
  - 代表 ETF 清单：industry_trend/etf_universe.json
  - 个股确认：共享行情表 common/state/market_daily（qfq，只读本地）

调用方式：
  from 行业趋势模型 import weekly_resonance_all, build_weekly_push
  resonance = weekly_resonance_all()                 # 全部行业周线共振分析
  text = build_weekly_push(resonance, model_picks)   # 生成周度推送文本

依赖：akshare / pandas / numpy
"""

import os
import json
import sys
import time
import gzip
import warnings
from datetime import datetime

import pandas as pd
import numpy as np

warnings.filterwarnings("ignore")

# ============ 参数（可调整）============
WEEK_UP_MA       = 5       # 周线均线：MA5 > MA10 判多头
VOL_SURGE_RATIO  = 1.2     # 周放量阈值：本周量 > 近5周均量 × 1.2
VOL_LOOKBACK     = 5       # 周量能回看周数
MONTH_DAYS       = 20      # 近1个月表现（交易日）
GOLDEN_MAX_AGE   = 5       # 个股金叉有效天数
WINDOW_DAYS      = 5       # 个股确认窗口
MA20_LOOKBACK    = 3       # 个股MA20拐头回看（仅参考，不作确认门槛）
CRITICAL_GAP     = 1.0     # 临界金叉阈值：MA5距MA10低于该%视为即将上穿
# 模型选股台账窗口（自然日）：怡达/莲花看3天，破位/奥雅看5天
MODEL_LOOKBACK   = {"yida": 3, "lotus": 3, "powei": 5, "stock-v3": 5}
# 三块信号开关：①历史行业经验 ②题材ETF趋势 ③题材启动雷达
USE_THEME_RADAR  = True      # 第三块；失败自动降级为①②两块
SEASON_TOP_N     = 6         # ①当前月历史季节性排名前N的题材命中
SEASON_MIN_WIN   = 50        # ①季节性命中要求历史胜率≥该值(%)
ETF_GOLDEN_MAX_AGE = 5       # ②缩量回踩放量信号有效天数（原金叉天数，2026-12-17改）
PULLBACK_VOL_MULT = 1.3      # ②放量门槛：今量>前3日均量×1.3（回测口径）
# 题材口径：True=同花顺375概念（覆盖热点概念）；False=原33行业ETF（可回退）
CONCEPT_MODE     = True
# 候选模型：False=只用破位/莲花/奥雅三大模型（怡达样本过多，默认剔除）；True=四大模型全用
USE_YIDA         = False
MODEL_PICK_NAMES = "破位/莲花/奥雅三大模型" if not USE_YIDA else "怡达/破位/莲花/奥雅四大模型"
BLOCK2_NAME      = "题材资金启动" if CONCEPT_MODE else "题材ETF趋势"   # 块②展示名（2026-12-17改回踩放量）
BLOCK2_SHORT     = "②放量" if CONCEPT_MODE else "②ETF"               # 块②短标签
# 概念模式：金叉概念太多(普涨时近200个)，按新鲜度取TOP-N才有筛选意义
CONCEPT_GOLDEN_TOP_N = 8
# ===== 个股强弱判定口径（2026-12-09 重构）=====
# 用户定义：强势 = 涨的时候冲在题材前列 + 跌的时候比题材抗跌（比的是个股自身强弱，
#   不是"是不是行业龙头股"）。相关系数只衡量同步性，同步≠强，故不再作为强相关的加分项。
# 判定基准一律用「个股 vs 所属题材等权基准」（同一 market_daily、日期对齐），
#   不再用 theme_store 的行业龙头（题材归属错配，且用户不要"行业龙头"口径）。
STRONG_MODE = "lead_and_defend"   # 领涨+抗跌 双门槛

# ①历史强势题材的"历史同月牛股印证"（2026-12-11 用户定稿：AND关系+历史同月+按月）
# 题材须【在历史季节性TOP月榜】AND【历史该月(2022-25)出过翻倍牛股(月内≥100%)】。
# 缓存按月份组织 {month:{code:{year:涨幅}}}，覆盖全12月，模型按当前月自动读取。
HIST_BULL_CACHE = "hist_bulls_by_month.json.gz"   # 同目录, 全12月×219票×2022-25年
HIST_BULL_YEARS = ["2022", "2023", "2024", "2025"]
HIST_BULL_MIN = 100.0          # 历史同月牛股月内涨幅≥100%(翻倍)

# ① 涨幅分位：近5日涨幅在题材成分股中的分位（领涨证据）
REL_POS_STRONG  = 65         # 分位≥65 = 领涨（前35%）
REL_POS_WEAK    = 35         # 分位≤35 = 滞涨（涨少，跟风）
# ② 抗跌：近10日相对题材等权基准的最大回撤比；≤1.0 抗跌，>1.2 跌多
REL_DD_OK       = 1.05       # 个股最大回撤/题材基准最大回撤 ≤1.05 = 抗跌
REL_DD_BAD      = 1.20       # >1.20 = 跌多（跌得比题材狠），剔除
# ③ 上行捕获：题材上涨日里个股平均涨幅/题材平均涨幅；<0.6 = 涨少（跟涨乏力）
REL_UP_OK       = 0.80       # ≥0.8 = 涨时跟得上
REL_UP_BAD      = 0.60       # <0.6 = 涨少（题材涨它不涨），剔除
# 相关系数降级为"背离排除"：仅当明显背离时扣分，不再因"同步"加分
REL_CORR_WEAK   = 0.25       # 相关<0.25 = 与题材走势背离
REL_EXCESS_WEAK = -3.0       # 近5日相对题材超额≤该% = 明显跑输
# 兼容旧字段（展示仍显示 corr，但不作为强相关门槛）
REL_CORR_STRONG = 0.50
# 奥雅 bad_follower 仍作辅助交叉验证，但题材错配时以本模型口径为准
ALIGN_LEADER_STYLE = True

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, ".."))
SEASON_FILE = os.path.join(HERE, "etf_seasonality.json")   # 历史月度规律数据
ETF_UNIVERSE_FILE = os.path.join(HERE, "etf_universe.json")
SECTOR_MEMBERS_FILE = os.path.join(HERE, "sector_members.json")
ETF_DAILY_FILE = os.path.join(HERE, "etf_daily_qfq.json.gz")   # 本地缓存（qfq日线，gzip，每周刷新）
# 同花顺概念数据（CONCEPT_MODE=True 时启用）
CONCEPT_MEMBERS_FILE = os.path.join(HERE, "concept_members.json")          # {题材:{codes,concept_code,n}}
CONCEPT_INDEX_FILE   = os.path.join(HERE, "concept_index_cache.json.gz")  # {题材:{bars:[{d,o,h,l,c,v}]}}
CONCEPT_SEASON_FILE  = os.path.join(HERE, "concept_seasonality.json")     # 概念版月度规律
STATE_DIR = os.path.join(HERE, "state")                        # 周度状态落盘目录
STRONG_FILE = os.path.join(STATE_DIR, "strong_codes.json")     # 强共振行业成分股清单（供每日推送读取）
_ETF_CACHE = None   # 惰性加载：{code: {theme,name,bars:[{d,o,h,l,c,v}]}}
_MARKET_BARS = None # 惰性加载：全市场个股日线 {code: [(date, close), ...]}，用于相关性计算


# ============ 数据加载 ============
def _load_json(path, default=None):
    try:
        if path.endswith(".gz"):
            import gzip
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f)
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _norm_date(s):
    """日期统一为 YYYY-MM-DD：兼容同花顺 v4 无横杠(20261229)与带横杠(2026-12-29)。
    2026-12-31 修复：刷新脚本落盘过无横杠日期，asof 字符串比较会把新K线当未来数据滤掉。"""
    s = str(s or "").strip()[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return s[:4] + "-" + s[4:6] + "-" + s[6:8]
    return s


def _dump_json(path, obj):
    """按扩展名决定明文/gzip 写入。"""
    if path.endswith(".gz"):
        import gzip
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    else:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def load_etf_universe():
    return _load_json(ETF_UNIVERSE_FILE, []) or []


def load_sector_members():
    """题材成分映射。CONCEPT_MODE=True 读同花顺375概念，否则读原33行业ETF。

    统一返回 {theme: {"codes":[...], "etf_code":..., "n":...}}，调用方无需区分口径。
    """
    if CONCEPT_MODE:
        raw = _load_json(CONCEPT_MEMBERS_FILE, {}) or {}
        if raw:
            return {t: {"codes": v.get("codes", []), "etf_code": "",
                        "concept_code": v.get("concept_code", ""), "n": v.get("n", 0)}
                    for t, v in raw.items()}
    return _load_json(SECTOR_MEMBERS_FILE, {}) or {}


def load_etf_cache(force=False):
    """惰性加载题材趋势缓存：概念模式读概念指数，否则读 ETF 日线。

    统一返回 {theme: {"theme":..., "bars":[{d,o,h,l,c,v}]}}。
    """
    global _ETF_CACHE
    if _ETF_CACHE is None or force:
        if CONCEPT_MODE:
            raw = _load_json(CONCEPT_INDEX_FILE, {}) or {}
            _ETF_CACHE = {t: {"theme": t, "bars": v.get("bars", [])}
                          for t, v in raw.items()}
        else:
            _ETF_CACHE = _load_json(ETF_DAILY_FILE, {}) or {}
    return _ETF_CACHE


def _bars_to_frame(bars):
    """把缓存里的紧凑 bar [{d,o,h,l,c,v}] 转成模型用的中文列 DataFrame。"""
    if not bars:
        return None
    df = pd.DataFrame(bars).rename(columns={
        "d": "日期", "o": "开盘", "h": "最高", "l": "最低", "c": "收盘", "v": "成交量"})
    df["日期"] = pd.to_datetime(df["日期"])
    for col in ("收盘", "开盘", "最高", "最低", "成交量"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.sort_values("日期").reset_index(drop=True)


# ============ 【A】行业周线共振分析 ============
def _fetch_etf_daily(code, end_date=None, days=300):
    """取 ETF 前复权日线：优先读本地缓存（qfq，每周刷新），未命中才 akshare 现抓。"""
    code = str(code).zfill(6)
    # 1) 本地缓存优先
    cache = load_etf_cache()
    node = cache.get(code)
    if node and node.get("bars"):
        df = _bars_to_frame(node["bars"])
        if df is not None and len(df) >= 30:
            if end_date:
                df = df[df["日期"] <= pd.to_datetime(end_date)]
            return df.reset_index(drop=True) if len(df) >= 30 else None
    # 2) 回退：akshare 现抓
    import akshare as ak
    end = (end_date or datetime.now().strftime("%Y%m%d")).replace("-", "")
    d_obj = pd.to_datetime(end)
    start = (d_obj - pd.Timedelta(days=days * 2)).strftime("%Y%m%d")
    for attempt in range(3):
        try:
            df = ak.fund_etf_hist_em(symbol=code, period="daily",
                                     start_date=start, end_date=end, adjust="qfq")
            if df is not None and len(df) >= 30:
                df["日期"] = pd.to_datetime(df["日期"])
                for col in ("收盘", "开盘", "最高", "最低", "成交量"):
                    if col in df.columns:
                        df[col] = pd.to_numeric(df[col], errors="coerce")
                return df.sort_values("日期").reset_index(drop=True)
        except Exception:
            time.sleep(1.0)
    return None


def weekly_resonance(etf_code, theme="", board="", end_date=None):
    """对单只行业 ETF 做周线共振判定。返回 dict。"""
    df = _fetch_etf_daily(etf_code, end_date)
    empty = {
        "theme": theme, "etf_code": etf_code, "etf_name": "", "board": board,
        "等级": "数据异常", "周线向上": False, "周放量": False, "强共振": False,
        "本周收盘": 0, "上周收盘": 0, "周MA5": 0, "周MA10": 0,
        "周量比": 0, "近月涨幅%": 0, "基准周": "",
    }
    if df is None:
        empty["说明"] = "ETF 日线获取失败"
        return empty

    # 日线 → 周线（周收盘、周成交量）
    w = df.set_index("日期").resample("W-FRI").agg(
        {"收盘": "last", "成交量": "sum"}).dropna()
    if len(w) < WEEK_UP_MA + 3:
        empty["说明"] = "周线数据不足"
        return empty
    w["wma5"] = w["收盘"].rolling(WEEK_UP_MA).mean()
    w["wma10"] = w["收盘"].rolling(10).mean()
    w["vma5"] = w["成交量"].rolling(VOL_LOOKBACK).mean()
    last = w.iloc[-1]

    week_up = bool(last["收盘"] > w["收盘"].iloc[-2] and
                   pd.notna(last["wma5"]) and pd.notna(last["wma10"]) and
                   last["wma5"] > last["wma10"])
    vol_ratio = float(last["成交量"] / last["vma5"]) if last["vma5"] and last["vma5"] > 0 else 0.0
    vol_surge = bool(vol_ratio >= VOL_SURGE_RATIO)
    strong = week_up and vol_surge

    # 近1个月表现（交易日）
    month_ret = float((df["收盘"].iloc[-1] / df["收盘"].iloc[-min(MONTH_DAYS, len(df))] - 1) * 100)

    if strong:
        level, desc = "强共振行业", "周线向上 + 放量，资金流入，趋势与资金共振"
    elif week_up:
        level, desc = "趋势向上", "周线向上但量能未放大，趋势成立待资金确认"
    elif vol_surge:
        level, desc = "资金潜伏", "放量但周线未明确向上，资金异动待趋势确认"
    else:
        level, desc = "弱势", "周线与量能均未达共振标准"

    return {
        "theme": theme, "etf_code": etf_code, "etf_name": "", "board": board,
        "等级": level, "周线向上": week_up, "周放量": vol_surge, "强共振": strong,
        "本周收盘": round(float(last["收盘"]), 4),
        "上周收盘": round(float(w["收盘"].iloc[-2]), 4),
        "周MA5": round(float(last["wma5"]), 4) if pd.notna(last["wma5"]) else 0,
        "周MA10": round(float(last["wma10"]), 4) if pd.notna(last["wma10"]) else 0,
        "周量比": round(vol_ratio, 2), "近月涨幅%": round(month_ret, 2),
        "基准周": str(w.index[-1].date()), "说明": desc,
    }


def weekly_resonance_all(end_date=None, top_only=False):
    """全部行业主题周线共振分析。返回按等级/近月涨幅排序的列表。"""
    universe = load_etf_universe()
    out = []
    for item in universe:
        r = weekly_resonance(item["etf_code"], item["theme"], item["board"], end_date)
        r["etf_name"] = item.get("etf_name", "")
        out.append(r)
    order = {"强共振行业": 0, "趋势向上": 1, "资金潜伏": 2, "弱势": 3, "数据异常": 4}
    out.sort(key=lambda r: (order.get(r["等级"], 9), -r.get("近月涨幅%", 0)))
    return out


def strong_themes(resonance_list):
    """提取强共振行业主题名列表（周线向上+放量，最严格）。"""
    return [r["theme"] for r in resonance_list if r.get("强共振")]


def resonant_themes(resonance_list):
    """提取共振行业主题名列表（放宽口径：强共振 或 趋势向上）。
    趋势向上=周线向上但量能未放大，仍属资金关注的行业，纳入共振候选；
    个股是否入选再由 MA5金叉MA10 二次确认把关。"""
    return [r["theme"] for r in resonance_list
            if r.get("强共振") or r.get("等级") == "趋势向上"]


def save_strong_codes(resonance_list):
    """把强共振行业的成分股代码→行业映射落盘，供每日模型推送读取。

    写入 industry_trend/state/strong_codes.json：
      {updated, week, themes:[...], code2theme:{code:{theme,board,etf_code}}}
    即使本周无强共振也写空清单（覆盖旧的），避免每日推送误用过期数据。
    """
    themes = strong_themes(resonance_list)
    members = load_sector_members()
    code2theme = {}
    for t in themes:
        info = members.get(t, {})
        for c in info.get("codes", []):
            code2theme[c] = {"theme": t, "board": info.get("board", ""),
                             "etf_code": info.get("etf_code", "")}
    payload = {
        "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "week": datetime.now().strftime("%G-W%V"),
        "themes": themes,
        "code2theme": code2theme,
    }
    os.makedirs(STATE_DIR, exist_ok=True)
    _dump_json(STRONG_FILE, payload)
    print("[周度] 强共振清单落盘: %d行业, %d只成分股 -> %s" % (
        len(themes), len(code2theme), STRONG_FILE))
    return payload


def load_strong_codes(repo_root=None):
    """读取强共振清单。每日模型调用；找不到/过期返回空，绝不因它报错。

    repo_root：仓库根目录；不传则用模块所在目录的父级（适配 industry_trend 布局）。
    """
    path = STRONG_FILE
    if repo_root:
        path = os.path.join(repo_root, "industry_trend", "state", "strong_codes.json")
    data = _load_json(path, {}) or {}
    return data


def refresh_etf_cache(end_date=None):
    """刷新本地 ETF 日线缓存（qfq）。供每周 workflow 调用；失败保留旧缓存。

    返回 (成功只数, 失败列表)。写入 etf_daily_qfq.json。
    """
    import akshare as ak
    uni = load_etf_universe()
    cache = {}
    fail = []
    end = (end_date or datetime.now().strftime("%Y%m%d")).replace("-", "")
    for item in uni:
        code = str(item["etf_code"]).zfill(6)
        ok = False
        for attempt in range(3):
            try:
                df = ak.fund_etf_hist_em(symbol=code, period="daily",
                                         start_date="20240101", end_date=end, adjust="qfq")
                if df is not None and len(df) >= 30:
                    bars = []
                    for _, r in df.iterrows():
                        bars.append({
                            "d": str(r["日期"])[:10], "o": round(float(r["开盘"]), 4),
                            "h": round(float(r["最高"]), 4), "l": round(float(r["最低"]), 4),
                            "c": round(float(r["收盘"]), 4), "v": float(r["成交量"]),
                        })
                    cache[code] = {"theme": item["theme"], "name": item.get("etf_name", ""), "bars": bars}
                    ok = True
                    break
            except Exception:
                time.sleep(1.0)
        if not ok:
            fail.append(code)
        time.sleep(0.15)
    # 仅当成功数足够时才覆盖，避免大面积失败把缓存清空
    if len(cache) >= max(10, len(uni) // 2):
        _dump_json(ETF_DAILY_FILE, cache)
        load_etf_cache(force=True)
    return len(cache), fail


def refresh_sector_members():
    """刷新行业成分股映射（akshare 东财板块）。供每周 workflow 调用；失败保留旧表。

    返回 (成功行业数, 失败列表)。写入 sector_members.json。
    """
    import akshare as ak
    members = load_sector_members()
    old = dict(members)
    fail = []
    try:
        boards = ak.stock_board_industry_name_em()
        board_names = set(boards["板块名称"].astype(str).tolist())
    except Exception as e:
        return 0, ["板块列表: %s" % str(e)[:50]]
    for theme, info in old.items():
        board = info.get("board", "")
        matched = board if board in board_names else next(
            (b for b in board_names if board in b or b in board), None)
        if not matched:
            fail.append(theme)
            continue
        try:
            cons = ak.stock_board_industry_cons_em(symbol=matched)
            codes = [str(c).zfill(6) for c in cons["代码"].tolist()]
            members[theme] = dict(info)
            members[theme]["board"] = matched
            members[theme]["codes"] = codes
            members[theme]["count"] = len(codes)
        except Exception:
            fail.append(theme)
        time.sleep(0.3)
    ok = len(old) - len(fail)
    if ok >= max(10, len(old) // 2):
        _dump_json(SECTOR_MEMBERS_FILE, members)
    return ok, fail


# ============ 【G】三块信号：①历史行业经验 ②题材ETF趋势 ③题材雷达 ============
def load_seasonality():
    """加载历史月度规律数据（2020-2026）。概念模式读概念版季节性。"""
    if CONCEPT_MODE:
        d = _load_json(CONCEPT_SEASON_FILE, {}) or {}
        if d:
            return d
    return _load_json(SEASON_FILE, {}) or {}


def season_themes(month=None):
    """【块① 历史行业经验】当前月历史强势题材（AND口径，2026-12-11 用户定稿）。

    题材必须同时满足：
      A. 历史季节性：当前月评分TOP-N 且胜率≥门槛。
      B. 历史同月牛股印证：历史上该月(2022-2025)该题材任一成分股月内涨幅≥100%(翻倍)。
         用历史年份同月(与季节性统计同源)，而非2026当下实时数据。
    两者AND才算①命中——季节性规律 + 历史上这个月真出过妖股，双重确认。
    返回 (themes_set, detail_dict{theme:{均值,胜率,样本,评分,历史牛股,牛股年份,牛股涨幅}})。
    """
    if month is None:
        month = datetime.now().month
    d = load_seasonality()
    tops = d.get("season_top", {}).get(str(month), []) or []
    tops = tops[:SEASON_TOP_N]
    seasonal = {}
    for r in tops:
        theme = r.get("题材", "")
        if not theme or r.get("胜率", 0) < SEASON_MIN_WIN:
            continue
        seasonal[theme] = {"均值": r.get("均值", 0), "胜率": r.get("胜率", 0),
                           "样本": r.get("样本", 0), "评分": r.get("评分", 0)}
    if not seasonal:
        return set(), {}

    # B. 历史同月牛股印证（按月自动）：读按月缓存 hist[month][code][year]，
    #    算该题材每年最大涨幅，取四年最大值≥100%则命中；每年最大值存detail供展示。
    hit, detail = set(), {}
    cache_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), HIST_BULL_CACHE)
    try:
        hist = {}
        if os.path.isfile(cache_path):
            with gzip.open(cache_path, "rt", encoding="utf-8") as _f:
                hist = json.load(_f)
        month_hist = hist.get(str(month), {})   # 当前月的历史数据（按月自动识别）
        mem = load_sector_members()
        for theme, dinfo in seasonal.items():
            codes = mem.get(theme, {}).get("codes", [])
            # 每一年该题材的最大牛股涨幅
            year_max = {}
            for y in HIST_BULL_YEARS:
                yb = [(month_hist.get(c, {}).get(y, 0), c) for c in codes]
                year_max[y] = max(yb) if yb else (0, "")
            # 四年取最大
            best_year = max(HIST_BULL_YEARS, key=lambda y: year_max[y][0])
            best_up, best_code = year_max[best_year]
            if best_up >= HIST_BULL_MIN:
                hit.add(theme)
                detail[theme] = {**dinfo, "历史牛股": best_code,
                                 "牛股年份": best_year, "牛股涨幅": round(best_up, 1),
                                 "每年最大": {y: round(year_max[y][0], 1) for y in HIST_BULL_YEARS}}
    except Exception as e:
        print("[season] 历史牛股扫描失败(不影响季节性): %s" % str(e)[:80], file=sys.stderr)
    return hit, detail


def etf_golden_themes():
    """【块② 题材资金启动】缩量回踩后放量（2026-12-17 用户定稿，替代滞后的MA5金叉）。

    判定（题材指数日线，三条件）：
      ① 昨日回踩：昨收 < 前日收
      ② 今日转涨：今收 > 昨收
      ③ 今日放量：今量 > 前3日均量 × 1.3（PULLBACK_VOL_MULT）
    信号在最近 ETF_GOLDEN_MAX_AGE 日内有效，按新鲜度取 TOP-N。

    为什么替代金叉：回测25,649个金叉事件后5日仅+0.24%/胜率50%（滞后，
    提示时龙头近5日已涨18.8%）；回踩放量7,563样本后5日+0.68%/胜率52%，
    且信号时题材前5日仅+0.93%（早期）——真正抓"资金进攻第一天"。

    返回 (themes_set, detail_dict{theme:{放量,放量天数,量比,回踩幅度,趋势}})。
    """
    cache = load_etf_cache() or {}
    hit, detail = set(), {}
    ranked = []   # (排序键, theme, detail)
    for code, info in cache.items():
        theme = info.get("theme", "")
        bars = info.get("bars", [])
        if not theme or len(bars) < 15:
            continue
        closes = [float(b["c"]) for b in bars]
        vols = [float(b.get("v", 0)) for b in bars]
        n = len(closes)
        # 找最近一次"缩量回踩后放量"信号
        burst, age, volr, pull = False, 999, 0.0, 0.0
        for i in range(n - 1, max(4, n - 1 - ETF_GOLDEN_MAX_AGE), -1):
            if i < 4:
                continue
            today_up = closes[i] > closes[i - 1]
            yest_down = closes[i - 1] < closes[i - 2]
            avg3 = sum(vols[i - 3:i]) / 3.0
            vol_ok = avg3 > 0 and vols[i] > avg3 * PULLBACK_VOL_MULT
            if today_up and yest_down and vol_ok:
                burst, age = True, n - 1 - i
                volr = vols[i] / avg3 if avg3 > 0 else 0
                pull = (closes[i - 1] / closes[i - 2] - 1) * 100   # 昨日回踩幅度
                break
        if not burst:
            continue
        d = {"放量": True, "放量天数": age, "量比": round(volr, 2),
             "回踩幅度": round(pull, 2), "趋势": "回踩放量"}
        # 排序：信号越近越前；量比越大（资金越猛）越前
        key = (age, -volr)
        ranked.append((key, theme, d))
    if CONCEPT_MODE:
        ranked.sort(key=lambda x: x[0])
        for _, theme, d in ranked[:CONCEPT_GOLDEN_TOP_N]:
            hit.add(theme)
            detail[theme] = d
    else:
        for key, theme, d in ranked:
            hit.add(theme)
            detail[theme] = d
    return hit, detail


# ===== ②主导信号源开关（2026-12-23 用户定稿）=====
# "big_yang1"（默认·方案①）：题材指数「放量大阳线(实体≥4% 且 量>前3日均量×1.3)后第1日」为提示日——
#   2026 全题材回测选龙头(次日开盘买·持有1日)准确率60.40%/净期望+2.104%/t10.52/正期望月73%
#   补充回测：追高幅度与后续收益正相关（已追高≥35%档68.4%/+4.75%），持有3日报-3.61%、等回踩更差
# "big_yang"（备选·方案②）：实体≥6%大阳线后第2日为提示日——56.39%/+1.332%/t6.47/正期望月64%
# "pullback"（旧）：缩量回踩后放量（回测44.63%/-0.191%，对照用）
LEADER_SIGNAL = "big_yang1"
BIGYANG_PRESETS = {
    "big_yang1": {"body": 4.0, "lag": 1, "vol_mult": 1.3},   # 放量大阳线后1日（默认）
    "big_yang":  {"body": 6.0, "lag": 2, "vol_mult": None},  # 实体≥6%大阳线后2日
}
_BG = BIGYANG_PRESETS.get(LEADER_SIGNAL, BIGYANG_PRESETS["big_yang1"])
BIGYANG_BODY     = _BG["body"]       # 大阳线实体阈值(%)
BIGYANG_LAG      = _BG["lag"]        # 提示日=大阳线后第N日
BIGYANG_VOL_MULT = _BG["vol_mult"]   # 放量倍数(相对前3日均量)，None=不要求


def _sig_label():
    """当前②主导信号名称（供文案/日志复用）。"""
    if LEADER_SIGNAL == "pullback":
        return "缩量回踩后放量"
    if BIGYANG_VOL_MULT:
        return "放量大阳线(实体≥%.0f%%·量≥前3日均量%.1f倍)后%d日" % (
            BIGYANG_BODY, BIGYANG_VOL_MULT, BIGYANG_LAG)
    return "实体≥%.0f%%大阳线后%d日" % (BIGYANG_BODY, BIGYANG_LAG)


def big_yang_themes(asof=None):
    """【②主导·新条件】题材指数实体≥BIGYANG_BODY%大阳线后第BIGYANG_LAG日为提示日。

    判定（题材指数日线，严格因果只用 asof 及之前数据）：
      提示日 D → 检查 D-BIGYANG_LAG 那根K线：(收-开)/开 ≥ BIGYANG_BODY%
    信号仅在大阳线后第 LAG 日当天有效（不提前、不拖后，与回测口径一致）。
    返回 (themes_set, detail{theme:{实体%,大阳线日,提示日}})。"""
    cache = load_etf_cache() or {}
    hit, detail = set(), {}
    ranked = []
    for code, info in cache.items():
        theme = info.get("theme", "")
        bars = info.get("bars", [])
        if not theme or len(bars) < BIGYANG_LAG + 32:
            continue
        if asof:
            _as = _norm_date(asof)
            bars = [b for b in bars if _norm_date(b.get("d", "")) <= _as]
        # 2026-12-31 修复：缓存历史可能混用 20261229 / 2026-12-29 两种格式，按规范化日期排序
        bars = sorted(bars, key=lambda b: _norm_date(b.get("d", "")))
        i = len(bars) - 1                      # 提示日=最新一根
        j = i - BIGYANG_LAG                    # 大阳线位置
        if j < 3:
            continue
        o, c = float(bars[j].get("o", 0)), float(bars[j].get("c", 0))
        if o <= 0 or c <= 0:
            continue
        body = (c - o) / o * 100
        if body < BIGYANG_BODY:
            continue
        vol_ratio = None
        if BIGYANG_VOL_MULT:                   # 放量确认：大阳线量 > 前3日均量 × 倍数
            vj = float(bars[j].get("v", 0) or 0)
            v3 = [float(b.get("v", 0) or 0) for b in bars[j - 3:j]]
            v3 = [x for x in v3 if x > 0]
            if vj <= 0 or not v3:
                continue
            avg3 = sum(v3) / len(v3)
            if avg3 <= 0 or vj <= avg3 * BIGYANG_VOL_MULT:
                continue
            vol_ratio = round(vj / avg3, 2)
        d = {"实体": round(body, 1), "大阳线日": _norm_date(bars[j].get("d", "")),
             "提示日": _norm_date(bars[i].get("d", ""))}
        if vol_ratio is not None:
            d["量比"] = vol_ratio
        # 量能延续 = 提示日题材量 / 大阳线启动日题材量（严格因果，只用 <= 提示日数据）
        vj_i, vj_j = float(bars[i].get("v", 0) or 0), float(bars[j].get("v", 0) or 0)
        if vj_j > 0:
            d["量能延续"] = round(vj_i / vj_j, 2)
        ranked.append((-body, theme, d))       # 实体越大越前
    ranked.sort(key=lambda x: x[0])
    for _, theme, d in ranked[:CONCEPT_GOLDEN_TOP_N]:
        hit.add(theme)
        detail[theme] = d
    return hit, detail


def leader_theme_signal(asof=None):
    """按 LEADER_SIGNAL 开关返回 ②主导题材集合与明细。"""
    if LEADER_SIGNAL in ("big_yang", "big_yang1"):
        return big_yang_themes(asof)
    return etf_golden_themes()


# ============ 【D】个股-题材相关性判定（强相关 / 跟风票）============
def load_market_bars(repo_root=None):
    """惰性加载全市场个股日线 {code: [(date, close), ...]}，只读本地缓存。"""
    global _MARKET_BARS
    if _MARKET_BARS is not None:
        return _MARKET_BARS
    import glob as _glob
    import gzip as _gzip
    root = repo_root or REPO_ROOT
    store = os.path.join(root, "common", "state", "market_daily")
    data = {}
    for fp in sorted(_glob.glob(os.path.join(store, "*", "*.csv.gz"))):
        try:
            with _gzip.open(fp, "rt", encoding="utf-8") as f:
                next(f, None)
                for line in f:
                    p = line.rstrip("\n").split(",")
                    if len(p) < 6:
                        continue
                    try:
                        data.setdefault(p[0], []).append((p[1], float(p[5])))
                    except (ValueError, IndexError):
                        pass
        except Exception:
            continue
    for c in data:
        data[c].sort(key=lambda x: x[0])
    _MARKET_BARS = data
    return data


def _closes_from(seq, n):
    """取序列最近 n 个收盘价。"""
    return [c for _, c in seq[-n:]]


def _ret_n(closes, n):
    """近 n 日涨幅(%)，收盘序列长度需 > n。"""
    if len(closes) <= n:
        return None
    base = closes[-1 - n]
    return (closes[-1] / base - 1) * 100 if base else None


def _corr(a, b):
    """皮尔逊相关系数，返回 float 或 None。"""
    if not a or not b or len(a) != len(b):
        return None
    n = len(a)
    if n < 3:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((a[i] - ma) * (b[i] - mb) for i in range(n)) / (va * vb) ** 0.5


def _max_drawdown_from_rets(rets):
    """由日收益率序列算最大回撤(正数，%)。"""
    if not rets:
        return None
    nav, peak, mdd = 1.0, 1.0, 0.0
    for r in rets:
        nav *= (1 + r)
        peak = max(peak, nav)
        if peak > 0:
            mdd = max(mdd, (peak - nav) / peak)
    return mdd * 100


def _capture_ratios(stock_rets, base_rets):
    """上行/下行捕获率：题材涨的日子里个股涨幅/题材涨幅；跌的日子里跌幅比。
    up≥1 涨时跑赢，down≤1 跌时抗跌。返回 (up_capture, down_capture)。"""
    ups_s = [stock_rets[i] for i in range(len(base_rets)) if base_rets[i] > 0.002]
    ups_b = [base_rets[i] for i in range(len(base_rets)) if base_rets[i] > 0.002]
    dns_s = [stock_rets[i] for i in range(len(base_rets)) if base_rets[i] < -0.002]
    dns_b = [base_rets[i] for i in range(len(base_rets)) if base_rets[i] < -0.002]
    up = (sum(ups_s) / sum(ups_b)) if ups_b and sum(ups_b) > 0 else None
    dn = (sum(dns_s) / sum(dns_b)) if dns_b and sum(dns_b) < 0 else None
    return (round(up, 2) if up is not None else None,
            round(dn, 2) if dn is not None else None)


_THEME_STORE = None
_THEME_STORE_TRIED = False


def _get_theme_store(repo_root=None):
    """惰性加载 common/theme_store（奥雅题材龙头比较口径），失败返回 None。"""
    global _THEME_STORE, _THEME_STORE_TRIED
    if _THEME_STORE_TRIED:
        return _THEME_STORE
    _THEME_STORE_TRIED = True
    try:
        root = repo_root or REPO_ROOT
        common_dir = os.path.join(root, "common")
        if common_dir not in sys.path:
            sys.path.insert(0, common_dir)
        import theme_store
        _THEME_STORE = theme_store
    except Exception as e:
        print("[相关性对齐] theme_store 加载失败: %s" % str(e)[:80], file=sys.stderr)
        _THEME_STORE = None
    return _THEME_STORE


_THEME_ATTR = None
_THEME_ATTR_TRIED = False


def _get_theme_attr(repo_root=None):
    """惰性加载 common/theme_attr（统一题材标签口径），失败返回 None。"""
    global _THEME_ATTR, _THEME_ATTR_TRIED
    if _THEME_ATTR_TRIED:
        return _THEME_ATTR
    _THEME_ATTR_TRIED = True
    try:
        root = repo_root or os.path.abspath(os.path.join(HERE, ".."))
        if root not in sys.path:
            sys.path.insert(0, root)
        common = os.path.join(root, "common")
        if common not in sys.path:
            sys.path.insert(0, common)
        import theme_attr
        _THEME_ATTR = theme_attr
    except Exception as e:
        print("[theme_attr] 加载失败(不影响推送): %s" % str(e)[:80], file=sys.stderr)
        _THEME_ATTR = None
    return _THEME_ATTR


def stock_theme_relevance(code, theme, is_leader=False, repo_root=None,
                          market=None, etf_cache=None, members=None):
    """判定个股自身强弱（用户定义：涨时冲前列 + 跌时抗跌）。

    基准用「题材成分股等权组合」（与个股同为 market_daily，日期完全对齐）。
    注意：相关系数只衡量"同步"，同步≠强，**不再作为强相关加分项**。
    强弱三要素（相对题材等权基准）：
      ① 领涨：近5日涨幅在题材成分股中的分位（前35%=领涨；后35%=涨少）
      ② 抗跌：近10日最大回撤/题材基准最大回撤（≤1.05抗跌；>1.20跌多）
      ③ 上行捕获：题材上涨日个股涨幅/题材涨幅（<0.6=题材涨它不涨）
    背离(相关<0.25)与明显跑输(超额≤-3%)作为额外负面证据。
    雷达龙头给加分，但不再免检（涨少跌多照样剔除）。

    返回 dict：
      level(强相关·龙头/强相关/中性/跟风票), score, desc,
      pos_pct, corr, excess5, dd_ratio, up_capture, down_capture
    """
    out = {"level": "数据不足", "score": 0, "desc": "行情数据不足，无法判定",
           "pos_pct": None, "corr": None, "excess5": None,
           "ret5": None, "theme_ret5": None,
           "dd_ratio": None, "up_capture": None, "down_capture": None}
    try:
        market = market if market is not None else load_market_bars(repo_root)
        members = members if members is not None else load_sector_members()
        # 收集市场最新交易日（供龙头比较对齐日期）
        _mkt_dates = []
        try:
            _mkt_dates = [s[-1][0] for s in market.values() if s]
        except Exception:
            pass
        info = members.get(theme, {})
        member_codes = info.get("codes", [])
        seq = market.get(code, [])
        if len(seq) < 25:
            return out
        closes = _closes_from(seq, 30)
        ret5 = _ret_n(closes, 5)
        if ret5 is None:
            return out
        out["ret5"] = round(ret5, 2)

        # 收集题材成分股近5日涨幅 + 近20日收益率序列（全部同日对齐）
        peer_rets = []
        peer_ret_series = []
        for mc in member_codes:
            s = market.get(mc, [])
            if len(s) < 25:
                continue
            cl = _closes_from(s, 30)
            r = _ret_n(cl, 5)
            if r is None:
                continue
            peer_rets.append(r)
            if len(cl) >= 21:
                peer_ret_series.append([(cl[i] / cl[i - 1] - 1) for i in range(len(cl) - 20, len(cl))])

        # ① 题材内近5日涨幅分位 + 题材等权5日涨幅（取中位数，抗极端）
        pos_pct = None
        theme_ret5 = None
        if peer_rets:
            theme_ret5 = float(np.median(peer_rets))
            pos_pct = sum(1 for r in peer_rets if r <= ret5) / len(peer_rets) * 100
            out["pos_pct"] = round(pos_pct, 1)
            out["peer_n"] = len(peer_rets)
            out["theme_ret5"] = round(theme_ret5, 2)

        # ②③ 个股与题材等权基准的相关系数 + 相对超额 + 抗跌/捕获
        corr = None
        excess5 = None
        dd_ratio = None
        up_capture = down_capture = None
        if peer_ret_series:
            # 基准每日收益 = 当日所有成分股收益的中位数
            base = [float(np.median([ps[i] for ps in peer_ret_series]))
                    for i in range(20)]
            sr = [(closes[i] / closes[i - 1] - 1) for i in range(len(closes) - 20, len(closes))]
            corr = _corr(sr, base)
            # 抗跌：近10日个股最大回撤 / 题材基准最大回撤（>1 跌得比题材狠）
            s_dd = _max_drawdown_from_rets(sr[-10:])
            b_dd = _max_drawdown_from_rets(base[-10:])
            if s_dd is not None and b_dd is not None and b_dd > 0.3:
                dd_ratio = round(s_dd / b_dd, 2)
            # 上行/下行捕获：题材涨/跌的日子里个股跟涨/抗跌程度
            up_capture, down_capture = _capture_ratios(sr[-10:], base[-10:])
        if theme_ret5 is not None:
            excess5 = ret5 - theme_ret5
        out["corr"] = round(corr, 2) if corr is not None else None
        out["excess5"] = round(excess5, 2) if excess5 is not None else None
        out["dd_ratio"] = dd_ratio
        out["up_capture"] = up_capture
        out["down_capture"] = down_capture

        # ===== 综合评分 =====
        # ===== 新口径：领涨 + 抗跌 双维度（2026-12-09 用户定义）=====
        # 强势 = 涨的时候冲在题材前列 + 跌的时候比题材抗跌。
        # 相关系数只证明"同步"，不同步/同步都不改变强弱结论，仅背离时扣分。
        score = 0
        reasons = []
        weak_flags = []   # 涨少/跌多类负面证据（命中任一即剔除）
        strong_flags = []

        # 预判"领涨票"：分位≥65 且 上行捕获≥0.8。
        # 领涨票暴涨后必然伴随较大回吐，回撤比会被放大（如金徽酒5日涨19%后回吐4.4%，
        # 回撤比1.9），这种"涨出来的回撤"不是"跌得比题材狠"。故领涨票的"跌多"
        # 改用下行捕获(题材跌时它是否跟跌)判断，回撤比不再一票否决。
        is_leading = ((pos_pct is not None and pos_pct >= REL_POS_STRONG) and
                      (up_capture is not None and up_capture >= REL_UP_OK))

        # ① 领涨：近5日涨幅在题材内的分位
        if pos_pct is not None:
            rank_pct = 100 - pos_pct
            if pos_pct >= REL_POS_STRONG:
                score += 2
                strong_flags.append("领涨(近5日涨幅题材前%.0f%%)" % rank_pct)
            elif pos_pct <= REL_POS_WEAK:
                score -= 2
                weak_flags.append("涨少(近5日涨幅题材后%.0f%%)" % pos_pct)
            else:
                weak_flags.append("涨幅居中(题材分位%.0f%%，非前列)" % pos_pct)

        # ② 抗跌：近10日最大回撤比（>1.2 跌得比题材狠 → 剔除）
        #    领涨票豁免：暴涨后的回吐属正常，回撤比不判"跌多"，改由④下行捕获判定。
        if dd_ratio is not None:
            if dd_ratio <= REL_DD_OK:
                score += 2
                strong_flags.append("抗跌(回撤仅题材%.0f%%)" % (dd_ratio * 100))
            elif dd_ratio > REL_DD_BAD:
                if is_leading:
                    reasons.append("领涨票回吐(回撤%.0f%%，按下行捕获判跌多)" % (dd_ratio * 100))
                else:
                    score -= 2
                    weak_flags.append("跌多(回撤为题材%.0f%%)" % (dd_ratio * 100))
            else:
                weak_flags.append("回撤与题材相当(%.0f%%)" % (dd_ratio * 100))

        # ③ 上行捕获：题材涨的日子里个股跟不跟得上（<0.6 涨少 → 剔除）
        if up_capture is not None:
            if up_capture >= REL_UP_OK:
                score += 2
                strong_flags.append("涨时跟涨(捕获%.2f)" % up_capture)
            elif up_capture < REL_UP_BAD:
                score -= 2
                weak_flags.append("涨少(题材涨时个股仅跟%.0f%%)" % (up_capture * 100))
            else:
                weak_flags.append("跟涨偏弱(捕获%.2f)" % up_capture)

        # ④ 下行捕获辅助（跌时跌幅比，>1.2 同样是跌多）
        if down_capture is not None and down_capture > REL_DD_BAD:
            weak_flags.append("跌时放大(跌幅为题材%.0f%%)" % (down_capture * 100))

        # ⑤ 明显跑输/背离作为额外负面证据
        if excess5 is not None and excess5 <= REL_EXCESS_WEAK:
            score -= 1
            weak_flags.append("跑输题材%+.1f%%" % excess5)
        if corr is not None and corr < REL_CORR_WEAK:
            weak_flags.append("与题材背离(相关%.2f)" % corr)

        # ⑥ 雷达龙头：加分但不再免检（涨少跌多照样被 weak 剔除）
        if is_leader:
            score += 2
            strong_flags.append("雷达龙头")

        reasons.extend(strong_flags)
        reasons.extend(weak_flags)

        # level 判定：只要出现"涨少/跌多"类硬伤（有数据支撑），一律剔除。
        # 不再因为相关度高或龙头身份而豁免。
        hard_weak = any(k in f for f in weak_flags
                        for k in ("涨少", "跌多", "跌时放大", "跑输", "背离", "回撤为题材"))
        if hard_weak:
            level = "跟风票"
        elif score >= 3 and strong_flags:
            level = "强相关·龙头" if is_leader else "强相关"
        elif score >= 2 and is_leader:
            level = "强相关·龙头"
        else:
            level = "中性"

        # ===== 奥雅交叉验证（题材一致时才采信，避免错配）=====
        # 只有当奥雅判定的题材与本模型题材一致时，bad_follower 才有可比性；
        # 题材不同（如本模型=草甘膦、奥雅=国企改革）说明选错龙头，忽略之。
        if ALIGN_LEADER_STYLE and not is_leader and level.startswith("强相关"):
            ts = _get_theme_store(repo_root)
            if ts is not None:
                try:
                    cur_date = max(_mkt_dates) if _mkt_dates else None
                    mt = ts.match(code, date=cur_date)
                    oya_theme = (mt or {}).get("best_theme", "")
                    theme_same = (not theme) or (not oya_theme) or (oya_theme == theme) or (theme in (mt or {}).get("themes", []))
                    if mt and mt.get("bad_follower") and theme_same:
                        lc = mt.get("leader") or {}
                        lbl = lc.get("label", "")
                        ld = lc.get("leader_name", "")
                        lp = lc.get("leader_pct")
                        sp = lc.get("stock_pct")
                        note = "奥雅口径·与龙头%s：%s" % (ld, lbl)
                        if lp is not None and sp is not None:
                            note += "（龙头%+.1f%% vs 个股%+.1f%%）" % (lp, sp)
                        reasons.append(note)
                        out["leader_label"] = lbl
                        out["leader_name"] = ld
                        out["leader_theme"] = oya_theme
                        level = "跟风票"   # 强制降级，与奥雅口径一致
                        score = min(score, -1)
                except Exception:
                    pass   # 龙头比较失败时保留本模型判定
        out["level"] = level
        out["score"] = score
        out["desc"] = "；".join(reasons) if reasons else "与题材联动中性，无明显领涨或滞涨"
        return out
    except Exception as e:
        out["desc"] = "相关性计算异常：%s" % str(e)[:60]
        return out


def run_theme_radar(repo_root=None):
    """现场调用 theme_radar/daily_radar.scan()，返回题材启动信号。

    复用仓库内现成行情数据（零额外网络请求），不推送、不写去重状态。
    返回 (ok, radar_dict, err)：
      radar_dict = {"themes":[...启动题材], "primary":[...], "secondary":[...],
                    "leader_codes":[...龙头股], "asof":日期}
    """
    if not USE_THEME_RADAR:
        return False, {}, "第三块已关闭"
    try:
        repo_root = repo_root or REPO_ROOT
        tr_dir = os.path.join(repo_root, "theme_radar")
        if not os.path.isfile(os.path.join(tr_dir, "daily_radar.py")):
            return False, {}, "题材雷达脚本不存在"
        if tr_dir not in sys.path:
            sys.path.insert(0, tr_dir)
        import daily_radar
        import importlib
        importlib.reload(daily_radar)   # 用最新代码
        # 概念模式让雷达也扫375概念，确保块③题材名与①②口径对齐
        res = daily_radar.scan(asof=None, apply_dedup=False, use_concept=CONCEPT_MODE)
        if not res.get("ok"):
            return False, {}, res.get("error", "雷达扫描失败")
        return True, res, ""
    except Exception as e:
        return False, {}, "雷达调用异常: %s" % str(e)[:100]


def _scan_first_seen(repo_root=None):
    """扫描四大模型台账全部历史文件，返回 {code: 最早入选日}。
    用于推送判断个股是"新入池"还是"已提示N天"，回答"最早何时能推送"。"""
    root = repo_root or REPO_ROOT
    seen = {}
    models = [("powei", "powei"), ("lotus", "lotus")]
    if USE_YIDA:
        models.insert(0, ("yida", "yida"))
    for _, folder in models:
        d = os.path.join(root, "common", "state", "recommendations", folder)
        if not os.path.isdir(d):
            continue
        for f in sorted(x for x in os.listdir(d) if x.endswith(".json")):
            dt = f[:10]
            try:
                j = _load_json(os.path.join(d, f), {}) or {}
                picks = j.get("picks", []) if isinstance(j, dict) else []
                for p in picks:
                    c = str(p.get("code", "")).zfill(6)
                    if not c.isdigit():
                        continue
                    if c not in seen or dt < seen[c]:
                        seen[c] = dt
            except Exception:
                continue
    return seen


def analyze_three_blocks(resonance_list=None, model_picks=None, radar=None,
                         radar_ok=False, radar_err="", repo_root=None, month=None):
    """对四大模型候选票逐只研判三块题材信号，「或」关系，三块全中标🔥绝佳。

    三块均是对「题材」的研判（不是个股金叉）：
      ① 历史行业经验：个股题材在当前月份历史季节性TOP且胜率达标
      ② 题材ETF趋势：个股题材对应ETF MA5金叉MA10/多头排列
      ③ 题材启动：个股题材被雷达识别为启动，或个股是启动题材龙头
    个股本身由四大模型选出，本函数不再做个股金叉确认。

    返回 (blocks, meta)
    """
    radar = radar or {}
    start_themes = set(radar.get("themes", []))
    leader_codes = set(radar.get("leader_codes", []))
    # 块① 历史行业经验
    season_set, season_detail = season_themes(month)
    # 块② 题材ETF趋势
    etf_set, etf_detail = etf_golden_themes()
    # 块③ 题材雷达
    radar_leader_theme = {}
    radar_leader_name = {}
    for r in radar.get("primary", []) + radar.get("secondary", []):
        if r.get("leader"):
            radar_leader_theme[r["leader"]] = r.get("theme", "")
            if r.get("leader_name") and r.get("leader_name") != "-":
                radar_leader_name[r["leader"]] = r["leader_name"]
    members = load_sector_members()
    code2theme = {}
    theme2codes = {}
    for theme, info in members.items():
        for c in info.get("codes", []):
            code2theme.setdefault(c, []).append((theme, info.get("etf_code", "")))
            theme2codes.setdefault(theme, []).append(c)

    # ===== 模型样本新鲜度检查（2026-12-16 用户要求）=====
    # 基准 = 行情库最新交易日（不是系统日历日，隔夜/周末跑也不会误判）。
    # 各模型台账日期≠基准 → 老样本，整批剔除不参与三块筛选；
    # 台账样本数=0 → 空样本，记录跳过原因；结果写入 meta 供推送明示。
    market_date = _latest_market_date(repo_root)
    model_check = {}   # {模型: {"日期","样本数","状态","原因"}}
    if model_picks is None:
        _raw = {
            "破位": _latest_ledger("powei", repo_root),
            "莲花": _latest_ledger("lotus", repo_root),
            "奥雅": _latest_oya_ledger(repo_root),
        }
        if USE_YIDA:
            _raw["怡达"] = _latest_ledger("yida", repo_root)
        model_picks = {}
        for model, picks in _raw.items():
            led_date, led_n = _model_ledger_info(model, repo_root)
            if led_n <= 0:
                model_check[model] = {"日期": led_date, "样本数": 0, "状态": "空样本",
                                      "原因": "今日无样本"}
            elif market_date and led_date and led_date != market_date:
                model_check[model] = {"日期": led_date, "样本数": led_n, "状态": "老样本",
                                      "原因": "数据停留在%s(基准%s)" % (led_date, market_date)}
            else:
                model_check[model] = {"日期": led_date, "样本数": led_n, "状态": "当日",
                                      "原因": ""}
                model_picks[model] = picks   # 仅当日样本进入候选池

    # 候选池 = 四大模型选股（个股由模型选出，本模型不独立选股）
    cand = {}
    for model, picks in model_picks.items():
        for code, info in picks.items():
            d = cand.setdefault(code, {"name": info.get("name", ""), "sources": [],
                                       "score": info.get("score", 0)})
            d["sources"].append(model)
            try:
                d["score"] = max(float(d["score"] or 0), float(info.get("score", 0) or 0))
            except Exception:
                pass

    # 补名称：从 universe
    if any(not v["name"] for v in cand.values()):
        try:
            uni = _load_json(os.path.join(repo_root or REPO_ROOT, "common", "state", "universe.json"), []) or []
            nmap = {x["code"]: x["name"] for x in uni} if isinstance(uni, list) else {}
            for c, d in cand.items():
                if not d["name"]:
                    d["name"] = nmap.get(c, "")
        except Exception:
            pass

    # 预加载全市场日线（相关性判定用，只加载一次）
    try:
        _mkt = load_market_bars(repo_root)
    except Exception:
        _mkt = {}

    # 预扫描台账：每只候选票的"最早入选日/入选天数"（供推送判断新老票）
    first_seen = _scan_first_seen(repo_root)

    blocks = []
    for code, info in cand.items():
        my_themes = [t[0] for t in code2theme.get(code, [])]  # 个股所属题材
        theme = my_themes[0] if my_themes else ""
        etf = code2theme.get(code, [(None, "")])[0][1] if code2theme.get(code) else ""
        is_leader = code in leader_codes
        radar_theme = radar_leader_theme.get(code, "")
        # 块① 历史行业经验
        hit1_themes = [t for t in my_themes if t in season_set]
        block1 = bool(hit1_themes or (is_leader and radar_theme in season_set))
        theme1 = hit1_themes[0] if hit1_themes else (radar_theme if block1 else "")
        # 块② 题材ETF趋势
        hit2_themes = [t for t in my_themes if t in etf_set]
        block2 = bool(hit2_themes or (is_leader and radar_theme in etf_set))
        theme2 = hit2_themes[0] if hit2_themes else (radar_theme if block2 else "")
        # 块③ 题材启动（题材被雷达识别，或个股是龙头）
        hit3_themes = [t for t in my_themes if t in start_themes]
        block3 = bool(hit3_themes or is_leader)
        theme3 = hit3_themes[0] if hit3_themes else (radar_theme if is_leader else "")
        hit_count = sum([block1, block2, block3])
        if hit_count == 0:
            continue
        if hit_count == 3:
            level = "🔥绝佳"
        elif hit_count == 2:
            level = "⭐双确认"
        else:
            level = "单信号"
        # 该题材的补充说明（供推送展示历史经验/ETF趋势详情）
        show_theme = theme1 or theme2 or theme3 or theme
        # 个股-题材相关性判定（强相关 / 跟风票）
        rel = stock_theme_relevance(code, show_theme, is_leader=is_leader,
                                    repo_root=repo_root, market=_mkt, members=members)
        # 入选历史：最早入选日 + 已提示天数（相对最新交易日=雷达asof或行情最新日）
        fs = first_seen.get(code, "")
        info_date = info.get("date", "") or ""
        cur_day = radar.get("asof", "") or (radar.get("asof", "") or "")
        if not cur_day and _mkt:
            try:
                cur_day = max(seq[-1][0] for seq in _mkt.values() if seq)
            except Exception:
                cur_day = ""
        if fs and cur_day:
            try:
                days_seen = (datetime.strptime(cur_day, "%Y-%m-%d") - datetime.strptime(fs, "%Y-%m-%d")).days + 1
                # 换算为交易日数（用全市场日线日期序列），更贴合"提示了几个交易日"
                if _mkt:
                    all_dates = sorted({d for seq in _mkt.values() for d, _ in seq[-15:]})
                    td = [d for d in all_dates if fs <= d <= cur_day]
                    if td:
                        days_seen = len(td)
            except Exception:
                days_seen = 0
        else:
            days_seen = 0
        blocks.append({
            "code": code, "name": info["name"], "theme": show_theme,
            "etf_code": etf, "model": "/".join(info["sources"]), "score": info["score"],
            "block1": block1, "block2": block2, "block3": block3,
            "theme1": theme1, "theme2": theme2, "theme3": theme3,
            "season": season_detail.get(theme1, {}) if block1 else {},
            "etf_trend": etf_detail.get(theme2, {}) if block2 else {},
            "is_leader": is_leader,
            "rel": rel, "rel_level": rel.get("level", "数据不足"), "rel_desc": rel.get("desc", ""),
            "first_seen": fs, "days_seen": days_seen, "signal_date": info_date,
            "hit_count": hit_count, "level": level,
        })

    blocks.sort(key=lambda x: (-x["hit_count"], -(x["score"] or 0), x["code"]))
    counts = {"绝佳": 0, "双确认": 0, "单信号": 0}
    for b in blocks:
        if b["hit_count"] == 3:
            counts["绝佳"] += 1
        elif b["hit_count"] == 2:
            counts["双确认"] += 1
        else:
            counts["单信号"] += 1
    radar_leaders = [r.get("leader_name") or r.get("leader", "") for r in
                     radar.get("secondary", []) + radar.get("primary", []) if r.get("leader")]
    from collections import Counter as _Counter
    rel_counts = dict(_Counter(b["rel_level"] for b in blocks))

    # ===== ①历史强势题材的「本周表现」（2026-12-11 用户要求）=====
    # 用题材指数缓存算近5交易日涨跌（≈一周，自动适配最新数据日），
    # 龙头取 theme_store 当日动态龙头；供每日三块研判①块展示题材变动。
    season_week = {}
    try:
        _idx = load_etf_cache()
        _ts = _get_theme_store()
        _themes_daily = (_ts.load_daily().get("themes") or {}) if _ts is not None else {}
        for _t in season_set:
            _bars = (_idx.get(_t) or {}).get("bars", [])
            _wk = None
            if len(_bars) >= 6 and _bars[-6].get("c", 0) > 0:
                _wk = (_bars[-1]["c"] / _bars[-6]["c"] - 1) * 100
            _lname = ""
            _rec = _themes_daily.get(_t) or {}
            _lds = _rec.get("leaders") or []
            if _lds:
                _lname = _lds[0].get("name") or ""
            season_week[_t] = {"本周涨跌": round(_wk, 1) if _wk is not None else None,
                               "龙头": _lname}
    except Exception as _e:
        print("[①块] 本周表现计算失败(不影响推送): %s" % str(_e)[:80], file=sys.stderr)

    meta = {"radar_ok": radar_ok, "radar_err": radar_err,
            "market_date": market_date, "model_check": model_check,
            "radar_count": len(start_themes), "radar_themes": sorted(start_themes),
            "radar_asof": radar.get("asof", ""), "radar_leaders": radar_leaders,
            # 2026-12-10 雷达增强：广泛启动(非一日游) + 蓄势预警(提前1天)
            "radar_broad": radar.get("broad_themes", []),
            "radar_fade": radar.get("fade_themes", []),
            "radar_watch": [{"theme": w.get("theme"), "rising": w.get("rising"),
                             "up": w.get("up"), "leader_name": w.get("leader_name")}
                            for w in radar.get("watchlist", [])],
            "season_month": month or datetime.now().month, "season_themes": sorted(season_set),
            # ①题材牛股印证（2026-12-11 AND口径）：每个命中题材带月内牛股+涨幅
            "season_bulls": {t: {"历史牛股": d.get("历史牛股"), "牛股年份": d.get("牛股年份"),
                                 "牛股涨幅": d.get("牛股涨幅"), "每年最大": d.get("每年最大", {}),
                                 "胜率": d.get("胜率")}
                             for t, d in season_detail.items() if t in season_set},
            "season_week": season_week,   # ①历史强势题材的本周涨跌+龙头（题材变动）
            "etf_count": len(etf_set), "etf_themes": sorted(etf_set),
            "total": len(cand), "counts": counts, "rel_counts": rel_counts}
    return blocks, meta


# ============ 【A2】新架构：共振题材 → 成分股四模型现场匹配（2026-12-17）============
def resonance_pipeline(radar=None, radar_ok=False, radar_err="", repo_root=None, month=None):
    """【新三步架构】①共振题材 → ②成分股现场跑四模型detect → ③强弱标识剔除跟风。

    与旧 analyze_three_blocks 的区别：旧的是"四模型选票→看题材命中"，
    新的是"先选共振题材→取成分股→现场跑四模型匹配→标识强弱"。

    共振题材 = ②回踩放量为主（①历史强势/③蓄势预警作标记，不否决）。
    返回 (blocks, meta)，结构与 analyze_three_blocks 一致，供 build_daily_push 复用。
    """
    radar = radar or {}
    if month is None:
        month = datetime.now().month

    # ===== 第一步：共振题材（②回踩放量为主，①历史强势/③蓄势作过滤标记）=====
    # 2026-12-17 用户定稿：回踩放量优先（资金刚启动），①不再硬性交集（否则经常空仓），
    # 改为标记"①历史强势"作加分过滤；③只用蓄势预警作标记。
    season_set, season_detail = season_themes(month)
    etf_set, etf_detail = etf_golden_themes()
    start_themes = set(radar.get("themes", []))
    watch_themes = set(w.get("theme") for w in radar.get("watchlist", []) if w.get("theme"))
    resonance = set(etf_set)                  # 主集合=②回踩放量题材
    radar_mark = {}
    for t in resonance:
        marks = []
        if t in season_set:
            marks.append("①历史强势")
        if t in watch_themes:
            marks.append("③蓄势预警")
        radar_mark[t] = marks
    print("[共振] ②回踩放量%d个(主) | 其中①历史强势%d个、③蓄势%d个 → 共振题材%d个: %s" % (
        len(etf_set), len(set(etf_set) & season_set), len(set(etf_set) & watch_themes),
        len(resonance), sorted(resonance)))

    # ===== 第二步：共振题材成分股 → 现场跑四模型匹配 =====
    members = load_sector_members()
    codes = []
    code_themes = {}
    for t in resonance:
        for c in members.get(t, {}).get("codes", []):
            codes.append(c)
            code_themes.setdefault(c, []).append(t)
    codes = list(dict.fromkeys(codes))
    print("[共振] 成分股去重 %d 只，现场跑四模型匹配…" % len(codes))
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "common"))
        import model_match as _mm
        hits = _mm.match_codes(codes, end=radar.get("asof") or None, repo_root=repo_root)
    except Exception as e:
        print("[共振] 四模型匹配失败: %s" % str(e)[:80], file=sys.stderr)
        hits = {}
    print("[共振] 匹配到样本 %d 只" % len(hits))

    # ===== 第三步：强弱标识（复用现有 stock_theme_relevance）=====
    try:
        _mkt = load_market_bars(repo_root)
    except Exception:
        _mkt = {}
    name_map = {}
    # 名称源优先级：base_universe.rows(全量) → universe(当日) → 台账历史
    for _fname in ["base_universe.json", "universe.json"]:
        try:
            _uni = _load_json(os.path.join(repo_root or REPO_ROOT, "common", "state", _fname), []) or []
            if isinstance(_uni, dict):
                _uni = _uni.get("rows", [])   # base_universe 是 {rows:[...]}
            if isinstance(_uni, list):
                for _x in _uni:
                    name_map.setdefault(str(_x.get("code", "")).lstrip("shz")[-6:], _x.get("name", ""))
        except Exception:
            pass
    # 回退：universe 缺失的票(停牌/新票)，从模型台账历史补名字
    if hits:
        for _m in ["powei", "lotus", "yida"]:
            _d = os.path.join(repo_root or REPO_ROOT, "common", "state", "recommendations", _m)
            if not os.path.isdir(_d):
                continue
            for _f in sorted(os.listdir(_d))[-20:]:
                if not _f.endswith(".json"):
                    continue
                try:
                    for _p in (_load_json(os.path.join(_d, _f), {}) or {}).get("picks", []):
                        _c = str(_p.get("code", "")).lstrip("shz")[-6:]
                        if _c in hits and _c not in name_map and _p.get("name"):
                            name_map[_c] = _p["name"]
                except Exception:
                    pass
    leader_codes = set(radar.get("leader_codes", []))
    radar_leader_theme = {}
    for r in radar.get("primary", []) + radar.get("secondary", []):
        if r.get("leader"):
            radar_leader_theme[r["leader"]] = r.get("theme", "")

    blocks = []
    for code, mhits in hits.items():
        # 该票落在哪些共振题材（取第一个作主题材）
        my_res = code_themes.get(code, [])
        theme = my_res[0] if my_res else ""
        # 命中块（2026-12-17 回踩放量优先）：题材来自②回踩放量 → block2=True；
        # block1=题材同时在①历史强势里；block3=③蓄势预警或龙头
        block2 = bool(my_res)
        block1 = any(t in season_set for t in my_res)
        is_leader = code in leader_codes
        block3 = is_leader or any(t in watch_themes for t in my_res)
        hit_count = sum([block1, block2, block3])
        level = {3: "🔥绝佳", 2: "⭐双确认", 1: "📍单信号"}.get(hit_count, "单信号")
        # 强弱判定：以共振题材为基准
        rel = stock_theme_relevance(code, theme, is_leader=is_leader,
                                    repo_root=repo_root, market=_mkt, members=members)
        model_names = "/".join(mhits.keys())
        blocks.append({
            "code": code, "name": name_map.get(code, ""), "theme": theme,
            "etf_code": "", "model": model_names, "score": 0,
            "block1": block1, "block2": block2, "block3": block3,
            "theme1": theme, "theme2": theme,
            "theme3": theme if (block3 and not is_leader) else radar_leader_theme.get(code, ""),
            "season": season_detail.get(theme, {}) if block1 else {},
            "etf_trend": {}, "is_leader": is_leader,
            "rel": rel, "rel_level": rel.get("level", "数据不足"), "rel_desc": rel.get("desc", ""),
            "first_seen": "", "days_seen": 0, "signal_date": "",
            "hit_count": hit_count, "level": level,
            "model_hits": mhits, "radar_mark": radar_mark.get(theme, []),
        })

    blocks.sort(key=lambda x: (-x["hit_count"], x["code"]))
    counts = {"绝佳": 0, "双确认": 0, "单信号": 0}
    for b in blocks:
        h = b["hit_count"]
        counts["绝佳" if h == 3 else ("双确认" if h == 2 else "单信号")] += 1
    from collections import Counter as _Counter
    rel_counts = dict(_Counter(b["rel_level"] for b in blocks))

    market_date = _latest_market_date(repo_root)
    meta = {
        "radar_ok": radar_ok, "radar_err": radar_err,
        "market_date": market_date, "model_check": {},   # 新架构不走台账，无新鲜度检查
        "radar_count": len(start_themes), "radar_themes": sorted(start_themes),
        "radar_asof": radar.get("asof", ""),
        "radar_leaders": [r.get("leader_name") or r.get("leader", "") for r in
                          radar.get("secondary", []) + radar.get("primary", []) if r.get("leader")],
        "radar_broad": radar.get("broad_themes", []),
        "radar_fade": radar.get("fade_themes", []),
        "radar_watch": [{"theme": w.get("theme"), "rising": w.get("rising"),
                         "up": w.get("up"), "leader_name": w.get("leader_name")}
                        for w in radar.get("watchlist", [])],
        "season_month": month, "season_themes": sorted(season_set),
        "season_bulls": {t: {"历史牛股": d.get("历史牛股"), "每年最大": d.get("每年最大", {}),
                             "胜率": d.get("胜率")}
                         for t, d in season_detail.items() if t in season_set},
        "season_week": {},   # 新架构①块展示由共振题材驱动，见下方覆盖
        "etf_count": len(etf_set), "etf_themes": sorted(etf_set),
        "resonance_themes": sorted(resonance), "radar_mark": radar_mark,
        "match_count": len(hits), "cand_pool": len(codes),
        "total": len(blocks), "counts": counts, "rel_counts": rel_counts,
    }
    # ①块"题材变动"只展示共振题材（新架构）
    sw = {}
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        for t in resonance:
            bars_cache = load_etf_cache()
            bars = (bars_cache.get(t) or {}).get("bars", [])
            wk = (bars[-1]["c"] / bars[-6]["c"] - 1) * 100 if len(bars) >= 6 and bars[-6].get("c", 0) > 0 else None
            sw[t] = {"本周涨跌": round(wk, 1) if wk is not None else None, "龙头": ""}
    except Exception:
        pass
    meta["season_week"] = sw
    return blocks, meta


# ============ 【H】龙头/潜龙直选链路（2026-12-23 用户定稿，替代四模型匹配）============
# 思路：四模型 T+3 确认版样本极少、几乎不共振，故不再用四模型做二次确认。
#   以 ②回踩放量 为主导题材，直接取主选题材成分股中的「龙头/领涨/潜龙」；
#   ①历史强势、③蓄势预警、③雷达潜龙 作加分项（提权+标记，不作准入否决）；
#   不在前置流水线样本池(common/state/universe.json)的票明确标注 ⚠️非前置池。
LEADER_PER_THEME = 2      # 每个主选题材最多取前2只（预计未来收益分降序，不按已涨超额追高）
# 最佳题材数（2026-12-31 用户终稿：回到最佳2题材×每题材≤2只=最多4只）：
#   12-31 曾试 4题材（T+3 +1.140% 与 TOP2 持平、T+1 稀释到 +0.591%），用户权衡后仍取 TOP2
#   （T+1 +1.232%/t2.53 最优，宁缺毋滥优先）。回测：全成分池·龙头分位界定·118交易日。
#   排序标准：按「预计未来收益分」降序（不按已涨超额up追高，见下方 LEADER_SCORE_* 常数）
LEADER_THEMES_TOP = 2
# 「预计未来收益分」（2026-12-26 定稿，全A等权超额+持有3/5日重估，2题材×2只）：
#   4因子标准化加权 = 收盘位置↑ + 提示日上影↓ + 题材资金延续↑ + 提示日题材广度↑；
#   均为提示日D及之前严格因果数据，固定常数来自2025-26线上两道闸后158候选全池 mu/sd（跨天稳定）。
#   对比"按已涨超额up排"：T+3 +2.151%/t2.15 → +2.579%/t2.66、T+5 +1.822%/t1.59 → +2.474%/t2.23，
#   2025牛市T+5 −1.03% → +0.70%，两年同向改善，避免超额已高去高位接盘。
LEADER_SCORE_W = {"close_pos": 1.0, "up_sh": -1.0, "amt_d1_d0": 1.0, "b1_up": 1.0}
LEADER_SCORE_MU = {"close_pos": 63.0893, "up_sh": 1.2987, "amt_d1_d0": 1.0230, "b1_up": 46.6931}
LEADER_SCORE_SD = {"close_pos": 30.7031, "up_sh": 1.0151, "amt_d1_d0": 0.1373, "b1_up": 21.6828}
# 个股提示日量比甜蜜区间闸（2026-12-26 用户定稿：全A等权超额+持有1/3/5日重估）
#   仅保留 1.2 ≤ 提示日量/前一日量 < 2.0 的「温和放量健康接力」票；缩量(<1.2)=无人接力、爆量(≥2.0)=放量出货，一律剔除。
#   证据(全A等权超额，248条题材×最强龙头)：tip_vr<0.8 T+1 −1.83%/t−2.25；0.8~1.2 −0.41%；
#   1.2~2.0 T+1 +3.56%/t4.00、T+3 +2.80%/t2.50、T+5 +3.49%/t2.48（牛不亏、熊大赚，2026 T+3 +3.79%/T+5 +5.25%）；
#   ≥2.0 T+3 −3.98%/t−1.97。此闸替代旧版「>4倍」上沿，同时补上缩量下沿。
LEADER_VOL_RATIO_MIN = 1.2
LEADER_VOL_SPIKE_MAX = 2.0
# 龙头界定动态化（2026-12-31 用户定稿）：不再固定「相对题材超额≥10%」，改为
#   题材内相对超额前 LEADER_REL_PCT 分位 与 绝对超额≥ LEADER_REL_MIN 取严——
#   强题材门槛自动抬高、弱题材自动降低，按市场自适应更新，不追高也不漏真龙头。
#   回测（全成分池 6,664 行/991 题材-日，现行 2题材×2只口径，其余闸全开）：
#   分位&≥3% T+1 +1.232%/t2.53、T+3 +1.152%/t1.85、T+5 +0.619%/t0.76，2025/2026 两年全正；
#   固定≥10% 同口径仅 T+1 −0.526%/T+3 +0.403%/T+5 −0.673%（2025 全负）；
#   题材内前 10%/25%/30% 分位、下限 5% 等变体均弱于 20%&3%，牛熊状态切换阈值（牛10/熊5 等）也不如分位。
LEADER_REL_PCT = 0.20
LEADER_REL_MIN = 3.0
# 题材量能延续闸（2026-12-26 用户定稿：牛题材特征验证）：提示日题材成交量 ≥ 大阳线启动日 × LEADER_THEME_VOL_KEEP
#   即「资金进题材后未大幅流出」；叠加量比闸后 4题材TOP 的 T+3 超额 +2.84%→+3.35%/t2.75、T+5 +3.63%→+4.05%/t2.61，
#   且 2025 牛市同步改善(+0.59%→+0.95%)、样本几乎不减(73→66)。只作用于 big_yang1（启动日=提示日前一日）。
LEADER_THEME_VOL_KEEP = 0.8
# 题材「持续性 + 广度」优先（2026-12-31 用户定稿：量化持续性/广度，若在原指标提示题材中则优先提出）
#   持续性：题材等权成分指数 近5交易日涨幅>0 且 近5日上涨天数≥60%(3/5天) → 非单日脉冲
#   广度  ：提示日题材成分股上涨占比≥50% → 非龙头独撑
#   两项都达标的项目标「⭐持续+广度优先」，在最佳题材排序中优先于其它题词（同档再按最强候选预计未来收益分）。
#   回测(2025-26·R30候选334行): 双达标 T+1 +3.543%/t5.46、T+3 +2.350%/t2.77、T+5 +1.480%/t1.76；
#   未达标 T+1 +0.898%、T+3 −0.621%、T+5 −0.754%。2题材×2只口径优先排序 T+3 +1.514%→+1.673%。
LEADER_THEME_PERSIST_UP5 = 60.0
LEADER_THEME_BREADTH_MIN = 50.0
# 跨天冷却去重（2026-12-24 用户定稿）：最近 N 个交易日内已推送过的票不再重复推荐，
#   不用候补（剔除即空，宁缺毋滥）；避免同一只票连续多天出现在推送里。数据源 industry_trend/state/picks_ledger.json。
LEADER_REPEAT_COOLDOWN = 3


def _prefilter_pool(repo_root=None):
    """前置流水线样本池 code 集合（common/state/universe.json）。"""
    root = repo_root or REPO_ROOT
    uni = _load_json(os.path.join(root, "common", "state", "universe.json"), []) or []
    if isinstance(uni, dict):
        uni = uni.get("rows", [])
    return set(str(x.get("code", "")).zfill(6)[-6:] for x in uni if isinstance(x, dict))


def _repeat_cooldown_codes(asof, repo_root=None, cooldown=None):
    """返回 (最近 cooldown 个交易日内已推送过的 code 集合, 窗口交易日列表)。

    数据源：industry_trend/state/picks_ledger.json（pick_tracker 每日收盘后落盘）。
    只取 asof 及之前日期，且 leader_pipeline 先于 record_picks 执行，故不含当天。
    """
    if cooldown is None:
        cooldown = LEADER_REPEAT_COOLDOWN
    if cooldown <= 0:
        return set(), []
    root = repo_root or REPO_ROOT
    ledger = _load_json(os.path.join(root, "industry_trend", "state", "picks_ledger.json"), {}) or {}
    if not isinstance(ledger, dict):
        return set(), []
    asof_s = _norm_date(asof)
    dates = set()
    try:
        cache = load_etf_cache() or {}
        for info in cache.values():
            for b in (info.get("bars") or [])[-cooldown - 70:]:
                d = _norm_date(b.get("d", ""))
                if d and (not asof_s or d < asof_s):
                    dates.add(d)
    except Exception:
        pass
    dates |= set(_norm_date(k) for k in ledger if not asof_s or _norm_date(k) < asof_s)
    recent = sorted(dates)[-cooldown:]
    recent_set = set(recent)
    codes = set()
    for d, rows in ledger.items():
        if str(d)[:10] in recent_set:
            for r in rows or []:
                c = str(r.get("code", "")).zfill(6)[-6:]
                if c:
                    codes.add(c)
    return codes, recent


# 非前置池的具体排除事项（按风控优先级核对各排除集，返回可读原因）
_NON_POOL_EXCLUDES = [
    ("lixin_exclude.json", "立信审计", "reasons"),
    ("regulatory_exclude.json", "监管立案/处罚", "records"),
    ("governance_exclude.json", "治理风险/司法事项", "records"),
    ("unlock_exclude.json", "大解禁", "records"),
]


def _non_pool_reason(code, repo_root=None, excl_cache=None):
    """返回个股不在前置池的具体事项；在池内或无明确命中返回 ''。"""
    root = repo_root or REPO_ROOT
    cache = excl_cache if excl_cache is not None else {}
    for fn, label, detail_key in _NON_POOL_EXCLUDES:
        if fn not in cache:
            d = _load_json(os.path.join(root, "common", "state", fn), {}) or {}
            cache[fn] = (set(str(x).zfill(6)[-6:] for x in d.get("codes", [])),
                         d.get(detail_key, {}) or {})
        codes, detail = cache[fn]
        if code not in codes:
            continue
        # 尽量带出具体命中依据
        info = detail.get(code, "")
        if isinstance(info, dict):
            info = info.get("title") or info.get("reason") or ""
        elif isinstance(info, str):
            pass
        else:
            info = ""
        if fn == "lixin_exclude.json":
            return "立信审计(年报审计=立信)" if info.startswith("f10:") else ("立信审计(%s)" % str(info).replace("ann:", "")[:40])
        return ("%s：%s" % (label, str(info)[:50])) if info else label
    return "ST/次新/停牌等前置过滤"


def leader_pipeline(radar=None, radar_ok=False, radar_err="", repo_root=None, month=None,
                    asof=None):
    """【龙头/潜龙直选】②回踩放量主导 → 成分股相对题材判龙头/领涨/潜龙 → ①③加分 → 前置池核对。

    与 resonance_pipeline 的区别：完全不调用四模型，直接按题材内相对强弱选龙头/潜龙。
    返回 (blocks, meta)，blocks 每项含 code/name/theme/up/dn/us/ds/bonus/inpool 等，
    供 build_leader_push 复用。
    """
    radar = radar or {}
    if month is None:
        month = datetime.now().month
    asof = asof or radar.get("asof") or _latest_market_date(repo_root)

    # 题材行情缓存新鲜度核对（2026-12-31）：概念缓存若落后最新交易日≥3天（自然日），
    #   ②信号与各闸将基于旧行情——刷新静默失败时（沿用旧缓存继续跑）必须显式告警，
    #   否则连续空仓/题材陈旧都无从排查（12-25、12-29/30 两次实盘教训）。
    cache_stale = None
    try:
        _cc = load_etf_cache() or {}
        _cnt = {}
        for _v in _cc.values():
            _bs = _v.get("bars") or []
            if _bs:
                _d = _norm_date(_bs[-1].get("d", ""))
                if _d:
                    _cnt[_d] = _cnt.get(_d, 0) + 1
        if _cnt:
            _cache_end = max(_cnt, key=lambda k: _cnt[k])
            if _cache_end < asof:
                try:
                    from datetime import datetime as _dt2
                    _lag = (_dt2.strptime(asof, "%Y-%m-%d") - _dt2.strptime(_cache_end, "%Y-%m-%d")).days
                except Exception:
                    _lag = 0
                if _lag >= 1:
                    cache_stale = {"cache_end": _cache_end, "asof": asof, "lag_days": _lag}
    except Exception:
        pass

    # 三块题材集合
    season_set, season_detail = season_themes(month)
    # ②主导信号源（2026-12-23 用户定稿：默认放量大阳线后1日，可开关回退 实体≥6%大阳线后2日 / 回踩放量）
    etf_set, etf_detail = leader_theme_signal(asof=asof)
    # 题材量能延续闸（2026-12-26 定稿）：big_yang1 时提示日题材量 < 启动日 × 0.8（资金大幅流出）→ 剔除该题材
    theme_vol_filtered = []
    if LEADER_SIGNAL == "big_yang1" and LEADER_THEME_VOL_KEEP:
        _keep = set()
        for _t in sorted(etf_set):
            _vr = (etf_detail.get(_t) or {}).get("量能延续")
            if _vr is not None and _vr < LEADER_THEME_VOL_KEEP:
                theme_vol_filtered.append({"theme": _t, "量能延续": _vr,
                                           "实体": (etf_detail.get(_t) or {}).get("实体")})
            else:
                _keep.add(_t)
        etf_set = _keep
    watch_set = set(w.get("theme") for w in radar.get("watchlist", []) if w.get("theme"))
    leader_codes = set(radar.get("leader_codes", []))
    start_themes = set(radar.get("themes", []))

    members = load_sector_members()
    pool = _prefilter_pool(repo_root)
    cd_codes, cd_window = _repeat_cooldown_codes(asof, repo_root)
    _excl_cache = {}
    name_map = {}
    for _fname in ["base_universe.json", "universe.json"]:
        try:
            _uni = _load_json(os.path.join(repo_root or REPO_ROOT, "common", "state", _fname), []) or []
            if isinstance(_uni, dict):
                _uni = _uni.get("rows", [])
            if isinstance(_uni, list):
                for _x in _uni:
                    name_map.setdefault(str(_x.get("code", "")).zfill(6)[-6:], _x.get("name", ""))
        except Exception:
            pass

    try:
        sys.path.insert(0, os.path.join(repo_root or REPO_ROOT, "common"))
        import theme_attr as _TA
        import market_store as _MS
        cm = _MS.MarketStore()
    except Exception as e:
        print("[leader] 依赖加载失败: %s" % str(e)[:80], file=sys.stderr)
        return [], {"error": str(e)[:80], "asof": asof, "etf_themes": sorted(etf_set)}

    # 投后复盘：失败票黑名单 + 深跌风险过滤阈值（2026-12-25 用户定稿，见 pick_review.py）
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import pick_review as _PR
        failed_codes = _PR.failed_codes(repo_root)
    except Exception:
        _PR, failed_codes = None, set()

    per_theme = {}
    theme_score = {}
    theme_member_n = {}
    theme_sust = {}
    vol_filtered = []
    cd_filtered = []
    risk_filtered = []
    for theme in sorted(etf_set):
        codes = members.get(theme, {}).get("codes", [])
        theme_member_n[theme] = len(codes)
        # 题材等权基准(收盘)
        series = {}
        vol_ratio = {}
        tip_feat = {}
        _tip_up = 0
        _tip_tot = 0
        for c in codes:
            try:
                bars = cm.load_bars(c, end=asof, count=30)
            except Exception:
                bars = None
            if bars:
                series[c] = {str(b["date"])[:10]: float(b["close"]) for b in bars}
                # 个股提示日 vs 前一日成交量比 + 提示日形态（严格只取 asof 及之前）
                try:
                    _end_s = str(asof or "")[:10]
                    bb = [b for b in bars if not _end_s or str(b.get("date", ""))[:10] <= _end_s]
                    if len(bb) >= 2:
                        v1 = float(bb[-1].get("volume") or 0)
                        v0 = float(bb[-2].get("volume") or 0)
                        if v1 > 0 and v0 > 0:
                            vol_ratio[c] = v1 / v0
                        t, p = bb[-1], bb[-2]
                        tip_chg = (float(t["close"]) / float(p["close"]) - 1) * 100 if float(p["close"]) > 0 else 0
                        up_sh = (float(t.get("high", t["close"])) - max(float(t["open"]), float(t["close"]))) / float(t["close"]) * 100 if float(t["close"]) > 0 else 0
                        close_pos = (float(t["close"]) - float(t.get("low", t["close"]))) / (float(t.get("high", t["close"])) - float(t.get("low", t["close"]))) * 100 if float(t.get("high", t["close"])) > float(t.get("low", t["close"])) else 50.0
                        streak = 0
                        for k in range(len(bb) - 1, max(-1, len(bb) - 6), -1):
                            if k > 0 and float(bb[k - 1]["close"]) > 0 and (float(bb[k]["close"]) / float(bb[k - 1]["close"]) - 1) * 100 >= 5:
                                streak += 1
                            else:
                                break
                        tip_feat[c] = {"tip_chg": round(tip_chg, 1), "up_shadow": round(up_sh, 1),
                                       "close_pos": round(close_pos, 1), "up_streak": streak}
                        _tip_tot += 1
                        if tip_chg > 0:
                            _tip_up += 1
                except Exception:
                    pass
        # 题材提示日广度 b1_up = 成分股提示日上涨占比（%），预计未来收益分因子之一
        b1_up = 100.0 * _tip_up / _tip_tot if _tip_tot else 50.0
        if not series:
            continue
        common = set.intersection(*[set(s) for s in series.values()])
        eq = {}
        for d in common:
            vals = [s[d] for s in series.values() if d in s and s[d] > 0]
            if vals:
                eq[d] = float(np.mean(vals))
        if len(eq) < _TA.MIN_DAYS:
            continue
        # 题材「持续性 + 广度」量化（2026-12-31 用户定稿，严格因果：只用 <= 提示日数据）
        #   持续性 = 题材等权成分指数近5日涨幅 r5 与近5日上涨天数占比 up5；
        #   广度   = 提示日成分股上涨占比 b1_up（上方已算）。
        #   双达标 → 「⭐持续+广度优先」，在最佳题材排序中优先提出。
        _ed = sorted(eq)
        _r5 = None
        _up5 = None
        if len(_ed) >= 6:
            _c0, _c1 = eq.get(_ed[-6]), eq.get(_ed[-1])
            if _c0 and _c0 > 0:
                _r5 = (_c1 / _c0 - 1) * 100
            _uc = _ut = 0
            for _j in range(len(_ed) - 5, len(_ed)):
                _a, _b = eq.get(_ed[_j]), eq.get(_ed[_j - 1])
                if _a is not None and _b and _b > 0:
                    _ut += 1
                    if _a > _b:
                        _uc += 1
            if _ut:
                _up5 = 100.0 * _uc / _ut
        _persist_ok = bool(_r5 is not None and _r5 > 0 and _up5 is not None
                           and _up5 >= LEADER_THEME_PERSIST_UP5)
        _breadth_ok = bool(b1_up >= LEADER_THEME_BREADTH_MIN)
        theme_sust[theme] = {
            "r5": round(_r5, 2) if _r5 is not None else None,
            "updays5": round(_up5, 1) if _up5 is not None else None,
            "b1_up": round(b1_up, 1),
            "persist_ok": _persist_ok, "breadth_ok": _breadth_ok,
            "dual": bool(_persist_ok and _breadth_ok),
        }
        # 先按「预计未来收益分」排序，只认最强的 LEADER_PER_THEME 只（不用候补补位：
        #   名义入选者若被冷却/风控/量能剔除，该题材即空着，不让下一名顶上）
        # 预计未来收益分 = 收盘位置↑ + 上影↓ + 题材资金延续↑ + 题材广度↑（固定常数标准化，不按已涨超额追高）
        _cont = (etf_detail.get(theme) or {}).get("量能延续")
        def _exp_score(c, seg):
            ft = tip_feat.get(c, {})
            vals = {
                "close_pos": ft.get("close_pos"),
                "up_sh": ft.get("up_shadow"),
                "amt_d1_d0": _cont,
                "b1_up": b1_up,
            }
            s = 0.0
            for k, w in LEADER_SCORE_W.items():
                v = vals.get(k)
                if v is not None:
                    s += w * (float(v) - LEADER_SCORE_MU[k]) / LEADER_SCORE_SD[k]
            return s
        raw = []
        for c, da in series.items():
            seg = _TA._seg(da, eq)
            if not seg:
                continue
            lab = _TA.plain_label(seg["up"], seg["dn"]).split("·")
            us = lab[0] if lab else ""
            ds = lab[1] if len(lab) > 1 else ""
            is_q = c in leader_codes
            # 退潮跌多剔除（现行）
            if ds == "退潮跌多":
                continue
            raw.append((-_exp_score(c, seg), c, seg, us, ds, is_q))
        # 龙头界定动态化（2026-12-31 用户定稿）：固定「相对题材超额≥10%」改为
        #   题材内前 LEADER_REL_PCT 分位 且 绝对超额≥LEADER_REL_MIN 取严——
        #   强题材门槛自动抬高、弱题材自动降低；us 标签(龙头/领涨/跟涨)仅作展示。
        _ups = sorted((x[2]["up"] for x in raw), reverse=True)
        if _ups:
            _k = max(1, int(np.ceil(len(_ups) * LEADER_REL_PCT)))
            _cut = max(_ups[_k - 1], LEADER_REL_MIN)
            raw = [x for x in raw if x[2]["up"] >= _cut]
        raw.sort(key=lambda x: x[0])
        # 题材排序分 = 该题材最强候选的预计未来收益分（过滤前定死，避免风控剔除改变题材名次）
        theme_score[theme] = -raw[0][0] if raw else -999
        cand = []
        for _, c, seg, us, ds, is_q in raw[:LEADER_PER_THEME]:
            # 提示日量比甜蜜区间闸：仅留 1.2 ≤ vr < 2.0（温和放量健康接力）；
            #   缩量(<1.2)无人接力、爆量(≥2.0)疑似放量出货/高位接盘，一律剔除（不用候补）
            vr = vol_ratio.get(c)
            if vr is None or not (LEADER_VOL_RATIO_MIN <= vr < LEADER_VOL_SPIKE_MAX):
                vol_filtered.append({
                    "code": c, "name": name_map.get(c, ""), "theme": theme,
                    "vol_ratio": round(vr, 2) if vr is not None else None, "up": round(seg["up"], 1),
                    "us": us,
                    "reason": "缩量(<%.1f)" % LEADER_VOL_RATIO_MIN if (vr is not None and vr < LEADER_VOL_RATIO_MIN)
                              else "爆量(≥%.1f)" % LEADER_VOL_SPIKE_MAX if vr is not None else "量比缺失",
                })
                continue
            # 跨天冷却去重：最近 N 个交易日已推过的票不再重复推荐（不用候补，剔除即空）
            if cd_codes and c in cd_codes:
                cd_filtered.append({
                    "code": c, "name": name_map.get(c, ""), "theme": theme,
                    "up": round(seg["up"], 1), "us": us,
                })
                continue
            # 失败票黑名单：5日内累计跌>10%判失败的票永久不再推
            if failed_codes and c in failed_codes:
                risk_filtered.append({
                    "code": c, "name": name_map.get(c, ""), "theme": theme,
                    "reason": "失败票黑名单", "up": round(seg["up"], 1),
                })
                continue
            # 深跌风险过滤（投后复盘修正）：提示日涨幅≥10% / 上影≥3% / 连涨≥5%超2天
            feat = tip_feat.get(c, {})
            _diag = _PR.diagnose_tip_day(feat) if _PR else []
            if _diag:
                risk_filtered.append({
                    "code": c, "name": name_map.get(c, ""), "theme": theme,
                    "reason": "；".join(_diag), "up": round(seg["up"], 1),
                })
                continue
            bonus = []
            if theme in season_set:
                bonus.append("①历史强势")
            # ③蓄势预警已移除（2026-12-26 审计：与 big_yang1 时间结构互斥的死代码——
            #   提示日前一日=大阳线启动日，成分股上涨占比中位~100%普涨，「较前日抬升≥15pct」
            #   数学上不可能满足，244题材-日重建0命中、台账25只实盘0触发；其设计场景
            #   「启动前1天预警」只适配旧回踩放量信号）
            if theme in start_themes:
                bonus.append("③雷达启动")
            if is_q:
                bonus.append("③雷达潜龙")
            cand.append({
                "code": c, "name": name_map.get(c, ""), "theme": theme,
                "up": round(seg["up"], 1), "dn": round(seg["dn"], 1),
                "exp_score": round(_exp_score(c, seg), 3),
                "us": us, "ds": ds, "qilong": is_q,
                "inpool": c in pool, "bonus": bonus,
                "pool_reason": "" if c in pool else _non_pool_reason(c, repo_root, _excl_cache),
                "hit_count": 1 + len(bonus),   # ②主导计1块 + 加分块数
                "vol_ratio": round(vr, 2) if vr is not None else None,
                "rel_level": ("强相关·龙头" if seg["up"] >= 10 else
                              ("强相关·领涨" if seg["up"] >= 5 else "强相关")),
                "rel_desc": "相对%s超额%+.1f%%/%s(题材内前%.0f%%分位)" % (theme, seg["up"], ds, LEADER_REL_PCT * 100),
                "theme_sust": theme_sust.get(theme),
            })
        per_theme[theme] = cand

    # 最佳题材精选：按「题材内最强候选预计未来收益分」降序取 TOP LEADER_THEMES_TOP 个题材，
    #   其余题材及对应过滤明细一并丢弃（最多 LEADER_THEMES_TOP 题材 × 每题材≤LEADER_PER_THEME只）
    if LEADER_THEMES_TOP and len(per_theme) > LEADER_THEMES_TOP:
        _rank = sorted(per_theme.keys(),
                       key=lambda t: (1 if (theme_sust.get(t) or {}).get("dual") else 0,
                                      theme_score.get(t, -999),
                                      etf_detail.get(t, {}).get("实体", 0)),
                       reverse=True)
        _keep = set(_rank[:LEADER_THEMES_TOP])
        per_theme = {t: c for t, c in per_theme.items() if t in _keep}
        etf_set = set(_keep)
        etf_detail = {t: d for t, d in etf_detail.items() if t in _keep}
        vol_filtered = [x for x in vol_filtered if x["theme"] in _keep]
        cd_filtered = [x for x in cd_filtered if x["theme"] in _keep]
        risk_filtered = [x for x in risk_filtered if x["theme"] in _keep]

    # 跨题材去重：同票只留超额最高者
    best = {}
    for theme, cand in per_theme.items():
        for x in cand:
            c = x["code"]
            if c not in best or x["up"] > best[c]["up"]:
                best[c] = x
    # 排序：预计未来收益分降序为主（不追高）→ 加分项多 → 超额降序
    blocks = sorted(best.values(), key=lambda x: (
        -x.get("exp_score", 0), -len(x["bonus"]), -x["up"]))

    # ===== 题材观察榜（2027-01-01 用户定稿）：⭐大阳线 + 📈渐进启动，每题材前二龙头
    #       （标识 + 前置层校验），纯题材视角展示，与【⭐龙头】推荐段（过全部闸）并行 =====
    try:
        theme_board = _theme_board(asof, etf_set, etf_detail, cm, members, pool,
                                   _excl_cache, name_map, _PR, leader_codes, repo_root)
    except Exception as e:
        print("[leader] 题材榜构建失败: %s" % str(e)[:80], file=sys.stderr)
        theme_board = []

    meta = {
        "asof": asof, "market_date": asof,
        "season_month": month, "season_themes": sorted(season_set),
        "season_bulls": {t: {"历史牛股": d.get("历史牛股"), "每年最大": d.get("每年最大", {}),
                             "胜率": d.get("胜率")}
                         for t, d in season_detail.items() if t in season_set},
        "etf_themes": sorted(etf_set), "etf_count": len(etf_set), "etf_detail": etf_detail,
        "theme_member_n": theme_member_n,
        "radar_ok": radar_ok, "radar_err": radar_err,
        "radar_asof": radar.get("asof", ""),
        "radar_themes": sorted(start_themes), "radar_count": len(start_themes),
        "radar_leaders": [r.get("leader_name") or r.get("leader", "") for r in
                          radar.get("secondary", []) + radar.get("primary", []) if r.get("leader")],
        "radar_watch": [{"theme": w.get("theme"), "rising": w.get("rising")}
                        for w in radar.get("watchlist", [])],
        "radar_broad": radar.get("broad_themes", []), "radar_fade": radar.get("fade_themes", []),
        "resonance_themes": sorted(etf_set), "radar_mark": {},
        "pool_size": len(pool), "match_count": len(blocks), "total": len(blocks),
        "vol_filtered": vol_filtered, "vol_spike_max": LEADER_VOL_SPIKE_MAX,
        "vol_ratio_min": LEADER_VOL_RATIO_MIN,
        "theme_vol_filtered": theme_vol_filtered, "theme_vol_keep": LEADER_THEME_VOL_KEEP,
        "theme_sust": {t: theme_sust.get(t) for t in sorted(etf_set)},
        "theme_persist_up5": LEADER_THEME_PERSIST_UP5,
        "theme_breadth_min": LEADER_THEME_BREADTH_MIN,
        "cache_stale": cache_stale,
        "theme_board": theme_board,
        "cooldown_filtered": cd_filtered, "cooldown_days": LEADER_REPEAT_COOLDOWN,
        "cooldown_window": cd_window,
        "risk_filtered": risk_filtered, "failed_codes": sorted(failed_codes),
        "pushed_blocks": blocks,
        "counts": {"绝佳": sum(1 for b in blocks if len(b["bonus"]) >= 2),
                   "双确认": sum(1 for b in blocks if len(b["bonus"]) == 1),
                   "单信号": sum(1 for b in blocks if len(b["bonus"]) == 0)},
    }
    # ①块题材变动展示
    sw = {}
    try:
        bars_cache = load_etf_cache()
        for t in etf_set:
            bars = (bars_cache.get(t) or {}).get("bars", [])
            wk = (bars[-1]["c"] / bars[-6]["c"] - 1) * 100 if len(bars) >= 6 and bars[-6].get("c", 0) > 0 else None
            sw[t] = {"本周涨跌": round(wk, 1) if wk is not None else None}
    except Exception:
        pass
    meta["season_week"] = sw
    return blocks, meta


def _progressive_themes(asof, max_n=6):
    """📈渐进启动题材（2027-01-01 用户定稿）：题材近5日涨3~10% 且 近5日上涨≥3/5天
    且 近20日涨幅<15%（不追高） 且 当日非放量大阳线（大阳线题材另列⭐）。"""
    try:
        cache = load_etf_cache() or {}
    except Exception:
        return []
    out = []
    for t, info in cache.items():
        bars = info.get("bars") or []
        if len(bars) < 25:
            continue
        ds = [_norm_date(b.get("d", "")) for b in bars]
        i = None
        for k in range(len(ds) - 1, max(-1, len(ds) - 10), -1):
            if ds[k] <= asof:
                i = k
                break
        if i is None or i < 20:
            continue
        c_i = float(bars[i].get("c") or 0); o_i = float(bars[i].get("o") or 0)
        v_i = float(bars[i].get("v") or 0)
        if c_i <= 0 or o_i <= 0 or v_i <= 0:
            continue
        body = (c_i - o_i) / o_i * 100
        v3 = [float(bars[i - k].get("v") or 0) for k in (1, 2, 3)]
        v3 = [x for x in v3 if x > 0]
        if not v3:
            continue
        if body >= 4 and v_i / (sum(v3) / len(v3)) >= BIGYANG_VOL_MULT:
            continue          # 大阳线题材已由②信号覆盖
        c5 = float(bars[i - 5].get("c") or 0)
        c20 = float(bars[i - 20].get("c") or 0)
        if c5 <= 0 or c20 <= 0:
            continue
        r5 = (c_i / c5 - 1) * 100
        r20 = (c_i / c20 - 1) * 100
        up5 = sum(1 for j in range(i - 4, i + 1)
                  if float(bars[j].get("c") or 0) > float(bars[j - 1].get("c") or 0))
        if r5 < 3 or r5 > 10 or r20 >= 15 or up5 < 3:
            continue
        out.append({"theme": t, "r5": round(r5, 2), "updays5": up5 * 20.0, "data_day": ds[i]})
    out.sort(key=lambda x: -x["r5"])
    return out[:max_n]


def _theme_board(asof, etf_set, etf_detail, cm, members, pool, excl_cache,
                 name_map, _PR, leader_codes, repo_root,
                 max_board=10, prog_n=6):
    """题材观察榜：每题材前二龙头（标识 + 前置层校验），纯展示不动推荐逻辑。"""
    import theme_attr as _TA
    board = []
    seen = set()
    for t in sorted(etf_set):
        d = etf_detail.get(t) or {}
        board.append({"theme": t, "tag": "⭐大阳线", "detail": d})
        seen.add(t)
    for it in _progressive_themes(asof, prog_n):
        if it["theme"] in seen or len(board) >= max_board:
            continue
        board.append({"theme": it["theme"], "tag": "📈渐进",
                      "r5": it["r5"], "updays5": it["updays5"], "data_day": it["data_day"]})
        seen.add(it["theme"])
    for it in board[:max_board]:
        t = it["theme"]
        cs = (members.get(t) or {}).get("codes", [])
        series = {}; vrs = {}; feats = {}
        for c in cs:
            try:
                bars = cm.load_bars(c, end=asof, count=30)
            except Exception:
                bars = None
            if not bars or len(bars) < 2:
                continue
            series[c] = {str(b["date"])[:10]: float(b["close"]) for b in bars}
            bb = bars[-2:]
            v1 = float(bb[1].get("volume") or 0); v0 = float(bb[0].get("volume") or 0)
            if v1 > 0 and v0 > 0:
                vrs[c] = v1 / v0
            tt, pv = bb[1], bb[0]
            try:
                tip = (float(tt["close"]) / float(pv["close"]) - 1) * 100 if float(pv["close"]) > 0 else 0
                sh = (float(tt.get("high", tt["close"])) - max(float(tt["open"]), float(tt["close"]))) / float(tt["close"]) * 100
                cp = (float(tt["close"]) - float(tt.get("low", tt["close"]))) / (float(tt.get("high", tt["close"])) - float(tt.get("low", tt["close"]))) * 100 if float(tt.get("high", tt["close"])) > float(tt.get("low", tt["close"])) else 50.0
                feats[c] = {"tip_chg": round(tip, 1), "up_shadow": round(sh, 1),
                            "close_pos": round(cp, 1), "up_streak": 0}
            except Exception:
                pass
        if not series:
            it["leaders"] = []
            continue
        common = set.intersection(*[set(x) for x in series.values()])
        eq = {}
        for d0 in common:
            vals = [s[d0] for s in series.values() if s.get(d0, 0) > 0]
            if vals:
                eq[d0] = float(np.mean(vals))
        cands = []
        for c, da in series.items():
            seg = _TA._seg(da, eq)
            if not seg:
                continue
            lab = _TA.plain_label(seg["up"], seg["dn"]).split("·")
            us = lab[0] if lab else ""
            ds2 = lab[1] if len(lab) > 1 else ""
            if ds2 == "退潮跌多":
                continue
            cands.append((c, seg["up"], seg["dn"], us, ds2))
        ups = sorted([x[1] for x in cands], reverse=True)
        if ups:
            _k = max(1, min(int(np.ceil(len(ups) * LEADER_REL_PCT)), len(ups)))
            _cut = max(ups[_k - 1], LEADER_REL_MIN)
            cands = [x for x in cands if x[1] >= _cut]
        cands.sort(key=lambda x: -x[1])
        leaders = []
        for c, up, dn, us, ds2 in cands[:2]:
            vr = vrs.get(c)
            if vr is None:
                vtag = "量比?"
            elif LEADER_VOL_RATIO_MIN <= vr < LEADER_VOL_SPIKE_MAX:
                vtag = "量比%.1f✓" % vr
            elif vr < LEADER_VOL_RATIO_MIN:
                vtag = "量比%.1f⚠️缩量" % vr
            else:
                vtag = "量比%.1f⚠️爆量" % vr
            diag = _PR.diagnose_tip_day(feats.get(c, {})) if _PR else []
            inpool = c in pool
            leaders.append({
                "code": c, "name": name_map.get(c, ""),
                "us": us, "up": round(up, 1), "ds": ds2, "vtag": vtag,
                "risk": "；".join(diag),
                "qilong": c in leader_codes,
                "inpool": inpool,
                "pool_reason": "" if inpool else _non_pool_reason(c, repo_root, excl_cache),
            })
        it["leaders"] = leaders
    return board[:max_board]


def build_leader_push(blocks, meta):
    """【龙头/潜龙直选】推送文本：②主导选题材 → 龙头/潜龙(含加分项+前置池核对)。"""
    meta = meta or {}
    lines = ["📊【行业趋势 · 龙头/潜龙直选播报】"]
    lines.append("")
    _sig_name = _sig_label()
    lines.append("🎯【研判逻辑】②%s → 按预计未来收益分(收盘强/上影短/资金延续/广度，不追高)精选最佳%d题材、每题材≤%d只 → 龙头动态界定(题材内前%.0f%%分位&超额≥%.0f%%，市场自适应)；①历史强势·③雷达潜龙作加分标记(不豁免门槛；③蓄势预警已移除——与放量大阳线信号时间互斥永不触发)" % (
        _sig_name, LEADER_THEMES_TOP, LEADER_PER_THEME, LEADER_REL_PCT * 100, LEADER_REL_MIN))
    etf_th = meta.get("etf_themes", [])
    # 数据新鲜度告警（2026-12-31）：题材缓存落后最新交易日≥3天时显式标出
    _stale = meta.get("cache_stale")
    if _stale:
        lines.append("⚠️【数据新鲜度】题材指数缓存截至 %s，最新交易日 %s（落后%d天）——②信号与各闸可能基于旧行情，今日结论降权参考" % (
            _stale.get("cache_end"), _stale.get("asof"), _stale.get("lag_days", 0)))
    # 题材「持续性 + 广度」优先（2026-12-31 用户定稿）：原指标(②主导)提示的题材里，
    #   双达标（5日涨且≥3/5天上涨 + 提示日上涨占比≥50%）排在前面优先提出。
    _ts = meta.get("theme_sust") or {}
    _etf_disp = sorted(etf_th, key=lambda _t: (0 if (_ts.get(_t) or {}).get("dual") else 1))
    lines.append("   · ②最佳题材 %d 个（最多%d只）：%s" % (
        len(etf_th), LEADER_THEMES_TOP * LEADER_PER_THEME, "、".join(_etf_disp) if _etf_disp else "无"))
    if _etf_disp and _ts:
        _sparts = []
        for _t in _etf_disp[:LEADER_THEMES_TOP]:
            _s = _ts.get(_t) or {}
            if not _s:
                continue
            _seg = []
            if _s.get("r5") is not None:
                _seg.append("5日%+.1f%%" % _s["r5"])
            if _s.get("updays5") is not None:
                _seg.append("%d/5天涨" % int(round(_s["updays5"] / 20.0)))
            if _s.get("b1_up") is not None:
                _seg.append("占比%.0f%%" % _s["b1_up"])
            _tag = ("⭐持续+广度优先" if _s.get("dual")
                    else ("⚠️" + ("持续性不足" if not _s.get("persist_ok") else "广度不足")))
            _sparts.append("%s(%s·%s)" % (_t, "·".join(_seg), _tag))
        if _sparts:
            lines.append("   · 持续/广度量化（5日涨+≥3/5天涨·提示日上涨占比≥%.0f%%）：%s" % (
                meta.get("theme_breadth_min", 50), "；".join(_sparts)))
    # 题材叙事段（2026-12-31 用户提出）：每个主导选题材挂「阶段/持续性/起因/证伪」
    # 区分"广泛性非一日游"题材 vs 龙头独撑，避免把高潮分化当启动期追高。
    if etf_th:
        try:
            sys.path.insert(0, os.path.join(REPO_ROOT, "common"))
            import theme_narrative as _tn
            for _t in etf_th[:LEADER_THEMES_TOP]:
                _pl = _tn.push_line(_t)
                if _pl:
                    lines.append("     · 叙事：%s" % _pl)
        except Exception as _e:
            lines.append("     · (题材叙事加载失败: %s)" % str(_e)[:60])
    # 大阳线明细（新条件：展示实体与日期）
    _bd = meta.get("etf_detail") or {}
    _by = [t for t in etf_th if isinstance(_bd.get(t), dict) and "实体" in _bd[t]]
    if _by:
        _parts = []
        for t in _by[:8]:
            _it = _bd[t]
            _v = ("·量比%.1f倍" % _it["量比"]) if _it.get("量比") else ""
            _parts.append("%s(实体%+.1f%%%s@%s)" % (t, _it["实体"], _v, _it["大阳线日"][5:]))
        lines.append("   · ②大阳线明细：" + "；".join(_parts[:LEADER_THEMES_TOP]))
    # 题材观察榜（2027-01-01 用户定稿）：⭐大阳线+📈渐进题材 × 每题材前二龙头（标识+前置层）
    _tb = meta.get("theme_board") or []
    if _tb:
        lines.append("📋【题材榜】⭐大阳线启动/📈渐进启动 · 每题材前二龙头(标识+前置层校验)：")
        for _it in _tb:
            _head = "   · %s %s" % (_it.get("tag", ""), _it["theme"])
            if _it.get("detail"):
                _d = _it["detail"]
                _head += " 大阳线日%s·实体%+.1f%%%s" % (
                    str(_d.get("大阳线日", ""))[5:], _d.get("实体", 0),
                    ("·量能延续%.2f" % _d["量能延续"]) if _d.get("量能延续") else "")
            elif _it.get("r5") is not None:
                _head += " 5日%+.1f%%·%d/5天涨" % (_it["r5"], int(round((_it.get("updays5") or 0) / 20.0)))
            lines.append(_head)
            if not _it.get("leaders"):
                lines.append("     (题材内暂无达标龙头)")
                continue
            for _i2, _L in enumerate(_it["leaders"], 1):
                _seg2 = "%s·超额%+.1f%%·%s" % (_L["us"], _L["up"], _L["ds"])
                _pool2 = "前置池✓" if _L.get("inpool") else "⚠️非前置池(%s)" % (_L.get("pool_reason") or "待查")
                _ext = []
                if _L.get("qilong"):
                    _ext.append("③雷达潜龙")
                if _L.get("risk"):
                    _ext.append("⚠️%s" % _L["risk"])
                lines.append("     %d. %s(%s) ｜ %s·%s ｜ %s%s" % (
                    _i2, _L["name"] or _L["code"], _L["code"], _seg2, _L["vtag"],
                    _pool2, (" ｜ " + "+".join(_ext)) if _ext else ""))
        lines.append("")
    season_th = meta.get("season_themes", [])
    if season_th:
        lines.append("   · ①历史强势(加分)：%s" % "、".join(season_th[:8]))
    if meta.get("radar_ok"):
        _rt = meta.get("radar_themes", []) or []
        # 2026-12-31 用户定稿「放行」：③题材雷达命中题材全量展示（不再截断前6个，
        #   否则像 12-30 网络安全排在12个的第9位，正文完全不显示、用户看不到）。
        _rt_hit = [t for t in _rt if t in set(etf_th)]
        lines.append("   · ③题材雷达：扫描%s，启动题材 %d 个%s%s" % (
            meta.get("radar_asof", ""), meta.get("radar_count", 0),
            ("：" + "、".join(_rt)) if _rt else "",
            ("（其中与②重合：%s）" % "、".join(_rt_hit)) if _rt_hit else ""))
    lines.append("")

    _tvf = meta.get("theme_vol_filtered") or []
    if _tvf:
        lines.append("🧹【题材量能延续闸】剔除提示日题材量<启动日%.1f倍(资金大幅流出)题材 %d 个：%s" % (
            meta.get("theme_vol_keep", 0.8) or 0.8, len(_tvf),
            "、".join("%s(延续%.2f)" % (x.get("theme", ""), x.get("量能延续", 0)) for x in _tvf[:10])))
        lines.append("")
    _vf = meta.get("vol_filtered") or []
    if _vf:
        lines.append("🧹【量比闸】仅留提示日量/前日 ∈ [%.1f,%.1f) 的温和放量票，剔除 %d 只（缩量无人接力/爆量疑似出货）：%s" % (
            meta.get("vol_ratio_min", 1.2) or 1.2, meta.get("vol_spike_max", 2.0) or 2.0, len(_vf),
            "、".join("%s(%s·%.1f倍·%s)" % (x.get("name") or x["code"], x.get("theme", ""),
                                           x.get("vol_ratio") or 0, x.get("reason", "")) for x in _vf[:10])))
        lines.append("")
    _cf = meta.get("cooldown_filtered") or []
    if _cf:
        lines.append("🔁【冷却去重】近%d个交易日已推、本次不重复 %d 只（不候补，剔除即空）：%s" % (
            meta.get("cooldown_days", 3) or 3, len(_cf),
            "、".join("%s(%s)" % (x.get("name") or x["code"], x.get("theme", ""))
                     for x in _cf[:10])))
        lines.append("")
    _rf = meta.get("risk_filtered") or []
    if _rf:
        lines.append("🛡️【深跌风险过滤】剔除 %d 只（失败票黑名单/提示日追高·上影·连涨透支）：%s" % (
            len(_rf),
            "、".join("%s(%s·%s)" % (x.get("name") or x["code"], x.get("theme", ""), x.get("reason", ""))
                     for x in _rf[:8])))
        lines.append("")

    if blocks:
        n_in = sum(1 for b in blocks if b.get("inpool"))
        n_out = len(blocks) - n_in
        lines.append("⭐【龙头】%d只（预计未来收益分降序·不追高；前置池 %d 只 / ⚠️非前置池 %d 只）：" % (
            len(blocks), n_in, n_out))
        for b in blocks:
            tag = "%s·%s·%s·%s" % (
                b["theme"], b["us"],
                "超额%+.1f%%" % b["up"], b["ds"])
            bonus = " ｜ 加分:" + "+".join(b["bonus"]) if b["bonus"] else ""
            _sustag = " ｜ 题材⭐持续+广度" if (b.get("theme_sust") or {}).get("dual") else ""
            poolflag = " ｜ 前置池✓" if b.get("inpool") else (
                " ｜ ⚠️非前置池(%s)" % b.get("pool_reason", "原因待查"))
            lines.append("  • %s(%s) ｜ %s%s%s%s" % (
                b["name"] or b["code"], b["code"], tag, bonus, _sustag, poolflag))
    else:
        lines.append("今日②主导题材成分股中无 ✅龙头 标的，暂不推荐。")

    lines.append("")
    _cal = ("最佳2题材×每题材2只(最多4只)·龙头分位界定·全A等权超额回测T+1 +1.232%%/t2.53、T+3 +1.152%%/t1.85、T+5 +0.619%%(2025/2026两年全正)"
            if LEADER_SIGNAL == "big_yang1"
            else "准确率56.4%/净期望+1.33%/t6.47/正期望月64%")
    lines.append("（新口径2026-12-26：不再用四模型二次确认——T+3确认版样本极少几乎不共振；②主导题材=%s(%s；2026全题材回测选龙头次日开盘买；**个股提示日量比闸[1.2,2.0)**：全A等权超额重估下温和放量健康接力独强，缩量无人接力与爆量出货均剔；**题材量能延续闸≥0.8**：提示日题材量≥启动日0.8倍(资金进题材后未大幅流出)；**预计未来收益分排序(不追高)**：收盘位置↑+提示日上影↓+题材资金延续↑+题材广度↑，替代旧「按已涨超额up排」避免高位接盘；近%d交易日已推票冷却去重(不用候补·剔除即空)；按预计未来收益分选最佳%d题材、每题材≤%d只；投后复盘闭环：连续2日合计跌≥8%%回顾提示日合理性并修正模型，5日内累计跌>10%%判失败永久拉黑、超5日不再推，当前深跌风险过滤=提示日涨幅<10%%·上影<3%%·连涨≤2天(失败率32.4%%→20.6%%))，**龙头界定动态化(2026-12-31定稿)：题材内相对超额前20%%分位且绝对≥3%%取严(强题材门槛自动抬高/弱题材自动降低，按市场自适应更新；全成分池6,664行回测2×2口径T+1 +1.232%%/t2.53·T+3 +1.152%%·T+5 +0.619%%两年全正，固定≥10%%同口径仅+0.403%%且2025全负)**，退潮跌多剔除；**雷达潜龙降级为加分标记(2026-12-26审计：近2日涨停组T+3 −0.45%%/T+5 −1.09%%全期为负，不再豁免准入/退潮门槛)**；①历史强势·③雷达潜龙作加分项提权(③蓄势预警已移除：与放量大阳线时间互斥·244题材日重建0命中·实盘0触发)；不在前置流水线样本池的票标⚠️非前置池；非投资建议）" % (_sig_label(), _cal, LEADER_REPEAT_COOLDOWN, LEADER_THEMES_TOP, LEADER_PER_THEME))
    return "\n".join(lines)


# ============ 【B】三模型选股按强行业过滤 ============
def _latest_ledger(model, repo_root=None, lookback=None):
    """读取某模型选股台账，返回 {code:{name,score,date,fresh,raw}}。
    窗口按模型差异化：怡达/莲花3天、破位5天；并剔除模型已标记终止的票。
    - 怡达：exit_reason非空(破位/缩量/移动止盈) 或 held_days>=hold_days(持仓到期) → 剔除
    - 破位：age > 窗口 → 剔除；莲花：tip_date 早于窗口 → 剔除
    fresh=True 表示信号在窗口最新一天(当日新入池/新信号)。
    """
    if lookback is None:
        lookback = MODEL_LOOKBACK.get(model, 3)
    if repo_root is None:
        repo_root = os.path.abspath(os.path.join(HERE, ".."))
    d = os.path.join(repo_root, "common", "state", "recommendations", model)
    if not os.path.isdir(d):
        return {}
    files = sorted([f for f in os.listdir(d) if f.endswith(".json")])
    cutoff = (datetime.now() - pd.Timedelta(days=lookback)).strftime("%Y-%m-%d")
    files = [f for f in files if f[:10] >= cutoff]
    latest_file = files[-1][:10] if files else ""
    # 先取每只票在窗口内的最新记录（按日期覆盖）
    latest = {}
    for f in files:
        try:
            j = json.load(open(os.path.join(d, f), encoding="utf-8"))
            for p in j.get("picks", []):
                code = str(p.get("code", "")).zfill(6)
                if not code or not code.isdigit():
                    continue
                old = latest.get(code)
                if not old or f[:10] > old.get("date", ""):
                    latest[code] = {"code": code, "name": p.get("name", ""),
                                    "score": p.get("score", 0), "date": f[:10],
                                    "raw": p.get("raw", {}) or {}}
        except Exception:
            continue
    # 终止过滤（基于模型台账自带标记）
    picks = {}
    for code, info in latest.items():
        raw = info.get("raw", {}) or {}
        terminated = False
        if model == "yida":
            if raw.get("exit_reason"):
                terminated = True
            hd, hmax = raw.get("held_days"), raw.get("hold_days")
            if hd is not None and hmax is not None and hd >= hmax:
                terminated = True   # 持仓到期，不再推
        elif model == "powei":
            age = raw.get("age")
            if age is not None and age > lookback:
                terminated = True
        elif model == "lotus":
            td = str(raw.get("tip_date", ""))[:10]
            if td and td < cutoff:
                terminated = True
        if terminated:
            continue
        info["fresh"] = (info["date"] == latest_file)
        picks[code] = info
    return picks


def _latest_oya_ledger(repo_root=None, lookback=None):
    """读取奥雅(主升浪) stock-v3/今日推荐.json 的 PICKS，统一成台账格式。
    窗口5天；并剔除 oya_follow_stop.json 中已停止跟踪的票。
    code 带 sh/sz 前缀（如 sh688545），此处归一化。"""
    if lookback is None:
        lookback = MODEL_LOOKBACK.get("stock-v3", 5)
    if repo_root is None:
        repo_root = os.path.abspath(os.path.join(HERE, ".."))
    path = os.path.join(repo_root, "stock-v3", "今日推荐.json")
    data = _load_json(path, {}) or {}
    base = str(data.get("base_date", ""))[:10]
    cutoff = (datetime.now() - pd.Timedelta(days=lookback)).strftime("%Y-%m-%d")
    if not base or base < cutoff:
        return {}
    # 已停止跟踪清单（follow_stop）：值为停止日期，key 带 sh/sz 前缀
    stop_map = _load_json(os.path.join(repo_root, "stock-v3", "oya_follow_stop.json"), {}) or {}
    stopped = set()
    for k in stop_map:
        stopped.add(str(k).strip().lower().lstrip("shz").zfill(6))
    picks = {}
    for p in data.get("PICKS", []) or []:
        rawcode = str(p.get("code", "")).strip().lower().lstrip("shz")
        code = rawcode.zfill(6)
        if not code or not code.isdigit():
            continue
        if code in stopped:
            continue   # 模型已停止跟踪，不再推
        try:
            sc = float(p.get("score", 0) or 0)
        except Exception:
            sc = 0.0
        picks[code] = {"code": code, "name": p.get("name", ""), "score": sc,
                       "date": base, "fresh": True, "raw": {}}
    return picks


def _latest_market_date(repo_root=None):
    """行情库最新交易日（= 当日基准）。从 market_daily/manifest.json 读取，轻量。"""
    root = repo_root or REPO_ROOT
    mf = os.path.join(root, "common", "state", "market_daily", "manifest.json")
    try:
        d = _load_json(mf, {}) or {}
        dates = [v for v in (d.get("last_by_code") or {}).values() if v]
        return max(dates) if dates else ""
    except Exception:
        return ""


def _model_ledger_info(model, repo_root=None):
    """读某模型台账的(日期, 样本数)，用于新鲜度检查（读原始台账，不经窗口过滤）。
    返回 (date_str, n_picks)：
      - 破位/莲花/怡达：recommendations/<folder>/ 最新 json 的文件日期 + picks 数
      - 奥雅：stock-v3/今日推荐.json 的 base_date + PICKS 数
    """
    root = repo_root or REPO_ROOT
    if model == "奥雅":
        f = os.path.join(root, "stock-v3", "今日推荐.json")
        d = _load_json(f, {}) or {}
        return str(d.get("base_date", ""))[:10], len(d.get("PICKS", []) or [])
    folder = {"破位": "powei", "莲花": "lotus", "怡达": "yida"}.get(model, model)
    d = os.path.join(root, "common", "state", "recommendations", folder)
    if not os.path.isdir(d):
        return "", 0
    fs = sorted(x for x in os.listdir(d) if x.endswith(".json"))
    if not fs:
        return "", 0
    date = fs[-1][:10]
    try:
        j = _load_json(os.path.join(d, fs[-1]), {}) or {}
        n = len(j.get("picks", []) or [])
    except Exception:
        n = 0
    return date, n


def overlay_model_picks(resonance_list, model_picks=None, repo_root=None, lookback=7):
    """
    把四大模型选股按行业归类，落在共振行业（强共振或趋势向上）的标记【行业共振·重点】。
    model_picks: 可选 dict {模型名: {code:{name,score,date}}}；不传则从台账读。
    返回: (强调清单, 全部归类统计)
    """
    strong = set(resonant_themes(resonance_list))
    members = load_sector_members()
    code2theme = {}
    for theme, info in members.items():
        for c in info.get("codes", []):
            code2theme.setdefault(c, []).append((theme, info.get("board", ""), info.get("etf_code", "")))

    if model_picks is None:
        model_picks = {
            "破位": _latest_ledger("powei", repo_root),
            "莲花": _latest_ledger("lotus", repo_root),
            "奥雅": _latest_oya_ledger(repo_root),
        }
        if USE_YIDA:   # 需要时开回怡达（默认关闭：样本过多）
            model_picks["怡达"] = _latest_ledger("yida", repo_root)

    emphasized = []
    stats = {m: {"total": len(picks), "in_resonant": 0, "by_theme": {}} for m, picks in model_picks.items()}
    for model, picks in model_picks.items():
        for code, info in picks.items():
            themes = code2theme.get(code, [])
            hit = [t for t in themes if t[0] in strong]
            if hit:
                theme, board, etf = hit[0]
                emphasized.append({
                    "model": model, "code": code, "name": info.get("name", ""),
                    "score": info.get("score", 0), "date": info.get("date", ""),
                    "theme": theme, "board": board, "etf_code": etf,
                })
                stats[model]["in_resonant"] += 1
                stats[model]["by_theme"][theme] = stats[model]["by_theme"].get(theme, 0) + 1
    emphasized.sort(key=lambda x: (-(x["score"] or 0), x["theme"]))
    return emphasized, stats


# ============ 【C】周度推送文本 ============
def build_weekly_push(resonance_list, emphasized=None, stats=None):
    """生成行业趋势周度推送文本。"""
    lines = ["📊【行业趋势 · 四模型共振播报】"]
    strong = [r for r in resonance_list if r.get("强共振")]
    trend = [r for r in resonance_list if r.get("等级") == "趋势向上"]
    if strong:
        lines.append("")
        lines.append(f"🔥 强共振行业（周线向上+放量，资金流入）{len(strong)}个：")
        for r in strong:
            lines.append("  • %s（%s %s）近月%+.1f%% | 周量比%.2f | 基准周%s" % (
                r["theme"], r["etf_code"], r["etf_name"], r.get("近月涨幅%", 0),
                r.get("周量比", 0), r.get("基准周", "")))
    else:
        lines.append("")
        lines.append("🔥 本周无强共振行业（无行业同时满足周线向上+放量）。")
    if trend:
        lines.append("")
        lines.append("📈 趋势向上（待资金确认）：" + "、".join(r["theme"] for r in trend[:8]))

    if emphasized:
        lines.append("")
        lines.append("⭐【行业共振·重点】四大模型选股命中共振行业（强共振/趋势向上）：")
        for e in emphasized[:20]:
            lines.append("  • [%s] %s(%s) 分%s <- %s行业" % (
                e["model"], e["name"], e["code"], e["score"], e["theme"]))
        if len(emphasized) > 20:
            lines.append("  …… 另有 %d 只" % (len(emphasized) - 20))
    if stats:
        lines.append("")
        lines.append("📌 命中统计：" + "；".join(
            "%s %d/%d" % (m, s["in_resonant"], s["total"]) for m, s in stats.items()))

    lines.append("")
    lines.append(f"（生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')}，每日更新；非投资建议）")
    return "\n".join(lines)


# ============ 【D】个股二次确认（保留原接口）============
def _load_kline():
    here = os.path.dirname(os.path.abspath(__file__))
    for c in [os.path.join(here, "..", "common"), os.path.join(here, "common"), here]:
        c = os.path.abspath(c)
        if os.path.isfile(os.path.join(c, "common_lib.py")) and c not in sys.path:
            sys.path.insert(0, c)
    from common_lib import load_kline
    return load_kline


def confirm(code, name="", end_date=None):
    """对单只个股做 MA5金叉MA10 确认（短线启动；MA20/MA60仅作参考，不作门槛）。"""
    try:
        load_kline = _load_kline()
        bars = load_kline(str(code), count=210, end=end_date, offline=True)
    except Exception:
        bars = None
    if not bars or len(bars) < 25:
        return {"代码": code, "名称": name, "等级": "数据异常", "说明": "共享行情表无此代码或数据不足"}
    df = pd.DataFrame(bars)
    src = "date" if "date" in df.columns else ("day" if "day" in df.columns else None)
    df["日期"] = pd.to_datetime(df[src]) if src else pd.NaT
    cs = "close" if "close" in df.columns else ("last" if "last" in df.columns else None)
    vs = "volume" if "volume" in df.columns else ("vol" if "vol" in df.columns else None)
    df["收盘"] = pd.to_numeric(df[cs], errors="coerce") if cs else np.nan
    df["成交量"] = pd.to_numeric(df[vs], errors="coerce") if vs else np.nan
    df["涨跌幅"] = df["收盘"].pct_change() * 100
    df = df.sort_values("日期").reset_index(drop=True)
    c = df["收盘"]
    df["MA5"] = c.rolling(5).mean(); df["MA10"] = c.rolling(10).mean()
    df["MA20"] = c.rolling(20).mean(); df["MA60"] = c.rolling(60).mean()
    df["VMA20"] = df["成交量"].rolling(20).mean()
    last = df.iloc[-1]
    cross = []
    for i in range(-WINDOW_DAYS, 0):
        if (df["MA5"].iloc[i] > df["MA10"].iloc[i]) and (df["MA5"].iloc[i-1] <= df["MA10"].iloc[i-1]):
            cross.append(i)
    golden = len(cross) > 0
    golden_age = abs(cross[-1]) if cross else 999
    ma_bull = last["MA5"] > last["MA10"]
    ma20_slope = (last["MA20"] / df["MA20"].iloc[-1-MA20_LOOKBACK] - 1) * 100
    ma20_up = ma20_slope > 0
    above20 = last["收盘"] > last["MA20"]
    above60 = bool(last["收盘"] > last["MA60"]) if pd.notna(last["MA60"]) else False
    vol_ratio = last["成交量"] / last["VMA20"] if last["VMA20"] > 0 else 0

    # ===== 确认核心：MA5 金叉 MA10（MA20/MA60 仅作参考，不再作为门槛）=====
    above10 = bool(last["收盘"] > last["MA10"]) if pd.notna(last["MA10"]) else False
    gap5_10 = (last["MA5"] / last["MA10"] - 1) * 100 if (pd.notna(last["MA10"]) and last["MA10"]) else 0.0
    if golden and ma_bull and above10:
        if golden_age <= 1:
            level, desc = "重点样本", "MA5当日金叉MA10+站稳MA10，短线启动（最新鲜）"
        else:
            level, desc = "重点样本", "MA5金叉MA10(%d日内)+站稳MA10，短线启动确认" % golden_age
    elif golden and ma_bull and not above10:
        level, desc = "观察样本", "MA5金叉MA10成立，但价格回落MA10下方，待站稳"
    elif golden and not ma_bull:
        level, desc = "观察样本", "金叉后MA5已回落至MA10下方，动能转弱"
    elif ma_bull and not golden:
        level, desc = "观察样本", "MA5/MA10多头排列延续（金叉已过%d日），趋势延续" % golden_age
    elif (not ma_bull) and gap5_10 > -CRITICAL_GAP:
        level, desc = "观察样本", "MA5临界上穿MA10（偏离%+.2f%%），启动前夜" % gap5_10
    else:
        level, desc = "未命中", "MA5未有效上穿MA10，技术信号未达确认标准"
    return {
        "代码": code, "名称": name, "等级": level,
        "金叉": golden, "金叉距今天数": golden_age, "MA5>MA10": bool(ma_bull),
        "站上MA10": bool(above10), "MA5偏离MA10%": round(float(gap5_10), 2),
        "MA20斜率%": round(float(ma20_slope), 2), "MA20拐头": bool(ma20_up),
        "站上MA20": bool(above20), "站上MA60": above60, "量比": round(float(vol_ratio), 2),
        "说明": desc, "基准日": str(last["日期"].date()) if pd.notna(last["日期"]) else "",
    }


def batch_confirm(codes, names=None, end_date=None):
    return [confirm(c, (names or {}).get(c, ""), end_date) for c in codes]


def filter_focus(codes, names=None, end_date=None):
    return [r for r in batch_confirm(codes, names, end_date) if r["等级"] == "重点样本"]


# ============ 【E】微信推送 ============
def push_weekly(title, text):
    """通过 PushPlus 发微信（与全仓库统一通道）。无 token 时仅打印。返回是否成功。"""
    # 统一推送闸门（2026-12-16）：非工作日 16:00–17:30 / 静默时只算不发。
    try:
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "common"))
        import push_guard as _pg
    except Exception:
        _pg = None
    if _pg is not None and not _pg.guard("industry_trend"):
        return False
    token = (os.environ.get("PUSHPLUS_TOKEN") or "").strip()
    if not token:
        print("[推送] 未配置 PUSHPLUS_TOKEN，仅打印正文")
        return False
    try:
        import requests
        r = requests.post("https://www.pushplus.plus/send", json={
            "token": token, "title": title, "content": text, "template": "txt"}, timeout=20)
        ok = bool(r.ok and r.json().get("code") == 200)
        print("[推送] %s" % ("成功" if ok else "失败: %s" % r.text[:120]))
        return ok
    except Exception as e:
        print("[推送] 异常: %s" % str(e)[:120])
        return False


# ============ 【F】周度主入口（供 workflow 一键调用）============
def run_weekly(do_refresh_etf=True, do_refresh_members=True, do_push=True,
               repo_root=None, end_date=None):
    """完整周度流程：刷新数据→共振分析→三模型叠加→推送。返回 (推送文本, 报告dict)。

    do_refresh_etf / do_refresh_members：是否联网刷新数据缓存（workflow 里为 True）。
    do_push：是否发微信（本地调试设 False）。
    """
    report = {}
    if do_refresh_etf:
        n, fail = refresh_etf_cache(end_date)
        report["etf_cache"] = {"ok": n, "fail": fail}
        print("[周度] ETF缓存刷新: %d只成功, 失败%s" % (n, fail))
    if do_refresh_members:
        n, fail = refresh_sector_members()
        report["sector_members"] = {"ok": n, "fail": fail}
        print("[周度] 行业成分刷新: %d行业成功, 失败%s" % (n, fail))

    res = weekly_resonance_all(end_date)
    emph, stats = overlay_model_picks(res, repo_root=repo_root)
    text = build_weekly_push(res, emph, stats)
    report["strong"] = strong_themes(res)
    report["emphasized"] = len(emph)
    report["stats"] = stats
    # 落盘强共振清单，供每日模型推送加共振标签用
    payload = save_strong_codes(res)
    report["strong_codes"] = {"themes": len(payload["themes"]),
                              "codes": len(payload["code2theme"])}

    if do_push:
        title = "行业趋势·四模型共振播报 %s" % datetime.now().strftime("%m-%d")
        push_weekly(title, text)
    return text, report


def build_daily_push(resonance_list=None, emphasized=None, stats=None,
                     blocks=None, meta=None):
    """【每日】生成三块信号研判推送文本。

    三块（均针对题材）= ①历史行业经验 ②题材ETF趋势 ③题材启动雷达；
    「或」关系进提示，三块全中=🔥绝佳。个股由四大模型选出。
    """
    lines = ["📊【行业趋势 · 三块研判播报】"]

    if blocks is not None:
        # ===== 三块信号版 =====
        # 只推送强相关（含龙头），过滤中性/跟风票/数据不足
        blocks = [b for b in blocks if str(b.get("rel_level", "")).startswith("强相关")]
        meta = meta or {}
        # 统一题材标签（2026-12-09 用户定稿）：全模型同款「题材·R数值·涨段·跌段」，
        # 题材/R值用 theme_attr 最匹配题材口径（与莲花模型一致），失败时回退旧格式。
        _unified_tags = {}
        try:
            _ta = _get_theme_attr()
            if _ta is not None:
                _asof = meta.get("radar_asof") or ""
                _unified_tags = _ta.tag_codes([b["code"] for b in blocks], date=_asof or None)
        except Exception:
            _unified_tags = {}
        # 回调抗跌强势标注（2026-12-10 用户定稿）：对候选票检测自身启动高点→回调质量，
        # 在标识后加 ↗强势/↗偏强/↘弱势，帮用户快速识别强势票。失败安全：异常不影响推送。
        _strength = {}
        try:
            root = os.path.abspath(os.path.join(HERE, ".."))
            if root not in sys.path:
                sys.path.insert(0, root)
            common = os.path.join(root, "common")
            if common not in sys.path:
                sys.path.insert(0, common)
            import pullback_strength as _PS
            _asof2 = meta.get("radar_asof") or None
            for _r in _PS.judge_codes([b["code"] for b in blocks], end=_asof2):
                _strength[_r["code"]] = _r
        except Exception:
            _strength = {}
        # 展示层过滤（用户定稿）：无论新旧架构，涨段=跟涨持平/涨少的票都不展示。
        # 新架构下题材/R值用本模型(共振题材)，但涨段/跌段仍以 theme_attr 口径为准——
        # 因为本模型"抗跌分"可能把涨幅居中的票抬进强相关(如鑫科材料分位41%靠回撤0.65凑分)，
        # theme_attr 的爆发期超额更能识别"真涨少"，故展示层必须用 theme_attr 涨段把关。
        _kept, _drop_weak = [], []
        for _b in blocks:
            _ut = _unified_tags.get(_b["code"], "")
            _parts = _ut.split("·")
            _up_stage = _parts[2] if len(_parts) >= 3 else ""
            if _up_stage in ("涨少", "跟涨持平", "题材联动弱", "走势不明"):
                _drop_weak.append(_b)
            else:
                _kept.append(_b)
        blocks = _kept
        if isinstance(meta, dict):
            meta["pushed_blocks"] = blocks   # 供落盘台账用（实际推送的票）
        # 分级统计仅基于实际推送的强相关票
        cnt = {}
        _hit_name = {3: "绝佳", 2: "双确认", 1: "单信号"}
        for _b in blocks:
            _k = _hit_name.get(_b.get("hit_count"), "其他")
            cnt[_k] = cnt.get(_k, 0) + 1
        lines.append("")
        if meta.get("resonance_themes") is not None:
            lines.append("🎯【共振研判】②回踩放量选题材(①历史强势/③蓄势作标记) → 成分股现场跑四模型 → 强弱筛选")
        else:
            lines.append("🎯【三块研判】①历史行业经验 ②%s ③题材启动雷达（满足任一即推荐，全中=绝佳）" % BLOCK2_NAME)
        # 样本新鲜度检查（2026-12-16）：明示各模型样本日期与当日基准是否一致
        _mc = meta.get("model_check", {})
        if _mc:
            _parts = []
            for _m, _c in _mc.items():
                _st = _c.get("状态", "")
                if _st == "当日":
                    _parts.append("%s%d只(%s)" % (_m, _c.get("样本数", 0), _c.get("日期", "")))
                elif _st == "空样本":
                    _parts.append("%s✗无样本已跳过" % _m)
                else:  # 老样本
                    _parts.append("%s✗%s已跳过" % (_m, _c.get("原因", "老样本")))
            lines.append("   · 样本检查(基准%s)：%s" % (meta.get("market_date", ""), "；".join(_parts)))
        resonance = meta.get("resonance_themes", None)
        season_bulls = meta.get("season_bulls", {})
        season_week = meta.get("season_week", {})
        radar_mark = meta.get("radar_mark", {})
        # 新架构：展示共振题材（②回踩放量为主，标注①历史强势/③蓄势）；旧架构回退到全部①题材
        show_themes = resonance if resonance is not None else meta.get("season_themes", [])
        label = "共振题材(②回踩放量为主,①历史强势/③蓄势作标记)" if resonance is not None else "%s月历史强势" % meta.get("season_month", "")
        if show_themes:
            lines.append("   · %s %d 个：" % (label, len(show_themes)))
            for t in show_themes[:8]:
                bd = season_bulls.get(t, {})
                ym = bd.get("每年最大", {})
                # 只在有历史牛股数据时显示历年（非①历史强势题材无此数据，避免全0）
                has_hist = any(ym.get(y, 0) for y in HIST_BULL_YEARS)
                ys = "/".join("%s:%+.0f%%" % (y[2:], ym.get(y, 0)) for y in HIST_BULL_YEARS) if has_hist else ""
                wk = season_week.get(t, {})
                wk_pct = wk.get("本周涨跌")
                wk_txt = ("本周%+.1f%%" % wk_pct) if wk_pct is not None else ""
                marks = "/".join(radar_mark.get(t, []))
                mark_txt = (" | %s" % marks) if marks else ""
                mid = (" 历年[%s]" % ys) if ys else ""
                lines.append("      · %s%s%s%s" % (t, mid, (" | " + wk_txt) if wk_txt else "", mark_txt))
        else:
            lines.append("   · 共振题材：无（今日无回踩放量题材）")
        etf_th = meta.get("etf_themes", [])
        lines.append("   · ②题材缩量回踩后放量 %d 个%s" % (
            meta.get("etf_count", 0), ("：" + "、".join(etf_th[:8])) if etf_th else ""))
        # 题材叙事段（2026-12-31 用户提出）：主导选题材挂「阶段/持续性/起因/证伪」
        if etf_th:
            try:
                sys.path.insert(0, os.path.join(REPO_ROOT, "common"))
                import theme_narrative as _tn
                for _t in etf_th[:LEADER_THEMES_TOP]:
                    _pl = _tn.push_line(_t)
                    if _pl:
                        lines.append("     · 叙事：%s" % _pl)
            except Exception as _e:
                lines.append("     · (题材叙事加载失败: %s)" % str(_e)[:60])
        if meta.get("radar_ok"):
            ths = meta.get("radar_themes", [])
            lines.append("   · ③题材雷达：现场扫描%s，启动题材 %d 个%s%s" % (
                meta.get("radar_asof", ""), meta.get("radar_count", 0),
                ("：" + "、".join(ths[:6])) if ths else "",
                ("（龙头：" + "、".join(meta.get("radar_leaders", [])[:5]) + "）") if meta.get("radar_leaders") else ""))
            # 广泛启动 vs 一日游（2026-12-10 雷达增强）
            broad = meta.get("radar_broad", [])
            fade = meta.get("radar_fade", [])
            if broad:
                lines.append("   · ③广度确认·非一日游 %d 个：%s" % (
                    len(broad), "、".join(broad[:8])))
            if fade:
                lines.append("   · ③⚠️广度退潮(一日游) %d 个：%s" % (
                    len(fade), "、".join(fade[:6])))
            # 蓄势预警（提前1天）——2026-12-17 用户要求简化：只报数量+题材名，明细不再展示
            watch = meta.get("radar_watch", [])
            if watch:
                lines.append("   · ③蓄势预警 %d 个" % len(watch))
            else:
                lines.append("   · ③蓄势预警：无")
        else:
            lines.append("   · ③题材雷达：本次不可用（%s），今日仅按①②研判" %
                         meta.get("radar_err", "未知原因"))
        great = [b for b in blocks if b["hit_count"] == 3]
        double_list = [b for b in blocks if b["hit_count"] == 2]
        single_list = [b for b in blocks if b["hit_count"] == 1]

        def rel_tag(b):
            """统一题材标识：题材·R数值·直白两段式。
            新架构(2026-12-17 用户定稿)：题材/R值用本模型的共振题材与corr（与强弱判定同源），
            只借 theme_attr 的涨段/跌段词，避免"判定用铜缆、标签显示燃料电池"的错配。
            旧架构仍整条用 theme_attr 标签。"""
            ut = _unified_tags.get(b["code"], "")
            if meta.get("resonance_themes") is not None:
                # 新架构：题材=共振题材，R=本模型corr，涨段/跌段=theme_attr后两段
                theme = b.get("theme") or "-"
                rel = b.get("rel") or {}
                corr = rel.get("corr")
                rtxt = ("R%.2f" % corr) if corr is not None else "R-"
                parts = ut.split("·") if ut else []
                stages = "·".join(parts[2:]) if len(parts) >= 3 else ""
                return "%s·%s%s" % (theme, rtxt, ("·" + stages) if stages else "")
            if ut:
                return ut
            theme = b.get("theme") or "-"
            rel = b.get("rel") or {}
            corr = rel.get("corr")
            rtxt = ("R%.2f" % corr) if corr is not None else "R-"
            return "%s·%s·数据不足" % (theme, rtxt)

        def entry_tag(b):
            """新架构(2026-12-17)：显示四模型命中的信号日；旧架构沿用首推第N天。"""
            mh = b.get("model_hits") or {}
            if mh:
                # 取任一模型的信号日期
                for v in mh.values():
                    sd = (v or {}).get("sig_date") or (v or {}).get("sig_day") or ""
                    if sd:
                        return "信号%s" % str(sd)[5:]
                return "共振新样本"
            ds = b.get("days_seen", 0) or 0
            if ds <= 0:
                fs = b.get("first_seen", "")
                return "首推第1天" if fs else ""
            return "首推第%d天" % ds

        def strength_tag(b):
            """回调抗跌强势标注（2026-12-10）：↗强势/↗偏强/↘弱势。"""
            r = _strength.get(b["code"])
            if not r:
                return ""
            return {"★强势": "↗强势", "准强势": "↗偏强", "×弱势": "↘弱势"}.get(r.get("tag"), "")

        if great:
            lines.append("")
            lines.append("🔥【绝佳 · 三块全中】%d只：" % len(great))
            for b in great[:15]:
                extra = ""
                if b.get("season"):
                    extra = " 历史%s月均%+.1f%%/胜率%d%%" % (
                        meta.get("season_month", ""), b["season"].get("均值", 0), b["season"].get("胜率", 0))
                _st = strength_tag(b)
                lines.append("  • %s(%s) ｜ ①历史✓ %s✓ ③启动✓%s ｜ %s ｜ %s ｜ %s%s" % (
                    b["name"] or b["code"], b["code"], BLOCK2_SHORT, extra,
                    rel_tag(b), entry_tag(b), b["model"],
                    ("·" + _st) if _st else ""))
            if len(great) > 15:
                lines.append("  …… 另有 %d 只" % (len(great) - 15))
        # 2026-12-17 用户要求：双确认与单信号合并同一栏，后面标识命中几块即可
        merged_list = (double_list or []) + (single_list or [])
        if merged_list:
            lines.append("")
            lines.append("⭐【今日推荐】%d只（双确认在前，末尾标识命中块数）：" % len(merged_list))
            def merged_key(b):
                hc = int(b.get("hit_count") or 0)
                return (-hc, -int(b["block3"]), -int(b["block2"]), -(b["score"] or 0))
            for b in sorted(merged_list, key=merged_key)[:25]:
                tags = []
                if b["block1"]: tags.append("①历史")
                if b["block2"]: tags.append(BLOCK2_SHORT)
                if b["block3"]: tags.append("③启动")
                hit_lbl = "双确认" if int(b.get("hit_count") or 0) >= 2 else "单信号"
                _st = strength_tag(b)
                lines.append("  • %s(%s) ｜ %s ｜ %s ｜ %s ｜ %s·%s%s" % (
                    b["name"] or b["code"], b["code"], "+".join(tags),
                    rel_tag(b), entry_tag(b), b["model"], hit_lbl,
                    ("·" + _st) if _st else ""))
            if len(merged_list) > 25:
                lines.append("  …… 另有 %d 只" % (len(merged_list) - 25))
        if not blocks:
            lines.append("")
            _src = "共振题材成分股四模型匹配" if meta.get("resonance_themes") is not None else MODEL_PICK_NAMES
            lines.append("今日%s候选中无 ✅强相关标的（已过滤⚪中性/⚠️跟风票），暂不推荐。" % _src)
        lines.append("")
        _src = "共振题材成分股四模型现场匹配" if meta.get("resonance_themes") is not None else MODEL_PICK_NAMES
        lines.append("📌 研判汇总（仅✅强相关）：🔥绝佳 %d | ⭐双确认 %d | 📍单信号 %d（样本来源：%s）" % (
            cnt.get("绝佳", 0), cnt.get("双确认", 0), cnt.get("单信号", 0), _src))
        rc = meta.get("rel_counts", {})
        lines.append("🔗 已过滤：⚪中性 %d | ⚠️跟风票 %d | 涨段偏弱 %d（跟涨持平/涨少不展示；本推送仅展示✅强相关龙头/领涨票）" % (
            rc.get("中性", 0), rc.get("跟风票", 0), len(_drop_weak)))
    else:
        # ===== 旧版两块展示（兼容） =====
        if emphasized:
            lines.append("")
            lines.append("⭐【行业共振·重点】四大模型选股命中共振行业（强共振/趋势向上）+ 个股金叉确认：")
            for e in emphasized[:20]:
                star = " ★MA5金叉MA10" if e.get("确认等级") == "重点样本" else (" · 金叉" if e.get("金叉") else "")
                lines.append("  • [%s] %s(%s) 分%s <- %s行业 | 技术:%s%s" % (
                    e["model"], e["name"], e["code"], e["score"], e["theme"], e.get("确认等级", "-"), star))
            if len(emphasized) > 20:
                lines.append("  …… 另有 %d 只" % (len(emphasized) - 20))
        else:
            lines.append("")
            lines.append("⭐【行业共振·重点】今日四大模型选股暂无落在共振行业（强共振/趋势向上）的标的。")
        if stats:
            lines.append("")
            lines.append("📌 命中统计：" + "；".join(
                "%s %d/%d" % (m, s["in_resonant"], s["total"]) for m, s in stats.items()))
    lines.append("")
    lines.append("（新架构：先选共振题材=缩量回踩后放量(昨跌今涨+今量>前3日均量1.3倍,比金叉提前3日)为主，①历史强势(季节性TOP6+历史同月翻倍牛股)/③蓄势预警作标记；再取共振题材全部成分股现场跑破位/莲花/怡达/奥雅四模型(12-19起主榜切换3日确认版detect_confirmed，莲花V4双分支)匹配；最后按领涨+抗跌判强弱，标签=题材·R数值·涨段·跌段·强势标注，剔除跟风弱势；涨段=龙头(超题材≥10%%)/领涨(5~10%%)/跟涨持平(0~5%%)/涨少(≤0)，仅展示✅强相关且涨段龙头/领涨；非投资建议）")
    return "\n".join(lines)


def run_daily(do_push=True, repo_root=None, use_radar=None, mode="leader"):
    """【每日主入口】三块题材研判 → 微信推送。

    mode="leader"（2026-12-23 用户定稿，默认）：龙头/潜龙直选链路
      ②回踩放量主导选题材 → 直取成分股龙头/领涨/潜龙（不再用四模型确认），
      ①历史强势/③蓄势预警/③雷达潜龙作加分项，标出非前置池票。
    mode="model"（旧链路，可回退）：共振题材 → 成分股四模型现场匹配 → 强弱筛选。
    返回 (推送文本, 报告dict)。供每日 workflow 一键调用。"""
    report = {}
    members = load_sector_members()
    if not members and not CONCEPT_MODE:
        n, fail = refresh_sector_members()
        report["sector_members"] = {"ok": n, "fail": fail}
        print("[每日] 首次运行，已刷新行业成分映射: %d行业" % n)
    # 概念模式：三块研判直接用概念成分映射，不再联网抓33行业ETF周线共振（省时且口径一致）
    if CONCEPT_MODE:
        print("[每日] 概念模式：题材口径=同花顺%d概念，跳过行业ETF周线共振" % len(members))
        # 2026-12-26 修复：概念指数缓存每日联网刷新。原 fetch_concept_index.py 依赖的
        #   akshare 名字映射接口失效导致缓存停更（题材信号错位数日，12-25 实盘案例）。
        #   失败安全：刷新失败沿用旧缓存继续选股。
        if os.environ.get("SKIP_CONCEPT_REFRESH") == "1":
            print("[每日] 跳过概念缓存联网刷新（手动补发，使用仓库已刷新缓存）")
            report["concept_cache"] = {"refreshed": False, "skipped": True}
        else:
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from refresh_concept_cache import refresh_cache as _refresh_concept
                _ok = _refresh_concept()
                report["concept_cache"] = {"refreshed": bool(_ok)}
            except Exception as e:
                report["concept_cache"] = {"refreshed": False, "err": str(e)[:80]}
                print("[每日] 概念缓存刷新异常（沿用旧缓存）: %s" % str(e)[:80], file=sys.stderr)
    else:
        res = weekly_resonance_all()
        save_strong_codes(res)

    # ===== 现场运行题材启动雷达（第三块信号）=====
    if use_radar is None:
        use_radar = USE_THEME_RADAR
    radar_ok, radar, radar_err = False, {}, "未启用"
    if use_radar:
        print("[每日] 现场运行题材启动雷达…")
        radar_ok, radar, radar_err = run_theme_radar(repo_root=repo_root)
        print("[每日] 题材雷达: %s，启动题材 %d 个%s" % (
            "成功" if radar_ok else "失败", len(radar.get("themes", [])),
            ("" if radar_ok else "（%s）" % radar_err)))
    else:
        radar_err = "本次未启用（use_radar=False）"
    report["radar"] = {"ok": radar_ok, "themes": radar.get("themes", []),
                       "asof": radar.get("asof", ""), "err": radar_err}

    # ===== 投后复盘：失败票拉黑 + 连续两日大跌回顾（先于选股，黑名单即时生效）=====
    _review_text = ""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import pick_review as _PR
        _pr_res = _PR.update_blacklist(repo_root=repo_root)
        _review_text = _PR.build_review_text(repo_root=repo_root)
        report["review"] = {"consec_drop": len(_pr_res.get("consec_drop", [])),
                            "failed": len(_pr_res.get("failed", [])),
                            "new_failed": len(_pr_res.get("new_failed", []))}
    except Exception as _e:
        print("[review] 投后复盘异常(不影响主推送): %s" % str(_e)[:80], file=sys.stderr)

    _stale_block = False   # 数据陈旧硬闸标记（2027-01-01）：置位后不推送、不登记台账
    # ===== 选股链路：默认龙头/潜龙直选（mode="leader"），旧四模型链路可回退 =====
    if mode == "leader":
        print("[每日] 龙头/潜龙直选：②%s主导 → 成分股相对题材取龙头/领涨/潜龙 → ①③加分 → 前置池核对" % _sig_label())
        blocks, meta = leader_pipeline(radar=radar, radar_ok=radar_ok,
                                       radar_err=radar_err, repo_root=repo_root)
        text = build_leader_push(blocks, meta)
        report["mode"] = "leader"
        # 【硬闸 2027-01-01】概念指数缓存落后最新交易日 → 信号基于旧行情，不发推送
        #   （12-28~30 连续把同一根 12-21 大阳线推给用户的教训：宁可当天不推，不可拿旧数据冒充今日信号）
        _st = meta.get("cache_stale")
        if _st:
            print("[每日] ⛔ 数据陈旧：概念指数缓存截至 %s，最新交易日 %s（落后%d天）——今日不推送、不登记台账" % (
                _st.get("cache_end"), _st.get("asof"), _st.get("lag_days", 0)))
            report["pushed_suppressed_stale"] = _st
            _stale_block = True
            if do_push:
                do_push = False
    else:
        print("[每日] 旧架构：共振题材(②回踩放量为主) → 成分股现场跑四模型detect → 强弱筛选")
        blocks, meta = resonance_pipeline(radar=radar, radar_ok=radar_ok,
                                          radar_err=radar_err, repo_root=repo_root)
        text = build_daily_push([], blocks=blocks, meta=meta)
        report["mode"] = "model"
        _stale_block = bool(meta.get("cache_stale"))

    # ===== 推荐台账落盘 + 历史5日跟踪（2026-12-17 用户要求）=====
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import pick_tracker as _pt
        _base_date = meta.get("market_date") or radar.get("asof") or ""
        # 落盘由收盘时间门槛控制(pick_rules.recording_allowed)，与是否推送无关——
        # 静默期"只算不发"也要登记台账，否则历史跟踪断档。本地调试(<15点)自动跳过。
        if _stale_block:
            print("[每日] ⛔ 数据陈旧：跳过台账登记/历史跟踪（避免把旧数据选出的票记入实盘台账）")
            _base_date = ""
        if _base_date:
            _pt.record_picks(meta.get("pushed_blocks", []), _base_date, repo_root=repo_root)
        _track = _pt.build_tracking_text(repo_root=repo_root, asof=_base_date or None)
        if _track:
            # 2026-12-17 用户要求：历史跟踪单独一栏，与今日新增明确分开
            text = text.rstrip() + "\n\n─────────────\n\n" + _track
        # 持仓5日资金流出止盈（2026-12-26 用户定稿，独立模块，只标注不改选股）
        try:
            import hold_exit as _HE
            _exit_text = _HE.build_exit_text(repo_root=repo_root, asof=_base_date or None)
            if _exit_text:
                text = text.rstrip() + "\n\n" + _exit_text
        except Exception as _e:
            print("[hold_exit] 止盈模块异常(不影响主推送): %s" % str(_e)[:80], file=sys.stderr)
        if _review_text:
            text = text.rstrip() + "\n\n" + _review_text
    except Exception as _e:
        print("[tracker] 跟踪模块异常(不影响主推送): %s" % str(_e)[:80], file=sys.stderr)
    # 即使跟踪模块异常，投后复盘段也要附上
    if _review_text and _review_text not in text:
        text = text.rstrip() + "\n\n" + _review_text
    report["total_candidates"] = meta["total"]
    report["counts"] = meta["counts"]
    report["rel_counts"] = meta.get("rel_counts", {})
    report["strong_rel"] = [{"code": b["code"], "name": b["name"], "theme": b["theme"],
                             "rel": b.get("rel_level"), "desc": b.get("rel_desc", "")}
                            for b in blocks if b.get("rel_level", "").startswith("强相关")]
    report["followers"] = [{"code": b["code"], "name": b["name"], "theme": b["theme"],
                            "desc": b.get("rel_desc", "")}
                           for b in blocks if b.get("rel_level") == "跟风票"]
    report["great"] = [b for b in blocks if b["hit_count"] == 3]
    report["double"] = [b for b in blocks if b["hit_count"] == 2]
    report["season_themes"] = meta["season_themes"]
    report["etf_themes"] = meta["etf_themes"]
    report["blocks"] = blocks
    if do_push:
        push_weekly("行业趋势·三块共振 %s" % datetime.now().strftime("%m-%d"), text)
    return text, report


if __name__ == "__main__":
    print("=" * 72)
    print("行业趋势模型 — 周线共振分析（%s）" % datetime.now().strftime("%Y-%m-%d"))
    print("=" * 72)
    res = weekly_resonance_all()
    strong = [r for r in res if r.get("强共振")]
    print("强共振行业 %d 个：" % len(strong))
    for r in strong:
        print("  🔥 %-8s %s %-14s 近月%+.1f%% 周量比%.2f" % (
            r["theme"], r["etf_code"], r["etf_name"], r["近月涨幅%"], r["周量比"]))
    print("\n等级分布：")
    from collections import Counter
    print("  ", dict(Counter(r["等级"] for r in res)))
    emph, stats = overlay_model_picks(res)
    print("\n" + build_weekly_push(res, emph, stats))
