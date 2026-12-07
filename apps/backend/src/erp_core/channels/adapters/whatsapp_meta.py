"""Pure Meta WhatsApp helpers: bilingual error explanations, interactive payloads, and templates.

Kept free of database/network I/O so both ``channels.adapters.whatsapp`` and
``channels.inbox_service`` can validate and format Meta structures cleanly.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

_PLACEHOLDER_RE = re.compile(r"\{\{(\d+)\}\}")
_RETRYABLE_META_CODES: frozenset[int] = frozenset(
    {1, 2, 4, 17, 32, 613, 80007, 130429, 131000, 131048, 131049, 131056, 133004, 133016}
)


class MetaErrorExplanation(BaseModel):
    summary_zh: str
    summary_en: str
    field: str | None = None
    retryable: bool = False
    http_status: int = 400
    code: int | None = None
    subcode: int | None = None
    fbtrace_id: str | None = None
    meta_message: str = ""


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def explain_meta_error(
    error_payload: Mapping[str, Any] | None,
    *,
    http_status: int | None = None,
    step: str = "send_message",
) -> MetaErrorExplanation:
    """Translate raw Meta Graph API error payloads into actionable bilingual guidance."""
    err = dict(error_payload) if isinstance(error_payload, Mapping) else {}
    if isinstance(err.get("error"), Mapping):
        err = dict(err["error"])

    code = _int_or_none(err.get("code"))
    raw_subcode = err.get("error_subcode") if "error_subcode" in err else err.get("subcode")
    subcode = _int_or_none(raw_subcode)
    fbtrace_id_raw = err.get("fbtrace_id") or err.get("fbtraceId")
    fbtrace_id = str(fbtrace_id_raw) if fbtrace_id_raw else None
    raw_err_data = err.get("error_data")
    err_data: Mapping[str, Any] = raw_err_data if isinstance(raw_err_data, Mapping) else {}
    details = str(err_data.get("details") or err.get("details") or "").strip()
    base_msg = str(err.get("message") or err.get("title") or "").strip()
    meta_message = f"{base_msg} ({details})" if base_msg and details else (base_msg or details)
    err_type = str(err.get("type") or "")

    if not err:
        code_status = http_status or 502
        return MetaErrorExplanation(
            summary_zh=f"连接 Meta Graph API 失败（HTTP {code_status}），请检查网络或重试。",
            summary_en=(
                f"Meta Graph API request failed (HTTP {code_status}). "
                "Check connectivity and retry."
            ),
            retryable=code_status >= 500,
            http_status=code_status,
            meta_message=meta_message,
        )

    def _build(
        zh: str,
        en: str,
        *,
        field: str | None = None,
        retryable: bool | None = None,
        out_status: int = 400,
    ) -> MetaErrorExplanation:
        is_retryable = (
            retryable
            if retryable is not None
            else (
                (code in _RETRYABLE_META_CODES if code is not None else False)
                or (http_status is not None and (http_status == 429 or http_status >= 500))
            )
        )
        return MetaErrorExplanation(
            summary_zh=zh,
            summary_en=en,
            field=field,
            retryable=is_retryable,
            http_status=out_status,
            code=code,
            subcode=subcode,
            fbtrace_id=fbtrace_id,
            meta_message=meta_message,
        )

    if code == 190 or (code is None and err_type == "OAuthException"):
        if subcode == 463:
            zh_why, en_why = "Access Token 已过期", "The WhatsApp access token has expired"
        elif subcode in (460, 467):
            zh_why, en_why = (
                "Access Token 已失效（密码变更或权限被撤销）",
                "The WhatsApp access token has been invalidated",
            )
        else:
            zh_why, en_why = "Meta 拒绝了当前 Access Token", "Meta rejected the access token"
        return _build(
            (
                f"{zh_why}。请到 Meta Business Settings → System Users "
                "重新生成永久系统用户 Token 并更新绑定。"
            ),
            (
                f"{en_why}. Generate a fresh permanent System User token "
                "in Meta Business Settings and reconnect."
            ),
            field="access_token",
            retryable=False,
        )

    if code == 10 or (code is not None and 200 <= code <= 299) or code == 131005:
        return _build(
            (
                "当前 Token 缺少 WhatsApp 操作权限（需要 whatsapp_business_management "
                "与 whatsapp_business_messaging 权限并分配对应 WABA）。"
            ),
            (
                "Missing permissions. Assign whatsapp_business_management & "
                "whatsapp_business_messaging to the System User on this WABA."
            ),
            field="access_token",
            retryable=False,
        )

    if code == 33 or (
        code == 100
        and (
            subcode == 33
            or re.search(
                r"unsupported (get|post) request|does not exist|missing permissions|unknown path",
                base_msg,
                re.I,
            )
        )
    ):
        target_field = "waba_id" if "template" in step else "phone_number_id"
        return _build(
            f"Meta 找不到对应的 {target_field}，或该 Token 所属企业主体无权访问该资产。",
            (
                f"Meta cannot locate the configured {target_field}, "
                "or this token's business portfolio does not own it."
            ),
            field=target_field,
            retryable=False,
        )

    if code == 131047:
        return _build(
            (
                "超过 WhatsApp 24 小时客服回复窗口，无法直接发送普通文本/媒体，"
                "请改用已过审模板消息（Template）联系买家。"
            ),
            (
                "24-hour customer service window expired. "
                "Send an approved WhatsApp template message to re-engage the buyer."
            ),
            field="template_name",
            retryable=False,
        )

    if code == 131026:
        return _build(
            "消息无法送达：对方手机号可能未注册 WhatsApp、未同意最新服务条款或拦截了消息。",
            "Message undeliverable: recipient number may not be on WhatsApp or blocked delivery.",
            field="recipient_id",
            retryable=False,
        )

    if code == 131049:
        return _build(
            (
                "触发 Meta 每人每日营销消息频控保护（Healthy Ecosystem Cap），"
                "请勿短时间重复推送，可稍后尝试。"
            ),
            (
                "Held by Meta per-user marketing frequency protection (code 131049). "
                "Avoid immediate repeats."
            ),
            retryable=True,
            out_status=429,
        )

    if code in (131056, 130429, 4, 17, 32, 613, 80007):
        return _build(
            "触发 Meta 发送频率限制，系统会自动退避重试，如频繁触发请降低群发速度。",
            "Meta rate limit reached. The worker will back off and retry automatically.",
            retryable=True,
            out_status=429,
        )

    if code in (132000, 132001, 132005, 132007, 132012, 132015):
        return _build(
            (
                f"模板参数或状态不匹配（错误码 {code}）：请确认模板名/语言码一致、"
                "{{1}}/{{2}} 参数个数与类型正确且模板处于 APPROVED 状态。"
            ),
            (
                f"Template mismatch or unapproved status (code {code}): "
                "verify name, language, parameter count/format, and APPROVED status."
            ),
            field="template_name",
            retryable=False,
        )

    if code == 133010:
        return _build(
            (
                "该 WhatsApp 号码尚未在 Cloud API 完成注册（Need PIN Register），"
                "请先在 Meta / 渠道设置里完成号码注册。"
            ),
            "Phone number is not registered with WhatsApp Cloud API yet (code 133010).",
            field="phone_number_id",
            retryable=False,
        )

    if code in (133005, 136025, 133008, 133009):
        return _build(
            "二步验证 PIN 码错误或尝试次数过多被临时锁定，请核对 WhatsApp Manager 中的 6 位 PIN。",
            "Two-step verification PIN is incorrect or temporarily locked in WhatsApp Manager.",
            field="pin",
            retryable=False,
        )

    if code == 133006:
        return _build(
            (
                "号码需要重新验证（Phone number re-verification required），"
                "请到 Meta WhatsApp Manager 完成短信/语音验证。"
            ),
            "Phone number requires re-verification in Meta WhatsApp Manager.",
            field="phone_number_id",
            retryable=False,
        )

    if code == 131031:
        return _build(
            (
                "WhatsApp 企业账号（WABA）已被 Meta 限制或锁定，"
                "请登录 Meta Business Suite 查看申诉原因。"
            ),
            "WhatsApp Business Account is locked or restricted in Meta Business Suite.",
            field="meta_account",
            retryable=False,
        )

    if code == 131042:
        return _build(
            "Meta 账号付款方式异常（如未绑定有效信用卡或额度不足），请在 Meta 账单中心处理后重发。",
            (
                "Meta billing/payment issue on the WhatsApp Business Account. "
                "Update payment method in Meta Billing."
            ),
            field="meta_account",
            retryable=False,
        )

    if code in (100, 131009):
        detail_zh = meta_message or "请检查号码格式或消息内容"
        detail_en = meta_message or "check recipient or payload"
        return _build(
            f"Meta 参数校验失败（错误码 {code}）：{detail_zh}。",
            f"Meta parameter validation failed (code {code}): {detail_en}.",
            retryable=False,
        )

    suffix_zh = f"（{code}）" if code is not None else ""
    suffix_en = f" ({code})" if code is not None else ""
    return _build(
        f"Meta 接口返回错误{suffix_zh}：{meta_message or '未知错误'}",
        f"Meta API error{suffix_en}: {meta_message or 'unknown error'}",
        out_status=http_status or 502,
    )


class WhatsAppInteractiveButton(BaseModel):
    id: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=20)


class WhatsAppInteractiveListRow(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=24)
    description: str | None = Field(default=None, max_length=72)


class WhatsAppInteractiveListSection(BaseModel):
    title: str = Field(default="Options", max_length=24)
    rows: list[WhatsAppInteractiveListRow] = Field(min_length=1, max_length=10)


class WhatsAppInteractivePayload(BaseModel):
    """Validated WhatsApp Cloud API interactive reply-button or list-menu payload."""

    type: Literal["button", "list"] = "button"
    body_text: str = Field(min_length=1, max_length=1024)
    header_text: str | None = Field(default=None, max_length=60)
    footer_text: str | None = Field(default=None, max_length=60)
    buttons: list[WhatsAppInteractiveButton] = Field(default_factory=list)
    button_label: str | None = Field(default=None, max_length=20)
    sections: list[WhatsAppInteractiveListSection] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_shape(self) -> WhatsAppInteractivePayload:
        if self.type == "button":
            if not (1 <= len(self.buttons) <= 3):
                raise ValueError("Interactive reply buttons require 1 to 3 buttons.")
            seen_ids: set[str] = set()
            for btn in self.buttons:
                if btn.id in seen_ids:
                    raise ValueError(f"Duplicate interactive button id '{btn.id}'.")
                seen_ids.add(btn.id)
        else:
            if not (self.button_label or "").strip():
                raise ValueError("Interactive list message requires button_label.")
            total_rows = sum(len(section.rows) for section in self.sections)
            if not (1 <= total_rows <= 10):
                raise ValueError("Interactive list message requires 1 to 10 total rows.")
        return self

    def to_meta_interactive(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": self.type,
            "body": {"text": self.body_text},
        }
        if self.header_text:
            payload["header"] = {"type": "text", "text": self.header_text}
        if self.footer_text:
            payload["footer"] = {"text": self.footer_text}
        if self.type == "button":
            payload["action"] = {
                "buttons": [
                    {"type": "reply", "reply": {"id": btn.id, "title": btn.title}}
                    for btn in self.buttons
                ]
            }
        else:
            payload["action"] = {
                "button": (self.button_label or "Select").strip()[:20],
                "sections": [
                    {
                        "title": section.title,
                        "rows": [
                            {
                                "id": row.id,
                                "title": row.title,
                                **({"description": row.description} if row.description else {}),
                            }
                            for row in section.rows
                        ],
                    }
                    for section in self.sections
                ],
            }
        return payload


def extract_template_placeholders(components: list[dict[str, Any]]) -> dict[str, list[int]]:
    """Return sorted unique {{n}} variable indices per HEADER and BODY component."""
    found: dict[str, set[int]] = {"header": set(), "body": set()}
    for comp in components:
        ctype = str(comp.get("type") or "").upper()
        key = "header" if ctype == "HEADER" else "body" if ctype == "BODY" else None
        if key is None:
            continue
        text_val = str(comp.get("text") or "")
        for match in _PLACEHOLDER_RE.findall(text_val):
            found[key].add(int(match))
    return {
        "header": sorted(found["header"]),
        "body": sorted(found["body"]),
    }


def render_template_preview(
    components: list[dict[str, Any]],
    body_params: list[str],
    header_params: list[str] | None = None,
) -> str:
    """Substitute {{1}}, {{2}} placeholders across HEADER/BODY/FOOTER for UI/audit previews."""
    h_params = header_params or []
    parts: list[str] = []
    for comp in components:
        ctype = str(comp.get("type") or "").upper()
        text_val = str(comp.get("text") or "").strip()
        if not text_val:
            continue
        params = h_params if ctype == "HEADER" else body_params if ctype == "BODY" else []

        def _replace(match: re.Match[str], p: list[str] = params) -> str:
            idx = int(match.group(1)) - 1
            if 0 <= idx < len(p) and p[idx]:
                return p[idx]
            return match.group(0)

        parts.append(_PLACEHOLDER_RE.sub(_replace, text_val))
    return "\n".join(parts)


def classify_whatsapp_media_type(
    mime_type: str | None,
) -> Literal["image", "audio", "video", "document"]:
    """Map an attachment MIME type to Meta's Cloud API media message type."""
    normalized = (mime_type or "").split(";", 1)[0].strip().lower()
    if normalized in {"image/jpeg", "image/png", "image/webp"}:
        return "image"
    if normalized.startswith("audio/"):
        return "audio"
    if normalized in {"video/mp4", "video/3gpp"} or normalized.startswith("video/"):
        return "video"
    return "document"
