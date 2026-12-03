# -*- coding: utf-8 -*-
r"""
命中后「跳空低开」后2日收益与准确率回测（2026年起）
起因：飞利信 2026-11-27 命中(v5-oya)，T+2=12-01 跳空低开-2.38%(开4.11/前收4.21)，
      当日-6.18%，次日12-02 反包+20%。用户问：命中后跳空低开，后2日收益/准确率如何。

口径：
- 命中日 T：O.detect 命中日（当前模型参数）
- 观察窗口：T+1 ~ T+5（对应微信5日跟踪窗口）
- 跳空低开 D：窗口内首次「开盘/前收-1 <= 阈值」的交易日
- 后2日收益（两种买入口径）：
    A) D日开盘买入 → D+2收盘卖出： (b[D+2].close / b[D].open - 1)*100
    B) D日收盘买入 → D+2收盘卖出： (b[D+2].close / b[D].close - 1)*100
- 准确率：收益>0 的占比
- 对照组：窗口内从未跳空低开的命中票，T+1开盘买→T+3收盘(等价2日持有)
用法：python backtest_gapdown.py
"""
import os, sys, json, statistics, time, urllib.request, ssl
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import oya_model as O
import datafetch

CACHE = datafetch.load_market_cache(count=520)

# ── 补12-03在线快照（共享库只到12-02，飞利信后2日需12-03）────────────
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
TARGET = "2026-12-03"
def _qt_batch(codes):
    req = urllib.request.Request("https://qt.gtimg.cn/q=" + ",".join(codes),
                                 headers={"User-Agent": "Mozilla/5.0"})
    t = urllib.request.urlopen(req, timeout=15, context=ctx).read().decode("gbk", "ignore")
    out = {}
    for line in t.split(";"):
        if "~" not in line: continue
        p = line.split("~")
        code = p[0].split("=")[0].replace("v_", "").strip()
        try:
            if not p[30].startswith("20261203"): continue
            close, prev, op = float(p[3]), float(p[4]), float(p[5])
            vol, high, low = float(p[6]), float(p[33]), float(p[34])
            if close <= 0: continue
            out[code] = dict(date=TARGET, open=op, last=close, high=high, low=low, volume=vol)
        except Exception:
            pass
    return out

def append_1203():
    codes = [c for c, b in CACHE.items() if b and b[-1]["date"] < TARGET]
    bars = {}; B = 80
    for i in range(0, len(codes), B):
        batch = codes[i:i + B]
        for attempt in range(2):
            try:
                bars.update(_qt_batch(batch)); break
            except Exception:
                time.sleep(0.4 * (attempt + 1))
        time.sleep(0.03)
    n = 0
    for code in bars:
        b = CACHE.get(code)
        if b and b[-1]["date"] < TARGET:
            b.append(bars[code]); n += 1
    print(f"补{TARGET}在线快照 {n} 只", flush=True)

append_1203()
NAME = {}
for f in ("predictions.json", "score_features.json", "top5_first.json"):
    p = os.path.join(HERE, f)
    if os.path.exists(p):
        for d in json.load(open(p, encoding="utf-8")):
            if d.get("code") and d.get("name"): NAME.setdefault(d["code"], d["name"])

WIN = 5          # 命中后观察窗口（交易日）
HOLD = 2         # 低开后持有天数
THRESHOLDS = [-1.0, -2.0, -3.0]   # 跳空低开阈值（开盘相对前收）

def dedup(records):
    records = sorted(records, key=lambda x: (x["code"], x["date"]))
    ref = max((b for b in CACHE.values() if b), key=lambda b: len(b))
    IDX = {z["date"]: i for i, z in enumerate(ref)}
    seen, out = {}, []
    for r in records:
        last = seen.get(r["code"])
        if last and (IDX.get(r["date"], 0) - IDX.get(last, 0)) <= 5:   # 5日去重
            continue
        seen[r["code"]] = r["date"]; out.append(r)
    return out

def scan_hits():
    """扫2026年全部奥雅命中日（未去重，保留每个命中事件）"""
    hits = []
    for code, b in CACHE.items():
        if not b or len(b) < 200: continue
        ma = O.volma20(b)
        for i in range(60, len(b) - 1):
            d = b[i]["date"]
            if d < "2026-01-01": continue
            try: ev = O.detect(code, b, i, O.PARAMS, ma)
            except: ev = None
            if ev: hits.append(dict(code=code, name=NAME.get(code, ""), date=d, idx=i))
    return hits

def evaluate(hits, th):
    """对给定低开阈值，统计命中后跳空低开样本的后2日收益"""
    gap_rows, nogap_rows = [], []
    for h in hits:
        b = CACHE[h["code"]]; i = h["idx"]
        # 窗口内找首次跳空低开
        d_day = None
        for j in range(i + 1, min(i + 1 + WIN, len(b))):
            gap = (b[j]["open"] / b[j - 1]["last"] - 1) * 100
            if gap <= th:
                d_day = j; break
        if d_day is not None:
            if d_day + HOLD >= len(b): continue
            rA = (b[d_day + HOLD]["last"] / b[d_day]["open"] - 1) * 100
            rB = (b[d_day + HOLD]["last"] / b[d_day]["last"] - 1) * 100
            gap = (b[d_day]["open"] / b[d_day - 1]["last"] - 1) * 100
            gap_rows.append(dict(code=h["code"], name=h["name"], hit=h["date"],
                                 gap_date=b[d_day]["date"], gap=round(gap, 2),
                                 lag=d_day - i, rA=round(rA, 2), rB=round(rB, 2)))
        else:
            # 对照：窗口完整且无低开，T+1开盘买→T+1+2收盘（等价2日）
            if i + 1 + HOLD < len(b):
                c = (b[i + 1 + HOLD]["last"] / b[i + 1]["open"] - 1) * 100
                nogap_rows.append(dict(code=h["code"], name=h["name"], hit=h["date"], r=c))
    return gap_rows, nogap_rows

def stat(vals, label):
    if not vals: return None
    return dict(label=label, n=len(vals),
                avg=round(statistics.mean(vals), 2),
                med=round(statistics.median(vals), 2),
                acc=round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1))

print("扫描2026年奥雅命中...", flush=True)
hits = dedup(scan_hits())
print(f"命中事件(5日去重后) {len(hits)} 个", flush=True)

print("\n" + "=" * 78)
print("命中后跳空低开 → 后2日收益与准确率（2026年起）")
print("=" * 78)
for th in THRESHOLDS:
    gap_rows, nogap_rows = evaluate(hits, th)
    sA = stat([x["rA"] for x in gap_rows], "低开日开盘买")
    sB = stat([x["rB"] for x in gap_rows], "低开日收盘买")
    sC = stat([x["r"] for x in nogap_rows], "对照(无低开,T+1开盘买)")
    print(f"\n【低开阈值 ≤ {th}%】跳空低开样本 {len(gap_rows)} 个 / 无低开对照 {len(nogap_rows)} 个")
    for s in (sA, sB, sC):
        if s:
            print(f"  {s['label']:<18} n={s['n']:4d}  平均{s['avg']:+6.2f}%  中位{s['med']:+6.2f}%  准确率{s['acc']:5.1f}%")
    # 按滞后日分布
    from collections import Counter
    lagc = Counter(x["lag"] for x in gap_rows)
    print("  低开发生滞后(命中后第几日):", dict(sorted(lagc.items())))
    if th == -2.0:
        json.dump(gap_rows, open(os.path.join(HERE, "gapdown_samples.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

# 飞利信单独定位
print("\n=== 飞利信样本(阈值≤-2%) ===")
gap2, _ = evaluate(hits, -2.0)
for x in gap2:
    if x["code"] == "sz300287":
        print(f"  {x['name']} 命中{x['hit']} → 低开{x['gap_date']}({x['gap']}%,命中后第{x['lag']}日) "
              f"开盘买2日{x['rA']:+.2f}% 收盘买2日{x['rB']:+.2f}%")
