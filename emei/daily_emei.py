#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""峨眉模型（观察版）· 每日选股（试盘日 + 放量突破提示日）

统一接入 common/kit.py：
  · 样本池：common/state/universe.json（已剔除 ST/立信/监管/次新）
  · K线：ctx.kline 共享缓存（严格离线）
  · 台账：ctx.record() 落入 common/state/recommendations/emei/
  · 推送：与奥雅一致 —— stock-v3/wechat_push.py（Server酱，SERVERCHAN_SENDKEY），
          走 common/push_guard.py 的 16:00–17:30 时间窗 + emei 当日去重

运行：
  python3 emei/daily_emei.py              # 正式：扫描+台账+推送
  python3 emei/daily_emei.py --no-push    # 调试：只扫描+台账
"""
import argparse
import importlib.util
import json
import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "common"))
sys.path.insert(0, os.path.dirname(__file__))

import kit                      # noqa: E402
import emei_model as emei       # noqa: E402

WECHAT_PUSH_PATH = os.path.join(REPO_ROOT, "stock-v3", "wechat_push.py")

try:
    import common_lib as cm
except Exception:               # pragma: no cover
    cm = None


def load_cfg():
    path = os.path.join(os.path.dirname(__file__), "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def hs300_ret20_at(target):
    """返回 (沪深300近20交易日收益%, 实际使用的基准日期)。基准落后时用最近<=target日期。"""
    path = os.path.join(REPO_ROOT, "common/state/hs300_daily.json")
    try:
        data = json.load(open(path, encoding="utf-8")).get("data", [])
    except Exception:
        return None, None
    hseq = sorted((str(x.get("date")), float(x["close"])) for x in data
                  if x.get("date") and x.get("close"))
    idx = None
    for i, (d, _) in enumerate(hseq):
        if d <= target:
            idx = i
        else:
            break
    if idx is None or idx < 20:
        return None, None
    d_now, c_now = hseq[idx]
    c_prev = hseq[idx - 20][1]
    if c_prev <= 0:
        return None, None
    return (c_now / c_prev - 1) * 100, d_now


def build_push(target, picks, universe_n, hs_used, cfg, observe_r42_picks=None,
               observe_pool_picks=None, r4_total=0):
    title = "峨眉模型(观察) %s 命中%d只" % (target, len(picks))
    lines = []
    lines.append("📈【峨眉模型(观察版) %s】试盘日+放量突破提示日" % target)
    lines.append("全市场样本池 %d 只｜今日命中 %d 只｜沪深300近20日 %s（基准日 %s）" % (
        universe_n, len(picks),
        ("%+.2f%%" % hs_used[0]) if hs_used[0] is not None else "N/A",
        hs_used[1] or "N/A"))
    lines.append("")
    if picks:
        for p in picks:
            lines.append("%s %s  提示=%s 试盘=%s(间隔%d日)" % (
                p["code"], p["name"], p["tip_date"], p["trial_date"], p["gap"]))
            lines.append("  量比 试盘%.2f/提示%.2f｜提示涨%.2f%% 上影%.2f%%｜突破整理高%.2f→收%.2f(MA20 %.2f, +%.2f%%)" % (
                p["trial_vr"], p["tip_vr"], p["tip_pct"], p["tip_upper"],
                p["cons_high"], p["tip_close"], p["ma20"], p["dist_ma20"]))
            lines.append("  试盘上影%.2f%%/冲高%.2f%%｜前高未破(20日高%.2f/60日高%.2f)｜市场20日%+.2f%%" % (
                p["trial_shadow"], p["trial_high_pct"], p["trial_prior20h"],
                p["trial_prior60h"], p["mkt_ret20"] or 0.0))
    else:
        lines.append("今日无命中。")
    lines.append("")
    # 观察池 R4.2 分支（A9/B2_9 404条方案，仅观察非买入，不进主榜/台账）
    observe_r42_picks = observe_r42_picks or []
    lines += ["", "【峨眉观察池 R4.2 分支（A9/B2_9 404条方案，仅观察，非买入）】"]
    if observe_r42_picks:
        for g in observe_r42_picks:
            lines.append("- %s %s ｜ [%s] ｜ 压力线%.2f(前20/30日自适应) → 高%.2f(+%.2f%%) 收%.2f(%.2f%%) ｜ 量比%.2f 量/前日%.2f 上影%.2f%% ｜ MA20斜率%.2f%% 距MA5%.2f%% 距MA20%.2f%% ｜ 5日涨%.2f%% 10日涨%.2f%% ｜ LT=%.2f" % (
                g["code"], g["name"], g.get("r42_branch_label", "未入主分支"),
                g["pressure"], g["high"], g["high_pct"], g["close"], g["close_pct"],
                g["vr"], g.get("v_vs_prev", 0.0), g["upper"],
                g.get("ma20_slope5", 0.0), g.get("c_vs_ma5", 0.0), g.get("c_vs_ma20", 0.0),
                g.get("ret5_pre", 0.0), g.get("ret10_pre", 0.0), g["LT"]))
    else:
        lines.append("今日无分支命中。")
    lines.append("  R4.1全量观察今日 %d 只：分支命中 %d 只，未入分支 %d 只（仅计数，不推送）。" % (
        r4_total, len(observe_r42_picks), max(0, r4_total - len(observe_r42_picks))))
    lines.append("  分支规则：量/前日2~5倍为有效放量；A9均线刚拐头·贴线突破（MA20斜率0~2%、上影≤7%、距MA5≤9%、5日涨≤10%、10日涨≤20%、距MA20≤15%）；B2中继整理·标准放量（剔除A9，5日涨5~10%、MA10斜率0~5%、量比2.5~5、上影≤9%、距MA5≤9%、10日涨≤20%、距MA20≤15%）。404条回测：胜率55.7%、净期望+3.11%、t5.29、6仓回撤-11.26%，六条+三项全过、评分卡7/8；仅观察非买入。")
    # 观察池动态分层（S/L1 逐条，L2 仅计数，避免刷屏；破 LT 自动移出）
    observe_pool_picks = observe_pool_picks or []
    if observe_pool_picks:
        lines += ["", "【峨眉观察池动态分层（仅观察，非买入）】"]
        by_tier = {}
        for g in observe_pool_picks:
            by_tier.setdefault(g["tier"], []).append(g)
        for t in ("S", "L1"):
            arr = sorted(by_tier.get(t, []), key=lambda z: (-z["vx3"], z["code"]))
            for g in arr:
                lines.append("- %s %s ｜ [%s] ｜ 入池%s(存续%d日) ｜ 压力线%.2f LT=%.2f ｜ vx1/2/3=%.2f/%.2f/%.2f" % (
                    g["code"], g["name"], g["tier_label"], g["tip_date"], g["pool_days"],
                    g["pressure"], g["LT"], g["vx1"], g["vx2"], g["vx3"]))
        n_l2 = len(by_tier.get("L2", []))
        lines.append("  分层：S蓄势升级 %d 只、L1强势承接 %d 只、L2缩量守位 %d 只(仅计数)；T+1~T+3收盘不破LT为存续底线，vx3>0.7为L1，满10日未破LT且未破P×0.97升S；任一收盘破LT即移出观察池。仅分层标注，非买入。" % (
            len(by_tier.get("S", [])), len(by_tier.get("L1", [])), n_l2))
    else:
        lines += ["", "【峨眉观察池动态分层】当前存续 0 只"]
    lines.append("")
    lines.append("口径：T+1开盘买、T+5收盘卖（扣费0.16%）；全样本2024-06~2026-12-18，"
                 + str(cfg.get("回测摘要", "")))
    lines.append("⚠️ 本模型已降级为观察样本，仅供观察，不构成投资建议。")
    return title, "\n".join(lines)


def send_wechat(title, content):
    """与奥雅同一推送通道：stock-v3/wechat_push.py（Server酱）+ push_guard(tag=emei)。"""
    spec = importlib.util.spec_from_file_location("wechat_push", WECHAT_PUSH_PATH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ok, detail = m.push(title, content, tag="emei")
    if ok and "跳过" not in str(detail):
        try:
            import push_guard as _pg
            _pg.mark_pushed("emei", note=title)
        except Exception as e:
            print("[emei] 推送去重标记写入失败(不影响): %s" % e, flush=True)
    return ok, detail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true", help="只选股落台账，不推送")
    args = ap.parse_args()

    cfg = load_cfg()
    ctx = kit.ModelContext(emei.MODEL_KEY)
    target = ctx.today
    if cm is not None:
        try:
            qd = cm.latest_quote_date_fast()
            if qd:
                target = qd
        except Exception:
            pass
    hs20, hs_date = hs300_ret20_at(target)
    if hs_date and hs_date != target:
        print("[emei] 提示：沪深300基准最新日 %s 落后于行情日 %s，市场过滤沿用最近基准日"
              % (hs_date, target), flush=True)

    print("[emei] 峨眉模型每日扫描启动(%s)，日期=%s，沪深300近20日=%s" % (
        emei.VERSION, target, ("%+.2f%%" % hs20) if hs20 is not None else "N/A"), flush=True)

    universe = ctx.universe()
    print("[emei] 共同样本池 %d 只" % len(universe), flush=True)

    picks = []
    observe_r4_all = []
    observe_pool_picks = []
    for x in universe:
        code = str(x.get("code", "")).zfill(6)
        name = x.get("name", "")
        if not code or code == "000000":
            continue
        try:
            sig = emei.scan_one(ctx, code, name, target=target, hs_ret20=hs20)
            if sig:
                picks.append(sig)
        except Exception as e:
            print("[emei] %s 扫描异常: %s" % (code, e), flush=True)
        # 2027-01-02: R4.2 分支观察（R4.1压力线观察池 + A9/B2_9 404条方案，仅观察非买入）
        try:
            obs = emei.scan_observe_r4(ctx, code, name, target=target)
            if obs:
                observe_r4_all.append(obs)
        except Exception as e:
            print("[emei] %s R4.2观察扫描异常: %s" % (code, e), flush=True)
        # 2027-01-02: 观察池动态分层（存续中、非当日新入池，破LT自动移出）
        try:
            pool = emei.scan_observe_pool(ctx, code, name, target=target)
            if pool and pool["tip_date"] != target:
                observe_pool_picks.append(pool)
        except Exception as e:
            print("[emei] %s 观察池分层异常: %s" % (code, e), flush=True)

    observe_r42_picks = [g for g in observe_r4_all if g.get("r42_branch")]
    observe_r42_picks.sort(key=lambda g: (0 if g.get("r42_branch") == "A9" else 1,
                                          -g.get("vr", 0), g.get("code", "")))
    picks.sort(key=lambda p: (-p.get("tip_vr", 0), p.get("code", "")))
    print("[emei] 旧V1.1试盘命中 %d 只；R4.1全量观察 %d 只 → R4.2分支命中 %d 只；观察池存续 %d 只" % (
        len(picks), len(observe_r4_all), len(observe_r42_picks), len(observe_pool_picks)), flush=True)
    for p in picks:
        print("[emei] %s %s 提示=%s 试盘=%s 间隔%d 量比%.2f 上影%.2f%%" % (
            p["code"], p["name"], p["tip_date"], p["trial_date"], p["gap"],
            p["tip_vr"], p["tip_upper"]), flush=True)
    for g in observe_r42_picks:
        print("[emei] R4.2 %s %s [%s] 提示=%s 量比%.2f 量/前日%.2f 上影%.2f%%" % (
            g["code"], g["name"], g.get("r42_branch_label", ""), g["tip_date"],
            g.get("vr", 0), g.get("v_vs_prev", 0), g.get("upper", 0)), flush=True)

    ctx.record(picks, date=target, extra={"model_version": emei.VERSION,
                                            "mode": "observation"})

    title, content = build_push(target, picks, len(universe), (hs20, hs_date), cfg,
                                observe_r42_picks=observe_r42_picks,
                                observe_pool_picks=observe_pool_picks,
                                r4_total=len(observe_r4_all))
    if not args.no_push:
        ok, detail = send_wechat(title, content)
        print("[emei] 推送结果: %s (%s)" % (ok, detail), flush=True)
    else:
        print("[emei] --no-push，跳过推送。标题=%s" % title, flush=True)
    print("[emei] 完成", flush=True)


if __name__ == "__main__":
    main()
