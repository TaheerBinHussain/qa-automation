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


# ---- audit items 8 and 28: personal-data handling must not corrupt test data or identifiers ----
def test_pii_patterns_do_not_match_inside_identifiers():
    from app.core.redaction import redact_text

    uuid = "evidence 9f0c2a1e-7b3d-4c55-8e21-412345678901 attached"
    assert redact_text(uuid, pii=True) == uuid  # used to become ...-[REDACTED_PHONE]
    assert redact_text("img logo@2x.png and hero@3x.webp", pii=True) == "img logo@2x.png and hero@3x.webp"
    assert redact_text("trace a1b2-123-45-6789-ff", pii=True) == "trace a1b2-123-45-6789-ff"
    # Real personal data is still caught.
    out = redact_text("Call +1 555-123-4567 or mail Info@zahrun.com, SSN 123-45-6789.", pii=True)
    assert out == "Call [REDACTED_PHONE] or mail [REDACTED_EMAIL], SSN [REDACTED_SSN]."


def test_pseudonymizer_round_trip_keeps_real_values_for_tests():
    from app.core.redaction import Pseudonymizer

    p = Pseudonymizer()
    ctx = p.apply({"page": {"text": "Write to Info@zahrun.com or info@zahrun.com; call 555-123-4567. Info@zahrun.com"},
                   "links": ["mailto:Info@zahrun.com"]})
    assert ctx["page"]["text"] == "Write to [EMAIL_1] or [EMAIL_2]; call [PHONE_1]. [EMAIL_1]"
    assert ctx["links"] == ["mailto:[EMAIL_1]"]
    answer = {"steps": [{"action": "assert_attribute", "value": "href=mailto:[EMAIL_1]"},
                        {"action": "assert_text", "value": "[PHONE_1]"}, {"action": "assert_text", "value": "[EMAIL_9]"}]}
    restored = p.restore(answer)
    assert restored["steps"][0]["value"] == "href=mailto:Info@zahrun.com"  # TC-0190 had mailto:[REDACTED_EMAIL]
    assert restored["steps"][1]["value"] == "555-123-4567"
    assert restored["steps"][2]["value"] == "[EMAIL_9]"  # unknown tokens are left alone


def test_secrets_are_never_restorable():
    from app.core.redaction import Pseudonymizer, redact_obj

    p = Pseudonymizer()
    ctx = p.apply(redact_obj({"note": "password=hunter2 for qa@example.com"}))
    assert "hunter2" not in str(ctx) and "[EMAIL_1]" in ctx["note"]
    assert "hunter2" not in str(p.restore(ctx))


def test_report_redacts_pii_only_in_captured_content():
    from app.core.redaction import redact_obj

    data = {"steps": [{"value": "href=mailto:Info@zahrun.com"}], "test_data": {"email": "qa@example.com"},
            "evidence": [{"id": "9f0c2a1e-7b3d-4c55-8e21-412345678901"}],
            "failures": [{"actual": "Contact Info@zahrun.com", "console_errors": ["user jane@x.com not found"]}]}
    out = redact_obj(data, mask_keys=False, pii_keys=frozenset({"actual", "console_errors"}))
    assert out["steps"][0]["value"] == "href=mailto:Info@zahrun.com" and out["test_data"]["email"] == "qa@example.com"
    assert out["evidence"][0]["id"] == data["evidence"][0]["id"]
    assert out["failures"][0]["actual"] == "Contact [REDACTED_EMAIL]"
    assert out["failures"][0]["console_errors"] == ["user [REDACTED_EMAIL] not found"]


def test_bare_digit_runs_are_not_phone_numbers():
    from app.core.redaction import redact_text

    assert redact_text("ts=1791009529 id 4155550123", pii=True) == "ts=1791009529 id 4155550123"
    assert redact_text("(415) 555-0123", pii=True) == "[REDACTED_PHONE]"
