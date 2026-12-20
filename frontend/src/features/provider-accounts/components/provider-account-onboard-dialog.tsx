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
  PROVIDER_ACCOUNT_PROVIDERS,
  type ProviderAccountOnboardRequest,
} from "@/features/provider-accounts/schemas";

export type ProviderAccountOnboardDialogProps = {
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
}: ProviderAccountOnboardDialogProps) {
  const { t } = useTranslation();
  const [provider, setProvider] = useState<string>(PROVIDER_ACCOUNT_PROVIDERS[0].value);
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
    setAccountKey("");
    setEmail("");
    setDisplayName("");
    clearSecrets();
  };

  const handleOpenChange = (nextOpen: boolean) => {
    if (busy || submitting) {
      return;
    }
    if (!nextOpen) {
      resetForm();
    }
    onOpenChange(nextOpen);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy || submitting) {
      return;
    }
    setSubmitting(true);
    try {
      await onOnboard({
        provider,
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

  const dialogBusy = busy || submitting;
  const canSubmit = accountKey.trim().length > 0 && accessToken.length > 0 && refreshToken.length > 0;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("providerAccounts.onboardDialog.title")}</DialogTitle>
          <DialogDescription>{t("providerAccounts.onboardDialog.description")}</DialogDescription>
        </DialogHeader>

        <form className="space-y-4" aria-busy={dialogBusy} onSubmit={handleSubmit}>
          <div className="space-y-2">
            <Label htmlFor="provider-account-provider">{t("providerAccounts.onboardDialog.provider")}</Label>
            <Select value={provider} onValueChange={setProvider} disabled={dialogBusy}>
              <SelectTrigger id="provider-account-provider" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PROVIDER_ACCOUNT_PROVIDERS.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {t(option.labelKey)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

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
      </DialogContent>
    </Dialog>
  );
}
