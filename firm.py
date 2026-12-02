"""Receipt helpers — pure math, no DB, no HTTP."""

from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException, status

from api.core.country import (
    COUNTRY_ALLOWED_CURRENCIES,
    Currency,
)


def money(v: Decimal) -> Decimal:
    """Round to 2 dp using HALF_UP (money convention)."""
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def resolve_currency_and_rate(
    *,
    firm_country,
    base_currency: Currency,
    chosen_currency: Currency | None,
    provided_rate: Decimal | None,
    context_label: str,
) -> tuple[Currency, Decimal | None]:
    """
    Resolve which currency a sale / payment / item is in and the
    exchange rate to convert to base.

    Returns:
        (currency, rate) where `rate` is:
            - `None` when currency == base (no conversion needed)
            - a positive Decimal when currency != base

    Raises 400 if:
        - currency not in COUNTRY_ALLOWED_CURRENCIES[firm_country]
        - currency != base AND provided_rate is None or <= 0
        - currency == base AND provided_rate is provided (redundant)
    """
    currency = chosen_currency or base_currency

    allowed = COUNTRY_ALLOWED_CURRENCIES[firm_country]
    if currency not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"{currency.value} is not allowed for {context_label} "
                f"in {firm_country.value}."
            ),
        )

    if currency == base_currency:
        # Base currency: no conversion needed. Reject a rate if one
        # was supplied — it's meaningless and could hide a bug.
        if provided_rate is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"daily_exchange_rate must not be provided when "
                    f"{context_label} currency is {currency.value} "
                    f"(the firm's base currency). No conversion is "
                    f"needed."
                ),
            )
        return currency, None

    # Foreign currency: rate is required
    if not provided_rate or provided_rate <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"daily_exchange_rate is required when "
                f"{context_label} currency is {currency.value}."
            ),
        )

    return currency, provided_rate


def convert_to_base(
    amount: Decimal,
    rate: Decimal | None,
) -> Decimal:
    """Convert a foreign amount to base; `None` rate means same currency."""
    if rate is None or rate == Decimal("1.000000"):
        return money(amount)
    return money(amount / rate)


def convert_to_foreign(
    amount_base: Decimal,
    rate: Decimal | None,
) -> Decimal:
    """Convert a base amount to foreign; `None` rate means same currency."""
    if rate is None or rate == Decimal("1.000000"):
        return money(amount_base)
    return money(amount_base * rate)


def rates_match(a: Decimal | None, b: Decimal | None) -> bool:
    """True if both rates are equivalent (including both None)."""
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return a == b



"""Receipt schemas."""

from datetime import date, datetime
from decimal import Decimal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from api.core.country import Currency, PaymentStatus, SaleType
from api.core.validators import (
    normalize_email,
    validate_customer_fullname,
    validate_international_phone,
)


# =============================================================================
# REQUEST — ITEMS
# =============================================================================

class ReceiptItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_name: str = Field(..., min_length=1, max_length=150)
    quantity: int = Field(default=1, ge=1)
    unit_price: Decimal = Field(..., gt=0)
    item_currency: Currency | None = None

    @field_validator("item_name", mode="before")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Item name cannot be empty")
        return v.strip()


class QuickSaleItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_name: str = Field(..., min_length=1, max_length=150)
    quantity: int = Field(default=1, ge=1)
    unit_price: Decimal = Field(..., gt=0)
    item_currency: Currency | None = None

    @field_validator("item_name", mode="before")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Item name cannot be empty")
        return v.strip()


# =============================================================================
# REQUEST — PAYMENT
# =============================================================================

class InitialPaymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_base: Decimal = Field(..., gt=0)
    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)


class InstallmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_base: Decimal = Field(..., gt=0)
    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)


# =============================================================================
# REQUEST — RECEIPT (multi-item)
# =============================================================================

class ReceiptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_fullname: str
    customer_email: str | None = None
    customer_address: str = Field(..., min_length=5)
    customer_phone: str

    items: list[ReceiptItemInput] = Field(..., min_length=1)

    sale_type: SaleType = SaleType.IMMEDIATE
    daily_exchange_rate: Decimal | None = Field(None, gt=0)
    due_date: date | None = None

    discount: Decimal = Field(default=Decimal("0.00"), ge=0)
    tax: Decimal = Field(default=Decimal("0.00"), ge=0)
    shipping: Decimal = Field(default=Decimal("0.00"), ge=0)

    initial_payment: InitialPaymentInput

    @field_validator("customer_fullname", mode="before")
    @classmethod
    def validate_fullname(cls, v: str) -> str:
        return validate_customer_fullname(v)

    @field_validator("customer_email", mode="before")
    @classmethod
    def validate_email(cls, v: str | None) -> str | None:
        return normalize_email(v)

    @field_validator("customer_phone", mode="before")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        result = validate_international_phone(v)
        if result is None:
            raise ValueError("Customer phone is required")
        return result

    @field_validator("customer_address", mode="before")
    @classmethod
    def validate_address(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Customer address cannot be empty")
        return v.strip()

    @model_validator(mode="after")
    def check_sale_type_requirements(self):
        if self.sale_type in (
            SaleType.CREDIT_SALE, SaleType.LAYAWAY,
        ) and self.due_date is None:
            raise ValueError(
                f"due_date is required for {self.sale_type.value}."
            )
        return self


class QuickSaleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)
    items: list[QuickSaleItemInput] = Field(..., min_length=1)

    customer_fullname: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    customer_address: str | None = None


# =============================================================================
# READ — ITEM
# =============================================================================

class ReceiptItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    item_name: str
    quantity: int
    unit_price: Decimal
    item_currency: Currency
    exchange_rate: Decimal | None = None
    line_total_foreign: Decimal
    line_total_base: Decimal

    @field_serializer("unit_price", "line_total_foreign", "line_total_base")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"

    @field_serializer("exchange_rate")
    def serialize_rate(self, v: Decimal | None) -> str | None:
        return None if v is None else f"{v:.6f}"


# =============================================================================
# READ — PAYMENT
# =============================================================================

class ReceiptPaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    payment_slip_number: str
    payment_method_id: int
    payment_method_name: str | None = None
    amount_base: Decimal
    payment_currency: Currency
    exchange_rate: Decimal | None = None
    amount_foreign: Decimal
    created_at: datetime

    @field_serializer("amount_base", "amount_foreign")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"

    @field_serializer("exchange_rate")
    def serialize_rate(self, v: Decimal | None) -> str | None:
        return None if v is None else f"{v:.6f}"


class PaymentDateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_slip_number: str
    amount_base: Decimal
    payment_currency: Currency
    created_at: datetime
    updated_at: datetime

    @field_serializer("amount_base")
    def serialize_amount(self, v: Decimal) -> str:
        return f"{v:.4f}"


class PaymentDatesRead(BaseModel):
    receipt_number: str
    total_payments: int
    dates: list[PaymentDateRead]


# =============================================================================
# READ — FULL RECEIPT (generic)
# =============================================================================

class ReceiptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    branch_id: int
    payment_method_id: int
    receipt_number: str
    slug: str | None = None
    is_bulk_daily_sale: bool = False

    customer_fullname: str
    customer_email: str | None = None
    customer_address: str
    customer_phone: str

    product_name: str
    serial_number: str
    quantity: int
    unit_price: Decimal
    discount: Decimal
    tax: Decimal
    shipping: Decimal
    subtotal: Decimal
    net_total: Decimal
    grand_total: Decimal

    sale_type: SaleType
    goods_delivered: bool
    status: PaymentStatus
    due_date: date | None = None

    sale_currency: Currency
    sale_total: Decimal
    sale_exchange_rate: Decimal | None = None

    base_currency: Currency
    base_total: Decimal
    amount_paid_base: Decimal
    balance_due: Decimal

    prepared_by: str
    created_at: datetime
    updated_at: datetime

    payments: list[ReceiptPaymentRead] = []
    items: list[ReceiptItemRead] = []

    branch_no: str | None = None
    firm_name: str | None = None
    firm_logo_url: str | None = None
    payment_method_name: str | None = None

    @field_serializer(
        "unit_price", "discount", "tax", "shipping",
        "subtotal", "net_total", "grand_total", "sale_total",
    )
    def serialize_money_2dp(self, v: Decimal) -> str:
        return f"{v:.2f}"

    @field_serializer("base_total", "amount_paid_base", "balance_due")
    def serialize_money_4dp(self, v: Decimal) -> str:
        return f"{v:.4f}"

    @field_serializer("sale_exchange_rate")
    def serialize_rate(self, v: Decimal | None) -> str | None:
        return None if v is None else f"{v:.6f}"


# =============================================================================
# READ — LIST ROWS (three sale-type shapes)
# =============================================================================

class ReceiptListItemRead(BaseModel):
    """Compact row for immediate or credit sales."""
    model_config = ConfigDict(from_attributes=True)

    receipt_number: str
    created_at: datetime
    total_paid: Decimal
    status: PaymentStatus
    is_bulk_daily_sale: bool

    @field_serializer("total_paid")
    def serialize_total_paid(self, v: Decimal) -> str:
        return f"{v:.4f}"


class LayawayListItemRead(BaseModel):
    """Compact row for layaways."""
    updated_at: datetime
    invoice_no: str
    amount_paid: Decimal
    balance_due: Decimal

    @field_serializer("amount_paid", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


class FirmReceiptListItemRead(BaseModel):
    """Compact row for immediate or credit sales — firm view."""
    receipt_number: str
    branch_no: str
    created_at: datetime
    total_paid: Decimal
    status: PaymentStatus
    is_bulk_daily_sale: bool

    @field_serializer("total_paid")
    def serialize_total_paid(self, v: Decimal) -> str:
        return f"{v:.4f}"


class FirmLayawayListItemRead(BaseModel):
    """Compact row for layaways — firm view."""
    updated_at: datetime
    invoice_no: str
    amount_paid: Decimal
    balance_due: Decimal
    branch_no: str

    @field_serializer("amount_paid", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


# =============================================================================
# READ — LIST ENVELOPES (three-bucket)
# =============================================================================

class BranchReceiptListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    branch_id: int
    branch_no: str

    immediate_sales_total: int
    credit_sales_total: int
    layaways_total: int

    immediate_sales: list[ReceiptListItemRead]
    credit_sales: list[ReceiptListItemRead]
    layaways: list[LayawayListItemRead]


class FirmReceiptListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None

    immediate_sales_total: int
    credit_sales_total: int
    layaways_total: int

    immediate_sales: list[FirmReceiptListItemRead]
    credit_sales: list[FirmReceiptListItemRead]
    layaways: list[FirmLayawayListItemRead]


# =============================================================================
# READ — SINGLE-BY-KIND (cash / installment / layaway)
# =============================================================================

class CashReceiptRead(BaseModel):
    created_at: datetime
    updated_at: datetime
    receipt_no: str
    branch_no: str | None = None
    customer_phone_number: str
    customer_fullname: str
    base_currency: Currency
    base_total: Decimal
    total_paid: Decimal
    balance_due: Decimal
    status: PaymentStatus
    goods_delivered: bool
    items: list[ReceiptItemRead] = []
    payment_dates: PaymentDatesRead


class InstallmentRead(BaseModel):
    updated_at: datetime
    receipt_no: str
    branch_no: str | None = None
    customer_phone_number: str
    customer_fullname: str
    base_currency: Currency
    base_total: Decimal
    total_paid: Decimal
    balance_due: Decimal
    status: PaymentStatus
    due_date: date | None = None
    items: list[ReceiptItemRead] = []
    payment_dates: PaymentDatesRead


class LayawayRead(BaseModel):
    updated_at: datetime
    invoice_no: str
    branch_no: str | None = None
    customer_phone_number: str
    customer_fullname: str
    base_currency: Currency
    base_total: Decimal
    total_paid: Decimal
    balance_due: Decimal
    status: PaymentStatus
    goods_delivered: bool
    due_date: date | None = None
    items: list[ReceiptItemRead] = []
    payment_dates: PaymentDatesRead


# =============================================================================
# RESPONSE ENVELOPES
# =============================================================================

class CreateReceiptResponse(BaseModel):
    message: str
    receipt: ReceiptRead


class CreateQuickSaleResponse(BaseModel):
    message: str
    receipt: ReceiptRead


class RecordLayawayPaymentResponse(BaseModel):
    message: str
    layaway: LayawayRead


class RecordInstallmentPaymentResponse(BaseModel):
    message: str
    installment: InstallmentRead


class AddInstallmentResponse(BaseModel):
    message: str
    receipt: ReceiptRead
    payment: ReceiptPaymentRead


class ReceiptCsvResponse(BaseModel):
    filename: str
    row_count: int




"""Receipt builders — pure assembly, no DB, no HTTP."""

from decimal import Decimal

from api.core.media import resolve_logo_url
from api.models.firm import Branch, Firm
from api.models.firm_payment_method import FirmPaymentMethod
from api.models.receipts import Receipt, ReceiptItem, ReceiptPayment
from api.receipts.schemas import (
    CashReceiptRead,
    FirmLayawayListItemRead,
    FirmReceiptListItemRead,
    InstallmentRead,
    LayawayListItemRead,
    LayawayRead,
    PaymentDateRead,
    PaymentDatesRead,
    ReceiptItemRead,
    ReceiptListItemRead,
    ReceiptPaymentRead,
    ReceiptRead,
)


# =============================================================================
# LEAF BUILDERS
# =============================================================================

def to_receipt_item_read(item: ReceiptItem) -> ReceiptItemRead:
    return ReceiptItemRead.model_validate(item)


def to_receipt_payment_read(
    payment: ReceiptPayment,
    *,
    payment_method_name: str | None = None,
) -> ReceiptPaymentRead:
    read = ReceiptPaymentRead.model_validate(payment)
    if payment_method_name is not None:
        read.payment_method_name = payment_method_name
    return read


def to_payment_dates_read(receipt: Receipt) -> PaymentDatesRead:
    dates = [
        PaymentDateRead.model_validate(p)
        for p in (receipt.payments or [])
    ]
    dates.sort(key=lambda d: d.created_at)
    return PaymentDatesRead(
        receipt_number=receipt.receipt_number,
        total_payments=len(dates),
        dates=dates,
    )


# =============================================================================
# FULL RECEIPT (generic)
# =============================================================================

def to_receipt_read(
    receipt: Receipt,
    *,
    firm: Firm | None = None,
    branch: Branch | None = None,
    payment_method: FirmPaymentMethod | None = None,
    payment_methods_by_id: dict[int, FirmPaymentMethod] | None = None,
) -> ReceiptRead:
    read = ReceiptRead.model_validate(receipt)

    if firm is not None:
        read.firm_name = firm.name
        read.firm_logo_url = resolve_logo_url(firm.firm_logo_key)

    if branch is not None:
        read.branch_no = branch.branch_no

    if payment_method is not None:
        read.payment_method_name = payment_method.name

    payment_reads: list[ReceiptPaymentRead] = []
    for p in (receipt.payments or []):
        name = None
        if payment_methods_by_id is not None:
            pm = payment_methods_by_id.get(p.payment_method_id)
            name = pm.name if pm else None
        payment_reads.append(
            to_receipt_payment_read(p, payment_method_name=name)
        )
    read.payments = payment_reads
    read.items = [
        to_receipt_item_read(i) for i in (receipt.items or [])
    ]

    return read


# =============================================================================
# LIST ROWS
# =============================================================================

def to_receipt_list_item(receipt: Receipt) -> ReceiptListItemRead:
    return ReceiptListItemRead(
        receipt_number=receipt.receipt_number,
        created_at=receipt.created_at,
        total_paid=receipt.amount_paid_base,
        status=receipt.status,
        is_bulk_daily_sale=receipt.is_bulk_daily_sale,
    )


def to_receipt_list(
    receipts: list[Receipt] | tuple[Receipt, ...],
) -> list[ReceiptListItemRead]:
    return [to_receipt_list_item(r) for r in receipts]


def to_layaway_list_item(receipt: Receipt) -> LayawayListItemRead:
    return LayawayListItemRead(
        updated_at=receipt.updated_at,
        invoice_no=receipt.receipt_number,
        amount_paid=receipt.amount_paid_base,
        balance_due=receipt.balance_due,
    )


def to_layaway_list(
    receipts: list[Receipt] | tuple[Receipt, ...],
) -> list[LayawayListItemRead]:
    return [to_layaway_list_item(r) for r in receipts]


def to_firm_receipt_list_item(
    receipt: Receipt,
    branch: Branch | None,
) -> FirmReceiptListItemRead:
    return FirmReceiptListItemRead(
        receipt_number=receipt.receipt_number,
        branch_no=branch.branch_no if branch else "—",
        created_at=receipt.created_at,
        total_paid=receipt.amount_paid_base,
        status=receipt.status,
        is_bulk_daily_sale=receipt.is_bulk_daily_sale,
    )


def to_firm_receipt_list(
    receipts: list[Receipt] | tuple[Receipt, ...],
    branches_by_id: dict[int, Branch],
) -> list[FirmReceiptListItemRead]:
    return [
        to_firm_receipt_list_item(r, branches_by_id.get(r.branch_id))
        for r in receipts
    ]


def to_firm_layaway_list_item(
    receipt: Receipt,
    branch: Branch | None,
) -> FirmLayawayListItemRead:
    return FirmLayawayListItemRead(
        updated_at=receipt.updated_at,
        invoice_no=receipt.receipt_number,
        amount_paid=receipt.amount_paid_base,
        balance_due=receipt.balance_due,
        branch_no=branch.branch_no if branch else "—",
    )


# =============================================================================
# SINGLE-BY-KIND
# =============================================================================

def to_cash_receipt_read(
    receipt: Receipt,
    *,
    branch: Branch | None,
) -> CashReceiptRead:
    return CashReceiptRead(
        created_at=receipt.created_at,
        updated_at=receipt.updated_at,
        receipt_no=receipt.receipt_number,
        branch_no=branch.branch_no if branch else None,
        customer_phone_number=receipt.customer_phone,
        customer_fullname=receipt.customer_fullname,
        base_currency=receipt.base_currency,
        base_total=receipt.base_total,
        total_paid=receipt.amount_paid_base,
        balance_due=receipt.balance_due,
        status=receipt.status,
        goods_delivered=receipt.goods_delivered,
        items=[
            to_receipt_item_read(i) for i in (receipt.items or [])
        ],
        payment_dates=to_payment_dates_read(receipt),
    )


def to_installment_read(
    receipt: Receipt,
    *,
    branch: Branch | None,
) -> InstallmentRead:
    return InstallmentRead(
        updated_at=receipt.updated_at,
        receipt_no=receipt.receipt_number,
        branch_no=branch.branch_no if branch else None,
        customer_phone_number=receipt.customer_phone,
        customer_fullname=receipt.customer_fullname,
        base_currency=receipt.base_currency,
        base_total=receipt.base_total,
        total_paid=receipt.amount_paid_base,
        balance_due=receipt.balance_due,
        status=receipt.status,
        due_date=receipt.due_date,
        items=[
            to_receipt_item_read(i) for i in (receipt.items or [])
        ],
        payment_dates=to_payment_dates_read(receipt),
    )


def to_layaway_read(
    receipt: Receipt,
    *,
    branch: Branch | None,
) -> LayawayRead:
    return LayawayRead(
        updated_at=receipt.updated_at,
        invoice_no=receipt.receipt_number,
        branch_no=branch.branch_no if branch else None,
        customer_phone_number=receipt.customer_phone,
        customer_fullname=receipt.customer_fullname,
        base_currency=receipt.base_currency,
        base_total=receipt.base_total,
        total_paid=receipt.amount_paid_base,
        balance_due=receipt.balance_due,
        status=receipt.status,
        goods_delivered=receipt.goods_delivered,
        due_date=receipt.due_date,
        items=[
            to_receipt_item_read(i) for i in (receipt.items or [])
        ],
        payment_dates=to_payment_dates_read(receipt),
    )



"""Receipt business logic."""

import csv
import io
import logging
from decimal import Decimal

from fastapi import BackgroundTasks, HTTPException, status
from fastapi_mail import FastMail
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from api.core.country import Currency, PaymentStatus, SaleType
from api.core.guards import guard_firm_state, guard_user_state
from api.core.slug import generate_slug
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.models.firm import Branch, Firm
from api.models.firm_payment_method import FirmPaymentMethod
from api.models.receipts import Receipt, ReceiptItem, ReceiptPayment
from api.receipts.builders import (
    to_cash_receipt_read,
    to_firm_layaway_list_item,
    to_firm_receipt_list,
    to_installment_read,
    to_layaway_list,
    to_layaway_read,
    to_receipt_list,
    to_receipt_payment_read,
    to_receipt_read,
)
from api.receipts.helpers import (
    convert_to_base,
    convert_to_foreign,
    money,
    rates_match,
    resolve_currency_and_rate,
)
from api.receipts.schemas import (
    BranchReceiptListRead,
    CashReceiptRead,
    FirmReceiptListRead,
    InstallmentCreate,
    InstallmentRead,
    LayawayRead,
    QuickSaleCreate,
    ReceiptCreate,
    ReceiptRead,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


# =============================================================================
# ID NARROWING
# =============================================================================

def receipt_id_of(receipt: Receipt) -> int:
    if receipt.id is None:
        logger.error("Receipt row has no id — data integrity issue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipt. Please try again.",
        )
    return receipt.id


def branch_id_of(branch: Branch) -> int:
    if branch.id is None:
        logger.error("Branch row has no id — data integrity issue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load branch. Please try again.",
        )
    return branch.id


# =============================================================================
# LOADERS
# =============================================================================

async def get_branch_by_firm_and_slug(
    db: AsyncSession,
    firm_id: int,
    branch_slug: str,
    *,
    must_exist: bool = True,
) -> Branch | None:
    normalized_slug = branch_slug.strip().lower()
    try:
        result = await db.execute(
            select(Branch).where(
                col(Branch.firm_id) == firm_id,
                col(Branch.slug) == normalized_slug,
            )
        )
        branch = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch branch firm_id=%s slug=%s",
            firm_id, normalized_slug,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load branch. Please try again.",
        ) from exc

    if branch is None and must_exist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Branch '{branch_slug}' not found for this firm.",
        )
    return branch


async def get_firm_payment_method_by_id(
    db: AsyncSession,
    method_id: int,
    *,
    firm_country,
) -> FirmPaymentMethod:
    try:
        method = await db.get(FirmPaymentMethod, method_id)
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch firm payment method id=%s", method_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment method. Please try again.",
        ) from exc

    if method is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Payment method id={method_id} not found.",
        )

    if method.country != firm_country:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Payment method '{method.name}' is not available "
                f"for firms in {firm_country.value}."
            ),
        )

    return method


async def get_receipt_by_number(
    db: AsyncSession,
    receipt_number: str,
) -> Receipt | None:
    normalized = receipt_number.strip().upper()
    try:
        result = await db.execute(
            select(Receipt).where(
                col(Receipt.receipt_number) == normalized,
            )
        )
        return result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch receipt number=%s", normalized,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipt. Please try again.",
        ) from exc


async def _load_all_payment_methods_for_receipt(
    receipt: Receipt,
    db: AsyncSession,
) -> dict[int, FirmPaymentMethod]:
    method_ids = {receipt.payment_method_id}
    for p in (receipt.payments or []):
        method_ids.add(p.payment_method_id)

    if not method_ids:
        return {}

    try:
        result = await db.execute(
            select(FirmPaymentMethod).where(
                col(FirmPaymentMethod.id).in_(method_ids)
            )
        )
        return {
            m.id: m for m in result.scalars().all() if m.id is not None
        }
    except SQLAlchemyError:
        logger.exception(
            "Failed to batch-load payment methods for receipt_id=%s",
            receipt.id,
        )
        return {}


async def _load_owned_receipt(
    receipt_number: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Firm, Branch]:
    receipt = await get_receipt_by_number(db, receipt_number)
    if receipt is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Receipt '{receipt_number}' not found.",
        )

    try:
        firm = await db.get(Firm, receipt.firm_id)
        branch = await db.get(Branch, receipt.branch_id)
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load firm/branch for receipt number=%s",
            receipt_number,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipt. Please try again.",
        ) from exc

    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Firm not found for this receipt.",
        )

    if firm.user_id != current_user.id and not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only access receipts from your own firms.",
            headers={"X-Error-Code": "wrong_permission"},
        )

    if branch is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Branch not found for this receipt.",
        )

    return receipt, firm, branch


# =============================================================================
# PAYMENT APPLICATION — core write primitive
# =============================================================================

def _apply_payment(
    *,
    receipt: Receipt,
    amount_base: Decimal,
    payment_currency: Currency,
    exchange_rate: Decimal | None,
    payment_method: FirmPaymentMethod,
) -> ReceiptPayment:
    """
    Build a ReceiptPayment row and update the receipt's running
    totals in memory. Caller adds the result and commits.

    Invariants:
        - amount_base > 0
        - amount_base <= receipt.balance_due
        - amount_foreign preserves exact sale_total when paying a
          foreign receipt in the same currency at the same rate
        - status flips to PAID when balance hits 0
        - layaway goods are released when balance hits 0
    """
    if amount_base <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment amount must be greater than 0.",
        )
    if amount_base > receipt.balance_due:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Payment ({amount_base}) exceeds remaining balance "
                f"({receipt.balance_due})."
            ),
        )

    if (
        payment_currency == receipt.sale_currency
        and rates_match(exchange_rate, receipt.sale_exchange_rate)
        and amount_base == receipt.base_total
    ):
        paid_foreign = receipt.sale_total
    else:
        paid_foreign = convert_to_foreign(amount_base, exchange_rate)

    # Construct WITHOUT payment_slip_number — SQLModel's default_factory
    # generates it on instantiation. Passing it explicitly bypasses the
    # factory and can produce collisions.
    payment = ReceiptPayment(
        receipt_id=receipt_id_of(receipt),
        payment_method_id=payment_method.id,
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=exchange_rate,
        amount_foreign=paid_foreign,
    )

    receipt.amount_paid_base = money(
        receipt.amount_paid_base + amount_base
    )
    receipt.balance_due = money(
        receipt.base_total - receipt.amount_paid_base
    )
    receipt.status = (
        PaymentStatus.PAID
        if receipt.balance_due == Decimal("0.00")
        else PaymentStatus.PARTIAL
    )

    if (
        receipt.sale_type == SaleType.LAYAWAY
        and receipt.balance_due == Decimal("0.00")
    ):
        receipt.goods_delivered = True

    return payment


# =============================================================================
# ITEM ACCUMULATION — turn request items into ReceiptItem rows
# =============================================================================

def _build_item_rows(
    *,
    raw_items,
    firm,
    daily_exchange_rate: Decimal | None,
) -> tuple[list[ReceiptItem], Decimal, Currency, Decimal | None]:
    display_currency = raw_items[0].item_currency or firm.base_currency
    total_base = Decimal("0.00")
    receipt_rate: Decimal | None = None
    rows: list[ReceiptItem] = []

    for idx, item in enumerate(raw_items):
        item_currency, item_rate = resolve_currency_and_rate(
            firm_country=firm.country,
            base_currency=firm.base_currency,
            chosen_currency=item.item_currency,
            provided_rate=daily_exchange_rate,
            context_label="item pricing",
        )

        line_foreign = money(item.unit_price * item.quantity)
        line_base = convert_to_base(line_foreign, item_rate)

        total_base += line_base

        if idx == 0:
            receipt_rate = item_rate

        rows.append(
            ReceiptItem(
                item_name=item.item_name,
                quantity=item.quantity,
                unit_price=item.unit_price,
                item_currency=item_currency,
                exchange_rate=item_rate,
                line_total_foreign=line_foreign,
                line_total_base=line_base,
            )
        )

    return rows, money(total_base), display_currency, receipt_rate


def _summarize_items_for_parent(
    item_rows: list[ReceiptItem],
) -> tuple[str, int, Decimal]:
    count = len(item_rows)
    qty = sum(i.quantity for i in item_rows)
    product_name = (
        f"Multi-item sale ({count} "
        f"{'item' if count == 1 else 'items'})"
        if count > 1
        else item_rows[0].item_name
    )
    return product_name, qty, Decimal("0.00")


# =============================================================================
# CREATE — standard receipt
# =============================================================================

async def create_receipt(
    firm_slug: str,
    branch_slug: str,
    data: ReceiptCreate,
    db: AsyncSession,
    current_user: ReadUser,
    mailer: FastMail,
    background_tasks: BackgroundTasks,
) -> dict:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )
    guard_firm_state(firm)

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    # Reject top-level daily_exchange_rate when nothing needs it
    all_currencies: set[Currency] = set()
    for item in data.items:
        all_currencies.add(item.item_currency or firm.base_currency)
    if data.initial_payment.payment_currency is not None:
        all_currencies.add(data.initial_payment.payment_currency)

    needs_rate = any(c != firm.base_currency for c in all_currencies)

    if data.daily_exchange_rate is not None and not needs_rate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"daily_exchange_rate must not be provided: every "
                f"item and payment is in {firm.base_currency.value}, "
                f"the firm's base currency. No conversion is needed."
            ),
        )

    item_rows, item_total_base, display_currency, receipt_rate = (
        _build_item_rows(
            raw_items=data.items,
            firm=firm,
            daily_exchange_rate=data.daily_exchange_rate,
        )
    )

    base_total = money(
        item_total_base - data.discount + data.tax + data.shipping
    )

    if base_total <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Receipt total must be greater than 0.",
        )

    effective_payment_rate = (
        data.initial_payment.daily_exchange_rate
        or data.daily_exchange_rate
    )

    payment_currency, payment_rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.initial_payment.payment_currency,
        provided_rate=effective_payment_rate,
        context_label="initial payment",
    )

    deposit = money(data.initial_payment.amount_base)

    if data.sale_type == SaleType.IMMEDIATE:
        if deposit != base_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Immediate sales must be paid in full "
                    f"({base_total} {firm.base_currency.value})."
                ),
            )
        initial_status = PaymentStatus.PAID
        goods_delivered = True

    elif data.sale_type == SaleType.CREDIT_SALE:
        if deposit <= 0 or deposit >= base_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{data.sale_type.value} requires a partial "
                    f"deposit between 0 and {base_total} "
                    f"{firm.base_currency.value}."
                ),
            )
        initial_status = PaymentStatus.PARTIAL
        goods_delivered = True

    elif data.sale_type == SaleType.LAYAWAY:
        if deposit <= 0 or deposit >= base_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{data.sale_type.value} requires a partial "
                    f"deposit between 0 and {base_total} "
                    f"{firm.base_currency.value}."
                ),
            )
        initial_status = PaymentStatus.PARTIAL
        goods_delivered = False

    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported sale type: {data.sale_type}.",
        )

    payment_method = await get_firm_payment_method_by_id(
        db,
        data.initial_payment.payment_method_id,
        firm_country=firm.country,
    )

    product_name, total_qty, unit_price_placeholder = (
        _summarize_items_for_parent(item_rows)
    )

    sale_total_display = (
        base_total
        if display_currency == firm.base_currency
        else money(
            sum(
                (
                    i.line_total_foreign
                    for i in item_rows
                    if i.item_currency == display_currency
                ),
                start=Decimal("0.00"),
            )
        )
    )

    receipt = Receipt(
        firm_id=fid,
        branch_id=bid,
        payment_method_id=data.initial_payment.payment_method_id,
        customer_fullname=data.customer_fullname,
        customer_email=data.customer_email,
        customer_address=data.customer_address,
        customer_phone=data.customer_phone,
        product_name=product_name,
        serial_number="N/A",
        quantity=total_qty,
        unit_price=unit_price_placeholder,
        discount=data.discount,
        tax=data.tax,
        shipping=data.shipping,
        subtotal=item_total_base,
        net_total=money(item_total_base - data.discount),
        grand_total=base_total,
        sale_type=data.sale_type,
        goods_delivered=goods_delivered,
        status=initial_status,
        due_date=data.due_date,
        sale_currency=display_currency,
        sale_total=sale_total_display,
        sale_exchange_rate=receipt_rate,
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
        prepared_by=current_user.email,
    )

    receipt.items = item_rows
    db.add(receipt)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after receipt IntegrityError: firm_id=%s",
                fid,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The receipt conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after receipt flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing receipt: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to create receipt. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    try:
        receipt.slug = generate_slug(
            receipt.receipt_number,
            receipt.id,  # type: ignore[arg-type]
        )
    except Exception:
        await db.rollback()
        logger.exception(
            "Failed to generate slug for receipt firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create receipt. Please try again.",
        )

    payment = _apply_payment(
        receipt=receipt,
        amount_base=deposit,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Receipt commit failed or has an uncertain outcome: "
            "firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The receipt creation could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after create: firm_id=%s", fid,
        )

    if data.customer_email:
        background_tasks.add_task(
            send_receipt_email,
            receipt_number=receipt.receipt_number,
            firm_id=fid,
            mailer=mailer,
        )

    logger.info(
        "Receipt %s created: firm_id=%s branch_id=%s sale_type=%s "
        "items=%s base_total=%s %s deposit=%s %s user_id=%s",
        receipt.receipt_number, fid, bid, data.sale_type.value,
        len(item_rows), base_total, firm.base_currency.value,
        deposit, firm.base_currency.value, current_user.id,
    )

    methods_by_id = await _load_all_payment_methods_for_receipt(
        receipt, db,
    )

    return {
        "message": "Receipt created successfully.",
        "receipt": to_receipt_read(
            receipt,
            firm=firm,
            branch=branch,
            payment_method=payment_method,
            payment_methods_by_id=methods_by_id,
        ),
    }


# =============================================================================
# CREATE — quick sale
# =============================================================================

async def create_quick_sale(
    firm_slug: str,
    branch_slug: str,
    data: QuickSaleCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )
    guard_firm_state(firm)

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    payment_method = await get_firm_payment_method_by_id(
        db,
        data.payment_method_id,
        firm_country=firm.country,
    )

    item_rows, base_total, display_currency, receipt_rate = (
        _build_item_rows(
            raw_items=data.items,
            firm=firm,
            daily_exchange_rate=data.daily_exchange_rate,
        )
    )

    if base_total <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Quick sale total must be greater than 0.",
        )

    payment_currency, payment_rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.payment_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="payment",
    )

    product_name, total_qty, unit_price_placeholder = (
        _summarize_items_for_parent(item_rows)
    )

    sale_total_display = (
        base_total
        if display_currency == firm.base_currency
        else money(
            sum(
                (
                    i.line_total_foreign
                    for i in item_rows
                    if i.item_currency == display_currency
                ),
                start=Decimal("0.00"),
            )
        )
    )

    receipt = Receipt(
        firm_id=fid,
        branch_id=bid,
        payment_method_id=data.payment_method_id,
        is_bulk_daily_sale=True,
        customer_fullname=data.customer_fullname or "Walk-in customer",
        customer_email=data.customer_email,
        customer_address=data.customer_address or "In-store",
        customer_phone=data.customer_phone or "N/A",
        product_name=product_name,
        serial_number="N/A",
        quantity=total_qty,
        unit_price=unit_price_placeholder,
        discount=Decimal("0.00"),
        tax=Decimal("0.00"),
        shipping=Decimal("0.00"),
        subtotal=base_total,
        net_total=base_total,
        grand_total=base_total,
        sale_type=SaleType.IMMEDIATE,
        goods_delivered=True,
        status=PaymentStatus.PAID,
        due_date=None,
        sale_currency=display_currency,
        sale_total=sale_total_display,
        sale_exchange_rate=receipt_rate,
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
        prepared_by=current_user.email,
    )

    receipt.items = item_rows
    db.add(receipt)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after quick sale IntegrityError: "
                "firm_id=%s", fid,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The quick sale conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after quick sale flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing quick sale: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to record quick sale. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    try:
        receipt.slug = generate_slug(
            receipt.receipt_number,
            receipt.id,  # type: ignore[arg-type]
        )
    except Exception:
        await db.rollback()
        logger.exception(
            "Failed to generate slug for quick sale firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to record quick sale. Please try again.",
        )

    payment = _apply_payment(
        receipt=receipt,
        amount_base=base_total,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after quick sale commit "
                "error: firm_id=%s", fid,
            )
        logger.exception(
            "Quick sale commit failed or has an uncertain outcome: "
            "firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The quick sale could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to refresh quick sale after create: firm_id=%s", fid,
        )

    logger.info(
        "Quick sale %s recorded: firm_id=%s branch_id=%s "
        "items=%s base_total=%s %s user_id=%s",
        receipt.receipt_number, fid, bid, len(item_rows),
        base_total, firm.base_currency.value, current_user.id,
    )

    methods_by_id = await _load_all_payment_methods_for_receipt(
        receipt, db,
    )

    return {
        "message": "Quick sale recorded successfully.",
        "receipt": to_receipt_read(
            receipt,
            firm=firm,
            branch=branch,
            payment_method=payment_method,
            payment_methods_by_id=methods_by_id,
        ),
    }


# =============================================================================
# SHARED BALANCE PAYMENT
# =============================================================================

async def _record_balance_payment(
    *,
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    expected_sale_type: SaleType,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Firm, Branch, FirmPaymentMethod]:
    """Shared implementation for layaway / credit-sale balance payments."""
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    receipt = await get_receipt_by_number(db, receipt_no)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Receipt '{receipt_no}' not found for this firm.",
        )

    if receipt.sale_type != expected_sale_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Receipt '{receipt_no}' is a "
                f"{receipt.sale_type.value}, not a "
                f"{expected_sale_type.value}."
            ),
        )

    if receipt.status == PaymentStatus.PAID:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This {expected_sale_type.value} is already fully "
                f"paid."
            ),
        )

    payment_currency, payment_rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.payment_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="payment",
    )

    payment_method = await get_firm_payment_method_by_id(
        db, data.payment_method_id, firm_country=firm.country,
    )

    amount_base = money(data.amount_base)
    payment = _apply_payment(
        receipt=receipt,
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after balance payment IntegrityError: "
                "receipt_id=%s", receipt.id,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The payment conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after balance payment flush error: "
                "receipt_id=%s", receipt.id,
            )
        logger.exception(
            "Database error while flushing balance payment: "
            "receipt_id=%s", receipt.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to record payment. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: "
                "receipt_id=%s", receipt.id,
            )
        logger.exception(
            "Balance payment commit failed or has an uncertain "
            "outcome: receipt_id=%s", receipt.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The payment could not be confirmed. "
                "Check the receipt's current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after balance payment: "
            "receipt_id=%s", receipt.id,
        )

    branch = await db.get(Branch, receipt.branch_id)
    assert branch is not None

    return receipt, firm, branch, payment_method


async def record_layaway_payment(
    firm_slug: str,
    invoice_no: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    receipt, firm, branch, payment_method = await _record_balance_payment(
        firm_slug=firm_slug,
        receipt_no=invoice_no,
        data=data,
        expected_sale_type=SaleType.LAYAWAY,
        db=db,
        current_user=current_user,
    )

    logger.info(
        "Layaway payment recorded: invoice=%s amount_base=%s %s "
        "balance_due=%s goods_delivered=%s user_id=%s",
        receipt.receipt_number,
        data.amount_base, firm.base_currency.value,
        receipt.balance_due, receipt.goods_delivered,
        current_user.id,
    )

    released = (
        receipt.goods_delivered
        and receipt.balance_due == Decimal("0.00")
    )
    return {
        "message": (
            "Payment recorded successfully. Goods are released."
            if released
            else "Payment recorded successfully."
        ),
        "layaway": to_layaway_read(receipt, branch=branch),
    }


async def record_installment_payment(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    receipt, firm, branch, payment_method = await _record_balance_payment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        expected_sale_type=SaleType.CREDIT_SALE,
        db=db,
        current_user=current_user,
    )

    logger.info(
        "Installment payment recorded: receipt_no=%s amount_base=%s %s "
        "balance_due=%s user_id=%s",
        receipt.receipt_number,
        data.amount_base, firm.base_currency.value,
        receipt.balance_due, current_user.id,
    )

    return {
        "message": "Installment payment recorded successfully.",
        "installment": to_installment_read(receipt, branch=branch),
    }


# =============================================================================
# READ — single-by-kind (cash / installment / layaway)
# =============================================================================

async def _load_firm_receipt_for_kind(
    *,
    firm_slug: str,
    receipt_no: str,
    expected_sale_type: SaleType,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Branch]:
    """Resolve firm + receipt + branch + enforce sale_type."""
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    receipt = await get_receipt_by_number(db, receipt_no)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Receipt '{receipt_no}' not found for this firm.",
        )

    if receipt.sale_type != expected_sale_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Receipt '{receipt_no}' is a "
                f"{receipt.sale_type.value}, not a "
                f"{expected_sale_type.value}."
            ),
        )

    try:
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to load relations for receipt %s", receipt_no,
        )

    branch = await db.get(Branch, receipt.branch_id)
    if branch is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Branch not found for this receipt.",
        )

    return receipt, branch


async def read_cash_receipt(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> CashReceiptRead:
    receipt, branch = await _load_firm_receipt_for_kind(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        expected_sale_type=SaleType.IMMEDIATE,
        db=db,
        current_user=current_user,
    )
    return to_cash_receipt_read(receipt, branch=branch)


async def read_single_installment(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> InstallmentRead:
    receipt, branch = await _load_firm_receipt_for_kind(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        expected_sale_type=SaleType.CREDIT_SALE,
        db=db,
        current_user=current_user,
    )
    return to_installment_read(receipt, branch=branch)


async def read_single_layaway(
    firm_slug: str,
    invoice_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> LayawayRead:
    receipt, branch = await _load_firm_receipt_for_kind(
        firm_slug=firm_slug,
        receipt_no=invoice_no,
        expected_sale_type=SaleType.LAYAWAY,
        db=db,
        current_user=current_user,
    )
    return to_layaway_read(receipt, branch=branch)


# =============================================================================
# READ — list per branch (three-bucket)
# =============================================================================

async def read_receipt_per_branch(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> BranchReceiptListRead:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.branch_id) == bid)
            .order_by(col(Receipt.created_at).desc())
            .offset(skip)
            .limit(limit)
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipts. Please try again.",
        ) from exc

    immediate_sales: list[Receipt] = []
    credit_sales: list[Receipt] = []
    layaways: list[Receipt] = []

    for r in receipts:
        if r.sale_type == SaleType.IMMEDIATE:
            immediate_sales.append(r)
        elif r.sale_type == SaleType.CREDIT_SALE:
            credit_sales.append(r)
        elif r.sale_type == SaleType.LAYAWAY:
            layaways.append(r)

    return BranchReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        branch_id=bid,
        branch_no=branch.branch_no,
        immediate_sales_total=len(immediate_sales),
        credit_sales_total=len(credit_sales),
        layaways_total=len(layaways),
        immediate_sales=to_receipt_list(immediate_sales),
        credit_sales=to_receipt_list(credit_sales),
        layaways=to_layaway_list(layaways),
    )


# =============================================================================
# READ — list per firm (three-bucket)
# =============================================================================

async def list_receipt_per_firm(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> FirmReceiptListRead:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.firm_id) == fid)
            .order_by(col(Receipt.created_at).desc())
            .offset(skip)
            .limit(limit)
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipts. Please try again.",
        ) from exc

    branch_ids = {r.branch_id for r in receipts}
    branches_by_id: dict[int, Branch] = {}
    if branch_ids:
        try:
            rows = await db.execute(
                select(Branch).where(col(Branch.id).in_(branch_ids))
            )
            branches_by_id = {
                branch_id_of(b): b for b in rows.scalars().all()
            }
        except Exception:
            logger.exception(
                "Failed to batch-load branches for firm_id=%s", fid,
            )

    immediate_sales: list[Receipt] = []
    credit_sales: list[Receipt] = []
    layaways: list[Receipt] = []

    for r in receipts:
        if r.sale_type == SaleType.IMMEDIATE:
            immediate_sales.append(r)
        elif r.sale_type == SaleType.CREDIT_SALE:
            credit_sales.append(r)
        elif r.sale_type == SaleType.LAYAWAY:
            layaways.append(r)

    return FirmReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        immediate_sales_total=len(immediate_sales),
        credit_sales_total=len(credit_sales),
        layaways_total=len(layaways),
        immediate_sales=to_firm_receipt_list(
            immediate_sales, branches_by_id,
        ),
        credit_sales=to_firm_receipt_list(
            credit_sales, branches_by_id,
        ),
        layaways=[
            to_firm_layaway_list_item(
                r, branches_by_id.get(r.branch_id),
            )
            for r in layaways
        ],
    )


# =============================================================================
# READ — single generic (any sale_type)
# =============================================================================

async def read_single_receipt(
    receipt_number: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> ReceiptRead:
    receipt, firm, branch = await _load_owned_receipt(
        receipt_number, db, current_user,
    )

    try:
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to load relations for receipt=%s", receipt_number,
        )

    methods_by_id = await _load_all_payment_methods_for_receipt(
        receipt, db,
    )
    primary_method = methods_by_id.get(receipt.payment_method_id)

    return to_receipt_read(
        receipt,
        firm=firm,
        branch=branch,
        payment_method=primary_method,
        payment_methods_by_id=methods_by_id,
    )


# =============================================================================
# CSV EXPORTS
# =============================================================================

async def export_branch_receipt_csv(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[bytes, str]:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(404, f"Firm '{firm_slug}' not found")
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.branch_id) == bid)
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for CSV export branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        ) from exc

    csv_bytes = _build_receipts_csv(receipts)
    filename = (
        f"receipts-{firm.slug or fid}-branch-{branch.branch_no}.csv"
    )
    return csv_bytes, filename


async def export_firm_receipt_csv(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[bytes, str]:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(404, f"Firm '{firm_slug}' not found")
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.firm_id) == fid)
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for CSV export firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        ) from exc

    csv_bytes = _build_receipts_csv(receipts)
    filename = f"receipts-{firm.slug or fid}.csv"
    return csv_bytes, filename


def _build_receipts_csv(
    receipts: list[Receipt] | tuple[Receipt, ...],
) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    writer.writerow([
        "Receipt Number",
        "Date",
        "Sale Type",
        "Status",
        "Goods Delivered",
        "Due Date",
        "Customer Name",
        "Customer Email",
        "Customer Phone",
        "Customer Address",
        "Sale Currency",
        "Sale Total",
        "Sale Exchange Rate",
        "Base Currency",
        "Base Total",
        "Amount Paid (Base)",
        "Balance Due (Base)",
        "Is Quick Sale",
        "Prepared By",
    ])

    for r in receipts:
        writer.writerow([
            r.receipt_number,
            r.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            r.sale_type.value if hasattr(r.sale_type, "value") else r.sale_type,
            r.status.value if hasattr(r.status, "value") else r.status,
            "Yes" if r.goods_delivered else "No",
            r.due_date.isoformat() if r.due_date else "",
            r.customer_fullname,
            r.customer_email or "",
            r.customer_phone,
            r.customer_address,
            r.sale_currency.value if hasattr(r.sale_currency, "value") else r.sale_currency,
            f"{r.sale_total:.4f}",
            (
                ""
                if r.sale_exchange_rate is None
                else f"{r.sale_exchange_rate:.6f}"
            ),
            r.base_currency.value if hasattr(r.base_currency, "value") else r.base_currency,
            f"{r.base_total:.4f}",
            f"{r.amount_paid_base:.4f}",
            f"{r.balance_due:.4f}",
            "Yes" if r.is_bulk_daily_sale else "No",
            r.prepared_by,
        ])

    return buffer.getvalue().encode("utf-8")




"""Receipt routes."""

from fastapi import (
    APIRouter, BackgroundTasks, Query, Response, status,
)

from api.core.database import DBDep
from api.core.mail import MailDep
from api.receipts.logics import (
    create_quick_sale,
    create_receipt,
    export_branch_receipt_csv,
    export_firm_receipt_csv,
    list_receipt_per_firm,
    read_cash_receipt,
    read_receipt_per_branch,
    read_single_installment,
    read_single_layaway,
    read_single_receipt,
    record_installment_payment,
    record_layaway_payment,
)
from api.receipts.schemas import (
    BranchReceiptListRead,
    CashReceiptRead,
    CreateQuickSaleResponse,
    CreateReceiptResponse,
    FirmReceiptListRead,
    InstallmentCreate,
    InstallmentRead,
    LayawayRead,
    QuickSaleCreate,
    ReceiptCreate,
    ReceiptRead,
    RecordInstallmentPaymentResponse,
    RecordLayawayPaymentResponse,
)
from api.users.deps import CurrentUser


router = APIRouter(tags=["Receipts"])


# =============================================================================
# CREATE — standard receipt
# =============================================================================

@router.post(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts",
    response_model=CreateReceiptResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a receipt with one or more items",
)
async def create(
    firm_slug: str,
    branch_slug: str,
    data: ReceiptCreate,
    background_tasks: BackgroundTasks,
    db: DBDep,
    mailer: MailDep,
    current_user: CurrentUser,
):
    return await create_receipt(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        data=data,
        db=db,
        current_user=current_user,
        mailer=mailer,
        background_tasks=background_tasks,
    )


# =============================================================================
# CREATE — quick sale
# =============================================================================

@router.post(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts/quick-sale",
    response_model=CreateQuickSaleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a bulk walk-in sale",
)
async def quick_sale(
    firm_slug: str,
    branch_slug: str,
    data: QuickSaleCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await create_quick_sale(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        data=data,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# READ — single-by-kind (cash / installment / layaway)
# =============================================================================

@router.get(
    "/firms/{firm_slug}/cash-receipts/{receipt_no}",
    response_model=CashReceiptRead,
    summary="Get an immediate-sale receipt by receipt number",
)
async def cash_detail(
    firm_slug: str,
    receipt_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_cash_receipt(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/firms/{firm_slug}/installments/{receipt_no}",
    response_model=InstallmentRead,
    summary="Get a credit-sale installment by receipt number",
)
async def installment_detail(
    firm_slug: str,
    receipt_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_single_installment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/firms/{firm_slug}/layaways/{invoice_no}",
    response_model=LayawayRead,
    summary="Get a layaway's full detail by invoice number",
)
async def layaway_detail(
    firm_slug: str,
    invoice_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_single_layaway(
        firm_slug=firm_slug,
        invoice_no=invoice_no,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# PAYMENTS — layaway / installment
# =============================================================================

@router.post(
    "/firms/{firm_slug}/layaways/{invoice_no}/pay",
    response_model=RecordLayawayPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a layaway payment by invoice number",
)
async def pay_layaway(
    firm_slug: str,
    invoice_no: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_layaway_payment(
        firm_slug=firm_slug,
        invoice_no=invoice_no,
        data=data,
        db=db,
        current_user=current_user,
    )


@router.post(
    "/firms/{firm_slug}/installments/{receipt_no}/pay",
    response_model=RecordInstallmentPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a credit-sale payment by receipt number",
)
async def pay_installment(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_installment_payment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# READ — lists (three-bucket)
# =============================================================================

@router.get(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts",
    response_model=BranchReceiptListRead,
    summary="List receipts for a branch, split by sale type",
)
async def list_per_branch(
    firm_slug: str,
    branch_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    return await read_receipt_per_branch(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        db=db,
        current_user=current_user,
        skip=skip,
        limit=limit,
    )


@router.get(
    "/firms/{firm_slug}/receipts",
    response_model=FirmReceiptListRead,
    summary="List all receipts for a firm, split by sale type",
)
async def list_per_firm(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    return await list_receipt_per_firm(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        skip=skip,
        limit=limit,
    )


# =============================================================================
# READ — generic single receipt
# =============================================================================

@router.get(
    "/receipts/{receipt_number}",
    response_model=ReceiptRead,
    summary="Get a receipt's full detail (any sale type)",
)
async def read_one(
    receipt_number: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_single_receipt(
        receipt_number=receipt_number,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# CSV
# =============================================================================

@router.get(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts/csv",
    response_class=Response,
    summary="Download branch receipts as CSV",
)
async def branch_csv(
    firm_slug: str,
    branch_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    csv_bytes, filename = await export_branch_receipt_csv(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        db=db,
        current_user=current_user,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/firms/{firm_slug}/receipts/csv",
    response_class=Response,
    summary="Download firm-wide receipts as CSV",
)
async def firm_csv(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    csv_bytes, filename = await export_firm_receipt_csv(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
)



