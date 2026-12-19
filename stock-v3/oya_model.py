# -*- coding: utf-8 -*-
r"""
奥雅式「试盘→破位→盘中放量突破」主升浪模型 · 正式选股模块（V5 主榜）
================================================================================
2026-11-18 用户授权：禁改文件约束解除，以「奥雅最优(F方案)」为主推送模型，
旧 v3.1 降为参照观察。

形态来源（sz300949 奥雅股份 2026-10-21 实证 + 2026 全市场 191 日回测）：
  横盘箱体 → 放量试盘(压力线=试盘最高) → 破位洗盘 → 盘中放量突破压力线(提示日)
  回测：F 方案 5日收益 +3.61%、胜率 56%、g10 17.2%、命中率 25.3%（旧v3.1: -3.77%/30.3%/9.59%/12.3%）

首日可得的准入条件（T日收盘即可判定）：
  箱体振幅≤28% + 试盘(量比≥2/冲高≥3%/回落≥2%) + 破位(跌破试盘支撑)
  + 提示日(涨幅≥5%/量比≥2/量≥试盘0.9/盘中最高≥压力线0.99)
    （2026-11-20起涨停突破日照样纳入，仅打 is_limit_up 标记提示买进难度）
次日量能比 1.0~2.0 在 T+1 才可确认 → 作为「跟踪确认」在次日跟踪段标记，不做首推前置。

返回结构与 每日推荐.build() 完全一致，daily_v3.py 可直接切换主榜来源。
统一流水线读共同历史行情库；独立模式才使用旧 JSON 缓存。不改模型权重 / holdout / 状态文件。
"""
import os, sys, json, datetime
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# 四模型统一口径（提示日因果判定 + 历史跟踪窗口），唯一真源 common/pick_rules.py
_REPO_ROOT = os.path.dirname(HERE)
for _p in (_REPO_ROOT, os.path.join(_REPO_ROOT, "common")):
    if _p not in sys.path:
        sys.path.append(_p)          # append：不抢 stock-v3 自身模块优先级
try:
    import pick_rules
except Exception:                    # 独立运行兜底：与 common/pick_rules.py 保持一致
    class pick_rules:                # type: ignore
        @staticmethod
        def history_days(model, default=None):
            return {"yida": 3, "lotus": 3, "powei": 5, "zhushanglang": 5}.get(model, default)

try:
    import hold_signal   # 持仓决策信号（拿/减/走+止盈线，2026-12-11），失败降级
except Exception:
    hold_signal = None

import features as F
import model2 as M
import 每日推荐 as R          # 复用取数/因子/审计/立信/首推跟踪基建
import lixin_gate

FIT = json.load(open(os.path.join(HERE, "factor_fit.json"), encoding="utf-8"))
W = FIT["weights"]
FACTORS = list(W.keys())
TOT = sum(W.values())

# ── F 方案形态参数（与 backtest_oya.SCHEMES['F_奥雅最优'] 一致）────────────
PARAMS = dict(
    box_len=25, box_amp=28.0,
    probe_look_back=25, probe_look_fwd=45, probe_min_gap=3,
    probe_vr=2.0, probe_rise=3.0, probe_fall=2.0,
    sig_chg=5.0, sig_vr=2.0, vol_vs_probe=0.9,
    break_tol=1.0, require_breakdown=True, break_mode="intraday",
    conf_lo=1.0, conf_hi=2.0,     # 次日跟踪确认区间（T+1 用）
    # 2026-11-29 首日突破约束：提示日必须是试盘后「首次」放量站上压力线的日子。
    # 若试盘→提示之间已出现收盘站上压力线且量比≥sig_vr的日子，说明当日是
    # 已突破后的第二波赶顶（如有方科技 2026-01-30），不算新提示日。
    require_first_break=True, first_break_vr=2.0,
    # 2026-11-29 放量过猛约束：提示日量/试盘日量(vol_x)>=3.5 属拉高出货，
    # 次日暴跌率20.9%(其余3.3%,z=6.0)、10日浮盈最差(9.04%)。设上限剔除。
    # 回退对照：把 max_vol_x 设为很大(如99)即关闭该闸门。
    max_vol_x=3.5,
    # 2026-12-03 时效性约束（用户：西典新能涨了4天才推、没时效性）：
    # 提示日前 pre_runup_days 个交易日累计涨幅 >= max_pre_runup 视为「已提前透支」，
    # 此时盘中触及压力线属赶顶末端而非启动 → 拒绝。回测(1608条)：前5日涨<5%次日
    # 暴跌2.5%、10~15%为13.7%、20%+为19.4%；且提前涨太多组实际5日收盘r5=-2.46%
    # (未透支组-0.66%)，即看着涨得高但买入即套。10%为数据自然分界(5-10%仅2.8%)。
    # 连涨天数不设闸门：回测连涨越多 g10 反而越高(强势股本就连涨)，按天数过滤误杀牛股。
    # 回退对照：把 max_pre_runup 设为很大(如99)即关闭该闸门。
    max_pre_runup=10.0, pre_runup_days=5,
)
# ── 3日确认策略 V2.1（2026-12-19 全样本回溯通过 v3.0 实盘标准）───────────
# 提示日 T（奥雅形态）→ 观察 T+1~T+3（开盘/上下影线/成交量/振幅），
# 在 T+3 收盘确认后生成新提示日 S=T+3：S+1开盘买、S+3收盘卖、扣费0.16%。
# 全市场4439只/2024-04~2026-12：529条，胜率57.28%、净期望+2.179%、t=5.64、
# 正期望月28/33、年化超额+420.72%、6仓组合回撤-8.03%；黄金样本3/3；
# 新增强势样本（光线传媒/合富中国/惠丰钻石/天力复合/志特新材）全部规则命中
# （志特新材被 lixin_exclude 立信审计名单剔除，不计入全样本池）。
# 六分支任意满足其一即确认（阈值经全样本参数稳定区间校准）：
#   A 放量大阳：T日量比(oya_vol_x)≤1.4 且 T+3实体≥11.0%
#   B 深洗突破：T+2下影线≤1.0% 且 T+3振幅≥14.5% 且 T+3开盘跳空≤1.5% 且 T+3量比(vs T+2)≥0.5
#   C 强势延续：T+1开盘跳空≥4.0% 且 T+3开盘跳空≥1.0% 且 T+3实体≥2.0%
#     （连续跳空高开+实体收强，覆盖光线传媒/合富中国/志特新材等主升加速型；
#       全样本新增28条，胜率60.71%、净期望+5.44%）
#   M1 缩幅下影回升：T+2振幅≤4.6% 且 T+3下影线≤0.29% 且 T+1上影线≥0.5%
#   M2 T+1缩量+T+2下影：T+2振幅≤3.72% 且 T+1量比(vs T)≤0.67 且 T+2下影线≥0.71%
#   M3 T+1缩量+T+2弱收：T+2振幅≤3.2% 且 T+1量比(vs T)≤0.53 且 T+2收盘位置≤0.55
CONFIRM_PARAMS = dict(
    lag_days=3,
    A_vol_x_max=1.4, A_body3_min=11.0,
    B_lower2_max=1.0, B_amp3_min=14.5, B_gap3_max=1.5, B_vr3_min=0.5,
    C_gap1_min=4.0, C_gap3_min=1.0, C_body3_min=2.0,
    M1_amp2_max=4.6, M1_lower3_max=0.29, M1_upper1_min=0.5,
    M2_amp2_max=3.72, M2_vr1_max=0.67, M2_lower2_min=0.71,
    M3_amp2_max=3.2, M3_vr1_max=0.53, M3_cl2_max=0.55,
)
# 首推去重窗口（2026-11-30 用户修订：5日内推过才去重，30日跨度太长漏掉二次启动）
DEDUP_DAYS = 5
MODEL_TAG = "v5-oya"


def volma20(b):
    n = len(b); ma = [0.0] * n
    for j in range(20, n):
        ma[j] = sum(x["volume"] for x in b[j - 20:j]) / 20.0
    return ma


# ─────────────────────────────────────────────────────────────────────────
# 收益口径（2026-12-04 用户修订，全链路唯一真源）：
#   提示日 T 收盘后出信号 → T+1 开盘买入 → T+1 当天不能同时买卖（A股T+1）
#   → 最早 T+2 才能卖出。
#   g(最高收益) = max(最高价[T+2 .. T+hold]) / 买入价(T+1开盘) - 1
#   r(到手收益) = 收盘价[T+hold] / 买入价(T+1开盘) - 1
#   旧口径（已弃用）：买入价用 T 收盘、且把 T+1 最高价也计入卖出窗口 —— 两个
#   现实中做不到的假设，导致 g5 系统性虚高（全样本 +8.68% → 新口径 +7.20%）。
#   hold=5 对应微信5日跟踪；hold=10 对应后台结算（SETTLE_DAYS 窗口不变）。
# ─────────────────────────────────────────────────────────────────────────
def trade_returns(b, idx, hold=5):
    """返回 (g最高收益%, r到手收益%)；数据不足返回 (None, None)。
       idx 为提示日在 b 中的下标；买入价固定取 b[idx+1]['open']。"""
    if idx + 1 >= len(b) or idx + hold >= len(b):
        return None, None
    buy = b[idx + 1]["open"]
    if not buy:
        return None, None
    # 卖出窗口 T+2 .. T+hold（T+1 当天买入不能卖）
    seg = b[idx + 2: idx + 1 + hold]
    if not seg:
        return None, None
    g = (max(x["high"] for x in seg) / buy - 1) * 100
    r = (b[idx + hold]["last"] / buy - 1) * 100
    return round(g, 2), round(r, 2)


# ── 易点『阳线启动买点』共振标识（2026-11-21 用户要求）──────────────────
# 用途：仅作软标注 + 排序优先 + 推文重点标识，绝不作为奥雅准入闸门。
# 回测(2026全市场)证明：把易点前置做成硬闸门会误杀 11~23% 高收益票，且留下组更差。
# 因共享缓存缺换手率(exchange 全为0)，这里只取 yidian.hard_filter 可K线化的核心条件作近似。
YD_PRIOR_BACK = 10   # 突破日前回溯窗口(交易日)；回测显示 ≤10 日共振质量最高


def yd_start(b, j, ma=None):
    """b[j] 是否为易点阳线启动日（近似 hard_filter，缺换手率）→ bool
    量比口径与线上易点 2026-11-20 修正对齐：当日量/前5日均量(VR_BASIS='kline')。"""
    if j < 60:
        return False
    o = b[j]["open"]; c = b[j]["last"]
    if c <= o:                                   # 必须阳线(REQUIRE_YANG)
        return False
    prev = b[j - 1]["last"]
    chg = (c / prev - 1) * 100 if prev else 0
    if not (0.5 <= chg <= 22.0):                 # 当日涨幅 0.5~22%
        return False
    vol5 = sum(x["volume"] for x in b[j - 5:j]) / 5.0     # 前5日均量(易点新口径)
    vr = b[j]["volume"] / vol5 if vol5 > 0 else 0
    if vr < 1.4:                                 # VR_MIN=1.4
        return False
    m20 = sum(x["last"] for x in b[j - 19:j + 1]) / 20.0   # 收盘价MA20
    if c < 0.95 * m20 or abs(c / m20 - 1) > 0.12:          # 站上MA20×0.95 + 距MA20≤12%
        return False
    r5 = c / b[j - 5]["last"] - 1 if j >= 5 else 0
    if r5 > 0.45:                                # 近5日涨幅≤45%
        return False
    return True


def yd_prior(b, idx, back=YD_PRIOR_BACK):
    """突破日前 back 个交易日内最近一次易点阳线启动 → (date, gap) 或 (None, None)"""
    lo = max(60, idx - back)
    for j in range(idx - 1, lo - 1, -1):
        if yd_start(b, j):
            return b[j]["date"], idx - j
    return None, None


# ── 低位上影线模型共振备注（2026-11-24 用户要求）──────────────────────
# 用途：仅作软标注/推文备注，绝不作为奥雅准入闸门、不改排序。
# 口径逐字对齐 low_shadow/low_shadow_screener.py 的 8 道硬条件（原型 SHADOW）。
# 缓存字段映射：low_shadow(close/vol) ↔ oya(last/volume)；成交额按 vol(手)*100*close 近似。
# 参数运行时从 low_shadow/params.json 读取（该模型 2026-11 调过量比 1.5→1.3），避免硬编码漂移。
LS_DEFAULT = dict(upper_amp_min=0.045, upper_to_body_min=2.0, body_abs_max_pct=0.07,
                  vol_ratio_min=1.3, low_pos_max_pct=0.15, below_ma20=True,
                  min_amount=5e7, comp_shadow_min=0.06,
                  comp_upper_to_body_min=3.5, comp_low_pos_max_pct=0.05)


def _load_ls_params():
    """读取低位上影模型生效参数（与生产 params.json 同步），缺文件则用默认值。"""
    p = dict(LS_DEFAULT)
    f = os.path.join(os.path.dirname(HERE), "low_shadow", "params.json")
    try:
        if os.path.exists(f):
            disk = json.load(open(f, encoding="utf-8"))
            for k in p:
                if k in disk:
                    p[k] = disk[k]
    except Exception:
        pass
    return p


LS_PARAMS = _load_ls_params()
LS_PRIOR_BACK = 10   # 突破日前回溯窗口(交易日)，用户指定"前10日"


def low_shadow_hit(b, j, P=LS_PARAMS):
    """b[j] 是否为低位上影线模型信号（8 道硬条件，对齐 low_shadow 原型）→ bool"""
    if j < 21:
        return False
    o = b[j]["open"]; h = b[j]["high"]; c = b[j]["last"]; v = b[j]["volume"]
    if o <= 0 or h <= 0:
        return False
    body = abs(c - o)
    upper = h - max(o, c)
    upper_amp = upper / o
    upper_to_body = upper / body if body > 0 else 99.0
    win = b[j - 19:j + 1]
    low20 = min(x["low"] for x in win)
    ma20 = sum(x["last"] for x in win) / 20.0
    prev5 = b[j - 5:j]
    vma5 = sum(x["volume"] for x in prev5) / 5.0 if prev5 else v
    vr = v / vma5 if vma5 > 0 else 0
    pos = (c - low20) / low20 if low20 > 0 else 99.0
    amount = b[j].get("amount") or (v * 100.0 * c)   # 手→股→元
    chg = abs((c / b[j - 1]["last"] - 1) * 100) if j > 0 and b[j - 1]["last"] > 0 else 0
    main = upper_amp >= P["upper_amp_min"]
    comp = (upper_amp >= P["comp_shadow_min"]
            and upper_to_body >= P["comp_upper_to_body_min"])
    if not (main or comp):
        return False
    if upper_to_body < P["upper_to_body_min"]:
        return False
    if vr < P["vol_ratio_min"]:
        return False
    pos_limit = P["comp_low_pos_max_pct"] if (comp and not main) else P["low_pos_max_pct"]
    if pos > pos_limit:
        return False
    if amount < P["min_amount"]:
        return False
    if chg > P["body_abs_max_pct"] * 100:
        return False
    if P["below_ma20"] and c >= ma20:
        return False
    return True


def low_shadow_prior(b, idx, back=LS_PRIOR_BACK):
    """突破日前 back 日内最近一次低位上影线信号 → (date, gap) 或 (None, None)"""
    lo = max(21, idx - back)
    for j in range(idx - 1, lo - 1, -1):
        if low_shadow_hit(b, j):
            return b[j]["date"], idx - j
    return None, None


def find_probe(b, i, ma, p):
    """在 i 之前 [5,45] 交易日找最近的放量冲高回落试盘日 → (idx, high, vol, vr)"""
    start = max(p["probe_look_back"], i - p["probe_look_fwd"])
    end = i - p["probe_min_gap"]
    for j in range(end, start - 1, -1):
        if ma[j] <= 0:
            continue
        vr = b[j]["volume"] / ma[j]
        if vr < p["probe_vr"]:
            continue
        rise = (b[j]["high"] / b[j - 1]["last"] - 1) * 100
        fall = (b[j]["high"] - b[j]["last"]) / b[j]["high"] * 100
        if rise >= p["probe_rise"] and fall >= p["probe_fall"]:
            return j, b[j]["high"], b[j]["volume"], round(vr, 2)
    return None


def box_check(b, j, p):
    seg = b[max(0, j - p["box_len"]):j + 1]
    if len(seg) < p["box_len"] * 0.7:
        return False, None
    hi = max(x["high"] for x in seg); lo = min(x["low"] for x in seg)
    avg = sum(x["last"] for x in seg) / len(seg)
    amp = (hi - lo) / avg * 100
    return amp <= p["box_amp"], dict(amp=round(amp, 1), hi=round(hi, 2), lo=round(lo, 2))


def breakdown(b, pday, i, boxlo, p):
    support = max(boxlo, b[pday]["low"])
    if i <= pday + 1:
        return False, None
    low_after = min(b[j]["low"] for j in range(pday + 1, i))
    if low_after < support * (1 - p["break_tol"] / 100.0):
        return True, round((low_after / support - 1) * 100, 1)
    return False, None


def detect(code, b, idx, p, ma=None):
    """判断 b[idx] 是否为奥雅式提示日；返回信号证据 dict 或 None（T日可得字段）"""
    if idx < 60 or idx >= len(b):
        return None
    ma = ma or volma20(b)
    c0 = b[idx]["last"]; prev = b[idx - 1]["last"]
    chg = (c0 / prev - 1) * 100
    vr = b[idx]["volume"] / ma[idx] if ma[idx] else 0
    if chg < p["sig_chg"] or vr < p["sig_vr"]:
        return None
    # 2026-11-20 用户要求：删除「非涨停」闸门——涨停突破日本身是强势信号，
    # 不再因封板剔除；仅打标记 is_limit_up 供推送提示买入难度，不影响命中。
    is_limit_up = chg >= M.board_limit(code) - 0.5
    probe = find_probe(b, idx, ma, p)
    if not probe:
        return None
    pday, pressure, pvol, pvr = probe
    if p["break_mode"] == "intraday":
        ok = b[idx]["high"] >= pressure * (1 - p["break_tol"] / 100.0)
    else:
        ok = c0 >= pressure * (1 - p["break_tol"] / 100.0)
    if not ok:
        return None
    if b[idx]["volume"] < pvol * p["vol_vs_probe"]:
        return None
    inbox, box = box_check(b, pday, p)
    if not inbox:
        return None
    bd, bd_pct = breakdown(b, pday, idx, box["lo"], p)
    if p["require_breakdown"] and not bd:
        return None
    # 首日突破约束（2026-11-29）：试盘后至提示日前，若已有「收盘站上压力线
    # 且量比≥first_break_vr」的日子，则压力线早已被有效突破，当日属第二波
    # 赶顶而非首次突破 → 拒绝。避免把已突破后的加速当成新提示日。
    if p.get("require_first_break", False):
        for j in range(pday + 1, idx):
            if (b[j]["last"] >= pressure * (1 - p["break_tol"] / 100.0)
                    and ma[j] > 0
                    and b[j]["volume"] / ma[j] >= p.get("first_break_vr", 2.0)):
                return None
    # 时效性约束（2026-12-03）：提示日前 N 个交易日累计涨幅已透支 → 拒绝。
    # 盘中触及压力线时股价已涨一大段，属赶顶末端；买进去就是接盘、无时效性。
    _pre_days = p.get("pre_runup_days", 5)
    if idx - 1 - _pre_days >= 0:
        _pre_runup = (b[idx - 1]["last"] / b[idx - 1 - _pre_days]["last"] - 1) * 100
        if _pre_runup >= p.get("max_pre_runup", 99):
            return None
    # 放量过猛约束（2026-11-29）：提示日量/试盘日量 >= max_vol_x 视为拉高出货，
    # 次日暴跌率显著偏高(20.9% vs 3.3%)、中线收益最差 → 拒绝命中。
    _vol_x = b[idx]["volume"] / pvol if pvol else 0
    if _vol_x >= p.get("max_vol_x", 99):
        return None
    # 中间段缩量特征（试盘日→突破日之间，仅作软标注，不参与准入）：
    # 2026-11-20 回测显示这是弱正向信号（p>0.35），故只标注不筛票。
    mid_vr = mid_vs_probe = low_ratio = None
    if idx - pday >= 4:
        vrs = [b[j]["volume"] / ma[j] for j in range(pday + 1, idx) if ma[j] > 0]
        vols = [b[j]["volume"] for j in range(pday + 1, idx)]
        if vrs:
            mid_vr = round(sum(vrs) / len(vrs), 2)
            mid_vs_probe = round((sum(vols) / len(vols)) / pvol, 2) if pvol else None
            low_ratio = round(sum(1 for v in vrs if v < 1.5) / len(vrs), 2)
    return dict(
        oya=1, oya_probe_date=b[pday]["date"], oya_pressure=round(pressure, 2),
        oya_break=round((b[idx]["high"] / pressure - 1) * 100, 2),
        oya_vol_x=round(b[idx]["volume"] / pvol, 2), oya_probe_vr=pvr,
        oya_box_amp=box["amp"], oya_breakdown=bd, oya_bd_pct=bd_pct,
        oya_stop=round(b[idx]["low"] * 0.96, 2),   # 破位线：突破日最低×0.96
        is_limit_up=is_limit_up,                   # 涨停突破标记（仅提示，不剔除）
        oya_mid_vr=mid_vr, oya_mid_vs_probe=mid_vs_probe, oya_low_ratio=low_ratio,
        oya_nxt_ratio=None, oya_confirm="待次日确认",
    )


def _confirm_feats(b, t):
    """计算 T+1~T+3 的开盘跳空、上下影线、成交量与振幅特征（全部为收益率%/倍数）。"""
    out = {}
    for k in (1, 2, 3):
        j = t + k
        prev_c = b[j - 1]["last"]; pv = b[j - 1]["volume"]
        o, h, l, c, v = b[j]["open"], b[j]["high"], b[j]["low"], b[j]["last"], b[j]["volume"]
        rng = max(h - l, 1e-9)
        out["gap%d" % k] = (o / prev_c - 1) * 100
        out["chg%d" % k] = (c / prev_c - 1) * 100
        out["body%d" % k] = (c - o) / o * 100 if o > 0 else 0.0
        out["upper%d" % k] = (h - max(o, c)) / prev_c * 100
        out["lower%d" % k] = (min(o, c) - l) / prev_c * 100
        out["cl%d" % k] = (c - l) / rng if (h - l) > 1e-9 else (1.0 if c >= h else 0.0)
        out["amp%d" % k] = (h - l) / prev_c * 100
        out["vr%d" % k] = v / pv if pv > 0 else 0.0
    return out


def detect_confirmed(code, b, s_idx, p=None, cp=None):
    """3日确认提示：b[s_idx] 为确认日 S，要求 T=s_idx-3 是奥雅提示日，
    且 T+1~T+3 形态满足 CONFIRM_PARAMS 五分支之一。返回合并证据 dict 或 None。"""
    p = p or PARAMS
    cp = cp or CONFIRM_PARAMS
    lag = cp.get("lag_days", 3)
    t_idx = s_idx - lag
    if t_idx < 60 or s_idx >= len(b) or s_idx < 3:
        return None
    ev = detect(code, b, t_idx, p)
    if not ev:
        return None
    f = _confirm_feats(b, t_idx)
    A = ev.get("oya_vol_x", 99) <= cp["A_vol_x_max"] and f["body3"] >= cp["A_body3_min"]
    B = (f["lower2"] <= cp["B_lower2_max"] and f["amp3"] >= cp["B_amp3_min"]
         and f["gap3"] <= cp["B_gap3_max"] and f["vr3"] >= cp["B_vr3_min"])
    C = (f["gap1"] >= cp["C_gap1_min"] and f["gap3"] >= cp["C_gap3_min"]
         and f["body3"] >= cp["C_body3_min"])
    M1 = (f["amp2"] <= cp["M1_amp2_max"] and f["lower3"] <= cp["M1_lower3_max"]
          and f["upper1"] >= cp["M1_upper1_min"])
    M2 = (f["amp2"] <= cp["M2_amp2_max"] and f["vr1"] <= cp["M2_vr1_max"]
          and f["lower2"] >= cp["M2_lower2_min"])
    M3 = (f["amp2"] <= cp["M3_amp2_max"] and f["vr1"] <= cp["M3_vr1_max"]
          and f["cl2"] <= cp["M3_cl2_max"])
    branches = [nm for nm, ok in (("A", A), ("B", B), ("C", C),
                                  ("M1", M1), ("M2", M2), ("M3", M3)) if ok]
    if not branches:
        return None
    out = dict(ev)
    out.update(dict(
        oya_confirm_v2=1, conf_branch="/".join(branches),
        conf_T_date=b[t_idx]["date"], conf_S_date=b[s_idx]["date"],
        conf_branches=branches,
        conf_gap1=round(f["gap1"], 2), conf_gap2=round(f["gap2"], 2), conf_gap3=round(f["gap3"], 2),
        conf_upper1=round(f["upper1"], 2), conf_lower2=round(f["lower2"], 2),
        conf_lower3=round(f["lower3"], 2), conf_body3=round(f["body3"], 2),
        conf_amp2=round(f["amp2"], 2), conf_amp3=round(f["amp3"], 2),
        conf_cl2=round(f["cl2"], 3), conf_vr1=round(f["vr1"], 2), conf_vr3=round(f["vr3"], 2),
    ))
    return out


def confirm_next(code, b, idx, p):
    """T+1 确认：次日量比是否在 [conf_lo, conf_hi]（收盘后回填）"""
    if idx + 1 >= len(b) or idx <= 0:
        return None, "数据不足"
    ratio = b[idx + 1]["volume"] / b[idx]["volume"]
    ok = p["conf_lo"] <= ratio <= p["conf_hi"]
    return round(ratio, 2), ("确认通过" if ok else
                             ("放量过猛" if ratio > p["conf_hi"] else "缩量不足"))


def _load_oya_history():
    """已推过的奥雅信号（首推去重）：(date, code) 列表"""
    try:
        db = json.load(open(os.path.join(HERE, "predictions.json"), encoding="utf-8"))
        return [(d.get("date"), d.get("code")) for d in db
                if d.get("model") == MODEL_TAG and d.get("date") and d.get("code")]
    except Exception:
        return []


def _audit(cand):
    """复用现有审计 + 立信离线闸门；返回 (ok, blocked)"""
    import audit_check
    aud = audit_check.main([x["code"] for x in cand], verbose=False)
    blocked = []
    for x in cand:
        x["firm"] = aud.get(x["code"], {}).get("firm", "")
        if (aud.get(x["code"], {}).get("status") == "LIXIN"
                or lixin_gate.is_excluded(x["code"])):
            blocked.append(x)
    ok = [x for x in cand if x not in blocked]
    return ok, blocked


def build():
    p = PARAMS
    today = datetime.date.today().isoformat()
    NOW = datetime.datetime.now()
    # ── 2026-12-17 数据入口统一（用户定案）────────────────────────────────
    # 与其他三个模型（破位/莲花/怡达）一致：每日先由 market_store 拉取统一行情库，
    # 模型严格从行情库（common/state/market_daily）离线取数选样本，绝不再走独立
    # 联网补拉 / kline_cache.json 旧链路（该链路曾停在 T-1、被网关限流导致空榜）。
    # 样本池取统一行情库全市场代码（base_universe，约5580只）——不用过期 universe.json，
    # 避免漏掉当日命中票；名称从 base/universe 快照补，缺失则用代码占位。
    try:
        sys.path.insert(0, os.path.join(_REPO_ROOT, "common"))
        import common_lib as _cm
    except Exception as _e:
        raise RuntimeError("奥雅模型：统一行情库不可用（common_lib 导入失败）：%s" % _e)
    cache = R.datafetch.load_market_cache(count=320, end=os.environ.get("KLINE_END", ""))
    key = max((v[-1]["date"] for v in cache.values() if v), default="")
    if len(cache) < 1000 or not key:
        raise RuntimeError(f"奥雅模型：统一行情库数据异常（{len(cache)}只/基准日{key}），拒绝出榜")
    R.mark_cache(cache, key)
    # 样本池 = 统一库里有 K 线的全市场代码；名称优先用 universe 快照
    _name_map = {}
    for x in (_cm.load_universe() or []):
        if x.get("code"):
            _name_map[x["code"][2:] if x["code"][:2] in ("sh", "sz", "bj") else x["code"]] = x.get("name", "")
    pool = [{"code": c, "name": _name_map.get(c[2:] if c[:2] in ("sh", "sz", "bj") else c, c)}
            for c in cache.keys()]
    name = {x["code"]: x["name"] for x in pool}
    print(f"奥雅模型：统一历史库离线载入 {len(cache)} 只，基准日 {key}（严格离线·无联网补拉）")

    # 计算全市场因子（与 每日推荐 同源）+ 当日横截面打分
    rows = []
    def work(x):
        b = cache.get(x["code"])
        if not b or len(b) < 200:
            return None
        idx = len(b) - 1
        # 盘中当日K线不完整则退一根
        if idx >= 1 and b[-1]["date"] == today and (NOW.hour * 60 + NOW.minute) < 15 * 60 + 5:
            idx -= 1
        try:
            f = F.factors_at(b, idx, x["code"])
        except Exception:      # 个别票成交量/字段异常（除零等）→ 跳过，不影响全市场
            return None
        if not f:
            return None
        f["code"] = x["code"]; f["name"] = name.get(x["code"], "")
        f["_b"] = b; f["_idx"] = idx
        return f
    with ThreadPoolExecutor(max_workers=8) as ex:
        for r in ex.map(work, pool):
            if r:
                rows.append(r)
    if len(rows) < 1000:
        raise RuntimeError(f"奥雅模型：有效样本仅 {len(rows)} 只，拒绝出榜")
    dc = Counter(x["date"] for x in rows)
    base_date, nmax = dc.most_common(1)[0]
    if nmax < len(rows) * 0.95:
        raise RuntimeError(f"奥雅模型：基准日不一致（{base_date} 仅 {nmax}/{len(rows)}），拒绝出榜")

    maps = {k: sorted(r[k] for r in rows) for k in FACTORS}
    for r in rows:
        r["pct"] = [round(F.percentile(maps[k], r[k]), 4) for k in FACTORS]
        r["score"] = round(sum(W[k] * r["pct"][j] for j, k in enumerate(FACTORS)) / TOT * 100, 2)
    n_universe = len(rows)

    # ── 形态准入：奥雅3日确认策略（2026-12-19 起主榜）──
    #   今天 S 扫描「T=S-3 是奥雅提示日 + T+1~T+3 满足确认分支」的票；
    #   旧单日 T 形态不再直接入主榜（旧模型不达实盘标准），仅在日志中计数供对照。
    hits = []
    raw_today = 0
    for r in rows:
        b = r.pop("_b"); idx = r.pop("_idx")
        try:
            raw_today += 1 if detect(r["code"], b, idx, p) else 0
            cev = detect_confirmed(r["code"], b, idx, p)
        except Exception:
            cev = None
        if cev:
            r.update(cev)
            t_idx = idx - CONFIRM_PARAMS.get("lag_days", 3)
            # 易点共振/低位上影标注沿用原始奥雅提示日 T 的口径（仅备注）
            yd_date, yd_gap = yd_prior(b, t_idx)
            r["oya_yd_prior"] = 1 if yd_date else 0
            r["oya_yd_date"] = yd_date
            r["oya_yd_gap"] = yd_gap
            ls_date, ls_gap = low_shadow_prior(b, t_idx)
            r["oya_low_shadow"] = 1 if ls_date else 0
            r["oya_ls_date"] = ls_date
            r["oya_ls_gap"] = ls_gap
            r["date"] = b[idx]["date"]          # 新提示日 S（确认日）
            r["_b"] = b; r["_idx"] = idx
            hits.append(r)
    print(f"奥雅3日确认命中 {len(hits)} 只（基准日 {base_date}；当日原始T形态{raw_today}只仅作对照）")

    # 首推去重：同一只票 30 交易日内已推过则不再推（转为跟踪）
    hist = _load_oya_history()
    last_push = {}
    for d, c in hist:
        # 只看基准日之前的历史推送，排除当天自身（重推场景）
        if c and d and d < base_date and (c not in last_push or d > last_push[c]):
            last_push[c] = d
    # 2026-11-26 修复：把历史首推日并入日历再算间隔，避免历史日不在当前rows窗口时去重失效
    cal = sorted(set([x["date"] for x in rows] + list(last_push.values()) + [base_date]))
    di = {d: i for i, d in enumerate(cal)}
    fresh_hits = []
    followed = []
    for r in hits:
        lp = last_push.get(r["code"])
        if lp and lp in di and base_date in di and (di[base_date] - di[lp]) <= DEDUP_DAYS:
            r["oya_repeat"] = 1
            followed.append(r)
        else:
            fresh_hits.append(r)

    # 立信闸门（全市场名单，命中即剔）
    try:
        fresh_hits, lx = lixin_gate.apply(fresh_hits)
    except Exception:
        lx = []

    # 评分只用于排序；全量输出合格信号，不再限制 Top N 或板块配额
    # 2026-11-21 用户要求：易点共振票（先易点启动、后奥雅突破）重点推荐→排序置顶，
    # 组内仍按分数排。仅影响展示顺序，不改变准入（准入仍只看奥雅形态）。
    fresh_hits.sort(key=lambda x: (-x.get("oya_yd_prior", 0), -x["score"]))
    final = fresh_hits

    # 审计一票否决（在最终名单上）
    final, blocked = _audit(final)

    # 首推跟踪天数（沿用 predictions 里该票最早入选日）
    try:
        pdb = json.load(open(os.path.join(HERE, "predictions.json"), encoding="utf-8"))
    except Exception:
        pdb = []
    hist_all = {}
    for d in pdb:
        c, dt = d.get("code"), d.get("date", "")
        if c and dt and (c not in hist_all or dt < hist_all[c]):
            hist_all[c] = dt
    for x in final:
        first = hist_all.get(x["code"])
        if not first or first >= base_date:
            x["since"] = dict(first=base_date, days=1, fresh=True)
        else:
            b = cache.get(x["code"]) or []
            dates = [z["date"] for z in b]
            days = (dates.index(base_date) - dates.index(first) + 1
                    if first in dates and base_date in dates else 1)
            x["since"] = dict(first=first, days=max(1, days), fresh=False)
        x["dsc"] = 0          # 提示日 = 突破当天
        x["launch_gain"] = None

    return dict(
        allpicks=final[:], latpicks=final, cybpicks=[], blocked=blocked,
        shape_excluded=[], shape_excluded_total=0,
        lixin_excluded=lx, lixin_excluded_total=len(lx),
        base_date=base_date, universe=n_universe, pool=rows,
        followed=followed[:12], model=MODEL_TAG,
    )


def record(r):
    """写 predictions.json（带 model=v5-oya 标记，供首推去重与结算）。

    登记时间门槛（2026-12-10 用户定案）：仅交易日 15:00(北京)之后运行成功的批次
    才写入 predictions（历史跟踪/首推去重都读它）；盘中/非交易日测试运行不登记。
    「今日推荐.json」只是当日展示快照、不进历史跟踪，照常生成。"""
    try:
        _ok, _why = pick_rules.recording_allowed()
    except Exception as _e:
        _ok, _why = False, "登记门槛校验异常(%s)" % _e
    if not _ok:
        print("[oya] 跳过 predictions 台账登记：%s" % _why, flush=True)
    else:
        db = []
        f = os.path.join(HERE, "predictions.json")
        if os.path.exists(f):
            try:
                db = json.load(open(f, encoding="utf-8"))
            except Exception:
                db = []
        have = {(d.get("date"), d.get("code"), d.get("model")) for d in db}
        for x in r["latpicks"]:
            kind = "C-创科" if x.get("board") in ("创业板", "科创板") else "B-埋伏"
            pdate = x.get("date") or r["base_date"]     # 该票真实提示日（形态命中当天）
            k = (pdate, x["code"], MODEL_TAG)
            if k in have:
                continue
            db.append(dict(model=MODEL_TAG, kind=kind, date=pdate,
                           code=x["code"], name=x["name"], close=x["close"],
                           score=x["score"], factors=FACTORS, pct=x.get("pct"),
                           dsc=0, launch_gain=None, since=x.get("since"),
                           oya_probe_date=x.get("oya_probe_date"),
                           oya_pressure=x.get("oya_pressure"),
                           oya_break=x.get("oya_break"),
                           oya_vol_x=x.get("oya_vol_x"),
                           oya_breakdown=x.get("oya_breakdown"),
                           is_limit_up=x.get("is_limit_up"),
                           oya_mid_vr=x.get("oya_mid_vr"),
                           oya_mid_vs_probe=x.get("oya_mid_vs_probe"),
                           oya_low_ratio=x.get("oya_low_ratio"),
                           oya_stop=x.get("oya_stop"),
                           oya_yd_prior=x.get("oya_yd_prior"),
                           oya_yd_date=x.get("oya_yd_date"),
                           oya_yd_gap=x.get("oya_yd_gap"),
                           oya_low_shadow=x.get("oya_low_shadow"),
                           oya_ls_date=x.get("oya_ls_date"),
                           oya_ls_gap=x.get("oya_ls_gap"),
                           oya_confirm_v2=x.get("oya_confirm_v2"),
                           conf_branch=x.get("conf_branch"),
                           conf_T_date=x.get("conf_T_date"),
                           conf_S_date=x.get("conf_S_date"),
                           conf_gap1=x.get("conf_gap1"), conf_gap3=x.get("conf_gap3"),
                           conf_upper1=x.get("conf_upper1"),
                           conf_lower2=x.get("conf_lower2"), conf_lower3=x.get("conf_lower3"),
                           conf_body3=x.get("conf_body3"),
                           conf_amp2=x.get("conf_amp2"), conf_amp3=x.get("conf_amp3"),
                           conf_cl2=x.get("conf_cl2"),
                           conf_vr1=x.get("conf_vr1"), conf_vr3=x.get("conf_vr3")))
        json.dump(db, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    out = dict(base_date=r["base_date"], universe=r["universe"],
               generated=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
               model=MODEL_TAG, PICKS=r["latpicks"], blocked=r["blocked"],
               followed=r.get("followed", []))
    json.dump(out, open(os.path.join(HERE, "今日推荐.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def legacy_ref(rows, topn=3):
    """旧 v3.1 参照：用同一份已算好的 rows，按旧口径(新鲜度分层+打分+buyable)挑 Top N。
    只作对照展示，不进主榜、不结算、不推送为推荐。"""
    try:
        ref = [x for x in rows if R.buyable(x)]
        def tier(x):
            d = x.get("dsc", 99)
            return 0 if d <= 1 else (1 if d <= 3 else 2)
        ref.sort(key=lambda x: (tier(x), -x["score"]))
        # 立信过滤（复用已加载名单）
        ref = [x for x in ref if not lixin_gate.is_excluded(x["code"])]
        mains = [x for x in ref if x.get("board") not in ("创业板", "科创板")]
        cybs = [x for x in ref if x.get("board") in ("创业板", "科创板")]
        out = mains[:2] + cybs[:1]
        if len(out) < topn:
            used = {x["code"] for x in out}
            out += [x for x in ref if x["code"] not in used][:topn - len(out)]
        return out[:topn]
    except Exception:
        return []


def render_legacy_md(ref):
    if not ref:
        return []
    md = ["### 📎 旧模型 v3.1 参照（仅供对照，非今日主推）"]
    for x in ref:
        md.append(f"- {x['name']} `{x['code']}` 分{x['score']:.0f}　"
                  f"启动第{x.get('dsc',99)+1 if x.get('dsc',99)<99 else '?'}天")
    md.append("")
    return md


def render_oya_md(r, theme_tags=None):
    """当日主推：每只 1 行；theme_tags 为四模型共用的题材归属精简标签"""
    theme_tags = theme_tags or {}
    md = []
    fp = r.get("latpicks", [])
    md.append("### 🎯 今日主推（奥雅3日确认评分 Top6）")
    if not fp:
        md.append("　今日无完成3日确认的奥雅新提示日（宁缺勿滥，不硬凑）。")
    # 2026-11-30：若已按评分Top6筛选（带 _score），严格按评分降序展示，不再按易点重排；
    # 否则沿用旧逻辑（易点共振票置顶）。
    if any(x.get("_score") is not None for x in fp):
        fp = sorted(fp, key=lambda x: -(x.get("_score") or 0))
    else:
        fp = sorted(fp, key=lambda x: -x.get("oya_yd_prior", 0))
    for i, x in enumerate(fp, 1):
        probe = x.get("oya_probe_date") or "—"
        tags = []
        if x.get("oya_breakdown"):
            tags.append("洗盘")
        mv = x.get("oya_mid_vs_probe")
        if mv is not None and mv < 0.45:
            tags.append("缩量")
        if x.get("is_limit_up"):
            tags.append("🔴涨停")
        # 共振标识精简（2026-11-26）：只留符号+简称，日期细节见台账
        if x.get("oya_yd_prior"):
            tags.append(f"⭐易点{x['oya_yd_date'][5:]}")
        if x.get("oya_low_shadow"):
            tags.append(f"📍低位影{x['oya_ls_date'][5:]}")
        # 🌱低位启动保送位（2026-12-10）：评分垫底但符低位启动形态，单独醒目标注供重点观察
        if x.get("_lowstart"):
            tags.insert(0, "🌱低位启动")
        # 📈试盘长上影（2026-12-14）：试盘日上影回落>=10%强前兆，胜率57%vs基准26%
        if x.get("_long_upper"):
            tags.append("📈试盘长上影")
        tag = f" [{'/'.join(tags)}]" if tags else ""
        _sc = f" 评分{x['_score']}" if x.get("_score") is not None else ""
        _c = "".join(ch for ch in str(x["code"]) if ch.isdigit())[-6:]
        _theme = ("｜" + theme_tags[_c]) if theme_tags.get(_c) else ""
        _ls = " ←慧博式苗子,重点盯" if x.get("_lowstart") else ""
        _lu = " ←长上影试盘,重点盯" if x.get("_long_upper") else ""
        _cf = ""
        if x.get("conf_branch"):
            _ct = (x.get("conf_T_date") or "—")[5:]
            _cf = f" 确认分支{x['conf_branch']}(T={_ct}→S={x.get('conf_S_date', '—')[5:]})"
        md.append(
            f"{i}. **{x['name']}** `{x['code']}` 收{x['close']} ({x['day_chg']:+.1f}%) "
            f"试盘{probe[5:]} 破+{x.get('oya_break', 0):.0f}% 量{x.get('oya_vol_x')}×{tag}{_sc}{_theme}{_ls}{_lu}{_cf}")
    md.append("")
    return md


def render_samples_md():
    """推文结尾的三个标杆样本（用户 2026-11-20 要求）：奥雅/冰山/果麦，
    展示试盘→突破的关键形态与后续表现，作为模型原型参照。"""
    return [
        "---",
        "📐 **模型原型样本**（奥雅式形态标杆）",
        "- **奥雅股份** `sz300949`：试盘 09-08/压力25.50 → 突破 10-21（次日量比1.6）→ 5日最高浮盈 **+44%**",
        "- **冰山冷热** `sz000530`：试盘 09-03/压力5.67 → 突破 10-13（涨停）→ 5日累计 **+42%**",
        "- **果麦文化** `sz301052`：试盘 09-01/压力27.30 → 突破 10-12（涨停）→ 5日最高浮盈 **+31%**",
        "",
    ]


STOP_FILE = "oya_follow_stop.json"   # 破位停止台账：code -> 首推日（已宣告停止，不再推送）


def _load_stopped():
    try:
        return json.load(open(os.path.join(HERE, STOP_FILE), encoding="utf-8"))
    except Exception:
        return {}


def _save_stopped(d):
    json.dump(d, open(os.path.join(HERE, STOP_FILE), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def _first_picks():
    """从 predictions 取所有 v5-oya 首推（每只票取最早首推日），返回 [{code,name,date,stop,close}]"""
    try:
        db = json.load(open(os.path.join(HERE, "predictions.json"), encoding="utf-8"))
    except Exception:
        return []
    first = {}
    for d in db:
        if d.get("model") != MODEL_TAG or not d.get("code") or not d.get("date"):
            continue
        c, dt = d["code"], d["date"]
        if c not in first or dt < first[c]["date"]:
            first[c] = dict(code=c, name=d.get("name", ""), date=dt,
                            close=d.get("close"), stop=d.get("oya_stop"),
                            pressure=d.get("oya_pressure"))
    return list(first.values())


def _c0_px(x, ret):
    """由首推收盘价与累计涨幅反推当前价"""
    c0 = x["close"] or 0
    return c0 * (1 + ret / 100.0)


def _vol_ma(b, j, n=5):
    """第 j 根之前 n 根（不含 j）的均量"""
    w = b[max(0, j - n):j]
    if not w:
        return 0.0
    return sum(z.get("volume", 0) for z in w) / len(w)


MAX_DRAWDOWN = 10.0   # 高点回撤止损线（2026-12-07）：收盘较持有期【最高收盘价】回撤≥10%即停止跟踪
                      # 高点统一用收盘价口径（用户2026-12-07修订：飞利信高点=4.74即12-02涨停收盘价，非盘中4.75），
                      # 避免盘中插针误判。依据：2026全市场1461命中回测，收盘口径回撤10%后仅9.2%能收复前高，
                      # 续持收益为负、胜率<40%；全程未回撤5%的样本持有到末平均+7.59%/胜率83.3%。

def _bad_signals(b, i, stop, upto=None):
    """提示日之后逐根扫描，返回最早出现的看跌/终止信号 (日期, 原因, 说明)
       终止信号五类：破位（收盘跌破止损线）/ 单日大跌≥7% / 高点回撤≥10% / 放量下跌 / 阴包阳
       2026-12-02 用户修订：新增「单日大跌≥7%」硬止损（相对前收盘，不看量），避免汇洲智能12-01缩量跌8%漏判。
       2026-12-07 用户修订：新增「高点回撤≥10%」——收盘较持有期【最高收盘价】回撤达阈值即停，
       弥补"每天跌5%、连跌3天从高点回撤15%"时单日规则永不触发的漏洞（飞利信案例）。
       高点统一用收盘价（非盘中最高价），避免插针误判：飞利信高点=4.74(12-02涨停收盘)而非盘中4.75。
       upto：扫描上界（不含），用于微信5日展示窗口；None=扫到末尾。"""
    end = upto if upto is not None else len(b)
    peak = b[i]["last"] if i < len(b) else 0.0            # 持有期最高收盘价（含提示日）
    for j in range(i + 1, end):
        z = b[j]
        prev = b[j - 1] if j > 0 else None
        peak = max(peak, z["last"])                       # 逐根更新峰值（收盘价口径）
        # 1) 破位：收盘跌破止损线
        if z["last"] < stop:
            return z["date"], "破位", f"收盘{z['last']:.2f}跌破止损{stop}"
        # 2) 单日大跌：较前一日收盘跌幅≥7%（不看量，硬止损）
        if prev and prev.get("last"):
            daychg = (z["last"] / prev["last"] - 1) * 100
            if daychg <= -7.0:
                return z["date"], "单日大跌", f"较前收盘{prev['last']:.2f}单日{daychg:.1f}%（≥7%硬止损）"
        # 3) 高点回撤：收盘较持有期最高价回撤≥MAX_DRAWDOWN（不看量、不看单日）
        if peak > 0:
            dd = (z["last"] / peak - 1) * 100
            if dd <= -MAX_DRAWDOWN:
                return z["date"], "高点回撤", f"收盘{z['last']:.2f}较最高{peak:.2f}回撤{dd:.1f}%（≥{MAX_DRAWDOWN:.0f}%止损）"
        # 4) 放量下跌：跌幅≥5% 且 成交量≥前5日均量×1.5
        if prev:
            vma = _vol_ma(b, j, 5)
            chg = (z["last"] / prev["last"] - 1) * 100 if prev["last"] else 0.0
            if chg <= -5.0 and vma > 0 and z.get("volume", 0) >= vma * 1.5:
                return z["date"], "放量下跌", f"{chg:.1f}%且量{z.get('volume',0):.0f}≥前5日均量×1.5"
        # 5) 阴包阳：当日阴线实体完全吞没前一日阳线实体
        if prev and prev["last"] > prev["open"] and z["last"] < z["open"]:
            if z["open"] >= prev["last"] and z["last"] <= prev["open"]:
                return z["date"], "阴包阳", f"开{z['open']:.2f}收{z['last']:.2f}吞没前日阳线"
    return None, None, None


FOLLOW_DAYS = int(pick_rules.history_days("zhushanglang", 5))   # 微信「历史跟踪」窗口：首推后最多5个交易日（四模型统一真源；后台g10结算不受影响）
GAPDOWN_TH = -2.0  # 跳空低开提示阈值（用户2026-12-07要求）：开盘较前收≤-2%即在历史跟踪中标注提示
                   # 依据：2026全市场880个低开样本，低开后继续上涨概率仅约39%、当日翻红率24.2%。


def _gapdown_note(b, i, upto):
    """扫描首推后窗口内的跳空低开（开盘较前收≤GAPDOWN_TH%），返回提示文本；无则空串。
       只做标注提示，不改变跟踪/停止状态（停止由 _bad_signals 的五类信号管）。
       2026-12-07 用户补充：低开且收盘继续收阴（收盘<开盘）要重点提示——这是回测里最差的
       「低开深跌」子类(上涨概率37.9%、创持有新高概率仅32.5%)。
       显示最新一次低开的日期/幅度/是否收阴/当日涨跌，附统计结论。"""
    note = ""
    end = upto if upto is not None else len(b)
    for j in range(i + 1, end):
        if j <= 0 or j >= len(b):
            continue
        prev = b[j - 1]["last"]
        if not prev:
            continue
        gap = (b[j]["open"] / prev - 1) * 100
        if gap <= GAPDOWN_TH:
            day = (b[j]["last"] / prev - 1) * 100
            close_red = b[j]["last"] < b[j]["open"]      # 收盘继续收阴（收盘<开盘）
            if close_red:
                note = (f"🚨跳空低开{gap:.1f}%且收阴({b[j]['date'][5:]}当日{day:+.1f}%)"
                        f"｜低开收阴上涨概率仅38%/创新高仅33%，警惕")
            else:
                note = (f"⚠跳空低开{gap:.1f}%({b[j]['date'][5:]}低开高走当日{day:+.1f}%)"
                        f"｜低开后上涨概率约39%")
    return note



def _buytime_note(b, i, upto=None):
    """根据提示日(T)后第一天(T+1)的表现，标注「最优买点时机」（2026-12-10 用户要求）。
       依据：2026全年1583个奥雅命中回测（统一T+5收盘卖出、只改买入日）——
         全样本越晚买越稳：T+1开盘大跌率45% → T+3开盘39%、均值-0.47%最优。
         分T+1形态(站在T+1收盘、信息可得)：
           · T+1收阳温和 → T+3开盘(均值+0.27%/大跌33%)
           · T+1大跌≤-3% → T+2开盘抢反弹(唯一例外，-0.47%)
           · T+1大幅高开>3% → T+3尾盘(大跌30%最低)
           · T+1缩量阴/平开 → T+3开盘；放量阴 → T+3尾盘
           · 贝因美式(小高开缩量阴) → T+3开盘，T+1开盘追最差
       返回简短标签；无 T+1 数据返回空串。只做提示，不改变跟踪/停止状态。"""
    end = upto if upto is not None else len(b)
    if i + 1 >= len(b) or i + 1 >= end:
        return ""
    t0, t1 = b[i], b[i + 1]
    prev = t0["last"]
    if not prev or not t1.get("open"):
        return ""
    gap = (t1["open"] / prev - 1) * 100
    chg = (t1["last"] / prev - 1) * 100
    vr = (t1["volume"] / t0["volume"]) if t0.get("volume") else 0
    yin = t1["last"] < t1["open"]
    if chg <= -3:
        return f"🎯最优买点=T+2开盘抢反弹(T+1大跌{chg:.1f}%)"
    if yin:                              # 收阴：看量能
        if vr < 1:
            return "🎯最优买点=T+3开盘(T+1缩量阴洗盘)"
        return "🎯最优买点=T+3尾盘(T+1放量阴)"
    if gap > 3:                          # 收阳但大幅高开：勿追
        return f"🎯最优买点=T+3尾盘(T+1高开{gap:.1f}%勿追)"
    if chg >= 5:
        return f"🎯最优买点=T+3开盘或放弃(T+1大涨{chg:.1f}%)"
    if chg > 0:
        return f"🎯最优买点=T+3开盘(T+1收阳{chg:+.1f}%)"
    return "🎯最优买点=T+3开盘(T+1平开)"


def render_follow_md(r, whitelist=None):
    """历史推荐跟踪（微信正文展示口径）：
       · 首推后5日内、累计跌幅≤7%的票继续展示（2026-12-09修正：原"ret>0才跟"架空了用户2026-12-02定的-7%静默剔除线，
         导致贝因美-0.87%这类小幅回落票被误剔除）；跌破-7%或触发终止信号才退出；
       · 终止信号五类：破位 / 单日大跌≥7% / 高点回撤≥10% / 放量下跌 / 阴包阳，命中即标注说明、写停止台账，之后不再推送；
       · 已停止的票永久退出跟踪。
       · 2026-11-30：whitelist 非空时只跟曾进入评分Top6的票（推送历史白名单）。
       · 2026-12-02：微信历史跟踪窗口收敛为【首推后5个交易日】，超出即静默退出不再展示；
                     注意——这只是微信展示口径，后台 feedback 的 g10 结算仍为10日，不受影响。"""
    picks = _first_picks()
    if whitelist is not None:
        picks = [x for x in picks if (x["code"], x["date"]) in whitelist]
    if not picks:
        return []
    cache, _ = R.load_cache()
    if not cache:
        return []
    stopped = _load_stopped()
    md = [f"### 🔁 历史Top6跟踪（首推后{FOLLOW_DAYS}日内、跌幅≤7%仍展示｜破位/单日大跌≥7%/高点回撤≥10%/放量下跌/阴包阳即停｜跳空低开收阴会提示｜附🎯最优买点）"]
    active, just_stopped = [], []
    for x in picks:
        code = x["code"]
        if stopped.get(code) == x["date"]:      # 已宣告停止，永久退出
            continue
        b = cache.get(code)
        if not b:
            continue
        idxs = [i for i, z in enumerate(b) if z["date"] == x["date"]]
        if not idxs:
            continue
        i = idxs[0]
        c0 = x["close"] if x["close"] else b[i]["last"]
        stop = x["stop"] if x["stop"] else round(b[i]["low"] * 0.96, 2)
        # 微信展示窗口：首推后最多 FOLLOW_DAYS 个交易日，超出即静默退出（不再展示）
        # 2026-12-10 修正：终点必须是【基准日】，不是固定 i+1+FOLLOW_DAYS。
        #   旧逻辑固定取首推后5根K线，与基准日无关 → 老票(如青山纸业首推11-19)无论基准日
        #   是哪天都只看到11-20~11-27、永远显示"第6日"、永不超时退出，属于错误展示。
        #   新逻辑：取 首推后 到 基准日 的K线；跨度>FOLLOW_DAYS 即静默退出。
        base_date = r.get("base_date") if isinstance(r, dict) else None
        bidxs = [k for k, z in enumerate(b) if base_date and z["date"] == base_date]
        end = bidxs[0] if bidxs else i + FOLLOW_DAYS   # 基准日在b中的位置；取不到则退回旧行为
        # 只取窗口内的K线计算展示收益/最高，终止信号也只在窗口内扫描
        after = b[i + 1:end + 1]
        if not after:            # 首推当日，尚无后续交易日
            continue
        if len(after) > FOLLOW_DAYS:   # 首推已超5个交易日 → 静默退出，不再展示
            continue
        sd, sreason, sdetail = _bad_signals(b, i, stop, upto=end + 1)
        last = after[-1]["last"]
        ret = (last / c0 - 1) * 100
        # 2026-12-02 用户要求：历史跟踪累计跌幅≥7%(现价相对首推价)→静默剔除，不再推送
        if ret <= -7.0:
            continue
        hi = max((z["high"] for z in after), default=c0)
        hi_ret = (hi / c0 - 1) * 100
        days = len(after)
        # 2026-12-07 用户要求：窗口内若出现跳空低开（开盘较前收≤-2%），标注提示（不改变跟踪状态）
        gap_note = _gapdown_note(b, i, end + 1)
        # 2026-12-10 用户要求：结合提示日后第一天(T+1)表现，标注最优买点时机，便于判定
        buytime_note = _buytime_note(b, i, end + 1)
        if sd:
            just_stopped.append((x, ret, hi_ret, stop, days, sd, sreason, sdetail, gap_note, buytime_note))
        else:
            # 2026-12-09：跌幅≤7%的票也继续展示（前面 ret<=-7 已 continue），
            # 不再用 ret>0 把小幅回落票静默剔除；状态词由 ret 正负决定
            active.append((x, ret, hi_ret, stop, days, gap_note, buytime_note))
        # 窗口外（首推已超5日）且窗口内未触发终止信号：静默退出，不展示也不写台账

    # 历史段题材标签（2026-12-09 修正）：
    #   主标签用 display_tag_codes（「题材·R0.xx·跟涨X·退潮Y」，四模型统一），
    #   radar_follow_tags 的炸板/题材退潮状态作附加补充，不替代主标签。
    _ftags, _radar, _strength = {}, {}, {}
    try:
        import theme_attr as _ta
        _fdate = r.get("base_date") if isinstance(r, dict) else None
        _fcodes = [x["code"] for x, *_ in active] + [x[0]["code"] for x in just_stopped]
        if _fcodes:
            _c6 = lambda c: "".join(ch for ch in str(c) if ch.isdigit())[-6:]
            _six = [_c6(c) for c in _fcodes]
            # 2026-12-09 用户定稿：题材·R0.xx·跟涨X·退潮Y（与主推/四模型统一）
            _ftags = _ta.display_tag_codes(_six, date=_fdate) or {}
            try:
                _radar = _ta.follow_tags(_fcodes, date=_fdate) or {}
            except Exception:
                _radar = {}
            # 回调抗跌强势标注（2026-12-10）
            _strength = {}
            try:
                import pullback_strength as _PBS
                for _r in _PBS.judge_codes(_six, end=_fdate):
                    _strength[_r["code"]] = {"★强势": "↗强势", "准强势": "↗偏强", "×弱势": "↘弱势"}.get(_r.get("tag"), "")
            except Exception:
                _strength = {}
    except Exception as _e:
        print("  [警告] 奥雅历史段题材标签失败(不影响推送):", _e)
    def _ftag(code):
        _c = "".join(ch for ch in str(code) if ch.isdigit())[-6:]
        parts = []
        base = _ftags.get(_c, "")
        st = _strength.get(_c, "")
        # 2026-12-19：display_tag_codes 已内置强弱势标注，避免重复拼
        if base and st and base.rstrip().endswith(st):
            parts.append(base)
        elif base:
            parts.append(base + ("·" + st if st else ""))   # 题材·r·直白标签·强势标注
        elif st:
            parts.append(st)
        if _radar.get(_c):                                 # 雷达返回的是6位码key
            parts.append(_radar[_c])                       # 退潮/炸板等状态附加
        return ("｜" + "｜".join(parts)) if parts else ""

    # 未触发终止信号且仍上涨：一直跟
    for x, ret, hi_ret, stop, days, gap_note, buytime_note in active:
        if ret >= 20:
            flag, state = "🔥", "仍强势"
        elif ret > 0:
            flag, state = "↗", "仍上涨"
        else:
            flag, state = "➖", "小幅回落未破位"
        tail = f"｜{gap_note}" if gap_note else ""
        bnote = f"｜{buytime_note}" if buytime_note else ""
        _line = (f"- {flag} **{x['name']}** `{x['code']}`{_ftag(x['code'])} 首推{x['date']} 第{days+1}日｜"
                 f"现价{_c0_px(x, ret):.2f}　累计 **{ret:+.1f}%**（最高{hi_ret:+.1f}%）｜"
                 f"止损{stop} {state}{tail}{bnote}")
        # 持有决策信号（题材退潮/炸板/高点回撤 → 拿/减/走）
        if hold_signal is not None:
            _c6 = "".join(ch for ch in str(x['code']) if ch.isdigit())[-6:]
            _hint = hold_signal.hold_hint(
                ret=ret, hi_ret=hi_ret,
                theme_tag=_ftags.get(_c6, ""), radar_tag=_radar.get(x['code'], ""),
                strength=_strength.get(_c6, ""), days=days + 1, model="oya",
                max_hold=3)
            if _hint:
                _line += f" ｜决策:{_hint}"
        md.append(_line)
    # 刚触发终止信号：说明一次并写入台账
    for x, ret, hi_ret, stop, days, sd, sreason, sdetail, gap_note, buytime_note in just_stopped:
        tail = f"｜{gap_note}" if gap_note else ""
        bnote = f"｜{buytime_note}" if buytime_note else ""
        md.append(f"- ⛔ **{x['name']}** `{x['code']}`{_ftag(x['code'])} 首推{x['date']}｜"
                  f"{sd} {sreason}（{sdetail}）　跟踪终止，累计{ret:+.1f}%（最高{hi_ret:+.1f}%）{tail}{bnote}")
        stopped[x["code"]] = x["date"]
    if just_stopped:
        _save_stopped(stopped)
    if not active and not just_stopped:
        return []
    md.append("")
    return md
