#!/usr/bin/env python3
"""
Day 1 live probe script for the Dellivery TMS Sandbox API.

Provisions fresh ephemeral sandbox tenant(s), probes every documented endpoint,
pagination/ordering behavior, rate-limit headers & 429 Retry-After, Idempotency-Key
replay behavior, webhook registration, prepaid response payload, and pre/post GET
diffs for lost-response reconciliation.

NEVER logs API keys, phone numbers, or customer addresses.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import time
import uuid
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

DEFAULT_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
IST = ZoneInfo("Asia/Kolkata")

SECRET_KEY_NAMES = {
    "api_key",
    "key",
    "token",
    "secret",
    "authorization",
    "webhook_secret",
    "signing_secret",
}
PHONE_KEY_NAMES = {"phone", "mobile", "customer_phone", "contact_number"}
ADDRESS_KEY_NAMES = {"address", "line1", "line2", "landmark", "street"}


def mask_url_keep_shape(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return "<STRING_URL>"
    path_parts = [p for p in parsed.path.split("/") if p]
    if len(path_parts) > 1:
        masked_path = "/" + "/".join(path_parts[:-1] + ["<REDACTED_TOKEN>"])
    elif len(path_parts) == 1:
        masked_path = "/<REDACTED_TOKEN>"
    else:
        masked_path = ""
    return f"{parsed.scheme}://{parsed.netloc}{masked_path}"


def redact_value(key: str | None, value: Any) -> Any:
    k = (key or "").lower()
    if isinstance(value, dict):
        return {str(sub_k): redact_value(str(sub_k), sub_v) for sub_k, sub_v in value.items()}
    if isinstance(value, list):
        return [redact_value(key, item) for item in value]
    if isinstance(value, str):
        if k in SECRET_KEY_NAMES or re.match(r"^(sk_|pk_|dlv_|Bearer\s+)", value, re.I):
            return f"<REDACTED_SECRET len={len(value)}>"
        if k in PHONE_KEY_NAMES or re.fullmatch(r"(\+91[-\s]?)?[6-9]\d{9}", value.strip()):
            digits = re.sub(r"\D", "", value)
            tail = digits[-4:] if len(digits) >= 4 else "****"
            return f"<REDACTED_PHONE ****{tail}>"
        if k in ADDRESS_KEY_NAMES:
            return f"<REDACTED_ADDRESS len={len(value)}>"
        if k == "detail" and (re.search(r",\s*\d{6}\b", value) or value.startswith("http")):
            return f"<REDACTED_DETAIL len={len(value)}>"
        if k in {"payment_link", "url"} and value.startswith("http"):
            return mask_url_keep_shape(value)
    return value


def extract_rate_headers(headers: httpx.Headers) -> dict[str, str]:
    interesting = {}
    for hk, hv in headers.items():
        low = hk.lower()
        if any(tok in low for tok in ("rate", "limit", "retry", "remaining", "reset", "request-id", "trace")):
            interesting[hk] = hv
    return interesting


def next_valid_ist_reattempt_date(offset_days: int = 1) -> str:
    today = dt.datetime.now(IST).date()
    for d_off in range(offset_days, 4):
        candidate = today + dt.timedelta(days=d_off)
        if candidate.weekday() != 6:  # Never Sunday (Monday=0 .. Sunday=6)
            return candidate.isoformat()
    # Fallback to today if non-Sunday
    return today.isoformat()


class SafeTmsProbeClient:
    def __init__(self, base_url: str, api_key: str | None = None, min_gap_s: float = 0.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.min_gap_s = min_gap_s
        self._last_req_ts = 0.0
        self.client = httpx.Client(base_url=self.base_url, timeout=15.0)

    def close(self) -> None:
        self.client.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        max_attempts: int = 5,
        retry_on_429: bool = True,
    ) -> tuple[int, dict[str, str], Any, int]:
        req_headers = dict(headers or {})
        if self.api_key:
            req_headers["Authorization"] = f"Bearer {self.api_key}"

        attempt = 0
        while True:
            attempt += 1
            if self.min_gap_s > 0:
                elapsed = time.monotonic() - self._last_req_ts
                if elapsed < self.min_gap_s:
                    time.sleep(self.min_gap_s - elapsed)
            self._last_req_ts = time.monotonic()
            try:
                resp = self.client.request(method, path, params=params, json=json_body, headers=req_headers)
            except httpx.HTTPError as exc:
                if attempt >= max_attempts:
                    raise RuntimeError(f"HTTP transport failure on {method} {path}: {type(exc).__name__}") from exc
                time.sleep(min(2.0 ** (attempt - 1), 8.0))
                continue

            rate_hdrs = extract_rate_headers(resp.headers)
            try:
                parsed: Any = resp.json()
            except ValueError:
                parsed = resp.text[:400]

            if resp.status_code == 429 and retry_on_429 and attempt < max_attempts:
                retry_after = float(resp.headers.get("Retry-After", "5") or "5")
                time.sleep(min(retry_after + 0.5, 65.0))
                continue
            if 500 <= resp.status_code < 600 and attempt < max_attempts:
                time.sleep(min(0.6 * (2 ** (attempt - 1)), 6.0))
                continue
            return resp.status_code, rate_hdrs, parsed, attempt


def extract_api_key(tenant_resp: Any) -> str:
    if isinstance(tenant_resp, dict):
        for field in ("api_key", "key", "token", "bearer_token"):
            val = tenant_resp.get(field)
            if isinstance(val, str) and val:
                return val
        for nested in ("tenant", "data"):
            sub = tenant_resp.get(nested)
            if isinstance(sub, dict):
                return extract_api_key(sub)
    raise RuntimeError(f"Unable to locate API key in /v1/sandbox/tenants keys={list(tenant_resp.keys()) if isinstance(tenant_resp, dict) else type(tenant_resp)}")


def run_probe(base_url: str, probe_429: bool = True) -> dict[str, Any]:
    report: dict[str, Any] = {
        "base_url": base_url,
        "probed_at_ist": dt.datetime.now(IST).isoformat(),
        "endpoints": {},
        "behaviors": {},
    }

    anon = SafeTmsProbeClient(base_url)
    try:
        # 1. Docs root + /health
        docs_status, docs_hdrs, docs_body, _ = anon.request("GET", "/", max_attempts=3)
        report["endpoints"]["GET /"] = {
            "status": docs_status,
            "headers": docs_hdrs,
            "text": docs_body if isinstance(docs_body, str) else redact_value(None, docs_body),
        }

        h_status, h_hdrs, h_body, h_att = anon.request("GET", "/health")
        report["endpoints"]["GET /health"] = {
            "status": h_status,
            "attempts": h_att,
            "headers": h_hdrs,
            "body": redact_value(None, h_body),
        }

        # 2. Provision primary isolated sandbox tenant
        t_name = f"accio-probe-{uuid.uuid4().hex[:8]}"
        t_status, t_hdrs, t_body, t_att = anon.request("POST", "/v1/sandbox/tenants", json_body={"name": t_name})
        report["endpoints"]["POST /v1/sandbox/tenants"] = {
            "status": t_status,
            "attempts": t_att,
            "headers": t_hdrs,
            "body_redacted": redact_value(None, t_body),
        }
        api_key = extract_api_key(t_body)
    finally:
        anon.close()

    # Use conservative spacing (~2.1s/req -> <= 28 RPM) to observe clean responses without 429
    client = SafeTmsProbeClient(base_url, api_key=api_key, min_gap_s=2.1)
    try:
        # 3. GET /v1/ndr pagination & ordering
        p1_st, p1_hd, p1_bd, p1_att = client.request("GET", "/v1/ndr", params={"status": "open", "page": 1, "per_page": 50})
        p2_st, p2_hd, p2_bd, p2_att = client.request("GET", "/v1/ndr", params={"status": "open", "page": 2, "per_page": 50})
        p40_st, _, p40_bd, _ = client.request("GET", "/v1/ndr", params={"status": "open", "page": 40, "per_page": 50})
        p41_st, _, p41_bd, _ = client.request("GET", "/v1/ndr", params={"status": "open", "page": 41, "per_page": 50})

        def _ndr_items(body: Any) -> list[dict[str, Any]]:
            if isinstance(body, dict):
                for k in ("items", "data", "ndrs", "results"):
                    if isinstance(body.get(k), list):
                        return body[k]
            if isinstance(body, list):
                return body
            return []

        p1_items = _ndr_items(p1_bd)
        p2_items = _ndr_items(p2_bd)
        sample_awb = p1_items[0].get("awb") if p1_items else None

        report["endpoints"]["GET /v1/ndr"] = {
            "page1_status": p1_st,
            "page1_headers": p1_hd,
            "page1_envelope_keys": list(p1_bd.keys()) if isinstance(p1_bd, dict) else type(p1_bd).__name__,
            "page1_count": len(p1_items),
            "page1_next_page": p1_bd.get("next_page") if isinstance(p1_bd, dict) else None,
            "page1_sample_item_redacted": redact_value(None, p1_items[0]) if p1_items else None,
            "page2_count": len(p2_items),
            "page2_next_page": p2_bd.get("next_page") if isinstance(p2_bd, dict) else None,
            "page40_count": len(_ndr_items(p40_bd)),
            "page40_next_page": p40_bd.get("next_page") if isinstance(p40_bd, dict) else None,
            "page41_status": p41_st,
            "page41_count": len(_ndr_items(p41_bd)),
            "page41_next_page": p41_bd.get("next_page") if isinstance(p41_bd, dict) else None,
        }
        p1_times = [it.get("attempted_at") for it in p1_items if isinstance(it, dict)]
        p2_times = [it.get("attempted_at") for it in p2_items if isinstance(it, dict)]
        p1_ids = {it.get("ndr_id") for it in p1_items if isinstance(it, dict)}
        p2_ids = {it.get("ndr_id") for it in p2_items if isinstance(it, dict)}
        report["behaviors"]["pagination_ordering"] = {
            "page1_first_attempted_at": p1_times[0] if p1_times else None,
            "page1_last_attempted_at": p1_times[-1] if p1_times else None,
            "page2_first_attempted_at": p2_times[0] if p2_times else None,
            "page2_last_attempted_at": p2_times[-1] if p2_times else None,
            "is_non_increasing_within_p1": all(p1_times[i] >= p1_times[i + 1] for i in range(len(p1_times) - 1)) if len(p1_times) > 1 and all(p1_times) else None,
            "is_non_decreasing_within_p1": all(p1_times[i] <= p1_times[i + 1] for i in range(len(p1_times) - 1)) if len(p1_times) > 1 and all(p1_times) else None,
            "page1_page2_overlap_count": len(p1_ids & p2_ids),
        }

        # 4. GET /v1/ndr?awb={awb} & GET /v1/shipments/{awb}
        if sample_awb:
            na_st, na_hd, na_bd, _ = client.request("GET", "/v1/ndr", params={"awb": sample_awb})
            sh_st, sh_hd, sh_bd, _ = client.request("GET", f"/v1/shipments/{sample_awb}")
            report["endpoints"]["GET /v1/ndr?awb="] = {
                "status": na_st,
                "headers": na_hd,
                "body_redacted": redact_value(None, na_bd),
            }
            report["endpoints"]["GET /v1/shipments/{awb}"] = {
                "status": sh_st,
                "headers": sh_hd,
                "body_redacted": redact_value(None, sh_bd),
            }

        # 5. GET /v1/pincodes/{pincode} (serviceable, unserviceable, malformed 5-digit)
        pin_results = {}
        for pin in ("110001", "600020", "999999", "41102"):
            ps, ph, pb, pa = client.request("GET", f"/v1/pincodes/{pin}", max_attempts=3)
            pin_results[pin] = {"status": ps, "attempts": pa, "headers": ph, "body": redact_value(None, pb)}
        report["endpoints"]["GET /v1/pincodes/{pincode}"] = pin_results

        # 6. Write endpoints on fresh sandbox NDRs + pre/post GET reconciliation checks
        def _create_fresh_ndr(reason_code: str, language: str, customer_name: str) -> str:
            st, _, bd, _ = client.request(
                "POST",
                "/v1/sandbox/ndr",
                json_body={"reason_code": reason_code, "language": language, "customer_name": customer_name},
            )
            report.setdefault("endpoints", {}).setdefault("POST /v1/sandbox/ndr", []).append(
                {"reason_code": reason_code, "status": st, "body_redacted": redact_value(None, bd)}
            )
            awb = bd.get("awb") if isinstance(bd, dict) else None
            if not awb and isinstance(bd, dict):
                for sub_k in ("ndr", "shipment", "data"):
                    if isinstance(bd.get(sub_k), dict) and bd[sub_k].get("awb"):
                        awb = bd[sub_k]["awb"]
            if not awb:
                raise RuntimeError(f"Could not extract awb from POST /v1/sandbox/ndr response: {bd}")
            return str(awb)

        # 6a. Reattempt + Idempotency replay + post-write GET diff
        re_awb = _create_fresh_ndr("FUTURE_DELIVERY_REQUESTED", "en", "TestProbe Reattempt")
        _, _, re_before, _ = client.request("GET", f"/v1/shipments/{re_awb}")
        re_idem = str(uuid.uuid4())
        re_date = next_valid_ist_reattempt_date(1)
        re_payload = {"date": re_date, "slot": "evening", "note": "Customer confirmed evening slot"}
        r1_st, r1_hd, r1_bd, r1_att = client.request(
            "POST", f"/v1/shipments/{re_awb}/reattempt", json_body=re_payload, headers={"Idempotency-Key": re_idem}
        )
        r2_st, _, r2_bd, r2_att = client.request(
            "POST", f"/v1/shipments/{re_awb}/reattempt", json_body=re_payload, headers={"Idempotency-Key": re_idem}
        )
        _, _, re_after, _ = client.request("GET", f"/v1/shipments/{re_awb}")
        _, _, re_ndr_after, _ = client.request("GET", "/v1/ndr", params={"awb": re_awb})
        report["endpoints"]["POST /v1/shipments/{awb}/reattempt"] = {
            "status": r1_st,
            "attempts": r1_att,
            "headers": r1_hd,
            "body_redacted": redact_value(None, r1_bd),
            "replay_same_key_status": r2_st,
            "replay_same_key_body_redacted": redact_value(None, r2_bd),
            "shipment_before_redacted": redact_value(None, re_before),
            "shipment_after_redacted": redact_value(None, re_after),
            "ndr_after_redacted": redact_value(None, re_ndr_after),
        }

        # 6b. Address update + post-write GET diff (using serviceable pincode 600020)
        ad_awb = _create_fresh_ndr("ADDRESS_ISSUE", "en", "TestProbe Address")
        _, _, ad_before, _ = client.request("GET", f"/v1/shipments/{ad_awb}")
        ad_idem = str(uuid.uuid4())
        ad_st, ad_hd, ad_bd, ad_att = client.request(
            "POST",
            f"/v1/shipments/{ad_awb}/address",
            json_body={"line1": "Flat 999 Test Tower", "landmark": "Near Adyar Signal", "city": "Chennai", "pincode": "600020"},
            headers={"Idempotency-Key": ad_idem},
        )
        _, _, ad_after, _ = client.request("GET", f"/v1/shipments/{ad_awb}")
        report["endpoints"]["POST /v1/shipments/{awb}/address"] = {
            "status": ad_st,
            "attempts": ad_att,
            "headers": ad_hd,
            "body_redacted": redact_value(None, ad_bd),
            "shipment_before_redacted": redact_value(None, ad_before),
            "shipment_after_redacted": redact_value(None, ad_after),
        }

        # 6c. Prepaid payment-mode + payment link check + post-write GET diff
        pm_awb = _create_fresh_ndr("COD_NOT_READY", "hi", "TestProbe Prepaid")
        _, _, pm_before, _ = client.request("GET", f"/v1/shipments/{pm_awb}")
        pm_idem = str(uuid.uuid4())
        pm_st, pm_hd, pm_bd, pm_att = client.request(
            "POST",
            f"/v1/shipments/{pm_awb}/payment-mode",
            json_body={"mode": "prepaid"},
            headers={"Idempotency-Key": pm_idem},
        )
        _, _, pm_after, _ = client.request("GET", f"/v1/shipments/{pm_awb}")
        report["endpoints"]["POST /v1/shipments/{awb}/payment-mode"] = {
            "status": pm_st,
            "attempts": pm_att,
            "headers": pm_hd,
            "body_redacted": redact_value(None, pm_bd),
            "has_payment_link_key": isinstance(pm_bd, dict) and any("link" in k.lower() or "url" in k.lower() for k in pm_bd.keys()),
            "shipment_before_redacted": redact_value(None, pm_before),
            "shipment_after_redacted": redact_value(None, pm_after),
        }

        # 6d. RTO + post-write GET diff
        rto_awb = _create_fresh_ndr("CUSTOMER_REFUSED", "ta", "TestProbe RTO")
        _, _, rto_before, _ = client.request("GET", f"/v1/shipments/{rto_awb}")
        rto_st, rto_hd, rto_bd, rto_att = client.request(
            "POST",
            f"/v1/shipments/{rto_awb}/rto",
            json_body={"reason": "Customer explicitly refused delivery"},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        _, _, rto_after, _ = client.request("GET", f"/v1/shipments/{rto_awb}")
        report["endpoints"]["POST /v1/shipments/{awb}/rto"] = {
            "status": rto_st,
            "attempts": rto_att,
            "headers": rto_hd,
            "body_redacted": redact_value(None, rto_bd),
            "shipment_before_redacted": redact_value(None, rto_before),
            "shipment_after_redacted": redact_value(None, rto_after),
        }

        # 6e. Opt-out + post-write GET diff
        oo_awb = _create_fresh_ndr("CUSTOMER_NOT_REACHABLE", "en", "TestProbe OptOut")
        _, _, oo_before, _ = client.request("GET", f"/v1/shipments/{oo_awb}")
        oo_st, oo_hd, oo_bd, oo_att = client.request(
            "POST",
            f"/v1/shipments/{oo_awb}/opt-out",
            json_body={},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        _, _, oo_after, _ = client.request("GET", f"/v1/shipments/{oo_awb}")
        report["endpoints"]["POST /v1/shipments/{awb}/opt-out"] = {
            "status": oo_st,
            "attempts": oo_att,
            "headers": oo_hd,
            "body_redacted": redact_value(None, oo_bd),
            "shipment_before_redacted": redact_value(None, oo_before),
            "shipment_after_redacted": redact_value(None, oo_after),
        }

        # 7. Webhook registration probe
        wh_st, wh_hd, wh_bd, wh_att = client.request(
            "POST",
            "/v1/webhooks",
            json_body={"url": "https://example.invalid/api/webhooks/tms"},
        )
        report["endpoints"]["POST /v1/webhooks"] = {
            "status": wh_st,
            "attempts": wh_att,
            "headers": wh_hd,
            "body_redacted": redact_value(None, wh_bd),
        }
    finally:
        client.close()

    # 8. Separate ephemeral tenant for 429 & Retry-After verification
    if probe_429:
        anon2 = SafeTmsProbeClient(base_url)
        try:
            _, _, t2_body, _ = anon2.request("POST", "/v1/sandbox/tenants", json_body={"name": f"accio-rl-{uuid.uuid4().hex[:8]}"})
            rl_key = extract_api_key(t2_body)
        finally:
            anon2.close()

        rl_client = SafeTmsProbeClient(base_url, api_key=rl_key, min_gap_s=0.0)
        try:
            statuses: list[int] = []
            first_429: dict[str, Any] | None = None
            for idx in range(1, 36):
                st, hd, bd, _ = rl_client.request(
                    "GET", "/v1/pincodes/110001", max_attempts=1, retry_on_429=False
                )
                statuses.append(st)
                if st == 429 and first_429 is None:
                    first_429 = {
                        "triggered_on_request_no": idx,
                        "status": st,
                        "headers": hd,
                        "body": redact_value(None, bd),
                    }
                    break
            report["behaviors"]["rate_limit_429_probe"] = {
                "statuses_seen": statuses,
                "first_429": first_429,
            }
        finally:
            rl_client.close()

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe Dellivery TMS sandbox safely (zero PII/secrets logged).")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--skip-429-probe", action="store_true")
    parser.add_argument("--output", default="", help="Optional path to save sanitized JSON report.")
    args = parser.parse_args()

    result = run_probe(args.base_url, probe_429=not args.skip_429_probe)
    encoded = json.dumps(result, indent=2, ensure_ascii=False)
    print(encoded)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(encoded + "\n")


if __name__ == "__main__":
    main()
