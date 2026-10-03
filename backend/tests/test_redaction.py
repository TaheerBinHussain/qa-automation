from app.core.redaction import REDACTED, redact_obj, redact_text, secret_registry


def test_patterns_are_redacted():
    text = ("Authorization: Bearer abc.def-ghi password=hunter22 api_key: sk_live_1234567890abcdef "
            "https://bob:s3cret@example.com/x token=eyJhbGciOi.eyJzdWIiOiIx.c2lnbmF0dXJl")
    out = redact_text(text)
    for s in ("abc.def-ghi", "hunter22", "sk_live_1234567890abcdef", "s3cret", "eyJhbGciOi"):
        assert s not in out
    assert REDACTED in out


def test_registered_literal_secrets_are_scrubbed():
    secret_registry.register("VerySecretValue42")
    try:
        assert "VerySecretValue42" not in redact_text("login used VerySecretValue42 today")
    finally:
        secret_registry.unregister("VerySecretValue42")


def test_card_numbers_need_luhn_and_timestamps_survive():
    assert "4111111111111111" not in redact_text("card 4111111111111111")
    assert "1727430000123" in redact_text("ts=1727430000123")


def test_pii_redaction_is_opt_in():
    assert "jane@example.com" in redact_text("mail jane@example.com")
    assert "jane@example.com" not in redact_text("mail jane@example.com", pii=True)


def test_sensitive_keys_masked_and_key_masking_can_be_disabled():
    obj = {"password": "x" * 8, "nested": [{"cookie": "abc"}], "session": {"generated": 2}}
    red = redact_obj(obj)
    assert red["password"] == REDACTED and red["nested"][0]["cookie"] == REDACTED
    assert redact_obj(obj, mask_keys=False)["session"] == {"generated": 2}


def test_openai_and_google_keys_are_redacted():
    from app.core.redaction import redact_text

    for key in ("sk-proj-" + "A1b2C3d4" * 6, "sk-" + "Z9y8X7w6" * 5, "sk-svcacct-" + "abcDEF123_" * 4, "AIza" + "B" * 35):
        assert key not in redact_text(f"key={key} and Authorization {key}"), key
