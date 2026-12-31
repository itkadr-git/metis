import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AccountList } from "./account-list";
import { PoolRemovalDialog } from "./pool-removal-dialog";
import { useAuthStore } from "@/features/auth/hooks/use-auth";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { server } from "@/test/mocks/server";

const accounts = ["Alpha", "Beta", "Gamma"].map((displayName, index) => ({
  accountId: `slot-${index}`,
  email: "same@example.com",
  displayName,
  planType: "plus",
  status: index === 0 ? "active" : "paused",
  limitWarmupEnabled: false,
  additionalQuotas: [],
}));
const targets = accounts.map(({ accountId, email, status }) => ({ accountId, label: email, status }));
const button = (name: string) => screen.getByRole("button", { name });
const confirm = () => button("Remove from pool");
const review = (count: number) => button(`Review removal (${count})`);
const checkbox = (index: number) => screen.getByRole("checkbox", { name: `Select slot-${index}` });
const permissions = useAuthStore.getState().permissions;
const blurred = usePrivacyStore.getState().blurred;

describe("Pool removal", () => {
  let client: QueryClient;
  let requests: string[];
  beforeEach(() => {
    client = new QueryClient({ defaultOptions: { mutations: { retry: 3 } } });
    useAuthStore.setState({ permissions: ["accounts:write:all"] });
    usePrivacyStore.setState({ blurred: false });
    requests = [];
    server.use(http.delete("/api/accounts/:id", ({ request, params }) => {
      requests.push(`${params.id}${new URL(request.url).search}`);
      return params.id === "slot-1" ? HttpResponse.error() : HttpResponse.json({ status: "deleted" });
    }));
  });
  afterEach(() => {
    client.clear();
    useAuthStore.setState({ permissions });
    usePrivacyStore.setState({ blurred });
  });

  it("keeps navigation independent and drops hidden selections even when the filter is cleared", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    const list = (reverse = false, readOnly = false) => (
      <QueryClientProvider client={client}>
        <AccountList accounts={accounts} selectedAccountId="slot-0" onSelect={onSelect}
          onOpenImport={vi.fn()} onOpenOauth={vi.fn()} readOnly={readOnly}
          sortMode={reverse ? "name_desc" : "name_asc"} />
      </QueryClientProvider>
    );
    const { rerender } = render(list());
    expect(review(0)).toBeDisabled();
    await user.click(checkbox(1));
    expect(onSelect).not.toHaveBeenCalled();
    rerender(list(true));
    expect(checkbox(1)).toBeChecked();
    await user.click(screen.getByText("Alpha"));
    expect(onSelect).toHaveBeenCalledWith("slot-0");
    await user.click(button("Select filtered"));
    const search = screen.getByPlaceholderText("Search accounts...");
    await user.type(search, "Beta");
    await user.clear(search);
    await user.click(review(1));
    const dialog = within(screen.getByRole("alertdialog"));
    expect(dialog.getByText("slot-1")).toBeInTheDocument();
    expect(dialog.queryByText("slot-0")).toBeNull();
    await user.click(button("Cancel"));
    await user.click(button("Clear selection"));
    expect(review(0)).toBeDisabled();
    await user.click(checkbox(1));
    await user.click(review(1));
    rerender(list(true, true));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    rerender(list());
    expect(review(0)).toBeDisabled();
    expect(requests).toEqual([]);
  });

  it("sends one conditional DELETE per visible ID, retains unresolved selection and refreshes once", async () => {
    const user = userEvent.setup();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    render(<QueryClientProvider client={client}>
      <AccountList accounts={accounts} selectedAccountId={null} onSelect={vi.fn()}
        onOpenImport={vi.fn()} onOpenOauth={vi.fn()} sortMode="name_desc" />
    </QueryClientProvider>);
    await user.click(button("Select filtered"));
    await user.click(review(3));
    await user.dblClick(confirm());
    expect(await screen.findByText("Removed: 2 · Unresolved: 1")).toBeInTheDocument();
    expect(requests).toEqual(["slot-0?expected_status=active", "slot-1?expected_status=paused", "slot-2?expected_status=paused"]);
    for (const queryKey of [["accounts", "list"], ["dashboard", "overview"], ["autologin", "accounts"]]) {
      expect(invalidate.mock.calls.filter(([filter]) => JSON.stringify(filter?.queryKey) === JSON.stringify(queryKey))).toHaveLength(1);
    }
    await user.click(button("Close"));
    expect(checkbox(1)).toBeChecked();
    expect(checkbox(0)).not.toBeChecked();
    expect(checkbox(2)).not.toBeChecked();
  });

  it("redacts labels and blocks changed or missing targets after fresh group validation", async () => {
    const user = userEvent.setup();
    usePrivacyStore.setState({ blurred: true });
    const revalidate = vi.fn(async () => [{ ...targets[0], status: "paused" }, targets[1]]);
    const onRemoved = vi.fn();
    render(<QueryClientProvider client={client}>
      <PoolRemovalDialog targets={targets} eligible={targets} revalidate={revalidate} onClose={vi.fn()} onRemoved={onRemoved} />
    </QueryClientProvider>);
    expect(screen.getByRole("alertdialog")).not.toHaveTextContent("same@example.com");
    await user.click(confirm());
    await waitFor(() => expect(onRemoved).toHaveBeenCalledWith([]));
    expect(revalidate).toHaveBeenCalledOnce();
    expect(requests).toEqual(["slot-1?expected_status=paused"]);
    expect(screen.getByText("Removed: 0 · Unresolved: 3")).toBeInTheDocument();
  });

  it("sends no DELETE after cancellation during fresh validation", async () => {
    const user = userEvent.setup();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const onRemoved = vi.fn();
    const revalidate = vi.fn(async () => { await pending; return targets; });
    const { unmount } = render(<QueryClientProvider client={client}>
      <PoolRemovalDialog targets={targets} eligible={targets} onClose={() => unmount()}
        onRemoved={onRemoved} revalidate={revalidate} />
    </QueryClientProvider>);
    await user.click(confirm());
    expect(revalidate).toHaveBeenCalledOnce();
    await user.click(button("Cancel"));
    await act(async () => release());
    expect(requests).toEqual([]);
    expect(onRemoved).not.toHaveBeenCalled();
  });

  it("checks live eligibility between DELETEs and reports changed targets as skipped", async () => {
    const user = userEvent.setup();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    server.use(http.delete("/api/accounts/slot-0", async ({ request }) => {
      requests.push(`slot-0${new URL(request.url).search}`);
      await pending;
      return HttpResponse.json({ status: "deleted" });
    }));
    const onRemoved = vi.fn();
    const dialog = (eligible = targets) => <QueryClientProvider client={client}>
      <PoolRemovalDialog targets={targets} eligible={eligible} onClose={vi.fn()} onRemoved={onRemoved} />
    </QueryClientProvider>;
    const { rerender } = render(dialog());
    await user.click(confirm());
    await waitFor(() => expect(requests).toEqual(["slot-0?expected_status=active"]));
    rerender(dialog([targets[0], { ...targets[1], status: "active" }]));
    release();
    expect(await screen.findByText("Removed: 1 · Unresolved: 2")).toBeInTheDocument();
    expect(requests).toEqual(["slot-0?expected_status=active"]);
    expect(onRemoved).toHaveBeenCalledWith(["slot-0"]);
  });

  it("checks the stored lifecycle even when a quota projection changes the displayed status", async () => {
    const user = userEvent.setup();
    const projected = { ...accounts[0], status: "active", storedStatus: "quota_exceeded" };
    render(<QueryClientProvider client={client}>
      <AccountList accounts={[projected]} selectedAccountId={null} onSelect={vi.fn()}
        onOpenImport={vi.fn()} onOpenOauth={vi.fn()} />
    </QueryClientProvider>);
    await user.click(checkbox(0));
    await user.click(review(1));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Active");
    await user.click(confirm());
    await screen.findByText("Removed: 1 · Unresolved: 0");
    expect(requests).toEqual(["slot-0?expected_status=quota_exceeded"]);
  });

  it("reports a server status conflict without retrying the target", async () => {
    const user = userEvent.setup();
    server.use(http.delete("/api/accounts/slot-0", ({ request }) => {
      requests.push(`slot-0${new URL(request.url).search}`);
      return HttpResponse.json({ error: { code: "account_status_changed", message: "Account changed" } }, { status: 409 });
    }));
    const onRemoved = vi.fn();
    render(<QueryClientProvider client={client}>
      <PoolRemovalDialog targets={[targets[0], targets[2]]} eligible={targets} onClose={vi.fn()} onRemoved={onRemoved} />
    </QueryClientProvider>);
    await user.click(confirm());
    expect(await screen.findByText("Skipped: account or access changed")).toBeInTheDocument();
    expect(requests).toEqual(["slot-0?expected_status=active", "slot-2?expected_status=paused"]);
    expect(onRemoved).toHaveBeenCalledWith(["slot-2"]);
  });

  it("stops after losing write access during validation", async () => {
    const user = userEvent.setup();
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const onRemoved = vi.fn();
    render(<QueryClientProvider client={client}>
      <PoolRemovalDialog targets={targets} eligible={targets} onClose={vi.fn()} onRemoved={onRemoved}
        revalidate={async () => { await pending; return targets; }} />
    </QueryClientProvider>);
    await user.click(confirm());
    act(() => useAuthStore.setState({ permissions: [] }));
    await act(async () => release());
    expect(requests).toEqual([]);
    expect(onRemoved).toHaveBeenCalledWith([]);
  });
});
