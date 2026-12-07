"use client";

import React, { useState } from "react";
import {
  AlertTriangle,
  Clock,
  Download,
  Eye,
  EyeOff,
  FileText,
  Globe,
  Languages,
  Loader2,
  Lock,
  MessageSquare,
  PanelRight,
  Pin,
  Reply,
  StickyNote,
  Tag,
} from "lucide-react";
import {
  initialsOf,
  type ConversationSummary,
} from "@/components/inbox/conversation-list";
import {
  computeBuyerLocalTimeInfo,
  type ChannelType,
  type DeliveryStatus,
  type MessageContentType,
  type MessageDirection,
  type MessageSenderType,
} from "@/lib/contracts";
import {
  formatAttachmentSize,
  inboxAttachmentUrl,
  translateBubbleText,
} from "@/lib/api-client/pack-b-inbox";
import type {
  MessageReactionItem,
  MessageReplyToPreview,
  MetaErrorExplanation,
  WhatsAppInteractivePayload,
} from "@/lib/api-client/whatsapp-inbox";

/** 附件投影（契约 attachments 为自由 JSON，后端实际下发这四个字段）。 */
import { useI18n } from "@/lib/i18n";

const QUICK_REACTION_EMOJIS = ["👍", "❤️", "😂", "🙏", "✅"] as const;
export interface InboxAttachment {
  filename?: string;
  mime_type?: string;
  size_bytes?: number;
  download_url?: string;
  storage_key?: string | null;
}

export interface InboxMessage {
  id: string;
  conversation_id: string;
  channel_type: ChannelType;
  external_message_id?: string | null;
  direction: MessageDirection;
  sender_type: MessageSenderType;
  content_type: MessageContentType;
  body_text: string;
  body_sanitized_html?: string | null;
  detected_language?: string | null;
  translated_text_zh?: string | null;
  translated_text_en?: string | null;
  delivery_status: DeliveryStatus;
  source_timestamp: string;
  /** Pack B：图片 / PDF / 音视频附件（缺省即纯文本消息）。 */
  attachments?: InboxAttachment[];
  reply_to?: MessageReplyToPreview;
  reactions?: MessageReactionItem[];
  interactive?: WhatsAppInteractivePayload;
  error_explanation?: MetaErrorExplanation;
  template_name?: string | null;
  template_language?: string | null;
}

/**
 * 12 个「买家站内私信 IM」渠道：Shopee / Lazada / Temu / SHEIN / AliExpress /
 * Ozon / Walmart / Mercado Libre / TikTok Shop / eBay / Amazon SP-API /
 * Alibaba 国际站。
 *
 * 取值与后端 `MARKETPLACE_IM_CHANNELS`
 * （`apps/backend/src/erp_core/channels/adapters/marketplace_im.py`）以及
 * `ChannelTypeSchema` 一字不差，前端据此在会话头部标注「回复走平台买家 IM」。
 * 注意：`amazon` 的渠道键叫 `amazon_sp`，`alibaba_intl` 的渠道键叫 `alibaba_email`。
 */
export const MARKETPLACE_IM_CHANNEL_TYPES = new Set([
  "shopee",
  "lazada",
  "temu",
  "shein",
  "aliexpress",
  "ozon",
  "walmart",
  "mercado_libre",
  "tiktok_shop",
  "ebay",
  "amazon_sp",
  "alibaba_email",
]);

/** 该渠道是否属于「买家站内私信 IM」渠道（决定是否渲染 IM 徽标与输入框提示）。 */
export function isMarketplaceImChannel(channelType: string | null | undefined): boolean {
  return typeof channelType === "string" && MARKETPLACE_IM_CHANNEL_TYPES.has(channelType);
}

function isImageAttachment(attachment: InboxAttachment): boolean {
  if (attachment.mime_type?.startsWith("image/")) return true;
  return /\.(png|jpe?g|gif|webp|bmp|svg|heic)$/i.test(attachment.filename ?? "");
}

function isAudioAttachment(attachment: InboxAttachment): boolean {
  if (attachment.mime_type?.startsWith("audio/")) return true;
  return /\.(ogg|opus|mp3|m4a|aac|amr|wav|webm)$/i.test(attachment.filename ?? "");
}

function isVideoAttachment(attachment: InboxAttachment): boolean {
  if (attachment.mime_type?.startsWith("video/")) return true;
  return /\.(mp4|3gp|mov|m4v)$/i.test(attachment.filename ?? "");
}

function groupReactions(reactions: readonly MessageReactionItem[] | undefined) {
  const counts = new Map<string, number>();
  for (const r of reactions ?? []) {
    if (!r.emoji) continue;
    counts.set(r.emoji, (counts.get(r.emoji) ?? 0) + 1);
  }
  return Array.from(counts.entries());
}

export function MessageThread({
  conversation,
  messages,
  onToggleDrawer,
  headerActions,
  onReplyToMessage,
  onReactMessage,
}: {
  conversation: ConversationSummary | null;
  messages: InboxMessage[];
  onToggleDrawer: () => void;
  /** 会话级操作槽（置顶 / 标签管理），由 /inbox 页面注入。 */
  headerActions?: React.ReactNode;
  /** 点击「引用回复」时的回调。 */
  onReplyToMessage?: (msg: InboxMessage) => void;
  /** 点击或切换表情反应时的回调。 */
  onReactMessage?: (msg: InboxMessage, emoji: string) => void;
}) {
  const { locale, t, bi } = useI18n();
  const [expandedTranslations, setExpandedTranslations] = useState<Record<string, boolean>>({});
  // Pack B：一键气泡翻译的结果缓存（按 message.id），以及每条的加载/隐藏状态。
  const [bubbleTranslations, setBubbleTranslations] = useState<Record<string, string>>({});
  const [hiddenBubbleTranslations, setHiddenBubbleTranslations] = useState<
    Record<string, boolean>
  >({});
  const [translatingId, setTranslatingId] = useState<string | null>(null);
  const [translateError, setTranslateError] = useState<Record<string, string>>({});

  if (!conversation) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-2 bg-gray-50 text-[13px] font-medium text-gray-600 dark:bg-gray-950 dark:text-gray-400">
        <span className="grid h-12 w-12 place-items-center rounded-2xl border border-dashed border-gray-300 bg-white text-gray-400 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-500">
          <PanelRight className="h-5 w-5" />
        </span>
        {bi("选择左侧一条会话开始沟通。", "Select a conversation to begin.")}
      </div>
    );
  }

  const localTimeInfo = computeBuyerLocalTimeInfo(conversation.iana_timezone);

  function toggleTranslation(msgId: string) {
    setExpandedTranslations((prev) => ({ ...prev, [msgId]: !prev[msgId] }));
  }

  async function runBubbleTranslation(msg: InboxMessage) {
    if (!msg.body_text.trim()) return;
    setTranslatingId(msg.id);
    setTranslateError((prev) => {
      const next = { ...prev };
      delete next[msg.id];
      return next;
    });
    try {
      const translated = await translateBubbleText(msg.body_text, "zh");
      setBubbleTranslations((prev) => ({ ...prev, [msg.id]: translated }));
      setHiddenBubbleTranslations((prev) => ({ ...prev, [msg.id]: false }));
    } catch (error) {
      setTranslateError((prev) => ({
        ...prev,
        [msg.id]:
          error instanceof Error && error.message
            ? error.message
            : bi("翻译失败，请重试。", "Translation failed. Please retry."),
      }));
    } finally {
      setTranslatingId(null);
    }
  }

  const conversationTags = conversation.tags ?? [];

  return (
    <div
      data-testid="inbox-message-thread"
      className="flex min-h-0 flex-1 flex-col bg-gray-50 dark:bg-gray-950"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-200 bg-white px-4 py-2.5 dark:border-gray-800 dark:bg-gray-900">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span
            aria-hidden="true"
            className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-blue-100 text-[11.5px] font-bold text-blue-700 ring-1 ring-blue-200 dark:bg-blue-500/15 dark:text-blue-300 dark:ring-blue-500/30"
          >
            {initialsOf(conversation.customer_name)}
          </span>
          <h2 className="truncate text-[14px] font-bold text-gray-900 dark:text-gray-100">
            {conversation.customer_name}
          </h2>
          {conversation.is_pinned && (
            <Pin
              aria-hidden="true"
              data-testid="conversation-header-pin"
              className="h-3.5 w-3.5 shrink-0 rotate-45 text-blue-600"
            />
          )}
          {conversation.country_code && (
            <span className="rounded-md bg-gray-100 px-1.5 py-0.5 text-[10.5px] font-semibold text-gray-700 ring-1 ring-gray-200/70 dark:bg-gray-800 dark:text-gray-200 dark:ring-gray-700">
              {conversation.country_code}
            </span>
          )}
          {conversation.channel_type && (
            <span className="rounded-md bg-white px-1.5 py-0.5 text-[10.5px] font-medium text-gray-600 ring-1 ring-gray-200 dark:bg-gray-900 dark:text-gray-300 dark:ring-gray-700">
              {conversation.channel_type}
            </span>
          )}
          {/* 买家站内私信 IM：让客服一眼看清「回复会直接通过平台买家消息 API 送达」。 */}
          {isMarketplaceImChannel(conversation.channel_type) && (
            <span
              data-testid="marketplace-im-channel-badge"
              data-marketplace-im-channel={conversation.channel_type}
              title={bi(
                "该平台不支持外部邮箱 / 短信回访，回复一律通过平台买家站内私信 API 送达。",
                "Replies are delivered through this marketplace's buyer messaging API, not email or SMS."
              )}
              className="inline-flex items-center gap-1 rounded-full border border-violet-200 bg-violet-50 px-2 py-0.5 text-[10.5px] font-semibold text-violet-700 dark:border-violet-500/30 dark:bg-violet-500/10 dark:text-violet-300"
            >
              <MessageSquare className="h-2.5 w-2.5 shrink-0" />
              <span>{bi("站内私信 IM", "Marketplace Buyer IM")}</span>
            </span>
          )}
          {conversationTags.length > 0 && (
            <span className="flex flex-wrap items-center gap-1">
              {conversationTags.map((tag) => (
                <span
                  key={tag}
                  data-testid={`conversation-header-tag-${tag}`}
                  className="inline-flex items-center gap-0.5 rounded-md bg-blue-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-blue-700 ring-1 ring-blue-200/80 dark:bg-blue-500/10 dark:text-blue-300 dark:ring-blue-500/30"
                >
                  <Tag className="h-2.5 w-2.5" />
                  {tag}
                </span>
              ))}
            </span>
          )}
          {localTimeInfo && (
            <span
              data-testid="buyer-local-time-badge"
              className="inline-flex items-center gap-1 rounded-full border border-gray-200 bg-gray-50 px-2 py-0.5 text-[11px] font-medium tabular-nums text-gray-700 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-300"
            >
              <Clock className="h-3 w-3 text-gray-500" />
              <span>
                {t("localTime")} {localTimeInfo.formattedTime} ({localTimeInfo.ianaTimezone})
              </span>
            </span>
          )}
          {localTimeInfo?.isQuietHours && (
            <span
              data-testid="quiet-hours-pill"
              className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300"
            >
              {t("quietHours")} (21:00–08:00)
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {headerActions}
          <button
            type="button"
            onClick={onToggleDrawer}
            className="inline-flex items-center gap-1 rounded-xl border border-gray-200 bg-white px-3 py-1 text-[12px] font-medium text-gray-700 transition-colors hover:border-blue-200 hover:bg-blue-50 hover:text-blue-700 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-300 dark:hover:border-blue-500/40 dark:hover:bg-blue-500/10 dark:hover:text-blue-300"
          >
            <PanelRight className="h-3.5 w-3.5" />
            <span>{bi("客户上下文", "Context")}</span>
          </button>
        </div>
      </div>

      <div className="flex-1 space-y-3.5 overflow-y-auto px-4 py-4">
        {messages.map((msg) => {
          const isInternalNote = msg.direction === "internal_note";
          const isOutbound = msg.direction === "outbound";
          const isInboundCustomer = msg.direction === "inbound";
          const translationText =
            locale === "zh" ? msg.translated_text_zh : msg.translated_text_en;
          const isExpanded = Boolean(expandedTranslations[msg.id]);
          const bubbleTranslation = bubbleTranslations[msg.id];
          const bubbleTranslationHidden = Boolean(hiddenBubbleTranslations[msg.id]);
          const attachments = msg.attachments ?? [];

          return (
            <div
              key={msg.id}
              data-testid={`message-bubble-${msg.id}`}
              className={`flex flex-col ${isOutbound ? "items-end" : "items-start"}`}
            >
              <div
                className={`max-w-2xl rounded-2xl border px-3.5 py-2.5 text-[13px] leading-6 ${
                  isInternalNote
                    ? "border-amber-200 bg-amber-50/90 text-amber-950 shadow-[0_1px_2px_rgba(180,83,9,0.08)] dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-100"
                    : isOutbound
                      ? "rounded-br-md border-blue-600 bg-blue-600 text-white shadow-[0_6px_18px_-8px_rgba(37,99,235,0.45)]"
                      : "rounded-bl-md border-gray-200 bg-white text-gray-900 shadow-[0_2px_8px_-4px_rgba(15,23,42,0.18)] dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100"
                }`}
              >
                <div
                  className={`mb-1 flex items-center gap-2 text-[10.5px] font-medium ${
                    isInternalNote
                      ? "text-amber-800 dark:text-amber-300"
                      : isOutbound
                        ? "text-blue-100"
                        : "text-gray-500 dark:text-gray-400"
                  }`}
                >
                  {isInternalNote && <StickyNote className="h-3 w-3" />}
                  <span>{msg.sender_type}</span>
                  {msg.detected_language && (
                    <span
                      className={`inline-flex items-center gap-0.5 rounded px-1 py-px ring-1 ${
                        isOutbound
                          ? "bg-white/15 text-white ring-white/25"
                          : "bg-gray-100 text-gray-700 ring-gray-200 dark:bg-gray-700 dark:text-gray-200 dark:ring-gray-600"
                      }`}
                    >
                      <Globe className="h-2.5 w-2.5" />
                      [{msg.detected_language}]
                    </span>
                  )}
                  <span className="tabular-nums">
                    {new Date(msg.source_timestamp).toLocaleTimeString()}
                  </span>
                </div>

                {msg.reply_to && (
                  <div
                    data-testid={`message-quote-strip-${msg.id}`}
                    className={`mb-2 rounded-lg border-l-2 px-2 py-1 text-[11px] ${
                      isOutbound
                        ? "border-blue-200 bg-white/15 text-blue-50"
                        : "border-emerald-500 bg-gray-100 text-gray-700 dark:bg-gray-900 dark:text-gray-300"
                    }`}
                  >
                    <p className="font-semibold opacity-80">
                      {bi("引用回复", "Replying to")} {msg.reply_to.sender_type ?? ""}
                    </p>
                    <p className="line-clamp-2 opacity-90">
                      {msg.reply_to.body_preview || bi("(消息内容)", "(Quoted message)")}
                    </p>
                  </div>
                )}

                {msg.content_type === "template" && msg.template_name && (
                  <div
                    data-testid={`message-template-badge-${msg.id}`}
                    className={`mb-1.5 inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      isOutbound
                        ? "bg-white/15 text-white"
                        : "bg-emerald-50 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-200"
                    }`}
                  >
                    <FileText className="h-2.5 w-2.5" />
                    <span>
                      {msg.template_name} ({msg.template_language || "en_US"})
                    </span>
                  </div>
                )}

                <p className="whitespace-pre-wrap">{msg.body_text}</p>

                {msg.interactive && (
                  <div
                    data-testid={`message-interactive-card-${msg.id}`}
                    className={`mt-2 space-y-1.5 rounded-xl border p-2 text-[11.5px] ${
                      isOutbound
                        ? "border-white/25 bg-white/10 text-white"
                        : "border-gray-200 bg-gray-50 text-gray-800 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-200"
                    }`}
                  >
                    {msg.interactive.header_text && (
                      <p className="font-bold">{msg.interactive.header_text}</p>
                    )}
                    {msg.interactive.type === "button" &&
                      Array.isArray(msg.interactive.buttons) && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {msg.interactive.buttons.map((b) => (
                            <span
                              key={b.id}
                              className={`rounded-lg border px-2 py-0.5 text-[11px] font-semibold ${
                                isOutbound
                                  ? "border-white/30 bg-white/15"
                                  : "border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-200"
                              }`}
                            >
                              {b.title}
                            </span>
                          ))}
                        </div>
                      )}
                    {msg.interactive.type === "list" &&
                      Array.isArray(msg.interactive.sections) && (
                        <div className="space-y-1 pt-1">
                          <span className="inline-block rounded bg-black/10 px-1.5 py-0.5 text-[10.5px] font-semibold">
                            {msg.interactive.button_label || bi("列表选项", "List Menu")}
                          </span>
                          {msg.interactive.sections.map((sec, sIdx) => (
                            <div key={sIdx} className="text-[11px] opacity-90">
                              <p className="font-semibold">{sec.title}</p>
                              <ul className="list-inside list-disc">
                                {sec.rows.map((r) => (
                                  <li key={r.id}>
                                    {r.title}
                                    {r.description ? ` — ${r.description}` : ""}
                                  </li>
                                ))}
                              </ul>
                            </div>
                          ))}
                        </div>
                      )}
                  </div>
                )}

                {attachments.length > 0 && (
                  <div
                    data-testid={`message-attachments-${msg.id}`}
                    className="mt-2 flex flex-col gap-1.5"
                  >
                    {attachments.map((attachment, index) => {
                      const href = inboxAttachmentUrl(attachment.download_url);
                      const label =
                        attachment.filename ||
                        bi(`附件 ${index + 1}`, `Attachment ${index + 1}`);
                      if (isImageAttachment(attachment) && href) {
                        return (
                          <a
                            key={`${msg.id}-attachment-${index}`}
                            data-testid={`message-attachment-image-${msg.id}-${index}`}
                            href={href}
                            target="_blank"
                            rel="noreferrer noopener"
                            title={bi("点击查看原图", "Open full image")}
                            className="block w-fit overflow-hidden rounded-xl border border-gray-200 bg-gray-50 shadow-[0_2px_8px_-4px_rgba(15,23,42,0.25)] transition-transform duration-150 hover:scale-[1.01] dark:border-gray-700 dark:bg-gray-900"
                          >
                            {/* 契约附件地址需带 Cookie 走 BFF，故不用 next/image 优化器。 */}
                            <img
                              src={href}
                              alt={label}
                              className="max-h-52 max-w-[260px] object-cover"
                            />
                          </a>
                        );
                      }
                      if (isAudioAttachment(attachment) && href) {
                        return (
                          <div
                            key={`${msg.id}-attachment-${index}`}
                            data-testid={`message-attachment-audio-${msg.id}-${index}`}
                            className="rounded-xl border border-gray-200/70 bg-black/5 p-2 dark:border-gray-700 dark:bg-gray-900/80"
                          >
                            <audio controls preload="none" src={href} className="h-8 max-w-[260px]" />
                            <p className="mt-1 truncate text-[10.5px] opacity-80">{label}</p>
                          </div>
                        );
                      }
                      if (isVideoAttachment(attachment) && href) {
                        return (
                          <div
                            key={`${msg.id}-attachment-${index}`}
                            data-testid={`message-attachment-video-${msg.id}-${index}`}
                            className="overflow-hidden rounded-xl border border-gray-200 bg-black dark:border-gray-700"
                          >
                            <video
                              controls
                              preload="metadata"
                              src={href}
                              className="max-h-52 max-w-[280px]"
                            />
                          </div>
                        );
                      }
                      const sizeLabel = formatAttachmentSize(attachment.size_bytes);
                      return (
                        <a
                          key={`${msg.id}-attachment-${index}`}
                          data-testid={`message-attachment-file-${msg.id}-${index}`}
                          href={href || undefined}
                          download={attachment.filename || undefined}
                          target="_blank"
                          rel="noreferrer noopener"
                          className={`inline-flex w-fit max-w-full items-center gap-1.5 rounded-xl border px-2 py-1 text-[11.5px] font-semibold transition-colors ${
                            isOutbound
                              ? "border-white/25 bg-white/10 text-white hover:bg-white/15"
                              : "border-gray-200 bg-gray-50 text-gray-800 hover:bg-gray-100 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-200 dark:hover:bg-gray-800"
                          }`}
                        >
                          <Download className="h-3 w-3 shrink-0" />
                          <span className="max-w-[200px] truncate">{label}</span>
                          {sizeLabel && (
                            <span className="shrink-0 tabular-nums opacity-70">
                              {sizeLabel}
                            </span>
                          )}
                        </a>
                      );
                    })}
                  </div>
                )}

                {translationText && (
                  <div
                    className={`mt-2 border-t pt-1.5 ${
                      isOutbound ? "border-white/25" : "border-gray-200 dark:border-gray-700"
                    }`}
                  >
                    <button
                      type="button"
                      data-testid={`toggle-msg-translation-${msg.id}`}
                      onClick={() => toggleTranslation(msg.id)}
                      className="inline-flex items-center gap-1 text-[11px] font-semibold underline decoration-dotted underline-offset-2"
                    >
                      {isExpanded ? <EyeOff className="h-3 w-3" /> : <Eye className="h-3 w-3" />}
                      <span>{isExpanded ? t("hideTranslation") : t("showTranslation")}</span>
                    </button>
                    {isExpanded && (
                      <p
                        className={`mt-1 rounded-lg px-2 py-1.5 text-[12px] ${
                          isOutbound
                            ? "bg-white/12 text-white"
                            : "bg-gray-50 text-gray-800 dark:bg-gray-900 dark:text-gray-200"
                        }`}
                      >
                        {translationText}
                      </p>
                    )}
                  </div>
                )}

                {isOutbound && (
                  <div className="mt-1 flex items-center justify-end gap-1 text-[10px] font-medium text-blue-100">
                    <Lock className="h-2.5 w-2.5" />
                    <span>{msg.delivery_status}</span>
                  </div>
                )}

                {msg.error_explanation && (
                  <div
                    data-testid={`message-meta-error-${msg.id}`}
                    className="mt-2 rounded-xl border border-rose-300 bg-rose-50 px-2.5 py-2 text-[11.5px] text-rose-900 dark:border-rose-500/40 dark:bg-rose-950/60 dark:text-rose-100"
                  >
                    <div className="flex items-start gap-1.5 font-semibold">
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" />
                      <span>
                        {locale === "en"
                          ? msg.error_explanation.summary_en
                          : msg.error_explanation.summary_zh}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-2 text-[10px] opacity-80">
                      {msg.error_explanation.code != null && (
                        <span>Code {msg.error_explanation.code}</span>
                      )}
                      {msg.error_explanation.fbtrace_id && (
                        <span>fbtrace: {msg.error_explanation.fbtrace_id}</span>
                      )}
                      <span>
                        {msg.error_explanation.retryable
                          ? bi("可稍后自动重试", "Retryable")
                          : bi("需修正配置或用模板重发", "Requires action")}
                      </span>
                    </div>
                  </div>
                )}

                {groupReactions(msg.reactions).length > 0 && (
                  <div
                    data-testid={`message-reactions-${msg.id}`}
                    className="mt-1.5 flex flex-wrap gap-1"
                  >
                    {groupReactions(msg.reactions).map(([emoji, count]) => (
                      <button
                        key={emoji}
                        type="button"
                        onClick={() => onReactMessage?.(msg, emoji)}
                        className={`inline-flex items-center gap-0.5 rounded-full border px-1.5 py-0.5 text-[11px] font-semibold ${
                          isOutbound
                            ? "border-white/30 bg-white/15 text-white hover:bg-white/25"
                            : "border-gray-200 bg-gray-50 text-gray-800 hover:bg-gray-100 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-200"
                        }`}
                      >
                        <span>{emoji}</span>
                        {count > 1 && <span className="tabular-nums">{count}</span>}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {(onReplyToMessage || onReactMessage) && !isInternalNote && (
                <div className="mt-1 flex items-center gap-1 text-[10.5px]">
                  {onReplyToMessage && (
                    <button
                      type="button"
                      data-testid={`reply-to-msg-${msg.id}`}
                      onClick={() => onReplyToMessage(msg)}
                      className="inline-flex items-center gap-1 rounded-md border border-gray-200 bg-white px-1.5 py-0.5 font-medium text-gray-600 hover:border-blue-200 hover:text-blue-700 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-300"
                    >
                      <Reply className="h-2.5 w-2.5" />
                      <span>{bi("引用回复", "Quote")}</span>
                    </button>
                  )}
                  {onReactMessage &&
                    QUICK_REACTION_EMOJIS.map((emoji) => (
                      <button
                        key={emoji}
                        type="button"
                        data-testid={`react-msg-${msg.id}-${emoji}`}
                        aria-label={bi(`添加表情 ${emoji}`, `React ${emoji}`)}
                        onClick={() => onReactMessage(msg, emoji)}
                        className="rounded-md border border-gray-200 bg-white px-1.5 py-0.5 hover:border-blue-200 hover:bg-blue-50 dark:border-gray-700 dark:bg-gray-800"
                      >
                        {emoji}
                      </button>
                    ))}
                </div>
              )}

              {isInboundCustomer && msg.body_text.trim().length > 0 && (
                <div className="mt-1 flex flex-col items-start gap-1">
                  <button
                    type="button"
                    data-testid={`translate-msg-${msg.id}`}
                    aria-label={bi("把这条买家消息译成中文", "Translate this buyer message to Chinese")}
                    disabled={translatingId === msg.id}
                    onClick={() => void runBubbleTranslation(msg)}
                    className="inline-flex items-center gap-1 rounded-lg border border-blue-200 bg-blue-50/80 px-2 py-0.5 text-[11px] font-semibold text-blue-700 transition-colors hover:bg-blue-100 disabled:opacity-60 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300 dark:hover:bg-blue-500/15"
                  >
                    {translatingId === msg.id ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Languages className="h-3 w-3" />
                    )}
                    <span>{bi("译成中文", "Translate to ZH")}</span>
                  </button>

                  {translateError[msg.id] && (
                    <p
                      role="alert"
                      data-testid={`translate-msg-error-${msg.id}`}
                      className="rounded-lg border border-rose-200 bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
                    >
                      {translateError[msg.id]}
                    </p>
                  )}

                  {bubbleTranslation && !bubbleTranslationHidden && (
                    <div
                      data-testid={`translated-bubble-${msg.id}`}
                      className="max-w-2xl rounded-2xl rounded-tl-md border border-blue-200 bg-blue-50/85 px-3 py-1.5 text-[12.5px] leading-6 text-blue-950 shadow-[0_2px_8px_-4px_rgba(37,99,235,0.25)] dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-100"
                    >
                      <div className="mb-0.5 flex items-center gap-1.5 text-[10px] font-semibold text-blue-700 dark:text-blue-300">
                        <Languages className="h-2.5 w-2.5" />
                        <span>{bi("中文译文", "Chinese translation")}</span>
                        <button
                          type="button"
                          data-testid={`hide-translated-bubble-${msg.id}`}
                          onClick={() =>
                            setHiddenBubbleTranslations((prev) => ({
                              ...prev,
                              [msg.id]: true,
                            }))
                          }
                          className="ml-auto inline-flex items-center gap-0.5 rounded px-1 py-px font-semibold text-blue-700/80 hover:bg-blue-100 hover:text-blue-900 dark:text-blue-300/90 dark:hover:bg-blue-500/15 dark:hover:text-blue-200"
                        >
                          <EyeOff className="h-2.5 w-2.5" />
                          {bi("隐藏", "Hide")}
                        </button>
                      </div>
                      <p className="whitespace-pre-wrap">{bubbleTranslation}</p>
                    </div>
                  )}

                  {bubbleTranslation && bubbleTranslationHidden && (
                    <button
                      type="button"
                      data-testid={`show-translated-bubble-${msg.id}`}
                      onClick={() =>
                        setHiddenBubbleTranslations((prev) => ({
                          ...prev,
                          [msg.id]: false,
                        }))
                      }
                      className="inline-flex items-center gap-1 text-[11px] font-semibold text-blue-700 underline decoration-dotted underline-offset-2 dark:text-blue-300"
                    >
                      <Eye className="h-3 w-3" />
                      {bi("显示译文", "Show translation")}
                    </button>
                  )}
                </div>
              )}
            </div>
          );
        })}
        {messages.length === 0 && (
          <p className="rounded-2xl border border-dashed border-gray-300 bg-white/70 py-8 text-center text-[12px] font-medium text-gray-600 dark:border-gray-700 dark:bg-gray-900/60 dark:text-gray-400">
            {bi("该会话还没有消息。", "No messages in this conversation yet.")}
          </p>
        )}
      </div>
    </div>
  );
}
