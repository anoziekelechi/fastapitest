the General Ledger is consolidated at the firm_id level across all branches (branch_no 1, 2, 3...), 
so if Branch 1 has $40 Cash Sales and $20 Credit Sales, and Branch 2 has $100 Cash Sales and $50 Credit Sales, 
the firm's General Ledger automatically sums all branches together to show $140 Cash Sales and $70 Credit Sales 
(and likewise sums every sale type, debt payment, layaway, and itemised expense across all branches of that firm at end of every month at 23:59hour).

all financial year ends 31 December 23:59hrs if user start this service at september its yearly ledger will reads Sep  to Dec 31 2026 and so forth

"""
Frontend will show to user view ledger
Monthly quarterly yearly
If user click monthly backend will show available month ledger for user firm and Frontend shows it for user to select
January 2026,February 2026 ...December 2026 if he click any month backend will compute it and Frontend display it the routes takes monthyear as parameter 

Same apply to quarterly if user click quarterly backend will get available quarterly reports show January-march 2026 ,April-june 2026,July-sept 2026 October-December 2026 etc 
If click yearly backend displays available yearly report frontend displays it 2025,2026,2027 
etc if click any year backend compute it and displays it 

"""


1. schemas/ledger.py

python
from datetime import datetime
from decimal import Decimal
from typing import List
from pydantic import BaseModel

class AvailableMonthOption(BaseModel):
    label: str              # e.g., "January 2026"
    slug: str               # e.g., "January-2026"
    year: int
    month: int

class AvailableQuarterOption(BaseModel):
    label: str              # e.g., "January-March 2026"
    slug: str               # e.g., "January-March-2026"
    year: int
    quarter_number: int     # 1, 2, 3, or 4

class AvailableYearOption(BaseModel):
    label: str              # e.g., "2026"
    year: int

class AvailablePeriodsResponse(BaseModel):
    firm_id: int
    firm_name: str
    months: List[AvailableMonthOption]
    quarters: List[AvailableQuarterOption]
    years: List[AvailableYearOption]

class LedgerEntryRow(BaseModel):
    date: str               # e.g., "January 31, 2026 23:59"
    cutoff_timestamp: datetime
    description: str
    debit: Decimal
    credit: Decimal
    balance: Decimal

class LedgerAccountBlock(BaseModel):
    account_name: str
    account_type: str       # "Asset", "Contra-Asset", "Liability", "Equity", "Income", "Expense"
    ifrs_reference: str     # "IFRS 15", "IAS 2", "IFRS 9", "IAS 7", "IAS 1"
    rows: List[LedgerEntryRow]
    ending_balance: Decimal

class TrialBalanceItem(BaseModel):
    account_name: str
    account_type: str
    debit: Decimal
    credit: Decimal

class GeneralLedgerViewResponse(BaseModel):
    firm_id: int
    firm_name: str
    branches_included: List[int]  # e.g., [1, 2, 3] — all branch_no consolidated
    title: str                    # e.g., "General Ledger — January 2026"
    period_start: datetime
    period_end: datetime
    total_unpaid_debt: Decimal
    accounts: List[LedgerAccountBlock]
    trial_balance: List[TrialBalanceItem]
    total_debits: Decimal
    total_credits: Decimal
    is_balanced: bool
Use code with caution.

2. logics/ledger.py

Notice how every Receipt and ReceiptPayment query joins Branch (Branch.firm_id == firm_id), and every Expense query filters by Expense.firm_id == firm_id (covering all branches of the firm).
python
import calendar
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Tuple

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from models.branches import Branch
from models.expenses import Expense, ExpensesCategory
from models.firms import Firm
from models.receipts import Receipt, ReceiptPayment
from schemas.expenses import ExpenseBucket, PaymentMethod
from schemas.ledger import (
    AvailableMonthOption,
    AvailablePeriodsResponse,
    AvailableQuarterOption,
    AvailableYearOption,
    GeneralLedgerViewResponse,
    LedgerAccountBlock,
    LedgerEntryRow,
    TrialBalanceItem,
)
from schemas.receipts import SaleType

# =============================================================================
# 1. FIRM OWNERSHIP & BRANCH HELPERS
# =============================================================================

async def _verify_firm_ownership(db: AsyncSession, firm_id: int, current_user) -> Firm:
    firm = await db.scalar(
        select(Firm).where(
            Firm.id == firm_id,
            Firm.owner_id == current_user.id,  # Change to Firm.user_id if named user_id
        )
    )
    if not firm:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Firm not found or you do not have access to this firm.",
        )
    return firm

async def _get_firm_branch_numbers(db: AsyncSession, firm_id: int) -> List[int]:
    result = await db.scalars(
        select(Branch.branch_no)
        .where(Branch.firm_id == firm_id)
        .order_by(Branch.branch_no.asc())
    )
    return list(result.all())

# =============================================================================
# 2. DATE & 23:59:59 CUT-OFF HELPERS
# =============================================================================

MONTH_NAME_TO_NUM = {name.lower(): idx for idx, name in enumerate(calendar.month_name) if idx > 0}

QUARTER_DEFINITIONS = {
    1: ("January-March", 1, 3),
    2: ("April-June", 4, 6),
    3: ("July-September", 7, 9),
    4: ("October-December", 10, 12),
}

QUARTER_SLUG_TO_NUM = {
    "january-march": 1, "january-mar": 1, "jan-march": 1, "jan-mar": 1,
    "april-june": 2, "apr-june": 2, "apr-jun": 2,
    "july-september": 3, "july-sept": 3, "july-sep": 3, "jul-sept": 3, "jul-sep": 3,
    "october-december": 4, "october-dec": 4, "oct-december": 4, "oct-dec": 4,
}

def month_start_dt(year: int, month: int) -> datetime:
    return datetime.combine(date(year, month, 1), time(0, 0, 0))

def month_end_2359_dt(year: int, month: int) -> datetime:
    last_day = calendar.monthrange(year, month)[1]
    return datetime.combine(date(year, month, last_day), time(23, 59, 59))

def parse_month_year_param(month_year: str) -> Tuple[int, int, str]:
    cleaned = month_year.strip().replace("-", " ").replace("_", " ")
    parts = [p for p in cleaned.split() if p]
    if len(parts) != 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid month_year '{month_year}'. Expected format: 'January 2026' or 'January-2026'.",
        )
    month_str, year_str = parts[0].lower(), parts[1]
    if month_str not in MONTH_NAME_TO_NUM or not year_str.isdigit():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid month or year in '{month_year}'. Example: 'January 2026'.",
        )
    month_num = MONTH_NAME_TO_NUM[month_str]
    year_num = int(year_str)
    return year_num, month_num, f"{calendar.month_name[month_num]} {year_num}"

def parse_quarter_year_param(quarter_year: str) -> Tuple[int, int, str]:
    cleaned = quarter_year.strip().replace("_", " ").replace("-", " ")
    parts = [p for p in cleaned.split() if p]
    if len(parts) != 3 or not parts[2].isdigit():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid quarter_year '{quarter_year}'. Expected format: 'January-March 2026'.",
        )
    q_key = f"{parts[0].lower()}-{parts[1].lower()}"
    if q_key not in QUARTER_SLUG_TO_NUM:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid quarter name in '{quarter_year}'. Use January-March, April-June, July-September, or October-December.",
        )
    q_num = QUARTER_SLUG_TO_NUM[q_key]
    year_num = int(parts[2])
    return year_num, q_num, f"{QUARTER_DEFINITIONS[q_num][0]} {year_num}"

def build_month_windows_2359(start_dt: datetime, end_dt: datetime) -> List[Tuple[datetime, datetime, str]]:
    windows = []
    year, month = start_dt.year, start_dt.month
    while (year, month) <= (end_dt.year, end_dt.month):
        m_start = month_start_dt(year, month)
        m_end = month_end_2359_dt(year, month)
        label = f"{calendar.month_name[month]} {m_end.day}, {year} 23:59"
        windows.append((m_start, m_end, label))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return windows

# =============================================================================
# 3. PREPAID RENT HELPERS (6, 12, OR 24 MONTHS UPFRONT)
# =============================================================================

def _month_index(dt: datetime) -> int:
    return dt.year * 12 + dt.month

def _expense_amount_for_month(exp: Expense, target_year: int, target_month: int) -> Decimal:
    start_idx = _month_index(exp.created_at)
    target_idx = target_year * 12 + target_month
    offset = target_idx - start_idx

    if offset < 0 or offset >= exp.months_covered:
        return Decimal("0.00")
    if exp.months_covered == 1:
        return exp.amount

    base_monthly = (exp.amount / Decimal(exp.months_covered)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if offset == exp.months_covered - 1:
        return exp.amount - (base_monthly * Decimal(exp.months_covered - 1))
    return base_monthly

def _unexpired_prepaid_before(exp: Expense, start_dt: datetime) -> Decimal:
    if exp.created_at >= start_dt or exp.months_covered <= 1:
        return Decimal("0.00")

    start_idx = _month_index(exp.created_at)
    cutoff_idx = _month_index(start_dt) - 1
    months_used = min(exp.months_covered, max(0, cutoff_idx - start_idx + 1))

    if months_used >= exp.months_covered:
        return Decimal("0.00")

    base_monthly = (exp.amount / Decimal(exp.months_covered)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return exp.amount - (base_monthly * Decimal(months_used))

# =============================================================================
# 4. AVAILABLE PERIODS DISCOVERY LOGICS (CONSOLIDATED ACROSS ALL BRANCHES)
# =============================================================================

async def _get_firm_active_month_tuples(db: AsyncSession, firm_id: int) -> List[Tuple[int, int]]:
    month_set = set()

    # 1. From Receipts across all branches belonging to firm_id
    r_dates = (
        await db.execute(
            select(
                func.extract("year", Receipt.created_at),
                func.extract("month", Receipt.created_at),
            )
            .join(Branch, Receipt.branch_id == Branch.id)
            .where(Branch.firm_id == firm_id)
            .distinct()
        )
    ).all()
    for y, m in r_dates:
        if y and m:
            month_set.add((int(y), int(m)))

    # 2. From ReceiptPayments across all branches belonging to firm_id
    p_dates = (
        await db.execute(
            select(
                func.extract("year", ReceiptPayment.paid_at),
                func.extract("month", ReceiptPayment.paid_at),
            )
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .join(Branch, Receipt.branch_id == Branch.id)
            .where(Branch.firm_id == firm_id)
            .distinct()
        )
    ).all()
    for y, m in p_dates:
        if y and m:
            month_set.add((int(y), int(m)))

    # 3. From Expenses across all branches belonging to firm_id
    expenses = (
        await db.scalars(
            select(Expense).where(Expense.firm_id == firm_id)
        )
    ).all()
    for exp in expenses:
        y, m = exp.created_at.year, exp.created_at.month
        for _ in range(exp.months_covered):
            month_set.add((y, m))
            if m == 12:
                y += 1
                m = 1
            else:
                m += 1

    return sorted(month_set)

async def get_available_ledger_periods(
    firm_id: int,
    db: AsyncSession,
    current_user,
) -> AvailablePeriodsResponse:
    firm = await _verify_firm_ownership(db, firm_id, current_user)
    active_ym = await _get_firm_active_month_tuples(db, firm.id)

    months: List[AvailableMonthOption] = []
    quarter_keys = set()
    year_keys = set()

    for y, m in active_ym:
        m_name = calendar.month_name[m]
        months.append(
            AvailableMonthOption(
                label=f"{m_name} {y}",
                slug=f"{m_name}-{y}",
                year=y,
                month=m,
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
        )
        for y, q in sorted(quarter_keys)
    ]

    years = [
        AvailableYearOption(label=str(y), year=y)
        for y in sorted(year_keys)
    ]

    return AvailablePeriodsResponse(
        firm_id=firm.id,
        firm_name=firm.name,
        months=months,
        quarters=quarters,
        years=years,
    )

# =============================================================================
Use code with caution.

5. OPENING BALANCE CARRY-FORWARD HELPER (ALL BRANCHES BEFORE start_dt)


=============================================================================

async def _get_opening_balances_before(
db: AsyncSession,
firm_id: int,
start_dt: datetime,
opening_stock: Decimal,
) -> Dict[str, Decimal]:
prior_cash_in = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
ReceiptPayment.paid_at < start_dt,
)
)
prior_cash_out = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method != PaymentMethod.CREDIT,
Expense.created_at < start_dt,
)
)
opening_cash = prior_cash_in - prior_cash_out
prior_credit_delivered = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00")))
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
Receipt.delivered_at.is_not(None),
Receipt.delivered_at < start_dt,
)
)
prior_credit_paid = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
ReceiptPayment.paid_at < start_dt,
)
)
opening_unpaid_debt = prior_credit_delivered - prior_credit_paid
prepaid_candidates = (
await db.scalars(
select(Expense).where(
Expense.firm_id == firm_id,
Expense.months_covered > 1,
Expense.created_at < start_dt,
)
)
).all()
opening_prepaid = sum(
(_unexpired_prepaid_before(exp, start_dt) for exp in prepaid_candidates),
Decimal("0.00"),
)
opening_layaway = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.LAYAWAY,
ReceiptPayment.paid_at < start_dt,
or_(
Receipt.delivered_at.is_(None),
Receipt.delivered_at >= start_dt,
),
)
)
opening_payables = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
Expense.created_at < start_dt,
)
)
prior_assets = opening_cash + opening_unpaid_debt + opening_stock + opening_prepaid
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

=============================================================================


6. CONSOLIDATED FIRM LEDGER ENGINE (SUMS ALL BRANCHES AT 23:59 MONTH-END)


=============================================================================

async def compute_general_ledger(
db: AsyncSession,
firm: Firm,
title: str,
start_dt: datetime,
end_dt: datetime,
opening_stock: Decimal = Decimal("0.00"),
closing_stock: Decimal = Decimal("0.00"),
ecl_rate: Decimal = Decimal("0.05"),
) -> GeneralLedgerViewResponse:
firm_id = firm.id
branch_numbers = await _get_firm_branch_numbers(db, firm_id)
windows = build_month_windows_2359(start_dt, end_dt)
opening_label = f"{calendar.month_name[start_dt.month]} 1, {start_dt.year} 00:00"
final_label = windows[-1][2]
ob = await _get_opening_balances_before(db, firm_id, start_dt, opening_stock)
cash_bal = ob["cash"]
debt_bal = ob["unpaid_debt"]
inv_bal = ob["inventory"]
prepaid_bal = ob["prepaid_rent"]
layaway_bal = ob["layaway_liabilities"]
payables_bal = ob["trade_payables"]
retained_earnings_bal = ob["retained_earnings"]
revenue_bal = Decimal("0.00")
cos_bal = Decimal("0.00")
cash_rows: List[LedgerEntryRow] = []
debt_rows: List[LedgerEntryRow] = []
inventory_rows: List[LedgerEntryRow] = []
prepaid_rows: List[LedgerEntryRow] = []
layaway_rows: List[LedgerEntryRow] = []
payables_rows: List[LedgerEntryRow] = []
retained_earnings_rows: List[LedgerEntryRow] = []
revenue_rows: List[LedgerEntryRow] = []
cos_rows: List[LedgerEntryRow] = []
opex_accounts: Dict[str, Dict] = {}
# Load all OPERATING_EXPENSE rows across all branches of this firm up to end_dt
all_opex_records = (
await db.execute(
select(Expense, ExpensesCategory.name)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
Expense.created_at <= end_dt,
)
.order_by(ExpensesCategory.name.asc(), Expense.created_at.asc())
)
).all()
# Seed Carried-Forward Opening Balances
if cash_bal != 0:
cash_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Balance b/f (Cash carried forward)",
debit=cash_bal if cash_bal > 0 else Decimal("0.00"),
credit=abs(cash_bal) if cash_bal < 0 else Decimal("0.00"),
balance=cash_bal,
)
)
if debt_bal > 0:
debt_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Balance b/f (Total Unpaid Debt from prior period)",
debit=debt_bal,
credit=Decimal("0.00"),
balance=debt_bal,
)
)
if inv_bal > 0:
inventory_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Opening Stock b/f",
debit=inv_bal,
credit=Decimal("0.00"),
balance=inv_bal,
)
)
if prepaid_bal > 0:
prepaid_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Balance b/f (Unexpired Prepaid Rent)",
debit=prepaid_bal,
credit=Decimal("0.00"),
balance=prepaid_bal,
)
)
if layaway_bal > 0:
layaway_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Balance b/f (Uncompleted Layaway Deposits)",
debit=Decimal("0.00"),
credit=layaway_bal,
balance=layaway_bal,
)
)
if payables_bal > 0:
payables_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Balance b/f (Unpaid Supplier Credit)",
debit=Decimal("0.00"),
credit=payables_bal,
balance=payables_bal,
)
)
if retained_earnings_bal != 0:
retained_earnings_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Balance b/f (Prior Accumulated Profit)",
debit=abs(retained_earnings_bal) if retained_earnings_bal < 0 else Decimal("0.00"),
credit=retained_earnings_bal if retained_earnings_bal > 0 else Decimal("0.00"),
balance=retained_earnings_bal,
)
)
# =========================================================================
# POST MONTH-BY-MONTH AT 23:59 (SUMMING ALL BRANCHES OF THE FIRM)
# =========================================================================
for m_start, m_end, label in windows:
# 1. CASH SALES (Summed across Branch 1, Branch 2, etc.)
m_cash_sales = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.IMMEDIATE,
ReceiptPayment.paid_at >= m_start,
ReceiptPayment.paid_at <= m_end,
)
)
if m_cash_sales > 0:
cash_bal += m_cash_sales
cash_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Cash Sales",
debit=m_cash_sales,
credit=Decimal("0.00"),
balance=cash_bal,
)
)
# 2. CREDIT SALES UPFRONT DEPOSIT (Summed across all branches)
m_credit_deposit = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
ReceiptPayment.paid_at >= m_start,
ReceiptPayment.paid_at <= m_end,
ReceiptPayment.paid_at == Receipt.delivered_at,
)
)
if m_credit_deposit > 0:
cash_bal += m_credit_deposit
cash_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Credit Sales Deposit",
debit=m_credit_deposit,
credit=Decimal("0.00"),
balance=cash_bal,
)
)
# 3. DEBT RECEIVED FROM CUSTOMERS (Installments paid across all branches)
m_debt_received = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
ReceiptPayment.paid_at >= m_start,
ReceiptPayment.paid_at <= m_end,
ReceiptPayment.paid_at > Receipt.delivered_at,
)
)
if m_debt_received > 0:
cash_bal += m_debt_received
cash_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Debt Received from Customers",
debit=m_debt_received,
credit=Decimal("0.00"),
balance=cash_bal,
)
)
# 4. LAYAWAY COLLECTED (Summed across all branches)
m_layaway_collected = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.LAYAWAY,
ReceiptPayment.paid_at >= m_start,
ReceiptPayment.paid_at <= m_end,
)
)
if m_layaway_collected > 0:
cash_bal += m_layaway_collected
cash_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Layaway Collected",
debit=m_layaway_collected,
credit=Decimal("0.00"),
balance=cash_bal,
)
)
# 5. ITEMISED EXPENSES PAID FROM EXPENSE MODEL (Summed by category name across all branches)
m_cash_expenses = (
await db.execute(
select(
ExpensesCategory.name,
ExpensesCategory.bucket,
Expense.months_covered,
func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
Expense.payment_method != PaymentMethod.CREDIT,
Expense.created_at >= m_start,
Expense.created_at <= m_end,
)
.group_by(ExpensesCategory.name, ExpensesCategory.bucket, Expense.months_covered)
.order_by(ExpensesCategory.bucket, ExpensesCategory.name)
)
).all()
for exp_row in m_cash_expenses:
if exp_row.total > 0:
cash_bal -= exp_row.total
desc = (
f"{exp_row.name} Paid ({exp_row.months_covered} Months Prepaid)"
if exp_row.months_covered > 1
else f"{exp_row.name} Paid"
)
cash_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description=desc,
debit=Decimal("0.00"),
credit=exp_row.total,
balance=cash_bal,
)
)
# 6. NORMAL RENTAL PREPAID AMORTIZATION (6, 12, or 24 Months across all branches)
m_new_prepaid_by_cat: Dict[Tuple[str, int], Decimal] = {}
for exp, cat_name in all_opex_records:
if m_start <= exp.created_at <= m_end and exp.months_covered > 1:
key = (cat_name, exp.months_covered)
m_new_prepaid_by_cat[key] = m_new_prepaid_by_cat.get(key, Decimal("0.00")) + exp.amount
for (cat_name, months_cov), upfront_total in m_new_prepaid_by_cat.items():
prepaid_bal += upfront_total
prepaid_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description=f"{cat_name} Paid Upfront ({months_cov} Months)",
debit=upfront_total,
credit=Decimal("0.00"),
balance=prepaid_bal,
)
)
m_cat_recognized: Dict[str, Decimal] = {}
m_cat_prepaid_used: Dict[str, Decimal] = {}
for exp, cat_name in all_opex_records:
share = _expense_amount_for_month(exp, m_end.year, m_end.month)
if share > 0:
m_cat_recognized[cat_name] = m_cat_recognized.get(cat_name, Decimal("0.00")) + share
if exp.months_covered > 1:
m_cat_prepaid_used[cat_name] = m_cat_prepaid_used.get(cat_name, Decimal("0.00")) + share
for cat_name, used_amt in m_cat_prepaid_used.items():
prepaid_bal -= used_amt
prepaid_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description=f"{cat_name} Used ({calendar.month_name[m_end.month]})",
debit=Decimal("0.00"),
credit=used_amt,
balance=prepaid_bal,
)
)
for cat_name, rec_amt in m_cat_recognized.items():
if cat_name not in opex_accounts:
opex_accounts[cat_name] = {"balance": Decimal("0.00"), "rows": []}
opex_accounts[cat_name]["balance"] += rec_amt
opex_accounts[cat_name]["rows"].append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description=cat_name,
debit=rec_amt,
credit=Decimal("0.00"),
balance=opex_accounts[cat_name]["balance"],
)
)
# 7. TOTAL UNPAID DEBT ACCOUNT (Consolidated Credit Sales across all branches)
m_credit_sales_total = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00")))
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
Receipt.delivered_at.is_not(None),
Receipt.delivered_at >= m_start,
Receipt.delivered_at <= m_end,
)
)
m_new_unpaid_debt = m_credit_sales_total - m_credit_deposit
if m_new_unpaid_debt > 0:
debt_bal += m_new_unpaid_debt
debt_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Credit Sales (Unpaid Debt Added)",
debit=m_new_unpaid_debt,
credit=Decimal("0.00"),
balance=debt_bal,
)
)
if m_debt_received > 0:
debt_bal -= m_debt_received
debt_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Debt Received from Customers",
debit=Decimal("0.00"),
credit=m_debt_received,
balance=debt_bal,
)
)
# 8. LAYAWAY CONTRACT LIABILITIES (Consolidated across all branches)
if m_layaway_collected > 0:
layaway_bal += m_layaway_collected
layaway_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Layaway Collected",
debit=Decimal("0.00"),
credit=m_layaway_collected,
balance=layaway_bal,
)
)
m_layaway_completed = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00")))
.join(Branch, Receipt.branch_id == Branch.id)
.where(
Branch.firm_id == firm_id,
Receipt.sale_type == SaleType.LAYAWAY,
Receipt.delivered_at.is_not(None),
Receipt.delivered_at >= m_start,
Receipt.delivered_at <= m_end,
)
)
if m_layaway_completed > 0:
layaway_bal -= m_layaway_completed
layaway_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Layaway Completed & Picked Up (Moved to Sales)",
debit=m_layaway_completed,
credit=Decimal("0.00"),
balance=layaway_bal,
)
)
# 9. SALES REVENUE ACCOUNT (Cash Sales + Credit Sales + Completed Layaways across all branches)
if m_cash_sales > 0:
revenue_bal += m_cash_sales
revenue_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Cash Sales",
debit=Decimal("0.00"),
credit=m_cash_sales,
balance=revenue_bal,
)
)
if m_credit_sales_total > 0:
revenue_bal += m_credit_sales_total
revenue_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Credit Sales",
debit=Decimal("0.00"),
credit=m_credit_sales_total,
balance=revenue_bal,
)
)
if m_layaway_completed > 0:
revenue_bal += m_layaway_completed
revenue_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Layaway Sales Completed",
debit=Decimal("0.00"),
credit=m_layaway_completed,
balance=revenue_bal,
)
)
# 10. GOODS PURCHASE / COST OF SALES (Summed across all branches)
m_goods_purchase = (
await db.execute(
select(
ExpensesCategory.name,
func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
Expense.created_at >= m_start,
Expense.created_at <= m_end,
)
.group_by(ExpensesCategory.name)
)
).all()
for p_row in m_goods_purchase:
if p_row.total > 0:
cos_bal += p_row.total
cos_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description=p_row.name,
debit=p_row.total,
credit=Decimal("0.00"),
balance=cos_bal,
)
)
# 11. TRADE PAYABLES (Unpaid supplier credit across all branches)
m_supplier_credit = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
Expense.created_at >= m_start,
Expense.created_at <= m_end,
)
)
if m_supplier_credit > 0:
payables_bal += m_supplier_credit
payables_rows.append(
LedgerEntryRow(
date=label,
cutoff_timestamp=m_end,
description="Supplier Credit Purchases",
debit=Decimal("0.00"),
credit=m_supplier_credit,
balance=payables_bal,
)
)
# =========================================================================
# PERIOD-END ADJUSTMENTS (Opening Stock, Closing Stock, ECL Allowance)
# =========================================================================
if opening_stock > 0:
cos_bal += opening_stock
cos_rows.insert(
0,
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Opening Stock Transferred to Cost of Sales",
debit=opening_stock,
credit=Decimal("0.00"),
balance=cos_bal,
),
)
inv_bal -= opening_stock
inventory_rows.append(
LedgerEntryRow(
date=opening_label,
cutoff_timestamp=start_dt,
description="Opening Stock Transferred to Cost of Sales",
debit=Decimal("0.00"),
credit=opening_stock,
balance=inv_bal,
)
)
if closing_stock > 0:
cos_bal -= closing_stock
cos_rows.append(
LedgerEntryRow(
date=final_label,
cutoff_timestamp=end_dt,
description="Less: Closing Stock Counted on Hand (IAS 2)",
debit=Decimal("0.00"),
credit=closing_stock,
balance=cos_bal,
)
)
inv_bal += closing_stock
inventory_rows.append(
LedgerEntryRow(
date=final_label,
cutoff_timestamp=end_dt,
description="Closing Stock Counted on Hand",
debit=closing_stock,
credit=Decimal("0.00"),
balance=inv_bal,
)
)
ecl_allowance = (debt_bal * ecl_rate).quantize(Decimal("0.01"))
ecl_rows: List[LedgerEntryRow] = []
impairment_rows: List[LedgerEntryRow] = []
if ecl_allowance > 0:
ecl_rows.append(
LedgerEntryRow(
date=final_label,
cutoff_timestamp=end_dt,
description=f"Expected Credit Loss Provision ({int(ecl_rate * 100)}% of ${debt_bal} Unpaid Debt)",
debit=Decimal("0.00"),
credit=ecl_allowance,
balance=ecl_allowance,
)
)
impairment_rows.append(
LedgerEntryRow(
date=final_label,
cutoff_timestamp=end_dt,
description=f"Impairment Loss on Unpaid Debt ({int(ecl_rate * 100)}% ECL)",
debit=ecl_allowance,
credit=Decimal("0.00"),
balance=ecl_allowance,
)
)
# =========================================================================
# ASSEMBLE ALL LEDGER BLOCKS & TRIAL BALANCE
# =========================================================================
accounts: List[LedgerAccountBlock] = [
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
)
)
if retained_earnings_bal != 0:
accounts.append(
LedgerAccountBlock(
account_name="Retained Earnings (Prior Periods b/f)",
account_type="Equity",
ifrs_reference="IAS 1",
rows=retained_earnings_rows,
ending_balance=retained_earnings_bal,
)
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
)
)
if ecl_allowance > 0:
accounts.append(
LedgerAccountBlock(
account_name="Impairment Loss on Unpaid Debt",
account_type="Expense",
ifrs_reference="IFRS 9",
rows=impairment_rows,
ending_balance=ecl_allowance,
)
)
trial_balance: List[TrialBalanceItem] = []
total_debits = Decimal("0.00")
total_credits = Decimal("0.00")
for acc in accounts:
if acc.ending_balance == 0:
continue
if acc.account_type in ("Asset", "Expense"):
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
trial_balance.append(
TrialBalanceItem(
account_name=acc.account_name,
account_type=acc.account_type,
debit=dr,
credit=cr,
)
)
return GeneralLedgerViewResponse(
firm_id=firm.id,
firm_name=firm.name,
branches_included=branch_numbers,
title=title,
period_start=start_dt,
period_end=end_dt,
total_unpaid_debt=debt_bal,
accounts=accounts,
trial_balance=trial_balance,
total_debits=total_debits,
total_credits=total_credits,
is_balanced=(total_debits == total_credits),
)

=============================================================================


7. PUBLIC VIEW LOGICS (MONTHLY, QUARTERLY & YEARLY CONSOLIDATED LEDGERS)


=============================================================================

async def get_monthly_ledger_view(
firm_id: int,
month_year: str,
opening_stock: Decimal,
closing_stock: Decimal,
ecl_rate: Decimal,
db: AsyncSession,
current_user,
) -> GeneralLedgerViewResponse:
firm = await _verify_firm_ownership(db, firm_id, current_user)
year, month, display_label = parse_month_year_param(month_year)
start_dt = month_start_dt(year, month)
end_dt = month_end_2359_dt(year, month)
return await compute_general_ledger(
db=db,
firm=firm,
title=f"Monthly General Ledger — {display_label}",
start_dt=start_dt,
end_dt=end_dt,
opening_stock=opening_stock,
closing_stock=closing_stock,
ecl_rate=ecl_rate,
)
async def get_quarterly_ledger_view(
firm_id: int,
quarter_year: str,
opening_stock: Decimal,
closing_stock: Decimal,
ecl_rate: Decimal,
db: AsyncSession,
current_user,
) -> GeneralLedgerViewResponse:
firm = await _verify_firm_ownership(db, firm_id, current_user)
year, q_num, display_label = parse_quarter_year_param(quarter_year)
_, start_m, end_m = QUARTER_DEFINITIONS[q_num]
start_dt = month_start_dt(year, start_m)
end_dt = month_end_2359_dt(year, end_m)
return await compute_general_ledger(
db=db,
firm=firm,
title=f"Quarterly General Ledger — {display_label}",
start_dt=start_dt,
end_dt=end_dt,
opening_stock=opening_stock,
closing_stock=closing_stock,
ecl_rate=ecl_rate,
)
async def get_yearly_ledger_view(
firm_id: int,
year: int,
opening_stock: Decimal,
closing_stock: Decimal,
ecl_rate: Decimal,
db: AsyncSession,
current_user,
) -> GeneralLedgerViewResponse:
firm = await _verify_firm_ownership(db, firm_id, current_user)
start_dt = month_start_dt(year, 1)
end_dt = month_end_2359_dt(year, 12)
return await compute_general_ledger(
db=db,
firm=firm,
title=f"Yearly General Ledger — Year Ending December 31, {year}",
start_dt=start_dt,
end_dt=end_dt,
opening_stock=opening_stock,
closing_stock=closing_stock,
ecl_rate=ecl_rate,
)

---

### 3. `routes/ledger.py`
Notice how `firm_id` is passed so multi-firm owners can switch between their firms, while **all branches** 
                (`branch_no 1, 2, 3...`) of that firm are automatically consolidated together:

```python
from decimal import Decimal
from fastapi import APIRouter, Path, Query, status

from dependencies import CurrentUser, DBDep
from logics.ledger import (
    get_available_ledger_periods,
    get_monthly_ledger_view,
    get_quarterly_ledger_view,
    get_yearly_ledger_view,
)
from schemas.ledger import (
    AvailablePeriodsResponse,
    GeneralLedgerViewResponse,
)

router = APIRouter(prefix="/ledger", tags=["General Ledger"])

@router.get(
    "/{firm_id}/available-periods",
    response_model=AvailablePeriodsResponse,
    status_code=status.HTTP_200_OK,
    summary="Available months, quarters, and years for a firm's ledger menu",
)
async def available_ledger_periods(
    firm_id: int,
    db: DBDep,
    current_user: CurrentUser,
):
    return await get_available_ledger_periods(
        firm_id=firm_id, db=db, current_user=current_user
    )

@router.get(
    "/{firm_id}/monthly/{month_year}",
    response_model=GeneralLedgerViewResponse,
    status_code=status.HTTP_200_OK,
    summary="Consolidated Monthly General Ledger across all branches (e.g. 'January 2026')",
)
async def monthly_ledger(
    firm_id: int,
    db: DBDep,
    current_user: CurrentUser,
    month_year: str = Path(..., example="January 2026", description="Month and year (e.g., 'January 2026')"),
    opening_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_monthly_ledger_view(
        firm_id=firm_id,
        month_year=month_year,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )

@router.get(
    "/{firm_id}/quarterly/{quarter_year}",
    response_model=GeneralLedgerViewResponse,
    status_code=status.HTTP_200_OK,
    summary="Consolidated Quarterly General Ledger across all branches (e.g. 'January-March 2026')",
)
async def quarterly_ledger(
    firm_id: int,
    db: DBDep,
    current_user: CurrentUser,
    quarter_year: str = Path(..., example="January-March 2026", description="Quarter and year (e.g., 'January-March 2026')"),
    opening_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_quarterly_ledger_view(
        firm_id=firm_id,
        quarter_year=quarter_year,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )

@router.get(
    "/{firm_id}/yearly/{year}",
    response_model=GeneralLedgerViewResponse,
    status_code=status.HTTP_200_OK,
    summary="Consolidated Yearly General Ledger ending December 31 across all branches",
)
async def yearly_ledger(
    firm_id: int,
    db: DBDep,
    current_user: CurrentUser,
    year: int = Path(..., example=2026, ge=2000, le=2100, description="Selected year (e.g., 2026)"),
    opening_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(default=Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(default=Decimal("0.05"), ge=0, le=1),
):
    return await get_yearly_ledger_view(
        firm_id=firm_id,
        year=year,
        opening_stock=opening_stock,
        closing_stock=closing_stock,
        ecl_rate=ecl_rate,
        db=db,
        current_user=current_user,
    )
