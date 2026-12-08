# -*- coding: utf-8 -*-
"""抓取同花顺全部概念指数的历史日线，落盘缓存 + 重算概念版月度季节性。

数据源：akshare.stock_board_concept_index_ths（逐年 bk_{inner}/01/{year}.js）
输出：
  concept_index_cache.json.gz  {theme: {'bars':[{'d','o','h','l','c','v'}...]}}
  concept_seasonality.json     {'season_top':{'1':[{题材,评分,均值,胜率,样本}...]...}, ...}

季节性口径与原 ETF 版一致：
  每月取该概念在历年该月的月度涨跌幅 → 均值、胜率(涨的年份占比)、样本数
  评分 = 均值 × 胜率/100（胜率 weighting），按评分降序取 TOP。
"""
import json, os, gzip, time, random, traceback
from collections import defaultdict
import akshare as ak
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "concept_index_cache.json.gz")
SEASON = os.path.join(HERE, "concept_seasonality.json")
START_YEAR = 2020


def get_concept_names():
    df = ak.stock_board_concept_name_ths()
    return list(df["name"].astype(str))


def fetch_one(name, retries=2):
    """抓单个概念指数历史，返回 [{d,o,h,l,c,v},...]。"""
    for i in range(retries):
        try:
            df = ak.stock_board_concept_index_ths(
                symbol=name, start_date="%d0101" % START_YEAR,
                end_date="20261231")
            if df is None or len(df) < 30:
                return []
            bars = []
            for _, r in df.iterrows():
                d = str(r["日期"])[:10]
                try:
                    bars.append({"d": d, "o": float(r["开盘价"]), "h": float(r["最高价"]),
                                 "l": float(r["最低价"]), "c": float(r["收盘价"]),
                                 "v": float(r["成交量"]) if pd.notna(r["成交量"]) else 0.0})
                except (ValueError, TypeError):
                    continue
            return bars
        except Exception as e:
            if i == retries - 1:
                return []
            time.sleep(1 + i)
    return []


def calc_seasonality(cache):
    """按 ETF 版口径，从概念指数历史计算每月 TOP 概念。"""
    monthly = defaultdict(lambda: defaultdict(list))  # month -> theme -> [年涨幅%]
    for theme, info in cache.items():
        bars = info.get("bars", [])
        if not bars:
            continue
        df = pd.DataFrame(bars)
        df["d"] = pd.to_datetime(df["d"])
        df = df.sort_values("d")
        df["ym"] = df["d"].dt.to_period("M")
        df["y"] = df["d"].dt.year
        df["m"] = df["d"].dt.month
        # 每月最后一个交易日收盘
        last = df.groupby(["y", "m"]).tail(1)
        close_by_ym = {row["ym"]: row["c"] for _, row in last.iterrows()}
        # 月涨幅 = (本月末/上月末 -1)*100
        months = sorted(close_by_ym)
        for j in range(1, len(months)):
            prev, cur = months[j - 1], months[j]
            if cur.year == START_YEAR:  # 首个完整月无上月基准
                continue
            base = close_by_ym[prev]
            if base > 0:
                ret = (close_by_ym[cur] / base - 1) * 100
                monthly[cur.month][theme].append(ret)

    season_top = {}
    for m in range(1, 13):
        rows = []
        for theme, rets in monthly[m].items():
            if len(rets) < 3:
                continue
            avg = sum(rets) / len(rets)
            win = sum(1 for r in rets if r > 0) / len(rets) * 100
            score = avg * (win / 100.0)
            rows.append({"题材": theme, "评分": round(score, 2),
                         "均值": round(avg, 2), "胜率": round(win), "样本": len(rets)})
        rows.sort(key=lambda x: -x["评分"])
        season_top[str(m)] = rows
    return {"season_top": season_top, "n_concepts": len(monthly[1])}


def main():
    names = get_concept_names()
    print("概念数: %d" % len(names), flush=True)
    cache = {}
    fail = []
    for idx, name in enumerate(names, 1):
        bars = fetch_one(name)
        if bars:
            cache[name] = {"bars": bars}
        else:
            fail.append(name)
        if idx % 25 == 0 or idx == len(names):
            print("  进度 %d/%d 成功%d 失败%d" % (idx, len(names), len(cache), len(fail)), flush=True)
        time.sleep(0.1 + random.random() * 0.08)

    with gzip.open(CACHE, "wt", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    print("指数缓存落盘: %s (%d概念)" % (CACHE, len(cache)), flush=True)

    season = calc_seasonality(cache)
    with open(SEASON, "w", encoding="utf-8") as f:
        json.dump(season, f, ensure_ascii=False, indent=1)
    print("季节性落盘: %s" % SEASON, flush=True)
    print("失败%d: %s" % (len(fail), fail[:20]), flush=True)
    # 打印12月TOP10核对
    print("=== 12月概念TOP10 ===", flush=True)
    for r in season["season_top"]["12"][:10]:
        print("  %-12s 评分%.2f 均%+.1f%% 胜率%d%% 样本%d" % (
            r["题材"], r["评分"], r["均值"], r["胜率"], r["样本"]), flush=True)


if __name__ == "__main__":
    main()
