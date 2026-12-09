"""Firm subscription access guards."""

import logging
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from api.models.subscription import (
    Subscription,
    SubscriptionService,
)
from api.subscriptions.logics.subscription import as_utc, utc_now


logger = logging.getLogger(__name__)


# =============================================================================
# ACCESS GUARD — service entitlement
# =============================================================================

async def assert_firm_has_active_service(
    db: AsyncSession,
    firm_id: int,
    service_code: str,
    *,
    now: datetime | None = None,
) -> Subscription:
    """
    Assert that a firm has active or trial access to a service.

    Resolution:
        - The service is identified by its **stable `code`** column,
          not its slug or name. Renaming the display name or URL slug
          has zero impact on this function.
        - `code` is immutable after creation, enforced by the
          `SubscriptionService.code` UNIQUE column and by excluding
          it from `ServiceUpdate`.

    "Active" means one of:
        - Trial in progress:  `is_on_trial=True`
                              AND `trial_ends_at > now`
                              AND `is_active=True`.
        - Paid subscription:  `is_on_trial=False`
                              AND `subscription_ends_at > now`
                              AND `is_active=True`.

    Failure modes (all 403, all carry `X-Error-Code`):
        - `subscription_required` — firm has no subscription for
          this service, or the service isn't seeded in the DB.
        - `subscription_expired`  — subscription exists but is past
          its trial end or paid end date, or was deactivated.

    Returns the Subscription row so callers can log or inspect
    trial-vs-paid status.
    """
    if now is None:
        now = utc_now()

    normalized_code = service_code.strip().lower()

    # ------------------------------------------------------------------
    # 1. Resolve the service by stable `code`
    # ------------------------------------------------------------------
    try:
        service = (
            await db.execute(
                select(SubscriptionService).where(
                    col(SubscriptionService.code) == normalized_code,
                )
            )
        ).scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to resolve service code=%s", normalized_code,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to verify subscription. Please try again.",
        ) from exc

    # Service not seeded → the caller can't use the feature.
    # This is a 403 (not a 500) because the firm genuinely has no
    # subscription for something that doesn't exist. The admin needs
    # to seed the service before any firm can use it.
    if service is None or service.id is None:
        logger.warning(
            "Access check for unseeded service code=%s firm_id=%s",
            normalized_code, firm_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"This firm does not have access to '{service_code}'. "
                f"Subscribe to continue."
            ),
            headers={"X-Error-Code": "subscription_required"},
        )

    # ------------------------------------------------------------------
    # 2. Load the firm's subscription for that service
    # ------------------------------------------------------------------
    try:
        sub = (
            await db.execute(
                select(Subscription).where(
                    col(Subscription.firm_id) == firm_id,
                    col(Subscription.service_id) == service.id,
                )
            )
        ).scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load subscription firm_id=%s service_id=%s",
            firm_id, service.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to verify subscription. Please try again.",
        ) from exc

    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"This firm does not have access to '{service.name}'. "
                f"Subscribe to continue."
            ),
            headers={"X-Error-Code": "subscription_required"},
        )

    # ------------------------------------------------------------------
    # 3. Not globally active → deactivated by admin or expired trial
    # ------------------------------------------------------------------
    if not sub.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"The firm's subscription to '{service.name}' is "
                f"inactive. Reactivate to continue."
            ),
            headers={"X-Error-Code": "subscription_expired"},
        )

    # ------------------------------------------------------------------
    # 4. Trial vs paid access window
    # ------------------------------------------------------------------
    if sub.is_on_trial:
        if (
            sub.trial_ends_at is None
            or as_utc(sub.trial_ends_at) <= now
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"The free trial for '{service.name}' has ended. "
                    f"Subscribe to continue."
                ),
                headers={"X-Error-Code": "subscription_expired"},
            )
        return sub

    # Paid subscription
    if (
        sub.subscription_ends_at is None
        or as_utc(sub.subscription_ends_at) <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"The subscription to '{service.name}' has expired. "
                f"Renew to continue."
            ),
            headers={"X-Error-Code": "subscription_expired"},
        )

    return sub






"""Receivables / debtors schemas."""

from datetime import date, datetime
from decimal import Decimal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
)

from api.core.country import (
    Currency,
    PaymentStatus,
    SaleType,
)
from api.receipts.schemas import (
    ReceiptItemRead,
    ReceiptPaymentRead,
)


# =============================================================================
# READ — DEBTOR SUMMARY (list)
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
# READ — DEBTOR STATEMENT (single)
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
# REQUEST — RECORD BALANCE PAYMENT
# =============================================================================

class DebtorPaymentCreate(BaseModel):
    """
    Record a payment against a specific credit receipt.

    Same fields as `InstallmentCreate` — the operation is identical;
    this schema is an alias so the receivables route reads naturally
    in the OpenAPI docs.
    """
    model_config = ConfigDict(extra="forbid")

    amount_base: Decimal = Field(..., gt=0)
    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)


# =============================================================================
# RESPONSE ENVELOPES
# =============================================================================

class RecordDebtorPaymentResponse(BaseModel):
    message: str
    receipt: "ReceiptRead"          # forward ref; defined in receipts.schemas
    payment: ReceiptPaymentRead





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
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.models.firm import Firm
from api.models.firm_payment_method import FirmPaymentMethod
from api.models.receipts import Receipt
from api.receipts.builders import (
    to_receipt_item_read,
    to_receipt_payment_read,
    to_receipt_read,
)
from api.receipts.helpers import money, resolve_currency_and_rate
from api.receipts.logics import (
    _apply_payment,
    get_firm_payment_method_by_id,
    get_receipt_by_number,
)
from api.receivables.schemas import (
    DebtorListRead,
    DebtorPaymentCreate,
    DebtorReceiptDetailRead,
    DebtorStatementRead,
    DebtorSummaryRead,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


# =============================================================================
# HELPERS
# =============================================================================

def _is_overdue(
    due_date: date | None,
    balance_due: Decimal,
    today: date,
) -> bool:
    """A receipt is overdue only if it still has an outstanding balance."""
    if due_date is None or balance_due <= 0:
        return False
    return due_date < today


def _days_overdue(due_date: date | None, today: date) -> int:
    if due_date is None:
        return 0
    delta = (today - due_date).days
    return delta if delta > 0 else 0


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
    debtors: list[DebtorSummaryRead] = []
    overdue_count = 0

    for r in rows:
        is_overdue = _is_overdue(r.earliest_due_date, r.total_due, today)
        if is_overdue:
            overdue_count += 1

        if overdue_only and not is_overdue:
            continue

        debtors.append(
            DebtorSummaryRead(
                full_name=r.full_name or "Unknown Customer",
                phone=r.phone,
                email=r.email,
                address=r.address,
                base_currency=firm.base_currency,
                total_credit_purchases=r.total_credit,
                total_paid=r.total_paid,
                total_balance_due=r.total_due,
                open_receipts_count=int(r.open_count),
                next_due_date=r.earliest_due_date,
                is_overdue=is_overdue,
                days_overdue=_days_overdue(r.earliest_due_date, today),
            )
        )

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
            detail=(
                "No credit records found for this phone number."
            ),
        )

    # ------------------------------------------------------------------
    # 2. Eager-load items and payments for each receipt
    #
    # For a single-debtor statement, N receipts is bounded by
    # "how many credit sales has one customer made" — usually < 50.
    # A per-receipt refresh is fine. For a large debtor with hundreds
    # of receipts, switch to a single selectinload query.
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
    # 3. Resolve payment method names (batch)
    # ------------------------------------------------------------------
    method_ids = set()
    for r in receipts:
        method_ids.add(r.payment_method_id)
        for p in (r.payments or []):
            method_ids.add(p.payment_method_id)

    methods_by_id: dict[int, FirmPaymentMethod] = {}
    if method_ids:
        try:
            rows = await db.execute(
                select(FirmPaymentMethod)
                .where(col(FirmPaymentMethod.id).in_(method_ids))
            )
            methods_by_id = {
                m.id: m for m in rows.scalars().all() if m.id is not None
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
    receipt_details: list[DebtorReceiptDetailRead] = []

    for r in receipts:
        total_balance_due += r.balance_due
        is_od = _is_overdue(r.due_date, r.balance_due, today)
        if is_od:
            overdue_amount += r.balance_due

        receipt_details.append(
            DebtorReceiptDetailRead(
                receipt_number=r.receipt_number,
                created_at=r.created_at,
                due_date=r.due_date,
                is_overdue=is_od,
                base_total=r.base_total,
                amount_paid_base=r.amount_paid_base,
                balance_due=r.balance_due,
                status=r.status,
                items=[
                    to_receipt_item_read(i) for i in (r.items or [])
                ],
                payments=[
                    to_receipt_payment_read(
                        p,
                        payment_method_name=(
                            methods_by_id[p.payment_method_id].name
                            if p.payment_method_id in methods_by_id
                            else None
                        ),
                    )
                    for p in (r.payments or [])
                ],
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
    data: DebtorPaymentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record a balance payment against a specific credit receipt.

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
from api.receivables.logics import (
    get_debtor_statement,
    list_active_debtors,
    record_debtor_payment,
)
from api.receivables.schemas import (
    DebtorListRead,
    DebtorPaymentCreate,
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
    data: DebtorPaymentCreate,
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

class DebtorPaymentCreate(BaseModel) do we still need this
since our InstallmentCreate already records our debtors 
also can we have a dedicated function that check if firm has active subscription 
for service before allowing them to access it like receipt we have just designed 
and debtors tracking just as we have guard to check firm access so if firm dont have access to it and try to 
access the service we raise error




#updated 

class ServiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(
        ...,
        min_length=2,
        max_length=50,
        pattern=r"^[a-z][a-z0-9_-]*$",
        description=(
            "Stable internal identifier. Lowercase, alphanumeric "
            "with hyphens or underscores. Cannot be changed later."
        ),
    )
    name: str = Field(..., min_length=2, max_length=50)
    description: str = Field(..., min_length=10, max_length=2000)
    trial_days: int = Field(default=30, ge=0, le=365)


class ServiceUpdate(BaseModel):
    """
    Update a service.

    Note: `code` and `slug` are intentionally NOT here.
        - `code` is the stable identity the application references.
          Renaming it would break every feature gate in the system.
        - `slug` is derived from `name` at creation and used in URLs.
          Changing it would break bookmarks and external links.
    Renaming either requires a dedicated admin action (audited).
    """
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=2, max_length=50)
    description: str | None = Field(None, min_length=10, max_length=2000)
    trial_days: int | None = Field(None, ge=0, le=365)
    is_active: bool | None = None
    # No `code`, no `slug`.



class SubscriptionService(SQLModel, table=True):
    __tablename__ = "subscription_services"

    id: int | None = Field(default=None, primary_key=True)

    # Stable identity — never editable after creation.
    code: str = Field(
        sa_column=Column(
            String(50), nullable=False, unique=True, index=True,
        ),
    )

    # Human-facing name — editable via admin UI.
    name: str = Field(
        sa_column=Column(String(50), nullable=False, unique=True, index=True),
    )

    # URL identifier — editable via admin UI.
    slug: str = Field(
        sa_column=Column(String(100), nullable=False, unique=True, index=True),
    )

    description: str = Field(sa_column=Column(Text, nullable=False))
    service_logo_key: str | None = Field(
        default=None,
        sa_column=Column(String(500), nullable=True),
    )
    is_active: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default="true"),
    )
    trial_days: int = Field(
        default=30,
        sa_column=Column(Integer, nullable=False, server_default="30"),
    )
    ...




# api/core/services.py

"""
Stable service codes.

These match `SubscriptionService.code` values seeded in the database.
They are immutable by design — if a service is renamed (display name
or URL slug), the `code` stays the same, so these constants never
need to change.
"""

RECEIPT_SERVICE_CODE = "receipt"
DEBTORS_SERVICE_CODE = "debtors"




# api/subscriptions/logics/access.py

import logging
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from api.models.subscription import (
    Subscription,
    SubscriptionService,
)
from api.subscriptions.logics.subscription import as_utc, utc_now


logger = logging.getLogger(__name__)


async def assert_firm_has_active_service(
    db: AsyncSession,
    firm_id: int,
    service_slug: str,
    *,
    now: datetime | None = None,
) -> Subscription:
    """
    Assert that a firm has active or trial access to a service.

    "Active" means one of:
        - Trial in progress: `is_on_trial=True` AND
          `trial_ends_at > now` AND `is_active=True`.
        - Paid subscription: `is_on_trial=False` AND
          `subscription_ends_at > now` AND `is_active=True`.

    Raises 403 with `X-Error-Code` so the frontend can branch:
        - `subscription_required` → firm has no subscription for this service
        - `subscription_expired`  → subscription exists but is past end date

    Returns the Subscription row so callers can log or inspect
    trial vs. paid status if needed.
    """
    if now is None:
        now = utc_now()

    normalized_slug = service_slug.strip().lower()

    # ------------------------------------------------------------------
    # 1. Resolve the service by slug
    # ------------------------------------------------------------------
    try:
        service = (
            await db.execute(
                select(SubscriptionService).where(
                    col(SubscriptionService.slug) == normalized_slug,
                )
            )
        ).scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to resolve service slug=%s", normalized_slug,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to verify subscription. Please try again.",
        ) from exc

    if service is None or service.id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"This firm does not have access to '{service_slug}'. "
                f"Subscribe to continue."
            ),
            headers={"X-Error-Code": "subscription_required"},
        )

    # ------------------------------------------------------------------
    # 2. Load the firm's subscription for that service
    # ------------------------------------------------------------------
    try:
        sub = (
            await db.execute(
                select(Subscription).where(
                    col(Subscription.firm_id) == firm_id,
                    col(Subscription.service_id) == service.id,
                )
            )
        ).scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load subscription firm_id=%s service_id=%s",
            firm_id, service.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to verify subscription. Please try again.",
        ) from exc

    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"This firm does not have access to '{service.name}'. "
                f"Subscribe to continue."
            ),
            headers={"X-Error-Code": "subscription_required"},
        )

    # ------------------------------------------------------------------
    # 3. Not globally active → expired / deactivated
    # ------------------------------------------------------------------
    if not sub.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"The firm's subscription to '{service.name}' is "
                f"inactive. Reactivate to continue."
            ),
            headers={"X-Error-Code": "subscription_expired"},
        )

    # ------------------------------------------------------------------
    # 4. Trial vs paid access window
    # ------------------------------------------------------------------
    if sub.is_on_trial:
        if (
            sub.trial_ends_at is None
            or as_utc(sub.trial_ends_at) <= now
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"The free trial for '{service.name}' has ended. "
                    f"Subscribe to continue."
                ),
                headers={"X-Error-Code": "subscription_expired"},
            )
        return sub

    # Paid branch
    if (
        sub.subscription_ends_at is None
        or as_utc(sub.subscription_ends_at) <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"The subscription to '{service.name}' has expired. "
                f"Renew to continue."
            ),
            headers={"X-Error-Code": "subscription_expired"},
        )

    return sub




async def assert_firm_has_active_service(
    db: AsyncSession,
    firm_id: int,
    service_code: str,
    *,
    now: datetime | None = None,
) -> Subscription:
    ...
    service = (
        await db.execute(
            select(SubscriptionService).where(
                col(SubscriptionService.code) == service_code.strip().lower(),
            )
        )
    ).scalars().first()
    ...


