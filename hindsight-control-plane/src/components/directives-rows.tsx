"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { client } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { Spinner } from "@/components/ui/spinner";
import { TagChip } from "@/components/ui/facet-chip";

interface Directive {
  id: string;
  name: string;
  content: string;
  tags: string[];
}

/**
 * The bank's directives, as rows inside the Reflect config section.
 *
 * Like the alias rows in Access, these are NOT part of the section's form: each
 * create, edit and delete is its own request, applied at once, so the section's
 * Save button neither covers nor waits for them.
 */
export function DirectivesRows({ bankId }: { bankId: string }) {
  const t = useTranslations("bankProfile");
  const [directives, setDirectives] = useState<Directive[]>([]);
  // undefined = dialog closed, null = creating, a directive = editing it.
  const [editing, setEditing] = useState<Directive | null | undefined>(undefined);
  const [pendingDelete, setPendingDelete] = useState<Directive | null>(null);

  useEffect(() => {
    // The rows list every directive, so page past the endpoint's cap.
    client
      .listAllDirectives(bankId)
      .then(setDirectives)
      .catch(() => {
        // Error toast is shown automatically by the API client interceptor
      });
  }, [bankId]);

  const remove = async (d: Directive) => {
    try {
      await client.deleteDirective(bankId, d.id);
      setDirectives((prev) => prev.filter((x) => x.id !== d.id));
    } catch {
      // Error toast is shown automatically by the API client interceptor
    } finally {
      setPendingDelete(null);
    }
  };

  return (
    <>
      <div className="px-6 py-4 flex items-start justify-between gap-6">
        <div className="min-w-0">
          <p className="text-sm font-medium">{t("directivesTitle")}</p>
          <p className="text-xs text-muted-foreground mt-0.5">
            {directives.length > 0 ? t("directivesDescription") : t("noDirectivesMessage")}
          </p>
        </div>
        <Button variant="outline" size="sm" className="shrink-0" onClick={() => setEditing(null)}>
          <Plus className="w-4 h-4 mr-1" />
          {t("addDirective")}
        </Button>
      </div>
      {directives.map((d) => (
        <div key={d.id} className="pl-12 pr-6 py-3 flex items-start justify-between gap-6">
          <div className="min-w-0 flex-1">
            <p className="text-sm">{d.name}</p>
            <p className="text-xs text-muted-foreground line-clamp-2 mt-0.5 whitespace-pre-wrap">
              {d.content}
            </p>
            {d.tags?.length > 0 && (
              <div className="flex items-center gap-1 mt-1.5 flex-wrap">
                {d.tags.map((tag) => (
                  <TagChip key={tag} tag={tag} size="xs" />
                ))}
              </div>
            )}
          </div>
          <div className="flex gap-1 shrink-0">
            <Button
              variant="ghost"
              size="sm"
              className="h-8 w-8 p-0"
              onClick={() => setEditing(d)}
              aria-label={t("edit")}
            >
              <Pencil className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="h-8 w-8 p-0 text-muted-foreground hover:text-destructive"
              onClick={() => setPendingDelete(d)}
              aria-label={t("delete")}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
      ))}

      <DirectiveFormDialog
        bankId={bankId}
        open={editing !== undefined}
        directive={editing ?? undefined}
        onClose={() => setEditing(undefined)}
        onSaved={(saved) => {
          setDirectives((prev) =>
            prev.some((x) => x.id === saved.id)
              ? prev.map((x) => (x.id === saved.id ? saved : x))
              : [saved, ...prev]
          );
          setEditing(undefined);
        }}
      />

      <AlertDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => !open && setPendingDelete(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("deleteDirectiveTitle")}</AlertDialogTitle>
            <AlertDialogDescription>
              {t("deleteDirectiveConfirm", { name: `"${pendingDelete?.name ?? ""}"` })}{" "}
              {t("deleteDirectiveWarning")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => pendingDelete && remove(pendingDelete)}>
              {t("delete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function DirectiveFormDialog({
  bankId,
  open,
  directive,
  onClose,
  onSaved,
}: {
  bankId: string;
  open: boolean;
  /** Omitted when creating a new one. */
  directive?: Directive;
  onClose: () => void;
  onSaved: (d: Directive) => void;
}) {
  const t = useTranslations("bankProfile");
  const [submitting, setSubmitting] = useState(false);
  const [form, setForm] = useState({ name: "", content: "", tags: "" });

  useEffect(() => {
    if (!open) return;
    setForm({
      name: directive?.name ?? "",
      content: directive?.content ?? "",
      tags: (directive?.tags ?? []).join(", "),
    });
  }, [open, directive]);

  const handleSubmit = async () => {
    if (!form.name.trim() || !form.content.trim()) return;
    setSubmitting(true);
    try {
      const tags = form.tags
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const body = { name: form.name.trim(), content: form.content.trim() };
      onSaved(
        directive
          ? await client.updateDirective(bankId, directive.id, { ...body, tags })
          : await client.createDirective(bankId, { ...body, tags: tags.length ? tags : undefined })
      );
    } catch {
      // Error toast is shown automatically by the API client interceptor
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>
            {directive ? t("directiveFormEditTitle") : t("directiveFormCreateTitle")}
          </DialogTitle>
          <DialogDescription>{t("directiveFormDescription")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-2">
          <div className="space-y-2">
            <p className="text-sm font-medium">{t("directiveNameLabel")}</p>
            <Input
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder={t("directiveNamePlaceholder")}
            />
          </div>
          <div className="space-y-2">
            <p className="text-sm font-medium">{t("directiveRuleLabel")}</p>
            <Textarea
              value={form.content}
              onChange={(e) => setForm({ ...form, content: e.target.value })}
              placeholder={t("directiveRulePlaceholder")}
              className="min-h-[120px]"
            />
          </div>
          <div className="space-y-2">
            <p className="text-sm font-medium">
              {t("directiveTagsLabel")}{" "}
              <span className="text-muted-foreground font-normal">
                {t("directiveTagsOptional")}
              </span>
            </p>
            <Input
              value={form.tags}
              onChange={(e) => setForm({ ...form, tags: e.target.value })}
              placeholder={t("directiveTagsPlaceholder")}
            />
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={submitting}>
            {t("cancel")}
          </Button>
          <Button
            onClick={handleSubmit}
            disabled={submitting || !form.name.trim() || !form.content.trim()}
          >
            {submitting && <Spinner size="sm" className="mr-2" />}
            {directive ? t("save") : t("create")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
