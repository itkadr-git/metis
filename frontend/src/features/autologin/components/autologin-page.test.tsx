import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AutologinPage } from "@/features/autologin/components/autologin-page";
import { decodeSeparator } from "@/features/autologin/utils";
import i18n from "@/i18n";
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

    const batch = screen.getByRole("textbox", { name: "Account batch" });
    expect(screen.getByRole("combobox", { name: "Sign-in provider" })).toHaveValue("openai");
    expect(batch).toHaveAttribute("placeholder", "email:password:TOTP secret, one account per line by default");
    await user.type(batch, "user@example.com::password##JBSWY3DPEHPK3PXP");
    await user.type(screen.getByLabelText("Between records"), "\\n");
    await user.type(screen.getByLabelText("Email → password"), "::");
    await user.type(screen.getByLabelText("Password → TOTP"), "##");
    await user.click(screen.getByRole("switch", { name: "Keep browser profiles for this batch" }));
    await user.click(screen.getByRole("button", { name: "Add to sign-in queue" }));

    await waitFor(() => expect(received).toEqual({
      provider: "openai",
      text: "user@example.com::password##JBSWY3DPEHPK3PXP",
      recordSeparator: "\n",
      emailPasswordSeparator: "::",
      passwordTotpSeparator: "##",
      keepProfiles: true,
    }));
    expect(localStorage.getItem("codex-lb-autologin-account")).toBe("7");
    expect(JSON.stringify(localStorage)).not.toContain("JBSWY3DPEHPK3PXP");
    expect(JSON.stringify(localStorage)).not.toContain("password##");
  });

  it("submits a Copilot batch without a TOTP secret", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({ created: 1, queuedLogin: 1, items: [{ line: 1, n: 7, result: "created" }] });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    const provider = screen.getByRole("combobox", { name: "Sign-in provider" });
    await user.selectOptions(provider, screen.getByRole("option", { name: "GitHub Copilot" }));
    const batch = screen.getByRole("textbox", { name: "Account batch" });
    expect(batch).toHaveAccessibleDescription("Use email:password or email:password:TOTP secret, one account per line by default.");
    await user.type(batch, "copilot@example.com:fixture-password");
    await user.click(screen.getByRole("button", { name: "Add to sign-in queue" }));

    await waitFor(() => expect(received).toEqual({
      provider: "github_copilot",
      text: "copilot@example.com:fixture-password",
      keepProfiles: false,
    }));
  });

  it("renders the Russian provider label and Copilot format hint", async () => {
    server.use(http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })));
    const user = userEvent.setup();
    await i18n.changeLanguage("ru");
    const { unmount } = renderPage();

    try {
      const provider = screen.getByRole("combobox", { name: "Провайдер входа" });
      expect(screen.getByRole("option", { name: "ChatGPT", selected: true })).toBeInTheDocument();
      await user.selectOptions(provider, screen.getByRole("option", { name: "GitHub Copilot" }));
      expect(screen.getByRole("textbox", { name: "Партия учёток" })).toHaveAccessibleDescription(
        "Формат: почта:пароль или почта:пароль:секрет TOTP. По умолчанию одна учётка на строку.",
      );
      expect(screen.getByRole("button", { name: "Добавить в очередь входа" })).toBeInTheDocument();
    } finally {
      unmount();
      await i18n.changeLanguage("en");
    }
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

    await user.selectOptions(screen.getByRole("combobox", { name: "Sign-in provider" }), "grok");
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

  it("imports Cursor credentials through the same automatic sign-in queue", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({
          created: 1,
          queuedLogin: 1,
          items: [{ line: 1, n: 9, result: "created" }],
          queue: { length: 1 },
        });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.selectOptions(screen.getByRole("combobox", { name: "Sign-in provider" }), "cursor");
    await user.type(screen.getByLabelText("Account batch"), "cursor@example.com:password");
    await user.click(screen.getByRole("button", { name: "Add to sign-in queue" }));

    await waitFor(() => expect(received).toEqual({
      text: "cursor@example.com:password",
      provider: "cursor",
      keepProfiles: false,
    }));
  });

  it("imports Gemini credentials through the automatic sign-in queue", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({
          created: 1,
          queuedLogin: 1,
          items: [{ line: 1, n: 10, result: "created" }],
          queue: { length: 1 },
        });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.selectOptions(screen.getByRole("combobox", { name: "Sign-in provider" }), "gemini");
    await user.type(screen.getByLabelText("Account batch"), "gemini@example.com:password");
    await user.click(screen.getByRole("button", { name: "Add to sign-in queue" }));

    await waitFor(() => expect(received).toEqual({
      text: "gemini@example.com:password",
      provider: "gemini",
      keepProfiles: false,
    }));
  });

  it("imports Antigravity credentials through the automatic sign-in queue", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.post("/api/autologin/import", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({
          created: 1,
          queuedLogin: 1,
          items: [{ line: 1, n: 11, result: "created" }],
          queue: { length: 1 },
        });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.selectOptions(screen.getByRole("combobox", { name: "Sign-in provider" }), "antigravity");
    await user.type(screen.getByLabelText("Account batch"), "antigravity@example.com:password");
    await user.click(screen.getByRole("button", { name: "Add to sign-in queue" }));

    await waitFor(() => expect(received).toEqual({
      text: "antigravity@example.com:password",
      provider: "antigravity",
      keepProfiles: false,
    }));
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

  it("shows the selected account provider", async () => {
    server.use(http.get("/api/autologin", () => HttpResponse.json({
      accounts: [{ ...account("failed"), provider: "cursor" }],
    })));
    renderPage();
    expect(await screen.findByText("Cursor")).toBeInTheDocument();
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
});
