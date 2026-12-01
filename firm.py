#latest
# api/models/receipts.py

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean, Column, ForeignKey, Integer, Numeric, String, Text,
)
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, Relationship, SQLModel

from api.core.country import Currency, PaymentStatus, SaleType
from api.core.ids import (
    generate_payment_slip_number,
    generate_quick_sale_number,
    generate_receipt_number,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================
# RECEIPT — master bill / order
# =============================================================================

class Receipt(SQLModel, table=True):
    """
    Master receipt (bill / order OR quick-sale summary).

    Supports four sale shapes:
        - Immediate      : paid in full, goods taken
        - Credit Sale    : deposit paid, goods taken, balance owed
        - Layaway        : deposit paid, goods held until paid in full
        - Quick Sale     : bulk walk-in sale, goods taken, paid in
                           full; `is_bulk_daily_sale=True`; items
                           live in `receipt_items`

    Quick sales share the same table because they share the same
    ledger (receipt + installments + base-currency accounting).
    The `is_bulk_daily_sale` flag lets reads exclude them from the
    "issued receipts" list — they're daily till summaries, not
    individual customer receipts.
    """

    __tablename__ = "receipts"

    # ------------------------------------------------------------------
    # Identity / scope
    # ------------------------------------------------------------------
    id: int | None = Field(default=None, primary_key=True)

    firm_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("firms.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )
    branch_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("branches.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )
    payment_method_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("firm_payment_methods.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )

    receipt_number: str = Field(
        default_factory=generate_receipt_number,
        sa_column=Column(
            String(20), nullable=False, unique=True, index=True,
        ),
    )

    slug: str | None = Field(
        default=None,
        sa_column=Column(String(255), nullable=True, index=True),
    )

    # ------------------------------------------------------------------
    # Bulk walk-in sale marker
    # ------------------------------------------------------------------
    is_bulk_daily_sale: bool = Field(
        default=False,
        sa_column=Column(
            Boolean, nullable=False, server_default="0", index=True,
        ),
    )

    # ------------------------------------------------------------------
    # Customer (nullable for quick sales — walk-in customers are
    # anonymous; only walk-in's payment method is known)
    # ------------------------------------------------------------------
    customer_fullname: str = Field(
        sa_column=Column(String(200), nullable=False),
    )
    customer_email: str | None = Field(
        default=None,
        sa_column=Column(String(255), nullable=True),
    )
    customer_address: str = Field(
        sa_column=Column(Text, nullable=False),
    )
    customer_phone: str = Field(
        sa_column=Column(String(20), nullable=False),
    )

    # ------------------------------------------------------------------
    # Product details — kept for single-product receipts.
    #
    # For quick sales, these are redundant (items live in
    # `receipt_items`) and are filled with a summary: product_name =
    # "Quick sale (N items)" etc., so old PDF templates still render.
    # ------------------------------------------------------------------
    product_name: str = Field(
        sa_column=Column(String(200), nullable=False),
    )
    serial_number: str = Field(
        sa_column=Column(String(100), nullable=False),
    )
    quantity: int = Field(
        sa_column=Column(Integer, nullable=False),
    )
    unit_price: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )
    discount: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(12, 2), nullable=False, server_default="0",
        ),
    )
    tax: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(12, 2), nullable=False, server_default="0",
        ),
    )
    shipping: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(12, 2), nullable=False, server_default="0",
        ),
    )

    subtotal: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )
    net_total: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )
    grand_total: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )

    # ------------------------------------------------------------------
    # Sale state
    # ------------------------------------------------------------------
    sale_type: SaleType = Field(
        default=SaleType.IMMEDIATE,
        sa_column=Column(
            String(20), nullable=False,
            server_default=SaleType.IMMEDIATE.value,
        ),
    )
    goods_delivered: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default="1"),
    )
    status: PaymentStatus = Field(
        default=PaymentStatus.PAID,
        sa_column=Column(
            String(20), nullable=False,
            server_default=PaymentStatus.PAID.value,
        ),
    )
    due_date: date | None = Field(
        default=None,
        sa_column=Column(nullable=True, index=True),
    )

    # ------------------------------------------------------------------
    # Pricing currency (what the cashier quoted in)
    # ------------------------------------------------------------------
    sale_currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
    )
    sale_total: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )
    sale_exchange_rate: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(19, 6), nullable=True),
    )

    # ------------------------------------------------------------------
    # Accounting base currency (always firm.country's base)
    # ------------------------------------------------------------------
    base_currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
    )
    base_total: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )
    amount_paid_base: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(19, 4), nullable=False, server_default="0",
        ),
    )
    balance_due: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------
    prepared_by: str = Field(
        sa_column=Column(String(200), nullable=False),
    )
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    # ------------------------------------------------------------------
    # Relationships
    # ------------------------------------------------------------------
    branch: "Branch" = Relationship(back_populates="receipts")
    firm: "Firm" = Relationship(back_populates="receipts")
    payment_method: "FirmPaymentMethod" = Relationship(
        back_populates="receipts",
    )
    payments: list["ReceiptPayment"] = Relationship(
        back_populates="receipt",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    items: list["ReceiptItem"] = Relationship(
        back_populates="receipt",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


# =============================================================================
# RECEIPT ITEM — a line on a quick sale
# =============================================================================

class ReceiptItem(SQLModel, table=True):
    """
    A single line item on a Receipt.

    Used by quick sales (bulk walk-in). The parent `Receipt` can
    have one or many items.

    Each item carries its own currency and exchange rate because
    a quick sale can mix currencies (Liberia: some items priced in
    USD, some in LRD — cashier records both).

    Line totals are frozen at creation. Never recomputed on read —
    the parent receipt's `base_total` must equal the sum of
    `line_total_base` across all its items.
    """

    __tablename__ = "receipt_items"

    id: int | None = Field(default=None, primary_key=True)

    receipt_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("receipts.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )

    # Free-text item name. If you later introduce a `products`
    # catalogue, add:
    #   product_id: int | None = Field(
    #       default=None,
    #       sa_column=Column(
    #           Integer,
    #           ForeignKey("products.id", ondelete="SET NULL"),
    #           nullable=True,
    #           index=True,
    #       ),
    #   )
    item_name: str = Field(
        sa_column=Column(String(150), nullable=False, index=True),
    )
    quantity: int = Field(
        default=1,
        sa_column=Column(Integer, nullable=False, server_default="1"),
    )

    unit_price: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )
    item_currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
    )
    exchange_rate: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(19, 6), nullable=True),
    )

    # Frozen line totals
    line_total_foreign: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )
    line_total_base: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )

    created_at: datetime = Field(default_factory=_utcnow)

    # Relationships
    receipt: "Receipt" = Relationship(back_populates="items")

#old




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

from api.core.country import (
    Currency,
    PaymentStatus,
    SaleType,
)
from api.core.validators import (
    normalize_email,
    validate_customer_fullname,
    validate_international_phone,
)


# =============================================================================
# REQUEST — CREATE
# =============================================================================

class InitialPaymentInput(BaseModel):
    """
    The initial payment made at receipt creation.

    Every sale requires at least a deposit — an "immediate" sale
    requires the deposit to equal the full total.
    """
    model_config = ConfigDict(extra="forbid")

    amount_base: Decimal = Field(..., ge=0)
    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)


class ReceiptCreate(BaseModel):
    """
    Create a receipt.

    `firm_slug`, `branch_slug` come from the URL.
    `sale_currency` defaults to the firm's base currency.
    """
    model_config = ConfigDict(extra="forbid")

    # Customer
    customer_fullname: str
    customer_email: str | None = None
    customer_address: str = Field(..., min_length=5)
    customer_phone: str

    # Product
    product_name: str = Field(..., min_length=1, max_length=200)
    serial_number: str = Field(..., min_length=1, max_length=100)
    quantity: int = Field(..., gt=0)
    unit_price: Decimal = Field(..., gt=0)
    discount: Decimal = Field(default=Decimal("0.00"), ge=0)
    tax: Decimal = Field(default=Decimal("0.00"), ge=0)
    shipping: Decimal = Field(default=Decimal("0.00"), ge=0)

    # Sale
    sale_type: SaleType = SaleType.IMMEDIATE
    sale_currency: Currency | None = None
    sale_total: Decimal = Field(..., gt=0)
    daily_exchange_rate: Decimal | None = Field(None, gt=0)
    due_date: date | None = None

    # Initial payment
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

    @field_validator("product_name", "serial_number", mode="before")
    @classmethod
    def validate_str_field(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Field cannot be empty")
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


class InstallmentCreate(BaseModel):
    """
    Record an installment against an existing receipt.
    """
    model_config = ConfigDict(extra="forbid")

    amount_base: Decimal = Field(..., gt=0)
    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)


# =============================================================================
# READ
# =============================================================================

class ReceiptPaymentRead(BaseModel):
    """A single installment slip."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    payment_slip_number: str
    payment_method_id: int

    amount_base: Decimal
    payment_currency: Currency
    exchange_rate: Decimal
    amount_foreign: Decimal

    created_at: datetime

    @field_serializer(
        "amount_base", "exchange_rate", "amount_foreign",
    )
    def serialize_decimal(self, v: Decimal) -> str:
        return f"{v:.4f}"


class ReceiptRead(BaseModel):
    """
    Full receipt detail, including the installment ledger.
    """
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    branch_id: int
    payment_method_id: int
    receipt_number: str
    slug: str | None = None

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
    sale_exchange_rate: Decimal

    base_currency: Currency
    base_total: Decimal
    amount_paid_base: Decimal
    balance_due: Decimal

    prepared_by: str
    created_at: datetime
    updated_at: datetime

    payments: list[ReceiptPaymentRead] = []

    # Denormalized context (populated by the builder)
    branch_no: str | None = None
    firm_name: str | None = None
    firm_logo_url: str | None = None
    payment_method_name: str | None = None

    @field_serializer(
        "unit_price", "discount", "tax", "shipping",
        "subtotal", "net_total", "grand_total",
        "sale_total", "sale_exchange_rate",
        "base_total", "amount_paid_base", "balance_due",
    )
    def serialize_decimal(self, v: Decimal) -> str:
        return f"{v:.2f}"


# =============================================================================
# LIST — compact views
# =============================================================================

class ReceiptListItemRead(BaseModel):
    """Compact row for a branch's receipt list."""
    model_config = ConfigDict(from_attributes=True)

    receipt_number: str
    created_at: datetime


class BranchReceiptListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    branch_id: int
    branch_no: str
    total: int
    receipts: list[ReceiptListItemRead]


class FirmReceiptListItemRead(BaseModel):
    """Compact row for a firm-wide list — adds branch_no."""
    receipt_number: str
    branch_no: str
    created_at: datetime


class FirmReceiptListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    total: int
    receipts: list[FirmReceiptListItemRead]


# =============================================================================
# RESPONSE ENVELOPES
# =============================================================================

class CreateReceiptResponse(BaseModel):
    message: str
    receipt: ReceiptRead


class AddInstallmentResponse(BaseModel):
    message: str
    receipt: ReceiptRead
    payment: ReceiptPaymentRead


class ReceiptCsvResponse(BaseModel):
    filename: str
    row_count: int





"""Human-friendly identifier generators."""

import secrets
import string


_ALPHABET = string.ascii_uppercase + string.digits  # A–Z + 0–9


def _random_block(length: int) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def generate_receipt_number() -> str:
    """
    Generate a receipt number like 'INV-A1B2C3'.

    - 6 alphanumeric characters → ~2.2 billion combinations.
    - DB enforces uniqueness; if a collision happens, the flush
      raises IntegrityError and the caller sees a 409.
    - Short enough to read over the phone, long enough to avoid
      guessing.
    """
    return f"INV-{_random_block(6)}"


def generate_payment_slip_number() -> str:
    """
    Generate a payment slip number like 'PAY-X9Y8Z7'.

    Unique per receipt via the `(receipt_id, payment_slip_number)`
    constraint on `receipt_payments`.
    """
    return f"PAY-{_random_block(6)}"# api/core/country.py

from enum import Enum
from decimal import Decimal


class Country(str, Enum):
    LIBERIA = "Liberia"
    GHANA = "Ghana"
    NIGERIA = "Nigeria"


class Currency(str, Enum):
    USD = "USD"
    LRD = "LRD"
    GHS = "GHS"
    NGN = "NGN"


class SaleType(str, Enum):
    IMMEDIATE = "Immediate"
    CREDIT_SALE = "Credit Sale"
    LAYAWAY = "Layaway"


class PaymentStatus(str, Enum):
    PAID = "Paid"
    PARTIAL = "Partial"


COUNTRY_BASE_CURRENCY: dict[Country, Currency] = {
    Country.LIBERIA: Currency.USD,
    Country.GHANA: Currency.GHS,
    Country.NIGERIA: Currency.NGN,
}

COUNTRY_ALLOWED_CURRENCIES: dict[Country, list[Currency]] = {
    Country.LIBERIA: [Currency.USD, Currency.LRD],
    Country.GHANA: [Currency.GHS],
    Country.NIGERIA: [Currency.NGN],
}





"""Receipt and installment models."""

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import Column, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, Relationship, SQLModel

from api.core.country import (
    Currency,
    PaymentStatus,
    SaleType,
)
from api.core.ids import (
    generate_receipt_number,
    generate_payment_slip_number,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================
# RECEIPT — master bill / order
# =============================================================================

class Receipt(SQLModel, table=True):
    """
    Master receipt (bill / order).

    Supports three sale types:
        - Immediate      : paid in full, goods taken
        - Credit Sale    : deposit paid, goods taken, balance owed
        - Layaway        : deposit paid, goods held until paid in full

    Dual-currency model:
        - `sale_currency` / `sale_total` / `sale_exchange_rate` —
          what the cashier priced in (may be USD, LRD, GHS, NGN).
        - `base_currency` / `base_total` / `amount_paid_base` /
          `balance_due` — the accounting side, always in the firm's
          base currency. All balance arithmetic is done in base.

    Frozen line items:
        The `quantity`, `unit_price`, `discount`, `tax`, `shipping`,
        `subtotal`, `net_total`, `grand_total` fields capture the
        state at creation. They are NOT recomputed on read.

    Children:
        `ReceiptPayment` rows record each installment (including the
        initial deposit). The `payments` relationship is the ledger.
    """

    __tablename__ = "receipts"

    # ------------------------------------------------------------------
    # Identity / scope
    # ------------------------------------------------------------------
    id: int | None = Field(default=None, primary_key=True)

    firm_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("firms.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )
    branch_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("branches.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )
    payment_method_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("firm_payment_methods.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )

    receipt_number: str = Field(
        default_factory=generate_receipt_number,
        sa_column=Column(
            String(20),
            nullable=False,
            unique=True,
            index=True,
        ),
    )

    slug: str | None = Field(
        default=None,
        sa_column=Column(String(255), nullable=True, index=True),
    )

    # ------------------------------------------------------------------
    # Customer
    # ------------------------------------------------------------------
    customer_fullname: str = Field(
        sa_column=Column(String(200), nullable=False),
    )
    customer_email: str | None = Field(
        default=None,
        sa_column=Column(String(255), nullable=True),
    )
    customer_address: str = Field(
        sa_column=Column(Text, nullable=False),
    )
    customer_phone: str = Field(
        sa_column=Column(String(20), nullable=False),
    )

    # ------------------------------------------------------------------
    # Product (single line — extend to a ReceiptLine later if needed)
    # ------------------------------------------------------------------
    product_name: str = Field(
        sa_column=Column(String(200), nullable=False),
    )
    serial_number: str = Field(
        sa_column=Column(String(100), nullable=False),
    )
    quantity: int = Field(
        sa_column=Column(Integer, nullable=False),
    )
    unit_price: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )
    discount: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(12, 2), nullable=False, server_default="0",
        ),
    )
    tax: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(12, 2), nullable=False, server_default="0",
        ),
    )
    shipping: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(12, 2), nullable=False, server_default="0",
        ),
    )

    # ------------------------------------------------------------------
    # Frozen line totals (computed once, never recomputed)
    # ------------------------------------------------------------------
    subtotal: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )
    net_total: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )
    grand_total: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
    )

    # ------------------------------------------------------------------
    # Sale state
    # ------------------------------------------------------------------
    sale_type: SaleType = Field(
        default=SaleType.IMMEDIATE,
        sa_column=Column(
            String(20), nullable=False,
            server_default=SaleType.IMMEDIATE.value,
        ),
    )
    goods_delivered: bool = Field(
        default=True,
        sa_column=Column(Integer, nullable=False, server_default="1"),
    )
    status: PaymentStatus = Field(
        default=PaymentStatus.PAID,
        sa_column=Column(
            String(20), nullable=False,
            server_default=PaymentStatus.PAID.value,
        ),
    )
    due_date: date | None = Field(
        default=None,
        sa_column=Column(nullable=True, index=True),
    )

    # ------------------------------------------------------------------
    # Pricing currency (what the cashier quoted in)
    # ------------------------------------------------------------------
    sale_currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
    )
    sale_total: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )
    sale_exchange_rate: Decimal = Field(
        default=Decimal("1.000000"),
        sa_column=Column(
            Numeric(19, 6), nullable=False, server_default="1.000000",
        ),
    )

    # ------------------------------------------------------------------
    # Accounting base currency (always firm.country's base)
    # ------------------------------------------------------------------
    base_currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
    )
    base_total: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )
    amount_paid_base: Decimal = Field(
        default=Decimal("0.00"),
        sa_column=Column(
            Numeric(19, 4), nullable=False, server_default="0",
        ),
    )
    balance_due: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------
    prepared_by: str = Field(
        sa_column=Column(String(200), nullable=False),
    )
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    # ------------------------------------------------------------------
    # Relationships
    # ------------------------------------------------------------------
    branch: "Branch" = Relationship(back_populates="receipts")
    firm: "Firm" = Relationship(back_populates="receipts")
    payment_method: "FirmPaymentMethod" = Relationship(
        back_populates="receipts",
    )
    payments: list["ReceiptPayment"] = Relationship(
        back_populates="receipt",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


# =============================================================================
# RECEIPT PAYMENT — installment slip
# =============================================================================

class ReceiptPayment(SQLModel, table=True):
    """
    A single installment against a receipt.

    Both immediate sales (one payment) and credit/layaway sales
    (initial deposit + subsequent installments) produce rows here.
    The receipt's `amount_paid_base` and `balance_due` are the
    running aggregate; this table is the ledger.

    Same dual-currency model as the parent receipt:
        - `payment_currency` / `amount_foreign` /
          `exchange_rate` — what the customer handed over.
        - `amount_base` — the accounting equivalent that reduces
          `receipt.balance_due`.
    """

    __tablename__ = "receipt_payments"

    __table_args__ = (
        UniqueConstraint(
            "receipt_id", "payment_slip_number",
            name="uq_receipt_payments_receipt_slip",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)

    receipt_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("receipts.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    payment_method_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("firm_payment_methods.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )

    payment_slip_number: str = Field(
        default_factory=generate_payment_slip_number,
        sa_column=Column(
            String(20), nullable=False, index=True,
        ),
    )

    # Accounting base equivalent (reduces `receipt.balance_due`)
    amount_base: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )

    # What the customer actually handed over
    payment_currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
    )
    exchange_rate: Decimal = Field(
        default=Decimal("1.000000"),
        sa_column=Column(
            Numeric(19, 6), nullable=False, server_default="1.000000",
        ),
    )
    amount_foreign: Decimal = Field(
        sa_column=Column(Numeric(19, 4), nullable=False),
    )

    # Audit
    created_at: datetime = Field(default_factory=_utcnow)

    # Relationships
    receipt: "Receipt" = Relationship(back_populates="payments")
    payment_method: "FirmPaymentMethod" = Relationship()



# Receipt model — updated field

sale_exchange_rate: Decimal | None = Field(
    default=None,
    sa_column=Column(
        Numeric(19, 6),
        nullable=True,           # <-- allow NULL
        # no server_default — NULL is the "not applicable" value
    ),
)




# ReceiptPayment model — updated field

exchange_rate: Decimal | None = Field(
    default=None,
    sa_column=Column(
        Numeric(19, 6),
        nullable=True,
    ),
)


