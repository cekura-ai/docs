"""Validate MCP credentials before exposing protocol responses or tool schemas."""

import httpx


class CredentialRejected(Exception):
    pass


class CredentialValidationUnavailable(Exception):
    pass


async def validate_credential(base_url: str, credential: str, credential_type: str) -> None:
    """Require a successful, data-free credential check from the configured API.

    Do not cache authorization: revoked keys and refreshed session tokens must
    be checked on the request that carries them. Tool calls still perform their
    own resource authorization afterwards.
    """
    if not base_url:
        raise CredentialValidationUnavailable()
    if not credential or not credential.strip():
        raise CredentialRejected()
    header = (
        {"Authorization": f"Bearer {credential}"}
        if credential_type == "bearer"
        else {"X-CEKURA-API-KEY": credential}
    )
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            # Only the status is needed. Never read a response containing data
            # or a proxy error page into the MCP process.
            async with client.stream(
                "GET", f"{base_url.rstrip('/')}/user/mcp/auth-check/", headers=header,
            ) as response:
                status = response.status_code
    except httpx.RequestError as exc:
        raise CredentialValidationUnavailable() from exc
    if status in (401, 403):
        raise CredentialRejected()
    if status != 204:
        # A missing endpoint, redirect or outage must not make schemas public.
        raise CredentialValidationUnavailable()
