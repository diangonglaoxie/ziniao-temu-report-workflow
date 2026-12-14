"""Use the installed ZiNiao CLI and its live Temu page controls."""

import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
CLI = Path("C:/Users/xiehu/AppData/Local/Programs/ziniao-cli/node_modules/@ziniao-open/cli/bin/ziniao-cli.exe")
HUB = "seller.kuajingmaihuo.com"
US = "agentseller-us.temu.com"
ADS = "ads.temu.com"
ADS_INDEX_ROUTE = ADS + "/index.html"
ADS_REPORT_ROUTE = ADS + "/data-report.html"
ADS_INDEX_URL = "https://" + ADS_INDEX_ROUTE
ADS_REPORT_URL = "https://" + ADS_REPORT_ROUTE
HOME_URL = "https://" + HUB + "/"
LOGIN_URL = HOME_URL + "login"
SHOP_HUB_ROUTE = HUB + "/settle/site-main"
SHOP_HUB_URL = "https://" + SHOP_HUB_ROUTE
PAGE_LIST = '.data.pages | map({targetId,url:(.url | split("?") | .[0] | split("#") | .[0])})'
WINDOW_LIST = '.items | map({storeId,storeName,platformName})'
WINDOW_OPEN = '{storeId,name,downloadFolderPath,reused}'
WINDOW_READ_TRANSIENT = {'cli_timeout', 'bridge_timeout', 'cdp_error', 'window_unavailable'}
MAX_ANCHOR_READ_FAILURES = 4
FIXED_SELLER_URLS = {HOME_URL, SHOP_HUB_URL}
RESET_READ_FAILURES = {"bridge_timeout", "cdp_error"}
RESET_REPORT_URLS = FIXED_SELLER_URLS | {
    "https://" + US + "/",
    "https://" + ADS + "/index.html",
    "https://" + ADS + "/data-report.html",
}
SELLER_LAUNCH_URLS = {
    "https://agentseller.temu.com/",
    "https://agentseller.temu.com/auth/authentication",
    "https://agentseller-eu.temu.com/",
    "https://agentseller-eu.temu.com/auth/authentication",
    "https://agentseller-us.temu.com/",
    "https://agentseller-us.temu.com/auth/authentication",
    "https://ads.temu.com/",
    "https://ads.temu.com/index.html",
    "https://ads.temu.com/data-report.html",
}


def anchor_kind(row):
    url = row.get("url")
    if url in FIXED_SELLER_URLS:
        return "seller_center"
    if url == LOGIN_URL:
        return "seller_login"
    if url == "about:blank":
        return "blank_startup"
    if url in SELLER_LAUNCH_URLS:
        return "temu_startup"
    return "unconfirmed"



class StepError(Exception):
    def __init__(self, stage, reason, message, *, retry=False, observations=None, exit_code=None):
        super().__init__(message)
        self.stage = stage
        self.reason = reason
        self.retry = retry
        self.observations = observations
        self.exit_code = exit_code

    def record(self):
        record = {"stage": self.stage, "reason": self.reason, "message": str(self), "retryable": self.retry}
        if self.exit_code is not None:
            record["cliExitCode"] = self.exit_code
        if self.observations:
            record["page"] = self.observations
        return record


def command_failure(process, result, stage, retry_read):
    # Only known categories and the numeric exit code leave this function.
    for payload in (result, process.stderr):
        if isinstance(payload, bytes):
            try:
                payload = json.loads(payload.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError):
                continue
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            detail = payload["error"]
            raw_category = " ".join(str(detail.get(k, "")) for k in ("type", "code", "message"))
            break
    else:
        raw_category = (process.stderr + process.stdout).decode("utf-8", "replace")
    message = re.sub(r"[_-]+", " ", raw_category.lower())
    rc = process.returncode
    if re.search(r"captcha|security verification|verification code|验证码|人机验证|安全验证", message):
        return StepError(stage, "captcha_or_security", "紫鸟报告页面要求验证码或安全验证", exit_code=rc)
    if re.search(r"permission (?:denied|required)|access denied|forbidden|unauthori[sz]ed|not authori[sz]ed|authentication required|"
                 r"authorization (?:denied|required)|http\s*(?:401|403)\b|拒绝访问|访问被拒绝|未授权|未经授权|没有权限|无权限|权限不足|禁止访问|用户拒绝|登录失效", message):
        return StepError(stage, "cli_permission_denied", "紫鸟报告权限或授权被拒绝", exit_code=rc)
    if re.search(r"\bvalidation\b|invalid (?:argument|parameter)|参数错误", message):
        return StepError(stage, "cli_validation_rejected", "紫鸟拒绝当前命令参数", exit_code=rc)
    if "timeout" in message or "超时" in message or "deadline exceeded" in message:
        return StepError(stage, "bridge_timeout", "紫鸟 Bridge 读取或页面加载超时", retry=retry_read, exit_code=rc)
    if "cdp error" in message or "target closed" in message or "no target" in message or "找不到目标页" in message:
        return StepError(stage, "cdp_error", "紫鸟 Bridge 无法读取或操作当前标签", retry=retry_read, exit_code=rc)
    if "not open" in message or "未打开" in message or "not running" in message:
        return StepError(stage, "window_unavailable", "紫鸟专用窗口当前不可读取", retry=retry_read, exit_code=rc)
    return StepError(stage, "cli_rejected", f"紫鸟 CLI 未返回可用结果（退出码 {rc}）", exit_code=rc)


def cli_json(args, stage, *, process_limit=16, bridge_limit=12, script=None, retry_read=False, ack=None):
    """Return typed, scoped results. Raw CLI diagnostics and URLs are never persisted."""
    if not CLI.is_file():
        raise StepError(stage, "cli_missing", "找不到已授权的紫鸟 CLI")
    flags = ["--request-timeout", f"{bridge_limit}s"]
    try:
        process = subprocess.run(
            [str(CLI), *args, *flags], input=script, capture_output=True,
            timeout=process_limit, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise StepError(stage, "cli_timeout", "紫鸟 CLI 超过本阶段时限", retry=retry_read) from None
    except OSError:
        raise StepError(stage, "cli_start_failed", "无法启动本机紫鸟 CLI") from None
    try:
        result = json.loads(process.stdout.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        result = None
    if result is None and ack and process.returncode == 0:
        confirmation = (process.stdout + process.stderr).decode("utf-8", "replace").strip()
        if confirmation in {ack, "✓ " + ack}:
            return True
    if process.returncode != 0 or result is None or isinstance(result, dict) and result.get("ok") is False:
        raise command_failure(process, result, stage, retry_read)
    return result


def discover_windows():
    result = cli_json(
        ["store", "list", "--all", "--keyword", "报表下载专用", "--jq", WINDOW_LIST],
        "window_list", process_limit=28, bridge_limit=24,
    )
    if not isinstance(result, list):
        raise StepError("window_list", "unexpected_list", "紫鸟未返回专用窗口列表")
    return [x for x in result if isinstance(x, dict) and "报表下载专用" in x.get("storeName", "")]


def page_host(row):
    return urlsplit(row.get("url", "")).hostname or ""


def verified_empty_hub(page):
    return (bool(page) and page.get("route") == SHOP_HUB_ROUTE and page.get("readyState") == "complete"
            and page.get("state") in {"seller_reentry_ready", "hub_loading"}
            and page.get("hubState") == "hub_loading" and page.get("shop") == ""
            and page.get("switchReady") is False and page.get("loginVisible") is False
            and not page.get("loginPending"))


def verified_report_home(page, shop_name):
    return (bool(page) and page.get("state") == "ads_ready" and page.get("route") == ADS_INDEX_ROUTE
            and page.get("shop") == shop_name and page.get("region") == "美国"
            and page.get("readyState") == "complete")


def state_failure(stage, page):
    state = page.get("state", "")
    if state == "captcha_or_security":
        return StepError(stage, state, "页面要求验证码或安全验证，已跳过本店", observations=page)
    if state in {"prefill_missing", "login_already_attempted", "login_button_unconfirmed",
                 "login_terms_unconfirmed", "email_unavailable"}:
        return StepError(stage, state, "普通邮箱登录的已填字段或登录结果未确认", observations=page)
    if state == "authorization_unconfirmed":
        return StepError(stage, state, "弹窗与已授权的卖家中心账号 ID 和店铺名称共享范围无法核对", observations=page)
    if state == "ads_permission_denied":
        return StepError(stage, state, "商品推广页面拒绝访问", observations=page)
    if state == "ads_unapproved_confirmation":
        return StepError(stage, state, "商品推广页面出现未经核准的确认或权限请求，未点击", observations=page)
    if state == "report_route_blocked":
        return StepError(stage, state, "核对报表路由时出现弹窗或登录提示，已停止本店", observations=page)
    if state in {"modal_without_x", "multiple_modals"}:
        return StepError(stage, state, "无法确认当前弹窗自己的关闭 X，已停止该店操作", observations=page)
    if state in {"identity_unconfirmed", "shop_card_mismatch"}:
        return StepError(stage, state, "最新清单代码或名称与当前店铺缺少唯一匹配证据", observations=page)
    if state == "us_switch_target_mismatch":
        return StepError(stage, state, "美区确认切换弹窗的目标店铺与当前队列不一致，未点击", observations=page)
    if state == "us_switch_scope_unconfirmed":
        return StepError(stage, state, "无法确认美区弹窗是已授权且目标唯一的普通店铺切换，未点击", observations=page)
    if "identity" in state or "mismatch" in state:
        return StepError(stage, state, "当前标签显示的店铺或地区与本店要求不一致", observations=page)
    return StepError(stage, state or "unknown_page_state", "页面控件或状态未达到当前步骤的核验条件", observations=page)


class ZiNiao:
    def __init__(self, shop, window, report_date, checkpoint):
        self.shop = shop
        self.window = window
        self.report_date = report_date
        self.checkpoint = checkpoint
        self.store_id = window["id"]
        self.source = (BASE / "temu-page.js").read_text(encoding="utf-8").strip()
        self.identity = {"match": shop["identity"], "confirmed": False}
        self.sample = {}
        self.unreadable_anchors = {}
        self.owned_tabs = {}

    def mark(self, stage, state, **evidence):
        self.checkpoint(stage, state, evidence)

    def pages(self, stage, *, recovery=False):
        rows = cli_json(
            ["page", "list", "--store-id", self.store_id, "--jq", PAGE_LIST],
            stage, retry_read=not recovery, process_limit=6 if recovery else 16, bridge_limit=4 if recovery else 12,
        )
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("targetId"), str) or not row["targetId"]
            for row in rows
        ) or len({row["targetId"] for row in rows}) != len(rows):
            raise StepError(stage, "unexpected_tabs", "紫鸟未返回可信的标签列表", retry=not recovery)
        return {row["targetId"]: row for row in rows}

    def page(self, stage, target, action, *, read=True, recovery=False, **extra):
        values = {
            "name": self.shop["name"], "code": self.shop["code"], "prefix": self.shop["source_name"],
            "identity": self.shop["identity"], "date": self.report_date, **extra,
        }
        script = (self.source + "(" + json.dumps(action) + "," + json.dumps(values, ensure_ascii=False) + ")").encode("utf-8")
        raw = cli_json(
            ["page", "exec", "--store-id", self.store_id, "--target-id", target,
             "--timeout", "4500" if recovery else "8500", "--stdin"],
            stage, script=script, retry_read=read,
            process_limit=8 if recovery else 16, bridge_limit=6 if recovery else 12,
        )
        data = raw.get("data", {}).get("data", {}) if isinstance(raw, dict) else {}
        if data.get("targetId") is not None and data["targetId"] != target:
            raise StepError(stage, "page_target_mismatch", "紫鸟页面回执未绑定本次所选标签")
        if data.get("targetId") is None or data.get("exceptionDetails") or not isinstance(data.get("result"), dict):
            raise StepError(stage, "page_read_failed", "紫鸟页面未成功返回所选标签的结构化核验结果", retry=read)
        page = data["result"]
        self.sample = page
        return page

    def confirm_window(self, stage, purpose):
        matches = [w for w in discover_windows() if w.get("storeId") == self.store_id
                   and w.get("storeName") == self.window["name"] and str(w.get("platformName", "")).startswith("Temu-")]
        if len(matches) != 1:
            raise StepError(stage, "window_identity_changed", "无法重新确认同一个报表下载专用窗口 ID 和名称")
        self.mark(stage, "window_identity_confirmed", purpose=purpose, storeId=self.store_id,
                  name=self.window["name"])

    def request_open(self, stage, purpose, *, retry=False):
        args = ["store", "open", "--id", self.store_id, "--expected-name", self.window["name"], "--jq", WINDOW_OPEN]
        fixed = purpose in {"reopen", "empty_recovery", "dedicated_reset_open"}
        if fixed:
            args += ["--url", HOME_URL]
        data = cli_json(args, stage, process_limit=34, bridge_limit=30, retry_read=retry)
        if not isinstance(data, dict) or data.get("name") != self.window["name"] or data.get("storeId") != self.store_id:
            raise StepError(stage, "window_open_mismatch", "打开回执未确认预期专用窗口的名称和 ID")
        path = Path(data.get("downloadFolderPath", ""))
        if not path.is_absolute() or path.name != self.window["name"]:
            raise StepError(stage, "download_folder_unconfirmed", "打开回执未给出该专用窗口下载目录")
        self.mark(stage, "window_open_ack", purpose=purpose, storeId=self.store_id, downloadFolder=str(path),
                  fixedSellerEntry=fixed, reused=data.get("reused") if isinstance(data.get("reused"), bool) else None)
        return path

    def seller_anchor(self, stage, tabs, previous_targets, purpose, *, verify_all=False, preferred=None):
        # Return the latest tab list as well so any later close decision uses current evidence.
        while len(self.unreadable_anchors) < MAX_ANCHOR_READ_FAILURES:
            checked = self.unreadable_anchors.keys() | {preferred}
            if any(target in tabs and anchor_kind(tabs[target]) == "unconfirmed" for target in checked):
                raise StepError(stage, "seller_anchor_scope_unconfirmed", "已检查的入口离开可核验的卖家中心范围")
            choices = {
                target: kind
                for kind in ("seller_center", "seller_login", "blank_startup", "temu_startup")
                for target, row in tabs.items()
                if target not in previous_targets and target not in self.unreadable_anchors and anchor_kind(row) == kind
            }
            target = preferred if preferred in choices else next(iter(choices), None)
            if target is None:
                return None, tabs
            kind = choices[target]
            read_back = verify_all or kind != "seller_center" or bool(self.unreadable_anchors)
            if read_back:
                try:
                    page = self.page(stage, target, "seller_anchor_read", read=False, recovery=True,
                                     anchorUrl=tabs[target]["url"])
                except StepError as exc:
                    if exc.reason not in WINDOW_READ_TRANSIENT:
                        raise
                    self.mark(stage, "seller_anchor_read_unavailable", purpose=purpose, target=target,
                              anchorKind=kind, error=exc.record())
                    if exc.reason == "window_unavailable":
                        return None, None
                    self.unreadable_anchors[target] = exc.reason
                    if len(self.unreadable_anchors) == MAX_ANCHOR_READ_FAILURES:
                        self.mark(stage, "seller_anchor_read_budget_exhausted", purpose=purpose,
                                  failedCount=len(self.unreadable_anchors))
                        return None, None
                    try:
                        tabs = self.pages(stage, recovery=True)
                    except StepError as relist:
                        if relist.reason not in WINDOW_READ_TRANSIENT:
                            raise
                        self.mark(stage, "seller_anchor_relist_unavailable", purpose=purpose, error=relist.record())
                        return None, None
                    self.mark(stage, "seller_anchor_relisted", purpose=purpose, failedTarget=target,
                              failedTargetStillListed=target in tabs, tabCount=len(tabs))
                    continue
                self.mark(stage, "seller_anchor_read", purpose=purpose, target=target,
                          anchorKind=kind, page=page)
                if page.get("state") == "seller_anchor_changed" and preferred is None and not self.unreadable_anchors:
                    return None, tabs
                if page.get("state") != "seller_anchor_ready":
                    raise state_failure(stage, page)
            self.mark(stage, "seller_anchor_acquired", purpose=purpose, target=target, anchorKind=kind,
                      tabCount=len(tabs), readBack=read_back, retainedSelection=target == preferred)
            return target, tabs
        return None, None

    def wait_window_tabs(self, stage, purpose, previous_targets, *, observing_close=False, preferred=None):
        deadline = time.monotonic() + 10
        stable_empty = 0
        last_observation = None
        latest = None
        extra_close_read = False
        while time.monotonic() < deadline or (observing_close and stable_empty == 1 and not extra_close_read):
            if time.monotonic() >= deadline:
                extra_close_read = True
            try:
                tabs = self.pages(stage, recovery=True)
            except StepError as exc:
                if exc.reason not in WINDOW_READ_TRANSIENT:
                    raise
                tabs = None
                condition = exc.reason
                observed_empty = observing_close and exc.reason == "window_unavailable"
            else:
                condition = "empty" if not tabs else "listed"
                observed_empty = not tabs
            latest = tabs
            stable_empty = stable_empty + 1 if observed_empty else 0
            observation = (condition, len(tabs) if tabs is not None else None)
            if observation != last_observation:
                self.mark(stage, "tab_list_observed", purpose=purpose, result=condition, tabCount=observation[1])
                last_observation = observation
            if observing_close:
                if tabs:
                    previous_targets.update(tabs)
                if stable_empty >= 2:
                    self.mark(stage, "window_close_settled" if purpose == "close" else "window_empty_confirmed",
                              consecutiveClosedObservations=stable_empty, earlierTargetCount=len(previous_targets))
                    return None, True
            elif tabs:
                target, _ = self.seller_anchor(stage, tabs, previous_targets, purpose,
                                               verify_all=purpose == "live_recovery", preferred=preferred)
                if target:
                    return target, False
            time.sleep(0.65)
        if observing_close and latest:
            # The close acknowledgement is not proof of shutdown. Re-read an exact current target.
            target, _ = self.seller_anchor(stage, latest, set(), purpose, verify_all=True)
            if target:
                self.mark(stage, "window_still_live_confirmed", purpose=purpose, target=target, tabCount=len(latest))
                return target, False
        return None, stable_empty >= 2

    def reuse_recovery_window(self, stage, target):
        self.mark(stage, "window_reuse_for_recovery", target=target, storeId=self.store_id)
        folder = self.request_open(stage, "live_recovery")
        current, _ = self.wait_window_tabs(stage, "live_recovery", set(), preferred=target)
        if not current:
            raise StepError(stage, "recovery_anchor_unconfirmed", "沿用窗口后未能确认可安全进入卖家中心的现时标签")
        return current, folder

    def wait_dedicated_reset(self, stage, old_targets, *, after_open=False):
        purpose = "after_open" if after_open else "after_close"
        deadline = time.monotonic() + (25 if after_open else 105)
        previous = None
        empty_window_confirmed = False
        while time.monotonic() < deadline:
            try:
                tabs = self.pages(stage, recovery=True)
            except StepError as exc:
                if exc.reason not in WINDOW_READ_TRANSIENT:
                    raise
                observation = (exc.reason, None, None, None)
            else:
                old_count = len(old_targets.intersection(tabs))
                if any(row["url"] not in RESET_REPORT_URLS and row["url"] != "about:blank" for row in tabs.values()):
                    raise StepError(stage, "dedicated_reset_scope_unconfirmed", "复位后标签列表出现超出报表范围的地址")
                kind, target = ("empty", None) if not tabs else ("waiting", None)
                if not old_count and len(tabs) == 1:
                    current, row = next(iter(tabs.items()))
                    if row["url"] in FIXED_SELLER_URLS:
                        kind, target = "fresh_fixed_entry", (current, row["url"])
                observation = (kind, len(tabs), old_count, target)
            if observation != previous:
                self.mark(stage, "dedicated_reset_tabs_observed", purpose=purpose, result=observation[0],
                          tabCount=observation[1], oldTargetsStillListed=observation[2],
                          target=observation[3][0] if observation[3] else None)
                empty_window_confirmed = False
            elif observation[0] == "empty" and not after_open:
                if empty_window_confirmed:
                    self.mark(stage, "dedicated_reset_empty_confirmed", purpose=purpose, tabCount=0)
                    return None
                # Obtain a fresh empty list after rechecking the same window, before the only fixed open.
                self.confirm_window(stage, "dedicated_reset_empty")
                empty_window_confirmed = True
            elif observation[0] == "fresh_fixed_entry":
                target, url = observation[3]
                self.confirm_window(stage, "dedicated_reset_fresh_target")
                try:
                    guard = self.page(stage, target, "seller_reentry_guard", read=False, recovery=True, anchorUrl=url)
                except StepError as exc:
                    if exc.reason not in WINDOW_READ_TRANSIENT:
                        raise
                    self.mark(stage, "dedicated_reset_guard_unavailable", purpose=purpose, target=target, error=exc.record())
                    previous = None
                    time.sleep(1.0)
                    continue
                self.mark(stage, "dedicated_reset_fresh_guard", purpose=purpose, target=target, page=guard)
                if guard.get("state") != "seller_reentry_ready":
                    raise state_failure(stage, guard)
                return target
            previous = observation
            time.sleep(1.0)
        raise StepError(stage, "dedicated_reset_unconfirmed",
                        "专用窗复位的有界等待内未验证到唯一新固定入口或实际空窗")

    def reset_dedicated_window(self, stage, known_download_folder):
        self.confirm_window(stage, "dedicated_reset")
        tabs = self.pages(stage, recovery=True)
        if not tabs:
            # Allow the original empty-window recovery to perform its own rechecks.
            return None
        if any(row["url"] not in RESET_REPORT_URLS for row in tabs.values()):
            raise StepError(stage, "dedicated_reset_scope_unconfirmed", "现时标签不能全部确认为报表专用地址，保留原窗口")
        if not self.unreadable_anchors.keys() <= tabs.keys():
            raise StepError(stage, "dedicated_reset_inventory_changed", "触发复位的故障标签已改变，保留原窗口")
        folder = Path(known_download_folder)
        if not folder.is_absolute() or folder.name != self.window["name"]:
            raise StepError(stage, "dedicated_reset_download_folder_unconfirmed", "无法从本轮之前的专用窗回执确认下载目录")
        self.mark(stage, "dedicated_reset_reserved", storeId=self.store_id, windowName=self.window["name"],
                  oldTabCount=len(tabs), oldTargets={target: row["url"] for target, row in tabs.items()},
                  failedReads=dict(self.unreadable_anchors))
        cli_json(["store", "close", "--id", self.store_id], stage, process_limit=24,
                 bridge_limit=20, ack="店铺已关闭")
        self.mark(stage, "dedicated_reset_close_ack", storeId=self.store_id, oldTabCount=len(tabs))
        old_targets = set(tabs)
        target = self.wait_dedicated_reset(stage, old_targets)
        if target is None:
            folder = self.request_open(stage, "dedicated_reset_open")
            target = self.wait_dedicated_reset(stage, old_targets, after_open=True)
        self.mark(stage, "dedicated_reset_ready", storeId=self.store_id, oldTabCount=len(tabs),
                  newTabCount=1, target=target)
        return target, folder

    def open(self, reopen, *, known_download_folder=None):
        stage = "reopen_window" if reopen else "open_window"
        self.mark(stage, "started", window=self.window)
        previous_targets = set()
        if reopen:
            self.confirm_window(stage, "reopen")
            try:
                prior = self.pages(stage, recovery=True)
            except StepError as exc:
                if exc.reason not in WINDOW_READ_TRANSIENT:
                    raise
                prior = None
                self.mark(stage, "preclose_tab_list_unavailable", error=exc.record())
            if prior:
                target, prior = self.seller_anchor(stage, prior, set(), "before_close", verify_all=True)
                if target:
                    return self.reuse_recovery_window(stage, target)
                if (known_download_folder and len(self.unreadable_anchors) == MAX_ANCHOR_READ_FAILURES
                        and set(self.unreadable_anchors.values()) <= RESET_READ_FAILURES):
                    reset = self.reset_dedicated_window(stage, known_download_folder)
                    if reset:
                        return reset
                if prior:
                    if any(anchor_kind(row) == "unconfirmed" for row in prior.values()):
                        raise StepError(stage, "window_contains_unconfirmed_tabs", "有未确认的标签且没有可沿用入口，保留窗口现状")
                    previous_targets.update(prior)
            close_requested = bool(prior and len(prior) == 1)
            if close_requested:
                self.mark(stage, "window_close_requested", storeId=self.store_id)
                try:
                    cli_json(["store", "close", "--id", self.store_id], stage, process_limit=24,
                             bridge_limit=20, ack="店铺已关闭")
                    self.mark(stage, "window_close_ack", storeId=self.store_id)
                except StepError as exc:
                    if exc.reason != "window_unavailable":
                        raise
                    self.mark(stage, "window_already_unavailable", error=exc.record())
            target, settled = self.wait_window_tabs(stage, "close" if close_requested else "before_open",
                                                     previous_targets, observing_close=True)
            if target:
                return self.reuse_recovery_window(stage, target)
            if not settled:
                raise StepError(stage, "window_state_unconfirmed", "无法证实专用窗口已空或仍有可安全进入的现时标签")
            self.unreadable_anchors.clear()
        purpose = "reopen" if reopen else "initial"
        folder = self.request_open(stage, purpose, retry=not reopen)
        target, empty = self.wait_window_tabs(stage, purpose, previous_targets)
        if target:
            return target, folder
        if reopen and empty:
            self.confirm_window(stage, "empty_recovery")
            tabs = self.pages(stage, recovery=True)
            self.mark(stage, "empty_recovery_tab_recheck", tabCount=len(tabs))
            target, _ = self.seller_anchor(stage, tabs, previous_targets, "empty_recheck")
            if target:
                return target, folder
            if not tabs:
                self.mark(stage, "empty_recovery_open", storeId=self.store_id)
                recovered_folder = self.request_open(stage, "empty_recovery")
                if recovered_folder != folder:
                    raise StepError(stage, "download_folder_changed", "同一专用窗口空标签恢复的下载目录不一致")
                target, _ = self.wait_window_tabs(stage, "empty_recovery", previous_targets)
                if target:
                    return target, folder
                raise StepError(stage, "no_seller_tab_after_empty_recovery", "空窗口补开一次后仍未取得可安全进入的卖家中心标签")
        raise StepError(stage, "no_new_seller_tab", "专用窗口没有可安全进入固定卖家中心的现时标签", retry=not reopen)

    def read_seller_entry(self, stage, target, purpose):
        try:
            current = self.pages(stage, recovery=True).get(target)
        except StepError as exc:
            if exc.reason in {"cli_timeout", "bridge_timeout", "window_unavailable"}:
                exc.retry = True
            raise
        if not current:
            self.mark(stage, "seller_entry_target_missing", target=target, purpose=purpose)
            raise StepError(stage, "seller_entry_target_missing", "实时列表未见本次选定的入口标签", retry=True)
        url = current.get("url")
        if anchor_kind(current) == "unconfirmed":
            raise StepError(stage, "seller_reentry_scope_mismatch", "本次所选标签已离开可核验的卖家中心入口")
        fixed = url in FIXED_SELLER_URLS or url == LOGIN_URL
        action = "seller_reentry_guard" if fixed else "seller_anchor_read"
        guard = self.page(stage, target, action, read=True, recovery=True, anchorUrl=url)
        self.mark(stage, "seller_entry_read", target=target, purpose=purpose, page=guard)
        if guard.get("state") != ("seller_reentry_ready" if fixed else "seller_anchor_ready"):
            raise state_failure(stage, guard)
        return url, guard

    def visit_seller_url(self, stage, target, url):
        self.mark(stage, "navigating", target=target, requestedRoute=url)
        cli_json(["page", "visit", "--store-id", self.store_id, "--target-id", target,
                  "--url", url, "--wait-until", "domcontentloaded", "--timeout", "10500"],
                 stage, retry_read=True, ack="页面已导航")

    def visit_home(self, target, *, allow_reentry=True):
        stage = "seller_home"
        entry, guard = self.read_seller_entry(stage, target, "before_navigation")
        if entry == LOGIN_URL:
            self.mark(stage, "seller_login_entry", target=target)
            return
        if entry == SHOP_HUB_URL:
            state = ("already_at_seller_management" if guard.get("hubState") == "hub_ready"
                     else "seller_management_readiness_pending")
            self.mark(stage, state, target=target, page=guard)
            return
        destinations = (SHOP_HUB_URL,) if entry == HOME_URL else (HOME_URL, SHOP_HUB_URL)
        for url in destinations:
            while True:
                try:
                    self.visit_seller_url(stage, target, url)
                except StepError as exc:
                    if exc.reason not in {"cli_timeout", "bridge_timeout"}:
                        raise
                    self.mark(stage, "in_place_navigation_interrupted", target=target, error=exc.record())
                    actual, _ = self.read_seller_entry(stage, target, "after_navigation_timeout")
                    if actual == LOGIN_URL:
                        self.mark(stage, "seller_login_entry", target=target)
                        return
                    if actual in {url, SHOP_HUB_URL}:
                        self.mark(stage, "navigation_recovered_by_read", target=target, confirmedRoute=actual)
                        if actual == SHOP_HUB_URL:
                            return
                        break
                    if not allow_reentry or actual != HOME_URL or url != SHOP_HUB_URL:
                        raise
                    allow_reentry = False
                    self.mark(stage, "in_place_reentry", target=target, entry="site_main")
                else:
                    break

    def refresh_stalled_hub(self, stage, target):
        route, guard = self.read_seller_entry(stage, target, "before_hub_refresh")
        if route == LOGIN_URL:
            self.mark(stage, "seller_login_entry", target=target)
            return
        if route != SHOP_HUB_URL:
            raise StepError(stage, "seller_hub_refresh_scope_unconfirmed", "刷新前原标签已离开固定管理页")
        if guard.get("hubState") == "hub_ready" or guard.get("loginVisible") is True:
            self.mark(stage, "seller_hub_became_available", target=target, page=guard)
            return
        if not verified_empty_hub(guard):
            raise StepError(stage, "seller_hub_refresh_scope_unconfirmed", "刷新前未确认管理页仍处于无店名加载状态",
                            observations=guard)
        self.mark(stage, "seller_hub_refresh_requested", target=target, page=guard)
        try:
            self.visit_seller_url(stage, target, SHOP_HUB_URL)
        except StepError as exc:
            if exc.reason not in {"cli_timeout", "bridge_timeout"}:
                raise
            self.mark(stage, "seller_hub_refresh_interrupted", target=target, error=exc.record())
        route, after = self.read_seller_entry(stage, target, "after_hub_refresh")
        if route not in {SHOP_HUB_URL, LOGIN_URL}:
            raise StepError(stage, "seller_hub_refresh_scope_unconfirmed", "刷新后原标签未确认仍在固定管理页")
        self.mark(stage, "seller_hub_refresh_checked", target=target, page=after)

    def reread_loading_us(self, stage, target, source, first, before):
        self.mark(stage, "us_loading_read_interrupted", target=target, transitionedFrom=source,
                  error=first.record(), lastPage=before)
        deadline = time.monotonic() + 10
        previous = None
        while True:
            row = self.pages(stage, recovery=True).get(target)
            address = row.get("url", "") if row else ""
            url = urlsplit(address)
            allowed = (url.scheme == "https" and url.netloc == US and url.path in {"/", "/auth/authentication"})
            condition = ("authorized" if allowed else "missing" if row is None
                         else "blank" if address == "about:blank" else "outside_scope")
            if condition != previous:
                self.mark(stage, "us_recovery_relocated", target=target, originalTargetListed=row is not None,
                          originalTargetAuthorized=allowed, observation=condition)
                previous = condition
            if allowed:
                break
            if condition == "outside_scope" or time.monotonic() >= deadline:
                raise StepError(stage, "us_recovery_target_unconfirmed", "在专用窗口的有界等待内未确认本次绑定的美区新标签")
            time.sleep(0.55)
        page = self.page(stage, target, "regional_identity", read=False, recovery=True)
        self.mark(stage, "us_recovery_read", target=target, page=page)
        if page.get("state") != "regional_ready":
            if page.get("state") == "regional_loading":
                raise StepError(stage, "us_recovery_identity_unconfirmed", "同一美区标签的只读复核仍未确认实际店名和站点",
                                observations=page)
            raise state_failure(stage, page)
        if ((page.get("shop"), page.get("region")) != (self.shop["name"], "美国")
                or page.get("confirmedReads") != 2):
            raise state_failure(stage, dict(page, state="us_identity_mismatch"))
        self.mark(stage, "regional_ready", target=target, page=page)
        return page

    def login_read(self, target, stage, action, success, *, auth_submit_limit=1, regional_source=None):
        submitted = False
        terms_sent = False
        auth_submits = 0
        switch_sent = False
        regional_sample = None
        last_loading = None
        regional = action == "regional"
        initial = time.monotonic()
        deadline = initial + 16
        last = None
        hub_rechecked = False
        refreshed_document = None
        email_requested = False
        returned_home = False
        while True:
            if time.monotonic() >= deadline:
                if (action != "hub" or hub_rechecked or submitted or terms_sent or auth_submits
                        or not verified_empty_hub(last)):
                    break
                self.refresh_stalled_hub(stage, target)
                hub_rechecked = True
                deadline = time.monotonic() + 16
            try:
                page = self.page(stage, target, action, loginAllowed=not submitted,
                                 loginRefreshFrom=refreshed_document, emailRequested=email_requested,
                                 loginSubmitted=submitted and not terms_sent,
                                 authorizationAllowed=auth_submits < auth_submit_limit,
                                 switchAllowed=regional and not switch_sent)
            except StepError as first:
                prior = last or {}
                startup = (prior.get("state") == "unexpected_host" and prior.get("route") == "blank"
                           or prior.get("state") == "regional_loading" and prior.get("route") in
                           {US + "/", US + "/auth/authentication"})
                unclassified = first.exit_code == 5 and first.reason in {"cli_rejected", "cdp_error"}
                if (regional and regional_source and startup and unclassified
                        and not (switch_sent or auth_submits or submitted or terms_sent)):
                    return self.reread_loading_us(stage, target, regional_source, first, prior)
                raise
            state = page["state"]
            if state == success:
                if regional:
                    identity = (page.get("shop"), page.get("region"))
                    if identity != (self.shop["name"], "美国"):
                        raise state_failure(stage, dict(page, state="us_identity_mismatch"))
                    if regional_sample != identity:
                        regional_sample = identity
                        self.mark(stage, "regional_identity_first_read", target=target, page=page)
                        last = page
                        time.sleep(0.7)
                        continue
                self.mark(stage, state, target=target, page=page)
                return page
            regional_sample = None
            if regional and state in {"regional_loading", "unexpected_host"}:
                loading = (state, page.get("shop"), page.get("region"), page.get("route"))
                if loading != last_loading:
                    self.mark(stage, state, target=target, page=page)
                    last_loading = loading
            if state == "us_switch_clicked":
                if not regional or switch_sent:
                    raise StepError(stage, "us_switch_scope_unconfirmed", "本次进入的普通切店已提交过", observations=page)
                switch_sent = True
                self.mark(stage, state, target=target, page=page)
            elif state == "login_refresh_requested":
                origin = page.get("documentStart")
                if (action != "hub" or refreshed_document is not None or submitted or email_requested
                        or not isinstance(origin, (int, float)) or origin <= 0):
                    raise state_failure(stage, page)
                refreshed_document = origin
                self.mark(stage, state, target=target)
                initial = time.monotonic()
                deadline = initial + 20
            elif state == "email_requested":
                if email_requested or submitted:
                    raise state_failure(stage, page)
                email_requested = True
                initial = time.monotonic()
                self.mark(stage, state, target=target)
            elif (action == "hub" and state == "hub_controls_loading" and submitted
                  and not returned_home and page.get("route") == HUB + "/"
                  and page.get("readyState") == "complete" and page.get("loginVisible") is False):
                returned_home = True
                self.visit_home(target, allow_reentry=False)
            elif state == "login_clicked":
                submitted = True
                self.mark(stage, state, target=target)
            elif state == "legal_clicked":
                terms_sent = True
                self.mark(stage, state, target=target)
            elif state == "authorization_clicked":
                auth_submits += 1
                if auth_submits > auth_submit_limit:
                    raise StepError(stage, "authorization_result_unconfirmed", "授权对话框未正常过渡到下一页面", observations=page)
            elif state in {"hub_loading", "hub_controls_loading", "regional_loading", "ads_loading",
                           "closed_modal_x", "authorization_checked", "authorization_waiting",
                           "login_not_ready", "login_already_attempted", "us_switch_waiting"}:
                pass
            elif state == "unexpected_host" and page.get("route") == "blank":
                pass
            elif state == "prefill_missing" and time.monotonic() - initial < 6:
                pass
            else:
                raise state_failure(stage, page)
            last = page
            time.sleep(0.7)
        if last and last.get("state") == "login_already_attempted":
            raise state_failure(stage, last)
        if action == "hub" and last and (submitted or terms_sent or auth_submits):
            last = dict(last, loginPending=True)
        raise StepError(stage, "page_ready_timeout", "等待页面显示稳定的实际店铺、站点或登录完成超时", retry=True, observations=last)

    def select_shop(self, target, hub):
        stage = "shop_identity"
        previous = hub.get("shop")
        self.identity["sellerCenterName"] = previous
        self.identity["pageCodeMatched"] = bool(hub.get("codeSeen"))
        if previous == self.shop["name"] and self.shop["identity"] != "unique_live_prefix":
            self.mark(stage, "current_shop_seen", target=target, page=hub)
            return
        self.mark(stage, "checking_shop_picker", target=target)
        observed = None
        for _ in range(4):
            page = self.page(stage, target, "shop")
            state = page["state"]
            if page.get("listedName"):
                observed = page
            if state in {"closed_modal_x", "switch_requested"} and observed:
                break
            if state not in {"picker_requested", "closed_modal_x"}:
                raise state_failure(stage, page)
            time.sleep(0.65)
        else:
            raise StepError(stage, "shop_picker_timeout", "等待已确认专用窗口的店铺清单超时", retry=True, observations=observed)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            confirm = self.page(stage, target, "shop_result")
            if confirm["state"] == "shop_confirmed":
                self.identity.update(
                    sellerCenterName=confirm["shop"], picker=observed,
                    pageCodeMatched=bool(observed.get("codeSeen") or confirm.get("codeSeen")),
                )
                self.mark(stage, "shop_confirmed", target=target, page=confirm, picker=observed)
                return
            if confirm["state"] not in {"switch_waiting", "switch_confirmation_clicked", "closed_modal_x"}:
                raise state_failure(stage, confirm)
            time.sleep(0.65)
        raise StepError(stage, "shop_switch_timeout", "专用窗口切店后未显示预期店铺", retry=True, observations=observed)

    def navigation(self, stage, target, action, next_host, requested):
        self.mark(stage, "starting", target=target)
        before = self.pages(stage)
        source_host = page_host(before.get(target, {}))
        page = self.page(stage, target, action)
        for _ in range(3):
            if page["state"] != "closed_modal_x":
                break
            page = self.page(stage, target, action)
        if page["state"] not in {requested, "authorization_checked", "authorization_clicked"}:
            raise state_failure(stage, page)
        authorized = page["state"] == "authorization_clicked"
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            tabs = self.pages(stage)
            transitions = [key for key, row in tabs.items() if page_host(row) == next_host and
                           (key not in before or key == target and page_host(before.get(key, {})) != next_host)]
            if len(transitions) == 1:
                if transitions[0] not in before:
                    self.owned_tabs[transitions[0]] = next_host
                self.mark(stage, "fresh_tab", target=transitions[0], transitionedFrom=target)
                return transitions[0]
            if len(transitions) > 1:
                raise StepError(stage, "tab_transition_ambiguous", "有多个新候选标签，无法确认本次点击的目标页面")
            if target in tabs and page_host(tabs[target]) == source_host:
                state = self.page(stage, target, "authorize", authorizationAllowed=not authorized)["state"]
                if state == "authorization_clicked":
                    authorized = True
                elif state == "unexpected_host" and self.sample.get("route") == "blank":
                    pass
                elif state not in {"no_modal", "authorization_checked", "closed_modal_x", "authorization_waiting"}:
                    raise state_failure(stage, self.sample)
            time.sleep(0.6)
        raise StepError(stage, "new_tab_timeout", "未观察到本次操作打开的目标页面", retry=True, observations=self.sample)

    def reread_new_ads(self, target, source, first, interruption):
        stage = "product_ads"
        self.mark(stage, interruption, target=target, transitionedFrom=source, error=first.record())
        deadline = time.monotonic() + 8
        previous = None
        while True:
            try:
                listed = self.pages(stage, recovery=True).get(target)
            except StepError as exc:
                self.mark(stage, "ads_recovery_relocation_failed", target=target, error=exc.record())
                raise
            address = listed.get("url", "") if listed is not None else ""
            original = address in {"https://" + ADS + "/", ADS_INDEX_URL, ADS_REPORT_URL}
            condition = ("authorized" if original else "missing" if listed is None
                         else "blank" if address == "about:blank" else "outside_scope")
            if condition != previous:
                self.mark(stage, "ads_recovery_relocated", target=target, originalTargetListed=listed is not None,
                          originalTargetAuthorized=original, observation=condition)
                previous = condition
            if original:
                break
            if condition == "outside_scope" or time.monotonic() >= deadline:
                raise StepError(stage, "ads_recovery_target_unconfirmed", "在专用窗口的有界等待内未确认本次绑定的推广标签")
            time.sleep(0.55)
        try:
            page = self.page(stage, target, "ads_identity", read=False, recovery=True, waitForIdentity=True)
        except StepError as exc:
            self.mark(stage, "ads_recovery_read_failed", target=target, error=exc.record())
            raise
        self.mark(stage, "ads_recovery_read", target=target, page=page)
        if page.get("state") == "ads_loading":
            raise StepError(stage, "ads_recovery_identity_unconfirmed", "限定只读复核未确认实际店铺及美国区",
                            observations=page)
        if page.get("state") != "ads_ready":
            raise state_failure(stage, page)
        return page

    def load_new_ads(self, target, source):
        stage = "product_ads"
        try:
            page = self.page(stage, target, "ads_identity", read=False)
        except StepError as first:
            # Only the fresh bound Ads target gets a read-only recheck of an unclassified exit 5.
            recoverable = first.reason in {"cli_timeout", "bridge_timeout"} or (
                first.exit_code == 5 and first.reason in {"cli_rejected", "cdp_error"}
            )
            if not recoverable:
                raise
            page = self.reread_new_ads(target, source, first, "ads_first_read_interrupted")
        state = page.get("state")
        if state in {"ads_loading", "ads_dismissible_modal"} or (
                state == "unexpected_host" and page.get("route") == "blank"):
            self.mark(stage, "ads_startup_read", target=target, page=page)
            try:
                page = self.login_read(target, stage, "ads", "ads_ready")
            except StepError as exc:
                # The normal entry/poll can fail after the initial read. Never repeat its clicks here.
                if exc.exit_code != 5 or exc.reason not in {"cli_rejected", "cdp_error"}:
                    raise
                page = self.reread_new_ads(target, source, exc, "ads_followup_read_interrupted")
        if page.get("state") == "ads_ready":
            if (page.get("shop"), page.get("region")) != (self.shop["name"], "美国"):
                raise state_failure(stage, dict(page, state="ads_identity_or_region_mismatch"))
            self.mark(stage, "ads_ready", target=target, page=page)
            return page
        raise state_failure(stage, page)

    def read_report_route(self, stage, target):
        page = self.page(stage, target, "report_route_guard", read=False, recovery=True)
        if page.get("state") not in {"ads_ready", "ads_loading"}:
            raise state_failure(stage, page)
        if page.get("state") == "ads_ready" and (page.get("shop"), page.get("region")) != (self.shop["name"], "美国"):
            raise state_failure(stage, dict(page, state="ads_identity_or_region_mismatch"))
        return page

    def wait_report_route(self, stage, target, purpose, *, initial=None):
        deadline = time.monotonic() + 8
        consecutive = int(bool(initial and initial.get("state") == "ads_ready" and initial.get("route") == ADS_REPORT_ROUTE))
        last = initial
        while time.monotonic() < deadline:
            page = self.read_report_route(stage, target)
            if page != last:
                self.mark(stage, "report_route_observed", target=target, purpose=purpose, page=page)
            if page.get("state") == "ads_ready" and page.get("route") == ADS_REPORT_ROUTE:
                consecutive += 1
                if consecutive == 2:
                    self.mark(stage, "report_route_confirmed", target=target, purpose=purpose, page=page, confirmedReads=2)
                    return True, page
            else:
                consecutive = 0
            last = page
            time.sleep(0.55)
        return False, last

    def enter_report_view(self, target):
        stage = "report_entry"
        self.mark(stage, "selecting", target=target)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            page = self.page(stage, target, "enter_report")
            menu = page["state"]
            if menu in {"report_requested", "report_route"}:
                self.mark(stage, menu, target=target)
                break
            if menu not in {"closed_modal_x", "ads_loading"}:
                raise state_failure(stage, page)
            time.sleep(0.75)
        else:
            raise StepError(stage, "report_menu_unconfirmed", "未能确认已请求数据报表菜单", observations=page)
        confirmed, last = self.wait_report_route(stage, target, "menu")
        if confirmed:
            return
        if menu != "report_requested" or not verified_report_home(last, self.shop["name"]):
            raise StepError(stage, "report_route_unconfirmed", "未确认报表路由或当前推广首页的实际身份", observations=last)

        listed = self.pages(stage, recovery=True).get(target)
        if not listed or listed.get("url") not in {ADS_INDEX_URL, ADS_REPORT_URL}:
            raise StepError(stage, "report_route_target_unconfirmed", "未能在专用窗口定位本次绑定的推广标签")
        current = self.read_report_route(stage, target)
        if current.get("state") == "ads_ready" and current.get("route") == ADS_REPORT_ROUTE:
            confirmed, last = self.wait_report_route(stage, target, "late_menu", initial=current)
            if confirmed:
                return
            raise StepError(stage, "report_route_unconfirmed", "菜单跳转后未连续确认报表路由与身份", observations=last)
        if listed["url"] != ADS_INDEX_URL or not verified_report_home(current, self.shop["name"]):
            raise StepError(stage, "report_route_target_unconfirmed", "当前标签未通过固定报表地址进入前的核验", observations=current)
        self.mark(stage, "fixed_report_navigation_requested", target=target, page=current, requestedRoute=ADS_REPORT_URL)
        try:
            cli_json(["page", "visit", "--store-id", self.store_id, "--target-id", target,
                      "--url", ADS_REPORT_URL, "--wait-until", "domcontentloaded", "--timeout", "10500"],
                     stage, ack="页面已导航")
        except StepError as exc:
            if exc.reason not in {"bridge_timeout", "cli_timeout"}:
                raise
            self.mark(stage, "fixed_report_navigation_interrupted", target=target, error=exc.record())
        confirmed, last = self.wait_report_route(stage, target, "fixed_report")
        if confirmed:
            return
        if verified_report_home(last, self.shop["name"]):
            raise StepError(stage, "report_route_timeout", "已核对的美国站推广标签仍停在首页",
                            retry=True, observations=last)
        raise StepError(stage, "report_route_unconfirmed", "固定导航后未确认报表路由和实际店铺", observations=last)

    def report_view(self, target):
        self.enter_report_view(target)
        stage = "report_type"
        self.mark(stage, "selecting", target=target)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            page = self.page(stage, target, "product_type")
            if page["state"] == "type_already_active":
                self.mark(stage, page["state"], target=target)
                break
            if page["state"] not in {"closed_modal_x", "type_clicked", "ads_loading", "type_unconfirmed"}:
                raise state_failure(stage, page)
            time.sleep(0.75)
        else:
            raise StepError(stage, "report_control_timeout", "报表类型控件未达到可核验状态", retry=True, observations=page)
        time.sleep(0.8)
        stage = "report_date"
        self.mark(stage, "selecting", target=target)
        for action, label in (("yesterday", "昨日"), ("regional_today", "今日")):
            self.mark(stage, "trying_visible_preset", target=target, preset=label)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                page = self.page(stage, target, action)
                if page["state"] in {"date_already_confirmed", "preset_active"}:
                    self.mark(stage, page["state"], target=target, page=page)
                    break
                if page["state"] not in {"closed_modal_x", "date_preset_clicked", "date_scope_unconfirmed"}:
                    raise state_failure(stage, page)
                time.sleep(0.7)
            if page.get("matchDates") is True:
                break
        else:
            raise StepError(stage, "report_date_unconfirmed",
                            f"页面起止未确认为北京时间昨天 {self.report_date}", observations=page)
        stage = "report_count"
        self.mark(stage, "reading", target=target)
        previous = None
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            page = self.page(stage, target, "report")
            if page["state"] == "report_verified":
                signature = (page["dates"], page["itemCount"], page["countLabel"])
                if signature == previous:
                    return page
                previous = signature
            elif page["state"] in {"report_pending", "ads_loading", "closed_modal_x", "wrong_report_route"}:
                previous = None
            else:
                raise state_failure(stage, page)
            time.sleep(0.9)
        if page.get("dates") and page.get("dates") != [self.report_date, self.report_date]:
            raise StepError("report_date", "report_date_unconfirmed",
                            f"页面起止未确认为北京时间昨天 {self.report_date}", observations=page)
        raise StepError(stage, "report_read_timeout", "连续核对页面美国区报表、日期或条数超时", retry=True, observations=page)

    def cleanup_owned_tabs(self):
        stage = "tab_cleanup"
        for target, host in reversed(list(self.owned_tabs.items())):
            try:
                tabs = self.pages(stage, recovery=True)
                if target not in tabs:
                    self.mark(stage, "already_closed", target=target)
                    continue
                if page_host(tabs[target]) != host:
                    self.mark(stage, "scope_changed_preserved", target=target)
                    continue
                script = b"setTimeout(() => window.close(), 100); 'closing'"
                try:
                    cli_json(["page", "exec", "--store-id", self.store_id, "--target-id", target,
                              "--timeout", "4500", "--stdin"], stage, script=script,
                             process_limit=8, bridge_limit=6)
                except StepError as exc:
                    self.mark(stage, "close_command_interrupted", target=target, error=exc.record())
                time.sleep(0.5)
                remaining = self.pages(stage, recovery=True)
                self.mark(stage, "closed" if target not in remaining else "close_unconfirmed", target=target)
            except StepError as exc:
                self.mark(stage, "cleanup_failed", target=target, error=exc.record())

    def prepare(self, reopen=False, *, known_download_folder=None):
        hub_target, folder = self.open(reopen, known_download_folder=known_download_folder)
        self.visit_home(hub_target, allow_reentry=not reopen)
        hub = self.login_read(hub_target, "seller_home", "hub", "hub_ready")
        self.select_shop(hub_target, hub)
        us_target = self.navigation("us_seller_center", hub_target, "enter_us", US, "us_requested")
        us = self.login_read(us_target, "us_seller_center", "regional", "regional_ready", regional_source=hub_target)
        ads_target = self.navigation("product_ads", us_target, "enter_ads", ADS, "ads_requested")
        ads = self.load_new_ads(ads_target, us_target)
        self.identity["regionalName"] = us["shop"]
        self.identity["adsName"] = ads["shop"]
        self.identity["regionalRegion"] = us["region"]
        page = self.report_view(ads_target)
        code_matched = bool(self.identity.get("pageCodeMatched") or us.get("codeSeen") or ads.get("codeSeen"))
        self.identity["pageCodeMatched"] = code_matched
        if code_matched:
            self.identity["pageCode"] = self.shop["code"]
        self.identity["confirmed"] = self.shop["identity"] != "page_code" or code_matched
        return {"page": page, "identity": self.identity, "target": ads_target, "download_folder": str(folder)}

    def export(self, target, count):
        return self.page("export_click", target, "download", count=count, read=False)
