import hashlib
import hmac

import pytest

from app.webhook.parser import extract_messages
from app.webhook.security import is_valid_signature
from tests.payloads import PHONE_NUMBER_ID, SENDER, media_message, messages_payload, status_payload, text_message

# Payload parsing


def test_text_message_is_parsed():
    [message] = extract_messages(messages_payload(text_message("biryani kitne ki hai?"), name="Ali"))
    assert message.message_id == "wamid.TEST1"
    assert message.sender == SENDER
    assert message.sender_name == "Ali"
    assert message.message_type == "text"
    assert message.text == "biryani kitne ki hai?"
    assert message.timestamp == 1763700000


def test_non_text_message_is_parsed_without_text():
    [message] = extract_messages(messages_payload(media_message("audio")))
    assert message.message_type == "audio"
    assert message.text is None


def test_status_updates_produce_no_messages():
    assert extract_messages(status_payload("read")) == []


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "text",
        {},
        {"entry": "not a list"},
        {"entry": [{"changes": "not a list"}]},
        {"entry": [{"changes": [{"value": "not a dict"}]}]},
        {"entry": [{"changes": [{"value": {"messages": ["not a dict"]}}]}]},
    ],
)
def test_unexpected_shapes_produce_no_messages(payload):
    assert extract_messages(payload) == []


def test_malformed_message_is_skipped_and_valid_one_kept():
    broken = {"from": SENDER, "type": "text", "text": {"body": "no id"}, "timestamp": "1"}
    bad_timestamp = {**text_message(message_id="wamid.BADTS"), "timestamp": "yesterday"}
    text_without_body = {**text_message(message_id="wamid.NOBODY"), "text": {}}
    good = text_message("valid", message_id="wamid.GOOD")
    messages = extract_messages(messages_payload(broken, bad_timestamp, text_without_body, good))
    assert [m.message_id for m in messages] == ["wamid.GOOD"]


# Filtering by business number


def test_message_to_the_configured_number_is_kept():
    [message] = extract_messages(messages_payload(text_message()), PHONE_NUMBER_ID)
    assert message.message_id == "wamid.TEST1"


def test_message_to_another_business_number_is_skipped():
    payload = messages_payload(text_message(), phone_number_id="OTHER_NUMBER")
    assert extract_messages(payload, PHONE_NUMBER_ID) == []


def test_message_without_business_number_is_skipped_when_one_is_configured():
    payload = messages_payload(text_message())
    del payload["entry"][0]["changes"][0]["value"]["metadata"]
    assert extract_messages(payload, PHONE_NUMBER_ID) == []


def test_only_messages_to_the_configured_number_are_kept_from_a_mixed_event():
    ours = messages_payload(text_message("ours", message_id="wamid.OURS"))
    other = messages_payload(text_message("other", message_id="wamid.OTHER"), phone_number_id="OTHER_NUMBER")
    ours["entry"].extend(other["entry"])
    assert [m.message_id for m in extract_messages(ours, PHONE_NUMBER_ID)] == ["wamid.OURS"]


# Signature check


SECRET = "app-secret"
BODY = b'{"object":"whatsapp_business_account"}'


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_valid_signature_passes():
    assert is_valid_signature(BODY, sign(BODY), SECRET)


@pytest.mark.parametrize(
    "body, header, secret",
    [
        (BODY, sign(BODY, "other-secret"), SECRET),
        (BODY + b" ", sign(BODY), SECRET),
        (BODY, None, SECRET),
        (BODY, "", SECRET),
        (BODY, sign(BODY).removeprefix("sha256="), SECRET),
        (BODY, "sha256=é", SECRET),
        (BODY, sign(BODY, ""), ""),
    ],
    ids=["wrong secret", "tampered body", "no header", "empty header", "no prefix", "non ascii", "no secret set"],
)
def test_invalid_signature_fails(body, header, secret):
    assert not is_valid_signature(body, header, secret)
