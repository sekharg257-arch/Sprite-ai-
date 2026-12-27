from sprite.security import luhn_valid, redact


def test_luhn_valid_card():
    assert luhn_valid("4111 1111 1111 1111")


def test_invalid_card_not_redacted():
    text, findings = redact("Order 1234 5678 9012 3456")
    assert "CARD" not in findings


def test_card_is_redacted():
    text, findings = redact("Pay with 4111 1111 1111 1111 please")
    assert "[REDACTED:CARD]" in text
    assert "CARD" in findings
    assert "4111" not in text


def test_otp_is_redacted():
    text, findings = redact("Your OTP is 482913, do not share it.")
    assert "[REDACTED:OTP]" in text
    assert "482913" not in text


def test_secret_assignment_redacted():
    text, findings = redact("api_key=sk-abcdefghijklmnopqrstuvwxyz123456")
    assert "[REDACTED:SECRET]" in text


def test_bearer_redacted():
    text, findings = redact("Authorization: Bearer abcdefghijklmnop.qrstuv")
    assert "[REDACTED:TOKEN]" in text
    assert "BEARER" in findings


def test_disabled_redaction_passthrough():
    text, findings = redact("4111 1111 1111 1111", enabled=False)
    assert text == "4111 1111 1111 1111"
    assert findings == []
