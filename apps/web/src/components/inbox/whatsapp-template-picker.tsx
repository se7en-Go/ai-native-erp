"use client";

import React, { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  FileText,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Send,
  X,
} from "lucide-react";
import {
  createWhatsAppTemplate,
  extractTemplateVariables,
  fetchWhatsAppTemplates,
  formatInboxComplianceError,
  renderTemplateBodyPreview,
  syncWhatsAppTemplates,
  type WhatsAppTemplateItem,
} from "@/lib/api-client/whatsapp-inbox";
import { useI18n } from "@/lib/i18n";

export interface SelectedWhatsAppTemplatePayload {
  template_name: string;
  template_language: string;
  template_components: Array<Record<string, unknown>>;
  body_text: string;
}

export function WhatsAppTemplatePicker({
  channelAccountId,
  open,
  onClose,
  onSendTemplate,
  sending = false,
}: {
  channelAccountId: string;
  open: boolean;
  onClose: () => void;
  onSendTemplate: (payload: SelectedWhatsAppTemplatePayload) => Promise<void> | void;
  sending?: boolean;
}) {
  const { locale } = useI18n();
  const bi = (zh: string, en: string) => (locale === "en" ? en : zh);
  const queryClient = useQueryClient();

  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [varsByIdx, setVarsByIdx] = useState<Record<string, string>>({});
  const [actionError, setActionError] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);

  const [showCreateForm, setShowCreateForm] = useState(false);
  const [newName, setNewName] = useState("order_followup_v1");
  const [newLang, setNewLang] = useState("en_US");
  const [newCategory, setNewCategory] = useState<"UTILITY" | "MARKETING" | "AUTHENTICATION">(
    "UTILITY",
  );
  const [newBody, setNewBody] = useState(
    "Hi {{1}}, your quote for {{2}} is ready. Reply here anytime.",
  );

  const templatesQuery = useQuery({
    queryKey: ["whatsapp", "templates", channelAccountId, search],
    enabled: open && Boolean(channelAccountId),
    queryFn: () => fetchWhatsAppTemplates(channelAccountId, { q: search.trim() || undefined }),
  });

  const templates = useMemo(() => templatesQuery.data?.items ?? [], [templatesQuery.data?.items]);
  const selectedTemplate: WhatsAppTemplateItem | null = useMemo(() => {
    if (templates.length === 0) return null;
    if (selectedId) {
      const found = templates.find((t) => t.id === selectedId);
      if (found) return found;
    }
    return templates.find((t) => t.status === "APPROVED") ?? templates[0];
  }, [templates, selectedId]);

  const placeholders = useMemo(
    () => extractTemplateVariables(selectedTemplate?.components),
    [selectedTemplate],
  );

  const renderedPreview = useMemo(
    () => renderTemplateBodyPreview(selectedTemplate?.components, varsByIdx),
    [selectedTemplate, varsByIdx],
  );

  const syncMutation = useMutation({
    mutationFn: () => syncWhatsAppTemplates(channelAccountId),
    onSuccess: (res) => {
      setActionError(null);
      setSyncNotice(
        bi(`已从 Meta 同步 ${res.synced_count} 个模板`, `Synced ${res.synced_count} templates from Meta`),
      );
      void queryClient.invalidateQueries({ queryKey: ["whatsapp", "templates", channelAccountId] });
    },
    onError: (err) => {
      setSyncNotice(null);
      setActionError(formatInboxComplianceError(err, locale === "en" ? "en" : "zh"));
    },
  });

  const createMutation = useMutation({
    mutationFn: () =>
      createWhatsAppTemplate(channelAccountId, {
        name: newName,
        language: newLang,
        category: newCategory,
        components: [{ type: "BODY", text: newBody }],
        submit_to_meta: false,
        status: "APPROVED",
      }),
    onSuccess: (created) => {
      setActionError(null);
      setShowCreateForm(false);
      setSelectedId(created.id);
      setSyncNotice(
        bi(`已保存本地审批模板 ${created.name}`, `Saved local approved template ${created.name}`),
      );
      void queryClient.invalidateQueries({ queryKey: ["whatsapp", "templates", channelAccountId] });
    },
    onError: (err) => {
      setActionError(formatInboxComplianceError(err, locale === "en" ? "en" : "zh"));
    },
  });

  if (!open) return null;

  const canSend =
    Boolean(selectedTemplate) &&
    selectedTemplate?.status === "APPROVED" &&
    placeholders.every((idx) => (varsByIdx[idx] ?? "").trim().length > 0) &&
    !sending;

  async function handleSend() {
    if (!selectedTemplate) return;
    const components: Array<Record<string, unknown>> =
      placeholders.length > 0
        ? [
            {
              type: "body",
              parameters: placeholders.map((idx) => ({
                type: "text",
                text: (varsByIdx[idx] ?? "").trim(),
              })),
            },
          ]
        : [];
    await onSendTemplate({
      template_name: selectedTemplate.name,
      template_language: selectedTemplate.language,
      template_components: components,
      body_text: renderedPreview || `[Template: ${selectedTemplate.name}]`,
    });
  }

  return (
    <div
      data-testid="whatsapp-template-picker-modal"
      role="dialog"
      aria-label={bi("WhatsApp 模板消息选择器", "WhatsApp template picker")}
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-xs"
    >
      <div className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-2xl dark:border-gray-700 dark:bg-gray-900">
        <div className="flex items-center justify-between border-b border-gray-200 px-5 py-3.5 dark:border-gray-700">
          <div className="flex items-center gap-2">
            <FileText className="h-4 w-4 text-emerald-600" />
            <h3 className="text-[14px] font-bold text-gray-900 dark:text-gray-100">
              {bi("WhatsApp 模板消息", "WhatsApp Approved Templates")}
            </h3>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              data-testid="wa-template-sync-btn"
              disabled={syncMutation.isPending}
              onClick={() => syncMutation.mutate()}
              className="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-[11.5px] font-semibold text-gray-700 hover:bg-gray-50 disabled:opacity-60 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-200"
            >
              {syncMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              <span>{bi("从 Meta 同步", "Sync Meta")}</span>
            </button>
            <button
              type="button"
              data-testid="wa-template-new-local-toggle"
              onClick={() => setShowCreateForm((v) => !v)}
              className="inline-flex items-center gap-1 rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11.5px] font-semibold text-emerald-800 hover:bg-emerald-100 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-200"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>{bi("新建本地模板", "New Local Template")}</span>
            </button>
            <button
              type="button"
              data-testid="wa-template-picker-close"
              aria-label={bi("关闭", "Close")}
              onClick={onClose}
              className="grid h-7 w-7 place-items-center rounded-lg text-gray-500 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-gray-800"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto p-5">
          {actionError && (
            <div
              data-testid="wa-template-error-banner"
              className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-[12px] text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{actionError}</span>
            </div>
          )}

          {syncNotice && (
            <div
              data-testid="wa-template-sync-notice"
              className="flex items-center gap-1.5 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-[12px] text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-200"
            >
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
              <span>{syncNotice}</span>
            </div>
          )}

          {showCreateForm && (
            <div
              data-testid="wa-template-create-form"
              className="space-y-2.5 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3 dark:border-emerald-500/30 dark:bg-emerald-500/10"
            >
              <p className="text-[12px] font-semibold text-emerald-900 dark:text-emerald-200">
                {bi(
                  "新建本地已审批模板（未配置 Meta API 时也可演练模板变量与超 24h 破窗发送）",
                  "Save a local APPROVED template (works even before live Meta credentials are connected)",
                )}
              </p>
              <div className="grid grid-cols-3 gap-2">
                <input
                  type="text"
                  data-testid="wa-template-create-name"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="template_name"
                  className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-[12px] dark:border-gray-700 dark:bg-gray-900"
                />
                <input
                  type="text"
                  data-testid="wa-template-create-lang"
                  value={newLang}
                  onChange={(e) => setNewLang(e.target.value)}
                  placeholder="en_US"
                  className="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-[12px] dark:border-gray-700 dark:bg-gray-900"
                />
                <select
                  value={newCategory}
                  onChange={(e) =>
                    setNewCategory(e.target.value as "UTILITY" | "MARKETING" | "AUTHENTICATION")
                  }
                  className="rounded-lg border border-gray-200 bg-white px-2 py-1.5 text-[12px] dark:border-gray-700 dark:bg-gray-900"
                >
                  <option value="UTILITY">UTILITY</option>
                  <option value="MARKETING">MARKETING</option>
                  <option value="AUTHENTICATION">AUTHENTICATION</option>
                </select>
              </div>
              <textarea
                rows={2}
                data-testid="wa-template-create-body"
                value={newBody}
                onChange={(e) => setNewBody(e.target.value)}
                className="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-[12px] dark:border-gray-700 dark:bg-gray-900"
              />
              <div className="flex justify-end">
                <button
                  type="button"
                  data-testid="wa-template-create-submit"
                  disabled={!newName.trim() || !newBody.trim() || createMutation.isPending}
                  onClick={() => createMutation.mutate()}
                  className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1 text-[12px] font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                >
                  {createMutation.isPending && <Loader2 className="h-3 w-3 animate-spin" />}
                  <span>{bi("保存本地模板", "Save Local Template")}</span>
                </button>
              </div>
            </div>
          )}

          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-gray-400" />
            <input
              type="text"
              data-testid="wa-template-search-input"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={bi("搜索模板名称…", "Search template name…")}
              className="w-full rounded-xl border border-gray-200 bg-gray-50 py-1.5 pl-8 pr-3 text-[12.5px] focus:border-emerald-500 focus:bg-white focus:outline-none dark:border-gray-700 dark:bg-gray-800"
            />
          </div>

          {templatesQuery.isLoading ? (
            <div className="py-6 text-center text-[12px] text-gray-500">
              {bi("正在加载 WhatsApp 模板…", "Loading WhatsApp templates…")}
            </div>
          ) : templates.length === 0 ? (
            <div className="rounded-xl border border-dashed border-gray-300 p-5 text-center text-[12px] text-gray-500 dark:border-gray-700">
              {bi(
                "暂无 WhatsApp 模板，点击上方「从 Meta 同步」或「新建本地模板」创建。",
                "No templates yet. Click Sync Meta or New Local Template above.",
              )}
            </div>
          ) : (
            <div className="grid gap-3 md:grid-cols-2">
              <div className="space-y-1.5">
                {templates.map((tpl) => {
                  const active = selectedTemplate?.id === tpl.id;
                  const approved = tpl.status === "APPROVED";
                  return (
                    <button
                      key={tpl.id}
                      type="button"
                      data-testid={`wa-template-option-${tpl.name}`}
                      onClick={() => {
                        setSelectedId(tpl.id);
                        setVarsByIdx({});
                      }}
                      className={`w-full rounded-xl border p-2.5 text-left transition-colors ${
                        active
                          ? "border-emerald-500 bg-emerald-50/70 dark:border-emerald-500 dark:bg-emerald-500/15"
                          : "border-gray-200 bg-white hover:bg-gray-50 dark:border-gray-700 dark:bg-gray-800/60"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-[12.5px] font-semibold text-gray-900 dark:text-gray-100">
                          {tpl.name}
                        </span>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                            approved
                              ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200"
                              : "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200"
                          }`}
                        >
                          {tpl.status}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
                        {tpl.language} · {tpl.category}
                      </p>
                      {tpl.rejected_reason && (
                        <p className="mt-1 text-[11px] text-rose-600">{tpl.rejected_reason}</p>
                      )}
                    </button>
                  );
                })}
              </div>

              {selectedTemplate && (
                <div className="space-y-3 rounded-xl border border-gray-200 bg-gray-50/70 p-3 dark:border-gray-700 dark:bg-gray-800/40">
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-gray-500">
                      {bi("消息预览", "Live Preview")}
                    </p>
                    <p
                      data-testid="wa-template-live-preview"
                      className="mt-1 whitespace-pre-wrap rounded-lg border border-gray-200 bg-white p-2.5 text-[12px] text-gray-900 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
                    >
                      {renderedPreview || bi("(无正文)", "(Empty template body)")}
                    </p>
                  </div>

                  {placeholders.length > 0 && (
                    <div className="space-y-1.5">
                      <p className="text-[11px] font-semibold text-gray-600 dark:text-gray-300">
                        {bi("填写模板变量", "Template Variables")}
                      </p>
                      {placeholders.map((idx) => (
                        <div key={idx} className="flex items-center gap-2">
                          <span className="w-12 shrink-0 font-mono text-[11px] text-gray-500">
                            {`{{${idx}}}`}
                          </span>
                          <input
                            type="text"
                            data-testid={`wa-template-var-${idx}`}
                            value={varsByIdx[idx] ?? ""}
                            onChange={(e) =>
                              setVarsByIdx((prev) => ({ ...prev, [idx]: e.target.value }))
                            }
                            placeholder={bi(`变量 ${idx}`, `Value for {{${idx}}}`)}
                            className="min-w-0 flex-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-[12px] dark:border-gray-700 dark:bg-gray-900"
                          />
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-gray-200 px-5 py-3 dark:border-gray-700">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-gray-200 px-3.5 py-1.5 text-[12px] font-semibold text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200"
          >
            {bi("取消", "Cancel")}
          </button>
          <button
            type="button"
            data-testid="wa-template-send-btn"
            disabled={!canSend}
            onClick={() => void handleSend()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-1.5 text-[12.5px] font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
          >
            <Send className="h-3.5 w-3.5" />
            <span>{bi("发送模板消息", "Send Template")}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
