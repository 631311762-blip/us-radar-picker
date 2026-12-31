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
_THS_JS = None   # 从 akshare 包内动态定位（Actions 环境路径不同）
_V = None


def _norm_date(s):
    """日期统一 YYYY-MM-DD（2026-12-31 修复：同花顺 v4 返回 20261229 无横杠，
    与 asof='2026-12-30' 字符串比较时会被误判为未来数据而整段滤掉）。"""
    s = str(s or '').strip()[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return s[:4] + '-' + s[4:6] + '-' + s[6:8]
    return s


def _ths_js_path():
    global _THS_JS
    if _THS_JS is None:
        import akshare as _ak
        _THS_JS = os.path.join(os.path.dirname(_ak.__file__), 'data', 'ths.js')
    return _THS_JS


def _v_code():
    """同花顺 v= cookie（懒加载，import 时不联网不依赖 mini_racer）。"""
    global _V
    if _V is None:
        import py_mini_racer
        js = py_mini_racer.MiniRacer()
        js.eval(open(_ths_js_path()).read())
        _V = js.call('v')
    return _V

def sess():
    s = requests.Session()
    s.headers.update({'User-Agent': UA, 'Referer': 'http://q.10jqka.com.cn'})
    return s

def get_inner_code(s, concept_code, retries=3):
    for i in range(retries):
        try:
            r = s.get('https://q.10jqka.com.cn/gn/detail/code/%s/' % concept_code, timeout=10)
            m = re.search(r"clid[^0-9]*(\d+)", r.text)
            if m:
                return m.group(1)
        except Exception:
            pass
        time.sleep(0.5 + i)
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
                        bars.append({'d': _norm_date(f[0]), 'o': float(f[1]), 'h': float(f[2]),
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
    import concurrent.futures as cf
    members = json.load(open(os.path.join(HERE, 'concept_members.json'), encoding='utf-8'))
    old = {}
    try:
        with gzip.open(CACHE, 'rt', encoding='utf-8') as f:
            old = json.load(f)
    except Exception:
        pass
    # inner_code 映射缓存：详情页请求只在映射缺失时发起（Actions 海外网络慢，省 20% 请求）
    IC_FILE = os.path.join(HERE, 'concept_inner_codes.json')
    ic_map = {}
    try:
        ic_map = json.load(open(IC_FILE, encoding='utf-8'))
    except Exception:
        pass
    s = sess()
    _v_code()   # 主线程预热 V8（py_mini_racer 不能在子线程首次初始化，否则 abort）
    # inner_code 映射缓存：详情页请求只在映射缺失时发起（Actions 海外网络慢，省 20% 请求）
    IC_FILE = os.path.join(HERE, 'concept_inner_codes.json')
    ic_map = {}
    try:
        ic_map = json.load(open(IC_FILE, encoding='utf-8'))
    except Exception:
        pass
    need_lookup = [name for name, info in sorted(members.items())
                   if name not in ic_map and str(info.get('concept_code', '')).strip()]
    # 安全阀：单次最多补 150 个映射（详情页限流敏感，防止 Actions 单日超时；余量下次补齐，
    #   缺失映射的概念自动沿用旧缓存，不影响推送主流程）
    if len(need_lookup) > 150:
        need_lookup = need_lookup[:150]
    if need_lookup:
        # 串行抓详情页（同花顺限流敏感，仅映射缺失时一次性补齐，映射文件随仓库提交后日常为0）
        for k, name in enumerate(need_lookup, 1):
            cc = str(members[name].get('concept_code', '')).strip()
            ic = get_inner_code(s, cc)
            if ic:
                ic_map[name] = ic
            if k % 50 == 0 or k == len(need_lookup):
                print('  inner_code 补齐 %d/%d (累计%d)' % (k, len(need_lookup), len(ic_map)), flush=True)
        try:
            json.dump(ic_map, open(IC_FILE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            print('inner_code 映射落盘: %d 个' % len(ic_map), flush=True)
        except Exception:
            pass

    def _one(name):
        ic = ic_map.get(name)
        bars = fetch_bars(s, ic) if ic else []
        if len(bars) >= 30:
            return name, {'bars': bars}, True
        if name in old and len(old[name].get('bars', [])) >= 30:
            return name, old[name], True   # 沿用旧缓存
        return name, None, False

    cache, fail = {}, []
    n = len(members)
    done = 0
    # Actions 海外机房访问同花顺单请求 ~2.5s，8 并发将全量控制在 ~10 分钟内
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for name, data, ok in ex.map(_one, sorted(members.keys())):
            done += 1
            if ok:
                cache[name] = data
            else:
                fail.append(name)
            if done % 50 == 0 or done == n:
                print('  进度 %d/%d 成功%d 失败%d' % (done, n, len(cache), len(fail)), flush=True)
    with gzip.open(CACHE, 'wt', encoding='utf-8') as f:
        json.dump(cache, f, ensure_ascii=False)
    print('指数缓存落盘: %s (%d概念)' % (CACHE, len(cache)), flush=True)
    season = calc_seasonality(cache)
    with open(SEASON, 'w', encoding='utf-8') as f:
        json.dump(season, f, ensure_ascii=False, indent=1)
    print('季节性落盘: %s' % SEASON, flush=True)
    # 核对最新日期（2026-12-31 修复：日期必须先 _norm_date 再排序——
    #   混合格式时字符串排序 '2026-12-31' < '20261223'（'-'<'1'），
    #   ds[-4:] 会显示无横杠旧残留，误导排查方向）
    ds = sorted({_norm_date(b['d']) for t, i in cache.items() for b in i['bars'][-10:]})
    print('缓存最新交易日:', ds[-4:], flush=True)
    _raw = [d for d in ({b['d'] for t, i in cache.items() for b in i['bars'][-10:]})
            if len(str(d)) == 8 and str(d).isdigit()]
    if _raw:
        print('⚠️ %d 个概念仍为无横杠日期(沿用旧缓存残留，fetch未更新): %s' % (len(_raw), _raw[:5]), flush=True)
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
