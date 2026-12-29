#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市场日 K 本地库：2024-01-01 起，按交易日分片，支持增量更新与严格离线读取。

持久化格式为 state/market_daily/YYYY/YYYY-MM-DD.csv.gz，每行一只股票。
历史 code+date 一旦写入便不被后续前复权结果覆盖，避免除权因子变化导致
每天重写全部历史。common/state/klines/ 只是供旧模型使用的可重建物化缓存。
"""
import argparse
import csv
import glob
import gzip
import io
import json
import math
import os
import tempfile
from collections import deque
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
START_DATE = "2024-01-01"
STORE_DIR = os.path.join(BASE_DIR, "state", "market_daily")
FIELDS = ("code", "date", "open", "high", "low", "close", "volume", "turnover")
BAR_FIELDS = FIELDS[1:]


class MarketDataError(RuntimeError):
    """本地行情缺失或损坏；离线调用方应显式处理，不能改为访问外网。"""


def _code(value):
    code = str(value or "").strip()
    if code.startswith(("sh", "sz", "bj")):
        code = code[2:]
    code = code.zfill(6)
    if len(code) != 6 or not code.isdigit() or code == "000000":
        raise ValueError("无效股票代码: %r" % value)
    return code


def _date(value):
    text = str(value or "")[:10]
    # 2026-12-29 提速：行情日期均为标准 YYYY-MM-DD，原 datetime.strptime 每次加载
    # 被调用约150万次、占加载耗时~85%。改为纯字符串格式校验，结果与 strptime 一致，
    # 非法日期仍抛 ValueError（如长度不对/分隔符错误/非数字）。
    if (len(text) != 10 or text[4] != "-" or text[7] != "-"
            or not (text[:4] + text[5:7] + text[8:]).isdigit()):
        raise ValueError("无效日期: %r" % (value,))
    return text


def _float(value, field):
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        raise ValueError("%s 不是数值: %r" % (field, value))
    if not math.isfinite(number):
        raise ValueError("%s 不是有限数值" % field)
    return number


def _bar(value, code=None):
    date = _date(value.get("date") or value.get("day"))
    result = {
        "code": _code(code or value.get("code")),
        "date": date,
        "open": _float(value.get("open"), "open"),
        "high": _float(value.get("high"), "high"),
        "low": _float(value.get("low"), "low"),
        "close": _float(value.get("close", value.get("last")), "close"),
        "volume": _float(value.get("volume", value.get("vol")), "volume"),
        "turnover": _float(value.get("turnover", value.get("exchange")), "turnover"),
    }
    if min(result[k] for k in ("open", "high", "low", "close")) <= 0:
        raise ValueError("价格必须大于 0")
    if result["volume"] < 0:
        raise ValueError("成交量不能为负数")
    return result


def _atomic_bytes(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _gzip_csv(rows):
    """生成确定性 gzip；相同内容不会因 gzip 时间戳产生无意义 diff。"""
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row[k] for k in FIELDS})
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as fh:
        fh.write(text.getvalue().encode("utf-8"))
    return out.getvalue()


class MarketStore:
    def __init__(self, root=STORE_DIR):
        self.root = os.path.abspath(root)
        self.manifest_path = os.path.join(self.root, "manifest.json")
        # 进程内全量索引缓存（2026-11-23）：单只 kline 查询从 O(分片数) 降到 O(1)。
        # 根因：旧 load_many([code]) 每次都遍历全部 ~400 个分片并 gzip 解压，
        # 4570 只模型扫描 = 180 万次解压，直接拖死流水线（11-20/11-23 卡死主因）。
        # save_bars 写入后自动失效重建，保证数据新鲜。
        self._index_cache = None
        self._index_sig = None

    def shard_path(self, date):
        date = _date(date)
        return os.path.join(self.root, date[:4], date + ".csv.gz")

    def _dates(self, start=None, end=None):
        start = _date(start or START_DATE)
        end = _date(end) if end else None
        dates = []
        filename = ("%s-%s-%s.csv.gz" %
                    ("[0-9]" * 4, "[0-9]" * 2, "[0-9]" * 2))
        for path in glob.glob(os.path.join(self.root, "[0-9]" * 4, filename)):
            date = os.path.basename(path)[:10]
            if date >= start and (end is None or date <= end):
                dates.append(date)
        return sorted(set(dates))

    def _read_shard(self, date):
        path = self.shard_path(date)
        if not os.path.exists(path):
            return {}
        rows = {}
        try:
            with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
                for raw in csv.DictReader(fh):
                    bar = _bar(raw)
                    rows[bar["code"]] = bar
        except Exception as exc:
            raise MarketDataError("行情分片损坏 %s: %s" % (path, exc)) from exc
        return rows

    def _manifest(self):
        try:
            with open(self.manifest_path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        data.setdefault("format_version", 1)
        data.setdefault("start_date", START_DATE)
        data.setdefault("codes", [])
        data.setdefault("backfilled", [])
        data.setdefault("last_by_code", {})
        data.setdefault("rows", 0)
        return data

    def _write_manifest(self, data):
        payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        _atomic_bytes(self.manifest_path, payload.encode("utf-8"))

    def save_bars(self, bars, complete_codes=None, overwrite=False):
        """合并一批行情；默认「已有 code+date 保持不变，仅插入缺失记录」。

        overwrite=True 时用传入值覆盖同 code+date 的旧行（2026-12-15 新增）：
        盘中跑出的半日快照会先落库，收盘后必须用真实收盘 OHLCV 覆盖它，
        否则行情库里的当日收盘价永久错误。
        complete_codes 表示这些代码已成功执行过从 2024 年开始的全量抓取，
        后续 update 可以安全地只抓增量。返回新增行数、分片数与无效行数。
        """
        grouped = {}
        invalid = 0
        for raw in bars:
            try:
                bar = _bar(raw)
                if bar["date"] < START_DATE:
                    continue
                grouped.setdefault(bar["date"], {})[bar["code"]] = bar
            except (TypeError, ValueError):
                invalid += 1

        manifest = self._manifest()
        codes = set(manifest["codes"])
        last_by_code = dict(manifest["last_by_code"])
        inserted = updated = shards = 0
        # 写入前量纲守卫（2026-12-19）：股/手混用会造成 100 倍量能，
        # 直接毁掉量比、试盘、回测；在入库前统一纠正并记录。
        guard = self._guard_volumes(grouped)
        for date in sorted(grouped):
            incoming = grouped[date]
            existing = self._read_shard(date)
            new_codes = sorted(set(incoming) - set(existing))
            upd_codes = sorted(set(incoming) & set(existing)) if overwrite else []
            if not new_codes and not upd_codes:
                continue
            merged = dict(existing)
            for code in new_codes + upd_codes:
                merged[code] = incoming[code]
            payload = _gzip_csv([merged[c] for c in sorted(merged)])
            _atomic_bytes(self.shard_path(date), payload)
            inserted += len(new_codes)
            updated += len(upd_codes)
            shards += 1

        for date, rows in grouped.items():
            for code in rows:
                codes.add(code)
                if date > last_by_code.get(code, ""):
                    last_by_code[code] = date
        complete = {c for c in (complete_codes or []) if c in codes}
        dates = self._dates()
        manifest.update({
            "codes": sorted(codes),
            "backfilled": sorted(set(manifest["backfilled"]) | complete),
            "last_by_code": last_by_code,
            "rows": int(manifest["rows"]) + inserted,
            "trading_days": len(dates),
            "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        self._write_manifest(manifest)
        self._index_cache = None  # 数据已变，索引缓存失效
        self._index_sig = None
        return {"inserted": inserted, "updated": updated, "shards_written": shards,
                "invalid": invalid, "backfilled": len(complete),
                "volume_fixed": guard.get("fixed_rows", 0),
                "volume_days": guard.get("days", [])}

    # ------------------------------------------------------------ 量纲守卫
    def _guard_volumes(self, grouped):
        """入库前把「股」写成「手」的 100 倍量能纠正回来。

        判定（只信强证据，避免误改真实放量）：
          1) 整日：与前一日共同代码的量能比值中位数在 30~300 倍，且 ≥50% 的
             个股落在 50~200 倍 → 视为整日量纲错，全片 ÷100（如 2026-11-23）；
          2) 单行：成交额隐含手数 = 成交额 /(收盘价×100)，实际量能与之相差
             50~200 倍 → ÷100；反向（1/200~1/50）→ ×100；
          3) 单行兜底：科创板 688/689 与前一交易日比值 50~200 倍 → ÷100
             （腾讯快照/历史接口对科创板返回股数，是本次问题来源）。
        """
        info = {"fixed_rows": 0, "days": []}
        if not grouped:
            return info
        all_dates = sorted(set(self._dates()) | set(grouped))
        for date in sorted(grouped):
            incoming = grouped[date]
            idx = all_dates.index(date)
            prev = {}
            if idx > 0:
                pdate = all_dates[idx - 1]
                prev = grouped.get(pdate) or self._read_shard(pdate)
            if not prev:
                continue
            common = [c for c in incoming
                      if c in prev and incoming[c]["volume"] > 0
                      and prev[c]["volume"] > 0]
            if len(common) >= 50:
                ratios = sorted(incoming[c]["volume"] / prev[c]["volume"]
                                for c in common)
                med = ratios[len(ratios) // 2]
                share = sum(1 for r in ratios if 50 <= r <= 200) / len(ratios)
                if 30 <= med <= 300 and share >= 0.5:
                    for bar in incoming.values():
                        bar["volume"] /= 100.0
                    info["fixed_rows"] += len(incoming)
                    info["days"].append({"date": date, "rows": len(incoming),
                                         "action": "scale_day"})
                    print("[market_store] %s 成交量整体 ÷100（疑似整日“股/手”混用），"
                          "已纠正 %d 行" % (date, len(incoming)), flush=True)
                    continue
            fixed = 0
            for code, bar in incoming.items():
                vol = bar["volume"]
                amt = bar.get("turnover") or 0.0
                if amt > 0 and bar["close"] > 0:
                    implied = amt / (bar["close"] * 100.0)
                    if implied > 0:
                        # 成交额是精确校验（成交额=量×价），窗口可放宽到 20~500
                        # 倍，覆盖“量纲错 × 当日真实放量”的叠加情形。
                        if 20 <= vol / implied <= 500:
                            bar["volume"] = vol / 100.0
                            fixed += 1
                            continue
                        if 0.002 <= vol / implied <= 0.05:
                            bar["volume"] = vol * 100.0
                            fixed += 1
                            continue
                p = prev.get(code)
                if p and code.startswith(("688", "689")) and p["volume"] > 0:
                    if 50 <= vol / p["volume"] <= 200:
                        bar["volume"] = vol / 100.0
                        fixed += 1
            if fixed:
                info["fixed_rows"] += fixed
                info["days"].append({"date": date, "rows": fixed,
                                     "action": "fix_rows"})
                print("[market_store] %s 纠正 %d 行“股/手”量纲（100 倍）"
                      % (date, fixed), flush=True)
        return info

    def last_date(self, code):
        code = _code(code)
        return self._manifest()["last_by_code"].get(code)

    def is_backfilled(self, code):
        return _code(code) in set(self._manifest()["backfilled"])

    def coverage(self):
        data = self._manifest()
        return {
            "root": self.root,
            "start_date": START_DATE,
            "first_date": data.get("first_date"),
            "last_date": data.get("last_date"),
            "trading_days": data.get("trading_days", 0),
            "stocks": len(data["codes"]),
            "backfilled_stocks": len(data["backfilled"]),
            "rows": data.get("rows", 0),
            "updated_at": data.get("updated_at"),
        }

    def _build_index(self, start=None, end=None):
        """一次性顺序扫描全部分片，建立 {code: [(date, bar), ...]} 索引（按日期升序）。

        结果按 (start,end) 签名缓存；同一进程内所有 load_many 调用复用，
        把模型逐只扫描从 O(股票数 × 分片数) 降为 O(分片数 + 股票数)。
        """
        sig = (start or "", end or "")
        if self._index_cache is not None and self._index_sig == sig:
            return self._index_cache
        s_date = _date(start) if start else None
        e_date = _date(end) if end else None
        idx = {}
        for date in self._dates():
            if s_date and date < s_date:
                continue
            if e_date and date > e_date:
                continue
            for code, stored in self._read_shard(date).items():
                idx.setdefault(code, []).append((date, {k: stored[k] for k in BAR_FIELDS}))
        self._index_cache = idx
        self._index_sig = sig
        return idx

    def load_many(self, codes=None, start=None, end=None, count=None):
        """返回 {code: [bars]}；用进程内全量索引缓存，单只查询不再重复解压全部分片。

        count 让每只股票只保留最近 N 根。
        """
        selected = None if codes is None else {_code(c) for c in codes}
        if selected is not None and not selected:
            return {}
        n = max(0, int(count)) if count is not None else None
        idx = self._build_index(start=start, end=end)
        out = {}
        if selected is None:
            keys = idx.keys()
        else:
            keys = [c for c in selected if c in idx]
        for code in keys:
            seq = idx[code]
            if n is not None:
                seq = seq[-n:] if n else []
            out[code] = [bar for _, bar in seq]
        return out

    def load_bars(self, code, start=None, end=None, count=None, required=False):
        code = _code(code)
        bars = self.load_many([code], start=start, end=end, count=count).get(code, [])
        if required and not bars:
            raise MarketDataError(
                "本地行情缺失: code=%s range=%s~%s root=%s；"
                "请先运行 python3 common/market_store.py update（离线模式不会访问外网）"
                % (code, start or START_DATE, end or "latest", self.root))
        return bars

    def materialize(self, codes, dest_dir, start=None, end=None, count=None):
        """物化旧格式 per-code CSV；内容未变化时不改写文件。"""
        selected = [_code(c) for c in codes]
        data = self.load_many(selected, start=start, end=end, count=count)
        written = unchanged = 0
        missing = []
        os.makedirs(dest_dir, exist_ok=True)
        for code in selected:
            bars = data.get(code) or []
            if not bars:
                missing.append(code)
                continue
            text = io.StringIO(newline="")
            writer = csv.DictWriter(text, fieldnames=BAR_FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(bars)
            payload = text.getvalue().encode("utf-8")
            path = os.path.join(dest_dir, code + ".csv")
            try:
                with open(path, "rb") as fh:
                    same = fh.read() == payload
            except OSError:
                same = False
            if same:
                unchanged += 1
            else:
                _atomic_bytes(path, payload)
                written += 1
        return {"written": written, "unchanged": unchanged, "missing": missing}


def _update(args):
    import common_lib as cm

    universe = cm.get_market_universe(refresh=True)
    if args.codes:
        wanted = {_code(c) for c in args.codes.split(",") if c.strip()}
        universe = [u for u in universe if u["code"] in wanted]
    if not universe:
        raise MarketDataError("全市场代码表为空，未执行行情更新")
    materialize = [u["code"] for u in universe] if args.materialize else None
    cm.fetch_klines_batch(
        universe, workers=args.workers, budget=args.budget,
        force=args.command == "backfill" or args.full,
        materialize_codes=materialize,
    )
    print(json.dumps(cm.MARKET_STORE.coverage(), ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="2024 年起全市场日 K 本地库")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("update", "backfill"):
        p = sub.add_parser(name, help="增量更新" if name == "update" else "重新检查完整历史")
        p.add_argument("--codes", help="仅更新逗号分隔的代码（调试用）")
        p.add_argument("--workers", type=int, default=4)
        p.add_argument("--budget", type=int, default=7200)
        p.add_argument("--full", action="store_true", help="对全部代码重新请求 2024 年起历史")
        p.add_argument("--materialize", action="store_true", help="同时重建 common/state/klines CSV")
    p = sub.add_parser("load", help="严格离线读取单只股票并输出 JSON")
    p.add_argument("code")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--count", type=int)
    p = sub.add_parser("coverage", help="查看本地库覆盖统计")
    args = parser.parse_args(argv)

    if args.command in ("update", "backfill"):
        return _update(args)
    store = MarketStore()
    if args.command == "load":
        bars = store.load_bars(args.code, start=args.start, end=args.end,
                               count=args.count, required=True)
        print(json.dumps(bars, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(store.coverage(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except MarketDataError as exc:
        raise SystemExit("[market_store] %s" % exc)
