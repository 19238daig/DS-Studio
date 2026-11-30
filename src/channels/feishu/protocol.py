"""Convert authenticated SDK events into bounded channel commands."""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from .state import key


@dataclass(frozen=True)
class ChannelConfig:
    app: str
    tenants: frozenset[str]
    groups: frozenset[str] = frozenset()
    base_url: str = ""
    attachments: bool = True
    links_only: bool = False

    def link(self, session, artifact=None):
        url = urlparse(self.base_url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            return None
        if url.hostname in {"localhost", "::1"} or url.hostname.startswith("127."):
            return None
        tail = "reports/" + artifact if artifact else "chat"
        return f"{self.base_url.rstrip('/')}/sessions/{session}/{tail}"


def visible_text(kind, body):
    if kind == "text":
        return str(body.get("text", "")).strip()
    if kind != "post":
        return ""
    if "content" not in body:
        body = next(
            (v for v in body.values() if isinstance(v, dict) and "content" in v), {}
        )
    lines = [str(body.get("title", ""))]
    for row in body.get("content", []):
        if isinstance(row, list):
            lines.append(
                "".join(
                    str(node.get("text", ""))
                    for node in row
                    if isinstance(node, dict)
                    and node.get("tag") in {"text", "a", "md", "code_block"}
                )
            )
    return "\n".join(lines).strip()


def normalize(payload, config, bot_id):
    header, event = payload.get("header") or {}, payload.get("event") or {}
    app, tenant = header.get("app_id"), header.get("tenant_key")
    if app != config.app or tenant not in config.tenants:
        return None
    if header.get("event_type") == "card.action.trigger":
        operator, context = event.get("operator") or {}, event.get("context") or {}
        token = ((event.get("action") or {}).get("value") or {}).get("ds_action", "")
        sender = operator.get("open_id")
        if (
            not sender
            or not isinstance(token, str)
            or not re.fullmatch("[0-9a-f]{32}", token)
            or not context.get("open_message_id")
        ):
            return None
        return dict(
            app=app,
            tenant=tenant,
            sender=sender,
            identity=key(app, tenant, sender),
            id=key(app, tenant, sender, "action", token),
            kind="action",
            action=token,
            chat=context.get("open_chat_id", ""),
            group=False,
            thread="",
            message=context["open_message_id"],
            parent=context["open_message_id"],
        )
    if header.get("event_type") != "im.message.receive_v1":
        return None
    author, msg = event.get("sender") or {}, event.get("message") or {}
    sender = (author.get("sender_id") or {}).get("open_id")
    if author.get("sender_type") != "user" or not sender or sender == bot_id:
        return None
    chat, message = msg.get("chat_id"), msg.get("message_id")
    if not chat or not message or msg.get("chat_type") not in {"p2p", "group"}:
        return None
    group = msg["chat_type"] == "group"
    mentions = [
        m
        for m in msg.get("mentions") or []
        if isinstance(m, dict)
        and bot_id
        and (m.get("id") or {}).get("open_id") == bot_id
    ]
    if group and (chat not in config.groups or not mentions):
        return None
    try:
        body = json.loads(msg.get("content") or "{}")
    except (ValueError, TypeError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    item = dict(
        id=key(app, tenant, message),
        app=app,
        tenant=tenant,
        identity=key(app, tenant, sender),
        sender=sender,
        message=message,
        chat=chat,
        group=group,
        thread=msg.get("thread_id") or "",
        parent=msg.get("parent_id") or msg.get("root_id") or "",
    )
    if msg.get("message_type") == "file" and body.get("file_key"):
        return dict(
            item,
            kind="file",
            file_key=body["file_key"],
            filename=re.split(r"[/\\]", str(body.get("file_name", "")))[-1][:240],
        )
    question = visible_text(msg.get("message_type"), body)
    for mention in mentions:
        if mention.get("key"):
            question = question.replace(mention["key"], "").strip()
    match = re.fullmatch(r"绑定\s+([A-Fa-f0-9]{16})", question)
    if match and not group:
        return dict(item, kind="bind", code_digest=key(match[1].upper()))
    if question == "新对话":
        return dict(item, kind="new")
    if not question or len(question) > 20000 or question.startswith("绑定 "):
        return dict(item, kind="unsupported")
    return dict(item, kind="question", text=question)


def card(title, text, buttons=(), link=None):
    elements = [{"tag": "div", "text": {"tag": "plain_text", "content": text[:3000]}}]
    actions = [
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": label[:80]},
            "value": {"ds_action": token},
        }
        for label, token in buttons
    ]
    if link:
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "在工作台打开"},
                "url": link,
            }
        )
    if actions:
        elements.append({"tag": "action", "actions": actions})
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }
