import asyncio
import json

import httpx
import pytest

from app.models.media import MediaDownloadError, MediaTooLargeError
from app.models.sending import MessageSendError
from app.webhook.client import MAX_TEXT_CHARS, WhatsAppClient, WhatsAppSendError, split_text


@pytest.fixture(autouse=True)
def no_wait_before_a_retry(monkeypatch):
    monkeypatch.setattr("app.webhook.client.SEND_RETRY_SECONDS", 0)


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


@pytest.mark.parametrize(
    "failure, calls", [(httpx.ConnectError("refused"), 2), (httpx.ConnectTimeout("slow"), 2), (httpx.ReadTimeout("slow"), 1)]
)
def test_only_a_message_that_never_left_is_sent_again(failure, calls):
    seen = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            raise failure
        return httpx.Response(200, json={"messages": [{"id": "wamid.OUT2"}]})

    send = make_client(handler).send_text("923001234567", "Hello")
    if calls == 2:
        assert asyncio.run(send) == "wamid.OUT2"
    else:
        # WhatsApp may have the message already, so sending it again could deliver it twice.
        with pytest.raises(WhatsAppSendError, match="Could not reach"):
            asyncio.run(send)
    assert len(seen) == calls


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


# Message templates (restaurant alerts)


def sent_ok(seen: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json={"messaging_product": "whatsapp", "messages": [{"id": "wamid.TPL1"}]})

    return handler


def test_send_template_posts_its_name_language_and_values_in_order():
    seen = {}
    message_id = asyncio.run(
        make_client(sent_ok(seen)).send_template("923331112222", "new_order_alert", "en", ["261220-K4QX", "Rs 1,780"])
    )
    assert message_id == "wamid.TPL1"
    assert str(seen["request"].url) == "https://graph.facebook.com/v27.0/123456/messages"
    assert seen["request"].headers["Authorization"] == "Bearer test-token"
    assert json.loads(seen["request"].content) == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "923331112222",
        "type": "template",
        "template": {
            "name": "new_order_alert",
            "language": {"code": "en"},
            "components": [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": "261220-K4QX"}, {"type": "text", "text": "Rs 1,780"}],
                }
            ],
        },
    }


def test_template_values_are_put_on_one_line_as_whatsapp_requires():
    seen = {}
    asyncio.run(make_client(sent_ok(seen)).send_template("923331112222", "t", "en", ["Ali\nKhan", "a\tb      c "]))
    parameters = json.loads(seen["request"].content)["template"]["components"][0]["parameters"]
    assert [value["text"] for value in parameters] == ["Ali Khan", "a b c"]


def test_template_without_values_has_no_body_component():
    seen = {}
    asyncio.run(make_client(sent_ok(seen)).send_template("923331112222", "hello_world", "en_US"))
    assert json.loads(seen["request"].content)["template"] == {"name": "hello_world", "language": {"code": "en_US"}}


def test_refused_template_says_which_template_was_sent():
    def handler(request):
        return httpx.Response(404, json={"error": {"code": 132001, "message": "Template name does not exist in the translation"}})

    with pytest.raises(WhatsAppSendError) as error:
        asyncio.run(make_client(handler).send_template("923331112222", "new_order_alert", "en", ["a", "b"]))
    message = str(error.value)
    assert "132001" in message
    assert "'new_order_alert' in language 'en' with 2 values" in message


def test_template_with_a_rejected_token_names_the_token_not_the_template():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "The session has been invalidated", "code": 190}})

    with pytest.raises(WhatsAppSendError) as error:
        asyncio.run(make_client(handler).send_template("923331112222", "new_order_alert", "en", ["a"]))
    assert "WHATSAPP_TOKEN" in str(error.value)
    assert "new_order_alert" not in str(error.value)


def test_send_error_is_a_message_send_error_for_code_outside_webhook():
    assert issubclass(WhatsAppSendError, MessageSendError)


# Downloading media (voice notes)

MEDIA_URL = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=MEDIA_ID&ext=1&hash=abc"
VOICE_BYTES = b"OggS" + b"\x00" * 2000


def media_api(
    details: dict | None = None,
    file_status: int = 200,
    content: bytes = VOICE_BYTES,
    details_status: int = 200,
    seen: list | None = None,
):
    """A fake Graph API: the media details at /v27.0/MEDIA_ID, and the file itself at MEDIA_URL."""
    details = details if details is not None else {
        "messaging_product": "whatsapp",
        "url": MEDIA_URL,
        "mime_type": "audio/ogg; codecs=opus",
        "sha256": "abc",
        "file_size": len(content),
        "id": "MEDIA_ID",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if str(request.url) == "https://graph.facebook.com/v27.0/MEDIA_ID":
            return httpx.Response(details_status, json=details)
        if str(request.url) == MEDIA_URL:
            return httpx.Response(file_status, content=content, headers={"content-type": "audio/ogg"})
        return httpx.Response(404, text=f"unexpected request {request.url}")

    return handler


def download(handler, max_bytes: int = 10_000, token: str = "test-token"):
    return asyncio.run(make_client(handler, token).download_media("MEDIA_ID", max_bytes))


def test_media_is_found_then_downloaded_with_the_token():
    seen: list[httpx.Request] = []
    media = download(media_api(seen=seen))
    assert media.content == VOICE_BYTES
    assert media.mime_type == "audio/ogg; codecs=opus"
    assert [(request.method, str(request.url)) for request in seen] == [
        ("GET", "https://graph.facebook.com/v27.0/MEDIA_ID"),
        ("GET", MEDIA_URL),
    ]
    assert all(request.headers["Authorization"] == "Bearer test-token" for request in seen)


def test_media_type_falls_back_to_the_downloads_content_type():
    details = {"url": MEDIA_URL, "id": "MEDIA_ID"}
    assert download(media_api(details)).mime_type == "audio/ogg"


def test_media_larger_than_allowed_is_not_downloaded():
    seen: list[httpx.Request] = []
    with pytest.raises(MediaTooLargeError, match="2,004 bytes"):
        download(media_api(seen=seen), max_bytes=1000)
    assert len(seen) == 1


def test_media_without_a_size_is_stopped_once_it_passes_the_limit():
    details = {"url": MEDIA_URL, "mime_type": "audio/ogg", "id": "MEDIA_ID"}
    with pytest.raises(MediaTooLargeError):
        download(media_api(details), max_bytes=1000)


def test_rejected_token_while_finding_media_names_the_setting():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Error validating access token", "code": 190}})

    with pytest.raises(MediaDownloadError, match="WHATSAPP_TOKEN") as error:
        download(handler)
    assert "Error validating access token" in str(error.value)


def test_unknown_media_id_is_a_download_error():
    with pytest.raises(MediaDownloadError, match="find the media file.*400"):
        download(media_api({"error": {"message": "Invalid media id"}}, details_status=400))


def test_failed_file_download_is_a_download_error():
    with pytest.raises(MediaDownloadError, match="download the media file.*404"):
        download(media_api(file_status=404, content=b"Not found"))


def test_media_details_without_a_link_are_a_download_error():
    with pytest.raises(MediaDownloadError, match="Unexpected WhatsApp media details"):
        download(media_api({"id": "MEDIA_ID"}))


def test_empty_file_is_a_download_error():
    with pytest.raises(MediaDownloadError, match="empty"):
        download(media_api(content=b""))


def test_network_failure_while_downloading_is_a_download_error():
    def handler(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(MediaDownloadError, match="Could not reach"):
        download(handler)


def test_missing_token_fails_without_calling_the_api():
    def handler(request):
        raise AssertionError("the API should not be called")

    with pytest.raises(MediaDownloadError, match="WHATSAPP_TOKEN is not set"):
        download(handler, token="")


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
