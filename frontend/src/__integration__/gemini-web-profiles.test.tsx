import { onlineManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "@/App";
import { installAccessCacheEviction } from "@/features/auth/access-cache-eviction";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import i18n from "@/i18n";
import { ADMIN_PERMISSIONS, createDashboardAuthSession, createProviderAccount, createSessionUser } from "@/test/mocks/factories";
import { server } from "@/test/mocks/server";
import { renderWithProviders } from "@/test/utils";

const path = "/api/provider-accounts/gemini-web-profiles";
const profiles = Array.from({ length: 52 }, (_, index) => ({
  number: index + 1,
  email: `member.${index + 1}+web@example.org`,
  importedAt: "2027-01-02T00:00:00Z",
  status: "unverified",
}));
const tab = "/accounts?provider=gemini";
const profileRows = () => screen.queryAllByTestId("gemini-web-profile");
let unsubscribe: (() => void) | undefined;

function mount(url = tab) {
  window.history.pushState({}, "", url);
  const view = renderWithProviders(<App />);
  unsubscribe = installAccessCacheEviction(view.queryClient);
  return view;
}

beforeEach(async () => {
  await i18n.changeLanguage("ru");
  server.use(
    http.get("/api/dashboard-auth/session", () => HttpResponse.json(createDashboardAuthSession({ user: createSessionUser() }))),
    http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [] })),
  );
});

afterEach(async () => {
  unsubscribe?.();
  unsubscribe = undefined;
  await act(async () => {
    useAuthStore.setState({ user: null, permissions: ADMIN_PERMISSIONS });
    await i18n.changeLanguage("en");
  });
});

describe("local Gemini Web inventory", () => {
  it("shows local records with a separate count, searches across pages and keeps the address out of navigation", async () => {
    const user = userEvent.setup({ delay: null });
    const reads: string[] = [];
    server.use(http.get(path, ({ request }) => {
      reads.push(new URL(request.url).search);
      return HttpResponse.json({ profiles });
    }));
    mount("/accounts?provider=grok");
    await screen.findByTestId("provider-tab-gemini");
    expect(reads).toEqual([]);
    await user.click(screen.getByTestId("provider-tab-gemini"));
    const section = within(await screen.findByTestId("gemini-web-inventory"));
    expect(await section.findByText(profiles[0]!.email)).toBeVisible();
    expect(section.getByTestId("gemini-web-total")).toHaveTextContent("52");
    expect(screen.getByTestId("provider-tab-gemini")).toHaveTextContent("Gemini Web");
    expect(screen.getByTestId("provider-tab-gemini")).toHaveTextContent("API 0");
    expect(screen.getByText("Сохранённых записей Gemini API пока нет")).toBeVisible();
    expect(screen.getByTestId("account-issue-attention")).toHaveTextContent("0");
    expect(profileRows()).toHaveLength(10);
    expect(within(profileRows()[0]!).getByText("Вход не проверен")).toBeVisible();
    for (let i = 0; i < 5; i++) await user.click(section.getByRole("button", { name: "Следующая страница" }));
    expect(profileRows()).toHaveLength(2);
    expect(section.getByText(profiles[51]!.email)).toBeVisible();
    const search = screen.getByRole("textbox", { name: "Поиск по номеру профиля, почте или ID" });
    fireEvent.change(search, { target: { value: "2" } });
    expect(profileRows()).toHaveLength(1);
    expect(section.getByText(profiles[1]!.email)).toBeVisible();
    fireEvent.change(search, { target: { value: "#17" } });
    expect(profileRows()).toHaveLength(1);
    expect(section.getByText(profiles[16]!.email)).toBeVisible();
    fireEvent.change(search, { target: { value: "MEMBER.42+WEB" } });
    expect(section.getByText(profiles[41]!.email)).toBeVisible();
    expect(location.search).toBe("?provider=gemini");
    expect(JSON.stringify(localStorage)).not.toContain("MEMBER.42");
    fireEvent.change(search, { target: { value: "not-found" } });
    expect(profileRows()).toHaveLength(0);
    expect(section.getByText("Подходящих веб-профилей нет")).toBeVisible();
    expect(section.getByTestId("gemini-web-total")).toHaveTextContent("52");
    await user.click(screen.getByRole("button", { name: "Очистить поиск" }));
    expect(section.getByText(profiles[0]!.email)).toBeVisible();
    expect(reads).toEqual([""]);
    await user.click(screen.getByTestId("provider-tab-cursor"));
    expect(screen.queryByTestId("gemini-web-inventory")).toBeNull();
    expect(reads).toEqual([""]);
  });

  it.each(["denied", "malformed", "duplicate", "network"])("drops previous rows on %s and recovers to an empty list", async (failure) => {
    let calls = 0;
    server.use(http.get(path, () => {
      calls++;
      if (calls === 1) return HttpResponse.json({ profiles: profiles.slice(0, 1) });
      if (calls > 2) return HttpResponse.json({ profiles: [] });
      if (failure === "network") return HttpResponse.error();
      if (failure === "denied") return HttpResponse.json({ error: { code: "forbidden", message: "private-marker" } }, { status: 403 });
      if (failure === "duplicate") return HttpResponse.json({ profiles: [profiles[0], profiles[0]] });
      return HttpResponse.json({ profiles: [{ ...profiles[0], status: "active" }] });
    }));
    mount();
    const section = within(await screen.findByTestId("gemini-web-inventory"));
    await section.findByText(profiles[0]!.email);
    if (failure === "network") onlineManager.setOnline(false);
    try {
      fireEvent.click(section.getByRole("button", { name: "Обновить список" }));
      await section.findByRole("alert");
    } finally {
      onlineManager.setOnline(true);
    }
    expect(profileRows()).toHaveLength(0);
    expect(section.getByTestId("gemini-web-total")).toHaveTextContent("—");
    expect(screen.queryByText(/private-marker/)).toBeNull();
    expect(calls).toBe(2);
    fireEvent.click(section.getByRole("button", { name: "Повторить" }));
    await section.findByText("Веб-профилей в Metis пока нет");
    expect(section.getByTestId("gemini-web-total")).toHaveTextContent("0");
    expect(calls).toBe(3);
  });

  it("keeps an API account with the same address separate from the web profile", async () => {
    const email = profiles[1]!.email;
    const account = createProviderAccount({ provider: "gemini", accountKey: "gemini-test", displayName: "API", email });
    server.use(
      http.get(path, () => HttpResponse.json({ profiles })),
      http.get("/api/provider-accounts", () => HttpResponse.json({ accounts: [account] })),
    );
    mount();
    const web = within(await screen.findByTestId("gemini-web-inventory"));
    expect(await web.findByText(email)).toBeVisible();
    const api = within(await screen.findByTestId("provider-account-row"));
    expect(api.getByText(email)).toBeVisible();
    expect(screen.getByTestId("provider-tab-gemini")).toHaveTextContent("API 1");
    expect(web.getByTestId("gemini-web-total")).toHaveTextContent("52");
    expect(web.queryByRole("button", { name: /Удалить/ })).toBeNull();
    expect(api.queryByText("Вход не проверен")).toBeNull();
  });

  it("keeps web profiles readable on an independent API inventory failure", async () => {
    server.use(
      http.get(path, () => HttpResponse.json({ profiles })),
      http.get("/api/provider-accounts", () => new HttpResponse(null, { status: 503 })),
    );
    mount();
    await screen.findByText(profiles[0]!.email);
    expect(screen.getByTestId("provider-tab-gemini")).toHaveTextContent("API —");
    expect(screen.getByTestId("gemini-web-total")).toHaveTextContent("52");
  });

  it.each(["accounts", "conversations"])("clears search and inventory on admin change and narrower %s read grants", async (scope) => {
    let reads = 0;
    server.use(http.get(path, () => HttpResponse.json({ profiles: [profiles[reads++]] })));
    const { queryClient } = mount();
    await screen.findByText(profiles[0]!.email);
    const label = "Поиск по номеру профиля, почте или ID";
    fireEvent.change(screen.getByRole("textbox", { name: label }), { target: { value: profiles[0]!.email } });
    act(() => useAuthStore.setState({ user: createSessionUser({ id: "second-admin" }) }));
    expect(screen.queryByText(profiles[0]!.email)).toBeNull();
    expect(screen.getByRole("textbox", { name: label })).toHaveValue("");
    await screen.findByText(profiles[1]!.email);
    act(() => useAuthStore.setState({ permissions: scope === "accounts"
      ? ["accounts:read:own", "conversations:read:all"] : ["accounts:read:all", "conversations:read:own"] }));
    expect(screen.queryByTestId("gemini-web-inventory")).toBeNull();
    expect(JSON.stringify(queryClient.getQueriesData({ queryKey: ["gemini-web-profiles"] }))).not.toContain("@example.org");
    expect(reads).toBe(2);
  });

  it("cancels the old request when leaving the inventory", async () => {
    const aborted = vi.fn();
    const started = vi.fn();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    server.use(http.get(path, async ({ request }) => {
      request.signal.addEventListener("abort", aborted);
      started();
      await pending;
      return HttpResponse.json({ profiles });
    }));
    mount();
    try {
      await waitFor(() => expect(started).toHaveBeenCalledOnce());
      fireEvent.click(screen.getByTestId("provider-tab-grok"));
      await waitFor(() => expect(aborted).toHaveBeenCalledOnce());
    } finally {
      release();
    }
    expect(profileRows()).toHaveLength(0);
  });

  it("does not mix web records into provider issues", async () => {
    const read = vi.fn();
    server.use(http.get(path, () => { read(); return HttpResponse.json({ profiles }); }));
    mount(`${tab}&issue=attention`);
    await screen.findByTestId("account-issue-attention");
    expect(read).not.toHaveBeenCalled();
    expect(screen.queryByTestId("gemini-web-inventory")).toBeNull();
  });
});
