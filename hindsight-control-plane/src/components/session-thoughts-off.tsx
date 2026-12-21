"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { BookOpenCheck, Eye, MessageCircleReply, Zap } from "lucide-react";
import { client, type SessionSummary, type SessionTotals } from "@/lib/api";
import { Button } from "@/components/ui/button";

/**
 * The Thoughts tab of a session with thoughts off: what it is missing, an example of a thought, how
 * thoughts fared in the bank's other sessions when any had them, and a button to turn them on.
 */
export function ThoughtsOff({
  bankId,
  sessionId,
  onEnabled,
  onSettings,
}: {
  bankId: string;
  sessionId: string;
  onEnabled: (summary: SessionSummary) => void;
  onSettings: () => void;
}) {
  const t = useTranslations("sessionsView.thoughtsPitch");
  const [totals, setTotals] = useState<SessionTotals | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // How thoughts helped in this bank's other sessions: the strongest case there is.
  useEffect(() => {
    let cancelled = false;
    client
      .listSessions(bankId, { limit: 1 })
      .then((r) => !cancelled && setTotals(r.totals))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [bankId]);
  const answered = totals ? Object.values(totals.verdicts).reduce((a, b) => a + (b ?? 0), 0) : 0;
  const helped = totals ? (totals.verdicts.used ?? 0) + (totals.verdicts.known ?? 0) : 0;

  const turnOn = async () => {
    setBusy(true);
    setError(null);
    try {
      onEnabled(await client.updateSession(bankId, sessionId, { thoughts: true }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const points = [
    { icon: Eye, title: t("followsTitle"), body: t("followsBody") },
    { icon: BookOpenCheck, title: t("knowsTitle"), body: t("knowsBody") },
    { icon: MessageCircleReply, title: t("answersTitle"), body: t("answersBody") },
  ];

  return (
    <div className="overflow-hidden rounded-xl border border-border bg-card">
      <div className="grid gap-8 p-6 md:grid-cols-[1.1fr_1fr] md:p-8">
        <div className="space-y-5">
          <div className="space-y-2">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-border px-2.5 py-0.5 text-[11px] font-medium text-muted-foreground">
              <span className="h-1.5 w-1.5 rounded-full bg-muted-foreground/50" />
              {t("badge")}
            </span>
            <h3 className="text-lg font-semibold tracking-tight">{t("title")}</h3>
            <p className="text-sm text-muted-foreground">{t("lead")}</p>
          </div>
          <ul className="space-y-4">
            {points.map(({ icon: Icon, title, body }) => (
              <li key={title} className="flex gap-3">
                <span className="mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
                  <Icon className="h-4 w-4" aria-hidden />
                </span>
                <span>
                  <span className="block text-sm font-medium">{title}</span>
                  <span className="block text-[13px] text-muted-foreground">{body}</span>
                </span>
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button size="sm" onClick={turnOn} disabled={busy}>
              <Zap className="h-3.5 w-3.5" />
              {t("turnOn")}
            </Button>
            <Button size="sm" variant="ghost" onClick={onSettings}>
              {t("settings")}
            </Button>
            {error && <span className="text-xs text-destructive">{error}</span>}
          </div>
          <p className="text-xs text-muted-foreground">{t("note")}</p>
        </div>

        {/* What a thought looks like where the agent reads it, and how the agent answers it. */}
        <div className="space-y-3 self-center">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
            {t("exampleLabel")}
          </div>
          <div className="rounded-lg border border-border/70 bg-muted/30 p-4 shadow-sm">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-primary">
              <Zap className="h-3 w-3" aria-hidden />
              {t("exampleFrom")}
            </div>
            <p className="text-[13px] leading-relaxed">{t("exampleThought")}</p>
            <p className="mt-2 text-[11px] text-muted-foreground">{t("exampleSource")}</p>
          </div>
          <div className="ml-6 rounded-lg border-l-2 border-emerald-500/70 bg-emerald-500/[0.06] px-3 py-2.5">
            <div className="mb-1 text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
              {t("exampleAgent")}
            </div>
            <p className="text-[13px] leading-relaxed text-foreground/90">{t("exampleAnswer")}</p>
          </div>
          {answered > 0 && (
            <div className="rounded-lg border border-border/70 p-4">
              <div className="flex items-baseline gap-2">
                <span className="text-2xl font-semibold tabular-nums text-emerald-600 dark:text-emerald-400">
                  {Math.round((100 * helped) / answered)}%
                </span>
                <span className="text-[13px] text-muted-foreground">
                  {t("bankProof", { count: answered })}
                </span>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
