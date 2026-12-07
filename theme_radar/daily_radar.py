# -*- coding: utf-8 -*-
"""
全题材启动雷达 · 每日生产脚本
=====================================================================
用途：收盘后扫描 33 个题材，识别「像算力租赁那样、可能不是一日游」的新启动，
      按两级确认推微信：
        ① 今日刚启动  -> 「⚠️疑似启动·待明日确认」（一级预警）
        ② 昨日启动 + 今日确认持续 -> 「✅启动确认」（二级，可操作）

判别规则（来自 197 次历史脉冲回测，确认组后续3日超额 +1.02%/胜率66%，
          疑一日游组 −1.09%/胜率39%）：
  · 启动日：题材涨停占比≥5% 且 超额涨停占比（vs 全市场）≥2pct 且 上涨占比≥80%
  · 排除延续：前一日涨停占比已达当日 80%（说明不是首日）
  · 次日确认：龙头连板增高 或 (题材超额>0.5% 且 次日涨停占比≥3%)

数据源（全部仓库内，零额外网络请求）：
  common/state/market_daily/2026/*.csv.gz   qfq 日线
  industry_trend/sector_members.json        33 题材成分股
  common/state/universe.json                股票代码->名称
推送：复用 common/notify.py 的 pushplus（PushPlus），无 token 时仅打印（dry-run 友好）。

用法：
  python3 theme_radar/daily_radar.py --dry-run          # 本地验证，不推送
  python3 theme_radar/daily_radar.py                     # 生产：有信号才推送
  python3 theme_radar/daily_radar.py --asof 2026-11-27  # 以某日为「今日」回测
"""
import os
import sys
import json
import gzip
import glob
import argparse
from datetime import datetime

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOOKBACK = 40          # 回看交易日数（算连板/基准足够）
WINDOW = 2             # 检测窗口：最近 2 个交易日的新启动
STATE_FILE = os.path.join(ROOT, "theme_radar", "state", "pushed.json")

# 启动阈值
LU_PCT_MIN = 5.0       # 题材涨停占比 ≥5%
EX_LU_MIN = 2.0        # 超额涨停占比 ≥2pct（强于大盘）
UP_RATIO_MIN = 80.0    # 上涨占比 ≥80%
CONT_EX_MIN = 0.5      # 次日题材超额 ≥0.5%
CONT_LU_MIN = 3.0      # 次日涨停占比 ≥3%


def log(msg):
    print("[radar] %s" % msg)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_bars(store):
    """按股票聚合日线（分片是按天存的全市场）"""
    data = {}
    for fp in sorted(glob.glob(os.path.join(store, "*.csv.gz"))):
        with gzip.open(fp, "rt", encoding="utf-8") as f:
            next(f, None)  # 跳表头
            for line in f:
                p = line.rstrip("\n").split(",")
                if len(p) < 7:
                    continue
                try:
                    data.setdefault(p[0], []).append(
                        (p[1], float(p[5]))  # (date, close)
                    )
                except ValueError:
                    pass
    for c in data:
        data[c].sort(key=lambda x: x[0])
    return data


def build_stock_metrics(data):
    """每只股票: 涨幅 / 涨停标记 / 连板高度（按日期索引）"""
    stock = {}
    for c, seq in data.items():
        lim = 19.5 if c.startswith(("30", "68")) else 9.5
        chg, luv, streak = {}, {}, {}
        s = 0
        for i in range(1, len(seq)):
            dt = seq[i][0]
            ch = (seq[i][1] / seq[i - 1][1] - 1) * 100
            islu = ch >= lim
            chg[dt] = ch
            luv[dt] = islu
            s = s + 1 if islu else 0
            streak[dt] = s
        stock[c] = dict(chg=chg, luv=luv, streak=streak)
    return stock


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="不推送，仅打印")
    ap.add_argument("--asof", default=None, help='以某日为"今日"回测')
    args = ap.parse_args()

    year = datetime.now().year
    store = os.path.join(ROOT, "common", "state", "market_daily", str(year))
    sec = load_json(os.path.join(ROOT, "industry_trend", "sector_members.json"), {})
    uni = load_json(os.path.join(ROOT, "common", "state", "universe.json"), [])
    name_map = {x["code"]: x["name"] for x in uni} if isinstance(uni, list) else {}

    data = load_bars(store)
    if not data:
        log("无行情数据，静默退出")
        return
    dates = sorted({d for seq in data.values() for d, _ in seq})
    if args.asof:
        if args.asof not in dates:
            log("指定日期 %s 不在数据中，静默退出" % args.asof)
            return
        asof = args.asof
    else:
        asof = dates[-1]
    di = dates.index(asof)
    # 检测窗口：asof 及前一日（用于两级确认）
    window_dates = dates[max(0, di - WINDOW + 1): di + 1]
    log("今日=%s 检测窗口=%s 题材数=%d" % (asof, window_dates, len(sec)))

    stock = build_stock_metrics(data)

    # 全市场基准：每日涨停占比 & 平均涨幅（仅窗口+相邻日，够用）
    calc_dates = dates[max(0, di - LOOKBACK): di + 1]
    base_lu, base_avg = {}, {}
    for dt in calc_dates:
        chs = [(c, s["chg"][dt]) for c, s in stock.items() if dt in s["chg"]]
        if not chs:
            base_lu[dt], base_avg[dt] = 0.0, 0.0
            continue
        lu = sum(1 for c, ch in chs if stock[c]["luv"].get(dt, False))
        base_lu[dt] = lu / len(chs) * 100
        base_avg[dt] = float(np.mean([ch for _, ch in chs]))

    # 各题材每日热度（仅窗口日 + 相邻，用于确认与排除延续）
    need_dates = set(window_dates)
    for dt in window_dates:
        k = dates.index(dt)
        if k > 0:
            need_dates.add(dates[k - 1])
        if k + 1 < len(dates):
            need_dates.add(dates[k + 1])  # 今日无次日，确认用不到，但无妨

    def heat_on(name, dt):
        codes = sec[name].get("codes", [])
        chs = [(c, stock[c]["chg"][dt]) for c in codes
               if c in stock and dt in stock[c]["chg"]]
        if not chs:
            return None
        lu = sum(1 for c, ch in chs if stock[c]["luv"].get(dt, False))
        lu_pct = lu / len(chs) * 100
        up = float((np.array([ch for _, ch in chs]) > 0).mean() * 100)
        avg = float(np.mean([ch for _, ch in chs]))
        leaders = [(c, stock[c]["streak"].get(dt, 0), ch) for c, ch in chs
                   if stock[c]["luv"].get(dt, False)]
        leader, ms = None, 0
        if leaders:
            leaders.sort(key=lambda x: (-x[1], -x[2]))
            leader, ms = leaders[0][0], leaders[0][1]
        return dict(dt=dt, lu=lu, lu_pct=lu_pct, up=up, avg=avg,
                    ex=avg - base_avg.get(dt, 0), ms=ms, leader=leader,
                    n=len(chs))

    def is_start(name, dt):
        """启动日判定；返回热度 dict 或 None"""
        if dt not in need_dates:
            return None
        h = heat_on(name, dt)
        if not h:
            return None
        ex_lu = h["lu_pct"] - base_lu.get(dt, 0)
        if h["lu_pct"] < LU_PCT_MIN or ex_lu < EX_LU_MIN or h["up"] < UP_RATIO_MIN:
            return None
        # 排除延续：前一日涨停占比已达当日 80%
        k = dates.index(dt)
        if k > 0:
            prev_k = heat_on(name, dates[k - 1])
            if prev_k and prev_k["lu_pct"] >= h["lu_pct"] * 0.8:
                return None
        h["ex_lu"] = ex_lu
        return h

    def confirmed(name, start_dt, ms):
        """次日确认：龙头连板增高 或 (题材超额>0.5 且涨停占比≥3)"""
        k = dates.index(start_dt)
        if k + 1 >= len(dates):
            return False, None
        nx = dates[k + 1]
        h = heat_on(name, nx)
        if not h:
            return False, None
        ok = (h["ms"] > ms) or (h["ex"] > CONT_EX_MIN and h["lu_pct"] >= CONT_LU_MIN)
        return ok, h

    # 读取去重 state
    state = load_json(STATE_FILE, {"pushed": []})
    pushed = set(state.get("pushed", []))

    primary = []   # 一级：今日刚启动
    secondary = [] # 二级：昨日启动 + 今日确认
    for name in sec:
        # 今日启动
        h0 = is_start(name, asof)
        if h0:
            primary.append((name, h0))
        # 昨日启动 -> 今日确认（只回看前一日，两级链条严格相邻）
        k = dates.index(asof)
        if k > 0:
            sd = dates[k - 1]
            hp = is_start(name, sd)
            if hp:
                ok, hn = confirmed(name, sd, hp["ms"])
                key = "%s|%s" % (name, sd)
                if ok and key not in pushed:
                    secondary.append((name, hp, hn, key))

    # 构造推送文本
    lines = []
    if secondary:
        lines.append("【题材启动·确认】")
        for name, hp, hn, key in sorted(secondary, key=lambda x: -x[1]["ex_lu"]):
            ld = hp["leader"]
            lname = name_map.get(ld, ld or "-")
            lines.append("· %s（%s启动）" % (name, hp["dt"][5:]))
            lines.append("  涨停占比%.1f%%（超大盘%+.1fpct）上涨%.0f%%" %
                         (hp["lu_pct"], hp["ex_lu"], hp["up"]))
            lines.append("  龙头：%s %d连板 → 今日%d连板确认" %
                         (lname, hp["ms"], hn["ms"] if hn else hp["ms"]))
            lines.append("  操作：主升初期可跟龙头，破板即退潮")
    if primary:
        if lines:
            lines.append("")
        lines.append("【疑似启动·待明日确认】")
        for name, h0 in sorted(primary, key=lambda x: -x[1]["ex_lu"]):
            ld = h0["leader"]
            lname = name_map.get(ld, ld or "-")
            lines.append("· %s（今日启动）涨停占比%.1f%%（超大盘%+.1fpct）" %
                         (name, h0["lu_pct"], h0["ex_lu"]))
            lines.append("  龙头：%s %d连板；明日确认持续再介入" % (lname, h0["ms"]))

    log("一级预警 %d 个, 二级确认 %d 个" % (len(primary), len(secondary)))

    # 无信号静默
    if not lines:
        log("无新题材启动信号，静默退出")
        return

    text = "\n".join(lines)
    title = "题材启动雷达 · %s" % asof[5:]

    log("\n" + "=" * 60)
    log(title)
    log(text)
    log("=" * 60)

    if args.dry_run:
        log("[dry-run] 不推送、不写去重状态")
        return

    from common.notify import pushplus
    ok, msg = pushplus(title, text)
    log("推送结果: %s %s" % ("成功" if ok else "失败", msg))

    # 去重回写：仅推送成功后写入，失败则下次重试（宁可重复不漏推）
    if ok:
        for _, _, _, key in secondary:
            pushed.add(key)
        state["pushed"] = sorted(pushed)[-500:]  # 保留最近500条
        state["last_run"] = asof
        save_json(STATE_FILE, state)
        log("去重状态已写入 %d 条" % len(state["pushed"]))
    else:
        log("推送失败，未写去重状态，下次运行将重试")


if __name__ == "__main__":
    main()
