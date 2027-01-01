#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
破位后上涨模型（假破位洗盘 / False-Breakdown Reclaim）  powei/run.py
============================================================================
纳入「A股模型统一流水线」（a-share-pipeline.yml）的规范模型模块。

形态逻辑（与研究报告 V1.0 一致）：
    长期横盘 → 形成水平支撑 S（多触点地板） → 某日收盘破位（诱空 / 假破位）
    → 1~RECLAIM_WIN 日内重新站回 S（收复） → 视为「刚收复支撑」的博反弹候选。

接入契约（满足「合并流水线 · 样本要求」）：
  1) 数据入口只走 common.kit.ModelContext：
       ctx.universe()  → 已物理剔除 ST/退市/次新/立信审计 的全市场样本池
       ctx.kline(code) → 共同前置层共享 K 线缓存（前复权）
     —— 自动吃到四个共同条件，且不被模型自身是否写剔除所影响。
  2) 推荐经 ctx.record(picks) 落盘：
       common/state/recommendations/powei/<date>.json
     —— 按模型名(powei)隔离，流水线统一回写，天然「区分」于其它模型。
  3) 自有台账/归档写入 powei/state/（由 workflow `git add powei/state` 回写）：
       state/summary.json        机器可读当日摘要
       state/index.jsonl         每日一行索引
       state/archive/<date>.json / .csv  全量候选
       state/history.jsonl       候选历史（供次日回溯）
       state/params.json         模型常量（阈值集中，便于修正）
  4) 推送走 PushPlus（markdown），与其它模型统一。

运行：
    python3 powei/run.py                 # 收盘后复盘（主模式，默认）
    python3 powei/run.py --mode review   # 同默认
    python3 powei/run.py --mode backtest # 回溯上一日候选、更新胜率与参数
    python3 powei/run.py --selftest      # 离线自检：用已知 3 样本验证检测逻辑（新浪数据）

模型定性：高胜率「博反弹」信号（反弹几乎必到，但持有收益弱），
务必配合「支撑下 3~5% 止损 / +8~12% 止盈」使用；本脚本仅做研究，非投资建议。

操作策略（「管三天」，每次推荐必附，详见 OPER_RULE / op_plan）：
    提示日=收复信号日；T+1 缩量小涨即买；T+1 上影/绿阴则第三日开盘低位买；
    买入后第 3 日强制卖出（固定持有 ≤3 日）。
"""
import argparse
import csv
import json
import os
import re
import sys
import time
import datetime
from collections import Counter

# ---- 路径：让 `import common` 在 cwd=仓库根 与 cwd=powei/ 两种情况下都成立 ----
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for _p in (REPO, os.path.join(REPO, "common")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 四模型统一口径（提示日因果判定 + 历史跟踪窗口），唯一真源 common/pick_rules.py
try:
    import pick_rules
except Exception:                      # 独立运行兜底：与 common/pick_rules.py 保持一致
    class pick_rules:                  # type: ignore
        @staticmethod
        def history_days(model, default=None):
            return {"yida": 3, "lotus": 3, "powei": 5, "zhushanglang": 5}.get(model, default)

def _resonance_mark(code):
    """行业共振标签：读 industry_trend/state/strong_codes.json，失败静默返回空。"""
    try:
        _p = os.path.join(REPO, "industry_trend", "state", "strong_codes.json")
        _d = json.load(open(_p, encoding="utf-8"))
        _c = "".join(ch for ch in str(code) if ch.isdigit())[-6:]
        _m = _d.get("code2theme", {}).get(_c)
        return " 🔥行业共振(%s)" % _m["theme"] if _m and _m.get("theme") else ""
    except Exception:
        return ""


# 通用题材归属判定（共享K线+按天缓存，四模型共用），失败降级为空标签
try:
    import theme_attr
except Exception as _e:
    theme_attr = None
    print("[powei] 题材归属模块加载失败(不影响推送): %s" % _e)

# 持仓决策信号（拿/减/走 + 止盈线，2026-12-11），失败降级
try:
    import hold_signal
except Exception as _e:
    hold_signal = None
    print("[powei] 持仓决策模块加载失败(不影响推送): %s" % _e)

# 回调抗跌强势标注（2026-12-10）：题材标签+↗强势/↗偏强/↘弱势
try:
    import pullback_strength as _PBSTR
except Exception as _e:
    _PBSTR = None
    print("[powei] 强势标注模块加载失败(不影响推送): %s" % _e)
_THEME_TAGS = {}   # 当日 {code: 精简标签}

def _theme_mark(code):
    c = "".join(ch for ch in str(code) if ch.isdigit())[-6:]
    t = _THEME_TAGS.get(c)
    if not t:
        return ""
    try:
        import market_regime as _MR
        t += _MR.weak_follow_warn(t)  # 2026-12-23 高相关+↘弱势醒目标注
    except Exception:
        pass
    return "｜" + t


# 温和放量中阳优先(2026-12-14): 实体>=6% + 量比<=1.5 + 非封板。
# 回测: 覆盖9.7%信号,5日胜率53.8% vs 其余47.4%,四季度全正向。
# 作为优先关注标签+排序优先,不删信号(保留全部牛股)。全部提示日当天可见,无前视。
def _is_gentle_bull(e):
    body = e.get("body") or 0
    vol = e.get("vol_ratio") if e.get("vol_ratio") is not None else 99
    return body >= 6 and vol <= 1.5 and not e.get("sealed")

MODEL_NAME = "powei"
MODEL_LABEL = "破位后上涨模型（假破位收复）"

# 自有台账目录（绝对值，与 cwd 无关）
STATE_DIR = os.path.join(HERE, "state")
ARCHIVE_DIR = os.path.join(STATE_DIR, "archive")
HISTORY_FILE = os.path.join(STATE_DIR, "history.jsonl")
SUMMARY_FILE = os.path.join(STATE_DIR, "summary.json")
HOLDINGS_FILE = os.path.join(STATE_DIR, "holdings.json")   # 精选Top6持仓台账（跟进+退出判定）
FOCUS1_FILE = os.path.join(STATE_DIR, "focus1.jsonl")      # 重点1命中流水（2026-12-25，供回溯结算）
PARAMS_FILE = os.path.join(HERE, "params.json")
for _d in (STATE_DIR, ARCHIVE_DIR):
    os.makedirs(_d, exist_ok=True)

# ============================ 模型常量（阈值集中）============================
# 与研究报告 V1.0 一致；改阈值只动这里并 push 即可（流水线下一次自动生效）。
CONST = {
    "WIN": 50,          # 支撑观察窗（交易日，约 2.5 个月；缩短以兼容 3 个月级横盘，避免回溯到更早崩溃污染振幅）
    "RANGE_MAX": 0.42,  # 横盘最大振幅 (hi-lo)/mid（2026-12-10 由0.40微调: 慧博云通振幅41.4%微超标被卡,全市场回测新增133只质量更高 牛股率12.8%vs7.0%）
    "TOUCH_MIN": 3,     # 支撑最小触点次数（多触点地板）
    "BREAK_PCT": 0.98,  # 破位阈值：收盘 < 支撑 * 0.98
    "RECLAIM_WIN": 12,  # 破位后收复扫描窗口（交易日，上限宽松于 MAX_GAP）
    "RECLAIM_PCT": 1.00,# 收复阈值：收盘 >= 支撑 * 1.00
    "MAX_GAP": 10,      # 破位→收复间隔硬上限（交易日，≈两周内必须回来；越快越优）
    "RECLAIM_BODY_MIN": 0.03,  # 收复日实体最小涨幅（长阳底线；排除小短线/十字/阴线收复）
    "RECLAIM_UPPER_MAX": 0.40, # 收复日上影/振幅 上限（排除长上影冲高回落假收复）
    # 2026-12-14: 移除RECLAIM_FAIL_FIB/FIB_FAIL_WINDOW(未来函数过滤)。
    "START_BODY_MIN": 0.05,    # 启动阳线最小实体：破位后实体≥5%的阳线中最强者定为收复日（修超越11-11漏判）
    # ── 暴跌V反硬过滤（2026-11-25 全市场回溯落地）──
    # 收复前若是「连续暴跌+末日大阴+创新低」的深V反抽（如捷安高科11-23型下跌中继），
    # 无缩量/无企稳平台，非洗盘 —— 直接剔除。回溯：剔39只、黄金四样本误伤0。
    # 三条件须同时成立：收复前3日累计跌幅≤-9% 且 末日实体≤-6% 且 末日收盘创近5日新低。
    "VREV_PRE3_MAX": -0.09,   # 收复前3日累计跌幅上限：close[sig-1]/close[sig-3]-1 ≤ -9%
    "VREV_BODY_MAX": -0.06,   # 收复前1日实体上限：close[sig-1]/open[sig-1]-1 ≤ -6%
    "VREV_NEWLOW_WIN": 5,     # 创新低窗口：末日收盘 ≤ 其前5日最低收盘
    "MAX_AGE": 3,       # 仅输出近 N 个交易日发生收复的信号
    "TOP_N": 30,        # 进入推荐台账的前 N 只
    "TOP_PUSH_N": 6,    # 样本多时仅推送评分最高的 6 只
    "DEDUP_DAYS": 5,    # 近N个交易日已推荐过的票，当日不再重复推荐
    "KLINE_COUNT": 330, # 拉取的 K 线根数
    # ── 二次确认（二次提示点）── 收复后 1~WIN 日内出现「收涨≥UP + 放量」确认K线，
    #    表明非单纯反弹、后续上涨概率更高（锚点：幸福蓝海11-06 / 仁信11-09 / 均普10-23）。
    #    放量基准取并集：≥收复日量 或 ≥破位前20日均量×VOL（兼容收复日本身缩量/巨量两种情形）。
    "SECOND_CONFIRM_WIN": 5,    # 二次确认扫描窗（收复后交易日）
    "SECOND_CONFIRM_UP": 0.03,  # 二次确认日收涨阈值（≥3%）
    "SECOND_CONFIRM_VOL": 1.2,  # 二次确认放量基准（相对破位前20日均量倍数）
    "SECOND_CONFIRM_FRESH": 1,  # 二次确认时效：确认日距今≤1交易日才列第一优先级（回测：确认日追高为负期望）
}
# ── 破位3日确认策略 V3（2026-12-19 全样本回溯通过 v3.0 实盘标准）─────────
# 旧版破位（收复日T收盘出信号、次日买）在 v3.0 口径（T+1开盘买→T+3收盘卖、
# 扣费0.16%）下全市场2024-2026共20330条：胜率44.81%、净期望-0.156%、t=-3.55，
# 不达标。新策略：T=旧版收复提示日 → 观察 T+1~T+3 开盘跳空/上下影线/量能/振幅 →
# T+3收盘按六分支确认生成新提示日 S=T+3：S+1开盘买、S+3收盘卖、扣费0.16%。
# 全市场4139只(剔北交所)/2024-2026因果回测：n=483，胜率67.49%、净期望+3.611%、
# t=8.18、正期望月22/33、年化超额+436.29%、6仓组合回撤-14.15%；黄金5/5、
# 重点1/重点2回归4/4全部命中。五分支分别覆盖5个原始黄金样本 + 通用P5分支。
# 确认日S收盘时仅使用截至S的数据（因果截断复核），阈值±8%扰动全样本/子区间仍达标。
# 注意：破位重点1（detect_gapdown_washout，常山北明式）与重点2（detect_focus2，
# 国机通用式）逻辑完全未改动，主流程仍用原始 detect() 事件驱动二者。
CONFIRM_PARAMS = dict(
    lag_days=3,
    # 2026-12-31 去个案化：GA+GD 合并为 GW 通用形态，参数 6→4；各分支均以形态语义命名，
    #   黄金样本仅作回归测试（v3.1 铁律一：黄金样本不做参数依据）。
    # GW 深阴洗盘+长影确认：T+2深阴 + 收复日长阳 + (T+3长下影 或 T+1长上影)
    GW_body2_max=-4.0, GW_bodyT_min=10.8, GW_lower3_min=2.3, GW_upper1_min=3.9,
    # GB 上影蓄势+高位收强放量：T+1长上影 + T+3高位收强 + 放量
    GB_upper1_min=3.9, GB_cl3_min=0.86, GB_vr3_min=1.37,
    # GC 跳空续强型：T+2阳 + T+3跳空 + T+3实体续强
    GC_body2_min=3.3, GC_gap3_min=1.5, GC_body3_min=3.4,
    # GE 缩量强阳型：T+1缩量 + T+3强阳 + 收复日大涨
    GE_vr1_max=0.6, GE_body3_min=2.5, GE_sig_chg_min=10.0,
    # P5 窄幅蓄势型：T+1极窄幅 + 破位→收复间隔≤1日
    P5_amp1_max=1.9, P5_break_to_sig_max=1,
)
CONFIRM_BACKTEST_RECORD = {
    "脚本": "powei/backtest_powei_confirm.py",
    "结果文件": "powei/powei_confirm_v3_result.json",
    "规范": "common/BACKTEST_SPEC_v3.md",
    "区间": "2024-2026（约2.6年）",
    "样本数": 483,
    "胜率": 67.49,
    "单笔净期望": 3.611,
    "t统计": 8.18,
    "正期望月": "22/33",
    "最差月": -11.78,
    "年化超额": 436.29,
    "6仓最大回撤": -14.15,
    "黄金样本": "5/5",
    "重点1重点2回归": "常山北明/好当家/易天股份 + 国机通用 全部命中",
    "判定": "✅可实盘",
    "口径": "旧版收复日T→T+1~T+3确认（六分支GA/GB/GC/GD/GE/P5）→新提示日S=T+3→S+1开盘买、S+3收盘卖、扣费0.16%、基准沪深300同窗口",
}

# 回写 params.json 供修正模型读取
# 2026-12-17：只读模式（POWEI_READONLY=1）——被行业趋势 model_match 现场匹配 import 时，
# 仅用 detect() 不改参数文件，避免污染工作区/误刷新 updated_at。
if os.environ.get("POWEI_READONLY", "") != "1":
    try:
        with open(PARAMS_FILE, "w", encoding="utf-8") as _f:
            json.dump({"model": MODEL_NAME, "const": CONST,
                       "策略版本": "破位V3-3日确认（2026-12-19）",
                       "confirm_params": CONFIRM_PARAMS,
                       "最近一次全样本回测": CONFIRM_BACKTEST_RECORD,
                       "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")},
                      _f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def log(*a):
    print("[%s]" % datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)


# ============================ 行情归一化 ============================
def _norm(bars):
    """把任意来源的 K 线（新浪 'day' / 共同层 'date'）统一成检测所需结构。"""
    out = []
    for b in bars or []:
        d = b.get("day") or b.get("date")
        if not d:
            continue
        try:
            out.append({
                "day": d,
                "open": float(b.get("open")),
                "high": float(b.get("high")),
                "low": float(b.get("low")),
                "close": float(b.get("close")),
                "volume": float(b.get("volume") or 0),
            })
        except (TypeError, ValueError):
            continue
    return out


# ---- 大盘涨跌幅映射（2026-12-07 跟风补涨识别用）----
# 提示日超额 = 个股当日涨幅 - 当日大盘涨幅。按股票归属选指数：
#   科创(sh688*) → 科创50(sh000688)；创业板(sz30*/sz301*) → 创业板指(sz399006)；其余 → 上证(sh000001)
INDEX_BY_BOARD = {"sh": "sh000001", "cyb": "sz399006", "kc": "sh000688"}

def _board_key(code):
    c = str(code)
    return "kc" if c.startswith("sh688") else ("cyb" if c.startswith(("sz30", "sz301")) else "sh")


def _is_bj(u):
    """北交所判定（2026-12-10 用户定：破位不考虑北交所）。
    universe 的 board 字段为'北交所'；兼容纯6位 8/920 开头与 bj 前缀两种代码格式。"""
    if "北交所" in str(u.get("board", "")):
        return True
    c = str(u.get("code", "")).lower()
    if c.startswith("bj"):
        return True
    digits = "".join(ch for ch in c if ch.isdigit())
    return digits.startswith(("8", "920"))

def load_index_chg(count=90):
    """读取大盘涨跌幅映射 {board_key: {day: 涨跌幅%}}。

    2026-12-16 用户定：模型运行与回溯一律只读行情库，不在这里联网。
    指数日线由前置层（prefilter）落盘到 common/state/index_daily.json；
    文件缺失则返回空 dict（该板块超额降权跳过），绝不自行请求。
    """
    path = os.path.join(REPO, "common", "state", "index_daily.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = (json.load(fh) or {}).get("data") or {}
    except (OSError, ValueError) as ex:
        log("指数日线缺失(%s)，超额降权跳过；请先跑前置层更新行情库" % type(ex).__name__)
        return {}
    out = {}
    for bk in INDEX_BY_BOARD:
        rows = data.get(bk) or []
        m = {}
        for i in range(1, len(rows)):
            prev = float(rows[i - 1].get("close") or 0)
            cur = float(rows[i].get("close") or 0)
            if prev > 0:
                m[rows[i]["day"]] = round((cur / prev - 1) * 100, 2)
        out[bk] = m
    return out

def count_limitups_from_bars(bars_map):
    """从已加载的全市场K线统计每日涨停家数，零额外网络请求。
    bars_map: {code: normalized_bars}。返回 {day: count}。"""
    from collections import defaultdict
    zt = defaultdict(int)
    for code, bars in bars_map.items():
        for i in range(1, len(bars)):
            b, prev = bars[i], bars[i - 1]
            if prev["close"] <= 0:
                continue
            chg = (b["close"] / prev["close"] - 1) * 100
            lim = 19.5 if str(code).startswith(("sz30", "sh688", "sz301")) else 9.5
            if chg >= lim * 0.98 and abs(b["close"] - b["high"]) < 1e-6:
                zt[b["day"]] += 1
    return dict(zt)


def inject_excess(candidates, idx_chg, limitup_by_day=None):
    """给候选事件注入 excess（提示日超额%）与 sector_follow（板块强势日跟风标记）。
    无大盘数据则 excess 为 None；无涨停统计则 sector_follow 不标记。"""
    c = SCORE_V2_CARD
    for e in candidates:
        sc = e.get("sig_chg")
        if sc is None:
            continue
        m = idx_chg.get(_board_key(e.get("code", "")), {}) if idx_chg else {}
        mk = m.get(e.get("sig_day"))
        if mk is not None:
            e["excess"] = round(sc - mk, 2)
        # 板块强势日跟风判定（提示日当天收盘可见）
        if limitup_by_day and mk is not None:
            hot = limitup_by_day.get(e.get("sig_day"), 0) >= c["SECTOR_HOT_MIN"]
            follow = (c["FOLLOW_SELF_LO"] <= sc < c["FOLLOW_SELF_HI"]
                      and not e.get("sealed")
                      and e["excess"] >= c["FOLLOW_EXCESS_MIN"])
            e["sector_follow"] = bool(hot and follow)


# ============ 高弹性牛股观察池（2026-12-10 方案A，旁路不改主排序）============
# 深坑 + 光头强阳收复：全市场牛股率约11%，是普通形态2~3倍；但评分同分票多，
# 电科网安11-27这类票被埋在3409名。旁路单独提示，不进Top6、不改评分卡。
HE_CFG = {"UPPER_MAX": 0.5, "BODY_MIN": 8.0, "PIT_MIN": 15.0, "CHG_MIN": 5.0}


def pit_depth(bars, e):
    """坑深% = 破位前平台高点 → 收复前最低点回撤。bars为已归一化日线。"""
    day2i = {b["day"]: i for i, b in enumerate(bars)}
    br = day2i.get(e.get("break_day")); sg = day2i.get(e.get("sig_day"))
    if br is None or sg is None or br <= 0 or sg <= br:
        return None
    plat = bars[max(0, br - 12):br]
    if not plat:
        return None
    high = max(x["high"] for x in plat)
    pit = min(x["low"] for x in bars[br:sg + 1])
    return round((1 - pit / high) * 100, 2) if high > 0 else None


# 破位质量分(2026-12-15): 破位彻底度0-6分,提示日可见无前视。
# 全市场回测: 质量>=5分 5日胜率60%/牛股率8.8% vs 全体47%/3%;
# 仅作标注,不改评分不改排序(加分会稀释Top6牛股赔率,见回测报告)。
def quality_score(bars, e):
    """破位彻底度: 破位幅度(0-2)+坑深(0-2)+磨底时长(0-1)+绝望一跌(0-1)。"""
    day2i = {b["day"]: i for i, b in enumerate(bars)}
    br = day2i.get(e.get("break_day")); sg = day2i.get(e.get("sig_day"))
    S = e.get("support")
    if br is None or sg is None or not S or S <= 0 or br >= sg:
        return 0
    q = 0
    # 破位幅度: 破位日收盘跌破支撑S的幅度
    if br < len(bars):
        bd = (S - bars[br]["close"]) / S * 100
        q += 2 if bd >= 10 else (1 if bd >= 5 else 0)
    # 坑深: 复用pit_depth
    pit = pit_depth(bars, e)
    if pit is not None:
        q += 2 if pit >= 30 else (1 if pit >= 20 else 0)
    # 磨底时长: 破位→收复间隔
    gap = e.get("break_to_sig") or 0
    q += 1 if gap >= 8 else 0
    # 绝望一跌v3: 破位日前5日~收复日任一日大阴/深跌(日联3-23型)
    for j in range(max(1, br - 5), sg + 1):
        if j >= len(bars) or j < 1:
            continue
        b = bars[j]; prev = bars[j - 1]["close"]
        if (b["close"] / prev - 1) * 100 <= -6 or (b["close"] - b["open"]) / b["open"] * 100 <= -5:
            q += 1
            break
    return q


def high_elastic_filter(cands, bars_map):
    """从候选事件里筛高弹性票（提示日当天可见，无前视）。返回带pit的清单。"""
    out = []
    for e in cands:
        upper, body, chg = e.get("upper"), e.get("body"), e.get("sig_chg")
        if upper is None or body is None or chg is None:
            continue
        if upper > HE_CFG["UPPER_MAX"] or body < HE_CFG["BODY_MIN"] or chg < HE_CFG["CHG_MIN"]:
            continue
        bars = bars_map.get(e.get("code"))
        if not bars:
            continue
        pit = pit_depth(bars, e)
        if pit is None or pit < HE_CFG["PIT_MIN"]:
            continue
        row = dict(e); row["pit"] = pit
        out.append(row)
    return out


# ======================== 三维上下文（大盘/行业/消息面）========================
# 2026-12-08 用户课题：推荐前需分析大盘、行业联动、消息面资金关注。
# 方案A：仅作推送文字说明（不改评分/排序）。全部取提示日当天收盘可见数据，非马后炮。
def fetch_stock_news(code, day, max_n=2):
    """抓新浪个股新闻，返回提示日当天的 (时间,标题) 列表(最多max_n条) + 当天总条数。
    失败静默返回 ([], 0)，绝不影响推送主流程。

    2026-12-16 用户定：统一流水线离线运行，消息面一律不联网（只影响推送文字，
    不参与评分/排序），避免每只票串行请求把运行拖慢。
    """
    if os.environ.get("COMMON_OFFLINE") == "1":
        return [], 0
    import urllib.request
    import html as _html
    try:
        url = "https://vip.stock.finance.sina.com.cn/corp/go.php/vCB_AllNewsStock/symbol/%s.phtml" % code
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                   "Referer": "https://finance.sina.com.cn"})
        raw = urllib.request.urlopen(req, timeout=8).read()
        s = raw.decode("gbk", "ignore").replace("&nbsp;", " ")
        pat = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s*<a[^>]*>(.*?)</a>", re.S)
        items = []
        for m in pat.finditer(s):
            d, t, ti = m.group(1), m.group(2), _html.unescape(re.sub(r"<[^>]+>", "", m.group(3))).strip()
            items.append((d, t, ti))
        same = [x for x in items if x[0] == day]
        return [(t, ti) for d, t, ti in same[:max_n]], len(same)
    except Exception as ex:
        log("新闻抓取 %s 失败(%s)，消息面跳过" % (code, type(ex).__name__))
        return [], 0


def _mkt_desc(chg):
    """大盘涨跌幅→定性描述。"""
    if chg is None:
        return "大盘数据缺失"
    if chg >= 1.5:
        return "大盘大涨%+.1f%%(强势)" % chg
    if chg >= 0:
        return "大盘小涨%+.1f%%" % chg
    if chg >= -2:
        return "大盘小跌%+.1f%%" % chg
    return "大盘大跌%+.1f%%(弱势)" % chg


def _sector_desc(zt_count):
    """涨停家数→行业联动/赚钱效应描述。"""
    if zt_count is None:
        return "涨停数据缺失"
    if zt_count >= 100:
        return "涨停潮%d家(赚钱效应强)" % zt_count
    if zt_count >= 70:
        return "涨停%d家(板块活跃)" % zt_count
    if zt_count >= 40:
        return "涨停%d家(情绪一般)" % zt_count
    return "涨停仅%d家(情绪清淡)" % zt_count


def build_context_note(e, idx_chg, limitup_by_day, fetch_news=True):
    """生成一只票的三维上下文说明(文字)。返回 str，失败返回空串。
    大盘：按个股板块指数提示日涨幅；行业：提示日全市场涨停家数；消息面：提示日当天新闻标题。"""
    day = e.get("sig_day")
    parts = []
    # ① 大盘环境
    mk = None
    if idx_chg:
        mk = idx_chg.get(_board_key(e.get("code", "")), {}).get(day)
    parts.append(_mkt_desc(mk))
    # ② 行业联动
    zt = limitup_by_day.get(day) if limitup_by_day else None
    parts.append(_sector_desc(zt))
    # ③ 消息面（仅当日提示票抓取，控制请求数）
    if fetch_news and day:
        news, total = fetch_stock_news(e.get("code", ""), day)
        if total >= 3:
            parts.append("消息面密集%d条(留意利空兑现)" % total)
        if news:
            parts.append("消息面：" + "；".join(ti[:26] for t, ti in news))
        else:
            parts.append("消息面：当日无个股新闻")
    return " ｜ ".join(parts)


# ============================ 形态检测 ============================
def _support(win):
    """从一段 K 线窗口识别「多触点水平支撑地板」。返回 (S, 是否有效)。
    要求：窗口振幅 <= RANGE_MAX（真横盘）且 low 在地板 [S*0.98,S*1.03] 触点数 >= TOUCH_MIN，
    且有一定天数曾在地板上方 10% 以上成交（区分纯单触底 / 阴跌）。"""
    RANGE_MAX = CONST["RANGE_MAX"]; TOUCH_MIN = CONST["TOUCH_MIN"]
    lows = [x["low"] for x in win]; highs = [x["high"] for x in win]
    lo_all = min(lows); hi_all = max(highs); mid = (lo_all + hi_all) / 2
    if mid <= 0 or (hi_all - lo_all) / mid > RANGE_MAX:
        return None, False
    best = None; bestcnt = 0
    for k in range(0, 26):
        cand = lo_all + (hi_all - lo_all) * 0.02 * k
        if cand > lo_all + (hi_all - lo_all) * 0.55:
            break
        cnt = sum(1 for x in win if cand * 0.98 <= x["low"] <= cand * 1.03)
        if cnt > bestcnt:
            bestcnt = cnt; best = cand
    if best is None or bestcnt < TOUCH_MIN:
        return None, False
    # above约束已移除（2026-11-27 用户定稿）：原"高于地板10%的天数≥5%"会误杀凯众式
    # 标准窄幅平台。全市场验证准确率/收益率基本不变，新增信号交给评分系统按质量排序。
    return best, True

def _limit_pct(code, name=""):
    """按板块返回涨跌停幅度（用于封板涨停识别）。"""
    s = (code or "").lower()
    if "st" in (name or "").lower(): return 0.05
    if s.startswith("bj"): return 0.30
    if s.startswith("sh688") or s.startswith("sz30"): return 0.20
    return 0.10


def _gap_limit_pct(code, name=""):
    """低开日「是否收跌停」判定专用（2026-12-25）。

    样本池代码是裸 6 位（300812/688386），_limit_pct 只认带前缀写法，
    会把创业板/科创板当成主板 10% 而误杀 -10%~-19% 的正常低开。
    这里单独按裸代码识别板块；不复用 _limit_pct，避免改动既有「封板」评分行为。
    """
    d = "".join(ch for ch in str(code or "") if ch.isdigit())
    if "st" in (name or "").lower(): return 0.05
    if str(code or "").lower().startswith("bj") or d.startswith(("4", "8")) or d.startswith("920"):
        return 0.30
    if d.startswith(("688", "689", "30")): return 0.20
    return 0.10

def _is_sealed(bars, idx, code, name=""):
    """判定该日是否「封板涨停」：收盘==当日最高 且 涨幅达该板块涨停阈值×0.98。"""
    if idx < 1 or idx >= len(bars): return False
    bar = bars[idx]
    prev = bars[idx-1]["close"]
    if prev <= 0 or bar["close"] <= 0: return False
    chg = bar["close"]/prev - 1
    return abs(bar["close"]-bar["high"]) < 1e-6 and chg >= _limit_pct(code,name)*0.98

def detect(bars, const=None, code=None, name=""):
    """返回该股票所有「假破位+收复」事件。events 含支撑/破位日/信号日/量比/各周期收益/距今。
    code/name 仅用于识别封板涨停（评分卡折价因子）；不传则 sealed=False，不影响其余检测。"""
    c = const or CONST
    WIN = c["WIN"]; RANGE_MAX = c["RANGE_MAX"]; TOUCH_MIN = c["TOUCH_MIN"]
    BREAK_PCT = c["BREAK_PCT"]; RECLAIM_WIN = c["RECLAIM_WIN"]; RECLAIM_PCT = c["RECLAIM_PCT"]
    MAX_GAP = c["MAX_GAP"]; RECLAIM_BODY_MIN = c["RECLAIM_BODY_MIN"]; RECLAIM_UPPER_MAX = c["RECLAIM_UPPER_MAX"]
    # 暴跌V反硬过滤参数
    VREV_PRE3_MAX = c.get("VREV_PRE3_MAX", -0.09)
    VREV_BODY_MAX = c.get("VREV_BODY_MAX", -0.06)
    VREV_NEWLOW_WIN = c.get("VREV_NEWLOW_WIN", 5)
    if len(bars) < WIN + 20:
        return []
    N = len(bars)
    events = []
    t = WIN
    # 2026-12-16 修复：原上限 N-13 使信号系统性滞后最少13日(全市场age=13占820个,age=0为0)，
    # 与「只推age==0当天新信号」矛盾,导致追高。放宽到末根,允许当天收复当日识别。
    # 支撑锚定 bars[break_idx-WIN:break_idx] 自带历史边界,不需额外尾部留白。
    while t < N:
        win = bars[t - WIN:t]
        lows = [x["low"] for x in win]; highs = [x["high"] for x in win]
        lo_all = min(lows); hi_all = max(highs); mid = (lo_all + hi_all) / 2
        if mid <= 0 or (hi_all - lo_all) / mid > RANGE_MAX:
            t += 1; continue
        # 多触点水平支撑：在区间下半部扫描，统计 low 落在 [S*0.98, S*1.03] 的天数
        best = None; bestcnt = 0
        for k in range(0, 26):
            cand = lo_all + (hi_all - lo_all) * 0.02 * k
            if cand > lo_all + (hi_all - lo_all) * 0.55:
                break
            cnt = sum(1 for x in win if cand * 0.98 <= x["low"] <= cand * 1.03)
            if cnt > bestcnt:
                bestcnt = cnt; best = cand
        if best is None or bestcnt < TOUCH_MIN:
            t += 1; continue
        S0 = best
        # 破位（扫描放宽到末根：收复本就能扫到末根，故破位也应允许扫到最近，
        #        以支持「刚发生且已收复」的近期信号，如破位后 2 日即回）
        break_idx = None
        for i in range(t, min(t + 15, N)):
            if bars[i]["close"] < S0 * BREAK_PCT:
                break_idx = i; break
        if break_idx is None:
            t += 1; continue
        # ── 用「破位之前的窗口」重新锚定支撑（核心修复：杜绝破位后大涨污染振幅）──
        S, ok = _support(bars[break_idx - WIN:break_idx])
        if not ok:
            t = break_idx + 1; continue
        if not (bars[break_idx]["close"] < S * BREAK_PCT):
            t = break_idx + 1; continue
        # ── 破位动作校验 ──
        # 破位日必须真有「向下刺破支撑」的动作：阴线跌破 或 下影刺破，二者居一即可（非单一形态）。
        #   阴线跌破: close<open 且 close<S*0.98
        #   下影刺破: low<S*0.98 且 下影/实体>=2%（盘中砸穿支撑后拉回）
        # 若扫描起点落在破位区间内部的一根反弹阳线上（如长虹美菱11-02：阳线+2.6%、下影仅0.5%，
        # 全天在支撑下方横盘），它并无破位动作 → 向前回溯到最近一根真正有破位动作的日，
        # 用真实破位日重算间隔，杜绝「阳线混入把间隔缩短、卡 MAX_GAP 上限过关」。
        # 注意：只改 real_break（用于间隔/形态），保留 break_idx 用于外层 t 推进，避免 t 回退死循环。
        def _break_action(idx):
            bar = bars[idx]; body = min(bar["open"], bar["close"])
            lsh = (body - bar["low"]) / body if body > 0 else 0.0
            yin = bar["close"] < bar["open"] and bar["close"] < S * BREAK_PCT
            shadow = bar["low"] < S * BREAK_PCT and lsh >= 0.02
            return yin or shadow
        real_break = break_idx
        if not _break_action(break_idx):
            back = None
            for j in range(break_idx - 1, max(-1, break_idx - 15), -1):
                if bars[j]["close"] < S * BREAK_PCT and _break_action(j):
                    back = j; break
            if back is None:
                t = break_idx + 1; continue
            real_break = back
        # 收复（可到末根，以支持「刚收复」的当日信号）
        reclaim_idx = None
        for i in range(break_idx + 1, min(break_idx + RECLAIM_WIN + 1, N)):
            if bars[i]["close"] >= S * RECLAIM_PCT:
                reclaim_idx = i; break
        if reclaim_idx is None:
            t = break_idx + 1; continue
        # ── 启动阳线前置（2026-11-26 核心修复）──
        # 用户定义：收复日 = 破位后「放量启动长阳」当天，而非收盘勉强站上高支撑的次阳。
        # 旧逻辑用 S(破位前50根高位支撑, 如超越19.11)卡"收盘>=S"，把超越11-11(+10.8%真启动阳)
        # 漏掉、错判成11-12(+3.77%次阳)。修复：在 real_break~reclaim_idx 区间内，
        # 找实体≥START_BODY_MIN 的阳线中实体最大者作真收复日(启动阳)。
        # 验证：超越→11-11、均普→10-20、仁信→11-04、星源/大西洋→11-24、幸福→11-02，均不误杀。
        START_BODY_MIN = c.get("START_BODY_MIN", 0.05)
        best_sig = reclaim_idx
        for k in range(real_break, reclaim_idx + 1):
            bk = bars[k]
            bk_body = (bk["close"] - bk["open"]) / bk["open"] if bk["open"] > 0 else 0
            if bk_body >= START_BODY_MIN:
                cur_body = (bars[best_sig]["close"] - bars[best_sig]["open"]) / bars[best_sig]["open"]
                if bk_body > cur_body:
                    best_sig = k
        reclaim_idx = best_sig
        # 破位→收复间隔硬上限：不得大于 MAX_GAP 个交易日（≈两周内必须回来）
        # 破位→收复间隔硬上限：用 real_break（真实破位日）算，杜绝阳线误标缩短间隔卡上限
        gap = reclaim_idx - real_break
        if gap > MAX_GAP:
            t = break_idx + 1; continue
        sig = reclaim_idx; sig_close = bars[sig]["close"]
        # 收复日形态质量：必须「实体长阳 + 上影短」，排除小短线/十字/阴线/长上引冲高回落假收复
        rb = bars[sig]
        rb_open, rb_close, rb_high, rb_low = rb["open"], rb["close"], rb["high"], rb["low"]
        rb_body = rb_close - rb_open
        rb_rng = rb_high - rb_low
        rb_up = rb_high - max(rb_open, rb_close)      # 上影长度
        if rb_rng <= 0 or rb_open <= 0:
            t += 1; continue
        if rb_body / rb_open < RECLAIM_BODY_MIN:       # 实体不够长（小短线/十字/阴线收复）
            t += 1; continue
        if rb_up / rb_rng > RECLAIM_UPPER_MAX:         # 上影过长（冲高回落假收复）
            t += 1; continue
        # 2026-12-14: 移除FIB失效线过滤——用收复后5日数据判定属未来函数,实盘当日无法获知,违背严格无前视口径。
        # ── 暴跌V反硬过滤（收复前无缩量/无企稳的连续暴跌深V反抽）──
        # 用收复日之前已知的数据判定，三条件同时成立即剔除：
        #   ① 收复前3日累计跌幅 ≤ -9%   : close[sig-1]/close[sig-3]-1
        #   ② 收复前1日(末日)实体 ≤ -6%  : close[sig-1]/open[sig-1]-1
        #   ③ 末日收盘创近5日新低        : close[sig-1] <= min(close[sig-6:sig-1])
        # 全局回溯（2026-01起，3740候选）：严格阈值剔39只、黄金四样本误伤0。
        # 数据不足（sig<6）时不触发该过滤，仅靠其余条件判定。
        if sig >= 6:
            last = bars[sig - 1]
            pre3 = last["close"] / bars[sig - 3]["close"] - 1
            body = last["close"] / last["open"] - 1
            prior5 = [bars[j]["close"] for j in range(sig - 1 - VREV_NEWLOW_WIN, sig - 1)]
            newlow = last["close"] <= min(prior5) if prior5 else False
            if pre3 <= VREV_PRE3_MAX and body <= VREV_BODY_MAX and newlow:
                t = max(sig + 1, break_idx + 1); continue
        avgvol = sum(x["volume"] for x in win[-20:]) / 20
        def ret(n):
            j = min(sig + n, N - 1)
            return (bars[j]["close"] / sig_close - 1) if j > sig else None
        def peak(n):
            seg = bars[sig + 1:sig + n + 1]
            return (max(x["high"] for x in seg) / sig_close - 1) if seg else None
        def dd(n):
            seg = bars[sig + 1:sig + n + 1]
            return (min(x["low"] for x in seg) / sig_close - 1) if seg else None
        age = (N - 1) - sig   # 距最新交易日多少个交易日
        # ── 二次确认（二次提示点）── 收复后 1~WIN 交易日内出现「收涨≥UP + 放量」确认K线
        second_confirm = None
        sc_win = c.get("SECOND_CONFIRM_WIN", 5)
        sc_up = c.get("SECOND_CONFIRM_UP", 0.03)
        sc_vol = c.get("SECOND_CONFIRM_VOL", 1.2)
        for j in range(sig + 1, min(sig + 1 + sc_win, N)):
            cj = bars[j]
            chg = cj["close"] / bars[j - 1]["close"] - 1 if j > 0 else 0
            vol_ok = (cj["volume"] >= bars[sig]["volume"]) or (avgvol and cj["volume"] >= avgvol * sc_vol)
            if chg >= sc_up and vol_ok:
                second_confirm = {
                    "day": cj["day"], "gap": j - sig,
                    "chg": round(chg, 4),
                    "vol_ratio": round(cj["volume"] / avgvol, 2) if avgvol else None,
                    "sc_age": (N - 1) - j,   # 确认日距最新交易日数（时效判断用）
                }
                break
        op = op_plan(bars, sig)   # 操作策略（管三天）
        # 提示日涨幅%（相对前一日收盘）——跟风补涨识别用：excess = 此值 - 当日大盘涨幅
        sig_chg = round((bars[sig]["close"] / bars[sig - 1]["close"] - 1) * 100, 2) if sig > 0 else None
        events.append({
            "support": round(S, 2), "break_day": bars[real_break]["day"],
            "sig_day": bars[sig]["day"], "sig_close": round(sig_close, 2), "age": age,
            "sig_chg": sig_chg,   # 提示日涨幅%（2026-12-07 超额降权用）
            "break_to_sig": gap,
            "vol_ratio": round(bars[sig]["volume"] / avgvol, 2) if avgvol else None,
            "body": round(rb_body / rb_open * 100, 2),       # 收复日实体%（v2评分卡用）
            "upper": round(rb_up / rb_open * 100, 2),        # 收复日上影%（v2评分卡用）
            "sealed": _is_sealed(bars, sig, code, name),      # 提示日封板涨停（v3评分折价用）
            "r5": ret(5), "r10": ret(10), "r20": ret(20),
            "peak10": peak(10), "peak20": peak(20), "dd20": dd(20),
            "op": op, "hold3_ret": op.get("hold3_ret"),
            "second_confirm": second_confirm,
        })
        t = max(sig + 1, break_idx + 1)   # 步进越过收复日：避免同一结构里相邻破位日重复映射同一收复（消重），又不漏后续独立破位
    return events


def _confirm_feats(bars, t):
    """计算 T+1~T+3 的开盘跳空、上下影线、成交量与振幅特征（收益率%/倍数）。"""
    out = {}
    for k in (1, 2, 3):
        j = t + k
        prev_c = float(bars[j - 1]["close"]); pv = float(bars[j - 1]["volume"])
        o, h, l, c, v = (float(bars[j]["open"]), float(bars[j]["high"]),
                         float(bars[j]["low"]), float(bars[j]["close"]), float(bars[j]["volume"]))
        rng = max(h - l, 1e-9)
        out["gap%d" % k] = (o / prev_c - 1) * 100
        out["body%d" % k] = (c - o) / o * 100 if o > 0 else 0.0
        out["upper%d" % k] = (h - max(o, c)) / prev_c * 100
        out["lower%d" % k] = (min(o, c) - l) / prev_c * 100
        out["cl%d" % k] = (c - l) / rng if (h - l) > 1e-9 else (1.0 if c >= h else 0.0)
        out["amp%d" % k] = (h - l) / prev_c * 100
        out["vr%d" % k] = v / pv if pv > 0 else 0.0
    return out


def detect_confirmed(bars, code="", name="", s_idx=None, events=None, cp=None):
    """破位3日确认提示：b[s_idx] 为确认日 S，要求 T=s_idx-3 是旧版detect()收复日，
    且 T+1~T+3 形态满足 CONFIRM_PARAMS 六分支之一。返回新提示日(S)事件 dict 或 None。
    events 可传入主流程已算好的原始 detect() 事件，避免重复扫描；不传则实时因果计算。"""
    cp = cp or CONFIRM_PARAMS
    if s_idx is None:
        s_idx = len(bars) - 1
    lag = cp.get("lag_days", 3)
    t = s_idx - lag
    n = len(bars)
    if t < 60 or s_idx >= n or s_idx < lag:
        return None
    if events is None:
        # 因果口径：确认日 S 收盘时只使用截至 S 的数据（部分收复事件需到 S 才成形）
        events = detect(bars[:s_idx + 1], code=code, name=name)
    tday = bars[t]["day"]
    base = next((e for e in events if e.get("sig_day") == tday), None)
    if base is None:
        return None
    f = _confirm_feats(bars, t)
    bt_sig = base.get("break_to_sig")
    sig_chg = (bars[t]["close"] / bars[t - 1]["close"] - 1) * 100 if t > 0 and bars[t - 1]["close"] > 0 else 0.0
    brs = []
    if (f["body2"] <= cp["GW_body2_max"] and (base.get("body") or 0) >= cp["GW_bodyT_min"]
            and (f["lower3"] >= cp["GW_lower3_min"] or f["upper1"] >= cp["GW_upper1_min"])):
        brs.append("GW")
    if f["upper1"] >= cp["GB_upper1_min"] and f["cl3"] >= cp["GB_cl3_min"] and f["vr3"] >= cp["GB_vr3_min"]:
        brs.append("GB")
    if f["body2"] >= cp["GC_body2_min"] and f["gap3"] >= cp["GC_gap3_min"] and f["body3"] >= cp["GC_body3_min"]:
        brs.append("GC")
    if f["vr1"] <= cp["GE_vr1_max"] and f["body3"] >= cp["GE_body3_min"] and sig_chg >= cp["GE_sig_chg_min"]:
        brs.append("GE")
    if f["amp1"] <= cp["P5_amp1_max"] and isinstance(bt_sig, int) and bt_sig <= cp["P5_break_to_sig_max"]:
        brs.append("P5")
    if not brs:
        return None
    s_day = bars[s_idx]["day"]
    out = dict(base)
    out.update(dict(
        sig_day=s_day, sig_close=round(float(bars[s_idx]["close"]), 2),
        age=0, sig_chg=round(float(sig_chg), 2),
        conf_T=tday, conf_S=s_day, conf_branch="+".join(brs), conf_branches=brs,
        conf_gap1=round(f["gap1"], 2), conf_gap2=round(f["gap2"], 2), conf_gap3=round(f["gap3"], 2),
        conf_body1=round(f["body1"], 2), conf_body2=round(f["body2"], 2), conf_body3=round(f["body3"], 2),
        conf_upper1=round(f["upper1"], 2), conf_upper3=round(f["upper3"], 2),
        conf_lower2=round(f["lower2"], 2), conf_lower3=round(f["lower3"], 2),
        conf_cl1=round(f["cl1"], 3), conf_cl2=round(f["cl2"], 3), conf_cl3=round(f["cl3"], 3),
        conf_amp1=round(f["amp1"], 2), conf_amp2=round(f["amp2"], 2), conf_amp3=round(f["amp3"], 2),
        conf_vr1=round(f["vr1"], 2), conf_vr2=round(f["vr2"], 2), conf_vr3=round(f["vr3"], 2),
        r5=None, r10=None, r20=None, peak10=None, peak20=None, dd20=None, hold3_ret=None,
    ))
    out["op"] = op_plan(bars, s_idx)
    return out


def score(e):
    """展示用评分（2026-12-18 严格无前视净化）：只使用提示日当天收盘可见的字段。

    移除的历史未来函数（曾用于本函数，实盘当日拿不到）：
      · peak20（收复后20日峰值）——未来收益；
      · op.vol_ratio_buy（T+1/T+2 买点量比）——提示日尚未发生；
      · second_confirm（收复后确认阳线）——提示日尚未发生。
    本函数仅用于台账/CSV 展示字段；实际选股排序始终用 score_v2()（本就干净）。
    保留维度：age(距今交易日) + 收复日量比 + 破位→收复间隔，均为提示日可见。
    """
    s = 0
    s += max(0, 6 - e["age"]) * 3                 # 越近期越高（展示时点可见）
    if e.get("vol_ratio") is not None:
        if e["vol_ratio"] >= 1.2: s += 4          # 收复日放量长阳（提示日可见）
        if e["vol_ratio"] < 1.0:  s += 1          # 缩量收复也认可（弱加分，避免误杀）
    g = e.get("break_to_sig")
    if isinstance(g, int):
        s += max(0, 10 - g) * 1   # 破位→收复间隔越短越优（提示日可见）
    return s

# ── v3 评分卡（2026-12-02 定稿：改用「次日开盘买入5日收益」为标尺 + 涨停折价）──
# 用户归因发现：提示日封板涨停股次日高开回落，实盘收益反而更差（2026全市场：
# 封板组次日开盘买5日 3.65%/胜率61.5%，非封板 4.34%/胜率77.2%）。
# 故把标尺从「提示日收盘买入」换成可成交的「次日开盘买入」，重新对四特征分档定分，
# 并对封板涨停加 -2 折价。时间外验证：上/下半年五档均单调递增，无过拟合。
SCORE_V2_CARD = {
    "GAP_EDGES": [0, 2, 4, 7, 11, 100],   "GAP_PTS": [2, 2, 3, 3, 4],  # 2026-12-10改: 间隔越长牛股率越高(0-2天5.1%→7-10天8.7%),翻转原方向
    "VOL_EDGES": [0, 0.7, 1.0, 1.5, 2.5, 4, 100], "VOL_PTS": [3, 3, 3, 3, 2, 2],
    "BODY_EDGES": [0, 3, 6, 9, 13, 100],  "BODY_PTS": [0, 2, 3, 4, 5],  # 2026-12-10改: 大实体拉开档次(3-6%牛股率4%→12%+12.9%),原3~12%全3分抹平牛股
    "UPPER_EDGES": [0, 0.01, 3, 8, 15, 100], "UPPER_PTS": [2, 3, 4, 0, 0],
    "LIMITUP_DISCOUNT": 2,   # 提示日封板涨停扣2分（次日高开回落折价）
    # 2026-12-07 新增：提示日「超额收益」惩罚（跟风补涨识别）。
    # 用户洞察：风光股份这类跟风股，龙头涨透后补涨，龙头一跌即一泻千里。
    # 5055信号回测：提示日超额越高，次日开盘买5日胜率越低(75.5%→56.6%)、亏损概率越高(23.7%→43.4%)。
    # 但高超额组强票占比不低(35%)，故只降权不剔除（A方案，用户12-7定）。
    "EXCESS_EDGES": [0, 5, 8, 12, 100],   # 提示日超额%(个股涨幅-大盘涨幅)
    # 2026-12-07 用户定: 超额8~12由2→3、12+由3→4（严格口径: 超额8~12胜率68.8%/12+胜率59.3%,
    #   亏损>3%占比14.2%/24.2%, 明显差于0~5的82.1%/1.5%; 原扣分力度不足）
    "EXCESS_PTS": [0, 1, 3, 4],
    # 2026-12-07 新增: 板块强势日跟风降权（用户诉求: 风光12-3化工涨停潮只涨9.22%未封板=跟风弱票）。
    #   判定(提示日当天收盘可见, 非马后炮): 涨停潮日(全市场涨停>=70) + 涨幅8%~9.8%冲高未封板
    #   + 超额>=8%。额外扣2分。注: 历史统计该组胜率77%不算差, 属风控性规则而非收益优化,
    #   目的是把"板块给了风口却没封板的跟风票"在当日提示里降权, 不进前列。
    "SECTOR_HOT_MIN": 70,        # 板块强势日: 提示日全市场涨停家数下限(12-3化工涨停潮日全市场78家,取70可覆盖)
    "FOLLOW_SELF_LO": 8.0,       # 跟风票涨幅下限%(冲高)
    "FOLLOW_SELF_HI": 9.8,       # 跟风票涨幅上限%(未封板; >=9.8视为封板走LIMITUP_DISCOUNT)
    "FOLLOW_EXCESS_MIN": 8.0,    # 跟风票超额下限%
    "FOLLOW_PENALTY": 2,         # 板块强势日跟风额外扣分
}

def _band(v, edges, pts):
    for i in range(len(pts)):
        if v < edges[i + 1]:
            return pts[i]
    return pts[-1]

def score_v2(e):
    """v3评分卡：gap + 量比 + 实体% + 上影%，封板涨停折价（标尺=次日开盘买5日收益）。"""
    c = SCORE_V2_CARD
    s = (_band(e.get("break_to_sig") or 0, c["GAP_EDGES"], c["GAP_PTS"])
         + _band(e.get("vol_ratio") or 0, c["VOL_EDGES"], c["VOL_PTS"])
         + _band(e.get("body") or 0, c["BODY_EDGES"], c["BODY_PTS"])
         + _band(e.get("upper") if e.get("upper") is not None else 99, c["UPPER_EDGES"], c["UPPER_PTS"]))
    if e.get("sealed"):
        s -= c.get("LIMITUP_DISCOUNT", 0)
    # 跟风补涨降权：提示日超额(个股涨幅-大盘涨幅)越高扣分越多。
    # excess 由调用方在主循环注入（需大盘指数映射）；无大盘数据时跳过，不影响原有评分。
    ex = e.get("excess")
    if ex is not None:
        s -= _band(ex, c["EXCESS_EDGES"], c["EXCESS_PTS"])
    # 板块强势日跟风降权: 涨停潮日冲高未封板且超额高的跟风票额外扣分。
    # sector_follow 由 inject_excess 在主循环注入（依赖当日涨停家数统计，当天收盘可见）。
    if e.get("sector_follow"):
        s -= c.get("FOLLOW_PENALTY", 0)
    return s


# ============================ 常山北明式「跳空低开洗盘」形态 ============================
# 2026-12-04 用户定稿修订（回溯 402 事件后，见 /workspace/跳空低开_后两日收益与胜率回溯_2026-12-03.md）：
#   模板（常山北明/好当家同款）：涨停放量 → 天量平台维持(不加速) → 大跳空低开缩量 → 回踩成本线双优区 → 反包 → 主升
#   推送规则：在【跳空低开当天】提示，作为微信第三段「破位重点」。
# 三条修订：
#   ① 窗口：低开搜索从"平台写死1~4日+第5日起找"改为"提示后1~12日"——原写法漏掉易天11-25(距提示日仅3日)。
#   ② 成本线：0~5% → -8%~+2% 双优区（402事件回溯：跌破组D1胜57.9%/贴线0~2%组D2胜51.6%，
#      而2~5%贴线档D2为-2.24%/胜37%、高悬>5%更差）。常山+1.13%/好当家+0.40%落在0~2%窄档。
#   ③ 同一波只认首次标准大跳空：窗口内若已有更早、跳空更深且同样贴线的低开日，则当日是二次低开，跳过。
#      （易天11-23破成本线-11.5%、12-01高悬+3.39%均非双优区；11-25跳空-13.21%贴-8%才是标准恐慌坑）
GAPDOWN_CFG = {
    "SIG_BODY_MIN": 8.0,     # 提示日实体%(涨停级)
    "SIG_VR_MIN": 2.0,       # 提示日放量倍数
    "PLAT_VR_MIN": 3.0,      # 平台期均量倍数下限
    "PLAT_FLOOR_MIN": 2.0,   # 平台期最小量倍数下限
    "PLAT_ACCEL_MAX": 1.25,  # 平台后段/前段均量上限(>则仍在放量,不算维持)
    "GAP_OPEN_MAX": -3.0,    # 低开开盘相对前收上限%
    "GAP_LOW_MAX": -6.0,     # 低开盘中最低相对前收上限%
    "SHRINK_RATIO": 0.92,    # 低开日量能/平台均量上限(<则缩量)
    "FLOOR_LO": -8.0,        # 低开日最低相对提示日收盘下限%(修订②: 跌破不超8%)
    "FLOOR_HI": 2.0,         # 低开日最低相对提示日收盘上限%(修订②: 高悬不超2%)
    "LOOKBACK": 12,          # 提示日后检索低开的窗口(交易日, 修订①: 原14)
    # 修订④(2026-12-07 用户拍板方案A): 承接痕迹硬过滤——排除先锋电子式一字跌停。
    #   常山式洗盘精髓="低开后被资金接住、盘中留承接痕迹"；一字跌停全天封死=无人接盘，
    #   数值上却完美伪装成洗盘(跳空深/极度缩量/贴成本线)。要求满足其一才认作洗盘：
    #   (a) 收盘较当日最低回升 >= REBOUND_MIN%（收盘>最低，盘中有人接）；
    #   (b) 当日振幅 >= AMP_MIN%（有盘中波动，非一字/封死）。
    "REBOUND_MIN": 0.5,      # 承接痕迹A: 收盘较最低回升下限%
    "AMP_MIN": 2.0,          # 承接痕迹B: 当日振幅下限%
    # 修订⑤(2026-12-25 用户定): 常山式平台 = 启动后「4 个交易日」高位横住，第 5 日才跳空低开；
    #   平台不足 4 日（启动后太快跳空）属冲高回落型，5 日以上转僵持，均剔除。
    #   三年回溯(2024-04~2026-12，剔除北交所，264事件)按平台天数：
    #   1日160只(61%) 3日-0.41%/胜36%；2日43只 +1.28%/53%；3日17只 -0.52%/44%；
    #   4日15只 +4.64%/53%（2026年9只 +10.58%/胜78%，近三月7只 +12.81%/71%）；5日+29只 -1.68%/48%。
    "PLAT_DAYS_MIN": 4,      # 平台=启动日之后、低开日之前，恰好4个交易日
    "PLAT_DAYS_MAX": 4,
    "LIMITDOWN_BLOCK": True, # 低开日不得收跌停（跌停封死=无人承接，非洗盘）
}


def detect_gapdown_washout(bars, code="", name="", events=None):
    """检测【当日刚发生大跳空低开】且符合常山北明式形态的票。
    返回 dict 或 None。只认最新一根K线=低开日，避免事后追认。

    2026-12-04 三条修订（402事件回溯后）：
      ① 低开搜索窗口改为"提示后1~12日"，不再写死"平台1~4日+第5日起"。
      ② 成本线 0~5% → -8%~+2% 双优区。
      ③ 同一波只认首次标准大跳空（窗口内有更早更深且贴线的低开则跳过）。
    2026-12-25 修订⑤：平台天数锁 4 日 + 低开日不得收跌停，
      只认「启动强→高位横住4个交易日→第5日跳空低开未跌停」常山式，剔除冲高回落型。
    events: 可选，主循环已算好的 detect() 事件，复用避免末端扫描上限导致末端提示日漏检。"""
    cfg = GAPDOWN_CFG
    n = len(bars)
    if n < 30:
        return None
    gi = n - 1  # 当日=低开日
    gd = bars[gi]
    prev = bars[gi - 1]
    # 条件3: 当日大跳空低开
    op_gap = (gd["open"] / prev["close"] - 1) * 100
    low_gap = (gd["low"] / prev["close"] - 1) * 100
    if op_gap > cfg["GAP_OPEN_MAX"] or low_gap > cfg["GAP_LOW_MAX"]:
        return None

    # 修订④(2026-12-07 方案A): 承接痕迹硬过滤。一字跌停(开=高=低=收、封死)无盘中承接，
    #   与常山式洗盘本质相反，必须在锚定事件前直接排除，否则会被当成"缩量回踩成本线"。
    rebound = (gd["close"] / gd["low"] - 1) * 100 if gd["low"] > 0 else 0.0   # 收盘较最低回升%
    amplitude = (gd["high"] - gd["low"]) / prev["close"] * 100 if prev["close"] > 0 else 0.0  # 当日振幅%
    if not (rebound >= cfg["REBOUND_MIN"] or amplitude >= cfg["AMP_MIN"]):
        return None
    # 修订⑤: 低开日不得以跌停收盘（跌停封死=无人承接；用户要求"没有直接跌停"）
    if cfg.get("LIMITDOWN_BLOCK", True):
        lim = _gap_limit_pct(code, name)
        if gd["close"] / prev["close"] - 1 <= -lim + 0.002:
            return None

    # 修订①: 提示日锚点改用 detect() 的破位收复日(sig_day)，而非自遍历涨停日——
    #   避免把上涨中继的小阳线(易天11-27/鼎龙11-23)误当提示日；窗口上界放宽到 gi-1，
    #   允许易天式"提示后第3日即低开"。回溯脚本用的也是 detect 的 sig_day，口径一致。
    if events is None:
        events = detect(bars, code=code, name=name)
    day2i = {b["day"]: i for i, b in enumerate(bars)}
    found = None
    eps = 1e-6  # 浮点容差: -8.0000001 视为 -8.0，避免易天11-25被边界误杀
    for e in events:
        si = day2i.get(e["sig_day"])
        if si is None or not (gi - cfg["LOOKBACK"] <= si <= gi - 1):
            continue
        sig = bars[si]
        v20 = sum(b["volume"] for b in bars[si - 20:si]) / 20 if si >= 20 else 0
        if v20 <= 0:
            continue
        vr = sig["volume"] / v20
        body = (sig["close"] - sig["open"]) / sig["open"] * 100 if sig["open"] > 0 else 0
        if body < cfg["SIG_BODY_MIN"] or vr < cfg["SIG_VR_MIN"]:
            continue
        # 条件2: 平台期 = 启动日次日至低开前一日(弹性, 至少1日)
        plat = bars[si + 1:gi]
        if not plat:
            continue
        # 修订⑤: 平台天数窗口——常山式=启动后高位横住4个交易日，第5日才跳空
        if not (cfg["PLAT_DAYS_MIN"] <= len(plat) <= cfg["PLAT_DAYS_MAX"]):
            continue
        plat_vr = [b["volume"] / v20 for b in plat]
        plat_avg = sum(plat_vr) / len(plat_vr)
        plat_min = min(plat_vr)
        if len(plat) >= 3:
            if plat_avg < cfg["PLAT_VR_MIN"] or plat_min < cfg["PLAT_FLOOR_MIN"]:
                continue
            if (plat_vr[-1] + plat_vr[-2]) / 2 > (plat_vr[0] + plat_vr[1]) / 2 * cfg["PLAT_ACCEL_MAX"]:
                continue
        # 条件4: 低开当日缩量
        gd_vr = gd["volume"] / v20
        if gd_vr >= plat_avg * cfg["SHRINK_RATIO"]:
            continue
        # 修订②: 成本线 -8%~+2% 双优区（带浮点容差）
        floor = (gd["low"] / sig["close"] - 1) * 100
        if not (cfg["FLOOR_LO"] - eps <= floor <= cfg["FLOOR_HI"] + eps):
            continue
        # 修订⑤: 平台最高仅作展示（"高位"程度），不再设硬上限
        plat_high = (max(b["high"] for b in plat) / sig["close"] - 1) * 100
        # 修订③: 同一波只认"最贴成本线"的那次标准大跳空——
        #   若窗口内存在更早的大跳空日，其 floor 同样在双优区且比今天更贴近 0，
        #   则今天是靠后的次级低开，跳过（常山11-23 -1.9% 不敌 11-25 +1.1% → 认11-25；
        #   易天11-23破线-11.5%/12-01高悬+3.4% 均不在双优区 → 只有11-25 -8%参与）。
        earlier_better = False
        for k in range(si + 1, gi):
            pk = bars[k - 1]["close"]
            b = bars[k]
            o = (b["open"] / pk - 1) * 100
            l = (b["low"] / pk - 1) * 100
            if o <= cfg["GAP_OPEN_MAX"] and l <= cfg["GAP_LOW_MAX"]:
                fk = (b["low"] / sig["close"] - 1) * 100
                if (cfg["FLOOR_LO"] - eps <= fk <= cfg["FLOOR_HI"] + eps
                        and abs(fk) < abs(floor) - eps):
                    earlier_better = True
                    break
        if earlier_better:
            continue
        found = {
            "code": code, "name": name, "sig_day": sig["day"], "gapdown_day": gd["day"],
            "sig_close": round(sig["close"], 2), "gap_open": round(op_gap, 2),
            "gap_low": round(low_gap, 2), "floor_pct": round(floor, 2),
            "plat_avg": round(plat_avg, 1), "gd_vr": round(gd_vr, 1),
            "plat_days": len(plat), "plat_high": round(plat_high, 1),   # 修订⑤
            "low": round(gd["low"], 2), "close": round(gd["close"], 2),
            "rebound": round(rebound, 2), "amplitude": round(amplitude, 2),  # 修订④承接痕迹
        }
        break
    return found


# ============================ 破位重点2「两日缩量横盘」形态 ============================
# 2026-12-18 用户定：以国机通用(600444，提示日2026-12-14)为黄金样本。
#   提示日(收复信号日)后跟踪两日(T+1/T+2)：
#     ① 两日收盘贴着提示日收盘价(±1.5%)、开盘±1%内，最高不超+5%、最低不破-3.5%；
#     ② 两日均带上下影线(占振幅≥5%)、实体≤2% —— 上下影线围绕提示日收盘价附近；
#     ③ 两日量能相对提示日缩量但缩幅不大(均≥65%)，且逐日温和等比递减(V2/V1≥0.80)；
#   第2日(T+2)收盘确认并告知，第3日(T+3)开盘买入。
#   2025+2026 两年全市场回溯(去重，118只)：T+3开盘买入
#     T+4收盘卖 均+1.62%/胜率65.8%(t=4.97)；T+5收盘卖 均+1.99%/胜率67.2%(t=4.45)；
#     分年 T+4：2025 均+1.31%/62.7%、2026 均+1.94%/69.0%，两年方向一致。
FOCUS2_CFG = {
    "C_CLOSE_MAX": 1.5,    # T+1/T+2 收盘相对提示日收盘 ±%
    "O_OPEN_MAX": 1.0,     # T+1/T+2 开盘相对提示日收盘 ±%
    "HIGH_MAX": 5.0,       # 两日最高不超提示日收盘 +%
    "LOW_MIN": -3.5,       # 两日最低不破提示日收盘 -%
    "BODY_MAX": 2.0,       # 两日实体 |%| 上限
    "SHADOW_MIN": 5.0,     # 上下影线占振幅下限(%)
    "V_RATIO_LO": 0.65,    # 两日量能/提示日量能 下限（缩量但整体缩小不大）
    "V_RATIO_HI": 1.0,     # 必须缩量（<提示日量能）
    "V2_V1_LO": 0.80,      # 逐日温和等比缩量下限（V2/V1<1）
}


def detect_watch_breakout(bars, code="", name="", events=None):
    """破位后续重点标识（达梦数据式·已破压力线，2027-01-01 用户确认落地）。

    仅标注、非买点。严格无前视：只在「最新一根K线正好是首次收盘站上压力线P」当日成立。
      1. detect() 破位收复日 T
      2. T+1~T+40 内首个放量突破日 X：量≥近20日均量×1.5、收阳、收盘>T后平台最高价
      3. 压力线 P = X 日最高价
      4. 首次收盘 > P 的日子 Y 若正好是今天(bars[-1])，返回重点观察标注
    回测口径：直接买5日-0.70%/41.6%，回踩不破买+0.54%/46.5%——仅作观察，跌破P即剔除。
    """
    n = len(bars)
    if n < 25:
        return None
    if events is None:
        events = detect(bars, code=code, name=name)
    if not events:
        return None
    last = n - 1
    # 取最近一个收复日T（避免旧事件重复标注），要求T在至少8天前
    Tset = {}
    for e in events:
        Tset[e.get("sig_day")] = e
    for Tday in sorted(Tset.keys(), reverse=True):
        ti = next((k for k, b in enumerate(bars) if b["day"] == Tday), None)
        if ti is None or ti < 20 or ti + 8 > last:
            continue
        # 找首个放量突破日 X（必须早于今天，才有压力线P）
        X = None
        for k in range(ti + 1, min(ti + 40, last)):
            seg = bars[ti + 1:k]
            if not seg:
                continue
            m = sorted(x["volume"] for x in bars[k - 20:k])[10] if k >= 20 else 0
            b = bars[k]
            if m > 0 and b["volume"] >= m * 1.5 and b["close"] > b["open"] and b["close"] > max(x["high"] for x in seg):
                X = k
                break
        if X is None:
            continue
        P = bars[X]["high"]
        # 找 X 后首个收盘 > P 的 Y；必须正好是今天
        for y in range(X + 1, last + 1):
            if bars[y]["close"] > P:
                if y != last:
                    break  # 已破压力线不是今天，不标注
                return dict(code=code, name=name, T=Tday, X=bars[X]["day"],
                            Y=bars[last]["day"], P=P, close=bars[last]["close"],
                            vol=bars[last]["volume"])
        # 若该T已有Y但未在今天，继续看更早的T
    return None


def detect_focus2(bars, code="", name="", events=None):
    """破位重点2：仅当「提示日后第2个交易日收盘」当日检查并确认（绝不使用未来数据）。

    只有最新一根K线 = T+2（第二跟踪日）、倒数第三根 = 提示日 sig_day 时成立。
    events: 主循环已算好的 detect() 事件，复用避免重复扫描。
    """
    cfg = FOCUS2_CFG
    n = len(bars)
    if n < 4:
        return None
    if events is None:
        events = detect(bars, code=code, name=name)
    sig_day = bars[-3]["day"]
    if not any(e.get("sig_day") == sig_day for e in events):
        return None
    sb, b1, b2 = bars[-3], bars[-2], bars[-1]
    sc, sv = sb["close"], sb["volume"]
    if sc <= 0 or sv <= 0 or b1["volume"] <= 0:
        return None

    def _rel(x):
        return (x / sc - 1) * 100

    c1, c2 = _rel(b1["close"]), _rel(b2["close"])
    o1, o2 = _rel(b1["open"]), _rel(b2["open"])
    h1, h2 = _rel(b1["high"]), _rel(b2["high"])
    l1, l2 = _rel(b1["low"]), _rel(b2["low"])
    body1 = (b1["close"] / b1["open"] - 1) * 100 if b1["open"] else 0.0
    body2 = (b2["close"] / b2["open"] - 1) * 100 if b2["open"] else 0.0

    def _shadow(b):
        rng = b["high"] - b["low"]
        if rng <= 0:
            return 0.0, 0.0
        up = (b["high"] - max(b["open"], b["close"])) / rng * 100
        lo = (min(b["open"], b["close"]) - b["low"]) / rng * 100
        return up, lo

    up1, lo1 = _shadow(b1)
    up2, lo2 = _shadow(b2)
    v1 = b1["volume"] / sv
    v2 = b2["volume"] / sv
    v2v1 = b2["volume"] / b1["volume"]
    if not (abs(c1) <= cfg["C_CLOSE_MAX"] and abs(c2) <= cfg["C_CLOSE_MAX"]):
        return None
    if not (abs(o1) <= cfg["O_OPEN_MAX"] and abs(o2) <= cfg["O_OPEN_MAX"]):
        return None
    if not (max(h1, h2) <= cfg["HIGH_MAX"] and min(l1, l2) >= cfg["LOW_MIN"]):
        return None
    if not (abs(body1) <= cfg["BODY_MAX"] and abs(body2) <= cfg["BODY_MAX"]):
        return None
    if min(up1, lo1, up2, lo2) < cfg["SHADOW_MIN"]:
        return None
    if not (cfg["V_RATIO_LO"] <= v1 < cfg["V_RATIO_HI"]
            and cfg["V_RATIO_LO"] <= v2 < cfg["V_RATIO_HI"]):
        return None
    if not (cfg["V2_V1_LO"] <= v2v1 < 1.0):
        return None
    return {
        "code": code, "name": name, "sig_day": sig_day,
        "confirm_day": b2["day"], "sig_close": round(sc, 2),
        "c1": round(c1, 2), "c2": round(c2, 2),
        "h1": round(h1, 2), "h2": round(h2, 2),
        "l1": round(l1, 2), "l2": round(l2, 2),
        "v1": round(v1, 2), "v2": round(v2, 2), "v2v1": round(v2v1, 2),
        "buy_day": "下一交易日(T+3)开盘",
    }


# ============================ 操作策略（本模型「管三天」） ============================
# 每次推荐都附此策略；提示日=收复信号日，依据 T+1 形态定买点，买入后第 3 日强制卖出。
OPER_RULE = """**操作策略（本模型「管三天」，每次推荐必附）**
- 提示日 = 收复信号日（重新站回支撑之日）。
- 提示日后第二天（T+1）判断买入与否：
  · 若 **缩量小涨** → 当天可买；
  · 若 **上影线 / 绿阴线**（诱空）→ 等第三天（T+2）**开盘低位**买入。
- **买入后第三天必须卖出**（固定持有 ≤3 日，不恋战）。
- **买点量能（分层参考·非硬过滤）**：2026-11-29实测确认——**优先缩量收复（量比<1.0）信号**：官方全量回测显示缩量收复组持有10日 +0.44%（唯一正期望子条件），放量收复组 −1.71%（越放量越差）；缩量收复列为**第一优先级（优先关注）**，放量型保留但排序靠后。两者均不剔除。铁律：破位绝不无脑死拿（全量10日−1.08%），只挑缩量信号才有中线价值。
- **二次确认（二次提示点）**：收复后 1~5 日内再现「放量上涨（收涨≥3%）」即确认非单纯反弹；**仅当确认日距今 ≤1 交易日**才列为**第一优先级**推送，确认日距今 >1 交易日（涨势已兑现/回落）则**自动降级为观察样本**，避免旧信号霸榜。**二次确认是「优先级提示」而非「买点」**：回测确认日追高买入为负期望（3日胜率44.5%／均收−0.57%），正期望买点仍在收复日 T+1/T+2；未达确认条件的作为**观察样本**继续跟踪。
- **收复后失效剔除**：2026-12-14 已移除——原0.618/5日确认窗用未来数据判定,属未来函数,实盘不可执行。
- **暴跌V反硬过滤（2026-11-25）**：收复前若「连续暴跌+末日大阴+创新低」——前3日累计跌幅≤-9%、末日实体≤-6%、末日收盘创近5日新低，三条件同时成立——判为无缩量/无企稳的下跌中继深V反抽，直接剔除（非洗盘）。全市场回溯剔39只、四黄金样本误伤0。
- 风控：跌破支撑下 3~5% 止损；到达 +8~12% 或放量滞涨可提前止盈。"""

# 模型原始样本（用于回忆模型来源/标定口径；每条推送末尾附，便于对照）
ORIGINAL_SAMPLES = ("📌 **模型原始样本**（建模标尺，供回忆对照，5只）："
                    "均普智能 sh688306(提示10-20)、幸福蓝海 sz300528(提示11-02)、"
                    "仁信新材 sz301395(提示11-04)、超越科技 sz301049(提示11-11)、"
                    "日联科技 sh688531(提示2026-04-08)。")

# T+1 形态识别阈值
UPPER_SHADOW_RATIO = 0.5   # 上影 >= 0.5×实体 视为「带上影」
UPPER_SHADOW_MIN = 0.008   # 上影 >= 0.8% 开盘价 才计入
SMALL_UP_MAX = 0.03         # 小涨：涨幅 <= 3%


def op_plan(bars, sig):
    """依据提示日(sig)后第一根 K 线(T+1)给出买入决策、卖出日与「管三天」收益。

    返回 dict（带 model 无关的操作计划），run_review 会把它随候选一起落盘/推送。
    """
    n = len(bars)
    t1 = sig + 1
    if t1 >= n:
        return {"buy_offset": 1, "buy_day": "提示日+1（第二天）", "trigger": "待 T+1 成型",
                "sell_day": "买入后第 3 日", "t1_shape": "N/A", "vol_ratio_t1": None,
                "vol_ratio_buy": None, "buy_vol_ok": None,
                "hold3_ret": None, "note": "T+1 尚未出现，次日再判。"}
    b1, bs = bars[t1], bars[sig]
    vol_shrink = b1["volume"] < bs["volume"]
    vol_ratio_t1 = round(b1["volume"] / bs["volume"], 2) if bs["volume"] else None
    up = b1["close"] > b1["open"]
    pct = (b1["close"] - b1["open"]) / b1["open"] if b1["open"] else 0
    small_up = up and (0 < pct <= SMALL_UP_MAX)
    body_hi = max(b1["open"], b1["close"])
    upper = b1["high"] - body_hi
    body = abs(b1["close"] - b1["open"])
    has_upper = upper >= UPPER_SHADOW_RATIO * body and upper >= UPPER_SHADOW_MIN * b1["open"]
    is_green = b1["close"] < b1["open"]   # 中国习惯：收<开为绿（阴线）

    if vol_shrink and small_up:
        buy_offset, trigger = 1, "缩量小涨"
    elif has_upper or is_green:
        buy_offset, trigger = 2, "上影线/绿阴线"
    else:
        buy_offset, trigger = 1, "其它（次日观察，满足缩量小涨即买；若收上影/阴线则转第三日低开买）"

    shape = []
    shape.append("缩量" if vol_shrink else "放量")
    if is_green:
        shape.append("绿阴")
    elif small_up:
        shape.append("小涨")
    elif up:
        shape.append("上涨")
    else:
        shape.append("小跌")
    if has_upper:
        shape.append("带上影")
    t1_shape = "、".join(shape)

    # 卖出日 = 买入日 + 3；计算「管三天」持有收益（数据足够时）
    sell_offset = buy_offset + 3
    buy_i = min(sig + buy_offset, n - 1)
    sell_i = min(sig + sell_offset, n - 1)

    # ---- 买点量能分层（非硬过滤）：放量=优选层，缩量=稳健型，均保留 ----
    b_buy = bars[buy_i]
    vol_ratio_buy = round(b_buy["volume"] / bs["volume"], 2) if bs["volume"] else None
    buy_vol_ok = (vol_ratio_buy is not None and vol_ratio_buy < 1.0)
    if vol_ratio_buy is not None and vol_ratio_buy > 1.0:
        trigger += "；买点放量·量能优先层"
    elif buy_vol_ok:
        trigger += "；买点缩量承接·稳健型"

    hold3_ret = None
    if sell_i > buy_i:
        entry = bars[buy_i]["open"] if buy_offset == 2 else bars[buy_i]["close"]
        hold3_ret = round(bars[sell_i]["close"] / entry - 1, 4)

    return {
        "buy_offset": buy_offset,
        "buy_day": "提示日+%d（%s）" % (buy_offset, "第二天" if buy_offset == 1 else "第三天开盘"),
        "trigger": trigger,
        "sell_day": "买入后第 3 日（提示日+%d）" % sell_offset,
        "t1_shape": t1_shape,
        "t1_day": b1["day"],
        "vol_ratio_t1": vol_ratio_t1,
        "vol_ratio_buy": vol_ratio_buy,
        "buy_vol_ok": buy_vol_ok,
        "hold3_ret": hold3_ret,
        "note": "T+1(%s): %s；%s → 买点%s(量比%.2f%s)；买入后第 3 日卖出。" % (
            b1["day"], t1_shape, trigger, "提示日+%d" % buy_offset,
            vol_ratio_buy if vol_ratio_buy is not None else 0,
            "·量能优先层" if (vol_ratio_buy is not None and vol_ratio_buy > 1.0)
            else ("·缩量稳健" if buy_vol_ok else "")),
    }


# ============================ 推送（PushPlus, 与仓库统一） ============================
def push(title, content):
    # 统一推送闸门（2026-12-16）：只允许工作日 16:00–17:30 由汇总消息统一发一条；
    # 模型自己在此只算不发。PUSH_FORCE=1 可强制放行（紧急补发）。
    try:
        import push_guard as _pg
    except Exception:
        _pg = None
    if _pg is not None and not _pg.guard("powei"):
        return False
    token = (os.environ.get("PUSHPLUS_TOKEN") or "").strip()
    if not token:
        print("[推送] 未配置 PUSHPLUS_TOKEN，仅打印")
        print(content)
        return False
    try:
        import requests
        r = requests.post("https://www.pushplus.plus/send", json={
            "token": token, "title": title,
            "content": content, "template": "markdown",
        }, timeout=15)
        j = r.json()
        print("[PushPlus] code=%s msg=%s" % (j.get("code"), j.get("msg")))
        return j.get("code") == 200
    except Exception as e:  # noqa: BLE001
        print("[PushPlus] 异常: %s" % e)
        return False


def push_focus1(title, content):
    """破位重点1单独重点推送（2026-12-17 用户要求：一旦命中常山北明式形态，
    在常规汇总之外再单独推一条醒目提醒，用户必买）。

    与主推送的区别：
      - 独立去重 tag = 'powei_focus1'，与主汇总 'powei' 互不干扰；
      - 同样受时间窗 / 静默开关控制（不在窗口内或被静默则不推，避免半夜打扰）；
      - 发送成功后写去重标记，同一自然日只推一条重点1提醒；
      - PUSH_FORCE=1 可强制放行（紧急补发）。
    """
    try:
        import push_guard as _pg
    except Exception:
        _pg = None
    if _pg is not None and not _pg.guard("powei_focus1"):
        return False
    token = (os.environ.get("PUSHPLUS_TOKEN") or "").strip()
    if not token:
        print("[重点1推送] 未配置 PUSHPLUS_TOKEN，仅打印")
        print(content)
        return False
    try:
        import requests
        r = requests.post("https://www.pushplus.plus/send", json={
            "token": token, "title": title,
            "content": content, "template": "markdown",
        }, timeout=15)
        j = r.json()
        ok = j.get("code") == 200
        print("[重点1推送] code=%s msg=%s" % (j.get("code"), j.get("msg")))
        if ok and _pg is not None:
            _pg.mark_pushed("powei_focus1", note="破位重点1命中单独提醒")
        return ok
    except Exception as e:  # noqa: BLE001
        print("[重点1推送] 异常: %s" % e)
        return False


def push_focus2(title, content):
    """破位重点2单独重点推送（2026-12-18 用户要求：国机通用式两日缩量横盘形态，
    第2日收盘确认后单独提醒，第3日开盘买入）。

    与主推送的区别：独立去重 tag = 'powei_focus2'；同样受时间窗/静默控制；
    发送成功后写去重标记，同一自然日只推一条重点2提醒；PUSH_FORCE=1 可强制放行。
    """
    try:
        import push_guard as _pg
    except Exception:
        _pg = None
    if _pg is not None and not _pg.guard("powei_focus2"):
        return False
    token = (os.environ.get("PUSHPLUS_TOKEN") or "").strip()
    if not token:
        print("[重点2推送] 未配置 PUSHPLUS_TOKEN，仅打印")
        print(content)
        return False
    try:
        import requests
        r = requests.post("https://www.pushplus.plus/send", json={
            "token": token, "title": title,
            "content": content, "template": "markdown",
        }, timeout=15)
        j = r.json()
        ok = j.get("code") == 200
        print("[重点2推送] code=%s msg=%s" % (j.get("code"), j.get("msg")))
        if ok and _pg is not None:
            _pg.mark_pushed("powei_focus2", note="破位重点2命中单独提醒")
        return ok
    except Exception as e:  # noqa: BLE001
        print("[重点2推送] 异常: %s" % e)
        return False


# ============================ 归档 / 状态回写 ============================
def _record_focus1(today, picks):
    """破位重点1命中落盘（只记录，不做结算），供后续按 T+1/T+3/T+5 回溯真实胜率。

    2026-12-25 新增：此前重点1只推不记账，命中后的表现无法核对。
    登记门槛复用 pick_rules.recording_allowed()（交易日 15:00 后且行情已到当日）。
    """
    if not picks:
        return 0
    try:
        ok, why = pick_rules.recording_allowed()
    except Exception as e:  # noqa: BLE001
        ok, why = False, "门槛校验异常: %s" % e
    if not ok:
        log("[重点1台账] 跳过登记：%s" % why)
        return 0
    seen = set()
    if os.path.exists(FOCUS1_FILE):
        with open(FOCUS1_FILE, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    seen.add((r.get("date"), r.get("code")))
                except Exception:
                    continue
    rows = []
    for g in picks:
        if (today, g["code"]) in seen:
            continue
        rows.append({
            "date": today, "code": g["code"], "name": g.get("name", ""),
            "sig_day": g["sig_day"], "gap_day": g["gapdown_day"],
            "plat_days": g.get("plat_days"), "plat_high": g.get("plat_high"),
            "sig_close": g["sig_close"], "gap_open": g["gap_open"], "gap_low": g["gap_low"],
            "gap_close": g["close"], "floor_pct": g["floor_pct"],
            "plat_avg": g["plat_avg"], "gd_vr": g["gd_vr"],
            "rebound": g["rebound"], "amplitude": g["amplitude"],
            "ret": {},   # 由后续回溯脚本按行情库补 T+1/T+3/T+5
        })
    if rows:
        with open(FOCUS1_FILE, "a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    log("[重点1台账] 新增 %d 条（%s）" % (len(rows), FOCUS1_FILE))
    return len(rows)


def write_state(cands, today):
    # archive json + csv
    js = os.path.join(ARCHIVE_DIR, "%s.json" % today)
    with open(js, "w", encoding="utf-8") as f:
        json.dump({"date": today, "model": MODEL_NAME, "count": len(cands),
                   "picks": cands}, f, ensure_ascii=False, indent=2)
    cs = os.path.join(ARCHIVE_DIR, "%s.csv" % today)
    with open(cs, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["排名", "代码", "名称", "支撑", "破位日", "收复信号日", "破位→收复间隔(日)",
                    "距今交易日", "量比", "评分", "R5%", "R10%", "R20%", "PEAK20%", "DD20%",
                    "操作买点", "触发条件", "卖出日", "买点量比(提示日)", "管三天收益%"])
        for i, e in enumerate(cands, 1):
            op = e.get("op") or {}
            w.writerow([i, e["code"], e.get("name", ""), e["support"], e["break_day"],
                        e["sig_day"], e.get("break_to_sig"),
                        e["age"], e.get("vol_ratio"),
                        score(e),
                        round((e.get("r5") or 0) * 100, 1),
                        round((e.get("r10") or 0) * 100, 1),
                        round((e.get("r20") or 0) * 100, 1),
                        round((e.get("peak20") or 0) * 100, 1),
                        round((e.get("dd20") or 0) * 100, 1),
                        op.get("buy_day", ""), op.get("trigger", ""),
                        op.get("sell_day", ""),
                        ("%.2f" % op["vol_ratio_buy"]) if op.get("vol_ratio_buy") is not None else "",
                        round((e.get("hold3_ret") or 0) * 100, 1) if e.get("hold3_ret") is not None else ""])
    # summary.json（机器可读）
    summary = {
        "date": today, "model": MODEL_NAME, "label": MODEL_LABEL,
        "count": len(cands),
        "top": [{"rank": i, "code": e["code"], "name": e.get("name", ""),
                 "support": e["support"], "break_day": e["break_day"],
                 "sig_day": e["sig_day"], "age": e["age"],
                 "break_to_sig": e.get("break_to_sig"),
                 "vol_ratio": e.get("vol_ratio"), "score": score(e),
                 "op": e.get("op")}
                for i, e in enumerate(cands[:CONST["TOP_N"]], 1)],
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(SUMMARY_FILE, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    # index.jsonl（每日一行）
    with open(os.path.join(STATE_DIR, "index.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"date": today, "model": MODEL_NAME, "count": len(cands)},
                           ensure_ascii=False) + "\n")
    # history.jsonl（供回溯）
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        for e in cands:
            f.write(json.dumps({"date": today, "model": MODEL_NAME,
                                "code": e["code"], "name": e.get("name", ""),
                                "sig_day": e["sig_day"], "sig_close": e.get("close"),
                                "support": e["support"], "break_to_sig": e.get("break_to_sig"),
                                "score": score(e)},
                               ensure_ascii=False) + "\n")
    log("状态已写盘：%s / %s / %s" % (js, SUMMARY_FILE, HISTORY_FILE))


# ============================ 主流程 ============================
def run_review(ctx, max_age=None, top_n=None):
    from common import common_lib as cm
    max_age = max_age or CONST["MAX_AGE"]
    top_n = top_n or CONST["TOP_N"]
    today = datetime.datetime.now(cm.BJT).strftime("%Y-%m-%d")

    # 非交易日：共同层未产出 / 行情未更新 → 直接退出，不推送
    # 2026-12-16 修复：离线模式(COMMON_OFFLINE=1)下 check_trading_day() 内部用
    # latest_quote_date() 联网抓样本K线，禁止联网时返回 None → 误判"非交易日"跳过，
    # 导致破位在只读共享行情库的兜底/独立 workflow 里整天不出榜不推送。
    # 离线时改从本地行情库 manifest 读末日（零网络），与日间统一口径。
    if os.environ.get("COMMON_OFFLINE") == "1":
        qd = cm.latest_quote_date_fast()
        today_bjt = datetime.datetime.now(cm.BJT).strftime("%Y-%m-%d")
        is_td = bool(qd) and qd == today_bjt
        log("[离线] 行情末日=%s 当日=%s → 交易日=%s" % (qd, today_bjt, is_td))
    else:
        is_td, qd, _ = cm.check_trading_day()
    if not is_td:
        log("非交易日 / 行情未更新（最新日 %s），跳过。" % qd)
        return []

    universe = ctx.universe()  # 已剔 ST/退市/次新/立信
    if not universe:
        log("样本池为空，疑似数据源异常，终止。")
        return []
    log("样本池 %d 只（已剔 ST/退市/次新/立信）；仅输出近 %d 交易日收复信号" % (len(universe), max_age))
    # 2026-12-07: 拉大盘指数用于「提示日超额」降权（跟风补涨识别）
    idx_chg = load_index_chg()

    candidates = []
    gapdown_picks = []  # 2026-12-03: 常山北明式「当日跳空低开」破位重点
    focus2_picks = []   # 2026-12-18: 国机通用式「提示后两日缩量横盘」破位重点2
    watch_breakout_picks = []  # 2027-01-01: 达梦式「已破压力线」破位后续重点标识(观察非买入)
    bars_map = {}        # 2026-12-07: 收集全市场K线用于统计每日涨停家数（板块强势日判定）
    # 2026-12-10 用户定：破位模型不考虑北交所——扫描前先剔除，零额外请求。
    _bj_n = sum(1 for u in universe if _is_bj(u))
    universe = [u for u in universe if not _is_bj(u)]
    log("已剔除北交所 %d 只，剩余样本池 %d 只" % (_bj_n, len(universe)))
    t0 = time.time()
    done = 0
    for u in universe:
        code = u["code"]; name = u.get("name", "")
        bars = ctx.kline(code, count=CONST["KLINE_COUNT"])
        if not bars:
            continue
        nb = _norm(bars)
        bars_map[code] = nb   # 零额外请求: 复用已加载K线
        evs = detect(nb, code=code, name=name)
        # 2026-12-19 主榜切换为破位3日确认：S=T+3确认日，取近 max_age 内已确认信号；
        # 重点1/重点2仍原样复用原始 evs，不受本次主榜切换影响。
        for _s in range(max(0, len(nb) - 1 - max_age), len(nb)):
            # 仅最新确认日复用全量已算事件；更早确认日实时截断重算，保证严格因果
            _evs = evs if _s == len(nb) - 1 else None
            ce = detect_confirmed(nb, code=code, name=name, s_idx=_s, events=_evs)
            if not ce:
                continue
            ce["age"] = (len(nb) - 1) - _s
            ce["code"] = code; ce["name"] = name
            ce["board"] = u.get("board", ""); ce["close"] = ce.get("sig_close")
            ce["quality"] = quality_score(nb, ce)
            candidates.append(ce)
        # 常山北明式形态：当日跳空低开（零额外拉数，复用 nb 与 evs）
        gd = detect_gapdown_washout(nb, code=code, name=name, events=evs)
        if gd:
            gapdown_picks.append(gd)
        # 破位重点2：提示日后第2个交易日收盘确认（国机通用式两日缩量横盘）
        f2 = detect_focus2(nb, code=code, name=name, events=evs)
        if f2:
            focus2_picks.append(f2)
        # 2027-01-01: 破位后续重点标识（达梦式已破压力线，仅标注观察非买点）
        wb = detect_watch_breakout(nb, code=code, name=name, events=evs)
        if wb:
            watch_breakout_picks.append(wb)
        done += 1
        if done % 500 == 0:
            log("进度 %d/%d 命中 %d %.0fs" % (done, len(universe), len(candidates), time.time() - t0))

    limitup_by_day = count_limitups_from_bars(bars_map)  # 2026-12-07: 全市场每日涨停家数（零额外请求）
    inject_excess(candidates, idx_chg, limitup_by_day)   # 2026-12-07: 注入超额+板块跟风标记
    n_follow = sum(1 for e in candidates if e.get("sector_follow"))
    candidates.sort(key=score_v2, reverse=True)
    log("扫描完成 耗时 %.1fs 破位3日确认命中 %d 只（超额降权+板块跟风降权，跟风标记%d只）" % (
        time.time() - t0, len(candidates), n_follow))

    # 进入推荐台账（按模型名隔离 → 与别的模型「区分」）
    picks = candidates[:top_n]
    rec = [{
        "code": e["code"], "name": e.get("name", ""), "board": e.get("board", ""),
        "close": e.get("close"), "score": score(e),
        "support": e["support"], "break_day": e["break_day"], "sig_day": e["sig_day"],
        "age": e["age"],         "break_to_sig": e.get("break_to_sig"),
        "vol_ratio": e.get("vol_ratio"),
        "sig_chg": e.get("sig_chg"), "excess": e.get("excess"),  # 2026-12-07 跟风识别
        "sector_follow": e.get("sector_follow"),  # 2026-12-07 板块强势日跟风标记
        "r5": e.get("r5"), "r10": e.get("r10"), "r20": e.get("r20"),
        "op": e.get("op"), "hold3_ret": e.get("hold3_ret"),
        "model": MODEL_NAME,
    } for e in picks]
    n = ctx.record(rec) if rec else 0
    log("ctx.record 落盘 %d 只（common/state/recommendations/%s/）" % (n, MODEL_NAME))

    write_state(candidates, today)
    # 持仓跟进：先按最新价更新历史持仓并判定退出
    positions = _update_holdings(ctx, today)
    all_pos = _load_holdings()["positions"]
    # 去重：近N个交易日已推荐过的票，当日不再重复推荐
    recommended = _recent_recommended_codes(today, all_pos)
    # 2026-12-03 用户定稿：只推「提示日当天」新信号（age==0 且 sig_day==当日），
    # 不再拿近3日存量信号充数——存量信号推送时涨幅多已兑现，导致追高接盘。
    # 近3日候选仍留在 candidates/write_state/ctx.record 供历史回溯，不进当日推送。
    day_only = [e for e in candidates if e["age"] == 0 and e.get("sig_day") == today]
    log("提示日当天信号 %d 只（近%d日候选共 %d 只，仅当天进推送）" % (len(day_only), max_age, len(candidates)))
    fresh = [e for e in day_only if e["code"] not in recommended]
    skipped = len(day_only) - len(fresh)
    # 2026-12-14: 温和放量中阳优先(组内仍按评分),不删信号只调顺序
    top_picks = sorted(fresh, key=lambda e: (_is_gentle_bull(e), score_v2(e)), reverse=True)[:CONST["TOP_PUSH_N"]]
    # 当日新精选写入台账（仅写未重复推荐的）
    _add_holdings(today, top_picks, stop_lookup={})
    positions = _load_holdings()["positions"]
    log("当日去重：跳过今日之前近%d日已推荐 %d 只，新精选 %d 只" % (CONST["DEDUP_DAYS"], skipped, len(top_picks)))
    log("常山北明式当日跳空低开破位重点 %d 只" % len(gapdown_picks))
    _record_focus1(today, gapdown_picks)
    log("国机通用式两日缩量横盘破位重点2 %d 只" % len(focus2_picks))
    # 方案A: 高弹性观察池（旁路，仅当日新信号，零额外请求复用bars_map）
    _he = [r for r in high_elastic_filter(day_only, bars_map) if r["code"] not in recommended]
    log("高弹性观察池当日命中 %d 只" % len(_he))
    log("破位后续重点标识(达梦式已破压力线) %d 只" % len(watch_breakout_picks))
    _push_report(top_picks, today, positions=positions, skipped=skipped, gapdown_picks=gapdown_picks,
                 idx_chg=idx_chg, limitup_by_day=limitup_by_day, high_elastic=_he,
                 focus2_picks=focus2_picks, watch_breakout_picks=watch_breakout_picks)
    return candidates


# ============================ 精选Top6持仓跟进（退出规则） ============================
# 台账结构：{"positions":[{"code","name","entry","stop","start_date","status",
#                          "exit_date","exit_price","final_ret","path":[{date,close,ret_pct}]}]}
# 退出规则：收盘价跌破止损价(stop)即结束观察，按触发日收盘结算；持有满 N 个交易日自然到期。
# N 统一取 common/pick_rules.py（破位=5 交易日），不再在本文件写死。
HOLD_DAYS = pick_rules.history_days("powei", 5)

def _load_holdings():
    try:
        d = json.load(open(HOLDINGS_FILE, encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("positions"), list):
            return d
    except Exception:
        pass
    return {"positions": []}


def _save_holdings(d):
    json.dump(d, open(HOLDINGS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _latest_close(ctx, code):
    """取该股最新收盘价与日期（共同层K线缓存，前复权）。"""
    try:
        bars = _norm(ctx.kline(code, count=10))
        if bars:
            return bars[-1]["day"], bars[-1]["close"]
    except Exception:
        pass
    return None, None


def _update_holdings(ctx, today):
    """用最新收盘价跟进历史持仓，判定退出；返回持仓列表（含已退出）。"""
    d = _load_holdings()
    for pos in d["positions"]:
        if pos.get("status") != "持有中":
            continue
        day, close = _latest_close(ctx, pos["code"])
        if close is None:
            continue
        entry = pos["entry"]
        ret = round((close / entry - 1) * 100, 2)
        # 去重同日
        path = [p for p in pos.get("path", []) if p.get("date") != day]
        path.append({"date": day, "close": close, "ret_pct": ret})
        path.sort(key=lambda x: x.get("date", ""))
        pos["path"] = path
        # 退出判定：收盘跌破止损价
        if close < pos["stop"]:
            pos["status"] = "已止损"
            pos["exit_date"] = day
            pos["exit_price"] = close
            pos["final_ret"] = ret
        else:
            # 到期口径（2026-12-09 统一）：按 start_date→最新交易日的交易日数，
            # 不再用 len(path)（流水线漏跑/停牌会少算天数，导致跟踪超过5日）。
            day_n = _trade_day_count(pos.get("start_date"), day) or len(path)
            if day_n >= HOLD_DAYS:
                pos["status"] = "到期"
                pos["exit_date"] = day
                pos["exit_price"] = close
                pos["final_ret"] = ret
            else:
                pos["final_ret"] = ret  # 浮动收益
    _save_holdings(d)
    return d["positions"]


def _add_holdings(today, picks, stop_lookup):
    """把当日精选Top6写入持仓台账（若当日尚未写入）。"""
    d = _load_holdings()
    if any(p.get("start_date") == today for p in d["positions"]):
        return  # 当日已写入，幂等
    for e in picks:
        code = e["code"]
        stop = stop_lookup.get(code, e.get("support"))
        d["positions"].append({
            "code": code, "name": e.get("name", ""),
            "entry": e.get("close"), "stop": round(stop, 2),
            "start_date": today, "status": "持有中",
            "exit_date": None, "exit_price": None, "final_ret": None,
            "path": [{"date": today, "close": e.get("close"), "ret_pct": 0.0}],
        })
    _save_holdings(d)




def _recent_recommended_codes(today, positions, window=None):
    """近 window 个交易日"之前"已推荐过的 code 集合（不含推荐当日），用于当日去重；按自然日隔离，同日重跑结果一致。"""
    window = window or CONST.get("DEDUP_DAYS", 5)
    recent = set()
    for p in positions:
        sd = p.get("start_date")
        if not sd:
            continue
        # 自然日差近似交易日（周末不致误判：5自然日内最多跨1个周末，保守去重）
        try:
            from datetime import date as _date
            y, m, dd = [int(x) for x in sd.split("-")]
            d0 = _date(y, m, dd)
            y, m, dd = [int(x) for x in today.split("-")]
            d1 = _date(y, m, dd)
            # 方案2(2026-12-02)：按自然日隔离——只排除"今天之前"推荐过的票。
            # 当天(start_date==today)写入的持仓不算"已推荐"，避免同日重复运行时
            # 第一次推的票被第二次当成已推荐剔除，导致名单漂移。
            if 1 <= (d1 - d0).days <= window + 2:   # d1>d0 严格早于今天；+2 容忍周末
                recent.add(p["code"])
        except Exception:
            recent.add(p["code"])   # 无法判定则保守去重
    return recent


_TRADE_DATES_CACHE = None


def _trade_day_count(start_date, end_date):
    """首推日到当天的交易日数（含首推当天=第1天）。失败降级为 None。
    2026-12-09：缓存改为「全部交易日」一次加载，避免旧实现按首个 (start,end)
    缓存导致多只不同 start_date 的持仓共用同一段日期、天数算少。"""
    global _TRADE_DATES_CACHE
    if not start_date:
        return None
    try:
        if _TRADE_DATES_CACHE is None:
            import market_store as _ms
            _TRADE_DATES_CACHE = _ms.MarketStore()._dates()
        dates = [d for d in _TRADE_DATES_CACHE if start_date <= d <= end_date]
        return len(dates) if dates else None
    except Exception:
        return None


def _push_report(top_picks, today, positions=None, skipped=0, gapdown_picks=None,
                 idx_chg=None, limitup_by_day=None, high_elastic=None, focus2_picks=None,
                 watch_breakout_picks=None):
    """推送：①破位V3-3日确认当日新提示 ②历史持仓跟进 ③破位重点1(常山北明式跳空低开)
    ④高弹性观察池 ⑤破位重点2(国机通用式两日缩量横盘) ⑥破位后续重点标识(达梦式已破压力线,观察非买入)。无表格。
    2026-12-21 恢复重点1/重点2/高弹性观察池(用户要求保留)；已止损次日不再推送。
    2027-01-01 新增达梦式已破压力线重点标识标注(仅观察非买点)。"""
    # 题材归属标签（失败不影响推送）
    global _THEME_TAGS
    focus2_picks = focus2_picks or []
    watch_breakout_picks = watch_breakout_picks or []
    _tag_codes = ([e["code"] for e in top_picks]
                  + [g["code"] for g in (gapdown_picks or [])]
                  + [g["code"] for g in focus2_picks]
                  + [g["code"] for g in watch_breakout_picks])
    if _PBSTR is not None:
        try:
            _THEME_TAGS = _PBSTR.tag_codes_with_strength(_tag_codes, date=today)
        except Exception as _e:
            print("[powei] 强势标注标签失败(不影响推送): %s" % _e)
    if not _THEME_TAGS and theme_attr is not None:
        try:
            _THEME_TAGS = theme_attr.tag_codes(_tag_codes, date=today)
        except Exception as _e:
            print("[powei] 题材标签生成失败(不影响推送): %s" % _e)
    _dup = ("（已剔除近%d日推荐过的%d只）" % (CONST["DEDUP_DAYS"], skipped)) if skipped else ""
    # 2026-12-03：仅推提示日当天信号；不足6只时如实说明，不拿存量凑数
    _lack = "（当日信号不足6只，已如实全列）" if len(top_picks) < CONST["TOP_PUSH_N"] else ""
    # 2026-12-22 固化：大盘斜率环境提示（零外网、只读本地指数，失败不影响推送）
    try:
        import os as _os, sys as _sys
        _repo_p = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        for _p in (_repo_p, _os.path.join(_repo_p, "common")):
            if _p not in _sys.path:
                _sys.path.insert(0, _p)
        import market_regime as _MR
        _env_lines = _MR.regime_lines(model="破位")
        if _env_lines:
            lines = _env_lines + lines
    except Exception:
        pass
    lines = ["### 破位精选 · %s" % today,
             "原始模型：%s" % MODEL_LABEL,
             "口径：仅提示日当天新信号%s" % ("（无当日新信号，空仓等待）" if not top_picks else ""),
             "当日提示 %d 只%s%s：" % (len(top_picks), _dup, _lack),
             ""]
    for e in top_picks:
        sc = e.get("second_confirm")
        tag = " 🔺二次确认" if isinstance(sc, dict) and sc.get("sc_age", 99) <= CONST["SECOND_CONFIRM_FRESH"] else ""
        # 2026-12-07: 跟风补涨标注（提示日超额越高，胜率越低）
        ex = e.get("excess")
        ex_tag = ""
        if ex is not None:
            lvl = "高" if ex >= 8 else ("中" if ex >= 5 else "低")
            ex_tag = " ｜ 超额%+.1f%%跟风%s" % (ex, lvl)
        if e.get("sector_follow"):
            ex_tag += "⚠️板块跟风降权"
        sd = (e.get("sig_day") or "")[5:]
        gentle = "⭐温和放量中阳" if _is_gentle_bull(e) else ""
        qual = " ｜ 质量%d/6" % e["quality"] if e.get("quality") is not None else ""
        lines.append("- %s %s%s%s ｜ 提示日%s ｜ 评分%d%s ｜ 支撑%.2f%s" % (
            e["code"], (e.get("name", "") + _resonance_mark(e["code"]) + _theme_mark(e["code"])), gentle, tag, sd, score_v2(e), qual, e["support"], ex_tag))
        # 2026-12-08: 三维上下文(大盘/行业联动/消息面)，仅当日提示票
        ctx = build_context_note(e, idx_chg or {}, limitup_by_day or {}, fetch_news=True)
        if ctx:
            lines.append("    ↳ %s" % ctx)
    # 历史持仓跟进
    positions = positions if positions is not None else []
    # 2026-12-09 四模型统一（common/pick_rules.py）：历史跟踪只展示「前几交易日真实推荐」
    # 的票——排除当日新推（已进当日段），并按破位统一窗口（5 个交易日）截断旧样本，
    # 不再把 11-27 那类早已到期的已止损/到期持仓每天重复列出。
    def _pos_day_n(p):
        return _trade_day_count(p.get("start_date"), today) or (len(p.get("path", [])) or 1)
    positions = [p for p in positions
                 if p.get("start_date") and p["start_date"] < today
                 and _pos_day_n(p) <= HOLD_DAYS]
    # 2026-12-02 用户要求：历史持仓累计跌幅≥7%(相对推荐基准价entry)→不再推送
    positions = [p for p in positions if (p.get("final_ret") is None or p["final_ret"] > -7.0)]
    active = [p for p in positions if p.get("status") == "持有中"]
    # 2026-12-21 用户要求：已止损次日不再推送，即使还没到5日持有期。
    #   止损当日(exit_date==today)仍列一次「已止损」结算告知；
    #   从次日起(exit_date<today)彻底移出推送，不再每天重复列示已止损票。
    #   到期(status='到期')仍按原逻辑在5日窗口内展示。
    closed = [p for p in positions if p.get("status") != "持有中"
              and not (p.get("status") == "已止损"
                       and (p.get("exit_date") or today) < today)]
    # 持仓段标签（2026-12-09 四模型统一）：主标签用 tag_codes（题材·r0.xx·定位，
    # 含与龙头横向比较的跟风/劣跟风(涨少跌多)判断——用户要求四模型所有推荐票列式展示），
    # follow_tags 的炸板/题材退潮作附加补充；每天用当天行情重算。
    _follow = {}
    _ftags = {}
    if theme_attr is not None and positions:
        _pcodes = [p["code"] for p in positions]
        if _PBSTR is not None:
            try:
                _ftags = _PBSTR.tag_codes_with_strength(_pcodes, date=today)
            except Exception as _e:
                print("[powei] 持仓段强势标注失败(不影响推送): %s" % _e)
        if not _ftags and theme_attr is not None:
            try:
                _ftags = theme_attr.tag_codes(_pcodes, date=today)
            except Exception as _e:
                print("[powei] 持仓段题材标签失败(不影响推送): %s" % _e)
        try:
            _follow = theme_attr.follow_tags(_pcodes, date=today)
        except Exception as _e:
            print("[powei] 持仓段雷达标签失败(不影响推送): %s" % _e)
    def _ftag(code):
        _c = "".join(ch for ch in str(code) if ch.isdigit())[-6:]
        parts = []
        if _ftags.get(_c):
            parts.append(_ftags[_c])             # 题材·r0.xx·定位（主推同款）
        if _follow.get(_c):
            parts.append(_follow[_c])            # 退潮/炸板等状态附加
        return ("｜" + "｜".join(parts)) if parts else ""
    if active or closed:
        lines += ["", "【持仓跟进】"]
        for p in active:
            last = p.get("path", [])[-1] if p.get("path") else {}
            ret = p.get("final_ret") or 0
            sign = "+" if ret > 0 else ""
            # 首推第几天：按 start_date 到当天的交易日数（首推当天=第1天）
            day_n = _pos_day_n(p)
            base_line = "- %s %s%s ｜ 首推第%d天 ｜ 基准%.2f→现%.2f ｜ %s%.2f%% ｜ 止损%.2f" % (
                p["code"], p["name"], _ftag(p["code"]), day_n, p["entry"], last.get("close", p["entry"]), sign, ret, p["stop"])
            # 持有决策信号（炸板/高位退潮/止盈线 → 拿/减/走）
            # 2026-12-25：补传 code/leader，落地「炸板不外推龙头、普通退潮降级」修订
            if hold_signal is not None:
                _c6 = "".join(ch for ch in str(p["code"]) if ch.isdigit())[-6:]
                _pos_txt = (_ftags.get(_c6, "") or "") + " " + (_follow.get(p["code"], "") or "")
                _is_lead = any(k in _pos_txt for k in ("潜龙", "龙头", "领涨", "候补"))
                _hint = hold_signal.hold_hint(
                    ret=ret, hi_ret=max([x.get("ret", 0) for x in p.get("path", [])] or [ret]),
                    theme_tag=_ftags.get(_c6, ""), radar_tag=_follow.get(p["code"], ""),
                    days=day_n, model="powei", buy=p.get("entry"), last=last.get("close"),
                    max_hold=3, code=_c6, leader=_is_lead)
                if _hint:
                    base_line += " ｜ 决策:%s" % _hint
            lines.append(base_line)
        for p in closed:
            ret = p.get("final_ret") or 0
            sign = "+" if ret > 0 else ""
            day_n = _pos_day_n(p)
            sd = (p.get("start_date") or "")[5:]
            lines.append("- %s %s%s ｜ 首推%s(第%d天) ｜ 基准%.2f→%.2f ｜ %s%.2f%% ｜ 已%s(%s)" % (
                p["code"], p["name"], _ftag(p["code"]), sd, day_n, p["entry"], p.get("exit_price", p["entry"]), sign, ret,
                p.get("status", "平仓").replace("已",""), (p.get("exit_date") or "")[5:]))
    # 第三段：破位重点——常山北明式「跳空低开洗盘」当日提示
    # 2026-12-25: 文案口径对齐——"启动日"=收复/启动阳线日，"低开日"=今天（收到提醒当天）。
    gapdown_picks = gapdown_picks or []
    if gapdown_picks:
        lines += ["", "【破位重点1：常山北明式样本提示】"]
        for g in gapdown_picks:
            lines.append("- %s %s%s ｜ 启动日%s ｜ 平台%d日(高%+.1f%%) ｜ 低开日今日跳空%+.1f%%(盘低%+.1f%%) ｜ 最低%.2f贴成本线%+.1f%% ｜ 平台%.1fx→今日%.1fx缩量" % (
                g["code"], g["name"], _theme_mark(g["code"]), g["sig_day"][5:],
                g.get("plat_days", 0), g.get("plat_high", 0.0), g["gap_open"], g["gap_low"],
                g["low"], g["floor_pct"], g["plat_avg"], g["gd_vr"]))
        lines.append("  形态：涨停放量启动→高位横住4个交易日(不破成本线)→第5日大跳空低开缩量→回踩成本线双优区(-8%~+2%)→有承接痕迹且未跌停；只取本波首次标准大跳空，关注次日反包，反包涨停为发动信号。")
    else:
        lines += ["", "【破位重点1：常山北明式样本提示】今日无"]

    # 第四段：高弹性观察池（2026-12-10 方案A，旁路提醒不进Top6）
    he = high_elastic or []
    if he:
        he = sorted(he, key=lambda r: r.get("pit", 0), reverse=True)[:15]
        lines += ["", "【高弹性观察：深坑光头强阳（牛股率约11%，观察非买入）】"]
        for r in he:
            lines.append("- %s %s ｜ 提示日%s ｜ 坑深%.1f%% ｜ 实体%.1f%% ｜ 上影%.1f%% ｜ 评分%d%s" % (
                r["code"], r.get("name", ""), (r.get("sig_day") or "")[5:],
                r.get("pit", 0), r.get("body") or 0, r.get("upper") or 0,
                score_v2(r), _theme_mark(r["code"])))
        lines.append("  深坑洗盘+光头强阳收复，为高弹性牛股温床；仅作观察，买点仍按T+1/T+2规则，非买入建议。")

    # 第五段：破位重点2（国机通用式两日缩量横盘，2026-12-18 新增）
    if focus2_picks:
        lines += ["", "【破位重点2：国机通用式两日缩量横盘提示】"]
        for g in focus2_picks:
            lines.append("- %s %s%s ｜ 提示日%s(收%.2f) ｜ 两日收盘%+.1f%%/%+.1f%% ｜ 量能%.2f→%.2f(V2/V1 %.2f) ｜ 第3日开盘买入" % (
                g["code"], g["name"], _theme_mark(g["code"]), g["sig_day"][5:], g["sig_close"],
                g["c1"], g["c2"], g["v1"], g["v2"], g["v2v1"]))
        lines.append("  形态：提示日收复后两日缩量温和横盘(量能≥65%不深缩、逐日等比递减)，上下影线贴着提示日收盘价；第2日收盘确认，第3日开盘买入；买入后第1~2日(T+4/T+5)收盘卖出为主，冲高+8%止盈、跌破提示日收盘-3.5%止损。")
    else:
        lines += ["", "【破位重点2：国机通用式两日缩量横盘提示】今日无"]

    # 第六段：破位后续重点标识（达梦式·已破压力线，2027-01-01 用户确认落地，仅标注观察非买点）
    if watch_breakout_picks:
        lines += ["", "【破位后续重点标识：达梦式·已破压力线（重点观察，非买入）】"]
        for g in watch_breakout_picks:
            lines.append("- %s %s%s ｜ 收复日%s → 放量突破%s → 今日站上压力线%.2f(收%.2f) ｜ 仅列重点观察，跌破压力线%.2f即剔除" % (
                g["code"], g["name"], _theme_mark(g["code"]), g["T"][5:], g["X"][5:],
                g["P"], g["close"], g["P"]))
        lines.append("  形态：破位收复后放量突破平台，收盘站上突破日高点；仅作重点观察对象，不直接买入。全市场回测：次日直接买5日-0.70%、回踩压力线不破买+0.54%/46.5%，均未超基准，跌破压力线即移出观察。")
    else:
        lines += ["", "【破位后续重点标识：达梦式·已破压力线】今日无"]

    lines += ["", ORIGINAL_SAMPLES,
              "退出规则：收盘跌破止损价即结束观察；持有满%d个交易日自然到期。二次确认为优先级提示非买点。非投资建议。" % HOLD_DAYS]
    lines += ["", "📌【新标准V3】提示日=确认日S(T+3六分支确认) ｜ S+1开盘买 ｜ S+3收盘卖(不要拿到S+5,实测胜率降到48.6%) ｜ 全样本483条胜率67.49%/期望+3.61%/t8.17/年化超额+436.29%/6仓回撤-14.15%(六项达标) ｜ 扣费后收盘口径。"]
    push("%s %s（精选%d只）" % (MODEL_LABEL, today, len(top_picks)), "\n".join(lines))

    # 2026-12-17 用户要求：破位重点1命中时，在常规汇总之外单独再推一条醒目提醒（必买清单）。
    # 2026-12-25 收紧口径：平台锁4日 + 未跌停，只认"启动后高位横住4个交易日"的常山式。
    if gapdown_picks:
        f1 = ["# ★ 破位重点1 · 单独重点提醒",
              "**%s 命中 %d 只常山式（新口径：启动后高位横住4个交易日→第5日跳空低开未跌停）**" % (today, len(gapdown_picks)),
              "", "**操作**：低开日次日开盘买；持有3日为主、冲高止盈；跌破成本线(启动日收盘)止损；10日必走。", ""]
        for g in gapdown_picks:
            f1.append("- **%s %s%s** ｜ 启动日%s ｜ 平台%d日(高%+.1f%%) ｜ 低开日今日跳空%+.1f%%(盘低%+.1f%%) ｜ 最低%.2f贴成本线%+.1f%% ｜ 平台%.1fx→今日%.1fx缩量" % (
                g["code"], g["name"], _theme_mark(g["code"]), g["sig_day"][5:],
                g.get("plat_days", 0), g.get("plat_high", 0.0), g["gap_open"], g["gap_low"],
                g["low"], g["floor_pct"], g["plat_avg"], g["gd_vr"]))
        f1 += ["", "形态：涨停放量启动→高位横住4个交易日(不破成本线)→第5日大跳空低开缩量→回踩成本线双优区(-8%~+2%)→有承接痕迹且未跌停。",
               "已剔除：平台不足4日（启动后跳空太快=冲高回落型）、平台5日以上（僵持转弱）、低开日跌停的样本。",
               "风险：本形态非全天候，弱市同样会亏，务必严格止损；本提醒为模型信号非投资建议。"]
        push_focus1("★破位重点1·必买提醒 %s（%d只）" % (today, len(gapdown_picks)), "\n".join(f1))

    # 2026-12-18：破位重点2命中时同样单独推一条醒目提醒（独立去重 tag powei_focus2）。
    if focus2_picks:
        f2 = ["# ★ 破位重点2 · 单独重点提醒",
              "**%s 命中 %d 只国机通用式两日缩量横盘形态（2025-2026两年回溯118只：买入后次日(T+4)收盘卖均+1.62%%/胜率65.8%%；再下一日(T+5)均+1.99%%/胜率67.2%%）**" % (today, len(focus2_picks)),
              "", "**操作**：第2日(T+2)收盘确认，第3日(T+3)开盘买入；买入后第1~2日(T+4/T+5)收盘卖出为主，冲高+8%止盈，跌破提示日收盘-3.5%止损。", ""]
        for g in focus2_picks:
            f2.append("- **%s %s%s** ｜ 提示日%s(收%.2f) ｜ 今日收盘确认 ｜ 两日收盘%+.1f%%/%+.1f%% ｜ 最高%+.1f%%/%+.1f%% 最低%+.1f%%/%+.1f%% ｜ 量能%.2f→%.2f(V2/V1 %.2f)" % (
                g["code"], g["name"], _theme_mark(g["code"]), g["sig_day"][5:], g["sig_close"],
                g["c1"], g["c2"], g["h1"], g["h2"], g["l1"], g["l2"], g["v1"], g["v2"], g["v2v1"]))
        f2 += ["", "形态：提示日收复→随后两日缩量但缩幅不大(≥65%)、逐日温和递减(V2/V1≥0.8)，两日收盘/上下影线贴近提示日收盘价(±1.5%)。",
               "黄金样本：国机通用 600444（提示日 2026-12-14 → 第2日收盘确认 → 第3日开盘买入）。风险：样本仍偏少(两年合计118只)，务必严格止损；本提醒为模型信号非投资建议。"]
        push_focus2("★破位重点2·必买提醒 %s（%d只）" % (today, len(focus2_picks)), "\n".join(f2))

def run_backtest(ctx):
    """次日回溯：对 history.jsonl 中的候选，用共享 K 线计算 T+1/5/10 收益，更新 summary。"""
    log("=== 回溯模式 ===")
    if not os.path.exists(HISTORY_FILE):
        log("无历史候选，跳过。"); return
    rows = [json.loads(l) for l in open(HISTORY_FILE, encoding="utf-8") if l.strip()]
    HOR = (1, 5, 10)
    acc = {h: {"w": 0, "n": 0, "sum": 0.0} for h in HOR}
    for r in rows:
        code = r["code"]
        bars = _norm(ctx.kline(code, count=CONST["KLINE_COUNT"]))
        if not bars:
            continue
        # 找到 sig_day 之后的起点
        idx = next((i for i, b in enumerate(bars) if b["day"] >= r["sig_day"]), None)
        if idx is None:
            continue
        base = bars[idx]["close"]
        for h in HOR:
            j = idx + h
            if j < len(bars):
                ret = bars[j]["close"] / base - 1
                acc[h]["n"] += 1; acc[h]["sum"] += ret
                if ret > 0: acc[h]["w"] += 1
    out = {"updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "model": MODEL_NAME, "samples": acc[HOR[0]]["n"]}
    for h in HOR:
        n = acc[h]["n"]
        out["T+%d" % h] = {"samples": n,
                            "win_rate": round(acc[h]["w"] / n, 3) if n else None,
                            "avg_return": round(acc[h]["sum"] / n, 4) if n else None}

    # 新增：按操作策略「管三天」回溯（提示日 → T+1/T+2 买 → 买入后第 3 日卖）
    rule = {"n": 0, "win": 0, "sum": 0.0, "buy_t1": 0, "buy_t2": 0, "detail": []}
    for r in rows:
        bars = _norm(ctx.kline(r["code"], count=CONST["KLINE_COUNT"]))
        if not bars:
            continue
        idx = next((i for i, b in enumerate(bars) if b["day"] >= r["sig_day"]), None)
        if idx is None:
            continue
        plan = op_plan(bars, idx)
        if not plan:
            continue
        bo = plan["buy_offset"]
        buy_i = min(idx + bo, len(bars) - 1)
        sell_i = min(idx + bo + 3, len(bars) - 1)   # 买入后第 3 日
        if sell_i <= buy_i:
            continue
        entry = bars[buy_i]["open"] if bo == 2 else bars[buy_i]["close"]
        ret = bars[sell_i]["close"] / entry - 1
        rule["n"] += 1; rule["sum"] += ret
        if ret > 0: rule["win"] += 1
        if bo == 1: rule["buy_t1"] += 1
        else: rule["buy_t2"] += 1
    out["rule_3day"] = {
        "samples": rule["n"],
        "buy_on_t1": rule["buy_t1"], "buy_on_t2": rule["buy_t2"],
        "win_rate": round(rule["win"] / rule["n"], 3) if rule["n"] else None,
        "avg_return": round(rule["sum"] / rule["n"], 4) if rule["n"] else None,
    }
    with open(os.path.join(STATE_DIR, "backtest.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log("回溯完成：%s" % json.dumps(out, ensure_ascii=False))
    return out


# ============================ 自检（离线，新浪数据，不依赖共同层） ============================
def run_selftest():
    import requests
    log("=== 自检验证（已知 3 样本，新浪日线）===")
    named = [("sh688306", "均普智能"), ("sz300528", "幸福蓝海"), ("sz301395", "仁信新材"),
             ("sz301049", "超越科技"), ("sh688531", "日联科技")]
    url = ("http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           "CN_MarketData.getKLineData?symbol={code}&scale=240&ma=no&datalen=330")
    for code, name in named:
        try:
            r = requests.get(url.format(code=code), timeout=10)
            raw = r.json()
        except Exception as e:
            log(name, "抓取失败:", e); continue
        bars = _norm(raw)
        if not bars:
            log(name, "无数据"); continue
        evs = detect(bars, code=code, name=name)
        log("%s(%s) 全周期检出事件 %d 个" % (name, code, len(evs)))
        for e in evs[-4:]:
            log("   支撑=%.2f 破位=%s 信号=%s 量比=%s R20=%.1f%% PEAK20=%.1f%% age=%d" % (
                e["support"], e["break_day"], e["sig_day"], e.get("vol_ratio"),
                (e["r20"] or 0) * 100, (e["peak20"] or 0) * 100, e["age"]))


def main():
    ap = argparse.ArgumentParser(description="破位后上涨模型（合并流水线模块）")
    ap.add_argument("--mode", default="review", choices=["review", "backtest", "selftest"])
    ap.add_argument("--max-age", type=int, default=None, help="仅输出近 N 交易日收复的信号")
    ap.add_argument("--top", type=int, default=None, help="进入台账/推送的前 N 只")
    a = ap.parse_args()

    if a.mode == "selftest":
        run_selftest()
        return 0

    from common.kit import ModelContext
    ctx = ModelContext(MODEL_NAME)

    if a.mode == "backtest":
        run_backtest(ctx)
        return 0

    # 默认 / review
    run_review(ctx, max_age=a.max_age, top_n=a.top)
    return 0


if __name__ == "__main__":
    sys.exit(main())
