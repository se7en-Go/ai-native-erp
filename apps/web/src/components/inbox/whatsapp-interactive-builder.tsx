"use client";

import React, { useState } from "react";
import { ListChecks, Plus, Send, Trash2, X } from "lucide-react";
import type {
  WhatsAppInteractiveButton,
  WhatsAppInteractiveListRow,
  WhatsAppInteractivePayload,
} from "@/lib/api-client/whatsapp-inbox";
import { useI18n } from "@/lib/i18n";

export function WhatsAppInteractiveBuilder({
  open,
  onClose,
  onSendInteractive,
  sending = false,
}: {
  open: boolean;
  onClose: () => void;
  onSendInteractive: (payload: WhatsAppInteractivePayload) => Promise<void> | void;
  sending?: boolean;
}) {
  const { locale } = useI18n();
  const bi = (zh: string, en: string) => (locale === "en" ? en : zh);

  const [kind, setKind] = useState<"button" | "list">("button");
  const [bodyText, setBodyText] = useState("Please pick an option below:");
  const [headerText, setHeaderText] = useState("");
  const [footerText, setFooterText] = useState("");
  const [buttons, setButtons] = useState<WhatsAppInteractiveButton[]>([
    { id: "confirm_order", title: "Confirm Order" },
    { id: "need_quote", title: "Send PI Quote" },
  ]);
  const [buttonLabel, setButtonLabel] = useState("View Options");
  const [sectionTitle, setSectionTitle] = useState("Available SKUs");
  const [rows, setRows] = useState<WhatsAppInteractiveListRow[]>([
    { id: "sku_cob_24v", title: "24V COB Strip", description: "IP67 · $8.40/m" },
    { id: "sku_driver_100w", title: "100W Driver", description: "CE · In stock" },
  ]);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  if (!open) return null;

  function addButton() {
    if (buttons.length >= 3) return;
    const nextIdx = buttons.length + 1;
    setButtons([...buttons, { id: `btn_${nextIdx}`, title: `Option ${nextIdx}` }]);
  }

  function addListRow() {
    if (rows.length >= 10) return;
    const nextIdx = rows.length + 1;
    setRows([...rows, { id: `row_${nextIdx}`, title: `Item ${nextIdx}`, description: "" }]);
  }

  async function handleSubmit() {
    const trimmedBody = bodyText.trim();
    if (!trimmedBody) {
      setErrorMsg(bi("请填写互动消息正文。", "Body text is required."));
      return;
    }
    if (kind === "button") {
      if (buttons.length < 1 || buttons.length > 3) {
        setErrorMsg(bi("快捷按钮需保留 1 到 3 个。", "Quick reply buttons require 1 to 3 items."));
        return;
      }
      if (buttons.some((b) => !b.title.trim() || b.title.trim().length > 20)) {
        setErrorMsg(
          bi("每个按钮标题必填且不超过 20 个字符。", "Each button title must be 1-20 characters."),
        );
        return;
      }
      setErrorMsg(null);
      await onSendInteractive({
        type: "button",
        body_text: trimmedBody,
        header_text: headerText.trim() || undefined,
        footer_text: footerText.trim() || undefined,
        buttons: buttons.map((b, i) => ({
          id: b.id.trim() || `btn_${i + 1}`,
          title: b.title.trim(),
        })),
      });
      return;
    }

    if (rows.length < 1 || rows.length > 10) {
      setErrorMsg(bi("列表菜单需包含 1 到 10 个选项。", "List menu requires 1 to 10 rows."));
      return;
    }
    if (!buttonLabel.trim() || buttonLabel.trim().length > 20) {
      setErrorMsg(bi("菜单按钮文字不超过 20 个字符。", "Menu button label must be 1-20 characters."));
      return;
    }
    if (rows.some((r) => !r.title.trim() || r.title.trim().length > 24)) {
      setErrorMsg(bi("每个菜单项标题必填且不超过 24 个字符。", "Each row title must be 1-24 characters."));
      return;
    }
    setErrorMsg(null);
    await onSendInteractive({
      type: "list",
      body_text: trimmedBody,
      header_text: headerText.trim() || undefined,
      footer_text: footerText.trim() || undefined,
      button_label: buttonLabel.trim(),
      sections: [
        {
          title: sectionTitle.trim() || "Options",
          rows: rows.map((r, i) => ({
            id: r.id.trim() || `row_${i + 1}`,
            title: r.title.trim(),
            description: r.description?.trim() || undefined,
          })),
        },
      ],
    });
  }

  return (
    <div
      data-testid="whatsapp-interactive-builder-modal"
      role="dialog"
      aria-label={bi("WhatsApp 互动消息构建器", "WhatsApp interactive builder")}
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-xs"
    >
      <div className="flex max-h-[88vh] w-full max-w-lg flex-col overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-2xl dark:border-gray-700 dark:bg-gray-900">
        <div className="flex items-center justify-between border-b border-gray-200 px-5 py-3.5 dark:border-gray-700">
          <div className="flex items-center gap-2">
            <ListChecks className="h-4 w-4 text-blue-600" />
            <h3 className="text-[14px] font-bold text-gray-900 dark:text-gray-100">
              {bi("WhatsApp 互动按钮 / 列表菜单", "WhatsApp Interactive Message")}
            </h3>
          </div>
          <button
            type="button"
            aria-label={bi("关闭", "Close")}
            onClick={onClose}
            className="grid h-7 w-7 place-items-center rounded-lg text-gray-500 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-gray-800"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto p-5 text-[12px]">
          <div className="inline-flex rounded-xl border border-gray-200 bg-gray-100 p-0.5 dark:border-gray-700 dark:bg-gray-800">
            <button
              type="button"
              data-testid="wa-interactive-type-button"
              onClick={() => setKind("button")}
              className={`rounded-lg px-3 py-1 font-semibold ${
                kind === "button"
                  ? "bg-white text-blue-700 shadow-xs dark:bg-gray-900"
                  : "text-gray-600 dark:text-gray-300"
              }`}
            >
              {bi("快捷回复按钮 (1-3)", "Quick Reply Buttons (1-3)")}
            </button>
            <button
              type="button"
              data-testid="wa-interactive-type-list"
              onClick={() => setKind("list")}
              className={`rounded-lg px-3 py-1 font-semibold ${
                kind === "list"
                  ? "bg-white text-blue-700 shadow-xs dark:bg-gray-900"
                  : "text-gray-600 dark:text-gray-300"
              }`}
            >
              {bi("折叠列表菜单 (1-10)", "List Menu (1-10)")}
            </button>
          </div>

          <input
            type="text"
            value={headerText}
            onChange={(e) => setHeaderText(e.target.value)}
            placeholder={bi("可选页眉标题…", "Optional header text…")}
            className="w-full rounded-lg border border-gray-200 px-3 py-1.5 dark:border-gray-700 dark:bg-gray-800"
          />
          <textarea
            rows={2}
            data-testid="wa-interactive-body-input"
            value={bodyText}
            onChange={(e) => setBodyText(e.target.value)}
            placeholder={bi("输入互动消息正文…", "Interactive body text…")}
            className="w-full rounded-lg border border-gray-200 px-3 py-1.5 dark:border-gray-700 dark:bg-gray-800"
          />

          {kind === "button" ? (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-gray-700 dark:text-gray-200">
                  {bi(`按钮列表 (${buttons.length}/3)`, `Buttons (${buttons.length}/3)`)}
                </span>
                <button
                  type="button"
                  data-testid="wa-interactive-add-btn"
                  disabled={buttons.length >= 3}
                  onClick={addButton}
                  className="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2 py-0.5 text-[11px] font-semibold hover:bg-gray-50 disabled:opacity-40 dark:border-gray-700"
                >
                  <Plus className="h-3 w-3" />
                  <span>{bi("加按钮", "Add Button")}</span>
                </button>
              </div>
              {buttons.map((btn, idx) => (
                <div key={idx} className="flex items-center gap-2">
                  <input
                    type="text"
                    maxLength={20}
                    data-testid={`wa-interactive-btn-title-${idx}`}
                    value={btn.title}
                    onChange={(e) =>
                      setButtons(
                        buttons.map((b, i) => (i === idx ? { ...b, title: e.target.value } : b)),
                      )
                    }
                    placeholder={bi(`按钮 ${idx + 1}（<=20字）`, `Button ${idx + 1} (<=20 chars)`)}
                    className="flex-1 rounded-lg border border-gray-200 px-2.5 py-1 dark:border-gray-700 dark:bg-gray-800"
                  />
                  {buttons.length > 1 && (
                    <button
                      type="button"
                      onClick={() => setButtons(buttons.filter((_, i) => i !== idx))}
                      className="text-gray-400 hover:text-rose-600"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          ) : (
            <div className="space-y-2">
              <div className="grid grid-cols-2 gap-2">
                <input
                  type="text"
                  maxLength={20}
                  value={buttonLabel}
                  onChange={(e) => setButtonLabel(e.target.value)}
                  placeholder={bi("菜单按钮名 (<=20字)", "Menu button (<=20)")}
                  className="rounded-lg border border-gray-200 px-2.5 py-1 dark:border-gray-700 dark:bg-gray-800"
                />
                <input
                  type="text"
                  maxLength={24}
                  value={sectionTitle}
                  onChange={(e) => setSectionTitle(e.target.value)}
                  placeholder={bi("分组标题", "Section title")}
                  className="rounded-lg border border-gray-200 px-2.5 py-1 dark:border-gray-700 dark:bg-gray-800"
                />
              </div>
              <div className="flex items-center justify-between">
                <span className="font-semibold text-gray-700 dark:text-gray-200">
                  {bi(`菜单选项 (${rows.length}/10)`, `Rows (${rows.length}/10)`)}
                </span>
                <button
                  type="button"
                  disabled={rows.length >= 10}
                  onClick={addListRow}
                  className="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2 py-0.5 text-[11px] font-semibold hover:bg-gray-50 disabled:opacity-40 dark:border-gray-700"
                >
                  <Plus className="h-3 w-3" />
                  <span>{bi("加选项", "Add Row")}</span>
                </button>
              </div>
              {rows.map((row, idx) => (
                <div key={idx} className="grid grid-cols-[1fr_1fr_auto] items-center gap-1.5">
                  <input
                    type="text"
                    maxLength={24}
                    value={row.title}
                    onChange={(e) =>
                      setRows(rows.map((r, i) => (i === idx ? { ...r, title: e.target.value } : r)))
                    }
                    placeholder={bi("选项标题", "Title")}
                    className="rounded-lg border border-gray-200 px-2 py-1 dark:border-gray-700 dark:bg-gray-800"
                  />
                  <input
                    type="text"
                    maxLength={72}
                    value={row.description ?? ""}
                    onChange={(e) =>
                      setRows(
                        rows.map((r, i) =>
                          i === idx ? { ...r, description: e.target.value } : r,
                        ),
                      )
                    }
                    placeholder={bi("可选描述", "Description")}
                    className="rounded-lg border border-gray-200 px-2 py-1 dark:border-gray-700 dark:bg-gray-800"
                  />
                  {rows.length > 1 && (
                    <button
                      type="button"
                      onClick={() => setRows(rows.filter((_, i) => i !== idx))}
                      className="text-gray-400 hover:text-rose-600"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}

          <input
            type="text"
            value={footerText}
            onChange={(e) => setFooterText(e.target.value)}
            placeholder={bi("可选页脚说明…", "Optional footer text…")}
            className="w-full rounded-lg border border-gray-200 px-3 py-1.5 dark:border-gray-700 dark:bg-gray-800"
          />

          {errorMsg && (
            <p data-testid="wa-interactive-error" className="font-medium text-rose-600">
              {errorMsg}
            </p>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-gray-200 px-5 py-3 dark:border-gray-700">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-gray-200 px-3.5 py-1.5 text-[12px] font-semibold text-gray-700 dark:border-gray-700 dark:text-gray-200"
          >
            {bi("取消", "Cancel")}
          </button>
          <button
            type="button"
            data-testid="wa-interactive-send-btn"
            disabled={sending}
            onClick={() => void handleSubmit()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-blue-600 px-4 py-1.5 text-[12.5px] font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
          >
            <Send className="h-3.5 w-3.5" />
            <span>{bi("发送互动消息", "Send Interactive")}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
