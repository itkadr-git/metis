import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import i18n, { SUPPORTED_LANGUAGES } from "@/i18n";
import { STOP_REASONS } from "@/features/autologin/stop-reasons";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { ADMIN_PERMISSIONS, createProviderAccount } from "@/test/mocks/factories";
import { AutologinPage } from "@/features/autologin/components/autologin-page";
import { decodeSeparator } from "@/features/autologin/utils";
import { server } from "@/test/mocks/server";

function renderPage(embedded = false) {
  server.use(http.get("/api/autologin/settings", () => HttpResponse.json({
    provider: "cdkfast",
    onlinesimKeySet: false,
    onlinesimCountry: "27",
    links: { free: 0, used: 0, in_use: 0 },
  })));
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <AutologinPage embedded={embedded} />
    </QueryClientProvider>,
  );
}

function account(autoState = "need_phone") {
  return {
    n: 7,
    label: "acc7",
    email: "acc7@example.com",
    state: autoState,
    auto: { state: autoState, step: "phone", failures: 0, halt: false, window: true, error: null },
  };
}

describe("AutologinPage", () => {
  beforeEach(() => {
    localStorage.removeItem("codex-lb-autologin-account");
    localStorage.removeItem("codex-lb-autologin-separators");
  });

  const admin = { authenticated: true, role: "admin", permissions: ADMIN_PERMISSIONS, canWrite: true } as const;
  afterEach(async () => {
    await act(async () => {
      useAuthStore.setState(useAuthStore.getInitialState());
      if (i18n.language !== "en") await i18n.changeLanguage("en");
    });
  });

  it("offers Cursor browser approval in the Russian console without entering the password queue", async () => {
    await i18n.changeLanguage("ru");
    useAuthStore.setState(admin);
    const user = userEvent.setup();
    const batch = vi.fn();
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", () => { batch(); return HttpResponse.error(); }),
      http.post("/api/provider-accounts/cursor/auth/start", () => HttpResponse.json({
        error: { code: "cursor_login_unavailable", message: "private fixture diagnostic" },
      }, { status: 503 })),
    );
    renderPage(true);
    await user.click(screen.getByRole("combobox", { name: "Сервис для входа" }));
    await user.click(await screen.findByRole("option", { name: "Cursor" }));
    await user.click(screen.getByRole("button", { name: "Войти в Cursor" }));
    await screen.findByText(/Вход через браузер сейчас недоступен/);
    expect(screen.getByRole("button", { name: "Повторить вход" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "По личному ключу" })).toBeEnabled();
    expect(document.body).not.toHaveTextContent("private fixture diagnostic");
    expect(batch).not.toHaveBeenCalled();
  });

  it("cancels a late browser start when leaving Cursor for another service", async () => {
    useAuthStore.setState(admin);
    const user = userEvent.setup();
    let release!: () => void;
    const responseGate = new Promise<void>((resolve) => { release = resolve; });
    const flowId = "a".repeat(43);
    const started = vi.fn();
    const cancel = vi.fn();
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/provider-accounts/cursor/auth/start", async () => {
        started();
        await responseGate;
        return HttpResponse.json({ flowId, verificationUrl: `https://cursor.com/loginDeepControl?challenge=${"C".repeat(43)}&uuid=80000000-0000-4000-8000-000000000001&mode=login&redirectTarget=sdk`, intervalSeconds: 2, expiresInSeconds: 30 });
      }),
      http.post("/api/provider-accounts/cursor/auth/cancel", async ({ request }) => {
        cancel(await request.json());
        return HttpResponse.json({ status: "cancelled" });
      }),
    );
    renderPage();
    const choose = async (name: string) => {
      await user.click(screen.getByRole("combobox", { name: "Sign-in service" }));
      await user.click(await screen.findByRole("option", { name }));
    };
    await choose("Cursor");
    await user.click(screen.getByRole("button", { name: "Sign in to Cursor" }));
    await waitFor(() => expect(started).toHaveBeenCalledOnce());
    try {
      await choose("ChatGPT");
      expect(screen.getByRole("textbox", { name: "Account batch" })).toHaveValue("");
    } finally {
      release();
    }
    await waitFor(() => expect(cancel).toHaveBeenCalledExactlyOnceWith({ flowId }));
    await choose("Cursor");
    expect(screen.queryByRole("link", { name: "Open Cursor" })).not.toBeInTheDocument();
  });

  it("connects Cursor by personal key outside the Russian password queue and clears it on switching", async () => {
    await i18n.changeLanguage("ru");
    useAuthStore.setState(admin);
    const user = userEvent.setup();
    const batch = vi.fn();
    const requests: unknown[] = [];
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", () => { batch(); return HttpResponse.error(); }),
      http.post("/api/provider-accounts/cursor/onboard", async ({ request }) => {
        requests.push(await request.json());
        return HttpResponse.json({
          account: createProviderAccount({ provider: "cursor", email: null, accountKey: "cursor-user-23" }),
          created: false, previousState: "paused",
          usage: {
            billingCycleStartMs: null, billingCycleEndMs: null, enabled: true, spendLimitUsage: null,
            planUsage: { totalSpend: null, includedSpend: null, bonusSpend: null, remaining: null, limit: null,
              remainingBonus: null, autoPercentUsed: null, apiPercentUsed: null, totalPercentUsed: null },
          },
        });
      }),
    );
    renderPage(true);
    const choose = async (name: string) => {
      await user.click(screen.getByRole("combobox", { name: "Сервис для входа" }));
      await user.click(await screen.findByRole("option", { name }));
    };
    await user.type(screen.getByLabelText("Партия учёток"), "test-batch");
    await screen.findByText(/API-ключ YesCaptcha/);
    await choose("Cursor");
    expect(screen.queryByText("Сводка по очереди")).not.toBeInTheDocument();
    expect(screen.getByText("По личному ключу")).toBeInTheDocument();
    expect(screen.queryByText(/API-ключ YesCaptcha/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Окно браузера неактивно/)).not.toBeInTheDocument();
    expect(screen.queryByText("Учётки и очередь")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Партия учёток")).not.toBeInTheDocument();
    const key = () => screen.getByLabelText("Личный API-ключ Cursor");
    await user.click(screen.getByRole("button", { name: "По личному ключу" }));
    await user.type(key(), "discarded-key");
    await choose("Grok (xAI)");
    expect(screen.getByText("Сводка по очереди")).toBeInTheDocument();
    expect(screen.getByLabelText("Партия учёток")).toHaveValue("");
    await choose("Cursor");
    await user.click(screen.getByRole("button", { name: "По личному ключу" }));
    expect(key()).toHaveValue("");
    await user.type(key(), "test-key");
    await user.click(screen.getByRole("button", { name: "Добавить аккаунт" }));
    await screen.findByText("Аккаунт Cursor обновлён.");
    expect(requests).toEqual([{ apiKey: "test-key" }]);
    expect(batch).not.toHaveBeenCalled();
    expect(document.body).not.toHaveTextContent("cursor-user-23");
    expect(screen.queryByLabelText("Личный API-ключ Cursor")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Добавить аккаунт" }));
    expect(key()).toHaveValue("");
    expect(requests).toHaveLength(1);
    await choose("ChatGPT");
    expect(screen.getByText("Учётки и очередь")).toBeInTheDocument();
    await screen.findByText(/API-ключ YesCaptcha/);
  });

  it.each([{ canWrite: false }, { role: "guest" as const }, { authenticated: false }, { permissions: [] }])(
    "hides Cursor without admin write access: %o", async (access) => {
      useAuthStore.setState({ ...admin, ...access });
      server.use(http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })));
      renderPage();
      await userEvent.setup().click(screen.getByRole("combobox", { name: "Sign-in service" }));
      expect(screen.queryByRole("option", { name: "Cursor" })).not.toBeInTheDocument();
    },
  );

  it("omits the standalone page heading when embedded in Accounts", () => {
    server.use(http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })));
    renderPage(true);
    expect(screen.queryByRole("heading", { name: "Automatic sign-in" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Account batch" })).toBeInTheDocument();
  });

  it("decodes supported separator escapes", () => {
    expect(decodeSeparator("\\n")).toBe("\n");
    expect(decodeSeparator("\\r\\t")).toBe("\r\t");
    expect(decodeSeparator("\\\\")).toBe("\\");
  });

  it("imports custom separators without persisting the credential batch", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({
          created: 1,
          queuedLogin: 1,
          items: [{ line: 1, n: 7, result: "created" }],
          queue: { length: 1 },
        });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.type(screen.getByLabelText("Account batch"), "user@example.com::password##JBSWY3DPEHPK3PXP");
    await user.type(screen.getByLabelText("Between records"), "\\n");
    await user.type(screen.getByLabelText("Email → password"), "::");
    await user.type(screen.getByLabelText("Password → TOTP"), "##");
    await user.click(screen.getByRole("switch", { name: "Keep browser profiles for this batch" }));
    await user.click(screen.getByRole("button", { name: "Add to sign-in queue" }));

    await waitFor(() => expect(received).toEqual({
      text: "user@example.com::password##JBSWY3DPEHPK3PXP",
      provider: "openai",
      recordSeparator: "\n",
      emailPasswordSeparator: "::",
      passwordTotpSeparator: "##",
      keepProfiles: true,
    }));
    expect(localStorage.getItem("codex-lb-autologin-account")).toBe("7");
    expect(JSON.stringify(localStorage)).not.toContain("JBSWY3DPEHPK3PXP");
    expect(JSON.stringify(localStorage)).not.toContain("password##");
  });

  it("imports Grok credentials with an optional TOTP secret", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({
          created: 1,
          queuedLogin: 1,
          items: [{ line: 1, n: 8, result: "created" }],
          queue: { length: 1 },
        });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("combobox", { name: "Sign-in service" }));
    await user.click(screen.getByRole("option", { name: "Grok (xAI)" }));
    expect(screen.queryByLabelText("Number links (optional)")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Account batch"), "grok@example.com:password");
    await user.click(screen.getByRole("button", { name: "Add to sign-in queue" }));

    await waitFor(() => expect(received).toEqual({
      text: "grok@example.com:password",
      provider: "grok",
      keepProfiles: false,
    }));
    expect(JSON.stringify(localStorage)).not.toContain("grok@example.com");
  });

  it("adds number links without importing an account batch", async () => {
    let received: unknown;
    let accountImports = 0;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", () => {
        accountImports += 1;
        return HttpResponse.json({});
      }),
      http.post("/api/autologin/sms-links", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({ added: 2, found: 2 });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    const links = "https://phone.cdkfast.com/cdk/AAA11111\nhttps://phone.cdkfast.com/cdk/BBB22222";
    const button = screen.getByRole("button", { name: "Add number links" });
    expect(button).toBeDisabled();
    await user.type(screen.getByLabelText("Number links (optional)"), links);
    expect(button).toBeEnabled();
    await user.click(button);

    await waitFor(() => expect(received).toEqual({ text: links }));
    expect(accountImports).toBe(0);
    expect(screen.getByRole("button", { name: "Add to sign-in queue" })).toBeDisabled();
  });

  it("shows a configured connector error", async () => {
    server.use(http.get("/api/autologin", () => HttpResponse.json(
      { error: { code: "autologin_not_configured", message: "Autologin connector is not configured" } },
      { status: 503 },
    )));
    renderPage();
    expect(await screen.findByText("Autologin connector is not configured")).toBeInTheDocument();
  });

  it("submits an issued international number without a default country", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [account()] })),
      http.get("/api/autologin/7/screen", () => HttpResponse.json({ error: { message: "No window" } }, { status: 404 })),
      http.post("/api/autologin/7/phone", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({ ok: true });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    const input = await screen.findByLabelText("Phone number with international country code");
    await user.type(input, "+26771234567");
    await user.click(screen.getByRole("button", { name: "Submit number" }));

    await waitFor(() => expect(received).toEqual({ phone: "+26771234567" }));
  });

  it("deletes the selected account after confirmation", async () => {
    let deleted = false;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [account("failed")] })),
      http.get("/api/autologin/7/screen", () => HttpResponse.json({ error: { message: "No window" } }, { status: 404 })),
      http.delete("/api/autologin/7", () => {
        deleted = true;
        return HttpResponse.json({ ok: true });
      }),
    );
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Delete account" }));
    await waitFor(() => expect(deleted).toBe(true));
    expect(confirm).toHaveBeenCalledOnce();
    confirm.mockRestore();
  });

  it("clicks the screenshot at scaled browser coordinates", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [account("need_help")] })),
      http.get("/api/autologin/7/screen", () => HttpResponse.json({
        jpegB64: "AAAA",
        w: 960,
        screenW: 1280,
        screenH: 800,
        state: "need_help",
        step: "captcha",
        urlHost: "auth.openai.com",
        ts: 1,
      })),
      http.post("/api/autologin/7/input", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({ ok: true });
      }),
    );
    renderPage();
    const button = await screen.findByRole("button", { name: "Click the browser screen" });
    button.getBoundingClientRect = () => ({ left: 0, top: 0, width: 960, height: 600 }) as DOMRect;
    fireEvent.click(button, { clientX: 160, clientY: 252 });
    await waitFor(() => expect(received).toEqual({ kind: "click", x: 213, y: 336 }));
  });

  it("saves the YesCaptcha key without displaying the stored value", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.put("/api/autologin/settings", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({
          provider: "cdkfast",
          onlinesimKeySet: false,
          onlinesimCountry: "27",
          yescaptchaKeySet: true,
          links: { free: 0, used: 0, in_use: 0 },
        });
      }),
    );
    const user = userEvent.setup();
    renderPage();
    const input = await screen.findByLabelText(/YesCaptcha API key/);
    await user.type(input, "new-captcha-secret");
    await user.click(screen.getByRole("button", { name: "Save provider settings" }));
    await waitFor(() => expect(received).toMatchObject({ yescaptchaKey: "new-captcha-secret" }));
    expect(input).toHaveValue("");
  });

  it("names the active sign-in and its queue position in the overview", async () => {
    server.use(http.get("/api/autologin/5/screen", () => HttpResponse.json({ error: { message: "No window" } }, { status: 404 })));
    server.use(http.get("/api/autologin", () => HttpResponse.json({
      accounts: [
        {
          n: 5,
          label: "acc5",
          email: "a5@example.com",
          state: "active",
          auto: { state: "auto_login", step: "signin", failures: 0, halt: false, window: true, error: null },
          queue: { pos: 1, total: 3 },
        },
        {
          n: 3,
          label: "acc3",
          email: "a3@example.com",
          state: "active",
          auto: { state: "idle", step: null, failures: 0, halt: false, window: false, error: null },
          queue: { pos: 2, total: 3 },
        },
      ],
    })));
    renderPage();

    const overview = await screen.findByText(/Now signing in: acc5 · a5@example\.com/);
    expect(overview).toHaveTextContent("Queue position 1 of 3");
  });

  it("points at the first queued account when nothing is signing in", async () => {
    server.use(http.get("/api/autologin", () => HttpResponse.json({
      accounts: [
        {
          n: 3,
          label: "acc3",
          email: "a3@example.com",
          state: "active",
          auto: { state: "idle", step: null, failures: 0, halt: false, window: false, error: null },
          queue: { pos: 2, total: 4 },
        },
        {
          n: 1,
          label: "acc1",
          email: "a1@example.com",
          state: "active",
          auto: { state: "idle", step: null, failures: 0, halt: false, window: false, error: null },
          queue: { pos: 1, total: 4 },
        },
      ],
    })));
    renderPage();

    const overview = await screen.findByText(/Nothing is signing in right now\. First in queue: acc1/);
    expect(overview).toHaveTextContent("position 1 of 4");
  });

  it("filters the account list by the overview chips", async () => {
    server.use(http.get("/api/autologin/5/screen", () => HttpResponse.json({
      jpegB64: "AAAA", w: 960, screenW: 1280, screenH: 800, state: "auto_login", ts: 1,
    })));
    server.use(http.get("/api/autologin", () => HttpResponse.json({
      accounts: [
        {
          n: 1,
          label: "acc1",
          email: "a1@example.com",
          state: "active",
          auto: { state: "need_phone", step: "phone", failures: 0, halt: false, window: false, error: null },
        },
        {
          n: 2,
          label: "acc2",
          email: "a2@example.com",
          state: "failed",
          error: "Wrong password",
          auto: { state: "failed", step: null, failures: 2, halt: true, window: false, error: "Wrong password" },
        },
        {
          n: 3,
          label: "acc3",
          email: "a3@example.com",
          state: "active",
          auto: { state: "idle", step: null, failures: 0, halt: false, window: false, error: null },
          queue: { pos: 2, total: 3 },
        },
        {
          n: 4,
          label: "acc4",
          email: "a4@example.com",
          state: "done",
          auto: { state: "idle", step: null, failures: 0, halt: false, window: false, error: null },
        },
        {
          n: 5,
          label: "acc5",
          email: "a5@example.com",
          state: "active",
          auto: { state: "auto_login", step: "signin", failures: 0, halt: false, window: true, error: null },
          queue: { pos: 1, total: 3 },
        },
      ],
    })));
    const user = userEvent.setup();
    renderPage();

    await screen.findByRole("button", { name: /^acc1/ });
    await user.click(screen.getByRole("button", { name: "Queued · 1" }));
    expect(screen.getByRole("button", { name: /^acc3/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^acc1/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Errors · 1" }));
    expect(screen.getByRole("button", { name: /^acc2/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^acc3/ })).not.toBeInTheDocument();
    expect(screen.getByText("Account acc2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^acc2/ })).toHaveTextContent("Wrong password");
    expect(screen.getAllByText("Wrong password")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Retry sign-in" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "All · 5" }));
    expect(screen.getByRole("button", { name: /^acc1/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^acc5/ })).toBeInTheDocument();
  });

  it.each(SUPPORTED_LANGUAGES)("has translated stop reasons for %s", (locale) => {
    const translations = i18n.getResourceBundle(locale, "translation");
    for (const reason of STOP_REASONS) expect(translations[`autologin.stop.${reason}`]).toEqual(expect.any(String));
  });

  it("explains stopped attempts, separates historical failures and never treats an old onboarding as success", async () => {
    await i18n.changeLanguage("ru");
    const accounts = [
      { n: 1, poolStatus: "reauth_required", state: "active", stopReason: "email_code",
        auto: { state: "parked", step: "email_code", halt: true } },
      { n: 2, poolStatus: "reauth_required", state: "active", stopReason: "no_reason",
        auto: { state: "idle", halt: true } },
      { n: 3, poolStatus: "active", state: "active", stopReason: "account_blocked",
        auto: { state: "failed", step: "account_blocked", halt: true } },
      { n: 4, poolStatus: "reauth_required", state: "active", auto: { state: "idle", attemptActive: true, halt: true } },
      { n: 5, poolStatus: "reauth_required", state: "not_logged_in", stopReason: "account_blocked",
        auto: { state: "failed", step: "account_blocked", halt: true } },
    ];
    server.use(http.get("/api/autologin", () => HttpResponse.json({ accounts, poolReauthCount: 6 })));
    renderPage();
    const row = (n: number) => screen.getByRole("button", { name: new RegExp(`^acc${n}\\b`) });
    await screen.findByText("Учётка acc4");
    expect(row(4)).toHaveTextContent("Выполняется вход");
    expect(row(4)).not.toHaveTextContent("Причина");
    expect(row(3)).toHaveTextContent("Учётка активна. Прошлая попытка");
    fireEvent.click(screen.getByText("Остановлены при повторном входе · 3"));
    expect(screen.queryByText("acc3")).not.toBeInTheDocument();
    expect(screen.queryByText("acc4")).not.toBeInTheDocument();
    expect(screen.getAllByText("Провайдер запросил код из письма")).toHaveLength(2);
    fireEvent.click(row(2));
    expect(row(2)).not.toHaveTextContent("Работает");
    expect(screen.getAllByText("Повторы отключены. Причина прошлой попытки не сохранена.")).toHaveLength(2);
    fireEvent.click(row(5));
    expect(screen.getAllByText("Провайдер сообщил о блокировке учётки")).toHaveLength(2);
    fireEvent.click(screen.getByText("Все · 5"));
    expect(row(3)).toBeInTheDocument();
  });

  it("uses known legacy steps, limits and saved errors without fabricating a diagnosis", async () => {
    const accounts = [
      { n: 1, state: "active", auto: { state: "parked", step: "email_code", halt: true } },
      { n: 2, state: "not_logged_in", auto: { state: "failed", step: "future_step", failures: 3, halt: true } },
      { n: 3, state: "not_logged_in", auto: { state: "failed", step: "bad_totp", halt: true, error: "Code expired" } },
      { n: 4, state: "done", auto: { state: "done", step: "email_code" } },
    ];
    server.use(http.get("/api/autologin", () => HttpResponse.json({ accounts })));
    renderPage();
    await screen.findByText("Account acc1");
    expect(screen.getAllByText("Email verification required")).toHaveLength(2);
    expect(screen.getByText("Retry limit reached")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^acc3/ })).toHaveTextContent("Authenticator code rejected");
    expect(screen.getByRole("button", { name: /^acc3/ })).toHaveTextContent("Code expired");
    expect(screen.getByRole("button", { name: /^acc4/ })).toHaveTextContent("Signed in");
    expect(screen.queryByText("future_step")).not.toBeInTheDocument();
  });

  it("retries a failed account from its row action", async () => {
    let retried = false;
    const failedAccount = {
      n: 9,
      label: "acc9",
      email: "a9@example.com",
      state: "failed",
      error: "Wrong password",
      auto: { state: "failed", step: null, failures: 1, halt: true, window: false, error: "Wrong password" },
    };
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [failedAccount] })),
      http.get("/api/autologin/9/screen", () => HttpResponse.json({ error: { message: "No window" } }, { status: 404 })),
      http.post("/api/autologin/9/retry", () => {
        retried = true;
        return HttpResponse.json(failedAccount);
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await screen.findByRole("button", { name: "Retry sign-in" });
    await user.click(screen.getByRole("button", { name: "Retry sign-in" }));
    await waitFor(() => expect(retried).toBe(true));
  });

  it("stops the selected email wait before offering provider actions and keeps the group visible", async () => {
    const user = userEvent.setup();
    const onRecover = vi.fn();
    const cancel = vi.fn();
    const row = { ...account("need_help"), emailRecoveryAccountId: "pool-7" };
    row.auto.step = "email_code";
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [row], poolReauthCount: 1 })),
      http.post("/api/autologin/7/cancel", () => {
        cancel();
        Object.assign(row.auto, { state: "parked", window: false, halt: true });
        return HttpResponse.json(row);
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><AutologinPage embedded emailGroup onRecover={onRecover} /></QueryClientProvider>);
    const stop = await screen.findByRole("button", { name: "Stop waiting" });
    expect(screen.queryByRole("button", { name: "Remove from pool" })).not.toBeInTheDocument();
    await user.click(stop);
    expect(await screen.findByRole("button", { name: "Verify with OpenAI" })).toBeEnabled();
    expect(cancel).toHaveBeenCalledOnce();
    expect(onRecover).not.toHaveBeenCalled();
  });

  it("allows explicit selection only for inactive, uniquely linked email recoveries", async () => {
    useAuthStore.setState(admin);
    const user = userEvent.setup();
    const accounts = [1, 2, 3, 4, 5, 6].map((n) => ({
      n, state: "active", email: `test${n}@example.org`, poolStatus: n === 5 ? "active" : "reauth_required",
      auto: { state: "parked", step: "email_code", attemptActive: n === 3, halt: true },
      emailRecoveryAccountId: n === 4 ? null : `pool-${n}`,
    }));
    const writes: string[] = [];
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts, poolReauthCount: 5 })),
      http.delete("/api/accounts/:id", ({ request }) => {
        const url = new URL(request.url);
        writes.push(url.pathname + url.search);
        return HttpResponse.json({ status: "deleted" });
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><AutologinPage embedded emailGroup onRecover={vi.fn()} /></QueryClientProvider>);
    const selectAll = await screen.findByRole("button", { name: "Select eligible (3)" });
    expect(screen.getAllByRole("checkbox")).toHaveLength(3);
    expect(screen.queryByText("test5@example.org")).not.toBeInTheDocument();
    await user.click(selectAll);
    await user.click(screen.getByRole("checkbox", { name: "Select acc6 for pool removal" }));
    await user.click(screen.getByRole("button", { name: "Remove selected from pool (2)" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("test1@example.org");
    expect(dialog).toHaveTextContent("test2@example.org");
    expect(dialog).not.toHaveTextContent("test6@example.org");
    expect(writes).toEqual([]);
    await user.keyboard("{Escape}");
    expect(writes).toEqual([]);
    accounts[1].auto.attemptActive = true;
    await act(async () => { await client.invalidateQueries({ queryKey: ["autologin", "accounts"] }); });
    await screen.findByText("Remove selected from pool (1)");
    await user.click(screen.getByText("Clear selection"));
    expect(screen.queryByRole("checkbox", { checked: true })).not.toBeInTheDocument();
    expect(writes).toEqual([]);
  });

  it("partitions 224 records and protects a live email wait without a screen", async () => {
    await i18n.changeLanguage("ru");
    localStorage.setItem("codex-lb-autologin-account", "1");
    const accounts = Array.from({ length: 224 }, (_, i) => {
      const n = i + 1;
      const state = n <= 154 ? "done" : n <= 169 ? "failed" : n <= 221 ? "parked" : n === 222 ? "need_help" : "idle";
      return {
        n, email: `test${n}@example.org`, state,
        auto: { state, attemptActive: n === 222, window: false, halt: n > 154 && n <= 221,
          step: n >= 219 && n <= 222 ? "email_code" : null },
        emailRecoveryAccountId: n >= 220 && n <= 222 ? `pool-${n}` : null,
      };
    });
    const onRecover = vi.fn();
    const screenRead = vi.fn();
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts, poolReauthCount: 14 })),
      http.get("/api/autologin/settings", () => HttpResponse.json({
        provider: "manual", onlinesimKeySet: false, onlinesimCountry: "27", links: {},
      })),
      http.get("/api/autologin/:n/screen", () => { screenRead(); return HttpResponse.error(); }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><AutologinPage embedded onRecover={onRecover} /></QueryClientProvider>);
    await screen.findByText("Все · 224");
    expect(screen.getByText(/Сейчас выполняется: acc222/)).toBeInTheDocument();
    expect(screen.getByText("Учётка acc222")).toBeInTheDocument();
    expect(screen.getByText(/нужен повторный вход — 14 · нужен код из письма — 3 \(из них остановлено — 2\)/)).toBeInTheDocument();
    expect(screen.getByText("Остановлено среди всех записей автовхода: 67")).toBeInTheDocument();
    for (const label of ["Выполняется · 1", "Требуют действия · 52", "Ошибки · 15", "Завершены · 154", "Без задания · 2"]) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.queryByText("Начать / продолжить")).not.toBeInTheDocument();
    expect(screen.queryByText("Удалить учётку")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Код из письма · 3"));
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.queryByText("test219@example.org")).not.toBeInTheDocument();
    expect(screen.getAllByText("Убрать из пула")).toHaveLength(2);
    expect(screen.getAllByText("Подтвердить в OpenAI")).toHaveLength(2);
    expect(screen.getByText("Остановить ожидание")).toBeInTheDocument();
    fireEvent.click(screen.getByText("К очереди автовхода"));
    fireEvent.click(screen.getByText("Без задания · 2"));
    expect(screen.getByText("Учётка acc223")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^acc/ })).toHaveLength(2);
    fireEvent.click(screen.getByText("acc224"));
    expect(screen.getByText("Учётка acc224")).toBeInTheDocument();
    fireEvent.click(screen.getByText("В очереди · 0"));
    expect(screen.queryByText(/^Учётка acc/)).not.toBeInTheDocument();
    expect(screen.queryByText("Удалить учётку")).not.toBeInTheDocument();
    expect(onRecover).not.toHaveBeenCalled();
    expect(screenRead).not.toHaveBeenCalled();
  });

  it("does not name a stopped row as first in queue or copy input to another row", async () => {
    localStorage.setItem("codex-lb-autologin-account", "2");
    const accounts = ["parked", "idle", "idle", "need_phone", "need_phone"].map((state, index) => ({
      n: index + 1, state, auto: { state, window: false },
      queue: index < 3 ? { pos: [1, 3, 2][index], total: 3 } : null,
    }));
    server.use(http.get("/api/autologin", () => HttpResponse.json({ accounts })));
    renderPage();
    await screen.findByText("Queued · 2");
    expect(screen.getByText(/First in queue: acc3/)).toBeInTheDocument();
    expect(screen.getByText("Account acc3")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Queued · 2"));
    expect(screen.getByText("Account acc3")).toBeInTheDocument();
    fireEvent.click(screen.getByText("All · 5"));
    fireEvent.click(screen.getByText("acc4"));
    const field = () => screen.getByLabelText("Phone number with international country code");
    fireEvent.change(field(), { target: { value: "sample" } });
    fireEvent.click(screen.getByText("acc5"));
    expect(field()).toHaveValue("");
  });

  it("drops the last screen and its click target when a window closes", async () => {
    const row = account("need_help");
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [row] })),
      http.get("/api/autologin/7/screen", () => HttpResponse.json({
        jpegB64: "AAAA", w: 960, screenW: 1280, screenH: 800, state: "need_help", ts: 1,
      })),
      http.get("/api/autologin/settings", () => HttpResponse.json({
        provider: "manual", onlinesimKeySet: false, onlinesimCountry: "27", links: {},
      })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><AutologinPage /></QueryClientProvider>);
    await screen.findByRole("button", { name: "Click the browser screen" });
    Object.assign(row.auto, { state: "parked", window: false, halt: true });
    await act(async () => { await client.invalidateQueries({ queryKey: ["autologin", "accounts"] }); });
    await screen.findByText("Needs action · 1");
    expect(screen.queryByRole("button", { name: "Click the browser screen" })).not.toBeInTheDocument();
  });

  it("shows pool reauth and halted email-code counts separately", async () => {
    server.use(http.get("/api/autologin", () => HttpResponse.json({
      accounts: [
        {
          n: 1,
          label: "reauth@example.com",
          email: "reauth@example.com",
          state: "reauth_required",
          auto: { state: "parked", step: "email_code", failures: 0, halt: true, window: false, error: null },
        },
        {
          n: 2,
          label: "failed@example.com",
          email: "failed@example.com",
          state: "active",
          auto: { state: "failed", step: "browser", failures: 1, halt: true, window: false, error: "BrowserControlError" },
        },
      ],
    })));

    renderPage();

    expect(await screen.findByText("Pool: reauth 1 · email-code halted 1 · total halted 2")).toBeInTheDocument();
  });

});
