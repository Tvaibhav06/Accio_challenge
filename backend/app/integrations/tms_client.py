from __future__ import annotations

import asyncio
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.logging import get_logger
from app.integrations.rate_limiter import PriorityLane, SharedPostgresRateLimiter

logger = get_logger("tms_client")

_SIX_DIGIT_PIN_RE = re.compile(r"^\d{6}$")


class TmsError(Exception):
    """Base error for TMS client operations."""


class MalformedPincodeError(TmsError):
    """Raised locally when a pincode does not match strict 6-digit syntax (saves TMS RPM)."""


class TmsCircuitOpenError(TmsError):
    """Raised when per-credential circuit breaker is open after sustained 5xx/transport failures."""


class TmsRateLimitError(TmsError):
    """Raised when 429 cooldown or local quota ceiling cannot be satisfied within budget."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TmsValidationError(TmsError):
    """Non-retryable 4xx TMS validation error (e.g., 422 NOT_SERVICEABLE, 400 BAD_REQUEST)."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(f"TMS HTTP {status_code} ({code}): {message}")
        self.status_code = status_code
        self.code = code


class TmsAmbiguousWriteError(TmsError):
    """
    Raised when a write POST fails with 5xx, timeout, or dropped connection after dispatch.
    Caller MUST reconcile via `GET /v1/shipments/{awb}` before retrying with the same Idempotency-Key.
    """

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    opened_until: float = 0.0


@dataclass(frozen=True)
class TmsWriteResponse:
    http_status: int
    body: dict[str, Any]


class TmsClient:
    """
    Resilient async HTTPX client for Dellivery TMS.

    - Coordinates quota across Web and Worker processes via `SharedPostgresRateLimiter`.
    - Retries read operations on 5xx/timeouts/429 with exponential backoff + full jitter.
    - Exposes single-attempt write execution so `tms_outbox` can perform lost-response
      reconciliation via `GET /v1/shipments/{awb}` between retries with an identical Idempotency-Key.
    - Never logs API keys, phone numbers, addresses, or payment links.
    """

    def __init__(
        self,
        *,
        base_url: str,
        rate_limiter: SharedPostgresRateLimiter,
        timeout_seconds: float = 10.0,
        circuit_failure_threshold: int = 6,
        circuit_cooldown_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._rate_limiter = rate_limiter
        self._timeout = timeout_seconds
        self._cb_threshold = circuit_failure_threshold
        self._cb_cooldown = circuit_cooldown_seconds
        self._circuits: dict[uuid.UUID, _CircuitState] = {}
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _check_circuit(self, credential_id: uuid.UUID) -> None:
        state = self._circuits.get(credential_id)
        if state and state.opened_until > time.monotonic():
            raise TmsCircuitOpenError(
                f"TMS circuit breaker open for credential={credential_id}"
            )

    def _record_success(self, credential_id: uuid.UUID) -> None:
        if credential_id in self._circuits:
            self._circuits[credential_id] = _CircuitState()

    def _record_failure(self, credential_id: uuid.UUID) -> None:
        state = self._circuits.setdefault(credential_id, _CircuitState())
        state.consecutive_failures += 1
        if state.consecutive_failures >= self._cb_threshold:
            state.opened_until = time.monotonic() + self._cb_cooldown

    def inspect_circuit(self, credential_id: uuid.UUID) -> dict[str, Any]:
        state = self._circuits.get(credential_id)
        now_m = time.monotonic()
        if state is None:
            return {
                "state": "closed",
                "consecutive_failures": 0,
                "failure_threshold": self._cb_threshold,
                "cooldown_remaining_seconds": 0.0,
            }
        is_open = state.opened_until > now_m
        return {
            "state": "open" if is_open else "closed",
            "consecutive_failures": state.consecutive_failures,
            "failure_threshold": self._cb_threshold,
            "cooldown_remaining_seconds": round(max(0.0, state.opened_until - now_m), 2),
        }

    @staticmethod
    def _parse_error_payload(resp: httpx.Response) -> tuple[str, str]:
        try:
            data = resp.json()
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                err = data["error"]
                return str(err.get("code", "TMS_ERROR")), str(err.get("message", resp.text[:200]))
            return "TMS_ERROR", str(data)[:200]
        except ValueError:
            return "TMS_ERROR", resp.text[:200]

    async def health(self) -> dict[str, Any]:
        resp = await self._client.get("/health")
        resp.raise_for_status()
        return resp.json()

    async def create_sandbox_tenant(self, name: str) -> dict[str, Any]:
        """Provision a fresh sandbox tenant. Caller must handle returned api_key securely without logging."""
        resp = await self._client.post("/v1/sandbox/tenants", json={"name": name})
        resp.raise_for_status()
        return resp.json()

    async def _read_with_retry(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        method: str,
        path: str,
        priority: PriorityLane,
        params: dict[str, Any] | None = None,
        max_attempts: int = 4,
        max_budget_seconds: float = 20.0,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        self._check_circuit(credential_id)
        deadline = time.monotonic() + max_budget_seconds

        for attempt in range(1, max_attempts + 1):
            remaining = max(0.2, deadline - time.monotonic())
            await self._rate_limiter.acquire(
                credential_id, priority=priority, max_wait_seconds=remaining
            )
            req_id = uuid.uuid4().hex[:12]
            started = time.monotonic()
            try:
                resp = await self._client.request(
                    method,
                    path,
                    params=params,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "X-Request-Id": req_id,
                    },
                )
            except httpx.HTTPError as exc:
                latency_ms = int((time.monotonic() - started) * 1000)
                self._record_failure(credential_id)
                logger.warning(
                    "tms_read_transport_error",
                    request_id=req_id,
                    tenant_id=str(tenant_id),
                    operation_id=operation_id,
                    endpoint=path,
                    retry_count=attempt - 1,
                    latency_ms=latency_ms,
                    outcome_state=type(exc).__name__,
                )
                if attempt >= max_attempts or time.monotonic() >= deadline:
                    raise TmsError(f"TMS transport failure on {path}: {type(exc).__name__}") from exc
                backoff = min(0.4 * (2 ** (attempt - 1)), 4.0) + random.uniform(0.05, 0.3)
                await asyncio.sleep(min(backoff, max(0.05, deadline - time.monotonic())))
                continue

            latency_ms = int((time.monotonic() - started) * 1000)
            logger.info(
                "tms_read_response",
                request_id=req_id,
                tenant_id=str(tenant_id),
                operation_id=operation_id,
                endpoint=path,
                http_status=resp.status_code,
                retry_count=attempt - 1,
                latency_ms=latency_ms,
                outcome_state="ok" if resp.status_code < 400 else "http_error",
            )

            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "5") or "5")
                await self._rate_limiter.record_retry_after(credential_id, retry_after)
                if attempt >= max_attempts or (time.monotonic() + retry_after) >= deadline:
                    raise TmsRateLimitError("TMS 429 rate limited", retry_after=retry_after)
                continue

            if 500 <= resp.status_code < 600:
                self._record_failure(credential_id)
                if attempt >= max_attempts or time.monotonic() >= deadline:
                    raise TmsError(f"TMS {resp.status_code} on {path} after {attempt} attempts")
                backoff = min(0.4 * (2 ** (attempt - 1)), 4.0) + random.uniform(0.05, 0.3)
                await asyncio.sleep(min(backoff, max(0.05, deadline - time.monotonic())))
                continue

            if 400 <= resp.status_code < 500:
                code, msg = self._parse_error_payload(resp)
                raise TmsValidationError(resp.status_code, code, msg)

            self._record_success(credential_id)
            return resp.json()

        raise TmsError(f"Exhausted attempts reading {path}")

    async def list_ndrs(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: str | None = None,
        priority: PriorityLane = "low",
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"awb": awb} if awb else {"status": status, "page": page, "per_page": per_page}
        return await self._read_with_retry(
            tenant_id=tenant_id,
            credential_id=credential_id,
            api_key=api_key,
            method="GET",
            path="/v1/ndr",
            params=params,
            priority=priority,
        )

    async def iter_all_open_ndrs(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        per_page: int = 50,
        max_pages: int | None = None,
        priority: PriorityLane = "low",
    ) -> list[dict[str, Any]]:
        """
        Paginate through GET /v1/ndr until `next_page is None` (or `max_pages` reached).
        Day 1 probe proved feed is not sorted chronologically, so early timestamp stops are NOT used.
        """
        collected: list[dict[str, Any]] = []
        page: int | None = 1
        pages_fetched = 0
        while page is not None:
            if max_pages is not None and pages_fetched >= max_pages:
                break
            envelope = await self.list_ndrs(
                tenant_id=tenant_id,
                credential_id=credential_id,
                api_key=api_key,
                status="open",
                page=page,
                per_page=per_page,
                priority=priority,
            )
            items = envelope.get("data") or []
            collected.extend(items)
            pages_fetched += 1
            page = envelope.get("next_page")
        return collected

    async def get_shipment(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        awb: str,
        priority: PriorityLane = "high",
        operation_id: str | None = None,
        max_budget_seconds: float = 15.0,
    ) -> dict[str, Any]:
        return await self._read_with_retry(
            tenant_id=tenant_id,
            credential_id=credential_id,
            api_key=api_key,
            method="GET",
            path=f"/v1/shipments/{awb}",
            priority=priority,
            operation_id=operation_id,
            max_budget_seconds=max_budget_seconds,
        )

    async def check_pincode(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        pincode: str,
        priority: PriorityLane = "high",
    ) -> dict[str, Any]:
        """Validate strict 6-digit syntax locally before calling TMS GET /v1/pincodes/{pincode}."""
        cleaned = pincode.strip()
        if not _SIX_DIGIT_PIN_RE.fullmatch(cleaned):
            raise MalformedPincodeError("Pincode must be exactly 6 digits.")
        return await self._read_with_retry(
            tenant_id=tenant_id,
            credential_id=credential_id,
            api_key=api_key,
            method="GET",
            path=f"/v1/pincodes/{cleaned}",
            priority=priority,
        )

    async def register_webhook(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        url: str,
    ) -> dict[str, Any]:
        await self._rate_limiter.acquire(credential_id, priority="high", max_wait_seconds=15.0)
        resp = await self._client.post(
            "/v1/webhooks",
            json={"url": url},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if resp.status_code >= 500:
            raise TmsError(f"TMS {resp.status_code} registering webhook")
        if resp.status_code >= 400:
            code, msg = self._parse_error_payload(resp)
            raise TmsValidationError(resp.status_code, code, msg)
        return resp.json()

    async def create_sandbox_ndr(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        reason_code: str,
        language: str,
        customer_name: str,
    ) -> dict[str, Any]:
        await self._rate_limiter.acquire(credential_id, priority="high", max_wait_seconds=15.0)
        resp = await self._client.post(
            "/v1/sandbox/ndr",
            json={"reason_code": reason_code, "language": language, "customer_name": customer_name},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if resp.status_code >= 500:
            raise TmsError(f"TMS {resp.status_code} creating sandbox NDR")
        if resp.status_code >= 400:
            code, msg = self._parse_error_payload(resp)
            raise TmsValidationError(resp.status_code, code, msg)
        return resp.json()

    async def execute_write_once(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        shipment_id: uuid.UUID,
        operation_id: uuid.UUID,
        awb: str,
        action_type: str,
        payload: dict[str, Any],
        idempotency_key: uuid.UUID,
        retry_count: int = 0,
        max_wait_seconds: float = 15.0,
    ) -> TmsWriteResponse:
        """
        Execute ONE POST attempt against TMS with stable Idempotency-Key.
        Does NOT auto-retry on 5xx/timeouts so caller can reconcile via GET first.
        """
        action_paths = {
            "reattempt": f"/v1/shipments/{awb}/reattempt",
            "address": f"/v1/shipments/{awb}/address",
            "payment_mode": f"/v1/shipments/{awb}/payment-mode",
            "rto": f"/v1/shipments/{awb}/rto",
            "opt_out": f"/v1/shipments/{awb}/opt-out",
        }
        path = action_paths.get(action_type)
        if not path:
            raise ValueError(f"Unsupported TMS action_type={action_type}")

        self._check_circuit(credential_id)
        await self._rate_limiter.acquire(
            credential_id, priority="high", max_wait_seconds=max_wait_seconds
        )

        req_id = uuid.uuid4().hex[:12]
        started = time.monotonic()
        try:
            resp = await self._client.post(
                path,
                json=payload,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Idempotency-Key": str(idempotency_key),
                    "X-Request-Id": req_id,
                },
            )
        except httpx.HTTPError as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            self._record_failure(credential_id)
            logger.warning(
                "tms_write_ambiguous_transport",
                request_id=req_id,
                tenant_id=str(tenant_id),
                shipment_id=str(shipment_id),
                operation_id=str(operation_id),
                endpoint=path,
                retry_count=retry_count,
                latency_ms=latency_ms,
                outcome_state=f"uncertain_{type(exc).__name__}",
            )
            raise TmsAmbiguousWriteError(f"Transport error during POST {path}: {type(exc).__name__}") from exc

        latency_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "tms_write_response",
            request_id=req_id,
            tenant_id=str(tenant_id),
            shipment_id=str(shipment_id),
            operation_id=str(operation_id),
            endpoint=path,
            http_status=resp.status_code,
            retry_count=retry_count,
            latency_ms=latency_ms,
            outcome_state="ok" if resp.status_code < 400 else f"http_{resp.status_code}",
        )

        if resp.status_code == 429:
            retry_after = float(resp.headers.get("Retry-After", "5") or "5")
            await self._rate_limiter.record_retry_after(credential_id, retry_after)
            raise TmsRateLimitError("TMS 429 rate limited during write", retry_after=retry_after)

        if 500 <= resp.status_code < 600:
            self._record_failure(credential_id)
            raise TmsAmbiguousWriteError(
                f"TMS HTTP {resp.status_code} on POST {path}",
                http_status=resp.status_code,
            )

        if 400 <= resp.status_code < 500:
            code, msg = self._parse_error_payload(resp)
            raise TmsValidationError(resp.status_code, code, msg)

        self._record_success(credential_id)
        try:
            body = resp.json()
        except ValueError:
            body = {}
        return TmsWriteResponse(http_status=resp.status_code, body=body)
