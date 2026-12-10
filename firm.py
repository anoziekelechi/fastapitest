# api/core/phone.py

"""
Phone number utilities.

Storage convention: `Receipt.customer_phone`, `Firm.customer_phone`,
etc. are stored in **E.164** (`+232771234567`, with `+`).

Lookup inputs may be local (`0771234567`) or international
(`+232771234567`). This module normalizes both to the storage form.

Delivery outputs (WhatsApp, SMS) use `to_delivery_format` — E.164
without the `+`.
"""

import logging

import phonenumbers

from api.core.country import Country


logger = logging.getLogger(__name__)


# Maps our Country enum → ISO 3166-1 alpha-2 region code.
# `phonenumbers` uses ISO region codes to interpret local input.
COUNTRY_TO_REGION: dict[Country, str] = {
    Country.LIBERIA: "LR",
    Country.GHANA: "GH",
    Country.NIGERIA: "NG",
}


def normalize_to_e164(
    value: str,
    *,
    default_region: str | None = None,
) -> str:
    """
    Normalize a phone number to E.164 (with `+`).

    Accepts:
        - International input with `+`: `+232771234567`
        - Local input without `+`: `0771234567` — requires
          `default_region` (e.g. `"LR"` for Liberia)

    Raises:
        ValueError if the number can't be parsed or isn't valid.
    """
    if not value or not value.strip():
        raise ValueError("Phone number cannot be empty.")

    cleaned = value.strip()

    try:
        parsed = phonenumbers.parse(cleaned, default_region)

        if not phonenumbers.is_valid_number(parsed):
            raise ValueError(
                f"'{cleaned}' is not a valid phone number. "
                f"Please check the country code and number."
            )

        return phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.E164,
        )

    except phonenumbers.NumberParseException:
        raise ValueError(
            "Invalid phone number format. "
            "Provide either a local number (e.g. '0771234567') "
            "or an international one (e.g. '+2348071234567')."
        )


def to_delivery_format(e164_phone: str) -> str:
    """
    Convert E.164 (`+232771234567`) to the format WhatsApp / SMS
    gateways expect (`232771234567`, no `+`).

    Raises ValueError if the input isn't E.164.
    """
    if not e164_phone or not e164_phone.startswith("+"):
        raise ValueError(
            f"Expected E.164 with '+' prefix, got: {e164_phone!r}"
        )
    return e164_phone[1:]





# api/receipts/schemas.py

class ReceiptCreate(BaseModel):
    ...
    customer_phone: str
    ...

import re


@field_validator("customer_phone", mode="before")
@classmethod
def validate_phone_shape(cls, v: str) -> str:
    """
    Lightweight phone-shape check.

    Accepts local (`0775555555`, `0881100666`) or international
    (`+231775555555`) input. The definitive parse happens in the
    service layer, where the firm's country is known.

    Rejects empty strings and non-phone characters — anything else
    is a caller bug worth a 422.
    """
    if not v or not v.strip():
        raise ValueError("Customer phone is required")

    cleaned = re.sub(r"[\s().-]", "", v.strip())

    # Allow digits, optional leading +
    if not re.fullmatch(r"\+?\d{7,15}", cleaned):
        raise ValueError(
            "Phone number must be digits only (7-15 digits), "
            "optionally starting with '+'."
        )

    return cleaned






# api/core/phone.py

def normalize_customer_phone_for_receipt(
    value: str,
    *,
    firm_country: Country,
) -> str:
    """
    Normalize a customer phone typed by a cashier at receipt creation.

    Accepts:
        - Local format: `0775555555`, `0881100666` (most common —
          cashiers type what the customer says)
        - International format: `+231775555555`, `231775555555`
          (when the customer is from out of country)

    Returns:
        E.164 with `+` prefix — the canonical storage form.

    The firm's country resolves local input's country code. A
    Liberian firm turns `0775555555` into `+231775555555`. A
    Nigerian firm turns `08031234567` into `+2348031234567`.

    Raises ValueError on unparseable input.
    """
    region = COUNTRY_TO_REGION[firm_country]
    return normalize_to_e164(value, default_region=region)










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




    
   #########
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

# schemas for listing all debtors and 2 more logics
class DebtorStatementReceiptRow(BaseModel):
    """One receipt row in a debtor's statement — flat shape."""
    created_at: datetime
    receipt_no: str
    branch_no: str | None = None

    phone_number: str
    customer_name: str

    base_total: Decimal
    amount_paid: Decimal
    balance_due: Decimal

    due_date: date | None = None
    is_overdue: bool
    days_overdue: int
    days_overdue_hint: str | None = None   # "6 days ago" or None

    items: list[ReceiptItemRead] = []
    payment_dates: PaymentDatesRead

    @field_serializer("base_total", "amount_paid", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


class DebtorStatementRead(BaseModel):
    """Full statement for one debtor (identified by phone)."""
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency

    phone_number: str
    customer_name: str                 # from the latest receipt
    email: str | None = None
    address: str | None = None

    total_balance_due: Decimal
    overdue_amount: Decimal
    credit_receipts_count: int

    receipts: list[DebtorStatementReceiptRow]

    @field_serializer("total_balance_due", "overdue_amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"



class AmountReceivedRead(BaseModel):
    """Slim confirmation for a recorded debtor payment."""
    receipt_no: str
    branch_no: str | None = None
    customer_name: str
    amount_received: Decimal
    created_at: datetime

    @field_serializer("amount_received")
    def serialize_amount(self, v: Decimal) -> str:
        return f"{v:.4f}"


class RecordAmountReceivedResponse(BaseModel):
    message: str
    amount_received: AmountReceivedRead




# api/receipts/builders.py

def to_payment_dates_read(
    receipt: Receipt,
    *,
    payment_methods_by_id: dict[int, str] | None = None,
) -> PaymentDatesRead:
    """
    Build the `payment_dates` block for a receipt.

    `payment_methods_by_id` is optional. When supplied, each payment
    date row includes the method name (used by the debtor statement).
    """
    dates = []
    for p in (receipt.payments or []):
        row = PaymentDateRead.model_validate(p)
        if payment_methods_by_id is not None:
            row.payment_method_name = payment_methods_by_id.get(
                p.payment_method_id,
            )
        dates.append(row)
    dates.sort(key=lambda d: d.created_at)
    return PaymentDatesRead(
        receipt_number=receipt.receipt_number,
        total_payments=len(dates),
        dates=dates,
    )




from api.core.validators import validate_local_phone


def _normalize_phone_for_lookup(phone: str) -> str:
    """Normalize a phone for lookup; raise 400 if malformed."""
    try:
        return validate_local_phone(phone)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid phone number: {exc}",
        ) from exc


def _days_overdue_hint(days: int) -> str | None:
    """Return '6 days ago' style hint, or None when not overdue."""
    if days <= 0:
        return None
    if days == 1:
        return "1 day ago"
    return f"{days} days ago"


async def get_debtor_statement(
    firm_slug: str,
    customer_phone: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> DebtorStatementRead:
    """
    Full statement for one debtor identified by phone.

    Returns one row per credit receipt, with items, payment dates,
    and overdue hints inline. The phone is normalized for lookup
    via `validate_local_phone`.
    """
    firm, fid = await _load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    normalized_phone = _normalize_phone_for_lookup(customer_phone)

    # 1. Load all credit receipts for this phone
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

    # 2. Eager-load items and payments
    for r in receipts:
        try:
            await db.refresh(r, ["items", "payments"])
        except Exception:
            logger.exception(
                "Failed to load relations for receipt=%s",
                r.receipt_number,
            )

    # 3. Batch-load payment method names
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

    # 4. Batch-load branches for branch_no
    branch_ids = {r.branch_id for r in receipts}
    branches_by_id: dict[int, Branch] = {}
    if branch_ids:
        try:
            rows = await db.execute(
                select(Branch).where(col(Branch.id).in_(branch_ids))
            )
            branches_by_id = {
                b.id: b for b in rows.scalars().all() if b.id is not None
            }
        except Exception:
            logger.exception(
                "Failed to load branches for firm_id=%s", fid,
            )

    # 5. Aggregate + build flat rows
    today = date.today()
    total_balance_due = Decimal("0.00")
    overdue_amount = Decimal("0.00")

    receipt_rows: list[DebtorStatementReceiptRow] = []

    for r in receipts:
        total_balance_due += r.balance_due
        od = is_overdue(r.due_date, r.balance_due, today)
        days = days_overdue(r.due_date, today) if od else 0
        if od:
            overdue_amount += r.balance_due

        branch = branches_by_id.get(r.branch_id)

        payment_dates = to_payment_dates_read(
            receipt=r,
            payment_methods_by_id=methods_by_id,
        )

        receipt_rows.append(
            DebtorStatementReceiptRow(
                created_at=r.created_at,
                receipt_no=r.receipt_number,
                branch_no=branch.branch_no if branch else None,
                phone_number=r.customer_phone,
                customer_name=r.customer_fullname,
                base_total=r.base_total,
                amount_paid=r.amount_paid_base,
                balance_due=r.balance_due,
                due_date=r.due_date,
                is_overdue=od,
                days_overdue=days,
                days_overdue_hint=_days_overdue_hint(days),
                items=[
                    to_receipt_item_read(i) for i in (r.items or [])
                ],
                payment_dates=payment_dates,
            )
        )

    latest = receipts[0]

    return DebtorStatementRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        phone_number=normalized_phone,
        customer_name=latest.customer_fullname or "Unknown Customer",
        email=latest.customer_email,
        address=latest.customer_address,
        total_balance_due=money(total_balance_due),
        overdue_amount=money(overdue_amount),
        credit_receipts_count=len(receipts),
        receipts=receipt_rows,
   )





#active Debtors

class DebtorRowRead(BaseModel):
    """One credit receipt — flat row."""
    created_at: datetime
    branch_no: str | None = None
    customer_name: str
    base_total: Decimal
    amount_paid: Decimal
    balance_due: Decimal
    receipt_no: str
    is_overdue: bool

    @field_serializer("base_total", "amount_paid", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


class DebtorListRead(BaseModel):
    """Firm-wide list of open credit receipts."""
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency
    total: int
    overdue_count: int
    debtors: list[DebtorRowRead]



async def list_active_debtors(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    overdue_only: bool = False,
) -> DebtorListRead:
    """
    List open credit receipts (balance_due > 0), one row per receipt.

    Flat ledger view — each row is a receipt, not an aggregated
    customer. The frontend can group by phone or customer name if
    it wants, but the raw data is one receipt per row.
    """
    firm, fid = await _load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    today = date.today()

    # 1. Load open credit receipts
    try:
        result = await db.execute(
            select(Receipt)
            .where(
                col(Receipt.firm_id) == fid,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(Receipt.balance_due) > 0,
            )
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtors for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtors. Please try again.",
        ) from exc

    # 2. Batch-load branches
    branch_ids = {r.branch_id for r in receipts}
    branches_by_id: dict[int, Branch] = {}
    if branch_ids:
        try:
            rows = await db.execute(
                select(Branch).where(col(Branch.id).in_(branch_ids))
            )
            branches_by_id = {
                b.id: b for b in rows.scalars().all() if b.id is not None
            }
        except Exception:
            logger.exception(
                "Failed to load branches for firm_id=%s", fid,
            )

    # 3. Build flat rows
    debtor_rows: list[DebtorRowRead] = []
    overdue_count = 0

    for r in receipts:
        od = is_overdue(r.due_date, r.balance_due, today)
        if od:
            overdue_count += 1

        if overdue_only and not od:
            continue

        branch = branches_by_id.get(r.branch_id)

        debtor_rows.append(
            DebtorRowRead(
                created_at=r.created_at,
                branch_no=branch.branch_no if branch else None,
                customer_name=r.customer_fullname or "Unknown Customer",
                base_total=r.base_total,
                amount_paid=r.amount_paid_base,
                balance_due=r.balance_due,
                receipt_no=r.receipt_number,
                is_overdue=od,
            )
        )

    return DebtorListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total=len(debtor_rows),
        overdue_count=overdue_count,
        debtors=debtor_rows,
       )





class AmountReceivedRead(BaseModel):
    """Slim confirmation for a recorded debtor payment."""
    receipt_no: str
    branch_no: str | None = None
    customer_name: str
    amount_received: Decimal
    created_at: datetime

    @field_serializer("amount_received")
    def serialize_amount(self, v: Decimal) -> str:
        return f"{v:.4f}"


class RecordAmountReceivedResponse(BaseModel):
    message: str
    amount_received: AmountReceivedRead





# api/receivables/logics.py

from api.receipts.logics import record_installment_payment


async def record_amount_received_from_debtors(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record a debtor payment. Thin wrapper around
    `record_installment_payment` — same body, same core logic,
    slimmer response tailored to the receivables page.

    Returns only what the receivables UI needs to update its row:
    the receipt number, branch, customer name, amount received,
    and when it was recorded.
    """
    # Delegate the write + gates + commit to the canonical logic
    result = await record_installment_payment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        db=db,
        current_user=current_user,
    )

    # The canonical logic returns { message, installment } where
    # `installment` is an InstallmentRead. Extract the slim shape.
    installment = result["installment"]

    return {
        "message": "Payment recorded successfully.",
        "amount_received": AmountReceivedRead(
            receipt_no=installment.receipt_no,
            branch_no=installment.branch_no,
            customer_name=installment.customer_fullname,
            amount_received=data.amount_base,
            created_at=utc_now(),
        ),
    }



@router.post(
    "/firms/{firm_slug}/receivables/debtors/{receipt_no}/record-payment",
    response_model=RecordAmountReceivedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a payment from a debtor against a credit receipt",
)
async def record_amount_received(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_amount_received_from_debtors(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        db=db,
        current_user=current_user,
    )




