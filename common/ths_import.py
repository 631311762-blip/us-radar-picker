#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ths_import.py —— 每日推送「同花顺分组批量添加」代码块（2027-01-02）

用户需求：每天推送股票后，希望直接把样本纳入同花顺 App 的具体自选分组。
现实约束：同花顺没有对外提供「写入自选股/分组」的公开 API，后台无法直接
写入用户账号的自选分组（模拟登录/破解接口有账号风险，不做）。
可落地做法（本模块）：在收盘推送正文末尾，按模型/分组给出 6 位代码的纯文本，
同花顺 App 内 3 步完成入组（半自动，约 5 秒）：
    ① 自选页切到（或新建）同名分组
    ② 点右上角「+」→「批量添加」
    ③ 粘贴对应分组那一行代码 → 确认
PC 端：自选股页面 Ctrl+F11 粘贴代码，登录同一账号后手机自动同步。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")

# 模型 → 同花顺自选分组名（改这里即可换分组名；App 内自建同名分组即可）
GROUP_NAMES = {
    "yida": "怡达",
    "lotus": "莲花",
    "powei": "破位",
    "xinghuan": "星环",
    "oya": "奥雅",
    "emei": "峨眉",
}


def codes_of(picks):
    """从 picks 里提取 6 位代码，保序去重。"""
    out, seen = [], set()
    for p in picks or []:
        if not isinstance(p, dict):
            continue
        raw = str(p.get("code") or p.get("symbol") or p.get("代码") or "").strip()
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not digits:
            continue
        code = digits[-6:] if len(digits) >= 6 else digits.zfill(6)
        if code not in seen:
            seen.add(code)
            out.append(code)
    return out


def _code_lines(codes, per_line=10):
    if len(codes) <= per_line:
        return [" ".join(codes)]
    return [" ".join(codes[i:i + per_line]) for i in range(0, len(codes), per_line)]


def render_section(picks_by_model, models):
    """渲染推送末尾的「同花顺批量添加」段。

    picks_by_model: {model_key: [picks...]}
    models: [(model_key, 展示名), ...] 按该推送包里的模型顺序
    返回 markdown/纯文本行；本组全部模型当日无信号时返回 []。
    """
    blocks = []
    for m, _label in models:
        codes = codes_of((picks_by_model or {}).get(m))
        if not codes:
            continue
        group = GROUP_NAMES.get(m, _label)
        blocks.append("〔分组·%s〕" % group)
        blocks += _code_lines(codes)
    if not blocks:
        return []
    head = [
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📲 同花顺批量添加（自选分组）",
        "操作：自选页切到对应分组（无则先新建）→ 右上角「+」→ 批量添加 → 粘贴该分组下一行代码 → 确认",
    ]
    return head + blocks


def write_files(today, picks_by_model, models):
    """把当日的分组代码落盘：common/state/ths_import/<date>/<model>.txt + _all.txt。
    供 PC 端/文件导入使用；写失败不影响推送（调用方已 try/except）。"""
    outdir = os.path.join(STATE, "ths_import", str(today))
    os.makedirs(outdir, exist_ok=True)
    all_lines = ["# 同花顺批量添加 分组代码 %s" % today,
                 "# 用法：自选 → 切到分组 → + → 批量添加 → 粘贴该分组代码行 → 确认", ""]
    for m, label in models:
        codes = codes_of((picks_by_model or {}).get(m))
        if not codes:
            continue
        group = GROUP_NAMES.get(m, label)
        txt = " ".join(codes) + "\n"
        with open(os.path.join(outdir, "%s.txt" % m), "w", encoding="utf-8") as fh:
            fh.write(txt)
        all_lines.append("〔%s〕" % group)
        all_lines.append(" ".join(codes))
        all_lines.append("")
    with open(os.path.join(outdir, "_all.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(all_lines) + "\n")

    # 固定路径「今日分组」——iPhone 快捷指令读取（每行「分组@代码 代码」，无信号时不写该行）
    latest_lines, latest_groups = [], []
    for m, label in models:
        codes = codes_of((picks_by_model or {}).get(m))
        if not codes:
            continue
        group = GROUP_NAMES.get(m, label)
        latest_lines.append("%s@%s" % (group, " ".join(codes)))
        latest_groups.append({"model": m, "group": group, "codes": codes,
                              "line": " ".join(codes)})
    root = os.path.join(STATE, "ths_import")
    with open(os.path.join(root, "latest.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(latest_lines) + ("\n" if latest_lines else ""))
    with open(os.path.join(root, "latest.json"), "w", encoding="utf-8") as fh:
        json.dump({"date": str(today), "groups": latest_groups}, fh,
                  ensure_ascii=False, indent=2)
    return outdir
