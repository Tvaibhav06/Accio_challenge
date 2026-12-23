from __future__ import annotations

import json
import uuid
from typing import Any

import httpx


class MockEvalTms:
    """
    Stateful HTTPX MockTransport faithfully reproducing verified Day 1 TMS Sandbox schemas
    and fault-injection scenarios for isolated offline evaluation.
    """

    def __init__(self) -> None:
        self.api_key = "sk_eval_mock_sandbox_key_12345"
        self.ndrs: dict[str, dict[str, Any]] = {}
        self.shipments: dict[str, dict[str, Any]] = {}
        self.serviceable_pincodes: set[str] = {
            "400021",
            "411021",
            "110016",
            "226010",
            "560038",
            "600020",
            "500032",
            "641012",
            "800012",
        }
        self.calls: list[dict[str, Any]] = []
        self.post_counts: dict[str, int] = {}
        self.idem_cache: dict[tuple[str, str], dict[str, Any]] = {}
        self.fail_next_post_500 = 0
        self.drop_next_post_after_commit = 0
        self.fail_opt_out_500 = False

    def seed_case(
        self,
        *,
        awb: str,
        ndr_id: str,
        reason_code: str,
        language: str | None,
        city: str,
        brand: str,
        customer_name: str = "Aarav Verma",
        phone: str = "9876541521",
        line1: str = "Old Street 12, Market Road",
        pincode: str = "400013",
    ) -> None:
        self.ndrs[awb] = {
            "ndr_id": ndr_id,
            "awb": awb,
            "brand": brand,
            "reason_code": reason_code,
            "courier_remark": reason_code.replace("_", " ").title(),
            "attempt_no": 2,
            "attempted_at": "2026-12-22T05:00:00.000Z",
            "payment_mode": "COD",
            "cod_amount": 499,
            "customer": {
                "name": customer_name,
                "phone": phone,
                "preferred_language": None if language == "hinglish" else language,
            },
            "address": {"line1": line1, "city": city, "pincode": pincode},
            "items": [{"sku": "SKU101", "name": "Sneakers", "qty": 1}],
            "status": "open",
        }
        self.shipments[awb] = {
            "awb": awb,
            "brand": brand,
            "status": "NDR",
            "payment_mode": "COD",
            "cod_amount": 499,
            "address": {"line1": line1, "city": city, "pincode": pincode},
            "next_attempt": None,
            "opted_out": False,
            "timeline": [
                {"at": "2026-12-22T05:00:00.000Z", "event": "DELIVERY_FAILED", "detail": reason_code}
            ],
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        query = dict(request.url.params)
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        idem = request.headers.get("Idempotency-Key")
        self.calls.append({"method": request.method, "path": path, "query": query, "idem": idem})

        if path == "/health":
            return httpx.Response(200, json={"ok": True})

        if path == "/v1/webhooks" and request.method == "POST":
            return httpx.Response(200, json={"url": body.get("url")})

        if path == "/v1/ndr":
            awb = query.get("awb")
            if awb:
                item = self.ndrs.get(awb)
                if not item:
                    return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "NDR not found"}})
                return httpx.Response(200, json={"data": [item], "page": 1, "per_page": 1, "total": 1, "next_page": None})
            items = list(self.ndrs.values())
            return httpx.Response(200, json={"data": items, "page": 1, "per_page": 50, "total": len(items), "next_page": None})

        if path.startswith("/v1/pincodes/"):
            pin = path.split("/")[-1]
            valid = len(pin) == 6 and pin.isdigit()
            serviceable = valid and pin in self.serviceable_pincodes
            return httpx.Response(200, json={"pincode": pin, "valid": valid, "serviceable": serviceable})

        if path.startswith("/v1/shipments/") and request.method == "GET":
            awb = path.split("/")[-1]
            sh = self.shipments.get(awb)
            if not sh:
                return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "Shipment not found"}})
            return httpx.Response(200, json=sh)

        if path.startswith("/v1/shipments/") and request.method == "POST":
            parts = path.strip("/").split("/")
            awb, action = parts[2], parts[3]
            if awb not in self.shipments:
                return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "Shipment not found"}})

            if action == "opt-out" and self.fail_opt_out_500:
                return httpx.Response(500, json={"error": {"code": "TMS_DOWN", "message": "Simulated opt-out 500"}})

            if self.fail_next_post_500 > 0:
                self.fail_next_post_500 -= 1
                return httpx.Response(500, json={"error": {"code": "INTERNAL_ERROR"}})

            if idem and (path, idem) in self.idem_cache:
                return httpx.Response(200, json=self.idem_cache[(path, idem)])

            sh = self.shipments[awb]
            self.post_counts[awb] = self.post_counts.get(awb, 0) + 1
            if action == "reattempt":
                sh["status"] = "REATTEMPT_SCHEDULED"
                sh["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
                sh["timeline"].append({"at": "2026-12-22T15:00:00Z", "event": "REATTEMPT_SCHEDULED", "detail": f"{body['date']} {body['slot']}: {body.get('note', '')}"})
                self.ndrs[awb]["status"] = "closed"
            elif action == "address":
                sh["address"] = dict(body)
                sh["timeline"].append({"at": "2026-12-22T15:00:00Z", "event": "ADDRESS_UPDATED", "detail": f"{body['line1']}, {body['pincode']}"})
                self.ndrs[awb]["status"] = "closed"
            elif action == "payment-mode":
                sh["payment_mode"] = "PREPAID_PENDING"
                sh["payment_link"] = f"https://pay.dellivery.example/{awb}"
                sh["timeline"].append({"at": "2026-12-22T15:00:00Z", "event": "PAYMENT_LINK_SENT", "detail": sh["payment_link"]})
                self.ndrs[awb]["status"] = "closed"
            elif action == "rto":
                sh["status"] = "RTO_CONFIRMED"
                sh["timeline"].append({"at": "2026-12-22T15:00:00Z", "event": "RTO_CONFIRMED", "detail": body["reason"]})
                self.ndrs[awb]["status"] = "closed"
            elif action == "opt-out":
                sh["opted_out"] = True
                sh["timeline"].append({"at": "2026-12-22T15:00:00Z", "event": "CUSTOMER_OPTED_OUT", "detail": ""})
                self.ndrs[awb]["status"] = "closed"

            resp_payload = {
                "awb": awb,
                "status": sh["status"],
                "next_attempt": sh.get("next_attempt"),
                "address": sh["address"],
                "payment_mode": sh["payment_mode"],
                "payment_link": sh.get("payment_link"),
                "opted_out": sh["opted_out"],
            }
            if idem:
                self.idem_cache[(path, idem)] = resp_payload

            if self.drop_next_post_after_commit > 0:
                self.drop_next_post_after_commit -= 1
                raise httpx.ReadTimeout("Simulated socket drop after TMS commit", request=request)

            return httpx.Response(200, json=resp_payload)

        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})
