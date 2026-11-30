"""Feishu tenant API. Bound memory use on resource downloads; credentials stay here."""

from contextlib import contextmanager
import json
from tempfile import TemporaryFile
import time
from uuid import UUID

import httpx

from .engine import DeliveryError


class Transport:
    def __init__(self, app, secret, client=None):
        self.app, self.secret = app, secret
        self.http = client or httpx.Client(
            base_url="https://open.feishu.cn/open-apis/", timeout=20
        )
        self.token, self.expires = "", 0

    def check(self, response, *, json_body=True):
        if response.status_code >= 400 or json_body:
            try:
                data = response.json()
            except (TypeError, ValueError):
                data = {}
            code = data.get(
                "code", response.status_code if response.status_code >= 400 else -1
            )
            if response.status_code >= 400 or code != 0:
                if code in {99991663, 99991664, 99991668}:
                    self.expires = 0
                rate = response.headers.get("retry-after", "")
                raise DeliveryError(
                    code,
                    temporary=response.status_code in {408, 429}
                    or response.status_code >= 500
                    or code in {99991400, 99991663, 99991664, 99991668, 230020},
                    retry_after=int(rate) if rate.isdigit() else 0,
                )
            return data
        return {}

    def headers(self):
        if self.expires <= time.monotonic():
            data = self.check(
                self.http.post(
                    "auth/v3/tenant_access_token/internal",
                    json={"app_id": self.app, "app_secret": self.secret},
                )
            )
            self.token = data["tenant_access_token"]
            self.expires = time.monotonic() + max(0, data["expire"] - 90)
        return {"Authorization": "Bearer " + self.token}

    def bot_id(self):
        body = self.check(self.http.get("bot/v3/info", headers=self.headers()))
        return body["bot"]["open_id"]

    def send(self, target, direct, kind, body, ident):
        payload = dict(
            msg_type=kind,
            content=json.dumps(body, ensure_ascii=False),
            uuid=str(UUID(ident[:32])),
        )
        if direct:
            payload["receive_id"] = target
            url = "im/v1/messages?receive_id_type=open_id"
        else:
            url = "im/v1/messages/" + target + "/reply"
        return self.check(self.http.post(url, headers=self.headers(), json=payload))[
            "data"
        ]["message_id"]

    def update(self, mid, body):
        self.check(
            self.http.patch(
                "im/v1/messages/" + mid,
                headers=self.headers(),
                json={"content": json.dumps(body, ensure_ascii=False)},
            )
        )

    def upload(self, path, name):
        with path.open("rb") as stream:
            response = self.http.post(
                "im/v1/files",
                headers=self.headers(),
                data={"file_type": "stream", "file_name": name},
                files={"file": (name, stream, "application/octet-stream")},
            )
        return self.check(response)["data"]["file_key"]

    @contextmanager
    def download(self, message, resource, limit):
        with TemporaryFile() as target:
            url = "im/v1/messages/" + message + "/resources/" + resource
            with self.http.stream(
                "GET", url, headers=self.headers(), params={"type": "file"}
            ) as response:
                if response.status_code != 200:
                    response.read()
                    self.check(response)
                size = 0
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    size += len(chunk)
                    if size > limit:
                        from src.storage import StoreError

                        raise StoreError(
                            "此文件过大，请在工作台上传。", 413, "unsupported_file"
                        )
                    target.write(chunk)
            target.seek(0)
            yield target
