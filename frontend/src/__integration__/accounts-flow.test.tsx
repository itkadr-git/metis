import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { server } from "@/test/mocks/server";
import { createDefaultAccounts, createProviderAccount } from "@/test/mocks/factories";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import App from "@/App";
import { renderWithProviders } from "@/test/utils";

describe("accounts flow integration", () => {
  it("opens a saved provider URL, keeps counts across search and restores the Codex selection", async () => {
    const user = userEvent.setup({ delay: null });
    const credits: string[] = [];
    const reads: string[] = [];
    const accounts = createDefaultAccounts();
    server.use(
      http.get("/api/accounts", () => HttpResponse.json({ accounts })),
      http.get("/api/provider-accounts", ({ request }) => {
        reads.push(new URL(request.url).search);
        return HttpResponse.json({ accounts: [createProviderAccount()] });
      }),
      http.get("/api/accounts/:accountId/usage-reset-credits", ({ params }) => {
        credits.push(String(params.accountId));
        return HttpResponse.json({ accountId: params.accountId, rateLimitResetCredits: { availableCount: 1 } });
      }),
    );
    window.history.pushState({}, "", "/accounts?provider=gemini&selected=acc_secondary&keep=1");
    renderWithProviders(<App />);
    const group = within(await screen.findByRole("group", { name: "Account providers" }));
    await waitFor(() => expect(group.getByTestId("provider-tab-all")).toHaveTextContent(String(accounts.length + 1)));
    expect(group.getByTestId("provider-tab-gemini")).toHaveAttribute("aria-pressed", "true");
    expect(group.getByTestId("provider-tab-gemini")).toHaveTextContent("0");
    expect(screen.getByText("No saved accounts for Gemini")).toBeVisible();
    expect(screen.getByText("Adding Gemini accounts is unavailable here.")).toBeVisible();
    expect(screen.queryByTestId("provider-accounts-add")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-accounts-grok-device")).not.toBeInTheDocument();
    expect(screen.queryByTestId("accounts-layout")).not.toBeInTheDocument();
    await user.click(group.getByTestId("provider-tab-grok"));
    expect(screen.getByText("grok-acct-1")).toBeInTheDocument();
    expect(new URLSearchParams(location.search).get("provider")).toBe("grok");
    const search = screen.getByPlaceholderText("Search accounts...");
    await user.type(search, "NOT-FOUND");
    expect(screen.queryByTestId("provider-account-row")).not.toBeInTheDocument();
    expect(screen.getByText("Found 0 of 1")).toBeVisible();
    expect(group.getByTestId("provider-tab-grok")).toHaveTextContent("1");
    expect(location.search).not.toContain("NOT-FOUND");
    await user.clear(search);
    expect(credits).toEqual([]);
    await user.click(group.getByTestId("provider-tab-all"));
    expect(new URLSearchParams(location.search).get("provider")).toBeNull();
    expect(new URLSearchParams(location.search).get("keep")).toBe("1");
    expect(new URLSearchParams(location.search).get("selected")).toBe("acc_secondary");
    await waitFor(() => expect(credits).toEqual(["acc_secondary"]));
    await user.type(search, "primary@");
    const list = within(screen.getByTestId("account-list-scroll-region"));
    expect(list.getByText("primary@example.com")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "primary@example.com" })).not.toBeInTheDocument();
    expect(credits).toEqual(["acc_secondary"]);
    await user.click(list.getByText("primary@example.com"));
    await waitFor(() => expect(credits).toEqual(["acc_secondary", "acc_primary"]));
    await user.clear(search);
    await user.type(search, "GROK@EXAMPLE");
    expect(screen.getByText("grok-acct-1")).toBeVisible();
    expect(screen.queryByText("secondary@example.com")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByTestId("accounts-layout")).toBeInTheDocument();
    expect(reads).toEqual([""]);
  });

  it("opens the exact issue group without selecting a record or starting an account request", async () => {
    const user = userEvent.setup({ delay: null });
    const actions: string[] = [];
    const accounts = createDefaultAccounts();
    Object.assign(accounts[1]!, { status: "reauth_required", subscriptionExpiresOn: "2020-01-01" });
    server.use(
      http.get("/api/accounts", () => HttpResponse.json({ accounts })),
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [
        createProviderAccount({ state: "active", sourceSetup: {
          status: "reauth_required", sourceId: null, models: [], lastSuccessAt: null,
        } }),
      ] })),
      http.get("/api/accounts/:accountId/usage-reset-credits", ({ params }) => {
        actions.push(String(params.accountId));
        return HttpResponse.json({ accountId: params.accountId, rateLimitResetCredits: { availableCount: 0 } });
      }),
    );
    window.history.pushState({}, "", "/accounts?provider=codex&issue=reauth&keep=1");
    renderWithProviders(<App />);
    expect(await screen.findByText("secondary@example.com")).toBeVisible();
    expect(screen.queryByText("primary@example.com")).not.toBeInTheDocument();
    expect(screen.queryByTestId("provider-account-row")).not.toBeInTheDocument();
    expect(screen.getByTestId("account-issue-attention")).toHaveTextContent("1");
    expect(screen.getByTestId("account-issue-expired")).toHaveTextContent("1");
    const search = screen.getByPlaceholderText("Search accounts...");
    await user.click(screen.getByRole("button", { name: "Select filtered" }));
    expect(screen.getByRole("button", { name: "Review removal (1)" })).toBeEnabled();
    await user.type(search, "secondary");
    await user.click(screen.getByTestId("account-issue-expired"));
    expect(search).toHaveValue("");
    expect(screen.getByRole("button", { name: "Review removal (0)" })).toBeDisabled();
    expect(new URLSearchParams(location.search).get("issue")).toBe("expired");
    expect(new URLSearchParams(location.search).get("keep")).toBe("1");
    expect(actions).toEqual([]);
    await user.click(screen.getByTestId("provider-tab-grok"));
    expect(new URLSearchParams(location.search).has("issue")).toBe(false);
    await user.click(screen.getByTestId("account-issue-reauth"));
    expect(screen.getByTestId("provider-account-row")).toHaveTextContent("grok-acct-1");
    expect(screen.queryByTestId("account-issue-source")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(actions).toEqual([]);
  });

  it("redirects the legacy autologin URL to the Accounts console", async () => {
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.get("/api/autologin/settings", () => HttpResponse.json({
        provider: "cdkfast",
        onlinesimKeySet: false,
        onlinesimCountry: "27",
        links: { free: 0, used: 0, in_use: 0 },
      })),
    );
    window.history.pushState({}, "", "/autologin");
    renderWithProviders(<App />);

    expect(await screen.findByRole("heading", { name: "Accounts" })).toBeInTheDocument();
    expect(await screen.findByRole("dialog", { name: "Automatic sign-in" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/accounts");
    expect(new URLSearchParams(window.location.search).get("autologin")).toBe("1");
  });

  it.each([
    ["/accounts?autologin=1&group=email", "No accounts currently need email verification."],
    ["/accounts?autologin=1", "No accounts in the connector."],
  ])("defers usage reset credits until the dialog closes on %s", async (url, emptyMessage) => {
    const user = userEvent.setup({ delay: null });
    const resetCreditRequests: string[] = [];
    server.use(
      http.get("/api/autologin", () => HttpResponse.json({ accounts: [] })),
      http.get("/api/autologin/settings", () => HttpResponse.json({
        provider: "cdkfast",
        onlinesimKeySet: false,
        onlinesimCountry: "27",
        links: { free: 0, used: 0, in_use: 0 },
      })),
      http.get("/api/accounts/:accountId/usage-reset-credits", ({ params }) => {
        const accountId = String(params.accountId);
        resetCreditRequests.push(accountId);
        return HttpResponse.json({ accountId, rateLimitResetCredits: { availableCount: 3 } });
      }),
    );
    window.history.pushState({}, "", url);
    renderWithProviders(<App />);

    const dialog = await screen.findByRole("dialog", { name: "Automatic sign-in" });
    await within(dialog).findByText(emptyMessage);
    await screen.findByText("secondary@example.com");
    expect(resetCreditRequests).toEqual([]);

    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Automatic sign-in" })).not.toBeInTheDocument();
    expect(await screen.findByText("3 available")).toBeInTheDocument();
    expect(resetCreditRequests).toEqual(["acc_primary"]);
  });

  it("saves subscription metadata and reloads the matching seller link", async () => {
    const accounts = createDefaultAccounts();
    server.use(
      http.get("/api/accounts", () => HttpResponse.json({ accounts })),
      http.put("/api/accounts/:id/subscription", async ({ params, request }) => {
        const payload = await request.json() as { subscriptionExpiresOn: string | null; sellerUrl: string | null };
        const account = accounts.find((a) => a.accountId === params.id)!;
        Object.assign(account, payload);
        return HttpResponse.json({ accountId: account.accountId, ...payload });
      }),
    );
    window.history.pushState({}, "", "/accounts");
    const view = renderWithProviders(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Subscription" }));
    fireEvent.change(screen.getByLabelText("Valid through"), { target: { value: "2026-12-15" } });
    await userEvent.type(screen.getByLabelText("Seller cabinet URL"), "https://example.com/cabinet/primary");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findAllByRole("link", { name: "Open seller cabinet" })).toHaveLength(2);
    view.unmount();
    renderWithProviders(<App />);
    const links = await screen.findAllByRole("link", { name: "Open seller cabinet" });
    expect(links[0]).toHaveAttribute("href", "https://example.com/cabinet/primary");
    expect(accounts[1].sellerUrl).toBeUndefined();
  });
  it("supports account selection and pause/resume actions", async () => {
    const user = userEvent.setup({ delay: null });

    window.history.pushState({}, "", "/accounts");
    renderWithProviders(<App />);

    expect(await screen.findByRole("heading", { name: "Accounts" })).toBeInTheDocument();
    expect((await screen.findAllByText("primary@example.com")).length).toBeGreaterThan(0);
    expect(screen.getByText("secondary@example.com")).toBeInTheDocument();

    await user.click(screen.getByText("secondary@example.com"));
    expect(await screen.findByText("Token Status")).toBeInTheDocument();

    const resumeButton = screen.queryByRole("button", { name: "Resume" });
    if (resumeButton) {
      await user.click(resumeButton);
      await waitFor(() => {
        expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();
      });
    } else {
      await user.click(screen.getByRole("button", { name: "Pause" }));
      await waitFor(() => {
        expect(screen.getByRole("button", { name: "Resume" })).toBeInTheDocument();
      });
    }
  });

  it("lets operators set, search, and clear an account alias", async () => {
    const user = userEvent.setup({ delay: null });

    window.history.pushState({}, "", "/accounts");
    renderWithProviders(<App />);

    expect(await screen.findByRole("heading", { name: "Accounts" })).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Edit alias" }));
    const aliasInput = await screen.findByLabelText("Account alias");
    await user.clear(aliasInput);
    await user.type(aliasInput, "Personal Plus");
    await user.click(screen.getByRole("button", { name: "Save alias" }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Personal Plus" })).toBeInTheDocument();
    });

    await user.type(screen.getByPlaceholderText("Search accounts..."), "personal");
    expect(screen.getAllByText("Personal Plus").length).toBeGreaterThan(0);
    expect(screen.queryByText("secondary@example.com")).not.toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "Edit alias" }));
    const aliasInputToClear = await screen.findByLabelText("Account alias");
    await user.clear(aliasInputToClear);
    await user.click(screen.getByRole("button", { name: "Save alias" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "primary@example.com" })).toBeInTheDocument();
    });
    expect(screen.getByPlaceholderText("Search accounts...")).toHaveValue("");
  });
});
