# -*- coding: utf-8 -*-
"""增量刷新概念指数缓存(直连同花顺接口,修复akshare名字映射失效问题)。
输出与 fetch_concept_index.py 完全同格式: concept_index_cache.json.gz + concept_seasonality.json。
抓取年份 2023-2026(概念指数数据起点2023-09)。失败概念沿用旧缓存,不丢。
"""
import os, re, sys, json, time, gzip, random
import requests
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fetch_concept_index import calc_seasonality, CACHE, SEASON

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/89.0.4389.90 Safari/537.36'
YEARS = ('2023', '2024', '2025', '2026')
_THS_JS = '/root/.pyenv/versions/3.11.1/lib/python3.11/site-packages/akshare/data/ths.js'
_V = None


def _v_code():
    """同花顺 v= cookie（懒加载，import 时不联网不依赖 mini_racer）。"""
    global _V
    if _V is None:
        import py_mini_racer
        js = py_mini_racer.MiniRacer()
        js.eval(open(_THS_JS).read())
        _V = js.call('v')
    return _V

def sess():
    s = requests.Session()
    s.headers.update({'User-Agent': UA, 'Referer': 'http://q.10jqka.com.cn'})
    return s

def get_inner_code(s, concept_code):
    for i in range(2):
        try:
            r = s.get('https://q.10jqka.com.cn/gn/detail/code/%s/' % concept_code, timeout=10)
            m = re.search(r"clid[^0-9]*(\d+)", r.text)
            if m:
                return m.group(1)
        except Exception:
            time.sleep(1 + i)
    return None

def fetch_bars(s, inner_code):
    bars = []
    for yr in YEARS:
        for i in range(2):
            try:
                r = s.get('https://d.10jqka.com.cn/v4/line/bk_%s/01/%s.js' % (inner_code, yr),
                          headers={'Host': 'd.10jqka.com.cn', 'Cookie': 'v=%s' % _v_code()}, timeout=10)
                t = r.text
                from akshare.utils import jsonish
                d = jsonish.loads(t[t.find('{'):-1])
                rows = d['data'].split(';')
                for x in rows:
                    f = x.split(',')
                    if len(f) < 6:
                        continue
                    try:
                        bars.append({'d': str(f[0])[:10], 'o': float(f[1]), 'h': float(f[2]),
                                     'l': float(f[3]), 'c': float(f[4]),
                                     'v': float(f[5]) if f[5] else 0.0})
                    except (ValueError, IndexError):
                        continue
                break
            except Exception:
                time.sleep(1 + i)
        time.sleep(0.05)
    bars.sort(key=lambda b: b['d'])
    return bars

def main():
    members = json.load(open(os.path.join(HERE, 'concept_members.json'), encoding='utf-8'))
    old = {}
    try:
        with gzip.open(CACHE, 'rt', encoding='utf-8') as f:
            old = json.load(f)
    except Exception:
        pass
    s = sess()
    cache, fail = {}, []
    n = len(members)
    for idx, (name, info) in enumerate(sorted(members.items()), 1):
        cc = str(info.get('concept_code', '')).strip()
        ic = get_inner_code(s, cc) if cc else None
        bars = fetch_bars(s, ic) if ic else []
        if len(bars) >= 30:
            cache[name] = {'bars': bars}
        elif name in old and len(old[name].get('bars', [])) >= 30:
            cache[name] = old[name]   # 沿用旧缓存
        else:
            fail.append(name)
        if idx % 25 == 0 or idx == n:
            print('  进度 %d/%d 成功%d 失败%d' % (idx, n, len(cache), len(fail)), flush=True)
    with gzip.open(CACHE, 'wt', encoding='utf-8') as f:
        json.dump(cache, f, ensure_ascii=False)
    print('指数缓存落盘: %s (%d概念)' % (CACHE, len(cache)), flush=True)
    season = calc_seasonality(cache)
    with open(SEASON, 'w', encoding='utf-8') as f:
        json.dump(season, f, ensure_ascii=False, indent=1)
    print('季节性落盘: %s' % SEASON, flush=True)
    # 核对最新日期
    ds = sorted({b['d'] for t, i in cache.items() for b in i['bars'][-10:]})
    print('缓存最新交易日:', ds[-4:], flush=True)
    print('失败%d: %s' % (len(fail), fail[:20]), flush=True)

def refresh_cache():
    """【每日流程调用】联网刷新概念指数缓存+季节性。失败安全：沿用旧缓存，返回是否成功。"""
    try:
        main()
        return True
    except Exception as e:
        print("[概念缓存] 联网刷新失败，沿用旧缓存: %s" % str(e)[:100], file=sys.stderr)
        return False


if __name__ == '__main__':
    main()
