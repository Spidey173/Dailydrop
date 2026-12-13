"""Admin management endpoints (RBAC protected via require_admin)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import PayloadTooLargeError, ValidationError
from app.dependencies.auth import require_admin
from app.models.user import User
from app.repositories.outbox_repo import OutboxRepository
from app.schemas.admin import OutboxEventResponse, TrafficPulseResponse
from app.schemas.common import MessageResponse, PaginationMeta
from app.schemas.contact import ContactListResponse, ContactMessageResponse
from app.schemas.order import OrderListResponse, OrderResponse, OrderStatusUpdateRequest
from app.schemas.product import (
    ProductCreateRequest,
    ProductPriceUpdateRequest,
    ProductResponse,
    ProductStockUpdateRequest,
    ProductUpdateRequest,
)
from app.services.analytics_service import AnalyticsService
from app.services.contact_service import ContactService
from app.services.order_service import OrderService
from app.services.outbox_service import OutboxService
from app.services.product_service import ProductService

router = APIRouter(prefix="/admin", tags=["Admin"])


# ------------------------------------------------------------------
# Admin Product Management
# ------------------------------------------------------------------


@router.post(
    "/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new product (JSON)",
)
async def create_product_json(
    payload: ProductCreateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    service = ProductService(db)
    product = await service.create_product(**payload.model_dump())
    return ProductResponse.model_validate(product)


async def _read_upload_bounded(upload: UploadFile) -> bytes:
    """Read UploadFile in 64KB chunks, rejecting early if MAX_FILE_SIZE is exceeded."""
    max_bytes = get_settings().MAX_FILE_SIZE
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(
                f"Uploaded image exceeds the maximum size of {max_bytes // (1024 * 1024)} MB."
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/products/add",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new product via multipart form with optional image upload",
)
async def create_product_form(
    name: str = Form(..., min_length=1, max_length=150),
    price: Decimal = Form(..., gt=0),
    category: str = Form(..., min_length=1, max_length=100),
    subcategory: Optional[str] = Form(default=None, max_length=100),
    description: Optional[str] = Form(default=None, max_length=2000),
    stock: int = Form(default=50, ge=0, le=100000),
    image: Optional[UploadFile] = File(default=None),
    image_file: Optional[UploadFile] = File(default=None),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    service = ProductService(db)
    upload = image if (image is not None and image.filename) else image_file
    image_path: Optional[str] = None
    if upload is not None and upload.filename:
        raw = await _read_upload_bounded(upload)
        image_path = service.validate_and_save_image(upload.filename, raw)

    product = await service.create_product(
        name=name,
        price=price,
        category=category,
        subcategory=subcategory,
        image_path=image_path,
        description=description,
        stock=stock,
    )
    return ProductResponse.model_validate(product)


@router.patch(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Update product attributes",
)
async def update_product(
    product_id: int,
    payload: ProductUpdateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    service = ProductService(db)
    product = await service.update_product(product_id, **payload.model_dump(exclude_none=True))
    return ProductResponse.model_validate(product)


@router.post(
    "/products/{product_id}/edit",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Update product attributes via JSON or multipart FormData",
)
async def edit_product_multipart(
    product_id: int,
    request: Request,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    service = ProductService(db)
    content_type = (request.headers.get("content-type") or "").lower()
    updates: Dict[str, Any] = {}
    if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        raw_fields: Dict[str, Any] = {}
        for field in ("name", "category", "subcategory", "description"):
            val = form.get(field)
            if isinstance(val, str) and val.strip():
                raw_fields[field] = val.strip()
        if form.get("price") not in (None, ""):
            try:
                raw_fields["price"] = Decimal(str(form.get("price")))
            except (InvalidOperation, ValueError) as exc:
                raise ValidationError("Price must be a valid positive number.") from exc
        if form.get("stock") not in (None, ""):
            try:
                raw_fields["stock"] = int(str(form.get("stock")))
            except ValueError as exc:
                raise ValidationError("Stock must be a valid non-negative integer.") from exc
        try:
            validated = ProductUpdateRequest.model_validate(raw_fields)
        except Exception as exc:
            raise ValidationError(str(exc)) from exc
        updates = validated.model_dump(exclude_none=True)
        upload = form.get("image") or form.get("image_file")
        if hasattr(upload, "filename") and getattr(upload, "filename", None):
            raw = await _read_upload_bounded(upload)  # type: ignore[arg-type]
            updates["image_path"] = service.validate_and_save_image(str(upload.filename), raw)  # type: ignore[union-attr]
    else:
        try:
            body = await request.json()
        except Exception as exc:
            raise ValidationError("Request body must be valid JSON.") from exc
        try:
            payload = ProductUpdateRequest.model_validate(body)
        except Exception as exc:
            raise ValidationError(str(exc)) from exc
        updates = payload.model_dump(exclude_none=True)

    product = await service.update_product(product_id, **updates)
    return ProductResponse.model_validate(product)


@router.patch(
    "/products/{product_id}/price",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Update product price",
)
@router.post(
    "/products/{product_id}/price",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
async def update_product_price(
    product_id: int,
    payload: ProductPriceUpdateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    service = ProductService(db)
    product = await service.update_price(product_id, payload.price)
    return ProductResponse.model_validate(product)


@router.patch(
    "/products/{product_id}/stock",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Update product stock count",
)
@router.post(
    "/products/{product_id}/stock",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
async def update_product_stock(
    product_id: int,
    payload: ProductStockUpdateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    service = ProductService(db)
    product = await service.update_stock(product_id, payload.stock)
    return ProductResponse.model_validate(product)


@router.delete(
    "/products/{product_id}",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete a product from the catalog",
)
@router.post(
    "/products/{product_id}/delete",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
async def delete_product(
    product_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    service = ProductService(db)
    await service.delete_product(product_id)
    return MessageResponse(success=True, message=f"Product {product_id} deleted.")


# ------------------------------------------------------------------
# Admin Order Management
# ------------------------------------------------------------------


@router.get(
    "/orders",
    response_model=OrderListResponse,
    status_code=status.HTTP_200_OK,
    summary="List all customer orders with pagination",
)
async def list_all_orders(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=50, ge=1, le=200),
    order_status: Optional[str] = Query(default=None, alias="status"),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> OrderListResponse:
    service = OrderService(db)
    orders, pagination = await service.list_all_orders(
        page=page, per_page=per_page, status=order_status
    )
    return OrderListResponse(
        success=True,
        orders=[OrderResponse.model_validate(o) for o in orders],
        pagination=PaginationMeta(**pagination),
    )


@router.patch(
    "/orders/{order_id}/status",
    response_model=OrderResponse,
    status_code=status.HTTP_200_OK,
    summary="Update order status (enforces terminal state transitions)",
)
@router.post(
    "/orders/{order_id}/status",
    response_model=OrderResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
async def update_order_status(
    order_id: int,
    payload: OrderStatusUpdateRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> OrderResponse:
    service = OrderService(db)
    updated = await service.update_order_status(order_id, payload.status)
    return OrderResponse.model_validate(updated)


# ------------------------------------------------------------------
# Admin Inquiries, Outbox & Traffic Pulse
# ------------------------------------------------------------------


@router.get(
    "/messages",
    response_model=ContactListResponse,
    status_code=status.HTTP_200_OK,
    summary="List customer contact inquiries",
)
async def list_messages(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ContactListResponse:
    service = ContactService(db)
    messages = await service.list_inquiries()
    return ContactListResponse(
        success=True,
        messages=[ContactMessageResponse.model_validate(m) for m in messages],
        count=len(messages),
    )


@router.delete(
    "/messages/{message_id}",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete a customer inquiry",
)
@router.post(
    "/messages/{message_id}/delete",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
async def delete_message(
    message_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    service = ContactService(db)
    await service.delete_inquiry(message_id)
    return MessageResponse(success=True, message=f"Message {message_id} deleted.")


@router.get(
    "/outbox",
    response_model=List[OutboxEventResponse],
    status_code=status.HTTP_200_OK,
    summary="Inspect recent transactional outbox events",
)
async def list_outbox_events(
    limit: int = Query(default=50, ge=1, le=200),
    event_status: Optional[str] = Query(default=None, alias="status"),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> List[OutboxEventResponse]:
    repo = OutboxRepository(db)
    events = await repo.list_recent(limit=limit, status=event_status)
    return [OutboxEventResponse.model_validate(e) for e in events]


@router.post(
    "/outbox/process",
    response_model=dict,
    status_code=status.HTTP_200_OK,
    summary="Manually trigger a transactional outbox processing batch",
)
async def trigger_outbox_processing(
    batch_size: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    service = OutboxService(db)
    stats = await service.process_pending_events(batch_size=batch_size)
    return {"success": True, "stats": stats}


@router.get(
    "/traffic/pulse",
    response_model=TrafficPulseResponse,
    status_code=status.HTTP_200_OK,
    summary="Get real-time 1-minute traffic pulse from Redis",
)
@router.post(
    "/traffic/pulse",
    response_model=TrafficPulseResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
async def traffic_pulse(
    _admin: User = Depends(require_admin),
) -> TrafficPulseResponse:
    data = await AnalyticsService.get_traffic_pulse()
    return TrafficPulseResponse(**data)
