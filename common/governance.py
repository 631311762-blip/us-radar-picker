#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
governance.py —— 条件⑨「治理黑天鹅：核心高管异动 / 海外司法起诉」排除集（全局强制）
========================================================================
背景（2026-12-16 利通电子漏检事故）：
  利通电子(603629) 实控人兼董事长邵树伟 12-08 被美国司法部以「涉 25 亿美元
  英伟达 AI 芯片走私」起诉、12-15 辞职，但国内立案排除集(regulatory)查不到
  海外起诉，公告关键词扫描也没有「辞职」，导致第一遍诊断误判「风控全过」。
  本模块把这类「治理黑天鹅」纳入全局物理剔除，与立信/立案/解禁并列。

两个来源（并集）：
  A. 公告自动扫描（滚动 WINDOW_DAYS 天）：标题命中的公司 —— 董事长/实控人/
     总经理等核心高管「辞职 / 离任 / 被调查 / 立案 / 留置 / 涉嫌犯罪 / 被起诉」。
     复用 lixin._ann_pages 全市场按日期批量接口，不逐股请求。
     ⚠ 只认核心高管 + 治理事件，避免独立董事/监事辞职等正常换届误伤。
  B. 手工治理黑名单 MANUAL_VETO（永久剔除，无需公告）——用于国内接口查不到的
     海外司法起诉、实控人被境外指控等。每条注明依据与日期，人工维护。

口径要点：
  · 澄清/否认/正常换届类不计入（如「独立董事辞职」按规则属于噪声，不剔除）。
  · 命中即全局物理剔除：样本池里根本不含该代码，任何下游模型都选不到。
  · 自动扫描部分滚动窗口自动失效；MANUAL_VETO 永不自动释放（需人工复核移除）。

产物：common/state/governance_exclude.json
    { "codes": [...],
      "records": {code: {"date", "title", "art_code", "source"}},
      "manual_veto": {code: {"reason", "date"}},
      "window_days": 365, "updated_at": ..., "stats": {...} }

用法：
  python3 common/governance.py              # 增量扫描（最近 10 天）+ 合并手工名单
  python3 common/governance.py --full       # 滚动一年基线
  python3 common/governance.py --days 30    # 自定义增量窗口
"""
import os
import re
import sys
import json
import datetime
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common_lib as cm
import lixin as lx

GOV_JSON = os.path.join(cm.STATE_DIR, "governance_exclude.json")
WARN_JSON = os.path.join(cm.STATE_DIR, "governance_warning.json")
WINDOW_DAYS = 365
WARN_WINDOW_DAYS = 30          # 股东司法处置前兆：近30天滚动
WARN_HIGH_LEVEL = 2            # 近30天≥2次前兆公告 → 🔴高危（不做物理剔除，仅标注）
INCREMENT_DAYS = 10
SEGMENT_DAYS = 7

# ------------------------------------------------------------------ 手工治理黑名单
# 国内公告接口查不到的海外司法起诉 / 实控人境外指控等，人工录入、永久剔除。
# 每条必须写明 reason 与 date，便于日后复核是否解除。
MANUAL_VETO = {
    "603629": {
        "name": "利通电子",
        "reason": "实控人兼董事长邵树伟 12-08 被美国司法部起诉（涉超25亿美元英伟达AI芯片走私至中国），12-15 辞任董事长/董事及子公司全部职务；回应海外被诉仅5天后辞职。海外起诉国内立案集查不到，人工录入一票否决。",
        "date": "2026-12-16",
    },
    "688130": {
        "name": "晶华微",
        "reason": "证监会立案 + 收到《行政处罚事先告知书》（2026-11-03 立案、12-12 处罚告知），治理/违法黑天鹅。注：国内立案集亦应命中，此处双重保险。",
        "date": "2026-12-14",
    },
    "300427": {
        "name": "红相股份",
        "reason": "2017-2022 连续6年年报财务造假（虚增营收约10亿）+ 2019/2020 三次欺诈发行；2024-04 罚公司2513万、罚实控人杨成2288万并终身市场禁入；2026-05-29 公司及杨成被移送厦门市检察院审查起诉（刑事追诉）。行政处罚已滚出365天立案窗口、标题为'移送起诉告知书'未被自动规则命中，人工录入永久一票否决。",
        "date": "2026-12-16",
    },
}

# ------------------------------------------------------------------ 公告标题规则
# 分两级，宁可漏一只也绝不误伤正常票（物理剔除误伤代价极高）：
#   [强事件] 被调查/立案/留置/涉嫌犯罪/被起诉/逮捕 —— 核心角色命中即剔除。
#   [弱事件] 辞职/离任 —— 仅限「董事长/实控人/总经理」本人，且不含正常交替词。
#  副总经理/财务总监/董秘/独董/监事 辞职、退休、换届一律不剔除。
RE_STRONG_EVENT = re.compile(
    r"被调查|立案|留置|涉嫌(犯罪|违法|违规|贿赂|走私|洗钱)|被起诉|被逮捕"
    r"|被采取强制措施|失联|被拘留|被监管"
    # 2026-12-16 补漏：红相股份「移送起诉告知书」未命中"被起诉"，补刑事司法阶段措辞
    r"|移送(起诉|审查起诉|检察|司法)|审查起诉|移送起诉告知|取保候审|移送检")
RE_STRONG_ROLE = re.compile(
    r"董事长|实际控制人|实控人|控股股东|总经理|总裁|法定代表人"
    r"|公司及|公司、|公司收到|公司涉嫌|公司被|本公司涉嫌|本公司被")
RE_TOP_ROLE = re.compile(r"董事长|实际控制人|实控人|总经理")
RE_WEAK_EVENT = re.compile(r"辞职|离任")
# 正常交替/澄清/非最高层 → 一律不计入
RE_GOV_NOISE = re.compile(
    r"澄清|不实|否认|不存在|未涉嫌|撤销|无关|解除留置|届满"
    r"|退休|正常换届|工作调整|个人身体|到龄"
    # 独立董事（但"补选非独立董事"是董事长辞职公告的常见尾巴，不能因此放行）
    r"|(?<!非)独立董事|监事|董事会秘书|证券事务代表|财务总监|财务负责人"
    r"|副总经理|执行副总裁|副总裁|联席|核心技术人员")
# 弱事件（辞职/离任）公告若已明确"聘任/选举继任者"，属正常交替，不计入
RE_NORMAL_SUCCESSION = re.compile(r"聘任.{0,8}(总经理|董事长)|选举.{0,8}董事长|补选.{0,8}董事")

# ------------------------------------------------------------------ 股东司法处置前兆（预警，非剔除）
# 2026-12-21 百傲化学教训：12-04/10/12/17 连续「5%以上股东股份冻结→司法拍卖→
#   司法强制卖出」+ 12-11 交易风险提示，12-21 盘后即被实施其他风险警示(ST)。
#   这类前兆本身不必然导致 ST（A股股东股份冻结较常见），物理剔除误伤极高，
#   故单独做成「近30天累计前兆」预警：≥2 次标 🔴高危，1 次标 🟡观察，
#   供第-1关人工复核，而非自动踢出样本池。
RE_WARN_PRE = re.compile(
    r"(持股5%以上股东|控股股东|实际控制人|实控人|大股东).{0,30}"
    r"(股份被冻结|股份冻结|被司法拍卖|司法拍卖|司法强制卖出|强制卖出"
    r"|被动减持|强制平仓|被司法划转|司法划转)"
    r"|股票交易风险提示|交易风险提示性公告")
# 解除类/正常减持不计入前兆
RE_WARN_NOISE = re.compile(r"解除冻结|解冻|解除质押|质押解除|自愿减持|集中竞价减持|大宗交易减持")


def is_warning_title(title):
    """股东司法处置前兆标题判定（预警用，不做物理剔除）。"""
    t = str(title or "")
    if not t or RE_WARN_NOISE.search(t):
        return False
    return bool(RE_WARN_PRE.search(t))


def _today():
    return datetime.datetime.now(cm.BJT).date()


def _cutoff(today=None):
    return ((today or _today()) - datetime.timedelta(days=WINDOW_DAYS)).isoformat()


def is_governance_title(title):
    """公告自动扫描只认【强事件】：核心高管/实控人被立案/留置/调查/涉嫌犯罪/
    被起诉/失联。这类是硬黑天鹅，无正常业务场景，命中即剔除、几乎零误伤。

    【辞职/离任】不进自动扫描——A股每天大量正常换届（退休/工作调整/补选继任），
    规则再精也会误伤。真正的"实控人出事辞职"（如利通电子）靠 MANUAL_VETO
    手工名单兜底：人工确认后录入、永久剔除，既不漏也不误伤。
    """
    t = str(title or "")
    if not t or RE_GOV_NOISE.search(t):
        return False
    # 解除留置=人已恢复自由，属利好/中性，明确放行
    if "解除留置" in t:
        return False
    # 强事件：核心角色 + 立案/留置/被调查/涉嫌犯罪/被起诉/失联 → 命中
    return bool(RE_STRONG_ROLE.search(t) and RE_STRONG_EVENT.search(t))


def _prune(records, today=None):
    cut = _cutoff(today)
    out = {}
    for c, r in records.items():
        if r.get("source") == "manual":
            continue                      # 手工项不参与滚动裁剪
        dt = r.get("date") or ""
        if dt and dt < cut:
            continue
        title = r.get("title") or ""
        if title and not is_governance_title(title):
            continue
        out[c] = r
    return out


def load_records():
    if not os.path.exists(GOV_JSON):
        return {}
    try:
        with open(GOV_JSON, "r", encoding="utf-8") as fh:
            return dict(json.load(fh).get("records") or {})
    except Exception:
        return {}


def load_governance_exclude(today=None):
    """返回当前生效的治理黑天鹅排除代码集合（自动窗口项 ∪ 手工永久项）。"""
    codes = set()
    if os.path.exists(GOV_JSON):
        try:
            with open(GOV_JSON, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            for c in _prune(d.get("records") or {}, today):
                codes.add(c)
            codes |= set(d.get("manual_veto") or {})
        except Exception:
            pass
    codes |= set(MANUAL_VETO)             # 代码内置手工名单始终生效（即使文件缺失）
    return codes


def scan_window(begin, end, verbose=True):
    hits, notices = {}, 0
    for a in lx._ann_pages(begin, end):
        notices += 1
        title = str(a.get("title", ""))
        if not is_governance_title(title):
            continue
        date = str(a.get("notice_date", ""))[:10]
        art = str(a.get("art_code", ""))
        for c in (a.get("codes") or []):
            code = str(c.get("stock_code") or "").zfill(6)
            if len(code) != 6 or not code.isdigit() or code == "000000":
                continue
            if not code.startswith(("60", "68", "00", "30", "8", "4")):
                continue
            old = hits.get(code)
            if not old or date > old.get("date", ""):
                hits[code] = {"date": date, "title": title,
                              "art_code": art, "source": "ann"}
    stats = {"notices": notices, "hits": len(hits),
             "window": "%s~%s" % (begin, end)}
    if verbose:
        print("[governance] 公告窗口 %s：扫描 %d 条 / 命中 %d 只"
              % (stats["window"], notices, len(hits)))
    return hits, stats


def scan_incremental(days=INCREMENT_DAYS, verbose=True):
    # 盘后公告 notice_date 常标次日，上界多留 1 天
    end = _today() + datetime.timedelta(days=1)
    begin = end - datetime.timedelta(days=days)
    return scan_window(begin.isoformat(), end.isoformat(), verbose)


def scan_full(verbose=True):
    end = _today()
    begin = end - datetime.timedelta(days=WINDOW_DAYS)
    segs, cur = [], begin
    while cur < end:
        nxt = min(cur + datetime.timedelta(days=SEGMENT_DAYS), end)
        segs.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt
    hits, agg = {}, {"notices": 0, "hits": 0, "segments": len(segs)}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for part, st in ex.map(
                lambda s: scan_window(s[0], s[1], verbose=False), segs):
            agg["notices"] += st.get("notices", 0)
            for code, rec in part.items():
                old = hits.get(code)
                if not old or rec.get("date", "") > old.get("date", ""):
                    hits[code] = rec
    agg["hits"] = len(hits)
    if verbose:
        print("[governance] 一年基线 %d 段完成：扫描 %d 条 / 命中 %d 只"
              % (len(segs), agg["notices"], len(hits)))
    return hits, agg


def build(mode="incremental", days=None, verbose=True):
    old = _prune(load_records())
    if mode == "full":
        hits, stats = scan_full(verbose)
    else:
        hits, stats = scan_incremental(days or INCREMENT_DAYS, verbose)
    merged = dict(old)
    for code, rec in hits.items():
        if not old.get(code) or rec.get("date", "") > old[code].get("date", ""):
            merged[code] = rec
    merged = _prune(merged)

    payload = {
        "codes": sorted(set(merged) | set(MANUAL_VETO)),
        "records": {c: merged[c] for c in sorted(merged)},
        "manual_veto": MANUAL_VETO,
        "window_days": WINDOW_DAYS,
        "updated_at": datetime.datetime.now(cm.BJT).isoformat(timespec="seconds"),
        "stats": {
            "mode": mode,
            "scanned": stats.get("notices", 0),
            "new_hits": len(hits),
            "scan_empty": stats.get("notices", 0) == 0,
            "window": stats.get("window", ""),
            "auto_excluded": len(merged),
            "manual_veto": len(MANUAL_VETO),
            "total_excluded": len(set(merged) | set(MANUAL_VETO)),
        },
    }
    tmp = GOV_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, GOV_JSON)
    if verbose:
        print("[governance] 排除集合计 %d 只（自动 %d + 手工 %d）→ %s"
              % (payload["stats"]["total_excluded"], len(merged),
                 len(MANUAL_VETO), GOV_JSON))
    return set(payload["codes"]), payload["stats"]


def _warn_scan_window(begin, end, verbose=True):
    """扫描区间内股东司法处置前兆公告，返回 {code: [{"date","title"}, ...]}。"""
    hits, notices = {}, 0
    for a in lx._ann_pages(begin, end):
        notices += 1
        title = str(a.get("title", ""))
        if not is_warning_title(title):
            continue
        date = str(a.get("notice_date", ""))[:10]
        for c in (a.get("codes") or []):
            code = str(c.get("stock_code") or "").zfill(6)
            if len(code) != 6 or not code.isdigit() or code == "000000":
                continue
            if not code.startswith(("60", "68", "00", "30", "8", "4")):
                continue
            hits.setdefault(code, []).append({"date": date, "title": title})
    if verbose:
        print("[governance] 前兆预警窗口 %s：扫描 %d 条 / 命中 %d 只" %
              ("%s~%s" % (begin, end), notices, len(hits)))
    return hits, notices


def build_warning(days=WARN_WINDOW_DAYS, verbose=True):
    """生成近 N 天股东司法处置前兆预警集（不物理剔除，仅高危标注）。"""
    # 盘后公告 notice_date 常标次日，上界多留 1 天避免漏当晚公告
    end = _today() + datetime.timedelta(days=1)
    begin = end - datetime.timedelta(days=days)
    hits, notices = _warn_scan_window(begin.isoformat(), end.isoformat(), verbose=False)
    warn = {}
    for code, recs in hits.items():
        # 同一天多条合并计 1 次，避免同日多份公告虚增次数
        uniq_days = sorted({r["date"] for r in recs})
        recs.sort(key=lambda r: r["date"], reverse=True)
        cnt = len(uniq_days)
        level = "🔴高危" if cnt >= WARN_HIGH_LEVEL else "🟡观察"
        warn[code] = {"count": cnt, "level": level,
                      "first_date": uniq_days[0], "last_date": uniq_days[-1],
                      "records": recs[:8]}
    payload = {
        "codes": sorted(warn),
        "high_risk": sorted(c for c, v in warn.items() if v["level"] == "🔴高危"),
        "watch": sorted(c for c, v in warn.items() if v["level"] == "🟡观察"),
        "records": warn,
        "window_days": days,
        "high_threshold": WARN_HIGH_LEVEL,
        "updated_at": datetime.datetime.now(cm.BJT).isoformat(timespec="seconds"),
        "stats": {"scanned": notices, "warned": len(warn),
                  "high_risk": sum(1 for v in warn.values() if v["level"] == "🔴高危"),
                  "window": "%s~%s" % (begin.isoformat(), end.isoformat()),
                  "scan_empty": notices == 0},
    }
    tmp = WARN_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, WARN_JSON)
    if verbose:
        print("[governance] 股东司法前兆预警：%d 只（🔴高危 %d / 🟡观察 %d）→ %s"
              % (len(warn), len(payload["high_risk"]), len(payload["watch"]), WARN_JSON))
    return set(payload["high_risk"]), payload["stats"]


def load_warning():
    """读取前兆预警集，返回 {code: record}；文件缺失返回 {}（fail-safe 不影响主流程）。"""
    if not os.path.exists(WARN_JSON):
        return {}
    try:
        with open(WARN_JSON, "r", encoding="utf-8") as fh:
            return dict(json.load(fh).get("records") or {})
    except Exception:
        return {}


def main():
    args = sys.argv[1:]
    mode = "full" if "--full" in args else "incremental"
    days = INCREMENT_DAYS
    if "--days" in args:
        try:
            days = int(args[args.index("--days") + 1])
        except (IndexError, ValueError):
            pass
    print("=" * 64)
    print("条件⑨ 治理黑天鹅排除集（核心高管异动/海外起诉）  mode=%s" % mode)
    print("=" * 64)
    _, stats = build(mode=mode, days=days)
    if stats.get("scan_empty"):
        print("[governance][WARN] 公告扫描 0 条（可能限流）；"
              "手工黑名单仍然生效，未释放任何标的。")
    if "--warn-only" not in args:
        build_warning(verbose=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
