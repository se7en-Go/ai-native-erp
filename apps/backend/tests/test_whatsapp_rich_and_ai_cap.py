"""PG17 integration tests for WhatsApp rich media, templates, interactions, errors & AI cap."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import redis.asyncio as aioredis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import erp_core.channels.models  # noqa: F401
import erp_core.tenancy.models  # noqa: F401
from erp_core.ai_engine.auto_reply_router import router as auto_reply_router
from erp_core.ai_engine.auto_reply_service import AutoReplyService
from erp_core.channels.adapters.base import AdapterRegistry, OutboundMessageRequest
from erp_core.channels.adapters.whatsapp import WhatsAppAdapter, whatsapp_router
from erp_core.channels.adapters.whatsapp_meta import (
    WhatsAppInteractivePayload,
    explain_meta_error,
)
from erp_core.channels.ecommerce.base import CredentialVaultHelper
from erp_core.channels.inbox_router import _require_inbox_access, inbox_router
from erp_core.channels.inbox_service import AttachmentStore
from erp_core.channels.ingress_worker import process_raw_webhook_event, send_outbound_message
from erp_core.channels.messaging_accounts import register_messaging_account
from erp_core.channels.settings_router import router as channel_settings_router
from erp_core.channels.webhook_store import accept_raw_webhook_event
from erp_core.shared.config import get_settings
from erp_core.shared.crypto import EnvelopeCryptoService
from erp_core.shared.db import tenant_session
from erp_core.shared.enums import ChannelType, UserRole
from erp_core.shared.errors import register_exception_handlers
from erp_core.tenancy.dependencies import CurrentPrincipal, get_current_principal
from erp_core.tenancy.security import hash_password

RuntimeFactory = async_sessionmaker[AsyncSession]


class InMemoryAttachmentStore(AttachmentStore):
    """Deterministic AttachmentStore backed by dict so tests avoid live S3 coupling."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def ensure_bucket_exists(self) -> None:
        return None

    async def upload_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        self.objects[key] = (bytes(data), content_type)
        return key

    async def download_bytes(self, key: str) -> bytes:
        return self.objects[key][0]


class DeterministicAutoReplyService(AutoReplyService):
    """Offline AutoReplyService stub that hits real PG17 turn-cap SQL & audit rows."""

    def __init__(self) -> None:
        super().__init__()
        self._customer_stub = {"name": "Lena Buyer", "company": "Berlin LED"}
        self._evidence_stub = [
            {
                "tool_call_id": "tc_11111111222233334444555566667777",
                "tool_name": "get_live_sku_pricing_and_stock",
                "summary": "grounded",
                "data": {
                    "sku": "LED-1",
                    "qty_requested": 100,
                    "applied_moq_tier": 100,
                    "applied_unit_price_usd": "9.50",
                    "available_qty": 450,
                    "lead_time_days": 7,
                    "incoterm": "FOB",
                    "source_tool_call_id": "tc_11111111222233334444555566667777",
                },
            }
        ]
        self._kb_stub = [
            {
                "chunk_id": "chunk-1",
                "doc_id": "doc-1",
                "doc_title": "LED Spec",
                "snippet": "24V IP67 COB strips.",
                "score": 0.9,
            }
        ]

    async def _customer_summary(
        self, session: AsyncSession, tenant_id: UUID, customer_id: UUID
    ) -> dict[str, str]:
        return dict(self._customer_stub)

    async def _collect_tool_evidence(
        self,
        session: AsyncSession,
        tenant_id: UUID,
        customer_id: UUID,
        message_text: str,
    ) -> list[dict[str, Any]]:
        return list(self._evidence_stub)

    async def _search_kb(
        self, session: AsyncSession, tenant_id: UUID, message_text: str, limit: int
    ) -> list[dict[str, Any]]:
        return list(self._kb_stub)


@dataclass
class Harness:
    app: FastAPI
    store: InMemoryAttachmentStore
    enqueued_outbound: list[dict[str, Any]] = field(default_factory=list)
    current: dict[str, CurrentPrincipal] = field(default_factory=dict)

    def act_as(self, actor: CurrentPrincipal) -> None:
        self.current["principal"] = actor

    def client(self) -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=self.app), base_url="http://testserver")


@pytest.fixture
async def pg_ctx() -> AsyncIterator[tuple[RuntimeFactory, RuntimeFactory, aioredis.Redis]]:
    runtime_engine = create_async_engine(os.environ["DATABASE_RUNTIME_URL"], future=True)
    migrator_engine = create_async_engine(os.environ["DATABASE_MIGRATOR_URL"], future=True)
    runtime_factory = async_sessionmaker(
        runtime_engine, class_=AsyncSession, expire_on_commit=False
    )
    broker_factory = async_sessionmaker(
        migrator_engine, class_=AsyncSession, expire_on_commit=False
    )
    redis = aioredis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/11"))
    try:
        yield runtime_factory, broker_factory, redis
    finally:
        await redis.aclose()
        await runtime_engine.dispose()
        await migrator_engine.dispose()


def _sign_meta(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def _enqueue_wa_webhook(
    broker_factory: RuntimeFactory,
    *,
    tenant_id: UUID,
    external_event_id: str,
    external_account_id: str | None,
    payload: bytes,
    secret: str,
) -> UUID:
    event_id = uuid4()
    async with broker_factory() as sys_sess:
        inserted = await accept_raw_webhook_event(
            sys_sess,
            event_id=event_id,
            tenant_id=tenant_id,
            channel_type=ChannelType.WHATSAPP_CLOUD.value,
            external_event_id=external_event_id,
            external_account_id=external_account_id,
            headers_json=json.dumps({"x-hub-signature-256": _sign_meta(payload, secret)}),
            payload_json=payload.decode(),
        )
        await sys_sess.commit()
    assert inserted is not None
    return inserted


async def _seed_wa_workspace(
    runtime_factory: RuntimeFactory,
    *,
    waba_id: str,
    phone_number_id: str,
    access_token: str = "EAAG_TEST_TOKEN",
    default_ai_auto_reply: bool = False,
    default_max_turns: int = 5,
    with_csw_active: bool = True,
) -> dict[str, Any]:
    tenant_id = uuid4()
    owner_id = uuid4()
    account_id = uuid4()
    crypto = EnvelopeCryptoService(get_settings())
    async with tenant_session(runtime_factory, tenant_id) as sess:
        await sess.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:tid, :slug, 'WA Rich Co')"),
            {"tid": tenant_id, "slug": f"wa-rich-{tenant_id.hex[:10]}"},
        )
        await sess.execute(
            text(
                "INSERT INTO users (id, email, full_name, password_hash) "
                "VALUES (:uid, :email, 'Owner WA', :ph)"
            ),
            {
                "uid": owner_id,
                "email": f"owner-{owner_id.hex[:8]}@wa.test",
                "ph": hash_password("WaRich2026!"),
            },
        )
        await sess.execute(
            text(
                "INSERT INTO tenant_memberships (id, tenant_id, user_id, role) "
                "VALUES (:id, :tid, :uid, 'owner')"
            ),
            {"id": uuid4(), "tid": tenant_id, "uid": owner_id},
        )
        await crypto.provision_tenant_dek(sess, tenant_id)
        account_id = await register_messaging_account(
            sess,
            tenant_id,
            ChannelType.WHATSAPP_CLOUD,
            phone_number_id,
            "WA Official",
            actor_user_id=owner_id,
            actor_is_admin=True,
            config_patch={
                "waba_id": waba_id,
                "phone_number_id": phone_number_id,
                "default_ai_auto_reply": default_ai_auto_reply,
                "default_ai_auto_reply_max_turns": default_max_turns,
            },
        )
        await CredentialVaultHelper().save_secret_json(
            sess,
            tenant_id,
            account_id,
            "oauth_token",
            {
                "access_token": access_token,
                "waba_id": waba_id,
                "phone_number_id": phone_number_id,
            },
        )
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "account_id": account_id,
        "principal": CurrentPrincipal(
            user_id=owner_id,
            tenant_id=tenant_id,
            role=UserRole.OWNER,
            email=f"owner-{owner_id.hex[:8]}@wa.test",
        ),
    }


def _build_harness(
    runtime_factory: RuntimeFactory,
    redis: aioredis.Redis,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    auto_reply_service: AutoReplyService | None = None,
) -> Harness:
    app = FastAPI()
    register_exception_handlers(app)
    store = InMemoryAttachmentStore()
    enqueued: list[dict[str, Any]] = []

    async def _fake_enqueue(payload: dict[str, Any]) -> None:
        enqueued.append(payload)

    app.state.session_factory = runtime_factory
    app.state.redis = redis
    app.state.storage = store
    app.state.outbound_enqueue_fn = _fake_enqueue
    if transport is not None:
        app.state.whatsapp_http_transport = transport
    if auto_reply_service is not None:
        app.state.auto_reply_service = auto_reply_service

    app.include_router(inbox_router)
    app.include_router(whatsapp_router)
    app.include_router(auto_reply_router)
    app.include_router(channel_settings_router)

    harness = Harness(app=app, store=store, enqueued_outbound=enqueued)

    async def _principal() -> CurrentPrincipal:
        return harness.current["principal"]

    app.dependency_overrides[get_current_principal] = _principal
    app.dependency_overrides[_require_inbox_access] = _principal
    return harness


@pytest.mark.asyncio
async def test_whatsapp_templates_force_rls_fail_closed_and_cross_tenant_isolation(
    pg_ctx: tuple[RuntimeFactory, RuntimeFactory, aioredis.Redis],
) -> None:
    runtime_factory, _broker_factory, _redis = pg_ctx
    seed_a = await _seed_wa_workspace(runtime_factory, waba_id="waba_a", phone_number_id="pn_a")
    seed_b = await _seed_wa_workspace(runtime_factory, waba_id="waba_b", phone_number_id="pn_b")

    async with tenant_session(runtime_factory, seed_a["tenant_id"]) as sess_a:
        await sess_a.execute(
            text(
                "INSERT INTO whatsapp_templates "
                "(id, tenant_id, channel_account_id, name, language, category, status, components) "
                "VALUES ("
                ":id, :tid, :aid, 'order_paid', 'en_US', 'UTILITY', 'APPROVED', '[]'::jsonb)"
            ),
            {"id": uuid4(), "tid": seed_a["tenant_id"], "aid": seed_a["account_id"]},
        )

    # Tenant B cannot see Tenant A templates under FORCE RLS.
    async with tenant_session(runtime_factory, seed_b["tenant_id"]) as sess_b:
        count_b = await sess_b.scalar(text("SELECT COUNT(*) FROM whatsapp_templates"))
        assert int(count_b or 0) == 0

    # Fail-closed without tenant context (empty app.current_tenant_id).
    async with runtime_factory() as raw_sess:
        count_raw = await raw_sess.scalar(text("SELECT COUNT(*) FROM whatsapp_templates"))
        assert int(count_raw or 0) == 0


@pytest.mark.asyncio
async def test_whatsapp_media_mirror_quote_reactions_interactive_errors_and_templates(
    monkeypatch: pytest.MonkeyPatch,
    pg_ctx: tuple[RuntimeFactory, RuntimeFactory, aioredis.Redis],
) -> None:
    monkeypatch.setenv("WHATSAPP_APP_ID", "app_wa")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "secret_wa_rich")

    runtime_factory, broker_factory, redis = pg_ctx
    waba_id = f"waba_{uuid4().hex[:8]}"
    phone_id = f"pn_{uuid4().hex[:8]}"
    seed = await _seed_wa_workspace(
        runtime_factory,
        waba_id=waba_id,
        phone_number_id=phone_id,
        default_ai_auto_reply=False,
        default_max_turns=3,
    )

    graph_requests: list[tuple[str, str, dict[str, Any]]] = []
    media_fail_mode = {"fail": False}
    sync_fail_mode = {"fail": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and f"/{phone_id}/media" in url:
            return httpx.Response(200, json={"id": "meta_uploaded_media_77"})
        if request.method == "POST" and f"/{phone_id}/messages" in url:
            payload = json.loads(request.content.decode())
            graph_requests.append((request.method, url, payload))
            if payload.get("text", {}).get("body") == "__TRIGGER_131047__":
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "code": 131047,
                            "message": "Re-engagement message",
                            "fbtrace_id": "FB_TRACE_131047",
                        }
                    },
                )
            return httpx.Response(
                200, json={"messages": [{"id": f"wamid.out.{uuid4().hex[:8]}"}]}
            )
        if request.method == "GET" and url.endswith("/media_audio_1"):
            if media_fail_mode["fail"]:
                return httpx.Response(500, json={"error": {"message": "upstream media down"}})
            return httpx.Response(
                200,
                json={
                    "url": "https://lookaside.fbsbx.com/wa/media_audio_1.ogg",
                    "mime_type": "audio/ogg",
                },
            )
        if request.method == "GET" and "media_audio_1.ogg" in url:
            return httpx.Response(
                200,
                content=b"OggS-fake-voice-bytes",
                headers={"Content-Type": "audio/ogg"},
            )
        if request.method == "GET" and url.endswith("/media_broken_2"):
            return httpx.Response(404, json={"error": {"code": 100, "message": "not found"}})
        if request.method == "GET" and f"/{waba_id}/message_templates" in url:
            if sync_fail_mode["fail"]:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "code": 190,
                            "error_subcode": 463,
                            "message": "Session has expired",
                            "fbtrace_id": "FB_TRACE_SYNC_190",
                        }
                    },
                )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "tpl_meta_1",
                            "name": "order_shipped_notice",
                            "language": "en_US",
                            "category": "UTILITY",
                            "status": "APPROVED",
                            "components": [
                                {"type": "BODY", "text": "Hi {{1}}, order {{2}} shipped."}
                            ],
                        }
                    ]
                },
            )
        return httpx.Response(
            400,
            json={"error": {"code": 190, "error_subcode": 463, "message": "Expired token"}},
        )

    transport = httpx.MockTransport(_handler)
    adapter = WhatsAppAdapter(http_transport=transport)
    registry = AdapterRegistry()
    registry.register("whatsapp", adapter)
    registry.register(ChannelType.WHATSAPP_CLOUD.value, adapter)
    registry.register(ChannelType.WHATSAPP_COEXISTENCE.value, adapter)

    harness = _build_harness(runtime_factory, redis, transport=transport)
    harness.act_as(seed["principal"])

    from erp_core.shared import storage as storage_mod

    async def _mem_upload(
        self: Any, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        return await harness.store.upload_bytes(key, data, content_type=content_type)

    async def _mem_download(self: Any, key: str) -> bytes:
        return await harness.store.download_bytes(key)

    monkeypatch.setattr(storage_mod.ObjectStorageService, "upload_bytes", _mem_upload)
    monkeypatch.setattr(storage_mod.ObjectStorageService, "download_bytes", _mem_download)

    # 1. Inbound voice note -> auto-mirrored into InMemoryAttachmentStore + downloadable via API.
    inbound_audio_payload = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": phone_id},
                                "contacts": [
                                    {"wa_id": "491701234567", "profile": {"name": "Anna"}}
                                ],
                                "messages": [
                                    {
                                        "id": "wamid.in.audio1",
                                        "from": "491701234567",
                                        "timestamp": str(int(datetime.now(UTC).timestamp())),
                                        "type": "audio",
                                        "audio": {"id": "media_audio_1", "mime_type": "audio/ogg"},
                                    }
                                ],
                            },
                        }
                    ]
                }
            ]
        }
    ).encode()
    raw_id_1 = await _enqueue_wa_webhook(
        broker_factory,
        tenant_id=seed["tenant_id"],
        external_event_id="wamid.in.audio1",
        external_account_id=phone_id,
        payload=inbound_audio_payload,
        secret="secret_wa_rich",
    )

    assert (
        await process_raw_webhook_event(
            runtime_factory, redis, raw_id_1, registry, broker_session_factory=broker_factory
        )
        == "processed"
    )

    # Graceful degradation when media download 404s -> message still persisted with fallback url.
    inbound_quote_broken_payload = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": phone_id},
                                "contacts": [
                                    {"wa_id": "491701234567", "profile": {"name": "Anna"}}
                                ],
                                "messages": [
                                    {
                                        "id": "wamid.in.doc2",
                                        "from": "491701234567",
                                        "timestamp": str(int(datetime.now(UTC).timestamp())),
                                        "context": {"id": "wamid.in.audio1"},
                                        "type": "document",
                                        "document": {
                                            "id": "media_broken_2",
                                            "mime_type": "application/pdf",
                                            "filename": "spec.pdf",
                                        },
                                    },
                                ],
                            },
                        }
                    ]
                }
            ]
        }
    ).encode()
    raw_id_2 = await _enqueue_wa_webhook(
        broker_factory,
        tenant_id=seed["tenant_id"],
        external_event_id="wamid.in.doc2",
        external_account_id=phone_id,
        payload=inbound_quote_broken_payload,
        secret="secret_wa_rich",
    )

    assert (
        await process_raw_webhook_event(
            runtime_factory, redis, raw_id_2, registry, broker_session_factory=broker_factory
        )
        == "processed"
    )

    inbound_react_payload = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": phone_id},
                                "contacts": [
                                    {"wa_id": "491701234567", "profile": {"name": "Anna"}}
                                ],
                                "messages": [
                                    {
                                        "id": "wamid.in.react1",
                                        "from": "491701234567",
                                        "timestamp": str(int(datetime.now(UTC).timestamp())),
                                        "type": "reaction",
                                        "reaction": {
                                            "message_id": "wamid.in.audio1",
                                            "emoji": "👍",
                                        },
                                    },
                                ],
                            },
                        }
                    ]
                }
            ]
        }
    ).encode()
    raw_id_3 = await _enqueue_wa_webhook(
        broker_factory,
        tenant_id=seed["tenant_id"],
        external_event_id="wamid.in.react1",
        external_account_id=phone_id,
        payload=inbound_react_payload,
        secret="secret_wa_rich",
    )
    assert (
        await process_raw_webhook_event(
            runtime_factory, redis, raw_id_3, registry, broker_session_factory=broker_factory
        )
        == "processed"
    )

    async with harness.client() as client:
        convs = await client.get("/api/v1/inbox/conversations")
        assert convs.status_code == 200
        conv = convs.json()["items"][0]
        conv_id = conv["id"]

        msgs_resp = await client.get(f"/api/v1/inbox/conversations/{conv_id}/messages")
        assert msgs_resp.status_code == 200
        msgs = msgs_resp.json()["items"]
        assert len(msgs) == 2
        audio_msg = next(m for m in msgs if m["external_message_id"] == "wamid.in.audio1")
        doc_msg = next(m for m in msgs if m["external_message_id"] == "wamid.in.doc2")

        assert audio_msg["attachments"][0]["storage_key"]
        assert (
            f"/api/v1/inbox/attachments/{audio_msg['id']}/0"
            in audio_msg["attachments"][0]["download_url"]
        )
        dl_resp = await client.get(f"/api/v1/inbox/attachments/{audio_msg['id']}/0")
        assert dl_resp.status_code == 200
        assert dl_resp.content == b"OggS-fake-voice-bytes"

        # Quote reply resolved + inbound emoji reaction persisted on target message.
        assert doc_msg["channel_metadata"]["reply_to"]["message_id"] == audio_msg["id"]
        assert audio_msg["channel_metadata"]["reactions"][0]["emoji"] == "👍"

        # 2. Outbound emoji reaction -> persisted & dispatched via WhatsAppAdapter.
        react_resp = await client.post(
            f"/api/v1/inbox/conversations/{conv_id}/messages/{audio_msg['id']}/reactions",
            json={"emoji": "❤️"},
        )
        assert react_resp.status_code == 200
        emojis = [r["emoji"] for r in react_resp.json()["channel_metadata"]["reactions"]]
        assert "👍" in emojis and "❤️" in emojis
        assert any(p.get("type") == "reaction" for _, _, p in graph_requests)

        # 3. Sync templates + create local approved template + webhook status update.
        sync_resp = await client.post(
            f"/api/v1/channels/whatsapp/accounts/{seed['account_id']}/templates/sync"
        )
        assert sync_resp.status_code == 200
        assert sync_resp.json()["synced_count"] == 1
        assert sync_resp.json()["items"][0]["name"] == "order_shipped_notice"

        local_tpl_resp = await client.post(
            f"/api/v1/channels/whatsapp/accounts/{seed['account_id']}/templates",
            json={
                "name": "Local Quote Ready",
                "language": "en_US",
                "category": "UTILITY",
                "components": [{"type": "BODY", "text": "Hello {{1}}, quote {{2}} ready."}],
                "submit_to_meta": False,
                "status": "APPROVED",
            },
        )
        assert local_tpl_resp.status_code == 201
        assert local_tpl_resp.json()["name"] == "local_quote_ready"
        assert local_tpl_resp.json()["status"] == "APPROVED"

        listed_tpl = await client.get(
            f"/api/v1/channels/whatsapp/accounts/{seed['account_id']}/templates",
            params={"q": "order_shipped"},
        )
        assert listed_tpl.status_code == 200
        assert listed_tpl.json()["total"] == 1

        # Template sync Meta failure returns structured bilingual MetaErrorExplanation detail.
        sync_fail_mode["fail"] = True
        failed_sync = await client.post(
            f"/api/v1/channels/whatsapp/accounts/{seed['account_id']}/templates/sync"
        )
        assert failed_sync.status_code == 400
        sync_detail = failed_sync.json()["detail"]
        assert sync_detail["code"] == 190
        assert sync_detail["subcode"] == 463
        assert "过期" in sync_detail["summary_zh"]
        sync_fail_mode["fail"] = False

        # Template status webhook updates stored template to REJECTED + rejected_reason.
        tpl_status_payload = json.dumps(
            {
                "entry": [
                    {
                        "id": waba_id,
                        "changes": [
                            {
                                "field": "message_template_status_update",
                                "value": {
                                    "event": "REJECTED",
                                    "message_template_id": 987654321,
                                    "message_template_name": "order_shipped_notice",
                                    "message_template_language": "en_US",
                                    "reason": "PROMOTIONAL_CONTENT",
                                },
                            }
                        ],
                    }
                ]
            }
        ).encode()
        raw_tpl_id = await _enqueue_wa_webhook(
            broker_factory,
            tenant_id=seed["tenant_id"],
            external_event_id="tpl_status_order_shipped_notice",
            external_account_id=phone_id,
            payload=tpl_status_payload,
            secret="secret_wa_rich",
        )
        assert (
            await process_raw_webhook_event(
                runtime_factory, redis, raw_tpl_id, registry, broker_session_factory=broker_factory
            )
            == "processed"
        )
        rejected_list = await client.get(
            f"/api/v1/channels/whatsapp/accounts/{seed['account_id']}/templates",
            params={"status_filter": "REJECTED"},
        )
        assert rejected_list.status_code == 200
        assert rejected_list.json()["items"][0]["name"] == "order_shipped_notice"
        assert rejected_list.json()["items"][0]["rejected_reason"] == "PROMOTIONAL_CONTENT"

        # 4. Outbound interactive buttons + quote reply validation & send.
        interactive_resp = await client.post(
            f"/api/v1/inbox/conversations/{conv_id}/messages",
            json={
                "direction": "outbound",
                "content_type": "text",
                "body_text": "Choose an option",
                "reply_to_message_id": audio_msg["id"],
                "interactive": {
                    "type": "button",
                    "body_text": "Confirm MOQ tier?",
                    "buttons": [
                        {"id": "yes", "title": "Yes 100pcs"},
                        {"id": "no", "title": "Need custom"},
                    ],
                },
            },
        )
        assert interactive_resp.status_code == 201
        assert harness.enqueued_outbound[-1]["in_reply_to"] == "wamid.in.audio1"
        assert harness.enqueued_outbound[-1]["metadata"]["interactive"]["type"] == "button"
        inter_req = OutboundMessageRequest.model_validate(harness.enqueued_outbound[-1])
        crypto = EnvelopeCryptoService(get_settings())
        assert (
            await send_outbound_message(
                runtime_factory, redis, crypto, inter_req, adapter_registry=registry
            )
            == "sent"
        )
        assert any(
            p.get("type") == "interactive"
            and p.get("context", {}).get("message_id") == "wamid.in.audio1"
            for _, _, p in graph_requests
        )

        # Invalid interactive (>3 buttons) rejected with 422.
        bad_inter = await client.post(
            f"/api/v1/inbox/conversations/{conv_id}/messages",
            json={
                "direction": "outbound",
                "content_type": "text",
                "interactive": {
                    "type": "button",
                    "body_text": "Too many",
                    "buttons": [
                        {"id": "1", "title": "A"},
                        {"id": "2", "title": "B"},
                        {"id": "3", "title": "C"},
                        {"id": "4", "title": "D"},
                    ],
                },
            },
        )
        assert bad_inter.status_code == 422

        # 5. Outbound rich media audio upload + worker dispatch (voice: True).
        att_resp = await client.post(
            f"/api/v1/inbox/conversations/{conv_id}/attachments",
            data={"caption": "Voice reply", "reply_to_message_id": audio_msg["id"]},
            files={"file": ("voice.ogg", b"OggS-out", "audio/ogg")},
        )
        assert att_resp.status_code == 201
        att_req = OutboundMessageRequest.model_validate(harness.enqueued_outbound[-1])
        crypto = EnvelopeCryptoService(get_settings())

        await redis.flushdb()
        res_audio = await send_outbound_message(
            runtime_factory, redis, crypto, att_req, adapter_registry=registry
        )
        assert res_audio == "sent"
        sent_audio = next(p for _, _, p in graph_requests if p.get("type") == "audio")
        assert sent_audio["audio"]["id"] == "meta_uploaded_media_77"
        assert sent_audio["audio"]["voice"] is True
        assert sent_audio["context"]["message_id"] == "wamid.in.audio1"

        # 6. Simulate expired 24h CSW -> non-template blocked? No, template still succeeds!
        async with tenant_session(runtime_factory, seed["tenant_id"]) as sess:
            await sess.execute(
                text(
                    "UPDATE conversations SET csw_expires_at = :past, fep_expires_at = NULL "
                    "WHERE id = :cid"
                ),
                {"past": datetime.now(UTC) - timedelta(hours=2), "cid": UUID(conv_id)},
            )
        tpl_send = await client.post(
            f"/api/v1/inbox/conversations/{conv_id}/messages",
            json={
                "direction": "outbound",
                "content_type": "template",
                "body_text": "Hi Anna, order #1001 shipped.",
                "template_name": "order_shipped_notice",
                "template_language": "en_US",
                "template_components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": "Anna"},
                            {"type": "text", "text": "#1001"},
                        ],
                    }
                ],
            },
        )
        assert tpl_send.status_code == 201
        tpl_req = OutboundMessageRequest.model_validate(harness.enqueued_outbound[-1])
        await redis.flushdb()
        assert (
            await send_outbound_message(
                runtime_factory, redis, crypto, tpl_req, adapter_registry=registry
            )
            == "sent"
        )
        assert any(p.get("type") == "template" for _, _, p in graph_requests)

        # 7. Bilingual Meta error explanation persisted on permanent outbound failure.
        async with tenant_session(runtime_factory, seed["tenant_id"]) as sess:
            await sess.execute(
                text("UPDATE conversations SET csw_expires_at = :fut WHERE id = :cid"),
                {"fut": datetime.now(UTC) + timedelta(hours=10), "cid": UUID(conv_id)},
            )
        fail_send = await client.post(
            f"/api/v1/inbox/conversations/{conv_id}/messages",
            json={
                "direction": "outbound",
                "content_type": "text",
                "body_text": "__TRIGGER_131047__",
            },
        )
        assert fail_send.status_code == 201
        fail_req = OutboundMessageRequest.model_validate(harness.enqueued_outbound[-1])
        await redis.flushdb()
        res_fail = await send_outbound_message(
            runtime_factory, redis, crypto, fail_req, adapter_registry=registry
        )
        assert res_fail == "dead_letter"

        after_msgs = (await client.get(f"/api/v1/inbox/conversations/{conv_id}/messages")).json()[
            "items"
        ]
        failed_msg = next(m for m in after_msgs if m["id"] == fail_send.json()["message"]["id"])
        assert failed_msg["delivery_status"] == "failed"
        err_exp = failed_msg["channel_metadata"]["error_explanation"]
        assert err_exp["code"] == 131047
        assert err_exp["fbtrace_id"] == "FB_TRACE_131047"
        assert "24 小时" in err_exp["summary_zh"]

    # Validate interactive list builder + error catalog helper directly too.
    inter = WhatsAppInteractivePayload.model_validate(
        {
            "type": "list",
            "body_text": "Pick SKU",
            "button_label": "Browse",
            "sections": [{"title": "Strips", "rows": [{"id": "s1", "title": "24V COB"}]}],
        }
    )
    assert inter.type == "list"
    exp_190 = explain_meta_error({"code": 190, "error_subcode": 463}, step="sync")
    assert exp_190.field == "access_token"
    assert "过期" in exp_190.summary_zh


@pytest.mark.asyncio
async def test_ai_autoreply_turn_cap_handoff_proposal_and_reset(
    pg_ctx: tuple[RuntimeFactory, RuntimeFactory, aioredis.Redis],
) -> None:
    runtime_factory, _broker_factory, redis = pg_ctx
    seed = await _seed_wa_workspace(
        runtime_factory,
        waba_id=f"waba_{uuid4().hex[:8]}",
        phone_number_id=f"pn_{uuid4().hex[:8]}",
        default_ai_auto_reply=True,
        default_max_turns=2,
    )
    ai_service = DeterministicAutoReplyService()
    harness = _build_harness(runtime_factory, redis, auto_reply_service=ai_service)
    harness.act_as(seed["principal"])

    conv_id = uuid4()
    cust_id = uuid4()
    async with tenant_session(runtime_factory, seed["tenant_id"]) as sess:
        await sess.execute(
            text(
                "INSERT INTO customers (id, tenant_id, customer_type, display_name) "
                "VALUES (:cid, :tid, 'b2b_contact', 'Lena Buyer')"
            ),
            {"cid": cust_id, "tid": seed["tenant_id"]},
        )
        await sess.execute(
            text(
                "INSERT INTO conversations "
                "(id, tenant_id, customer_id, channel_account_id, channel_type, "
                "conversation_mode, status, ai_auto_reply_enabled, ai_auto_reply_max_turns, "
                "csw_expires_at, unread_count, updated_at) VALUES "
                "(:conv, :tid, :cust, :aid, 'whatsapp_cloud', 'b2b_inquiry', 'open', true, 2, "
                ":csw, 1, now())"
            ),
            {
                "conv": conv_id,
                "tid": seed["tenant_id"],
                "cust": cust_id,
                "aid": seed["account_id"],
                "csw": datetime.now(UTC) + timedelta(hours=12),
            },
        )
        await sess.execute(
            text(
                "INSERT INTO messages "
                "(id, tenant_id, conversation_id, customer_id, channel_type, direction, "
                "sender_type, content_type, body_text, delivery_status, source_timestamp) VALUES "
                "(:mid, :tid, :conv, :cust, 'whatsapp_cloud', 'inbound', 'customer', 'text', "
                "'Price for 100 LED-1?', 'delivered', now())"
            ),
            {"mid": uuid4(), "tid": seed["tenant_id"], "conv": conv_id, "cust": cust_id},
        )

    async with harness.client() as client:
        s0 = await client.get(f"/api/v1/ai/conversations/{conv_id}/auto-reply")
        assert s0.status_code == 200
        assert s0.json()["max_auto_reply_turns"] == 2
        assert s0.json()["auto_reply_turns_used"] == 0

        # Turn 1 (1/2): auto-replies and stays enabled.
        r1 = await client.post(
            f"/api/v1/ai/conversations/{conv_id}/auto-reply/run", json={"mode": "auto"}
        )
        assert r1.status_code == 200
        assert r1.json()["action"] == "auto_replied"
        assert r1.json()["auto_reply_turns_used"] == 1
        assert r1.json()["handoff_triggered"] is False

        # Turn 2 (2/2): auto-replies AND triggers automatic human handoff.
        r2 = await client.post(
            f"/api/v1/ai/conversations/{conv_id}/auto-reply/run", json={"mode": "auto"}
        )
        assert r2.status_code == 200
        assert r2.json()["action"] == "auto_replied"
        assert r2.json()["auto_reply_turns_used"] == 2
        assert r2.json()["handoff_triggered"] is True

        s2 = await client.get(f"/api/v1/ai/conversations/{conv_id}/auto-reply")
        assert s2.status_code == 200
        assert s2.json()["ai_auto_reply_enabled"] is False
        assert s2.json()["handoff_reason"] == "max_turns_reached"

        # Turn 3: while capped, escalates to L1 proposal instead of outbound auto-send.
        r3 = await client.post(
            f"/api/v1/ai/conversations/{conv_id}/auto-reply/run", json={"mode": "auto"}
        )
        assert r3.status_code == 200
        assert r3.json()["action"] == "proposal_created"
        assert "max_turns_reached" in r3.json()["risk_flags"]

        # Human reply resets counter to 0 and clears handoff_reason.
        human_reply = await client.post(
            f"/api/v1/inbox/conversations/{conv_id}/messages",
            json={"direction": "outbound", "content_type": "text", "body_text": "Specialist here."},
        )
        assert human_reply.status_code == 201
        s_after_human = await client.get(f"/api/v1/ai/conversations/{conv_id}/auto-reply")
        assert s_after_human.json()["auto_reply_turns_used"] == 0
        assert s_after_human.json()["handoff_reason"] is None

        # Manual re-enable & channel default max_turns PATCH also work.
        s_reenable = await client.patch(
            f"/api/v1/ai/conversations/{conv_id}/auto-reply",
            json={"enabled": True, "max_auto_reply_turns": 5, "reset_turn_counter": True},
        )
        assert s_reenable.status_code == 200
        assert s_reenable.json()["ai_auto_reply_enabled"] is True
        assert s_reenable.json()["max_auto_reply_turns"] == 5

    async with tenant_session(runtime_factory, seed["tenant_id"]) as sess:
        conv_status = await sess.scalar(
            text("SELECT status FROM conversations WHERE id = :cid"), {"cid": conv_id}
        )
        assert conv_status == "pending_human"
        audit_count = await sess.scalar(
            text(
                "SELECT COUNT(*) FROM audit_events "
                "WHERE tenant_id = :tid AND action = 'ai.auto_reply.handoff_max_turns'"
            ),
            {"tid": seed["tenant_id"]},
        )
        assert int(audit_count or 0) >= 1
