import json

import httpx
import pytest

from src.channels.feishu.engine import DeliveryError
from src.channels.feishu.transport import Transport
from src.storage import StoreError


def test_platform_requests_stream_limits_and_reply_idempotency(tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        if req.url.path.endswith("/internal"):
            return httpx.Response(
                200,
                json={"code": 0, "expire": 600, "tenant_access_token": "offline-test"},
            )
        assert req.headers["Authorization"] == "Bearer offline-test"
        if "/resources/" in req.url.path:
            return httpx.Response(200, content=b"12345")
        if req.url.path.endswith("/files"):
            assert b"attachment.html" in req.content
            return httpx.Response(200, json={"code": 0, "data": {"file_key": "file"}})
        if req.url.path.endswith("/limited/reply"):
            return httpx.Response(
                429, headers={"Retry-After": "2"}, json={"code": 99991400}
            )
        if req.method == "PATCH":
            return httpx.Response(200, json={"code": 0})
        body = json.loads(req.content)
        assert body["uuid"] == "01234567-89ab-cdef-0123-456789abcdef"
        if req.url.path.endswith("/messages"):
            assert (
                req.url.params["receive_id_type"] == "open_id"
                and body["receive_id"] == "ou_test"
            )
        return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_test"}})

    http = httpx.Client(
        base_url="https://offline.test/open-apis/",
        transport=httpx.MockTransport(handler),
    )
    sender = Transport("app", "mock", http)
    uuid = "0123456789abcdef" * 4
    assert sender.send("om_q", False, "text", {"text": "hi"}, uuid) == "om_test"
    assert sender.send("ou_test", True, "text", {"text": "hi"}, uuid) == "om_test"
    sender.update("om_test", {"elements": []})
    example = tmp_path / "attachment.html"
    example.write_text("sample", encoding="utf8")
    assert sender.upload(example, example.name) == "file"
    with sender.download("om_q", "file", 5) as stream:
        assert stream.read() == b"12345"
    with pytest.raises(StoreError) as error:
        with sender.download("om_q", "file", 4):
            pytest.fail("oversize payload reached consumer")
    assert error.value.status == 413
    with pytest.raises(DeliveryError) as limited:
        sender.send("limited", False, "text", {}, uuid)
    assert limited.value.temporary and limited.value.retry_after == 2
    assert sum(r.url.path.endswith("/internal") for r in calls) == 1
    http.close()
