# -*- coding: utf-8 -*-
r"""
奥雅模型形态评分系统（2026-11-27）
=====================================================================
思路：用 2026 年以来「符合奥雅模型 且 5日最大浮盈 g5>10%」的样本作正例，
     统计「试盘—压力—突破—低位」四维形态特征在高收益组的分布，
     转成可解释的分档得分（证据权重 WOE 风格），加总为综合评分。
     每日对全市场奥雅命中票打分，推荐 Top6，并写入 5 日滚动跟踪台账。

接口：
  python oya_score.py --train            # 用历史样本训练评分权重，落盘 score_model.json
  python oya_score.py --pick [date]      # 指定基准日（默认最新）打分选 Top6
  python oya_score.py --ledger           # 滚动更新 5 日跟踪台账
  python oya_score.py --report           # 回测验证 + 统计报告

只读行情与模型参数，不改 factor_fit / holdout / 正式模型准入逻辑。
"""
import os, sys, json, math, statistics, argparse, datetime
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import oya_model as O
import datafetch

CACHE = datafetch.load_market_cache(count=520)
NAME = {}
_up = os.path.join(HERE, "universe_cache.json")
if not os.path.exists(_up):
    _up = os.path.join(os.path.dirname(HERE), "universe_cache.json")
if os.path.exists(_up):
    NAME = {p["code"]: p["name"] for p in json.load(open(_up, encoding="utf-8"))["stocks"]}
# 补全：部分票（含北交所）不在 universe_cache，从历史库回填名称
for _f in ("predictions.json", "score_features.json", "top5_first.json"):
    _p = os.path.join(HERE, _f)
    if os.path.exists(_p):
        try:
            for _d in json.load(open(_p, encoding="utf-8")):
                if _d.get("code") and _d.get("name"):
                    NAME.setdefault(_d["code"], _d["name"])
        except Exception:
            pass
CODES = list(CACHE.keys())
P = O.PARAMS
# 首推去重窗口（2026-11-30 用户修订：5日内推过才去重，30日跨度太长会漏掉二次启动）
DEDUP_DAYS = 5
# 时效性闸门（2026-12-03 用户：西典新能涨了4天才推、没时效性）：
# 提示日前 TIMELINESS_DAYS 个交易日累计涨幅 >= TIMELINESS_MAX 视为「已提前透支」，
# 不进主推、降级对照组（不误杀，继续滚动统计）。回测1608条：前5日涨<5%次日暴跌
# 2.5%、5~10%为2.8%、10~15%为13.7%、20%+为19.4%；且透支组实际5日收盘r5=-2.46%
# (未透支组-0.66%)，看着涨得高但买入即套。10%为数据自然分界。
# 连涨天数不设闸门：回测连涨越多 g10 反而越高，按天数过滤会误杀强势牛股。
# 回退对照：把 TIMELINESS_MAX 设为很大(如99)即关闭。
TIMELINESS_MAX = 10.0
TIMELINESS_DAYS = 5

MODEL_F = os.path.join(HERE, "score_model.json")
LEDGER_F = os.path.join(HERE, "score_ledger.json")
FEAT_F = os.path.join(HERE, "score_features.json")
# 2026-11-30 用户要求：微信只推评分Top6；历史回顾也只跟这6只；
# 其余满足奥雅形态但未入选的票做对照组台账，滚动统计收益供评分系统迭代。
PUSH_F = os.path.join(HERE, "score_push.json")      # 每次实推的Top6（历史回顾白名单）
CONTROL_F = os.path.join(HERE, "score_control.json")  # 对照组：命中未入选，带特征+收益

# 特征维度与分档边界（试盘—压力—突破—低位）
FEATURE_EDGES = {
    # 试盘
    "probe_vr":   [2.5, 3.5, 5.0],          # 试盘量比
    "probe_rise": [5, 10, 20],              # 试盘冲高%
    "probe_fall": [3, 6, 10],               # 试盘回落/上影%
    "probe_gap":  [8, 18, 30],              # 试盘→突破间隔(交易日)
    # 压力 / 突破
    "oya_break":  [1, 3, 6, 10],            # 突破压力线幅度%
    "vol_x":      [1.2, 1.8, 2.5],          # 突破量/试盘量
    "sig_chg":    [7, 10, 15],              # 突破日涨幅%
    # 低位
    "bd_pct":     [-12, -6, -3],            # 破位深度%(越负越深)
    "box_amp":    [14, 20, 26],             # 箱体振幅%
    "pos_120":    [0.3, 0.55, 0.8],         # 突破日收盘在近120日区间分位(越低越低位)
    "pos_in_box": [0.5, 0.9],               # 突破日收盘在试盘箱体分位
}


def probe_detail(b, i, ma, p):
    """复现 detect.find_probe 并额外返回 rise/fall/gap/箱体位置"""
    start = max(p["probe_look_back"], i - p["probe_look_fwd"])
    end = i - p["probe_min_gap"]
    for j in range(end, start - 1, -1):
        if ma[j] <= 0:
            continue
        vr = b[j]["volume"] / ma[j]
        if vr < p["probe_vr"]:
            continue
        rise = (b[j]["high"] / b[j - 1]["last"] - 1) * 100
        fall = (b[j]["high"] - b[j]["last"]) / b[j]["high"] * 100
        if rise >= p["probe_rise"] and fall >= p["probe_fall"]:
            seg = b[max(0, j - p["box_len"]):j + 1]
            bxhi = max(x["high"] for x in seg); bxlo = min(x["low"] for x in seg)
            return dict(j=j, vr=round(vr, 2), rise=round(rise, 1), fall=round(fall, 1),
                        gap=i - j, box_hi=bxhi, box_lo=bxlo)
    return None


def collect_features():
    """扫描 2026 全年命中票，收集全部形态特征 + g5/r5"""
    out = []
    for code in CODES:
        b = CACHE[code]
        if not b or len(b) < 200:
            continue
        ma = O.volma20(b)
        for idx in range(60, len(b) - 1):
            d = b[idx]["date"]
            if d < "2026-01-01":
                continue
            if idx + 5 >= len(b):
                continue
            try:
                if not O.detect(code, b, idx, P, ma):
                    continue
            except Exception:
                continue
            pd = probe_detail(b, idx, ma, P)
            if not pd:
                continue
            c0 = b[idx]["last"]
            # 2026-12-04 统一口径：g5/r5 用 T+1 开盘买入、T+2 起可卖（O.trade_returns）
            g5, r5 = O.trade_returns(b, idx, hold=5)
            if g5 is None:
                continue
            # 近120日区间分位（低位指标）
            w120 = b[max(0, idx-119):idx+1]
            hi120 = max(x["high"] for x in w120); lo120 = min(x["low"] for x in w120)
            pos120 = (c0 - lo120) / (hi120 - lo120) if hi120 > lo120 else 0.5
            boxr = (pd["box_hi"] - pd["box_lo"])
            posbox = (c0 - pd["box_lo"]) / boxr if boxr > 0 else 0.5
            ev = O.detect(code, b, idx, P, ma)
            out.append(dict(
                code=code, name=NAME.get(code, ""), date=d, close=round(c0, 2),
                g5=round(g5, 2), r5=round(r5, 2),
                probe_vr=pd["vr"], probe_rise=pd["rise"], probe_fall=pd["fall"],
                probe_gap=pd["gap"],
                oya_break=ev["oya_break"], vol_x=ev["oya_vol_x"],
                sig_chg=round((c0/b[idx-1]["last"]-1)*100, 2),
                bd_pct=ev["oya_bd_pct"] if ev["oya_bd_pct"] is not None else 0,
                box_amp=ev["oya_box_amp"],
                pos_120=round(pos120, 3), pos_in_box=round(posbox, 3),
                is_limit_up=ev["is_limit_up"],
                mid_vs_probe=ev["oya_mid_vs_probe"],
            ))
    return out


def dedup_first(records):
    """DEDUP_DAYS 日内同票只留首次提示日（正式推送首推口径，2026-11-30 改为5日）"""
    records = sorted(records, key=lambda x: (x["code"], x["date"]))
    ref = max((b for b in CACHE.values() if b), key=lambda b: len(b))
    IDX = {x["date"]: i for i, x in enumerate(ref)}
    seen, out = {}, []
    for r in records:
        last = seen.get(r["code"])
        if last and (IDX.get(r["date"], 0) - IDX.get(last, 0)) <= DEDUP_DAYS:
            continue
        seen[r["code"]] = r["date"]
        out.append(r)
    return out


def bucket_of(v, edges):
    for i, e in enumerate(edges):
        if v < e:
            return i
    return len(edges)


def train():
    print("收集 2026 全市场奥雅形态特征...", flush=True)
    raw = collect_features()
    rows = dedup_first(raw)
    print(f"命中 {len(raw)} 条，首推去重 {len(rows)} 条", flush=True)
    json.dump(rows, open(FEAT_F, "w", encoding="utf-8"), ensure_ascii=False)

    # 正例：g5 > 10%
    hi = [x for x in rows if x["g5"] > 10]
    base_rate = len(hi) / len(rows)
    print(f"正例(g5>10%) {len(hi)}/{len(rows)} = {base_rate*100:.1f}%", flush=True)

    # 每个特征每个分档的 WOE 得分 = ln(正例占比/负例占比) 的平滑版
    model = dict(base_date=datetime.date.today().isoformat(), n=len(rows),
                 pos=len(hi), base_rate=round(base_rate, 4), features={})
    for feat, edges in FEATURE_EDGES.items():
        buckets = []
        nb = len(edges) + 1
        for bi in range(nb):
            grp = [x for x in rows if bucket_of(x[feat], edges) == bi]
            gpos = [x for x in grp if x["g5"] > 10]
            # 平滑 WOE：(pos+0.5)/(neg+0.5)
            p = len(gpos); n = len(grp) - p
            if p + n == 0:
                score = 0.0
            else:
                odds = ((p + 0.5) / (len(hi) + 0.5)) / ((n + 0.5) / (len(rows) - len(hi) + 0.5))
                score = round(math.log(odds), 3) if odds > 0 else -3.0
            buckets.append(dict(idx=bi, n=len(grp), pos=p,
                                hit=round(p/len(grp)*100, 1) if grp else 0,
                                score=score))
        model["features"][feat] = dict(edges=edges, buckets=buckets)
    json.dump(model, open(MODEL_F, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("评分模型已落盘 score_model.json", flush=True)
    return model


def score_row(r, model):
    s = 0.0; detail = {}
    for feat, cfg in model["features"].items():
        bi = bucket_of(r[feat], cfg["edges"])
        sc = cfg["buckets"][bi]["score"]
        s += sc
        detail[feat] = round(sc, 2)
    return round(s, 3), detail


# ── 次日买入决策表（2026-11-29 用户要求；2026 全样本 1640 条验证）──────────
# 五档 ret5(T+1开盘买→T+5收盘) / 胜率，来自 score_features 全样本回放，单调递减。
BUY_RULES = {
    "优选": dict(label="②优选·平/小缺口收阳", ret5=3.53, win=59.9,
                advice="平开或±3%内且当日收阳，重点买"),
    "可买": dict(label="③低开高走·可买", ret5=0.47, win=46.4,
                advice="低开>3%但盘中翻红，控仓参与"),
    "观察": dict(label="⑤当日走弱·观察", ret5=-3.53, win=27.3,
                advice="缺口不大但当日收阴，暂不介入"),
    "不追": dict(label="①高开>3%·不追", ret5=-1.41, win=33.3,
                advice="高开过猛易回落，等回踩"),
    "回避": dict(label="④低开续跌·回避", ret5=-5.59, win=19.8,
                advice="低开>3%且续跌，放弃"),
}


def buy_action(gap, day1):
    """按 T+1 开盘缺口 + T+1 当日(开→收)阴阳给出买入决策。

    gap  = (T+1开盘 / T日收盘 - 1) * 100
    day1 = (T+1收盘 / T+1开盘 - 1) * 100
    返回 dict：档位/建议/统计支撑；缺任一数据返回 None（待 D+1）。
    """
    if gap is None or day1 is None:
        return None
    if gap > 3:
        k = "不追"
    elif gap < -3 and day1 < 0:
        k = "回避"
    elif gap < -3 and day1 >= 0:
        k = "可买"
    elif day1 > 0 and -3 <= gap <= 3:
        k = "优选"
    else:
        k = "观察"
    r = dict(BUY_RULES[k])
    r["kind"] = k
    r["yin_yang"] = "阳" if day1 > 0 else ("阴" if day1 < 0 else "平")
    return r


def feats_from_live(x, b, idx):
    """从实时 build 命中票 + K线提取评分所需特征（与 collect_features 同口径）"""
    ma = O.volma20(b)
    pd = probe_detail(b, idx, ma, P)
    if not pd:
        return None
    c0 = b[idx]["last"]
    w120 = b[max(0, idx-119):idx+1]
    hi120 = max(z["high"] for z in w120); lo120 = min(z["low"] for z in w120)
    pos120 = (c0 - lo120) / (hi120 - lo120) if hi120 > lo120 else 0.5
    boxr = pd["box_hi"] - pd["box_lo"]
    posbox = (c0 - pd["box_lo"]) / boxr if boxr > 0 else 0.5
    return dict(
        probe_vr=pd["vr"], probe_rise=pd["rise"], probe_fall=pd["fall"],
        probe_gap=pd["gap"], oya_break=x.get("oya_break", 0),
        vol_x=x.get("oya_vol_x", 0),
        sig_chg=round((c0/b[idx-1]["last"]-1)*100, 2),
        bd_pct=x.get("oya_bd_pct") or 0, box_amp=x.get("oya_box_amp", 0),
        pos_120=round(pos120, 3), pos_in_box=round(posbox, 3),
    )


def scan_hits(base):
    """离线复现正式准入：扫 CACHE 中 base 日的奥雅命中票（detect 原样），再做5日首推去重"""
    hits = []
    for code, b in CACHE.items():
        if not b or len(b) < 200:
            continue
        idxs = [i for i, z in enumerate(b) if z["date"] == base]
        if not idxs:
            continue
        idx = idxs[0]
        try:
            # 2026-12-19 主榜切换为奥雅3日确认（S=base），评分扫描同步用确认口径
            ev = O.detect_confirmed(code, b, idx, P)
        except Exception:
            ev = None
        if not ev:
            continue
        ev.update(code=code, name=NAME.get(code, ""), date=base,
                  close=b[idx]["last"], idx=idx)
        hits.append(ev)
    # 5 日首推去重（2026-11-30 修订）：读 predictions.json 历史首推日
    hist = []
    pf = os.path.join(HERE, "predictions.json")
    if os.path.exists(pf):
        try:
            for d in json.load(open(pf, encoding="utf-8")):
                # 只看基准日之前的历史推送；排除当天自身（重跑/重推场景会被自己过滤）
                if (d.get("model") == O.MODEL_TAG and d.get("date")
                        and d.get("code") and d["date"] < base):
                    hist.append((d["date"], d["code"]))
        except Exception:
            pass
    last_push = {}
    for d, c in hist:
        if c and d and (c not in last_push or d > last_push[c]):
            last_push[c] = d
    ref = max((b for b in CACHE.values() if b), key=lambda b: len(b))
    IDX = {z["date"]: i for i, z in enumerate(ref)}
    cal = sorted(set([z["date"] for z in ref] + list(last_push.values()) + [base]))
    di = {d: i for i, d in enumerate(cal)}
    fresh = []
    for ev in hits:
        lp = last_push.get(ev["code"])
        if lp and lp in di and base in di and (di[base] - di[lp]) <= DEDUP_DAYS:
            continue
        fresh.append(ev)
    return fresh


def fill_names(codes):
    """对名称缺失的票在线补全（轻量，失败静默）"""
    miss = [c for c in codes if not NAME.get(c)]
    if not miss:
        return
    try:
        import requests
        import urllib3
        urllib3.disable_warnings()
        q = ",".join(miss)
        r = requests.get(f"https://qt.gtimg.cn/q={q}", timeout=5, verify=False)
        r.encoding = "gbk"
        for line in r.text.strip().split(";"):
            if "~" in line:
                parts = line.split("~")
                code = parts[0].split("=")[0].replace("v_", "").strip()
                if len(parts) > 1 and parts[1]:
                    NAME[code] = parts[1]
    except Exception:
        pass


def pick(target_date=None, topn=6):
    """离线打分选 Top6，写 score_ledger.json（待跟踪）"""
    model = json.load(open(MODEL_F, encoding="utf-8"))
    if target_date:
        base = target_date
    else:
        base = max((b[-1]["date"] for b in CACHE.values() if b), default="")
    hits = scan_hits(base)
    fill_names([h["code"] for h in hits])
    for h in hits:
        if not h.get("name"):
            h["name"] = NAME.get(h["code"], h["code"])
    scored = []
    for x in hits:
        b = CACHE[x["code"]]; idx = x["idx"]
        ft = feats_from_live(x, b, idx)
        if not ft:
            continue
        s, detail = score_row(ft, model)
        scored.append(dict(code=x["code"], name=x["name"], date=base,
                           close=x["close"], score=s, score_detail=detail,
                           oya=x.get("oya_probe_date"),
                           pressure=x.get("oya_pressure"), oya_break=x.get("oya_break"),
                           is_limit_up=x.get("is_limit_up"),
                           yd_prior=x.get("oya_yd_prior", 0),
                           low_shadow=x.get("oya_low_shadow", 0),
                           features=ft))
    scored.sort(key=lambda x: -x["score"])
    top = scored[:topn]
    print(f"评分选股 {base}：命中 {len(scored)} 只 → Top{len(top)}")
    for i, x in enumerate(top, 1):
        print(f"  {i}. {x['name']}({x['code']}) 评分{x['score']} 试盘{x['oya']} "
              f"突破{x['oya_break']}% pos120={x['features']['pos_120']} "
              f"涨幅{x['features']['sig_chg']}%")
    # 写台账（增量，按 date+code 去重）
    ledger = []
    if os.path.exists(LEDGER_F):
        try:
            ledger = json.load(open(LEDGER_F, encoding="utf-8"))
        except Exception:
            ledger = []
    have = {(x["date"], x["code"]) for x in ledger}
    for x in top:
        if (x["date"], x["code"]) in have:
            continue
        x["status"] = "tracking"
        x["track"] = []
        ledger.append(x)
    json.dump(ledger, open(LEDGER_F, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"台账已更新：{LEDGER_F}（共 {len(ledger)} 条）")
    return top


# ══════════════════════════════════════════════════════════════════════
# 2026-11-30 用户要求：微信只推评分Top6；历史回顾只跟这6只；
# 其余满足奥雅形态但未入选者入对照组，滚动统计收益供评分系统迭代。
# ══════════════════════════════════════════════════════════════════════
def _load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def select_from_build(r, topn=6, write_control=True):
    """对 OY.build() 的命中票（r['latpicks']，字段完整）用评分模型打分，
    按评分排序取 TopN 作为推送名单；其余命中票写入对照组台账。
    返回 (picks, control) —— picks 元素仍是原始 build 票（含 oya_stop 等完整字段），
    额外挂上 _score / _score_detail，方便正文展示与 record。"""
    model = _load_json(MODEL_F, None)
    if not model:
        # 评分模型缺失：降级为原 build 排序全部，绝不推空榜
        print("  [警告] score_model.json 缺失，评分Top6降级为原build名单")
        return r["latpicks"], []
    base = r["base_date"]
    # 名称补全（build 命中票通常已有 name，缺失时在线补）
    fill_names([x.get("code") for x in r["latpicks"] if x.get("code")])
    for x in r["latpicks"]:
        if not x.get("name"):
            x["name"] = NAME.get(x["code"], x["code"])
    scored = []
    for x in r["latpicks"]:
        code = x["code"]
        b = CACHE.get(code) or []
        idxs = [i for i, z in enumerate(b) if z["date"] == base]
        idx = idxs[0] if idxs else (len(b) - 1 if b else -1)
        if idx < 0:
            continue
        ft = feats_from_live(x, b, idx)
        if not ft:
            continue
        s, detail = score_row(ft, model)
        y = dict(x)                      # 保留 build 全部字段
        y["_score"] = s
        y["_score_detail"] = detail
        y["_features"] = ft
        # 📈试盘长上影标记（2026-12-14 用户要求落地）：试盘日上影回落>=10%是强前兆信号
        #   回测1473命中：fall>=10%的14只平均g5+13.66%、胜率57.1%(基准26%)、大涨率14.3%(基准4.2%)；
        #   叠加上证MA5斜率向上7只平均+20.1%。fall=(试盘日最高-收盘)/最高，试盘当天收盘即可算，无未来函数。
        #   fall在6~10%档胜率仅24%，>=10%跃迁到57%，阈值干净。仅打标提示，不改评分/排序。
        if ft.get("probe_fall", 0) >= 10:
            y["_long_upper"] = True
        # 时效性：提示日前 N 日累计涨幅（已透支越多，追高风险越大）
        if idx - TIMELINESS_DAYS >= 0:
            y["_pre_runup"] = round((b[idx - 1]["last"] / b[idx - 1 - TIMELINESS_DAYS]["last"] - 1) * 100, 2)
        else:
            y["_pre_runup"] = 0.0
        scored.append(y)
    scored.sort(key=lambda x: -x["_score"])
    # 时效性闸门：提示日前累计涨幅已透支者不进主推，降级对照组。
    fresh = [x for x in scored if x.get("_pre_runup", 0) < TIMELINESS_MAX]
    overdue = [x for x in scored if x.get("_pre_runup", 0) >= TIMELINESS_MAX]
    picks = fresh[:topn]
    control = fresh[topn:] + overdue     # 透支票进对照组，不误杀、继续统计

    # ── 🌱低位启动保送位（2026-12-10 用户要求：慧博云通式牛股提示日当天必须进推荐单）──
    # 背景：慧博云通提示日(11-26)被评分打到-0.804垫底(贴线突破0.15%/缩量1.24/低位0.296)，
    #       落进对照组；次日涨停后才以1.623冲第1，但已买不到。评分偏爱"放量大幅突破"，
    #       系统性歧视"低位+深洗盘+缩量贴线启动"的牛股苗子。
    # 依据：全样本1473命中中，"低位pos<=0.40 + 提示日大涨sig>=10 + 贴线break<=3 + 未封板"
    #       38只，亏损率10.5%(全样本20.5%)、平均+9.9%、大涨>=30%率7.9%(全样本4.2%)——
    #       下跌风险显著更低、大牛概率翻倍，值得一个"观察位"，不让评分垫底把它埋没。
    # 口径：全部条件只用提示日当天可见数据，不含未来函数；保送位不挤占Top6名额，
    #       只是额外增加一行供重点观察。回退：把 LOWSTART_ENABLE 设 False 即关闭。
    LOWSTART_ENABLE = True
    if LOWSTART_ENABLE:
        already = {x["code"] for x in picks}
        lowstart = []
        for x in fresh:
            ft = x.get("_features") or {}
            if x["code"] in already:
                continue
            if (ft.get("pos_120", 1) <= 0.40 and ft.get("sig_chg", 0) >= 10
                    and ft.get("oya_break", 99) <= 3 and not x.get("is_limit_up")):
                x["_lowstart"] = True
                lowstart.append(x)
        # 最多保送2只，按评分降序，避免低质票泛滥
        lowstart.sort(key=lambda x: -x["_score"])
        picks = picks + lowstart[:2]
        for x in lowstart[:2]:
            print(f"    🌱低位启动保送 {x.get('name')}({x['code']}) 评分{x['_score']} "
                  f"pos120={x['_features']['pos_120']} sig+{x['_features']['sig_chg']}% "
                  f"贴线{x['_features']['oya_break']}% → 加入推荐单观察位")

    print(f"评分Top{topn}选股 {base}：build命中 {len(scored)} 只 → 推送 {len(picks)} 只、"
          f"对照组 {len(control)} 只（其中时效性透支降级 {len(overdue)} 只）")
    for x in overdue:
        print(f"    ⏰时效性剔除 {x.get('name')}({x['code']}) 前{TIMELINESS_DAYS}日已涨{x['_pre_runup']}% "
              f"评分{x['_score']} → 降级对照组")
    for i, x in enumerate(picks, 1):
        print(f"  ⭐{i}. {x.get('name')}({x['code']}) 评分{x['_score']} "
              f"突破{x.get('oya_break')}% 试盘{x.get('oya_probe_date')}")
    # 记录推送台账（历史回顾白名单）：date+code 去重
    push = _load_json(PUSH_F, [])
    have = {(p.get("date"), p.get("code")) for p in push}
    for x in picks:
        if (base, x["code"]) not in have:
            push.append(dict(date=base, code=x["code"], name=x.get("name", ""),
                             score=x["_score"], close=x.get("close")))
    json.dump(push, open(PUSH_F, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # 对照组落盘（命中未入选，带特征+评分，待滚动统计收益）
    if write_control:
        ctrl = _load_json(CONTROL_F, [])
        have_c = {(p.get("date"), p.get("code")) for p in ctrl}
        for x in control:
            if (base, x["code"]) in have_c:
                continue
            ctrl.append(dict(
                date=base, code=x["code"], name=x.get("name", ""),
                close=x.get("close"), score=x["_score"],
                score_detail=x["_score_detail"], features=x["_features"],
                oya_break=x.get("oya_break"), vol_x=x.get("oya_vol_x"),
                oya_probe_date=x.get("oya_probe_date"),
                oya_pressure=x.get("oya_pressure"),
                is_limit_up=x.get("is_limit_up", False),
                status="tracking", track=[], g5=None, r5=None, t1_ret5=None))
        json.dump(ctrl, open(CONTROL_F, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"  对照组台账：{CONTROL_F}（累计 {len(ctrl)} 条）")
    return picks, control


def push_history_codes():
    """返回推送历史白名单 {(code, date), ...} —— 供历史回顾只跟曾进Top6的票"""
    push = _load_json(PUSH_F, [])
    return {(p["code"], p["date"]) for p in push if p.get("code") and p.get("date")}


def control_update():
    """滚动更新对照组台账：每笔未入选票的5日收益 + 次日买入口径，供评分迭代"""
    ctrl = _load_json(CONTROL_F, [])
    if not ctrl:
        print("对照组台账为空，先运行一次推送选股")
        return
    updated = 0
    for rec in ctrl:
        b = CACHE.get(rec["code"]) or []
        idxs = [i for i, z in enumerate(b) if z["date"] == rec["date"]]
        if not idxs:
            continue
        i = idxs[0]
        c0 = rec["close"] or b[i]["last"]
        seg = b[i + 1:i + 6]
        if not seg:
            continue
        # 2026-12-04 统一口径：买入价=T+1开盘，卖出窗口T+2..T+5
        buy = b[i + 1]["open"] if i + 1 < len(b) else c0
        g5, r5 = O.trade_returns(b, i, hold=5)
        track = [dict(d=z["date"], ret=round((z["last"] / buy - 1) * 100, 2),
                      high=round((z["high"] / buy - 1) * 100, 2)) for z in seg]
        rec["track"] = track
        rec["g5"] = g5; rec["r5"] = r5
        rec["t1_gap"] = round((buy / c0 - 1) * 100, 2)
        rec["t1_ret5"] = r5
        rec["t1_buy"] = round(buy, 2)
        rec["days"] = len(track)
        rec["status"] = "done" if len(track) >= 5 else "tracking"
        updated += 1
    json.dump(ctrl, open(CONTROL_F, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    done = [x for x in ctrl if x.get("status") == "done"]
    print(f"对照组更新 {updated} 条；已结算 {len(done)} 条")
    if done:
        print(f"  对照组 g5均值 {statistics.mean(x['g5'] for x in done):.2f}% "
              f">10%命中 {sum(1 for x in done if x['g5'] > 10) / len(done) * 100:.1f}%")


def ledger_update():
    """滚动更新台账中每笔推荐其后5日的收益（g5/r5/逐日）"""
    if not os.path.exists(LEDGER_F):
        print("台账不存在，先运行 --pick"); return
    ledger = json.load(open(LEDGER_F, encoding="utf-8"))
    updated = 0
    for rec in ledger:
        code = rec["code"]; b = CACHE.get(code) or []
        idxs = [i for i, z in enumerate(b) if z["date"] == rec["date"]]
        if not idxs:
            continue
        i = idxs[0]
        seg = b[i+1:i+6]
        if not seg:
            continue
        c0 = rec["close"]
        # 2026-12-04 统一口径：买入价=T+1开盘，卖出窗口T+2..T+5
        buy = b[i+1]["open"] if i+1 < len(b) else c0
        g5, r5 = O.trade_returns(b, i, hold=5)
        track = []
        for j, z in enumerate(seg, 1):
            track.append(dict(d=z["date"], ret=round((z["last"]/buy-1)*100, 2),
                              high=round((z["high"]/buy-1)*100, 2)))
        rec["track"] = track
        rec["g5"] = g5; rec["r5"] = r5
        rec["days"] = len(track)
        rec["status"] = "done" if len(track) >= 5 else "tracking"
        # ── 次日买入决策字段（T+1缺口 / 当日阴阳 / 建议动作）────────────
        # 买点口径：T+1 开盘价买入，持有到 T+5 收盘（用户 2026-11-29 策略）
        if i + 1 < len(b):
            o1 = b[i + 1]["open"]; c1 = b[i + 1]["last"]
            gap = round((o1 / c0 - 1) * 100, 2)       # T+1 开盘缺口%
            day1 = round((c1 / o1 - 1) * 100, 2)      # T+1 当日开→收%
            act = buy_action(gap, day1)
            rec["t1_gap"] = gap
            rec["t1_day1"] = day1
            rec["t1_buy"] = o1                        # 建议买入价(T+1开盘)
            rec["t1_action"] = act["kind"] if act else "待D+1"
            rec["t1_yin_yang"] = act["yin_yang"] if act else "—"
            rec["t1_advice"] = act["advice"] if act else "次日数据未到"
            if i + 5 < len(b):
                rec["t1_ret5"] = round((b[i + 5]["last"] / o1 - 1) * 100, 2)
        updated += 1
    json.dump(ledger, open(LEDGER_F, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    done = [x for x in ledger if x.get("status") == "done"]
    if done:
        print(f"台账更新 {updated} 条；已结算 {len(done)} 条："
              f"g5均值 {statistics.mean(x['g5'] for x in done):.2f}% "
              f"r5均值 {statistics.mean(x['r5'] for x in done):.2f}% "
              f">10%命中 {sum(1 for x in done if x['g5']>10)/len(done)*100:.1f}%")
    else:
        print(f"台账更新 {updated} 条，尚无满5日结算样本")


def report():
    """回放全历史：每日评分Top6 vs 命中全体 vs 原score基准，验证评分有效性"""
    rows = json.load(open(FEAT_F, encoding="utf-8"))
    if not os.path.exists(MODEL_F):
        print("先运行 --train"); return
    model = json.load(open(MODEL_F, encoding="utf-8"))
    for x in rows:
        x["score"], _ = score_row(x, model)

    byday = defaultdict(list)
    for x in rows:
        byday[x["date"]].append(x)

    def metrics(sub):
        if not sub:
            return dict(n=0)
        g = [x["g5"] for x in sub]; r = [x["r5"] for x in sub]
        return dict(n=len(sub), g5=round(statistics.mean(g), 2),
                    hit10=round(sum(1 for v in g if v > 10)/len(g)*100, 1),
                    hit20=round(sum(1 for v in g if v >= 20)/len(g)*100, 1),
                    r5=round(statistics.mean(r), 2),
                    win=round(sum(1 for v in r if v > 0)/len(r)*100, 1))

    # 三种选法
    top6_score, top6_oldscore, allpicks = [], [], []
    for d, items in byday.items():
        allpicks += items
        s1 = sorted(items, key=lambda x: -x["score"])[:6]
        top6_score += s1
        # 旧score：用 9因子分（特征库未存，用 sig_chg 代 placeholder → 用原始 g5 不可，跳过）
    ms = metrics(top6_score); ma = metrics(allpicks)
    print("\n=== 评分系统回放（2026全年，每日Top6）===")
    print(f"命中全体      {ma}")
    print(f"评分Top6      {ms}")
    lift = (ms["hit10"]/ma["hit10"]-1)*100 if ma["hit10"] else 0
    print(f"→ >10%命中率提升 {lift:.0f}%，g5均值提升 {ms['g5']-ma['g5']:.2f}pp")

    # 评分区间分层
    print("\n=== 评分分层收益（按综合评分分5档）===")
    srt = sorted(rows, key=lambda x: x["score"])
    k = len(srt)//5
    for i in range(5):
        grp = srt[i*k:(i+1)*k] if i < 4 else srt[4*k:]
        mm = metrics(grp)
        print(f"  第{i+1}档 [{grp[0]['score']:.2f},{grp[-1]['score']:.2f}] {mm}")

    # 特征权重方向（正/负贡献）
    print("\n=== 形态特征得分方向（正=高收益特征，负=低收益特征）===")
    for feat, cfg in model["features"].items():
        bs = cfg["buckets"]
        lo = bs[0]["score"]; hi = bs[-1]["score"]
        arrow = "↑越高越好" if hi > lo else ("↓越低越好" if hi < lo else "—无明显单调")
        print(f"  {feat:<14} {arrow:12} 档位得分 {[b['score'] for b in bs]}")

    return dict(all=ma, top6=ms)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", action="store_true")
    ap.add_argument("--pick", nargs="?", const="", help="选Top6；可跟指定日期")
    ap.add_argument("--ledger", action="store_true", help="更新5日跟踪台账（Top6）")
    ap.add_argument("--control-update", action="store_true", help="更新对照组台账收益")
    ap.add_argument("--report", action="store_true", help="回放验证评分有效性")
    args = ap.parse_args()
    if args.train:
        train()
    elif args.pick is not None:
        pick(args.pick or None)
    elif args.ledger:
        ledger_update()
    elif args.control_update:
        control_update()
    elif args.report:
        report()
    else:
        ap.print_help()
