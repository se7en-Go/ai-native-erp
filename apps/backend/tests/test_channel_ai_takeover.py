"""PG17 integration tests for channel-level default AI Takeover (`default_ai_auto_reply`)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from erp_core.channels.adapters.base import NormalizedInboundEvent
from erp_core.channels.ingress_worker import _persist_inbound_event
from erp_core.channels.settings_router import router as channel_settings_router
from erp_core.channels.widget_router import widget_router
from erp_core.shared.db import tenant_session
from erp_core.shared.enums import ChannelType, MessageContentType, UserRole
from erp_core.shared.errors import register_exception_handlers
from erp_core.tenancy.dependencies import CurrentPrincipal, get_current_principal
from erp_core.tenancy.security import hash_password

RuntimeFactory = async_sessionmaker[AsyncSession]
ALLOWED_ORIGIN = "https://ledstore.example.com"


@dataclass
class Harness:
    app: FastAPI
    current: dict[str, CurrentPrincipal] = field(default_factory=dict)

    def act_as(self, actor: CurrentPrincipal) -> None:
        self.current["principal"] = actor

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )


def _build_harness(factory: RuntimeFactory) -> Harness:
    app = FastAPI()
    register_exception_handlers(app)
    app.state.session_factory = factory
    app.include_router(channel_settings_router)
    app.include_router(widget_router)
    harness = Harness(app=app)

    async def _principal() -> CurrentPrincipal:
        return harness.current["principal"]

    app.dependency_overrides[get_current_principal] = _principal
    return harness


def _principal(tenant_id: UUID, user_id: UUID, role: UserRole) -> CurrentPrincipal:
    return CurrentPrincipal(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        email=f"{role.value}-{user_id.hex[:8]}@takeover.test",
    )


async def _create_workspace(factory: RuntimeFactory) -> UUID:
    tenant_id = uuid4()
    async with tenant_session(factory, tenant_id) as session:
        await session.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:tid, 'Takeover Co', :slug)"),
            {"tid": tenant_id, "slug": f"takeover-{tenant_id.hex[:12]}"},
        )
    return tenant_id


async def _add_member(factory: RuntimeFactory, tenant_id: UUID, role: UserRole) -> UUID:
    user_id = uuid4()
    async with tenant_session(factory, tenant_id) as session:
        await session.execute(
            text(
                "INSERT INTO users (id, email, full_name, password_hash) "
                "VALUES (:uid, :email, :name, :ph)"
            ),
            {
                "uid": user_id,
                "email": f"{role.value}-{user_id.hex[:12]}@takeover.test",
                "name": f"{role.value.title()} Member",
                "ph": hash_password("TakeoverPass2026!"),
            },
        )
        await session.execute(
            text(
                "INSERT INTO tenant_memberships (id, tenant_id, user_id, role) "
                "VALUES (:mid, :tid, :uid, :role)"
            ),
            {"mid": uuid4(), "tid": tenant_id, "uid": user_id, "role": role.value},
        )
    return user_id


async def _create_channel_account(
    factory: RuntimeFactory,
    *,
    tenant_id: UUID,
    channel_type: ChannelType,
    external_account_id: str,
    display_name: str,
    visibility_scope: str = "shared",
    owner_user_id: UUID | None = None,
    config: dict[str, object] | None = None,
) -> UUID:
    account_id = uuid4()
    async with tenant_session(factory, tenant_id) as session:
        await session.execute(
            text(
                "INSERT INTO channel_accounts "
                "(id, tenant_id, channel_type, external_account_id, display_name, status, "
                "rate_limit_profile, visibility_scope, owner_user_id, config) VALUES ("
                ":id, :tid, :ctype, :ext, :name, 'active', '{\"mps\": 50}'::jsonb, "
                ":scope, :owner, CAST(:cfg AS jsonb))"
            ),
            {
                "id": account_id,
                "tid": tenant_id,
                "ctype": channel_type.value,
                "ext": external_account_id,
                "name": display_name,
                "scope": visibility_scope,
                "owner": owner_user_id,
                "cfg": json.dumps(config or {}),
            },
        )
        await session.execute(
            text(
                "SELECT register_channel_routing("
                ":ctype, :ext, CAST(:tid AS uuid), CAST(:aid AS uuid), true)"
            ),
            {
                "ctype": channel_type.value,
                "ext": external_account_id,
                "tid": tenant_id,
                "aid": account_id,
            },
        )
    return account_id


@pytest.mark.asyncio
async def test_channel_ai_takeover_toggle_persists_lists_and_audits(
    runtime_session_factory: RuntimeFactory,
) -> None:
    tenant_id = await _create_workspace(runtime_session_factory)
    owner_id = await _add_member(runtime_session_factory, tenant_id, UserRole.OWNER)
    site_key = f"site_{uuid4().hex[:10]}"
    account_id = await _create_channel_account(
        runtime_session_factory,
        tenant_id=tenant_id,
        channel_type=ChannelType.WEB_LIVECHAT,
        external_account_id=site_key,
        display_name="Factory WebChat",
        config={"allowed_origins": [ALLOWED_ORIGIN], "business_name": "Factory LED"},
    )

    harness = _build_harness(runtime_session_factory)
    harness.act_as(_principal(tenant_id, owner_id, UserRole.OWNER))

    async with harness.client() as client:
        listed_before = await client.get("/api/v1/channels/accounts")
        assert listed_before.status_code == 200
        item_before = next(
            row for row in listed_before.json()["items"] if row["id"] == str(account_id)
        )
        assert item_before["default_ai_auto_reply"] is False

        enable_resp = await client.patch(
            f"/api/v1/channels/accounts/{account_id}/ai-takeover",
            json={"default_ai_auto_reply": True},
        )
        assert enable_resp.status_code == 200
        assert enable_resp.json()["default_ai_auto_reply"] is True

        listed_after = await client.get("/api/v1/channels/accounts")
        assert listed_after.status_code == 200
        item_after = next(
            row for row in listed_after.json()["items"] if row["id"] == str(account_id)
        )
        assert item_after["default_ai_auto_reply"] is True

        disable_resp = await client.patch(
            f"/api/v1/channels/accounts/{account_id}/ai-takeover",
            json={"default_ai_auto_reply": False},
        )
        assert disable_resp.status_code == 200
        assert disable_resp.json()["default_ai_auto_reply"] is False

    async with tenant_session(runtime_session_factory, tenant_id) as session:
        audit_rows = (
            (
                await session.execute(
                    text(
                        "SELECT action, before_state, after_state FROM audit_events "
                        "WHERE tenant_id = :tid AND resource_id = :rid "
                        "AND action = 'channel.ai_takeover_updated' "
                        "ORDER BY created_at ASC, id ASC"
                    ),
                    {"tid": tenant_id, "rid": account_id},
                )
            )
            .mappings()
            .all()
        )
        assert len(audit_rows) == 2
        assert audit_rows[0]["before_state"] == {"default_ai_auto_reply": False}
        assert audit_rows[0]["after_state"] == {"default_ai_auto_reply": True}
        assert audit_rows[1]["before_state"] == {"default_ai_auto_reply": True}
        assert audit_rows[1]["after_state"] == {"default_ai_auto_reply": False}


@pytest.mark.asyncio
async def test_channel_ai_takeover_rbac_and_tenant_isolation(
    runtime_session_factory: RuntimeFactory,
) -> None:
    tenant_a = await _create_workspace(runtime_session_factory)
    tenant_b = await _create_workspace(runtime_session_factory)
    owner_a = await _add_member(runtime_session_factory, tenant_a, UserRole.OWNER)
    admin_a = await _add_member(runtime_session_factory, tenant_a, UserRole.ADMIN)
    manager_a = await _add_member(runtime_session_factory, tenant_a, UserRole.MANAGER)
    agent_1 = await _add_member(runtime_session_factory, tenant_a, UserRole.AGENT)
    agent_2 = await _add_member(runtime_session_factory, tenant_a, UserRole.AGENT)
    owner_b = await _add_member(runtime_session_factory, tenant_b, UserRole.OWNER)

    shared_id = await _create_channel_account(
        runtime_session_factory,
        tenant_id=tenant_a,
        channel_type=ChannelType.TELEGRAM,
        external_account_id=f"bot_shared_{uuid4().hex[:8]}",
        display_name="Shared Bot",
        visibility_scope="shared",
    )
    personal_agent1_id = await _create_channel_account(
        runtime_session_factory,
        tenant_id=tenant_a,
        channel_type=ChannelType.TELEGRAM,
        external_account_id=f"bot_p1_{uuid4().hex[:8]}",
        display_name="Agent1 Personal Bot",
        visibility_scope="personal",
        owner_user_id=agent_1,
    )

    harness = _build_harness(runtime_session_factory)
    async with harness.client() as client:
        for role, uid in (
            (UserRole.OWNER, owner_a),
            (UserRole.ADMIN, admin_a),
            (UserRole.MANAGER, manager_a),
        ):
            harness.act_as(_principal(tenant_a, uid, role))
            resp = await client.patch(
                f"/api/v1/channels/accounts/{shared_id}/ai-takeover",
                json={"default_ai_auto_reply": True},
            )
            assert resp.status_code == 200
            assert resp.json()["default_ai_auto_reply"] is True

        # Agent cannot toggle a shared channel or another agent's personal channel.
        harness.act_as(_principal(tenant_a, agent_1, UserRole.AGENT))
        denied_shared = await client.patch(
            f"/api/v1/channels/accounts/{shared_id}/ai-takeover",
            json={"default_ai_auto_reply": False},
        )
        assert denied_shared.status_code == 403
        assert denied_shared.json()["detail"] == "ERR_INSUFFICIENT_ROLE"

        harness.act_as(_principal(tenant_a, agent_2, UserRole.AGENT))
        denied_other_personal = await client.patch(
            f"/api/v1/channels/accounts/{personal_agent1_id}/ai-takeover",
            json={"default_ai_auto_reply": True},
        )
        assert denied_other_personal.status_code == 403
        assert denied_other_personal.json()["detail"] == "ERR_INSUFFICIENT_ROLE"

        # Agent CAN toggle their own personal channel.
        harness.act_as(_principal(tenant_a, agent_1, UserRole.AGENT))
        allowed_personal = await client.patch(
            f"/api/v1/channels/accounts/{personal_agent1_id}/ai-takeover",
            json={"default_ai_auto_reply": True},
        )
        assert allowed_personal.status_code == 200
        assert allowed_personal.json()["default_ai_auto_reply"] is True

        # Cross-tenant FORCE RLS isolation returns 404.
        harness.act_as(_principal(tenant_b, owner_b, UserRole.OWNER))
        cross_tenant = await client.patch(
            f"/api/v1/channels/accounts/{shared_id}/ai-takeover",
            json={"default_ai_auto_reply": False},
        )
        assert cross_tenant.status_code == 404


@pytest.mark.asyncio
async def test_new_widget_session_inherits_channel_default_ai_takeover(
    runtime_session_factory: RuntimeFactory,
) -> None:
    tenant_id = await _create_workspace(runtime_session_factory)
    owner_id = await _add_member(runtime_session_factory, tenant_id, UserRole.OWNER)
    site_key = f"site_{uuid4().hex[:10]}"
    account_id = await _create_channel_account(
        runtime_session_factory,
        tenant_id=tenant_id,
        channel_type=ChannelType.WEB_LIVECHAT,
        external_account_id=site_key,
        display_name="Widget Inherit",
        config={"allowed_origins": [ALLOWED_ORIGIN], "business_name": "Widget Co"},
    )

    harness = _build_harness(runtime_session_factory)
    harness.act_as(_principal(tenant_id, owner_id, UserRole.OWNER))

    async with harness.client() as client:
        sess_off = await client.post(
            "/api/v1/widget/session",
            json={"site_key": site_key, "page_url": "https://ledstore.example.com/p1"},
            headers={"Origin": ALLOWED_ORIGIN},
        )
        assert sess_off.status_code == 200
        conv_off_id = UUID(sess_off.json()["conversation_id"])

        enable = await client.patch(
            f"/api/v1/channels/accounts/{account_id}/ai-takeover",
            json={"default_ai_auto_reply": True},
        )
        assert enable.status_code == 200

        sess_on = await client.post(
            "/api/v1/widget/session",
            json={"site_key": site_key, "page_url": "https://ledstore.example.com/p2"},
            headers={"Origin": ALLOWED_ORIGIN},
        )
        assert sess_on.status_code == 200
        conv_on_id = UUID(sess_on.json()["conversation_id"])

    async with tenant_session(runtime_session_factory, tenant_id) as session:
        enabled_off = await session.scalar(
            text(
                "SELECT ai_auto_reply_enabled FROM conversations "
                "WHERE tenant_id = :tid AND id = :cid"
            ),
            {"tid": tenant_id, "cid": conv_off_id},
        )
        enabled_on = await session.scalar(
            text(
                "SELECT ai_auto_reply_enabled FROM conversations "
                "WHERE tenant_id = :tid AND id = :cid"
            ),
            {"tid": tenant_id, "cid": conv_on_id},
        )
        assert enabled_off is False
        assert enabled_on is True


@pytest.mark.asyncio
async def test_new_inbound_messaging_conversation_inherits_channel_default_ai_takeover(
    runtime_session_factory: RuntimeFactory,
) -> None:
    tenant_id = await _create_workspace(runtime_session_factory)
    ext_off = f"tg_off_{uuid4().hex[:8]}"
    ext_on = f"tg_on_{uuid4().hex[:8]}"
    account_off = await _create_channel_account(
        runtime_session_factory,
        tenant_id=tenant_id,
        channel_type=ChannelType.TELEGRAM,
        external_account_id=ext_off,
        display_name="TG Default Off",
        config={"default_ai_auto_reply": False},
    )
    account_on = await _create_channel_account(
        runtime_session_factory,
        tenant_id=tenant_id,
        channel_type=ChannelType.TELEGRAM,
        external_account_id=ext_on,
        display_name="TG Default On",
        config={"default_ai_auto_reply": True},
    )

    now = datetime.now(UTC)
    async with tenant_session(runtime_session_factory, tenant_id) as session:
        conv_off, _ = await _persist_inbound_event(
            session=session,
            tenant_id=tenant_id,
            channel_account_id=account_off,
            base_channel_type=ChannelType.TELEGRAM.value,
            event=NormalizedInboundEvent(
                external_event_id=f"evt_off_{uuid4().hex[:8]}",
                external_account_id=ext_off,
                external_thread_id=f"chat_off_{uuid4().hex[:8]}",
                sender_identity_type=None,
                sender_identity_value="visitor_off",
                sender_display_name="Buyer Off",
                content_type=MessageContentType.TEXT,
                body_text="Need quote please",
                source_timestamp=now,
            ),
        )
        conv_on, _ = await _persist_inbound_event(
            session=session,
            tenant_id=tenant_id,
            channel_account_id=account_on,
            base_channel_type=ChannelType.TELEGRAM.value,
            event=NormalizedInboundEvent(
                external_event_id=f"evt_on_{uuid4().hex[:8]}",
                external_account_id=ext_on,
                external_thread_id=f"chat_on_{uuid4().hex[:8]}",
                sender_identity_type=None,
                sender_identity_value="visitor_on",
                sender_display_name="Buyer On",
                content_type=MessageContentType.TEXT,
                body_text="Quote 100 pcs LED",
                source_timestamp=now,
            ),
        )
        enabled_off = await session.scalar(
            text(
                "SELECT ai_auto_reply_enabled FROM conversations "
                "WHERE tenant_id = :tid AND id = :cid"
            ),
            {"tid": tenant_id, "cid": conv_off},
        )
        enabled_on = await session.scalar(
            text(
                "SELECT ai_auto_reply_enabled FROM conversations "
                "WHERE tenant_id = :tid AND id = :cid"
            ),
            {"tid": tenant_id, "cid": conv_on},
        )
        assert enabled_off is False
        assert enabled_on is True
