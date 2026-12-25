import pytest

from app.redact import redact


@pytest.mark.parametrize("text,secret", [
    ("DB_PASSWORD=hunter2", "hunter2"),
    ('{"api_key": "abc def"}', "abc def"),
    ("Authorization: Bearer abcdefgh12345", "abcdefgh12345"),
    ("mysql://app:p@ss@db:3306/x", "p@ss"),
    ("redis://:hunter2@cache:6379", "hunter2"),
    ("token eyJhbGci.eyJzdWIi.c2lnbmF0", "eyJhbGci"),
    ("user ali.khan@example.com logged in", "ali.khan"),
    ("msisdn +923001234567 failed", "3001234567"),
    ("msisdn 0300-1234567 failed", "1234567"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----", "MIIabc"),
    ("-----BEGIN PRIVATE KEY-----\nMIIcut", "MIIcut")])
def test_secrets_are_removed(text, secret):
    assert secret not in redact(text)


def test_ordinary_lines_are_unchanged():
    line = "2026-12-24 GET /health 200 in 12ms from 10.0.0.4:8080"
    assert redact(line) == line
