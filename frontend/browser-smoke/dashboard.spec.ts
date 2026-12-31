import { expect, test, type Locator, type Page } from "@playwright/test";

import frontendPackage from "../package.json" with { type: "json" };
import { AuthSessionSchema } from "../src/features/auth/schemas";
import { RuntimeVersionSchema } from "../src/features/runtime/schemas";
import { DashboardProjectionsSchema } from "../src/features/dashboard/schemas";
import {
  createAccountSummary,
  createApiKey,
  createApiKeyTrends,
  createApiKeyUsage7Day,
  createDashboardAuthSession,
  createDashboardOverview,
  createDashboardProjections,
  createDashboardSettings,
  createModelSource,
  createRequestLogEntry,
  createRequestLogFilterOptions,
  createRequestLogsResponse,
  createTelemetryConsent,
} from "../src/test/mocks/factories";

const REQUIRED_API_PATHS = [
  "/api/dashboard-auth/session",
  "/api/dashboard/overview",
  "/api/dashboard/projections",
  "/api/request-logs/options",
  "/api/request-logs",
  "/api/settings/telemetry",
] as const;

async function installMobileContainmentFixtures(page: Page, accounts = [
    createAccountSummary({
      accountId: "acc_primary",
      email: "primary-operator@northstar",
      displayName: "primary-operator@northstar",
      usage: { primaryRemainingPercent: 82, secondaryRemainingPercent: 67 },
    }),
    createAccountSummary({
      accountId: "acc_secondary",
      email: "secondary-operator@northstar",
      displayName: "secondary-operator@northstar",
      usage: { primaryRemainingPercent: 45, secondaryRemainingPercent: 12 },
    }),
  ]): Promise<void> {
  const fixtures: Record<string, unknown> = {
    "/api/dashboard-auth/session": createDashboardAuthSession({ authenticated: true, passwordRequired: true }),
    "/api/dashboard/overview": createDashboardOverview({ accounts }),
    "/api/dashboard/projections": createDashboardProjections(),
    "/api/request-logs/options": createRequestLogFilterOptions({ accountIds: accounts.map((account) => account.accountId) }),
    "/api/request-logs": createRequestLogsResponse([createRequestLogEntry({ accountId: "acc_primary", requestId: "req_mobile_containment" })], 1, false),
    "/api/settings/telemetry": createTelemetryConsent({ state: "enabled", source: "persisted", active: true }),
    "/api/settings": createDashboardSettings(),
    "/api/accounts": { accounts },
    "/api/autologin": { accounts: [] },
    "/api/autologin/settings": {
      provider: "cdkfast",
      onlinesimKeySet: false,
      onlinesimCountry: "27",
      links: { free: 0, used: 0, in_use: 0 },
    },
  };

  await page.route("**/api/**", async (route) => {
    const payload = fixtures[new URL(route.request().url()).pathname];
    if (payload === undefined) {
      await route.fulfill({
        status: 404,
        contentType: "application/json",
        body: JSON.stringify({ error: { code: "not_found", message: "Not found" } }),
      });
      return;
    }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(payload) });
  });
}

async function acceptTelemetryConsent(page: Page, consentDialog: Locator): Promise<void> {
  const consentDecision = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/settings/telemetry" && response.request().method() === "PUT",
  );
  await consentDialog.getByRole("button", { name: "Enable telemetry" }).click();
  expect((await consentDecision).ok()).toBe(true);
  await expect(consentDialog).toBeHidden();
}

async function acceptTelemetryConsentIfShown(page: Page): Promise<void> {
  await page.waitForLoadState("networkidle");
  const consentDialog = page.getByRole("dialog", { name: "Anonymous telemetry" });
  if (await consentDialog.isVisible()) {
    await acceptTelemetryConsent(page, consentDialog);
  }
}

async function openLongSettingsPage(page: Page, scrollTop: number): Promise<void> {
  await page.goto("/settings", { waitUntil: "domcontentloaded" });
  await acceptTelemetryConsentIfShown(page);
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();

  const advancedTrigger = page.getByRole("button", { name: "Show advanced settings" });
  await advancedTrigger.click();
  await expect(page.getByRole("heading", { name: "Firewall", exact: true })).toBeVisible();

  await page.evaluate((top) => window.scrollTo({ top, behavior: "instant" }), scrollTop);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(scrollTop);
}

// `page.setViewportSize` resolves when the resize is dispatched, not when the
// browser has finished reflowing for it. Reading geometry immediately after
// has caught the 1440x900 case mid-reflow, reporting a 1488px document
// scrollWidth that settles back to 1440 a frame later. Hold until the document
// width stops moving, with a frame cap so a page that never settles fails on
// its assertion instead of hanging.
async function resizeViewportAndSettle(page: Page, size: { width: number; height: number }): Promise<void> {
  await page.setViewportSize(size);
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        let lastWidth = -1;
        let stableFrames = 0;
        let observedFrames = 0;
        const measure = () => {
          const width = document.documentElement.scrollWidth;
          stableFrames = width === lastWidth ? stableFrames + 1 : 0;
          lastWidth = width;
          observedFrames += 1;
          if (stableFrames >= 3 || observedFrames >= 120) {
            resolve();
            return;
          }
          requestAnimationFrame(measure);
        };
        requestAnimationFrame(measure);
      }),
  );
}

test("the built dashboard accepts real backend responses", async ({ page }) => {
  const apiFailures: string[] = [];
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  page.on("console", (message) => {
    if (message.type() === "error") {
      consoleErrors.push(message.text());
    }
  });
  page.on("pageerror", (error) => {
    pageErrors.push(error.message);
  });
  page.on("requestfailed", (request) => {
    const path = new URL(request.url()).pathname;
    if (path.startsWith("/api/")) {
      apiFailures.push(`${request.method()} ${path}: ${request.failure()?.errorText ?? "request failed"}`);
    }
  });
  page.on("response", (response) => {
    const path = new URL(response.url()).pathname;
    if (!path.startsWith("/api/")) {
      return;
    }
    if (!response.ok()) {
      apiFailures.push(`${response.request().method()} ${path}: HTTP ${response.status()}`);
    }
  });

  // Intentionally do not register page.route handlers: every response must
  // come from the uvicorn/FastAPI process started by the smoke harness.
  const requiredResponsesPromise = Promise.all(
    REQUIRED_API_PATHS.map((requiredPath) =>
      page.waitForResponse((response) => new URL(response.url()).pathname === requiredPath),
    ),
  );
  await page.goto("/dashboard", { waitUntil: "domcontentloaded" });
  const requiredResponses = await requiredResponsesPromise;

  for (const response of requiredResponses) {
    expect(response.ok(), `${response.request().method()} ${new URL(response.url()).pathname}`).toBe(true);
  }
  const sessionResponse = requiredResponses[0];
  AuthSessionSchema.parse(await sessionResponse.json());
  const projectionsResponse = requiredResponses.find(
    (response) => new URL(response.url()).pathname === "/api/dashboard/projections",
  );
  if (!projectionsResponse) {
    throw new Error("Dashboard projections response was not captured");
  }
  DashboardProjectionsSchema.parse(await projectionsResponse.json());

  // First run against an empty database resolves telemetry consent as
  // undecided/default, so the informed-consent dialog must appear before
  // anything else. Exercise it as a first-class scenario: verify the exact
  // transmitted envelope is rendered, then keep telemetry enabled to unblock
  // the dashboard underneath.
  const consentDialog = page.getByRole("dialog", { name: "Anonymous telemetry" });
  await expect(consentDialog).toBeVisible();
  await consentDialog.getByRole("button", { name: "View what is sent" }).click();
  await expect(consentDialog.getByText('"instance_id"').first()).toBeVisible();
  await acceptTelemetryConsent(page, consentDialog);

  await expect(page.getByRole("heading", { name: "Dashboard", exact: true })).toBeVisible();
  await expect(page.getByText("No accounts connected yet", { exact: true })).toBeVisible();
  await expect(page.getByText("No requests yet", { exact: true })).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);

  await page.waitForLoadState("networkidle");
  expect(apiFailures).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});

test("Russian footer shows the gateway version and falls back to the build on runtime failure", async ({ page, context }) => {
  const releaseUrl = "https://github.com/itkadr-git/metis/releases/latest";
  const dashboardUrl = "/dashboard?lang=ru-RU";
  const waitForGet = (target: Page, path: string) => target.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.hostname === "127.0.0.1" && url.pathname === path && response.request().method() === "GET";
  });
  const checkFooter = async (target: Page, latestVersion?: string) => {
    const footer = target.locator("footer");
    const version = footer.getByText(`Версия: ${frontendPackage.version}`, { exact: true });
    const update = footer.getByRole("link", { name: /Доступна новая версия/ });
    for (const width of [1440, 320]) {
      await resizeViewportAndSettle(target, { width, height: 800 });
      await expect(version).toBeVisible();
      await expect(version).toBeInViewport({ ratio: 1 });
      await expect(footer.getByRole("link", { name: "Открыть официальный репозиторий GitHub" }))
        .toHaveAttribute("href", "https://github.com/itkadr-git/metis");
      if (latestVersion) {
        await expect(update).toHaveAccessibleName(`Доступна новая версия: ${latestVersion}. Открыть примечания к выпуску.`);
        await expect(update).toHaveAttribute("href", releaseUrl);
        await expect(update).toBeInViewport({ ratio: 1 });
      } else {
        await expect(update).toHaveCount(0);
      }
    }
  };

  const [readyResponse, runtimeResponse] = await Promise.all([
    waitForGet(page, "/health/ready"),
    waitForGet(page, "/api/runtime/version"),
    page.goto(dashboardUrl, { waitUntil: "networkidle" }),
  ]);
  for (const response of [readyResponse, runtimeResponse]) {
    expect(response.ok()).toBe(true);
    expect(await response.headerValue("X-App-Version")).toBe(frontendPackage.version);
  }
  const status = RuntimeVersionSchema.parse(await runtimeResponse.json());
  expect(status.currentVersion).toBe(frontendPackage.version);
  expect(status.releaseUrl).toBe(releaseUrl);
  if (status.updateAvailable) {
    expect(status.latestVersion).toMatch(/^\d+\.\d+\.\d+$/);
  }
  await checkFooter(page, status.updateAvailable ? status.latestVersion ?? undefined : undefined);

  const fallback = await context.newPage();
  await fallback.route("**/api/runtime/version", (route) => route.fulfill({ status: 503 }));
  const failed = waitForGet(fallback, "/api/runtime/version");
  await fallback.goto(dashboardUrl, { waitUntil: "networkidle" });
  expect((await failed).status()).toBe(503);
  await checkFooter(fallback);
});

test("dashboard usage donuts stay within supported viewports", async ({ page }) => {
  const viewportCases = [
    { size: { width: 320, height: 568 }, donutColumns: 1 },
    { size: { width: 390, height: 844 }, donutColumns: 1 },
    { size: { width: 1440, height: 900 }, donutColumns: 2 },
  ] as const;

  await installMobileContainmentFixtures(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize(viewportCases[0].size);
  await page.goto("/dashboard", { waitUntil: "networkidle" });

  // Match only the two usage donut headings ("5-Hour Credits" / "Weekly
  // Credits"); the weekly runway card also carries a "Weekly credits pace"
  // h3 now that a null backend pace falls back to the local projection.
  const usageHeadings = page.getByRole("heading", { level: 3 }).filter({ hasText: /Credits$/ });
  await expect(usageHeadings).toHaveCount(2);
  const requestTable = page.getByRole("table").first();
  await expect(requestTable).toBeVisible();

  for (const viewportCase of viewportCases) {
    await resizeViewportAndSettle(page, viewportCase.size);

    const usageMetrics = await usageHeadings.evaluateAll((headings) =>
      headings.map((heading) => {
        const card = heading.parentElement?.parentElement;
        const row = heading.parentElement?.nextElementSibling;
        const chart = row?.querySelector("svg")?.parentElement;
        const legend = row?.querySelector('[data-testid="donut-legend-list"]');
        if (!card || !row || !chart || !legend) {
          throw new Error("Expected the rendered donut card structure");
        }
        const bounds = (element: Element) => {
          const box = element.getBoundingClientRect();
          return { left: box.left, right: box.right, width: box.width };
        };
        return {
          card: bounds(card),
          row: bounds(row),
          chart: bounds(chart),
          legend: bounds(legend),
          gridColumns: getComputedStyle(card.parentElement!).gridTemplateColumns.split(" ").filter(Boolean).length,
        };
      }),
    );
    const documentMetrics = await page.evaluate(() => ({
      clientWidth: document.documentElement.clientWidth,
      scrollWidth: document.documentElement.scrollWidth,
    }));
    const summaryRight = await page
      .getByTestId("dashboard-account-summary-line")
      .evaluate((element) => element.getBoundingClientRect().right);
    const tableMetrics = await requestTable.evaluate((table) => {
      const scroller = table.closest('[data-slot="table-container"]');
      if (!scroller) {
        throw new Error("Expected the request table's local scroller");
      }
      const box = scroller.getBoundingClientRect();
      return {
        tableScrollWidth: table.scrollWidth,
        scrollerClientWidth: scroller.clientWidth,
        scrollerLeft: box.left,
        scrollerRight: box.right,
        overflowX: getComputedStyle(scroller).overflowX,
      };
    });

    expect(documentMetrics.scrollWidth).toBeLessThanOrEqual(documentMetrics.clientWidth);
    expect(summaryRight).toBeLessThanOrEqual(documentMetrics.clientWidth);
    for (const metrics of usageMetrics) {
      expect(metrics.gridColumns).toBe(viewportCase.donutColumns);
      for (const bounds of [metrics.card, metrics.row, metrics.chart, metrics.legend]) {
        expect(bounds.left).toBeGreaterThanOrEqual(0);
        expect(bounds.right).toBeLessThanOrEqual(documentMetrics.clientWidth);
      }
    }
    expect(tableMetrics.overflowX).toBe("auto");
    expect(tableMetrics.tableScrollWidth).toBeGreaterThan(tableMetrics.scrollerClientWidth);
    expect(tableMetrics.scrollerLeft).toBeGreaterThanOrEqual(0);
    expect(tableMetrics.scrollerRight).toBeLessThanOrEqual(documentMetrics.clientWidth);
  }
});

test("storage denial still lets an operator open and resize the workspace", async ({ page }) => {
  await installMobileContainmentFixtures(page);
  await page.addInitScript(() => {
    Object.defineProperty(window, "localStorage", {
      get() { throw new DOMException("Access denied", "SecurityError"); },
    });
  });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/dashboard", { waitUntil: "networkidle" });
  expect(errors).toEqual([]);
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect(page.getByRole("complementary")).toHaveAttribute("data-navigation", "rail");
  await page.getByRole("link", { name: "Accounts", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Accounts", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Add account", exact: true }).click();
  await page.getByRole("dialog", { name: "Add account" }).getByRole("button", { name: /Automatic sign-in/ }).click();
  await expect(page.getByRole("textbox", { name: "Account batch" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("Russian request log warns before retrying an unconfirmed image", async ({ page }) => {
  await installMobileContainmentFixtures(page);
  const request = createRequestLogEntry({
    requestId: "req_image_unconfirmed",
    model: "gpt-image-2",
    status: "cancelled",
    errorCode: "client_disconnected",
    errorMessage: "Downstream client disconnected before response.completed",
    failureDetail: "client_disconnected_before_terminal_event",
    imageOutcomeUnknown: true,
  });
  await page.route(/\/api\/request-logs(?:\?.*)?$/, (route) => route.fulfill({
    json: createRequestLogsResponse([request], 1, false),
  }));
  await page.goto("/dashboard?lang=ru-RU", { waitUntil: "networkidle" });
  const row = page.getByRole("row").filter({ hasText: "gpt-image-2" });
  const hint = "Результат неизвестен. Перед повтором проверьте изображение и расход.";
  for (const width of [1440, 390, 320]) {
    await resizeViewportAndSettle(page, { width, height: 800 });
    await expect(row.getByText("Отменено")).toBeVisible();
    await expect(row.getByText(hint)).toBeVisible();
    await row.getByRole("button", { name: "Подробности" }).click();
    const dialog = page.getByRole("dialog", { name: "Подробности запроса" });
    await expect(dialog.getByText(hint)).toBeVisible();
    await expect(dialog.getByText("client_disconnected", { exact: true })).toBeVisible();
    await expect(dialog.getByText("req_image_unconfirmed", { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
});

test("Russian request log distinguishes unknown, zero and tiny Cursor costs", async ({ page, baseURL }) => {
  const dashboardUrl = new URL("/dashboard?lang=ru-RU", baseURL);
  const cases = [
    { suffix: "unknown", costUsd: null, usageOrigin: "provider", amount: "—" },
    { suffix: "legacy", costUsd: 0, usageOrigin: undefined, amount: "—" },
    { suffix: "zero", costUsd: 0, usageOrigin: "provider", amount: "$0.00" },
    { suffix: "tiny", costUsd: 0.0000009, usageOrigin: "provider", amount: "<$0.000001" },
  ] as const;
  const requests = cases.map(({ suffix, costUsd, usageOrigin }) => createRequestLogEntry({
    requestId: `req_cursor_cost_smoke_${suffix}`,
    accountId: null,
    model: `cursor/smoke-cost-${suffix}`,
    modelSourceKind: "cursor_subscription",
    usageOrigin,
    costUsd,
    costBreakdown: { inputUsd: null, cachedInputUsd: null, outputUsd: null, totalUsd: costUsd },
  }));

  await installMobileContainmentFixtures(page);
  await page.route(/\/api\/request-logs(?:\?.*)?$/, (route) => route.fulfill({
    json: createRequestLogsResponse(requests, requests.length, false),
  }));
  await page.route("**/api/settings/telemetry", (route) => route.fulfill({
    json: createTelemetryConsent({ state: "disabled", source: "persisted", active: false }),
  }));
  await page.route("**/*", (route) => new URL(route.request().url()).origin === dashboardUrl.origin
    ? route.fallback()
    : route.abort());

  await page.goto(dashboardUrl.href, { waitUntil: "domcontentloaded" });
  for (const { suffix, amount } of cases) {
    const width = suffix === "tiny" || suffix === "legacy" ? 320 : 1440;
    await resizeViewportAndSettle(page, { width, height: 800 });
    const row = page.getByRole("row").filter({
      has: page.getByText(`cursor/smoke-cost-${suffix}`, { exact: true }),
    });
    const cost = row.getByTestId("request-cursor-cost");
    await expect(cost).toBeVisible();
    await expect(cost).toHaveText(amount);
    expect(await cost.evaluate((cell) => cell.scrollWidth - cell.clientWidth)).toBeLessThanOrEqual(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await row.getByRole("button", { name: "Подробности" }).click();
    const dialog = page.getByRole("dialog", { name: "Подробности запроса" });
    const pricing = dialog.getByRole("heading", { name: "Расчётная стоимость по тарифу источника" }).locator("..");
    await expect(pricing.getByText(amount, { exact: true })).toBeVisible();
    await expect(pricing.getByText(amount === "—"
      ? "Недостаточно данных о тарифе или токенах"
      : "Сумма не подтверждает списание.", { exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
});

test("Russian workspace keeps filters, access indicators and content inside the viewport", async ({ page }) => {
  await installMobileContainmentFixtures(page);
  await page.route("**/api/dashboard-auth/session", (route) => route.fulfill({
    json: createDashboardAuthSession({ breakGlassSession: true }),
  }));
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/dashboard?lang=ru-RU&overviewTimeframe=30d", { waitUntil: "networkidle" });
  const layout = page.getByRole("complementary", { name: "Навигация" });
  const sidebar = page.locator("aside[data-navigation]");
  const period = page.getByRole("combobox", { name: "Период обзора" });
  await expect(layout).toHaveAttribute("data-navigation", "sidebar");
  await expect(period).toHaveText("30 дн.");
  await expect(page.getByTestId("emergency-session-pill")).toBeVisible();
  const original = page.url();
  const mainWidth = () => page.getByRole("main").evaluate((el) => el.clientWidth);
  const initialWidth = await mainWidth();
  await page.getByRole("button", { name: "Свернуть боковую панель" }).press("Enter");
  await expect(layout).toHaveAttribute("data-navigation", "rail");
  await expect.poll(mainWidth).toBeGreaterThan(initialWidth);
  await expect(layout.getByRole("link", { name: "Обзор" })).toHaveAttribute("aria-current", "page");
  await page.reload();
  await expect(layout).toHaveAttribute("data-navigation", "rail");
  await page.getByRole("button", { name: "Развернуть боковую панель" }).click();
  await expect(page.getByTestId("donut-legend-list").first()).toBeVisible();
  for (const width of [1440, 1280, 1024, 960, 720, 390, 320]) {
    await resizeViewportAndSettle(page, { width, height: width === 320 ? 568 : 844 });
    const measurements = await page.evaluate(() => ({
      contentWidth: document.documentElement.scrollWidth,
      footer: document.querySelector("footer")!.offsetHeight,
      legends: Array.from(document.querySelectorAll('[data-testid="donut-legend-list"]'), (el) => el.clientWidth),
    }));
    expect(measurements.contentWidth, `document at ${width}px`).toBeLessThanOrEqual(width);
    expect(measurements.footer).toBeLessThanOrEqual(80);
    for (const legendWidth of measurements.legends) expect(legendWidth).toBeGreaterThanOrEqual(120);
    const cards = page.getByTestId("dashboard-account-cards");
    await expect.poll(() => cards.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  }
  const status = page.getByRole("contentinfo");
  const details = status.getByRole("button", { name: "Подробности" });
  await expect(status.getByText("Маршрутизация:")).toBeHidden();
  await details.click();
  await expect(status.getByText("Маршрутизация:")).toBeVisible();
  await details.click();
  await page.getByRole("button", { name: "Открыть меню" }).click();
  await expect(page.getByTestId("emergency-session-pill-mobile")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toBeHidden();
  await resizeViewportAndSettle(page, { width: 1024, height: 768 });
  await page.getByRole("button", { name: "Перенести меню наверх" }).click();
  await expect(sidebar).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Обзор", exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(1024);
  await page.getByRole("button", { name: "Перенести меню вбок" }).click();
  await expect(layout).toHaveAttribute("data-navigation", "sidebar");
  await expect(page).toHaveURL(original);
  await expect(period).toHaveText("30 дн.");
  await page.getByRole("button", { name: "Язык", exact: true }).click();
  await page.getByRole("menuitem", { name: "English" }).click();
  await expect(page.getByRole("combobox", { name: "Overview timeframe" })).toHaveText("30d");
  await expect(page.getByTestId("emergency-session-pill")).toHaveText("Emergency session");
});

test("Russian navigation reaches every section on the running gateway", async ({ page }) => {
  test.setTimeout(60_000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/dashboard", { waitUntil: "domcontentloaded" });
  await acceptTelemetryConsentIfShown(page);
  await page.getByRole("button", { name: "Language", exact: true }).click();
  await page.getByRole("menuitem", { name: "Русский" }).click();
  const menu = page.getByRole("complementary", { name: "Навигация" });
  const pages = [
    ["Учётные записи", "accounts", "Учётные записи"],
    ["API", "apis", "API"],
    ["Отчёты", "reports", "Отчёт о расходах"],
    ["Настройки", "settings", "Настройки"],
    ["Автоматизации", "automations", "Автоматизации"],
    ["Обзор", "dashboard", "Обзор"],
  ] as const;
  for (const [label, route, title] of pages) {
    if (route === "automations") {
      await menu.getByRole("button", { name: "Дополнительно" }).click();
      await page.getByRole("menuitem", { name: label }).click();
    } else {
      await menu.getByRole("link", { name: label, exact: true }).click();
    }
    await expect(page.getByRole("heading", { level: 1, name: title, exact: true })).toBeVisible();
    expect(new URL(page.url()).pathname).toBe(`/${route}`);
    await page.waitForLoadState("networkidle");
    await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0);
    for (const width of [1440, 1024, 720, 390, 320]) {
      await resizeViewportAndSettle(page, { width, height: 844 });
      const contentWidth = await page.evaluate(() => document.documentElement.scrollWidth);
      expect.soft(contentWidth, `${route} at ${width}px`).toBeLessThanOrEqual(width);
      if (route === "accounts") {
        const signIn = page.getByTestId("provider-accounts-grok-device");
        await expect(signIn).toHaveText("Войти в Grok");
        const right = await signIn.evaluate((button) => button.getBoundingClientRect().right);
        expect.soft(right, `Grok button at ${width}px`).toBeLessThanOrEqual(width);
      }
    }
    if (route === "accounts") {
      await page.getByTestId("provider-accounts-grok-device").click();
      await expect(page.getByRole("dialog", { name: "Вход в Grok по коду устройства" })).toBeVisible();
      await expect(page.getByTestId("grok-device-start")).toBeEnabled();
      await page.keyboard.press("Escape");
    }
    await resizeViewportAndSettle(page, { width: 1440, height: 900 });
  }
  expect(errors).toEqual([]);
});

test("Russian Cursor connection is reachable from both accounts and automatic sign-in", async ({ page }) => {
  await installMobileContainmentFixtures(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  const posts: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST") posts.push(new URL(request.url()).pathname);
  });
  await page.route("**/api/provider-accounts", (route) => route.fulfill({ json: { accounts: [] } }));
  const cursorPath = "/api/provider-accounts/cursor/onboard";
  const authPath = "/api/provider-accounts/cursor/auth";
  const flowId = "a".repeat(43);
  const verificationUrl = `https://cursor.com/loginDeepControl?challenge=${"B".repeat(43)}&uuid=80000000-0000-4000-8000-000000000001&mode=login&redirectTarget=sdk`;
  await page.route(`**${authPath}/start`, async (route) => {
    expect(route.request().postDataJSON()).toEqual({});
    await route.fulfill({ json: { flowId, verificationUrl, intervalSeconds: 2, expiresInSeconds: 180 } });
  });
  await page.route(`**${authPath}/poll`, async (route) => {
    expect(route.request().postDataJSON()).toEqual({ flowId });
    await route.fulfill({ json: { status: "pending" } });
  });
  await page.route(`**${authPath}/cancel`, async (route) => {
    expect(route.request().postDataJSON()).toEqual({ flowId });
    await route.fulfill({ json: { status: "cancelled" } });
  });
  await page.route(`**${cursorPath}`, async (route) => {
    expect(route.request().postDataJSON()).toEqual({ apiKey: "synthetic-key" });
    await route.fulfill({
      status: 409,
      json: { error: { code: "cursor_identity_conflict", message: "untrusted provider response" } },
    });
  });
  for (const width of [390, 1440]) {
    await resizeViewportAndSettle(page, { width, height: 844 });
    for (const consoleMode of [true, false]) {
      await page.goto("/accounts?lang=ru", { waitUntil: "domcontentloaded" });
      if (consoleMode) {
        await page.getByRole("button", { name: "Добавить учётную запись", exact: true }).click();
        await page.getByRole("button", { name: /Автоматический вход.*Cursor/ }).click();
      } else {
        await page.getByRole("button", { name: "Добавить аккаунт провайдера" }).click();
      }
      const dialog = page.getByRole("dialog");
      await dialog.getByRole("combobox", { name: consoleMode ? "Сервис для входа" : "Провайдер", exact: true }).click();
      await page.getByRole("option", { name: "Cursor", exact: true }).click();
      const input = dialog.getByLabel("Личный API-ключ Cursor");
      await expect(input).toHaveCount(0);
      await expect(dialog.getByText(/При подтверждении Cursor создаст личный API-ключ/)).toBeVisible();
      await dialog.getByRole("button", { name: "Войти в Cursor" }).click();
      const link = dialog.getByRole("link", { name: "Открыть Cursor" });
      await expect(link).toHaveAttribute("href", verificationUrl);
      await expect(link).toHaveAttribute("rel", "noopener noreferrer");
      await expect(link).toHaveAttribute("referrerpolicy", "no-referrer");
      await expect(link).toHaveAttribute("target", "_blank");
      await expect(dialog).not.toContainText(flowId);
      const cancelled = page.waitForResponse((response) => new URL(response.url()).pathname === `${authPath}/cancel`);
      await dialog.getByRole("button", { name: "Отменить вход" }).click();
      expect((await cancelled).ok()).toBe(true);
      await expect(link).toHaveCount(0);
      await dialog.getByRole("button", { name: "По личному ключу" }).click();
      await expect(input).toHaveAttribute("type", "password");
      await expect(input).toHaveValue("");
      await expect(dialog.getByLabel("Ключ аккаунта")).toHaveCount(0);
      await expect(dialog.getByLabel("Партия учёток")).toHaveCount(0);
      await expect(dialog.getByText("Провайдер SMS")).toHaveCount(0);
      await expect(dialog.getByText(/Окно браузера неактивно/)).toHaveCount(0);
      await expect(dialog.locator('input[type="password"]')).toHaveCount(1);
      await input.fill("synthetic-key");
      await dialog.getByRole("button", { name: "Добавить аккаунт", exact: true }).click();
      await expect(dialog.getByRole("alert")).toContainText("конфликтующая запись Cursor");
      await expect(dialog).not.toContainText("untrusted provider response");
      await expect(dialog).not.toContainText("synthetic-key");
      const scroller = consoleMode ? dialog.getByTestId("autologin-dialog-scroll") : dialog;
      expect(await scroller.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
    }
  }
  const mutations = posts.filter((path) => path.includes("/provider-accounts/") || path.startsWith("/api/autologin/"));
  expect(mutations.filter((path) => path !== `${authPath}/poll`))
    .toEqual(Array.from({ length: 4 }, () => [`${authPath}/start`, `${authPath}/cancel`, cursorPath]).flat());
});

test("Russian Cursor approval shows confirmed models and refreshes the account row", async ({ page }) => {
  await installMobileContainmentFixtures(page);
  await resizeViewportAndSettle(page, { width: 390, height: 844 });
  const base = "/api/provider-accounts";
  const flowId = "a".repeat(43);
  const verificationUrl = `https://cursor.com/loginDeepControl?challenge=${"B".repeat(43)}&uuid=80000000-0000-4000-8000-000000000001&mode=login&redirectTarget=sdk`;
  const account = {
    provider: "cursor", accountKey: "cursor-smoke", displayName: "Cursor smoke", state: "active",
    sourceSetup: {
      status: "configured", sourceId: "src_cursor_subscription", models: ["cursor/smoke-model", "cursor/smoke-fast"],
      lastSuccessAt: "2026-01-01T00:00:00Z",
    },
  };
  let approved = false;
  await page.route(`**${base}`, (route) => route.fulfill({ json: { accounts: approved ? [account] : [] } }));
  await page.route(`**${base}/cursor/auth/start`, (route) => route.fulfill({
    json: { flowId, verificationUrl, intervalSeconds: 2, expiresInSeconds: 180 },
  }));
  await page.route(`**${base}/cursor/auth/poll`, async (route) => {
    expect(route.request().postDataJSON()).toEqual({ flowId });
    approved = true;
    await route.fulfill({ json: { status: "success", result: {
      account, created: true,
      usage: {
        billingCycleStartMs: null, billingCycleEndMs: null, enabled: true, spendLimitUsage: null,
        planUsage: { totalSpend: null, includedSpend: null, bonusSpend: null, remaining: null, limit: null,
          remainingBonus: null, autoPercentUsed: null, apiPercentUsed: null, totalPercentUsed: null },
      },
    } } });
  });
  await page.goto("/accounts?lang=ru", { waitUntil: "domcontentloaded" });
  const rows = page.getByTestId("provider-account-row");
  await expect(page.getByText("Аккаунтов провайдеров пока нет", { exact: true })).toBeVisible();
  await expect(rows).toHaveCount(0);
  await page.getByTestId("provider-accounts-add").click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("combobox", { name: "Провайдер", exact: true }).click();
  await page.getByRole("option", { name: "Cursor", exact: true }).click();
  await dialog.getByRole("button", { name: "Войти в Cursor" }).click();
  await expect(dialog.getByRole("link", { name: "Открыть Cursor" })).toHaveAttribute("href", verificationUrl);
  await expect(dialog.getByText("Подтверждённые в каталоге модели:", { exact: true })).toBeVisible();
  await expect(dialog).toContainText("cursor/smoke-model, cursor/smoke-fast");
  await expect(dialog.getByText(/Назначенные источники моделей/)).toContainText("src_cursor_subscription");
  await expect(dialog.getByText(/не подтверждает успешный запрос/)).toBeVisible();
  expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  await dialog.getByRole("button", { name: "Готово", exact: true }).click();
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("cursor/smoke-model, cursor/smoke-fast");
});

test("Russian email recovery separates prior alerts and requires an explicit owner decision", async ({ page }) => {
  const accounts = [
    createAccountSummary({ accountId: "working", email: "working@example.org", status: "active" }),
    createAccountSummary({ accountId: "target", email: "owner@example.org", status: "reauth_required" }),
  ];
  await installMobileContainmentFixtures(page, accounts);
  await page.emulateMedia({ reducedMotion: "reduce" });
  const overview = createDashboardOverview({ accounts });
  overview.summary.pool = {
    totalAccounts: 224, activeAccounts: 184, routableAccounts: 195, rateLimitedAccounts: 26,
    reauthRequiredAccounts: 14, reauthRoutableAccounts: 11, autologinReadyAccounts: 0,
    autologinPendingAccounts: 1, autologinRunningAccounts: 0, autologinQueuedAccounts: 0,
    autologinCooldownAccounts: 1, autologinStoppedAccounts: 11, missingSigninCredentialsAccounts: 2,
    autologinStoppedReasons: { email_code: 1, account_blocked: 1, no_reason: 9 },
    autologinEmailCodeAccounts: 1, autologinBlockedAccounts: 1, autologinAttentionAccounts: 67,
    autologinNeedsActionAccounts: 52, autologinErrorAccounts: 15, autologinAttentionActiveRecords: 44,
    autologinAttentionLimitedRecords: 7, autologinAttentionReauthRecords: 12, grokReauthRequiredAccounts: 0,
    expiredSubscriptionAccounts: 0, capacityCreditsPrimary: 900, capacityCreditsSecondary: 3000, capacityCreditsMonthly: 0,
  };
  await page.route(/\/api\/dashboard\/overview(?:\?.*)?$/, (route) => route.fulfill({ json: overview }));
  await page.route("**/api/autologin", (route) => route.fulfill({ json: {
    poolReauthCount: 14,
    accounts: accounts.map((account, i) => ({
      n: i + 1, email: account.email, state: "active", auto: { state: "parked", step: "email_code", halt: true },
      poolStatus: account.status, stopReason: "email_code", emailRecoveryAccountId: i === 1 ? "target" : null,
    })),
  } }));
  const writes: string[] = [];
  const creditReads: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (request.method() !== "GET" && /^\/api\/(accounts|autologin|oauth)\b/.test(path)) writes.push(path);
    if (path.endsWith("/usage-reset-credits")) creditReads.push(path);
  });
  await page.route("**/api/oauth/start", async (route) => {
    expect(route.request().postDataJSON()).toEqual({ forceMethod: "browser", accountId: "target" });
    await route.fulfill({ json: {
      method: "browser", authorizationUrl: "https://auth.openai.com/authorize?fixture=1", callbackUrl: null,
      verificationUrl: null, userCode: null, deviceAuthId: null, intervalSeconds: null, expiresInSeconds: 300,
    } });
  });
  for (const width of [320, 1440]) {
    await resizeViewportAndSettle(page, { width, height: 900 });
    await page.goto("/dashboard?lang=ru", { waitUntil: "domcontentloaded" });
    const pool = page.getByRole("region", { name: "Состояние пула" });
    await expect(pool.getByText("Недоступны до входа").locator("..")).toContainText("3");
    await expect(pool.getByText("Причина не сохранена").locator("..")).toContainText("9");
    await pool.getByRole("button", { name: "Записи автовхода" }).click();
    await expect(pool.getByText("У активных учёток").locator("..")).toContainText("44");
    expect(await pool.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await pool.getByRole("link", { name: "Нужен код из письма" }).click();
    const group = page.getByRole("region", { name: "Код из письма" });
    await expect(group.getByText("owner@example.org")).toBeVisible();
    await expect(group.getByText("working@example.org")).toHaveCount(0);
    expect(await group.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await group.getByRole("button", { name: "Убрать из пула" }).click();
    const confirm = page.getByRole("alertdialog");
    await expect(confirm.getByText("owner@example.org")).toBeVisible();
    await confirm.getByRole("button", { name: "Отмена" }).click();
    await group.getByRole("button", { name: "К очереди автовхода" }).click();
    const queue = page.getByTestId("autologin-dialog-scroll");
    await expect(queue.getByRole("button", { name: "Сохранить настройки провайдера" })).toBeVisible();
    await expect(queue.getByRole("button", { name: /^acc1 / })).toContainText("Учётка активна. Прошлая попытка");
    await queue.getByRole("button", { name: "Остановлены при повторном входе · 1" }).click();
    await expect(queue.getByRole("button", { name: /^acc1 / })).toHaveCount(0);
    await expect(queue.getByRole("button", { name: /^acc2 / })).toContainText("Провайдер запросил код из письма");
    expect(await queue.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await queue.getByRole("button", { name: "Код из письма · 1" }).click();
    await group.getByRole("button", { name: "Подтвердить в OpenAI" }).click();
    const dialog = page.getByRole("dialog", { name: "Подтвердить в OpenAI" });
    await expect(dialog.getByText("owner@example.org")).toBeVisible();
    expect(writes).toEqual([]);
    await dialog.getByRole("button", { name: "Начать вход" }).click();
    await expect(dialog.getByRole("link", { name: "Открыть страницу входа" })).toHaveAttribute("href", "https://auth.openai.com/authorize?fixture=1");
    expect(writes.splice(0)).toEqual(["/api/oauth/start"]);
    expect(creditReads).toEqual([]);
  }
});

test("Russian pool removal reviews only selected accounts and rechecks email waits", async ({ page }) => {
  const accounts = Array.from({ length: 24 }, (_, i) => createAccountSummary({
    accountId: `pool-${i}`, displayName: `Профиль ${i}`, email: `${"long-name-".repeat(5)}${i}@example.org`,
    status: i ? "reauth_required" : "active",
  }));
  await installMobileContainmentFixtures(page, accounts);
  await page.emulateMedia({ reducedMotion: "reduce" });
  const writes: string[] = [];
  let nowRunning = false;
  await page.route("**/api/autologin", (route) => route.fulfill({ json: {
    poolReauthCount: 23,
    accounts: accounts.slice(0, 4).map((a, n) => ({
      n: n + 1, email: a.email, state: "active", poolStatus: a.status,
      emailRecoveryAccountId: n ? a.accountId : null,
      auto: { state: "parked", step: "email_code", halt: true, attemptActive: n === 3 || (n === 2 && nowRunning) },
    })),
  } }));
  await page.route("**/api/accounts/*?expected_status=*", async (route) => {
    expect(route.request().method()).toBe("DELETE");
    const url = new URL(route.request().url());
    writes.push(url.pathname + url.search);
    await route.fulfill({ json: { status: "deleted" } });
  });
  for (const width of [320, 1440]) {
    nowRunning = false;
    await resizeViewportAndSettle(page, { width, height: 900 });
    await page.goto("/accounts?lang=ru", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "Выбрать по фильтру" }).click();
    await page.getByRole("button", { name: "Проверить перед удалением (24)" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog.getByRole("listitem")).toHaveCount(24);
    const list = dialog.getByRole("list");
    expect(await list.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
    expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await dialog.getByRole("button", { name: "Отмена" }).click();
    await page.getByRole("button", { name: "Снять выбор" }).click();
    await page.getByRole("checkbox", { name: "Выбрать pool-1", exact: true }).check();
    await page.getByRole("button", { name: "Проверить перед удалением (1)" }).click();
    await expect(dialog.getByRole("listitem")).toHaveCount(1);
    await expect(dialog.getByText("pool-1", { exact: true })).toBeVisible();
    expect(writes).toEqual([]);
    await dialog.getByRole("button", { name: "Удалить из пула", exact: true }).click();
    await expect(dialog.getByText("Удалено: 1 · Не подтверждено: 0")).toBeVisible();
    expect(writes.splice(0)).toEqual(["/api/accounts/pool-1?expected_status=reauth_required"]);
    await dialog.getByRole("button", { name: "Закрыть" }).click();

    await page.goto("/accounts?lang=ru&autologin=1&group=email", { waitUntil: "domcontentloaded" });
    const group = page.getByRole("region", { name: "Код из письма" });
    await expect(group.getByRole("checkbox")).toHaveCount(2);
    await group.getByRole("button", { name: "Выбрать доступные (2)" }).click();
    expect(await group.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await group.getByRole("button", { name: "Убрать выбранные из пула (2)" }).click();
    await expect(dialog.getByRole("listitem")).toHaveCount(2);
    nowRunning = true;
    await dialog.getByRole("button", { name: "Удалить из пула", exact: true }).click();
    await expect(dialog.getByText("Удалено: 1 · Не подтверждено: 1")).toBeVisible();
    expect(writes.splice(0)).toEqual(["/api/accounts/pool-1?expected_status=reauth_required"]);
    await dialog.getByRole("button", { name: "Закрыть" }).click();
    await expect(group).toBeVisible();
  }
});

test("Accounts embeds automatic sign-in with mobile scrolling and no horizontal overflow", async ({ page }) => {
  await installMobileContainmentFixtures(page);
  await page.emulateMedia({ reducedMotion: "reduce" });

  for (const size of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
    await resizeViewportAndSettle(page, size);
    await page.goto("/accounts", { waitUntil: "networkidle" });
    await page.getByRole("button", { name: "Add account" }).click();
    const chooser = page.getByRole("dialog", { name: "Add account" });
    await chooser.getByRole("button", { name: /Automatic sign-in/ }).click();

    const consoleDialog = page.getByRole("dialog", { name: "Automatic sign-in" });
    await expect(consoleDialog).toBeVisible();
    await expect(consoleDialog.getByRole("textbox", { name: "Account batch" })).toBeVisible();
    const scroller = consoleDialog.getByTestId("autologin-dialog-scroll");
    await expect(scroller).toHaveCSS("overflow-y", "auto");
    const geometry = await consoleDialog.evaluate((dialog) => {
      const bounds = dialog.getBoundingClientRect();
      return {
        left: bounds.left,
        right: bounds.right,
        viewportWidth: document.documentElement.clientWidth,
        documentWidth: document.documentElement.scrollWidth,
      };
    });
    expect(geometry.left).toBeGreaterThanOrEqual(0);
    expect(geometry.right).toBeLessThanOrEqual(geometry.viewportWidth);
    expect(geometry.documentWidth).toBeLessThanOrEqual(geometry.viewportWidth);

    if (size.width === 390) {
      await scroller.evaluate((element) => element.scrollTo({ top: element.scrollHeight, behavior: "instant" }));
      await expect.poll(() => scroller.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
    }

    await consoleDialog.getByRole("button", { name: "Close" }).click();
    await expect(consoleDialog).toBeHidden();
    await expect(page.getByRole("heading", { name: "Accounts", exact: true })).toBeVisible();
  }
});

test("desktop route navigation resets new pages without overriding query, history, or hash scrolling", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openLongSettingsPage(page, 1400);

  const settingsHeadingTop = await page
    .getByRole("heading", { name: "Settings", exact: true })
    .evaluate((heading) => heading.getBoundingClientRect().top);
  expect(settingsHeadingTop).toBeLessThan(0);

  await page.getByRole("link", { name: "Dashboard", exact: true }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  const dashboardHeading = page.getByRole("heading", { name: "Dashboard", exact: true });
  await expect(dashboardHeading).toBeInViewport();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);

  await page.evaluate(() => {
    document.body.style.minHeight = "3000px";
    window.scrollTo({ top: 700, behavior: "instant" });
  });
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(700);
  await page.getByRole("button", { name: "Request Logs", exact: true }).click();
  const conversationsItem = page.getByRole("menuitemradio", { name: "Conversations", exact: true });
  await expect(conversationsItem).toBeVisible();
  const queryScrollTop = await page.evaluate(() => window.scrollY);
  expect(queryScrollTop).toBeGreaterThan(0);
  await conversationsItem.click();
  await expect(page).toHaveURL(/\/dashboard\?view=conversations$/);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(queryScrollTop);

  await page.goBack();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(queryScrollTop);

  await page.goBack();
  await expect(page).toHaveURL(/\/settings$/);
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(1400);

  await page.goto("/firewall", { waitUntil: "domcontentloaded" });
  await expect(page).toHaveURL(/\/settings\?advanced=1#firewall$/);
  const firewallHeading = page.getByRole("heading", { name: "Firewall", exact: true });
  await expect(firewallHeading).toBeInViewport();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
});

test("mobile top-level navigation opens the destination heading at the top", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openLongSettingsPage(page, 1400);

  await page.getByRole("button", { name: "Open menu" }).click();
  await page.getByRole("link", { name: "Dashboard", exact: true }).click();

  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByRole("heading", { name: "Dashboard", exact: true })).toBeInViewport();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
});

async function expectKeyFormToFit(scroll: Locator) {
  const layout = await scroll.evaluate((container) => {
    const right = container.getBoundingClientRect().right;
    return {
      overflow: container.scrollWidth - container.clientWidth,
      controls: Array.from(container.querySelectorAll("button, label, input, [data-slot=badge], p, span"))
        .filter((child) => child.getBoundingClientRect().right > right + 1)
        .map((child) => [child.tagName, child.id, child.getAttribute("data-slot"), child.clientWidth]),
    };
  });
  expect(layout.overflow, JSON.stringify(layout.controls)).toBeLessThanOrEqual(1);
  const transport = scroll.locator('[id$="-api-key-transport-policy"] [data-slot="select-value"]');
  await expect(transport).toHaveText("Следовать глобальной настройке");
  expect(await transport.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
}

test("Russian API key editor saves and reloads a Cursor source and model", async ({ page, request }) => {
  const model = "cursor/editor-test";
  const source = await request.post("/api/model-sources/", {
    data: {
      name: "Cursor QA",
      kind: "cursor_subscription",
      baseUrl: "https://api2.cursor.sh",
      models: [{ model, rawMetadataJson: JSON.stringify({ upstream_model: "editor-test" }) }],
    },
  });
  expect(source.ok()).toBe(true);
  const sourceId: string = (await source.json()).id;
  let keyId: string | undefined;
  try {
    const created = await request.post("/api/api-keys/", { data: { name: "Cursor QA key" } });
    expect(created.ok()).toBe(true);
    keyId = (await created.json()).id;
    if (!keyId) throw new Error("Missing test key ID");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 390, height: 844 });
    const openEditor = async () => {
      await page.goto(`/apis?lang=ru&selected=${keyId}`, { waitUntil: "networkidle" });
      const consent = page.getByRole("dialog", { name: "Анонимная телеметрия" });
      if (await consent.isVisible()) {
        await consent.getByRole("button", { name: "Отключить телеметрию" }).click();
        await expect(consent).toBeHidden();
      }
      await page.getByRole("button", { name: "Действия", exact: true }).click();
      await page.getByRole("menuitem", { name: "Изменить", exact: true }).click();
      return page.getByRole("dialog", { name: "Изменить API-ключ" });
    };
    const dialog = await openEditor();
    await expect(dialog.getByText(/Сейчас: .*Cursor.*Grok/)).toBeVisible();
    await dialog.getByRole("button", { name: "Нет назначенных источников" }).click();
    await page.getByRole("menuitemcheckbox", { name: /Cursor QA/ }).click();
    await page.keyboard.press("Escape");
    await expect(dialog.getByText(/^Добавятся: Cursor QA/)).toBeVisible();
    await dialog.getByRole("button", { name: "Все модели", exact: true }).click();
    await page.getByRole("menuitemcheckbox", { name: model, exact: true }).click();
    await page.keyboard.press("Escape");
    const save = dialog.getByRole("button", { name: "Сохранить", exact: true });
    await expect(save).toBeInViewport({ ratio: 1 });
    const saved = page.waitForResponse((response) => response.request().method() === "PATCH" &&
      new URL(response.url()).pathname === `/api/api-keys/${keyId}`);
    await save.click();
    const response = await saved;
    expect(response.ok()).toBe(true);
    const policy = await response.json();
    expect(policy.assignedSourceIds).toEqual([sourceId]);
    expect(policy.allowedModels).toEqual([model]);
    await expect(dialog).toBeHidden();
    for (const width of [320, 1440]) {
      await page.setViewportSize({ width, height: width === 320 ? 568 : 900 });
      const reopened = await openEditor();
      await expect(reopened.getByText(/^Сейчас: Только Cursor QA/)).toBeVisible();
      await expect(reopened.getByText(model, { exact: true })).toBeVisible();
      await expect(reopened.getByRole("button", { name: "Сохранить", exact: true })).toBeInViewport({ ratio: 1 });
      await expectKeyFormToFit(reopened.getByTestId("api-key-edit-scroll-region"));
      await page.keyboard.press("Escape");
      await expect(reopened).toBeHidden();
      await page.getByRole("button", { name: "Создать API-ключ", exact: true }).click();
      const create = page.getByRole("dialog", { name: "Создать API-ключ" });
      await expect(create.getByText(/Для доступа к Cursor.*Grok/)).toBeVisible();
      await expectKeyFormToFit(create.getByTestId("api-key-create-scroll-region"));
      await expect(create.getByRole("button", { name: "Создать", exact: true })).toBeInViewport({ ratio: 1 });
      await page.keyboard.press("Escape");
      await expect(create).toBeHidden();
    }
  } finally {
    if (keyId) expect((await request.delete(`/api/api-keys/${keyId}`)).ok()).toBe(true);
    expect((await request.delete(`/api/model-sources/${sourceId}`)).ok()).toBe(true);
  }
});

test("the API key editor keeps source review and Save reachable on compact screens", async ({ page }) => {
  const key = createApiKey({ sourceAssignmentScopeEnabled: true, assignedSourceIds: ["src_vllm"] });
  const sources = [createModelSource(), createModelSource({ id: "src_grok_subscription", name: "Grok" })];
  await installMobileContainmentFixtures(page);
  await page.route("**/api/model-sources/", (route) => route.fulfill({ json: { sources } }));
  await page.route("**/api/api-keys/", (route) => route.fulfill({ json: [key] }));
  await page.route("**/api/api-keys/*/trends", (route) => route.fulfill({ json: createApiKeyTrends() }));
  await page.route("**/api/api-keys/*/usage-7d", (route) => route.fulfill({ json: createApiKeyUsage7Day() }));
  await page.route("**/api/models", (route) => route.fulfill({ json: { models: [] } }));
  await page.route("**/api/api-keys/key_1", (route) => route.fulfill({
    status: 409, json: { error: { code: "source_policy_changed", message: "Policy changed" } },
  }));
  await page.goto("/apis");
  for (const size of [{ width: 390, height: 844 }, { width: 320, height: 568 }, { width: 1440, height: 900 }]) {
    await page.setViewportSize(size);
    await page.getByRole("button", { name: "Actions", exact: true }).click();
    await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Edit API key" });
    const save = dialog.getByRole("button", { name: "Save", exact: true });
    const controls = [dialog, dialog.getByRole("heading", { name: "Edit API key" }),
      dialog.getByRole("button", { name: "Close" }), save];
    await dialog.getByRole("button", { name: "1 selected", exact: true }).click();
    await page.getByRole("menuitemcheckbox", { name: /Grok/ }).click();
    await page.keyboard.press("Escape");
    const preview = dialog.getByText(/^Added assignments: Grok/);
    await preview.scrollIntoViewIfNeeded();
    await expect(preview).toBeInViewport();
    for (const control of controls) await expect(control).toBeInViewport({ ratio: 1 });
    const lastField = dialog.getByRole("spinbutton", { name: "Weekly cost limit ($)" });
    const scrollRegion = dialog.getByTestId("api-key-edit-scroll-region");
    await expect(scrollRegion).toHaveCSS("overflow-y", "auto");
    await lastField.scrollIntoViewIfNeeded();
    await expect(lastField).toBeInViewport({ ratio: 1 });
    if (size.width < 640) {
      expect(await scrollRegion.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    }
    for (const control of controls) await expect(control).toBeInViewport({ ratio: 1 });
    await save.click();
    const review = dialog.getByRole("button", { name: "Review updated policy" });
    await review.scrollIntoViewIfNeeded();
    await expect(review).toBeInViewport({ ratio: 1 });
    await expect(save).toBeDisabled();
    for (const control of controls) await expect(control).toBeInViewport({ ratio: 1 });
    await expect(dialog.getByRole("alert")).toContainText("Source policy changed");
    await expect(page.locator("[data-sonner-toast][data-type='error']")).toHaveCount(0);
    await review.click();
    await expect(save).toBeEnabled();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
});

test("the API key create dialog stays inside supported viewports", async ({ page }) => {
  const viewportCases = [
    { size: { width: 320, height: 568 }, columns: 1 },
    { size: { width: 390, height: 844 }, columns: 1 },
    { size: { width: 1440, height: 900 }, columns: 2 },
  ] as const;

  await page.goto("/apis", { waitUntil: "networkidle" });

  const consentDialog = page.getByRole("dialog", { name: "Anonymous telemetry" });
  if (await consentDialog.isVisible()) {
    await consentDialog.getByRole("button", { name: "Enable telemetry" }).click();
    await expect(consentDialog).toBeHidden();
  }

  await expect(page.getByRole("heading", { name: "APIs", exact: true })).toBeVisible();
  const openDialogButton = page.getByRole("button", { name: "Create API Key" });
  const dialog = page.getByRole("dialog", { name: "Create API key" });
  const title = dialog.getByRole("heading", { name: "Create API key" });
  const closeButton = dialog.getByRole("button", { name: "Close" });
  const createButton = dialog.getByRole("button", { name: "Create" });

  for (const viewportCase of viewportCases) {
    await page.setViewportSize(viewportCase.size);
    await openDialogButton.click();

    for (const element of [dialog, title, closeButton, createButton]) {
      const box = await element.boundingBox();
      expect(box).not.toBeNull();
      if (!box) {
        throw new Error("Expected dialog element to have a bounding box");
      }
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.y).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(viewportCase.size.width);
      expect(box.y + box.height).toBeLessThanOrEqual(viewportCase.size.height);
    }

    const scrollRegion = dialog.getByTestId("api-key-create-scroll-region");
    await expect(scrollRegion).toHaveCount(1);
    const initialScrollState = await scrollRegion.evaluate((element) => ({
      clientHeight: element.clientHeight,
      overflowY: getComputedStyle(element).overflowY,
      scrollHeight: element.scrollHeight,
    }));
    expect(initialScrollState.overflowY).toBe("auto");
    expect(initialScrollState.scrollHeight).toBeGreaterThan(initialScrollState.clientHeight);

    const columnCount = await scrollRegion.locator(":scope > div").evaluate((element) =>
      getComputedStyle(element).gridTemplateColumns.split(" ").filter(Boolean).length,
    );
    expect(columnCount).toBe(viewportCase.columns);

    const finalField = dialog.getByRole("spinbutton", { name: "Weekly cost limit ($)" });
    await finalField.scrollIntoViewIfNeeded();
    await expect(finalField).toBeInViewport();
    await expect(title).toBeInViewport();
    await expect(closeButton).toBeInViewport();
    await expect(createButton).toBeInViewport();
    if (viewportCase.columns === 1) {
      expect(await scrollRegion.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
    }

    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }

  await page.setViewportSize(viewportCases[0].size);
  await openDialogButton.click();
  await expect(dialog).toBeVisible();
  await page.mouse.click(8, Math.floor(viewportCases[0].size.height / 2));
  await expect(dialog).toBeHidden();
});


test("an open dialog leaves password-manager suggestions drawn into the page clickable", async ({ page }) => {
  await page.goto("/apis", { waitUntil: "domcontentloaded" });
  await expect(page.getByRole("heading", { name: "APIs", exact: true })).toBeVisible();
  await acceptTelemetryConsentIfShown(page);

  const openDialogButton = page.getByRole("button", { name: "Create API Key" });
  const dialog = page.getByRole("dialog", { name: "Create API key" });
  await openDialogButton.click();
  await expect(dialog).toBeVisible();

  // Stand-in for the suggestion list a password manager extension (Apple
  // Passwords in Chrome) appends to <body> next to a focused field: outside the
  // dialog content, on top of everything, with no pointer-events of its own.
  await page.evaluate(() => {
    const suggestion = document.createElement("button");
    suggestion.type = "button";
    suggestion.textContent = "Use suggested code";
    suggestion.style.cssText = "position:fixed;top:12px;left:12px;z-index:2147483647";
    suggestion.addEventListener("click", () => {
      suggestion.dataset.chosen = "true";
    });
    document.body.append(suggestion);
  });
  const suggestion = page.getByRole("button", { name: "Use suggested code" });

  // Playwright's actionability check fails here if the click would pass through
  // the suggestion (inheriting `pointer-events: none`) to the overlay below it.
  await suggestion.click();
  await expect(suggestion).toHaveAttribute("data-chosen", "true");
  await expect(dialog).toBeVisible();

  // The overlay still blocks the page and still dismisses the dialog.
  const pressTarget = await page.evaluate(() => document.elementFromPoint(1400, 450)?.getAttribute("data-slot"));
  expect(pressTarget).toBe("dialog-overlay");
  await page.mouse.click(1400, 450);
  await expect(dialog).toBeHidden();
});

test("deactivated account actions stay inside list cells and responsive cards", async ({ page }) => {
  const accounts = [
    createAccountSummary({ accountId: "acc_recover", displayName: "Recovery account", status: "deactivated", availableResetCredits: 1 }),
    createAccountSummary({ accountId: "acc_reauth", displayName: "Reauth account", status: "reauth_required" }),
    createAccountSummary({ accountId: "acc_paused", displayName: "Paused account", status: "paused" }),
  ];
  await installMobileContainmentFixtures(page, accounts);
  await page.goto("/dashboard", { waitUntil: "domcontentloaded" });
  await page.getByRole("radio", { name: "View accounts as list" }).click();
  const row = page.getByTestId("account-list-row").filter({ hasText: "Recovery account" });
  await expect(row.getByRole("button", { name: "Resume Recovery account", exact: true })).toBeVisible();
  await expect(row.getByRole("button", { name: "Re-authenticate Recovery account", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Resume Reauth account", exact: true })).toHaveCount(0);
  const actions = row.locator(":scope > div").last();
  await expect.poll(() => actions.evaluate((el) => {
    const parent = el.getBoundingClientRect();
    return Array.from(el.querySelectorAll("button")).every((button) => {
      const box = button.getBoundingClientRect();
      return box.left >= parent.left - 1 && box.right <= parent.right + 1 && box.top >= parent.top - 1 && box.bottom <= parent.bottom + 1;
    });
  })).toBe(true);
  for (const width of [640, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.getByRole("radio", { name: "View accounts as cards" }).click();
    const card = page.getByTestId("dashboard-account-cards").locator(":scope > div").filter({ hasText: "Recovery account" });
    await expect(card.getByRole("button", { name: "Resume", exact: true })).toBeVisible();
    await expect(card.getByRole("button", { name: "Re-auth", exact: true })).toBeVisible();
    await expect.poll(() => card.evaluate((el) => {
      const box = el.getBoundingClientRect();
      return Array.from(el.querySelectorAll("button")).every((button) => {
        const action = button.getBoundingClientRect();
        return action.left >= box.left - 1 && action.right <= box.right + 1;
      });
    })).toBe(true);
  }
});

test("the model source dialogs stay inside supported viewports", async ({ page }) => {
  const viewportSizes = [
    { width: 320, height: 568 },
    { width: 390, height: 844 },
    { width: 1440, height: 900 },
  ] as const;

  await page.goto("/settings", { waitUntil: "domcontentloaded" });
  await acceptTelemetryConsentIfShown(page);
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Show advanced settings" }).click();
  await expect(page.getByRole("heading", { name: "Model sources", exact: true })).toBeVisible();

  const openDialogButton = page.getByRole("button", { name: "Add source" });
  const dialog = page.getByRole("dialog", { name: "Create model source" });
  const title = dialog.getByRole("heading", { name: "Create model source" });
  const closeButton = dialog.getByRole("button", { name: "Close" });
  const createButton = dialog.getByRole("button", { name: "Create" });

  for (const size of viewportSizes) {
    await page.setViewportSize(size);
    await openDialogButton.click();

    // Enabling Reasoning reveals the effort fields, which is what pushed the
    // form past the viewport: with the capability off the default form still
    // fits on a desktop viewport. The capability checkboxes are Radix buttons
    // with no accessible name, so drive the wrapping label instead. The draft
    // survives closing the dialog, so toggle only when it is actually off.
    const reasoningToggle = dialog.locator("label", { hasText: /^Reasoning$/ });
    const reasoningCheckbox = reasoningToggle.locator('[role="checkbox"]');
    if ((await reasoningCheckbox.getAttribute("data-state")) !== "checked") {
      await reasoningToggle.click();
    }
    await expect(reasoningCheckbox).toHaveAttribute("data-state", "checked");
    await expect(dialog.locator("#model-source-reasoning-efforts")).toBeVisible();

    // The regression this covers: the dialog rendered taller than the viewport
    // with no scroll container, so the submit button was unreachable. These are
    // retrying assertions on purpose — the dialog opens with a zoom/fade
    // animation and the Reasoning toggle relayouts it, so a single
    // boundingBox() read can catch mid-animation geometry.
    for (const element of [dialog, title, closeButton, createButton]) {
      await expect(element).toBeInViewport({ ratio: 1 });
    }

    await expect(dialog).toHaveCSS("overflow-y", "clip");

    const scrollRegion = dialog.getByTestId("model-source-create-scroll-region");
    await expect(scrollRegion).toHaveCount(1);
    await expect(scrollRegion).toHaveCSS("overflow-y", "auto");
    await expect
      .poll(async () =>
        scrollRegion.evaluate((element) => element.scrollHeight - element.clientHeight),
      )
      .toBeGreaterThan(0);

    // The numeric and capability inputs carry no accessible name, so prove
    // reachability through the scroller itself: the end of the content must be
    // scrollable into view.
    const scrolled = await scrollRegion.evaluate((element) => {
      element.scrollTop = element.scrollHeight;
      return {
        clientHeight: element.clientHeight,
        scrollHeight: element.scrollHeight,
        scrollTop: element.scrollTop,
      };
    });
    expect(scrolled.scrollTop).toBeGreaterThan(0);
    expect(scrolled.scrollTop + scrolled.clientHeight).toBeGreaterThanOrEqual(
      scrolled.scrollHeight - 1,
    );

    // Scrolling the body must not carry the header or footer out of view.
    await expect(title).toBeInViewport({ ratio: 1 });
    await expect(closeButton).toBeInViewport({ ratio: 1 });
    await expect(createButton).toBeInViewport({ ratio: 1 });

    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
});

test("reviewed pool removal persists only the chosen unchanged account deletion on the isolated backend", async ({ page, request, baseURL }) => {
  expect(new URL(baseURL!).hostname).toBe("127.0.0.1");
  const list = async () => {
    const response = await request.get("/api/accounts");
    expect(response.ok()).toBe(true);
    return (await response.json()).accounts as Array<{ accountId: string; status: string }>;
  };
  expect(await list()).toHaveLength(0);
  const ids: string[] = [];
  try {
    for (const name of ["remove", "changed", "keep"]) {
      const claims = Buffer.from(JSON.stringify({ email: `${name}@example.invalid` })).toString("base64url");
      const fixture = { tokens: {
        idToken: `fixture.${claims}.fixture`, accessToken: "fixture", refreshToken: "fixture", accountId: `smoke-${name}`,
      } };
      const response = await request.post("/api/accounts/import", { multipart: {
        auth_json: { name: "auth.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(fixture)) },
      } });
      expect(response.ok()).toBe(true);
      ids.push((await response.json()).accountId);
    }
    const [remove, changed, keep] = ids;
    await page.goto("/accounts", { waitUntil: "domcontentloaded" });
    await acceptTelemetryConsentIfShown(page);
    const row = (id: string) => page.getByRole("checkbox", { name: `Select ${id}`, exact: true });
    await row(remove).check();
    await row(changed).check();
    await page.getByRole("button", { name: "Review removal (2)" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog.getByRole("listitem")).toHaveCount(2);
    await expect(dialog).not.toContainText(keep);
    expect((await request.post(`/api/accounts/${changed}/pause`)).ok()).toBe(true);
    await dialog.getByRole("button", { name: "Remove from pool", exact: true }).click();
    await expect(dialog.getByText("Removed: 1 · Unresolved: 1")).toBeVisible();
    await expect(dialog.getByRole("listitem").filter({ hasText: changed })).toContainText("Skipped");
    await dialog.getByRole("button", { name: "Close" }).click();
    await expect(row(remove)).toHaveCount(0);
    await page.reload();
    await expect(row(changed)).not.toBeChecked();
    await expect(row(keep)).not.toBeChecked();
    const after = await list();
    expect(after.map((a) => a.accountId).sort()).toEqual([changed, keep].sort());
    expect(after.find((a) => a.accountId === changed)?.status).toBe("paused");
  } finally {
    for (const row of await list()) {
      if (ids.includes(row.accountId)) expect((await request.delete(`/api/accounts/${row.accountId}`)).ok()).toBe(true);
    }
  }
});

test("the model source edit dialog keeps Save visible in compact viewports", async ({ page, request }) => {
  const created = await request.post("/api/model-sources/", {
    data: {
      name: "Viewport regression source",
      baseUrl: "http://127.0.0.1:9/v1",
      models: [{
        model: "viewport-regression-model",
        rawMetadataJson: JSON.stringify({ supports_reasoning: true, reasoning_efforts: ["low", "high"] }),
      }],
    },
  });
  expect(created.ok()).toBe(true);
  const source = await created.json() as { id: string };
  try {
    await page.goto("/settings", { waitUntil: "domcontentloaded" });
    await acceptTelemetryConsentIfShown(page);
    await page.getByRole("button", { name: "Show advanced settings" }).click();
    for (const size of [{ width: 320, height: 568 }, { width: 390, height: 844 }, { width: 1440, height: 900 }]) {
      await page.setViewportSize(size);
      await page.getByRole("button", { name: "Edit Viewport regression source model source", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Edit model source" });
      const save = dialog.getByRole("button", { name: "Save", exact: true });
      const title = dialog.getByRole("heading", { name: "Edit model source" });
      const close = dialog.getByRole("button", { name: "Close" });
      await expect(dialog).toHaveCSS("overflow-y", "clip");
      const scroll = dialog.getByTestId("model-source-edit-scroll-region");
      await expect(scroll).toHaveCount(1);
      await expect(scroll).toHaveCSS("overflow-y", "auto");
      for (const control of [dialog, title, close, save]) await expect(control).toBeInViewport({ ratio: 1 });
      // Assert rendered spacing, so a missing utility fails this browser path.
      await expect.poll(() => scroll.evaluate((el) => {
        const first = el.children[0].getBoundingClientRect();
        const second = el.children[1].getBoundingClientRect();
        return second.top - first.bottom;
      })).toBeGreaterThanOrEqual(15);
      await expect.poll(() => scroll.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeGreaterThan(0);
      await scroll.evaluate((el) => { el.scrollTop = el.scrollHeight; });
      await expect.poll(() => scroll.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop)).toBeLessThanOrEqual(1);
      for (const control of [title, close, save]) await expect(control).toBeInViewport({ ratio: 1 });
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
    }
  } finally {
    expect((await request.delete(`/api/model-sources/${source.id}`)).ok()).toBe(true);
  }
});
