#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ths_import.py —— 每日推送「同花顺分组批量添加」代码块（2027-01-02）

2027-01-02 用户定：
  · 六大实盘模型（怡达/莲花/破位/星环/奥雅/峨眉）当日推荐 → 合并为「推荐组」
  · 峨眉观察池 + 山石观察                              → 合并为「观察组」
推送正文给出两组 6 位代码（空格分隔），同花顺 App 切/建同名分组后
「+ → 批量添加 → 粘贴 → 确认」即可入组（同花顺无公开写入 API，半自动）。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")

GROUP_RECO = "推荐组"
GROUP_OBS = "观察组"
GROUP_ORDER = (GROUP_RECO, GROUP_OBS)


def codes_of(picks):
    """从 picks（dict 或纯代码字符串）里提取 6 位代码，保序去重。"""
    out, seen = [], set()
    for p in picks or []:
        if isinstance(p, dict):
            raw = str(p.get("code") or p.get("symbol") or p.get("代码") or "").strip()
        else:
            raw = str(p or "").strip()
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not digits:
            continue
        code = digits[-6:] if len(digits) >= 6 else digits.zfill(6)
        if code not in seen:
            seen.add(code)
            out.append(code)
    return out


def merge_codes(*lists):
    """多组代码合并去重（保序）。"""
    out, seen = [], set()
    for arr in lists:
        for c in arr or []:
            if c and c not in seen:
                seen.add(c)
                out.append(c)
    return out


def _code_lines(codes, per_line=10):
    if len(codes) <= per_line:
        return [" ".join(codes)]
    return [" ".join(codes[i:i + per_line]) for i in range(0, len(codes), per_line)]


def render_groups(groups):
    """渲染推送末尾的「同花顺批量添加」段。

    groups: [(分组名, [codes...]), ...]（按顺序；空组跳过）
    返回文本行；两组都空则返回 []。
    """
    blocks = []
    for name, codes in groups or []:
        if not codes:
            continue
        blocks.append("〔分组·%s〕" % name)
        blocks += _code_lines(codes)
    if not blocks:
        return []
    head = [
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📲 同花顺批量添加（自选分组）",
        "操作：自选页切到对应分组（无则先新建同名分组）→ 右上角「+」→ 批量添加 → 粘贴该分组下一行代码 → 确认",
    ]
    return head + blocks


def write_files(today, groups):
    """落盘当日分组代码：
      common/state/ths_import/<date>/<分组名>.txt、_all.txt
      common/state/ths_import/latest.txt / latest.json（iPhone 快捷指令固定数据源）
    失败由调用方吞掉，不影响推送。"""
    outdir = os.path.join(STATE, "ths_import", str(today))
    os.makedirs(outdir, exist_ok=True)
    all_lines = ["# 同花顺批量添加 分组代码 %s" % today,
                 "# 用法：自选 → 切到分组 → + → 批量添加 → 粘贴该分组代码行 → 确认", ""]
    latest_lines, latest_groups = [], []
    for name, codes in groups or []:
        if not codes:
            continue
        line = " ".join(codes)
        with open(os.path.join(outdir, "%s.txt" % name), "w", encoding="utf-8") as fh:
            fh.write(line + "\n")
        all_lines += ["〔%s〕" % name, line, ""]
        latest_lines.append("%s@%s" % (name, line))
        latest_groups.append({"group": name, "codes": list(codes), "line": line})
    with open(os.path.join(outdir, "_all.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(all_lines) + "\n")
    root = os.path.join(STATE, "ths_import")
    with open(os.path.join(root, "latest.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(latest_lines) + ("\n" if latest_lines else ""))
    with open(os.path.join(root, "latest.json"), "w", encoding="utf-8") as fh:
        json.dump({"date": str(today), "groups": latest_groups}, fh,
                  ensure_ascii=False, indent=2)
    return outdir
