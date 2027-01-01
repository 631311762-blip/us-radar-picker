#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行业趋势推荐台账 + 未来5日跟踪（2026-12-17 用户定稿）。

规则：
  - 每日推票后落盘到 state/picks_ledger.json：{date: [{code,name,theme,base_close,base_date}]}
  - 推荐日=T0 基准价（当日收盘）；跟踪 T+1..T+5（不含首日）逐日累计涨幅
  - 滚动展示最近5个交易日的推荐批次：未满显示进度，满5日显示最终结果
  - 只展示收益，不给买卖点（用户定稿）
  - 台账登记门槛：交易日15:00后（复用 common/pick_rules.recording_allowed）

接口：
    record_picks(blocks, date, repo_root) -> bool   落盘当日推荐（收盘后）
    build_tracking_text(repo_root, asof, lookback=5) -> str  生成历史跟踪推送段
"""
import os
import json
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
for _p in [_ROOT, os.path.join(_ROOT, "common")]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

LEDGER = os.path.join(_HERE, "state", "picks_ledger.json")
TRACK_DAYS = 5          # T+1..T+5（不含推荐日）
SHOW_BATCHES = 5        # 展示最近5个交易日的推荐批次


def _load():
    try:
        with open(LEDGER, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d):
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    tmp = LEDGER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, LEDGER)


def record_picks(blocks, date, repo_root=None, force=False):
    """落盘当日推荐票（只记强相关/实际推送的票）。date=推荐基准日(行情交易日)。
    force=True 时跳过收盘时间门槛（本地回溯测试用）。返回是否写入。"""
    if not force:
        try:
            import pick_rules
            ok, why = pick_rules.recording_allowed(quote_date=date)
            if not ok:
                print("[tracker] 跳过台账登记: %s" % why)
                return False
        except Exception:
            pass   # pick_rules 不可用时仍落盘（行业趋势16:05收盘后跑，合规）
    d = _load()
    entries = []
    for b in blocks or []:
        lv = str(b.get("rel_level", ""))
        if not lv.startswith("强相关"):
            continue
        entries.append({"code": b.get("code", ""), "name": b.get("name", ""),
                        "theme": b.get("theme", ""), "base_date": date,
                        "base_close": b.get("_base_close")})   # 基准收盘价,下面补
    if not entries:
        return False
    # 补基准收盘价：用行情库当日收盘
    try:
        import market_store
        cm = market_store.MarketStore()
        for e in entries:
            bars = cm.load_bars(e["code"], end=date, count=2)
            if bars:
                e["base_close"] = bars[-1]["close"] if bars[-1].get("date", "") <= date else (bars[-2]["close"] if len(bars) > 1 else bars[-1]["close"])
    except Exception:
        pass
    d[str(date)] = entries
    _save(d)
    print("[tracker] 落盘 %s 推荐 %d 只" % (date, len(entries)))
    return True


def _trade_dates_from(market, after_date, n):
    """从行情库取全局交易日序列，返回 after_date 之后的前 n 个交易日。"""
    all_dates = set()
    try:
        for seq in market.values():
            for d, _ in seq:
                all_dates.add(d)
    except Exception:
        return []
    later = sorted(d for d in all_dates if d > after_date)
    return later[:n]


def build_tracking_text(repo_root=None, asof=None, lookback=SHOW_BATCHES):
    """生成历史推荐跟踪推送段。asof=当前交易日(行情最新日)，None则取行情库最新。"""
    d = _load()
    if not d:
        return ""
    try:
        import market_store
        cm = market_store.MarketStore()
        # 全市场交易日：取几只票的K线日期并集即可
        market = {}
        for date_key in sorted(d.keys())[-lookback:]:
            for e in d[date_key]:
                c = e.get("code", "")
                if c and c not in market:
                    market[c] = cm.load_bars(c, count=40)
    except Exception:
        return ""
    # 全局交易日
    all_dates = set()
    for seq in market.values():
        for b in seq:
            all_dates.add(b.get("date", ""))
    all_dates = sorted(x for x in all_dates if x)
    if not all_dates:
        return ""
    cur = asof or all_dates[-1]

    lines = []
    shown = 0
    for date_key in sorted(d.keys(), reverse=True)[:lookback]:
        entries = d.get(date_key, [])
        if not entries:
            continue
        # 只跟踪推荐日之后的交易日（T+1..T+5）
        t_dates = [x for x in all_dates if x > date_key][:TRACK_DAYS]
        if not t_dates:
            continue   # 还没有T+1，不展示
        # 标注该批次是否满5日
        done = len(t_dates) >= TRACK_DAYS and t_dates[-1] <= cur
        if done:
            continue   # 2027-01-01 用户定稿：跟踪已满5日不再推送
        status = "进行中(%d/5日)" % len([x for x in t_dates if x <= cur])
        rows = []
        for e in entries:
            code = e.get("code", "")
            base = e.get("base_close")
            seq = {b["date"]: b["close"] for b in market.get(code, [])}
            if not base or base <= 0:
                base = seq.get(date_key)
            if not base:
                continue
            # 逐日累计涨幅（只列<=cur的）
            rets = []
            for td in t_dates:
                if td > cur:
                    break
                if td in seq:
                    rets.append((seq[td] / base - 1) * 100)
            if not rets:
                continue
            last = rets[-1]
            name = e.get("name") or code
            # 已满5日列全程串，未满列已走天数+最新
            if done and len(rets) >= TRACK_DAYS:
                chain = "/".join("%+.1f" % r for r in rets)
                rows.append("    %s(%s) %s | T+1~T+5: %s" % (
                    name, code, e.get("theme", ""), chain))
            else:
                chain = "/".join("%+.1f" % r for r in rets)
                rows.append("    %s(%s) %s | T+1~T+%d: %s" % (
                    name, code, e.get("theme", ""), len(rets), chain))
        if rows:
            if shown == 0:
                lines.append("📈【持仓跟踪·进行中】")
            lines.append("  · %s推荐 %s：" % (date_key[5:], status))
            lines.extend(rows)
            shown += 1
    return "\n".join(lines)


if __name__ == "__main__":
    print(build_tracking_text())
