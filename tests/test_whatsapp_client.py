import asyncio
import json

import httpx
import pytest

from app.webhook.client import WhatsAppClient, WhatsAppSendError


def make_client(handler, token: str = "test-token", phone_number_id: str = "123456") -> WhatsAppClient:
    return WhatsAppClient(token, phone_number_id, "v27.0", transport=httpx.MockTransport(handler))


def test_send_text_posts_expected_request_and_returns_message_id():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json={"messaging_product": "whatsapp", "messages": [{"id": "wamid.OUT1"}]})

    message_id = asyncio.run(make_client(handler).send_text("923001234567", "Hello"))

    assert message_id == "wamid.OUT1"
    request = seen["request"]
    assert request.method == "POST"
    assert str(request.url) == "https://graph.facebook.com/v27.0/123456/messages"
    assert request.headers["Authorization"] == "Bearer test-token"
    assert json.loads(request.content) == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "923001234567",
        "type": "text",
        "text": {"preview_url": False, "body": "Hello"},
    }


def test_expired_token_error_mentions_regenerating_it():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Session has expired", "code": 190}})

    with pytest.raises(WhatsAppSendError, match="WHATSAPP_TOKEN"):
        asyncio.run(make_client(handler).send_text("923001234567", "Hello"))


def test_api_error_includes_meta_error_text():
    def handler(request):
        return httpx.Response(400, json={"error": {"message": "Recipient phone number not in allowed list"}})

    with pytest.raises(WhatsAppSendError, match="not in allowed list"):
        asyncio.run(make_client(handler).send_text("923001234567", "Hello"))


def test_network_failure_raises_send_error():
    def handler(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(WhatsAppSendError, match="Could not reach"):
        asyncio.run(make_client(handler).send_text("923001234567", "Hello"))


def test_unexpected_success_body_raises_send_error():
    def handler(request):
        return httpx.Response(200, text="not json")

    with pytest.raises(WhatsAppSendError, match="Unexpected"):
        asyncio.run(make_client(handler).send_text("923001234567", "Hello"))


@pytest.mark.parametrize("token, phone_number_id", [("", "123456"), ("test-token", "")])
def test_missing_config_fails_without_calling_the_api(token, phone_number_id):
    def handler(request):
        raise AssertionError("the API should not be called")

    with pytest.raises(WhatsAppSendError, match="not set"):
        asyncio.run(make_client(handler, token, phone_number_id).send_text("923001234567", "Hello"))
