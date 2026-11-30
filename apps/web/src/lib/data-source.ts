import {
  getB2bOpportunities,
  getB2bQuotes,
  getCatalogVariants,
  getFinanceOverview,
  getInventoryBalances,
  getInventoryLedger,
  getOnboardingState,
  getOrderDetail,
  getOrders,
  getVariantMappings,
  getConversations,
  getConversationMessages,
  type B2bOpportunityApiItem,
  type B2bQuoteApiItem,
  type CatalogVariantApiItem,
  type ChannelAccountApiItem,
  type ConsentLogApiItem,
  type DlqEventApiItem,
  type FinanceOverviewApiItem,
  type InventoryBalanceApiItem,
  type InventoryLedgerApiItem,
  type OnboardingStateApiItem,
  type OrderDetailApiItem,
  type OrderSummaryApiItem,
  type PlatformSkuMappingApiItem,
  type SuppressionLogApiItem,
} from "@/lib/api-client/live-client";
import {
  fetchCapabilities as liveFetchCapabilities,
  fetchKbDocuments as liveFetchKbDocuments,
  connectEmailChannel as liveConnectEmailChannel,
  connectInstagramChannel as liveConnectInstagramChannel,
  connectMessengerChannel as liveConnectMessengerChannel,
  connectShopifyCustomApp as liveConnectShopifyCustomApp,
  connectShopline as liveConnectShopline,
  connectShoplazza as liveConnectShoplazza,
  connectTelegramChannel as liveConnectTelegramChannel,
  connectTikTokShop as liveConnectTikTokShop,
  connectWebLivechat as liveConnectWebLivechat,
  connectWhatsAppDirect as liveConnectWhatsAppDirect,
  connectWhatsAppEmbedded as liveConnectWhatsAppEmbedded,
  connectWooCommerce as liveConnectWooCommerce,
  disconnectChannelAccount as liveDisconnectChannelAccount,
  fetchChannelAccounts as liveFetchChannelAccounts,
  fetchChannelConsents as liveFetchChannelConsents,
  fetchChannelDlq as liveFetchChannelDlq,
  fetchChannelSuppressions as liveFetchChannelSuppressions,
  fetchPendingProposalsCount as liveFetchPendingProposalsCount,
  fetchPiTemplateSettings as liveFetchPiTemplateSettings,
  fetchTeamMembers as liveFetchTeamMembers,
  fetchWallet as liveFetchWallet,
  inviteTeamMember as liveInviteTeamMember,
  listProposals,
  proposeGroundedReply as liveProposeGroundedReply,
  quotePdfDownloadUrl,
  sendQuotePiEmail as liveSendQuotePiEmail,
  updateChannelAiTakeover as liveUpdateChannelAiTakeover,
  updateChannelOwnership as liveUpdateChannelOwnership,
  updatePiTemplateSettings as liveUpdatePiTemplateSettings,
  type BillingWalletResponse,
  type CapabilityConfigItem,
  type KbDocumentItem,
  type PiTemplateSettings,
  type SendQuotePiEmailPayload,
  type SendQuotePiEmailResponse,
} from "@/lib/api-client/live-client";

import type {
  AiCapability,
  AutonomyLevel,
  PaginatedResponse,
  ProposalStatus,
  ProposalType,
} from "@/lib/contracts";
import {
  mockCapabilities,
  mockChannelAccounts,
  mockChannelConnectResults,
  mockChannelConsents,
  mockChannelDlq,
  mockChannelSuppressions,
  mockConversationsPage,
  mockFinanceOverview,
  mockGroundedProposal,
  mockInventoryBalancesPage,
  mockInventoryLedgerPage,
  mockKbDocuments,
  mockMessagesPage,
  mockOnboardingState,
  mockOpportunitiesPage,
  mockOrderDetail,
  mockOrdersPage,
  mockPiTemplateSettings,
  mockProposals,
  mockQuotesPage,
  mockSendPiEmailResponse,
  mockVariantDetail,
  mockVariantsPage,
  mockTeamMembers,
  mockWallet,
} from "@/lib/mock-fixtures";
import type {
  ChannelVisibilityScope,
  DisconnectChannelResponse,
  EmailConnectPayload,
  InstagramConnectPayload,
  InviteTeamMemberPayload,
  MarketplaceChannelKey,
  MarketplaceConnectRequest,
  MessengerConnectPayload,
  MessagingConnectPayload,
  MessagingConnectResult,
  MessagingProviderKind,
  ShopifyCustomAppConnectPayload,
  ShoplineConnectPayload,
  ShoplazzaConnectPayload,
  TeamMemberApiItem,
  TelegramConnectPayload,
  TikTokShopConnectPayload,
  UpdateChannelOwnershipPayload,
  WebLivechatConnectPayload,
  WhatsAppDirectConnectPayload,
  WhatsAppEmbeddedSignupPayload,
  WooCommerceConnectPayload,
} from "@/lib/api-client/live-client";
import type { AiProposalItem } from "@/components/ai/proposal-review-card";
import type { ConversationSummary } from "@/components/inbox/conversation-list";
import type { InboxMessage } from "@/components/inbox/message-thread";

export type { CapabilityConfigItem, KbDocumentItem };
export type { PiTemplateSettings, SendQuotePiEmailPayload, SendQuotePiEmailResponse };
export { quotePdfDownloadUrl };

// Mock mode is opt-in only: set NEXT_PUBLIC_USE_MOCK_API=true to run the
// workbench with zero backend. The default (unset/false) always calls the
// real BFF, so plan tests that stub global fetch keep exercising that path.
export function shouldUseMockApi(): boolean {
  return process.env.NEXT_PUBLIC_USE_MOCK_API === "true";
}

export function fetchConversations(
  channel: string,
  filter: string,
  query: string,
): Promise<PaginatedResponse<ConversationSummary>> {
  if (shouldUseMockApi()) {
    return Promise.resolve(mockConversationsPage(channel, filter, query));
  }
  return getConversations(channel, filter, query);
}

export function fetchConversationMessages(
  conversationId: string,
): Promise<PaginatedResponse<InboxMessage>> {
  if (shouldUseMockApi()) {
    return Promise.resolve(mockMessagesPage(conversationId));
  }
  return getConversationMessages(conversationId);
}

export function fetchProposals(
  status: ProposalStatus,
  typeFilter: "" | ProposalType,
): Promise<PaginatedResponse<AiProposalItem>> {
  if (shouldUseMockApi()) {
    const items = mockProposals.filter(
      (p) => p.status === status && (!typeFilter || p.proposal_type === typeFilter),
    );
    return Promise.resolve({
      items,
      total: items.length,
      limit: 20,
      offset: 0,
      has_more: false,
    });
  }
  return listProposals(status, typeFilter);
}

export function fetchCapabilities(): Promise<{
  capabilities: CapabilityConfigItem[];
}> {
  if (shouldUseMockApi()) {
    return Promise.resolve({
      capabilities: mockCapabilities.map((c) => ({
        capability: c.capability as AiCapability,
        configured_autonomy: c.configured_autonomy as AutonomyLevel,
        max_allowed_autonomy: c.max_allowed_autonomy as AutonomyLevel,
      })),
    });
  }
  return liveFetchCapabilities();
}

export function fetchWallet(): Promise<BillingWalletResponse> {
  if (shouldUseMockApi()) {
    return Promise.resolve(mockWallet);
  }
  return liveFetchWallet();
}

export function fetchKbDocuments(): Promise<PaginatedResponse<KbDocumentItem>> {
  if (shouldUseMockApi()) {
    return Promise.resolve({
      items: mockKbDocuments as KbDocumentItem[],
      total: mockKbDocuments.length,
      limit: 20,
      offset: 0,
      has_more: false,
    });
  }
  return liveFetchKbDocuments();
}

export function fetchCatalogVariants(
  query: string,
): Promise<PaginatedResponse<CatalogVariantApiItem>> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockVariantsPage(query) as unknown as PaginatedResponse<CatalogVariantApiItem>,
    );
  }
  return getCatalogVariants(query, 50, 0);
}

export function fetchVariantDetail(
  variantId: string,
): Promise<{
  variant: CatalogVariantApiItem;
  mappings: PlatformSkuMappingApiItem[];
}> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockVariantDetail(variantId) as unknown as {
        variant: CatalogVariantApiItem;
        mappings: PlatformSkuMappingApiItem[];
      },
    );
  }
  return getVariantMappings(variantId);
}

export function fetchB2bOpportunities(): Promise<
  PaginatedResponse<B2bOpportunityApiItem>
> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockOpportunitiesPage() as unknown as PaginatedResponse<B2bOpportunityApiItem>,
    );
  }
  return getB2bOpportunities(50, 0);
}

export function fetchB2bQuotes(
  opportunityId = "",
): Promise<PaginatedResponse<B2bQuoteApiItem>> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockQuotesPage(opportunityId || undefined) as unknown as PaginatedResponse<B2bQuoteApiItem>,
    );
  }
  return getB2bQuotes(opportunityId, 20, 0);
}

export function fetchOrders(
  orderMode = "",
): Promise<PaginatedResponse<OrderSummaryApiItem>> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockOrdersPage(orderMode) as unknown as PaginatedResponse<OrderSummaryApiItem>,
    );
  }
  return getOrders(orderMode, 20, 0);
}

export function fetchOrderDetail(orderId: string): Promise<OrderDetailApiItem> {
  if (shouldUseMockApi()) {
    return Promise.resolve(mockOrderDetail as unknown as OrderDetailApiItem);
  }
  return getOrderDetail(orderId);
}

export function fetchInventoryBalances(): Promise<
  PaginatedResponse<InventoryBalanceApiItem>
> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockInventoryBalancesPage() as unknown as PaginatedResponse<InventoryBalanceApiItem>,
    );
  }
  return getInventoryBalances("", 20, 0);
}

export function fetchInventoryLedger(): Promise<
  PaginatedResponse<InventoryLedgerApiItem>
> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockInventoryLedgerPage() as unknown as PaginatedResponse<InventoryLedgerApiItem>,
    );
  }
  return getInventoryLedger("", 20, 0);
}

export function fetchFinanceOverview(): Promise<FinanceOverviewApiItem> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockFinanceOverview as unknown as FinanceOverviewApiItem,
    );
  }
  return getFinanceOverview();
}

export function fetchOnboardingState(): Promise<OnboardingStateApiItem> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockOnboardingState as unknown as OnboardingStateApiItem,
    );
  }
  return getOnboardingState();
}

const mockChannelDefaultAi = new Map<string, boolean>();

export function fetchChannelAccounts(): Promise<
  PaginatedResponse<ChannelAccountApiItem>
> {
  if (shouldUseMockApi()) {
    const base = mockChannelAccounts as unknown as PaginatedResponse<ChannelAccountApiItem>;
    return Promise.resolve({
      ...base,
      items: base.items.map((item) => ({
        ...item,
        default_ai_auto_reply:
          mockChannelDefaultAi.get(item.id) ?? Boolean(item.default_ai_auto_reply),
      })),
    });
  }
  return liveFetchChannelAccounts();
}

export async function connectMessagingChannel(
  kind: MessagingProviderKind,
  payload: MessagingConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) {
    const external =
      "page_id" in payload
        ? payload.page_id
        : "ig_account_id" in payload
          ? payload.ig_account_id
          : payload.bot_token.split(":")[0];
    return {
      channel_account_id: `mock-${kind}-account`,
      external_account_id: external,
    };
  }
  if (kind === "messenger") {
    return liveConnectMessengerChannel(payload as MessengerConnectPayload);
  }
  if (kind === "instagram_dm") {
    return liveConnectInstagramChannel(payload as InstagramConnectPayload);
  }
  return liveConnectTelegramChannel(payload as TelegramConnectPayload);
}

// ---------------------------------------------------------------------------
// 渠道应用市场（11 个渠道）：mock 模式返回本地镜像结果，线上全部走 bffFetch。
// WhatsApp 分开直连 Token 与 Meta Embedded Signup 两种接入模式。
// ---------------------------------------------------------------------------

/** mock 结果：优先用表单里的真实外部 ID，否则用内置演示值，保证演示闭环。 */
function mockMarketplaceResult(
  key: MarketplaceChannelKey,
  externalAccountId?: string | null,
  ownership: {
    visibility_scope?: ChannelVisibilityScope;
    owner_user_id?: string | null;
  } = {},
): MessagingConnectResult {
  const base = mockChannelConnectResults[key];
  const external = (externalAccountId ?? "").trim();
  return {
    channel_account_id: base.channel_account_id,
    external_account_id: external || base.external_account_id,
    ...(ownership.visibility_scope ? { visibility_scope: ownership.visibility_scope } : {}),
    ...(ownership.visibility_scope === "personal"
      ? { owner_user_id: ownership.owner_user_id ?? null }
      : {}),
  };
}

/** WhatsApp Cloud API 直连 Token 快捷绑定。 */
export async function connectWhatsAppDirect(
  body: WhatsAppDirectConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) {
    return mockMarketplaceResult("whatsapp", body.phone_number_id, {
      visibility_scope: body.visibility_scope ?? "shared",
      owner_user_id: body.owner_user_id ?? null,
    });
  }
  return liveConnectWhatsAppDirect(body);
}

/** WhatsApp Meta Embedded Signup 授权码换令牌。 */
export async function connectWhatsAppEmbedded(
  body: WhatsAppEmbeddedSignupPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) {
    return mockMarketplaceResult("whatsapp", body.phone_number_id, {
      visibility_scope: body.visibility_scope ?? "shared",
      owner_user_id: body.owner_user_id ?? null,
    });
  }
  return liveConnectWhatsAppEmbedded(body);
}

/** 官网网页客服：一个域名即生成可复制的嵌入脚本。 */
export async function connectWebLivechat(
  body: WebLivechatConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) {
    return mockMarketplaceResult("web_livechat", null, {
      visibility_scope: body.visibility_scope ?? "shared",
      owner_user_id: body.owner_user_id ?? null,
    });
  }
  return liveConnectWebLivechat(body);
}

/** Shopify 自定义应用。 */
export async function connectShopifyCustomApp(
  body: ShopifyCustomAppConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) return mockMarketplaceResult("shopify", body.shop_domain);
  return liveConnectShopifyCustomApp(body);
}

/** WooCommerce REST 凭证回调。 */
export async function connectWooCommerce(
  body: WooCommerceConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) return mockMarketplaceResult("woocommerce", body.store_url);
  return liveConnectWooCommerce(body);
}

/** SHOPLINE 开放平台连接器。 */
export async function connectShopline(
  body: ShoplineConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) return mockMarketplaceResult("shopline", body.store_domain);
  return liveConnectShopline(body);
}

/** Shoplazza 开放平台连接器。 */
export async function connectShoplazza(
  body: ShoplazzaConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) return mockMarketplaceResult("shoplazza", body.store_domain);
  return liveConnectShoplazza(body);
}

/** TikTok Shop 卖家自备应用（seller_byok）连接器。 */
export async function connectTikTokShop(
  body: TikTokShopConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) return mockMarketplaceResult("tiktok_shop", body.shop_id);
  return liveConnectTikTokShop(body);
}

/** 抽屉提交入口：按渠道键分发到 mock 感知的具体接入函数。 */
export async function connectMarketplaceChannel(
  request: MarketplaceConnectRequest,
): Promise<MessagingConnectResult> {
  switch (request.channel) {
    case "whatsapp":
      return request.mode === "embedded"
        ? connectWhatsAppEmbedded(request.body)
        : connectWhatsAppDirect(request.body);
    case "telegram":
    case "messenger":
    case "instagram_dm":
      return connectMessagingChannel(request.channel, request.body);
    case "email":
      return connectEmailChannel(request.body);
    case "web_livechat":
      return connectWebLivechat(request.body);
    case "shopify":
      return connectShopifyCustomApp(request.body);
    case "woocommerce":
      return connectWooCommerce(request.body);
    case "shopline":
      return connectShopline(request.body);
    case "shoplazza":
      return connectShoplazza(request.body);
    case "tiktok_shop":
      return connectTikTokShop(request.body);
  }
}

// ---------------------------------------------------------------------------
// 归属与团队（Plan 0009）：全部为 bffFetch 包装，mock 模式下保留纯本地降级，
// 以便没有后端时也能完整演示“快捷绑定 + 业务员归属”流程。
// ---------------------------------------------------------------------------

/** 邮箱快捷绑定：Resend API Key 或 SMTP/IMAP 邮箱。 */
export async function connectEmailChannel(
  payload: EmailConnectPayload,
): Promise<MessagingConnectResult> {
  if (shouldUseMockApi()) {
    return {
      channel_account_id: `mock-email-${payload.email_address}`,
      external_account_id: payload.email_address,
      display_name: payload.display_name ?? null,
      visibility_scope: payload.visibility_scope,
      owner_user_id: payload.owner_user_id ?? null,
    };
  }
  return liveConnectEmailChannel(payload);
}

/** 切换归属（公司公海 ↔ 指定业务员个人专属）。 */
export async function updateChannelOwnership(
  accountId: string,
  payload: UpdateChannelOwnershipPayload,
): Promise<ChannelAccountApiItem> {
  if (shouldUseMockApi()) {
    const existing = mockChannelAccounts.items.find((item) => item.id === accountId);
    return {
      id: accountId,
      channel_type:
        (existing?.channel_type as ChannelAccountApiItem["channel_type"]) ?? "telegram",
      display_name: existing?.display_name ?? accountId,
      external_account_id: existing?.external_account_id ?? accountId,
      status: "active",
      rate_limit_profile: existing?.rate_limit_profile ?? {},
      owner_user_id: payload.owner_user_id ?? null,
      owner_name: null,
      owner_email: null,
      visibility_scope: payload.visibility_scope,
      bot_username: existing?.bot_username ?? null,
    };
  }
  return liveUpdateChannelOwnership(accountId, payload);
}

/** 切换渠道新会话默认 AI 接管。 */
export async function updateChannelAiTakeover(
  accountId: string,
  defaultAiAutoReply: boolean,
): Promise<ChannelAccountApiItem> {
  if (shouldUseMockApi()) {
    mockChannelDefaultAi.set(accountId, defaultAiAutoReply);
    const existing = mockChannelAccounts.items.find((item) => item.id === accountId);
    return {
      id: accountId,
      channel_type:
        (existing?.channel_type as ChannelAccountApiItem["channel_type"]) ?? "telegram",
      display_name: existing?.display_name ?? accountId,
      external_account_id: existing?.external_account_id ?? accountId,
      status: "active",
      rate_limit_profile: existing?.rate_limit_profile ?? {},
      owner_user_id: null,
      owner_name: null,
      owner_email: null,
      visibility_scope: "shared",
      bot_username: existing?.bot_username ?? null,
      default_ai_auto_reply: defaultAiAutoReply,
    };
  }
  return liveUpdateChannelAiTakeover(accountId, defaultAiAutoReply);
}

/** 断开渠道账号。 */
export function disconnectChannelAccount(
  accountId: string,
): Promise<DisconnectChannelResponse> {
  if (shouldUseMockApi()) {
    return Promise.resolve({ channel_account_id: accountId, status: "disconnected" });
  }
  return liveDisconnectChannelAccount(accountId);
}

/** 团队成员列表（owner/admin）。 */
export function fetchTeamMembers(): Promise<PaginatedResponse<TeamMemberApiItem>> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockTeamMembers as unknown as PaginatedResponse<TeamMemberApiItem>,
    );
  }
  return liveFetchTeamMembers();
}

/** 新建业务员 / 团队成员（owner/admin）；mock 模式下追加到内存名单。 */
export async function inviteTeamMember(
  payload: InviteTeamMemberPayload,
): Promise<TeamMemberApiItem> {
  if (shouldUseMockApi()) {
    const member: TeamMemberApiItem = {
      membership_id: `mock-membership-${payload.email}`,
      tenant_id: "mock-tenant",
      user_id: `mock-user-${payload.email}`,
      email: payload.email,
      full_name: payload.full_name,
      role: payload.role,
      is_active: true,
      created_at: new Date().toISOString(),
    };
    mockTeamMembers.items.push(member);
    mockTeamMembers.total = mockTeamMembers.items.length;
    return member;
  }
  return liveInviteTeamMember(payload);
}

export function fetchChannelDlq(): Promise<PaginatedResponse<DlqEventApiItem>> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockChannelDlq as unknown as PaginatedResponse<DlqEventApiItem>,
    );
  }
  return liveFetchChannelDlq();
}

export function fetchChannelConsents(): Promise<
  PaginatedResponse<ConsentLogApiItem>
> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockChannelConsents as unknown as PaginatedResponse<ConsentLogApiItem>,
    );
  }
  return liveFetchChannelConsents();
}

export function fetchChannelSuppressions(): Promise<
  PaginatedResponse<SuppressionLogApiItem>
> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockChannelSuppressions as unknown as PaginatedResponse<SuppressionLogApiItem>,
    );
  }
  return liveFetchChannelSuppressions();
}

export function fetchPendingProposalsCount(): Promise<{ total: number }> {
  if (shouldUseMockApi()) {
    return Promise.resolve({
      total: mockProposals.filter((p) => p.status === "pending").length,
    });
  }
  return liveFetchPendingProposalsCount();
}

// ---------------------------------------------------------------------------
// Sprint 1/2/3：PI PDF 交付、带 ERP 证据的 AI 提案、PI 抬头模板。
// mock 模式返回本地镜像，保证没有后端也能跑完“生成 PI → 发邮件 → 审核提案”闭环。
// ---------------------------------------------------------------------------

/** 一键发送 PI 邮件：Resend 或 SMTP/IMAP 发件账号由后端信封解密后使用。 */
export function sendQuotePiEmail(
  quoteId: string,
  payload: SendQuotePiEmailPayload,
): Promise<SendQuotePiEmailResponse> {
  if (shouldUseMockApi()) {
    return Promise.resolve(
      mockSendPiEmailResponse(quoteId, `PI-${quoteId.toUpperCase()}`, payload),
    );
  }
  return liveSendQuotePiEmail(quoteId, payload);
}

/** 让 AI 查库（确定性 SQL 工具）后生成一条待审核的回复提案。 */
export function proposeGroundedReply(
  conversationId: string,
): Promise<AiProposalItem> {
  if (shouldUseMockApi()) {
    return Promise.resolve(mockGroundedProposal(conversationId));
  }
  return liveProposeGroundedReply(conversationId);
}

/** mock 模式下可写：保存后重新读取能看到刚填的抬头。 */
const mockPiTemplateState: PiTemplateSettings = { ...mockPiTemplateSettings };

/** 读取租户自己的 PI 抬头 / 银行电汇资料 / 默认条款（owner/admin）。 */
export function fetchPiTemplateSettings(): Promise<PiTemplateSettings> {
  if (shouldUseMockApi()) {
    return Promise.resolve({ ...mockPiTemplateState });
  }
  return liveFetchPiTemplateSettings();
}

/** 保存 PI 抬头设置（owner/admin）。 */
export function updatePiTemplateSettings(
  payload: PiTemplateSettings,
): Promise<PiTemplateSettings> {
  if (shouldUseMockApi()) {
    Object.assign(mockPiTemplateState, payload);
    return Promise.resolve({ ...mockPiTemplateState });
  }
  return liveUpdatePiTemplateSettings(payload);
}
