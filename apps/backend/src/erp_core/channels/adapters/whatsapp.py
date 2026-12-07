from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal, cast
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from erp_core.channels.adapters.base import (
    MessagingChannelAdapter,
    NormalizedAttachment,
    NormalizedInboundEvent,
    NormalizedReactionEvent,
    NormalizedStatusEvent,
    NormalizedWebhookBatch,
    OutboundMessageRequest,
    OutboundSendResult,
)
from erp_core.channels.adapters.whatsapp_meta import (
    WhatsAppInteractivePayload,
    classify_whatsapp_media_type,
    explain_meta_error,
)
from erp_core.channels.consent_service import ConsentAndSuppressionService
from erp_core.channels.ecommerce.base import CredentialVaultHelper
from erp_core.channels.messaging_accounts import (
    ConnectMessagingResponse,
    MessagingConnectRoute,
    assert_channel_bind_allowed,
    provider_token,
    register_messaging_account,
    resolve_connect_ownership,
)
from erp_core.shared.config import get_settings
from erp_core.shared.crypto import EnvelopeCryptoService
from erp_core.shared.db import tenant_session
from erp_core.shared.enums import (
    ChannelStatus,
    ChannelType,
    ConversationMode,
    DeliveryStatus,
    IdentityType,
    MessageContentType,
    MessageDirection,
    MessageSenderType,
    UserRole,
)
from erp_core.shared.errors import AppError
from erp_core.shared.pagination import PaginatedResponse
from erp_core.shared.storage import ObjectStorageService
from erp_core.tenancy.audit import record_audit_event
from erp_core.tenancy.dependencies import CurrentPrincipal, require_roles

whatsapp_router = APIRouter(prefix="/api/v1/channels/whatsapp", tags=["whatsapp"])
# Quick-connect carries a provider access token: validation errors must never reflect it.
whatsapp_connect_router = APIRouter(route_class=MessagingConnectRoute, tags=["whatsapp"])
_require_channel_connector = require_roles(
    UserRole.OWNER, UserRole.ADMIN, UserRole.MANAGER, UserRole.AGENT
)
_require_consent_writer = require_roles(
    UserRole.OWNER, UserRole.ADMIN, UserRole.MANAGER, UserRole.AGENT
)

_STOP_KEYWORDS: frozenset[str] = frozenset(
    {"stop", "unsubscribe", "cancel", "opt out", "opt-out", "stop promotions", "退订"}
)
_WA_FREE_MONTHLY_SERVICE_QUOTA = 1000
_WA_RETRYABLE_CODES: frozenset[int] = frozenset({131056, 130429, 131049})
# Embedded Signup and Direct Token Quick-Connect share this credential type: the outbound
# worker decrypts the newest credential row of an account and reads ``access_token``.
_WA_OAUTH_CREDENTIAL = "oauth_token"
# Coexistence numbers are conversational support lines, official Cloud API numbers scale.
_WA_COEXISTENCE_MPS = 20
_WA_CLOUD_MPS = 80


class WhatsAppSendPolicyDecision(BaseModel):
    allowed: bool
    block_reason: str | None = None
    pricing_category: str | None = None
    estimated_cost_usd: Decimal = Decimal("0.000000")
    csw_active: bool = False
    fep_active: bool = False


class EmbeddedSignupRequest(BaseModel):
    code: str = Field(min_length=4)
    waba_id: str = Field(min_length=3)
    phone_number_id: str = Field(min_length=3)
    is_coexistence: bool = False
    display_name: str = "WhatsApp Business"
    visibility_scope: Literal["shared", "personal"] | None = None
    owner_user_id: uuid.UUID | None = None


class EmbeddedSignupResponse(BaseModel):
    channel_account_id: uuid.UUID
    channel_type: ChannelType
    mps_cap: int


class WhatsAppDirectConnectRequest(BaseModel):
    """Direct token onboarding for Cloud API and Coexistence numbers.

    ``access_token`` is an unconstrained ``SecretStr`` so a malformed token can never be
    echoed back in a validation error; it is range-checked in the route via
    ``provider_token``, which raises a problem detail that never repeats the input.
    """

    waba_id: str = Field(min_length=3, max_length=64)
    phone_number_id: str = Field(min_length=3, max_length=64)
    access_token: SecretStr
    is_coexistence: bool = False
    display_name: str | None = Field(default=None, max_length=150)
    visibility_scope: Literal["shared", "personal"] | None = None
    owner_user_id: uuid.UUID | None = None


_WA_MAX_MEDIA_BYTES = 10 * 1024 * 1024
_WA_INLINE_FALLBACK_BYTES = 1024 * 1024
_WA_ALLOWED_TEMPLATE_CATEGORIES = frozenset({"UTILITY", "MARKETING", "AUTHENTICATION"})
_WA_ALLOWED_TEMPLATE_STATUSES = frozenset(
    {"APPROVED", "PENDING", "REJECTED", "PAUSED", "DISABLED", "IN_APPEAL", "LIMIT_EXCEEDED"}
)
_UNSAFE_MEDIA_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_media_filename(name: str, fallback: str = "attachment") -> str:
    base = (name or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip()
    cleaned = _UNSAFE_MEDIA_FILENAME.sub("_", base).lstrip(".").strip()
    return (cleaned or fallback)[:120]


def _normalize_template_status(raw_status: Any) -> str:
    candidate = str(raw_status or "PENDING").strip().upper()
    if candidate in _WA_ALLOWED_TEMPLATE_STATUSES:
        return candidate
    if candidate in {"FLAGGED", "APPEAL_REQUESTED"}:
        return "IN_APPEAL"
    return "PENDING"


def _normalize_template_category(raw_category: Any) -> str:
    candidate = str(raw_category or "UTILITY").strip().upper()
    return candidate if candidate in _WA_ALLOWED_TEMPLATE_CATEGORIES else "UTILITY"


def _assert_safe_media_download_url(url: str) -> None:
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Media URL must use https")
    host = parsed.hostname.strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        raise ValueError("Media URL host is not public")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ValueError("Media URL IP is not global")
    except ValueError as exc:
        if "not global" in str(exc):
            raise
        try:
            infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            for _, _, _, _, sockaddr in infos:
                resolved_ip = ipaddress.ip_address(sockaddr[0])
                if not resolved_ip.is_global:
                    raise ValueError("Media URL resolved to non-global IP")
        except OSError:
            pass


class ConsentOptInRequest(BaseModel):
    customer_id: uuid.UUID
    normalized_phone: str
    proof_source: str = "manual_verified_form"
    disclosed_business_name: str
    scope: list[str] = Field(default_factory=lambda: ["order_updates", "promotions"])


class WhatsAppTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    channel_account_id: uuid.UUID
    external_template_id: str | None = None
    name: str
    language: str
    category: Literal["UTILITY", "MARKETING", "AUTHENTICATION"]
    status: str
    components: list[dict[str, Any]] = Field(default_factory=list)
    rejected_reason: str | None = None
    last_synced_at: datetime


class WhatsAppTemplateSyncResponse(BaseModel):
    synced_count: int
    items: list[WhatsAppTemplateRead] = Field(default_factory=list)


class WhatsAppTemplateCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    language: str = Field(default="en_US", min_length=2, max_length=20)
    category: Literal["UTILITY", "MARKETING", "AUTHENTICATION"] = "UTILITY"
    components: list[dict[str, Any]] = Field(min_length=1)
    submit_to_meta: bool = False
    status: Literal["APPROVED", "PENDING"] = "APPROVED"


class WhatsAppAdapter(MessagingChannelAdapter):
    """Meta WhatsApp Cloud API + Coexistence adapter enforcing 2026-10 pricing and compliance."""

    channel_types: ClassVar[tuple[ChannelType, ...]] = (
        ChannelType.WHATSAPP_CLOUD,
        ChannelType.WHATSAPP_COEXISTENCE,
    )

    def __init__(
        self,
        *,
        graph_base_url: str = "https://graph.facebook.com/v24.0",
        http_transport: httpx.AsyncBaseTransport | None = None,
        storage: Any | None = None,
    ) -> None:
        self._graph_base_url = graph_base_url.rstrip("/")
        self._http_transport = http_transport
        self._storage = storage
        self._consent_service = ConsentAndSuppressionService()

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=15.0, transport=self._http_transport)

    def verify_webhook_signature(
        self, raw_body: bytes, headers: Mapping[str, str], secret: str
    ) -> bool:
        sig_header = headers.get("x-hub-signature-256", "")
        if not sig_header.startswith("sha256="):
            return False
        expected = (
            "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        )
        return hmac.compare_digest(sig_header, expected)

    def extract_external_event_ids(
        self, payload: dict[str, Any], raw_body: bytes, headers: Mapping[str, str]
    ) -> list[tuple[str, str | None]]:
        events: list[tuple[str, str | None]] = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                field = change.get("field", "")
                val = change.get("value", {})
                phone_id = (val.get("metadata") or {}).get("phone_number_id")
                if field == "messages":
                    for msg in val.get("messages", []):
                        events.append((str(msg["id"]), phone_id))
                    for st in val.get("statuses", []):
                        events.append(
                            (
                                f"status:{st['id']}:{st.get('status')}:{st.get('timestamp', '')}",
                                phone_id,
                            )
                        )
                elif field == "smb_message_echoes":
                    for echo in val.get("message_echoes", []):
                        events.append((str(echo["id"]), phone_id))
                elif field == "history":
                    for hist in val.get("history", []):
                        phase = hist.get("phase", 0)
                        chunk = hist.get("chunk_order", 0)
                        events.append((f"history:{phone_id}:{phase}:{chunk}", phone_id))
                elif field in (
                    "smb_app_state_sync",
                    "message_template_status_update",
                    "phone_number_quality_update",
                    "account_update",
                ):
                    digest = hashlib.sha256(
                        json.dumps(change, sort_keys=True).encode("utf-8")
                    ).hexdigest()[:24]
                    events.append((f"{field}:{digest}", phone_id or entry.get("id")))
        if not events:
            events.append((hashlib.sha256(raw_body).hexdigest(), None))
        return events

    def _detect_stop_command(self, msg: dict[str, Any]) -> bool:
        mtype = msg.get("type")
        candidate = ""
        if mtype == "text":
            candidate = (msg.get("text") or {}).get("body", "")
        elif mtype == "button":
            candidate = (msg.get("button") or {}).get("payload", "") or (
                msg.get("button") or {}
            ).get("text", "")
        elif mtype == "interactive":
            ir = msg.get("interactive") or {}
            candidate = (ir.get("button_reply") or {}).get("id", "") or (
                ir.get("button_reply") or {}
            ).get("title", "")
        return candidate.strip().lower() in _STOP_KEYWORDS

    def _extract_body_and_attachments(
        self, msg: dict[str, Any]
    ) -> tuple[MessageContentType, str | None, list[NormalizedAttachment]]:
        mtype = msg.get("type", "text")
        if mtype == "text":
            return MessageContentType.TEXT, (msg.get("text") or {}).get("body"), []
        if mtype == "button":
            return MessageContentType.TEXT, (msg.get("button") or {}).get("text"), []
        if mtype == "interactive":
            ir = msg.get("interactive") or {}
            title = (ir.get("button_reply") or ir.get("list_reply") or {}).get("title")
            return MessageContentType.TEXT, title, []
        if mtype in ("image", "document", "audio", "video"):
            media = msg.get(mtype) or {}
            caption = media.get("caption") or f"[{mtype}]"
            att = NormalizedAttachment(
                filename=media.get("filename") or f"whatsapp_{mtype}_{media.get('id', 'file')}",
                mime_type=media.get("mime_type") or f"{mtype}/octet-stream",
                external_media_id=media.get("id"),
            )
            return MessageContentType.MEDIA, caption, [att]
        return MessageContentType.TEXT, f"[{mtype}]", []

    async def parse_webhook(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        channel_account_id: uuid.UUID,
        payload: dict[str, Any],
        headers: Mapping[str, str],
    ) -> NormalizedWebhookBatch:
        inbound: list[NormalizedInboundEvent] = []
        statuses: list[NormalizedStatusEvent] = []
        reactions: list[NormalizedReactionEvent] = []
        account_updates: list[dict[str, Any]] = []

        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                field = change.get("field", "")
                val = change.get("value") or {}
                phone_id = str((val.get("metadata") or {}).get("phone_number_id") or "")

                contacts_by_key: dict[str, dict[str, Any]] = {}
                for c in val.get("contacts", []):
                    if c.get("wa_id"):
                        contacts_by_key[str(c["wa_id"])] = c
                    if c.get("user_id"):
                        contacts_by_key[str(c["user_id"])] = c

                if field == "messages":
                    for msg in val.get("messages", []):
                        wa_id = msg.get("from")
                        bsuid = msg.get("from_user_id")
                        contact = (
                            contacts_by_key.get(str(wa_id)) or contacts_by_key.get(str(bsuid)) or {}
                        )
                        if not bsuid:
                            bsuid = contact.get("user_id")
                        if not wa_id:
                            wa_id = contact.get("wa_id")

                        if wa_id:
                            primary_type = IdentityType.WHATSAPP_WAID
                            primary_val = str(wa_id)
                            extras = [(IdentityType.WHATSAPP_BSUID, str(bsuid))] if bsuid else []
                        elif bsuid:
                            primary_type = IdentityType.WHATSAPP_BSUID
                            primary_val = str(bsuid)
                            extras = []
                        else:
                            continue

                        if msg.get("type") == "reaction":
                            reaction_obj = msg.get("reaction") or {}
                            target_msg_id = str(reaction_obj.get("message_id") or "").strip()
                            if target_msg_id:
                                reactions.append(
                                    NormalizedReactionEvent(
                                        external_event_id=str(msg["id"]),
                                        external_account_id=phone_id,
                                        target_external_message_id=target_msg_id,
                                        sender_identity_value=primary_val,
                                        emoji=str(reaction_obj.get("emoji") or ""),
                                        timestamp=datetime.fromtimestamp(
                                            int(msg.get("timestamp", 0)), tz=UTC
                                        ),
                                    )
                                )
                            continue

                        display_name = (contact.get("profile") or {}).get("name") or primary_val
                        referral = msg.get("referral") or {}
                        ctwa_clid = referral.get("ctwa_clid")
                        referral_ad_id = referral.get("source_id")
                        reply_ctx_id = (msg.get("context") or {}).get("id")
                        ctype, body_text, attachments = self._extract_body_and_attachments(msg)
                        meta: dict[str, Any] = {
                            "bsuid": bsuid,
                            "wa_id": wa_id,
                            "referral": referral or None,
                        }
                        if reply_ctx_id:
                            meta["reply_to_external_message_id"] = str(reply_ctx_id)

                        inbound.append(
                            NormalizedInboundEvent(
                                external_event_id=str(msg["id"]),
                                external_account_id=phone_id,
                                external_message_id=str(msg["id"]),
                                external_thread_id=primary_val,
                                sender_identity_type=primary_type,
                                sender_identity_value=primary_val,
                                sender_display_name=display_name,
                                direction=MessageDirection.INBOUND,
                                sender_type=MessageSenderType.CUSTOMER,
                                content_type=ctype,
                                body_text=body_text,
                                attachments=attachments,
                                source_timestamp=datetime.fromtimestamp(
                                    int(msg["timestamp"]), tz=UTC
                                ),
                                conversation_mode=ConversationMode.B2C_SUPPORT,
                                channel_metadata=meta,
                                ctwa_clid=ctwa_clid,
                                referral_ad_id=referral_ad_id,
                                extra_identities=extras,
                                is_stop_command=self._detect_stop_command(msg),
                                opens_csw=True,
                            )
                        )

                    for st in val.get("statuses", []):
                        raw_status = str(st.get("status", "sent")).lower()
                        mapped_status = DeliveryStatus(
                            raw_status
                            if raw_status in {"sent", "delivered", "read", "failed"}
                            else "sent"
                        )
                        err = (st.get("errors") or [{}])[0]
                        pricing_meta = dict(st.get("pricing") or {})
                        if err.get("code") is not None:
                            pricing_meta["error_explanation"] = explain_meta_error(
                                err, step="webhook_status"
                            ).model_dump(mode="json")
                        statuses.append(
                            NormalizedStatusEvent(
                                external_message_id=str(st["id"]),
                                external_account_id=phone_id,
                                delivery_status=mapped_status,
                                timestamp=datetime.fromtimestamp(
                                    int(st.get("timestamp", 0)), tz=UTC
                                ),
                                error_code=err.get("code"),
                                error_message=err.get("title") or err.get("message"),
                                pricing_metadata=pricing_meta,
                                # Match the gateway adapter: an orphan status must raise
                                # OutOfOrderParentError in the worker so it lands in the DLQ.
                                require_existing_message=True,
                            )
                        )

                elif field == "smb_message_echoes":
                    for echo in val.get("message_echoes", []):
                        to_waid = echo.get("to")
                        to_bsuid = echo.get("to_user_id")
                        if to_waid:
                            p_type, p_val = IdentityType.WHATSAPP_WAID, str(to_waid)
                            extras = (
                                [(IdentityType.WHATSAPP_BSUID, str(to_bsuid))] if to_bsuid else []
                            )
                        elif to_bsuid:
                            p_type, p_val = IdentityType.WHATSAPP_BSUID, str(to_bsuid)
                            extras = []
                        else:
                            continue

                        ctype, body_text, attachments = self._extract_body_and_attachments(echo)
                        inbound.append(
                            NormalizedInboundEvent(
                                external_event_id=str(echo["id"]),
                                external_account_id=phone_id,
                                external_message_id=str(echo["id"]),
                                external_thread_id=p_val,
                                sender_identity_type=p_type,
                                sender_identity_value=p_val,
                                sender_display_name=p_val,
                                direction=MessageDirection.OUTBOUND,
                                sender_type=MessageSenderType.HUMAN_AGENT,
                                content_type=ctype,
                                body_text=body_text,
                                attachments=attachments,
                                source_timestamp=datetime.fromtimestamp(
                                    int(echo["timestamp"]), tz=UTC
                                ),
                                channel_metadata={
                                    "coexistence_echo": True,
                                    "opens_csw": False,
                                },
                                extra_identities=extras,
                                opens_csw=False,
                            )
                        )

                elif field == "history":
                    biz_phone = str((val.get("metadata") or {}).get("display_phone_number") or "")
                    for hist in val.get("history", []):
                        phase = hist.get("phase", 0)
                        chunk_order = hist.get("chunk_order", 0)
                        for thread in hist.get("threads", []):
                            thread_id = str(thread.get("id") or "")
                            for msg in thread.get("messages", []):
                                is_from_biz = str(msg.get("from", "")) == biz_phone
                                peer_val = str(
                                    msg.get("to") if is_from_biz else msg.get("from", thread_id)
                                )
                                ctype, body_text, attachments = self._extract_body_and_attachments(
                                    msg
                                )
                                inbound.append(
                                    NormalizedInboundEvent(
                                        external_event_id=str(msg["id"]),
                                        external_account_id=phone_id,
                                        external_message_id=str(msg["id"]),
                                        external_thread_id=peer_val,
                                        sender_identity_type=IdentityType.WHATSAPP_WAID,
                                        sender_identity_value=peer_val,
                                        sender_display_name=peer_val,
                                        direction=(
                                            MessageDirection.OUTBOUND
                                            if is_from_biz
                                            else MessageDirection.INBOUND
                                        ),
                                        sender_type=(
                                            MessageSenderType.HUMAN_AGENT
                                            if is_from_biz
                                            else MessageSenderType.CUSTOMER
                                        ),
                                        content_type=ctype,
                                        body_text=body_text,
                                        attachments=attachments,
                                        source_timestamp=datetime.fromtimestamp(
                                            int(msg["timestamp"]), tz=UTC
                                        ),
                                        channel_metadata={
                                            "coexistence_history": True,
                                            "phase": phase,
                                            "chunk_order": chunk_order,
                                        },
                                        opens_csw=False,
                                    )
                                )

                elif field in (
                    "smb_app_state_sync",
                    "message_template_status_update",
                    "phone_number_quality_update",
                    "account_update",
                ):
                    account_updates.append({"field": field, "value": val})
                    if field == "message_template_status_update":
                        tpl_name = str(val.get("message_template_name") or "").strip()
                        tpl_lang = str(val.get("message_template_language") or "en_US").strip()
                        if tpl_name:
                            tpl_status = _normalize_template_status(val.get("event"))
                            reason = str(val.get("reason") or "").strip() or None
                            ext_tpl_id = (
                                str(val.get("message_template_id"))
                                if val.get("message_template_id") is not None
                                else None
                            )
                            await session.execute(
                                text(
                                    "INSERT INTO whatsapp_templates ("
                                    "id, tenant_id, channel_account_id, external_template_id, "
                                    "name, language, category, status, components, "
                                    "rejected_reason, last_synced_at, updated_at"
                                    ") VALUES ("
                                    ":id, :tid, :aid, :etid, :name, :lang, 'UTILITY', :st, "
                                    "'[]'::jsonb, :reason, now(), now()"
                                    ") ON CONFLICT (tenant_id, channel_account_id, name, language) "
                                    "DO UPDATE SET status = EXCLUDED.status, "
                                    "rejected_reason = COALESCE("
                                    "EXCLUDED.rejected_reason, "
                                    "whatsapp_templates.rejected_reason), "
                                    "external_template_id = COALESCE("
                                    "EXCLUDED.external_template_id, "
                                    "whatsapp_templates.external_template_id), "
                                    "last_synced_at = now(), updated_at = now()"
                                ),
                                {
                                    "id": uuid.uuid4(),
                                    "tid": tenant_id,
                                    "aid": channel_account_id,
                                    "etid": ext_tpl_id,
                                    "name": tpl_name,
                                    "lang": tpl_lang,
                                    "st": tpl_status,
                                    "reason": reason,
                                },
                            )
                    elif field == "account_update" and val.get("event") in (
                        "PARTNER_REMOVED",
                        "PRIMARY_INACTIVITY",
                        "COMPANION_INACTIVITY",
                    ):
                        await session.execute(
                            text(
                                "UPDATE channel_accounts SET status = :st, updated_at = now() "
                                "WHERE tenant_id = :tid AND id = :aid"
                            ),
                            {
                                "tid": tenant_id,
                                "aid": channel_account_id,
                                "st": ChannelStatus.DISCONNECTED.value,
                            },
                        )

        return NormalizedWebhookBatch(
            inbound_events=inbound,
            status_events=statuses,
            reactions=reactions,
            account_updates=account_updates,
        )

    async def complete_embedded_signup(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        crypto_service: EnvelopeCryptoService,
        code: str,
        waba_id: str,
        phone_number_id: str,
        is_coexistence: bool = False,
        display_name: str = "WhatsApp Business",
        owner_user_id: uuid.UUID | None = None,
        visibility_scope: str = "shared",
    ) -> uuid.UUID:
        """Complete Embedded Signup v4 code exchange, WABA subscription, and Coexistence sync."""
        app_id = os.environ["WHATSAPP_APP_ID"]
        app_secret = os.environ["WHATSAPP_APP_SECRET"]

        async with self._client() as client:
            tok_resp = await client.get(
                f"{self._graph_base_url}/oauth/access_token",
                params={
                    "client_id": app_id,
                    "client_secret": app_secret,
                    "code": code,
                },
            )
            tok_resp.raise_for_status()
            access_token = tok_resp.json()["access_token"]
            auth_headers = {"Authorization": f"Bearer {access_token}"}

            sub_resp = await client.post(
                f"{self._graph_base_url}/{waba_id}/subscribed_apps",
                headers=auth_headers,
            )
            sub_resp.raise_for_status()

            if is_coexistence:
                # Coexistence MUST NOT call /register; verify status & trigger 24h sync
                chk_resp = await client.get(
                    f"{self._graph_base_url}/{phone_number_id}",
                    params={"fields": "is_on_biz_app,platform_type"},
                    headers=auth_headers,
                )
                chk_resp.raise_for_status()
                for sync_type in ("smb_app_state_sync", "history"):
                    sync_resp = await client.post(
                        f"{self._graph_base_url}/{phone_number_id}/smb_app_data",
                        headers=auth_headers,
                        json={"messaging_product": "whatsapp", "sync_type": sync_type},
                    )
                    sync_resp.raise_for_status()

        channel_type = (
            ChannelType.WHATSAPP_COEXISTENCE if is_coexistence else ChannelType.WHATSAPP_CLOUD
        )
        rate_profile = {
            "mps": _WA_COEXISTENCE_MPS if is_coexistence else _WA_CLOUD_MPS,
            "coexistence": is_coexistence,
        }
        cfg = {
            "waba_id": waba_id,
            "phone_number_id": phone_number_id,
            "is_on_biz_app": is_coexistence,
            "service_msg_period_ym": datetime.now(UTC).strftime("%Y-%m"),
            "service_msg_monthly_count": 0,
        }

        channel_account_id = uuid.uuid4()
        upserted_id = (
            await session.execute(
                text(
                    "INSERT INTO channel_accounts ("
                    "id, tenant_id, channel_type, external_account_id, display_name, status, "
                    "rate_limit_profile, config, owner_user_id, visibility_scope"
                    ") VALUES ("
                    ":id, :tid, :ctype, :ext, :dname, 'active', "
                    "CAST(:rate AS jsonb), CAST(:cfg AS jsonb), :owner, :scope"
                    ") ON CONFLICT (tenant_id, channel_type, external_account_id) "
                    "DO UPDATE SET display_name = EXCLUDED.display_name, status = 'active', "
                    "rate_limit_profile = EXCLUDED.rate_limit_profile, config = EXCLUDED.config, "
                    "owner_user_id = EXCLUDED.owner_user_id, "
                    "visibility_scope = EXCLUDED.visibility_scope, "
                    "updated_at = now() "
                    "RETURNING id"
                ),
                {
                    "id": channel_account_id,
                    "tid": tenant_id,
                    "ctype": channel_type.value,
                    "ext": phone_number_id,
                    "dname": display_name,
                    "rate": json.dumps(rate_profile),
                    "cfg": json.dumps(cfg),
                    "owner": owner_user_id,
                    "scope": visibility_scope,
                },
            )
        ).scalar_one()

        await session.execute(
            text(
                "SELECT register_channel_routing("
                ":ctype, :ext, CAST(:tid AS uuid), CAST(:aid AS uuid), true)"
            ),
            {
                "ctype": channel_type.value,
                "ext": phone_number_id,
                "tid": tenant_id,
                "aid": upserted_id,
            },
        )

        ciphertext, nonce, auth_tag, key_version = await crypto_service.encrypt_secret(
            session=session,
            tenant_id=tenant_id,
            account_id=upserted_id,
            cred_type=_WA_OAUTH_CREDENTIAL,
            plaintext=json.dumps({"access_token": access_token, "waba_id": waba_id}),
        )
        await session.execute(
            text(
                "INSERT INTO channel_credentials ("
                "id, tenant_id, channel_account_id, credential_type, "
                "ciphertext, nonce, auth_tag, key_version"
                ") VALUES ("
                ":id, :tid, :aid, :ctype, :ct, :nonce, :tag, :kv"
                ") ON CONFLICT (tenant_id, channel_account_id, credential_type) "
                "DO UPDATE SET ciphertext = EXCLUDED.ciphertext, nonce = EXCLUDED.nonce, "
                "auth_tag = EXCLUDED.auth_tag, key_version = EXCLUDED.key_version, updated_at = "
                "now()"
            ),
            {
                "id": uuid.uuid4(),
                "tid": tenant_id,
                "aid": upserted_id,
                "ctype": _WA_OAUTH_CREDENTIAL,
                "ct": ciphertext,
                "nonce": nonce,
                "tag": auth_tag,
                "kv": key_version,
            },
        )
        return cast(uuid.UUID, upserted_id)

    async def evaluate_send_policy(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
        customer_id: uuid.UUID,
        recipient_address: str,
        content_type: MessageContentType,
        template_category: str | None = None,
        now_utc: datetime | None = None,
    ) -> WhatsAppSendPolicyDecision:
        """Enforce suppression_list, 24h CSW vs 7-day CTWA FEP, consent, and Oct 2026 pricing."""
        ref_now = now_utc or datetime.now(UTC)

        if await self._consent_service.is_suppressed(
            session, tenant_id, "whatsapp", recipient_address
        ):
            return WhatsAppSendPolicyDecision(
                allowed=False,
                block_reason="ERR_RECIPIENT_SUPPRESSED",
            )

        conv_row = (
            (
                await session.execute(
                    text(
                        "SELECT conv.csw_expires_at, conv.fep_expires_at, acct.config "
                        "FROM conversations conv "
                        "JOIN channel_accounts acct ON acct.id = conv.channel_account_id "
                        "WHERE conv.tenant_id = :tid AND conv.id = :cid"
                    ),
                    {"tid": tenant_id, "cid": conversation_id},
                )
            )
            .mappings()
            .first()
        )
        if conv_row is None:
            return WhatsAppSendPolicyDecision(
                allowed=False, block_reason="ERR_CONVERSATION_NOT_FOUND"
            )

        csw_exp = conv_row["csw_expires_at"]
        fep_exp = conv_row["fep_expires_at"]
        csw_active = csw_exp is not None and csw_exp > ref_now
        fep_active = fep_exp is not None and fep_exp > ref_now

        if content_type != MessageContentType.TEMPLATE:
            if not (csw_active or fep_active):
                return WhatsAppSendPolicyDecision(
                    allowed=False,
                    block_reason="ERR_WHATSAPP_CSW_EXPIRED",
                    csw_active=False,
                    fep_active=False,
                )
            if fep_active:
                return WhatsAppSendPolicyDecision(
                    allowed=True,
                    pricing_category="free_entry_point",
                    estimated_cost_usd=Decimal("0.000000"),
                    csw_active=csw_active,
                    fep_active=True,
                )
            cfg = conv_row["config"] or {}
            current_ym = ref_now.strftime("%Y-%m")
            used_count = (
                int(cfg.get("service_msg_monthly_count", 0))
                if cfg.get("service_msg_period_ym") == current_ym
                else 0
            )
            if used_count < _WA_FREE_MONTHLY_SERVICE_QUOTA:
                return WhatsAppSendPolicyDecision(
                    allowed=True,
                    pricing_category="free_service_tier",
                    estimated_cost_usd=Decimal("0.000000"),
                    csw_active=True,
                    fep_active=False,
                )
            return WhatsAppSendPolicyDecision(
                allowed=True,
                pricing_category="billable_service_2026_10",
                estimated_cost_usd=Decimal("0.008000"),
                csw_active=True,
                fep_active=False,
            )

        category = (template_category or "utility").lower()
        if category == "marketing":
            norm_addr = self._consent_service.normalize_address("whatsapp", recipient_address)
            if norm_addr.startswith("+1"):
                return WhatsAppSendPolicyDecision(
                    allowed=False,
                    block_reason="ERR_WHATSAPP_US_MARKETING_PROHIBITED",
                )
            if not (csw_active or fep_active):
                has_opt_in = await self._consent_service.has_valid_opt_in(
                    session, tenant_id, customer_id, "whatsapp"
                )
                if not has_opt_in:
                    return WhatsAppSendPolicyDecision(
                        allowed=False,
                        block_reason="ERR_WHATSAPP_OPT_IN_REQUIRED",
                    )

        if fep_active:
            return WhatsAppSendPolicyDecision(
                allowed=True,
                pricing_category="free_entry_point",
                estimated_cost_usd=Decimal("0.000000"),
                csw_active=csw_active,
                fep_active=True,
            )

        # Oct 2026 rule: utility templates inside CSW are billed as regular
        return WhatsAppSendPolicyDecision(
            allowed=True,
            pricing_category="billable_regular_2026_10",
            estimated_cost_usd=Decimal("0.020000")
            if category == "utility"
            else Decimal("0.050000"),
            csw_active=csw_active,
            fep_active=False,
        )

    def _resolve_storage(self, storage: Any | None = None) -> Any | None:
        target = storage if storage is not None else self._storage
        if target is not None:
            return target
        try:
            self._storage = ObjectStorageService(get_settings())
            return self._storage
        except Exception:  # pragma: no cover - local unit tests without S3 config
            return None

    async def _read_attachment_bytes(
        self, attachment: Mapping[str, Any], *, storage: Any | None = None
    ) -> bytes | None:
        storage_key = attachment.get("storage_key")
        store = self._resolve_storage(storage)
        if isinstance(storage_key, str) and storage_key and store is not None:
            try:
                return bytes(await store.download_bytes(storage_key))
            except Exception:  # noqa: BLE001
                pass
        encoded = attachment.get("inline_bytes_b64")
        if isinstance(encoded, str) and encoded:
            try:
                return base64.b64decode(encoded.encode("ascii"), validate=True)
            except (binascii.Error, ValueError):
                return None
        return None

    async def mirror_inbound_attachments(
        self,
        *,
        tenant_id: uuid.UUID,
        message_id: uuid.UUID,
        attachments: list[dict[str, Any]],
        access_token: str,
        storage: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Download temporary Meta media URLs into tenant-scoped object storage."""
        if not attachments or not access_token:
            return attachments
        store = self._resolve_storage(storage)
        updated: list[dict[str, Any]] = []
        auth_headers = {"Authorization": f"Bearer {access_token}"}

        async with self._client() as client:
            for idx, item in enumerate(attachments):
                att = dict(item)
                media_id = att.get("external_media_id")
                if not media_id or att.get("storage_key") or att.get("inline_bytes_b64"):
                    updated.append(att)
                    continue
                try:
                    meta_resp = await client.get(
                        f"{self._graph_base_url}/{media_id}",
                        headers=auth_headers,
                    )
                    if meta_resp.status_code >= 400:
                        att["mirror_error"] = f"meta_lookup_http_{meta_resp.status_code}"
                        updated.append(att)
                        continue
                    meta_json = meta_resp.json() if meta_resp.content else {}
                    media_url = str(meta_json.get("url") or "").strip()
                    if not media_url:
                        att["mirror_error"] = "meta_media_url_missing"
                        updated.append(att)
                        continue
                    if self._http_transport is None:
                        _assert_safe_media_download_url(media_url)
                    declared_size = meta_json.get("file_size")
                    if isinstance(declared_size, int) and declared_size > _WA_MAX_MEDIA_BYTES:
                        att["mirror_error"] = "media_too_large"
                        updated.append(att)
                        continue

                    dl_resp = await client.get(media_url, headers=auth_headers)
                    if dl_resp.status_code >= 400:
                        att["mirror_error"] = f"media_download_http_{dl_resp.status_code}"
                        updated.append(att)
                        continue
                    raw_bytes = dl_resp.content
                    if len(raw_bytes) > _WA_MAX_MEDIA_BYTES:
                        att["mirror_error"] = "media_too_large"
                        updated.append(att)
                        continue

                    mime_type = str(
                        meta_json.get("mime_type")
                        or att.get("mime_type")
                        or "application/octet-stream"
                    ).split(";", 1)[0].strip()
                    safe_name = _safe_media_filename(str(att.get("filename") or f"media_{idx}"))
                    storage_key = (
                        f"tenants/{tenant_id}/inbox/whatsapp/{message_id}/{idx}_{safe_name}"
                    )
                    stored_key: str | None = None
                    if store is not None:
                        try:
                            stored_key = str(
                                await store.upload_bytes(
                                    key=storage_key, data=raw_bytes, content_type=mime_type
                                )
                            )
                        except Exception:  # noqa: BLE001
                            stored_key = None

                    att["filename"] = safe_name
                    att["mime_type"] = mime_type
                    att["size_bytes"] = len(raw_bytes)
                    if stored_key is not None:
                        att["storage_key"] = stored_key
                        att["download_url"] = f"/api/v1/inbox/attachments/{message_id}/{idx}"
                        att["mirrored"] = True
                    elif len(raw_bytes) <= _WA_INLINE_FALLBACK_BYTES:
                        att["inline_bytes_b64"] = base64.b64encode(raw_bytes).decode("ascii")
                        att["download_url"] = f"/api/v1/inbox/attachments/{message_id}/{idx}"
                        att["mirrored"] = True
                    else:
                        att["mirror_error"] = "storage_unavailable"
                except Exception as exc:  # noqa: BLE001 - webhook durability outranks media mirror
                    att["mirror_error"] = str(exc)[:180]
                updated.append(att)
        return updated

    async def send_message(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        credentials: dict[str, Any],
        request: OutboundMessageRequest,
    ) -> OutboundSendResult:
        conv_cust = (
            await session.execute(
                text("SELECT customer_id FROM conversations WHERE tenant_id = :tid AND id = :cid"),
                {"tid": tenant_id, "cid": request.conversation_id},
            )
        ).scalar_one_or_none()
        if conv_cust is None:
            return OutboundSendResult(
                success=False, error_message="ERR_CONVERSATION_NOT_FOUND", retryable=False
            )

        decision = await self.evaluate_send_policy(
            session=session,
            tenant_id=tenant_id,
            conversation_id=request.conversation_id,
            customer_id=conv_cust,
            recipient_address=request.recipient_id,
            content_type=request.content_type,
            template_category=request.metadata.get("template_category"),
        )
        if not decision.allowed:
            return OutboundSendResult(
                success=False,
                error_message=decision.block_reason,
                retryable=False,
            )

        access_token = str(credentials.get("access_token", ""))
        body: dict[str, Any] = {"messaging_product": "whatsapp", "recipient_type": "individual"}
        norm = self._consent_service.normalize_address("whatsapp", request.recipient_id)
        if any(ch.isalpha() for ch in norm):
            body["recipient"] = norm
        else:
            body["to"] = norm.lstrip("+")

        reply_ctx = request.in_reply_to or (
            request.metadata.get("reply_to", {}).get("external_message_id")
            if isinstance(request.metadata.get("reply_to"), Mapping)
            else None
        )
        if isinstance(reply_ctx, str) and reply_ctx.strip():
            body["context"] = {"message_id": reply_ctx.strip()}

        async with self._client() as client:
            if request.content_type == MessageContentType.TEMPLATE and request.template_name:
                body["type"] = "template"
                body["template"] = {
                    "name": request.template_name,
                    "language": {"code": request.template_language or "en_US"},
                    "components": request.template_components,
                }
            elif isinstance(request.metadata.get("interactive"), Mapping):
                interactive_obj = WhatsAppInteractivePayload.model_validate(
                    request.metadata["interactive"]
                )
                body["type"] = "interactive"
                body["interactive"] = interactive_obj.to_meta_interactive()
            elif request.content_type == MessageContentType.MEDIA:
                raw_atts = request.metadata.get("attachments")
                first_att = raw_atts[0] if isinstance(raw_atts, list) and raw_atts else None
                if not isinstance(first_att, Mapping):
                    return OutboundSendResult(
                        success=False,
                        error_message="ERR_ATTACHMENT_UNAVAILABLE",
                        retryable=False,
                    )
                media_bytes = await self._read_attachment_bytes(first_att)
                if media_bytes is None:
                    return OutboundSendResult(
                        success=False,
                        error_message="ERR_ATTACHMENT_UNAVAILABLE",
                        retryable=False,
                    )
                mime_type = (
                    str(first_att.get("mime_type") or "application/octet-stream")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                filename = _safe_media_filename(str(first_att.get("filename") or "attachment"))
                media_resp = await client.post(
                    f"{self._graph_base_url}/{request.external_account_id}/media",
                    headers={"Authorization": f"Bearer {access_token}"},
                    data={"messaging_product": "whatsapp", "type": mime_type},
                    files={"file": (filename, media_bytes, mime_type)},
                )
                if media_resp.status_code >= 400:
                    err_data = media_resp.json().get("error", {}) if media_resp.content else {}
                    expl = explain_meta_error(
                        err_data, http_status=media_resp.status_code, step="media_upload"
                    )
                    return OutboundSendResult(
                        success=False,
                        error_code=expl.code or media_resp.status_code,
                        error_message=expl.meta_message or media_resp.text,
                        error_explanation=expl.model_dump(mode="json"),
                        retryable=expl.retryable,
                    )
                media_id = str((media_resp.json() if media_resp.content else {}).get("id") or "")
                if not media_id:
                    return OutboundSendResult(
                        success=False,
                        error_message="ERR_META_MEDIA_ID_MISSING",
                        retryable=False,
                    )
                wa_media_type = classify_whatsapp_media_type(mime_type)
                media_payload: dict[str, Any] = {"id": media_id}
                caption = (request.body_text or "").strip()
                if (
                    caption
                    and wa_media_type in {"image", "video", "document"}
                    and caption != filename
                ):
                    media_payload["caption"] = caption[:1024]
                if wa_media_type == "document":
                    media_payload["filename"] = filename
                if wa_media_type == "audio" and mime_type in {"audio/ogg", "audio/opus"}:
                    media_payload["voice"] = True
                body["type"] = wa_media_type
                body[wa_media_type] = media_payload
            else:
                body["type"] = "text"
                body["text"] = {"preview_url": False, "body": request.body_text or ""}

            resp = await client.post(
                f"{self._graph_base_url}/{request.external_account_id}/messages",
                headers={"Authorization": f"Bearer {access_token}"},
                json=body,
            )

        if resp.status_code >= 400:
            err_data = resp.json().get("error", {}) if resp.content else {}
            explanation = explain_meta_error(
                err_data, http_status=resp.status_code, step="send_message"
            )
            return OutboundSendResult(
                success=False,
                error_code=explanation.code or resp.status_code,
                error_message=explanation.meta_message or resp.text,
                error_explanation=explanation.model_dump(mode="json"),
                retryable=explanation.retryable,
            )

        wamid = ((resp.json().get("messages") or [{}])[0]).get("id")
        if request.content_type != MessageContentType.TEMPLATE:
            current_ym = datetime.now(UTC).strftime("%Y-%m")
            await session.execute(
                text(
                    "UPDATE channel_accounts SET config = jsonb_set("
                    "jsonb_set(config, '{service_msg_period_ym}', to_jsonb(CAST(:ym AS text))), "
                    "'{service_msg_monthly_count}', "
                    "to_jsonb(CASE WHEN config->>'service_msg_period_ym' = :ym "
                    "THEN COALESCE((config->>'service_msg_monthly_count')::int, 0) + 1 ELSE 1 END)"
                    "), updated_at = now() WHERE tenant_id = :tid AND id = :aid"
                ),
                {"tid": tenant_id, "aid": request.channel_account_id, "ym": current_ym},
            )

        return OutboundSendResult(
            success=True,
            external_message_id=wamid,
            estimated_cost_usd=decision.estimated_cost_usd,
            pricing_category=decision.pricing_category,
        )

    async def send_reaction(
        self,
        *,
        external_account_id: str,
        recipient_id: str,
        target_external_message_id: str,
        emoji: str,
        access_token: str,
    ) -> OutboundSendResult:
        """Send or clear an emoji reaction on an existing WhatsApp message."""
        norm = self._consent_service.normalize_address("whatsapp", recipient_id)
        body: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "type": "reaction",
            "reaction": {
                "message_id": target_external_message_id,
                "emoji": emoji,
            },
        }
        if any(ch.isalpha() for ch in norm):
            body["recipient"] = norm
        else:
            body["to"] = norm.lstrip("+")
        async with self._client() as client:
            resp = await client.post(
                f"{self._graph_base_url}/{external_account_id}/messages",
                headers={"Authorization": f"Bearer {access_token}"},
                json=body,
            )
        if resp.status_code >= 400:
            err_data = resp.json().get("error", {}) if resp.content else {}
            explanation = explain_meta_error(
                err_data, http_status=resp.status_code, step="send_reaction"
            )
            return OutboundSendResult(
                success=False,
                error_code=explanation.code or resp.status_code,
                error_message=explanation.meta_message or resp.text,
                error_explanation=explanation.model_dump(mode="json"),
                retryable=explanation.retryable,
            )
        wamid = ((resp.json().get("messages") or [{}])[0]).get("id")
        return OutboundSendResult(success=True, external_message_id=wamid)


def _get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        engine = create_async_engine(os.environ["DATABASE_RUNTIME_URL"], future=True)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        request.app.state.session_factory = factory
    return factory


@whatsapp_router.post("/embedded-signup", response_model=EmbeddedSignupResponse)
async def complete_whatsapp_embedded_signup(
    payload: EmbeddedSignupRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(_require_channel_connector)],
) -> EmbeddedSignupResponse:
    session_factory = _get_session_factory(request)
    crypto = EnvelopeCryptoService(get_settings())
    adapter = WhatsAppAdapter()
    async with tenant_session(session_factory, principal.tenant_id) as session:
        owner_uid, vis_scope = await resolve_connect_ownership(
            session,
            principal,
            payload.visibility_scope,
            payload.owner_user_id,
            allow_agent_self_bind=payload.is_coexistence,
        )
        await assert_channel_bind_allowed(
            session,
            principal.tenant_id,
            ChannelType.WHATSAPP_COEXISTENCE
            if payload.is_coexistence
            else ChannelType.WHATSAPP_CLOUD,
            payload.phone_number_id,
            actor_user_id=principal.user_id,
            actor_is_admin=principal.role in (UserRole.OWNER, UserRole.ADMIN),
        )
        try:
            account_id = await adapter.complete_embedded_signup(
                session=session,
                tenant_id=principal.tenant_id,
                crypto_service=crypto,
                code=payload.code,
                waba_id=payload.waba_id,
                phone_number_id=payload.phone_number_id,
                is_coexistence=payload.is_coexistence,
                display_name=payload.display_name,
                owner_user_id=owner_uid,
                visibility_scope=vis_scope,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Meta Embedded Signup v4 failed: {exc}",
            ) from exc

        await record_audit_event(
            session=session,
            tenant_id=principal.tenant_id,
            actor_type="human_user",
            actor_id=str(principal.user_id),
            action="channel.whatsapp_connected",
            resource_type="channel_account",
            resource_id=account_id,
            after_state={
                "waba_id": payload.waba_id,
                "phone_number_id": payload.phone_number_id,
                "is_coexistence": payload.is_coexistence,
                "owner_user_id": str(owner_uid) if owner_uid else None,
                "visibility_scope": vis_scope,
            },
        )

    ctype = (
        ChannelType.WHATSAPP_COEXISTENCE if payload.is_coexistence else ChannelType.WHATSAPP_CLOUD
    )
    return EmbeddedSignupResponse(
        channel_account_id=account_id,
        channel_type=ctype,
        mps_cap=_WA_COEXISTENCE_MPS if payload.is_coexistence else _WA_CLOUD_MPS,
    )


@whatsapp_connect_router.post("/connect", response_model=ConnectMessagingResponse)
async def connect_whatsapp_direct(
    payload: WhatsAppDirectConnectRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(_require_channel_connector)],
) -> ConnectMessagingResponse:
    """Direct Token Quick-Connect for WhatsApp Cloud API and Coexistence numbers.

    Sales roles may self-bind a personal Coexistence number (their own business handset),
    while official Cloud API onboarding stays admin-only. The access token only ever lands
    in the envelope-encrypted credential vault, never in ``config``, logs, or the response.
    """
    token = provider_token(payload.access_token)
    channel_type = (
        ChannelType.WHATSAPP_COEXISTENCE if payload.is_coexistence else ChannelType.WHATSAPP_CLOUD
    )
    effective_name = (payload.display_name or "").strip() or (
        f"WhatsApp Coexistence ({payload.phone_number_id})"
        if payload.is_coexistence
        else f"WhatsApp Cloud ({payload.phone_number_id})"
    )
    rate_limit_profile = {
        "mps": _WA_COEXISTENCE_MPS if payload.is_coexistence else _WA_CLOUD_MPS,
        "coexistence": payload.is_coexistence,
    }
    tenant = principal.tenant_id
    async with tenant_session(_get_session_factory(request), tenant) as session:
        owner_uid, vis_scope = await resolve_connect_ownership(
            session,
            principal,
            payload.visibility_scope,
            payload.owner_user_id,
            allow_agent_self_bind=payload.is_coexistence,
        )
        aid = await register_messaging_account(
            session,
            tenant,
            channel_type,
            payload.phone_number_id,
            effective_name,
            owner_user_id=owner_uid,
            visibility_scope=vis_scope,
            actor_user_id=principal.user_id,
            actor_is_admin=principal.role in (UserRole.OWNER, UserRole.ADMIN),
            config_patch={
                "waba_id": payload.waba_id,
                "phone_number_id": payload.phone_number_id,
            },
        )
        await session.execute(
            text(
                "UPDATE channel_accounts SET rate_limit_profile = CAST(:rate AS jsonb), "
                "updated_at = now() WHERE tenant_id = :tid AND id = :aid"
            ),
            {
                "rate": json.dumps(rate_limit_profile),
                "tid": tenant,
                "aid": aid,
            },
        )
        await CredentialVaultHelper().save_secret_json(
            session,
            tenant,
            aid,
            _WA_OAUTH_CREDENTIAL,
            {
                "access_token": token,
                "waba_id": payload.waba_id,
                "phone_number_id": payload.phone_number_id,
            },
        )
        await record_audit_event(
            session=session,
            tenant_id=tenant,
            actor_type="human_user",
            actor_id=str(principal.user_id),
            action="channel.whatsapp_connected",
            resource_type="channel_account",
            resource_id=aid,
            after_state={
                "waba_id": payload.waba_id,
                "phone_number_id": payload.phone_number_id,
                "is_coexistence": payload.is_coexistence,
                "credential_type": _WA_OAUTH_CREDENTIAL,
                "owner_user_id": str(owner_uid) if owner_uid else None,
                "visibility_scope": vis_scope,
            },
        )
    return ConnectMessagingResponse(
        channel_account_id=aid,
        external_account_id=payload.phone_number_id,
        display_name=effective_name,
        owner_user_id=owner_uid,
        visibility_scope=vis_scope,
    )


whatsapp_router.include_router(whatsapp_connect_router)


@whatsapp_router.post("/consent/opt-in")
async def record_whatsapp_opt_in(
    payload: ConsentOptInRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(_require_consent_writer)],
) -> dict[str, str]:
    session_factory = _get_session_factory(request)
    consent = ConsentAndSuppressionService()
    async with tenant_session(session_factory, principal.tenant_id) as session:
        rec_id = await consent.record_opt_in(
            session=session,
            tenant_id=principal.tenant_id,
            customer_id=payload.customer_id,
            channel_type="whatsapp",
            proof_source=payload.proof_source,
            scope=payload.scope,
            disclosed_business_name=payload.disclosed_business_name,
            proof_ip=request.client.host if request.client else None,
            normalized_address=payload.normalized_phone,
        )
    return {"consent_record_id": str(rec_id), "status": "opted_in"}


async def _load_whatsapp_account_for_templates(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    account_id: uuid.UUID,
    principal: CurrentPrincipal,
    require_write: bool = False,
) -> dict[str, Any]:
    acct = (
        (
            await session.execute(
                text(
                    "SELECT id, channel_type, external_account_id, owner_user_id, "
                    "visibility_scope, config "
                    "FROM channel_accounts WHERE tenant_id = :tid AND id = :aid"
                ),
                {"tid": tenant_id, "aid": account_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if acct is None or str(acct["channel_type"]) not in {
        ChannelType.WHATSAPP_CLOUD.value,
        ChannelType.WHATSAPP_COEXISTENCE.value,
    }:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="WhatsApp channel account not found",
        )
    if principal.role == UserRole.AGENT:
        owns_personal = (
            acct["visibility_scope"] == "personal" and acct["owner_user_id"] == principal.user_id
        )
        can_read_shared = (
            not require_write
            and acct["visibility_scope"] == "shared"
            and acct["owner_user_id"] is None
        )
        if not owns_personal and not can_read_shared:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="ERR_INSUFFICIENT_ROLE",
            )
    return dict(acct)


@whatsapp_router.get(
    "/accounts/{account_id}/templates",
    response_model=PaginatedResponse[WhatsAppTemplateRead],
)
async def list_whatsapp_templates(
    account_id: uuid.UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(_require_channel_connector)],
    status_filter: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[WhatsAppTemplateRead]:
    session_factory = _get_session_factory(request)
    async with tenant_session(session_factory, principal.tenant_id) as session:
        await _load_whatsapp_account_for_templates(
            session,
            tenant_id=principal.tenant_id,
            account_id=account_id,
            principal=principal,
            require_write=False,
        )
        where_parts = [
            "tenant_id = :tid",
            "channel_account_id = :aid",
        ]
        params: dict[str, Any] = {
            "tid": principal.tenant_id,
            "aid": account_id,
            "limit": limit,
            "offset": offset,
        }
        if status_filter:
            where_parts.append("status = :st")
            params["st"] = _normalize_template_status(status_filter)
        if q and q.strip():
            where_parts.append("name ILIKE :q")
            params["q"] = f"%{q.strip()}%"
        where_sql = " AND ".join(where_parts)
        total = int(
            await session.scalar(
                text(f"SELECT count(*) FROM whatsapp_templates WHERE {where_sql}"),
                params,
            )
            or 0
        )
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT id, channel_account_id, external_template_id, name, language, "
                        "category, status, components, rejected_reason, last_synced_at "
                        f"FROM whatsapp_templates WHERE {where_sql} "
                        "ORDER BY CASE WHEN status = 'APPROVED' THEN 0 ELSE 1 END, "
                        "name ASC, language ASC "
                        "LIMIT :limit OFFSET :offset"
                    ),
                    params,
                )
            )
            .mappings()
            .all()
        )
        return PaginatedResponse[WhatsAppTemplateRead].build(
            items=[WhatsAppTemplateRead.model_validate(dict(r)) for r in rows],
            total=total,
            limit=limit,
            offset=offset,
        )


@whatsapp_router.post(
    "/accounts/{account_id}/templates/sync",
    response_model=WhatsAppTemplateSyncResponse,
)
async def sync_whatsapp_templates(
    account_id: uuid.UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(_require_channel_connector)],
) -> WhatsAppTemplateSyncResponse:
    session_factory = _get_session_factory(request)
    transport = getattr(request.app.state, "whatsapp_http_transport", None)
    adapter = WhatsAppAdapter(http_transport=transport)
    async with tenant_session(session_factory, principal.tenant_id) as session:
        acct = await _load_whatsapp_account_for_templates(
            session,
            tenant_id=principal.tenant_id,
            account_id=account_id,
            principal=principal,
            require_write=True,
        )
        try:
            creds, _ = await CredentialVaultHelper().load_secret_json(
                session, principal.tenant_id, account_id, _WA_OAUTH_CREDENTIAL
            )
        except AppError:
            creds = {}
        access_token = str(creds.get("access_token") or "").strip()
        waba_id = str(
            creds.get("waba_id") or (acct.get("config") or {}).get("waba_id") or ""
        ).strip()
        if not access_token or not waba_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="ERR_WHATSAPP_CREDENTIALS_MISSING",
            )
        async with adapter._client() as client:
            resp = await client.get(
                f"{adapter._graph_base_url}/{waba_id}/message_templates",
                params={"limit": 100},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code >= 400:
            err_data = resp.json().get("error", {}) if resp.content else {}
            explanation = explain_meta_error(
                err_data, http_status=resp.status_code, step="waba_templates"
            )
            raise HTTPException(
                status_code=explanation.http_status,
                detail=explanation.model_dump(mode="json"),
            )
        raw_items = (resp.json() if resp.content else {}).get("data") or []
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            lang = str(item.get("language") or "en_US").strip()
            cat = _normalize_template_category(item.get("category"))
            st = _normalize_template_status(item.get("status"))
            comps = item.get("components") if isinstance(item.get("components"), list) else []
            rejected_reason = str(item.get("rejected_reason") or "").strip() or None
            ext_id = str(item.get("id")) if item.get("id") is not None else None
            await session.execute(
                text(
                    "INSERT INTO whatsapp_templates ("
                    "id, tenant_id, channel_account_id, external_template_id, "
                    "name, language, category, status, components, rejected_reason, "
                    "last_synced_at, updated_at"
                    ") VALUES ("
                    ":id, :tid, :aid, :etid, :name, :lang, :cat, :st, CAST(:comps AS jsonb), "
                    ":reason, now(), now()"
                    ") ON CONFLICT (tenant_id, channel_account_id, name, language) "
                    "DO UPDATE SET external_template_id = COALESCE("
                    "EXCLUDED.external_template_id, "
                    "whatsapp_templates.external_template_id), "
                    "category = EXCLUDED.category, status = EXCLUDED.status, "
                    "components = EXCLUDED.components, rejected_reason = EXCLUDED.rejected_reason, "
                    "last_synced_at = now(), updated_at = now()"
                ),
                {
                    "id": uuid.uuid4(),
                    "tid": principal.tenant_id,
                    "aid": account_id,
                    "etid": ext_id,
                    "name": name,
                    "lang": lang,
                    "cat": cat,
                    "st": st,
                    "comps": json.dumps(comps),
                    "reason": rejected_reason,
                },
            )
        await record_audit_event(
            session=session,
            tenant_id=principal.tenant_id,
            actor_type="human_user",
            actor_id=str(principal.user_id),
            action="channel.whatsapp_templates_synced",
            resource_type="channel_account",
            resource_id=account_id,
            after_state={"synced_count": len(raw_items)},
        )
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT id, channel_account_id, external_template_id, name, language, "
                        "category, status, components, rejected_reason, last_synced_at "
                        "FROM whatsapp_templates "
                        "WHERE tenant_id = :tid AND channel_account_id = :aid "
                        "ORDER BY name ASC, language ASC LIMIT 100"
                    ),
                    {"tid": principal.tenant_id, "aid": account_id},
                )
            )
            .mappings()
            .all()
        )
        return WhatsAppTemplateSyncResponse(
            synced_count=len(raw_items),
            items=[WhatsAppTemplateRead.model_validate(dict(r)) for r in rows],
        )


@whatsapp_router.post(
    "/accounts/{account_id}/templates",
    response_model=WhatsAppTemplateRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_whatsapp_template(
    account_id: uuid.UUID,
    payload: WhatsAppTemplateCreateRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(_require_channel_connector)],
) -> WhatsAppTemplateRead:
    session_factory = _get_session_factory(request)
    transport = getattr(request.app.state, "whatsapp_http_transport", None)
    adapter = WhatsAppAdapter(http_transport=transport)
    normalized_name = payload.name.strip().lower().replace(" ", "_")
    normalized_lang = payload.language.strip() or "en_US"
    async with tenant_session(session_factory, principal.tenant_id) as session:
        acct = await _load_whatsapp_account_for_templates(
            session,
            tenant_id=principal.tenant_id,
            account_id=account_id,
            principal=principal,
            require_write=True,
        )
        ext_id: str | None = None
        effective_status: str = payload.status
        if payload.submit_to_meta:
            try:
                creds, _ = await CredentialVaultHelper().load_secret_json(
                    session, principal.tenant_id, account_id, _WA_OAUTH_CREDENTIAL
                )
            except AppError:
                creds = {}
            access_token = str(creds.get("access_token") or "").strip()
            waba_id = str(
                creds.get("waba_id") or (acct.get("config") or {}).get("waba_id") or ""
            ).strip()
            if not access_token or not waba_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="ERR_WHATSAPP_CREDENTIALS_MISSING",
                )
            async with adapter._client() as client:
                resp = await client.post(
                    f"{adapter._graph_base_url}/{waba_id}/message_templates",
                    headers={"Authorization": f"Bearer {access_token}"},
                    json={
                        "name": normalized_name,
                        "language": normalized_lang,
                        "category": payload.category,
                        "components": payload.components,
                    },
                )
            if resp.status_code >= 400:
                err_data = resp.json().get("error", {}) if resp.content else {}
                explanation = explain_meta_error(
                    err_data, http_status=resp.status_code, step="waba_templates"
                )
                raise HTTPException(
                    status_code=explanation.http_status,
                    detail=explanation.model_dump(mode="json"),
                )
            resp_json = resp.json() if resp.content else {}
            ext_id = str(resp_json.get("id")) if resp_json.get("id") is not None else None
            effective_status = _normalize_template_status(resp_json.get("status") or "PENDING")

        tpl_id = uuid.uuid4()
        row = (
            (
                await session.execute(
                    text(
                        "INSERT INTO whatsapp_templates ("
                        "id, tenant_id, channel_account_id, external_template_id, "
                        "name, language, category, status, components, last_synced_at, updated_at"
                        ") VALUES ("
                        ":id, :tid, :aid, :etid, :name, :lang, :cat, :st, "
                        "CAST(:comps AS jsonb), now(), now()"
                        ") ON CONFLICT (tenant_id, channel_account_id, name, language) "
                        "DO UPDATE SET external_template_id = COALESCE("
                        "EXCLUDED.external_template_id, "
                        "whatsapp_templates.external_template_id), "
                        "category = EXCLUDED.category, status = EXCLUDED.status, "
                        "components = EXCLUDED.components, "
                        "last_synced_at = now(), updated_at = now() "
                        "RETURNING id, channel_account_id, external_template_id, name, language, "
                        "category, status, components, rejected_reason, last_synced_at"
                    ),
                    {
                        "id": tpl_id,
                        "tid": principal.tenant_id,
                        "aid": account_id,
                        "etid": ext_id,
                        "name": normalized_name,
                        "lang": normalized_lang,
                        "cat": payload.category,
                        "st": effective_status,
                        "comps": json.dumps(payload.components),
                    },
                )
            )
            .mappings()
            .one()
        )
        await record_audit_event(
            session=session,
            tenant_id=principal.tenant_id,
            actor_type="human_user",
            actor_id=str(principal.user_id),
            action="channel.whatsapp_template_created",
            resource_type="channel_account",
            resource_id=account_id,
            after_state={
                "name": normalized_name,
                "language": normalized_lang,
                "status": effective_status,
                "submit_to_meta": payload.submit_to_meta,
            },
        )
        return WhatsAppTemplateRead.model_validate(dict(row))
