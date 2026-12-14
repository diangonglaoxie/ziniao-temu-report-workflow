((action, args) => {
  const host = location.hostname;
  const path = location.pathname;
  const HUB = "seller.kuajingmaihuo.com";
  const US = "agentseller-us.temu.com";
  const ADS = "ads.temu.com";
  const text = e => (e?.innerText || e?.textContent || "").trim().replace(/\s+/g, " ");
  const visible = e => !!e?.getClientRects().length &&
    getComputedStyle(e).visibility === "visible";
  const all = (selector, scope = document) => Array.from(scope.querySelectorAll(selector)).filter(visible);
  const one = items => items.length === 1 ? items[0] : null;
  const find = (selector, name, scope = document) => all(selector, scope).filter(e => text(e) === name);
  const enabled = e => e && !e.disabled && e.getAttribute("aria-disabled") !== "true";
  const click = e => {
    if (!enabled(e)) return false;
    if (e instanceof HTMLElement) e.click();
    else e.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true}));
    return true;
  };
  const reply = (state, extra = {}) => ({state, route: host + path, ...extra});
  const allowed = [HUB, US, ADS].includes(host);
  const checkingAnchor = action === "seller_anchor_read";
  const anchorPage = location.protocol === "about:" ? "about:" + path : location.origin + path;
  if (checkingAnchor && anchorPage !== args.anchorUrl) return {state:"seller_anchor_changed"};
  if (action === "report_route_guard" && location.origin !== "https://" + ADS) return {state:"unexpected_ads_page"};
  if (!allowed && !checkingAnchor) return reply("unexpected_host");

  const visibleModals = () => {
    const roots = all('[data-testid="beast-core-modal-inner"], [role="dialog"], [aria-modal="true"], dialog[open]');
    return roots.filter(e => !roots.some(child => child !== e && e.contains(child)));
  };
  const modals = visibleModals();
  const modal = one(modals);
  const subtitle = modal ? text(modal) : "";
  const shopPicker = modal && all('[class*="site-main_mallSection__"]', modal).length > 0 &&
    find("div", "我的店铺", modal).length > 0;
  const securityPrompt = (route, label) => /(?:captcha|challenge|risk-verify)/i.test(route) ||
    all('iframe[src*="captcha" i], [class*="geetest" i], [class*="captcha-slider" i], input[autocomplete="one-time-code"]').length > 0 ||
    /短信验证码|图形验证码|完成安全验证|拖动滑块|人机验证|输入验证码|身份验证|安全验证/.test(label);
  const pricePrompt = label => /调价|促销|建议降价|接受新价格|启用折扣|价格保护|申报价变更|降价/.test(label);
  const verification = securityPrompt(path, subtitle);
  const loginRoute = location.origin === "https://" + HUB && path === "/login";
  if (loginRoute && (checkingAnchor || action === "seller_reentry_guard" || action === "hub")) {
    const notice = document.body?.innerText || "";
    if (verification || /安全验证|验证码验证|滑块验证|请完成验证|请拖动|环境异常|短信验证|身份验证|人机验证|输入验证码/.test(notice))
      return {state:"captcha_or_security"};
    if (/账号不匹配|账号异常|密码错误|密码不正确|登录失败|账号已锁定|账号已冻结/.test(notice))
      return {state:"login_rejected"};
  }
  const price = pricePrompt(subtitle);

  const hubNames = all('[class*="site-main_storeBox__"] [class*="site-main_mallName__"]');
  const hubName = text(one(hubNames));
  const hubSwitches = () => find('[class*="site-main_storeBox__"] a[data-testid="beast-core-button-link"]', "切换");
  const readUsName = () => text(one(all('[class*="account-info_accountInfo"] [class*="account-info_mallInfo"]')));
  const readUsRegion = () => text(one(all('[class*="index-module__routeName"] [class*="index-module__drLabel"]')));
  const usName = readUsName();
  const usRegion = readUsRegion();
  const placeholder = name => ["", "-", "—", "–", "－"].includes(name);
  const adsName = text(one(all('._3oSenH21')));
  const shop = host === HUB ? hubName : host === US ? usName : adsName;
  const close = () => {
    const scope = modal?.closest('[data-testid="beast-core-modal-container"]') || modal;
    if (!scope) return reply("modal_without_x");
    const x = one(all(
      '[data-testid="beast-core-modal-icon-close"], button[aria-label="关闭"], ' +
      'button[aria-label="Close"], button[title="关闭"], button[title="Close"], ' +
      '[role="button"][aria-label="关闭"], [role="button"][aria-label="Close"]', scope
    ));
    return reply(click(x) ? "closed_modal_x" : "modal_without_x");
  };

  const sourceCode = args.code || "";
  const pairedCode = scope => {
    if (!sourceCode || !scope) return false;
    return new RegExp('(?:店铺(?:ID|编码|代码|编号)|商家(?:ID|编码|代码|编号))\\s*[:：#]?\\s*' +
      sourceCode + '(?!\\d)', 'i').test(text(scope));
  };
  const cardName = card => text(one(all('[class*="site-main_mallName__"]', card)))
    .replace(/(?:半托管|全托管)$/, "").trim();
  const profileCode = () => {
    const namePanels = all('[class*="site-main_storeBox__"], [class*="account-info_accountInfo"], ._3E9bOj4c')
      .filter(e => shop === args.name && text(e).includes(args.name));
    return namePanels.some(pairedCode);
  };
  const switchTo = () => {
    if (!shopPicker) {
      if (modal) return close();
      const trigger = one(hubSwitches());
      return reply(click(trigger) ? "picker_requested" : "no_shop_picker", {shop: hubName});
    }
    const cards = all('[class*="site-main_mallSection__"]', modal);
    const target = one(cards.filter(card => cardName(card) === args.name));
    const prefixMatches = args.prefix ? cards.map(cardName).filter(n => n.startsWith(args.prefix)) : [];
    const codeSeen = pairedCode(target);
    const observed = {shop: hubName, listedName: target ? cardName(target) : "",
      prefixMatches, codeSeen, cardCount: cards.length};
    if (!target || (args.identity === "unique_live_prefix" &&
        (prefixMatches.length !== 1 || prefixMatches[0] !== args.name))) {
      return reply("shop_card_mismatch", observed);
    }
    if (args.identity === "page_code" && !codeSeen && !profileCode()) {
      return reply("identity_unconfirmed", observed);
    }
    if (hubName === args.name) return {...close(), ...observed};
    const switchButton = one(find("button", "切换", target));
    return reply(click(switchButton) ? "switch_requested" : "no_shop_switch_button", observed);
  };

  const switchTitle = "Seller Central 当前已有登录中的店铺，确认切换吗";
  const switchPanel = modal && one(all('[class*="show-change-account_signModal__"]', modal));
  const hasSwitchPrompt = modal && (switchPanel || subtitle.includes(switchTitle));
  const confirmUsSwitch = () => {
    if (!switchPanel || path !== "/auth/authentication") return reply("us_switch_scope_unconfirmed");
    const exactTitle = one(find('[class*="show-change-account_title__"]', switchTitle, switchPanel));
    const sections = all('[class*="show-change-account_section__"]', switchPanel);
    const nameInSection = (type, label) => {
      const tag = '[class*="show-change-account_' + type + 'Tag__"]';
      const section = one(sections.filter(e => find(tag, label, e).length === 1));
      if (!section) return "";
      const row = one(all('[class*="show-change-account_sectionItem__"]', section).filter(e =>
        find('[class*="show-change-account_itemName__"]', "店铺名称", e).length === 1));
      return row ? text(one(all('[class*="show-change-account_itemValue__"]', row))) : "";
    };
    const from = nameInSection("login", "当前登录中");
    const to = nameInSection("change", "即将切换为");
    const confirms = find('button, [role="button"]', "确认切换", modal);
    const button = one(confirms);
    const footer = one(all('[class*="show-change-account_footer__"]', switchPanel));
    const evidence = {from, to, confirmButtons: confirms.length};
    const expected = switchTitle + " 当前登录中 店铺名称 " + from + " 即将切换为 店铺名称 " + to + " 确认切换 不切换";
    if (!exactTitle || sections.length !== 2 || placeholder(from) || placeholder(to) || from === to ||
        subtitle !== expected || !footer || button?.tagName !== "BUTTON" ||
        !footer.contains(button) || !enabled(button)) {
      return reply("us_switch_scope_unconfirmed", evidence);
    }
    if (to !== args.name) return reply("us_switch_target_mismatch", evidence);
    if (args.switchAllowed !== true) return reply("us_switch_waiting", evidence);
    return reply(click(button) ? "us_switch_clicked" : "us_switch_scope_unconfirmed", evidence);
  };

  const adsPermissionDenied = (route, label) => /(?:forbidden|permission-denied|access-denied)/i.test(route) ||
    /权限不足|没有权限|无访问权限|拒绝访问|禁止访问|访问被拒绝|access denied|forbidden|permission denied/i.test(label) ||
    all('h1, h2, [role="alert"]').some(e => /^(?:无权限|无访问权限|权限不足|禁止访问|拒绝访问|访问被拒绝|access denied|forbidden|permission denied)[。.!]?$/i.test(text(e)));
  const adsNeedsUnknownConfirmation = (dialog, label) => !!dialog && (
    /授权|共享|分享|确认切换|允许访问|权限/.test(label) ||
    all('button, [role="button"]', dialog).some(e => /^(?:确认|确定|同意|接受|允许|继续|授权|立即开通|启用)/.test(text(e)))
  );
  if (action === "regional_identity") {
    const readIdentity = () => {
      const currentPath = location.pathname;
      if (location.origin !== "https://" + US || !["/", "/auth/authentication"].includes(currentPath)) {
        return {state:"unexpected_us_page"};
      }
      const active = visibleModals();
      const label = text(one(active));
      const result = (state, extra = {}) => ({state, route: US + currentPath, ...extra});
      if (securityPrompt(currentPath, label)) return result("captcha_or_security");
      if (adsPermissionDenied(currentPath, label)) return result("us_permission_denied");
      if (active.length) return result("us_recovery_dialog_present");
      const actual = {shop: readUsName(), region: readUsRegion()};
      if (!placeholder(actual.region) && actual.region !== "美国") return result("us_region_mismatch", actual);
      if (!placeholder(actual.shop) && actual.shop !== args.name) return result("us_identity_mismatch", actual);
      if (placeholder(actual.shop) || placeholder(actual.region) || currentPath !== "/") {
        return result("regional_loading", actual);
      }
      const panels = all('[class*="account-info_accountInfo"]').filter(e => text(e).includes(actual.shop));
      return result("regional_ready", {...actual, codeSeen: panels.some(pairedCode)});
    };
    return (async () => {
      const deadline = performance.now() + 2800;
      let consecutive = 0;
      while (true) {
        const page = readIdentity();
        if (page.state === "regional_ready") {
          if (++consecutive === 2) return {...page, confirmedReads: consecutive};
        } else if (page.state === "regional_loading") {
          consecutive = 0;
        } else {
          return page;
        }
        if (performance.now() >= deadline) return {...page, state:"regional_loading"};
        await new Promise(resolve => setTimeout(resolve, 300));
      }
    })();
  }
  if (action === "ads_identity" || action === "report_route_guard") {
    const checkingReport = action === "report_route_guard";
    const readIdentity = () => {
      const route = location.pathname;
      const known = ["/", "/index.html", "/data-report.html"].includes(route);
      const result = (state, extra = {}) => ({
        state, route: ADS + (known ? route : "/(other)"), readyState: document.readyState, ...extra
      });
      if (location.origin !== "https://" + ADS) return {state:"unexpected_ads_page"};
      const active = visibleModals();
      const dialog = one(active);
      const label = dialog ? text(dialog) : "";
      if (securityPrompt(route, label)) return result("captcha_or_security");
      if (adsPermissionDenied(route, label)) return result("ads_permission_denied");
      if (active.length > 1) return result("multiple_modals");
      if (dialog && !pricePrompt(label) && adsNeedsUnknownConfirmation(dialog, label)) {
        return result("ads_unapproved_confirmation");
      }
      const currentShop = text(one(all("._3oSenH21")));
      const region = text(one(all("span._3mBHNcKV")));
      const actual = {shop: currentShop, region};
      if ((!placeholder(currentShop) && currentShop !== args.name) || (!placeholder(region) && region !== "美国")) {
        return result("ads_identity_or_region_mismatch", actual);
      }
      if (checkingReport && (dialog || all('input[type="password"], input[autocomplete="one-time-code"]').length)) {
        return result("report_route_blocked", actual);
      }
      if (checkingReport && !known) return result("report_route_scope_unconfirmed");
      if (dialog) return result("ads_dismissible_modal", actual);
      if (!known || placeholder(currentShop) || placeholder(region)) return result("ads_loading", actual);
      const panels = all('._3E9bOj4c').filter(e => text(e).includes(currentShop));
      return result("ads_ready", {...actual, codeSeen: panels.some(pairedCode)});
    };
    if (!args.waitForIdentity) return readIdentity();
    return (async () => {
      const deadline = performance.now() + 2800;
      let page = readIdentity();
      while (page.state === "ads_loading" && performance.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 250));
        page = readIdentity();
      }
      return page;
    })();
  }

  const loginControls = () => {
    const email = one(all('input[type="email"], input:not([type="password"])[placeholder*="邮箱"]'));
    const filledPass = one(all('input[type="password"]'));
    const filled = e => !!e && (e.matches(":-webkit-autofill") ||
      (!!e.getAttribute("placeholder") && !e.matches(":placeholder-shown")));
    return {ready: filled(email) && filled(filledPass), visible: !!email || !!filledPass, emailVisible: !!email,
      emailChoice: one(find("button, a, label, span, div, li, [role=tab]", "邮箱登录")
        .filter(e => !Array.from(e.children).some(c => text(c) === "邮箱登录")))};
  };
  const hubReadiness = () => {
    const switches = hubSwitches();
    const login = loginControls();
    const loginVisible = Boolean(login.visible || login.emailChoice);
    const switchReady = Boolean(enabled(one(switches)));
    const ready = hubNames.length === 1 && !placeholder(hubName) && switchReady && !loginVisible;
    const loading = hubNames.length <= 1 && hubName === "" && switches.length === 0 && !loginVisible;
    const hubState = ready ? "hub_ready" : loading ? "hub_loading" : "hub_controls_loading";
    return {hubState, shop: hubName, switchReady, loginVisible, readyState: document.readyState};
  };
  const legal = /账号使用须知|帐号使用须知/.test(subtitle) && /隐私政策/.test(subtitle);
  // The seller login prompt can be rendered without a dialog role. Never approve
  // a generic "agree" button or a prompt left open before this submission.
  const loginTerms = () => {
    const buttons = find("button", "同意并登录");
    if (!buttons.length && !modal) return null;
    const button = one(buttons);
    if (!button || (modal && !modal.contains(button))) return reply("login_terms_unconfirmed");
    const expected = "是否阅读并同意《账号使用须知》《隐私政策》同意并登录不同意";
    let scope = modal || button.parentElement;
    for (let depth = 0; scope && depth < 4; depth++, scope = scope.parentElement) {
      if (text(scope).replace(/\s/g, "") === expected)
        return reply(click(button) ? "legal_clicked" : "login_terms_unconfirmed");
      if (modal) break;
    }
    return reply("login_terms_unconfirmed");
  };
  const standard = /授权/.test(subtitle) && /店铺名称|店铺名/.test(subtitle) &&
    /(?:账[号户]|帐号)\s*ID/i.test(subtitle) && /卖家中心|Seller Central/i.test(subtitle) &&
    /共享|分享/.test(subtitle) && !/付款|支付|预算|银行卡|修改广告|促销|第三方/.test(subtitle);
  const ordinaryLogin = () => {
    if (modal) {
      if (legal && !price && !/授权|共享|付款|支付|预算|银行卡|第三方/.test(subtitle)) {
        return reply(click(one(find("button", "同意并登录", modal))) ? "legal_clicked" : "login_terms_unconfirmed");
      }
      return close();
    }
    const l = loginControls();
    if (args.loginAllowed !== true) return reply("login_already_attempted");
    if (l.emailChoice && !l.emailVisible) {
      if (args.emailRequested) return reply("login_not_ready");
      return reply(click(l.emailChoice) ? "email_requested" : "email_unavailable");
    }
    if (!l.ready) return reply(l.visible ? "prefill_missing" : "login_not_ready");
    return reply(click(one(find("button", "登录"))) ? "login_clicked" : "login_button_unconfirmed");
  };
  const useStandardAuthorization = () => {
    if (args.authorizationAllowed === false) return reply("authorization_waiting", {shop});
    if (!modal || !standard || price || shop !== args.name) return reply("authorization_unconfirmed", {shop});
    const buttonName = host === HUB ? "同意并授权进入" : "确认授权并前往";
    const button = one(find("button", buttonName, modal));
    const checks = Array.from(modal.querySelectorAll('input[type="checkbox"]'));
    const exactHubText = /您授权[“"]卖家中心[”"]与Seller Central共享您的账号\s*ID和店铺名称，并已阅读并同意隐私政策/.test(subtitle);
    if (!button) return reply("authorization_unconfirmed", {shop});
    if (checks.length === 0 && host === HUB && exactHubText) {
      return reply(click(button) ? "authorization_clicked" : "authorization_unconfirmed", {shop});
    }
    if (checks.length !== 1 || checks[0].disabled) return reply("authorization_unconfirmed", {shop});
    if (!checks[0].checked) {
      const checkbox = checks[0];
      const target = visible(checkbox) ? checkbox : checkbox.closest('label');
      return reply(visible(target) && click(target) ? "authorization_checked" : "authorization_unconfirmed", {shop});
    }
    return reply(click(button) ? "authorization_clicked" : "authorization_unconfirmed", {shop});
  };

  const adsRegion = text(one(all("span._3mBHNcKV")));
  const productTab = one(find('[data-testid="beast-core-tab-itemLabel"]', "商品数据报表"));
  const productActive = !!productTab?.closest('[data-testid="beast-core-tab-itemLabel-wrapper"]')
    ?.classList.contains("TAB_active_123");
  const regionMarkers = all("span").map(text).filter(s => /^区域\s*[:：]\s*[^:：]{1,30}$/.test(s));
  const renderRegion = new Set(regionMarkers.map(s => s.replace(/^区域\s*[:：]\s*/, "")));
  const reportRegion = renderRegion.size === 1 ? Array.from(renderRegion)[0] : "";
  const presets = all('label[data-testid="beast-core-radio"]');
  const activePreset = text(one(presets.filter(e => e.classList.contains("RD_active_123"))));
  const choosePreset = label => {
    const control = one(presets.filter(e => text(e) === label));
    return control && one(find("span", label, control).filter(e => !e.children.length));
  };
  const primaryDates = all('input[data-testid="beast-core-input-htmlInput"][type="text"][readonly]')
    .map(e => e.defaultValue.trim())
    .filter(s => /^(?:\d{1,2}\/\d{1,2}\/\d{4}|\d{4}-\d{2}-\d{2})\s+-\s+(?:\d{1,2}\/\d{1,2}\/\d{4}|\d{4}-\d{2}-\d{2})$/.test(s));
  const dateTokens = primaryDates.length === 1 ? primaryDates[0].split(/\s+-\s+/) : [];
  const isoDate = s => {
    let m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (m) return m.slice(1).join("-");
    m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(s);
    return m ? m[3] + "-" + m[1].padStart(2, "0") + "-" + m[2].padStart(2, "0") : "";
  };
  const dates = dateTokens.length === 2 ? dateTokens.map(isoDate) : [];
  const matchDates = dates.length === 2 && dates.every(d => d === args.date);
  const downloads = find('[role="button"], button', "下载");
  const tables = all("table").filter(e => all("thead", e).some(h => /推广/.test(text(h)) && /花费/.test(text(h))));
  const labelPattern = /^(?:共\s*[\d,]+\s*项|共有\s*[\d,]+\s*条)$/;
  const totalLabels = tables.flatMap(table => all("tbody td, tbody td div, tbody td span", table).map(text))
    .filter(s => labelPattern.test(s));
  const overall = all("div, span").filter(e => e.children.length === 0).map(text)
    .filter(s => labelPattern.test(s));
  const parseCount = s => Number(s.match(/[\d,]+/)[0].replace(/,/g, ""));
  const numbers = new Set([...totalLabels, ...overall].map(parseCount));
  const empty = tables.length === 1 &&
    !!tables[0].closest('[data-testid="beast-core-table"]')?.classList.contains("TB_empty_123") &&
    all("tbody tr", tables[0]).length === 0;
  const noDataMarker = find("div, span", "暂无数据").some(e =>
    !Array.from(e.children).some(child => text(child) === "暂无数据"));
  const implicitZero = numbers.size === 0 && empty && noDataMarker;
  const count = numbers.size === 1 ? Array.from(numbers)[0] : implicitZero ? 0 : null;
  const explicitZero = count === 0 && (implicitZero || numbers.has(0));
  const countLabel = implicitZero ? "暂无数据（商品表格 0 行）" :
    [...totalLabels, ...overall].find(s => parseCount(s) === count) || "";
  const loading = all('[aria-busy="true"], [data-testid="beast-core-spinner"], [data-testid="beast-core-loading"]').length > 0 ||
    all("span, div").some(e => !e.children.length && /^加载中[.…]*$/.test(text(e)));
  const report = {shop: adsName, headerRegion: adsRegion, region: reportRegion,
    reportType: productActive ? "商品数据报表" : "", dates, dateControls: dateTokens,
    datePreset: activePreset,
    dataUpdatedAt: all("span").map(text).find(s => /^数据更新时间\s*[:：]\s*\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}$/.test(s)) || "",
    itemCount: count, countLabel, explicitZero, matchDates, productActive,
    loading, hasTable: tables.length > 0, downloadReady: enabled(one(downloads))};
  const reportIdentity = adsName === args.name && adsRegion === "美国";
  const verified = reportIdentity && reportRegion === "美国" && productActive && matchDates &&
    !loading && (count > 0 && report.hasTable || explicitZero);

  if (checkingAnchor) {
    if (verification) return reply("captcha_or_security");
    if (adsPermissionDenied(path, subtitle)) return reply("seller_permission_denied");
    if (modals.length) return reply("seller_anchor_dialog_present");
    return reply("seller_anchor_ready", {readyState: document.readyState});
  }
  if (action === "seller_reentry_guard") {
    if (verification) return {state:"captcha_or_security"};
    if (adsPermissionDenied(path, subtitle)) return {state:"seller_permission_denied"};
    if (location.origin !== "https://" + HUB || !["/", "/settle/site-main", "/login"].includes(path) ||
        anchorPage !== args.anchorUrl) return {state:"seller_reentry_scope_mismatch"};
    if (modals.length) return reply("seller_reentry_modal_present");
    return reply("seller_reentry_ready", path === "/settle/site-main" ? hubReadiness() : {readyState: document.readyState});
  }
  if (verification) return reply("captcha_or_security");
  if (modals.length > 1) return reply("multiple_modals");
  if (["enter_report", "product_type", "yesterday", "regional_today", "report", "download"].includes(action)) {
    if (location.origin !== "https://" + ADS) return {state:"unexpected_ads_page"};
    if (adsPermissionDenied(path, subtitle)) return reply("ads_permission_denied");
    if (adsNeedsUnknownConfirmation(modal, subtitle) && !price) return reply("ads_unapproved_confirmation");
    if ((!placeholder(adsName) && adsName !== args.name) || (!placeholder(adsRegion) && adsRegion !== "美国")) {
      return reply("ads_identity_or_region_mismatch", {shop: adsName, region: adsRegion});
    }
    if (path === "/data-report.html" && reportRegion && reportRegion !== "美国") {
      return reply("report_region_mismatch", {region: reportRegion});
    }
  }
  if (price) return close();

  switch (action) {
    case "hub": {
      if (location.origin !== "https://" + HUB || !["/", "/settle/site-main", "/login"].includes(path))
        return {state:"unexpected_hub"};
      if (adsPermissionDenied(path, subtitle)) return reply("seller_permission_denied");
      if (loginRoute && !hubName) {
        if (args.loginSubmitted) {
          const terms = loginTerms();
          if (terms) return terms;
        } else if (modal || find("button", "同意并登录").length) {
          return reply(args.loginAllowed ? "authorization_unconfirmed" : "login_already_attempted");
        }
      }
      if (modal && !shopPicker && legal && !hubName && args.loginSubmitted) return ordinaryLogin();
      if (modal && !shopPicker && !hubName) return close();
      if (loginRoute && !hubName) {
        if (document.readyState !== "complete" || args.loginRefreshFrom === performance.timeOrigin)
          return reply("login_not_ready");
        const form = loginControls();
        if (args.loginAllowed && !args.emailRequested && args.loginRefreshFrom == null &&
            (form.emailChoice || form.emailVisible)) {
          // Refresh only the observed document, retaining Temu's own redirect parameters in the browser.
          const before = location.href;
          setTimeout(() => {
            if (location.href === before && !visibleModals().length && !securityPrompt(path, document.body.innerText))
              location.reload();
          }, 50);
          return reply("login_refresh_requested", {documentStart: performance.timeOrigin});
        }
      }
      if (!hubName && loginControls().visible && !args.loginAllowed) return reply("login_already_attempted");
      if (!hubName && (loginControls().visible || loginControls().emailChoice)) return ordinaryLogin();
      const readiness = hubReadiness();
      const inManagement = location.origin === "https://" + HUB && path === "/settle/site-main";
      return reply(inManagement ? readiness.hubState : "hub_controls_loading",
        {...readiness, picker: !!shopPicker, codeSeen: profileCode()});
    }
    case "shop":
      if (host !== HUB || !hubName) return reply("hub_not_ready");
      return switchTo();
    case "shop_result": {
      if (host !== HUB) return reply("unexpected_hub");
      if (modal && shop === args.name) return close();
      if (modal && !shopPicker) {
        const permitted = /切换店铺|切换至|切换到/.test(subtitle) && subtitle.includes(args.name) &&
          !/促销|价格|付款|授权|预算/.test(subtitle);
        if (!permitted) return close();
        const b = one([...find("button", "确认切换", modal), ...find("button", "确认", modal)]);
        return reply(click(b) ? "switch_confirmation_clicked" : "switch_confirmation_unconfirmed", {shop});
      }
      if (shop === args.name) return reply("shop_confirmed", {shop, codeSeen: profileCode()});
      return reply("switch_waiting", {shop});
    }
    case "enter_us": {
      if (host !== HUB || shop !== args.name) return reply("hub_identity_mismatch", {shop});
      if (modal && standard) return useStandardAuthorization();
      if (modal) return close();
      const tile = one(all('div[class*="site-main_us__"]').filter(e =>
        find('[class*="site-main_text__"]', "美国", e).length === 1));
      const entry = tile && one(find('[class*="site-main_enter__"]', "进入", tile));
      return reply(click(entry) ? "us_requested" : "us_entry_unconfirmed", {shop});
    }
    case "authorize":
      if (!modal) return reply("no_modal", {shop});
      if (standard) return useStandardAuthorization();
      if (/授权/.test(subtitle)) return reply("authorization_unconfirmed", {shop});
      return close();
    case "regional": {
      if (host !== US) return reply("unexpected_us_page");
      if (usRegion && usRegion !== "美国") return reply("us_region_mismatch", {shop, region: usRegion});
      if (hasSwitchPrompt) return confirmUsSwitch();
      if (modal && standard) return useStandardAuthorization();
      if (modal && /授权|隐私政策|共享|分享/.test(subtitle)) return reply("authorization_unconfirmed", {shop});
      if (modal) return close();
      if (!placeholder(shop) && shop !== args.name) return reply("us_identity_mismatch", {shop, region: usRegion});
      if (placeholder(shop) || !usRegion || path === "/auth/authentication") {
        return reply("regional_loading", {shop, region: usRegion});
      }
      return reply("regional_ready", {shop, region: usRegion, codeSeen: profileCode()});
    }
    case "enter_ads": {
      if (host !== US || shop !== args.name) return reply("us_identity_mismatch", {shop, region: usRegion});
      if (usRegion !== "美国") return reply("us_region_mismatch", {shop, region: usRegion});
      if (hasSwitchPrompt) return reply("us_switch_scope_unconfirmed");
      if (modal) return standard ? useStandardAuthorization() : close();
      const link = one(all('a[data-report-click-text="商品推广"][href]').filter(e => {
        const u = new URL(e.getAttribute("href"), location.origin);
        return u.protocol === "https:" && u.hostname === ADS && u.pathname === "/index.html";
      }));
      return reply(click(link) ? "ads_requested" : "ads_entry_unconfirmed", {shop});
    }
    case "ads":
      if (host !== ADS) return reply("unexpected_ads_page");
      if (adsPermissionDenied(path, subtitle)) return reply("ads_permission_denied");
      if (modal && args.loginSubmitted && legal && !adsName) return ordinaryLogin();
      if (adsNeedsUnknownConfirmation(modal, subtitle)) return reply("ads_unapproved_confirmation");
      if (modal) return close();
      if (!adsName && loginControls().visible && !args.loginAllowed) return reply("login_already_attempted");
      if (!adsName && (loginControls().visible || loginControls().emailChoice)) return ordinaryLogin();
      if (!adsName || !adsRegion) return reply("ads_loading");
      if (!reportIdentity) return reply("ads_identity_or_region_mismatch", {shop: adsName, region: adsRegion});
      return reply("ads_ready", {shop: adsName, region: adsRegion, codeSeen: profileCode()});
    case "enter_report": {
      if (!["/", "/index.html", "/data-report.html"].includes(path)) return reply("report_route_scope_unconfirmed");
      if (!reportIdentity) return reply("ads_loading");
      if (modal) return close();
      if (path === "/data-report.html") return reply("report_route");
      const nav = one(find("div, a", "数据报表").filter(e =>
        !Array.from(e.children).some(c => text(c) === "数据报表")));
      return reply(click(nav) ? "report_requested" : "report_entry_unconfirmed");
    }
    case "report": {
      if (host !== ADS || path !== "/data-report.html") return reply("wrong_report_route");
      if (modal) return close();
      if (!adsName || !adsRegion) return reply("ads_loading");
      if (!reportIdentity) return reply("ads_identity_or_region_mismatch", report);
      return reply(verified ? "report_verified" : "report_pending", report);
    }
    case "product_type":
      if (path !== "/data-report.html") return reply("wrong_report_route");
      if (!reportIdentity) return reply("ads_loading");
      if (modal) return close();
      return reply(productActive ? "type_already_active" : click(productTab) ? "type_clicked" : "type_unconfirmed");
    case "yesterday":
    case "regional_today": {
      if (host !== ADS || path !== "/data-report.html" || !reportIdentity || !productActive) return reply("date_scope_unconfirmed");
      if (modal) return close();
      if (matchDates) return reply("date_already_confirmed", report);
      const label = action === "yesterday" ? "昨日" : "今日";
      if (activePreset === label) return reply("preset_active", report);
      return reply(click(choosePreset(label)) ? "date_preset_clicked" : "date_control_unconfirmed", {preset: label});
    }
    case "download":
      if (host !== ADS || path !== "/data-report.html" || modal || !verified || count !== args.count || count <= 0) {
        return reply("export_precondition_changed", report);
      }
      return reply(click(one(downloads)) ? "download_clicked" : "export_button_unconfirmed", report);
    default:
      return reply("unknown_action");
  }
})
