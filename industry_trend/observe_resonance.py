# -*- coding: utf-8 -*-
"""观察池 × 行业趋势 共振推荐（2027-01-02 用户定）。

需求原话：
  「对于近十日峨眉模型观察池以及山石模型观察池，如果当日满足行业趋势的对应题材
    以及龙头或领涨标识的，以行业趋势推荐给我，同时跟踪五日，破位或者五日结束推送。」

逻辑：
  候选池 = 近 POOL_DAYS 个交易日的 observe_group/{emei,shanshi}_<date>.json 并集
  入选   = 该股所属题材 ∈ 当日行业趋势题材榜（trend_fit.board）
          且 自身是题材龙头（daily.leaders 前5）或 四档标识为 🔥龙头/↗领涨
  跟踪   = 5 个交易日；跌破 MA5 或 买入价 -8% 视为破位；破位或满 5 日推送退出

台账 industry_trend/state/observe_picks.json：{date: [{code,name,theme,role,base_close}]}
"""
import csv
import gzip
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
COMMON = os.path.join(REPO, "common")
for _p in (COMMON, REPO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

OBS_DIR = os.path.join(COMMON, "state", "observe_group")
MARKET_DIR = os.path.join(COMMON, "state", "market_daily")
LEDGER = os.path.join(HERE, "state", "observe_picks.json")

MODELS = (("emei", "峨眉"), ("shanshi", "山石"))
POOL_KEYS = ("r41", "pool", "today", "prev5")
POOL_DAYS = 10
TRACK_DAYS = 5
STOP_PCT = -8.0

_CACHE = {}


# ---------------------------------------------------------------- 基础读写
def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def trade_dates():
    """market_daily 下全部交易日（升序）。"""
    if "dates" in _CACHE:
        return _CACHE["dates"]
    out = []
    try:
        for year in sorted(os.listdir(MARKET_DIR)):
            d = os.path.join(MARKET_DIR, year)
            if not os.path.isdir(d):
                continue
            for f in os.listdir(d):
                if f.endswith(".csv.gz"):
                    out.append(f[:-7])
    except OSError:
        pass
    _CACHE["dates"] = sorted(set(out))
    return _CACHE["dates"]


def day_close(date):
    """{code: close}；文件不存在返回 None（区别于空 dict）。"""
    key = ("close", date)
    if key in _CACHE:
        return _CACHE[key]
    path = os.path.join(MARKET_DIR, date[:4], "%s.csv.gz" % date)
    rows = None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            rows = {}
            for r in csv.DictReader(fh):
                code = str(r.get("code") or "").zfill(6)
                try:
                    rows[code] = float(r.get("close") or 0)
                except (TypeError, ValueError):
                    continue
    except Exception:
        rows = None
    _CACHE[key] = rows
    return rows


# ---------------------------------------------------------------- 观察池
def load_pool(days=POOL_DAYS):
    """近 days 个观察池文件取并集 {code: {name, model, label, first, last}}。"""
    try:
        files = sorted(f for f in os.listdir(OBS_DIR) if f.endswith(".json"))
    except OSError:
        return {}
    pool = {}
    for model, label in MODELS:
        mine = [f for f in files if f.startswith(model + "_")][-days:]
        for fn in mine:
            d = _read_json(os.path.join(OBS_DIR, fn)) or {}
            fdate = str(d.get("date") or fn[len(model) + 1:-5])
            rows = []
            for k in POOL_KEYS:
                v = d.get(k)
                if isinstance(v, dict):      # 峨眉 pool 是分层 dict：{S:[], L1:[], L2:[], L0:[]}
                    for sub in v.values():
                        if isinstance(sub, list):
                            rows += [x for x in sub if isinstance(x, dict)]
                elif isinstance(v, list):
                    rows += [x for x in v if isinstance(x, dict)]
            for r in rows:
                if not isinstance(r, dict):   # 个别池子是纯代码字符串列表
                    continue
                code = str(r.get("code") or "").zfill(6)
                if not code or code == "000000":
                    continue
                tip = str(r.get("tip_date") or fdate)
                cur = pool.get(code)
                if cur is None:
                    pool[code] = {"code": code, "name": r.get("name") or "",
                                  "model": model, "label": label,
                                  "first": tip, "last": tip}
                else:
                    if tip > cur["last"]:
                        cur["last"] = tip
                        cur["model"], cur["label"] = model, label
                    if tip < cur["first"]:
                        cur["first"] = tip
    return pool


# ---------------------------------------------------------------- 共振筛选
def scan(asof=None):
    """返回 (推荐列表, 行情日, 说明)。"""
    import theme_store as ts
    import strength_tag as st
    import trend_fit as tf

    daily = ts.load_daily() or {}
    mdate = str(daily.get("date") or asof or "")
    board = tf.board(asof or mdate)
    if not board:
        return [], mdate, "行业趋势当日无题材榜（last_push.txt 日期不匹配或格式变化）"
    themes = daily.get("themes") or {}
    members = (ts.load_membership() or {}).get("stock_themes") or {}
    pool = load_pool()

    picks, no_member, no_board, no_lead = [], 0, 0, 0
    for code, info in pool.items():
        names = members.get(code) or []
        if not names:
            no_member += 1
            continue
        # 按「题材榜排名」优先匹配（不是 membership 顺序），榜上越靠前越强
        hit = next((t for t in board if t in names), None)
        if not hit:
            no_board += 1
            continue
        leaders = [str(x.get("code")).zfill(6)
                   for x in (themes.get(hit, {}).get("leaders") or [])]
        if code in leaders:
            role, tag = "龙头", "🔥龙头"
        else:
            tag = st.four_tier(code, mdate) or ""
            if tag in ("🔥龙头", "↗领涨"):
                role = "龙头" if tag == "🔥龙头" else "领涨"
            else:
                no_lead += 1
                continue
        close = (day_close(mdate) or {}).get(code)
        picks.append({
            "code": code, "name": info["name"], "label": info["label"],
            "model": info["model"], "first": info["first"], "last": info["last"],
            "theme": hit, "role": role, "tag": tag,
            "desc": (board.get(hit) or {}).get("desc", ""),
            "form": (board.get(hit) or {}).get("form", ""),
            "base_date": mdate, "base_close": close,
        })
    picks.sort(key=lambda x: (x["role"] != "龙头", x["code"]))
    note = "观察池 %d 只 → 有题材 %d → 题材在榜 %d → 龙头/领涨 %d（无成分 %d、不在榜 %d、非龙头 %d）" % (
        len(pool), len(pool) - no_member, len(pool) - no_member - no_board,
        len(picks), no_member, no_board, no_lead)
    return picks, mdate, note


# ---------------------------------------------------------------- 5 日跟踪
def _exit_reason(code, base_date, base_close):
    """返回 (是否退出, 原因, 最新日, 收益%)。"""
    dates = [d for d in trade_dates() if d > base_date]
    if not dates:
        return False, "", base_date, 0.0
    window = dates[:TRACK_DAYS]
    hist = [d for d in trade_dates() if d <= base_date][-(TRACK_DAYS):]
    ma_src = []
    for d in hist:
        c = (day_close(d) or {}).get(code)
        if c:
            ma_src.append(c)
    last_date, last_close, ret = base_date, base_close, 0.0
    for i, d in enumerate(window):
        c = (day_close(d) or {}).get(code)
        if not c:
            continue
        last_date, last_close = d, c
        if base_close:
            ret = (c / base_close - 1.0) * 100
        # 破位：跌破 MA5（含基准日+窗口内已收盘价） 或 跌破 -8%
        ma_src.append(c)
        ma5 = sum(ma_src[-5:]) / float(len(ma_src[-5:])) if ma_src else c
        if ret <= STOP_PCT:
            return True, "破位(%.1f%%)" % ret, d, ret
        if c < ma5:
            return True, "跌破MA5", d, ret
    if len(window) >= TRACK_DAYS:
        return True, "到期(%d日)" % TRACK_DAYS, last_date, ret
    return False, "", last_date, ret


def build_track(asof=None):
    """跟踪台账，返回 (文本行, 更新后的台账)。"""
    led = _read_json(LEDGER) or {}
    lines, changed = [], False
    for date in sorted(led):
        for row in led[date]:
            if row.get("status") == "closed":
                continue
            done, why, last_date, ret = _exit_reason(
                row.get("code"), row.get("base_date") or date,
                row.get("base_close") or 0.0)
            if not done:
                continue
            row["status"] = "closed"
            row["exit_date"], row["exit_reason"] = last_date, why
            row["ret_pct"] = round(ret, 2)
            changed = True
            lines.append("· %s %s(%s) %s→%s %s %.1f%%" % (
                row.get("base_date", "")[5:], row.get("name") or "",
                row.get("code"), row.get("theme", ""), last_date[5:],
                why, ret))
    if lines:
        lines = ["**行业趋势·观察池退出（跟踪5日）**"] + ["  " + x for x in lines]
    return lines, led, changed


def build_text(asof=None, repo_root=None):
    """推送正文段：今日新增 + 到期/破位退出。"""
    out = []
    picks, mdate, note = scan(asof)
    led = _read_json(LEDGER) or {}

    # 今日新增（同 code 当日不重复登记）
    exist = {str(r.get("code")) for r in (led.get(mdate) or [])}
    fresh = [p for p in picks if p["code"] not in exist]
    if fresh:
        led.setdefault(mdate, []).extend([{k: p[k] for k in (
            "code", "name", "theme", "role", "label", "first",
            "base_date", "base_close")} for p in fresh])
        _write_json(LEDGER, led)

    if picks:
        out.append("**行业趋势·观察池共振**（近10日峨眉/山石 ∩ 题材在榜 ∩ 龙头/领涨）")
        for p in picks[:8]:
            out.append("  · %s(%s) %s·%s｜%s（%s）｜入池 %s｜%s" % (
                p["name"], p["code"], p["label"], p["role"], p["theme"],
                p.get("form") or "启动", p["last"][5:], p.get("desc") or ""))
        if len(picks) > 8:
            out.append("  · 另有 %d 只" % (len(picks) - 8))
    else:
        out.append("**行业趋势·观察池共振**：今日无符合（%s）" % note)

    track, led2, changed = build_track(asof)
    if track:
        out += [""] + track
        if changed:
            _write_json(LEDGER, led2)
    return "\n".join(out) if out else ""


if __name__ == "__main__":
    date = sys.argv[1] if len(sys.argv) > 1 else None
    picks, mdate, note = scan(date)
    print("[observe] %s" % note)
    for p in picks[:12]:
        print("  %s %s | %s | %s | %s | 入池%s" % (
            p["code"], p["name"], p["label"], p["theme"], p["role"], p["first"]))
    print()
    print(build_text(date))
