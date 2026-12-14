"""Single entry point for the local US Temu daily reports candidate."""

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import msvcrt
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
from zipfile import BadZipFile, ZIP_STORED, ZipFile
from xml.etree import ElementTree as ET

from report_files import begin_intent, digest, export_name, read_xlsx, save_export
from ziniao import BASE, CLI, StepError, ZiNiao, discover_windows, verified_empty_hub, verified_report_home

VERSION = "temu-20261214-login"
FROZEN = ("README.md", "report_files.py", "roster.json", "self_check.py", "temu-page.js", "temu_run.py", "ziniao.py")
ORCA = Path("C:/Users/xiehu/AppData/Local/Programs/orca/resources/bin/orca.exe")
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
DONE = {"downloaded", "no_data", "failed"}
OK = {"downloaded", "no_data"}
DATED = {"trial", "daily"}
PRE_EXPORT_STAGES = {"open_window", "reopen_window", "seller_home", "shop_identity", "us_seller_center",
                     "product_ads", "report_entry", "report_type", "report_date", "report_count"}
TRANSPORT_TIMEOUTS = {"cli_timeout", "bridge_timeout", "window_unavailable"}


def now():
    return datetime.now(SHANGHAI)


def stamp():
    return now().isoformat(timespec="milliseconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic_write(path, data):
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(data.encode("utf-8") if isinstance(data, str) else data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def receipt(path, value):
    atomic_write(path, dump(value))


def fingerprint():
    files = {name: digest(BASE / name) for name in FROZEN}
    canonical = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"version": VERSION, "candidateSha256": sha256(canonical).hexdigest(), "files": files}


def print_json(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def clean_id(run_id):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,79}", run_id) or re.fullmatch(
        r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])", run_id
    ):
        raise ValueError("run-id 应是 2–80 位英文字母、数字、短横线或下划线，且不能是设备保留字")
    return run_id


def previous_day():
    return (now().date() - timedelta(days=1)).isoformat()


def location(kind, run_id, report_date=None):
    run_id = clean_id(run_id)
    root = BASE / "runs" / kind
    if kind in DATED:
        if report_date:
            report_date = date.fromisoformat(report_date).isoformat()
        else:
            matches = [path for path in root.glob(f"????-??-??/{run_id}") if path.is_dir()]
            if len(matches) > 1:
                raise ValueError("该运行 ID 在多个日期出现，请指定 --report-date")
            if matches:
                report_date = matches[0].parent.name
        folder = root / (report_date or previous_day()) / run_id
    else:
        folder = root / run_id
    if not folder.resolve().is_relative_to(BASE):
        raise ValueError("运行目录必须在当前候选目录内")
    return folder


@contextmanager
def live_lock():
    BASE.mkdir(exist_ok=True)
    with (BASE / "live.lock").open("a+b") as stream:
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError("已有试跑或探测在操作紫鸟，等待现有执行结束") from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def queues(roster):
    if roster.get("schema") != 1 or not roster.get("revision") or not roster.get("sources"):
        raise ValueError("负责人清单缺少来源、修订或版本")
    shops = roster.get("shops", [])
    windows = roster.get("windows", {})
    codes = set()
    names = set()
    include, exclude = [], []
    for shop in shops:
        subject, name, code = shop.get("subject"), shop.get("name"), shop.get("code")
        owner = shop.get("owner")
        if type(subject) is not int or subject < 1 or not isinstance(name, str) or not name.strip() or \
           not re.fullmatch(r"\d{10,20}", str(code)) or type(code) is not str:
            raise ValueError("负责人清单包含无效的主体、店名或代码")
        if code in codes or (subject, name.casefold()) in names:
            raise ValueError("负责人清单的店铺代码或同一主体内的完整店名重复")
        if owner is not None and (not isinstance(owner, str) or not owner.strip()):
            raise ValueError("负责人必须填写姓名或显式留空")
        codes.add(code)
        names.add((subject, name.casefold()))
        if owner is None:
            exclude.append({"shop": shop, "reason": "原清单无日常负责人"})
        elif owner == "吉米":
            exclude.append({"shop": shop, "reason": "吉米负责"})
        elif subject == 9 or shop.get("battery") is True or re.search(r"电池|batter(?:y|ies)", name, re.I):
            exclude.append({"shop": shop, "reason": "电池店铺"})
        else:
            window = windows.get(str(subject), {})
            if window.get("name") != f"temu 主体{subject} 报表下载专用" or not re.fullmatch(r"\d{10,20}", window.get("id", "")):
                raise ValueError(f"主体 {subject} 在负责人清单中缺少已授权的精确窗口名和 ID")
            source_name, rule = shop.get("source_name"), shop.get("identity")
            if not (rule == "name" and source_name == name or
                    rule == "unique_live_prefix" and isinstance(source_name, str) and 8 <= len(source_name) < len(name) and name.startswith(source_name) or
                    rule == "page_code" and source_name == ""):
                raise ValueError(f"店铺 {code} 的原始名称或现场身份核对规则不完整")
            include.append(shop)
    if not include:
        raise ValueError("最新负责人清单没有任何纳入的店铺")
    return include, exclude


def check_roster_source(roster):
    sources = roster["sources"]
    source_path = Path(sources.get("roster_image", ""))
    if not source_path.is_file() or digest(source_path) != sources.get("roster_image_sha256"):
        raise ValueError("负责人原始截图不可读或 SHA-256 与清单记录不符")
    try:
        result = subprocess.run(
            [str(ORCA), "bot", "item", "show", "6", "--json"], capture_output=True,
            timeout=12, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        parsed = json.loads(result.stdout.decode("utf-8-sig"))
        events = parsed["result"]["events"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise ValueError("本次无法从 Orca 读回负责人清单来源 item:6") from None
    if result.returncode or not parsed.get("ok"):
        raise ValueError("Orca 未确认当前负责人清单来源 item:6")
    image_events = [(ev["id"], Path(image["path"]).resolve())
                    for ev in events for image in ev.get("data", {}).get("images", []) if image.get("path")]
    if not image_events or image_events[-1][1] != source_path.resolve():
        raise ValueError("item:6 最新清单图片与运行输入不一致，需使用按最新 Owner 清单核过的 JSON")
    return {"item": 6, "event": image_events[-1][0], "checkedAt": stamp(),
            "imageSha256": sources["roster_image_sha256"], "ownerCorrections": sources.get("owner_corrections")}


def validate_page(page, shop, target_date):
    count = page.get("itemCount")
    if not (page.get("state") == "report_verified" and page.get("route") == "ads.temu.com/data-report.html"
            and page.get("shop") == shop["name"] and page.get("region") == "美国"
            and page.get("headerRegion") == "美国" and page.get("reportType") == "商品数据报表"
            and page.get("dates") == [target_date, target_date] and page.get("matchDates") is True
            and page.get("productActive") is True and page.get("loading") is False and page.get("hasTable") is True
            and type(count) is int and count >= 0 and page.get("countLabel")):
        return False
    return count > 0 or page.get("explicitZero") is True


def validate_identity(evidence, shop):
    if not (evidence.get("confirmed") is True and evidence.get("match") == shop["identity"] and
            evidence.get("regionalRegion") == "美国" and all(evidence.get(key) == shop["name"] for key in ("sellerCenterName", "regionalName", "adsName"))):
        return False
    if shop["identity"] == "unique_live_prefix":
        picker = evidence.get("picker") or {}
        return picker.get("listedName") == shop["name"] and picker.get("prefixMatches") == [shop["name"]]
    if shop["identity"] == "page_code":
        return evidence.get("pageCodeMatched") is True and evidence.get("pageCode") == shop["code"]
    return True


def slot_path(folder, code):
    return folder / "stores" / (code + ".json")


def new_record(shop, run):
    return {"runId": run["runId"], "date": run["reportDate"], "region": "美国",
            "shop": shop, "status": "unchecked", "attempts": []}


def observe_download(folder, record, ticket, *, seconds):
    name = f"{record['shop']['subject']:02d}_{record['shop']['code']}_US_{record['date']}.xlsx"
    relative = "originals/" + name
    result = save_export(ticket, folder / relative, record["page"]["itemCount"], seconds=seconds)
    record["file"] = {"path": relative, **result}
    record["status"] = "downloaded"


def transient_before_export(error, shop):
    if not error or error.get("retryable") is not True:
        return False
    stage, reason = error.get("stage"), error.get("reason")
    page = error.get("page") or {}
    if stage in PRE_EXPORT_STAGES and reason in TRANSPORT_TIMEOUTS and not page:
        return True
    if stage == "seller_home" and reason == "seller_entry_target_missing":
        return True
    if stage == "seller_home" and reason == "page_ready_timeout":
        return page.get("state") == "hub_loading" and verified_empty_hub(page)
    if (stage in {"us_seller_center", "product_ads"} and reason == "new_tab_timeout"
            and page.get("state") in {"no_modal", "us_requested", "ads_requested"}):
        return page.get("shop") == shop["name"] and page.get("region", "美国") == "美国"
    if stage == "report_entry" and reason == "report_route_timeout":
        return verified_report_home(page, shop["name"])
    if stage == "report_type" and reason == "report_control_timeout":
        return page.get("state") == "type_unconfirmed" and page.get("route") == "ads.temu.com/data-report.html"
    if stage == "report_count" and reason == "report_read_timeout":
        return (page.get("state") == "report_pending" and page.get("shop") == shop["name"]
                and page.get("headerRegion") == "美国" and page.get("region") == "美国")
    return False


def recoverable_first_pass(attempts, shop):
    return (
        [attempt.get("number") for attempt in attempts] == [1, 2]
        and all(attempt.get("finishedAt") and not attempt.get("deferred")
                and transient_before_export(attempt.get("error"), shop)
                and not any(step.get("stage") in {"export_click", "download_recovery"} for step in attempt["steps"])
                for attempt in attempts)
    )


def can_defer(record):
    return (record["status"] == "failed" and "downloadIntent" not in record and "file" not in record
            and recoverable_first_pass(record["attempts"], record["shop"])
            and record.get("failure") == record["attempts"][-1].get("error"))


def process_shop(folder, run, shop, window, driver_factory=ZiNiao, *, deferred=False):
    path = slot_path(folder, shop["code"])
    record = read_json(path) if path.exists() else new_record(shop, run)
    if deferred:
        if not can_defer(record):
            return record
    elif record["status"] in DONE:
        return record
    attempts = record["attempts"]

    def persist():
        receipt(path, record)

    def checkpoint(stage, state, details):
        if state == "dedicated_reset_reserved":
            resets = run.setdefault("dedicatedWindowResets", {})
            window_id = details["storeId"]
            if (window_id != window["id"] or details["windowName"] != window["name"]
                    or "downloadIntent" in record):
                raise StepError(stage, "dedicated_reset_scope_unconfirmed", "复位申请与当轮授权专用窗或导出状态不符")
            if window_id in resets:
                raise StepError(stage, "dedicated_reset_already_reserved", "本轮同一专用窗口已记账一次复位")
            # Persist before closing so interrupted or deferred attempts cannot close the window twice.
            resets[window_id] = {"at": stamp(), "shopCode": shop["code"], **details}
            receipt(folder / "run.json", run)
        if state == "window_close_requested" and details["storeId"] in run.get("dedicatedWindowResets", {}):
            raise StepError(stage, "dedicated_reset_already_reserved", "本轮同一专用窗口已记账一次复位")
        if state == "window_open_ack" and details.get("downloadFolder") and details.get("storeId") == window["id"]:
            record["boundDownloadFolder"] = details["downloadFolder"]
        record["currentStage"] = stage
        record["updatedAt"] = stamp()
        if record["attempts"]:
            record["attempts"][-1]["steps"].append({"at": stamp(), "stage": stage, "state": state, **details})
        persist()

    def fail(exc):
        record["failure"] = exc.record()
        record["status"] = "failed"

    if record.get("downloadIntent"):
        checkpoint("download_recovery", "resume_without_second_click", {})
        try:
            observe_download(folder, record, record["downloadIntent"], seconds=6)
        except StepError as exc:
            fail(exc)
        record["finishedAt"] = stamp()
        if attempts and "finishedAt" not in attempts[-1]:
            attempts[-1]["finishedAt"] = record["finishedAt"]
            if "failure" in record:
                attempts[-1]["error"] = record["failure"]
        record.pop("currentStage", None)
        persist()
        return record

    if not window:
        fail(StepError("window_scope", "dedicated_window_unavailable", "紫鸟当前列表中缺少该主体的精确专用窗口或 ID 不一致"))
        record["finishedAt"] = stamp()
        persist()
        return record

    record["status"] = "working"
    if attempts and "finishedAt" not in attempts[-1]:
        attempts[-1]["finishedAt"] = stamp()
        interrupted = StepError(record.get("currentStage") or "shop_start", "worker_interrupted",
                                "上次进程在导出前中断")
        attempts[-1]["error"] = interrupted.record()
        if attempts[-1].get("deferred"):
            fail(interrupted)
    if deferred:
        record.pop("failure", None)
        record.pop("finishedAt", None)
    attempt_limit = 3 if deferred else 2
    for attempt_number in range(len(attempts) + 1, attempt_limit + 1):
        attempt = {"number": attempt_number, "reopen": attempt_number >= 2, "startedAt": stamp(), "steps": []}
        if deferred:
            attempt["deferred"] = True
        attempts.append(attempt)
        checkpoint("shop_start", "deferred_started" if deferred else "started", {"window": window})
        driver = None
        try:
            if deferred and previous_day() != run["reportDate"]:
                raise StepError("deferred", "deferred_report_date_changed", "补做开始时北京时间业务日已改变")
            driver = driver_factory(shop, window, run["reportDate"], checkpoint)
            observation = driver.prepare(reopen=attempt["reopen"], known_download_folder=record.get("boundDownloadFolder"))
            if deferred and previous_day() != run["reportDate"]:
                raise StepError("deferred", "deferred_report_date_changed", "补做核验期间北京时间业务日已改变")
            page, identity = observation["page"], observation["identity"]
            record.update(page=page, identity=identity, pageObservedAt=stamp(), pageTarget=observation["target"])
            checkpoint("page_verified", "observed", {"target": observation["target"]})
            if not validate_page(page, shop, run["reportDate"]):
                raise StepError("page_validation", "page_unconfirmed", "实际页面无法确认店铺、美国区、报表类型、起止日期和条数")
            if not validate_identity(identity, shop):
                raise StepError("shop_identity", "identity_unconfirmed",
                                f"清单代码 {shop['code']} 未和实际显示名 {shop['name']} 独立对上，留待核对", observations=page)
            count = page["itemCount"]
            if count == 0:
                record["status"] = "no_data"
            else:
                if page.get("downloadReady") is not True:
                    raise StepError("export_click", "export_button_unconfirmed", "当页没有唯一可用的报表下载控件", observations=page)
                ticket = begin_intent(Path(observation["download_folder"]), run["reportDate"])
                record["downloadIntent"] = ticket
                checkpoint("export_click", "intent_saved", {"target": observation["target"]})
                try:
                    clicked = driver.export(observation["target"], count)
                except StepError as exc:
                    ticket["clickError"] = exc.record()
                    checkpoint("export_click", "click_result_unknown", {})
                else:
                    ticket["clickState"] = clicked.get("state")
                    ticket["pageAtClick"] = clicked
                    if ticket["clickState"] != "download_clicked":
                        raise StepError("export_click", ticket["clickState"] or "export_precondition_changed",
                                        "下载点击前页面条件或下载按钮发生变化", observations=clicked)
                    checkpoint("export_click", "click_observed", {})
                observe_download(folder, record, ticket, seconds=48)
            attempt["finishedAt"] = stamp()
            break
        except StepError as exc:
            attempt["error"] = exc.record()
            attempt["finishedAt"] = stamp()
            if not exc.retry or attempt_number == attempt_limit or record.get("downloadIntent"):
                fail(exc)
                break
            checkpoint(exc.stage, "reopen_retry_reserved", {})
        finally:
            if driver is not None and hasattr(driver, "cleanup_owned_tabs"):
                driver.cleanup_owned_tabs()
    else:
        if record["status"] not in DONE:
            fail(StepError(record.get("currentStage", "shop_start"), "retry_budget_exhausted", "已达到本店一次重开和重试上限"))
    record["finishedAt"] = stamp()
    record.pop("currentStage", None)
    persist()
    return record


def pack(folder, records):
    zip_path = folder / "originals.zip"
    temp = folder / (".originals." + uuid.uuid4().hex + ".tmp")
    originals = [record["file"] for record in records if record["status"] == "downloaded"]
    try:
        with ZipFile(temp, "x", compression=ZIP_STORED) as archive:
            for info in originals:
                source = folder / info["path"]
                if not source.is_file() or digest(source) != info["sha256"]:
                    raise ValueError("本轮原件副本已变化，无法生成交付 ZIP")
                archive.write(source, info["path"])
        with ZipFile(temp) as archive:
            if archive.testzip():
                raise ValueError("本轮 ZIP 自检失败")
            for info in originals:
                if sha256(archive.read(info["path"])).hexdigest() != info["sha256"]:
                    raise ValueError("本轮 ZIP 内的 XLSX 与已校验原件不一致")
        os.replace(temp, zip_path)
    finally:
        temp.unlink(missing_ok=True)
    return {"path": zip_path.name, "entries": len(originals), "sha256": digest(zip_path)}


def summary_text(run, manifest):
    counts = manifest["counts"]
    lines = [
        f"# Temu 美国区商品数据日报 {run['reportDate']}",
        "", f"运行 {run['runId']} · {run['kind']} · {run['startedAt']} 至 {manifest['finishedAt']}",
        f"版本 {run['candidate']['version']} · SHA-256 {run['candidate']['candidateSha256']}",
        f"应处理 {len(run['queue'])} 家 · 已下载 {counts.get('downloaded', 0)} · 页面零项 {counts.get('no_data', 0)} · 失败 {counts.get('failed', 0)} · 未查 {counts.get('unchecked', 0)}",
        "整轮业务核验通过。" if manifest["businessComplete"] else "整轮业务核验未通过。原件 ZIP 包含本轮已下载且核验通过的部分。",
        "", "| 主体 | 店铺 / 清单代码 | 本轮项数 | 状态 |", "| --- | --- | ---: | --- |",
    ]
    for record in manifest["results"]:
        shop = record["shop"]
        count = record.get("page", {}).get("itemCount")
        status = record["status"]
        if status == "downloaded":
            label = "新下载，工作表与页面项数一致"
        elif status == "no_data":
            label = "页面零项"
        elif status == "failed":
            error = record["failure"]
            label = f"未完成 · {error['stage']} · {error['message']}"
        else:
            label = "尚未检查"
        if any(attempt.get("deferred") for attempt in record["attempts"]):
            label += " · 本轮延后补做"
        lines.append(f"| {shop['subject']} | {shop['name']} / {shop['code']} | {count if count is not None else '—'} | {label} |")
    lines += ["", "排除店铺"]
    lines += [f"- 主体 {x['shop']['subject']} {x['shop']['name']} · {x['reason']}" for x in run["excluded"]]
    if not run["excluded"]:
        lines.append("- 无")
    return "\n".join(lines) + "\n"


def finalize(folder, run):
    records = []
    for shop in run["queue"]:
        path = slot_path(folder, shop["code"])
        records.append(read_json(path) if path.exists() else new_record(shop, run))
    counts = Counter(record["status"] for record in records)
    full = len(records) == len(run["queue"]) > 0 and all(record["status"] in OK for record in records)
    manifest = {
        "schema": 1, "runId": run["runId"], "kind": run["kind"], "reportDate": run["reportDate"],
        "candidate": run["candidate"], "rosterSha256": run["rosterSha256"],
        "startedAt": run["startedAt"], "finishedAt": stamp(),
        "initialSweepFinishedAt": run["initialSweepFinishedAt"],
        "businessComplete": full and not run.get("scopeIssues"), "counts": dict(counts),
        "results": records, "scopeIssues": run.get("scopeIssues", []),
        "archive": pack(folder, records),
    }
    atomic_write(folder / "summary.md", summary_text(run, manifest))
    receipt(folder / "manifest.json", manifest)
    return manifest


def begin(folder, kind, run_id, roster, roster_data, source, queue, excluded, candidate, windows,
          *, scope_issues=None, source_failure=None, report_date=None):
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.mkdir(exist_ok=False)
    (folder / "originals").mkdir()
    (folder / "stores").mkdir()
    atomic_write(folder / "roster.snapshot.json", roster_data)
    started = now()
    run = {
        "schema": 1, "runId": run_id, "kind": kind, "reportDate": report_date or (started.date() - timedelta(days=1)).isoformat(),
        "timezone": "Asia/Shanghai", "scope": "US / 商品推广 / 商品数据报表", "startedAt": started.isoformat(),
        "candidate": candidate, "rosterVersion": roster["revision"],
        "rosterSha256": sha256(roster_data).hexdigest(), "rosterSource": source,
        "queue": queue, "excluded": excluded, "windows": windows,
        "scopeIssues": scope_issues or [], "windowListFailure": source_failure,
    }
    receipt(folder / "run.json", run)
    for shop in queue:
        receipt(slot_path(folder, shop["code"]), new_record(shop, run))
    return run


def collect_windows(roster):
    try:
        windows = discover_windows()
    except StepError as exc:
        return {}, [str(exc)], exc.record()
    expected = roster["windows"]
    recognized = {}
    for subject, target in expected.items():
        exact = [window for window in windows
                 if window.get("storeId") == target["id"] and window.get("storeName") == target["name"]
                 and str(window.get("platformName", "")).startswith("Temu-")]
        if len(exact) == 1:
            recognized[subject] = dict(target, platform=exact[0]["platformName"])
    known_names = {x["name"] for x in expected.values()}
    unexpected = sorted({x.get("storeName", "") for x in windows} - known_names)
    issues = [f"紫鸟出现清单未注明的专用窗口 {name}，需要核对最新负责人范围" for name in unexpected if name]
    return recognized, issues, None


def run_queue(folder, run, driver_factory=ZiNiao):
    pending = []
    for shop in run["queue"]:
        window = run["windows"].get(str(shop["subject"]))
        record = process_shop(folder, run, shop, window, driver_factory)
        print_json({"event": "store", "runId": run["runId"], "code": shop["code"], "name": shop["name"],
                    "status": record["status"], "count": record.get("page", {}).get("itemCount"),
                    "failure": record.get("failure", {}).get("reason")})
        if window and can_defer(record):
            pending.append((shop, window))
    if "initialSweepFinishedAt" not in run:
        run["initialSweepFinishedAt"] = stamp()
        receipt(folder / "run.json", run)
    for shop, window in pending:
        record = process_shop(folder, run, shop, window, driver_factory, deferred=True)
        print_json({"event": "deferred_store", "runId": run["runId"], "code": shop["code"], "name": shop["name"],
                    "status": record["status"], "count": record.get("page", {}).get("itemCount"),
                    "failure": record.get("failure", {}).get("reason")})
    return finalize(folder, run)


def verify(folder, expected, expected_roster=None):
    run = read_json(folder / "run.json")
    manifest = read_json(folder / "manifest.json")
    roster = read_json(folder / "roster.snapshot.json")
    complete_queue, exclusions = queues(roster)
    queue = run["queue"]
    errors = []
    kind = run["kind"]
    report_date = run["reportDate"]
    started = datetime.fromisoformat(run["startedAt"]).astimezone(SHANGHAI)
    finished = datetime.fromisoformat(manifest["finishedAt"]).astimezone(SHANGHAI)
    sweep_finished = datetime.fromisoformat(run["initialSweepFinishedAt"]).astimezone(SHANGHAI)
    if not started <= sweep_finished <= finished or manifest.get("initialSweepFinishedAt") != run["initialSweepFinishedAt"]:
        errors.append("逐店首遍完成时间缺失或与结算清单不一致")
    directory_scope = folder.parent.parent.name if kind in DATED else folder.parent.name
    if run["runId"] != folder.name or manifest["runId"] != folder.name or kind != directory_scope or (
            kind in DATED and folder.parent.name != report_date):
        errors.append("目录、运行记录、清单的运行标识不一致")
    if kind != manifest["kind"] or finished < started or report_date != (started.date() - timedelta(days=1)).isoformat() or manifest["reportDate"] != report_date:
        errors.append("起止时间或北京时间昨天的口径不一致")
    if expected != run["candidate"] or expected != manifest["candidate"]:
        errors.append("运行记录和候选 SHA-256 不一致")
    if run["rosterSha256"] != digest(folder / "roster.snapshot.json") or run["rosterSha256"] != manifest["rosterSha256"]:
        errors.append("运行的负责人清单 SHA-256 不一致")
    if expected_roster is not None and run["rosterSha256"] != digest(expected_roster):
        errors.append("运行的负责人清单与指定 Owner 清单不一致")
    if kind in DATED and (queue != complete_queue or run["excluded"] != exclusions):
        errors.append("正式验收队列与本轮负责人清单的筛选结果不同")
    if kind == "probe" and (len(queue) != 1 or queue[0] not in complete_queue):
        errors.append("单店探测范围不符")
    if len(queue) == 0 or not (folder / "summary.md").is_file():
        errors.append("本轮缺少队列或可读汇总")
    recorded = manifest["results"]
    actual_codes = [x["shop"]["code"] for x in recorded]
    if actual_codes != [shop["code"] for shop in queue] or len(actual_codes) != len(set(actual_codes)):
        errors.append("逐店结果缺失、重复或顺序与核验队列不一致")
    code_files = {p.name for p in (folder / "stores").glob("*.json")}
    if code_files != {f"{shop['code']}.json" for shop in queue}:
        errors.append("逐店记录目录缺项或出现额外店铺")
    pending = []
    entries = {}
    for shop, record in zip(queue, recorded):
        code = shop["code"]
        if record.get("shop") != shop or record.get("runId") != run["runId"] or record.get("region") != "美国" or record.get("date") != report_date:
            errors.append(f"{code} 的记录与队列、运行标识、站点或日期不一致")
            continue
        row_path = slot_path(folder, code)
        if not row_path.is_file() or read_json(row_path) != record:
            errors.append(f"{code} 的逐店记录与汇总结果不一致")
        status = record["status"]
        attempts = record["attempts"]
        retried = [attempt for attempt in attempts if attempt.get("deferred")]
        if len(attempts) > 2 or retried:
            if (len(attempts) != 3 or retried != [attempts[-1]] or attempts[-1].get("number") != 3
                    or attempts[-1].get("reopen") is not True
                    or not recoverable_first_pass(attempts[:-1], shop)
                    or any(datetime.fromisoformat(attempt["finishedAt"]).astimezone(SHANGHAI) > sweep_finished
                           for attempt in attempts[:-1])):
                errors.append(f"{code} 的补做次数或首遍失败证据不符")
                continue
            retry_start = datetime.fromisoformat(retried[0]["startedAt"]).astimezone(SHANGHAI)
            retry_end = datetime.fromisoformat(retried[0]["finishedAt"]).astimezone(SHANGHAI)
            if not sweep_finished <= retry_start <= retry_end <= finished:
                errors.append(f"{code} 的补做时间超出本轮")
                continue
            if status in OK and ((retry_end.date() - timedelta(days=1)).isoformat() != report_date
                                 or not retry_start <= datetime.fromisoformat(record["pageObservedAt"]).astimezone(SHANGHAI) <= retry_end):
                errors.append(f"{code} 的页面证据不属于同业务日补做")
                continue
            ticket = record.get("downloadIntent")
            if ticket and ticket.get("issuedNs", 0) < int(retry_start.timestamp() * 1e9):
                errors.append(f"{code} 的导出意图早于本轮补做")
                continue
        if status not in OK:
            pending.append({"code": code, "name": shop["name"], "status": status, "failure": record.get("failure")})
            if status == "failed" and not record.get("failure", {}).get("stage"):
                errors.append(f"{code} 的失败记录缺少阶段")
            continue
        page = record.get("page", {})
        identity = record.get("identity", {})
        if not validate_page(page, shop, report_date) or not validate_identity(identity, shop):
            errors.append(f"{code} 的实际页面或身份核验条件不足")
            continue
        if not started <= datetime.fromisoformat(record["pageObservedAt"]).astimezone(SHANGHAI) <= finished:
            errors.append(f"{code} 的页面证据时间不在本轮窗口内")
        if status == "no_data":
            if page["itemCount"] != 0 or record.get("file") or record.get("downloadIntent"):
                errors.append(f"{code} 的零项记录不符")
            continue
        evidence = record.get("file", {})
        ticket = record.get("downloadIntent", {})
        expected_path = f"originals/{shop['subject']:02d}_{code}_US_{report_date}.xlsx"
        source_name = evidence.get("sourceName", "")
        issued = ticket.get("issuedNs", 0)
        if (evidence.get("path") != expected_path or expected_path in entries or ticket.get("date") != report_date
                or not export_name(source_name, report_date) or source_name in ticket.get("beforeNames", [])
                or not int(started.timestamp() * 1e9) <= issued <= int(finished.timestamp() * 1e9)
                or evidence.get("sourceCreatedNs", 0) < issued or evidence.get("sourceModifiedNs", 0) < issued
                or (ticket.get("clickState") != "download_clicked" and not ticket.get("clickError")
                    and not any(step.get("state") == "resume_without_second_click"
                                for attempt in record["attempts"] for step in attempt["steps"]))):
            errors.append(f"{code} 的当轮文件归属或时间证据不足")
            continue
        clicked = ticket.get("pageAtClick")
        if clicked and (clicked.get("shop"), clicked.get("region"), clicked.get("dates"), clicked.get("itemCount")) != (
            page["shop"], page["region"], page["dates"], page["itemCount"]
        ):
            errors.append(f"{code} 的点击时页面条件与复核结果不一致")
        file = folder / expected_path
        try:
            checks = read_xlsx(file, report_date, page["itemCount"])
            if any(evidence.get(k) != v for k, v in checks.items()) or digest(file) != evidence.get("sha256") or \
                    file.stat().st_size != evidence.get("sizeBytes"):
                errors.append(f"{code} 的 XLSX 内容、行数或散列不一致")
        except (OSError, BadZipFile, ET.ParseError, ValueError, KeyError, IndexError, OverflowError):
            errors.append(f"{code} 的 XLSX 复核失败")
        entries[expected_path] = evidence.get("sha256")
    try:
        archive_path = folder / "originals.zip"
        metadata = manifest["archive"]
        if metadata["path"] != archive_path.name or metadata["entries"] != len(entries) or metadata["sha256"] != digest(archive_path):
            errors.append("ZIP 路径、条目数或散列不一致")
        with ZipFile(archive_path) as archive:
            if sorted(archive.namelist()) != sorted(entries) or archive.testzip():
                errors.append("ZIP 内有缺漏、重复或损坏条目")
            else:
                for name, checksum in entries.items():
                    if sha256(archive.read(name)).hexdigest() != checksum:
                        errors.append(f"ZIP 原件副本散列不一致 {name}")
    except (OSError, BadZipFile, KeyError, RuntimeError):
        errors.append("原件 ZIP 无法独立读取")
    computed_complete = not pending and not errors and not run.get("scopeIssues")
    if manifest.get("scopeIssues") != run.get("scopeIssues") or bool(manifest.get("businessComplete")) != bool(computed_complete):
        errors.append("汇总的业务结论与逐店复核不一致")
    if manifest.get("counts") != dict(Counter(row["status"] for row in recorded)):
        errors.append("汇总状态计数与逐店结果不一致")
    return {"runId": run["runId"], "kind": kind, "reportDate": report_date,
            "candidateSha256": expected["candidateSha256"], "verified": not errors,
            "businessComplete": bool(computed_complete and not errors),
            "eligibleForAcceptance": kind == "trial" and bool(computed_complete and not errors),
            "scopeIssues": run.get("scopeIssues", []), "pending": pending, "errors": errors,
            "counts": manifest["counts"], "archiveSha256": manifest["archive"]["sha256"],
            "files": {"manifest": str(folder / "manifest.json"), "summary": str(folder / "summary.md"),
                      "archive": str(folder / "originals.zip")}}


def run_live(args, candidate):
    kind = "probe" if args.mode == "probe" else args.kind
    business_date = previous_day()
    folder = location(kind, args.run_id, business_date)
    if kind in DATED:
        ready = read_json(BASE / "ready.json")
        if ready.get("status") != "ready" or ready.get("candidate") != candidate:
            raise ValueError("候选未冻结，或与 ready.json 中的版本和散列不一致")
    with live_lock():
        if args.resume:
            run = read_json(folder / "run.json")
            if (run["candidate"] != candidate or run["reportDate"] != business_date
                    or run["rosterSha256"] != digest(args.roster)
                    or run["rosterSha256"] != digest(folder / "roster.snapshot.json")):
                raise ValueError("仅能恢复同一候选、同一清单、同一北京时间业务日的未完成运行")
            if not (folder / "manifest.json").exists():
                run_queue(folder, run)
        else:
            if folder.exists() or kind in DATED and any(
                path.is_dir() for path in (BASE / "runs" / kind).glob(f"????-??-??/{args.run_id}")
            ):
                raise ValueError("该运行 ID 已存在，请使用新的 ID；中断的原轮可显式传 --resume")
            raw = args.roster.read_bytes()
            roster = json.loads(raw.decode("utf-8-sig"))
            queue, excluded = queues(roster)
            source = check_roster_source(roster)
            if kind == "probe":
                queue = [shop for shop in queue if shop["code"] == args.store_code]
                if len(queue) != 1:
                    raise ValueError("单店探测只允许最新清单内一个已纳入的店铺代码")
            windows, issues, source_failure = collect_windows(roster)
            run = begin(folder, kind, args.run_id, roster, raw, source, queue, excluded, candidate, windows,
                        scope_issues=issues, source_failure=source_failure, report_date=business_date)
            print_json({"event": "started", "runId": args.run_id, "date": run["reportDate"],
                        "directory": str(folder), "expected": len(queue), "candidateSha256": candidate["candidateSha256"]})
            run_queue(folder, run)
        result = verify(folder, candidate, args.roster)
        print_json(result)
        return 0 if result["businessComplete"] else 2


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for name in ("run", "probe"):
        command = commands.add_parser(name)
        command.add_argument("--run-id", required=True)
        command.add_argument("--roster", type=Path, default=BASE / "roster.json")
        command.add_argument("--resume", action="store_true")
        command.add_argument("--expect-sha256")
        if name == "probe":
            command.add_argument("--store-code", required=True)
        else:
            command.add_argument("--kind", choices=("trial", "daily"), default="trial")
    review = commands.add_parser("verify")
    review.add_argument("--run-id", required=True)
    review.add_argument("--kind", choices=("trial", "daily", "probe", "self-test"), default="trial")
    review.add_argument("--report-date", help="YYYY-MM-DD，验收旧目录或重复 ID 时可明确指定")
    review.add_argument("--expect-sha256")
    review.add_argument("--roster", type=Path, help="校验本轮输入是否与指定 Owner 清单字节一致")
    checks = commands.add_parser("self-test")
    checks.add_argument("--run-id", required=True)
    commands.add_parser("fingerprint")
    args = parser.parse_args()
    try:
        candidate = fingerprint()
        pinned = getattr(args, "expect_sha256", None)
        if pinned and pinned.lower() != candidate["candidateSha256"]:
            raise ValueError("本机候选 SHA-256 与指定的冻结值不一致")
        if args.mode == "fingerprint":
            print_json(candidate)
            return 0
        if args.mode == "verify":
            result = verify(location(args.kind, args.run_id, args.report_date), candidate, args.roster)
            print_json(result)
            return 0 if result["verified"] and (result["eligibleForAcceptance"] if args.kind == "trial" else result["businessComplete"]) else 2
        if args.mode == "self-test":
            from self_check import check_cases
            return check_cases(args.run_id, candidate)
        return run_live(args, candidate)
    except (FileNotFoundError, UnicodeError, KeyError, TypeError, RuntimeError, ValueError, OSError, ET.ParseError, BadZipFile) as exc:
        message = str(exc) if type(exc) is ValueError else type(exc).__name__
        print_json({"error": message, "mode": args.mode, "runId": getattr(args, "run_id", None)})
        return 3


if __name__ == "__main__":
    sys.exit(main())
