from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator import ConversationOrchestrator
from app.core.config import Settings
from app.core.crypto import FieldEncryptor, hmac_sha256
from app.core.pii import mask_phone
from app.integrations.tms_client import TmsClient
from app.models.tables import Brand, NdrEvent, Shipment
from app.services.events import TenantEventBus


def _parse_iso_dt(val: str | None) -> dt.datetime:
    if not val:
        return dt.datetime.now(dt.timezone.utc)
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    return dt.datetime.fromisoformat(val)


@dataclass(frozen=True)
class IngestedNdrResult:
    shipment_id: uuid.UUID
    ndr_event_id: uuid.UUID
    awb: str
    ndr_id: str
    brand_name: str
    item_summary: str
    is_new_ndr: bool


async def get_or_create_brand(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    brand_name: str,
) -> Brand:
    """Atomically insert or reuse a brand per `(tenant_id, name)` via `ON CONFLICT DO NOTHING`."""
    await session.execute(
        pg_insert(Brand)
        .values(id=uuid.uuid4(), tenant_id=tenant_id, name=brand_name)
        .on_conflict_do_nothing(constraint="uq_brands_tenant_name")
    )
    return (
        await session.execute(
            select(Brand).where(Brand.tenant_id == tenant_id, Brand.name == brand_name)
        )
    ).scalar_one()


class IngestionService:
    """Handles idempotent NDR ingestion, webhook wake-up verification, and incremental polling."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        tms_client: TmsClient,
        orchestrator: ConversationOrchestrator,
        settings: Settings,
        event_bus: TenantEventBus | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._tms = tms_client
        self._orchestrator = orchestrator
        self._settings = settings
        self._encryptor = FieldEncryptor(settings.key_encryption_secret)
        self._events = event_bus

    async def upsert_ndr_record(
        self,
        *,
        tenant_id: uuid.UUID,
        ndr_item: dict[str, Any],
        shipment_json: dict[str, Any] | None = None,
        publish_events: bool = True,
    ) -> IngestedNdrResult:
        awb = str(ndr_item["awb"])
        ndr_id = str(ndr_item.get("ndr_id") or f"NDR-{awb}")
        sh_data = shipment_json or {}
        customer_obj = ndr_item.get("customer") or {}
        address_obj = ndr_item.get("address") or sh_data.get("address") or {}
        items_list = ndr_item.get("items") or []
        item_summary = ", ".join(str(i.get("name", "Item")) for i in items_list[:2]) or "Order Item"
        brand_name = str(ndr_item.get("brand") or sh_data.get("brand") or "Dellivery")
        raw_phone = str(customer_obj.get("phone") or "")
        phone_hash = hmac_sha256(raw_phone, self._settings.tenant_hmac_secret) if raw_phone else None
        attempted_at = _parse_iso_dt(ndr_item.get("attempted_at"))

        is_new_ndr = False
        async with self._session_factory() as session:
            async with session.begin():
                brand = await get_or_create_brand(session, tenant_id, brand_name)

                await session.execute(
                    pg_insert(Shipment)
                    .values(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        brand_id=brand.id,
                        awb=awb,
                        payment_mode=str(sh_data.get("payment_mode") or ndr_item.get("payment_mode") or "COD"),
                        cod_amount=Decimal(str(ndr_item.get("cod_amount") or sh_data.get("cod_amount") or 0)),
                        customer_name=customer_obj.get("name"),
                        customer_phone_enc=self._encryptor.encrypt_text(raw_phone) if raw_phone else None,
                        customer_phone_hash=phone_hash,
                        customer_phone_masked=mask_phone(raw_phone),
                        preferred_language=customer_obj.get("preferred_language"),
                        address_enc=self._encryptor.encrypt_json(address_obj) if address_obj else None,
                        city=address_obj.get("city"),
                        pincode=address_obj.get("pincode"),
                        tms_status=str(sh_data.get("status") or "NDR"),
                        opted_out=bool(sh_data.get("opted_out", False)),
                        last_tms_sync_at=dt.datetime.now(dt.timezone.utc),
                    )
                    .on_conflict_do_nothing(constraint="uq_shipments_tenant_awb")
                )
                shipment = (
                    await session.execute(
                        select(Shipment)
                        .where(Shipment.tenant_id == tenant_id, Shipment.awb == awb)
                        .with_for_update()
                    )
                ).scalar_one()
                if sh_data:
                    shipment.tms_status = str(sh_data.get("status") or shipment.tms_status)
                    shipment.payment_mode = str(sh_data.get("payment_mode") or shipment.payment_mode)
                    if sh_data.get("opted_out"):
                        shipment.opted_out = True
                    shipment.last_tms_sync_at = dt.datetime.now(dt.timezone.utc)

                ins_ndr = await session.execute(
                    pg_insert(NdrEvent)
                    .values(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        shipment_id=shipment.id,
                        ndr_id=ndr_id,
                        reason_code=str(ndr_item.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
                        courier_remark=ndr_item.get("courier_remark"),
                        attempt_no=int(ndr_item.get("attempt_no") or 1),
                        attempted_at=attempted_at,
                        tms_status=str(ndr_item.get("status") or "open"),
                        sla_deadline_at=attempted_at + dt.timedelta(minutes=30),
                    )
                    .on_conflict_do_nothing(constraint="uq_ndr_events_tenant_ndr_id")
                    .returning(NdrEvent.id)
                )
                is_new_ndr = ins_ndr.scalar_one_or_none() is not None
                ndr_row = (
                    await session.execute(
                        select(NdrEvent).where(NdrEvent.tenant_id == tenant_id, NdrEvent.ndr_id == ndr_id)
                    )
                ).scalar_one()
                if not is_new_ndr:
                    ndr_row.tms_status = str(ndr_item.get("status") or ndr_row.tms_status)

                res = IngestedNdrResult(
                    shipment_id=shipment.id,
                    ndr_event_id=ndr_row.id,
                    awb=awb,
                    ndr_id=ndr_id,
                    brand_name=brand_name,
                    item_summary=item_summary,
                    is_new_ndr=is_new_ndr,
                )

        if publish_events and self._events and is_new_ndr:
            await self._events.apublish(
                tenant_id,
                "ndr.ingested",
                {"awb": awb, "ndr_id": ndr_id, "brand": brand_name},
            )
        return res

    async def poll_incremental(
        self,
        *,
        tenant_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        max_pages: int | None = None,
        auto_start_conversations: bool = True,
    ) -> dict[str, int]:
        pages_limit = max_pages or self._settings.poll_pages_per_tick
        items = await self._tms.iter_all_open_ndrs(
            tenant_id=tenant_id,
            credential_id=credential_id,
            api_key=api_key,
            per_page=50,
            max_pages=pages_limit,
            priority="low",
        )
        ingested = 0
        new_ndrs = 0
        for item in items:
            res = await self.upsert_ndr_record(tenant_id=tenant_id, ndr_item=item)
            ingested += 1
            if res.is_new_ndr:
                new_ndrs += 1
            if auto_start_conversations and res.is_new_ndr:
                await self._orchestrator.start_conversation_for_ndr(
                    tenant_id=tenant_id,
                    shipment_id=res.shipment_id,
                    ndr_event_id=res.ndr_event_id,
                    brand_name=res.brand_name,
                    item_summary=res.item_summary,
                    channel_source="simulator",
                    delivery_telemetry_source="simulated",
                )
        if self._events and new_ndrs > 0:
            await self._events.apublish(tenant_id, "metrics.updated", {"source": "poll", "new_ndrs": new_ndrs})
        return {"fetched": ingested, "new_ndrs": new_ndrs}
