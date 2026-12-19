import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { SmsSettingsPanel } from "@/features/autologin/components/sms-settings";
import { server } from "@/test/mocks/server";

describe("SmsSettingsPanel", () => {
  it("saves provider, key and country through PUT without returning the key", async () => {
    let received: unknown;
    server.use(
      http.get("/api/autologin/settings", () => HttpResponse.json({
        provider: "onlinesim",
        onlinesimKeySet: false,
        onlinesimCountry: "27",
        links: { free: 3, used: 1, in_use: 0 },
      })),
      http.put("/api/autologin/settings", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({
          provider: "onlinesim",
          onlinesimKeySet: true,
          onlinesimCountry: "267",
          links: { free: 3, used: 1, in_use: 0 },
        });
      }),
    );
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><SmsSettingsPanel /></QueryClientProvider>);

    await user.type(await screen.findByLabelText(/onlinesim API key/), "test-secret");
    const country = screen.getByLabelText("onlinesim country code");
    await user.clear(country);
    await user.type(country, "267");
    await user.click(screen.getByRole("button", { name: "Save provider settings" }));

    await waitFor(() => expect(received).toEqual({
      provider: "onlinesim",
      onlinesimKey: "test-secret",
      onlinesimCountry: "267",
    }));
  });
});
