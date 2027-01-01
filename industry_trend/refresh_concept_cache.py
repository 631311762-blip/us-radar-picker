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

_ERRLOG = []
_T0 = time.time()
_YEAR_DEAD = set()      # 返回404的年份(如跨年初期2027.js尚不存在)，本次运行内不再请求
_STAT = {}              # 状态码计数(排查限流用确证)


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
            except Exception as _e:
                if len(_ERRLOG) < 8:
                    _ERRLOG.append('%s/%s: %s' % (inner_code, yr, str(_e)[:70]))
                time.sleep(1 + i)
        time.sleep(0.02)
    bars.sort(key=lambda b: b['d'])
    return bars

def fetch_bars_merged(s, inner_code, old_bars):
    """增量刷新：只抓最近1~2个年份文件，与旧缓存按日期合并（2027-01-01）。
    同花顺按IP限流：串行4年×375概念太慢(~30min+)且易超时，改为每概念1~2请求。"""
    import datetime as _dt
    yrs = [str(_dt.date.today().year), str(_dt.date.today().year - 1)]
    _old_max = max((_norm_date(b.get('d', '')) for b in old_bars), default='')
    got = {}
    for yr in yrs:
        if yr in _YEAR_DEAD:
            continue
        for i in range(2):
            try:
                r = s.get('https://d.10jqka.com.cn/v4/line/bk_%s/01/%s.js' % (inner_code, yr),
                          headers={'Host': 'd.10jqka.com.cn', 'Cookie': 'v=%s' % _v_code()}, timeout=10)
                t = r.text
                _STAT[r.status_code] = _STAT.get(r.status_code, 0) + 1
                if r.status_code == 404:
                    _YEAR_DEAD.add(yr); break
                if r.status_code in (403, 429):
                    # 配额限流：退避后重试(实测单IP约10次连发后被封)；总时长>35分钟放弃重试走旧缓存
                    if time.time() - _T0 > 2100:
                        break
                    time.sleep(12 + i * 8); continue
                if r.status_code != 200 or '{' not in t:
                    break
                from akshare.utils import jsonish
                d = jsonish.loads(t[t.find('{'):-1])
                for x in d['data'].split(';'):
                    f = x.split(',')
                    if len(f) < 6:
                        continue
                    got[_norm_date(f[0])] = {'d': _norm_date(f[0]), 'o': float(f[1]), 'h': float(f[2]),
                                             'l': float(f[3]), 'c': float(f[4]),
                                             'v': float(f[5]) if f[5] else 0.0}
                break
            except Exception as _e:
                if len(_ERRLOG) < 8:
                    _ERRLOG.append('%s/%s: %s' % (inner_code, yr, str(_e)[:70]))
                time.sleep(0.8 + i)
        if got:
            # 已覆盖旧缓存末端（无缺口）即可停；否则继续抓上一年补齐
            if _old_max and min(got) <= _old_max:
                break
    if not got:
        return []
    if len(old_bars) < 30:      # 无旧缓存 → 退回全量抓取
        return fetch_bars(s, inner_code) or sorted(got.values(), key=lambda b: b['d'])
    merged = {_norm_date(b['d']): dict(b, d=_norm_date(b['d'])) for b in old_bars}
    merged.update(got)
    return sorted(merged.values(), key=lambda b: b['d'])



# ================= 东财概念板块（备用/主力增量源，2027-01-01）=================
# 同花顺 v4 接口按 IP 限流（实测 3 秒/次 45/45 通过，但生产长跑 ~65/375 后被 403 封禁，
# 配额恢复慢）。东财 push2his 接口在 Actions 环境稳定可达 → 作为增量刷新主源：
# 按「概念名精确匹配」拿 EM 板块K线，取与旧缓存的最后一个重叠日做价格/量比例缩放（保持同尺度），
# 只追加旧缓存末日之后的新K线；匹配不到或拉取失败再退回同花顺（慢速串行）。
def _em_norm(nm):
    import unicodedata
    x = unicodedata.normalize('NFKC', str(nm or '')).strip().replace(' ', '')
    return x

def fetch_em_map():
    """东财概念板块列表 → {规范化名: BK代码}。失败返回 {}。"""
    import requests as _rq
    m = {}
    try:
        for pn in range(1, 8):      # pz=100 分页(pz=800 会返回非JSON)
            r = _rq.get('https://push2.eastmoney.com/api/qt/clist/get',
                        params={'pn': pn, 'pz': 100, 'po': 1, 'np': 1, 'fltt': 2, 'invt': 2,
                                'fid': 'f3', 'fs': 'm:90+t:3', 'fields': 'f12,f14'},
                        headers={'User-Agent': UA}, timeout=15)
            data = (r.json() or {}).get('data') or {}
            diff = data.get('diff') or []
            if not diff:
                break
            for it in diff:
                nm = _em_norm(it.get('f14'))
                if nm and it.get('f12'):
                    m[nm] = it.get('f12')
            if pn * 100 >= (data.get('total') or 0):
                break
        return m
    except Exception as _e:
        print('[em] 概念板块列表失败: %s' % (str(_e)[:80] or repr(_e)[:80]), flush=True)
        return m

def em_extend(old_bars, bk):
    """用东财板块K线把旧缓存向后续接（重叠日比例缩放）。返回新 bars 或 None。"""
    import datetime as _dt, requests as _rq
    if not old_bars:
        return None
    last = _norm_date(old_bars[-1].get('d', ''))
    try:
        beg = (_dt.datetime.strptime(last, '%Y-%m-%d') - _dt.timedelta(days=25)).strftime('%Y%m%d')
    except Exception:
        beg = '20240101'
    try:
        r = _rq.get('https://push2his.eastmoney.com/api/qt/stock/kline/get',
                    params={'secid': '90.' + bk, 'fields1': 'f1',
                            'fields2': 'f51,f52,f53,f54,f55,f56',
                            'klt': 101, 'fqt': 0, 'beg': beg, 'end': '20500101'},
                    headers={'User-Agent': UA}, timeout=15)
        kl = ((r.json() or {}).get('data') or {}).get('klines') or []
        em = {}
        for line in kl:
            f = line.split(',')
            if len(f) < 6:
                continue
            em[str(f[0])[:10]] = {'o': float(f[1]), 'c': float(f[2]), 'h': float(f[3]),
                                  'l': float(f[4]), 'v': float(f[5])}
        if not em:
            return None
        fp = fv = None
        for b in reversed(old_bars[-12:]):
            d = _norm_date(b.get('d', ''))
            e = em.get(d)
            if e and e['c'] > 0 and e['v'] > 0 and float(b.get('c') or 0) > 0:
                fp = float(b['c']) / e['c']
                fv = float(b.get('v') or 0) / e['v'] if float(b.get('v') or 0) > 0 else None
                break
        if fp is None:
            return None
        out = list(old_bars)
        for d in sorted(em):
            if d <= last:
                continue
            e = em[d]
            out.append({'d': d, 'o': round(e['o'] * fp, 3), 'h': round(e['h'] * fp, 3),
                        'l': round(e['l'] * fp, 3), 'c': round(e['c'] * fp, 3),
                        'v': round(e['v'] * fv, 2) if fv else 0.0})
        if len(out) == len(old_bars):
            return None
        return out
    except Exception:
        return None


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

    def _last(bars):
        return _norm_date(bars[-1].get('d', '')) if bars else ''

    def _old_norm(name):
        # 沿用旧缓存时把日期也规范化（清掉无横杠旧残留）
        o = old.get(name)
        if not o:
            return None
        for b in (o.get('bars') or []):
            b['d'] = _norm_date(b.get('d', ''))
        return o

    # 【2027-01-01 主力增量源=东财】同花顺按 IP 限流（实测长跑 ~65/375 后被 403，配额恢复慢），
    #   东财 push2his 稳定可达：按概念名匹配 BK 板块 → 重叠日缩放拼接追加新K线；匹配不到/无更新才走同花顺。
    em_map = fetch_em_map()
    print('东财概念板块映射: %d 个' % len(em_map), flush=True)

    cache, fail, stale_fb = {}, [], 0
    fetched_last = {}
    _src = {'em': 0, 'ths': 0}
    n = len(members)
    done = 0
    _pace = float(os.environ.get('CONCEPT_REFRESH_PACE') or 3.0)  # 同花顺节流(仅兜底路径用)
    for name in sorted(members.keys()):
        done += 1
        old_bars = ((old.get(name) or {}).get('bars')) or []
        bars, src = None, None
        bk = em_map.get(_em_norm(name))
        if bk and old_bars:
            nb = em_extend(old_bars, bk)
            if nb and len(nb) >= 30 and _last(nb) > _last(old_bars):
                bars, src = nb, 'em'
            time.sleep(0.05)
        if bars is None:
            ic = ic_map.get(name)
            if ic:
                tb = fetch_bars_merged(s, ic, old_bars)
                if len(tb) >= 30:
                    bars, src = tb, 'ths'
                time.sleep(_pace)
        if bars is not None:
            cache[name] = {'bars': bars}
            fetched_last[name] = _last(bars)
            _src[src] += 1
        elif len(old_bars) >= 30:
            cache[name] = _old_norm(name)     # 沿用旧缓存（不算真更新！）
            stale_fb += 1
        else:
            fail.append(name)
        if done % 50 == 0 or done == n:
            print('  进度 %d/%d 东财%d 同花顺%d 沿用旧缓存%d 失败%d' % (
                done, n, _src['em'], _src['ths'], stale_fb, len(fail)), flush=True)

    # 拿到陈旧/未更新结果的，再统一用东财补一次
    if fetched_last:
        _max = max(fetched_last.values())
        _lag = [nm for nm, d in fetched_last.items() if d < _max]
        if _lag:
            print('  ⚠️ %d 个概念未达最新(%s)，东财二次补齐…' % (len(_lag), _max), flush=True)
            for nm in _lag:
                bk = em_map.get(_em_norm(nm))
                if not bk:
                    continue
                nb = em_extend(cache[nm]['bars'], bk)
                if nb and _last(nb) > fetched_last.get(nm, ''):
                    cache[nm] = {'bars': nb}
                    fetched_last[nm] = _last(nb)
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
    from collections import Counter as _C
    _ends = _C(_norm_date((i.get('bars') or [{}])[-1].get('d', '')) for i in cache.values())
    _mode_end = _ends.most_common(1)[0][0] if _ends else ''
    print('缓存末日期众数: %s（分布前5: %s）' % (_mode_end, _ends.most_common(5)), flush=True)
    if fetched_last:
        _mx = max(fetched_last.values())
        _lag_final = [nm for nm, d in fetched_last.items() if d < _mx]
        print('刷新真相: 真更新至%s %d个(东财%d/同花顺%d) / 沿用旧缓存%d个 / 落后(<%s)%d个 / 失败%d个' % (
            _mx, sum(1 for d in fetched_last.values() if d == _mx), _src['em'], _src['ths'],
            stale_fb, _mx, len(_lag_final), len(fail)), flush=True)
        if _lag_final[:5]:
            print('  落后样例: %s' % _lag_final[:5], flush=True)
    print('失败%d: %s' % (len(fail), fail[:20]), flush=True)
    print('HTTP状态码计数: %s（404年份跳过: %s）' % (_STAT, sorted(_YEAR_DEAD)), flush=True)
    if _ERRLOG:
        print('抓取错误样例: %s' % _ERRLOG[:4], flush=True)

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
