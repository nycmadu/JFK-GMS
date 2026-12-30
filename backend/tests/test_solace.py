"""SwimConsumer against a real Solace broker. Set SOLACE_TEST_HOST=tcp://localhost:55555 (and SEMP on
SOLACE_TEST_SEMP, admin/admin) to run; see docs/DEVELOPMENT.md."""

import asyncio
import os
import time

import httpx
import pytest

from app.config import FeedConfig, Settings
from app.ingest.solace_client import FeedStatus, SwimConsumer
from tests.test_parsers import SFDPS, TDES

HOST = os.environ.get("SOLACE_TEST_HOST")
SEMP = os.environ.get("SOLACE_TEST_SEMP", "http://localhost:8081") + "/SEMP/v2/config/msgVpns/default/queues"
pytestmark = pytest.mark.skipif(not HOST, reason="SOLACE_TEST_HOST not set")
QUEUE = "gms.test.OUT"


@pytest.fixture
def queue():
    auth = ("admin", "admin")
    httpx.delete(f"{SEMP}/{QUEUE}", auth=auth)
    httpx.post(SEMP, auth=auth, json={"queueName": QUEUE, "accessType": "non-exclusive", "permission": "consume",
                                      "ingressEnabled": True, "egressEnabled": True}).raise_for_status()
    httpx.post(f"{SEMP}/{QUEUE}/subscriptions", auth=auth, json={"subscriptionTopic": "gms/test"}).raise_for_status()
    yield auth
    httpx.delete(f"{SEMP}/{QUEUE}", auth=auth)


def publish(*bodies):
    from solace.messaging.messaging_service import MessagingService
    from solace.messaging.resources.topic import Topic
    svc = MessagingService.builder().from_properties({
        "solace.messaging.transport.host": HOST, "solace.messaging.service.vpn-name": "default",
        "solace.messaging.authentication.scheme.basic.username": "default",
        "solace.messaging.authentication.scheme.basic.password": "x"}).build()
    svc.connect()
    pub = svc.create_persistent_message_publisher_builder().build()
    pub.start()
    for b in bodies:
        pub.publish_await_acknowledgement(b, Topic.of("gms/test"), 5000)
    pub.terminate()
    svc.disconnect()


def consumer(name, sink):
    feed = FeedConfig(name=name, host=HOST, vpn="default", username="default", password="x", queue=QUEUE)
    c = SwimConsumer(feed, Settings(_env_file=None), FeedStatus(name, "swim"), sink, asyncio.get_running_loop())
    c.start()
    return c


async def until(cond, seconds=15):
    end = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.05)


async def test_messages_arrive_are_parsed_and_acknowledged(queue):
    got = []
    c = consumer("STDDS", got.extend)
    await until(lambda: c.status.state == "connected")
    await asyncio.to_thread(publish, TDES.format(gate="512"), bytearray(TDES.format(gate="514").encode()), "KJFK <broken")
    await until(lambda: c.status.messages == 3)
    await until(lambda: len(got) == 2)
    assert [u.gate for u in got] == ["512", "514"]
    assert c.status.errors == 1 and c.status.state == "connected"      # a bad message does not stop the feed
    c.stop()
    await asyncio.to_thread(c.join, 10)
    # Acknowledged: a new consumer on the same queue sees only what is published from now on.
    again = consumer("SFDPS", got.extend)
    await until(lambda: again.status.state == "connected")
    await asyncio.to_thread(publish, SFDPS.format(status="ACTIVE"))
    await until(lambda: len(got) == 3)
    assert got[-1].callsign == "BAW175" and again.status.messages == 1
    again.stop()
    await asyncio.to_thread(again.join, 10)


async def test_wrong_queue_reports_an_error_without_leaking_credentials():
    c = consumer("TFMS", lambda u: None)
    await until(lambda: c.status.state == "error")
    assert "default" not in (c.status.detail or "")
    c.stop()
    await asyncio.to_thread(c.join, 15)
