ef validate_local_phone(value: str) -> str:
    """
    Validate and normalize a required local phone number.

    Rules:
        - Required: None and blank values are invalid.
        - Allows spaces, hyphens, parentheses, and periods
          as separators.
        - Must start with '0'.
        - Must contain 10 or 11 digits after normalization.
        - Rejects international phone number format.

    Returns:
        str: Normalized local phone number.

    Raises:
        ValueError: If the phone number is invalid.
    """
    if not value or not value.strip():
        raise ValueError("Phone number cannot be empty.")

    value = value.strip()

    if value.startswith("+"):
        raise ValueError(
            "This field accepts local format only. "
            "Use the international phone validator for "
            "numbers such as '+2347031246117'."
        )

    # Remove permitted separators.
    cleaned = re.sub(r"[\s().-]", "", value)

    if not cleaned.isdigit():
        raise ValueError(
            "Phone number must contain digits only, "
            "apart from spaces, hyphens, parentheses, "
            "or periods used as separators."
        )

    if not cleaned.startswith("0"):
        raise ValueError(
            "Local phone number must start with '0'."
        )

    if len(cleaned) not in (10, 11):
        raise ValueError(
            "Local phone number must contain "
            "10 or 11 digits."
        )

    return cleaned

def normalize_user_message(value: str, field_name: str = "Message") -> str:
    """
    Normalize text blocks (messages, details, deals) by collapsing multiple spaces,
    trimming padding, and ensuring dynamic error reporting for empty fields.
    Keeps original letter casing.
    """
    if not value or not value.strip():
        raise ValueError(f"{field_name} cannot be empty")
        
    # Collapse multiple consecutive spaces/tabs, but preserve newlines
    cleaned = re.sub(r"[ \t]+", " ", value.strip())
    
    return cleaned










"""Receivables / debtors schemas."""

from datetime import date, datetime
from decimal import Decimal






from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
)

from api.core.country import Currency, PaymentStatus
from api.receipts.schemas import (
    ReceiptItemRead,
    ReceiptPaymentRead,
    ReceiptRead,
)


# =============================================================================
# READ — DEBTOR SUMMARY (list row)
# =============================================================================

class DebtorSummaryRead(BaseModel):
    """
    One row in the "who owes me money?" list.

    Grouped by `customer_phone` — a phone is the debtor's identity
    when the customer has no formal account. A customer who bought
    on credit three times shows as one row with `open_receipts_count=3`.
    """
    full_name: str
    phone: str
    email: str | None = None
    address: str | None = None

    base_currency: Currency

    total_credit_purchases: Decimal
    total_paid: Decimal
    total_balance_due: Decimal

    open_receipts_count: int
    next_due_date: date | None = None
    is_overdue: bool
    days_overdue: int

    @field_serializer(
        "total_credit_purchases", "total_paid", "total_balance_due",
    )
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


class DebtorListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency
    total: int
    overdue_count: int
    debtors: list[DebtorSummaryRead]


# =============================================================================
# READ — DEBTOR STATEMENT (single debtor)
# =============================================================================

class DebtorReceiptDetailRead(BaseModel):
    """
    One credit receipt in a debtor's statement.

    Includes the full item ledger and payment history so the
    customer can see exactly what they bought and what they've paid.
    """
    receipt_number: str
    created_at: datetime
    due_date: date | None = None
    is_overdue: bool

    base_total: Decimal
    amount_paid_base: Decimal
    balance_due: Decimal
    status: PaymentStatus

    items: list[ReceiptItemRead] = []
    payments: list[ReceiptPaymentRead] = []

    @field_serializer("base_total", "amount_paid_base", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


class DebtorStatementRead(BaseModel):
    """Full statement for one debtor (identified by phone)."""
    firm_id: int
    firm_name: str
    firm_slug: str | None = None

    full_name: str
    phone: str
    email: str | None = None
    address: str | None = None

    base_currency: Currency
    total_balance_due: Decimal
    overdue_amount: Decimal
    credit_receipts_count: int

    credit_receipts: list[DebtorReceiptDetailRead]

    @field_serializer("total_balance_due", "overdue_amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


# =============================================================================
# RESPONSE ENVELOPES
# =============================================================================

class RecordDebtorPaymentResponse(BaseModel):
    """
    Response for `record_debtor_payment`.

    The request body is `InstallmentCreate` (shared with the
    installment endpoint — same operation, different context).
    """
    message: str
    receipt: ReceiptRead
    payment: ReceiptPaymentRead





"""Receivables helpers — pure date arithmetic, no DB, no HTTP."""

from datetime import date
from decimal import Decimal


def is_overdue(
    due_date: date | None,
    balance_due: Decimal,
    today: date,
) -> bool:
    """
    A receipt is overdue only if it still has an outstanding balance
    AND its due date has passed.
    """
    if due_date is None or balance_due <= 0:
        return False
    return due_date < today


def days_overdue(due_date: date | None, today: date) -> int:
    """Days past the due date; 0 if not overdue or no due date."""
    if due_date is None:
        return 0
    delta = (today - due_date).days
    return delta if delta > 0 else 0





"""Receivables builders — pure assembly, no DB, no HTTP."""

from decimal import Decimal

from api.core.country import Currency, PaymentStatus
from api.models.receipts import Receipt
from api.receipts.builders import (
    to_receipt_item_read,
    to_receipt_payment_read,
)
from api.receivables.helpers import days_overdue, is_overdue
from api.receivables.schemas import (
    DebtorReceiptDetailRead,
    DebtorSummaryRead,
)
from datetime import date


def to_debtor_summary_read(
    *,
    full_name: str | None,
    phone: str,
    email: str | None,
    address: str | None,
    base_currency: Currency,
    total_credit: Decimal,
    total_paid: Decimal,
    total_due: Decimal,
    open_count: int,
    earliest_due_date: date | None,
    today: date,
) -> DebtorSummaryRead:
    """
    Assemble one debtor summary row.

    Fed from a single row of the aggregate query — callers extract
    the individual columns before invoking.
    """
    overdue = is_overdue(earliest_due_date, total_due, today)

    return DebtorSummaryRead(
        full_name=full_name or "Unknown Customer",
        phone=phone,
        email=email,
        address=address,
        base_currency=base_currency,
        total_credit_purchases=total_credit,
        total_paid=total_paid,
        total_balance_due=total_due,
        open_receipts_count=int(open_count),
        next_due_date=earliest_due_date,
        is_overdue=overdue,
        days_overdue=days_overdue(earliest_due_date, today),
    )


def to_debtor_receipt_detail_read(
    receipt: Receipt,
    *,
    payment_methods_by_id: dict[int, str],
    today: date,
) -> DebtorReceiptDetailRead:
    """
    Assemble one receipt row for a debtor's statement.

    `payment_methods_by_id` maps method id → method name. The caller
    batch-loads these once per statement (no per-receipt queries).
    """
    od = is_overdue(receipt.due_date, receipt.balance_due, today)

    return DebtorReceiptDetailRead(
        receipt_number=receipt.receipt_number,
        created_at=receipt.created_at,
        due_date=receipt.due_date,
        is_overdue=od,
        base_total=receipt.base_total,
        amount_paid_base=receipt.amount_paid_base,
        balance_due=receipt.balance_due,
        status=receipt.status,
        items=[
            to_receipt_item_read(i) for i in (receipt.items or [])
        ],
        payments=[
            to_receipt_payment_read(
                p,
                payment_method_name=payment_methods_by_id.get(
                    p.payment_method_id,
                ),
            )
            for p in (receipt.payments or [])
        ],
    )



"""Receivables / debtors business logic."""

import logging
from datetime import date
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from api.core.country import PaymentStatus, SaleType
from api.core.guards import guard_user_state
from api.core.services import DEBTORS_SERVICE_CODE, RECEIPT_SERVICE_CODE
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.models.firm_payment_method import FirmPaymentMethod
from api.models.receipts import Receipt
from api.receipts.builders import (
    to_receipt_payment_read,
    to_receipt_read,
)
from api.receipts.helpers import money, resolve_currency_and_rate
from api.receipts.logics import (
    _apply_payment,
    get_firm_payment_method_by_id,
    get_receipt_by_number,
)
from api.receipts.schemas import InstallmentCreate
from api.receivables.builders import (
    to_debtor_receipt_detail_read,
    to_debtor_summary_read,
)
from api.receivables.helpers import is_overdue
from api.receivables.schemas import (
    DebtorListRead,
    DebtorStatementRead,
)
from api.subscriptions.logics.access import (
    assert_firm_has_active_service,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


# =============================================================================
# HELPERS
# =============================================================================

async def _load_debtor_scope(
    *,
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
):
    """
    Resolve the firm, enforce owner/admin access, and verify the
    firm has an active Debtors subscription.

    Used by the two read endpoints (list + statement). Write
    endpoints (`record_debtor_payment`) require the Receipt service
    instead — that's a product-fulfillment concern, not the
    debtors-tracking feature.

    Returns (firm, firm_id).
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

    # Debtors tracking requires the paid/trial Debtors subscription.
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=DEBTORS_SERVICE_CODE,
    )

    return firm, fid


# =============================================================================
# LIST — active debtors grouped by phone
# =============================================================================

async def list_active_debtors(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    overdue_only: bool = False,
) -> DebtorListRead:
    """
    List debtors who still owe money on credit sales.

    Grouping rule: one row per `customer_phone`. A customer who
    bought on credit 3 times appears once, with `open_receipts_count=3`
    and the sum of all their balances.

    Notes:
        - Only `sale_type == CREDIT_SALE` receipts with
          `balance_due > 0` count.
        - Walk-in quick sales (is_bulk_daily_sale=True) are never
          credit sales — excluded by the sale_type filter.
        - Rows with no phone number are excluded (can't identify
          the debtor without one).
    """
    firm, fid = await _load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    today = date.today()

    # ------------------------------------------------------------------
    # 1. Aggregate: one row per customer_phone
    # ------------------------------------------------------------------
    try:
        result = await db.execute(
            select(
                col(Receipt.customer_phone).label("phone"),
                func.max(col(Receipt.customer_fullname)).label("full_name"),
                func.max(col(Receipt.customer_email)).label("email"),
                func.max(col(Receipt.customer_address)).label("address"),
                func.sum(col(Receipt.base_total)).label("total_credit"),
                func.sum(col(Receipt.amount_paid_base)).label("total_paid"),
                func.sum(col(Receipt.balance_due)).label("total_due"),
                func.count(col(Receipt.id)).label("open_count"),
                func.min(col(Receipt.due_date)).label("earliest_due_date"),
            )
            .where(
                col(Receipt.firm_id) == fid,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(Receipt.balance_due) > 0,
                col(Receipt.customer_phone).isnot(None),
                col(Receipt.customer_phone) != "",
            )
            .group_by(col(Receipt.customer_phone))
            .order_by(func.min(col(Receipt.due_date)).asc())
        )
        rows = list(result.all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtor summary for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtors. Please try again.",
        ) from exc

    # ------------------------------------------------------------------
    # 2. Build the summary rows
    # ------------------------------------------------------------------
    debtors = []
    overdue_count = 0

    for r in rows:
        summary = to_debtor_summary_read(
            full_name=r.full_name,
            phone=r.phone,
            email=r.email,
            address=r.address,
            base_currency=firm.base_currency,
            total_credit=r.total_credit,
            total_paid=r.total_paid,
            total_due=r.total_due,
            open_count=r.open_count,
            earliest_due_date=r.earliest_due_date,
            today=today,
        )

        if summary.is_overdue:
            overdue_count += 1

        if overdue_only and not summary.is_overdue:
            continue

        debtors.append(summary)

    return DebtorListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total=len(debtors),
        overdue_count=overdue_count,
        debtors=debtors,
    )


# =============================================================================
# READ — single debtor statement
# =============================================================================

async def get_debtor_statement(
    firm_slug: str,
    customer_phone: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> DebtorStatementRead:
    """
    Full statement for one debtor identified by their phone.

    Includes every credit receipt, every item on each receipt,
    and every payment recorded against each receipt.
    """
    firm, fid = await _load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    normalized_phone = customer_phone.strip()

    # ------------------------------------------------------------------
    # 1. Load all credit receipts for this phone
    # ------------------------------------------------------------------
    try:
        result = await db.execute(
            select(Receipt)
            .where(
                col(Receipt.firm_id) == fid,
                col(Receipt.customer_phone) == normalized_phone,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
            )
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtor statement firm_id=%s phone=%s",
            fid, normalized_phone,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtor statement. Please try again.",
        ) from exc

    if not receipts:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No credit records found for this phone number.",
        )

    # ------------------------------------------------------------------
    # 2. Eager-load items and payments per receipt
    #
    # Per-receipt refresh is bounded by "how many credit sales has
    # one customer made" — usually < 50. For a debtor with hundreds
    # of receipts, this becomes 2N queries; the fix is a single
    # `selectinload(Receipt.items)` + `selectinload(Receipt.payments)`
    # batch query. Left as-is until it actually matters.
    # ------------------------------------------------------------------
    for r in receipts:
        try:
            await db.refresh(r, ["items", "payments"])
        except Exception:
            logger.exception(
                "Failed to load relations for receipt=%s",
                r.receipt_number,
            )

    # ------------------------------------------------------------------
    # 3. Batch-load payment method names (one query)
    # ------------------------------------------------------------------
    method_ids = set()
    for r in receipts:
        method_ids.add(r.payment_method_id)
        for p in (r.payments or []):
            method_ids.add(p.payment_method_id)

    methods_by_id: dict[int, str] = {}
    if method_ids:
        try:
            rows = await db.execute(
                select(FirmPaymentMethod)
                .where(col(FirmPaymentMethod.id).in_(method_ids))
            )
            methods_by_id = {
                m.id: m.name
                for m in rows.scalars().all()
                if m.id is not None
            }
        except Exception:
            logger.exception(
                "Failed to load payment methods for firm_id=%s", fid,
            )

    # ------------------------------------------------------------------
    # 4. Aggregate + build
    # ------------------------------------------------------------------
    today = date.today()
    total_balance_due = Decimal("0.00")
    overdue_amount = Decimal("0.00")

    receipt_details = []
    for r in receipts:
        total_balance_due += r.balance_due
        if is_overdue(r.due_date, r.balance_due, today):
            overdue_amount += r.balance_due

        receipt_details.append(
            to_debtor_receipt_detail_read(
                r,
                payment_methods_by_id=methods_by_id,
                today=today,
            )
        )

    latest = receipts[0]

    return DebtorStatementRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        full_name=latest.customer_fullname or "Unknown Customer",
        phone=normalized_phone,
        email=latest.customer_email,
        address=latest.customer_address,
        base_currency=firm.base_currency,
        total_balance_due=money(total_balance_due),
        overdue_amount=money(overdue_amount),
        credit_receipts_count=len(receipts),
        credit_receipts=receipt_details,
    )


# =============================================================================
# RECORD BALANCE PAYMENT
# =============================================================================

async def record_debtor_payment(
    firm_slug: str,
    receipt_number: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record a balance payment against a specific credit receipt.

    Gated on the **Receipt** service, not Debtors:
        Collecting money for a sold product is fulfillment, not a
        debtors-tracking feature. A firm whose Debtors subscription
        lapsed can still collect what customers owe them.

    Refused when:
        - Receipt isn't a Credit Sale
        - Receipt is already fully paid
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

    # Collecting money for a receipt requires the Receipt service.
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )

    receipt = await get_receipt_by_number(db, receipt_number)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Receipt '{receipt_number}' not found for this firm.",
        )

    if receipt.sale_type != SaleType.CREDIT_SALE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This receipt is not a Credit Sale.",
        )

    if receipt.balance_due <= 0 or receipt.status == PaymentStatus.PAID:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This receipt is already paid in full.",
        )

    # ------------------------------------------------------------------
    # Resolve payment currency + method
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Apply payment, flush, commit
    # ------------------------------------------------------------------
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
                "Rollback failed after debtor payment IntegrityError: "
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
                "Rollback failed after debtor payment flush error: "
                "receipt_id=%s", receipt.id,
            )
        logger.exception(
            "Database error while flushing debtor payment: receipt_id=%s",
            receipt.id,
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
            "Debtor payment commit failed or has an uncertain outcome: "
            "receipt_id=%s", receipt.id,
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
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after debtor payment: "
            "receipt_id=%s", receipt.id,
        )

    logger.info(
        "Debtor payment %s recorded: receipt=%s amount_base=%s %s "
        "balance_due=%s status=%s user_id=%s",
        payment.payment_slip_number, receipt.receipt_number,
        amount_base, firm.base_currency.value,
        receipt.balance_due, receipt.status.value, current_user.id,
    )

    return {
        "message": "Payment recorded successfully.",
        "receipt": to_receipt_read(
            receipt,
            firm=firm,
            payment_method=payment_method,
        ),
        "payment": to_receipt_payment_read(
            payment, payment_method_name=payment_method.name,
        ),
    }



"""Receivables / debtors routes."""

from fastapi import APIRouter, Query, status

from api.deps import CurrentUser, DBDep
from api.receipts.schemas import InstallmentCreate
from api.receivables.logics import (
    get_debtor_statement,
    list_active_debtors,
    record_debtor_payment,
)
from api.receivables.schemas import (
    DebtorListRead,
    DebtorStatementRead,
    RecordDebtorPaymentResponse,
)


router = APIRouter(tags=["Receivables"])


# =============================================================================
# LIST DEBTORS
# =============================================================================

@router.get(
    "/firms/{firm_slug}/receivables/debtors",
    response_model=DebtorListRead,
    summary="List debtors who owe on credit sales",
)
async def list_debtors(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    overdue_only: bool = Query(
        default=False,
        description="Return only debtors whose earliest due date has passed",
    ),
):
    return await list_active_debtors(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        overdue_only=overdue_only,
    )


# =============================================================================
# DEBTOR STATEMENT
# =============================================================================

@router.get(
    "/firms/{firm_slug}/receivables/debtors/{customer_phone}",
    response_model=DebtorStatementRead,
    summary="Full credit statement for one debtor (by phone)",
)
async def get_debtor(
    firm_slug: str,
    customer_phone: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await get_debtor_statement(
        firm_slug=firm_slug,
        customer_phone=customer_phone,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# RECORD BALANCE PAYMENT
# =============================================================================

@router.post(
    "/firms/{firm_slug}/receivables/receipts/{receipt_number}/pay",
    response_model=RecordDebtorPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a balance payment on a credit receipt",
)
async def pay_debt(
    firm_slug: str,
    receipt_number: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_debtor_payment(
        firm_slug=firm_slug,
        receipt_number=receipt_number,
        data=data,
        db=db,
        current_user=current_user,
    )





