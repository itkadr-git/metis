import { useTranslation } from "react-i18next";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { AutologinPage } from "@/features/autologin/components/autologin-page";

export type AutologinDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  emailGroup: boolean;
  onRecover: (accountId: string, action: "reauth" | "remove") => void;
};

export function AutologinDialog({ open, onOpenChange, emailGroup, onRecover }: AutologinDialogProps) {
  const { t } = useTranslation();

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex h-[calc(100dvh-2rem)] flex-col gap-0 p-0 sm:max-w-7xl">
        <DialogHeader className="shrink-0 border-b px-4 py-4 pr-12 sm:px-6">
          <DialogTitle>{t("autologin.title")}</DialogTitle>
          <DialogDescription>{t("autologin.description")}</DialogDescription>
        </DialogHeader>
        <div data-testid="autologin-dialog-scroll" className="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          <AutologinPage embedded emailGroup={emailGroup} onRecover={onRecover} />
        </div>
      </DialogContent>
    </Dialog>
  );
}
