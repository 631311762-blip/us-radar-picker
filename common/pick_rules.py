#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""四模型统一选股口径（流水线唯一真源）。

用户 2026-12-09 定案，四大模型（怡达 / 破位 / 莲花 / 奥雅）统一执行：

一、提示日必须因果
    · 只用「提示日当天及之前已收盘」的行情判定当日是否为提示日；
    · 不得使用 T+1 及以后的行情去确认/回溯当日信号（马后炮）；
    · 不得因为后续股价上涨，反过来改推一个更早的提示日，导致历史样本过期。

二、历史跟踪只认「真实推荐过」的票
    · 历史跟踪段的每一只票，必须来自该模型自己的推荐台账（前几日真实推荐）；
    · 当日新推只进「当日」段，不进「历史」段，避免同票两段重复、冒充历史样本；
    · 历史窗口按交易日计（含首推当天=第1天），超出窗口即静默退出：
          powei（破位）   5 日
          zhushanglang（奥雅） 5 日
          yida（怡达）    3 日
          lotus（莲花）   3 日

各模型一律通过 `history_days(model)` 读取窗口，禁止再各自写死 3/5，
保证流水线口径一致、可单点调整。

三、台账登记时间门槛（2026-12-10 用户定案）
    每日任务收盘后跑出的样本才允许落盘登记并进入后续跟踪：
        仅【交易日 15:00（北京时间）之后】运行成功的批次才写入台账；
        盘中（<15:00）或非交易日运行一律视为测试，不登记、不污染历史跟踪/结算。
    各写入口统一调用 `recording_allowed()`，被拒绝时跳过写入并打印原因。
"""

from datetime import datetime, timedelta, timezone

BJT = timezone(timedelta(hours=8))

# 历史跟踪窗口（交易日，含首推当天）。模型名与 common/registry.json 保持一致。
HISTORY_DAYS = {
    "yida": 3,          # 怡达：阴跌放量 D2 提示，跟踪 3 个交易日
    "lotus": 3,         # 莲花：精选池提示后 T+1..T+3
    "powei": 5,         # 破位：假破位收复，跟踪 5 个交易日
    "zhushanglang": 5,  # 奥雅（主升浪）：突破首推后 5 个交易日
    "emei": 5,          # 峨眉：试盘+放量突破提示日，T+1开盘买/T+5收盘卖
    "xinghuan": 3,      # 星环：上影锚点A→T=A+2确认，T+1开盘买/T+3收盘卖
    "shanshi": 5,       # 山石（V2观察版）：每日推送今日+前五个交易日样本
}

# 语义开关：提示日判定只允许使用当日及之前数据（保留常量便于审阅/回滚）。
SIGNAL_SAME_DAY_ONLY = True

# 台账登记门槛：交易日 15:00（北京）收盘后。
RECORD_AFTER = (15, 0)


def history_days(model, default=None):
    """返回该模型历史跟踪窗口（交易日，含首推当天）；未登记返回 default。"""
    return HISTORY_DAYS.get(str(model), default)


def after_close(now=None):
    """是否已到当日 15:00（北京）。返回 (bool, 原因)。now 可注入便于测试。"""
    now = now or datetime.now(BJT)
    if now.tzinfo is None:
        now = now.replace(tzinfo=BJT)
    now = now.astimezone(BJT)
    if (now.hour, now.minute) < RECORD_AFTER:
        return False, "盘中（%02d:%02d<15:00）运行视为测试，不登记台账" % (now.hour, now.minute)
    return True, ""


def recording_allowed(now=None, quote_date=None):
    """是否允许把本次选股结果【登记进台账】（新增样本，进入后续跟踪）。

    仅交易日 15:00（北京）之后返回 True；盘中/非交易日/行情未更新一律 False。
    now        : 可注入 datetime（naive 视为北京时间），默认当前北京时间；
    quote_date : 行情库最新交易日 YYYY-MM-DD，缺省自动从共同行情库读取。
    返回 (bool, 原因)。
    """
    ok, why = after_close(now)
    if not ok:
        return False, why
    now = now or datetime.now(BJT)
    if now.tzinfo is None:
        now = now.replace(tzinfo=BJT)
    today = now.astimezone(BJT).strftime("%Y-%m-%d")
    if quote_date is None:
        try:
            import common_lib as cm       # 惰性导入，避免拖重 pick_rules
            # 2026-12-16 修复：离线模式(COMMON_OFFLINE=1)禁止联网，latest_quote_date()
            # 抓样本K线会返回 None → 误判"行情未更新"跳过台账登记。改读本地行情库末日。
            quote_date = cm.latest_quote_date_fast()
        except Exception as _e:
            return False, "无法确认交易日（%s），谨慎起见不登记台账" % _e
    if not quote_date or quote_date != today:
        return False, "非交易日/行情未更新（行情最新日%s，今日%s），不登记台账" % (quote_date, today)
    return True, ""
