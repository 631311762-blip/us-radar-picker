---
name: "stock-backtest"
description: "按仓库统一口径(BACKTEST_SPEC_v2)回测 us-radar-picker 的选股模型，输出样本量、每日平均信号数、1/3/5/10日胜率(R>3%)与平均收益。当用户要求回测/回溯某模型的胜率、收益率、准确率、样本量、每日信号数，或比较多个模型、寻找最优持有期与卖出策略时调用。"
---

# 选股模型统一回测（us-radar-picker）

对仓库里的选股模型做**逐日历史回放**，严格遵守 `common/BACKTEST_SPEC_v2.md` 的统一口径。
配套可运行引擎：`.trae/skills/stock-backtest/replay.py`（收益计算复用 `common/backtest_spec_v2.py`，不另造尺子）。

## 一、统一口径（强制，来自 common/BACKTEST_SPEC_v2.md）

| 项 | 规定 |
|---|---|
| 提示日 D0 | 模型发出信号的交易日（收盘后确认） |
| 买入 | **D+1 开盘价**，`base = bars[idx].open`，idx=D+1 |
| T+1 铁律 | **买入当天不可卖**，最早 D+2 才能卖 |
| 卖出日 | 持有 h 日 → `j = idx + h`：1日=D+2、3日=D+4、5日=D+6、10日=D+11 |
| 价格口径 | **1/3/5 日：最高价 + 收盘价两套**；**10 日：仅收盘价** |
| 最高价定义 | **卖出日当天的 high**（不是持有期区间最高） |
| 收益 | `R = (卖出价 - base)/base × 100%` |
| **胜率** | **R > 3% 才算胜**（`WIN_THRESHOLD=0.03`，不是 R>0） |
| 复权 | 前复权 qfq，共享行情表 |

输出固定 7 组：`r1_high/r1_close/r3_high/r3_close/r5_high/r5_close/r10_close`，各含 `n / win_rate / avg_ret`。

> 易错点：不要再输出"2 日"或"区间最高"口径，不要把胜率当成 R>0，不要把 10 日算最高价。用户若拿其它口径的数字来对比，先指出口径差异再对账。

## 二、执行流程

1. **确认模型与生产判定入口**：以 `common/registry.json` 的 enabled 清单和入口命令为准；`git pull` 到最新再回测，注明用的 commit 与模型版本。
2. **加载行情**：`common/state/market_daily/<yyyy>/<yyyy-mm-dd>.csv.gz`，列 `code,open,high,low,close,volume,...`；样本池用 `common/state/universe.json`（已剔 ST/立信/次新）。每只股票按日期排序、剔除非正价格，得到连续 K 线序列。
3. **逐日切片防未来函数**：信号检测只喂 `bars[:i+1]`（当日及之前）；收益计算才用完整序列。对内部含"事后失效/二次确认"的模型（如破位）**必须逐日截取**，不能先传全年再筛日期。
4. **先向量化预筛、再调生产 detect**：用模型的必要条件（如放量倍数、实体涨幅、长下影比例）做 numpy 预筛，只对候选 (code,date) 调 detect，避免百万次全量调用。预筛只能是**必要条件**，不得改变判定结果。
5. **收益与统计**：每条信号调 `backtest_spec_v2.evaluate_signal(signal_date, code, bars)`，再 `summarize(records)`。
6. **样本量统计**：总信号数、覆盖交易日数、日均(全年)=总数/交易日数、日均(活跃日)、单日中位/最多/最少、分月分布。

## 三、模型定位与评估持有期（先看这节，别用错尺子）

不同模型的**设计持仓期不同**，评估时必须用对应持有期，**禁止一刀切**：

| 模型 | 定位 | 评估持有期 | 必看指标 |
|---|---|---|---|
| 怡达 yida | **短线** | 1 / 3 日 | r1_high/r1_close、r3_high/r3_close |
| 莲花 lotus | **短线** | 1 / 3 日 | 同上；**只统计精选池**（level=="精选池"，与微信推送一致），不要用主策略全样本 |
| 奥雅 oya | **中线** | 5 / 10 日（一周/两周） | r5_high/r5_close、r10_close |
| 破位 powei | **中线** | 5 / 10 日（一周/两周） | r5_high/r5_close、r10_close |

- **不要用短线口径否定中线模型，也不要用中线口径评价短线模型。** 结论必须落在"该模型在其设计持有期内的真实表现"。
- 短线模型重点看 1/3 日；中线模型重点看 5/10 日，其余持有期可作对照但不作为评价依据。
- 若某模型在其定位持有期仍亏损，如实报告并给改进方向（买入点、移动止盈、二次过滤），**不要改用别的持有期凑好数字**。

## 四、标准回溯流程（每次照做）

1. `git pull --rebase origin main` 到最新；用 `git log -1 -- <模型文件>` 记录各模型当前 commit/版本。
2. 确认本次要评的模型及其定位（短线/中线），确定评估持有期。
3. 跑引擎：`python3 .trae/skills/stock-backtest/replay.py --model <m> --start <date>`；慢模型（破位）用 `S0/S1/TAG` 分片并行后合并。
4. 合并分片时注意：CSV 读入的 NaN 要 `dropna` 后再算均值/胜率（不能直接 `summarize`，NaN 会污染均值）。
5. 输出**固定结构**：①样本量（总信号/覆盖天数/日均/中位/分月）②按定位的持有期胜率(R>3%)与平均/中位收益 ③可执行(close)与理想(high)的差异说明 ④结论与建议。
6. 若模型当次有版本更新（如怡达 v7.1 止盈、奥雅准入闸门），先确认是否改了 `detect`：只改推送/结算层的，信号与收益不变，可复用上次明细；改了 `detect` 的必须重跑。
7. 明细落盘 `/workspace/bt_out/sig_*.csv`、`ret_*.csv`，便于对账与复用。

## 五、各模型生产入口与字段映射

| 模型 | 入口函数 | K线字段 | 提示日 |
|---|---|---|---|
| 怡达 yida | `yida/daily_yida.py: detect(bars,cfg,code)`，返回 `signal` 字段 | date/open/high/low/close/volume | `signal==当日` 才算当日新提示（recent_window 去重） |
| 奥雅 zhushanglang | `stock-v3/oya_model.py: detect(code,b,idx,PARAMS,ma=volma20(b))` | date/open/high/low/**last**/volume | idx=当日 |
| 莲花 lotus | `lotus/daily_lotus.py: scan_one`（G6-Lite + 四闸门精选池） | 同左；引擎 scan_lotus 已内置四闸门，**默认只统计精选池** | 下探回升当日 |
| 破位 powei | `powei/run.py: detect(bars)` → events | day/open/high/low/close/volume | `event.sig_day`（收复日）；**必须逐日截取** |
| 领湃 lingpei | `lingpei/回踩长期均线企稳模型.py: detect_coil_v2(bars)` | d/o/c/h/l/v | 当日 |
| 凯众 kaizhong | `kaizhong/shrink_breakout.py: scan_one(code,df,as_of)` | date/open/high/low/close/volume | 当日 |

> 字段名各模型不同（`close/last/c`、`volume/vol/v`、`date/day/d`），务必按 adapter 映射，别混用。科创板成交量单位是股、创业板是手，涉及成交额时需注意。

## 六、结果解读约定

- **形态命中 ≠ 实际推送**：直接调 detect 得到的是形态命中数；生产还会过审计、N 日去重、评分 TopN、板块配额，实际推送更少。报告时必须区分这两层。
- **怡达台账是持仓跟踪制**：`recommendations/yida/<date>.json` 的 `count` 是最近多日仍在持有期的信号累积，不是当日新增；真实提示日看每条的 `raw.signal`。
- **高胜率≠正期望**：小止盈+长持有会出现"胜率 70%+ 但平均收益为负"，必须同时看 avg_ret。
- **理想口径≠可执行**：`r*_high` 是卖出日盘中最高价，实盘未必能卖在高点；给"最优策略"时以 close 口径为主、high 口径为参考，并提示交易成本（约 0.1%~0.15%）。
- **幸存者偏差**：universe.json 是当前样本池，历史已退市/被 ST 个股不在内，结论需注明。

## 七、用法

```bash
cd /workspace/us-radar-picker
# 单模型（yida / oya / lotus / powei）
python3 .trae/skills/stock-backtest/replay.py --model lotus --start 2026-01-01
# 全部已接入模型 + 样本量统计
python3 .trae/skills/stock-backtest/replay.py --model all --start 2026-01-01
# 大样本可分片并行（破位等慢模型）
S0=0 S1=60000 TAG=_a python3 .trae/skills/stock-backtest/replay.py --model powei
```

新增模型：在 `replay.py` 的 `ADAPTERS` 里加一个 `scan(STK, lo, hi) -> [(code, date)]`，其余收益与统计自动复用。
