"""Run with python -m src.channels.feishu. No inbound HTTP port is opened."""

import argparse
import asyncio
import json
import logging
import os
import threading
import time

from dotenv import dotenv_values

from src.config import ROOT, get_settings
from src.storage import Store
from .engine import Engine
from .protocol import ChannelConfig, normalize
from .state import key
from .transport import Transport


def options():
    values = {**dotenv_values(ROOT / ".env.feishu"), **os.environ}

    def names(name):
        return frozenset(
            x.strip() for x in (values.get(name) or "").split(",") if x.strip()
        )

    def on(name, default):
        return str(values.get(name, default)).lower() in {"true", "yes", "1"}

    cfg = ChannelConfig(
        values.get("FEISHU_APP_ID", ""),
        names("FEISHU_ALLOWED_TENANT_KEYS"),
        names("FEISHU_ALLOWED_CHAT_IDS"),
        values.get("WORKBENCH_PUBLIC_BASE_URL", ""),
        on("FEISHU_ATTACHMENTS_ENABLED", "true"),
        on("FEISHU_LINKS_ONLY", "false"),
    )
    return on("FEISHU_ENABLED", "false"), cfg, values.get("FEISHU_APP_SECRET", "")


def sdk_handler(book, config, bot_id):
    import lark_oapi as lark
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        P2CardActionTriggerResponse,
    )

    def receive(data):
        event = normalize(json.loads(lark.JSON.marshal(data)), config, bot_id)
        if event:
            book.receive(event)

    def action(data):
        receive(data)
        return P2CardActionTriggerResponse({})

    return (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(receive)
        .register_p2_card_action_trigger(action)
        .build()
    )


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check", action="store_true", help="核对本地前置配置，不连接飞书"
    )
    parser.add_argument(
        "--stop", action="store_true", help="请求当前应用的活动连接器正常停止"
    )
    args = parser.parse_args()
    enabled, config, secret = options()
    settings = get_settings()
    missing = [
        name
        for name, value in (
            ("FEISHU_ENABLED", enabled),
            ("FEISHU_APP_ID", config.app),
            ("FEISHU_APP_SECRET", secret),
            ("FEISHU_ALLOWED_TENANT_KEYS", config.tenants),
            ("PLATFORM_ENABLED", settings.platform_enabled),
            ("AUTO_SOURCE_ENABLED", settings.auto_source_enabled),
        )
        if not value
    ]
    if missing:
        print("飞书渠道未就绪，需要配置 " + ", ".join(missing))
        return 2
    import lark_oapi as lark
    from lark_oapi.ws import client as ws_module

    store = Store(settings)
    with store.platform.connection() as conn:
        conn.execute("SELECT path FROM ds_platform.records LIMIT 1")
    if args.check:
        print("飞书渠道本地配置已就绪。")
        return 0
    transport = Transport(config.app, secret)
    engine = Engine(store, config, transport)
    if args.stop:
        live = engine.book.get("channel", "instance", {})
        if live.get("run_id") and live.get("app") == config.app:
            engine.book.put("stop", config.app, {"run_id": live["run_id"]})
        return 0
    from uuid import uuid4

    run_id = uuid4().hex
    owner = store.platform.connect()
    owner.autocommit = True
    try:
        lock = int.from_bytes(
            bytes.fromhex(key("feishu-connector", config.app)[:16]), "big", signed=True
        )
        if not owner.execute("SELECT pg_try_advisory_lock(%s)", (lock,)).fetchone()[0]:
            print("同一应用的连接器已经在运行。")
            return 2
        bot = transport.bot_id()
        handler = sdk_handler(engine.book, config, bot)
        ws = lark.ws.Client(
            config.app, secret, event_handler=handler, log_level=lark.LogLevel.ERROR
        )

        def listen():
            asyncio.set_event_loop(ws_module.loop)
            try:
                ws.start()
            except Exception as error:
                logging.error("飞书长连接结束 (%s)", type(error).__name__)

        listener = threading.Thread(target=listen, name="feishu-ws", daemon=True)
        listener.start()
        last = 0
        while listener.is_alive():
            if time.monotonic() - last >= 5:
                owner.execute("SELECT 1")
                # SDK 1.7.3 exposes no initial-connected callback.
                if engine.book.get("stop", config.app, {}).get("run_id") == run_id:
                    return 0
                engine.book.heartbeat(
                    config.app, getattr(ws, "_conn", None) is not None, run_id
                )
                last = time.monotonic()
            engine.cycle()
            time.sleep(0.4)
        return 1
    finally:
        if "listener" in locals():
            engine.book.heartbeat(config.app, False)
        owner.close()
        transport.http.close()


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print("飞书连接器启动或运行失败：" + type(error).__name__)
        raise SystemExit(1)
