"""Feishu channel records share the platform database and application transactions."""

import hashlib
import secrets
import time
from contextlib import contextmanager

from psycopg.types.json import Jsonb
from src.platform_db import actor_context, workspace_context
from src.storage import StoreError


def key(*parts):
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


ROOT = "channels/feishu/"


class Journal:
    def __init__(self, store):
        if not store.platform:
            raise StoreError("飞书接入需要启用 PostgreSQL 平台账号。", 503)
        self.store = store
        self.db = store.platform

    def get(self, kind, ident, default=None):
        return self.db.read(ROOT + kind + "/" + ident, default)

    def put(self, kind, ident, value):
        self.db.write(ROOT + kind + "/" + ident, value)

    def pending(self, kind, app, states, limit=50):
        # Completed deliveries never compete with active jobs on a restart.
        with self.db.connection() as conn:
            rows = conn.execute(
                """SELECT body FROM ds_platform.records WHERE starts_with(path,%s)
                AND body->>'app'=%s AND body->>'state'=ANY(%s)
                AND COALESCE((body->>'next_at')::double precision,0)<=%s
                ORDER BY updated_at,path LIMIT %s""",
                (ROOT + kind + "/", app, states, time.time(), limit),
            )
            return [r[0] for r in rows]

    def has_earlier(self, event):
        with self.db.connection() as conn:
            return bool(
                conn.execute(
                    """SELECT 1 FROM ds_platform.records WHERE starts_with(path,%s)
                AND body->>'state'='new' AND body->>'identity'=%s AND body->>'chat'=%s
                AND (body->>'received')::double precision<%s LIMIT 1""",
                    (ROOT + "in/", event["identity"], event["chat"], event["received"]),
                ).fetchone()
            )

    def heartbeat(self, app, connected, run_id=None):
        self.put(
            "channel",
            "instance",
            dict(app=app, connected=connected, at=time.time(), run_id=run_id),
        )

    def status(self, user, workspace):
        instance = self.get("channel", "instance", {})
        binding = self.get("account", key(user, workspace), {})
        pending = self.get("challenge", key(user, workspace), {})
        active = self.get("identity", binding.get("identity", "-"), {})
        return dict(
            available=bool(instance),
            online=bool(
                instance.get("connected") and time.time() - instance.get("at", 0) < 45
            ),
            bound=bool(
                active
                and active.get("app") == instance.get("app")
                and active.get("binding_id") == binding.get("binding_id")
            ),
            pending=bool(
                pending.get("identity") and pending.get("expires", 0) > time.time()
            ),
            subject_hint=pending.get("hint")
            if pending.get("expires", 0) > time.time()
            else None,
        )

    def issue(self, user, workspace):
        instance = self.get("channel", "instance", {})
        if not instance.get("app"):
            raise StoreError("请先配置并启动飞书连接器。", 409)
        code = secrets.token_hex(8).upper()
        account = key(user, workspace)
        value = dict(
            user=user,
            workspace=workspace,
            app=instance["app"],
            digest=key(code),
            expires=time.time() + 600,
        )
        with self.store.lock:
            old = self.get("challenge", account, {})
            if old:
                self.db.delete(ROOT + "code/" + old["digest"])
            self.put("challenge", account, value)
            self.put("code", value["digest"], dict(account=account))
        return dict(code=code, expires_in=600)

    def claim(self, event):
        digest = event["code_digest"]
        with self.store.lock:
            attempts = self.get("bind_attempt", event["identity"], {})
            if attempts.get("until", 0) <= time.time():
                attempts = {"until": time.time() + 600, "count": 0}
            if attempts["count"] >= 8:
                return "绑定尝试次数已达上限，请在十分钟后重试。"
            attempts["count"] += 1
            self.put("bind_attempt", event["identity"], attempts)
            account = self.get("code", digest, {}).get("account")
            item = self.get("challenge", account, {}) if account else {}
            if (
                item.get("digest") != digest
                or item.get("expires", 0) <= time.time()
                or item["app"] != event["app"]
                or item.get("identity")
            ):
                return "绑定码无效或已过期，请在工作台重新生成。"
            item.update(identity=event["identity"], hint=event["sender"][-6:])
            self.put("challenge", account, item)
            self.db.delete(ROOT + "code/" + digest)
        return "请回到工作台确认绑定。飞书身份尾号为 " + item["hint"] + "。"

    def confirm(self, user, workspace):
        account = key(user, workspace)
        with self.store.lock:
            item = self.get("challenge", account, {})
            if not item.get("identity") or item["expires"] <= time.time():
                raise StoreError("没有待确认的飞书身份。", 409)
            existing = self.get("identity", item["identity"], {})
            if existing and existing["user"] != user:
                raise StoreError("此飞书身份已有绑定。", 409)
            self.unbind(user, workspace)
            binding = dict(
                user=user,
                workspace=workspace,
                identity=item["identity"],
                app=item["app"],
                binding_id=secrets.token_hex(16),
            )
            self.put("identity", item["identity"], binding)
            self.put("account", account, binding)
            return {"bound": True}

    def unbind(self, user, workspace):
        account = key(user, workspace)
        with self.store.lock:
            pending = self.get("challenge", account, {})
            if pending:
                self.db.delete(ROOT + "code/" + pending["digest"])
                self.db.delete(ROOT + "challenge/" + account)
            binding = self.get("account", account, {})
            if binding and self.get("identity", binding["identity"]) == binding:
                self.db.delete(ROOT + "identity/" + binding["identity"])
            self.db.delete(ROOT + "account/" + account)
        return {"bound": False}

    @contextmanager
    def authorized(self, event):
        binding = self.get("identity", event["identity"], {})
        if not binding or event.get("binding_id") != binding["binding_id"]:
            raise StoreError(
                "请先在 DS Studio 确认当前飞书绑定。", 403, "binding_required"
            )
        scope = next(
            (
                w
                for w in self.db.workspaces(binding["user"])
                if w["id"] == binding["workspace"]
            ),
            None,
        )
        if not scope or scope["role"] == "viewer":
            raise StoreError(
                "当前账号没有在该空间提交分析的权限。", 403, "source_not_granted"
            )
        from src.source_selection import enabled

        if not enabled(self.store.settings, scope):
            raise StoreError("当前工作空间尚未启用自动选源。", 409)
        a = actor_context.set(dict(id=binding["user"], platform_admin=False))
        s = workspace_context.set({**scope, "private_owner": binding["user"]})
        try:
            yield binding
        finally:
            workspace_context.reset(s)
            actor_context.reset(a)

    def receive(self, event):
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT body->>'binding_id' FROM ds_platform.records WHERE path=%s",
                (ROOT + "identity/" + event["identity"],),
            ).fetchone()
            event = {
                **event,
                "binding_id": row[0] if row else None,
                "state": "new",
                "received": time.time(),
                "attempts": 0,
            }
            conn.execute(
                "INSERT INTO ds_platform.records(path,body) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (ROOT + "in/" + event["id"], Jsonb(event)),
            )

    def stage(self, event, purpose, *, destination="private", **data):
        ident = key(event["id"], purpose, destination)
        if not self.get("out", ident):
            self.put(
                "out",
                ident,
                dict(
                    id=ident,
                    app=event["app"],
                    incoming=event["id"],
                    purpose=purpose,
                    destination=destination,
                    state="ready",
                    attempts=0,
                    **data,
                ),
            )

    def diagnostics(self):
        instance = self.get("channel", "instance", {})
        with self.db.connection() as conn:
            counts = dict(
                conn.execute(
                    """SELECT body->>'state', count(*)
                FROM ds_platform.records WHERE starts_with(path,%s) AND body->>'app'=%s
                GROUP BY 1""",
                    (ROOT + "out/", instance.get("app", "")),
                ).fetchall()
            )
            last = conn.execute(
                "SELECT max((body->>'received')::double precision) FROM ds_platform.records "
                "WHERE starts_with(path,%s) AND body->>'app'=%s",
                (ROOT + "in/", instance.get("app", "")),
            ).fetchone()[0]
            failures = conn.execute(
                "SELECT body->>'id',body->>'error',body->>'purpose' FROM ds_platform.records "
                "WHERE starts_with(path,%s) AND body->>'app'=%s AND body->>'state'='review' "
                "ORDER BY updated_at DESC LIMIT 20",
                (ROOT + "out/", instance.get("app", "")),
            ).fetchall()
            timings = conn.execute(
                "SELECT body->'elapsed_ms' FROM ds_platform.records "
                "WHERE starts_with(path,%s) AND body->>'app'=%s AND body ? 'elapsed_ms' "
                "ORDER BY updated_at DESC LIMIT 1",
                (ROOT + "out/", instance.get("app", "")),
            ).fetchone()
            inbound = dict(
                conn.execute(
                    "SELECT body->>'state',count(*) FROM ds_platform.records "
                    "WHERE starts_with(path,%s) AND body->>'app'=%s GROUP BY 1",
                    (ROOT + "in/", instance.get("app", "")),
                ).fetchall()
            )
        return dict(
            inbound=inbound,
            last_elapsed_ms=timings[0] if timings else {},
            connected=bool(
                instance.get("connected") and time.time() - instance.get("at", 0) < 45
            ),
            heartbeat=instance.get("at"),
            last_received=last,
            deliveries=counts,
            review=[
                dict(id=i, error=err or "delivery_unknown", purpose=p.split("-")[0])
                for i, err, p in failures
            ],
        )

    def redeliver(self, ident):
        with self.store.lock:
            item = self.get("out", ident, {})
            if item.get("state") != "review":
                raise StoreError("该投递记录目前无需核对。", 409)
            item.update(state="ready", next_at=0, attempts=0)
            item.pop("attempted", None)
            self.put("out", ident, item)
        return {"queued": True}
