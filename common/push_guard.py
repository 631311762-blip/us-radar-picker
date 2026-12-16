#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推送闸门：时间窗 + 静默开关 + 按天去重（防止同日/非规定时间重复推送）。
========================================================================
背景（2026-11-20）：善水、高位上影当天被多条路径重复触发（统一流水线多次
run + 高位上影独立 cron + 超时重试），用户微信收到好几条相同推送。

2026-12-16 用户要求：每日只在收盘后（16:00–17:30 北京）收到 **一条**
「四大模型 + 行情趋势」汇总，其它时间/其它模型的推送一律停掉。

设计：
  - 时间窗：周一~五 16:00–17:30（闭区间），窗口外 allow() 直接拒绝，不联网。
  - 静默开关：PUSH_SILENT=1 或 PUSH_DIGEST_ONLY=1 时模型级推送只算不发
    （数据/台账/回溯完全不受影响，汇总由 common/daily_digest.py 统一发）。
  - 去重标记落在 common/state/push_dedup/<model>_<date>.json，该目录随 workflow
    回写入库，跨 runner 生效（与领湃「推送去重.json」同一思路）。
  - 推送成功后才写标记（失败允许补推）；同一自然日同模型只放行一次。
  - PUSH_FORCE=1 可强制绕过时间窗/静默/去重（紧急补发用）；标记仅保留 7 天。
  - 不依赖 CWD：路径基于 __file__ 绝对路径。
"""
import json
import os
from datetime import datetime, timedelta, timezone

BJT = timezone(timedelta(hours=8))
_DEDUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "state", "push_dedup")
_KEEP_DAYS = 7

# 推送时间窗（北京时间，闭区间）：每日收盘后 16:00 起，17:30 截止。
PUSH_WINDOW_START = (16, 0)
PUSH_WINDOW_END = (17, 30)

# 被静默的原因文案（日志/Step Summary 用）
REASON_TEXT = {
    "outside_window": "不在推送时间窗（工作日 16:00–17:30）",
    "silent": "已启用静默（PUSH_SILENT/PUSH_DIGEST_ONLY），只算不发",
    "pushed_today": "当日已推送过",
    "forced": "PUSH_FORCE 强制放行",
    "ok": "可推送",
}


def _today():
    return datetime.now(BJT).strftime("%Y-%m-%d")


def _path(model, date):
    safe = "".join(c for c in str(model) if c.isalnum() or c in "-_") or "model"
    return os.path.join(_DEDUP_DIR, "%s_%s.json" % (safe, date))


def already_pushed(model, date=None):
    """今天该模型是否已成功推送过。"""
    p = _path(model, date or _today())
    if not os.path.exists(p):
        return False
    try:
        rec = json.load(open(p, encoding="utf-8"))
        return bool(rec.get("ok"))
    except Exception:
        return False


def mark_pushed(model, date=None, note=""):
    """标记今天该模型已成功推送，并清理过期标记。"""
    day = date or _today()
    p = _path(model, day)
    try:
        os.makedirs(_DEDUP_DIR, exist_ok=True)
        json.dump({"ok": True, "date": day,
                   "at": datetime.now(BJT).isoformat(timespec="seconds"),
                   "note": note},
                  open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    except Exception as e:
        print("[push_guard] 标记写入失败（不影响推送）: %s" % e)
    _gc()


def _gc():
    """只保留最近 N 天的标记文件。"""
    try:
        cutoff = (datetime.now(BJT) - timedelta(days=_KEEP_DAYS)).strftime("%Y-%m-%d")
        for fn in os.listdir(_DEDUP_DIR):
            if not fn.endswith(".json"):
                continue
            # 文件名形如 <model>_<date>.json
            date = fn[:-5].rsplit("_", 1)[-1]
            if date < cutoff:
                try:
                    os.unlink(os.path.join(_DEDUP_DIR, fn))
                except OSError:
                    pass
    except Exception:
        pass


def should_push(model, date=None, force=None):
    """是否应当推送：未被强制且今天没推过 = True。"""
    if force is None:
        force = os.environ.get("PUSH_FORCE", "") == "1"
    return force or not already_pushed(model, date)


# ---------------------------------------------------------------- 时间窗 / 静默
def window_open(now=None):
    """是否在推送时间窗内：北京时间周一~五 16:00–17:30（闭区间）。

    now 传 naive datetime 时按北京时间理解（与 workflow 的 TZ=Asia/Shanghai 一致）。
    """
    now = now or datetime.now(BJT)
    if now.tzinfo is not None:
        now = now.astimezone(BJT)
    if now.weekday() >= 5:          # 周六/周日：无收盘数据，一律不推
        return False
    hm = (now.hour, now.minute)
    return PUSH_WINDOW_START <= hm <= PUSH_WINDOW_END


def silent():
    """模型级推送是否被静默（数据照算、只不发）。"""
    return (os.environ.get("PUSH_SILENT", "") == "1"
            or os.environ.get("PUSH_DIGEST_ONLY", "") == "1")


def allow(tag="", force=None):
    """统一推送闸门：返回 (是否允许, 原因)。

    顺序：PUSH_FORCE → 静默开关 → 时间窗 → 按天去重（tag 非空时）。
    """
    if force is None:
        force = os.environ.get("PUSH_FORCE", "") == "1"
    if force:
        return True, "forced"
    if silent():
        return False, "silent"
    if not window_open():
        return False, "outside_window"
    if tag and already_pushed(tag):
        return False, "pushed_today"
    return True, "ok"


def guard(tag="", force=None):
    """闸门布尔版：被拦截时打印原因并返回 False（各模型推送函数入口直接用）。"""
    ok, reason = allow(tag, force)
    if not ok:
        print("[push_guard] %s 推送已拦截：%s"
              % (tag or "未命名", REASON_TEXT.get(reason, reason)), flush=True)
    return ok
