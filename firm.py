"""Stable service codes."""

RECEIPT_SERVICE_CODE = "receipt"
DEBTORS_SERVICE_CODE = "debtors"
EXPENSES_SERVICE_CODE = "expenses"
LEDGER_SERVICE_CODE = "ledger"          # <-- NEW


# ledger/helpers.py

"""Ledger helpers — pure date math, no DB, no HTTP."""

import calendar
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Tuple

from fastapi import HTTPException, status


# =============================================================================
# DATE / 23:59:59 CUT-OFF
# =============================================================================

MONTH_NAME_TO_NUM: dict[str, int] = {
    name.lower(): idx
    for idx, name in enumerate(calendar.month_name)
    if idx > 0
}

QUARTER_DEFINITIONS: dict[int, tuple[str, int, int]] = {
    1: ("January-March", 1, 3),
    2: ("April-June", 4, 6),
    3: ("July-September", 7, 9),
    4: ("October-December", 10, 12),
}

QUARTER_SLUG_TO_NUM: dict[str, int] = {
    "january-march": 1, "january-mar": 1, "jan-march": 1, "jan-mar": 1,
    "april-june": 2, "apr-june": 2, "apr-jun": 2,
    "july-september": 3, "july-sept": 3, "july-sep": 3,
    "jul-sept": 3, "jul-sep": 3,
    "october-december": 4, "october-dec": 4,
    "oct-dec": 4, "oct-dec": 4,
}


def month_start_dt(year: int, month: int) -> datetime:
    """First moment of the month (00:00:00)."""
    return datetime.combine(date(year, month, 1), time(0, 0, 0))


def month_end_2359_dt(year: int, month: int) -> datetime:
    """Last moment of the month (23:59:59) — the accounting cutoff."""
    last_day = calendar.monthrange(year, month)[1]
    return datetime.combine(date(year, month, last_day), time(23, 59, 59))


def effective_period_start(
    nominal_start: datetime,
    firm_created_at: datetime,
) -> datetime:
    """
    Clamp a period's start to the firm's creation date.

    Prevents the ledger from showing phantom pre-existence activity
    for a firm that didn't exist yet.

    Example — firm created Nov 16, 2026:
        November 2026 monthly view:
            nominal_start = Nov 1, 00:00
            firm_created  = Nov 16, 09:34
            effective     = Nov 16, 09:34
        Q4 2026 quarterly view:
            nominal_start = Oct 1, 00:00
            effective     = Nov 16, 09:34
        Yearly 2026:
            nominal_start = Jan 1, 00:00
            effective     = Nov 16, 09:34
    """
    return max(nominal_start, firm_created_at)


def parse_month_year_param(month_year: str) -> Tuple[int, int, str]:
    """Parse 'January 2026' or 'January-2026' → (year, month, label)."""
    cleaned = month_year.strip().replace("-", " ").replace("_", " ")
    parts = [p for p in cleaned.split() if p]

    if len(parts) != 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid month_year '{month_year}'. "
                f"Expected format: 'January 2026' or 'January-2026'."
            ),
        )

    month_str, year_str = parts[0].lower(), parts[1]

    if month_str not in MONTH_NAME_TO_NUM or not year_str.isdigit():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid month or year in '{month_year}'. "
                f"Example: 'January 2026'."
            ),
        )

    month_num = MONTH_NAME_TO_NUM[month_str]
    year_num = int(year_str)
    return year_num, month_num, f"{calendar.month_name[month_num]} {year_num}"


def parse_quarter_year_param(quarter_year: str) -> Tuple[int, int, str]:
    """Parse 'January-March 2026' → (year, quarter_number, label)."""
    cleaned = quarter_year.strip().replace("_", " ").replace("-", " ")
    parts = [p for p in cleaned.split() if p]

    if len(parts) != 3 or not parts[2].isdigit():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid quarter_year '{quarter_year}'. "
                f"Expected format: 'January-March 2026'."
            ),
        )

    q_key = f"{parts[0].lower()}-{parts[1].lower()}"
    if q_key not in QUARTER_SLUG_TO_NUM:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid quarter name in '{quarter_year}'. "
                f"Use January-March, April-June, July-September, "
                f"or October-December."
            ),
        )

    q_num = QUARTER_SLUG_TO_NUM[q_key]
    year_num = int(parts[2])
    return year_num, q_num, f"{QUARTER_DEFINITIONS[q_num][0]} {year_num}"


def build_month_windows_2359(
    start_dt: datetime,
    end_dt: datetime,
) -> list[tuple[datetime, datetime, str]]:
    """
    Build (month_start, month_end_2359, label) tuples covering
    start_dt..end_dt inclusive.

    The FIRST window's start is clamped to `start_dt` — so a
    November 16 start produces a first window `Nov 16 – Nov 30`.
    """
    windows = []
    year, month = start_dt.year, start_dt.month

    first = True
    while (year, month) <= (end_dt.year, end_dt.month):
        m_start = month_start_dt(year, month)
        m_end = month_end_2359_dt(year, month)

        # Clamp the first window's start to the effective start
        if first and m_start < start_dt:
            m_start = start_dt
            first = False

        # Clamp the last window's end to end_dt
        if m_end > end_dt:
            m_end = end_dt

        label = (
            f"{calendar.month_name[month]} "
            f"{m_end.day}, {year} 23:59"
        )
        windows.append((m_start, m_end, label))

        if month == 12:
            year += 1
            month = 1
        else:
            month += 1

    return windows


# =============================================================================
# PREPAID RENT AMORTIZATION
# =============================================================================

def _month_index(dt: datetime) -> int:
    """Months since year 0 — comparable as an integer."""
    return dt.year * 12 + dt.month


def expense_amount_for_month(
    amount_base: Decimal,
    months_covered: int,
    created_at: datetime,
    target_year: int,
    target_month: int,
) -> Decimal:
    """
    Portion of a prepaid expense that belongs to the target month.
    """
    start_idx = _month_index(created_at)
    target_idx = target_year * 12 + target_month
    offset = target_idx - start_idx

    if offset < 0 or offset >= months_covered:
        return Decimal("0.00")
    if months_covered == 1:
        return amount_base

    base_monthly = (amount_base / Decimal(months_covered)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP,
    )
    if offset == months_covered - 1:
        return amount_base - (base_monthly * Decimal(months_covered - 1))
    return base_monthly


def unexpired_prepaid_before(
    amount_base: Decimal,
    months_covered: int,
    created_at: datetime,
    start_dt: datetime,
) -> Decimal:
    """
    Portion of a prepaid expense still unexpired at `start_dt`.
    """
    if created_at >= start_dt or months_covered <= 1:
        return Decimal("0.00")

    start_idx = _month_index(created_at)
    cutoff_idx = _month_index(start_dt) - 1
    months_used = min(
        months_covered, max(0, cutoff_idx - start_idx + 1),
    )

    if months_used >= months_covered:
        return Decimal("0.00")

    base_monthly = (amount_base / Decimal(months_covered)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP,
    )
    return amount_base - (base_monthly * Decimal(months_used))





"""General Ledger schemas."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, field_serializer

from api.core.country import Currency


# =============================================================================
# AVAILABLE PERIODS
# =============================================================================

class AvailableMonthOption(BaseModel):
    label: str
    slug: str
    year: int
    month: int
    is_partial: bool = False          # <-- NEW


class AvailableQuarterOption(BaseModel):
    label: str
    slug: str
    year: int
    quarter_number: int
    is_partial: bool = False          # <-- NEW


class AvailableYearOption(BaseModel):
    label: str
    year: int
    is_partial: bool = False          # <-- NEW


class AvailablePeriodsResponse(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency
    months: list[AvailableMonthOption]
    quarters: list[AvailableQuarterOption]
    years: list[AvailableYearOption]


# =============================================================================
# LEDGER VIEW
# =============================================================================

class LedgerEntryRow(BaseModel):
    date: str
    cutoff_timestamp: datetime
    description: str
    debit: Decimal
    credit: Decimal
    balance: Decimal

    @field_serializer("debit", "credit", "balance")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"


class LedgerAccountBlock(BaseModel):
    account_name: str
    account_type: str
    ifrs_reference: str
    rows: list[LedgerEntryRow]
    ending_balance: Decimal

    @field_serializer("ending_balance")
    def serialize_balance(self, v: Decimal) -> str:
        return f"{v:.2f}"


class TrialBalanceItem(BaseModel):
    account_name: str
    account_type: str
    debit: Decimal
    credit: Decimal

    @field_serializer("debit", "credit")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"


class GeneralLedgerViewResponse(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency
    branches_included: list[str]
    title: str
    period_start: datetime
    period_end: datetime

    # NEW — partial-period flags
    is_partial_period: bool = False
    partial_period_reason: str | None = None

    total_unpaid_debt: Decimal
    accounts: list[LedgerAccountBlock]
    trial_balance: list[TrialBalanceItem]
    total_debits: Decimal
    total_credits: Decimal
    is_balanced: bool

    @field_serializer("total_unpaid_debt", "total_debits", "total_credits")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"







"""Ledger builders — pure assembly."""

from datetime import datetime
from decimal import Decimal
from typing import List

from api.ledger.schemas import (
    LedgerAccountBlock,
    LedgerEntryRow,
    TrialBalanceItem,
)


def make_entry_row(
    *,
    date_label: str,
    cutoff: datetime,
    description: str,
    debit: Decimal,
    credit: Decimal,
    balance: Decimal,
) -> LedgerEntryRow:
    return LedgerEntryRow(
        date=date_label,
        cutoff_timestamp=cutoff,
        description=description,
        debit=debit,
        credit=credit,
        balance=balance,
    )


def build_trial_balance(
    accounts: List[LedgerAccountBlock],
) -> tuple[list[TrialBalanceItem], Decimal, Decimal]:
    """
    Derive the trial balance + totals from the assembled account
    blocks. Sign convention: Asset/Expense positive → debit; else credit.
    """
    tb: list[TrialBalanceItem] = []
    total_debits = Decimal("0.00")
    total_credits = Decimal("0.00")

    for acc in accounts:
        if acc.ending_balance == 0:
            continue

        if acc.account_type in ("Asset", "Expense", "Contra-Asset"):
            if acc.ending_balance > 0:
                dr, cr = acc.ending_balance, Decimal("0.00")
            else:
                dr, cr = Decimal("0.00"), abs(acc.ending_balance)
        else:
            if acc.ending_balance > 0:
                dr, cr = Decimal("0.00"), acc.ending_balance
            else:
                dr, cr = abs(acc.ending_balance), Decimal("0.00")

        total_debits += dr
        total_credits += cr
        tb.append(
            TrialBalanceItem(
                account_name=acc.account_name,
                account_type=acc.account_type,
                debit=dr,
                credit=cr,
            )
        )

    return tb, total_debits, total_credits


def partial_period_reason(
    *,
    firm_created_at: datetime,
    effective_start: datetime,
    nominal_start: datetime,
) -> str | None:
    """
    Build the "partial period" explanation, or None if not partial.

    Returns a human-readable reason like "Firm created November 16,
    2026 — activity before this date is not included in this report."
    """
    if effective_start <= nominal_start:
        return None

    return (
        f"Firm created "
        f"{firm_created_at.strftime('%B %d, %Y')}. "
        f"Activity before this date is not included in this report."
    )



"""General Ledger business logic — IFRS/ATSWA-aligned firm consolidation."""

import calendar
import logging
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Tuple

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select as sa_select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from api.core.country import SaleType
from api.core.guards import guard_firm_state, guard_user_state
from api.core.services import LEDGER_SERVICE_CODE
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.ledger.builders import (
    build_trial_balance,
    make_entry_row,
    partial_period_reason,
)
from api.ledger.helpers import (
    QUARTER_DEFINITIONS,
    build_month_windows_2359,
    effective_period_start,
    expense_amount_for_month,
    month_end_2359_dt,
    month_start_dt,
    parse_month_year_param,
    parse_quarter_year_param,
    unexpired_prepaid_before,
)
from api.ledger.schemas import (
    AvailableMonthOption,
    AvailablePeriodsResponse,
    AvailableQuarterOption,
    AvailableYearOption,
    GeneralLedgerViewResponse,
    LedgerAccountBlock,
    LedgerEntryRow,
)
from api.models.expenses import (
    Expense,
    ExpenseBucket,
    ExpensePaymentMethod,
    ExpensesCategory,
)
from api.models.firm import Branch, Firm
from api.models.receipts import Receipt, ReceiptPayment
from api.subscriptions.logics.access import (
    assert_firm_has_active_service,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================
# FIRM / BRANCH HELPERS
# =============================================================================

async def _load_firm_for_ledger(
    *,
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Firm, int]:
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
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=LEDGER_SERVICE_CODE,
    )
    return firm, fid


async def _get_firm_branch_numbers(
    db: AsyncSession,
    firm_id: int,
) -> List[str]:
    try:
        result = await db.execute(
            select(col(Branch.branch_no))
            .where(col(Branch.firm_id) == firm_id)
            .order_by(col(Branch.branch_no).asc())
        )
        return [row[0] for row in result.all()]
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch branch numbers firm_id=%s", firm_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load firm branches. Please try again.",
        ) from exc


# =============================================================================
# AVAILABLE PERIODS — discovery
# =============================================================================

async def _get_firm_active_month_tuples(
    db: AsyncSession,
    firm_id: int,
) -> List[Tuple[int, int]]:
    """
    Discover (year, month) pairs with firm activity — receipts,
    payments, expenses. Always includes the firm's creation month
    so the menu never omits the first active month.
    """
    month_set: set[Tuple[int, int]] = set()

    try:
        r_dates = (
            await db.execute(
                sa_select(
                    func.extract("year", col(Receipt.created_at)),
                    func.extract("month", col(Receipt.created_at)),
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(col(Branch.firm_id) == firm_id)
                .distinct()
            )
        ).all()
        for y, m in r_dates:
            if y and m:
                month_set.add((int(y), int(m)))
    except SQLAlchemyError:
        logger.exception(
            "Failed to scan receipt months firm_id=%s", firm_id,
        )

    try:
        p_dates = (
            await db.execute(
                sa_select(
                    func.extract(
                        "year", col(ReceiptPayment.created_at),
                    ),
                    func.extract(
                        "month", col(ReceiptPayment.created_at),
                    ),
                )
                .join(
                    Receipt,
                    col(ReceiptPayment.receipt_id) == col(Receipt.id),
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(col(Branch.firm_id) == firm_id)
                .distinct()
            )
        ).all()
        for y, m in p_dates:
            if y and m:
                month_set.add((int(y), int(m)))
    except SQLAlchemyError:
        logger.exception(
            "Failed to scan payment months firm_id=%s", firm_id,
        )

    try:
        expenses = (
            await db.execute(
                select(Expense).where(col(Expense.firm_id) == firm_id)
            )
        ).scalars().all()
        for exp in expenses:
            y, m = exp.created_at.year, exp.created_at.month
            for _ in range(exp.months_covered):
                month_set.add((y, m))
                if m == 12:
                    y += 1
                    m = 1
                else:
                    m += 1
    except SQLAlchemyError:
        logger.exception(
            "Failed to scan expense months firm_id=%s", firm_id,
        )

    return sorted(month_set)


async def get_available_ledger_periods(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> AvailablePeriodsResponse:
    """
    Frontend menu of available months, quarters, years.

    Partial markers (`is_partial`) flag periods that are clipped at
    the start by the firm's creation date — the frontend shows a
    "partial" badge on those options.
    """
    firm, fid = await _load_firm_for_ledger(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    active_ym = await _get_firm_active_month_tuples(db, fid)
    firm_created_ym = (firm.created_at.year, firm.created_at.month)
    firm_created_q = (
        firm.created_at.year,
        (firm.created_at.month - 1) // 3 + 1,
    )

    months: list[AvailableMonthOption] = []
    quarter_keys: set[Tuple[int, int]] = set()
    year_keys: set[int] = set()

    for y, m in active_ym:
        m_name = calendar.month_name[m]
        months.append(
            AvailableMonthOption(
                label=f"{m_name} {y}",
                slug=f"{m_name}-{y}",
                year=y,
                month=m,
                is_partial=(firm_created_ym == (y, m)),
            )
        )
        q_num = (m - 1) // 3 + 1
        quarter_keys.add((y, q_num))
        year_keys.add(y)

    quarters = [
        AvailableQuarterOption(
            label=f"{QUARTER_DEFINITIONS[q][0]} {y}",
            slug=f"{QUARTER_DEFINITIONS[q][0]}-{y}",
            year=y,
            quarter_number=q,
            is_partial=(firm_created_q == (y, q)),
        )
        for y, q in sorted(quarter_keys)
    ]

    years = [
        AvailableYearOption(
            label=str(y),
            year=y,
            is_partial=(
                firm.created_at.year == y
                and not (
                    firm.created_at.month == 1
                    and firm.created_at.day == 1
                )
            ),
        )
        for y in sorted(year_keys)
    ]

    return AvailablePeriodsResponse(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        months=months,
        quarters=quarters,
        years=years,
    )


# =============================================================================
# OPENING BALANCES
# =============================================================================

async def _get_opening_balances_before(
    db: AsyncSession,
    firm_id: int,
    start_dt: datetime,
    opening_stock: Decimal,
) -> Dict[str, Decimal]:
    """
    Compute every account's opening balance just before `start_dt`.
    """
    prior_cash_in = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(ReceiptPayment.amount_base)),
                    Decimal("0.00"),
                )
            )
            .join(
                Receipt,
                col(ReceiptPayment.receipt_id) == col(Receipt.id),
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(ReceiptPayment.created_at) < start_dt,
            )
        )
    ) or Decimal("0.00")

    prior_cash_out = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Expense.amount_base)),
                    Decimal("0.00"),
                )
            ).where(
                col(Expense.firm_id) == firm_id,
                col(Expense.payment_method) != ExpensePaymentMethod.CREDIT,
                col(Expense.created_at) < start_dt,
            )
        )
    ) or Decimal("0.00")

    opening_cash = prior_cash_in - prior_cash_out

    prior_credit_delivered = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Receipt.base_total)),
                    Decimal("0.00"),
                )
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(Receipt.delivered_at) < start_dt,
            )
        )
    ) or Decimal("0.00")

    prior_credit_paid = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(ReceiptPayment.amount_base)),
                    Decimal("0.00"),
                )
            )
            .join(
                Receipt,
                col(ReceiptPayment.receipt_id) == col(Receipt.id),
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(ReceiptPayment.created_at) < start_dt,
            )
        )
    ) or Decimal("0.00")

    opening_unpaid_debt = prior_credit_delivered - prior_credit_paid

    prepaid_candidates = (
        await db.execute(
            select(Expense).where(
                col(Expense.firm_id) == firm_id,
                col(Expense.months_covered) > 1,
                col(Expense.created_at) < start_dt,
            )
        )
    ).scalars().all()

    opening_prepaid = sum(
        (
            unexpired_prepaid_before(
                exp.amount_base,
                exp.months_covered,
                exp.created_at,
                start_dt,
            )
            for exp in prepaid_candidates
        ),
        Decimal("0.00"),
    )

    opening_layaway = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(ReceiptPayment.amount_base)),
                    Decimal("0.00"),
                )
            )
            .join(
                Receipt,
                col(ReceiptPayment.receipt_id) == col(Receipt.id),
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.LAYAWAY,
                col(ReceiptPayment.created_at) < start_dt,
                or_(
                    col(Receipt.delivered_at).is_(None),
                    col(Receipt.delivered_at) >= start_dt,
                ),
            )
        )
    ) or Decimal("0.00")

    opening_payables = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Expense.amount_base)),
                    Decimal("0.00"),
                )
            ).where(
                col(Expense.firm_id) == firm_id,
                col(Expense.payment_method) == ExpensePaymentMethod.CREDIT,
                col(Expense.created_at) < start_dt,
            )
        )
    ) or Decimal("0.00")

    prior_assets = (
        opening_cash + opening_unpaid_debt + opening_stock + opening_prepaid
    )
    prior_liabilities = opening_layaway + opening_payables
    opening_retained_earnings = prior_assets - prior_liabilities

    return {
        "cash": opening_cash,
        "unpaid_debt": opening_unpaid_debt,
        "inventory": opening_stock,
        "prepaid_rent": opening_prepaid,
        "layaway_liabilities": opening_layaway,
        "trade_payables": opening_payables,
        "retained_earnings": opening_retained_earnings,
    }


# =============================================================================
# THE LEDGER ENGINE
# =============================================================================

async def compute_general_ledger(
    db: AsyncSession,
    firm: Firm,
    title: str,
    start_dt: datetime,
    end_dt: datetime,
    nominal_period_start: datetime | None = None,
    opening_stock: Decimal = Decimal("0.00"),
    closing_stock: Decimal = Decimal("0.00"),
    ecl_rate: Decimal = Decimal("0.05"),
) -> GeneralLedgerViewResponse:
    """
    Build the firm-level consolidated General Ledger for a period.

    `start_dt` is the effective (clamped) start; `nominal_period_start`
    is the un-clamped start used only to compute the partial-period
    reason.
    """
    firm_id = firm_id_of(firm)
    branch_numbers = await _get_firm_branch_numbers(db, firm_id)
    windows = build_month_windows_2359(start_dt, end_dt)

    opening_label = (
        f"{calendar.month_name[start_dt.month]} {start_dt.day}, "
        f"{start_dt.year} 00:00"
    )
    final_label = windows[-1][2]

    ob = await _get_opening_balances_before(
        db, firm_id, start_dt, opening_stock,
    )

    cash_bal = ob["cash"]
    debt_bal = ob["unpaid_debt"]
    inv_bal = ob["inventory"]
    prepaid_bal = ob["prepaid_rent"]
    layaway_bal = ob["layaway_liabilities"]
    payables_bal = ob["trade_payables"]
    retained_earnings_bal = ob["retained_earnings"]

    revenue_bal = Decimal("0.00")
    cos_bal = Decimal("0.00")

    cash_rows: list[LedgerEntryRow] = []
    debt_rows: list[LedgerEntryRow] = []
    inventory_rows: list[LedgerEntryRow] = []
    prepaid_rows: list[LedgerEntryRow] = []
    layaway_rows: list[LedgerEntryRow] = []
    payables_rows: list[LedgerEntryRow] = []
    retained_earnings_rows: list[LedgerEntryRow] = []
    revenue_rows: list[LedgerEntryRow] = []
    cos_rows: list[LedgerEntryRow] = []
    opex_accounts: dict[str, dict] = {}

    all_opex_records = (
        await db.execute(
            sa_select(Expense, col(ExpensesCategory.name))
            .join(
                ExpensesCategory,
                col(Expense.category_id) == col(ExpensesCategory.id),
            )
            .where(
                col(Expense.firm_id) == firm_id,
                col(ExpensesCategory.bucket)
                == ExpenseBucket.OPERATING_EXPENSE,
                col(Expense.created_at) <= end_dt,
            )
            .order_by(
                col(ExpensesCategory.name).asc(),
                col(Expense.created_at).asc(),
            )
        )
    ).all()

    # ------------------------------------------------------------------
    # Opening balance rows (carried forward from before start_dt)
    # ------------------------------------------------------------------
    if cash_bal != 0:
        cash_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description="Balance b/f (Cash carried forward)",
                debit=cash_bal if cash_bal > 0 else Decimal("0.00"),
                credit=abs(cash_bal) if cash_bal < 0 else Decimal("0.00"),
                balance=cash_bal,
            ),
        )

    if debt_bal > 0:
        debt_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description="Balance b/f (Total Unpaid Debt from prior period)",
                debit=debt_bal,
                credit=Decimal("0.00"),
                balance=debt_bal,
            ),
        )

    if inv_bal > 0:
        inventory_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description="Opening Stock b/f",
                debit=inv_bal,
                credit=Decimal("0.00"),
                balance=inv_bal,
            ),
        )

    if prepaid_bal > 0:
        prepaid_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description="Balance b/f (Unexpired Prepaid Rent)",
                debit=prepaid_bal,
                credit=Decimal("0.00"),
                balance=prepaid_bal,
            ),
        )

    if layaway_bal > 0:
        layaway_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description="Balance b/f (Uncompleted Layaway Deposits)",
                debit=Decimal("0.00"),
                credit=layaway_bal,
                balance=layaway_bal,
            ),
        )

    if payables_bal > 0:
        payables_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description="Balance b/f (Unpaid Supplier Credit)",
                debit=Decimal("0.00"),
                credit=payables_bal,
                balance=payables_bal,
            ),
        )

    if retained_earnings_bal != 0:
        retained_earnings_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description="Balance b/f (Prior Accumulated Profit)",
                debit=(
                    abs(retained_earnings_bal)
                    if retained_earnings_bal < 0
                    else Decimal("0.00")
                ),
                credit=(
                    retained_earnings_bal
                    if retained_earnings_bal > 0
                    else Decimal("0.00")
                ),
                balance=retained_earnings_bal,
            ),
        )

    # =========================================================================
    # MONTH-BY-MONTH POSTING
    # =========================================================================
    for m_start, m_end, label in windows:

        # ------------------------------------------------------------------
        # 1. CASH SALES
        # ------------------------------------------------------------------
        m_cash_sales = (
            await db.scalar(
                sa_select(
                    func.coalesce(
                        func.sum(col(ReceiptPayment.amount_base)),
                        Decimal("0.00"),
                    )
                )
                .join(
                    Receipt,
                    col(ReceiptPayment.receipt_id) == col(Receipt.id),
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(
                    col(Branch.firm_id) == firm_id,
                    col(Receipt.sale_type) == SaleType.IMMEDIATE,
                    col(ReceiptPayment.created_at) >= m_start,
                    col(ReceiptPayment.created_at) <= m_end,
                )
            )
        ) or Decimal("0.00")

        if m_cash_sales > 0:
            cash_bal += m_cash_sales
            cash_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Cash Sales",
                    debit=m_cash_sales,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                ),
            )

        # ------------------------------------------------------------------
        # 2. INITIAL CREDIT DEPOSIT
        #
        # `payment.created_at == receipt.created_at` — set explicitly
        # in `create_receipt` after `_apply_payment` so the equality
        # is reliable. Subsequent installments have a strictly later
        # `created_at` (they're created in separate requests).
        # ------------------------------------------------------------------
        m_credit_deposit = (
            await db.scalar(
                sa_select(
                    func.coalesce(
                        func.sum(col(ReceiptPayment.amount_base)),
                        Decimal("0.00"),
                    )
                )
                .join(
                    Receipt,
                    col(ReceiptPayment.receipt_id) == col(Receipt.id),
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(
                    col(Branch.firm_id) == firm_id,
                    col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                    col(ReceiptPayment.created_at) >= m_start,
                    col(ReceiptPayment.created_at) <= m_end,
                    col(ReceiptPayment.created_at) == col(Receipt.created_at),
                )
            )
        ) or Decimal("0.00")

        if m_credit_deposit > 0:
            cash_bal += m_credit_deposit
            cash_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Credit Sales Deposit",
                    debit=m_credit_deposit,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                ),
            )

        # ------------------------------------------------------------------
        # 3. DEBT RECEIVED FROM CUSTOMERS (subsequent installments)
        # ------------------------------------------------------------------
        m_debt_received = (
            await db.scalar(
                sa_select(
                    func.coalesce(
                        func.sum(col(ReceiptPayment.amount_base)),
                        Decimal("0.00"),
                    )
                )
                .join(
                    Receipt,
                    col(ReceiptPayment.receipt_id) == col(Receipt.id),
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(
                    col(Branch.firm_id) == firm_id,
                    col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                    col(ReceiptPayment.created_at) >= m_start,
                    col(ReceiptPayment.created_at) <= m_end,
                    col(ReceiptPayment.created_at) > col(Receipt.created_at),
                )
            )
        ) or Decimal("0.00")

        if m_debt_received > 0:
            cash_bal += m_debt_received
            cash_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Debt Received from Customers",
                    debit=m_debt_received,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                ),
            )

        # ------------------------------------------------------------------
        # 4. LAYAWAY COLLECTED
        # ------------------------------------------------------------------
        m_layaway_collected = (
            await db.scalar(
                sa_select(
                    func.coalesce(
                        func.sum(col(ReceiptPayment.amount_base)),
                        Decimal("0.00"),
                    )
                )
                .join(
                    Receipt,
                    col(ReceiptPayment.receipt_id) == col(Receipt.id),
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(
                    col(Branch.firm_id) == firm_id,
                    col(Receipt.sale_type) == SaleType.LAYAWAY,
                    col(ReceiptPayment.created_at) >= m_start,
                    col(ReceiptPayment.created_at) <= m_end,
                )
            )
        ) or Decimal("0.00")

        if m_layaway_collected > 0:
            cash_bal += m_layaway_collected
            cash_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Layaway Collected",
                    debit=m_layaway_collected,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                ),
            )

        # ------------------------------------------------------------------
        # 5. CASH PAID FOR EXPENSES (non-credit only)
        # ------------------------------------------------------------------
        m_cash_expenses = (
            await db.execute(
                sa_select(
                    col(ExpensesCategory.name),
                    col(ExpensesCategory.bucket),
                    col(Expense.months_covered),
                    func.coalesce(
                        func.sum(col(Expense.amount_base)),
                        Decimal("0.00"),
                    ).label("total"),
                )
                .join(
                    ExpensesCategory,
                    col(Expense.category_id) == col(ExpensesCategory.id),
                )
                .where(
                    col(Expense.firm_id) == firm_id,
                    col(Expense.payment_method)
                    != ExpensePaymentMethod.CREDIT,
                    col(Expense.created_at) >= m_start,
                    col(Expense.created_at) <= m_end,
                )
                .group_by(
                    col(ExpensesCategory.name),
                    col(ExpensesCategory.bucket),
                    col(Expense.months_covered),
                )
                .order_by(
                    col(ExpensesCategory.bucket),
                    col(ExpensesCategory.name),
                )
            )
        ).all()

        for exp_row in m_cash_expenses:
            if exp_row.total > 0:
                cash_bal -= exp_row.total
                desc = (
                    f"{exp_row.name} Paid "
                    f"({exp_row.months_covered} Months Prepaid)"
                    if exp_row.months_covered > 1
                    else f"{exp_row.name} Paid"
                )
                cash_rows.append(
                    make_entry_row(
                        date_label=label,
                        cutoff=m_end,
                        description=desc,
                        debit=Decimal("0.00"),
                        credit=exp_row.total,
                        balance=cash_bal,
                    ),
                )

        # ------------------------------------------------------------------
        # 6. PREPAID RENT AMORTIZATION
        # ------------------------------------------------------------------
        m_new_prepaid_by_cat: dict[Tuple[str, int], Decimal] = {}
        for exp, cat_name in all_opex_records:
            if (
                m_start <= exp.created_at <= m_end
                and exp.months_covered > 1
            ):
                key = (cat_name, exp.months_covered)
                m_new_prepaid_by_cat[key] = (
                    m_new_prepaid_by_cat.get(key, Decimal("0.00"))
                    + exp.amount_base
                )

        for (cat_name, months_cov), upfront_total in (
            m_new_prepaid_by_cat.items()
        ):
            prepaid_bal += upfront_total
            prepaid_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description=(
                        f"{cat_name} Paid Upfront "
                        f"({months_cov} Months)"
                    ),
                    debit=upfront_total,
                    credit=Decimal("0.00"),
                    balance=prepaid_bal,
                ),
            )

        m_cat_recognized: dict[str, Decimal] = {}
        m_cat_prepaid_used: dict[str, Decimal] = {}
        for exp, cat_name in all_opex_records:
            share = expense_amount_for_month(
                exp.amount_base,
                exp.months_covered,
                exp.created_at,
                m_end.year,
                m_end.month,
            )
            if share > 0:
                m_cat_recognized[cat_name] = (
                    m_cat_recognized.get(cat_name, Decimal("0.00"))
                    + share
                )
                if exp.months_covered > 1:
                    m_cat_prepaid_used[cat_name] = (
                        m_cat_prepaid_used.get(cat_name, Decimal("0.00"))
                        + share
                    )

        for cat_name, used_amt in m_cat_prepaid_used.items():
            prepaid_bal -= used_amt
            prepaid_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description=(
                        f"{cat_name} Used "
                        f"({calendar.month_name[m_end.month]})"
                    ),
                    debit=Decimal("0.00"),
                    credit=used_amt,
                    balance=prepaid_bal,
                ),
            )

        for cat_name, rec_amt in m_cat_recognized.items():
            if cat_name not in opex_accounts:
                opex_accounts[cat_name] = {
                    "balance": Decimal("0.00"),
                    "rows": [],
                }
            opex_accounts[cat_name]["balance"] += rec_amt
            opex_accounts[cat_name]["rows"].append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description=cat_name,
                    debit=rec_amt,
                    credit=Decimal("0.00"),
                    balance=opex_accounts[cat_name]["balance"],
                ),
            )

        # ------------------------------------------------------------------
        # 7. UNPAID DEBT ACCOUNT
        # ------------------------------------------------------------------
        m_credit_sales_total = (
            await db.scalar(
                sa_select(
                    func.coalesce(
                        func.sum(col(Receipt.base_total)),
                        Decimal("0.00"),
                    )
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(
                    col(Branch.firm_id) == firm_id,
                    col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                    col(Receipt.delivered_at) >= m_start,
                    col(Receipt.delivered_at) <= m_end,
                )
            )
        ) or Decimal("0.00")

        m_new_unpaid_debt = m_credit_sales_total - m_credit_deposit
        if m_new_unpaid_debt > 0:
            debt_bal += m_new_unpaid_debt
            debt_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Credit Sales (Unpaid Debt Added)",
                    debit=m_new_unpaid_debt,
                    credit=Decimal("0.00"),
                    balance=debt_bal,
                ),
            )

        if m_debt_received > 0:
            debt_bal -= m_debt_received
            debt_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Debt Received from Customers",
                    debit=Decimal("0.00"),
                    credit=m_debt_received,
                    balance=debt_bal,
                ),
            )

        # ------------------------------------------------------------------
        # 8. LAYAWAY LIABILITIES
        # ------------------------------------------------------------------
        if m_layaway_collected > 0:
            layaway_bal += m_layaway_collected
            layaway_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Layaway Collected",
                    debit=Decimal("0.00"),
                    credit=m_layaway_collected,
                    balance=layaway_bal,
                ),
            )

        m_layaway_completed = (
            await db.scalar(
                sa_select(
                    func.coalesce(
                        func.sum(col(Receipt.base_total)),
                        Decimal("0.00"),
                    )
                )
                .join(Branch, col(Receipt.branch_id) == col(Branch.id))
                .where(
                    col(Branch.firm_id) == firm_id,
                    col(Receipt.sale_type) == SaleType.LAYAWAY,
                    col(Receipt.delivered_at) >= m_start,
                    col(Receipt.delivered_at) <= m_end,
                )
            )
        ) or Decimal("0.00")

        if m_layaway_completed > 0:
            layaway_bal -= m_layaway_completed
            layaway_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description=(
                        "Layaway Completed & Picked Up "
                        "(Moved to Sales)"
                    ),
                    debit=m_layaway_completed,
                    credit=Decimal("0.00"),
                    balance=layaway_bal,
                ),
            )

        # ------------------------------------------------------------------
        # 9. SALES REVENUE
        # ------------------------------------------------------------------
        if m_cash_sales > 0:
            revenue_bal += m_cash_sales
            revenue_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Cash Sales",
                    debit=Decimal("0.00"),
                    credit=m_cash_sales,
                    balance=revenue_bal,
                ),
            )

        if m_credit_sales_total > 0:
            revenue_bal += m_credit_sales_total
            revenue_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Credit Sales",
                    debit=Decimal("0.00"),
                    credit=m_credit_sales_total,
                    balance=revenue_bal,
                ),
            )

        if m_layaway_completed > 0:
            revenue_bal += m_layaway_completed
            revenue_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Layaway Sales Completed",
                    debit=Decimal("0.00"),
                    credit=m_layaway_completed,
                    balance=revenue_bal,
                ),
            )

        # ------------------------------------------------------------------
        # 10. GOODS PURCHASE / COS
        # ------------------------------------------------------------------
        m_goods_purchase = (
            await db.execute(
                sa_select(
                    col(ExpensesCategory.name),
                    func.coalesce(
                        func.sum(col(Expense.amount_base)),
                        Decimal("0.00"),
                    ).label("total"),
                )
                .join(
                    ExpensesCategory,
                    col(Expense.category_id) == col(ExpensesCategory.id),
                )
                .where(
                    col(Expense.firm_id) == firm_id,
                    col(ExpensesCategory.bucket)
                    == ExpenseBucket.COST_OF_SALES,
                    col(Expense.created_at) >= m_start,
                    col(Expense.created_at) <= m_end,
                )
                .group_by(col(ExpensesCategory.name))
            )
        ).all()

        for p_row in m_goods_purchase:
            if p_row.total > 0:
                cos_bal += p_row.total
                cos_rows.append(
                    make_entry_row(
                        date_label=label,
                        cutoff=m_end,
                        description=p_row.name,
                        debit=p_row.total,
                        credit=Decimal("0.00"),
                        balance=cos_bal,
                    ),
                )

        # ------------------------------------------------------------------
        # 11. TRADE PAYABLES
        # ------------------------------------------------------------------
        m_supplier_credit = (
            await db.scalar(
                sa_select(
                    func.coalesce(
                        func.sum(col(Expense.amount_base)),
                        Decimal("0.00"),
                    )
                ).where(
                    col(Expense.firm_id) == firm_id,
                    col(Expense.payment_method)
                    == ExpensePaymentMethod.CREDIT,
                    col(Expense.created_at) >= m_start,
                    col(Expense.created_at) <= m_end,
                )
            )
        ) or Decimal("0.00")

        if m_supplier_credit > 0:
            payables_bal += m_supplier_credit
            payables_rows.append(
                make_entry_row(
                    date_label=label,
                    cutoff=m_end,
                    description="Supplier Credit Purchases",
                    debit=Decimal("0.00"),
                    credit=m_supplier_credit,
                    balance=payables_bal,
                ),
            )

    # =========================================================================
    # PERIOD-END ADJUSTMENTS — Inventory & ECL
    # =========================================================================
    if opening_stock > 0:
        cos_bal += opening_stock
        cos_rows.insert(
            0,
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description=(
                    "Opening Stock Transferred to Cost of Sales"
                ),
                debit=opening_stock,
                credit=Decimal("0.00"),
                balance=cos_bal,
            ),
        )
        inv_bal -= opening_stock
        inventory_rows.append(
            make_entry_row(
                date_label=opening_label,
                cutoff=start_dt,
                description=(
                    "Opening Stock Transferred to Cost of Sales"
                ),
                debit=Decimal("0.00"),
                credit=opening_stock,
                balance=inv_bal,
            ),
        )

    if closing_stock > 0:
        cos_bal -= closing_stock
        cos_rows.append(
            make_entry_row(
                date_label=final_label,
                cutoff=end_dt,
                description=(
                    "Less: Closing Stock Counted on Hand (IAS 2)"
                ),
                debit=Decimal("0.00"),
                credit=closing_stock,
                balance=cos_bal,
            ),
        )
        inv_bal += closing_stock
        inventory_rows.append(
            make_entry_row(
                date_label=final_label,
                cutoff=end_dt,
                description="Closing Stock Counted on Hand",
                debit=closing_stock,
                credit=Decimal("0.00"),
                balance=inv_bal,
            ),
        )

    ecl_allowance = (
        debt_bal * ecl_rate
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    ecl_rows: list[LedgerEntryRow] = []
    impairment_rows: list[LedgerEntryRow] = []

    if ecl_allowance > 0:
        ecl_rows.append(
            make_entry_row(
                date_label=final_label,
                cutoff=end_dt,
                description=(
                    f"Expected Credit Loss Provision "
                    f"({int(ecl_rate * 100)}% of ${debt_bal} "
                    f"Unpaid Debt)"
                ),
                debit=Decimal("0.00"),
                credit=ecl_allowance,
                balance=ecl_allowance,
            ),
        )
        impairment_rows.append(
            make_entry_row(
                date_label=final_label,
                cutoff=end_dt,
                description=(
                    f"Impairment Loss on Unpaid Debt "
                    f"({int(ecl_rate * 100)}% ECL)"
                ),
                debit=ecl_allowance,
                credit=Decimal("0.00"),
                balance=ecl_allowance,
            ),
        )

    # =========================================================================
    # ASSEMBLE BLOCKS + TRIAL BALANCE + RESPONSE
    # =========================================================================
    accounts: list[LedgerAccountBlock] = [
        LedgerAccountBlock(
            account_name="Cash Account",
            account_type="Asset",
            ifrs_reference="IAS 7",
            rows=cash_rows,
            ending_balance=cash_bal,
        ),
        LedgerAccountBlock(
            account_name="Total Unpaid Debt (Trade Receivables)",
            account_type="Asset",
            ifrs_reference="IFRS 9",
            rows=debt_rows,
            ending_balance=debt_bal,
        ),
        LedgerAccountBlock(
            account_name="Allowance for Expected Credit Losses",
            account_type="Contra-Asset",
            ifrs_reference="IFRS 9",
            rows=ecl_rows,
            ending_balance=ecl_allowance,
        ),
        LedgerAccountBlock(
            account_name="Prepaid Rent (Unexpired Months)",
            account_type="Asset",
            ifrs_reference="IAS 1",
            rows=prepaid_rows,
            ending_balance=prepaid_bal,
        ),
        LedgerAccountBlock(
            account_name="Inventory (Closing Stock)",
            account_type="Asset",
            ifrs_reference="IAS 2",
            rows=inventory_rows,
            ending_balance=inv_bal,
        ),
        LedgerAccountBlock(
            account_name="Layaway Deposits (Contract Liabilities)",
            account_type="Liability",
            ifrs_reference="IFRS 15",
            rows=layaway_rows,
            ending_balance=layaway_bal,
        ),
    ]

    if payables_bal > 0:
        accounts.append(
            LedgerAccountBlock(
                account_name="Trade Payables",
                account_type="Liability",
                ifrs_reference="IAS 1",
                rows=payables_rows,
                ending_balance=payables_bal,
            ),
        )

    if retained_earnings_bal != 0:
        accounts.append(
            LedgerAccountBlock(
                account_name="Retained Earnings (Prior Periods b/f)",
                account_type="Equity",
                ifrs_reference="IAS 1",
                rows=retained_earnings_rows,
                ending_balance=retained_earnings_bal,
            ),
        )

    accounts.extend([
        LedgerAccountBlock(
            account_name="Sales Revenue",
            account_type="Income",
            ifrs_reference="IFRS 15",
            rows=revenue_rows,
            ending_balance=revenue_bal,
        ),
        LedgerAccountBlock(
            account_name="Goods Purchase / Cost of Sales",
            account_type="Expense",
            ifrs_reference="IAS 2",
            rows=cos_rows,
            ending_balance=cos_bal,
        ),
    ])

    for cat_name, data in opex_accounts.items():
        accounts.append(
            LedgerAccountBlock(
                account_name=cat_name,
                account_type="Expense",
                ifrs_reference="IAS 1",
                rows=data["rows"],
                ending_balance=data["balance"],
            ),
        )

    if ecl_allowance > 0:
        accounts.append(
            LedgerAccountBlock(
                account_name="Impairment Loss on Unpaid Debt",
                account_type="Expense",
                ifrs_reference="IFRS 9",
                rows=impairment_rows,
                ending_balance=ecl_allowance,
            ),
        )

    trial_balance, total_debits, total_credits = build_trial_balance(
        accounts,
    )

    # Partial-period flag
    partial = False
    reason: str | None = None
    if nominal_period_start is not None:
        reason = partial_period_reason(
            firm_created_at=firm.created_at,
            effective_start=start_dt,
            nominal_start=nominal_period_start,
        )
        partial = reason is not None

    return GeneralLedgerViewResponse(
        firm_id=firm_id,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        branches_included=branch_numbers,
        title=title,
        period_start=start_dt,
        period_end=end_dt,
        is_partial_period=partial,
        partial_period_reason=reason,
        total_unpaid_debt=debt_bal,
        accounts=accounts,
        trial_balance=trial_balance,
        total_debits=total_debits,
        total_credits=total_credits,
        is_balanced=(total_debits == total_credits),
    )


# =============================================================================
# PUBLIC PERIOD VIEWS — with effective-start clamping
# =============================================================================

async def get_monthly_ledger_view(
    firm_slug: str,
    month_year: str,
    opening_stock: Decimal,
    closing_stock: Decimal,
    ecl_rate: Decimal,
    db: AsyncSession,
    current_user: ReadUser,
) -> GeneralLedgerViewResponse:
    firm, fid = await _load_firm_for_ledger(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    year, month, display_label = parse_month_year_param(month_year)
    nominal_start = month_start_dt(year, month)
    end_dt = month_end_2359_dt(year, month)

    effective_start = effective_period_start(
        nominal_start, firm.created_at,
    )

    if effective_start > end_dt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No data available for {display_label}. The firm "
                f"was created after this period ended."
            ),
        )

    return await compute_general_ledger(
        db=db,
        firm=firm,
        title=f"Monthly General Ledger — {display_label}",
        start_dt=effective_start,
        end_dt=end_dt,
        nominal_period_start=nominal_start,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
    )


async def get_quarterly_ledger_view(
    firm_slug: str,
    quarter_year: str,
    opening_stock: Decimal,
    closing_stock: Decimal,
    ecl_rate: Decimal,
    db: AsyncSession,
    current_user: ReadUser,
) -> GeneralLedgerViewResponse:
    firm, fid = await _load_firm_for_ledger(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    year, q_num, display_label = parse_quarter_year_param(quarter_year)
    _, start_m, end_m = QUARTER_DEFINITIONS[q_num]

    nominal_start = month_start_dt(year, start_m)
    end_dt = month_end_2359_dt(year, end_m)

    effective_start = effective_period_start(
        nominal_start, firm.created_at,
    )

    if effective_start > end_dt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No data available for {display_label}. The firm "
                f"was created after this period ended."
            ),
        )

    return await compute_general_ledger(
        db=db,
        firm=firm,
        title=f"Quarterly General Ledger — {display_label}",
        start_dt=effective_start,
        end_dt=end_dt,
        nominal_period_start=nominal_start,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
    )


async def get_yearly_ledger_view(
    firm_slug: str,
    year: int,
    opening_stock: Decimal,
    closing_stock: Decimal,
    ecl_rate: Decimal,
    db: AsyncSession,
    current_user: ReadUser,
) -> GeneralLedgerViewResponse:
    firm, fid = await _load_firm_for_ledger(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    nominal_start = month_start_dt(year, 1)
    end_dt = month_end_2359_dt(year, 12)

    effective_start = effective_period_start(
        nominal_start, firm.created_at,
    )

    if effective_start > end_dt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No data available for {year}. The firm was created "
                f"after this year ended."
            ),
        )

    return await compute_general_ledger(
        db=db,
        firm=firm,
        title=f"Yearly General Ledger — Year Ending December 31, {year}",
        start_dt=effective_start,
        end_dt=end_dt,
        nominal_period_start=nominal_start,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
    )






"""Financial Statements logic — consolidated firm-level."""

import calendar
import logging
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select as sa_select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from api.core.country import SaleType
from api.core.guards import guard_firm_state, guard_user_state
from api.core.services import STATEMENTS_SERVICE_CODE
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.ledger.builders import partial_period_reason
from api.ledger.helpers import (
    QUARTER_DEFINITIONS,
    build_month_windows_2359,
    effective_period_start,
    expense_amount_for_month,
    month_end_2359_dt,
    month_start_dt,
    parse_month_year_param,
    parse_quarter_year_param,
    unexpired_prepaid_before,
)
from api.ledger.logics import (
    _get_firm_active_month_tuples,
    _get_firm_branch_numbers,
    _get_opening_balances_before,
)
from api.models.expenses import (
    Expense,
    ExpenseBucket,
    ExpensePaymentMethod,
    ExpensesCategory,
)
from api.models.firm import Branch, Firm
from api.models.receipts import Receipt, ReceiptPayment
from api.statements.schemas import (
    AssetsSection,
    AvailableStatementPeriodsResponse,
    BalanceSheetStatement,
    CashFlowStatement,
    CostOfSalesSection,
    EquitySection,
    FinancialStatementsViewResponse,
    LiabilitiesSection,
    OperatingCashFlowsSection,
    OperatingExpensesSection,
    ProfitAndLossStatement,
    RevenueSection,
    StatementMonthOption,
    StatementQuarterOption,
    StatementYearOption,
)
from api.subscriptions.logics.access import (
    assert_firm_has_active_service,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _load_firm_for_statements(
    *,
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Firm, int]:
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
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=STATEMENTS_SERVICE_CODE,
    )
    return firm, fid


async def get_available_statement_periods(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> AvailableStatementPeriodsResponse:
    firm, fid = await _load_firm_for_statements(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    active_ym = await _get_firm_active_month_tuples(db, fid)
    firm_created_ym = (firm.created_at.year, firm.created_at.month)
    firm_created_q = (
        firm.created_at.year,
        (firm.created_at.month - 1) // 3 + 1,
    )

    months: list[StatementMonthOption] = []
    quarter_keys: set[tuple[int, int]] = set()
    year_keys: set[int] = set()

    for y, m in active_ym:
        m_name = calendar.month_name[m]
        months.append(
            StatementMonthOption(
                label=f"{m_name} {y}",
                slug=f"{m_name}-{y}",
                year=y,
                month=m,
                is_partial=(firm_created_ym == (y, m)),
            )
        )
        q_num = (m - 1) // 3 + 1
        quarter_keys.add((y, q_num))
        year_keys.add(y)

    quarters = [
        StatementQuarterOption(
            label=f"{QUARTER_DEFINITIONS[q][0]} {y}",
            slug=f"{QUARTER_DEFINITIONS[q][0]}-{y}",
            year=y,
            quarter_number=q,
            is_partial=(firm_created_q == (y, q)),
        )
        for y, q in sorted(quarter_keys)
    ]

    years = [
        StatementYearOption(
            label=str(y),
            year=y,
            is_partial=(
                firm.created_at.year == y
                and not (
                    firm.created_at.month == 1
                    and firm.created_at.day == 1
                )
            ),
        )
        for y in sorted(year_keys)
    ]

    return AvailableStatementPeriodsResponse(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        months=months,
        quarters=quarters,
        years=years,
    )


async def compute_financial_statements(
    db: AsyncSession,
    firm: Firm,
    report_title: str,
    start_dt: datetime,
    end_dt: datetime,
    nominal_period_start: datetime | None = None,
    ecl_rate: Decimal = Decimal("0.05"),
) -> FinancialStatementsViewResponse:
    firm_id = firm_id_of(firm)
    branch_numbers = await _get_firm_branch_numbers(db, firm_id)
    windows = build_month_windows_2359(start_dt, end_dt)
    end_date_label = (
        f"{calendar.month_name[end_dt.month]} {end_dt.day}, {end_dt.year}"
    )

    opening_stock = Decimal("0.00")
    closing_stock = Decimal("0.00")
    inventory_note = (
        "Direct Purchases Proxy (IAS 2 Periodic Method): Opening "
        "and closing stock are recorded as $0.00 because the "
        "Inventory & Product service is not active on this account."
    )

    ob = await _get_opening_balances_before(
        db, firm_id, start_dt, opening_stock,
    )

    # =========================================================================
    # A. PROFIT OR LOSS
    # =========================================================================

    cash_sales = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Receipt.base_total)),
                    Decimal("0.00"),
                )
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.IMMEDIATE,
                col(Receipt.delivered_at) >= start_dt,
                col(Receipt.delivered_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    credit_sales = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Receipt.base_total)),
                    Decimal("0.00"),
                )
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(Receipt.delivered_at) >= start_dt,
                col(Receipt.delivered_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    layaway_completed = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Receipt.base_total)),
                    Decimal("0.00"),
                )
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.LAYAWAY,
                col(Receipt.delivered_at) >= start_dt,
                col(Receipt.delivered_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    total_revenue = cash_sales + credit_sales + layaway_completed

    goods_purchase = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Expense.amount_base)),
                    Decimal("0.00"),
                )
            )
            .join(
                ExpensesCategory,
                col(Expense.category_id) == col(ExpensesCategory.id),
            )
            .where(
                col(Expense.firm_id) == firm_id,
                col(ExpensesCategory.bucket) == ExpenseBucket.COST_OF_SALES,
                col(Expense.created_at) >= start_dt,
                col(Expense.created_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    total_cost_of_sales = opening_stock + goods_purchase - closing_stock
    gross_profit = total_revenue - total_cost_of_sales

    if total_revenue > Decimal("0.00"):
        gross_margin_pct = (
            (gross_profit / total_revenue) * Decimal("100")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        gross_margin_pct = Decimal("0.00")

    all_opex_records = (
        await db.execute(
            sa_select(Expense, col(ExpensesCategory.name))
            .join(
                ExpensesCategory,
                col(Expense.category_id) == col(ExpensesCategory.id),
            )
            .where(
                col(Expense.firm_id) == firm_id,
                col(ExpensesCategory.bucket)
                == ExpenseBucket.OPERATING_EXPENSE,
                col(Expense.created_at) <= end_dt,
            )
            .order_by(col(ExpensesCategory.name).asc())
        )
    ).all()

    opex_items: dict[str, Decimal] = {}
    for _, m_end, _ in windows:
        for exp, cat_name in all_opex_records:
            share = expense_amount_for_month(
                exp.amount_base,
                exp.months_covered,
                exp.created_at,
                m_end.year,
                m_end.month,
            )
            if share > 0:
                opex_items[cat_name] = (
                    opex_items.get(cat_name, Decimal("0.00")) + share
                )

    total_recognized_opex = sum(
        opex_items.values(), Decimal("0.00"),
    )

    # =========================================================================
    # B. BALANCE SHEET as at end_dt
    # =========================================================================

    cum_credit_delivered = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Receipt.base_total)),
                    Decimal("0.00"),
                )
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(Receipt.delivered_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    cum_credit_paid = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(ReceiptPayment.amount_base)),
                    Decimal("0.00"),
                )
            )
            .join(
                Receipt,
                col(ReceiptPayment.receipt_id) == col(Receipt.id),
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(ReceiptPayment.created_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    total_unpaid_debt_gross = cum_credit_delivered - cum_credit_paid
    ecl_allowance = (
        total_unpaid_debt_gross * ecl_rate
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    net_trade_receivables = total_unpaid_debt_gross - ecl_allowance

    next_month_start = (
        month_start_dt(end_dt.year + 1, 1)
        if end_dt.month == 12
        else month_start_dt(end_dt.year, end_dt.month + 1)
    )
    ending_prepaid_rent = sum(
        (
            unexpired_prepaid_before(
                exp.amount_base,
                exp.months_covered,
                exp.created_at,
                next_month_start,
            )
            for exp, _ in all_opex_records
            if exp.months_covered > 1
        ),
        Decimal("0.00"),
    )

    cum_cash_in = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(ReceiptPayment.amount_base)),
                    Decimal("0.00"),
                )
            )
            .join(
                Receipt,
                col(ReceiptPayment.receipt_id) == col(Receipt.id),
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(ReceiptPayment.created_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    cum_cash_out = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Expense.amount_base)),
                    Decimal("0.00"),
                )
            ).where(
                col(Expense.firm_id) == firm_id,
                col(Expense.payment_method)
                != ExpensePaymentMethod.CREDIT,
                col(Expense.created_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    ending_cash = cum_cash_in - cum_cash_out

    layaway_deposits_held = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(ReceiptPayment.amount_base)),
                    Decimal("0.00"),
                )
            )
            .join(
                Receipt,
                col(ReceiptPayment.receipt_id) == col(Receipt.id),
            )
            .join(Branch, col(Receipt.branch_id) == col(Branch.id))
            .where(
                col(Branch.firm_id) == firm_id,
                col(Receipt.sale_type) == SaleType.LAYAWAY,
                col(ReceiptPayment.created_at) <= end_dt,
                or_(
                    col(Receipt.delivered_at).is_(None),
                    col(Receipt.delivered_at) > end_dt,
                ),
            )
        )
    ) or Decimal("0.00")

    trade_payables = (
        await db.scalar(
            sa_select(
                func.coalesce(
                    func.sum(col(Expense.amount_base)),
                    Decimal("0.00"),
                )
            ).where(
                col(Expense.firm_id) == firm_id,
                col(Expense.payment_method)
                == ExpensePaymentMethod.CREDIT,
                col(Expense.created_at) <= end_dt,
            )
        )
    ) or Decimal("0.00")

    total_operating_expenses = total_recognized_opex + ecl_allowance
    current_period_net_profit = gross_profit - total_operating_expenses

    total_assets = (
        closing_stock
        + net_trade_receivables
        + ending_prepaid_rent
        + ending_cash
    )
    total_liabilities = layaway_deposits_held + trade_payables
    total_equity = total_assets - total_liabilities
    total_equity_and_liabilities = total_equity + total_liabilities

    # =========================================================================
    # C. CASH FLOWS
    # =========================================================================
    change_in_inventory = closing_stock - opening_stock
    change_in_unpaid_debt = total_unpaid_debt_gross - ob["unpaid_debt"]
    change_in_prepaid_rent = ending_prepaid_rent - ob["prepaid_rent"]
    change_in_layaways = layaway_deposits_held - ob["layaway_liabilities"]
    change_in_payables = trade_payables - ob["trade_payables"]

    net_cash_operating = (
        current_period_net_profit
        + ecl_allowance
        - change_in_inventory
        - change_in_unpaid_debt
        - change_in_prepaid_rent
        + change_in_layaways
        + change_in_payables
    )

    # Partial-period flags
    partial = False
    reason: str | None = None
    if nominal_period_start is not None:
        reason = partial_period_reason(
            firm_created_at=firm.created_at,
            effective_start=start_dt,
            nominal_start=nominal_period_start,
        )
        partial = reason is not None

    return FinancialStatementsViewResponse(
        firm_id=firm_id,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        branches_included=branch_numbers,
        report_title=report_title,
        period_start=start_dt,
        period_end=end_dt,
        is_partial_period=partial,
        partial_period_reason=reason,
        profit_and_loss=ProfitAndLossStatement(
            statement_title=(
                f"Statement of Profit or Loss for the Period Ended "
                f"{end_date_label}"
            ),
            revenue=RevenueSection(
                cash_sales=cash_sales,
                credit_sales=credit_sales,
                layaway_sales_completed=layaway_completed,
                total_revenue=total_revenue,
            ),
            cost_of_sales=CostOfSalesSection(
                opening_stock=opening_stock,
                goods_purchase=goods_purchase,
                less_closing_stock=closing_stock,
                total_cost_of_sales=total_cost_of_sales,
                inventory_method_note=inventory_note,
            ),
            gross_profit=gross_profit,
            gross_margin_percent=gross_margin_pct,
            operating_expenses=OperatingExpensesSection(
                items=opex_items,
                impairment_loss_ecl=ecl_allowance,
                total_operating_expenses=total_operating_expenses,
            ),
            net_profit=current_period_net_profit,
        ),
        balance_sheet=BalanceSheetStatement(
            statement_title=(
                f"Statement of Financial Position as at "
                f"{end_date_label}"
            ),
            as_at_date=end_dt.date(),
            assets=AssetsSection(
                inventory_closing_stock=closing_stock,
                total_unpaid_debt_gross=total_unpaid_debt_gross,
                less_ecl_allowance=ecl_allowance,
                net_trade_receivables=net_trade_receivables,
                prepaid_rent_unexpired=ending_prepaid_rent,
                cash_and_cash_equivalents=ending_cash,
                total_assets=total_assets,
            ),
            equity=EquitySection(
                retained_earnings_brought_forward=ob["retained_earnings"],
                current_period_net_profit=current_period_net_profit,
                total_equity=total_equity,
            ),
            liabilities=LiabilitiesSection(
                layaway_deposits_held=layaway_deposits_held,
                trade_payables_supplier_credit=trade_payables,
                total_liabilities=total_liabilities,
            ),
            total_equity_and_liabilities=total_equity_and_liabilities,
            is_balanced=(
                total_assets == total_equity_and_liabilities
            ),
        ),
        cash_flow_statement=CashFlowStatement(
            statement_title=(
                f"Statement of Cash Flows for the Period Ended "
                f"{end_date_label}"
            ),
            operating_activities=OperatingCashFlowsSection(
                net_profit=current_period_net_profit,
                non_cash_impairment_loss_ecl=ecl_allowance,
                change_in_inventory=-change_in_inventory,
                change_in_unpaid_debt=-change_in_unpaid_debt,
                change_in_prepaid_rent=-change_in_prepaid_rent,
                change_in_layaway_deposits=change_in_layaways,
                change_in_trade_payables=change_in_payables,
                net_cash_from_operating_activities=net_cash_operating,
            ),
            investing_activities_net=Decimal("0.00"),
            financing_activities_net=Decimal("0.00"),
            net_increase_or_decrease_in_cash=net_cash_operating,
            opening_cash_balance=ob["cash"],
            closing_cash_balance=ending_cash,
        ),
    )


# =============================================================================
# PUBLIC PERIOD VIEWS — same clamping pattern
# =============================================================================

async def get_monthly_statements_view(
    firm_slug: str,
    month_year: str,
    ecl_rate: Decimal,
    db: AsyncSession,
    current_user: ReadUser,
) -> FinancialStatementsViewResponse:
    firm, fid = await _load_firm_for_statements(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    year, month, display_label = parse_month_year_param(month_year)
    nominal_start = month_start_dt(year, month)
    end_dt = month_end_2359_dt(year, month)

    effective_start = effective_period_start(
        nominal_start, firm.created_at,
    )

    if effective_start > end_dt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No data available for {display_label}. The firm "
                f"was created after this period ended."
            ),
        )

    return await compute_financial_statements(
        db=db,
        firm=firm,
        report_title=f"Monthly Financial Statements — {display_label}",
        start_dt=effective_start,
        end_dt=end_dt,
        nominal_period_start=nominal_start,
        ecl_rate=ecl_rate,
    )


async def get_quarterly_statements_view(
    firm_slug: str,
    quarter_year: str,
    ecl_rate: Decimal,
    db: AsyncSession,
    current_user: ReadUser,
) -> FinancialStatementsViewResponse:
    firm, fid = await _load_firm_for_statements(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    year, q_num, display_label = parse_quarter_year_param(quarter_year)
    _, start_m, end_m = QUARTER_DEFINITIONS[q_num]

    nominal_start = month_start_dt(year, start_m)
    end_dt = month_end_2359_dt(year, end_m)

    effective_start = effective_period_start(
        nominal_start, firm.created_at,
    )

    if effective_start > end_dt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No data available for {display_label}. The firm "
                f"was created after this period ended."
            ),
        )

    return await compute_financial_statements(
        db=db,
        firm=firm,
        report_title=f"Quarterly Financial Statements — {display_label}",
        start_dt=effective_start,
        end_dt=end_dt,
        nominal_period_start=nominal_start,
        ecl_rate=ecl_rate,
    )


async def get_yearly_statements_view(
    firm_slug: str,
    year: int,
    ecl_rate: Decimal,
    db: AsyncSession,
    current_user: ReadUser,
) -> FinancialStatementsViewResponse:
    firm, fid = await _load_firm_for_statements(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    nominal_start = month_start_dt(year, 1)
    end_dt = month_end_2359_dt(year, 12)

    effective_start = effective_period_start(
        nominal_start, firm.created_at,
    )

    if effective_start > end_dt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No data available for {year}. The firm was created "
                f"after this year ended."
            ),
        )

    return await compute_financial_statements(
        db=db,
        firm=firm,
        report_title=(
            f"Final Accounts & Financial Statements — Year Ending "
            f"December 31, {year}"
        ),
        start_dt=effective_start,
        end_dt=end_dt,
        nominal_period_start=nominal_start,
        ecl_rate=ecl_rate,
    )




class StatementMonthOption(BaseModel):
    label: str
    slug: str
    year: int
    month: int
    is_partial: bool = False


class StatementQuarterOption(BaseModel):
    label: str
    slug: str
    year: int
    quarter_number: int
    is_partial: bool = False


class StatementYearOption(BaseModel):
    label: str
    year: int
    is_partial: bool = False


class FinancialStatementsViewResponse(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency
    branches_included: list[str]
    report_title: str
    period_start: datetime
    period_end: datetime

    is_partial_period: bool = False
    partial_period_reason: str | None = None

    profit_and_loss: ProfitAndLossStatement
    balance_sheet: BalanceSheetStatement
    cash_flow_statement: CashFlowStatement




#routes statement 

"""Financial Statements routes."""

from decimal import Decimal

from fastapi import APIRouter, Path, Query

from api.deps import CurrentUser, DBDep
from api.statements.logics import (
    get_available_statement_periods,
    get_monthly_statements_view,
    get_quarterly_statements_view,
    get_yearly_statements_view,
)
from api.statements.schemas import (
    AvailableStatementPeriodsResponse,
    FinancialStatementsViewResponse,
)


router = APIRouter(
    prefix="/firms/{firm_slug}/statements",
    tags=["Financial Statements"],
)


@router.get(
    "/available-periods",
    response_model=AvailableStatementPeriodsResponse,
    summary=(
        "Available months, quarters, and years for the "
        "Financial Statements menu"
    ),
)
async def available_periods(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await get_available_statement_periods(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )


@router.get(
    "/monthly/{month_year}",
    response_model=FinancialStatementsViewResponse,
    summary=(
        "Consolidated Monthly Profit & Loss, Balance Sheet, "
        "and Cash Flows"
    ),
)
async def monthly_statements(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    month_year: str = Path(
        ...,
        examples=["January 2026"],
        description="Month and year (e.g., 'January 2026')",
    ),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_monthly_statements_view(
        firm_slug=firm_slug,
        month_year=month_year,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/quarterly/{quarter_year}",
    response_model=FinancialStatementsViewResponse,
    summary=(
        "Consolidated Quarterly Financial Statements "
        "(e.g. 'January-March 2026')"
    ),
)
async def quarterly_statements(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    quarter_year: str = Path(
        ...,
        examples=["January-March 2026"],
        description="Quarter and year (e.g., 'January-March 2026')",
    ),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_quarterly_statements_view(
        firm_slug=firm_slug,
        quarter_year=quarter_year,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/yearly/{year}",
    response_model=FinancialStatementsViewResponse,
    summary=(
        "Consolidated Yearly Final Accounts (Profit & Loss, "
        "Balance Sheet, Cash Flows) ending December 31"
    ),
)
async def yearly_statements(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    year: int = Path(
        ...,
        examples=[2026],
        ge=2000,
        le=2100,
        description="Selected year (e.g., 2026)",
    ),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_yearly_statements_view(
        firm_slug=firm_slug,
        year=year,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )



"""General Ledger routes."""

from decimal import Decimal

from fastapi import APIRouter, Path, Query, status

from api.deps import CurrentUser, DBDep
from api.ledger.logics import (
    get_available_ledger_periods,
    get_monthly_ledger_view,
    get_quarterly_ledger_view,
    get_yearly_ledger_view,
)
from api.ledger.schemas import (
    AvailablePeriodsResponse,
    GeneralLedgerViewResponse,
)


router = APIRouter(
    prefix="/firms/{firm_slug}/ledger",
    tags=["General Ledger"],
)


# =============================================================================
# AVAILABLE PERIODS
# =============================================================================

@router.get(
    "/available-periods",
    response_model=AvailablePeriodsResponse,
    summary="Available months, quarters, and years for a firm's ledger menu",
)
async def available_periods(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await get_available_ledger_periods(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )


# =============================================================================
# MONTHLY — GET /firms/{firm_slug}/ledger/monthly/{month_year}
# =============================================================================

@router.get(
    "/monthly/{month_year}",
    response_model=GeneralLedgerViewResponse,
    summary="Consolidated Monthly General Ledger (e.g. 'January 2026')",
)
async def monthly_ledger(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    month_year: str = Path(
        ...,
        examples=["January 2026"],
        description="Month and year (e.g., 'January 2026')",
    ),
    opening_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_monthly_ledger_view(
        firm_slug=firm_slug,
        month_year=month_year,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# QUARTERLY — GET /firms/{firm_slug}/ledger/quarterly/{quarter_year}
# =============================================================================

@router.get(
    "/quarterly/{quarter_year}",
    response_model=GeneralLedgerViewResponse,
    summary=(
        "Consolidated Quarterly General Ledger "
        "(e.g. 'January-March 2026')"
    ),
)
async def quarterly_ledger(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    quarter_year: str = Path(
        ...,
        examples=["January-March 2026"],
        description=(
            "Quarter and year (e.g., 'January-March 2026')"
        ),
    ),
    opening_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_quarterly_ledger_view(
        firm_slug=firm_slug,
        quarter_year=quarter_year,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# YEARLY — GET /firms/{firm_slug}/ledger/yearly/{year}
# =============================================================================

@router.get(
    "/yearly/{year}",
    response_model=GeneralLedgerViewResponse,
    summary=(
        "Consolidated Yearly General Ledger ending December 31"
    ),
)
async def yearly_ledger(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    year: int = Path(
        ...,
        examples=[2026],
        ge=2000,
        le=2100,
        description="Selected year (e.g., 2026)",
    ),
    opening_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_yearly_ledger_view(
        firm_slug=firm_slug,
        year=year,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )










