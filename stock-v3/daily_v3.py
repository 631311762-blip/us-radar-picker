# -*- coding: utf-8 -*-
r"""
主升浪 V5「奥雅3日确认」· 每日收盘后自动跑【回溯 → 进化 → 选股 → 推送】

2026-12-19 策略升级（用户：旧单日奥雅不达实盘标准）：T日奥雅形态 → 观察 T+1~T+3
开盘跳空/上下影线/成交量/振幅，T+3 收盘按五分支确认后生成新提示日 S=T+3，
S+1 开盘买、S+3 收盘卖（扣费0.16%）；全样本六项实盘门槛全部达标，黄金样本 3/3。
================================================================================
2026-11-18 用户授权：禁改文件约束解除，主榜由 v3.1 切换为「奥雅最优」模型
（oya_model.py，试盘→破位→盘中放量突破；旧 v3.1 降为参照观察）。

执行顺序很关键，闭环才成立：
  ① feedback.run()  回溯昨日推荐 → 结算到期样本 → 因子归因 → 条件更新权重
  ② 重载模型模块（若权重已更新，必须重新读取 factor_fit.json）
  ③ oya_model.build() 用奥雅形态准入 + 当天最新权重打分选股（旧v3.1作参照）
  ④ oya_model.record() 记录今日推荐（含形态证据，供日后归因）
  ⑤ 推送微信（2026-11-18 起）：今日奥雅主榜样本 + 历史推荐持续表现
                    其余（旧模型参照/昨日跟踪/首日观察榜/影子假设/模型复盘/剔除名单）
                    仅内部计算与记账，不再进微信正文

用法：
  python daily_v3.py                # 完整跑（全量输出当日合格信号）
  python daily_v3.py --nopush       # 只跑不推
  python daily_v3.py --noevolve     # 跳过进化，只用现权重选股
  python daily_v3.py --legacy       # 额外跑旧 v3.1 作为参照（默认用同池轻量参照）
"""
import os, sys, json, datetime, importlib.util, importlib

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

# 推送实现：本地有 wechat-push 技能就用它；云端沙箱没有该路径时，
# 回落到同目录的 wechat_push.py（读 sckey.txt 或环境变量 SERVERCHAN_SENDKEY）。
_LSKILL = r"C:\Users\zhangjh\.workbuddy\skills\wechat-push\scripts\push.py"
PUSH = _LSKILL if os.path.exists(_LSKILL) else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "wechat_push.py")


def market_timing_md(base_date=None):
    """大盘择时提示（2026-12-13 用户要求落地）：上证指数5日线【5日斜率】决定奥雅胜率。
    回测1473个奥雅样本：斜率>0.2%胜率~42-46%、均值转正；斜率<-0.2%胜率仅35-37%、均值亏1.9-2.5%。
    斜率=今日MA5相对5天前MA5的涨跌%，比日环比更代表趋势(日环比差异不显著)。
    取数失败静默返回[]，绝不影响推送主流程。"""
    try:
        import datafetch as _DF
        bars = _DF._kline_sina("sh000001", days=120)
        if not bars or len(bars) < 12:
            return []
        cl = [b["last"] for b in bars]
        # 以 base_date 对齐（取==基准日那根），绝不能用未来数据冒充历史：
        # 若基准日不在K线覆盖范围内（新浪仅60根≈3个月），静默返回空。
        if base_date:
            idxs = [i for i, b in enumerate(bars) if b["date"] == base_date]
            if not idxs:
                return []
            end = idxs[0]
        else:
            end = len(bars) - 1
        if end < 10:
            return []
        def ma5(i):
            return sum(cl[i - 4:i + 1]) / 5 if i >= 4 else None
        m_now, m_ago = ma5(end), ma5(end - 5)
        if m_now is None or m_ago is None or m_ago <= 0:
            return []
        slope = (m_now / m_ago - 1) * 100
        close = cl[end]
        d = bars[end]["date"]
        if slope > 1.0:
            lvl, act = "🔴急涨(胜率45.6%/均+1.75%)", "重点进攻，胜率与收益唯一双正档"
        elif slope > 0.2:
            lvl, act = "🟠缓涨(胜率41.7%)", "正常做，可持仓"
        elif slope > -0.2:
            lvl, act = "⚪走平(胜率38.9%/均-1.9%)", "谨慎，快进快出"
        elif slope > -1.0:
            lvl, act = "🟢缓跌(胜率35.0%/均-2.5%)", "降仓或只做超短"
        else:
            lvl, act = "🟢急跌(胜率37.1%/均-1.6%)", "超跌反弹可试，仍以防守为主"
        return [f"🌡️ **大盘择时**｜上证 {d} 收{close:.0f} MA5五日斜率 **{slope:+.2f}%** → {lvl}：{act}\n"]
    except Exception as e:
        print("  [警告] 大盘择时提示生成失败(不影响推送):", e)
        return []


def _resonance_mark(code):
    """行业共振标签：读 industry_trend/state/strong_codes.json，失败静默返回空。"""
    try:
        _repo = os.path.dirname(HERE)
        _p = os.path.join(_repo, "industry_trend", "state", "strong_codes.json")
        _d = json.load(open(_p, encoding="utf-8"))
        _c = "".join(ch for ch in str(code) if ch.isdigit())[-6:]
        _m = _d.get("code2theme", {}).get(_c)
        return " 🔥行业共振(%s)" % _m["theme"] if _m and _m.get("theme") else ""
    except Exception:
        return ""


def fmt(row, board_show=True):
    arrow = "+" if row["day_chg"] >= 0 else ""
    bd = f"[{row.get('board', '-')}]" if board_show else ""
    # 展示标签：「试盘→回踩60日线→十字星」形态。
    # 12.6 万样本检验：该形态 0.43× 随机（p=0.047，显著低于随机），故【不参与排序】，
    # 标签措辞必须中性偏警示，避免被当成买入信号。
    tag = ""
    if row.get("probe_recent") and row.get("ma60_touch") and row.get("doji"):
        tag = "　🔍回踩60线(形态对照·非信号)"
    # 启动天数标签：dsc = 距【本波最早一次放量突破】（涨≥5%且量>2倍）的交易日数。
    # 2026-11-04 修正：旧口径取"最近一次"放量日，启动后再放量大阳会把起涨日重置，
    # 出现「涨停2天后首推却标启动当日」的误导。现在 dsc=0 表示突破当天，
    # dsc=N 表示突破发生在 N 个交易日前（本波已走到第 N+1 天）。
    # 追高提示：launch_gain = 现价相对起涨日前收盘的累计涨幅，≥20% 明示追高风险。
    d = row.get("dsc", 99)
    g = row.get("launch_gain")
    if d == 0:
        fresh = "　·启动当日(第1天)"
    elif d <= 10:
        fresh = f"　·启动第{d + 1}天"
    elif d < 99:
        fresh = f"　·启动第{d + 1}天⚠⚠(偏晚)"
    else:
        fresh = "　·未放量启动"
    if g is not None and d <= 10:
        fresh += f"　·距起涨累计{g:+.1f}%" + ("⚠追高风险" if g >= 20 else "")
    # 选入跟踪标签：该票首次被模型选入推荐至今的交易日数（用户 2026-11-04 要求）
    s = row.get("since") or {}
    if s.get("fresh"):
        fresh += f"　·选入第1日(今日新选入)"
    elif s:
        fresh += f"　·选入第{s.get('days','?')}日(自{s.get('first','?')}首推)"
    rm = _resonance_mark(row['code'])
    return (f"**{row['name']}**{bd} `{row['code']}` 分{row['score']:.0f}{tag}{rm}{fresh}  \n"
            f"　收 {row['close']}　当日 {arrow}{row['day_chg']:.2f}%　"
            f"5日 {arrow}{row['chg5']:.1f}%　10日 {arrow}{row['chg10']:.1f}%  \n"
            f"　[行情](https://gu.qq.com/{row['code']})｜"
            f"{row.get('firm', '').replace('会计师事务所', '')}")


def main():
    # 云端备份：模型代码 + 状态文件回传资料库（用户 2026-11-05 要求：
    # 每天的产出上云，聊天记录/沙箱丢了也能恢复最新模型并回溯历史）
    def _cloud_backup(r):
        try:
            import cloud_backup
            cloud_backup.main(base_date=r.get("base_date", ""))
        except Exception as e:
            print("[警告] 云端备份失败（不影响本地状态与推送）：", e)

    push = True
    evolve = True
    args = sys.argv[1:]
    if "--nopush" in args:
        push = False
    if "--noevolve" in args:
        evolve = False

    # ── ① 回溯与进化（在选股之前：让今天的选股用上最新权重）
    fb = dict(ok=False, changed=False, msg=[], track=[], last_date="", att=None,
              evo=None, hold_stats=None, n_new=0)
    if evolve:
        try:
            import feedback
            print("=" * 78)
            print("【第一步】回溯昨日推荐 → 结算 → 归因 → 进化模型")
            print("=" * 78)
            fb = feedback.run()
            for m in fb.get("msg", []):
                print("  ·", m)
            if fb.get("changed"):
                print("  ⚙️ 权重已更新，重新加载模型模块")
        except Exception as e:
            print("  [警告] 回溯环节异常，继续用现权重选股：", e)

    # ── ②③ 加载奥雅模型并选股（失败必须中止，绝不推空榜——2026-11-02 空榜事故的教训）
    try:
        import oya_model as OY
        import model2 as M
        if fb.get("changed"):
            importlib.reload(OY)         # 关键：重新读取 factor_fit.json 的新权重
        ver = json.load(open(os.path.join(HERE, "factor_fit.json"),
                             encoding="utf-8")).get("ver", "v3.1")
        print("\n" + "=" * 78)
        print(f"【第二步】奥雅3日确认准入 + {ver} 权重打分选股")
        print("=" * 78)
        r = OY.build()

        # ── ②a 评分Top6筛选（2026-11-30 用户要求：微信只推评分最高的6只）──
        #    对 build 全部命中票用 11 维形态评分排序，取 Top6 覆盖 latpicks；
        #    其余命中票写入对照组台账 score_control.json 滚动统计，供评分迭代。
        try:
            import oya_score as SC
            _top6, _control = SC.select_from_build(r, topn=6)
            r["latpicks"] = _top6          # 后续 record/正文/历史回顾都用这6只
            r["allpicks"] = _top6
            r["_control_n"] = len(_control)
        except Exception as e:
            print("  [警告] 评分Top6筛选异常，本次沿用build全名单：", e)

        # ── ②③b 推送前最终硬闸门（2026-11-13 用户：「立信审计票不该推送给我」）
        #    无条件生效：只要流水线共同前置层产出的 lixin_exclude.json 存在，
        #    主榜里出现名单内个股就直接 ABORT —— 不 record、不推送、不污染台账。
        try:
            import lixin_gate
            if lixin_gate.guard_enabled() and lixin_gate.list_loaded():
                bad = lixin_gate.main_picks_hit(r["latpicks"])
                if bad:
                    _info = lixin_gate.info()
                    raise RuntimeError(
                        "主榜含流水线立信排除集内个股，拒绝记录与推送："
                        + "、".join(f"{p['name']}({p['code']})" for p in bad)
                        + f"（排除集 {_info['n']} 只，更新于 {_info['updated']}）")
        except RuntimeError:
            raise
        except Exception as e:
            print("  [警告] 推送前立信终检异常（不影响主流程）：", e)

        OY.show = getattr(OY, "show", None)
        if OY.show:
            OY.show(r)
        else:
            for p in r["latpicks"]:
                print(f"  主推 {p['name']} {p['code']} 分{p['score']}")
        if "--norecord" not in sys.argv:   # 调试用：跳过预测记录写入，不污染结算口径
            OY.record(r)
    except Exception as e:
        print(f"\n[ABORT] 选股环节失败，本次不推送：{e}")
        with open(os.path.join(HERE, "push_log.jsonl"), "a", encoding="utf-8") as fp:
            fp.write(json.dumps(
                dict(ts=datetime.datetime.now().isoformat(timespec="seconds"),
                     date=datetime.date.today().isoformat(), ok=False,
                     msg=f"ABORT: {e}"), ensure_ascii=False) + "\n")
        sys.exit(3)

    picks, latpicks = r["allpicks"], r["latpicks"]

    # ── ④b 影子假设跟踪（H1）：只记录/结算/评估，不改任何模型文件（2026-11-08 挂观察名单）
    sh = dict(msg=[], md=[])
    try:
        import shadow
        print("\n" + "=" * 78)
        print("【影子环节】H1 假设跟踪：记录 → 结算 → 闸门评估")
        print("=" * 78)
        sh = shadow.run()
        for m in sh.get("msg", []):
            print("  ·", m)
    except Exception as e:
        print("  [警告] 影子跟踪异常，不影响主流程：", e)

    # ── ④c 影子假设跟踪（H2）：涨停基因因子降权 A/B 对照（2026-11-18 用户要求走影子试验）
    #    与主榜同池同口径，只记不推不改；两组各自结算满60条才裁定。独立于 H1。
    sh2 = dict(msg=[], md=[])
    try:
        import shadow_h2
        print("\n" + "=" * 78)
        print("【影子环节】H2 假设跟踪：记录 → 结算 → 闸门评估")
        print("=" * 78)
        sh2 = shadow_h2.run()
        for m in sh2.get("msg", []):
            print("  ·", m)
    except Exception as e:
        print("  [警告] H2 影子跟踪异常，不影响主流程：", e)
    blocked, seen = [], set()
    for b in r["blocked"]:
        if b["code"] in seen:
            continue
        seen.add(b["code"])
        blocked.append(b)
    cyb = r.get("cybpicks", [])
    logf = os.path.join(HERE, "push_log.jsonl")

    # ── ⑤ 推送前置校验（2026-11-02 空榜事故的教训：数据源断裂时照样"推送成功"，
    #    浪费 Server酱 额度）。V5 奥雅：主榜当天无形态命中是合法结果（宁缺勿滥），
    #    但若候选池本身异常（build 已抛错中止）则不推送——build 的成功即代表数据正常。
    if r.get("universe", 0) < 1000:
        print("\n[FAIL] 候选池异常（<1000），已拒绝推送")
        with open(logf, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(dict(
                ts=datetime.datetime.now().isoformat(timespec="seconds"),
                date=r["base_date"], ok=False, msg="候选池异常拦截"),
                ensure_ascii=False) + "\n")
        sys.exit(4)
    if not latpicks:
        print("\n[提示] 今日无完成3日确认的奥雅新提示日，将推送空榜说明+历史跟踪。")
    # 同一基准日、同一份清单已成功推送过 → 跳过（避免重复推送吃掉当天额度）
    cur_codes = sorted(p["code"] for p in latpicks)
    # 2026-12-16 修复：workflow 的 PUSH_FORCE=1 等同 --force-push；且去重只认
    # 「真正送达」的记录，排除 msg 含"跳过"的假成功(wechat_push 闸门跳过曾写 ok=True)。
    force_push = ("--force-push" in sys.argv) or (os.environ.get("PUSH_FORCE", "") == "1")
    if not force_push:
        try:
            with open(logf, encoding="utf-8") as fp:
                for line in fp:
                    rec = json.loads(line)
                    rec_msg = str(rec.get("msg", ""))
                    real_ok = bool(rec.get("ok")) and ("跳过" not in rec_msg)
                    if (real_ok and rec.get("date") == r["base_date"]
                            and rec.get("picks") == cur_codes):
                        print(f"\n[SKIP] {r['base_date']} 同一份清单已于 {rec.get('ts')} "
                              f"推送成功，本次跳过（加 --force-push 可强推）")
                        sys.exit(0)
        except (FileNotFoundError, ValueError):
            pass

    # ── ⑤ 组装推送（2026-11-18 起用户要求：微信只推【新模型样本】+【历史推荐持续表现】）
    #    旧 v3.1 参照、昨日跟踪、首日观察榜、影子假设、模型复盘、各类剔除名单
    #    一律不再进微信正文；各模块自身的计算/记账闭环照常执行，不受影响。
    md = [f"> **主升浪 V5·奥雅3日确认**｜基准日 **{r['base_date']}**｜候选池 {r['universe']} 只\n"]

    # ⓪ 大盘择时提示（2026-12-13 用户要求：上证MA5五日斜率决定奥雅胜率，放最前）
    try:
        md += market_timing_md(r.get("base_date"))
    except Exception as _e:
        print("  [警告] 大盘择时段异常(不影响推送):", _e)

    # ① 历史推荐持续表现（2026-12-10 用户要求：挪到第一点，便于先看在跟的票/买点判定）
    #    微信展示：首推后5日内、曾进Top6、跌幅≤7%仍展示；破位/单日大跌≥7%/高点回撤≥10%/放量下跌/阴包阳即停；
    #    跳空低开收阴重点提示；每行附🎯最优买点（结合T+1表现）。后台g10结算不受影响。
    try:
        import oya_score as _SC
        _wl = _SC.push_history_codes()
        md += OY.render_follow_md(r, whitelist=_wl)
    except Exception as e:
        print("  [警告] 奥雅跟踪段生成失败，不影响主流程：", e)

    # ② 新模型当日样本（评分Top6；试盘→破位→盘中放量突破首日推）
    try:
        # 题材归属标签（共享K线+按天缓存，四模型统一；失败不影响推送）
        _theme_tags = {}
        try:
            _repo = os.path.dirname(HERE)
            for _p in (_repo, os.path.join(_repo, "common")):
                if _p not in sys.path:
                    sys.path.insert(0, _p)
            import theme_attr as _ta
            _codes = [str(x["code"])[-6:] for x in r.get("latpicks", [])]
            if _codes:
                # 2026-12-09 用户定稿：题材·R0.xx·跟涨X·退潮Y（四模型统一，含奥雅）
                _theme_tags = _ta.display_tag_codes(_codes, date=r.get("base_date"))
                # 回调抗跌强势标注（2026-12-10）：在标签后追加 ↗强势/↗偏强/↘弱势
                try:
                    import pullback_strength as _PBS
                    for _r in _PBS.judge_codes(_codes, end=r.get("base_date")):
                        _c = str(_r["code"])[-6:]
                        _st = {"★强势": "↗强势", "准强势": "↗偏强", "×弱势": "↘弱势"}.get(_r.get("tag"), "")
                        if _st:
                            _theme_tags[_c] = (_theme_tags.get(_c, "") + "·" + _st).lstrip("·") if _theme_tags.get(_c) else _st
                except Exception:
                    pass
        except Exception as _e:
            print("  [警告] 题材归属标签生成失败(不影响推送):", _e)
        md += OY.render_oya_md(r, theme_tags=_theme_tags)
    except Exception as e:
        print("  [警告] 奥雅主榜渲染异常：", e)
        for i, p in enumerate(latpicks, 1):
            md.append(f"{i}. {fmt(p)}")


    # 模型原型标杆样本（用户 2026-11-20 要求，推文结尾）
    try:
        md += OY.render_samples_md()
    except Exception as e:
        print("  [警告] 标杆样本段生成失败，不影响主流程：", e)

    md.append("---")
    # 次日买入决策记忆（2026-11-29 用户要求，每日强化；2026全样本1640条验证，单调有效）
    md.append("🧠 **次日买入决策记忆**（买点=提示次日开盘价，命中票次日对照执行）：")
    md.append("② 平开/±3%内 + 当日收阳 → **重点买**（5日+3.5%、胜60%）")
    md.append("③ 低开>3% 但盘中翻红 → 可买、控仓（+0.5%）；① 高开>3% → 不追、等回踩")
    md.append("④ 低开>3% 且续跌 → **回避**（5日-5.6%、胜20%）；⑤ 当日走弱收阴 → 观察")
    md.append("止损：跌破买入价-5% 或 破位/突破日最低×0.96；持有≤5日；单票≤1/5仓。")
    # T+2/T+3 买点策略（2026-12-10 用户补充：实际买在T+2/T+3；1583命中样本、统一T+5收盘卖回测）
    md.append("🎯 **T+2/T+3 买点策略**（实际买在次日之后，1583样本实测）：全样本越晚买越稳——"
              "T+1开盘追大跌率45% → 统一T+3开盘降到39%、均值-0.47%最优。看T+1收盘定夺：")
    md.append("　· T+1收阳温和 → **T+3开盘**（+0.27%/大跌33%，最稳）；T+1大跌≤-3% → **T+2开盘**抢反弹（唯一例外）")
    md.append("　· T+1大幅高开>3% → **T+3尾盘**勿追高（大跌率30%最低）；T+1缩量阴/平开 → T+3开盘；放量阴 → T+3尾盘")
    md.append("　· 贝因美式（小高开缩量阴）明确该等，T+1开盘追最差；不想折腾就统一 T+3 开盘。")
    # 台账中已到 T+1 的推荐票：附上实盘决策，强化记忆 + 积累验证
    try:
        _led = json.load(open(os.path.join(HERE, "score_ledger.json"), encoding="utf-8"))
        _t1 = [x for x in _led if x.get("t1_action") and x["t1_action"] != "待D+1"]
        if _t1:
            md.append("📒 台账次日决策：" + "；".join(
                f"{x.get('name') or x['code']} 缺口{x['t1_gap']:+.1f}%{'收'+x.get('t1_yin_yang','')}→{x['t1_action']}"
                for x in _t1[-6:]))
    except Exception:
        pass
    # 最优卖出策略（2026-11-29 实测，来自并行推送口径；买入/卖出指引并存）
    md.append("📈【新标准V2.1】提示日=确认日S(T+3确认) ｜ S+1开盘买 ｜ S+3收盘卖(不要拿到S+5,实测胜率降到51.9%) ｜ 25-26回溯胜率54.4%/期望+1.54%/t=4.44/回撤-18.6%(接近达标,轻仓) ｜ 扣费后收盘口径·不按最高价；跌破买入价-5%止损。")
    md.append("统计研究，不构成投资建议。")

    body = "\n".join(md)
    title = f"主升浪V5·奥雅3日确认 · {r['base_date']} 主推{len(latpicks)}只"
    open(os.path.join(HERE, "push_body.md"), "w", encoding="utf-8").write(body)
    json.dump(dict(changed=fb.get("changed"), n_new=fb.get("n_new"),
                   ver=ver, base_date=r["base_date"],
                   track=fb.get("track"), att=fb.get("att"),
                   evo=fb.get("evo"),
                   ts=datetime.datetime.now().isoformat(timespec="seconds")),
              open(os.path.join(HERE, "feedback_result.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)

    if not push:
        print("\n[--nopush] 已跳过推送")
        _cloud_backup(r)
        return
    spec = importlib.util.spec_from_file_location("wechat_push", PUSH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ok, msg = m.push(title, body)
    print(("[OK] 推送成功" if ok else "[FAIL] 推送失败") + "：" + msg)

    logf = os.path.join(HERE, "push_log.jsonl")
    with open(logf, "a", encoding="utf-8") as fp:
        fp.write(json.dumps(dict(ts=datetime.datetime.now().isoformat(timespec="seconds"),
                                 date=r["base_date"], ver=ver,
                                 ok=(bool(ok) and ("跳过" not in str(msg))), msg=str(msg),
                                 picks=cur_codes,
                                 dsc=[p.get("dsc", 99) for p in latpicks]),
                            ensure_ascii=False) + "\n")
    _cloud_backup(r)
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
