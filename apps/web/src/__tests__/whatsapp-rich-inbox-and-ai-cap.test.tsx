import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { I18nProvider } from "@/lib/i18n";
import { AuthSessionContext, type AuthSessionState } from "@/components/providers";
import type { Principal } from "@/lib/contracts";
import {
  fetchCallBody,
  fetchCallMethod,
  fetchCallUrl,
  normalizeFetchInput,
} from "@/__tests__/fetch-stub";
import {
  extractTemplateVariables,
  isWhatsAppCswExpired,
  renderTemplateBodyPreview,
} from "@/lib/api-client/whatsapp-inbox";
import type { ConversationSummary } from "@/components/inbox/conversation-list";
import { MessageThread, type InboxMessage } from "@/components/inbox/message-thread";
import { ATTACHMENT_ACCEPT, InboxComposer } from "@/components/inbox/composer";
import InboxPage from "@/app/inbox/page";

vi.mock("@/hooks/use-realtime-inbox", () => ({ useRealtimeInbox: vi.fn() }));
vi.mock("@/components/ai/floating-copilot", () => ({
  FloatingCopilot: () => null,
}));

const PRINCIPAL: Principal = {
  user_id: "11111111-1111-1111-1111-111111111111",
  tenant_id: "22222222-2222-2222-2222-222222222222",
  role: "owner",
  email: "owner@wa-erp.test",
  tenant_slug: "wa-factory",
  onboarding_stage: "LiveProduction",
};

const EXPIRED_WA_CONV: ConversationSummary = {
  id: "conv-wa-1",
  customer_id: "cust-wa-1",
  customer_name: "Anna Becker",
  country_code: "DE",
  iana_timezone: "Europe/Berlin",
  channel_account_id: "acct-wa-1",
  channel_type: "whatsapp_cloud",
  conversation_mode: "b2b_inquiry",
  status: "pending_human",
  unread_count: 1,
  sla_due_at: null,
  csw_expires_at: "2020-01-01T00:00:00Z",
  fep_expires_at: null,
  human_agent_window_expires_at: null,
  last_message_preview: "Need quote for 500m LED strip",
  updated_at: "2026-12-01T10:00:00Z",
  is_pinned: false,
  tags: [],
};

function wrap(ui: React.ReactNode, locale: "zh" | "en" = "zh") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const authValue: AuthSessionState = {
    principal: PRINCIPAL,
    isLoading: false,
    logout: vi.fn(async () => {}),
    refreshSession: vi.fn(async () => {}),
  };
  return render(
    <QueryClientProvider client={qc}>
      <AuthSessionContext.Provider value={authValue}>
        <I18nProvider defaultLocale={locale}>{ui}</I18nProvider>
      </AuthSessionContext.Provider>
    </QueryClientProvider>,
  );
}

describe("WhatsApp Rich Inbox & AI Turn Cap", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.HTMLElement.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("extracts template variables, renders preview, and checks CSW expiry", () => {
    const comps = [
      { type: "BODY", text: "Hi {{1}}, your order {{2}} ships in {{3}} days." },
      { type: "FOOTER", text: "Support" },
    ];
    expect(extractTemplateVariables(comps)).toEqual(["1", "2", "3"]);
    expect(renderTemplateBodyPreview(comps, { "1": "Anna", "2": "#9001" })).toContain(
      "Hi Anna, your order #9001 ships in {{3}} days.",
    );
    expect(isWhatsAppCswExpired(EXPIRED_WA_CONV, Date.parse("2026-12-01T00:00:00Z"))).toBe(true);
    expect(ATTACHMENT_ACCEPT).toContain("audio/ogg");
    expect(ATTACHMENT_ACCEPT).toContain("video/mp4");
  });

  it("renders quote strip, audio/video players, interactive card, Meta error card, and triggers reactions/quote", () => {
    const onReply = vi.fn();
    const onReact = vi.fn();
    const messages: InboxMessage[] = [
      {
        id: "msg-in-1",
        conversation_id: EXPIRED_WA_CONV.id,
        channel_type: "whatsapp_cloud",
        direction: "inbound",
        sender_type: "customer",
        content_type: "media",
        body_text: "Voice & sample clip",
        delivery_status: "delivered",
        source_timestamp: "2026-12-01T09:00:00Z",
        attachments: [
          {
            filename: "voice.ogg",
            mime_type: "audio/ogg",
            download_url: "/api/v1/inbox/attachments/msg-in-1/0",
          },
          {
            filename: "sample.mp4",
            mime_type: "video/mp4",
            download_url: "/api/v1/inbox/attachments/msg-in-1/1",
          },
        ],
        reactions: [{ emoji: "👍", actor_type: "customer", actor_id: "wa-1" }],
      },
      {
        id: "msg-out-1",
        conversation_id: EXPIRED_WA_CONV.id,
        channel_type: "whatsapp_cloud",
        direction: "outbound",
        sender_type: "human_agent",
        content_type: "text",
        body_text: "Please pick an MOQ option",
        delivery_status: "failed",
        source_timestamp: "2026-12-01T09:05:00Z",
        reply_to: {
          message_id: "msg-in-1",
          body_preview: "Voice & sample clip",
          sender_type: "customer",
        },
        interactive: {
          type: "button",
          body_text: "Please pick an MOQ option",
          buttons: [{ id: "yes", title: "100 pcs" }],
        },
        error_explanation: {
          summary_zh: "超过 WhatsApp 24 小时客服回复窗口，无法直接发送普通文本/媒体。",
          summary_en: "24-hour CSW expired.",
          code: 131047,
          fbtrace_id: "FB_TRACE_99",
          retryable: false,
        },
      },
    ];

    wrap(
      <MessageThread
        conversation={EXPIRED_WA_CONV}
        messages={messages}
        onToggleDrawer={() => {}}
        onReplyToMessage={onReply}
        onReactMessage={onReact}
      />,
      "zh",
    );

    expect(screen.getByTestId("message-attachment-audio-msg-in-1-0")).toBeInTheDocument();
    expect(screen.getByTestId("message-attachment-video-msg-in-1-1")).toBeInTheDocument();
    expect(screen.getByTestId("message-reactions-msg-in-1")).toHaveTextContent("👍");
    expect(screen.getByTestId("message-quote-strip-msg-out-1")).toHaveTextContent(
      "Voice & sample clip",
    );
    expect(screen.getByTestId("message-interactive-card-msg-out-1")).toHaveTextContent("100 pcs");
    expect(screen.getByTestId("message-meta-error-msg-out-1")).toHaveTextContent("Code 131047");
    expect(screen.getByTestId("message-meta-error-msg-out-1")).toHaveTextContent("FB_TRACE_99");

    fireEvent.click(screen.getByTestId("reply-to-msg-msg-in-1"));
    expect(onReply).toHaveBeenCalledWith(messages[0]);

    fireEvent.click(screen.getByTestId("react-msg-msg-in-1-❤️"));
    expect(onReact).toHaveBeenCalledWith(messages[0], "❤️");
  });

  it("shows 24h expired CSW banner, fills WhatsApp template variables & sends interactive payload", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, method: rawMethod } = normalizeFetchInput(input, init);
      const method = (rawMethod ?? "GET").toUpperCase();
      if (url.includes("/templates") && method === "GET") {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "tpl-1",
                channel_account_id: EXPIRED_WA_CONV.channel_account_id,
                name: "order_shipped_notice",
                language: "en_US",
                category: "UTILITY",
                status: "APPROVED",
                components: [{ type: "BODY", text: "Hi {{1}}, order {{2}} shipped." }],
              },
            ],
            total: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/messages") && method === "POST") {
        return new Response(
          JSON.stringify({
            message: {
              id: "msg-sent-1",
              conversation_id: EXPIRED_WA_CONV.id,
              channel_type: "whatsapp_cloud",
              direction: "outbound",
              sender_type: "human_agent",
              content_type: "template",
              body_text: "Sent",
              delivery_status: "queued",
              source_timestamp: "2026-12-01T10:01:00Z",
              created_at: "2026-12-01T10:01:00Z",
            },
            queued_for_delivery: true,
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ items: [], total: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    wrap(<InboxComposer conversation={EXPIRED_WA_CONV} messages={[]} />, "zh");

    expect(screen.getByTestId("wa-csw-expired-banner")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("wa-csw-open-template-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("wa-template-option-order_shipped_notice")).toBeInTheDocument();
    });
    fireEvent.change(screen.getByTestId("wa-template-var-1"), { target: { value: "Anna" } });
    fireEvent.change(screen.getByTestId("wa-template-var-2"), { target: { value: "#8801" } });
    expect(screen.getByTestId("wa-template-live-preview")).toHaveTextContent(
      "Hi Anna, order #8801 shipped.",
    );

    fireEvent.click(screen.getByTestId("wa-template-send-btn"));
    await waitFor(async () => {
      const call = fetchMock.mock.calls.find(
        (c) => fetchCallMethod(c) === "POST" && fetchCallUrl(c).includes("/messages"),
      );
      expect(call).toBeTruthy();
      const body = JSON.parse((await fetchCallBody(call!)) || "{}");
      expect(body.content_type).toBe("template");
      expect(body.template_name).toBe("order_shipped_notice");
      expect(body.template_components[0].parameters[1].text).toBe("#8801");
    });

    // Open interactive builder and send buttons.
    fireEvent.click(screen.getByTestId("wa-open-interactive-btn"));
    fireEvent.click(screen.getByTestId("wa-interactive-send-btn"));
    await waitFor(async () => {
      const postCalls = fetchMock.mock.calls.filter(
        (c) => fetchCallMethod(c) === "POST" && fetchCallUrl(c).includes("/messages"),
      );
      expect(postCalls.length).toBeGreaterThanOrEqual(2);
      const lastBody = JSON.parse((await fetchCallBody(postCalls[postCalls.length - 1])) || "{}");
      expect(lastBody.interactive.type).toBe("button");
      expect(lastBody.interactive.buttons.length).toBe(2);
    });
  });

  it("displays AI turn progress pill, max turns selector, and resets handoff banner on click", async () => {
    let resetPayload: Record<string, unknown> | null = null;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, method: rawMethod } = normalizeFetchInput(input, init);
      const method = (rawMethod ?? "GET").toUpperCase();
      if (url.includes("/v1/inbox/conversations") && !url.includes("/messages")) {
        return new Response(
          JSON.stringify({ items: [EXPIRED_WA_CONV], total: 1, limit: 25, offset: 0, has_more: false }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/v1/inbox/conversations/conv-wa-1/messages")) {
        return new Response(
          JSON.stringify({ items: [], total: 0, limit: 50, offset: 0, has_more: false }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/v1/ai/conversations/conv-wa-1/auto-reply") && method === "GET") {
        return new Response(
          JSON.stringify({
            conversation_id: "conv-wa-1",
            ai_auto_reply_enabled: false,
            max_auto_reply_turns: 2,
            auto_reply_turns_used: 2,
            handoff_reason: "max_turns_reached",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/v1/ai/conversations/conv-wa-1/auto-reply") && method === "PATCH") {
        resetPayload = JSON.parse(String(init?.body ?? "{}"));
        return new Response(
          JSON.stringify({
            conversation_id: "conv-wa-1",
            ai_auto_reply_enabled: true,
            max_auto_reply_turns: 2,
            auto_reply_turns_used: 0,
            handoff_reason: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/v1/channels/accounts")) {
        return new Response(
          JSON.stringify({ items: [], total: 0, limit: 50, offset: 0, has_more: false }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ items: [], total: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    wrap(<InboxPage />, "zh");

    await waitFor(() => {
      expect(screen.getByTestId("inbox-ai-turn-progress")).toHaveTextContent("2/2 轮");
      expect(screen.getByTestId("inbox-ai-handoff-banner")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("inbox-ai-handoff-reset-btn"));
    await waitFor(() => {
      expect(resetPayload).toEqual({ enabled: true, reset_turn_counter: true });
      expect(screen.queryByTestId("inbox-ai-handoff-banner")).not.toBeInTheDocument();
      expect(screen.getByTestId("inbox-ai-turn-progress")).toHaveTextContent("0/2 轮");
    });
  });
});
