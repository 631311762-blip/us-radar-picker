# -*- coding: utf-8 -*-
"""离线复现推送：用在线拉取的最新行情缓存（kline_cache_1130.json，含11-30）按评分Top6生成正文并推送。"""
import os, sys, json, datetime
HERE=os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
import oya_score as SC
import oya_model as O

FORCE = "--force" in sys.argv
NOPUSH = "--nopush" in sys.argv
base = "2026-11-30"
CACHE_F = os.path.join(HERE, "kline_cache_1130.json")
if os.path.exists(CACHE_F):
    SC.CACHE = json.load(open(CACHE_F, encoding="utf-8"))
    SC.CODES = list(SC.CACHE.keys())
    print(f"使用最新缓存 {CACHE_F}，最新日 {max(z['date'] for b in SC.CACHE.values() if b for z in [b[-1]])}")
# 注入 R 内存缓存，避免 record/render 先缓存了旧 kline_cache
O.R.mark_cache(SC.CACHE, base)

# 1) 离线扫命中票（官方 scan_hits，含5日首推去重）
hits = SC.scan_hits(base)
SC.fill_names([h["code"] for h in hits])
rl=[]
for h in hits:
    b=SC.CACHE[h["code"]]; idx=h["idx"]
    y=dict(h)
    y["day_chg"]=round((b[idx]["last"]/b[idx-1]["last"]-1)*100,2)
    y["score"]=0
    if not y.get("name"): y["name"]=SC.NAME.get(y["code"],y["code"])
    rl.append(y)
r=dict(latpicks=rl, allpicks=rl, base_date=base, universe=len(SC.CACHE),
       blocked=[], lixin_excluded=[], followed=[])

# 2) 评分Top6筛选（写推送台账+对照组）
top6,control=SC.select_from_build(r,topn=6,write_control=True)
r["latpicks"]=top6; r["allpicks"]=top6

# 3) record：把Top6写进 predictions.json（历史回顾数据源）
if not FORCE and False: pass
OY=O
# 调 record 会写 predictions；用 --force 时也写（今天首次以Top6口径记录）
try:
    O.record(r)
    print("record 完成：Top6 已写入 predictions.json")
except Exception as e:
    print("record 异常:",e)

# 3b) 把统一历史库缓存注入 R 内存，供历史回顾段用（否则读到11-21旧kline_cache）
O.R.mark_cache(SC.CACHE, base)

# 4) 组装正文（与 daily_v3 正文一致）
md=[f"> **主升浪 V5·奥雅式突破**｜基准日 **{base}**｜候选池 {len(SC.CACHE)} 只｜评分Top6\n"]
md+=O.render_oya_md(r)
try:
    md+=O.render_follow_md(r, whitelist=SC.push_history_codes())
except Exception as e:
    print("历史段异常:",e)
try:
    md+=O.render_samples_md()
except Exception: pass
md+=["---",
"🧠 **次日买入决策记忆**（买点=提示次日开盘价，命中票次日对照执行）：",
"② 平开/±3%内 + 当日收阳 → **重点买**（5日+3.5%、胜60%）",
"③ 低开>3% 但盘中翻红 → 可买、控仓（+0.5%）；① 高开>3% → 不追、等回踩",
"④ 低开>3% 且续跌 → **回避**（5日-5.6%、胜20%）；⑤ 当日走弱收阴 → 观察",
"止损：跌破买入价-7% 或 从最高收盘回撤-3% 卖出；2日累计<-5%立即走；单票≤1/5仓。"]
try:
    led=json.load(open(SC.LEDGER_F,encoding="utf-8"))
    t1=[x for x in led if x.get("t1_action") and x["t1_action"]!="待D+1"]
    if t1:
        md.append("📒 台账次日决策："+"；".join(
            f"{x.get('name') or x['code']} 缺口{x['t1_gap']:+.1f}%{('收'+x.get('t1_yin_yang',''))}→{x['t1_action']}" for x in t1[-6:]))
except Exception: pass
md.append("统计研究，不构成投资建议。")
body="\n".join(md)
title=f"主升浪V5·奥雅突破 · {base} 评分Top6({len(top6)}只)"
open(os.path.join(HERE,"push_body.md"),"w",encoding="utf-8").write(body)
print("\n===== 正文预览 =====\n")
print(body)
print("\n标题:",title)

# 5) 去重检查
logf=os.path.join(HERE,"push_log.jsonl")
cur=sorted(p["code"] for p in top6)
if not FORCE:
    try:
        for line in open(logf,encoding="utf-8"):
            rec=json.loads(line)
            if rec.get("ok") and rec.get("date")==base and rec.get("picks")==cur:
                print("\n[SKIP] 同清单已推送过；加 --force 强推"); sys.exit(0)
    except: pass

if NOPUSH:
    print("\n[--nopush] 未实际推送"); sys.exit(0)

# 6) 真实推送
import importlib.util
spec=importlib.util.spec_from_file_location("wechat_push", os.path.join(HERE,"wechat_push.py"))
wp=importlib.util.module_from_spec(spec); spec.loader.exec_module(wp)
ok,msg=wp.push(title,body)
print("\n推送结果:",ok,msg)
with open(logf,"a",encoding="utf-8") as fp:
    fp.write(json.dumps(dict(ts=datetime.datetime.now().isoformat(timespec="seconds"),
        date=base,ok=bool(ok),msg=str(msg),picks=cur,topn=6,official=True),ensure_ascii=False)+"\n")
sys.exit(0 if ok else 2)
