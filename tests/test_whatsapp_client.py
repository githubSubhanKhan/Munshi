import asyncio
import json

import httpx
import pytest

from app.webhook.client import MAX_TEXT_CHARS, WhatsAppClient, WhatsAppSendError, split_text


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


def test_rejected_token_error_names_the_setting_and_where_to_make_a_new_one():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "The session has been invalidated", "code": 190}})

    with pytest.raises(WhatsAppSendError) as error:
        asyncio.run(make_client(handler).send_text("923001234567", "Hello"))
    message = str(error.value)
    assert "WHATSAPP_TOKEN" in message
    assert "System users" in message
    assert "API Setup" not in message
    assert "session has been invalidated" in message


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


# Splitting long replies


def test_short_text_is_one_message():
    assert split_text("  Raita is Rs 80.\n") == ["Raita is Rs 80."]


def test_empty_text_is_no_message():
    assert split_text("  \n") == []


def test_long_text_breaks_at_blank_lines_first():
    text = "aaaa bbbb\ncccc\n\ndddd eeee"
    assert split_text(text, limit=16) == ["aaaa bbbb\ncccc", "dddd eeee"]


def test_long_text_without_blank_lines_breaks_at_line_ends():
    assert split_text("aaaa bbbb\ncccc dddd", limit=12) == ["aaaa bbbb", "cccc dddd"]


def test_long_line_breaks_at_spaces():
    assert split_text("aaaa bbbb cccc", limit=10) == ["aaaa bbbb", "cccc"]


def test_word_longer_than_the_limit_is_cut():
    assert split_text("x" * 25, limit=10) == ["x" * 10, "x" * 10, "x" * 5]


def test_every_part_fits_the_whatsapp_limit():
    text = "\n".join(f"• Dish number {n}: Rs {n * 10}" for n in range(1, 600))
    parts = split_text(text)
    assert len(parts) > 1
    assert all(len(part) <= MAX_TEXT_CHARS for part in parts)
    assert "\n".join(parts) == text
