"""Durable handoff between Feishu IM and the normal DS task/worker path."""

import asyncio
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
import time

from starlette.datastructures import UploadFile
from src.platform_api import task_sources_visible
from src.report_catalog import list_report_versions
from src.reporting import ReportService
from src.schemas import MessageRequest, TaskSpec
from src.services import Services
from src.source_selection import verify_bound
from src.storage import FILE_TYPES, StoreError
from .protocol import card
from .state import Journal, key


class DeliveryError(Exception):
    def __init__(self, code, *, temporary=False, retry_after=0):
        super().__init__(str(code))
        self.code = str(code)
        self.temporary = temporary
        self.retry_after = retry_after


class Engine:
    def __init__(self, store, config, transport):
        self.store = store
        self.book = Journal(store)
        self.services = Services(store)
        self.config = config
        self.transport = transport

    def allowed(self, e):
        return (
            e["app"] == self.config.app
            and e["tenant"] in self.config.tenants
            and (not e["group"] or e["chat"] in self.config.groups)
        )

    def session(self, e):
        context = key(e["binding_id"], e["chat"], e["thread"])
        current = self.book.get("conversation", context, {})
        if e["kind"] == "new" or not current:
            current = {
                "session": self.store.new_session(private_channel="feishu")[
                    "session_id"
                ]
            }
            self.book.put("conversation", context, current)
        self.store.get_session(current["session"])
        return current["session"]

    def reference(self, e):
        if not e["parent"]:
            return {}
        ref = self.book.get("message", key(e["app"], e["tenant"], e["parent"]), {})
        if (
            not ref
            or ref.get("binding_id") != e["binding_id"]
            or (
                e["group"]
                and (ref["chat"] != e["chat"] or ref["thread"] != e["thread"])
            )
        ):
            raise StoreError(
                "请引用自己在当前对话收到的机器人回复。", 409, "invalid_reference"
            )
        self.store.get_session(ref["session"])
        return ref

    def remember(self, e, mid, artifact=None):
        if not mid or not e.get("session"):
            return
        self.book.put(
            "message",
            key(e["app"], e["tenant"], mid),
            dict(
                binding_id=e["binding_id"],
                chat=e["chat"],
                thread=e["thread"],
                session=e["session"],
                task=e.get("task"),
                artifact=artifact,
            ),
        )

    def task(self, tid):
        task = self.store.get_task(tid)
        if not task_sources_visible(task):
            raise StoreError("数据来源授权已变化。", 403)
        verify_bound(self.store, TaskSpec.model_validate(task["spec"]))
        return task

    def command(self, e, upload):
        ref = self.reference(e) if e["kind"] != "new" else {}
        e["session"] = ref.get("session") or self.session(e)
        sid = e["session"]
        if e["kind"] == "file":
            if upload is None:
                raise StoreError("请从工作台上传此文件。", 422, "unsupported_file")
            asyncio.run(
                self.services.upload(sid, [UploadFile(upload, filename=e["filename"])])
            )
            self.book.stage(e, "notice", text="文件已加入本次飞书会话，可以继续提问。")
        elif e["kind"] == "new":
            self.book.stage(e, "notice", text="已开启新的飞书对话。")
        else:
            task_id = ref.get("task")
            question = e.get("text", "")
            params = {}
            if e["kind"] == "action":
                action = self.book.get("action", e["action"], {})
                if (
                    action.get("binding_id") != e["binding_id"]
                    or action.get("task") != task_id
                    or action.get("expires", 0) < time.time()
                ):
                    raise StoreError(
                        "操作已过期，请重新打开对应任务。", 409, "invalid_reference"
                    )
                question = action["question"]
                params["source_choice_id"] = action["choice"]
            pending = self.book.get("waiting", sid, {}).get("tasks", [])
            if not task_id and e["kind"] == "question" and pending:
                if len(pending) > 1:
                    raise StoreError(
                        "有多项待澄清的任务，请引用对应的澄清卡片。",
                        409,
                        "invalid_reference",
                    )
                task_id = pending[0]
            if question in {"取消任务", "重新运行"}:
                if not task_id:
                    raise StoreError(
                        "请引用需要取消或重新运行的任务回复。", 409, "invalid_reference"
                    )
                self.task(task_id)
                if question == "取消任务":
                    self.services.cancel(task_id)
                    self.book.stage(e, "notice", text="已提交取消请求。")
                    return
                task = self.services.retry(task_id, "feishu-" + e["id"])
                e["task"] = task["task_id"]
                self.remember(e, e["message"])
                return
            previous_task = self.task(task_id) if task_id else {}
            if previous_task.get("status") == "waiting_user":
                params["reply_to_task_id"] = task_id
                self.book.put(
                    "waiting",
                    sid,
                    {"tasks": [tid for tid in pending if tid != task_id]},
                )
            elif ref.get("artifact"):
                params["base_report_id"] = ref["artifact"]
            elif e["kind"] == "action":
                raise StoreError(
                    "该澄清已结束，请引用最新的任务卡片。", 409, "invalid_reference"
                )
            else:
                from src.source_report import refers_to_latest_report

                if not ref and refers_to_latest_report(question):
                    versions = list_report_versions(
                        self.store, sid, self.store.list_tasks(session_id=sid)
                    )
                    originals = [v for v in versions if not v.get("revision_of")]
                    if len(originals) > 1:
                        labels = "、".join(
                            "V" + str(v["number"]) for v in originals[:4]
                        )
                        raise StoreError(
                            "本会话有多份报告（"
                            + labels
                            + "），请引用要修改的报告卡片或附件。",
                            409,
                            "invalid_reference",
                        )
            task = self.services.submit(
                sid,
                MessageRequest(content=question, source_mode="auto", **params),
                key="feishu-" + e["id"],
            )
            e["task"] = task["task_id"]
            if e["group"]:
                self.book.stage(
                    e,
                    "receipt",
                    destination="group",
                    text="已受理，请在机器人单聊查看结果。",
                )
        if e["kind"] != "action":
            self.remember(e, e["message"])

    def dispatch(self, raw):
        e = dict(raw)
        if not self.allowed(e):
            self.finish_in(e, "revoked")
            return
        try:
            if e["kind"] == "bind":
                with self.store.lock:
                    self.book.stage(e, "notice", text=self.book.claim(e))
                    self.finish_in(e)
                return
            with self.book.authorized(e):
                if e["kind"] == "unsupported":
                    raise StoreError(
                        "请发送文本问题或支持的文件。", 422, "unsupported_file"
                    )
                file = nullcontext(None)
                if e["kind"] == "file":
                    if (
                        not self.config.attachments
                        or Path(e["filename"]).suffix.lower() not in FILE_TYPES
                    ):
                        raise StoreError(
                            "请通过工作台上传 CSV、Excel 或 HTML。",
                            422,
                            "unsupported_file",
                        )
                    file = self.transport.download(
                        e["message"],
                        e["file_key"],
                        min(100_000_000, self.store.settings.max_upload_bytes),
                    )
                with file as data, self.store.lock:
                    self.command(e, data)
                    self.finish_in(e, "watch" if e.get("task") else "done")
        except StoreError as err:
            with self.store.lock:
                if err.code in {
                    "unsupported_file",
                    "invalid_reference",
                    "binding_required",
                    "source_not_granted",
                }:
                    notice = str(err)
                else:
                    notice = (
                        "当前请求无法执行，请检查可用资料、账号权限或在工作台查看任务。"
                    )
                self.book.stage(e, "notice", text=notice)
                self.finish_in(e)
        except Exception as exc:
            self.retry("in", raw, exc)

    def finish_in(self, e, state="done"):
        for name in ("text", "code_digest", "file_key", "filename"):
            e.pop(name, None)
        e.update(state=state, next_at=0)
        self.book.put("in", e["id"], e)

    def watch(self, e):
        try:
            with self.book.authorized(e), self.store.lock:
                task = self.task(e["task"])
                status = task["status"]
                if status in {"running", "queued"}:
                    stage = task.get("stage") or status
                    if (
                        time.time() - e["received"] >= 3
                        and e.get("stage") != stage
                        and time.time() - e.get("progress_at", 0) >= 5
                    ):
                        e.update(stage=stage, progress_at=time.time())
                        self.book.stage(e, "progress-" + key(stage)[:12], progress=True)
                    e["next_at"] = time.time() + 1
                    self.book.put("in", e["id"], e)
                    return
                self.book.stage(e, "final")
                if status == "waiting_user":
                    pending = self.book.get("waiting", e["session"], {}).get(
                        "tasks", []
                    )
                    self.book.put(
                        "waiting",
                        e["session"],
                        {"tasks": list(dict.fromkeys([*pending, e["task"]]))},
                    )
                if status == "succeeded":
                    for artifact in (task.get("result") or {}).get("report_ids", []):
                        self.book.stage(e, "report-" + artifact, artifact=artifact)
                self.finish_in(e)
        except StoreError:
            self.finish_in(e)
        except Exception as exc:
            self.retry("in", e, exc)

    def reports(self, e, task):
        versions = list_report_versions(
            self.store, e["session"], self.store.list_tasks(session_id=e["session"])
        )
        return [v for v in versions if v["task_id"] == task["task_id"]]

    def content(self, e, out):
        task = self.task(e["task"])
        link = self.config.link(e["session"])
        if out.get("progress"):
            if task["status"] not in {"running", "queued"}:
                return None
            stage = task.get("stage")
            return "interactive", card(
                "DS Studio · 处理中",
                {
                    "queued": "任务已排队。",
                    "report": "正在生成报告。",
                    "analysis": "正在分析数据。",
                }.get(stage, "任务正在处理，可稍后查看此卡片。"),
                link=link,
            )
        if out.get("artifact"):
            aid = out["artifact"]
            result = task.get("result") or {}
            if task["status"] != "succeeded" or aid not in result.get("report_ids", []):
                raise StoreError("报告未交付。", 409)
            obj = self.store.get_artifact(aid)
            if obj.task_id != e["task"] or obj.kind != "report":
                raise StoreError("报告归属不匹配。", 403)
            ReportService(self.store).read_report(
                TaskSpec.model_validate(task["spec"]), aid
            )
            path = self.store.resolve_artifact(aid)
            if (
                not self.config.links_only
                and not out.get("link_fallback")
                and 0 < path.stat().st_size <= 30_000_000
            ):
                file_key = out.get("file_key")
                if not file_key:
                    file_key = self.transport.upload(path, obj.name)
                    out["file_key"] = file_key
                    self.book.put("out", out["id"], out)
                return "file", {"file_key": file_key}
            versions = self.reports(e, task)
            number = next(
                (
                    v["number"]
                    for v in versions
                    if any(a["artifact_id"] == aid for a in v["artifacts"])
                ),
                None,
            )
            session = self.store.get_session(e["session"])
            return "interactive", card(
                "报告已保存",
                f"请在工作台打开「{session['title'][:120]}」的版本 {number or '—'}。",
                link=self.config.link(e["session"], aid),
            )
        result = task.get("result") or {}
        answer = task.get("final_response") or result.get("final_response") or ""
        status = task["status"]
        title = {
            "succeeded": "分析完成",
            "waiting_user": "需要补充信息",
            "cancelled": "任务已取消",
            "interrupted": "任务已中断",
            "failed": "分析失败",
        }.get(status, "任务状态")
        if status not in {"succeeded", "waiting_user"}:
            answer = "可在工作台查看本次任务记录。"
        if len(answer) > 2200:
            answer = answer[:2150] + "…\n完整回答已保存在本次工作台对话。"
        versions = self.reports(e, task) if result.get("report_ids") else []
        if versions:
            title = "报告已生成"
            version = versions[0]
            answer = f"版本 {version['number']} · {version['title'][:120]}\n" + answer
            out["reference_artifact"] = version["artifacts"][0]["artifact_id"]
            link = self.config.link(e["session"], out["reference_artifact"])
        buttons = []
        for choice in (
            (task.get("source_resolution") or {}).get("choices", [])[:3]
            if status == "waiting_user"
            else []
        ):
            token = key(out["id"], choice["id"])[:32]
            self.book.put(
                "action",
                token,
                dict(
                    binding_id=e["binding_id"],
                    task=e["task"],
                    choice=choice["id"],
                    question=choice["label"],
                    expires=time.time() + 86400,
                ),
            )
            buttons.append((choice["label"], token))
        return "interactive", card(title, answer or title, buttons, link)

    def deliver(self, out):
        e = self.book.get("in", out["incoming"])
        notice = out.get("text")
        if not self.allowed(e):
            out["state"] = "revoked"
            self.book.put("out", out["id"], out)
            return
        try:
            # An unknown network outcome is retried only within Feishu's UUID window.
            if out.get("attempted") and time.time() - out["attempted"] >= 3500:
                out["state"] = "review"
                self.book.put("out", out["id"], out)
                return
            if not notice:
                with self.book.authorized(e):
                    payload = self.content(e, out)
            else:
                payload = "text", {"text": notice}
            if not payload:
                out["state"] = "done"
                self.book.put("out", out["id"], out)
                return
            kind, body = payload
            if out.get("plain") and kind == "interactive":
                kind, body = (
                    "text",
                    {
                        "text": body["header"]["title"]["content"]
                        + "\n"
                        + body["elements"][0]["text"]["content"]
                    },
                )
            out.setdefault("attempted", time.time())
            self.book.put("out", out["id"], out)
            dst = out["destination"]
            direct = e["kind"] == "action" or (e["group"] and dst == "private")
            prior = (
                e.get("card")
                if kind == "interactive" and not out.get("artifact")
                else None
            )
            if not notice:
                with self.book.authorized(e):
                    self.task(e["task"])
            if prior:
                self.transport.update(prior, body)
                mid = prior
            else:
                mid = self.transport.send(
                    e["sender"] if direct else e["message"],
                    direct,
                    kind,
                    body,
                    out["id"],
                )
            with self.store.lock:
                current = self.book.get("in", e["id"])
                if not notice and kind == "interactive" and not out.get("artifact"):
                    current["card"] = mid
                    self.book.put("in", e["id"], current)
                if not notice or dst == "group":
                    self.remember(
                        e, mid, out.get("artifact") or out.get("reference_artifact")
                    )
                out.update(state="done", message_id=mid)
                if out["purpose"] == "final":
                    task = self.store.get_task(e["task"])

                    def timestamp(name):
                        value = task.get(name)
                        return (
                            datetime.fromisoformat(value).timestamp() if value else None
                        )

                    marks = [
                        e["received"],
                        timestamp("created_at"),
                        timestamp("started_at"),
                        timestamp("finished_at"),
                        time.time(),
                    ]
                    phases = ("submit", "queue", "execute", "deliver")
                    out["elapsed_ms"] = {
                        phase: round(max(0, end - start) * 1000)
                        for phase, start, end in zip(phases, marks, marks[1:])
                        if start is not None and end is not None
                    }
                self.book.put("out", out["id"], out)
        except StoreError:
            out["state"] = "revoked"
            self.book.put("out", out["id"], out)
        except DeliveryError as exc:
            if (
                not exc.temporary
                and out.get("artifact")
                and not out.get("link_fallback")
            ):
                out.update(link_fallback=True, next_at=0)
                self.book.put("out", out["id"], out)
            elif (
                not exc.temporary
                and not notice
                and not out.get("plain")
                and not out.get("artifact")
            ):
                out.update(plain=True, next_at=0)
                self.book.put("out", out["id"], out)
            else:
                self.retry("out", out, exc)
        except Exception as exc:
            self.retry("out", out, exc)

    def retry(self, queue, item, exc):
        item["attempts"] = item.get("attempts", 0) + 1
        item["error"] = (
            exc.code if isinstance(exc, DeliveryError) else type(exc).__name__
        )
        if (
            item["attempts"] >= 8
            or isinstance(exc, DeliveryError)
            and not exc.temporary
        ):
            item["state"] = "review"
        delay = max(min(2 ** item["attempts"], 120), getattr(exc, "retry_after", 0))
        item["next_at"] = time.time() + delay
        self.book.put(queue, item["id"], item)

    def cycle(self):
        for event in self.book.pending("in", self.config.app, ["new"]):
            if self.book.has_earlier(event):
                event["next_at"] = time.time() + 1
                self.book.put("in", event["id"], event)
            else:
                self.dispatch(event)
        for event in self.book.pending("in", self.config.app, ["watch"]):
            self.watch(event)
        for out in self.book.pending("out", self.config.app, ["ready"]):
            self.deliver(out)
