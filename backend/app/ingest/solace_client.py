"""FAA SWIM (SCDS) over Solace: one durable-queue consumer per configured feed.

A Solace queue hands each message to exactly one consumer. Run a single live instance per
subscription; a second one silently splits the stream.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ..config import FeedConfig, Settings
from ..domain import utcnow
from .parsers import Update, parse_message

log = logging.getLogger(__name__)


@dataclass
class FeedStatus:
    name: str
    kind: str                       # "swim" | "supplemental" | "demo"
    state: str = "disabled"         # disabled | connecting | connected | error
    detail: str | None = None
    messages: int = 0
    updates: int = 0
    errors: int = 0
    last_message: datetime | None = None


class SwimConsumer(threading.Thread):
    """Runs the blocking Solace client off the event loop and hands parsed updates back to it."""

    def __init__(self, feed: FeedConfig, settings: Settings, status: FeedStatus,
                 sink: Callable[[list[Update]], None], loop: asyncio.AbstractEventLoop):
        super().__init__(name=f"swim-{feed.name}", daemon=True)
        self.feed, self.settings, self.status, self.sink, self.loop = feed, settings, status, sink, loop
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def handle(self, body: bytes | str) -> None:
        now = utcnow()
        self.status.messages += 1
        self.status.last_message = now
        try:
            updates = parse_message(self.feed.name, body, self.settings.airport, now)
        except Exception:
            # One malformed message must not stop the feed. Never log the body: it is flight data.
            self.status.errors += 1
            log.warning("%s: message could not be parsed", self.feed.name, exc_info=self.status.errors <= 5)
            return
        if updates:
            self.status.updates += len(updates)
            self.loop.call_soon_threadsafe(self.sink, updates)

    def run(self) -> None:
        delay = 5
        while not self._halt.is_set():
            self.status.state, self.status.detail = "connecting", None
            started = time.monotonic()
            try:
                self._session()
            except Exception as e:
                self.status.state = "error"
                self.status.detail = type(e).__name__      # broker text can echo the username
                log.error("%s: %s: %s", self.feed.name, type(e).__name__, e)
            if time.monotonic() - started > 120:
                delay = 5
            self._halt.wait(delay)
            delay = min(delay * 2, 120)

    def _session(self) -> None:
        from solace.messaging.config.missing_resources_creation_configuration import (
            MissingResourcesCreationStrategy,
        )
        from solace.messaging.config.retry_strategy import RetryStrategy
        from solace.messaging.config.transport_security_strategy import TLS
        from solace.messaging.messaging_service import MessagingService
        from solace.messaging.resources.queue import Queue

        f = self.feed
        builder = (
            MessagingService.builder()
            .from_properties({
                "solace.messaging.transport.host": f.host,
                "solace.messaging.service.vpn-name": f.vpn,
                "solace.messaging.authentication.scheme.basic.username": f.username,
                "solace.messaging.authentication.scheme.basic.password": f.password.get_secret_value(),
            })
            .with_reconnection_retry_strategy(RetryStrategy.parametrized_retry(20, 5000))
        )
        if f.host.startswith("tcps"):
            tls = TLS.create()
            builder = builder.with_transport_security_strategy(
                tls.with_certificate_validation(False, True, self.settings.swim_trust_store_dir)
                if self.settings.swim_tls_validate else tls.without_certificate_validation()
            ).with_message_compression(1)    # SCDS delivers compressed
        service = builder.build()
        service.connect()
        receiver = None
        try:
            receiver = (
                service.create_persistent_message_receiver_builder()
                .with_missing_resources_creation_strategy(MissingResourcesCreationStrategy.DO_NOT_CREATE)
                .build(Queue.durable_non_exclusive_queue(f.queue))
            )
            receiver.start()
            self.status.state = "connected"
            log.info("%s: connected", f.name)
            while not self._halt.is_set():
                msg = receiver.receive_message(timeout=1000)
                if msg is None:
                    if not service.is_connected:
                        raise ConnectionError("session lost")
                    continue
                # String first: the bytes accessor returns a text message with its Solace type header still on.
                body = msg.get_payload_as_string() or msg.get_payload_as_bytes()
                if body:
                    self.handle(bytes(body) if isinstance(body, bytearray) else body)
                receiver.ack(msg)
        finally:
            if receiver is not None:
                receiver.terminate(grace_period=600)
            service.disconnect()
