# -*- coding: utf-8 -*-
"""峨眉 / 山石 观察池回溯（2027-01-02 用户定）。

「峨眉山石给我回溯前十日，这样子样本多一些，可以用行业趋势再来界定了」

对最近 N 个交易日逐日回放两个模型的观察池选股，写 common/state/observe_group/，
不推送、不写推荐台账（--no-push --no-record），避免污染实盘记录。

用法：
  python3 scripts/backfill_observe.py            # 默认近 10 个交易日
  python3 scripts/backfill_observe.py 15         # 近 15 日
  python3 scripts/backfill_observe.py 10 emei    # 只跑峨眉
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
MARKET = os.path.join(REPO, "common", "state", "market_daily")
OBS = os.path.join(REPO, "common", "state", "observe_group")

MODELS = {
    "emei": ("emei/daily_emei.py", "峨眉"),
    "shanshi": ("shanshi/daily_shanshi.py", "山石"),
}


def trade_dates(n):
    out = []
    for year in sorted(os.listdir(MARKET)):
        d = os.path.join(MARKET, year)
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            if f.endswith(".csv.gz"):
                out.append(f[:-7])
    return sorted(set(out))[-n:]


def run(model, date):
    rel, label = MODELS[model]
    tgt = os.path.join(OBS, "%s_%s.json" % (model, date))
    if os.path.exists(tgt):
        print("[skip] %s %s 已存在" % (label, date), flush=True)
        return True
    cmd = [sys.executable, rel, "--date", date, "--no-push", "--no-record"]
    print("[run ] %s %s" % (label, date), flush=True)
    try:
        p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=1800)
    except subprocess.TimeoutExpired:
        print("[fail] %s %s 超时" % (label, date), flush=True)
        return False
    tail = (p.stdout or "").strip().splitlines()[-2:]
    ok = os.path.exists(tgt)
    print("[%s] %s %s rc=%s | %s" % (
        "done" if ok else "fail", label, date, p.returncode,
        " / ".join(x[:70] for x in tail)), flush=True)
    if not ok and p.stderr:
        print("       err: %s" % (p.stderr.strip().splitlines() or [""])[-1][:120], flush=True)
    return ok


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    only = sys.argv[2] if len(sys.argv) > 2 else ""
    dates = trade_dates(n)
    models = [only] if only in MODELS else list(MODELS)
    print("[backfill] 回放 %d 个交易日 × %d 个模型：%s ~ %s" % (
        len(dates), len(models), dates[0], dates[-1]), flush=True)
    ok = bad = 0
    for d in dates:
        for m in models:
            if run(m, d):
                ok += 1
            else:
                bad += 1
    files = [f for f in os.listdir(OBS) if f.endswith(".json")]
    print("[backfill] 完成：成功 %d / 失败 %d；observe_group 现有 %d 个文件" % (
        ok, bad, len(files)), flush=True)


if __name__ == "__main__":
    main()
