# -*- coding: utf-8 -*-
"""抓取同花顺全部概念板块的成分股，落盘 concept_members.json。

数据源：同花顺概念详情页 http://q.10jqka.com.cn/gn/detail/code/{code}/page/{n}/
反爬：需 v cookie（py_mini_racer 执行 ths.js 生成）。每页最多 20 只，自动翻页。
输出：{theme: {"codes": [...], "concept_code": "308614", "n": 成分数}}
"""
import json, os, sys, time, random
import py_mini_racer
from akshare.datasets import get_ths_js
from akshare.utils import http
from bs4 import BeautifulSoup

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "concept_members.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/89.0.4389.90 Safari/537.36")


def make_headers():
    js = py_mini_racer.MiniRacer()
    js.eval(open(get_ths_js("ths.js"), encoding="utf-8").read())
    v = js.call("v")
    return {"User-Agent": UA, "Cookie": "v=%s" % v}


def get_concept_list(headers):
    """复用 akshare 的同花顺概念清单接口，返回 [(name, code), ...]。"""
    import akshare as ak
    df = ak.stock_board_concept_name_ths()
    return [(str(r["name"]), str(r["code"])) for _, r in df.iterrows()]


def parse_page(code, page, headers, retries=3):
    url = "http://q.10jqka.com.cn/gn/detail/code/%s/page/%d/" % (code, page)
    for i in range(retries):
        try:
            r = http.get(url, headers=headers)
            if r.status_code != 200:
                raise RuntimeError("HTTP %d" % r.status_code)
            soup = BeautifulSoup(r.text, "lxml")
            t = soup.find("table", class_="m-pager-table")
            if not t:
                return []
            codes = []
            for row in t.find_all("tr")[1:]:
                tds = row.find_all("td")
                if len(tds) > 2:
                    c = tds[1].get_text(strip=True).strip()
                    if c.isdigit() and len(c) == 6:
                        codes.append(c)
            return codes
        except Exception as e:
            if i == retries - 1:
                print("    [警告] %s page%d 失败: %s" % (code, page, str(e)[:60]), flush=True)
                return None
            time.sleep(1 + i)
    return None


def main():
    headers = make_headers()
    concepts = get_concept_list(headers)
    print("同花顺概念数: %d" % len(concepts), flush=True)

    result = {}
    fail = []
    for idx, (name, code) in enumerate(concepts, 1):
        all_codes = []
        page = 1
        ok = True
        while page <= 30:  # 单概念最多 30 页 = 300 只，足够
            codes = parse_page(code, page, headers)
            if codes is None:
                ok = False
                break
            if not codes:
                break
            all_codes.extend(codes)
            if len(codes) < 10:  # 同花顺每页10只，不满10只=最后一页
                break
            page += 1
            time.sleep(0.12)
        if ok and all_codes:
            # 去重保序
            seen = set()
            uniq = [c for c in all_codes if not (c in seen or seen.add(c))]
            result[name] = {"codes": uniq, "concept_code": code, "n": len(uniq)}
        else:
            fail.append(name)
        if idx % 25 == 0 or idx == len(concepts):
            print("  进度 %d/%d, 成功%d 失败%d" % (idx, len(concepts), len(result), len(fail)), flush=True)
        # 定期刷新 v cookie（防止过期）
        if idx % 40 == 0:
            headers = make_headers()
        time.sleep(0.15 + random.random() * 0.1)

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print("完成: 成功 %d 概念, 失败 %d" % (len(result), len(fail)), flush=True)
    print("失败列表: %s" % fail[:30], flush=True)
    print("落盘: %s" % OUT, flush=True)
    # 统计
    sizes = sorted([v["n"] for v in result.values()])
    if sizes:
        print("成分数分布: min%d 中位%d max%d" % (sizes[0], sizes[len(sizes)//2], sizes[-1]), flush=True)


if __name__ == "__main__":
    main()
