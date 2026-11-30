from src.platform_db import actor_context, workspace_context
from src.storage import StoreError
from .state import Journal


def register(app, store):
    path = "/api/v1/channels/feishu"

    def journal():
        actor, scope = actor_context.get(), workspace_context.get()
        if not actor or not scope:
            raise StoreError("请先启用并登录平台账号。", 403)
        return Journal(store), actor, scope

    @app.get(path + "/binding")
    def binding():
        if not store.platform:
            return dict(available=False, online=False, bound=False, pending=False)
        book, actor, scope = journal()
        return book.status(actor["id"], scope["id"])

    @app.post(path + "/binding/code")
    def issue_code():
        book, actor, scope = journal()
        return book.issue(actor["id"], scope["id"])

    @app.post(path + "/binding/confirm")
    def confirm():
        book, actor, scope = journal()
        return book.confirm(actor["id"], scope["id"])

    @app.post(path + "/binding/unbind")
    def unbind():
        book, actor, scope = journal()
        return book.unbind(actor["id"], scope["id"])

    @app.get(path + "/diagnostics")
    def diagnostics():
        book, actor, _ = journal()
        if not actor.get("platform_admin"):
            raise StoreError("需要平台管理员权限。", 403)
        return book.diagnostics()

    @app.post(path + "/deliveries/{delivery_id}/redeliver")
    def redeliver(delivery_id: str):
        book, actor, _ = journal()
        if not actor.get("platform_admin"):
            raise StoreError("需要平台管理员权限。", 403)
        from src.storage import identifier

        return book.redeliver(identifier(delivery_id))
