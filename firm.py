read_receipt_per_branch will now returns 
created_at,receipt_number,total_paid

list_receipt_per_firm now returns 
created_at,branch_no,receipt_number total_paid

all receipts should allowed multi line entry

class ReceiptItemInput(SQLModel):
    item_name: str                          # e.g., "iPhone X", "Samsung A54"
    quantity: int = 1
    unit_price: Decimal                     # e.g., 200.00 or 300.00
    item_currency: Currency | None = None   # Optional: defaults to org.base_currency ("USD"), or "LRD"


class ReceiptCreate(SQLModel):
    organization_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    sale_type: SaleType = SaleType.IMMEDIATE
    daily_exchange_rate: Decimal | None = None  # Required if any item or payment is in LRD
    due_date: date | None = None
    items: list[ReceiptItemInput]               # Multiple lines on one receipt!
    initial_payment: InitialPaymentInput


# =============================================================================
# QUICK SALE — POST /firms/{fs}/branches/{bs}/receipts/quick-sale
# =============================================================================

async def create_quick_sale(
    firm_slug: str,
    branch_slug: str,
    data: QuickSaleCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record a bulk walk-in sale (no per-customer receipt issued).

    - The whole sale is paid in full in one payment.
    - Multiple line items, possibly in different currencies
      (Liberia). Each item carries its own currency + rate.
    - Base totals always in `firm.base_currency`.
    - `is_bulk_daily_sale=True` on the parent receipt, so listings
      can exclude walk-in sales from "issued receipts".

    Accounting invariants:
        receipt.base_total == sum(item.line_total_base)
        receipt.amount_paid_base == receipt.base_total  (fully paid)
        receipt.balance_due == 0
        receipt.status == PAID
        receipt.goods_delivered == True
    """
    guard_user_state(current_user)

    # ------------------------------------------------------------------
    # 1. Firm + access + state
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 2. Branch
    # ------------------------------------------------------------------
    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    # ------------------------------------------------------------------
    # 3. Payment method — must belong to the firm's country
    # ------------------------------------------------------------------
    payment_method = await get_firm_payment_method_by_id(
        db,
        data.payment_method_id,
        firm_country=firm.country,
    )

    # ------------------------------------------------------------------
    # 4. Resolve each item's currency + rate; accumulate base totals
    #
    # The `display_currency` is the currency of the first item —
    # this is what the receipt's `sale_currency` / `sale_total`
    # reflect. If items are mixed-currency, base totals are still
    # correct, but "sale side" is whatever the first item was in.
    # ------------------------------------------------------------------
    display_currency = data.items[0].item_currency
    total_base = Decimal("0.00")
    total_foreign_display = Decimal("0.00")

    # The receipt-level rate is only meaningful when the display
    # currency != base currency. For mixed-currency quick sales,
    # receipt.sale_exchange_rate reflects the FIRST item's rate.
    receipt_rate: Decimal | None = None

    item_rows: list[ReceiptItem] = []

    for idx, item in enumerate(data.items):
        item_currency, item_rate = _resolve_currency_and_rate(
            firm_country=firm.country,
            base_currency=firm.base_currency,
            chosen_currency=item.item_currency,
            provided_rate=data.daily_exchange_rate,
            context_label="item pricing",
        )

        line_foreign = _money(item.unit_price * item.quantity)
        line_base = _convert_to_base(line_foreign, item_rate)

        total_base += line_base
        if item_currency == display_currency:
            total_foreign_display += line_foreign

        if idx == 0:
            receipt_rate = item_rate

        item_rows.append(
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

    total_base = _money(total_base)
    total_foreign_display = _money(total_foreign_display)

    # ------------------------------------------------------------------
    # 5. Resolve payment currency + rate
    # ------------------------------------------------------------------
    payment_currency, payment_rate = _resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.payment_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="payment",
    )

    # ------------------------------------------------------------------
    # 6. Build the parent receipt
    #
    # Customer fields are optional here — walk-ins are anonymous.
    # Fall back to placeholders so the existing PDF template still
    # renders (template can hide the block when `is_bulk_daily_sale`).
    # ------------------------------------------------------------------
    item_count = len(item_rows)
    receipt = Receipt(
        firm_id=fid,
        branch_id=bid,
        payment_method_id=data.payment_method_id,
        is_bulk_daily_sale=True,
        customer_fullname=data.customer_fullname or "Walk-in customer",
        customer_email=data.customer_email,
        customer_address=data.customer_address or "In-store",
        customer_phone=data.customer_phone or "N/A",
        product_name=(
            f"Quick sale ({item_count} "
            f"{'item' if item_count == 1 else 'items'})"
        ),
        serial_number="N/A",
        quantity=sum(i.quantity for i in item_rows),
        unit_price=Decimal("0.00"),
        discount=Decimal("0.00"),
        tax=Decimal("0.00"),
        shipping=Decimal("0.00"),
        subtotal=total_base,
        net_total=total_base,
        grand_total=total_base,
        sale_type=SaleType.IMMEDIATE,
        goods_delivered=True,
        status=PaymentStatus.PAID,
        due_date=None,
        sale_currency=display_currency,
        sale_total=(
            total_foreign_display
            if display_currency != firm.base_currency
            else total_base
        ),
        sale_exchange_rate=receipt_rate,
        base_currency=firm.base_currency,
        base_total=total_base,
        amount_paid_base=Decimal("0.00"),
        balance_due=total_base,
        prepared_by=current_user.email,
    )

    # Attach items before add so they're flushed together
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

    # Slug depends on id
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

    # ------------------------------------------------------------------
    # 7. Single full-payment installment
    # ------------------------------------------------------------------
    payment = _apply_payment(
        receipt=receipt,
        amount_base=total_base,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    # ------------------------------------------------------------------
    # 8. Commit
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 9. Refresh with relations loaded
    # ------------------------------------------------------------------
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
        "items=%s base_total=%s %s payment_method_id=%s user_id=%s",
        receipt.receipt_number, fid, bid, item_count,
        total_base, firm.base_currency.value,
        data.payment_method_id, current_user.id,
    )

    return {
        "message": "Quick sale recorded successfully.",
        "receipt": to_receipt_read(
            receipt, firm=firm, branch=branch,
            payment_method=payment_method,
        ),
    }



def to_receipt_read(
    receipt: Receipt,
    *,
    firm: Firm | None = None,
    branch: Branch | None = None,
    payment_method: FirmPaymentMethod | None = None,
) -> ReceiptRead:
    """Assemble the full ReceiptRead with all context resolved."""
    read = ReceiptRead.model_validate(receipt)

    if firm is not None:
        read.firm_name = firm.name
        read.firm_logo_url = resolve_logo_url(firm.firm_logo_key)

    if branch is not None:
        read.branch_no = branch.branch_no

    if payment_method is not None:
        read.payment_method_name = payment_method.name

    read.payments = [
        to_receipt_payment_read(p) for p in (receipt.payments or [])
    ]
    read.items = [
        ReceiptItemRead.model_validate(i) for i in (receipt.items or [])
    ]

    return read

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
# QUICK SALE — REQUEST
# =============================================================================

class QuickSaleItemInput(BaseModel):
    """A single line item on a quick sale."""
    model_config = ConfigDict(extra="forbid")

    item_name: str = Field(..., min_length=1, max_length=150)
    quantity: int = Field(default=1, ge=1)
    unit_price: Decimal = Field(..., gt=0)
    item_currency: Currency

    @field_validator("item_name", mode="before")
    @classmethod
    def normalize_item_name(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Item name cannot be empty")
        return v.strip()


class QuickSaleCreate(BaseModel):
    """
    Create a bulk walk-in sale.

    - firm_slug, branch_slug come from the URL.
    - items: at least one line.
    - initial_payment is implicit — the full base_total is paid
      in one shot; the `payment_method_id` and `payment_currency`
      define how.
    - `daily_exchange_rate`: required if ANY item's currency is not
      the firm's base currency.
    """
    model_config = ConfigDict(extra="forbid")

    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)
    items: list[QuickSaleItemInput] = Field(..., min_length=1)

    # Optional customer snapshot — walk-ins usually leave these empty,
    # but if a customer wants their purchase tracked on their phone
    # number, fill these in.
    customer_fullname: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    customer_address: str | None = None


# =============================================================================
# QUICK SALE — RESPONSE
# =============================================================================

class ReceiptItemRead(BaseModel):
    """A single line item on a receipt."""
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


class CreateQuickSaleResponse(BaseModel):
    message: str
    receipt: ReceiptRead       # ReceiptRead must include `items`




def _resolve_currency_and_rate(
    *,
    firm_country,
    base_currency: Currency,
    chosen_currency: Currency | None,
    provided_rate: Decimal | None,
    context_label: str,
) -> tuple[Currency, Decimal | None]:
    """
    Resolve which currency a sale / payment is in and the exchange
    rate to convert to base.

    Returns:
        (currency, rate) where `rate` is:
            - `None` when currency == base (no conversion needed —
              Ghana and Nigeria always hit this branch)
            - a positive Decimal when currency != base (Liberia only)

    Raises 400 if:
        - currency not in COUNTRY_ALLOWED_CURRENCIES[firm_country]
        - currency != base and provided_rate is None or <= 0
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
        # No conversion — the sale and base currency are identical.
        # Return None so callers can store NULL, not a fake 1.000000.
        return currency, None

    if not provided_rate or provided_rate <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"daily_exchange_rate is required when "
                f"{context_label} currency is {currency.value}."
            ),
        )

    return currency, provided_rate




def _convert_to_base(
    amount: Decimal,
    rate: Decimal | None,
) -> Decimal:
    """
    Convert a foreign amount to base.

    `None` rate means "same currency" — return amount unchanged.
    """
    if rate is None or rate == Decimal("1.000000"):
        return _money(amount)
    return _money(amount / rate)


def _convert_to_foreign(
    amount_base: Decimal,
    rate: Decimal | None,
) -> Decimal:
    """Convert a base amount to foreign; `None` rate means same currency."""
    if rate is None or rate == Decimal("1.000000"):
        return _money(amount_base)
    return _money(amount_base * rate)



"""Receipt business logic."""

import csv
import io
import logging
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from fastapi import BackgroundTasks, HTTPException, status
from fastapi_mail import FastMail
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from api.core.country import (
    COUNTRY_ALLOWED_CURRENCIES,
    Currency,
    PaymentStatus,
    SaleType,
)
from api.core.media import resolve_logo_url
from api.core.slug import generate_slug
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.core.guards import guard_firm_state, guard_user_state
from api.models.firm import Branch, Firm
from api.models.firm_payment_method import FirmPaymentMethod
from api.models.receipts import Receipt, ReceiptPayment
from api.receipts.schemas import (
    AddInstallmentResponse,
    BranchReceiptListRead,
    CreateReceiptResponse,
    FirmReceiptListItemRead,
    FirmReceiptListRead,
    InstallmentCreate,
    ReceiptCreate,
    ReceiptListItemRead,
    ReceiptPaymentRead,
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
# HELPERS — currency resolution and computation
# =============================================================================

def _money(v: Decimal) -> Decimal:
    """Round to 2 dp using banker's-unfriendly HALF_UP (money convention)."""
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _resolve_currency_and_rate(
    *,
    firm_country,
    base_currency: Currency,
    chosen_currency: Currency | None,
    provided_rate: Decimal | None,
    context_label: str,
) -> tuple[Currency, Decimal]:
    """
    Resolve which currency a sale / payment is in and the exchange
    rate to convert to base.

    - `chosen_currency` defaults to `base_currency`.
    - Must be in `COUNTRY_ALLOWED_CURRENCIES[firm_country]`.
    - If chosen == base: rate = 1, no input required.
    - If chosen != base: `provided_rate` is required (cashier enters
      the live rate for LRD-type currencies).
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
        return currency, Decimal("1.000000")

    if not provided_rate or provided_rate <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"daily_exchange_rate is required when "
                f"{context_label} currency is {currency.value}."
            ),
        )

    return currency, provided_rate


def _convert_to_base(
    amount: Decimal,
    rate: Decimal,
) -> Decimal:
    """
    Convert a foreign amount to base.

    Foreign currency: divide by rate (e.g. 500 LRD / 190 = 2.63 USD).
    Rate 1 (base)     : returns amount unchanged.
    """
    if rate == Decimal("1.000000"):
        return _money(amount)
    return _money(amount / rate)


def _convert_to_foreign(
    amount_base: Decimal,
    rate: Decimal,
) -> Decimal:
    """Convert a base amount to foreign (multiply by rate)."""
    if rate == Decimal("1.000000"):
        return _money(amount_base)
    return _money(amount_base * rate)


def _calculate_totals(
    quantity: int,
    unit_price: Decimal,
    discount: Decimal,
    tax: Decimal,
    shipping: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    """subtotal, net_total, grand_total — in the sale currency."""
    subtotal = _money(Decimal(quantity) * unit_price)
    net_total = _money(subtotal - discount)
    grand_total = _money(net_total + tax + shipping)
    return subtotal, net_total, grand_total


# =============================================================================
# LOADERS
# =============================================================================

async def get_firm_payment_method_by_id(
    db: AsyncSession,
    method_id: int,
    *,
    firm_country,
) -> FirmPaymentMethod:
    """
    Fetch a FirmPaymentMethod by id, ensuring it belongs to the
    firm's country.
    """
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
    """Fetch a receipt by number. Unique at DB level."""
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


async def _load_owned_receipt(
    receipt_number: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Firm, Branch]:
    """Load receipt + firm + branch, enforcing owner/admin access."""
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
# BUILDERS — pure, no DB, no HTTP
# =============================================================================

def to_receipt_payment_read(
    payment: ReceiptPayment,
) -> ReceiptPaymentRead:
    return ReceiptPaymentRead.model_validate(payment)


def to_receipt_read(
    receipt: Receipt,
    *,
    firm: Firm | None = None,
    branch: Branch | None = None,
    payment_method: FirmPaymentMethod | None = None,
) -> ReceiptRead:
    """
    Assemble the full ReceiptRead with all context resolved.

    `payments` must already be loaded on the receipt (via
    `selectinload(Receipt.payments)` in the query, or by the caller
    doing a separate load — both patterns work).
    """
    read = ReceiptRead.model_validate(receipt)

    if firm is not None:
        read.firm_name = firm.name
        read.firm_logo_url = resolve_logo_url(firm.firm_logo_key)

    if branch is not None:
        read.branch_no = branch.branch_no

    if payment_method is not None:
        read.payment_method_name = payment_method.name

    read.payments = [
        to_receipt_payment_read(p) for p in (receipt.payments or [])
    ]

    return read


def to_receipt_list_item(receipt: Receipt) -> ReceiptListItemRead:
    return ReceiptListItemRead.model_validate(receipt)


def to_receipt_list(
    receipts: list[Receipt] | tuple[Receipt, ...],
) -> list[ReceiptListItemRead]:
    return [to_receipt_list_item(r) for r in receipts]


def to_firm_receipt_list_item(
    receipt: Receipt,
    branch: Branch | None,
) -> FirmReceiptListItemRead:
    return FirmReceiptListItemRead(
        receipt_number=receipt.receipt_number,
        branch_no=branch.branch_no if branch else "—",
        created_at=receipt.created_at,
    )


def to_firm_receipt_list(
    receipts: list[Receipt] | tuple[Receipt, ...],
    branches_by_id: dict[int, Branch],
) -> list[FirmReceiptListItemRead]:
    return [
        to_firm_receipt_list_item(r, branches_by_id.get(r.branch_id))
        for r in receipts
    ]


# =============================================================================
# PAYMENT APPLICATION — the core write primitive
# =============================================================================

def _apply_payment(
    *,
    receipt: Receipt,
    amount_base: Decimal,
    payment_currency: Currency,
    exchange_rate: Decimal,
    payment_method: FirmPaymentMethod,
) -> ReceiptPayment:
    """
    Build a ReceiptPayment row and update the receipt's running
    totals. Does NOT touch the DB — the caller adds the result and
    commits.

    Invariants enforced here:
        - amount_base > 0
        - amount_base <= receipt.balance_due
        - amount_foreign preserves exact sale_total when paying a
          foreign receipt in the same currency at the same rate.
        - receipt.status flips to PAID when balance hits 0.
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

    # Preserve exact foreign amount when paying a foreign receipt in
    # the same currency at the same rate — e.g. 500 LRD receipt paid
    # in one shot stays 500 LRD, not 499.99 from rounding.
    if (
        payment_currency == receipt.sale_currency
        and exchange_rate == receipt.sale_exchange_rate
        and amount_base == receipt.base_total
    ):
        paid_foreign = receipt.sale_total
    else:
        paid_foreign = _convert_to_foreign(amount_base, exchange_rate)

    payment = ReceiptPayment(
        receipt_id=receipt_id_of(receipt),
        payment_method_id=payment_method.id,
        payment_slip_number=ReceiptPayment.model_fields[
            "payment_slip_number"
        ].default_factory(),  # type: ignore[misc]
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=exchange_rate,
        amount_foreign=paid_foreign,
    )

    # Update running totals on the receipt (in memory; caller flushes)
    receipt.amount_paid_base = _money(
        receipt.amount_paid_base + amount_base
    )
    receipt.balance_due = _money(
        receipt.base_total - receipt.amount_paid_base
    )
    receipt.status = (
        PaymentStatus.PAID
        if receipt.balance_due == Decimal("0.00")
        else PaymentStatus.PARTIAL
    )

    # Layaway goods are released once fully paid
    if (
        receipt.sale_type == SaleType.LAYAWAY
        and receipt.balance_due == Decimal("0.00")
    ):
        receipt.goods_delivered = True

    return payment


# =============================================================================
# CREATE — POST /firms/{firm_slug}/branches/{branch_slug}/receipts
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
    """
    Create a receipt and record the initial payment.

    The receipt's `base_total` is the sale total converted to the
    firm's base currency. The initial payment reduces `balance_due`;
    for immediate sales they must equal, for credit/layaway they
    must be a strict partial.
    """
    guard_user_state(current_user)

    # ------------------------------------------------------------------
    # 1. Firm + access + state
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 2. Branch
    # ------------------------------------------------------------------
    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    # ------------------------------------------------------------------
    # 3. Resolve sale currency + rate
    # ------------------------------------------------------------------
    sale_currency, sale_rate = _resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.sale_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="sale pricing",
    )

    base_total = _convert_to_base(data.sale_total, sale_rate)

    # ------------------------------------------------------------------
    # 4. Resolve initial payment currency + rate
    #
    # Default the initial payment's daily_exchange_rate to the
    # sale's rate when the cashier didn't re-enter it.
    # ------------------------------------------------------------------
    effective_payment_rate = (
        data.initial_payment.daily_exchange_rate
        or data.daily_exchange_rate
    )

    payment_currency, payment_rate = _resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.initial_payment.payment_currency,
        provided_rate=effective_payment_rate,
        context_label="initial payment",
    )

    # ------------------------------------------------------------------
    # 5. Validate deposit amount against sale type
    # ------------------------------------------------------------------
    deposit = _money(data.initial_payment.amount_base)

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
    else:
        if deposit <= 0 or deposit >= base_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{data.sale_type.value} requires a partial "
                    f"deposit between 0 and {base_total}."
                ),
            )
        initial_status = PaymentStatus.PARTIAL
        goods_delivered = (
            True if data.sale_type == SaleType.CREDIT_SALE else False
        )

    # ------------------------------------------------------------------
    # 6. Payment method — belongs to firm's country
    # ------------------------------------------------------------------
    payment_method = await get_firm_payment_method_by_id(
        db,
        data.initial_payment.payment_method_id,
        firm_country=firm.country,
    )

    # ------------------------------------------------------------------
    # 7. Totals (in sale currency, frozen at creation)
    # ------------------------------------------------------------------
    subtotal, net_total, grand_total = _calculate_totals(
        quantity=data.quantity,
        unit_price=data.unit_price,
        discount=data.discount,
        tax=data.tax,
        shipping=data.shipping,
    )

    # ------------------------------------------------------------------
    # 8. Persist the receipt
    # ------------------------------------------------------------------
    receipt = Receipt(
        firm_id=fid,
        branch_id=bid,
        payment_method_id=data.initial_payment.payment_method_id,
        customer_fullname=data.customer_fullname,
        customer_email=data.customer_email,
        customer_address=data.customer_address,
        customer_phone=data.customer_phone,
        product_name=data.product_name,
        serial_number=data.serial_number,
        quantity=data.quantity,
        unit_price=data.unit_price,
        discount=data.discount,
        tax=data.tax,
        shipping=data.shipping,
        subtotal=subtotal,
        net_total=net_total,
        grand_total=grand_total,
        sale_type=data.sale_type,
        goods_delivered=goods_delivered,
        status=initial_status,
        due_date=data.due_date,
        sale_currency=sale_currency,
        sale_total=data.sale_total,
        sale_exchange_rate=sale_rate,
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
        prepared_by=current_user.email,
    )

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
        logger.warning(
            "Receipt creation violated a database integrity constraint: "
            "firm_id=%s", fid,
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

    # Slug depends on id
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

    # ------------------------------------------------------------------
    # 9. Apply initial payment
    # ------------------------------------------------------------------
    payment = _apply_payment(
        receipt=receipt,
        amount_base=deposit,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    # ------------------------------------------------------------------
    # 10. Commit
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 11. Refresh with payments loaded
    # ------------------------------------------------------------------
    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["payments"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after create: firm_id=%s", fid,
        )

    # ------------------------------------------------------------------
    # 12. Queue email
    # ------------------------------------------------------------------
    if data.customer_email:
        background_tasks.add_task(
            send_receipt_email,
            receipt_number=receipt.receipt_number,
            firm_id=fid,
            mailer=mailer,
        )

    logger.info(
        "Receipt %s created: firm_id=%s branch_id=%s sale_type=%s "
        "sale=%s %s base_total=%s %s deposit=%s %s user_id=%s",
        receipt.receipt_number, fid, bid, data.sale_type.value,
        data.sale_total, sale_currency.value,
        base_total, firm.base_currency.value,
        deposit, firm.base_currency.value,
        current_user.id,
    )

    return {
        "message": "Receipt created successfully.",
        "receipt": to_receipt_read(
            receipt, firm=firm, branch=branch,
            payment_method=payment_method,
        ),
    }


# =============================================================================
# ADD INSTALLMENT — POST /firms/{fs}/branches/{bs}/receipts/{rn}/payments
# =============================================================================

async def add_installment(
    firm_slug: str,
    branch_slug: str,
    receipt_number: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record an installment against an existing receipt.

    Refused when:
        - Receipt is already fully paid.
        - Receipt is an Immediate sale (single-payment by design).
    """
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

    receipt = await get_receipt_by_number(db, receipt_number)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Receipt '{receipt_number}' not found for this firm.",
        )
    rid = receipt_id_of(receipt)

    # ------------------------------------------------------------------
    # 1. State checks
    # ------------------------------------------------------------------
    if receipt.status == PaymentStatus.PAID:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This receipt is already fully paid.",
        )

    if receipt.sale_type == SaleType.IMMEDIATE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Immediate sales are paid in full at creation and "
                "cannot receive installments."
            ),
        )

    # ------------------------------------------------------------------
    # 2. Resolve payment currency + rate
    # ------------------------------------------------------------------
    payment_currency, payment_rate = _resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.payment_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="payment",
    )

    # ------------------------------------------------------------------
    # 3. Payment method
    # ------------------------------------------------------------------
    payment_method = await get_firm_payment_method_by_id(
        db,
        data.payment_method_id,
        firm_country=firm.country,
    )

    # ------------------------------------------------------------------
    # 4. Apply payment (validates amount <= balance_due)
    # ------------------------------------------------------------------
    amount_base = _money(data.amount_base)
    payment = _apply_payment(
        receipt=receipt,
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    # ------------------------------------------------------------------
    # 5. Commit
    # ------------------------------------------------------------------
    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after installment commit "
                "error: receipt_id=%s", rid,
            )
        logger.exception(
            "Installment commit failed or has an uncertain outcome: "
            "receipt_id=%s", rid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The installment could not be confirmed. "
                "Check the receipt's current state before retrying."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 6. Refresh
    # ------------------------------------------------------------------
    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["payments"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after installment: receipt_id=%s",
            rid,
        )

    logger.info(
        "Installment %s added to receipt %s: amount_base=%s %s "
        "balance_due=%s status=%s user_id=%s",
        payment.payment_slip_number, receipt.receipt_number,
        amount_base, firm.base_currency.value,
        receipt.balance_due, receipt.status.value,
        current_user.id,
    )

    read = to_receipt_read(
        receipt, firm=firm, branch=branch,
        payment_method=payment_method,
    )

    return {
        "message": "Installment recorded successfully.",
        "receipt": read,
        "payment": to_receipt_payment_read(payment),
    }


# =============================================================================
# READ — list per branch, list per firm, single receipt, CSV exports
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
        total: int = (
            await db.execute(
                select(func.count())
                .select_from(Receipt)
                .where(col(Receipt.branch_id) == bid)
            )
        ).scalar() or 0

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

    return BranchReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        branch_id=bid,
        branch_no=branch.branch_no,
        total=total,
        receipts=to_receipt_list(receipts),
    )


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
        total: int = (
            await db.execute(
                select(func.count())
                .select_from(Receipt)
                .where(col(Receipt.firm_id) == fid)
            )
        ).scalar() or 0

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

    # Batch-load branches
    branch_ids = {r.branch_id for r in receipts}
    branches_by_id: dict[int, Branch] = {}
    if branch_ids:
        try:
            branch_rows = await db.execute(
                select(Branch).where(col(Branch.id).in_(branch_ids))
            )
            branches_by_id = {
                branch_id_of(b): b for b in branch_rows.scalars().all()
            }
        except Exception:
            logger.exception(
                "Failed to batch-load branches for firm_id=%s", fid,
            )

    return FirmReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        total=total,
        receipts=to_firm_receipt_list(receipts, branches_by_id),
    )


async def read_single_receipt(
    receipt_number: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> ReceiptRead:
    receipt, firm, branch = await _load_owned_receipt(
        receipt_number, db, current_user,
    )

    # Eager-load payments for the full read
    try:
        await db.refresh(receipt, ["payments"])
    except Exception:
        logger.exception(
            "Failed to load payments for receipt=%s", receipt_number,
        )

    payment_method = await get_firm_payment_method_by_id(
        db, receipt.payment_method_id, firm_country=firm.country,
    )

    return to_receipt_read(
        receipt, firm=firm, branch=branch,
        payment_method=payment_method,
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
    """
    Serialize receipts to CSV.

    Dual-currency columns: the CSV shows both the sale-side amount
    and the base-side amount, plus the frozen line totals.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    writer.writerow([
        "Receipt Number",
        "Date",
        "Customer Name",
        "Customer Email",
        "Customer Phone",
        "Customer Address",
        "Product",
        "Serial Number",
        "Quantity",
        "Unit Price",
        "Discount",
        "Tax",
        "Shipping",
        "Subtotal",
        "Net Total",
        "Grand Total",
        "Sale Type",
        "Status",
        "Goods Delivered",
        "Due Date",
        "Sale Currency",
        "Sale Total",
        "Sale Exchange Rate",
        "Base Currency",
        "Base Total",
        "Amount Paid (Base)",
        "Balance Due (Base)",
        "Prepared By",
    ])

    for r in receipts:
        writer.writerow([
            r.receipt_number,
            r.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            r.customer_fullname,
            r.customer_email or "",
            r.customer_phone,
            r.customer_address,
            r.product_name,
            r.serial_number,
            r.quantity,
            f"{r.unit_price:.2f}",
            f"{r.discount:.2f}",
            f"{r.tax:.2f}",
            f"{r.shipping:.2f}",
            f"{r.subtotal:.2f}",
            f"{r.net_total:.2f}",
            f"{r.grand_total:.2f}",
            r.sale_type.value if hasattr(r.sale_type, "value") else r.sale_type,
            r.status.value if hasattr(r.status, "value") else r.status,
            "Yes" if r.goods_delivered else "No",
            r.due_date.isoformat() if r.due_date else "",
            r.sale_currency.value if hasattr(r.sale_currency, "value") else r.sale_currency,
            f"{r.sale_total:.4f}",
            f"{r.sale_exchange_rate:.6f}",
            r.base_currency.value if hasattr(r.base_currency, "value") else r.base_currency,
            f"{r.base_total:.4f}",
            f"{r.amount_paid_base:.4f}",
            f"{r.balance_due:.4f}",
            r.prepared_by,
        ])

    return buffer.getvalue().encode("utf-8")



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











