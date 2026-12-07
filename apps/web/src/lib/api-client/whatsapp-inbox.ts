// WhatsApp 富媒体、模板库、互动消息、Emoji 反应与合规/Meta 双语错误解析模块。
import { bffFetch } from "@/lib/api";
import { shouldUseMockApi } from "@/lib/data-source";
import { BffApiError } from "@/lib/contracts";
import type { ConversationSummary } from "@/components/inbox/conversation-list";
import type { InboxMessage } from "@/components/inbox/message-thread";
import { mapPackBInboxMessage } from "@/lib/api-client/pack-b-inbox";
import type { MessageRead } from "@/lib/api-client/types.gen";

export interface MetaErrorExplanation {
  summary_zh: string;
  summary_en: string;
  field?: string | null;
  retryable?: boolean;
  http_status?: number;
  code?: number | null;
  subcode?: number | null;
  fbtrace_id?: string | null;
  meta_message?: string;
}

export interface WhatsAppTemplateComponent {
  type: "HEADER" | "BODY" | "FOOTER" | "BUTTONS" | string;
  text?: string;
  format?: string;
  buttons?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export interface WhatsAppTemplateItem {
  id: string;
  channel_account_id: string;
  external_template_id?: string | null;
  name: string;
  language: string;
  category: "UTILITY" | "MARKETING" | "AUTHENTICATION" | string;
  status: string;
  components: WhatsAppTemplateComponent[];
  rejected_reason?: string | null;
  last_synced_at?: string | null;
}

export interface WhatsAppTemplateCreatePayload {
  name: string;
  language?: string;
  category?: "UTILITY" | "MARKETING" | "AUTHENTICATION";
  components: WhatsAppTemplateComponent[];
  submit_to_meta?: boolean;
  status?: "APPROVED" | "PENDING";
}

export interface WhatsAppInteractiveButton {
  id: string;
  title: string;
}

export interface WhatsAppInteractiveListRow {
  id: string;
  title: string;
  description?: string;
}

export interface WhatsAppInteractiveListSection {
  title: string;
  rows: WhatsAppInteractiveListRow[];
}

export interface WhatsAppInteractivePayload {
  type: "button" | "list";
  body_text: string;
  header_text?: string;
  footer_text?: string;
  buttons?: WhatsAppInteractiveButton[];
  button_label?: string;
  sections?: WhatsAppInteractiveListSection[];
}

export interface MessageReactionItem {
  emoji: string;
  actor_type: string;
  actor_id: string;
  reacted_at?: string;
}

export interface MessageReplyToPreview {
  message_id?: string;
  external_message_id?: string;
  body_preview?: string;
  sender_type?: string;
}

const PLACEHOLDER_REGEX = /\{\{(\d+)\}\}/g;

const mockTemplatesByAccount = new Map<string, WhatsAppTemplateItem[]>();

function defaultMockTemplates(accountId: string): WhatsAppTemplateItem[] {
  return [
    {
      id: "mock-tpl-order-shipped",
      channel_account_id: accountId,
      external_template_id: "meta_tpl_shipped",
      name: "order_shipped_notice",
      language: "en_US",
      category: "UTILITY",
      status: "APPROVED",
      components: [
        {
          type: "BODY",
          text: "Hi {{1}}, your order {{2}} has shipped! Track it anytime in our portal.",
        },
        { type: "FOOTER", text: "Support Team" },
      ],
      rejected_reason: null,
      last_synced_at: new Date().toISOString(),
    },
    {
      id: "mock-tpl-csw-reengage",
      channel_account_id: accountId,
      external_template_id: "meta_tpl_reengage",
      name: "quote_followup_24h",
      language: "en_US",
      category: "UTILITY",
      status: "APPROVED",
      components: [
        {
          type: "BODY",
          text: "Hello {{1}}, we updated the quotation for {{2}}. Reply here to confirm.",
        },
      ],
      rejected_reason: null,
      last_synced_at: new Date().toISOString(),
    },
  ];
}

export function isWhatsAppChannel(channelType: string | null | undefined): boolean {
  return channelType === "whatsapp_cloud" || channelType === "whatsapp_coexistence";
}

export function isWhatsAppCswExpired(
  conversation: Pick<
    ConversationSummary,
    "channel_type" | "csw_expires_at" | "fep_expires_at"
  > | null,
  nowMs: number = Date.now(),
): boolean {
  if (!conversation || !isWhatsAppChannel(conversation.channel_type)) return false;
  const checkFuture = (iso?: string | null): boolean => {
    if (!iso) return false;
    const ms = Date.parse(iso);
    return Number.isFinite(ms) && ms > nowMs;
  };
  return !checkFuture(conversation.csw_expires_at) && !checkFuture(conversation.fep_expires_at);
}

/** 从模板 components 提取按编号排序的占位符列表（如 ["1", "2"]）。 */
export function extractTemplateVariables(
  components: readonly WhatsAppTemplateComponent[] | null | undefined,
): string[] {
  if (!Array.isArray(components)) return [];
  const nums = new Set<number>();
  for (const comp of components) {
    if (typeof comp?.text !== "string") continue;
    for (const match of comp.text.matchAll(PLACEHOLDER_REGEX)) {
      const n = Number(match[1]);
      if (Number.isFinite(n) && n >= 1) nums.add(n);
    }
  }
  return Array.from(nums)
    .sort((a, b) => a - b)
    .map(String);
}

/** 根据 {{1}} / {{2}} 填充变量渲染模板预览全文。 */
export function renderTemplateBodyPreview(
  components: readonly WhatsAppTemplateComponent[] | null | undefined,
  variables: Record<string, string>,
): string {
  if (!Array.isArray(components)) return "";
  const lines: string[] = [];
  for (const comp of components) {
    const type = String(comp?.type ?? "").toUpperCase();
    if (type !== "HEADER" && type !== "BODY" && type !== "FOOTER") continue;
    const raw = typeof comp?.text === "string" ? comp.text.trim() : "";
    if (!raw) continue;
    const rendered = raw.replace(PLACEHOLDER_REGEX, (_: string, idx: string) => {
      const v = (variables[idx] ?? "").trim();
      return v || `{{${idx}}}`;
    });
    lines.push(rendered);
  }
  return lines.join("\n\n");
}

/** 把后端 MetaErrorExplanation / 合规拒发错误码 转成可读中英提示。 */
export function formatInboxComplianceError(
  err: unknown,
  locale: "zh" | "en" = "zh",
): string {
  if (err instanceof BffApiError) {
    const detail = typeof err.detail === "string" ? err.detail : String(err.detail ?? "");
    if (detail.trim().startsWith("{")) {
      try {
        const exp = JSON.parse(detail) as Partial<MetaErrorExplanation>;
        const msg = locale === "en" ? exp.summary_en : exp.summary_zh;
        if (msg) {
          const codePart = exp.code ? ` (Code ${exp.code})` : "";
          return `${msg}${codePart}`;
        }
      } catch {
        // Ignore non-JSON string detail
      }
    }
    if (detail.includes("CSW") || err.code === "ERR_WHATSAPP_CSW_EXPIRED") {
      return locale === "en"
        ? "24-hour WhatsApp window expired — choose an approved WhatsApp template message below."
        : "已超过 WhatsApp 24 小时客服回复窗口，无法发送普通文本/媒体，请改用下方「WhatsApp 模板」联系买家。";
    }
    if (detail.includes("ERR_WHATSAPP_CREDENTIALS_MISSING")) {
      return locale === "en"
        ? "WhatsApp Cloud API credentials are not configured yet. Connect WABA & Token in Settings or create a local approved template."
        : "当前 WhatsApp 账号尚未配置 WABA / Access Token 凭据；可在设置页完成绑定，或先在模板选择器新建本地审批模板体验。";
    }
    return `${err.code}: ${detail}`;
  }
  if (err instanceof Error && err.message) return err.message;
  return locale === "en" ? "Operation failed. Please retry." : "操作失败，请重试。";
}

export async function fetchWhatsAppTemplates(
  accountId: string,
  params: { status_filter?: string; q?: string; limit?: number; offset?: number } = {},
): Promise<{ items: WhatsAppTemplateItem[]; total: number }> {
  if (!accountId) return { items: [], total: 0 };
  if (shouldUseMockApi()) {
    const list = mockTemplatesByAccount.get(accountId) ?? defaultMockTemplates(accountId);
    mockTemplatesByAccount.set(accountId, list);
    const q = (params.q ?? "").trim().toLowerCase();
    const filtered = list.filter((item) => {
      if (params.status_filter && item.status !== params.status_filter) return false;
      if (q && !item.name.toLowerCase().includes(q)) return false;
      return true;
    });
    return { items: filtered, total: filtered.length };
  }
  const sp = new URLSearchParams();
  if (params.status_filter) sp.set("status_filter", params.status_filter);
  if (params.q) sp.set("q", params.q);
  if (params.limit) sp.set("limit", String(params.limit));
  if (params.offset) sp.set("offset", String(params.offset));
  const qs = sp.toString();
  return bffFetch<{ items: WhatsAppTemplateItem[]; total: number }>(
    `/v1/channels/whatsapp/accounts/${encodeURIComponent(accountId)}/templates${qs ? `?${qs}` : ""}`,
  );
}

export async function syncWhatsAppTemplates(
  accountId: string,
): Promise<{ synced_count: number; items: WhatsAppTemplateItem[] }> {
  if (shouldUseMockApi()) {
    const items = mockTemplatesByAccount.get(accountId) ?? defaultMockTemplates(accountId);
    mockTemplatesByAccount.set(accountId, items);
    return { synced_count: items.length, items };
  }
  return bffFetch<{ synced_count: number; items: WhatsAppTemplateItem[] }>(
    `/v1/channels/whatsapp/accounts/${encodeURIComponent(accountId)}/templates/sync`,
    { method: "POST" },
  );
}

export async function createWhatsAppTemplate(
  accountId: string,
  payload: WhatsAppTemplateCreatePayload,
): Promise<WhatsAppTemplateItem> {
  if (shouldUseMockApi()) {
    const normalized = payload.name.toLowerCase().replace(/[^a-z0-9_]+/g, "_");
    const created: WhatsAppTemplateItem = {
      id: `mock-tpl-${Date.now()}`,
      channel_account_id: accountId,
      name: normalized || "custom_template",
      language: payload.language ?? "en_US",
      category: payload.category ?? "UTILITY",
      status: payload.status ?? "APPROVED",
      components: payload.components,
      last_synced_at: new Date().toISOString(),
    };
    const list = mockTemplatesByAccount.get(accountId) ?? defaultMockTemplates(accountId);
    mockTemplatesByAccount.set(accountId, [created, ...list]);
    return created;
  }
  return bffFetch<WhatsAppTemplateItem>(
    `/v1/channels/whatsapp/accounts/${encodeURIComponent(accountId)}/templates`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function reactToInboxMessage(
  conversationId: string,
  messageId: string,
  emoji: string,
): Promise<InboxMessage> {
  if (shouldUseMockApi()) {
    return {
      id: messageId,
      conversation_id: conversationId,
      channel_type: "whatsapp_cloud",
      direction: "inbound",
      sender_type: "customer",
      content_type: "text",
      body_text: "",
      delivery_status: "delivered",
      source_timestamp: new Date().toISOString(),
      reactions: emoji ? [{ emoji, actor_type: "human_user", actor_id: "me" }] : [],
    };
  }
  const updated = await bffFetch<MessageRead>(
    `/v1/inbox/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/reactions`,
    {
      method: "POST",
      body: JSON.stringify({ emoji }),
    },
  );
  return mapPackBInboxMessage(updated);
}
