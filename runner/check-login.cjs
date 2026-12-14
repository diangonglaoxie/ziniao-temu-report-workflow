// Run the actual browser action against a minimal, offline DOM. No live login or account data.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require("node:path").join(__dirname, "temu-page.js"), "utf8");
const events = [];
class Element {
  constructor(label) { this.innerText = label; this.children = []; }
  getClientRects() { return [{}]; }
  getAttribute(name) { return name === "placeholder" ? "test" : null; }
  matches(name) { return name === ":placeholder-shown" && !this.filled; }
  get value() { throw Error("credential value read"); }
  click() { events.push(this.innerText); }
}
const emailTab = new Element("邮箱登录"), email = new Element("邮箱"), password = new Element("密码");
const submit = new Element("登录"), terms = new Element("同意并登录");
terms.parentElement = new Element("是否阅读并同意《账号使用须知》《隐私政策》 同意并登录 不同意");
const url = new URL("https://seller.kuajingmaihuo.com/login");
url.reload = () => events.push("refresh");
const entries = new Map();
const document = {body: {innerText: ""}, readyState: "complete", querySelectorAll: q => entries.get(q) || []};
const clock = {timeOrigin: 10};
const act = vm.runInNewContext(source, {document, location:url, performance:clock, HTMLElement:Element,
  getComputedStyle: () => ({visibility:"visible"}), setTimeout: f => f()});
const opts = {anchorUrl:url.href, loginAllowed:true};
const expect = (state, action="hub") => assert.equal(act(action, opts).state, state);
entries.set("button, a, label, span, div, li, [role=tab]", [emailTab]);
entries.set('input[type="password"]', [password]);
expect("seller_anchor_ready", "seller_anchor_read");
expect("seller_reentry_ready", "seller_reentry_guard");
document.body.innerText = "请完成安全验证";
expect("captcha_or_security");
expect("captcha_or_security", "seller_anchor_read");
document.body.innerText = "";
url.pathname = "/login-other";
expect("seller_anchor_changed", "seller_anchor_read");
expect("unexpected_hub");
url.pathname = "/login";
expect("login_refresh_requested");
opts.loginRefreshFrom = clock.timeOrigin;
expect("login_not_ready");
clock.timeOrigin++;
expect("email_requested");
opts.emailRequested = true;
expect("login_not_ready");
entries.set('input[type="email"], input:not([type="password"])[placeholder*="邮箱"]', [email]);
entries.set("button", [submit]);
expect("prefill_missing");
email.filled = password.filled = true;
expect("login_clicked");
opts.loginAllowed = false;
opts.loginSubmitted = true;
expect("login_already_attempted");
entries.set("button", [submit, terms]);
const known = terms.parentElement.innerText;
terms.parentElement.innerText += "授权第三方";
expect("login_terms_unconfirmed");
terms.parentElement.innerText = known;
expect("legal_clicked");
opts.loginSubmitted = false;
expect("login_already_attempted");
url.pathname = "/settle/site-main";
entries.clear();
entries.set('[class*="site-main_storeBox__"] [class*="site-main_mallName__"]', [new Element("Example")]);
entries.set('[class*="site-main_storeBox__"] a[data-testid="beast-core-button-link"]', [new Element("切换")]);
expect("hub_ready");
assert.deepEqual(events, ["refresh", "邮箱登录", "登录", "同意并登录"]);
console.log("OK: seller login, guard checks, single submission, return to management");
