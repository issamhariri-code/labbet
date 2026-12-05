"""Shared single-attempt reads for audit pilots using the source's ordinary quota ledger."""
from datetime import datetime, timezone
import hashlib
import os
from uuid import uuid4

from api_client import retry_after
from api_contracts import ApiFailure, decode_json
from api_profiles import ProfileError
from api_transport import TransportError, TransportPolicy


def utc_now(client):
    return datetime.fromtimestamp(client.wall(), timezone.utc)


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _record_transport_failure(client, lease, error):
    status = error.status
    code = {401: "authentication", 403: "permission", 429: "quota"}.get(status, error.kind)
    transient = error.kind in ("network", "dns", "timeout", "truncated") or status in (408, 429, 500, 502, 503, 504)
    now = client.wall()
    try:
        wait = max(client.policy.base_delay, retry_after(error.retry_after, now)) if transient else 0
    except ApiFailure:
        code, wait = "retry_after_requires_review", 31536000
    client.state.failure(lease, now, category=code, retry_after_seconds=wait, transient=transient)
    raise ApiFailure(code, status=status) from None


def read_audit_response(client, profile, credential, *, origin, url, deadline, checked_at,
                        entry, parse, check_window=None, record_validated=None):
    """Read once after durable reservation. An optional window check returns the seconds left to send."""
    remaining = deadline - client.monotonic()
    if remaining <= 0:
        raise ApiFailure("deadline")
    lease = client.state.acquire(profile, str(uuid4()), client.wall(), lease_seconds=remaining + 5, cost=1)
    entry["credit_reserved"] = True
    try:
        client.credentials.assert_active(credential, client.wall())
        remaining = deadline - client.monotonic()
        if remaining <= 0:
            raise ApiFailure("deadline")
        started = checked_at
        if check_window is not None:
            started = utc_now(client)
            if started < checked_at:
                raise ApiFailure("clock_rollback")
            remaining = min(remaining, check_window(started))
            entry["started_utc"] = started.isoformat()
        entry["request_started"] = True
        response = client.transport(url, timeout=min(client.policy.socket_seconds, remaining),
                                    total_timeout=remaining, max_bytes=client.policy.max_bytes,
                                    policy=TransportPolicy(origin=origin))
        received = utc_now(client)
        entry.update(http_status=response.status, received_utc=received.isoformat())
        if response.status != 200:
            raise TransportError("http", status=response.status, retry_after=response.headers.get("retry-after"))
        entry["response_sha256"] = hashlib.sha256(response.body).hexdigest()
        document = decode_json(response.body, max_bytes=client.policy.max_bytes)
        try:
            value = parse(document, received)
        except ApiFailure as error:
            if error.code == "rate_limited":
                raise TransportError("http", status=429, retry_after=response.headers.get("retry-after")) from None
            raise
        profile.assert_ready(today=received.date(), expected_environment="production")
        client.credentials.assert_active(credential, client.wall())
        if received < started:
            raise ApiFailure("clock_rollback")
        if client.monotonic() >= deadline:
            raise ApiFailure("deadline")
        if check_window is not None:
            check_window(received)
        if record_validated is not None:
            record_validated(document)
        client.state.finish_historical_read(lease, client.wall(), accepted=True)
        return value
    except TransportError as error:
        _record_transport_failure(client, lease, error)
    except (ApiFailure, ProfileError):
        client.state.finish_historical_read(lease, client.wall(), accepted=False)
        raise
    except BaseException:
        client.state.release(lease, client.wall())
        raise
