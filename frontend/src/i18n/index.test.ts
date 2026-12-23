import { afterEach, describe, expect, it } from "vitest";

import i18n, { normalizeSupportedLanguage } from "@/i18n";
import en from "@/i18n/locales/en.json";
import ja from "@/i18n/locales/ja.json";
import ko from "@/i18n/locales/ko.json";
import ru from "@/i18n/locales/ru.json";
import zhCN from "@/i18n/locales/zh-CN.json";

afterEach(async () => {
  await i18n.changeLanguage("en");
});

function upstreamKeys(resource: Record<string, string>) {
  return Object.keys(resource).filter(
    (key) => key !== "common.russian" && !key.startsWith("autologin."),
  ).sort();
}

describe("locale key parity", () => {
  it.each([
    ["ko", ko],
    ["zh-CN", zhCN],
    ["ja", ja],
  ])("%s defines exactly the same upstream keys as en", (_locale, resource) => {
    expect(upstreamKeys(resource)).toEqual(upstreamKeys(en));
  });
});

describe("normalizeSupportedLanguage", () => {
  it("keeps exact supported locales", () => {
    expect(normalizeSupportedLanguage("en")).toBe("en");
    expect(normalizeSupportedLanguage("zh-CN")).toBe("zh-CN");
    expect(normalizeSupportedLanguage("ko")).toBe("ko");
    expect(normalizeSupportedLanguage("ja")).toBe("ja");
    expect(normalizeSupportedLanguage("ru")).toBe("ru");
  });

  it("normalizes detected regional locales to supported toggle values", () => {
    expect(normalizeSupportedLanguage("en-US")).toBe("en");
    expect(normalizeSupportedLanguage("zh")).toBe("zh-CN");
    expect(normalizeSupportedLanguage("zh-Hans-CN")).toBe("zh-CN");
    expect(normalizeSupportedLanguage("ZH-cn")).toBe("zh-CN");
    expect(normalizeSupportedLanguage("ko-KR")).toBe("ko");
  });

  it.each(["ja-JP", "JA-jp", "ja_JP", "ja-Jpan-JP"])("normalizes Japanese tag %s", (language) => {
    expect(normalizeSupportedLanguage(language)).toBe("ja");
  });

  it("falls back to English for missing or unsupported locales", () => {
    expect(normalizeSupportedLanguage(undefined)).toBe("en");
    expect(normalizeSupportedLanguage("fr-FR")).toBe("en");
  });

  it("keeps normalized Chinese detections on the supported zh-CN resource", async () => {
    await i18n.changeLanguage(normalizeSupportedLanguage("zh"));

    expect(i18n.resolvedLanguage).toBe("zh-CN");
  });
});

describe("Russian operator interface", () => {
  it("covers every English message without losing placeholders or component slots", () => {
    const messages: Record<string, string> = ru;
    const parts = (text: string) => (text.match(/\{\{[^}]+\}\}|<\/?\d+\/?>/g) ?? []).sort();
    const missing = Object.keys(en).filter((key) => !messages[key]?.trim());
    expect(missing).toHaveLength(0);
    for (const [key, text] of Object.entries(en)) {
      expect(parts(messages[key]), key).toEqual(parts(text));
      if (!key.endsWith("_one")) continue;
      for (const form of ["few", "many", "other"]) {
        const name = key.replace(/_one$/, `_${form}`);
        expect(messages[name]?.trim(), name).toBeTruthy();
        expect(parts(messages[name]), name).toEqual(parts(text));
      }
    }
  });

  it("selects Russian day counts and displays model access in Russian", async () => {
    await i18n.changeLanguage(normalizeSupportedLanguage("ru-RU"));
    expect(i18n.t("accounts.subscription.daysLeft", { count: 1 })).toBe("Остался 1 день");
    expect(i18n.t("accounts.subscription.daysLeft", { count: 2 })).toBe("Осталось 2 дня");
    expect(i18n.t("accounts.subscription.daysLeft", { count: 11 })).toBe("Осталось 11 дней");
    expect(i18n.t("accounts.subscription.daysLeft", { count: 21 })).toBe("Остался 21 день");
    expect(i18n.t("providerAccounts.grokAccess.action")).toBe("Настроить доступ для API-ключа");
    expect(i18n.t("dashboard.conversation.summaryWithFilters")).toContain("<3/>");
  });
});

describe("locale resources", () => {
  it("loads Russian for regional detections", async () => {
    await i18n.changeLanguage(normalizeSupportedLanguage("ru-RU"));

    expect(i18n.resolvedLanguage).toBe("ru");
    expect(i18n.t("common.russian")).toBe("Русский");
    expect(i18n.t("autologin.title")).toBe("Автоматический вход");
  });

  it("keeps Metis branding and falls back to English for untranslated sign-in strings", async () => {
    await i18n.changeLanguage("ja");

    expect(i18n.t("auth.appTitle")).toBe("Metis");
    expect(i18n.t("autologin.title")).toBe("Automatic sign-in");
    expect(i18n.t("common.russian")).toBe("Русский");
  });

  it("preserves Japanese interpolation variables and inline markup", () => {
    const placeholders = (value: string) => (value.match(/\{\{[^}]+\}\}|<\/?\d+>/g) ?? []).sort();

    for (const key of upstreamKeys(en) as (keyof typeof ja)[]) {
      expect(ja[key].trim(), key).not.toBe("");
      expect(placeholders(ja[key]), key).toEqual(placeholders(en[key]));
    }
  });

  it("renders Japanese plural counts without English fallback", async () => {
    await i18n.changeLanguage("ja");

    expect(i18n.t("apiKeys.accountSelect.selected", { count: 1 })).toBe("1 アカウントを選択中");
    expect(i18n.t("apiKeys.accountSelect.selected", { count: 3 })).toBe("3 アカウントを選択中");
  });
});
