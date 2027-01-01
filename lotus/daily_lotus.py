#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
莲花模型 · 每日选股推送（统一流水线版 · 两段式 · V4.5三分支+期间量能形态）
==================================================
按仓库共同前置层契约接入，与其他模型（yida/kaizhong/low_shadow 等）一致：
  · 样本池：读 common/state/universe.json（已剔除 ST/立信/监管立案/次新）
  · K线：读 common/state/klines 共享缓存（ctx.kline，严格离线）
  · 台账：ctx.record() 落盘，自动进入次日统一回溯（条件④）
  · 推送：复用 common/notify.py（PushPlus，token 从 PUSHPLUS_TOKEN 环境变量读）

两段式微信推送（2026-12-21 用户决定：老逻辑全部停用，只推12-19更新后的新逻辑）：
  第一段【当日推送】  —— 当日 V4.0 双分支（放量/缩量）全部命中
  第二段【历史样本观察】—— 最近已推 V4.0 双分支样本的后续表现（统一复盘口径）
  已停用老逻辑：scan_fierce 洗盘坑(V2.2)、scan_retrace 莲花重点1二次买点(V1.2)、
                 g1~g4 四闸门精选层(V2.8已删)、旧单日T+2最高价口径。

唯一选股逻辑：
  A. 原始买点：涨停突破后3~6日下探实体中位线并回升（黄金坑），提示日=下探回升当日；
     V2.8 起删除精选层：四闸门(g1~g4)仅作诊断字段gates保留，不再决定推送资格，
     主策略全部命中与"精选池"同等进入第一段与台账（统一口径回溯胜率：全部60.0% vs 精选59.1%，
     四闸门只在回撤/超额上占优，胜率无优势，用户2026-12-19决定删除）。
     V2.9 大涨日B前10交易日无涨停：排除上涨途中接力涨停被当突破；三黄金样本全保留；
     回测胜率60%→64.4%/t0.82→1.55/回撤-34%→-25%/超额t1.43→2.07。
     V3.0 大涨日B→提示日T区间须有开盘跳空≤-1%：黄金坑=跳空挖坑→下探→回升；
     三黄金样本最深跳空-3.90%/-1.96%/-3.31%全保留；剔除无跳空阴跌破位票(湘电/冠石/高新)。
     V3.1 提示日实体(收-开)/开≥1.0%：金针探底后回升收阳，排除低开弱反弹(六国化工0.87%/600810 0.28%)；
     三黄金样本实体3.64%/2.81%/2.22%全保留。阈值由2.0%放宽到1.0%(用户2026-12-19决定，
     因2.0%样本骤减/误伤盈利票)。1.0%: 2025+2026全样本73→41只，胜率63.4%/t1.80，
     2025胜率55%/均值+0.27%转正；2026保留21只(新纳入6只胜率66.7%均值+1.45%)。
     V4.0 七黄金样本双分支（2026-12-19）：分析B→T(大涨日后3~6日)区间量能/跳空/下影线回升后，
     把原单一路径升级为两条并列分支，必须覆盖用户给定七条黄金样本(城地/江南/莲花/四川长虹/
     獐子岛/长虹美菱/证通电子)：
       ① 放量型：B+1~T 均量 ≥2.0×B日量，提示日实体≥0.7%，区间最深跳空≤-1%，前10日涨幅≤12%；
       ② 缩量回踩型：B+1~T 均量 <2.0×B日量，且 前10日涨幅≤5.5%、提示日实体≥2.0%、
          回撤≥6.5%、下影线/前收≥1.3%、收盘位于振幅≥55%、自低点回升/前收≥3.5%、
          区间低开≥1%天数≥2、提示日低开≤-0.55%、区间最深跳空≤-1.9%、
          区间量CV≤0.4、提示日量/区间前期均量 0.55~1.0、下探深度≥25%。
     两分支并集（2025-2026全市场，T+1开盘买/T+3收盘卖/扣费0.16%）：
     216只，扣费后胜率59.3%、单笔净期望+1.71%、t=3.69；2025 62.5%/+1.25%，
     2026 57.4%/+1.99%；2026年1-10月(不含黄金样本期) 53.8%/+1.07%；7/7黄金样本全通过。
     6仓位组合年化+27.3%、相对等权全市场年化超额+19.2pct、最大回撤-10.1%。
     V4.1(2026-12-29)：墓碑线出货确认过滤——B+1~T-1 区间出现高开≥5%/上影≤1%/
     实体≤-5%/量≥1.5x前日 且次日续跌≥3% 的墓碑线出货形态即剔除（蒙娜丽莎12-24
     墓碑线→12-25跌停被拦）；单根墓碑线次日企稳属洗盘保留（长虹美菱11-18→11-19 +0.8%）。
     全样本(2025-01~2026-12-18,5582只,248→222条)：胜率59.68%→61.71%、净期望
     +1.938%→+2.223%、t4.23→4.47、年化超额+240.3%→+243.6%、6仓回撤-12.01%→-9.35%，
     六项全过+三项补充验证全过+七黄金7/7。严格无前视(k+1≤T)。
     T+1开盘买、T+3收盘卖（统一扣费口径）。
     v3.0 全样本复核(common/BACKTEST_SPEC_v3.md，脚本 lotus/backtest_v4.py，
     结果 lotus/backtest_v4_result.json)：全市场4439只/2024-06~2026-12 共263条，
     胜率57.03%、净期望+1.268%、t=3.135、年化超额+134.08%、6仓组合回撤-10.58%、
     正期望月20/30最差月-8.13%；七黄金7/7。按2026-12-19修正标准
     （胜率>55%、净期望≥+0.3%均不设上限，t>2，正期望月占比≥60%，超额>10%，回撤>-20%）：
     六项全达标，判定 ✅可实盘。
     V2.1 口径重构：涨幅统一为前收分母；大涨日改为按板块涨停判定（主板10%/双创20%）。
  B. 莲花重点1（江南化工式二次买点）：历史莲花提示日后走出≥10%趋势，
     今日出现缩量不跌日（量比<0.7、跌幅>-3%、收盘≥提示日收盘）→ 当日提示二次上车点。

运行：
  python3 lotus/daily_lotus.py                # 正式：选股+落台账+推送
  python3 lotus/daily_lotus.py --no-push      # 调试：只选股落台账，不推送
"""
import os
import sys
import json
import glob
import argparse
import numpy as np

# 仓库 common 层在上级目录
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "common"))

import kit
import notify as common_notify
# 四模型统一口径（提示日因果判定 + 历史跟踪窗口），唯一真源 common/pick_rules.py
try:
    import pick_rules
except Exception:                      # 独立运行兜底：与 common/pick_rules.py 保持一致
    class pick_rules:                  # type: ignore
        @staticmethod
        def history_days(model, default=None):
            return {"yida": 3, "lotus": 3, "powei": 5, "zhushanglang": 5}.get(model, default)

OBS_DAYS = pick_rules.history_days("lotus", 3)   # 莲花历史观察窗口（交易日，含提示日）
try:
    import theme_attr   # 通用题材归属判定（共享K线+按天缓存，四模型共用）
except Exception as _e:
    theme_attr = None
    print("[lotus] 题材归属模块加载失败(不影响推送): %s" % _e, flush=True)
try:
    import pullback_strength as _PBSTR   # 回调抗跌强势标注（2026-12-10）
except Exception as _e:
    _PBSTR = None
    print("[lotus] 强势标注模块加载失败(不影响推送): %s" % _e, flush=True)

# ---- 参数（与 lotus/config.json 保持一致）----
# V2.1 口径：涨幅统一为「前收分母」标准口径；大涨日按板块判定——
#   主板(60/00)：封10%涨停价；北交所(8/4)：封30%涨停价；
#   双创(创业板30/科创板688)：涨幅≥10%（不要求20%涨停，保留10~15%的创业板形态样本）。
# brk=10.0 为双创涨幅门槛与主板涨停幅度参考，实际判定见 is_limit_up()。
# V4.4(2027-01-01)：新增第三分支「浅踩+次日确认」——B涨停→浅踩(未跌穿中位线)→次日放量反包确认才提示。
#   用户拍板纳入六只：001298好上好、300606金太阳、600985淮北矿业、301061匠心家居、603897长城科技、002235安妮股份。
#   全样本(4271只/2025-01~2026-12-31)：261→267条、胜率61.69%→61.87%、期望+2.343%→+2.611%、
#   t4.92→5.56、评分卡6/8→7/8、6仓回撤-6.71%持平；六条+三项验证全过、production_qualified=True。
# V4.3(2026-12-31)：纳入中新赛克002912(B=12-21涨停vr=1.15/amp=31.2% → T=12-28放量提示，+20.85%)。
# 全样本A/B(4271只/2025-01~2026-12-31)：B日量比1.5→1.1、20日平台振幅0.30→0.32，
# 190条→261条(首次过200门槛)、胜率62.11%→61.69%/期望+2.268%→+2.343%/t4.41→4.92/
# 年化超额+298.17%/6仓回撤-6.60%→-6.71%/最差月-3.30%；六条+三项验证全过、评分卡6/8、
# production_qualified=True、tradable=True；黄金(universe内)7/7；±10%扰动4/4通过。
P_BASE = dict(cv=0.09, amp=0.32, brk=10.0, vr=1.1, gap=(3, 6), vcv=0.50,
              pullback_min=3.0, pre_big_limit=10)  # V4.3量比≥1.1/振幅≤32%/回撤≥3%; V2.9大涨日B前10无涨停
# V4.0 七黄金样本双分支（2026-12-19 全市场特征分析后设定）；V4.2（2026-12-30）放宽三条误杀条件
# 放量型：B→T 区间均量≥2×B日量，提示日实体≥0.7%（纳入长虹美菱0.71%），
#         区间最深跳空≤-0.5%(V4.2原-1.0%)，前10日涨幅≤12%（容纳证通电子10.17%，仍排除极端追高）。
# 缩量回踩型：区间均量<2×B日量但量能形态健康（提示日相对区间前期缩量0.55~1.0、
#         量CV≤0.4），同时要求跳空挖坑（区间≥2次低开≥1%、最深≤-1.9%、提示日低开≤-0.35%(V4.2原-0.55%)）、
#         下影线回升（下影≥1.3%前收、收盘位于振幅≥55%、自低点回升≥3.5%）、
#         控制前期涨幅（前10日≤5.5%）、实体≥2.0%、回撤≥6.5%、下探深度≥25%。
P_MAIN = dict(
    body_tip_min=0.7,
    high_vol_avg_min=2.0, high_pre10_max=12.0, high_gap_deep_max=-0.5,
    low_vol_avg_max=2.0, low_pre10_max=5.5, low_body_tip_min=2.0,
    low_pullback_min=6.5, low_lower_pct_min=1.3, low_close_loc_min=0.55,
    low_rebound_prev_min=3.5, low_gap_n_le1_min=2, low_gap_T_max=-0.35,
    low_vol_cv_max=0.40, low_vol_T_prevavg_min=0.55, low_vol_T_prevavg_max=1.0,
    low_gap_deep_max=-1.9, low_depth_min=25.0,
)
# V4.2(2026-12-30)：三条「误杀好票」条件温和放宽——单条件消融显示原门槛筛掉的样本
# 回撤≥5%筛10条(胜率70%/期望+4.905%)、缩量T跳空≤-0.55%筛45条(66.7%/+2.003%)、
# 放量最深跳空≤-1%筛8条(75%/+2.670%)。合并(3.0/-0.35/-0.5)全样本238条：
# 胜率61.71%→62.61%、净期望+2.223%→+2.393%、t4.47→4.95、年化超额+243.6%→+282.6%、
# 6仓回撤-9.35%持平、黄金7/7；六项+v3.1三项补充验证全过(n_trials=8多重检验)。
# V3.1 body_tip_min: 提示日实体(收盘-开盘)/开盘≥1.0%，排除"低开弱反弹/没收回来"的假坑
# (六国化工实体0.87%亏11%/600810实体0.28%亏10.5%被剔除)。黄金样本实体3.64%/2.81%/2.22%全保留。
# 阈值选择：原2.0%样本骤减(2026仅15只)、误伤盈利票(000541+9.92%)，用户2026-12-19决定放宽至1.0%。
# 1.0%: 2025+2026全样本73→41只，胜率63.4%/t1.80；2025胜率55%/均值+0.27%转正；2026保留21只(新纳入6只胜率66.7%均值+1.45%)。
# V3.0 gap_deep: 大涨日B→提示日T区间内至少有一根开盘跳空(open/前收-1)≤该值，
# 排除"无跳空、阴跌破位"的失败票(湘电-0.88%/冠石-0.16%/高新-0.90%)。
# 三黄金样本区间最深跳空: 城地-3.90%/江南-1.96%/莲花-3.31%，全部保留。
# 统一口径回测: 胜率64.4%→71.0%/t1.55→2.56/回撤-25.4%→-14.0%/超额t2.07→2.83。

# 四闸门诊断参数：V1.6 起 G1 上限 3%→4%。V2.8 删除精选层后仅用于 gates 诊断字段，
# 不再决定推送资格（level 仍标精选池/主策略以兼容旧台账历史观察）。
# V4.4（2027-01-01）第三分支「浅踩+次日确认」参数（用户拍板纳入六只样本）。
# 浅踩日 s（昨日）：depth∈[-15,5)、pull∈[3,6.5)、gap_T≤-0.5%、btip≥1.4%
#   （淮北矿业btip原值1.4981，取1.4以容纳）、avgB<2、vcv≤0.45、vt∈[0.5,1.2]、pre10≤8；
# 确认日（今日）：涨幅≥5% + 量比前日≥1.3 + 收盘价突破浅踩前高 → 确认日即提示日。
P_CONF = dict(depth_min=-15.0, depth_max=5.0, pull_min=3.0, pull_max=6.5,
              gap_T_max=-0.5, btip_min=1.4, avg_max=2.0, vcv_max=0.45,
              vt_min=0.5, vt_max=1.2, pre10_max=8.0,
              confirm_chg_min=5.0, confirm_vr_min=1.3)
P_LEAN = dict(body_min=0.3, depth_lo=20, depth_hi=150, tip_lo=-2, tip_hi=4)
P_WANE = dict(amp15=28.0, cv15=5.0, shrink=1.8)
# V2.3 凶狠洗盘坑参数：低位启动约束（涨停前20日涨幅上限），排除连板高位见顶
P_FIERCE = dict(pre20_max=15.0)
# 莲花重点1：江南化工式二次买点（宽松两条件 + 缩量不跌日起算）
# V1.7：加"趋势未破坏"双约束——距区间高点回撤≤8%、提示日以来无单日收盘跌≥8%。
# V1.8：回撤口径由"最高收盘"改为"区间最高价"，识别冲高回落破位票
#       （新时达12-03冲高11.94后跌到10.39，收盘口径-6.4%漏判、价格口径-12.8%正确剔除）。
# 江南化工样本：距高点-5.1%、全程无大跌→保留；骏亚/新时达类破位票→剔除。
P_RETRACE = dict(trend_days=5, trend_up=10.0, vr_s=0.70,
                 drop_floor=-3.0, lookback=12,
                 max_drawdown=8.0, break_stop=-8.0)
# V4.5(2027-01-01)：B→T「期间量能形态」闸门（2025-2026 全样本 267 条专题研究后用户拍板落地）。
# 三条典型路径：放量型「次日续放3×B→阶梯缩量」、缩量型「B后即缩→低位横缩」、确认型「缩量挖坑→放量反包」。
# 期间形态双条件（只用 B+1~T 成交量，无前视）：
#   ① 放量分支：B+1~T 至少连续 2 日量能递减（剔除量能来回震荡、分歧未消化的 37 条）；
#   ② 缩量分支：量能谷底距 T ≤2 日且非全程单调递减（剔除见底拖太久 8 条 + 一路阴跌 4 条）。
# 267→218 条：胜率 61.80%→65.14%、均净 +2.45%→+3.05%、t 5.16→5.68、p05 -8.12%→-7.22%、
# 评分卡 7/8→8/8 全过、黄金(universe内)13/13、三项验证全过、2025/2026 双年同向提升。
P_PATH = dict(high_longest_down_min=2, low_trough_to_T_max=2)
MIN_BARS = 45


def load_cfg():
    path = os.path.join(os.path.dirname(__file__), "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _path_ok(v, b, t, is_high, is_low):
    """V4.5 期间量能形态闸门：仅用 B+1~T 逐日成交量，严格无前视。

    is_high: 要求 B+1~T 最长连续缩量天数 >= P_PATH["high_longest_down_min"]；
    is_low : 要求量能谷底距 T <= P_PATH["low_trough_to_T_max"] 且非全程单调递减。
    确认分支（第三分支）不经过本闸门。
    """
    downs = [bool(v[k] < v[k - 1]) for k in range(b + 1, t + 1)]
    longest = cur = 0
    for d in downs:
        if d:
            cur += 1
            if cur > longest:
                longest = cur
        else:
            cur = 0
    if is_high:
        return longest >= P_PATH["high_longest_down_min"]
    if is_low:
        inside = v[b + 1:t + 1]
        trough_to_T = len(inside) - 1 - int(np.argmin(inside))
        return trough_to_T <= P_PATH["low_trough_to_T_max"] and longest < len(downs)
    return True


def _load_bars(ctx, code, count):
    bars = ctx.kline(code, count=count)
    if not bars or len(bars) < MIN_BARS:
        return None
    return sorted(bars, key=lambda b: b.get("date", ""))


def _arrays(bars):
    n = len(bars)
    c = np.array([b["close"] for b in bars], dtype=float)
    o = np.array([b["open"] for b in bars], dtype=float)
    h = np.array([b["high"] for b in bars], dtype=float)
    l = np.array([b["low"] for b in bars], dtype=float)
    v = np.array([b["volume"] for b in bars], dtype=float)
    dates = [b["date"] for b in bars]
    with np.errstate(divide="ignore", invalid="ignore"):
        # V2.1 修正：涨幅分母由「当日收盘」改为「前收」标准口径。
        # 旧式 np.diff(c)/c 系统性低估涨幅约8~9%（+9.5%→+8.68%被 brk 误杀）。
        prev_c = np.concatenate(([np.nan], c[:-1]))
        pct = np.divide(c - prev_c, prev_c, out=np.zeros(n), where=(prev_c != 0)) * 100
        # V1.9：量比口径由"含当日5日均量"改为"前5日均量(不含当日)"。
        # 旧口径 vma5=np.convolve(v,ones(5)/5)[:n] 把当日巨量算进分母、稀释突破日量比
        # （如四川长虹11-18涨停量比旧口径1.44被1.5门槛拦、标准口径1.79达标）。
        # 新口径 vr[i]=v[i]/mean(v[i-5:i])，业界标准，回测成功率/收益均小幅改善。
        vma5 = np.full(n, np.nan)
        for i in range(5, n):
            vma5[i] = v[i - 5:i].mean()
        vr = v / vma5
    return n, c, o, h, l, v, dates, pct, vr


def limit_rate(code):
    """按板块返回涨停幅度：主板10%、创业板/科创板20%、北交所30%。"""
    c = str(code).zfill(6)
    if c.startswith(("30", "688")):
        return 0.20
    if c.startswith(("8", "4")):
        return 0.30
    return 0.10


def is_limit_up(close, prev_close, code, tol=0.01):
    """V2.1：按板块判定「大涨日」。
      · 主板(60/00)：封10%涨停价（round(前收×1.1,2)，收盘≥涨停价−tol）；
      · 北交所(8/4)：封30%涨停价；
      · 双创(创业板30/科创板688)：涨幅 ≥ 10%（前收分母），不要求20%封板——
        保留10~15%的创业板形态样本（V2.0 曾按20%封板把这些票误剔除，V2.1 修正）。
    tol=0.01 元覆盖前复权浮点误差，避免低价股（2.13元涨停实际9.86%）被误杀。
    """
    if prev_close is None or prev_close <= 0:
        return False
    c = str(code).zfill(6)
    # 双创：涨幅≥10% 即算大涨日（不卡20%涨停）
    if c.startswith(("30", "688")):
        return (float(close) / float(prev_close) - 1) >= 0.10
    # 主板 / 北交所：按涨停价封板判定
    limit_price = round(float(prev_close) * (1 + limit_rate(code)), 2)
    return float(close) >= limit_price - tol


def is_limit_down(close, prev_close, code, tol=0.01):
    """V2.4：按板块判定「跌停收盘」。主板10%/双创20%/北交所30%，跌停价+tol 内视为跌停。
    用于排除坑日跌停封死的真杀跌票（非洗盘）。"""
    if prev_close is None or prev_close <= 0:
        return False
    limit_price = round(float(prev_close) * (1 - limit_rate(code)), 2)
    return float(close) <= limit_price + tol


# V4.2 跌停后推荐精准过滤器（2026-12-30，由 V4.1 全量硬拦截优化而来）：
# V4.1 据 279 条推荐(11-30~12-21)小窗口将"前3日含跌停"全量拦截（奇精机械603677 12-25跌停触发）；
# 但按 V4.2 全样本(5582只/2025-01~2026-12-18)复核，该子集56条整体胜率71.4%/期望+3.398%，
# 反而强于全部(62.61%/+2.393%)，且全量拦截把信号压到182条<200，触发 v3 全样本校验作废。
# 精准拆分后仅「放量分支 + T跳空>-0.5%」子群无统计优势(7条，57.1%/+0.063%/t0.03)：
# 跌停后未再低开挖坑即放量反抽=出货风险（奇精机械12-25跌停→12-29 T跳空+0.23%即属此类）；
# 缩量回踩(21条90.5%/+5.482%)与放量深低开(28条60.7%/+2.669%)应保留。
# 精准拦截后全样本231条/62.77%/+2.463%/t5.00/最差月-3.19%/6仓回撤-9.35%，六项+三项全过。
LIMITDOWN_LOOKBACK = 3


def _recent_limit_down(c, t, code, lookback=LIMITDOWN_LOOKBACK):
    """提示日 t 之前 lookback 个交易日内是否有跌停收盘。t=信号日下标。"""
    for k in range(max(1, t - lookback), t + 1):  # 含 t 当日
        if is_limit_down(c[k], c[k - 1], code):
            return k
    return -1


def scan_one(ctx, code, name):
    """【第一段】当日莲花原始买点：返回命中信号 dict 或 None。"""
    bars = _load_bars(ctx, code, 120)
    if not bars:
        return None
    n, c, o, h, l, v, dates, pct, vr = _arrays(bars)
    target = dates[-1]
    for b in range(20, n):
        # V2.1：大涨日改为按板块涨停判定（主板10%/双创20%），量比门槛保留
        if not (is_limit_up(c[b], c[b - 1], code) and vr[b] >= P_BASE["vr"]):
            continue
        # V2.9：大涨日B必须是"独立突破"——前10个交易日内不得已有涨停，
        # 排除上涨途中接力涨停(连板/二波)被误当突破日。用户2026-12-19核实黄金样本后要求。
        # 黄金样本：城地前10日无涨停(11-02涨停距B=12日)、江南29日、莲花41日均保留。
        # 回测：剔除5只垃圾票(胜率20%/均值-4.97%)，保留45只胜率60%→64.4%/t0.82→1.55。
        if any(is_limit_up(c[k], c[k - 1], code)
               for k in range(b - P_BASE["pre_big_limit"], b)):
            continue
        body = abs(c[b] - o[b])
        if body <= 0:
            continue
        mid = (o[b] + c[b]) / 2
        w = c[b - 20:b]
        if len(w) < 20:
            continue
        if w.std() / w.mean() > P_BASE["cv"]:
            continue
        if (w.max() - w.min()) / w.min() > P_BASE["amp"]:
            continue
        for t in range(b + 3, b + 7):
            if t >= n:
                continue
            if dates[t] != target:
                continue
            depth = (mid - l[t]) / body * 100
            if depth < 0 or not (c[t] >= o[t]):
                continue
            # V2.6：距高点回撤约束——提示日收盘距锚点后区间最高价须回撤≥5%
            pullback = (1 - c[t] / float(np.max(h[b:t + 1]))) * 100
            if pullback < P_BASE["pullback_min"]:
                continue
            m = v[b + 1:t + 1]
            if len(m) < 3:
                continue
            vol_mean = float(m.mean())
            if vol_mean <= 0:
                continue
            vol_cv = float(m.std() / vol_mean)
            if vol_cv > P_BASE["vcv"]:
                continue
            avg_vol_B = float(vol_mean / v[b]) if v[b] > 0 else 0.0
            pre10 = (c[t] / c[t - 10] - 1) * 100 if t >= 10 else 0.0
            gaps = [(o[k] / c[k - 1] - 1) * 100 for k in range(b + 1, t + 1)]
            gap_deep = float(min(gaps))
            gap_T = float((o[t] / c[t - 1] - 1) * 100)
            gap_n_le1 = sum(1 for g in gaps if g <= -1.0)
            body_tip = float((c[t] - o[t]) / o[t] * 100)
            lower_pct = float((min(o[t], c[t]) - l[t]) / c[t - 1] * 100)
            rng = float(h[t] - l[t])
            close_loc = float((c[t] - l[t]) / rng) if rng > 0 else 0.0
            rebound_prev = float((c[t] - l[t]) / c[t - 1] * 100)
            prev_vol_mean = float(v[b:t].mean())
            vol_T_prevavg = float(v[t] / prev_vol_mean) if prev_vol_mean > 0 else 9.0
            # V4.0 放量型
            is_high = (avg_vol_B >= P_MAIN["high_vol_avg_min"]
                       and body_tip >= P_MAIN["body_tip_min"]
                       and gap_deep <= P_MAIN["high_gap_deep_max"]
                       and pre10 <= P_MAIN["high_pre10_max"])
            # V4.0 缩量回踩型
            is_low = (avg_vol_B < P_MAIN["low_vol_avg_max"]
                      and pre10 <= P_MAIN["low_pre10_max"]
                      and body_tip >= P_MAIN["low_body_tip_min"]
                      and pullback >= P_MAIN["low_pullback_min"]
                      and lower_pct >= P_MAIN["low_lower_pct_min"]
                      and close_loc >= P_MAIN["low_close_loc_min"]
                      and rebound_prev >= P_MAIN["low_rebound_prev_min"]
                      and gap_n_le1 >= P_MAIN["low_gap_n_le1_min"]
                      and gap_T <= P_MAIN["low_gap_T_max"]
                      and vol_cv <= P_MAIN["low_vol_cv_max"]
                      and P_MAIN["low_vol_T_prevavg_min"] <= vol_T_prevavg <= P_MAIN["low_vol_T_prevavg_max"]
                      and gap_deep <= P_MAIN["low_gap_deep_max"]
                      and depth >= P_MAIN["low_depth_min"])
            if not (is_high or is_low):
                continue
            # V4.5：期间量能形态闸门（B+1~T 逐日成交量路径）
            if not _path_ok(v, b, t, is_high, is_low):
                continue
            # V4.1(2026-12-29)：墓碑线出货确认过滤。
            # B+1~T-1 区间内若出现「高开≥5%、光头上影≤1%、实体≤-5%、量≥1.5x前日」的墓碑线，
            # 且次日收盘续跌≥3%，判定为出货型巨量长阴（如蒙娜丽莎12-24墓碑线→12-25跌停），剔除。
            # 单根墓碑线但次日企稳(如长虹美菱11-18→11-19 +0.8%)属洗盘，保留，七黄金7/7全通过。
            # 严格无前视：k∈[b+1,t-1] ⇒ k+1≤t，次日在提示日T收盘及之前已确定。
            if any(
                ((o[k] / c[k - 1] - 1) * 100 >= 5.0
                 and (c[k] - o[k]) / o[k] * 100 <= -5.0
                 and (h[k] - max(o[k], c[k])) / c[k - 1] * 100 <= 1.0
                 and v[k] >= 1.5 * v[k - 1]
                 and (c[k + 1] / c[k] - 1) * 100 <= -3.0)
                for k in range(b + 1, t)
            ):
                continue
            branch = "放量" if is_high else "缩量"
            # V4.2：前3日含跌停 且 放量分支 且 提示日未再低开(跳空>-0.5%) → 精准拦截
            # （跌停后无坑即放量反抽=出货；缩量回踩/放量深低开保留）
            gap_t_now = (o[t] / c[t - 1] - 1) * 100
            if (branch == "放量" and gap_t_now > -0.5
                    and _recent_limit_down(c, t, code) > 0):
                return None
            tpct = (c[t] / c[t - 1] - 1) * 100
            w15h, w15l = h[b - 15:b], l[b - 15:b]
            w15c, w15v = c[b - 15:b], v[b - 15:b]
            amp15 = (w15h.max() - w15l.min()) / w15l.min() * 100
            cv15 = w15c.std() / w15c.mean() * 100
            shrink = w15v[-5:].mean() / w15v[:5].mean() if w15v[:5].mean() > 0 else 9
            g1 = P_LEAN["tip_lo"] <= tpct <= P_LEAN["tip_hi"]
            g2 = body >= P_LEAN["body_min"]
            g3 = P_LEAN["depth_lo"] <= depth <= P_LEAN["depth_hi"]
            g4 = (amp15 <= P_WANE["amp15"] and cv15 <= P_WANE["cv15"]
                  and shrink < P_WANE["shrink"])
            return dict(
                code=code, name=name,
                big_day=dates[b], big_pct=round(float(pct[b]), 1), vr=round(float(vr[b]), 2),
                gap=t - b, depth=round(float(depth), 1), body=round(float(body), 2),
                tip_pct=round(float(tpct), 2), tip_close=round(float(c[t]), 2),
                vr_tip=round(float(vr[t]), 2),  # V1.10 提示日量比
                amp15=round(float(amp15), 1), cv15=round(float(cv15), 2),
                shrink=round(float(shrink), 3), tip_date=dates[t],
                gap_deep=round(float(gap_deep), 2),       # 区间最深开盘跳空
                gap_T=round(float(gap_T), 2),             # 提示日跳空
                gap_n_le1=int(gap_n_le1),                 # 区间低开≥1%天数
                body_tip=round(float(body_tip), 2),       # 提示日实体
                lower_pct=round(float(lower_pct), 2),     # 提示日下影/前收
                close_loc=round(float(close_loc), 2),     # 收盘在振幅位置
                rebound_prev=round(float(rebound_prev), 2),  # 低点回升/前收
                avg_vol_B=round(float(avg_vol_B), 2),     # 区间均量/B日量
                vol_T_prevavg=round(float(vol_T_prevavg), 2),  # 提示日量/区间前期均量
                pullback=round(float(pullback), 1),
                pre10=round(float(pre10), 2),
                branch=branch,
                level="主策略",
                gates="".join("过" if x else "拦" for x in (g1, g2, g3, g4)),
            )

    # ===== V4.4（2027-01-01）第三分支：浅踩回踩 + 次日确认 =====
    # 浅踩日 s = n-2（昨日），确认日 cf = n-1（今日）；确认日即提示日，仍按 T+1 开盘买/T+3 收盘卖。
    # 仅在当日原双分支未命中时判定（浅踩域 depth<5 且 avg<2，结构上不会与原双分支同日重复）。
    if n >= 25 and n - 2 >= 10:
        s = n - 2
        cf = n - 1
        for b in range(max(20, s - 6), s - 2):
            if not (3 <= s - b <= 6):
                continue
            if not (is_limit_up(c[b], c[b - 1], code) and vr[b] >= P_BASE["vr"]):
                continue
            if any(is_limit_up(c[k], c[k - 1], code)
                   for k in range(b - P_BASE["pre_big_limit"], b)):
                continue
            body_c = abs(c[b] - o[b])
            if body_c <= 0:
                continue
            w_c = c[b - 20:b]
            if len(w_c) < 20:
                continue
            if w_c.std() / w_c.mean() > P_BASE["cv"]:
                continue
            if (w_c.max() - w_c.min()) / w_c.min() > P_BASE["amp"]:
                continue
            if c[s] < o[s]:
                continue
            m_c = v[b + 1:s + 1]
            if len(m_c) < 3:
                continue
            vm_c = float(m_c.mean())
            if vm_c <= 0:
                continue
            vcv_c = float(m_c.std() / vm_c)
            if vcv_c > P_CONF["vcv_max"]:
                continue
            mid_c = (o[b] + c[b]) / 2.0
            depth_c = (mid_c - l[s]) / body_c * 100.0
            if not (P_CONF["depth_min"] <= depth_c < P_CONF["depth_max"]):
                continue
            pull_c = (1 - c[s] / float(np.max(h[b:s + 1]))) * 100.0
            if not (P_CONF["pull_min"] <= pull_c < P_CONF["pull_max"]):
                continue
            gap_s = float((o[s] / c[s - 1] - 1) * 100.0)
            if gap_s > P_CONF["gap_T_max"]:
                continue
            btip_c = float((c[s] - o[s]) / o[s] * 100.0)
            if btip_c < P_CONF["btip_min"]:
                continue
            avg_c = float(vm_c / v[b]) if v[b] > 0 else 0.0
            if avg_c >= P_CONF["avg_max"]:
                continue
            pre10_c = (c[s] / c[s - 10] - 1) * 100.0 if s >= 10 else 0.0
            if pre10_c > P_CONF["pre10_max"]:
                continue
            vprev_c = float(v[b:s].mean())
            vt_c = float(v[s] / vprev_c) if vprev_c > 0 else 9.0
            if not (P_CONF["vt_min"] <= vt_c <= P_CONF["vt_max"]):
                continue
            cfd = float((c[cf] / c[s] - 1) * 100.0)
            vrp = float(v[cf] / v[s]) if v[s] > 0 else 0.0
            brk = c[cf] > float(np.max(h[b:s + 1]))
            if not (cfd >= P_CONF["confirm_chg_min"]
                    and vrp >= P_CONF["confirm_vr_min"] and brk):
                continue
            gaps_c = [(o[k] / c[k - 1] - 1) * 100 for k in range(b + 1, s + 1)]
            gap_deep_c = float(min(gaps_c))
            gn1_c = sum(1 for g in gaps_c if g <= -1.0)
            lower_c = float((min(o[s], c[s]) - l[s]) / c[s - 1] * 100.0)
            rng_c = float(h[s] - l[s])
            loc_c = float((c[s] - l[s]) / rng_c) if rng_c > 0 else 0.0
            reb_c = float((c[s] - l[s]) / c[s - 1] * 100.0)
            w15h, w15l = h[b - 15:b], l[b - 15:b]
            w15c, w15v = c[b - 15:b], v[b - 15:b]
            amp15 = (w15h.max() - w15l.min()) / w15l.min() * 100
            cv15 = w15c.std() / w15c.mean() * 100
            shrink = w15v[-5:].mean() / w15v[:5].mean() if w15v[:5].mean() > 0 else 9
            return dict(
                code=code, name=name,
                big_day=dates[b], big_pct=round(float(pct[b]), 1), vr=round(float(vr[b]), 2),
                gap=s - b, depth=round(float(depth_c), 1), body=round(float(body_c), 2),
                tip_pct=round(cfd, 2), tip_close=round(float(c[cf]), 2),
                vr_tip=round(vrp, 2),
                amp15=round(float(amp15), 1), cv15=round(float(cv15), 2),
                shrink=round(float(shrink), 3), tip_date=dates[cf],
                gap_deep=round(gap_deep_c, 2),
                gap_T=round(gap_s, 2),
                gap_n_le1=int(gn1_c),
                body_tip=round(btip_c, 2),
                lower_pct=round(lower_c, 2),
                close_loc=round(loc_c, 2),
                rebound_prev=round(reb_c, 2),
                avg_vol_B=round(avg_c, 2),
                vol_T_prevavg=round(vt_c, 2),
                pullback=round(pull_c, 1),
                pre10=round(pre10_c, 2),
                branch="确认",
                level="主策略",
                gates="过过过过",
            )
    return None


def scan_fierce(ctx, code, name):
    """【平台·凶狠洗盘加速型】涨停→次日高开低走放天量→跳空低开挖坑→坑日收盘买。
    V2.2 新增：与 scan_one(温和回踩型)并列，共用 is_limit_up 板块涨停口径。
    无前视：买点=坑日收盘，不要求后续必须涨停反包。
    命中返回 dict(level='洗盘坑', ...)；否则 None。
    """
    bars = _load_bars(ctx, code, 120)
    if not bars:
        return None
    n, c, o, h, l, v, dates, pct, vr = _arrays(bars)
    # V2.3：坑日须为最后一日(n-1)，且坑日∈[b+2,b+3]（洗盘坑=涨停后2~3日快速洗盘，
    # 拖到4~5日多是连板后见顶，如一鸣食品12-8涨停→12-15坑间隔5日被排除）
    for b in range(max(20, n - 4), n - 2):
        # 涨停日B（V2.1板块口径）
        if not is_limit_up(c[b], c[b - 1], code):
            continue
        # V2.3 低位启动约束：涨停前20日累计涨幅≤15%，排除连板高位见顶票
        # （德林海前20日-0.6%/证通+2%通过；一鸣食品连板后+37.9%被剔除）
        pre20 = (c[b] / c[b - 20] - 1) * 100
        if pre20 > P_FIERCE["pre20_max"]:
            continue
        # V2.5 排除连板：涨停日B之前4个交易日内不得已有涨停（B必须是低位首板，
        # 不是连板中的一环）。宏柏新材12-10涨停前一日12-9已涨停→连板后回调=高位见顶，剔除。
        # 注意：德林海当天20cm涨停(recover中pct16.7)但前4日无涨停→保留；证通首板→保留。
        if any(is_limit_up(c[k], c[k - 1], code) for k in range(b - 4, b)):
            continue
        j = b + 1
        if j >= n:
            continue
        # B+1 高开低走放天量
        gap1 = (o[j] / c[b] - 1) * 100
        if gap1 < 1.0:
            continue
        if not (c[j] < o[j] or pct[j] < 2):
            continue
        if v[j] < v[b] * 0.8:
            continue
        # B+2~B+3 跳空低开挖坑（坑日必须是最后一日=今日，才能当日买）
        for dip in range(b + 2, min(b + 4, n)):
            if dates[dip] != dates[-1]:
                continue
            gap = (o[dip] / c[dip - 1] - 1) * 100
            if gap > -1.5:
                continue
            # 坑日收盘须仍低于前收（跳空后未收复）；不看当日开收关系——
            # 证通11-20跳空-9.9%后收5.74>开5.54(相对开盘涨)但较前收仍跌6.7%，属有效坑
            if c[dip] >= c[dip - 1]:
                continue
            # V2.4：排除坑日跌停封死（真杀跌出货，非洗盘）。证通坑日收-6.67%通过；
            # 梦网科技/龙版传媒坑日跌停-9.94%/-9.98%被剔除。注意跳空深不算，看收盘是否跌停。
            if is_limit_down(c[dip], c[dip - 1], code):
                continue
            return dict(
                code=code, name=name,
                big_day=dates[b], big_pct=round(float(pct[b]), 1),
                dip_date=dates[dip], gap=round(float(gap), 2),
                dip_close=round(float(c[dip]), 2),
                vol_ratio=round(float(v[j] / v[b]), 2),
                level="洗盘坑", tip_date=dates[dip],
            )
    return None


def _is_lotus_tip(c, o, h, l, v, pct, vr, b, t, n, code):
    """判定 t 是否为有效莲花提示日（主策略，depth>=0），供二次买点回溯复用。"""
    # V2.1：大涨日改为按板块涨停判定
    if not (is_limit_up(c[b], c[b - 1], code) and vr[b] >= P_BASE["vr"]):
        return False
    body = abs(c[b] - o[b])
    if body <= 0:
        return False
    mid = (o[b] + c[b]) / 2
    if t < b + 3 or t > b + 6 or t >= n:
        return False
    depth = (mid - l[t]) / body * 100
    if depth < 0 or not (c[t] >= o[t]):
        return False
    m = v[b + 1:t + 1]
    if len(m) < 3 or (m.std() / m.mean() if m.mean() > 0 else 9) > P_BASE["vcv"]:
        return False
    return True


def scan_retrace(ctx, code, name):
    """【莲花重点1】江南化工式二次买点：今日=缩量不跌日S，回看历史莲花形态起点 T。

    2026-12-09 提示日口径统一：本段真正的【提示日 = 今日 S】（只用到今日已收盘数据）；
    历史 T 仅作「形态起点」参考，不再反过来当提示日（否则会因后续上涨反推时点、样本过期）。

    条件（严格复刻 retrace_trend.py 用户确认口径，且不偷看未来）：
      1) 存在历史莲花形态起点 T（主策略·涨停口径），T 在 [s-12, s-1] 内；
      2) T 后 trend_days 日内收盘累计涨幅 >= trend_up%（趋势确立，仅用截至今日的数据）；
      3) 今日 S 为缩量不跌日：量比 < vr_s、当日跌幅 > drop_floor、收盘 >= T日收盘。
    命中返回 dict（含买点=今日收盘价）或 None。
    """
    bars = _load_bars(ctx, code, 160)
    if not bars:
        return None
    n, c, o, h, l, v, dates, pct, vr = _arrays(bars)
    s = n - 1  # 今日 = 最新交易日
    if s < 1:
        return None
    # ③ 今日必须缩量不跌
    drop = (c[s] / c[s - 1] - 1) * 100
    if not (vr[s] < P_RETRACE["vr_s"] and drop > P_RETRACE["drop_floor"]):
        return None
    # 回看历史莲花提示日 T（窗口内、在今日之前）
    lo = max(20, s - P_RETRACE["lookback"])
    for t in range(lo, s):
        # 找以 t 为提示日的成立形态：大涨日 b ∈ [t-6, t-3]
        tip_ok = False
        for b in range(t - P_BASE["gap"][1], t - P_BASE["gap"][0] + 1):
            if b < 20:
                continue
            if _is_lotus_tip(c, o, h, l, v, pct, vr, b, t, n, code):
                tip_ok = True
                break
        if not tip_ok:
            continue
        # ② 趋势确立：T 后 trend_days 日内累计涨 >= trend_up%（只用截至今日数据）
        up_max = 0.0
        for k in range(t + 1, min(t + 1 + P_RETRACE["trend_days"], s + 1)):
            up_max = max(up_max, (c[k] / c[t] - 1) * 100)
        if up_max < P_RETRACE["trend_up"]:
            continue
        # ③ 收盘 >= 提示日收盘（趋势未破坏）
        if c[s] < c[t]:
            continue
        # V1.7 趋势未破坏双约束（江南化工式=高位缩量整理，非深跌后缩量）：
        #   a) 提示日以来任一单日收盘跌幅 >= 8% → 已破位，剔除（复用用户⛔终止线）
        worst_day = 0.0
        for k in range(t + 1, s + 1):
            dk = (c[k] / c[k - 1] - 1) * 100
            if dk < worst_day:
                worst_day = dk
        if worst_day <= P_RETRACE["break_stop"]:
            continue
        #   b) 今日收盘距提示日以来区间最高价的回撤 <= 8% → 仍在相对高位
        #   V1.8：由"最高收盘"改为"区间最高价"，识别冲高回落后连续阴跌的破位票
        #   （新时达12-03冲高11.94后跌到10.39，收盘口径-6.4%漏判、价格口径-12.8%正确剔除）
        hi = float(np.max(h[t:s + 1]))
        drawdown = (c[s] / hi - 1) * 100 if hi else 0.0
        if drawdown < -P_RETRACE["max_drawdown"]:
            continue
        return dict(
            code=code, name=name,
            tip_date=dates[t], s_date=dates[s],
            tip_close=round(float(c[t]), 2), buy=round(float(c[s]), 2),
            up_max=round(float(up_max), 2), hold=s - t,
            vr_s=round(float(vr[s]), 2), drop_s=round(float(drop), 2),
            drawdown=round(float(drawdown), 2), worst_day=round(float(worst_day), 2),
        )
    return None


def build_history_observe(ctx, lookback=6):
    """【第二段】命中样本逐日跟踪（2026-12-09 用户确立新口径，替代旧"3日收盘达标率"）。

    规则（2026-12-09 四模型统一，common/pick_rules.py；V2.8 删除精选层后覆盖全部命中）：
      · 只列【前几个交易日真实推荐过】的命中票，来自各自台账；当日新推不进本段
        （当日段已列，避免同票两段重复、冒充历史样本）；
      · 从提示日(台账日)起逐日列 T+1..T+N 相对提示日收盘的累计涨幅（N=莲花3日）；
      · 期间任一日收盘较前一日跌幅 >= 8% → 标⛔提前终止；满 N 日无论如何结束；
      · 已满 N 日/已终止的旧样本不再列，只列观察窗内的票。
    返回 (track_groups, stat)：track_groups=[(提示日, [行...]), ...]，按提示日倒序。
    """
    recos = []
    try:
        files = sorted(glob.glob(os.path.join(ctx.reco_dir, "*.json")))
        # 只看最近 lookback 个批次，且严格早于今日（历史段不展示当日新推）
        for f in files[-(lookback + 1):]:
            d = None
            try:
                d = json.load(open(f, encoding="utf-8"))
            except Exception:
                continue
            day = str(d.get("date") or os.path.basename(f)[:10])[:10]
            if day >= ctx.today:          # 2026-12-09：只保留前几日推荐，排除当日
                continue
            # 2026-12-21 老逻辑停用：历史观察只跟踪 V4.0 双分支(放量/缩量)样本，
            # 排除洗盘坑(V2.2)/二次买点/旧精选池/温和回踩等老逻辑票。
            lean = [p for p in d.get("picks", [])
                    if (p.get("raw") or {}).get("branch") in ("放量", "缩量", "确认")
                    and (p.get("raw") or {}).get("level") == "主策略"]
            for p in lean:
                recos.append(dict(day=day, code=str(p.get("code", "")).zfill(6),
                                  name=p.get("name", "")))
    except Exception as _e:
        print("[lotus] 历史观察读台账失败: %s" % _e, flush=True)
        return [], None
    if not recos:
        return [], None

    STOP = -8.0  # 单日收盘较前一日跌幅 >= 8% → 终止
    by_day = {}
    for r in recos:
        code, day = r["code"], r["day"]
        try:
            bars = _load_bars(ctx, code, 120)
        except Exception:
            bars = None
        if not bars:
            continue
        dates = [str(b.get("date", ""))[:10] for b in bars]
        close = [float(b["close"]) for b in bars]
        if day not in dates:
            continue
        i0 = dates.index(day)
        base = close[i0]
        days = []
        stopped = False
        for k in range(1, OBS_DAYS + 1):  # T+1..T+N（莲花 N=3）
            j = i0 + k
            if j >= len(dates):
                break
            d = dates[j]
            if d > ctx.today:
                break
            cum = (close[j] / base - 1) * 100 if base else 0.0
            daypct = (close[j] / close[j - 1] - 1) * 100 if close[j - 1] else 0.0
            hit = daypct <= STOP
            days.append(dict(n=k, date=d, cum=round(cum, 2), day=round(daypct, 2),
                             stop=hit))
            if hit:
                stopped = True
                break
        done = stopped or len(days) >= OBS_DAYS
        # 只列仍在观察窗内的：跟踪中、或今日刚结束(满N日/⛔)
        last_date = days[-1]["date"] if days else day
        if done and last_date < ctx.today:
            continue
        by_day.setdefault(day, []).append(dict(
            code=code, name=r["name"], days=days, stopped=stopped, done=done))

    groups = [(d, by_day[d]) for d in sorted(by_day.keys(), reverse=True)]
    stat = dict(groups=len(groups),
                total=sum(len(v) for _, v in groups))
    return groups, stat


def build_push(ctx, picks, universe_n, tip_date, track_groups, track_stat):
    """生成两段式微信推送（纯文本版·PushPlus txt 模板，严禁任何HTML标签）。
    2026-12-21 老逻辑全部停用：第一段只推 V4.0 双分支(放量/缩量)当日命中(最多6只)；
    第二段 V4.0 命中样本逐日跟踪。洗盘坑/二次买点不再进入推送。"""
    # 2026-12-21：只保留 V4.0 双分支（放量/缩量），老逻辑一律不推
    lean = [p for p in picks
            if p.get("branch") in ("放量", "缩量", "确认") and p.get("level") == "主策略"]
    # 题材归属标识：最匹配题材·R数值·直白标签（共享K线+按天缓存，失败不影响推送）
    tt = {}
    td = {}
    track_codes = [r["code"] for _, _rows in (track_groups or []) for r in _rows]
    codes = list(dict.fromkeys([p["code"] for p in lean] + track_codes))
    if theme_attr is not None:
        try:
            tt = theme_attr.tag_codes(codes, date=tip_date)
            td = theme_attr.detail_codes(codes, date=tip_date)
        except Exception as _e:
            print("[lotus] 题材标签生成失败(不影响推送): %s" % _e, flush=True)
    # 回调抗跌强势标注（2026-12-10）
    strength = {}
    if _PBSTR is not None and codes:
        try:
            for _r in _PBSTR.judge_codes(codes, end=tip_date):
                _c = str(_r["code"]).lstrip("shsz")[-6:]
                strength[_c] = {"★强势": "↗强势", "准强势": "↗偏强", "×弱势": "↘弱势"}.get(_r.get("tag"), "")
        except Exception as _e:
            print("[lotus] 强势标注失败(不影响推送): %s" % _e, flush=True)

    def _plain_label(up, dn):
        """统一词库（2026-12-09 四档，复用 theme_attr.plain_label）：
        龙头(≥10%)/领涨(5~10%)/跟涨持平(0~5%)/涨少(≤0) · 退潮抗跌/持平/跌多。"""
        if theme_attr is not None and hasattr(theme_attr, "plain_label"):
            return theme_attr.plain_label(up, dn)
        # 回退（theme_attr 无该函数时）
        parts = []
        if up is not None:
            parts.append("龙头" if up >= 10 else ("领涨" if up >= 5 else ("跟涨持平" if up > 0 else "涨少")))
        if dn is not None:
            parts.append("退潮抗跌" if dn >= 2 else ("退潮跌多" if dn <= -2 else "退潮持平"))
        return "·".join(parts) if parts else ""

    def _theme(code):
        """最匹配题材·R数值·直白标签·强势标注；缺题材则不显示。"""
        _c = str(code).lstrip("shsz")[-6:]
        d = td.get(code) or td.get(_c) or {}
        theme = d.get("题材") or (tt.get(code) or tt.get(_c) or "").split("·")[0]
        if not theme:
            # 无题材时若有强势标注也单独显示
            if strength.get(_c):
                return "｜" + strength[_c]
            return ""
        r = d.get("相关")
        seg = ("%s·R%.2f" % (theme, r)) if r is not None else theme
        lab = _plain_label(d.get("爆发超额"), d.get("退潮超额"))
        base = seg + "·" + lab if lab else seg
        st = strength.get(_c, "")
        full = (base + "·" + st if st else base)
        try:
            import market_regime as _MR
            full += _MR.weak_follow_warn(full)  # 2026-12-23 高相关+↘弱势醒目标注
        except Exception:
            pass
        return "｜" + full

    n_high = sum(1 for p in lean if p.get("branch") == "放量")
    n_low = sum(1 for p in lean if p.get("branch") == "缩量")
    n_conf = sum(1 for p in lean if p.get("branch") == "确认")
    title = "莲花平台 · %s V4.4命中%d（放量%d/缩量%d/确认%d）" % (
        tip_date, len(lean), n_high, n_low, n_conf)
    # 2026-12-22 固化：大盘斜率环境提示（零外网、只读本地指数，失败不影响推送）
    try:
        import os as _os, sys as _sys
        _repo_p = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        for _p in (_repo_p, _os.path.join(_repo_p, "common")):
            if _p not in _sys.path:
                _sys.path.insert(0, _p)
        import market_regime as _MR
        _env_lines = _MR.regime_lines(model="莲花")
        if _env_lines:
            lines = _env_lines + lines
    except Exception:
        pass
    lines = ["莲花平台 · %s ｜样本池 %d" % (tip_date, universe_n), ""]

    # ===== 第一段：当日推送（仅 V4.0 双分支命中，最多6只）=====
    lines.append("【一、当日推送】回调再启动 V4.0（七黄金样本双分支：放量≥2×B量 / 缩量回踩）· %s" % tip_date)
    if lean:
        for p in lean[:6]:
            lines.append("%s %s｜%s%s" % (
                p["code"], p["name"], p.get("branch", ""), _theme(p["code"])))
        if len(lean) > 6:
            lines.append("…等%d只（详见台账）" % len(lean))
    else:
        lines.append("今日无标的。回调再启动形态稀少，空仓也是一种操作。")
    lines.append("")

    # ===== 第二段：命中样本逐日跟踪 =====
    lines.append("【二、历史观察】命中样本逐日跟踪（累计%% vs 提示日收盘；单日跌≥8%%⛔终止；满%d日结束）" % OBS_DAYS)
    if track_groups:
        for day, rows in track_groups:
            lines.append("· 提示%s：" % day[5:])
            for r in rows:
                if not r["days"]:
                    lines.append("  %s %s  提示日%s暂无后续交易日%s" % (
                        r["code"], r["name"], day[5:], _theme(r["code"])))
                    continue
                segs = []
                for d in r["days"]:
                    seg = "T+%d %+.2f%%" % (d["n"], d["cum"])
                    if d["stop"]:
                        seg += "⛔"
                    segs.append(seg)
                if not r["done"]:
                    for k in range(len(r["days"]) + 1, OBS_DAYS + 1):
                        segs.append("T+%d 待" % k)
                status = ""
                if r["stopped"]:
                    status = " ⛔已终止"
                elif r["done"]:
                    status = " ✓已结束"
                lines.append("  %s %s  %s%s%s" % (
                    r["code"], r["name"], "  ".join(segs), status, _theme(r["code"])))
        lines.append("注：满%d日或单日跌≥8%%即结束列式，不再跟踪。" % OBS_DAYS)
    else:
        lines.append("暂无处于观察期内的命中样本。")
    lines.append("")

    lines.append("📈【新标准V4.4】操作：提示日T+1开盘买、T+3收盘卖(基准策略) ｜ 全样本(2025-01~2026-12-31,4271只,267条)胜率61.80%/期望+2.453%/t=5.16/年化超额+319.22%/6仓回撤-6.71%(六项+三项验证全过、评分卡7/8、黄金7/7) ｜ 扣费后收盘口径·不按最高价；+5~6%止盈/破买入价-5%止损仍可增强。")
    lines.append("历史形态统计，不构成投资建议。")
    return title, "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true", help="只选股落台账，不推送")
    args = ap.parse_args()

    cfg = load_cfg()
    ctx = kit.ModelContext("lotus")
    print("[lotus] 莲花模型每日流程启动(V4.4三分支两段式)，日期=%s" % ctx.today, flush=True)

    universe = ctx.universe()
    print("[lotus] 共同样本池 %d 只" % len(universe), flush=True)

    picks = []
    for x in universe:
        code = str(x.get("code", "")).zfill(6)
        name = x.get("name", "")
        if not code or code == "000000":
            continue
        # 2026-12-21 只跑 V4.0 双分支(放量/缩量)，老逻辑 scan_fierce/scan_retrace 停用
        try:
            sig = scan_one(ctx, code, name)
            if sig:
                picks.append(sig)
        except Exception as e:
            print("[lotus] %s V4.4三分支扫描异常: %s" % (code, e), flush=True)

    # 间隔5~6日优先、下探深度排序
    picks.sort(key=lambda p: (0 if p.get("gap", 0) >= 5 else 1, -p.get("depth", 0)))
    n_high = sum(1 for p in picks if p.get("branch") == "放量")
    n_low = sum(1 for p in picks if p.get("branch") == "缩量")
    n_conf = sum(1 for p in picks if p.get("branch") == "确认")
    print("[lotus] V4.4命中 %d（放量%d/缩量%d/确认%d）；老逻辑已停用" % (
        len(picks), n_high, n_low, n_conf), flush=True)

    # 落台账（仅 V4.0 双分支，保持统一回溯口径）
    tip_date = picks[0]["tip_date"] if picks else ctx.today
    ctx.record(picks, date=tip_date,
               extra={"model_version": cfg.get("版本", "V2.1")})

    # 第二段：V4.0 命中样本逐日跟踪
    track_groups, track_stat = build_history_observe(ctx)

    # 推送
    title, content = build_push(ctx, picks, len(universe), tip_date,
                                track_groups, track_stat)
    if not args.no_push:
        ok, detail = common_notify.send_alert(title, content)
        print("[lotus] 推送结果: %s (%s)" % (ok, detail), flush=True)
    else:
        print("[lotus] --no-push，跳过推送。标题=%s" % title, flush=True)

    print("[lotus] 完成", flush=True)


if __name__ == "__main__":
    main()
