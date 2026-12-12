"""Validate and copy unmodified Temu exports from the current click."""

from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path, PurePosixPath
import os
import re
import shutil
import time
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree as ET

from ziniao import StepError

SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
FILE_PREFIX = "商品推广_商品数据详情"


def digest(path):
    with open(path, "rb") as stream:
        checksum = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
        return checksum.hexdigest()


def export_name(name, date):
    return (
        Path(name).name == name and name.startswith(FILE_PREFIX) and
        re.search(rf"{date}-{date}(?:\s*\(\d+\))?\.xlsx$", name, re.I) is not None
    )


def cells(row, strings):
    values = {}
    for cell in row.findall(SHEET + "c"):
        col = re.match("[A-Z]+", cell.get("r", ""))
        if not col:
            continue
        raw = cell.findtext(SHEET + "v", default="")
        kind = cell.get("t")
        if kind == "s":
            raw = strings[int(raw)]
        elif kind == "inlineStr":
            raw = "".join(x.text or "" for x in cell.iter(SHEET + "t"))
        values[col[0]] = raw.strip()
    return values


def read_xlsx(path, report_date, count):
    if count <= 0:
        raise ValueError("有数据的工作簿必须对应正的页面项数")
    with ZipFile(path) as xlsx:
        members = xlsx.namelist()
        if len(members) != len(set(members)) or xlsx.testzip() is not None:
            raise ValueError("XLSX 存在重复或损坏的 ZIP 条目")
        workbook = ET.fromstring(xlsx.read("xl/workbook.xml"))
        rels = ET.fromstring(xlsx.read("xl/_rels/workbook.xml.rels"))
        sheets = workbook.findall(f"{SHEET}sheets/{SHEET}sheet")
        if len(sheets) != 1:
            raise ValueError("商品明细工作簿内必须有一个工作表")
        rid = sheets[0].get(REL + "id")
        relations = [r for r in rels.findall(PACKAGE + "Relationship") if r.get("Id") == rid]
        if len(relations) != 1 or relations[0].get("TargetMode") == "External":
            raise ValueError("工作表的内部关系无法确认")
        target = relations[0].get("Target", "")
        member = PurePosixPath(target.lstrip("/")) if target.startswith("/") else PurePosixPath("xl") / target
        if ".." in member.parts or not str(member).startswith("xl/worksheets/"):
            raise ValueError("工作表路径与商品明细工作簿不符")
        strings = []
        if "xl/sharedStrings.xml" in members:
            string_root = ET.fromstring(xlsx.read("xl/sharedStrings.xml"))
            strings = ["".join(t.text or "" for t in e.iter(SHEET + "t")) for e in string_root]
        sheet = ET.fromstring(xlsx.read(str(member)))
        rows = sheet.findall(f"{SHEET}sheetData/{SHEET}row")
        if len(rows) != count + 2:
            raise ValueError(f"页面 {count} 项应有 {count + 2} 行，实际 {len(rows)} 行")
        indices = [int(row.get("r", "0")) for row in rows]
        if indices != list(range(1, count + 3)):
            raise ValueError("工作表行号存在跳行或重复")
        headers = {v: k for k, v in cells(rows[0], strings).items()}
        required = ("商品名称", "当前区域", "商品站点", "商品ID", "SPU ID")
        if not all(label in headers for label in required):
            raise ValueError("工作簿列标题与商品数据报表不符")
        totals = cells(rows[1], strings)
        marker = totals.get(headers["商品名称"], "")
        match = re.fullmatch(r"(?:共|共有)\s*([\d,]+)\s*(?:项|条)", marker)
        if not match or int(match[1].replace(",", "")) != count:
            raise ValueError("工作簿汇总行与页面条数不符")
        if totals.get(headers["当前区域"]) != "美国":
            raise ValueError("工作簿汇总行区域不是美国")
        date_labels = ("日期", "统计日期", "数据日期", "开始日期", "结束日期", "报表日期")
        date_cols = [headers[label] for label in date_labels if label in headers]
        properties = workbook.find(SHEET + "workbookPr")
        origin = datetime(1904, 1, 1) if properties is not None and properties.get("date1904") in {"true", "1"} else datetime(1899, 12, 30)
        for row in rows[2:]:
            row_values = cells(row, strings)
            if not (row_values.get(headers["商品ID"]) or row_values.get(headers["SPU ID"])):
                raise ValueError("工作簿包含没有商品 ID 或 SPU ID 的明细行")
            if row_values.get(headers["当前区域"], "") not in {"", "美国"}:
                raise ValueError("工作簿明细行包含其他区域")
            for col in date_cols:
                value = row_values.get(col, "")
                if not value:
                    continue
                try:
                    if re.fullmatch(r"\d+(?:\.0+)?", value) and len(value.split(".")[0]) < 7:
                        actual = (origin + timedelta(days=float(value))).date().isoformat()
                    else:
                        actual = datetime.fromisoformat(value.replace("/", "-")).date().isoformat()
                except (OverflowError, ValueError):
                    raise ValueError("工作簿日期列含无法确认的日期") from None
                if actual != report_date:
                    raise ValueError("工作簿明细日期与本轮不符")
        return {"worksheetRows": len(rows), "dataRows": count, "workbookRegion": "美国",
                "workbookDateColumns": len(date_cols), "workbookCountLabel": marker}


def read_folder(path):
    if not path.exists():
        return {}
    if not path.is_dir():
        raise StepError("download_folder", "download_folder_missing", "下载目录不存在或不是文件夹")
    try:
        return {file.name: file.stat() for file in path.iterdir() if file.is_file() and not file.is_symlink()}
    except OSError:
        raise StepError("download_folder", "download_folder_read_failed", "无法读取专用窗口下载目录") from None


def birth_ns(stat):
    return getattr(stat, "st_birthtime_ns", stat.st_ctime_ns)


def fresh_sources(files, baseline, click_ns):
    return {
        name: stat for name, stat in files.items()
        if name not in baseline and name.startswith(FILE_PREFIX) and name.lower().endswith(".xlsx")
        and stat.st_size > 0 and birth_ns(stat) >= click_ns and stat.st_mtime_ns >= click_ns
    }


def begin_intent(folder, report_date):
    entries = read_folder(folder)
    temp = [name for name in entries if name.lower().endswith((".crdownload", ".partial", ".part"))]
    if temp:
        raise StepError("download_folder", "download_in_progress", "导出前专用窗口已有未完成下载")
    return {"folder": str(folder), "date": report_date, "beforeNames": sorted(entries),
            "issuedNs": time.time_ns()}


def save_export(intent, output, count, *, seconds=48):
    folder = Path(intent["folder"])
    baseline = set(intent["beforeNames"])
    deadline = time.monotonic() + seconds
    prior = None
    while time.monotonic() < deadline:
        files = read_folder(folder)
        eligible = fresh_sources(files, baseline, intent["issuedNs"])
        if len(eligible) > 1:
            raise StepError("download_match", "multiple_new_exports", "一次下载后出现多个当前日期的新 XLSX，无法归属到本店")
        temporary = [name for name in files if name not in baseline and name.lower().endswith((".crdownload", ".partial", ".part"))]
        if len(eligible) == 1 and not temporary:
            name, stat = next(iter(eligible.items()))
            candidate = (name, birth_ns(stat), stat.st_size, stat.st_mtime_ns)
            if candidate == prior:
                break
            prior = candidate
        else:
            prior = None
        time.sleep(0.55)
    else:
        raise StepError("download_match", "new_export_not_found", "等待下载结束后仍未找到唯一一份本次点击产生的日期匹配 XLSX")
    if not export_name(name, intent["date"]):
        dates = re.search(r"(\d{4}-\d{2}-\d{2})-(\d{4}-\d{2}-\d{2})(?:\s*\(\d+\))?\.xlsx$", name, re.I)
        visible_range = " 至 ".join(dates.groups()) if dates else "未显示日期"
        raise StepError("download_match", "export_date_mismatch",
                        f"本次新 XLSX 文件名日期为 {visible_range}，要求 {intent['date']}")
    source = folder / name
    partial = output.with_suffix(".partial")
    try:
        before = digest(source)
        validation = read_xlsx(source, intent["date"], count)
        if output.exists():
            if digest(output) != before:
                raise ValueError("同一店铺在本轮已有不同内容的原件副本")
        else:
            shutil.copyfile(source, partial)
            if digest(partial) != before or digest(source) != before:
                raise ValueError("原件与复制件 SHA-256 不一致")
            os.replace(partial, output)
    except (BadZipFile, ET.ParseError, OSError, KeyError, IndexError, ValueError, OverflowError) as exc:
        message = str(exc) if type(exc) is ValueError else "XLSX 不可读或复制校验失败"
        raise StepError("xlsx_validation", "xlsx_invalid", message) from None
    finally:
        partial.unlink(missing_ok=True)
    checked = source.stat()
    if (birth_ns(checked), checked.st_size, checked.st_mtime_ns) != candidate[1:]:
        raise StepError("xlsx_validation", "source_changed", "校验期间原始下载文件发生变化")
    return {"sourceName": name, "sourceCreatedNs": birth_ns(stat), "sourceModifiedNs": stat.st_mtime_ns,
            "sizeBytes": stat.st_size, "sha256": before, **validation}
