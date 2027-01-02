# -*- coding: utf-8 -*-
"""题材库：周度成分刷新 + 每日行情/龙头计算 + 个股题材匹配。

数据分层
--------
1. 题材成员（周度刷新）
   - 主源：东财 F10 核心题材报表 datacenter-web（一次拉全量，20 秒级）
     reportName=RPT_F10_CORETHEME_BOARDTYPE，112000 条 个股-板块 对应，
     按 SECURITY_CODE 分页，无需逐股请求，不做单 IP 限流对抗。
   - 备源：同花顺 F10 个股概念页 basic.10jqka.com.cn/<code>/concept.html
     逐股 5500 次请求，易被限流（单 IP 连发即 403），仅在东财不可用时兜底。
   - 产物：state/themes/registry.json（题材元数据）
           state/themes/membership.json.gz（个股 -> 题材名）
2. 题材行情（每日，收盘后离线计算）
   - 来源：state/market_daily 共同前复权行情库（不访问外网）
   - 产物：state/themes/daily.json（每个题材涨跌幅、上涨占比、涨停数、
           动态龙头 top3、热度排名）
3. 个股匹配
   - match(code) 返回：所属题材、最强题材、是否龙头、跟风/强相关/弱势判定。

设计约束
--------
- 周中模型与每日指标严格离线，只有周六 rebuild 访问同花顺。
- 失败安全：任何接口异常都不阻断选股；旧库保留，缺失题材不影响推送。
- 输出确定性排序，避免每周无意义 diff。
"""
import argparse
import gzip
import html as html_lib
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(BASE_DIR)
STATE_DIR = os.path.join(BASE_DIR, "state")
THEME_DIR = os.path.join(STATE_DIR, "themes")
REGISTRY_JSON = os.path.join(THEME_DIR, "registry.json")
MEMBERSHIP_GZ = os.path.join(THEME_DIR, "membership.json.gz")
DAILY_JSON = os.path.join(THEME_DIR, "daily.json.gz")
# 同花顺题材补充源：东财 F10 核心题材粒度较粗（如峨眉山只归到旅游/景区，
# 没有"啤酒概念"），用同花顺概念库补齐东财缺失的题材归属。
# 由 rebuild(source=merge) 与东财结果合并；单独留文件便于追溯补充时间。
SUPPLEMENT_GZ = os.path.join(THEME_DIR, "ths_supplement.json.gz")

sys.path.insert(0, BASE_DIR)
try:
    import market_store as ms
    MARKET_STORE = ms.MarketStore()
except Exception as _e:  # pragma: no cover - 仅在库文件损坏时发生
    MARKET_STORE = None
    print("[theme_store] MarketStore 初始化失败: %s" % _e, file=sys.stderr)

BJT = timezone(timedelta(hours=8))
F10_URL = "https://basic.10jqka.com.cn/%s/concept.html"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 东财 F10 核心题材报表：一次请求返回 5000 条 个股-板块 关系，全量约 23 页。
# 注意东财 push2 行情接口（clist/get）在本项目环境长期被阻断，但
# datacenter-web 报表接口可用，故题材成员改走这里。
EM_REPORT_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_REPORT_NAME = "RPT_F10_CORETHEME_BOARDTYPE"
EM_COLUMNS = "SECURITY_CODE,SECURITY_NAME_ABBR,BOARD_NAME,BOARD_CODE"
EM_PAGE_SIZE = 5000
EM_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Referer": "https://data.eastmoney.com/",
}
EM_TIMEOUT = 30
EM_RETRIES = 2
EM_MIN_STOCKS = 3          # 成分股少于该数的板块视为小众分类，剔除

# 东财核心题材报表混装了概念/行业/地域/风格/财报标签/指数成分，
# 下面按关键词剔除与"炒作题材"无关的分类，只留概念 + 行业。
EM_NOISE_RE = re.compile(
    r"(季报|中报|年报|预增|预减|预盈|预亏|首亏|扭亏|续盈|略增|略减|减亏|增亏|业绩|"
    r"融资融券|沪股通|深股通|港股通|基金重仓|基金减仓|基金增仓|QFII|社保|养老金|保险重仓|"
    r"券商重仓|信托重仓|机构重仓|私募重仓|私募新进|北向|龙虎榜|转债标的|股权激励|"
    r"解禁|回购|增持|减持|分红|质押|股权分散|股东|"
    r"MSCI|富时|标准普尔|标普|中证|沪深300|HS300|上证|深成|深证|创业板综|科创50|央视50|"
    r"创业成份|指数|茅指数|宁组合|大盘|中盘|小盘|微盘|权重股|"
    r"超跌|低价股|高价股|百元股|破净|破发|破增发|次新|ST|摘帽|风险提示|"
    r"市盈率|市净率|振幅|涨停|跌停|多板|新高|新低|趋势股|强势股|反转股|"
    r"昨日|今日|本周|本月|上周|近\d|板块$|自贸|特区|新区|京津冀|东北振兴|"
    r"西部大开发|长江三角|振兴|AH股|AB股|GDR|含B股|含H股|B股|参股|创投|"
    r"央国企|国企改革|专精特新|重仓|新进|举牌|并购|重组|定增|贬值受益|外资背景|"
    r"控制权|股权转让|股权集中|风格|周期股|红利股|微利股|成长股|价值股|题材股|"
    r"行业龙头|热股|金股|密集调研|证金持股|大基金|做市|IPO受益|中字头|中特估|"
    r"独角兽|精选|首发经济|连续亏损|资本|Ⅱ$|Ⅲ$|^(其他|综合))")

FETCH_TIMEOUT = 12
FETCH_RETRIES = 2
DEFAULT_WORKERS = 8
MIN_SUCCESS_RATIO = 0.60
LOOKBACK_DAYS = 21

# 与龙头比较的阈值：涨要跟得上、跌不能比龙头多。
LEADER_WINDOW = 10          # 比较最近 10 个交易日的收益/回撤
LEADER_GAIN_OK = 0.70       # 上行捕获 ≥ 70% 龙头涨幅才算跟得上
LEADER_DD_OK = 1.15         # 最大回撤不超过龙头 115% 才算抗跌
LEADER_SYNC_CORR = 0.40     # 日收益相关性 ≥ 0.4 才算同路径
# 个股/龙头 K 线加载的回看日历天数。match 内 _stock_recent 与
# leader_compare/_aligned_series 必须共用同一 start，否则 MarketStore
# 的单签名索引缓存会被两个 start 来回驱逐，退化为每只股票全量重建。
SERIES_LOOKBACK_DAYS = 45

_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_NAME_RE = re.compile(
    r'<td[^>]*class="gnName"[^>]*clid="(\d+)"[^>]*>(.*?)</td>', re.S)
_LEADER_RE = re.compile(
    r'<a[^>]*class="gnltg"[^>]*code="(\d{6})"[^>]*>(.*?)</a>', re.S)
_CODE_RE = re.compile(r"^\d{6}$")

_CACHE = {}


def _now():
    return datetime.now(BJT).isoformat(timespec="seconds")


def _clean(value):
    text = re.sub(r"<[^>]+>", "", value or "")
    text = html_lib.unescape(text).replace("\xa0", " ")
    return " ".join(text.split())


def normalize_code(code):
    text = str(code or "").strip()
    if text.startswith(("sh", "sz", "bj")):
        text = text[2:]
    text = text.zfill(6)
    return text if _CODE_RE.match(text) and text != "000000" else ""


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def _write_gzip_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    tmp = path + ".tmp"
    with open(tmp, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as fh:
            fh.write(payload)
    os.replace(tmp, path)


def _cached(path, loader):
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return loader()
    key = (path, mtime)
    if key in _CACHE:
        return _CACHE[key]
    data = loader()
    _CACHE.clear()
    _CACHE[key] = data
    return data


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _load_gzip_json(path):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def load_registry():
    data = _cached(REGISTRY_JSON, lambda: _load_json(REGISTRY_JSON))
    return data if isinstance(data, dict) else {}


def load_membership():
    data = _cached(MEMBERSHIP_GZ, lambda: _load_gzip_json(MEMBERSHIP_GZ))
    if not isinstance(data, dict):
        return {"stock_themes": {}}
    data.setdefault("stock_themes", {})
    return data


def load_daily():
    loader = (_load_gzip_json if DAILY_JSON.endswith(".gz")
              else _load_json)
    data = _cached(DAILY_JSON, lambda: loader(DAILY_JSON))
    return data if isinstance(data, dict) else {}


_MEMBERS_CACHE = {"sig": None, "data": None}


def _theme_members():
    """{题材名: {"codes": [...], "count": n}}，由 membership 反转。"""
    mem = load_membership().get("stock_themes") or {}
    out = {}
    for code, names in mem.items():
        for name in names or []:
            out.setdefault(name, []).append(code)
    return {name: {"codes": sorted(set(codes)), "count": len(set(codes))}
            for name, codes in out.items()}


def theme_members():
    try:
        sig = (os.path.getmtime(MEMBERSHIP_GZ), os.path.getsize(MEMBERSHIP_GZ))
    except OSError:
        sig = None
    if _MEMBERS_CACHE["sig"] == sig and _MEMBERS_CACHE["data"] is not None:
        return _MEMBERS_CACHE["data"]
    data = _theme_members()
    _MEMBERS_CACHE.update(sig=sig, data=data)
    return data


def _name_map():
    data = _load_json(os.path.join(STATE_DIR, "base_universe.json"))
    rows = data.get("rows") if isinstance(data, dict) else None
    if not rows:
        rows = data if isinstance(data, list) else []
    return {normalize_code(r.get("code")): r.get("name", "")
            for r in rows if normalize_code(r.get("code"))}


def _universe_codes():
    data = _load_json(os.path.join(STATE_DIR, "base_universe.json"))
    rows = data.get("rows") if isinstance(data, dict) else None
    if not rows:
        rows = data if isinstance(data, list) else []
    return sorted({normalize_code(r.get("code")) for r in rows} - {""})


def parse_concept_html(text):
    """解析同花顺 F10 概念页，返回 [{clid, name, leaders:[{code,name}]}]。"""
    out, seen = [], set()
    for row in _ROW_RE.findall(text or ""):
        match = _NAME_RE.search(row)
        if not match:
            continue
        name = _clean(match.group(2))
        if not name or name in seen:
            continue
        seen.add(name)
        leaders = []
        for code, leader_name in _LEADER_RE.findall(row):
            code = normalize_code(code)
            if code:
                leaders.append({"code": code, "name": _clean(leader_name)})
        out.append({"clid": match.group(1), "name": name, "leaders": leaders[:3]})
    return out


def fetch_concepts(code, timeout=FETCH_TIMEOUT, retries=FETCH_RETRIES):
    """抓取单只股票的同花顺概念；返回 list，失败抛异常。"""
    code = normalize_code(code)
    if not code:
        return []
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(F10_URL % code, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            return parse_concept_html(raw.decode("gbk", "ignore"))
        except Exception as exc:  # 网络/状态码异常都重试
            last = exc
            time.sleep(0.4 * (attempt + 1))
    raise last


def _em_page(page_number, page_size=EM_PAGE_SIZE):
    """拉一页东财核心题材报表；返回 (rows, total_pages)。"""
    params = urllib.parse.urlencode({
        "reportName": EM_REPORT_NAME,
        "columns": EM_COLUMNS,
        "pageSize": page_size,
        "pageNumber": page_number,
        "source": "HSF10",
        "client": "PC",
        "sortColumns": "SECURITY_CODE",
        "sortTypes": "1",
    })
    url = "%s?%s" % (EM_REPORT_URL, params)
    last = None
    for attempt in range(EM_RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers=EM_HEADERS)
            with urllib.request.urlopen(req, timeout=EM_TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            result = payload.get("result") or {}
            return result.get("data") or [], int(result.get("pages") or 0)
        except Exception as exc:
            last = exc
            time.sleep(0.6 * (attempt + 1))
    raise last


def fetch_themes_em(verbose=True):
    """东财核心题材反向构建：一次拉全量，返回 {code: [板块名]}。

    与同花顺逐股 5500 次请求相比，这里只要 20 余次分页请求，全量约 20 秒，
    且不触发单 IP 限流。板块名以概念为主，另含行业一级分类，已剔除
    地域/风格/财报/指数/资金面等与题材无关的分类。
    """
    rows, pages = _em_page(1)
    if not rows:
        raise RuntimeError("东财核心题材报表返回空数据")
    stock_themes, board_count = {}, {}
    def take(batch):
        for item in batch:
            code = normalize_code(item.get("SECURITY_CODE"))
            name = (item.get("BOARD_NAME") or "").strip()
            if not code or not name or EM_NOISE_RE.search(name):
                continue
            stock_themes.setdefault(code, set()).add(name)
            board_count[name] = board_count.get(name, 0) + 1
    take(rows)
    for page in range(2, pages + 1):
        batch, _ = _em_page(page)
        if not batch:
            break
        take(batch)
        if verbose and page % 5 == 0:
            print("[theme_store] 东财题材分页 %d/%d，累计 %d 只股票"
                  % (page, pages, len(stock_themes)), flush=True)
    # 成分过少的板块多为个案分类，留着只会污染"最强题材"判定。
    keep = {name for name, cnt in board_count.items() if cnt >= EM_MIN_STOCKS}
    out = {}
    for code, names in stock_themes.items():
        hit = sorted(names & keep)
        if hit:
            out[code] = hit
    if verbose:
        print("[theme_store] 东财题材拉取：%d 页，%d 只股票，%d 个题材（剔除小众 %d 个）"
              % (pages, len(out), len(keep), len(board_count) - len(keep)),
              flush=True)
    return out


def _norm_theme_name(name):
    """题材名归一化（仅用于两库去重，不改变落盘名字）。"""
    text = str(name or "").strip().lower()
    for ch in (" ", "\u3000", "（", "）", "(", ")"):
        text = text.replace(ch, "")
    for suf in ("概念", "板块", "指数", "Ⅲ", "Ⅱ"):
        s = suf.lower()
        if text.endswith(s) and len(text) > len(s) + 1:
            text = text[: -len(s)]
    return text


def load_supplement():
    """同花顺题材补充源 {stock_themes:{code:[题材]}}，缺失返回空。"""
    data = _load_gzip_json(SUPPLEMENT_GZ)
    return data if isinstance(data, dict) else {}


def _merge_supplement(stock_themes, verbose=True):
    """把同花顺独有题材并入东财结果（同名题材按归一化去重，东财优先）。"""
    sup = (load_supplement().get("stock_themes") or {})
    if not sup:
        return stock_themes, {"added_pairs": 0, "added_codes": 0}
    added_pairs, added_codes, added_themes = 0, 0, set()
    for code, names in sup.items():
        cur = stock_themes.get(code)
        if cur is None:
            cur = []
            stock_themes[code] = cur
        known = {_norm_theme_name(x) for x in cur}
        for name in names or []:
            key = _norm_theme_name(name)
            if not key or key in known:
                continue
            known.add(key)
            cur.append(name)
            added_pairs += 1
            added_themes.add(name)
            if len(cur) == 1:
                added_codes += 1
    for code in stock_themes:
        stock_themes[code] = sorted(stock_themes[code])
    if verbose:
        print("[theme_store] 同花顺补缺：新增 %d 个 个股-题材 对 / %d 个题材 / 新股票 %d 只"
              % (added_pairs, len(added_themes), added_codes), flush=True)
    return stock_themes, {"added_pairs": added_pairs,
                          "added_themes": len(added_themes),
                          "added_codes": added_codes}


def rebuild_em(verbose=True, merge_supplement=True):
    """用东财核心题材重建成员库；失败安全，异常时不动旧库。"""
    started = time.time()
    stock_themes = fetch_themes_em(verbose=verbose)
    if not stock_themes:
        raise RuntimeError("东财题材库为空，保留旧库")
    sup_stats = {}
    if merge_supplement:
        stock_themes, sup_stats = _merge_supplement(stock_themes, verbose=verbose)
    counts = {}
    for names in stock_themes.values():
        for name in names:
            counts[name] = counts.get(name, 0) + 1
    themes = {name: {"clid": "", "leaders": [], "stock_count": cnt,
                     "board_code": ""}
              for name, cnt in counts.items()}
    generated_at = _now()
    source = "em_core_theme+ths_supplement" if sup_stats else "em_core_theme"
    registry = {
        "generated_at": generated_at,
        "source": source,
        "theme_count": len(themes),
        "stock_count": len(stock_themes),
        "supplement_at": (load_supplement().get("generated_at")
                          if sup_stats else None),
        "themes": themes,
    }
    membership = {
        "generated_at": generated_at,
        "source": source,
        "stock_count": len(stock_themes),
        "stock_themes": stock_themes,
    }
    _write_json(REGISTRY_JSON, registry)
    _write_gzip_json(MEMBERSHIP_GZ, membership)
    stats = {
        "source": source, "themes": len(themes),
        "stocks": len(stock_themes), "elapsed": round(time.time() - started, 1),
        "generated_at": generated_at,
    }
    if sup_stats:
        stats["supplement"] = sup_stats
    if verbose:
        print("[theme_store] 题材库刷新完成：%d 个题材 / %d 只股票 / %.0fs（%s）"
              % (stats["themes"], stats["stocks"], stats["elapsed"], source),
              flush=True)
    return stats


def rebuild(codes=None, workers=DEFAULT_WORKERS, limit=None, verbose=True,
            source="em"):
    """刷新题材成员。source=em 走东财全量，ths 走同花顺逐股兜底。"""
    if source == "em" and not codes and not limit:
        return rebuild_em(verbose=verbose)
    return rebuild_ths(codes=codes, workers=workers, limit=limit, verbose=verbose)


def rebuild_supplement(codes=None, workers=6, limit=None, verbose=True,
                       chunk_size=500, min_complete=0.8):
    """刷新同花顺补充源（分批 + 增量落盘，失败沿用旧值）。

    同花顺逐股 F10 单 IP 会被限流，全量约 20~40 分钟且失败率 10~30%，
    所以按 chunk_size 分批：每批完成即落盘，中途超时/被杀也只丢最后一批。
    成功比例 ≥ min_complete 才标记 complete=true，否则记为部分更新，
    下游可据此判断补充源的可靠性。
    """
    old_data = load_supplement()
    old = old_data.get("stock_themes") or {}
    targets = [normalize_code(c) for c in (codes or _universe_codes())]
    targets = sorted({c for c in targets if c})
    if limit:
        targets = targets[:limit]
    if not targets:
        raise RuntimeError("同花顺补充刷新缺少股票列表（base_universe.json 为空）")

    started = time.time()
    universe_n = len(_universe_codes())
    full_run = len(targets) >= universe_n
    results, ok, fail, done = dict(old), 0, 0, 0
    for begin in range(0, len(targets), chunk_size):
        batch = targets[begin:begin + chunk_size]
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futures = {pool.submit(fetch_concepts, c): c for c in batch}
            for future in as_completed(futures):
                code = futures[future]
                done += 1
                try:
                    names = sorted({(x.get("name") or "").strip()
                                    for x in (future.result() or [])} - {""})
                except Exception:
                    names = []
                # 抓空/抓挂都沿用旧值，避免把已有题材洗掉
                if names:
                    results[code] = names
                    ok += 1
                else:
                    fail += 1
        ratio = ok / float(done) if done else 0.0
        # 只有全市场跑完且成功率达标才算「整库刷新」；分批/limit 只更新部分，
        # 此时保留原 generated_at，避免下游误以为全库都是最新成分。
        whole = bool(full_run and ratio >= min_complete)
        _write_gzip_json(SUPPLEMENT_GZ, {
            "generated_at": (_now() if whole else old_data.get("generated_at")),
            "updated_at": _now(),
            "source": "ths_f10",
            "complete": whole,
            "coverage": round(len(targets) / float(universe_n), 3) if universe_n else 0.0,
            "success_ratio": round(ratio, 3),
            "stock_count": len(results),
            "stock_themes": results,
        })
        if verbose:
            print("[theme_store] 同花顺补充进度 %d/%d，成功 %d 失败 %d，%.0fs"
                  % (done, len(targets), ok, fail, time.time() - started), flush=True)

    stats = {"targets": len(targets), "success": ok, "failed": fail,
             "stocks": len(results), "elapsed": round(time.time() - started, 1),
             "coverage": round(len(targets) / float(universe_n), 3) if universe_n else 0.0,
             "whole_run": bool(full_run and done and ok / float(done) >= min_complete),
             "success_ratio": round(ok / float(done), 3) if done else 0.0,
             "generated_at": _now()}
    if verbose:
        print("[theme_store] 同花顺补充完成：成功 %d / 失败 %d / 库 %d 只 / %.0fs"
              % (ok, fail, len(results), stats["elapsed"]), flush=True)
    return stats


def rebuild_ths(codes=None, workers=DEFAULT_WORKERS, limit=None, verbose=True):
    """同花顺逐股全量刷新题材成员；失败的个股沿用旧库成员。"""
    old = load_membership().get("stock_themes") or {}
    targets = [normalize_code(c) for c in (codes or _universe_codes())]
    targets = sorted({c for c in targets if c})
    if limit:
        targets = targets[:limit]
    if not targets:
        raise RuntimeError("题材库刷新缺少股票列表（base_universe.json 为空）")

    started = time.time()
    results, failures = {}, {}
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        futures = {pool.submit(fetch_concepts, code): code for code in targets}
        for future in as_completed(futures):
            code = futures[future]
            done += 1
            try:
                results[code] = future.result()
            except Exception as exc:
                failures[code] = str(exc)[:120]
                if code in old:
                    results[code] = [{"name": name} for name in old[code]]
            if verbose and done % 500 == 0:
                print("[theme_store] 刷新进度 %d/%d，失败 %d，%.0fs"
                      % (done, len(targets), len(failures), time.time() - started),
                      flush=True)

    # 同花顺对高并发偶发限流：失败股票换低并发再试一轮，仍失败才沿用旧成员。
    retried = 0
    if failures:
        retry_codes = sorted(failures)
        retried = len(retry_codes)
        if verbose:
            print("[theme_store] 重试失败股票 %d 只（并发 %d）..."
                  % (retried, max(1, workers // 2)), flush=True)
        retry_results, retry_failures = {}, {}
        with ThreadPoolExecutor(max_workers=max(1, workers // 2)) as pool:
            futures = {pool.submit(fetch_concepts, code): code for code in retry_codes}
            for future in as_completed(futures):
                code = futures[future]
                try:
                    retry_results[code] = future.result()
                except Exception as exc:
                    retry_failures[code] = str(exc)[:120]
        for code, concepts in retry_results.items():
            results[code] = concepts
            failures.pop(code, None)
        if verbose:
            print("[theme_store] 重试完成：恢复 %d 只，仍失败 %d 只"
                  % (len(retry_results), len(retry_failures)), flush=True)

    success = len(targets) - len(failures)
    if targets and success / float(len(targets)) < MIN_SUCCESS_RATIO:
        raise RuntimeError("同花顺题材刷新失败过多：成功 %d / 目标 %d（低于 %.0f%%），"
                           "保留旧库" % (success, len(targets), MIN_SUCCESS_RATIO * 100))

    themes, stock_themes = {}, {}
    for code, concepts in results.items():
        names = []
        for item in concepts:
            name = (item.get("name") or "").strip()
            if not name:
                continue
            names.append(name)
            rec = themes.setdefault(name, {
                "clid": item.get("clid", ""), "leaders": [], "stock_count": 0,
            })
            if item.get("clid") and not rec.get("clid"):
                rec["clid"] = item["clid"]
            if not rec["leaders"] and item.get("leaders"):
                rec["leaders"] = item["leaders"][:3]
            rec["stock_count"] += 1
        stock_themes[code] = sorted(set(names))

    generated_at = _now()
    counts = {}
    for names in stock_themes.values():
        for name in names:
            counts[name] = counts.get(name, 0) + 1
    for name, rec in themes.items():
        rec["stock_count"] = counts.get(name, 0)

    registry = {
        "generated_at": generated_at,
        "source": "ths_f10",
        "theme_count": len(themes),
        "stock_count": len(stock_themes),
        "themes": themes,
    }
    membership = {
        "generated_at": generated_at,
        "source": "ths_f10",
        "stock_count": len(stock_themes),
        "stock_themes": stock_themes,
    }
    _write_json(REGISTRY_JSON, registry)
    _write_gzip_json(MEMBERSHIP_GZ, membership)
    stats = {
        "themes": len(themes), "stocks": len(stock_themes),
        "targets": len(targets), "failed": len(failures), "retried": retried,
        "elapsed": round(time.time() - started, 1),
        "generated_at": generated_at,
    }
    if verbose:
        print("[theme_store] 题材库刷新完成：%d 个题材 / %d 只股票 / 失败 %d / %.0fs"
              % (stats["themes"], stats["stocks"], stats["failed"], stats["elapsed"]),
              flush=True)
    return stats


def _limit_threshold(code):
    if code.startswith(("30", "68")):
        return 19.5          # 创业板/科创板 20%
    if code.startswith(("8", "4", "92")):
        return 29.5          # 北交所 30%
    return 9.5               # 沪深主板 10%


def _stock_metrics(code, seq):
    if not seq or len(seq) < 2:
        return None
    closes = [b["close"] for b in seq]
    dates = [b["date"] for b in seq]
    if closes[-2] <= 0:
        return None
    pct1 = (closes[-1] / closes[-2] - 1) * 100
    pct5 = (closes[-1] / closes[-6] - 1) * 100 if len(closes) >= 6 else pct1
    pct20 = (closes[-1] / closes[-21] - 1) * 100 if len(closes) >= 21 else pct5
    lim = _limit_threshold(code)
    streak = 0
    for i in range(len(closes) - 1, 0, -1):
        if closes[i - 1] <= 0:
            break
        if (closes[i] / closes[i - 1] - 1) * 100 >= lim:
            streak += 1
        else:
            break
    return {
        "date": dates[-1], "pct1": pct1, "pct5": pct5, "pct20": pct20,
        "limit_up": pct1 >= lim, "streak": streak,
        "close": closes[-1],
    }


def compute_daily(date=None, verbose=True):
    """每日收盘后离线计算题材行情与动态龙头；不访问外网。"""
    if MARKET_STORE is None:
        raise RuntimeError("共同行情库不可用")
    members = _theme_members()
    if not members:
        raise RuntimeError("题材成员库为空，请先运行 rebuild（周六）")
    registry = load_registry().get("themes") or {}
    names = _name_map()
    codes = sorted({c for item in members.values() for c in item["codes"]})
    target = date or datetime.now(BJT).strftime("%Y-%m-%d")
    start = (datetime.strptime(target, "%Y-%m-%d") - timedelta(days=60)).strftime("%Y-%m-%d")
    many = MARKET_STORE.load_many(codes, start=start, count=LOOKBACK_DAYS)

    stock = {}
    for code, seq in many.items():
        # ST/退市股涨跌幅口径不同，且不进入选股池，题材热度统计中剔除。
        if "ST" in str(names.get(code, "")).upper():
            continue
        metric = _stock_metrics(code, seq)
        if metric:
            stock[code] = metric
    if not stock:
        raise RuntimeError("题材行情计算失败：共同行情库没有可用日线")
    actual_date = max(item["date"] for item in stock.values())

    themes_out = {}
    for name, item in members.items():
        rows = [(c, stock[c]) for c in item["codes"] if c in stock]
        if not rows:
            continue
        p1 = sum(m["pct1"] for _, m in rows) / len(rows)
        p5 = sum(m["pct5"] for _, m in rows) / len(rows)
        p20 = sum(m["pct20"] for _, m in rows) / len(rows)
        up = sum(1 for _, m in rows if m["pct1"] > 0.0001)
        down = sum(1 for _, m in rows if m["pct1"] < -0.0001)
        limit_up = sum(1 for _, m in rows if m["limit_up"])
        leaders = sorted(
            rows,
            key=lambda x: (x[1]["streak"], x[1]["pct5"], x[1]["pct1"]),
            reverse=True)[:3]
        themes_out[name] = {
            "pct1": round(p1, 2), "pct5": round(p5, 2), "pct20": round(p20, 2),
            "up": up, "down": down, "flat": len(rows) - up - down,
            "up_ratio": round(up / len(rows) * 100, 1),
            "limit_up": limit_up, "count": len(rows),
            "hot": round(0.6 * p1 + 0.4 * p5, 2),
            "leaders": [{
                "code": c, "name": names.get(c, ""),
                "pct1": round(m["pct1"], 2), "pct5": round(m["pct5"], 2),
                "streak": m["streak"],
            } for c, m in leaders],
            "ths_leaders": (registry.get(name) or {}).get("leaders", []),
        }

    ranked = sorted(themes_out.items(), key=lambda kv: kv[1]["hot"], reverse=True)
    for rank, (name, rec) in enumerate(ranked, 1):
        rec["rank"] = rank
        # 强题材：5日涨幅≥3%，或热度前20且5日为正；下跌题材即使排名靠前也不算强。
        rec["strong"] = rec["pct5"] >= 3.0 or (rank <= 20 and rec["pct5"] > 0)

    daily = {
        "date": actual_date,
        "generated_at": _now(),
        "source": "market_daily",
        "theme_count": len(themes_out),
        "stock_count": len(stock),
        "themes": themes_out,
        "top": [name for name, _ in ranked[:20]],
    }
    if DAILY_JSON.endswith(".gz"):
        _write_gzip_json(DAILY_JSON, daily)
    else:
        _write_json(DAILY_JSON, daily)
    if verbose:
        top = "、".join(daily["top"][:5])
        print("[theme_store] 题材行情完成：%s，%d 个题材，热度前五：%s"
              % (actual_date, len(themes_out), top), flush=True)
    return {"date": actual_date, "themes": len(themes_out),
            "stocks": len(stock), "top": daily["top"][:10]}


def _stock_recent(code, date=None, count=6):
    if MARKET_STORE is None:
        return []
    code = normalize_code(code)
    if not code:
        return []
    target = date or datetime.now(BJT).strftime("%Y-%m-%d")
    start = (datetime.strptime(target, "%Y-%m-%d")
             - timedelta(days=SERIES_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    return MARKET_STORE.load_many([code], start=start, count=count).get(code, [])


def _max_drawdown(closes):
    """序列最大回撤（百分比，正数表示跌幅）。"""
    peak, mdd = None, 0.0
    for c in closes:
        if peak is None or c > peak:
            peak = c
        if peak and peak > 0:
            dd = (peak - c) / peak * 100
            if dd > mdd:
                mdd = dd
    return mdd


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    sx = math.sqrt(sum(d * d for d in dx))
    sy = math.sqrt(sum(d * d for d in dy))
    if sx == 0 or sy == 0:
        return None
    return sum(a * b for a, b in zip(dx, dy)) / (sx * sy)


def _aligned_series(code_a, code_b, date, count):
    """返回两只股票按日期对齐的 K 线（截取共同日期尾段）。"""
    if MARKET_STORE is None:
        return [], []
    target = date or datetime.now(BJT).strftime("%Y-%m-%d")
    start = (datetime.strptime(target, "%Y-%m-%d")
             - timedelta(days=SERIES_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    many = MARKET_STORE.load_many([code_a, code_b], start=start, count=count)
    a = {b["date"]: b["close"] for b in many.get(code_a, []) if b.get("close")}
    b = {b["date"]: b["close"] for b in many.get(code_b, []) if b.get("close")}
    common = sorted(set(a) & set(b))[-count:]
    return [a[d] for d in common], [b[d] for d in common]


def leader_compare(code, theme=None, date=None):
    """将个股与所属题材龙头比较：上行捕获、回撤比、同步相关性。

    返回 dict：
      leader_code/leader_name, leader_pct, stock_pct,
      gain_ratio（stock/leader 区间收益比）,
      dd_ratio（个股最大回撤 / 龙头最大回撤）,
      corr（日收益相关性）,
      label（同步 / 同步(抗跌) / 跟风(涨少) / 跟风(跌多) /
             劣跟风(涨少跌多) / 不同步 / 龙头本身 / 无法比较）,
      bad_follower（是否劣跟风）。
    """
    code = normalize_code(code)
    base = {"leader_code": "", "leader_name": "", "leader_pct": None,
            "stock_pct": None, "gain_ratio": None, "dd_ratio": None,
            "corr": None, "label": "无法比较", "bad_follower": False}
    if not code:
        return base
    names = (load_membership().get("stock_themes") or {}).get(code, [])
    theme_map = (load_daily().get("themes") or {})
    if not names or not theme_map:
        return base
    candidates = [(name, theme_map[name]) for name in names if name in theme_map]
    if not candidates:
        return base
    candidates.sort(key=lambda kv: kv[1].get("hot", 0), reverse=True)
    if theme and theme in theme_map:
        rec = theme_map[theme]
    else:
        _, rec = candidates[0]
    dynamic = rec.get("leaders") or []
    ths = rec.get("ths_leaders") or []
    leader = (dynamic[0] if dynamic else (ths[0] if ths else None))
    if not leader:
        return base
    leader_code = normalize_code(leader.get("code"))
    if not leader_code or leader_code == code:
        base["label"] = "龙头本身"
        base["leader_code"] = leader_code
        base["leader_name"] = leader.get("name", "")
        return base
    s_closes, l_closes = _aligned_series(code, leader_code, date, LEADER_WINDOW + 1)
    if len(s_closes) < 4 or len(l_closes) < 4:
        return base
    stock_pct = (s_closes[-1] / s_closes[0] - 1) * 100
    leader_pct = (l_closes[-1] / l_closes[0] - 1) * 100
    s_dd = _max_drawdown(s_closes)
    l_dd = _max_drawdown(l_closes)
    gain_ratio = round(stock_pct / leader_pct, 2) if abs(leader_pct) > 0.5 else None
    dd_ratio = round(s_dd / l_dd, 2) if l_dd > 0.5 else None
    s_rets = [(s_closes[i] / s_closes[i - 1] - 1) for i in range(1, len(s_closes))]
    l_rets = [(l_closes[i] / l_closes[i - 1] - 1) for i in range(1, len(l_closes))]
    corr = _pearson(s_rets, l_rets)

    bad = False
    if corr is not None and corr < LEADER_SYNC_CORR:
        label = "不同步"
    elif leader_pct > 0:
        gains_ok = gain_ratio is None or gain_ratio >= LEADER_GAIN_OK
        dd_ok = dd_ratio is None or dd_ratio <= LEADER_DD_OK
        if gains_ok and dd_ok:
            label = "同步"
        elif not gains_ok and not dd_ok:
            label = "劣跟风(涨少跌多)"; bad = True
        elif not gains_ok:
            label = "跟风(涨少)"; bad = True
        else:
            label = "跟风(跌多)"; bad = True
    else:
        # 龙头下跌期：看个股是否抗跌
        if stock_pct < leader_pct:
            label = "跟风(跌多)"; bad = True
        elif stock_pct > leader_pct:
            label = "同步(抗跌)"
        else:
            label = "同步"
    return {
        "leader_code": leader_code,
        "leader_name": leader.get("name", ""),
        "leader_pct": round(leader_pct, 2),
        "stock_pct": round(stock_pct, 2),
        "gain_ratio": gain_ratio,
        "dd_ratio": dd_ratio,
        "corr": round(corr, 2) if corr is not None else None,
        "label": label,
        "bad_follower": bad,
    }


def match(code, date=None):
    """个股题材匹配：返回最强题材、是否龙头、跟风/强相关/弱势判定。"""
    code = normalize_code(code)
    empty = {"code": code, "themes": [], "best_theme": "", "is_leader": False,
             "style": "无题材", "theme_pct1": None, "theme_pct5": None,
             "theme_rank": None, "strong": False, "leader": None,
             "bad_follower": False}
    if not code:
        return empty
    names = (load_membership().get("stock_themes") or {}).get(code, [])
    daily = load_daily()
    theme_map = daily.get("themes") or {}
    if not names or not theme_map:
        return empty
    candidates = [(name, theme_map[name]) for name in names if name in theme_map]
    if not candidates:
        return empty
    candidates.sort(key=lambda kv: kv[1].get("hot", 0), reverse=True)
    best_name, best = candidates[0]
    bars = _stock_recent(code, date=date, count=6)
    stock_pct1 = stock_pct5 = None
    if len(bars) >= 2 and bars[-2]["close"] > 0:
        stock_pct1 = (bars[-1]["close"] / bars[-2]["close"] - 1) * 100
        base = bars[-6]["close"] if len(bars) >= 6 else bars[0]["close"]
        if base > 0:
            stock_pct5 = (bars[-1]["close"] / base - 1) * 100
    # 动态龙头只认当日第一（连板/涨幅综合最强）；小题材取 top3 会人人都是龙头。
    dynamic = best.get("leaders") or []
    leader_codes = {dynamic[0].get("code")} if dynamic else set()
    leader_codes |= {x.get("code") for x in best.get("ths_leaders", [])}
    leader_codes.discard(None)
    is_leader = code in leader_codes
    strong = bool(best.get("strong"))
    if is_leader:
        style = "龙头"
    elif strong and stock_pct1 is not None and stock_pct1 < best.get("pct1", 0):
        style = "跟风"
    elif strong:
        style = "强相关"
    elif best.get("pct5", 0) < 0:
        style = "弱势题材"
    else:
        style = "中性"
    # 与最强题材龙头横向比较：强相关不等于好，涨少跌多的劣跟风需标注。
    # style 仍保留题材层面定位（龙头/跟风/强相关/弱势题材），劣跟风结论
    # 放入独立的 leader 字段与 bad_follower 标志，供推送标签与后续过滤使用。
    leader_info = None
    try:
        leader_info = leader_compare(code, theme=best_name, date=date)
    except Exception:
        leader_info = None
    bad_follower = bool(leader_info and leader_info.get("bad_follower"))
    return {
        "code": code,
        "themes": [name for name, _ in candidates[:3]],
        "best_theme": best_name,
        "is_leader": is_leader,
        "style": style,
        "strong": strong,
        "theme_pct1": best.get("pct1"),
        "theme_pct5": best.get("pct5"),
        "theme_rank": best.get("rank"),
        "theme_leaders": best.get("leaders", []),
        "stock_pct1": round(stock_pct1, 2) if stock_pct1 is not None else None,
        "stock_pct5": round(stock_pct5, 2) if stock_pct5 is not None else None,
        "leader": leader_info,
        "bad_follower": bad_follower,
    }


def theme_info(name):
    """返回单个题材的每日指标（涨跌幅、龙头、热度排名）。"""
    return (load_daily().get("themes") or {}).get(name)


def is_theme_leader(code, name):
    """某只股票是否为指定题材的龙头（动态第一或同花顺标注龙头）。"""
    rec = theme_info(name)
    if not rec:
        return False
    code = normalize_code(code)
    dynamic = rec.get("leaders") or []
    if dynamic and dynamic[0].get("code") == code:
        return True
    return code in {x.get("code") for x in rec.get("ths_leaders", [])}


def match_many(codes, date=None):
    return {normalize_code(c): match(c, date=date)
            for c in codes if normalize_code(c)}


def annotate(picks, date=None):
    """就地给推荐列表补充 theme 字段；失败安全。"""
    for item in picks or []:
        try:
            code = normalize_code(item.get("code") or item.get("symbol"))
            if code:
                item["theme"] = match(code, date=date)
        except Exception:
            continue
    return picks


def theme_trend(top=10):
    daily = load_daily()
    themes = daily.get("themes") or {}
    rows = sorted(themes.items(), key=lambda kv: kv[1].get("hot", 0), reverse=True)
    return [{
        "theme": name, "rank": rec.get("rank"), "pct1": rec.get("pct1"),
        "pct5": rec.get("pct5"), "up_ratio": rec.get("up_ratio"),
        "limit_up": rec.get("limit_up"), "count": rec.get("count"),
        "strong": rec.get("strong"),
        "leaders": rec.get("leaders", [])[:2],
    } for name, rec in rows[:max(1, int(top))]]


def main():
    ap = argparse.ArgumentParser(description="题材库（周刷新 + 每日行情）")
    sub = ap.add_subparsers(dest="cmd")
    p_rebuild = sub.add_parser("rebuild", help="刷新题材成员")
    p_rebuild.add_argument("--source", choices=["em", "ths"], default="em",
                           help="em=东财全量(默认)，ths=同花顺逐股兜底")
    p_rebuild.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_rebuild.add_argument("--limit", type=int, default=0)
    p_sup = sub.add_parser("supplement", help="刷新同花顺补充源（分批，失败沿用旧值）")
    p_sup.add_argument("--workers", type=int, default=6)
    p_sup.add_argument("--limit", type=int, default=0)
    p_sup.add_argument("--chunk", type=int, default=500)
    p_daily = sub.add_parser("daily", help="每日计算题材行情/龙头")
    p_daily.add_argument("--date", default=None)
    p_match = sub.add_parser("match", help="个股题材匹配")
    p_match.add_argument("codes", nargs="+")
    p_match.add_argument("--date", default=None)
    sub.add_parser("stats", help="查看库状态")
    args = ap.parse_args()

    if args.cmd == "rebuild":
        rebuild(workers=args.workers, limit=args.limit or None,
                source=args.source)
    elif args.cmd == "supplement":
        rebuild_supplement(workers=args.workers, limit=args.limit or None,
                           chunk_size=args.chunk)
    elif args.cmd == "daily":
        compute_daily(date=args.date)
    elif args.cmd == "match":
        for code in args.codes:
            print(json.dumps(match(code, date=args.date), ensure_ascii=False))
    else:
        reg = load_registry()
        mem = load_membership()
        daily = load_daily()
        print(json.dumps({
            "themes": reg.get("theme_count"),
            "stocks": len((mem.get("stock_themes") or {})),
            "generated_at": reg.get("generated_at"),
            "daily_date": daily.get("date"),
            "daily_themes": daily.get("theme_count"),
        }, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
