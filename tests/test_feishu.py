import copy
import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.channels.feishu.engine import Engine
from src.channels.feishu.protocol import ChannelConfig, normalize
from src.channels.feishu.state import key
from src.storage import Store
from test_platform_integration import platform_settings

CONFIG = ChannelConfig("test-app", frozenset({"tenant"}), frozenset({"group-a"}))
PG = pytest.mark.skipif(
    os.getenv("DS_TEST_POSTGRES") != "1",
    reason="Requires disposable PostgreSQL database",
)


def payload(mid, text, *, sender="ou_alice", group=False, parent=None):
    return {
        "header": {
            "app_id": CONFIG.app,
            "tenant_key": "tenant",
            "event_type": "im.message.receive_v1",
        },
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": sender}},
            "message": {
                "message_id": mid,
                "chat_type": "group" if group else "p2p",
                "chat_id": "group-a" if group else "p2p-" + sender,
                "parent_id": parent,
                "mentions": [{"id": {"open_id": "ou_bot"}, "key": "@_user_1"}]
                if group
                else [],
                "message_type": "text",
                "content": json.dumps({"text": text}),
            },
        },
    }


class FakeIM:
    def __init__(self):
        self.messages = {}
        self.files = {}
        self.once = False

    def send(self, target, direct, kind, body, ident):
        self.messages.setdefault(ident, (target, direct, kind, body))
        if self.once:
            self.once = False
            raise TimeoutError("simulated lost acknowledgement")
        return "om_" + ident

    def update(self, mid, body):
        ident = mid.removeprefix("om_")
        target, direct, *_ = self.messages[ident]
        self.messages[ident] = (target, direct, "interactive", body)

    def upload(self, path, name):
        self.files[path.name + str(len(self.files))] = path.read_bytes()
        return "file-" + str(len(self.files))

    @contextmanager
    def download(self, mid, file_key, limit):
        yield io.BytesIO(b"amount,month\n10,jan\n20,feb\n30,mar\n")


def test_ingress_rules_and_sdk_envelope():
    original = payload("om_1", "@_user_1 分析订单", group=True)
    result = normalize(original, CONFIG, "ou_bot")
    assert result["text"] == "分析订单" and result["group"]
    for parent, field, value in [
        ("header", "tenant_key", "foreign"),
        ("header", "app_id", "other"),
        ("message", "mentions", []),
        ("message", "chat_id", "other-group"),
        ("sender", "sender_type", "app"),
    ]:
        data = copy.deepcopy(original)
        (data["header"] if parent == "header" else data["event"][parent])[field] = value
        assert normalize(data, CONFIG, "ou_bot") is None
    event = payload("om_b", "绑定 AB12CD34AB12CD34")
    cmd = normalize(event, CONFIG, "ou_bot")
    assert cmd["kind"] == "bind" and "AB12" not in repr(cmd)
    assert CONFIG.link("s") is None
    assert (
        ChannelConfig("a", frozenset(), base_url="https://127.0.0.1").link("s") is None
    )


def test_official_ws_sdk_routes_messages_and_card_callbacks():
    pytest.importorskip("lark_oapi")
    from src.channels.feishu.__main__ import sdk_handler
    from unittest.mock import Mock

    book = Mock()
    dispatcher = sdk_handler(book, CONFIG, "ou_bot")
    wire = payload("om_sdk", "@_user_1 数据分析", group=True)
    wire["schema"] = "2.0"
    dispatcher._do_without_validation(json.dumps(wire).encode())
    event = book.receive.call_args.args[0]
    assert event["text"] == "数据分析" and event["group"]
    wire["header"]["event_type"] = "card.action.trigger"
    wire["event"] = {
        "context": {"open_chat_id": "chat", "open_message_id": "om_card"},
        "operator": {"open_id": "ou_alice"},
        "action": {"value": {"ds_action": "a" * 32}},
    }
    dispatcher._do_without_validation(json.dumps(wire).encode())
    assert book.receive.call_args.args[0]["kind"] == "action"


@pytest.fixture
def pilot(platform_settings):
    settings = platform_settings.model_copy(
        update={"api_key": SecretStr(""), "auto_source_router_model_enabled": False}
    )
    store = Store(settings)
    (store.root / "KB" / "winequality-white.csv").write_text(
        "pH;quality\n3.0;5\n3.4;6\n", encoding="utf8"
    )
    (store.root / "KB" / "revenue.csv").write_text(
        "amount,month\n10,jan\n20,feb\n30,mar\n", encoding="utf8"
    )
    store.refresh_kb()
    with store.platform.connection() as conn:
        conn.execute("INSERT INTO ds_platform.memberships VALUES ('a','bob','analyst')")
    from src.api import create_app

    app = create_app(settings)
    wire = FakeIM()
    engine = Engine(store, CONFIG, wire)
    engine.book.heartbeat(CONFIG.app, True)
    with TestClient(app) as web:
        assert web.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "test-password-1234"},
        ).is_success
        base = "/api/v1/channels/feishu/binding"
        code = web.post(base + "/code").json()["code"]
        accept(engine, payload("om_bind", "绑定 " + code))
        assert web.get(base).json()["pending"]
        assert web.post(base + "/confirm").json()["bound"]
        yield engine, web, settings, wire


def accept(engine, wire):
    event = normalize(wire, CONFIG, "ou_bot")
    engine.book.receive(event)
    engine.cycle()
    return engine.book.get("in", event["id"])


def complete(engine, event, settings, runner=None):
    from src.jobs import execute_task

    execute_task(event["task"], settings, runner)
    fresh = engine.book.get("in", event["id"])
    engine.watch(fresh)
    engine.cycle()
    task = engine.store.get_task(event["task"])
    assert task["status"] == "succeeded", task.get("error")
    return task


@PG
def test_scalar_duplicate_restart_private_acl_and_group(pilot):
    engine, web, settings, wire = pilot
    question = payload("om_mean", "白葡萄酒的平均pH值是多少？", group=True)
    event = normalize(question, CONFIG, "ou_bot")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: engine.book.receive(event), range(10)))
    engine.cycle()
    row = engine.book.get("in", event["id"])
    engine = Engine(Store(settings), CONFIG, wire)
    result = complete(engine, row, settings)
    assert "3.2" in result["final_response"]
    assert len([t for t in engine.store.list_tasks() if t["kind"] == "message"]) == 1
    assert any(
        target == "ou_alice" and direct and "3.2" in str(body)
        for target, direct, kind, body in wire.messages.values()
    )
    assert all(
        "3.2" not in str(body)
        for target, direct, kind, body in wire.messages.values()
        if target == "om_mean"
    )
    assert web.get("/api/v1/sessions/" + row["session"]).is_success
    assert web.post(
        "/api/v1/auth/login", json={"username": "bob", "password": "test-password-1234"}
    ).is_success
    assert web.post("/api/v1/auth/workspace", json={"workspace_id": "a"}).is_success
    assert all(
        s["session_id"] != row["session"]
        for s in web.get("/api/v1/sessions").json()["items"]
    )
    for path in [
        "sessions/" + row["session"],
        "tasks/" + row["task"],
        "tasks/" + row["task"] + "/events",
        "tasks/" + row["task"] + "/stream",
    ]:
        assert web.get("/api/v1/" + path).status_code == 404


@PG
def test_file_report_and_quoted_revision(pilot):
    engine, web, settings, wire = pilot
    file = payload("om_file", "")
    file["event"]["message"].update(
        message_type="file",
        content=json.dumps({"file_name": "uploaded.csv", "file_key": "f"}),
    )
    saved = accept(engine, file)
    files = engine.store.list_files(saved["session"], include_kb=False)
    assert [f["name"] for f in files] == ["uploaded.csv"]

    def report_runner(task, store, event, cancelled):
        from src.data import DataService
        from src.reporting import ReportService

        base = task.constraints.get("report_revision", {}).get("base_report_id")
        analyses = task.analysis_ids
        if not base:
            task.file_ids = [files[0]["file_id"]]
            analyses = [
                DataService(store)
                .analyze(
                    task,
                    files[0]["file_id"],
                    "aggregate",
                    aggregations={"amount": "mean"},
                )
                .analysis_id
            ]
        result = ReportService(store).generate(
            task,
            analyses,
            "销售修订" if base else "销售报告",
            formats=["html"],
            base_report_id=base,
        )
        return dict(result.model_dump(), final_response="平均销售额为 20。")

    row = accept(engine, payload("om_report", "生成销售报告"))
    v1 = complete(engine, row, settings, report_runner)["result"]["report_ids"][0]
    item = engine.book.get("out", key(row["id"], "report-" + v1, "private"))
    assert item["state"] == "done"
    first = engine.store.resolve_artifact(v1).read_bytes()
    second = accept(
        engine, payload("om_edit", "只修改报告标题", parent=item["message_id"])
    )
    assert (
        engine.store.get_task(second["task"])["spec"]["constraints"]["report_revision"][
            "base_report_id"
        ]
        == v1
    )
    v2 = complete(engine, second, settings, report_runner)["result"]["report_ids"][0]
    assert (
        v1 != v2
        and engine.store.resolve_artifact(v1).read_bytes() == first
        and len(wire.files) == 2
    )
    versions = web.get("/api/v1/sessions/" + row["session"]).json()["report_versions"]
    assert {v["number"] for v in versions} == {1, 2}

    row = accept(engine, payload("om_revoked", "白葡萄酒的平均pH值"))
    from src.jobs import execute_task

    execute_task(row["task"], settings)
    engine.watch(engine.book.get("in", row["id"]))
    assert web.post("/api/v1/channels/feishu/binding/unbind").is_success
    engine.cycle()
    assert (
        engine.book.get("out", key(row["id"], "final", "private"))["state"] == "revoked"
    )


@PG
def test_delivery_timeout_uses_same_uuid_without_recomputing(pilot):
    engine, web, settings, wire = pilot
    row = accept(engine, payload("om_timeout", "白葡萄酒的平均pH值"))
    wire.once = True
    complete(engine, row, settings)
    ident = key(row["id"], "final", "private")
    out = engine.book.get("out", ident)
    assert out["state"] == "ready" and out["attempts"] == 1
    restarted = Engine(Store(settings), CONFIG, wire)
    restarted.deliver(out)
    assert restarted.book.get("out", ident)["state"] == "done"
    assert (
        ident in wire.messages
        and len([t for t in engine.store.list_tasks() if t["kind"] == "message"]) == 1
    )
    out.update(attempted=time.time() - 3700, state="ready")
    restarted.deliver(out)
    assert restarted.book.get("out", ident)["state"] == "review"
