import hashlib
import hmac
import json
import logging

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.agent.router import get_intent_router
from app.config import Settings, get_settings
from app.main import app
from app.models.order import Order, OrderLine, PlacedOrder, PlaceOutcome, PlaceResult
from app.models.reply import Reply
from app.notify.restaurant import get_restaurant_notifier
from app.session.store import InMemorySessionStore, SessionError, get_session_store
from app.webhook.client import MAX_TEXT_CHARS, WhatsAppSendError
from app.webhook.routes import CRASH_HANDOFF_REASON, SOMETHING_WENT_WRONG_REPLY, get_whatsapp_client
from tests.menu_samples import RAITA
from tests.payloads import (
    PHONE_NUMBER_ID,
    SENDER,
    failed_status_payload,
    media_message,
    messages_payload,
    reaction_message,
    status_payload,
    text_message,
)

APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"


class FakeWhatsAppClient:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    async def send_text(self, to: str, body: str) -> str:
        if self.fail:
            raise WhatsAppSendError("simulated failure")
        self.sent.append((to, body))
        return f"wamid.REPLY{len(self.sent)}"


class FakeAgent:
    """Stands in for the intent router: answers every message with a reply that names its text."""

    def __init__(
        self,
        reply_text: str | None = None,
        crash: bool = False,
        new_order: PlaceResult | None = None,
        handoff_reason: str | None = None,
        order_at_risk: bool = False,
    ) -> None:
        self.order_at_risk = order_at_risk
        self.reply_text = reply_text
        self.crash = crash
        self.new_order = new_order
        self.handoff_reason = handoff_reason
        self.messages = []

    async def reply_to(self, message):
        self.messages.append(message)
        if self.crash:
            raise RuntimeError("simulated bug")
        text = self.reply_text or f"reply to {message.message_type}: {message.text}"
        return Reply(
            text=text,
            new_order=self.new_order,
            handoff_reason=self.handoff_reason,
            order_at_risk=self.order_at_risk,
            customer_said=message.text,
        )


class FakeNotifier:
    """Records each order and handoff the restaurant is told about, and how many customer replies were
    sent by then."""

    def __init__(self, whatsapp: FakeWhatsAppClient) -> None:
        self.whatsapp = whatsapp
        self.orders: list[tuple[PlaceResult, int]] = []
        self.handoffs: list[tuple[str, str | None, str, str, int]] = []

    async def order_placed(self, result: PlaceResult) -> None:
        self.orders.append((result, len(self.whatsapp.sent)))

    async def customer_needs_help(self, phone: str, name: str | None, said: str, reason: str) -> None:
        self.handoffs.append((phone, name, said, reason, len(self.whatsapp.sent)))


def placed_order() -> PlaceResult:
    placed = PlacedOrder(
        order_id="261220-K4QX",
        placed_at=datetime(2026, 12, 20, 10, 42, tzinfo=UTC),
        customer_phone=SENDER,
        order=Order(lines=(OrderLine(item=RAITA, quantity=1),)),
    )
    return PlaceResult(outcome=PlaceOutcome.PLACED, order=placed)


class BrokenSessionStore(InMemorySessionStore):
    def __init__(self) -> None:
        super().__init__(ttl_seconds=60)

    async def is_repeat(self, message_id):
        raise SessionError("Redis error (ConnectionError): Connection refused")

    async def claim(self, key, seconds):
        raise SessionError("Redis error (ConnectionError): Connection refused")


def make_settings(**overrides) -> Settings:
    values = {
        "whatsapp_token": "test-token",
        "whatsapp_phone_number_id": PHONE_NUMBER_ID,
        "whatsapp_verify_token": VERIFY_TOKEN,
        "whatsapp_app_secret": APP_SECRET,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def whatsapp():
    return FakeWhatsAppClient()


@pytest.fixture
def settings():
    return make_settings()


@pytest.fixture
def agent():
    return FakeAgent()


@pytest.fixture
def notifier(whatsapp):
    return FakeNotifier(whatsapp)


@pytest.fixture
def client(whatsapp, settings, agent, notifier):
    sessions = InMemorySessionStore(ttl_seconds=60)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_whatsapp_client] = lambda: whatsapp
    app.dependency_overrides[get_session_store] = lambda: sessions
    app.dependency_overrides[get_intent_router] = lambda: agent
    app.dependency_overrides[get_restaurant_notifier] = lambda: notifier
    yield TestClient(app)
    app.dependency_overrides.clear()


def post_signed(client: TestClient, payload, secret: str = APP_SECRET):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhook",
        content=body,
        headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"},
    )


# Verification handshake (GET)


def test_verify_echoes_challenge_for_correct_token(client):
    response = client.get(
        "/webhook", params={"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "1158201444"}
    )
    assert response.status_code == 200
    assert response.text == "1158201444"
    assert response.headers["content-type"].startswith("text/plain")


def test_verify_rejects_wrong_token(client):
    response = client.get(
        "/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1158201444"}
    )
    assert response.status_code == 403


def test_verify_rejects_wrong_mode(client):
    response = client.get(
        "/webhook", params={"hub.mode": "unsubscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "1"}
    )
    assert response.status_code == 403


def test_verify_rejects_missing_params(client):
    assert client.get("/webhook").status_code == 403


def test_verify_rejects_everything_when_verify_token_not_configured(client, settings):
    settings.whatsapp_verify_token = ""
    response = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"})
    assert response.status_code == 403


# Incoming events (POST)


def test_text_message_gets_the_routers_reply(client, whatsapp, agent):
    response = post_signed(client, messages_payload(text_message("Assalam o Alaikum")))
    assert response.status_code == 200
    assert whatsapp.sent == [(SENDER, "reply to text: Assalam o Alaikum")]
    assert agent.messages[0].text == "Assalam o Alaikum"


def test_incoming_message_is_logged(client, caplog):
    with caplog.at_level(logging.INFO, logger="app.webhook.routes"):
        post_signed(client, messages_payload(text_message("menu please", message_id="wamid.LOG1")))
    assert "wamid.LOG1" in caplog.text
    assert "menu please" in caplog.text


def test_non_text_message_is_passed_to_the_router_too(client, whatsapp):
    response = post_signed(client, messages_payload(media_message("audio")))
    assert response.status_code == 200
    assert whatsapp.sent == [(SENDER, "reply to audio: None")]


def test_status_update_gets_no_reply(client, whatsapp):
    for status in ("sent", "delivered", "read"):
        assert post_signed(client, status_payload(status)).status_code == 200
    assert whatsapp.sent == []


def test_reaction_gets_no_reply(client, whatsapp):
    assert post_signed(client, messages_payload(reaction_message())).status_code == 200
    assert whatsapp.sent == []


def test_repeat_delivery_of_same_message_is_answered_once(client, whatsapp):
    payload = messages_payload(text_message(message_id="wamid.SAME"))
    assert post_signed(client, payload).status_code == 200
    assert post_signed(client, payload).status_code == 200
    assert len(whatsapp.sent) == 1


def test_message_is_still_answered_when_repeats_cannot_be_checked(client, whatsapp, caplog):
    app.dependency_overrides[get_session_store] = BrokenSessionStore
    payload = messages_payload(text_message("menu", message_id="wamid.NOREDIS"))
    assert post_signed(client, payload).status_code == 200
    assert len(whatsapp.sent) == 1
    assert "Connection refused" in caplog.text


def test_several_messages_in_one_event_each_get_a_reply(client, whatsapp):
    payload = messages_payload(text_message("one", message_id="wamid.A"), text_message("two", message_id="wamid.B"))
    post_signed(client, payload)
    assert len(whatsapp.sent) == 2
    assert "one" in whatsapp.sent[0][1] and "two" in whatsapp.sent[1][1]


def test_message_to_another_business_number_gets_no_reply(client, whatsapp, caplog):
    payload = messages_payload(text_message(message_id="wamid.ELSEWHERE"), phone_number_id="OTHER_NUMBER")
    with caplog.at_level(logging.INFO, logger="app.webhook.parser"):
        response = post_signed(client, payload)
    assert response.status_code == 200
    assert whatsapp.sent == []
    assert "another business number" in caplog.text


def test_crash_while_building_the_reply_is_logged_and_still_answered(client, whatsapp, caplog):
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(crash=True)
    with caplog.at_level(logging.ERROR, logger="app.webhook.routes"):
        response = post_signed(client, messages_payload(text_message(message_id="wamid.CRASH")))
    assert response.status_code == 200
    assert whatsapp.sent == [(SENDER, SOMETHING_WENT_WRONG_REPLY)]
    assert "simulated bug" in caplog.text
    assert "wamid.CRASH" in caplog.text


def test_long_reply_is_sent_as_several_messages(client, whatsapp):
    paragraph = "x" * (MAX_TEXT_CHARS // 2)
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(reply_text="\n\n".join([paragraph] * 3))
    post_signed(client, messages_payload(text_message(message_id="wamid.LONG")))
    assert [len(body) for _, body in whatsapp.sent] == [len(paragraph)] * 3


def test_failed_send_is_logged_and_still_acknowledged(client, caplog):
    app.dependency_overrides[get_whatsapp_client] = lambda: FakeWhatsAppClient(fail=True)
    with caplog.at_level(logging.ERROR, logger="app.webhook.routes"):
        response = post_signed(client, messages_payload(text_message(message_id="wamid.FAIL")))
    assert response.status_code == 200
    assert "simulated failure" in caplog.text


# Restaurant alerts


def test_placed_order_is_sent_to_the_restaurant_after_the_customers_reply(client, whatsapp, notifier):
    order = placed_order()
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(reply_text="Your order is confirmed!", new_order=order)
    post_signed(client, messages_payload(text_message("yes", message_id="wamid.YES")))
    assert whatsapp.sent == [(SENDER, "Your order is confirmed!")]
    assert notifier.orders == [(order, 1)]


def test_restaurant_is_told_even_when_the_customers_reply_cannot_be_sent(client, whatsapp, caplog):
    failing = FakeWhatsAppClient(fail=True)
    notifier = FakeNotifier(failing)
    order = placed_order()
    app.dependency_overrides[get_whatsapp_client] = lambda: failing
    app.dependency_overrides[get_restaurant_notifier] = lambda: notifier
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(new_order=order)
    with caplog.at_level(logging.ERROR, logger="app.webhook.routes"):
        post_signed(client, messages_payload(text_message("yes", message_id="wamid.YESFAIL")))
    assert "Could not reply to message wamid.YESFAIL" in caplog.text
    assert notifier.orders == [(order, 0)]


def test_reply_without_a_new_order_tells_the_restaurant_nothing(client, whatsapp, notifier):
    post_signed(client, messages_payload(text_message("menu")))
    assert len(whatsapp.sent) == 1
    assert notifier.orders == []


def test_crash_while_building_the_reply_places_no_order_but_asks_the_restaurant_to_contact_the_customer(client, notifier):
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(crash=True, new_order=placed_order())
    post_signed(client, messages_payload(text_message("1 raita", message_id="wamid.CRASH2")))
    assert notifier.orders == []
    assert notifier.handoffs == [(SENDER, "Ali", "1 raita", CRASH_HANDOFF_REASON, 1)]


# Customers passed to a person


def test_handoff_is_sent_to_the_restaurant_after_the_customers_reply(client, whatsapp, notifier):
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(reply_text="Our team will contact you.", handoff_reason="Complaint")
    post_signed(client, messages_payload(text_message("khana thanda tha")))
    assert whatsapp.sent == [(SENDER, "Our team will contact you.")]
    assert notifier.handoffs == [(SENDER, "Ali", "khana thanda tha", "Complaint", 1)]


def test_restaurant_is_told_about_the_same_customer_once_in_ten_minutes(client, notifier):
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(handoff_reason="Classifier was not sure")
    post_signed(client, messages_payload(text_message("asdf", message_id="wamid.H1")))
    post_signed(client, messages_payload(text_message("qwerty", message_id="wamid.H2")))
    post_signed(client, messages_payload(text_message("zxcv", message_id="wamid.H3", sender="923339998888")))
    assert [(phone, said) for phone, _, said, *_ in notifier.handoffs] == [(SENDER, "asdf"), ("923339998888", "zxcv")]


def test_confirmed_order_that_failed_is_told_even_right_after_another_alert(client, notifier):
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(handoff_reason="Classifier was not sure")
    post_signed(client, messages_payload(text_message("asdf", message_id="wamid.R1")))
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(handoff_reason="Confirmed order NOT placed", order_at_risk=True)
    post_signed(client, messages_payload(text_message("yes", message_id="wamid.R2")))
    assert [reason for *_, reason, _ in notifier.handoffs] == ["Classifier was not sure", "Confirmed order NOT placed"]


def test_skipped_handoff_alert_is_logged(client, caplog):
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(handoff_reason="Classifier was not sure")
    with caplog.at_level(logging.INFO, logger="app.webhook.routes"):
        post_signed(client, messages_payload(text_message("asdf", message_id="wamid.H4")))
        post_signed(client, messages_payload(text_message("qwerty", message_id="wamid.H5")))
    assert f"Handoff for {SENDER} not sent to the restaurant: it was told about this customer in the last 10 minutes" in caplog.text


def test_handoff_is_still_sent_when_the_session_store_is_down(client, notifier, caplog):
    app.dependency_overrides[get_session_store] = lambda: BrokenSessionStore()
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(handoff_reason="Classifier was not sure")
    with caplog.at_level(logging.WARNING, logger="app.webhook.routes"):
        post_signed(client, messages_payload(text_message("asdf", message_id="wamid.H6")))
    assert len(notifier.handoffs) == 1
    assert "sending it anyway" in caplog.text


def test_order_that_needs_a_person_gets_only_the_order_alert(client, notifier):
    order = placed_order()
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(new_order=order, handoff_reason="status still pending")
    post_signed(client, messages_payload(text_message("yes", message_id="wamid.YES2")))
    assert notifier.orders == [(order, 1)]
    assert notifier.handoffs == []


def test_reply_without_a_handoff_sends_no_handoff_alert(client, notifier):
    post_signed(client, messages_payload(text_message("menu")))
    assert notifier.handoffs == []


def test_handoff_for_a_message_without_words_names_its_kind(client, notifier):
    app.dependency_overrides[get_intent_router] = lambda: FakeAgent(handoff_reason="Voice note could not be listened to")
    post_signed(client, messages_payload(media_message("audio", message_id="wamid.AUDIO9")))
    assert notifier.handoffs[0][2] == "[audio message]"


def test_failed_delivery_is_logged_with_whatsapps_reason_and_gets_no_reply(client, whatsapp, agent, caplog):
    with caplog.at_level(logging.ERROR, logger="app.webhook.routes"):
        response = post_signed(client, failed_status_payload("wamid.ALERT1", "923331112222"))
    assert response.status_code == 200
    assert "WhatsApp could not deliver message wamid.ALERT1 to 923331112222" in caplog.text
    assert "more than 24 hours have passed" in caplog.text
    assert whatsapp.sent == [] and agent.messages == []


def test_failed_delivery_to_another_business_number_is_not_logged(client, caplog):
    with caplog.at_level(logging.ERROR, logger="app.webhook.routes"):
        post_signed(client, failed_status_payload(phone_number_id="OTHER_NUMBER"))
    assert "could not deliver" not in caplog.text


# Signature and body checks


def test_wrong_signature_is_rejected(client, whatsapp):
    response = post_signed(client, messages_payload(text_message()), secret="not-the-app-secret")
    assert response.status_code == 403
    assert whatsapp.sent == []


def test_missing_signature_is_rejected(client, whatsapp):
    response = client.post("/webhook", json=messages_payload(text_message()))
    assert response.status_code == 403
    assert whatsapp.sent == []


def test_everything_is_rejected_when_app_secret_not_configured(client, settings, whatsapp):
    settings.whatsapp_app_secret = ""
    response = post_signed(client, messages_payload(text_message()), secret="")
    assert response.status_code == 403
    assert whatsapp.sent == []


def test_signed_body_that_is_not_json_is_rejected(client):
    assert post_signed(client, b"not json").status_code == 400


def test_signed_json_of_unexpected_shape_is_acknowledged_without_reply(client, whatsapp):
    assert post_signed(client, {"unexpected": True}).status_code == 200
    assert whatsapp.sent == []
