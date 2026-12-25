#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""样本失败强制回溯 + 自动修正（2026-12-25 用户定）
========================================================================
背景：12-19 模型口径变更后，四模型每日推送样本大幅收敛（每天 0~3 只），
推送过的样本非常珍贵。用户要求：
  1) 冻结 12-19 之后的样本清单，单独跟踪，不再被后续口径变化冲掉；
  2) 只要出现「3 个交易日内累计 ≤ -10%」或「任意单日 ≤ -8%」，
     即判定为失败样本，**强制执行回溯**，找出原因并修正，避免重复发生；
  3) 建立一套能自动跑下去的四模型优化机制。

本模块做四件事（只读行情库，不联网）：
  A. 采集：怡达/莲花台账、破位持仓、奥雅预测台账里 signal_date >= COHORT_START 的样本；
  B. 结算：按各模型买入口径（次日开盘 / 破位建仓价）算逐日收益、3日累计、最大单日跌幅；
  C. 判定：命中失败阈值 → 落 failures.jsonl，生成 review_<date>.md（归因 + 反事实修正建议）；
  D. 修正：对"入场前"类保护（大盘弱势、开盘大跳空）做反事实统计，
     满足证据阈值（避免 ≥3 次失败且误伤 ≤1 只幸存）才自动写入 gate.json，
     由汇总推送强制提示"今日只观察不新开仓"；不足则只出候选，不擅自改模型。

用法：
  python3 common/sample_guard.py            # 按行情库最新交易日跑一遍
  python3 common/sample_guard.py --dry-run  # 只打印，不落盘
  SAMPLE_COHORT_START=2026-12-19 python3 common/sample_guard.py
"""
import argparse
import glob
import json
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import market_store as ms  # noqa: E402

BASE = os.path.dirname(HERE)
STATE = os.path.join(HERE, "state")
OUT = os.path.join(STATE, "sample_guard")
REVIEW_DIR = os.path.join(OUT, "review")
RECO = os.path.join(STATE, "recommendations")
POWEI_HOLD = os.path.join(BASE, "powei", "state", "holdings.json")
OYA_PRED = os.path.join(BASE, "stock-v3", "predictions.json")
INDEX_JSON = os.path.join(STATE, "index_daily.json")

BJT = timezone(timedelta(hours=8))
COHORT_START = (os.environ.get("SAMPLE_COHORT_START") or "2026-12-19")[:10]
FAIL_CUM3 = -10.0      # 3 个交易日内累计亏损阈值
FAIL_DAY = -8.0        # 任意单日跌幅阈值
MAX_DAYS = 10          # 跟踪上限（交易日）
GATE_KEEP_DAYS = 5     # 自动保护有效期（交易日）

MODEL_CN = {"yida": "怡达", "lotus": "莲花", "powei": "破位", "zhushanglang": "奥雅"}


def log(msg):
    print("[%s] [样本回溯] %s" % (datetime.now(BJT).strftime("%H:%M:%S"), msg), flush=True)


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _norm(code):
    d = "".join(ch for ch in str(code or "") if ch.isdigit())
    return d[-6:] if len(d) >= 6 else d


def _today():
    return datetime.now(BJT).strftime("%Y-%m-%d")


def _pct(a, b):
    return round((a / b - 1) * 100, 2) if b else None


def _theme_info(p):
    """从台账里尽量提取题材字段（yida 在 pick 顶层，lotus 是 theme 字典）。"""
    t = p.get("theme") or {}
    if isinstance(t, dict) and t:
        return {"best": t.get("best_theme"), "leader": bool(t.get("is_leader")),
                "pct1": t.get("theme_pct1"), "strong": bool(t.get("strong"))}
    th = p.get("themes") or []
    return {"best": (th[0] if th else None), "leader": bool(p.get("is_leader")),
            "pct1": p.get("theme_pct1"), "strong": bool(p.get("strong"))}


# ------------------------------------------------------------------ A. 采集
def collect(start):
    samples = []
    for model in ("yida", "lotus"):
        for path in sorted(glob.glob(os.path.join(RECO, model, "*.json"))):
            day = os.path.basename(path)[:10]
            if day < start:
                continue
            data = _load(path) or {}
            for p in data.get("picks") or []:
                code = _norm(p.get("code") or (p.get("raw") or {}).get("code"))
                if not code:
                    continue
                raw = p.get("raw") or {}
                samples.append({
                    "model": model, "signal_date": day, "code": code,
                    "name": p.get("name") or raw.get("name") or "",
                    "ref_close": p.get("close"), "score": p.get("score"),
                    "tier": raw.get("tier"), "theme": _theme_info(p),
                    "entry_mode": "next_open",
                })

    hold = _load(POWEI_HOLD) or {}
    for p in hold.get("positions") or []:
        day = str(p.get("start_date") or "")[:10]
        if day < start:
            continue
        samples.append({
            "model": "powei", "signal_date": day, "code": _norm(p.get("code")),
            "name": p.get("name") or "", "ref_close": p.get("entry"),
            "score": None, "tier": None, "theme": {}, "entry_mode": "fixed",
            "entry_fixed": p.get("entry"), "start_date": day,
        })

    for p in _load(OYA_PRED) or []:
        since = p.get("since") or {}
        day = str(since.get("first") or p.get("date") or "")[:10]
        if day < start:
            continue
        samples.append({
            "model": "zhushanglang", "signal_date": day, "code": _norm(p.get("code")),
            "name": p.get("name") or "", "ref_close": p.get("close"),
            "score": p.get("score"), "tier": p.get("kind"), "theme": {},
            "entry_mode": "next_open",
        })

    seen, out = set(), []
    for s in samples:
        key = (s["model"], s["signal_date"], s["code"])
        if not s["code"] or key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


# ------------------------------------------------------------------ B. 结算
class Guard(object):
    def __init__(self):
        self.store = ms.MarketStore()
        self._bars = {}
        self._idx = None

    def bars(self, code):
        if code not in self._bars:
            try:
                self._bars[code] = self.store.load_bars(code, required=True)
            except Exception:
                self._bars[code] = []
        return self._bars[code]

    def index_pct(self):
        if self._idx is not None:
            return self._idx
        d = (_load(INDEX_JSON) or {}).get("data") or {}
        out = {}
        for key, rows in d.items():
            prev, mp = None, {}
            for r in rows:
                c = r.get("close")
                if prev:
                    mp[str(r.get("day"))[:10]] = round((c / prev - 1) * 100, 2)
                prev = c
            out[key] = mp
        self._idx = out
        return out

    def evaluate(self, s, idxmap=None):
        bars = self.bars(s["code"])
        if not bars:
            return dict(s, status="no_data")
        pos = {b["date"]: i for i, b in enumerate(bars)}
        if s["entry_mode"] == "fixed":
            ei = pos.get(s.get("start_date") or s["signal_date"])
            if ei is None:
                return dict(s, status="pending")
            entry = float(s.get("entry_fixed") or bars[ei]["close"])
        else:
            si = pos.get(s["signal_date"])
            if si is None or si + 1 >= len(bars):
                return dict(s, status="pending")
            ei = si + 1
            entry = float(bars[ei]["open"])

        path = []
        for k in range(ei, min(len(bars), ei + MAX_DAYS)):
            b = bars[k]
            prev_c = bars[k - 1]["close"]
            path.append({
                "date": b["date"], "close": round(b["close"], 2),
                "ret": _pct(b["close"], entry),
                "day": _pct(b["close"], prev_c) if k > ei else _pct(b["close"], entry),
                "n": k - ei + 1,
            })
        if not path:
            return dict(s, status="pending")

        cum3 = min([p["ret"] for p in path if p["n"] <= 3] or [0.0])
        max_day = min(p["day"] for p in path)
        max_ret = max(p["ret"] for p in path)
        reasons = []
        if cum3 <= FAIL_CUM3:
            reasons.append("3日内累计 %.2f%%" % cum3)
        if max_day <= FAIL_DAY:
            reasons.append("单日 %.2f%%" % max_day)
        res = dict(s)
        res.update({
            "status": "failed" if reasons else "ok",
            "entry_day": path[0]["date"], "entry": round(entry, 2),
            "last_day": path[-1]["date"], "last_close": path[-1]["close"],
            "cum": path[-1]["ret"], "cum3": cum3, "max_day": max_day,
            "max_ret": max_ret, "reasons": reasons, "path": path,
        })
        return self._attrib(res, bars, ei, pos)

    def _attrib(self, res, bars, ei, pos):
        ip = self.index_pct()
        ed = res["entry_day"]
        res["attrib"] = {
            "cyb": (ip.get("cyb") or {}).get(ed),
            "kc": (ip.get("kc") or {}).get(ed),
            "sh": (ip.get("sh") or {}).get(ed),
            "entry_gap": _pct(res["entry"], bars[ei - 1]["close"]),
        }
        if res["entry_mode"] == "next_open":
            si = pos.get(res["signal_date"])
            if si is not None and si > 0:
                sig = bars[si]
                v20 = [b["volume"] for b in bars[max(0, si - 20):si]]
                res["attrib"].update({
                    "sig_pct": _pct(sig["close"], bars[si - 1]["close"]),
                    "sig_vr": round(sig["volume"] / (sum(v20) / len(v20)), 2) if v20 and sum(v20) else None,
                    "dist_hi20": _pct(sig["close"], max(b["high"] for b in bars[max(0, si - 19):si + 1])),
                })
        return res


# ------------------------------------------------------------------ C. 判定 / 归因
def load_failure_keys():
    keys = set()
    path = os.path.join(OUT, "failures.jsonl")
    if not os.path.exists(path):
        return keys
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
                keys.add((r.get("model"), r.get("signal_date"), r.get("code")))
            except Exception:
                continue
    return keys


def append_failures(rows):
    if not rows:
        return
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "failures.jsonl")
    with open(path, "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


GUARDS = [
    ("tape_cyb", "入场日创业板 ≤ -1.5%（弱势不新开仓/顺延）",
     lambda s: (s.get("attrib", {}).get("cyb") is not None) and (s["attrib"]["cyb"] <= -1.5)),
    ("tape_kc", "入场日科创50 ≤ -2.0%（弱势不新开仓/顺延）",
     lambda s: (s.get("attrib", {}).get("kc") is not None) and (s["attrib"]["kc"] <= -2.0)),
    ("gap_down", "入场日跳空 ≤ -3%（低开不接）",
     lambda s: (s.get("attrib", {}).get("entry_gap") is not None) and (s["attrib"]["entry_gap"] <= -3.0)),
    ("chase_limit", "信号日涨幅 ≥ 9.5%（追涨停）",
     lambda s: (s.get("attrib", {}).get("sig_pct") or 0) >= 9.5),
    ("near_high", "信号日收盘距20日最高 ≥ -2%（高位追入）",
     lambda s: (s.get("attrib", {}).get("dist_hi20") or -99) >= -2.0),
    ("theme_weak", "题材非龙头且题材当日下跌",
     lambda s: bool(s.get("theme")) and not s["theme"].get("leader")
     and (s["theme"].get("pct1") is not None and s["theme"]["pct1"] < 0)),
]


def _winner(s):
    """被保护挡掉但"本可盈利"的才算误伤：最终为正，或区间最高浮盈 ≥ +3%。"""
    return (s.get("cum") or 0) > 0 or (s.get("max_ret") or 0) >= 3.0


def _add_trading_days(today, n):
    rows = ((_load(INDEX_JSON) or {}).get("data") or {}).get("sh") or []
    days = [str(r.get("day"))[:10] for r in rows]
    future = [d for d in days if d > today]
    if len(future) >= n:
        return future[n - 1]
    return (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=n * 7 // 5 + 2)).strftime("%Y-%m-%d")


def proposals(evaluated):
    done = [s for s in evaluated if s.get("status") in ("failed", "ok")]
    fails = [s for s in done if s["status"] == "failed"]
    ok = [s for s in done if s["status"] == "ok"]
    rows = []
    for gid, desc, fn in GUARDS:
        av = [s for s in fails if fn(s)]
        lost = [s for s in ok if fn(s) and _winner(s)]
        rows.append({
            "id": gid, "desc": desc,
            "avoided": [{"model": s["model"], "code": s["code"], "name": s["name"],
                         "cum": s.get("cum")} for s in av],
            "lost": [{"model": s["model"], "code": s["code"], "name": s["name"],
                      "cum": s.get("cum")} for s in lost],
            "verdict": "auto" if (len(av) >= 3 and len(lost) <= 1) else "proposal",
        })
    rows.sort(key=lambda r: (r["verdict"] != "auto", -len(r["avoided"]), len(r["lost"])))
    return rows


def write_gate(rows, today, failures):
    """只有证据足够（同一入场前保护避免 ≥3 次失败、误伤 ≤1 只）才自动生效。"""
    auto = [r for r in rows if r["verdict"] == "auto" and r["id"] in ("tape_cyb", "tape_kc", "gap_down")]
    gate_path = os.path.join(OUT, "gate.json")
    if not auto:
        old = _load(gate_path) or {}
        if old.get("active") and str(old.get("until") or "") >= today:
            return old
        gate = {"active": False, "until": None, "guards": [],
                "reason": "证据不足（需同一入场前保护避免≥3次失败且误伤≤1只），仅出候选"}
        _dump(gate_path, gate)
        return gate
    g = auto[0]
    gate = {"active": True, "guards": [{"id": g["id"], "desc": g["desc"]}],
            "activated_at": today,
            "until": _add_trading_days(today, GATE_KEEP_DAYS),
            "reason": "回溯证据：该保护可避免 %d 次失败、误伤 %d 只幸存" % (len(g["avoided"]), len(g["lost"])),
            "evidence": {"avoided": len(g["avoided"]), "lost": len(g["lost"]),
                         "failures_total": len(failures)}}
    _dump(gate_path, gate)
    return gate


def _dump(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)


# ------------------------------------------------------------------ 报告
def render_report(today, evaluated, new_fails, rows, gate):
    done = [s for s in evaluated if s.get("status") in ("failed", "ok")]
    fails = [s for s in done if s["status"] == "failed"]
    ok = [s for s in done if s["status"] == "ok"]
    pend = [s for s in evaluated if s.get("status") == "pending"]
    L = ["# 样本失败强制回溯 %s" % today, "",
         "- 冻结起点：**%s**（模型口径变更后），样本 %d 只（已结算 %d / 待入场 %d）"
         % (COHORT_START, len(evaluated), len(done), len(pend)),
         "- 判定：3 个交易日内累计 ≤ %.0f%% 或 任意单日 ≤ %.0f%% 即失败"
         % (FAIL_CUM3, FAIL_DAY),
         "- 失败 **%d** 只（本次新增 %d），幸存 %d 只" % (len(fails), len(new_fails), len(ok)), ""]
    if fails:
        L += ["## 一、失败清单", "",
              "| 模型 | 代码 | 名称 | 信号日 | 入场日 | 入场价 | 最新 | 累计 | 3日最低 | 最大单日 | 触发 |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
        for s in sorted(fails, key=lambda x: (x["signal_date"], x["model"])):
            L.append("| %s | %s | %s | %s | %s | %.2f | %.2f | %+.2f%% | %+.2f%% | %+.2f%% | %s |" % (
                MODEL_CN.get(s["model"], s["model"]), s["code"], s["name"], s["signal_date"],
                s["entry_day"], s["entry"], s["last_close"], s["cum"], s["cum3"], s["max_day"],
                "；".join(s["reasons"])))
    L += ["", "## 二、失败归因", ""]
    by_model = {}
    for s in fails:
        by_model.setdefault(s["model"], []).append(s)
    for m, arr in sorted(by_model.items()):
        L.append("- **%s**：%d 只，累计均值 %+.2f%%；入场日创业板 %s"
                 % (MODEL_CN.get(m, m), len(arr),
                    sum(x["cum"] for x in arr) / len(arr),
                    "、".join("%+.1f%%" % x["attrib"]["cyb"] for x in arr if x["attrib"].get("cyb") is not None)))
    weak = [s for s in fails if (s["attrib"].get("cyb") or 0) <= -1.5]
    L.append("- 入场日创业板 ≤ -1.5%% 的失败：**%d/%d**" % (len(weak), len(fails)))
    gapdn = [s for s in fails if (s["attrib"].get("entry_gap") or 0) <= -3]
    L.append("- 入场日跳空 ≤ -3%% 的失败：**%d/%d**" % (len(gapdn), len(fails)))
    chase = [s for s in fails if (s["attrib"].get("sig_pct") or 0) >= 9.5]
    L.append("- 信号日涨幅 ≥ 9.5%%（追涨停）的失败：**%d/%d**" % (len(chase), len(fails)))
    L += ["", "## 三、候选修正（反事实统计）", "",
          "| 保护 | 可避免失败 | 误伤（本可盈利） | 结论 |", "|---|---|---|---|"]
    for r in rows:
        if not r["avoided"]:
            continue
        L.append("| %s | %d（%s） | %d（%s） | %s |" % (
            r["desc"], len(r["avoided"]),
            "、".join("%s %+.1f%%" % (x["name"] or x["code"], x["cum"] or 0) for x in r["avoided"][:4]),
            len(r["lost"]),
            "、".join("%s %+.1f%%" % (x["name"] or x["code"], x["cum"] or 0) for x in r["lost"][:4]) or "-",
            "✅ 自动生效" if r["verdict"] == "auto" else "候选（证据不足）"))
    L += ["", "## 四、当前保护", "",
          ("- 已生效：%s（至 %s）——%s" % ("；".join(g["desc"] for g in gate["guards"]),
                                        gate.get("until"), gate.get("reason"))
           if gate.get("active") else "- 未生效：%s" % gate.get("reason")),
          "", "> 自动修正只碰「入场前」类保护（大盘弱势/开盘大跳空），不改各模型选股打分；",
          "> 选股参数级修正以候选形式给出，需人工确认后改代码，避免小样本过拟合。"]
    os.makedirs(REVIEW_DIR, exist_ok=True)
    path = os.path.join(REVIEW_DIR, "review_%s.md" % today)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return path


# ------------------------------------------------------------------ 主流程
def run(dry=False, date=None):
    g = Guard()
    evaluated = [g.evaluate(s) for s in collect(COHORT_START)]
    latest = None
    sh_rows = ((_load(INDEX_JSON) or {}).get("data") or {}).get("sh") or []
    if sh_rows:
        latest = str(sh_rows[-1].get("day"))[:10]
    today = date or latest or _today()

    done = [s for s in evaluated if s.get("status") in ("failed", "ok")]
    fails = [s for s in done if s["status"] == "failed"]
    seen = load_failure_keys()
    new_fails = [s for s in fails if (s["model"], s["signal_date"], s["code"]) not in seen]

    rows = proposals(evaluated)
    gate = write_gate(rows, today, fails) if not dry else {
        "active": False, "until": None, "guards": [], "reason": "dry-run 不落盘"}

    summary = {
        "date": today,
        "cohort_start": COHORT_START,
        "n": len(evaluated), "done": len(done), "fail_n": len(fails),
        "new_fail_n": len(new_fails),
        "fails": [{"model": s["model"], "code": s["code"], "name": s["name"],
                   "cum": s["cum"], "reasons": s["reasons"]} for s in fails],
        "gate": gate,
    }
    if dry:
        log("dry-run：样本 %d，结算 %d，失败 %d（新增 %d）" % (len(evaluated), len(done), len(fails), len(new_fails)))
        for s in fails:
            log("  失败 %s %s %s 累计%+.2f%% %s" % (MODEL_CN.get(s["model"]), s["code"], s["name"], s["cum"], "；".join(s["reasons"])))
        return summary

    os.makedirs(OUT, exist_ok=True)
    append_failures([{k: s.get(k) for k in ("model", "signal_date", "code", "name", "entry_day",
                                            "entry", "last_day", "last_close", "cum", "cum3",
                                            "max_day", "reasons", "attrib")} for s in new_fails])
    path = render_report(today, evaluated, new_fails, rows, gate)
    _dump(os.path.join(OUT, "summary.json"), summary)
    _dump(os.path.join(OUT, "proposals.json"), {"date": today, "rows": rows})
    log("样本 %d（结算 %d），失败 %d（新增 %d），报告 %s"
        % (len(evaluated), len(done), len(fails), len(new_fails), path))
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", default=None)
    ap.add_argument("--start", default=None, help="临时覆盖冻结起点")
    args = ap.parse_args()
    if args.start:
        global COHORT_START
        COHORT_START = args.start[:10]
    run(dry=args.dry_run, date=args.date)


if __name__ == "__main__":
    main()
