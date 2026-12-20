import hashlib
import hmac

import pytest

from app.webhook.parser import extract_failed_deliveries, extract_messages
from app.webhook.security import is_valid_signature
from tests.payloads import (
    PHONE_NUMBER_ID,
    SENDER,
    failed_status_payload,
    media_message,
    messages_payload,
    reaction_message,
    status_payload,
    text_message,
    voice_message,
)

# Payload parsing


def test_text_message_is_parsed():
    [message] = extract_messages(messages_payload(text_message("biryani kitne ki hai?"), name="Ali"))
    assert message.message_id == "wamid.TEST1"
    assert message.sender == SENDER
    assert message.sender_name == "Ali"
    assert message.message_type == "text"
    assert message.text == "biryani kitne ki hai?"
    assert message.timestamp == 1763700000


def test_voice_note_is_parsed_with_its_media_id():
    [message] = extract_messages(messages_payload(voice_message(media_id="1234567890")))
    assert message.message_type == "audio"
    assert message.text is None
    assert message.media_id == "1234567890"
    assert message.media_mime_type == "audio/ogg; codecs=opus"


def test_other_media_is_parsed_with_its_media_id_and_no_text():
    [message] = extract_messages(messages_payload(media_message("image")))
    assert message.message_type == "image"
    assert message.text is None
    assert message.media_id == "MEDIA_ID"


def test_text_and_reaction_have_no_media_id():
    messages = extract_messages(messages_payload(text_message(), reaction_message()))
    assert [message.media_id for message in messages] == [None, None]


def test_audio_message_without_its_media_part_is_still_parsed():
    raw = voice_message()
    del raw["audio"]
    [message] = extract_messages(messages_payload(raw))
    assert message.message_type == "audio"
    assert message.media_id is None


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


# Failed deliveries


def test_failed_delivery_is_read_with_whatsapps_reason():
    [failure] = extract_failed_deliveries(failed_status_payload("wamid.ALERT1", "923331112222"), PHONE_NUMBER_ID)
    assert failure.message_id == "wamid.ALERT1"
    assert failure.recipient == "923331112222"
    assert failure.errors == (
        "131047 Re-engagement message: Message failed to send because more than 24 hours have passed since the "
        "customer last replied to this number.",
    )


def test_failed_status_is_not_a_message():
    assert extract_messages(failed_status_payload(), PHONE_NUMBER_ID) == []


@pytest.mark.parametrize("status", ["sent", "delivered", "read"])
def test_other_statuses_are_not_failures(status):
    assert extract_failed_deliveries(status_payload(status), PHONE_NUMBER_ID) == []


def test_messages_are_not_failures():
    assert extract_failed_deliveries(messages_payload(text_message()), PHONE_NUMBER_ID) == []


def test_failure_without_details_keeps_its_code_and_title():
    payload = failed_status_payload(errors=[{"code": 131026, "title": "Message undeliverable"}])
    assert extract_failed_deliveries(payload)[0].errors == ("131026 Message undeliverable",)


def test_failure_without_errors_is_still_reported():
    [failure] = extract_failed_deliveries(failed_status_payload(errors=[]))
    assert failure.errors == ()


def test_failure_on_another_business_number_is_skipped():
    payload = failed_status_payload(phone_number_id="OTHER_NUMBER")
    assert extract_failed_deliveries(payload, PHONE_NUMBER_ID) == []


@pytest.mark.parametrize("payload", [None, [], {"entry": "x"}, {"entry": [{"changes": [{"value": {"statuses": "x"}}]}]}])
def test_failures_in_malformed_payloads_are_skipped(payload):
    assert extract_failed_deliveries(payload) == []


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
