from __future__ import annotations

import secrets
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sprite_core.vault import (
    CLOUDFLARE_DEFAULT_MODEL,
    CLOUDFLARE_PRIVACY_NOTE,
    DpapiVault,
    build_cloudflare_base_url,
)
from sprite_models.openai_compat_adapter import OpenAICompatAdapter, _parse_retry_after


def test_cloudflare_url_validation_and_vault_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    acct = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    assert build_cloudflare_base_url(acct) == (
        f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/v1"
    )
    assert build_cloudflare_base_url("acct_id-123456") == (
        "https://api.cloudflare.com/client/v4/accounts/acct_id-123456/ai/v1"
    )
    for bad in ("", "short", "bad/slash/id", "acct with spaces", "../escape123456"):
        with pytest.raises(ValueError, match="Invalid Cloudflare"):
            build_cloudflare_base_url(bad)

    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    vault = DpapiVault(tmp_path / "vault")
    cf_tok = "cfut_" + secrets.token_hex(12)

    with patch("sprite_core.vault.os.name", "posix"):
        vault.set_secret("CLOUDFLARE_ACCOUNT_ID", acct)
        vault.set_secret("CLOUDFLARE_API_TOKEN", cf_tok)
        assert vault.cloudflare_base_url() == (
            f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/v1"
        )
        summary = {item["key_name"]: item for item in vault.status_summary()}
        assert summary["CLOUDFLARE_ACCOUNT_ID"]["configured"] is True
        assert summary["CLOUDFLARE_ACCOUNT_ID"]["source"] == "dpapi_vault"
        assert summary["CLOUDFLARE_ACCOUNT_ID"]["privacy_note"] == CLOUDFLARE_PRIVACY_NOTE
        assert summary["CLOUDFLARE_API_TOKEN"]["default_model"] == CLOUDFLARE_DEFAULT_MODEL
        assert cf_tok not in str(summary)

        svc = {item["key_name"]: item for item in vault.service_status_summary()}
        assert {"CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "TWRING_TOKEN"} == set(svc)

        vault.set_secret("CLOUDFLARE_ACCOUNT_ID", "invalid/account")
        assert vault.cloudflare_base_url() is None


@pytest.mark.asyncio
async def test_openai_compat_dynamic_base_url_429_cooldown_and_error_redaction() -> None:
    assert _parse_retry_after("2", 60.0) == 5.0
    assert _parse_retry_after("9999", 60.0) == 600.0
    assert _parse_retry_after("120", 60.0) == 120.0
    assert _parse_retry_after("not-a-number", 45.0) == 45.0

    current_url = ["https://api.cloudflare.com/client/v4/accounts/initial123456/ai/v1"]
    fake_tok = "cfut_" + secrets.token_hex(12)
    adapter = OpenAICompatAdapter(
        "",
        CLOUDFLARE_DEFAULT_MODEL,
        api_key_env="CLOUDFLARE_API_TOKEN",
        key_provider=lambda: fake_tok,
        base_url_provider=lambda: current_url[0],
        cooldown_seconds=60.0,
    )
    assert adapter.has_key() is True
    assert adapter.is_cooling() is False

    seen_urls: list[str] = []

    async def _post_ok(url: str, json: dict, headers: dict):
        seen_urls.append(url)
        r = MagicMock(status_code=200, headers={})
        r.raise_for_status = MagicMock()
        r.json.return_value = {"choices": [{"message": {"content": "cf ok"}}]}
        return r

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post = AsyncMock(side_effect=_post_ok)
    with patch("sprite_models.openai_compat_adapter.httpx.AsyncClient", return_value=mock_client):
        assert await adapter.generate([{"role": "user", "content": "hi"}]) == "cf ok"
        current_url[0] = "https://api.cloudflare.com/client/v4/accounts/updated123456/ai/v1"
        assert await adapter.generate([{"role": "user", "content": "hi again"}]) == "cf ok"
    assert "initial123456" in seen_urls[0]
    assert "updated123456" in seen_urls[1]

    # HTTP 429 arms cooldown circuit breaker and blocks next call immediately
    r_429 = MagicMock(status_code=429, headers={"retry-after": "30"})
    r_429.raise_for_status = MagicMock()
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=r_429)
    with patch("sprite_models.openai_compat_adapter.httpx.AsyncClient", return_value=mock_client):
        with pytest.raises(RuntimeError, match="provider_cooling_429"):
            await adapter.generate([{"role": "user", "content": "burst"}])
    assert adapter.is_cooling() is True
    assert (await adapter.health())["cooling"] is True
    with pytest.raises(RuntimeError, match="provider_cooling_429"):
        await adapter.generate([{"role": "user", "content": "should skip"}])

    # Reset cooldown and verify secret redaction on transport errors
    adapter._cooldown_until = 0.0
    mock_client.__aenter__.return_value.post = AsyncMock(
        side_effect=ConnectionError(f"auth failed with {fake_tok}")
    )
    with patch("sprite_models.openai_compat_adapter.httpx.AsyncClient", return_value=mock_client):
        with pytest.raises(RuntimeError) as exc_info:
            await adapter.generate([{"role": "user", "content": "hi"}])
    assert fake_tok not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)
