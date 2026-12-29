import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { AlertMessage } from "@/components/alert-message";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SpinnerBlock } from "@/components/ui/spinner";
import { getAutologinSmsSettings, updateAutologinSmsSettings } from "@/features/autologin/api";
import type { AutologinSmsSettings } from "@/features/autologin/schemas";
import { getErrorMessage } from "@/utils/errors";

function SmsSettingsForm({ settings }: { settings: AutologinSmsSettings }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [provider, setProvider] = useState(settings.provider);
  const [keyValue, setKeyValue] = useState("");
  const [captchaKeyValue, setCaptchaKeyValue] = useState("");
  const [country, setCountry] = useState(settings.onlinesimCountry);
  const mutation = useMutation({
    mutationFn: updateAutologinSmsSettings,
    onSuccess: async () => {
      setKeyValue("");
      setCaptchaKeyValue("");
      toast.success(t("autologin.smsSettings.saved"));
      await queryClient.invalidateQueries({ queryKey: ["autologin", "settings"] });
    },
    onError: (error) => toast.error(getErrorMessage(error)),
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    mutation.mutate({
      provider,
      onlinesimCountry: country,
      onlinesimKey: keyValue.trim() || undefined,
      yescaptchaKey: captchaKeyValue.trim() || undefined,
    });
  };

  return (
    <form className="mt-4 space-y-4" onSubmit={submit}>
      <label className="block space-y-1 text-xs">
        <span>{t("autologin.smsSettings.provider")}</span>
        <select className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm" value={provider} onChange={(event) => setProvider(event.target.value as typeof provider)} aria-label={t("autologin.smsSettings.provider")}>
          <option value="manual">{t("autologin.smsSettings.manual")}</option>
          <option value="cdkfast">cdkfast</option>
          <option value="onlinesim">onlinesim</option>
        </select>
      </label>
      <div className="flex flex-wrap gap-2 text-xs">
        <Badge variant="secondary">{t("autologin.smsSettings.freeLinks", { count: settings.links.free ?? 0 })}</Badge>
        <Badge variant="secondary">{t("autologin.smsSettings.usedLinks", { count: settings.links.used ?? 0 })}</Badge>
        <Badge variant="secondary">{t("autologin.smsSettings.inUseLinks", { count: settings.links.in_use ?? 0 })}</Badge>
      </div>
      {provider === "onlinesim" ? (
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1 text-xs">
            <span>{t("autologin.smsSettings.apiKey")} ({t(settings.onlinesimKeySet ? "autologin.smsSettings.keySet" : "autologin.smsSettings.keyNotSet")})</span>
            <Input type="password" autoComplete="new-password" value={keyValue} onChange={(event) => setKeyValue(event.target.value)} placeholder={t("autologin.smsSettings.apiKeyPlaceholder")} />
          </label>
          <label className="space-y-1 text-xs">
            <span>{t("autologin.smsSettings.country")}</span>
            <Input inputMode="numeric" pattern="[0-9]{1,4}" value={country} onChange={(event) => setCountry(event.target.value)} required />
          </label>
        </div>
      ) : null}
      <div className="space-y-2 border-t border-border/60 pt-4">
        <label className="block space-y-1 text-xs">
          <span>{t("autologin.smsSettings.yescaptchaKey")} ({t(settings.yescaptchaKeySet ? "autologin.smsSettings.keySet" : "autologin.smsSettings.keyNotSet")})</span>
          <Input type="password" autoComplete="new-password" value={captchaKeyValue} onChange={(event) => setCaptchaKeyValue(event.target.value)} placeholder={t("autologin.smsSettings.apiKeyPlaceholder")} />
        </label>
        <p className="text-xs text-muted-foreground">{t("autologin.smsSettings.yescaptchaHint")}</p>
      </div>
      <Button type="submit" className="h-auto min-h-9 max-w-full whitespace-normal" disabled={mutation.isPending}>
        {t("autologin.smsSettings.save")}
      </Button>
    </form>
  );
}

export function SmsSettingsPanel() {
  const { t } = useTranslation();
  const query = useQuery({ queryKey: ["autologin", "settings"], queryFn: getAutologinSmsSettings });
  return (
    <section className="rounded-xl border border-border/60 bg-card p-4 sm:p-5">
      <h2 className="text-sm font-semibold">{t("autologin.smsSettings.title")}</h2>
      <p className="mt-1 text-xs text-muted-foreground">{t("autologin.smsSettings.description")}</p>
      {query.isLoading ? <SpinnerBlock /> : null}
      {query.isError ? <AlertMessage variant="error">{getErrorMessage(query.error)}</AlertMessage> : null}
      {query.data ? <SmsSettingsForm key={`${query.data.provider}:${query.data.onlinesimCountry}`} settings={query.data} /> : null}
    </section>
  );
}
