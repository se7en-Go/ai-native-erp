"""WhatsApp template catalog and per-conversation AI auto-reply turn cap.

Strictly additive changes:

1. Create ``whatsapp_templates`` (tenant-scoped via PG17 ``ENABLE`` + ``FORCE`` RLS) to
   cache Meta Graph API templates locally and support offline/sandbox template workflows.
2. Add ``ai_auto_reply_max_turns`` (default 5, 0 = unlimited),
   ``ai_auto_reply_turns_used`` (default 0), and ``ai_auto_reply_handoff_reason`` to
   ``conversations`` for automatic human handoff when AI takeover reaches its cap.

Revision ID: 0029_wa_templates_ai_cap
Revises: 0028_automation_templates_expand
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0029_wa_templates_ai_cap"
down_revision: str | None = "0028_automation_templates_expand"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SCOPE = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"


def _apply_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_allow_runtime ON {table} AS PERMISSIVE "
        "FOR ALL TO app_runtime USING (true) WITH CHECK (true)"
    )
    op.execute(
        f"CREATE POLICY tenant_isolation_policy ON {table} AS RESTRICTIVE "
        f"FOR ALL TO app_runtime USING ({_SCOPE}) WITH CHECK ({_SCOPE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO app_runtime")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE whatsapp_templates (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            channel_account_id UUID NOT NULL REFERENCES channel_accounts(id) ON DELETE CASCADE,
            external_template_id TEXT,
            name TEXT NOT NULL,
            language TEXT NOT NULL DEFAULT 'en_US',
            category TEXT NOT NULL DEFAULT 'UTILITY'
                CONSTRAINT ck_whatsapp_templates_category
                CHECK (category IN ('UTILITY', 'MARKETING', 'AUTHENTICATION')),
            status TEXT NOT NULL DEFAULT 'PENDING'
                CONSTRAINT ck_whatsapp_templates_status
                CHECK (status IN (
                    'APPROVED', 'PENDING', 'REJECTED', 'PAUSED',
                    'DISABLED', 'IN_APPEAL', 'LIMIT_EXCEEDED'
                )),
            components JSONB NOT NULL DEFAULT '[]'::jsonb,
            rejected_reason TEXT,
            last_synced_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_whatsapp_templates_tenant_acct_name_lang
                UNIQUE (tenant_id, channel_account_id, name, language)
        )
    """)
    op.create_index(
        "idx_whatsapp_templates_tenant_acct_status",
        "whatsapp_templates",
        ["tenant_id", "channel_account_id", "status"],
    )
    _apply_rls("whatsapp_templates")

    op.execute("""
        ALTER TABLE conversations
            ADD COLUMN ai_auto_reply_max_turns INTEGER NOT NULL DEFAULT 5
                CONSTRAINT ck_conversations_ai_auto_reply_max_turns
                CHECK (ai_auto_reply_max_turns >= 0 AND ai_auto_reply_max_turns <= 100),
            ADD COLUMN ai_auto_reply_turns_used INTEGER NOT NULL DEFAULT 0
                CONSTRAINT ck_conversations_ai_auto_reply_turns_used
                CHECK (ai_auto_reply_turns_used >= 0),
            ADD COLUMN ai_auto_reply_handoff_reason TEXT
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE conversations
            DROP CONSTRAINT IF EXISTS ck_conversations_ai_auto_reply_turns_used,
            DROP CONSTRAINT IF EXISTS ck_conversations_ai_auto_reply_max_turns,
            DROP COLUMN IF EXISTS ai_auto_reply_handoff_reason,
            DROP COLUMN IF EXISTS ai_auto_reply_turns_used,
            DROP COLUMN IF EXISTS ai_auto_reply_max_turns
    """)
    op.drop_index("idx_whatsapp_templates_tenant_acct_status", table_name="whatsapp_templates")
    op.drop_table("whatsapp_templates")
