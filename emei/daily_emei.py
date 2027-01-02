#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""峨眉模型（实盘 R4.2）· 每日选股（A9均线刚拐头·贴线突破 / B2中继整理·标准放量）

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
import datetime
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


def build_push(target, picks, universe_n, hs_used, cfg, observe_r4_picks=None,
               observe_pool_picks=None):
    """峨眉实盘推送：① R4.2 主榜（A9/B2）② R4.1 观察池全量计数 ③ 观察池动态分层。
    2027-01-02 用户定：R4.2 升为实盘模型（与怡达/破位/奥雅/莲花/星环一致）；
    R4.1 观察池与动态分层继续保留推送（仅观察、非买入）。"""
    title = "峨眉模型 %s 命中%d只" % (target, len(picks))
    lines = []
    lines.append("📈【峨眉模型 R4.2（实盘） %s】A9均线刚拐头·贴线突破 / B2中继整理·标准放量" % target)
    lines.append("全市场样本池 %d 只｜今日命中 %d 只｜沪深300近20日 %s（基准日 %s）" % (
        universe_n, len(picks),
        ("%+.2f%%" % hs_used[0]) if hs_used[0] is not None else "N/A",
        hs_used[1] or "N/A"))
    lines.append("")
    if picks:
        for p in picks:
            lines.append("%s %s ｜ [%s] ｜ 提示=%s" % (
                p["code"], p["name"], p.get("r42_branch_label", ""), p["tip_date"]))
            lines.append("  压力线%.2f → 高%.2f(+%.2f%%) 收%.2f(%.2f%%) ｜ 量比%.2f 量/前日%.2f 上影%.2f%% 冲高%.2f%%" % (
                p["pressure"], p["high"], p["high_pct"], p["close"], p["close_pct"],
                p["vr"], p.get("v_vs_prev", 0.0), p["upper"], p["h_pct"]))
            lines.append("  MA20斜率%.2f%% ｜ 距MA5 %.2f%% 距MA20 %.2f%% ｜ 5日涨%.2f%% 10日涨%.2f%% ｜ LT=%.2f" % (
                p.get("ma20_slope5", 0.0), p.get("c_vs_ma5", 0.0), p.get("c_vs_ma20", 0.0),
                p.get("ret5_pre", 0.0), p.get("ret10_pre", 0.0), p.get("LT", 0.0)))
        lines.append("  分支规则：量/前日2~5倍为前提；A9（MA20斜率0~2%、上影≤7%、距MA5≤9%、5日涨≤10%、10日涨≤20%、距MA20≤15%）；B2（剔除A9，5日涨5~10%、MA10斜率0~5%、量比2.5~5、上影≤9%、距MA5≤9%、10日涨≤20%、距MA20≤15%）。")
    else:
        lines.append("今日无命中。")
    lines.append("")
    # R4.1 全量观察池（未入分支仅计数，保留观察）
    observe_r4_picks = observe_r4_picks or []
    n_all = len(observe_r4_picks)
    n_branch = len([g for g in observe_r4_picks if g.get("r42_branch")])
    lines += ["", "【峨眉观察池 R4.1（观察，非买入）】今日 R4.1 全量命中 %d 只：入主榜分支 %d 只（见上）、未入分支 %d 只（仅计数）" % (
        n_all, n_branch, max(0, n_all - n_branch))]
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
    lines.append("口径：T+1开盘买、T+5收盘卖（扣费0.16%）；全样本2024-06-01~2026-12-18（404条/评估396条）：胜率56.06%、净期望+3.194%、t5.413、正期望月26/31、年化超额+445.50%、6仓回撤-11.26%；六条+三项验证全过、评分卡7/8、前缀404/404；标定样本覆盖2/6（英方软件688435=A9、奥雅股份300949=A9）。")
    lines.append("⚠️ 观察池分层仅作观察、非买入；本模型为实盘模型（R4.2），信号仅供研究参考，不构成投资建议。")
    lines.append("📏 支撑/压力线统一口径：common/level_lines.py（R=起涨前60日非冲高回落最高价，S=有效突破前10日双触及回踩平台；型A缩量回踩/型B洗盘后收复确认压力转支撑）；个股诊断一律以此为准。")
    return title, "\n".join(lines)



def write_observe_group(target, observe_r4_all, observe_pool_picks, universe_n):
    """落盘峨眉观察数据（供 daily_digest「观察组」/同花顺观察组使用）。
    仅统计前置层共同样本池（ctx.universe，已剔除 ST/立信/监管/次新）里扫出的标的。"""
    try:
        em = [g for g in (observe_r4_all or []) if g.get("code")]
        pool = {"S": [], "L1": [], "L2": [], "L0": []}
        for g in observe_pool_picks or []:
            tier = g.get("tier")
            if tier not in pool:
                continue
            pool[tier].append({
                "code": str(g.get("code")), "name": g.get("name", ""),
                "tier": tier, "tier_label": g.get("tier_label", ""),
                "tip_date": g.get("tip_date", ""), "pool_days": g.get("pool_days", 0),
            })
        data = {
            "date": str(target), "model": "emei",
            "universe_n": int(universe_n or 0),
            "r41": [{"code": str(g.get("code")), "name": g.get("name", ""),
                     "tip_date": g.get("tip_date", ""),
                     "branch": g.get("r42_branch") or ""} for g in em],
            "pool": pool,
            "counts": {"r41": len(em), "S": len(pool["S"]), "L1": len(pool["L1"]),
                       "L2": len(pool["L2"]), "L0": len(pool["L0"])},
            "written_at": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        outdir = os.path.join(REPO_ROOT, "common", "state", "observe_group")
        os.makedirs(outdir, exist_ok=True)
        with open(os.path.join(outdir, "emei_%s.json" % target), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except Exception as e:
        print("[emei] 观察组落盘失败(不影响主流程): %s" % e, flush=True)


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
    # 2027-01-02 观测池回溯用：指定行情日回放，且不污染当日推荐台账
    ap.add_argument("--date", default="", help="回放用：指定行情日 YYYY-MM-DD")
    ap.add_argument("--no-record", action="store_true", help="回放用：跳过推荐台账落盘")
    args = ap.parse_args()

    cfg = load_cfg()
    ctx = kit.ModelContext(emei.MODEL_KEY)
    target = args.date.strip() or ctx.today
    if args.date.strip():
        # 回放模式：让共享 K 线按该日截断（不改动生产路径的取数逻辑）
        ctx.replay_end = args.date.strip()
    if not args.date and cm is not None:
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
        emei.PROD_VERSION, target, ("%+.2f%%" % hs20) if hs20 is not None else "N/A"), flush=True)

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
        # 2027-01-02 用户定：R4.2（A9/B2 404方案）为峨眉实盘模型；
        # R4.1 全量观察池与动态分层保留（仅观察、非买入）
        try:
            obs = emei.scan_observe_r4(ctx, code, name, target=target)
            if obs:
                observe_r4_all.append(obs)
                if obs.get("r42_branch"):
                    picks.append(obs)
        except Exception as e:
            print("[emei] %s R4观察扫描异常: %s" % (code, e), flush=True)
        try:
            pool = emei.scan_observe_pool(ctx, code, name, target=target)
            if pool and pool["tip_date"] != target:
                observe_pool_picks.append(pool)
        except Exception as e:
            print("[emei] %s 观察池分层异常: %s" % (code, e), flush=True)

    picks.sort(key=lambda g: (0 if g.get("r42_branch") == "A9" else 1,
                              -g.get("vr", 0), g.get("code", "")))
    print("[emei] R4.1全量观察 %d 只 → R4.2实盘命中 %d 只（A9 %d / B2 %d）；观察池存续 %d 只" % (
        len(observe_r4_all), len(picks),
        sum(1 for g in picks if g.get("r42_branch") == "A9"),
        sum(1 for g in picks if g.get("r42_branch") == "B2"),
        len(observe_pool_picks)), flush=True)
    for g in picks:
        print("[emei] R4.2 %s %s [%s] 提示=%s 量比%.2f 量/前日%.2f 上影%.2f%% 压力线%.2f 收%.2f" % (
            g["code"], g["name"], g.get("r42_branch_label", ""), g["tip_date"],
            g.get("vr", 0), g.get("v_vs_prev", 0), g.get("upper", 0),
            g.get("pressure", 0), g.get("close", 0)), flush=True)

    write_observe_group(target, observe_r4_all, observe_pool_picks, len(universe))
    if not args.no_record:
        ctx.record(picks, date=target, extra={"model_version": emei.PROD_VERSION,
                                             "mode": "production"})

    title, content = build_push(target, picks, len(universe), (hs20, hs_date), cfg,
                                observe_r4_picks=observe_r4_all,
                                observe_pool_picks=observe_pool_picks)
    if not args.no_push:
        ok, detail = send_wechat(title, content)
        print("[emei] 推送结果: %s (%s)" % (ok, detail), flush=True)
    else:
        print("[emei] --no-push，跳过推送。标题=%s" % title, flush=True)
    print("[emei] 完成", flush=True)


if __name__ == "__main__":
    main()
