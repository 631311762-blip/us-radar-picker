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
     - 炸板退潮/题材退潮=立即走（theme_radar 跟踪段状态）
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
    """退潮/炸板状态识别（来自 follow_tags / radar_follow_tags）。"""
    if not tag:
        return False
    return bool(re.search(r"炸板|退潮|熄火|未封板|跟风.*跌多|劣跟风", str(tag)))


def _is_leader(tag):
    """龙头/潜龙识别（来自题材标签）。"""
    if not tag:
        return False
    return bool(re.search(r"潜龙|龙头|领涨|候补", str(tag)))


def hold_hint(ret=None, hi_ret=None, theme_tag="", radar_tag="", strength="",
              days=None, model="", buy=None, last=None, peak_close=None,
              high_water=None, max_hold=None, is_high_risk=False,
              gap_open=None, low_of_day=None, stop_line=None):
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

        # ① 题材退潮 / 炸板 —— 最高优先级，立即走
        if _is_retreat(radar_tag) or _is_retreat(theme_tag):
            level = LVL_EXIT
            reason.append("题材退潮/炸板")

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
    ]
    for i, kw in enumerate(cases, 1):
        print(f"  {i}. {hold_hint(**kw)}")


if __name__ == "__main__":
    main()
