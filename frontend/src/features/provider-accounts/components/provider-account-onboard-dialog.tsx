import { useState } from "react";
import type { FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  CURSOR_PROVIDER_KEY,
  GROK_PROVIDER_KEY,
  PROVIDER_ACCOUNT_PROVIDERS,
  type ProviderAccountOnboardRequest,
} from "@/features/provider-accounts/schemas";
import { CursorOnboardForm } from "./cursor-onboard-form";
import { GeminiOnboardForm } from "./gemini-onboard-form";

export type ProviderAccountOnboardDialogProps = {
  geminiOperatorId?: string | null;
  initialProvider?: string;
  onReset: () => void;
  open: boolean;
  busy: boolean;
  error: string | null;
  onOpenChange: (open: boolean) => void;
  onOnboard: (payload: ProviderAccountOnboardRequest) => Promise<unknown>;
};

export function ProviderAccountOnboardDialog({
  open,
  busy,
  error,
  onOpenChange,
  onOnboard,
  onReset,
  geminiOperatorId,
  initialProvider,
}: ProviderAccountOnboardDialogProps) {
  const { t } = useTranslation();
  const [provider, setProvider] = useState<string>(initialProvider ?? GROK_PROVIDER_KEY);
  const isGemini = provider === "gemini";
  const isCursor = provider === CURSOR_PROVIDER_KEY;
  const [cursorBusy, setCursorBusy] = useState(false);
  const [accountKey, setAccountKey] = useState("");
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [accessToken, setAccessToken] = useState("");
  const [refreshToken, setRefreshToken] = useState("");
  const [idToken, setIdToken] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const clearSecrets = () => {
    setAccessToken("");
    setRefreshToken("");
    setIdToken("");
  };

  const resetForm = () => {
    setProvider(initialProvider ?? GROK_PROVIDER_KEY);
    setAccountKey("");
    setEmail("");
    setDisplayName("");
    clearSecrets();
  };

  const handleOpenChange = (nextOpen: boolean) => {
    if (dialogBusy) {
      return;
    }
    if (!nextOpen) {
      resetForm();
      onReset();
    }
    onOpenChange(nextOpen);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (dialogBusy || provider !== GROK_PROVIDER_KEY || !canSubmit) {
      return;
    }
    setSubmitting(true);
    try {
      await onOnboard({
        provider: GROK_PROVIDER_KEY,
        accountKey: accountKey.trim(),
        accessToken,
        refreshToken,
        idToken: idToken.trim() || undefined,
        email: email.trim() || undefined,
        displayName: displayName.trim() || undefined,
      });
      resetForm();
      onOpenChange(false);
    } catch {
      // The open dialog keeps masked values for a corrected retry.
    } finally {
      setSubmitting(false);
    }
  };

  const dialogBusy = busy || submitting || cursorBusy;
  const canSubmit = accountKey.trim().length > 0 && accessToken.length > 0 && refreshToken.length > 0;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className={`max-h-[calc(100dvh-2rem)] grid-cols-[minmax(0,1fr)] overflow-y-auto p-4 sm:p-6 ${isGemini ? "max-sm:gap-2.5" : ""}`}>
        <DialogHeader className="pr-7 text-left">
          <DialogTitle>{t(isGemini ? "providerAccounts.gemini.title" : "providerAccounts.onboardDialog.title")}</DialogTitle>
          <DialogDescription className={isGemini ? "max-sm:sr-only" : undefined}>{t(isGemini ? "providerAccounts.gemini.intro" : isCursor
            ? "providerAccounts.onboardDialog.cursor.browser.title"
            : "providerAccounts.onboardDialog.description")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-2">
          <Label htmlFor="provider-account-provider">{t("providerAccounts.onboardDialog.provider")}</Label>
          <Select value={provider} disabled={dialogBusy || initialProvider !== undefined} onValueChange={(value) => {
            resetForm();
            onReset();
            setProvider(value);
          }}>
            <SelectTrigger id="provider-account-provider" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PROVIDER_ACCOUNT_PROVIDERS.filter((option) => option.value === GROK_PROVIDER_KEY || option.value === CURSOR_PROVIDER_KEY).map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {t(option.labelKey)}
                </SelectItem>
              ))}
              {geminiOperatorId && <SelectItem value="gemini">Gemini API</SelectItem>}
            </SelectContent>
          </Select>
        </div>
        {isGemini ? (
          open && geminiOperatorId ? (
            <GeminiOnboardForm key={geminiOperatorId} onDone={() => handleOpenChange(false)} />
          ) : (
            <p role="alert" className="text-sm text-destructive">{t("providerAccounts.gemini.unavailable")}</p>
          )
        ) : isCursor ? (
          <CursorOnboardForm onBusyChange={setCursorBusy} onDone={() => handleOpenChange(false)} />
        ) : (
          <form className="space-y-4" aria-busy={dialogBusy} onSubmit={handleSubmit}>
            <div className="space-y-2">
              <Label htmlFor="provider-account-account-key">{t("providerAccounts.onboardDialog.accountKey")}</Label>
              <Input
                id="provider-account-account-key"
                value={accountKey}
                onChange={(event) => setAccountKey(event.currentTarget.value)}
                disabled={dialogBusy}
                autoComplete="off"
                placeholder={t("providerAccounts.onboardDialog.accountKeyHint")}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="provider-account-access-token">{t("providerAccounts.onboardDialog.accessToken")}</Label>
              <Input
                id="provider-account-access-token"
                type="password"
                value={accessToken}
                onChange={(event) => setAccessToken(event.currentTarget.value)}
                disabled={dialogBusy}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="provider-account-refresh-token">{t("providerAccounts.onboardDialog.refreshToken")}</Label>
              <Input
                id="provider-account-refresh-token"
                type="password"
                value={refreshToken}
                onChange={(event) => setRefreshToken(event.currentTarget.value)}
                disabled={dialogBusy}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="provider-account-id-token">{t("providerAccounts.onboardDialog.idToken")}</Label>
              <Input
                id="provider-account-id-token"
                type="password"
                value={idToken}
                onChange={(event) => setIdToken(event.currentTarget.value)}
                disabled={dialogBusy}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
              />
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="provider-account-email">{t("providerAccounts.onboardDialog.email")}</Label>
                <Input
                  id="provider-account-email"
                  type="email"
                  value={email}
                  onChange={(event) => setEmail(event.currentTarget.value)}
                  disabled={dialogBusy}
                  autoComplete="off"
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="provider-account-display-name">{t("providerAccounts.onboardDialog.displayName")}</Label>
                <Input
                  id="provider-account-display-name"
                  value={displayName}
                  onChange={(event) => setDisplayName(event.currentTarget.value)}
                  disabled={dialogBusy}
                  autoComplete="off"
                />
              </div>
            </div>

            {error ? (
              <p className="rounded-md border border-destructive/30 bg-destructive/10 px-2 py-1 text-xs text-destructive">
                {error}
              </p>
            ) : null}

            <DialogFooter>
              <Button type="submit" disabled={dialogBusy || !canSubmit}>
                {t("providerAccounts.onboardDialog.submit")}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
