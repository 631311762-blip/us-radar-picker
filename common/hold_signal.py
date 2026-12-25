#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hold_signal.py —— 持仓段「持有决策信号」统一标注（四模型共用，2026-12-11）
==========================================================================
用户诉求：持仓票每天自动标注「题材是否退潮 / 龙头是否炸板 / 是否触发移动止盈」，
给出明确的「拿 / 减 / 走」决策提示，帮助收益最大化、杜绝坐过山车。

设计原则：
  1. 只做标注，不改选股/排序/买卖状态——失败安全，异常返回空串。
  2. 复用已有的题材标签(follow_tags)、退潮/炸板状态、收益数据，不重复造轮子。
  3. 判定口径来自模型真实回测：
     - 题材启动确认组胜率66% vs 疑一日游39%（197次脉冲回测, DAILY_PUSH_RULES）
     - 2026-12-25 修订（2026 全年 658,919 条标识事后验证，见《题材退潮炸板标识_2026全量验证_1225》）：
       * ⚠️炸板退潮只对被标票本身成立（T+3 −1.30%、超额 −1.10%）；
         同题材相关龙头反而 +3.25%，故龙头/潜龙遇炸板降为 🟡减，不外推 🔴走。
       * ↘题材退潮旧口径覆盖当日收跌票 96.2%、T+3 超额 +0.01%（≈随机），
         不再直接 🔴走；只有「近5日涨≥5% 且 当日跌≥6%」或跌停才 🔴走
         （收紧后 4,605 条：T+3 −2.02%、超额 −1.63%），其余降为 🟡减/观察。
       * 正则移除「未封板」，theme_tag 不再参与退潮判定。
     - 宽松移动止盈：盘中+10%激活、收盘破峰值×0.97离场（yida config）
     - 怡达高危区：D3涨≥6%时收盘峰值回撤2%离场（v7.1）

接口：
  from hold_signal import hold_hint
  hint = hold_hint(ret=5.2, hi_ret=8.0, theme_tag="...", radar_tag="...",
                   strength="↗强势", days=2, model="yida", buy=17.0, last=18.0)
  # -> "🟢拿" / "🟡减" / "🔴走" 的完整提示串

独立测试：
  python3 common/hold_signal.py
"""
import re


# 移动止盈参数（与 yida/config.json 一致）
TP_ACTIVATE = 10.0    # 盘中+10%激活移动止盈
TP_DRAWDOWN = 3.0     # 激活后收盘跌破峰值×(1-3%)离场（宽松版）
DD_TRIGGER = 6.0      # 高危区：D3涨≥6%
DD_DRAWDOWN = 2.0     # 高危区收盘峰值回撤2%离场

# 决策等级
LVL_KEEP = "🟢拿"     # 继续持有
LVL_TRIM = "🟡减"     # 减仓/盯紧
LVL_EXIT = "🔴走"     # 建议离场


def _num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _is_retreat(tag):
    """炸板退潮识别（2026-12-25 修订）：只认「炸板」，不再把
    「题材退潮/熄火/未封板/跌多」直接判为立即离场。"""
    if not tag:
        return False
    return bool(re.search(r"炸板", str(tag)))


def _theme_fade_chg(tag):
    """识别「↘题材退潮(收X%)」，返回当日收盘跌幅(%)，无则 None。"""
    m = re.search(r"题材退潮[^0-9+\-]*收\s*([-+]?\d+(?:\.\d+)?)%", str(tag or ""))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


_STORE = None


def _r5_from_store(code, date=None):
    """标识日之前 5 日累计涨幅% = (T-1收盘 / T-5收盘 - 1)，不含当日，
    与 2026-12-25 全量回溯口径一致；IO 失败安全返回 None。"""
    global _STORE
    try:
        if _STORE is None:
            import market_store
            _STORE = market_store.MarketStore()
        bars = _STORE.load_bars(code, end=(date or None), count=6)
        if len(bars) < 6:
            return None
        p0 = _num(bars[-6].get("close"))  # T-5
        p1 = _num(bars[-2].get("close"))  # T-1（不含当日）
        return (p1 / p0 - 1) * 100 if p0 > 0 and p1 > 0 else None
    except Exception:
        return None


def _is_leader(tag):
    """龙头/潜龙识别（来自题材标签）。"""
    if not tag:
        return False
    return bool(re.search(r"潜龙|龙头|领涨|候补", str(tag)))


def hold_hint(ret=None, hi_ret=None, theme_tag="", radar_tag="", strength="",
              days=None, model="", buy=None, last=None, peak_close=None,
              high_water=None, max_hold=None, is_high_risk=False,
              gap_open=None, low_of_day=None, stop_line=None,
              code=None, r5=None, leader=False, date=None):
    """生成持仓决策提示串。纯函数，任何异常返回空串（不影响主推送）。

    参数：
      ret       当前累计收益%（相对买入价）
      hi_ret    持有期最高收益%
      theme_tag 题材标签（tag_codes / display_tag_codes 结果）
      radar_tag 跟踪段雷达状态（follow_tags 结果：炸板/退潮等）
      strength  回调抗跌强势标注（↗强势/↗偏强/↘弱势）
      days      持有第几天（首推当天=1）
      model     模型名（yida/oya/powei/lotus）
      buy/last  买入价/现价（用于算移动止盈触发价）
      peak_close 持仓期最高收盘价（移动止盈锚）
      high_water 持仓期最高价（>=buy 的绝对值，算激活价）
      max_hold  该模型最大持有天数（怡达3/5、奥雅3、破位3）
      is_high_risk 怡达高危区（D3涨≥6%）
      code/r5/leader/date 2026-12-25 退潮修订新增（均有默认值，向后兼容）：
        code      股票代码，未提供 r5 时用于从本地行情库读取近5日累计涨幅
        r5        近5日累计涨幅%（优先于 code 自动读取）
        leader    该票是否为所属题材龙头/潜龙定位（炸板时不 🔴走，降 🟡减）
        date      判定日期，用于读取 r5
    """
    try:
        ret = _num(ret)
        hi_ret = _num(hi_ret) if hi_ret is not None else ret
        days = int(days) if days else 0
        buy = _num(buy, 0)
        last = _num(last, 0)

        parts = []
        level = LVL_KEEP
        reason = []

        # ① 炸板退潮 / 高位题材退潮（2026-12-25 修订）
        #    全量事后验证：炸板只对被标票本身偏跌(T+3 −1.30%)，相关龙头反而 +3.25%；
        #    ↘题材退潮旧口径超额 +0.01%(≈随机)，仅「近5日涨≥5%且当日跌≥6%」或跌停才 🔴走。
        fade_chg = _theme_fade_chg(radar_tag)
        is_zhaban = _is_retreat(radar_tag)
        is_high_fade = False
        if fade_chg is not None:
            _r5 = r5 if r5 is not None else _r5_from_store(code, date)
            if fade_chg <= -6.0 and ((_r5 is not None and _r5 >= 5.0) or fade_chg <= -9.5):
                is_high_fade = True
        if is_zhaban or is_high_fade:
            if is_zhaban and (leader or _is_leader(theme_tag) or _is_leader(radar_tag)):
                level = LVL_TRIM
                reason.append("炸板但属题材龙头,减仓观察")
            else:
                level = LVL_EXIT
                reason.append("炸板退潮" if is_zhaban else "高位题材退潮")
        elif fade_chg is not None:
            if level != LVL_EXIT:
                level = LVL_TRIM
            reason.append("题材退潮(观察)")

        # ② 弱势标注 —— 减
        if "弱势" in str(strength) or "跌多" in str(theme_tag):
            if level != LVL_EXIT:
                level = LVL_TRIM
            reason.append("走势转弱")

        # ③ 移动止盈触发（宽松版：激活后收盘破峰值×0.97）
        if peak_close and buy:
            peak = _num(peak_close)
            stop_px = round(peak * (1 - TP_DRAWDOWN / 100.0), 2)
            activated = (high_water and _num(high_water) >= buy * (1 + TP_ACTIVATE / 100.0)) or hi_ret >= TP_ACTIVATE
            if activated:
                if last and last < stop_px:
                    level = LVL_EXIT
                    reason.append("破移动止盈线")
                else:
                    reason.append(f"止盈线{stop_px}")

        # ④ 高危区回撤止盈（怡达 v7.1）
        if is_high_risk and peak_close and last:
            peak = _num(peak_close)
            stop_px = round(peak * (1 - DD_DRAWDOWN / 100.0), 2)
            if last < stop_px:
                level = LVL_EXIT
                reason.append("破高危回撤线")

        # ⑤ 持有到期 —— 复核走
        if max_hold and days >= max_hold and level != LVL_EXIT:
            level = LVL_TRIM
            reason.append(f"持有满{days}日(上限{max_hold})")

        # ⑥ 强势延续 -- 拿住
        if _is_leader(theme_tag) and "强势" in str(strength) and level == LVL_KEEP:
            reason.append("龙头+强势,拿住")

        # ⑦ 跳空低开处理（2026-12-11 用户课题：低开恐慌反复割错）
        # 核心：低开幅度不能预测走势（880样本：翻红率仅24%、深低开上涨概率37.9%），
        # 真正分水岭是"低开高走 vs 低开低走"。低开但未破止损线 → 提示观察30分钟，别恐慌割。
        if gap_open is not None and _num(gap_open) <= -2.0:
            g = _num(gap_open)
            lo = _num(low_of_day) if low_of_day is not None else g
            broke_stop = bool(stop_line and last and _num(last) < _num(stop_line))
            if broke_stop:
                if level != LVL_EXIT:
                    level = LVL_EXIT
                    reason.append(f"低开{g:.1f}%破止损线")
            elif lo >= g - 0.5:
                # 最低价没比开盘低多少 → 低开即见底（东方日升/京蓝型洗盘）
                if level == LVL_KEEP:
                    reason.append(f"低开{g:.1f}%但守住开盘→洗盘,观察30分")
            else:
                # 低开后继续下探 → 真转弱（扬帆型）
                if level == LVL_KEEP:
                    level = LVL_TRIM
                    reason.append(f"低开{g:.1f}%续走低,反弹减仓")

        if not reason:
            reason.append("未触发离场信号")

        parts.append(level)
        parts.append("·".join(reason))
        return " ".join(parts)
    except Exception:
        return ""


def main():
    print("hold_signal 自检（决策信号示例）：")
    cases = [
        dict(ret=5.2, hi_ret=8.0, theme_tag="算力·R0.78·领涨", radar_tag="", strength="↗强势", days=2, model="yida", max_hold=3),
        dict(ret=1.0, hi_ret=3.0, theme_tag="化工·R0.6·涨少", radar_tag="⚠️炸板退潮", strength="↘弱势", days=2, model="powei", max_hold=3),
        dict(ret=-3.6, hi_ret=1.0, theme_tag="机器人·R0.7·跟涨", radar_tag="", strength="↘弱势", days=3, model="oya", max_hold=3),
        dict(ret=12.0, hi_ret=15.0, theme_tag="算力·R0.8·龙头", radar_tag="", strength="↗强势", days=4, model="yida", buy=17.0, last=18.5, peak_close=19.0, high_water=19.5, max_hold=5),
        dict(ret=-3.8, hi_ret=-3.8, theme_tag="光伏·R0.7·领涨", radar_tag="", days=2, model="yida", gap_open=-3.82, low_of_day=-3.93, last=8.57, stop_line=8.0),  # 东方日升型：低开守住→洗盘
        dict(ret=-3.3, hi_ret=-3.3, theme_tag="化工·R0.6·跟涨", radar_tag="", days=2, model="powei", gap_open=-3.26, low_of_day=-8.87, last=8.76, stop_line=8.0),  # 扬帆型：低开续走低→减
        # 2026-12-25 退潮修订自检
        dict(ret=6.0, hi_ret=9.0, theme_tag="化工·R0.6·涨少", radar_tag="⚠️炸板退潮(触板未封 收7.2%)", days=2, model="yida", max_hold=3),  # 炸板非龙头→🔴走
        dict(ret=6.0, hi_ret=9.0, theme_tag="算力·R0.8·龙头", radar_tag="⚠️炸板退潮(触板未封 收7.2%)", leader=True, days=2, model="yida", max_hold=3),  # 炸板但龙头→🟡减
        dict(ret=-1.5, hi_ret=2.0, theme_tag="化工·R0.6·涨少", radar_tag="↘题材退潮(收-2.1%)", days=2, model="yida", max_hold=3),  # 普通退潮→🟡减观察
        dict(ret=-6.8, hi_ret=3.0, theme_tag="化工·R0.6·涨少", radar_tag="↘题材退潮(收-7.0%)", r5=8.2, days=2, model="yida", max_hold=3),  # 高位急跌→🔴走
        dict(ret=2.0, hi_ret=3.0, theme_tag="算力·R0.8·领涨", radar_tag="算力概念·⚡今日启动·未封板跟随", days=2, model="yida", max_hold=3),  # 未封板跟随→不🔴走
    ]
    for i, kw in enumerate(cases, 1):
        print(f"  {i}. {hold_hint(**kw)}")


if __name__ == "__main__":
    main()
