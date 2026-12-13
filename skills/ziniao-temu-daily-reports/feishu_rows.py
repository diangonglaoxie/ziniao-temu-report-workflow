"""Prepare and reconcile daily Feishu input. No network calls or writes to Feishu."""
import argparse
import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def value(v, money=False):
    s = str(v).strip().removeprefix("$")
    require(re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", s), f"缺值或非数值 {v!r}")
    x = Decimal(s.replace(",", ""))
    require(x == x.quantize(Decimal("0.01" if money else "1")), f"精度不符 {s}")
    return format(x, ".2f" if money else ".0f")


def collect(folder, day):
    m = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    require(m["reportDate"] == day and m["runId"] == folder.name and m["kind"] == "daily", "运行目录或日期不符")
    require(m["businessComplete"] is True and m["scopeIssues"] == [], "本轮未核验齐全，先恢复并复核下载")
    rows, activity = {}, set()
    for rec in m["results"]:
        shop = rec["shop"]["code"]
        require(rec["date"] == day and rec["region"] == "美国" and rec["runId"] == m["runId"], "日期、区域或批次不符")
        if rec["status"] == "no_data":
            continue
        require(rec["status"] == "downloaded", f"未核验店铺 {shop}")
        meta = rec["file"]
        path = (folder / meta["path"]).resolve()
        require(path.parent == (folder / "originals").resolve() and path.name.endswith(f"_{shop}_US_{day}.xlsx"), "原件路径不符")
        require(hashlib.sha256(path.read_bytes()).hexdigest() == meta["sha256"], "原件校验失败")
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            it = iter(book.active.values)
            head = next(it)
            for label in ("SPU ID", "当前区域", "曝光（全域）", "点击（全域）", "净子订单数（全域）",
                          "净花费", "净申报价销售额（全域）", "子订单数（全域）", "花费"):
                require(head.count(label) == 1, f"店铺 {shop} 缺少或重复报表列：{label}")
            next(it)  # Temu summary
            count = 0
            for line in it:
                d = dict(zip(head, line))
                spu = str(d["SPU ID"])
                require(spu.isdigit() and d["当前区域"] == "美国" and (shop, spu) not in rows, f"异常或重复 {shop} {spu}")
                n = value(d["净子订单数（全域）"])
                rows[shop, spu] = [day.replace("-", "/"), spu, value(d["曝光（全域）"]), value(d["点击（全域）"]),
                                   n, value(d["净花费"], True), n, value(d["净申报价销售额（全域）"], True)]
                if any(Decimal(x) for x in rows[shop, spu][4:] + [value(d["子订单数（全域）"]), value(d["花费"], True)]):
                    activity.add((shop, spu))
                count += 1
            require(count == meta["dataRows"], f"条数不一致 {shop}")
        finally:
            book.close()
    return rows, activity


def compare(data, day, active, current):
    rows, activity = data
    # Each active line contains a store code, then one or more active SPUIDs.
    wanted = {}
    for line in active.splitlines():
        if not line.strip():
            continue
        shop, *spus = line.split()
        require(shop.isdigit() and spus and all(s.isdigit() for s in spus), "在售名单格式错误")
        for spu in spus:
            require(wanted.setdefault(spu, shop) == shop, f"跨店同号 {spu}")
    require(wanted, "在售清单为空，先复核飞书筛选")
    existing = {}
    for line in current.splitlines():
        if not line.strip():
            continue
        cells = line.split()
        require(len(cells) == 9 and cells[0].replace("/", "-") == day, "已有记录须含同日报表日期、店铺 ID、SPUID 和六项数值，空格用 -")
        _, shop, spu, *fields = cells
        require(shop.isdigit() and spu.isdigit(), "已有记录的店铺 ID 或 SPUID 无法识别，请先复核")
        existing.setdefault(spu, []).append((shop, fields))
    result = {"new": [], "same": [], "review": [], "missing": [], "outside": []}
    for spu, shop in wanted.items():
        row = rows.get((shop, spu))
        if row is None:
            result["missing"].append([shop, spu])
        elif spu not in existing:
            result["new"].append(row)
        else:
            same = False
            if len(existing[spu]) == 1:
                owner, fields = existing[spu][0]
                try:
                    same = owner == shop and [value(f, j in (3, 5)) for j, f in enumerate(fields)] == row[2:]
                except ValueError:
                    pass
            result["same" if same else "review"].append([shop, spu])
    for shop, spu in sorted(activity):
        if wanted.get(spu) != shop:
            result["outside"].append([shop, spu])
    result["counts"] = {k: len(v) for k, v in result.items()}
    result["newTotals"] = [str(sum(Decimal(r[i]) for r in result["new"])) for i in range(2, 8)]
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for name in ("folder", "day", "active", "current"):
        p.add_argument(name)
    a = p.parse_args()
    data = collect(Path(a.folder), a.day)
    out = compare(data, a.day, *(Path(f).read_text(encoding="utf-8-sig") for f in (a.active, a.current)))
    print(json.dumps(out, ensure_ascii=False))
