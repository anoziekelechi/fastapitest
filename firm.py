# api/core/country.py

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


