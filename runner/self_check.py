"""Replay the failure modes without calling ZiNiao or counting a formal round."""

from pathlib import Path
import json
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from xml.sax.saxutils import escape

from report_files import FILE_PREFIX
from ziniao import (ADS_INDEX_ROUTE, ADS_INDEX_URL, ADS_REPORT_ROUTE, ADS_REPORT_URL,
                    HOME_URL, SHOP_HUB_ROUTE, SHOP_HUB_URL, US, StepError, ZiNiao, command_failure)
import temu_run as runner

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"


def fixture_xlsx(path):
    def row(n, values):
        cells = "".join(
            f'<c r="{chr(65+i)}{n}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
            for i, value in enumerate(values)
        )
        return f'<row r="{n}">{cells}</row>'
    rows = [
        row(1, ["商品名称", "当前区域", "商品站点", "商品ID", "SPU ID"]),
        row(2, ["共1项", "美国", "全部"]),
        row(3, ["Synthetic test product", "美国", "US", "1", "2"]),
    ]
    with ZipFile(path, "x") as workbook:
        workbook.writestr("xl/workbook.xml", f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets><sheet name="Data" sheetId="1" r:id="r1"/></sheets></workbook>')
        workbook.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{PACKAGE}"><Relationship Id="r1" Target="worksheets/sheet1.xml" Type="{REL}/worksheet"/></Relationships>')
        workbook.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{NS}"><sheetData>{"".join(rows)}</sheetData></worksheet>')


def make_page(shop, date, count):
    return {"state": "report_verified", "route": "ads.temu.com/data-report.html", "shop": shop["name"],
            "region": "美国", "headerRegion": "美国", "reportType": "商品数据报表",
            "dates": [date, date], "dateControls": [date, date], "matchDates": True, "loading": False,
            "productActive": True, "hasTable": True, "itemCount": count, "countLabel": f"共{count}项",
            "explicitZero": count == 0, "downloadReady": True}


def check_regional_wait(shop, window, date):
    stage = "us_seller_center"
    target = "fixture-regional"
    ready = dict(state="regional_ready", route="agentseller-us.temu.com/", shop=shop["name"], region="美国")
    blank = dict(ready, state="regional_loading", shop="")
    dash = dict(blank, shop="-")
    switched = dict(state="us_switch_clicked", route="agentseller-us.temu.com/auth/authentication",
                    fromShop="Responsible Sales", to=shop["name"])
    switch_waiting = dict(switched, state="us_switch_waiting")

    class FakeClock:
        def __init__(self):
            self.elapsed = 0.0

        def monotonic(self):
            return self.elapsed

        def sleep(self, seconds):
            self.elapsed += seconds

    def exercise(sequence):
        clock = FakeClock()
        steps = []
        calls = []
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: steps.append((state, evidence)))

        def next_page(*args, **kwargs):
            sample = sequence[min(len(calls), len(sequence) - 1)]
            calls.append(kwargs["switchAllowed"])
            return sample

        with patch("ziniao.time", clock), patch.object(driver, "page", side_effect=next_page):
            try:
                result = driver.login_read(target, stage, "regional", "regional_ready")
            except StepError as exc:
                result = exc.record()
        return result, calls, steps, round(clock.elapsed, 2)

    restored, reads, trace, elapsed = exercise([dash, blank, ready, ready])
    recovered_after_switch, switch_reads, switch_trace, _ = exercise([switched, switch_waiting, dash, ready, ready])
    timed_out, timeout_reads, _, timeout_elapsed = exercise([dash])
    wrong, wrong_reads, _, wrong_elapsed = exercise([dict(ready, state="us_identity_mismatch", shop="Other live shop")])
    region, region_reads, _, _ = exercise([dict(ready, state="us_region_mismatch", region="全球")])
    states = [state for state, _ in trace]
    passed = (
        restored == ready and len(reads) == 4 and elapsed == 2.1 and
        states == ["regional_loading", "regional_loading", "regional_identity_first_read", "regional_ready"] and
        recovered_after_switch == ready and switch_reads == [True, False, False, False, False] and
        [s for s, _ in switch_trace].count("us_switch_clicked") == 1 and
        timed_out["reason"] == "page_ready_timeout" and timed_out["retryable"] and
        16 <= timeout_elapsed <= 16.7 and len(timeout_reads) < 25 and
        wrong["reason"] == "us_identity_mismatch" and len(wrong_reads) == 1 and wrong_elapsed == 0 and
        region["reason"] == "us_region_mismatch" and len(region_reads) == 1
    )
    return {"case": "bounded-us-identity-wait", "passed": passed, "recoveredStates": states,
            "elapsedBeforeReady": elapsed, "persistedPlaceholderSeconds": timeout_elapsed,
            "persistedPlaceholderCalls": len(timeout_reads), "timeout": timed_out,
            "deniedWrongName": wrong["reason"], "deniedWrongRegion": region["reason"],
            "singleSwitchPermission": switch_reads}


def check_ads_first_read(shop, window, date):
    stage = "product_ads"
    target, source = "fresh-ads-target", "verified-regional-source"
    original = {target: {"url": "https://ads.temu.com/index.html"}}
    alternate = {"other-target": {"url": "https://ads.temu.com/index.html"}}
    ready = {"state": "ads_ready", "route": "ads.temu.com/index.html", "shop": shop["name"],
             "region": "美国", "readyState": "complete"}

    def error(code, message, exit_code=5):
        process = SimpleNamespace(stdout=b"", returncode=exit_code,
                                  stderr=json.dumps({"error": {"code": code, "message": message}}).encode("utf-8"))
        return command_failure(process, None, stage, False)

    generic = error("UNKNOWN", "unclassified browser command failure")
    denied = error("PERMISSION_DENIED", "access denied https://ads.temu.com/?secret=private")
    captcha = error("CAPTCHA_REQUIRED", "captcha required")
    wrong = dict(ready, state="ads_identity_or_region_mismatch", shop="Another actual shop")
    wrong_region = dict(ready, state="ads_identity_or_region_mismatch", region="全球")
    unapproved = dict(ready, state="ads_unapproved_confirmation")
    loading = dict(ready, state="ads_loading", shop="")
    blank = {"state": "unexpected_host", "route": "blank"}
    temporary_blank = {target: {"url": "about:blank"}}
    target_mismatch = StepError(stage, "page_target_mismatch", "回执返回了不同标签")
    checks = []

    def exercise(name, sequence, listings, expected, reads, relists, *, followup=None):
        steps = []
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: steps.append({"state": state, **evidence}))
        clock = FakeClock()
        listing_steps = listings if isinstance(listings, list) else None
        with (patch("ziniao.time", clock),
              patch.object(driver, "page", side_effect=sequence) as page,
              patch.object(driver, "pages", side_effect=listing_steps, return_value=listings) as tabs,
              patch.object(driver, "login_read", side_effect=followup or AssertionError("unexpected entry")) as entry):
            try:
                result = driver.load_new_ads(target, source)
                actual = result["state"]
            except StepError as exc:
                result = exc.record()
                actual = result["reason"]
        page_calls = [{"target": call.args[1], "action": call.args[2], "read": call.kwargs["read"],
                       "recovery": call.kwargs.get("recovery", False)} for call in page.call_args_list]
        correct = (
            actual == expected and len(page_calls) == reads and
            all(call["target"] == target and call["action"] == "ads_identity" and not call["read"] for call in page_calls)
            and [call["recovery"] for call in page_calls] == ([False, True] if reads == 2 else [False])
            and tabs.call_count == relists and entry.call_count == (1 if followup is not None else 0)
            and "secret=private" not in repr(result)
        )
        if name == "recover-same-target":
            correct = correct and result == ready and [step["state"] for step in steps] == [
                "ads_first_read_interrupted", "ads_recovery_relocated", "ads_recovery_read", "ads_ready"
            ]
            correct = correct and steps[0]["error"]["cliExitCode"] == 5 and steps[1]["originalTargetAuthorized"]
        if followup is not None and relists:
            correct = (correct and steps[0]["state"] == "ads_startup_read"
                       and steps[1]["state"] == "ads_followup_read_interrupted"
                       and steps[1]["transitionedFrom"] == source)
        if name == "followup-blank-then-exit-5":
            observations = [step["observation"] for step in steps if step["state"] == "ads_recovery_relocated"]
            correct = correct and observations == ["blank", "missing", "authorized"]
        checks.append({"scenario": name, "passed": correct, "outcome": actual,
                       "relistCalls": tabs.call_count, "reads": page_calls, "evidence": steps, "result": result})

    exercise("recover-same-target", [generic, ready], {**original, **alternate}, "ads_ready", 2, 1)
    exercise("ordinary-healthy-first-read", [ready], original, "ads_ready", 1, 0)
    exercise("missing-original-target", [generic], alternate, "ads_recovery_target_unconfirmed", 1, 16)
    exercise("original-target-redirected", [generic], {target: {"url": "https://agentseller-us.temu.com/"}},
             "ads_recovery_target_unconfirmed", 1, 1)
    exercise("wrong-cdp-target", [target_mismatch], original, "page_target_mismatch", 1, 0)
    exercise("actual-wrong-shop", [wrong], original, "ads_identity_or_region_mismatch", 1, 0)
    exercise("actual-wrong-region", [wrong_region], original, "ads_identity_or_region_mismatch", 1, 0)
    exercise("wrong-shop-after-interruption", [generic, wrong], original, "ads_identity_or_region_mismatch", 2, 1)
    exercise("explicit-permission-denied", [denied], original, "cli_permission_denied", 1, 0)
    exercise("explicit-captcha", [captcha], original, "captcha_or_security", 1, 0)
    exercise("unknown-confirmation", [unapproved], original, "ads_unapproved_confirmation", 1, 0)
    exercise("unknown-confirmation-after-interruption", [generic, unapproved], original, "ads_unapproved_confirmation", 2, 1)
    exercise("still-loading-after-interruption", [generic, loading], original, "ads_recovery_identity_unconfirmed", 2, 1)
    exercise("second-cli-failure", [generic, generic], original, "cli_rejected", 2, 1)
    exercise("followup-exit-5-same-bound-target", [loading, ready], original, "ads_ready", 2, 1, followup=generic)
    exercise("followup-exit-5-does-not-change-target", [loading], alternate,
             "ads_recovery_target_unconfirmed", 1, 16, followup=generic)
    exercise("followup-blank-then-exit-5", [blank, ready],
             [temporary_blank, alternate, {**original, **alternate}], "ads_ready", 2, 3, followup=generic)
    exercise("followup-stays-blank", [blank], temporary_blank, "ads_recovery_target_unconfirmed", 1, 16, followup=generic)
    exercise("followup-blank-then-foreign-host", [blank],
             [temporary_blank, {target: {"url": "https://example.invalid/"}}],
             "ads_recovery_target_unconfirmed", 1, 2, followup=generic)
    exercise("followup-explicit-verification-stops", [blank], original, "captcha_or_security", 1, 0, followup=captcha)
    exercise("followup-explicit-denial-stops", [loading], original, "cli_permission_denied", 1, 0, followup=denied)
    exercise("followup-wrong-site-stops", [loading, wrong_region], original,
             "ads_identity_or_region_mismatch", 2, 1, followup=generic)
    exercise("followup-identity-still-unconfirmed", [loading, loading], original,
             "ads_recovery_identity_unconfirmed", 2, 1, followup=generic)
    return {"case": "first-ads-read-recovery", "passed": all(x["passed"] for x in checks), "checks": checks}


class FakeClock:
    def __init__(self):
        self.elapsed = 0.0

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds

def check_window_recovery(shop, window, date):
    old = {"old-target": {"url": SHOP_HUB_URL}}
    fresh = {"fresh-target": {"url": HOME_URL}}
    launcher = {"launcher-target": {"url": "https://agentseller.temu.com/auth/authentication"}}
    blank = {"blank-target": {"url": "about:blank"}}
    unknown = {"unknown-target": {"url": "https://example.com/"}}
    matches = [{"storeId": window["id"], "storeName": window["name"], "platformName": "Temu-中国卖家中心"}]
    downloads = runner.BASE / window["name"]
    transient = StepError("reopen_window", "bridge_timeout", "注入：Bridge 超时", exit_code=4)

    tests = []

    def exercise(label, expected, expected_opens, expected_closes, *, reopened=True, prior=None,
                 closed=None, first_tabs=None, next_tabs=None, failed_preflight=False, reconfirm=True,
                 anchor_state="seller_anchor_ready"):
        clock, trace, calls = FakeClock(), [], []
        phase, attempts, closes = "preclose", 0, 0
        seen = {"preclose": 0, "close": 0, "first_open": 0, "second_open": 0}
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: trace.append((state, evidence)))

        def command(args, stage, **kwargs):
            nonlocal phase, attempts, closes
            assert args[0] == "store" and args[args.index("--id")+1] == window["id"]
            calls.append({"command": args[1], "fixed": "--url" in args})
            if args[1] == "close":
                assert phase == "preclose"
                closes += 1
                phase = "close"
                return True
            assert args[args.index("--expected-name")+1] == window["name"]
            if "--url" in args:
                assert args[args.index("--url")+1] == HOME_URL
                assert any(state in {"window_close_settled", "window_empty_confirmed"} for state, _ in trace)
            attempts += 1
            phase = "first_open" if attempts == 1 else "second_open"
            return {"storeId": window["id"], "name": window["name"], "downloadFolderPath": str(downloads)}

        def read_tabs(stage, **kwargs):
            series = {"preclose": [prior or {}], "close": closed or [{}],
                      "first_open": first_tabs or [{}], "second_open": next_tabs or [{}]}[phase]
            index = seen[phase]
            seen[phase] += 1
            result = series[min(index,len(series)-1)]
            if isinstance(result, StepError):
                raise result
            return result

        def read_identity(stage, target, action, **kw):
            assert action == "seller_anchor_read" and kw["read"] is False
            assert kw["anchorUrl"] in {HOME_URL, SHOP_HUB_URL, "about:blank", launcher["launcher-target"]["url"]}
            if phase == "preclose" and failed_preflight:
                raise transient
            return {"state": anchor_state}

        with (patch("ziniao.cli_json", side_effect=command), patch("ziniao.time", clock),
              patch("ziniao.discover_windows", side_effect=[matches, matches if reconfirm else []]),
              patch.object(driver, "pages", side_effect=read_tabs),
              patch.object(driver, "page", side_effect=read_identity)):
            try:
                target, folder = driver.open(reopened)
                assert folder == downloads
                outcome = target
            except StepError as exc:
                outcome = exc.reason
        passed = outcome == expected and attempts == expected_opens and closes == expected_closes and clock.elapsed < 36
        if label == "close-ack-with-proven-live-launcher":
            passed = passed and any(state == "window_still_live_confirmed" for state, _ in trace)
            passed = passed and calls == [{"command": "close", "fixed": False}, {"command": "open", "fixed": False}]
        if label == "empty-after-open-recovers":
            passed = passed and any(state == "empty_recovery_open" for state, _ in trace) and seen["close"] == 3
        tests.append({"scenario": label, "passed": passed, "outcome": outcome, "openCalls": attempts,
                      "closeCalls": closes, "reads": seen, "elapsedSeconds": round(clock.elapsed,2), "steps": trace})

    exercise("initial-global-startup", "launcher-target", 1, 0, reopened=False, first_tabs=[launcher])
    exercise("initial-blank-startup", "blank-target", 1, 0, reopened=False, first_tabs=[blank])
    exercise("retain-known-live-window", "old-target", 1, 0, prior=old, first_tabs=[old])
    exercise("close-ack-with-proven-live-launcher", "launcher-target", 1, 1, prior=old, failed_preflight=True,
             closed=[transient, launcher], first_tabs=[launcher])
    exercise("close-delayed-then-open-ready", "fresh-target", 1, 1, prior=old, failed_preflight=True,
             closed=[old, {}, {}], first_tabs=[{}, old, fresh])
    exercise("empty-after-open-recovers", "fresh-target", 2, 1, prior=old, failed_preflight=True,
             closed=[old, {}, {}], first_tabs=[{}], next_tabs=[{},fresh])
    exercise("persistent-empty-stops", "no_seller_tab_after_empty_recovery", 2, 1, prior=old, failed_preflight=True)
    exercise("unknown-tab-preserved", "window_contains_unconfirmed_tabs", 0, 0, prior=unknown)
    exercise("close-state-unknown-stops", "window_state_unconfirmed", 0, 1, prior=old, failed_preflight=True,
             closed=[transient])
    exercise("recheck-window-identity", "window_identity_changed", 1, 1, prior=old, failed_preflight=True,
             reconfirm=False)
    exercise("captcha-launcher-stops", "captcha_or_security", 1, 0, reopened=False,
             first_tabs=[launcher], anchor_state="captcha_or_security")
    exercise("permission-launcher-stops", "seller_permission_denied", 1, 0, reopened=False,
             first_tabs=[launcher], anchor_state="seller_permission_denied")


    def exercise_alternate(label, initial_tabs, relisted_tabs, answers, expected, expected_reads, *, reuse_tabs=None):
        clock, trace = FakeClock(), []
        reads, moves, opens, lists = [], [], [], []
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: trace.append((state, evidence)))

        def command(args, stage, **kwargs):
            if args[:2] == ["store", "open"]:
                assert args[args.index("--id") + 1] == window["id"] and "--url" not in args
                assert args[args.index("--expected-name") + 1] == window["name"]
                opens.append(args[1])
                return {"storeId": window["id"], "name": window["name"], "downloadFolderPath": str(downloads)}
            assert args[0] == "page" and args[args.index("--store-id") + 1] == window["id"]
            if args[1] == "list":
                listing = reuse_tabs if opens else relisted_tabs if lists else initial_tabs
                lists.append(list(listing))
                return [{"targetId": target, **row} for target, row in listing.items()]
            target = args[args.index("--target-id") + 1]
            assert target in lists[-1]
            if args[1] == "visit":
                moves.append((target, args[args.index("--url") + 1]))
                return True
            assert args[1] == "exec"
            assert kwargs["retry_read"] is bool(opens and len(lists) > 3)
            args_json = kwargs["script"].decode("utf-8").split('("seller_anchor_read",', 1)[1][:-1]
            listed = reuse_tabs if opens else initial_tabs if len(lists) == 1 else relisted_tabs
            assert json.loads(args_json)["anchorUrl"] == listed[target]["url"]
            reads.append(target)
            result = answers.get(target, "seller_anchor_ready")
            if isinstance(result, StepError):
                raise result
            reply_target = "different-target" if result == "page_target_mismatch" else target
            return {"data": {"data": {"targetId": reply_target, "result": {"state": result}}}}

        with (patch("ziniao.cli_json", side_effect=command), patch("ziniao.time", clock),
              patch("ziniao.discover_windows", return_value=matches)):
            try:
                selected, folder = driver.open(reopen=True)
                assert folder == downloads
                driver.visit_home(selected, allow_reentry=False)
                outcome = selected
            except StepError as exc:
                outcome = exc.reason
        passed = outcome == expected and reads == expected_reads and clock.elapsed < 12
        if expected in relisted_tabs:
            preferred_read = any(state == "seller_anchor_acquired" and evidence["target"] == expected
                                 and evidence["purpose"] == "live_recovery" and evidence["retainedSelection"]
                                 for state, evidence in trace)
            passed = (passed and opens == ["open"] and preferred_read
                      and moves == [(expected, HOME_URL), (expected, SHOP_HUB_URL)])
        else:
            passed = passed and not opens and not moves
        tests.append({"scenario": label, "passed": passed, "outcome": outcome, "reads": reads,
                      "freshLists": lists, "visits": moves, "steps": trace})

    old_id, launch_id, blank_id = next(iter(old)), next(iter(launcher)), next(iter(blank))
    live_list = {**old, **launcher}
    exercise_alternate("stuck-primary-fresh-alternate-retained",
                       {**old, **blank}, live_list, {old_id: transient}, launch_id,
                       [old_id, launch_id, launch_id, launch_id], reuse_tabs={**fresh, **live_list, **blank})
    exercise_alternate("all-listed-anchors-unavailable",
                       old, live_list, {old_id: transient, launch_id: transient},
                       "window_state_unconfirmed", [old_id, launch_id])
    exercise_alternate("fresh-list-blocks-close-of-new-unconfirmed-tab",
                       old, {**old, **unknown}, {old_id: transient}, "window_contains_unconfirmed_tabs", [old_id])
    exercise_alternate("failed-anchor-changing-scope-stops",
                       live_list, {old_id: next(iter(unknown.values())), **launcher}, {old_id: transient},
                       "seller_anchor_scope_unconfirmed", [old_id])
    crowded = {f"stuck-{i}": {"url": HOME_URL} for i in range(7)}
    exercise_alternate("anchor-read-failure-budget",
                       crowded, crowded, dict.fromkeys(crowded, transient), "window_state_unconfirmed",
                       list(crowded)[:4])
    permission = StepError("reopen_window", "cli_permission_denied", "注入：紫鸟拒绝权限", exit_code=5)
    exercise_alternate("denied-primary-does-not-rotate",
                       live_list, live_list, {old_id: permission}, permission.reason, [old_id])
    for refusal in ("captcha_or_security", "seller_permission_denied", "seller_anchor_dialog_present",
                    "page_target_mismatch", "seller_anchor_changed"):
        with_third = {**live_list, **unknown, "third-launcher": next(iter(launcher.values()))}
        exercise_alternate(f"alternate-{refusal}-does-not-rotate",
                           live_list, with_third, {old_id: transient, launch_id: refusal}, refusal,
                           [old_id, launch_id])

    def exercise_home(label, paths, guards, visits, replies, expected, *, allow_reentry=True):
        trace = []
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: trace.append((state, evidence)))
        target = "chosen-entry"
        with (patch("ziniao.cli_json", side_effect=replies) as cmd,
              patch.object(driver, "pages", side_effect=[{target: {"url": path}} for path in paths]) as listings,
              patch.object(driver, "page", side_effect=[
                  {"state": state, "hubState": "hub_ready", "switchReady": True, "shop": shop["name"]}
                  for state in guards
              ]) as readback):
            try:
                driver.visit_home(target, allow_reentry=allow_reentry)
                result = "ready"
            except StepError as exc:
                result = exc.reason
        actual_routes = [call.args[0][call.args[0].index("--url") + 1] for call in cmd.call_args_list]
        fixed = all(call.args[0][:2] == ["page", "visit"] and
                    call.args[0][call.args[0].index("--target-id") + 1] == target and
                    call.args[0][call.args[0].index("--store-id") + 1] == window["id"] for call in cmd.call_args_list)
        passed = (result == expected and actual_routes == visits and fixed and readback.call_count == len(guards)
                  and listings.call_count == len(paths)
                  and [call.kwargs["anchorUrl"] for call in readback.call_args_list] == paths)
        if label == "already-in-management-skips-navigation":
            passed = passed and any(state == "already_at_seller_management" for state, _ in trace)
        tests.append({"scenario": label, "passed": passed, "outcome": result, "visits": actual_routes, "steps": trace})

    timed_out = StepError("seller_home", "bridge_timeout", "注入：卖家中心加载超时", retry=True, exit_code=4)
    guard_ready = "seller_reentry_ready"
    exercise_home("already-in-management-skips-navigation", [SHOP_HUB_URL], [guard_ready], [], [], "ready")
    exercise_home("verified-home-enters-management-directly", [HOME_URL], [guard_ready], [SHOP_HUB_URL], [True], "ready")
    exercise_home("loaded-management-after-timeout", [HOME_URL, SHOP_HUB_URL], [guard_ready, guard_ready],
                  [SHOP_HUB_URL], [timed_out], "ready", allow_reentry=False)
    exercise_home("same-root-reentry-once", [HOME_URL, HOME_URL], [guard_ready, guard_ready],
                  [SHOP_HUB_URL, SHOP_HUB_URL], [timed_out, True], "ready")
    exercise_home("captcha-prevents-reentry", [HOME_URL, SHOP_HUB_URL], [guard_ready, "captcha_or_security"],
                  [SHOP_HUB_URL], [timed_out], "captcha_or_security")
    exercise_home("denial-prevents-entry", [SHOP_HUB_URL], ["seller_permission_denied"],
                  [], [], "seller_permission_denied")
    exercise_home("changed-scope-prevents-entry", [SHOP_HUB_URL], ["seller_reentry_scope_mismatch"],
                  [], [], "seller_reentry_scope_mismatch")
    return {"case": "bounded-window-recovery", "passed": all(t["passed"] for t in tests), "checks": tests}


def check_dedicated_reset(shop, window, date):
    downloads = runner.BASE / window["name"]
    old = {f"old-{i}": {"url": SHOP_HUB_URL} for i in range(4)}
    old.update({f"us-{i}": {"url": "https://" + US + "/"} for i in range(12)})
    old.update({f"ads-{i}": {"url": "https://ads.temu.com/data-report.html"} for i in range(6)})
    old["ads-index"] = {"url": "https://ads.temu.com/index.html"}
    fresh = {"new-root": {"url": HOME_URL}}
    exact = [{"storeId": window["id"], "storeName": window["name"], "platformName": "Temu-中国卖家中心"}]
    tests = []

    def exercise(label, expected, *, closes=1, opens=0, guards=0):
        clock = FakeClock()
        trace, actions, reads = [], [], []
        closed_at = None
        opened = False
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: trace.append((state, evidence)))

        def tabs(stage, *, recovery):
            assert recovery and stage == "reopen_window"
            if closed_at is None:
                if label == "unknown-tab-blocks-close":
                    return {**old, "outside": {"url": "https://example.com/"}}
                if label == "global-startup-blocks-close":
                    return {**old, "outside": {"url": "https://agentseller.temu.com/"}}
                return old
            elapsed = clock.elapsed - closed_at
            if label == "late-new-target" and elapsed < 87 or label == "persistent-bridge-timeout":
                clock.sleep(4)
                reason = "window_unavailable" if len(actions) == 1 and elapsed < 5 else "bridge_timeout"
                raise StepError(stage, reason, "回放：关窗后仍无可靠列表")
            if label == "old-target-still-present":
                return {"old-0": old["old-0"]}
            if label == "multiple-new-targets":
                return {**fresh, "extra-root": {"url": HOME_URL}}
            if label == "empty-then-one-open" and not opened:
                return {}
            return fresh

        def read(stage, target, action, **options):
            assert options["read"] is False and options["recovery"] is True
            reads.append((target, action))
            if closed_at is None:
                assert action == "seller_anchor_read" and target in old
                if label == "explicit-denial-blocks-close":
                    raise StepError(stage, "cli_permission_denied", "回放：明确拒绝")
                reason = "cli_timeout" if label == "unclassified-process-timeout-blocks-close" else "bridge_timeout"
                raise StepError(stage, reason, "回放：入口 Bridge 无法读取", exit_code=5)
            assert action == "seller_reentry_guard" and target == "new-root" and options["anchorUrl"] == HOME_URL
            return {"state": "captcha_or_security" if label == "new-captcha-stops" else "seller_reentry_ready"}

        def command(args, stage, **kwargs):
            nonlocal closed_at, opened
            assert args[0] == "store" and args[args.index("--id")+1] == window["id"] and stage == "reopen_window"
            actions.append((args[1], clock.elapsed))
            if args[1] == "close":
                assert closed_at is None
                assert trace[-1][0] == "dedicated_reset_reserved" and trace[-1][1]["oldTabCount"] == 23
                assert set(trace[-1][1]["oldTargets"]) == set(old)
                closed_at = clock.elapsed
                return True
            assert args[1] == "open" and not opened
            assert args[args.index("--url")+1] == HOME_URL and args[args.index("--expected-name")+1] == window["name"]
            assert any(state == "dedicated_reset_empty_confirmed" for state, _ in trace)
            opened = True
            return {"storeId": window["id"], "name": window["name"], "downloadFolderPath": str(downloads)}

        with (patch("ziniao.time", clock), patch("ziniao.discover_windows", return_value=exact),
              patch("ziniao.cli_json", side_effect=command),
              patch.object(driver, "pages", side_effect=tabs), patch.object(driver, "page", side_effect=read)):
            try:
                target, path = driver.open(reopen=True, known_download_folder=str(downloads))
                assert path == downloads
                outcome = target
            except StepError as exc:
                outcome = exc.reason
        count = sum(a[0] == "close" for a in actions)
        attempted = sum(action == "seller_anchor_read" for _, action in reads)
        correct = (outcome == expected and count == closes and len(actions) - count == opens and clock.elapsed < 112
                   and sum(action == "seller_reentry_guard" for _, action in reads) == guards
                   and attempted == (1 if label == "explicit-denial-blocks-close" else 4))
        if label == "late-new-target":
            correct = correct and clock.elapsed - closed_at >= 87
        if label == "persistent-bridge-timeout":
            correct = correct and clock.elapsed - closed_at >= 105
        tests.append({"scenario": label, "passed": correct, "outcome": outcome, "actions": actions,
                      "actualReads": reads, "elapsed": round(clock.elapsed, 2), "steps": trace})

    exercise("late-new-target", "new-root", guards=1)
    exercise("unknown-tab-blocks-close", "dedicated_reset_scope_unconfirmed", closes=0)
    exercise("global-startup-blocks-close", "dedicated_reset_scope_unconfirmed", closes=0)
    exercise("explicit-denial-blocks-close", "cli_permission_denied", closes=0)
    exercise("unclassified-process-timeout-blocks-close", "window_state_unconfirmed", closes=0)
    exercise("persistent-bridge-timeout", "dedicated_reset_unconfirmed")
    exercise("old-target-still-present", "dedicated_reset_unconfirmed")
    exercise("multiple-new-targets", "dedicated_reset_unconfirmed")
    exercise("empty-then-one-open", "new-root", opens=1, guards=1)
    exercise("new-captcha-stops", "captcha_or_security", guards=1)
    return {"case": "dedicated-window-reset", "passed": all(test["passed"] for test in tests), "checks": tests}


def check_dedicated_reset_budget(run_id, candidate, roster, raw, shop, excluded):
    case_id = run_id + "-reset-budget"
    folder = runner.location("self-test", case_id)
    run = runner.begin(folder, "self-test", case_id, roster, raw, {"fixture": True},
                       [shop], excluded, candidate, roster["windows"])
    window = roster["windows"][str(shop["subject"])]
    downloads = str(runner.BASE / window["name"])
    calls, closes = [], []

    def make_driver(_shop, expected_window, _date, checkpoint):
        assert expected_window == window
        class Fixture:
            def prepare(self, reopen=False, *, known_download_folder=None):
                calls.append((reopen, known_download_folder))
                if not reopen:
                    checkpoint("open_window", "window_open_ack", {"storeId": window["id"], "downloadFolder": downloads})
                else:
                    checkpoint("reopen_window", "dedicated_reset_reserved",
                               {"storeId": window["id"], "windowName": window["name"], "oldTabCount": 23})
                    assert window["id"] in runner.read_json(folder / "run.json")["dedicatedWindowResets"]
                    closes.append(window["id"])
                raise StepError("seller_home", "bridge_timeout", "回放：仍未读取本店", retry=True)
        return Fixture()

    manifest = runner.run_queue(folder, run, make_driver)
    result = manifest["results"][0]
    verified = runner.verify(folder, candidate)
    final = result.get("failure") or {}
    passed = (calls == [(False, None), (True, downloads), (True, downloads)]
              and closes == [window["id"]] and final.get("reason") == "dedicated_reset_already_reserved"
              and verified["verified"] and not verified["businessComplete"] and "downloadIntent" not in result)
    return {"case": "dedicated-reset-once-per-window", "passed": passed, "calls": calls, "closeAttempts": closes,
            "finalError": final, "verification": verified}


def empty_management_sample():
    return {"state": "hub_loading", "hubState": "hub_loading", "route": SHOP_HUB_ROUTE, "readyState": "complete",
            "shop": "", "switchReady": False, "loginVisible": False, "picker": False, "codeSeen": False}


def check_login_entry(shop, window, date):
    from ziniao import LOGIN_URL, anchor_kind
    target = "same-login-tab"
    tabs = {target: {"url": LOGIN_URL}}
    trace = []
    driver = ZiNiao(shop, window, date, lambda stage, state, evidence: trace.append(state))
    assert anchor_kind(tabs[target]) == "seller_login"
    for other in ("http://", "https://other.", "https://untrusted@"):
        assert anchor_kind({"url": LOGIN_URL.replace("https://", other)}) == "unconfirmed"
    for suffix in ("/help", "-other", "/challenge"):
        assert anchor_kind({"url": LOGIN_URL + suffix}) == "unconfirmed"
    steps = iter(["login_refresh_requested", "login_not_ready", "email_requested", "prefill_missing",
                  "login_clicked", "legal_clicked", "login_already_attempted", "hub_ready"])

    def simulate(stage, bound, action, **opts):
        assert bound == target
        if action in ("seller_anchor_read", "seller_reentry_guard"):
            assert opts["anchorUrl"] == LOGIN_URL
            return {"state": "seller_anchor_ready" if action == "seller_anchor_read" else "seller_reentry_ready"}
        assert action == "hub"
        assert opts["emailRequested"] == ("email_requested" in trace)
        assert opts["loginAllowed"] == ("login_clicked" not in trace)
        assert opts["loginSubmitted"] == ("login_clicked" in trace and "legal_clicked" not in trace)
        assert opts["loginRefreshFrom"] == (42 if "login_refresh_requested" in trace else None)
        return {"state": next(steps), "documentStart": 42}

    with (patch.object(driver, "pages", return_value=tabs), patch.object(driver, "page", side_effect=simulate),
          patch.object(driver, "visit_seller_url", side_effect=AssertionError("unexpected navigation")),
          patch("ziniao.time", FakeClock())):
        selected, _ = driver.seller_anchor("open_window", tabs, set(), "initial")
        assert selected == target
        driver.visit_home(selected)
        result = driver.login_read(selected, "seller_home", "hub", "hub_ready")
    assert result["state"] == "hub_ready"
    assert all(trace.count(state) == 1 for state in
               ("login_refresh_requested", "email_requested", "login_clicked", "legal_clicked"))
    return {"case": "seller-login-same-tab", "passed": True, "trace": trace}


def check_stalled_hub(shop, window, date):
    stage, target = "seller_home", "verified-management-target"
    loaded = dict(empty_management_sample(), state="hub_ready", hubState="hub_ready",
                  shop=shop["name"], switchReady=True)
    empty = empty_management_sample()
    tests = []

    def exercise(label, initial, waiting, verify_before_refresh, after, expected, expected_visits, *,
                 command_fault=None, prior_login=False):
        trace, visits, guards = [], [], []
        clock = FakeClock()
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: trace.append({"state": state, **evidence}))
        hub_reads = 0

        def page(_stage, current, action, **options):
            nonlocal hub_reads
            assert current == target
            if action == "seller_reentry_guard":
                assert options["anchorUrl"] == SHOP_HUB_URL
                sample = initial if not guards else (after if visits else verify_before_refresh)
                guards.append(sample["state"])
                return sample if sample["state"] in {"seller_permission_denied", "captcha_or_security",
                                                        "seller_reentry_modal_present"} else dict(sample, state="seller_reentry_ready")
            assert action == "hub"
            hub_reads += 1
            if prior_login and hub_reads == 1:
                return {"state": "login_clicked"}
            return after if visits else waiting

        def command(args, _stage, **options):
            assert args[:2] == ["page", "visit"] and args[args.index("--store-id")+1] == window["id"]
            assert args[args.index("--target-id")+1] == target and args[args.index("--url")+1] == SHOP_HUB_URL
            visits.append(args[args.index("--url")+1])
            if command_fault:
                raise command_fault
            return True

        with (patch("ziniao.time", clock), patch("ziniao.cli_json", side_effect=command),
              patch.object(driver, "pages", return_value={target: {"url": SHOP_HUB_URL}}),
              patch.object(driver, "page", side_effect=page)):
            try:
                driver.visit_home(target, allow_reentry=False)
                result = driver.login_read(target, stage, "hub", "hub_ready")
                reason = result["state"]
            except StepError as exc:
                result = exc.record()
                reason = result["reason"]
        states = [event["state"] for event in trace]
        passed = reason == expected and len(visits) == expected_visits and clock.elapsed < 34
        if initial["hubState"] == "hub_loading":
            passed = (passed and "seller_management_readiness_pending" in states
                      and "already_at_seller_management" not in states)
        if expected_visits:
            passed = (passed and states.count("seller_hub_refresh_requested") == 1
                      and states.count("seller_hub_refresh_checked") == 1 and len(guards) == 3)
        if prior_login:
            passed = passed and result["page"].get("loginPending") is True
        tests.append({"scenario": label, "passed": passed, "result": result, "visits": visits,
                      "guards": guards, "steps": trace})

    exercise("healthy-application-uses-current-management", loaded, loaded, loaded, loaded, "hub_ready", 0)
    exercise("complete-empty-page-refreshes-once", empty, empty, empty, loaded, "hub_ready", 1)
    exercise("still-empty-after-one-refresh", empty, empty, empty, empty, "page_ready_timeout", 1)
    visit_timeout = StepError(stage, "bridge_timeout", "回放：同标签刷新回执超时", retry=True, exit_code=4)
    exercise("one-refresh-timeout-can-read-actual-ready", empty, empty, empty, loaded, "hub_ready", 1,
             command_fault=visit_timeout)
    for refusal in ("seller_permission_denied", "captcha_or_security", "seller_reentry_modal_present"):
        exercise(f"{refusal}-prevents-refresh", empty, empty, {"state": refusal}, loaded, refusal, 0)
    controls = dict(empty, state="hub_controls_loading", hubState="hub_controls_loading", shop=shop["name"])
    exercise("known-name-without-control-is-not-the-empty-shell", controls, controls, controls, loaded, "page_ready_timeout", 0)
    exercise("login-already-submitted-prevents-refresh", empty, empty, empty, loaded, "page_ready_timeout", 0, prior_login=True)
    return {"case": "seller-management-readiness", "passed": all(t["passed"] for t in tests), "checks": tests}


def check_new_us_read(shop, window, date):
    stage, target, source = "us_seller_center", "bound-us-target", "confirmed-management-target"
    blank = {"state": "unexpected_host", "route": "blank"}
    generic = StepError(stage, "cli_rejected", "回放：启动读取退出 5", exit_code=5)
    denied = StepError(stage, "cli_permission_denied", "回放：权限拒绝", exit_code=5)
    captcha = StepError(stage, "captcha_or_security", "回放：验证码", exit_code=5)
    ready = {"state": "regional_ready", "route": US + "/", "shop": shop["name"], "region": "美国", "confirmedReads": 2}
    original = {target: {"url": "https://" + US + "/"}}
    alternate = {"other-target": original[target]}
    tests = []

    def exercise(label, sequence, listing, expected, resume, *, with_source=True, relists=None):
        trace = []
        clock = FakeClock()
        driver = ZiNiao(shop, window, date, lambda stage, state, evidence: trace.append({"state": state, **evidence}))
        with (patch("ziniao.time", clock), patch.object(driver, "page", side_effect=sequence) as page,
              patch.object(driver, "pages", side_effect=relists, return_value=listing) as pages):
            try:
                read = driver.login_read(target, stage, "regional", "regional_ready",
                                         regional_source=source if with_source else None)
                reason = read["state"]
            except StepError as exc:
                read = exc.record()
                reason = read["reason"]
        calls = [{"target": call.args[1], "action": call.args[2], **call.kwargs} for call in page.call_args_list]
        passed = reason == expected and all(call["target"] == target for call in calls)
        passed = passed and bool(pages.call_count) is resume and clock.elapsed < 12
        if relists:
            passed = passed and pages.call_count == len(relists)
        if label == "missing-us-target-stops":
            passed = passed and clock.elapsed >= 10 and len(calls) == 2
        if label == "different-origin-stops":
            passed = passed and pages.call_count == 1
        pure_reads = [call for call in calls if call["action"] == "regional_identity"]
        if pure_reads:
            passed = passed and pure_reads == [{"target": target, "action": "regional_identity", "read": False, "recovery": True}]
            passed = passed and not any(call["action"] == "regional" for call in calls[calls.index(pure_reads[0])+1:])
        if expected == "regional_ready":
            passed = (passed and len(calls) == 3 and len(pure_reads) == 1 and read["confirmedReads"] == 2
                      and any(s["state"] == "us_loading_read_interrupted" and s["transitionedFrom"] == source for s in trace))
        tests.append({"scenario": label, "passed": passed, "result": read, "calls": calls, "steps": trace})

    exercise("blank-then-unclassified-5-recovers-same-us-tab", [blank, generic, ready], original, "regional_ready", True)
    exercise("original-bound-target-returns-after-missing", [blank, generic, ready], original,
             "regional_ready", True, relists=[alternate, alternate, {**original, **alternate}])
    exercise("blank-original-leaves-loading", [blank, generic, ready], original,
             "regional_ready", True, relists=[{target: {"url": "about:blank"}}, original])
    exercise("missing-us-target-stops", [blank, generic], alternate, "us_recovery_target_unconfirmed", True)
    exercise("different-origin-stops", [blank, generic], {target: {"url": "https://agentseller.temu.com/"}},
             "us_recovery_target_unconfirmed", True)
    exercise("no-bound-source-does-not-recheck", [blank, generic], original, "cli_rejected", False, with_source=False)
    exercise("no-observed-loading-does-not-recheck", [generic], original, "cli_rejected", False)
    exercise("denial-is-not-an-unclassified-failure", [blank, denied], original, "cli_permission_denied", False)
    exercise("captcha-is-not-an-unclassified-failure", [blank, captcha], original, "captcha_or_security", False)
    for state, change in (("us_identity_mismatch", {"shop": "Different seller"}),
                          ("us_region_mismatch", {"region": "全球"}),
                          ("captcha_or_security", {}), ("us_permission_denied", {}), ("us_recovery_dialog_present", {})):
        exercise(f"{state}-on-exact-reread", [blank, generic, dict(ready, state=state, **change)], original, state, True)
    return {"case": "fresh-us-loading-read-recovery", "passed": all(t["passed"] for t in tests), "checks": tests}


def ad_route_sample(shop, route=ADS_INDEX_ROUTE):
    return {"state": "ads_ready", "shop": shop["name"], "region": "美国",
            "route": route, "readyState": "complete"}


def check_report_route(shop, window, date):
    target = "fresh-bound-ads-target"
    index = ad_route_sample(shop)
    report_route = ad_route_sample(shop, ADS_REPORT_ROUTE)
    verified = make_page(shop, date, 12)
    cases = []

    def exercise(label, outcome, *, moves=0, lookups=0, menu_progress=False, late=False,
                 before_guard=None, immediate=None, after_fixed=None, original_found=True,
                 visit_error=None, type_state=None, retryable=False):
        clock, trace, calls, visits, lists = FakeClock(), [], [], [], []
        driver = ZiNiao(shop, window, date, lambda stage, state, details: trace.append({"state": state, **details}))

        def get_page(stage, current, action, **options):
            assert current == target
            calls.append(action)
            if action == "enter_report":
                return {"state": "report_requested"}
            if action == "report_route_guard":
                assert stage == "report_entry" and options == {"read": False, "recovery": True}
                if visits:
                    return after_fixed if after_fixed is not None else report_route
                if lists:
                    if late:
                        return report_route
                    return immediate if immediate is not None else index
                if isinstance(before_guard, StepError):
                    raise before_guard
                if before_guard is not None:
                    return before_guard
                if menu_progress and calls.count("report_route_guard") > 1:
                    return report_route
                return index
            if action == "product_type":
                confirmed = [step for step in trace if step["state"] == "report_route_confirmed"]
                assert confirmed and confirmed[-1]["confirmedReads"] == 2
                return {"state": type_state or "type_already_active"}
            if action == "yesterday":
                return dict(verified, state="date_already_confirmed")
            assert action == "report"
            return verified

        def get_tabs(stage, *, recovery=False):
            assert stage == "report_entry" and recovery
            lists.append(stage)
            if not original_found:
                return {"other-existing-ads-tab": {"url": ADS_REPORT_URL}}
            return {target: {"url": ADS_REPORT_URL if late else ADS_INDEX_URL}}

        def open_report(args, stage, **kw):
            assert stage == "report_entry" and args[:2] == ["page", "visit"]
            assert args[args.index("--store-id")+1] == window["id"]
            assert args[args.index("--target-id")+1] == target and args[args.index("--url")+1] == ADS_REPORT_URL
            assert len(lists) == 1 and calls.count("enter_report") == 1
            visits.append(args[args.index("--url")+1])
            if visit_error is not None:
                raise visit_error
            return True

        with (patch("ziniao.time", clock), patch("ziniao.cli_json", side_effect=open_report),
              patch.object(driver, "pages", side_effect=get_tabs), patch.object(driver, "page", side_effect=get_page)):
            try:
                result = driver.report_view(target)
                actual = result["state"]
            except StepError as exc:
                result = exc.record()
                actual = result["reason"]
        close_enough = clock.elapsed <= 20
        passed = (actual == outcome and len(lists) == lookups and len(visits) == moves and close_enough
                  and calls.count("enter_report") == 1 and bool(result.get("retryable")) is retryable)
        if outcome == "report_verified":
            passed = passed and calls.count("product_type") == 1 and calls.count("report") == 2 and result == verified
        else:
            passed = passed and calls.count("product_type") == bool(type_state) and "report" not in calls
        cases.append({"scenario": label, "passed": passed, "outcome": actual, "visits": visits,
                      "routeReads": calls.count("report_route_guard"), "result": result, "trace": trace})

    exercise("normal-menu-route-confirmed", "report_verified", menu_progress=True)
    exercise("verified-index-one-fixed-navigation", "report_verified", moves=1, lookups=1)
    exercise("menu-completes-during-relist-no-fixed-navigation", "report_verified", lookups=1, late=True)
    exercise("fixed-navigation-timeout-then-actual-report", "report_verified", moves=1, lookups=1,
             visit_error=StepError("report_entry", "bridge_timeout", "回放：导航回执超时", exit_code=4))
    exercise("correct-us-index-persists-after-navigation", "report_route_timeout", moves=1, lookups=1,
             after_fixed=index, retryable=True)
    exercise("unconfirmed-report-identity-stops", "report_route_unconfirmed", moves=1, lookups=1,
             after_fixed=dict(report_route, state="ads_loading", shop=""))
    exercise("different-or-missing-target-stops", "report_route_target_unconfirmed", lookups=1, original_found=False)
    # Replay the earlier receipt for the same normalized HTTPS origin and pathname.
    earlier_index = dict(index, plainUrl=False)
    exercise("normalized-index-with-query-can-use-fixed-route", "report_verified", moves=1, lookups=1,
             before_guard=earlier_index, immediate=earlier_index)
    exercise("wrong-shop-at-stage-start", "ads_identity_or_region_mismatch",
             before_guard=dict(index, state="ads_identity_or_region_mismatch", shop="Another seller"))
    exercise("wrong-site-at-pre-navigation-check", "ads_identity_or_region_mismatch", lookups=1,
             immediate=dict(index, region="全球"))
    exercise("wrong-site-after-fixed-navigation", "ads_identity_or_region_mismatch", moves=1, lookups=1,
             after_fixed=dict(report_route, region="全球"))
    exercise("unknown-cli5-does-not-navigate", "cli_rejected",
             before_guard=StepError("report_entry", "cli_rejected", "回放：未分类退出 5", exit_code=5))
    for stop in ("ads_permission_denied", "captcha_or_security", "ads_unapproved_confirmation", "report_route_blocked"):
        exercise(f"{stop}-blocks-fixed-navigation", stop, lookups=1, immediate=dict(index, state=stop))
    exercise("type-identity-change-stops-immediately", "ads_identity_or_region_mismatch",
             menu_progress=True, type_state="ads_identity_or_region_mismatch")
    return {"case": "report-route-readback", "passed": all(case["passed"] for case in cases), "checks": cases}


def check_deferred(run_id, candidate, roster, raw, queue, excluded):
    professional = next(shop for shop in queue if shop["code"] == "634418222999383")
    local = next(shop for shop in queue if shop["code"] == "634418219453269")
    subject10 = next(shop for shop in queue if shop["subject"] == 10)
    scenarios = []
    for scenario in ("deferred-success", "deferred-still-timeout", "deferred-authorization", "deferred-date",
                     "deferred-resume-download", "deferred-resume-before-intent",
                     "deferred-empty-hub", "deferred-hub-unconfirmed", "deferred-hub-login-pending",
                     "deferred-report-route", "deferred-report-wrong-shop"):
        hub_case = scenario.startswith("deferred-hub-") or scenario == "deferred-empty-hub"
        report_case = scenario.startswith("deferred-report-")
        primary = subject10 if report_case else (local if hub_case else professional)
        scope = [primary, *queue[:2]]
        shop_codes = [shop["code"] for shop in scope]
        main_code = shop_codes[0]
        case_id = run_id + "-" + scenario
        folder = runner.location("self-test", case_id)
        run = runner.begin(folder, "self-test", case_id, roster, raw, {"fixture": True},
                           scope, excluded, candidate, roster["windows"])
        source = folder / "fixture-downloads"
        source.mkdir()
        calls, exports = [], []
        resumed_from = []

        def make_driver(shop, window, day, checkpoint):
            code = shop["code"]
            assert window == roster["windows"][str(shop["subject"])]
            class Fixture:
                def prepare(self, reopen=False, *, known_download_folder=None):
                    calls.append({"code": code, "reopen": reopen})
                    number = sum(call["code"] == code for call in calls)
                    if code == main_code and (number <= 2 or scenario == "deferred-still-timeout"):
                        if number == 2 and scenario == "deferred-authorization":
                            raise StepError("seller_home", "cli_permission_denied", "回放：页面拒绝访问")
                        if number == 2 and hub_case:
                            page = empty_management_sample()
                            if scenario == "deferred-hub-unconfirmed":
                                page = dict(page, route="seller.kuajingmaihuo.com/")
                            if scenario == "deferred-hub-login-pending":
                                page = dict(page, loginPending=True)
                            raise StepError("seller_home", "page_ready_timeout", "回放：管理页加载未完成",
                                            retry=True, observations=page)
                        if number == 2 and report_case:
                            page = ad_route_sample(shop)
                            if scenario == "deferred-report-wrong-shop":
                                page = dict(page, shop="Another actual seller")
                            raise StepError("report_entry", "report_route_timeout", "回放：推广标签仍停首页",
                                            retry=True, observations=page)
                        stage = "shop_identity" if hub_case else "seller_home"
                        checkpoint(stage, "synthetic_timeout", {"reopened": reopen})
                        raise StepError(stage, "bridge_timeout", "回放：卖家中心超时", retry=True, exit_code=4)
                    if code == main_code and scenario == "deferred-resume-before-intent":
                        raise RuntimeError("simulated process termination")
                    count = 0 if code == shop_codes[1] else 1
                    page = make_page(shop, day, count)
                    identity = dict(match="name", confirmed=True, sellerCenterName=shop["name"],
                                    regionalName=shop["name"], adsName=shop["name"], regionalRegion="美国")
                    return {"page": page, "identity": identity, "target": "fixture-target", "download_folder": str(source)}

                def export(self, target, count):
                    exports.append(code)
                    fixture_xlsx(source / f"{FILE_PREFIX}fixture-{code}_{day}-{day}.xlsx")
                    if code == main_code and scenario == "deferred-resume-download":
                        raise RuntimeError("simulated process termination")
                    return dict(make_page(shop, day, count), state="download_clicked")

            return Fixture()

        with patch.object(runner, "previous_day", return_value="9999-01-01" if scenario == "deferred-date" else run["reportDate"]):
            try:
                manifest = runner.run_queue(folder, run, make_driver)
            except RuntimeError as exc:
                assert str(exc) == "simulated process termination" and scenario.startswith("deferred-resume-")
                progress = runner.read_json(runner.slot_path(folder, main_code))
                assert progress["attempts"][-1]["deferred"] and progress["status"] == "working"
                assert not (folder / "manifest.json").exists()
                saved = {f: (runner.digest(f), f.stat().st_mtime_ns) for f in (folder / "originals").glob("*.xlsx")}
                resumed_from = list(progress["attempts"][-1]["steps"])
                manifest = runner.run_queue(folder, runner.read_json(folder / "run.json"), make_driver)
                assert all(saved[f] == (runner.digest(f), f.stat().st_mtime_ns) for f in saved)

        verification = runner.verify(folder, candidate)
        results = manifest["results"]
        main = results[0]
        statuses = [record["status"] for record in results]
        expected_calls = [{"code": main_code, "reopen": False}, {"code": main_code, "reopen": True},
                          {"code": shop_codes[1], "reopen": False}, {"code": shop_codes[2], "reopen": False}]
        returns_real_data = scenario in {"deferred-success", "deferred-resume-download", "deferred-empty-hub", "deferred-report-route"}
        ineligible = {"deferred-authorization", "deferred-hub-unconfirmed", "deferred-hub-login-pending", "deferred-report-wrong-shop"}
        if scenario not in ineligible | {"deferred-date"}:
            expected_calls.append({"code": main_code, "reopen": True})
        failure = {"deferred-still-timeout": "bridge_timeout", "deferred-authorization": "cli_permission_denied",
                   "deferred-date": "deferred_report_date_changed", "deferred-resume-before-intent": "worker_interrupted",
                   "deferred-hub-unconfirmed": "page_ready_timeout", "deferred-hub-login-pending": "page_ready_timeout",
                   "deferred-report-wrong-shop": "report_route_timeout"}.get(scenario)
        expected_statuses = ["downloaded" if returns_real_data else "failed", "no_data", "downloaded"]
        expected_exports = [shop_codes[2], main_code] if returns_real_data else [shop_codes[2]]
        passed = (calls == expected_calls and statuses == expected_statuses and exports == expected_exports
                  and main.get("failure", {}).get("reason") == failure
                  and len(main["attempts"]) == (2 if scenario in ineligible else 3)
                  and main["attempts"][0]["error"]["reason"] == "bridge_timeout"
                  and verification["verified"] and verification["businessComplete"] is returns_real_data
                  and manifest["archive"]["entries"] == len(expected_exports))
        scenarios.append({"scenario": scenario, "passed": passed, "calls": calls, "exports": exports,
                          "statuses": statuses, "failure": main.get("failure"), "attempts": main["attempts"],
                          "resumedFrom": resumed_from, "run": str(folder / "run.json"), "verification": verification})
    return {"case": "deferred-same-run", "passed": all(scenario["passed"] for scenario in scenarios), "checks": scenarios}


def check_cases(run_id, candidate):
    control = runner.location("self-test", run_id)
    control.parent.mkdir(parents=True, exist_ok=True)
    control.mkdir(exist_ok=False)
    raw = (runner.BASE / "roster.json").read_bytes()
    roster = runner.read_json(runner.BASE / "roster.json")
    queue, excluded = runner.queues(roster)
    shops = queue[:3]
    windows = roster["windows"]
    original_save = runner.save_export

    def short_save(intent, output, count, *, seconds):
        return original_save(intent, output, count, seconds=min(seconds, 2))

    cases = []
    runner.save_export = short_save
    try:
        for scenario, scope in (("old-zip", shops[:1]), ("timeout", shops)):
            case_id = run_id + "-" + scenario
            folder = runner.location("self-test", case_id)
            run = runner.begin(folder, "self-test", case_id, roster, raw, {"fixture": True},
                               scope, excluded, candidate, windows)
            source = folder / "fixture-downloads"
            source.mkdir()
            date = run["reportDate"]
            calls = []

            def export_path(code):
                return source / f"{FILE_PREFIX}fixture-{code}_{date}-{date}.xlsx"

            old = export_path("existing")
            if scenario == "old-zip":
                fixture_xlsx(old)
                with ZipFile(source / f"Temu美国区商品报表_{date}.zip", "x") as old_zip:
                    old_zip.write(old, old.name)
                fixture_xlsx(source / "stale-temp.xlsx")

            def make_driver(shop, window, day, checkpoint):
                class Fixture:
                    def prepare(self, reopen=False, *, known_download_folder=None):
                        code = shop["code"]
                        calls.append({"code": code, "reopen": reopen})
                        if scenario == "timeout" and code == shops[0]["code"]:
                            checkpoint("seller_home", "synthetic_timeout", {"reopened": reopen})
                            raise StepError("seller_home", "cli_timeout", "注入：卖家中心超时", retry=True)
                        count = 0 if scenario == "timeout" and code == shops[1]["code"] else 1
                        page = make_page(shop, day, count)
                        identity = dict(match="name", confirmed=True, sellerCenterName=shop["name"],
                                        regionalName=shop["name"], adsName=shop["name"], regionalRegion="美国")
                        return {"page": page, "identity": identity, "target": "fixture-target", "download_folder": str(source)}

                    def export(self, target, count):
                        if scenario == "timeout":
                            fixture_xlsx(export_path(shop["code"]))
                        else:
                            # The name is new, but creation time belongs to the earlier file.
                            (source / "stale-temp.xlsx").rename(export_path("renamed-old"))
                        return dict(make_page(shop, day, count), state="download_clicked")

                return Fixture()

            manifest = runner.run_queue(folder, run, make_driver)
            verification = runner.verify(folder, candidate)
            statuses = [record["status"] for record in manifest["results"]]
            failures = [record["failure"]["reason"] for record in manifest["results"] if record.get("failure")]
            if scenario == "old-zip":
                correct = statuses == ["failed"] and failures == ["new_export_not_found"] and manifest["archive"]["entries"] == 0
            else:
                expected_calls = [{"code": shops[0]["code"], "reopen": False},
                                  {"code": shops[0]["code"], "reopen": True},
                                  {"code": shops[1]["code"], "reopen": False},
                                  {"code": shops[2]["code"], "reopen": False},
                                  {"code": shops[0]["code"], "reopen": True}]
                correct = (calls == expected_calls and statuses == ["failed", "no_data", "downloaded"]
                           and failures == ["cli_timeout"] and manifest["archive"]["entries"] == 1)
            passed = correct and verification["verified"] and not verification["businessComplete"]
            cases.append({"case": scenario, "passed": passed, "calls": calls, "statuses": statuses,
                          "failures": failures, "verification": verification})
    finally:
        runner.save_export = original_save
    sports = next(shop for shop in queue if shop["name"] == "Sports gym")
    cases.append(check_regional_wait(sports, windows[str(sports["subject"])], runner.previous_day()))
    local = next(shop for shop in queue if shop["name"] == "Local sellers")
    cases.append(check_ads_first_read(local, windows[str(local["subject"])], runner.previous_day()))
    subject10 = next(shop for shop in queue if shop["subject"] == 10)
    cases.append(check_window_recovery(subject10, windows["10"], runner.previous_day()))
    cases.append(check_dedicated_reset(subject10, windows["10"], runner.previous_day()))
    cases.append(check_dedicated_reset_budget(run_id, candidate, roster, raw, subject10, excluded))
    cases.append(check_stalled_hub(local, windows["3"], runner.previous_day()))
    cases.append(check_login_entry(local, windows["3"], runner.previous_day()))
    cases.append(check_new_us_read(subject10, windows["10"], runner.previous_day()))
    cases.append(check_report_route(subject10, windows["10"], runner.previous_day()))
    cases.append(check_deferred(run_id, candidate, roster, raw, queue, excluded))
    result = {"schema": 1, "candidate": candidate, "passed": all(x["passed"] for x in cases), "cases": cases}
    runner.receipt(control / "self-test.json", result)
    runner.print_json({"selfTest": str(control / "self-test.json"), "passed": result["passed"],
                       "cases": [{"case": x["case"], "passed": x["passed"]} for x in cases]})
    return 0 if result["passed"] else 2
