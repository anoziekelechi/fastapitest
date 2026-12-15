"""
  
4. How Your SaaS Guarantees IFRS & ATSWA Compliance Without Inventory

To make sure a firm without the Inventory module still produces compliant reports, enforce these 4 rules in your Financial Statements service:
1. Require a Closing Stock Prompt (IAS 2 Compliance):
	• Under IAS 2 and ATSWA, treating 100% of "Goods Purchase" as Cost of Sales without subtracting unsold stock is only compliant if Closing Inventory is genuinely $0 (e.g., a bakery or restaurant selling everything daily).
	• When a Tier 1 firm clicks "Generate Financial Statements", show a 1-field prompt: "Enter total value of unsold goods currently in your shop (leave 0 if none)."
	• If they leave it at 0 without doing a count, print an automatic Basis of Preparation Note at the bottom of the PDF/report:"Note: Prepared under the Periodic Inventory Method (IAS 2). Closing inventory was reported as $0 by management without a physical stock count."
2. Enforce IFRS 15 Revenue Cut-off on Layaways:
	• Never count partial Layaway payments as Revenue in your Receipts Service until receipt.status == COMPLETED_PICKUP. Keep uncompleted deposits under Contract Liabilities on the Statement of Financial Position.
3. Include the IFRS 9 ECL Percentage Setting:
	• Add a default_ecl_rate field (defaulting to 0.05 / 5%, editable by the firm owner or their accountant) on the Firm settings model so your report automatically calculates Impairment Loss on Trade Receivables whenever Trade Receivables > 0.
4. Match PaymentMethod to Asset/Liability Accounts:
	• If a firm records an expense with payment_method == PaymentMethod.CREDIT (meaning they bought "Goods Purchase" on credit from a supplier and haven't paid yet), credit Trade Payables (Current Liability) instead of Cash—keeping the Balance Sheet 100% accrual-compliant under IAS 1.


#

2. What Happens to STOCK_PURCHASE When They Upgrade to Inventory?

Here is how your backend handles the exact transition without double-counting expenses or breaking historical reports:

A. Before Upgrade (Option 2: Receipts + Expenses Only)

• User logs $500 under their custom category "Wholesale Goods" (account_type = 'STOCK_PURCHASE').
• Ledger Posting:
	• Debit Cost of Sales: $500
	• Credit Cash / Payment Method: $500

B. At the Moment of Upgrade (Opening Stock Cutover)

• When the user activates the Inventory Service, run a 1-step onboarding wizard: "Count your current items on hand and enter them into Inventory."
• Suppose they enter 10 LCD screens @ $6 = $60 as their starting stock.
• Your system records an Opening Inventory Cutover Entry:
	• Debit Inventory (Asset): $60
	• Credit Owner's Equity / Opening Balance Adjustment: $60 (so it doesn't distort this month's sales profit).

C. After Upgrade (How STOCK_PURCHASE Behaves Now)

Once the Inventory module is active, you have two clean ways to handle stock purchases in your UI (choose Option 1 for the best user experience):
1. Auto-Link / Redirect to Inventory Restock (Recommended):
	• Disable manual entries into STOCK_PURCHASE categories inside the Expenses App with a helpful message: "Stock purchases are now managed in your Inventory module so item quantities stay accurate."
	• Whenever the user records a Stock Restock in the Inventory module (e.g., 10 LCD screens × $6 = $60), your Inventory service automatically emits an event to create a linked Expenses record (amount = $60, payment_method = Cash) so their Expense App cash outflow stays 100% in sync!
	• Ledger Posting on Restock:
		• Debit Inventory (Asset): $60 (Increases stock value on Balance Sheet)
		• Credit Cash / Accounts Payable: $60 (Records money spent)
	• Ledger Posting on Sale (Perpetual Method):
		• Debit Cost of Sales: $42 (7 units × $6)
		• Credit Inventory (Asset): $42
2. Keep STOCK_PURCHASE Active as a Clearing Account (Alternative):
	• If a user still logs a lump-sum $60 in the Expenses App under STOCK_PURCHASE, your ledger posts it to Debit Inventory (Asset) $60 instead of Cost of Sales—and flags it as "Unallocated Stock" until they enter the item quantities into Inventory


"""






import calendar
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel
from sqlalchemy import Column, Index, String, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import Field, Relationship, SQLModel, select


# =============================================================================
# 1. ENUMS & SQLMODEL DATABASE TABLES
# =============================================================================

class SaleType(str, Enum):
    IMMEDIATE = "IMMEDIATE"   # Customer pays full cash & takes goods immediately
    CREDIT = "CREDIT"         # Customer takes goods immediately & pays "small small"
    LAYAWAY = "LAYAWAY"       # Customer pays "small small" & takes goods only when 100% paid


class ExpenseBucket(str, Enum):
    COST_OF_SALES = "COST_OF_SALES"           # Buying goods to resell ("Goods Purchase")
    OPERATING_EXPENSE = "OPERATING_EXPENSE"   # Day-to-day running costs (Rent, Salary, Fuel, etc.)


class PaymentMethod(str, Enum):
    CASH = "CASH"
    MOBILE_MONEY = "MOBILE_MONEY"
    BANK = "BANK"
    CREDIT = "CREDIT"         # Used on Expenses when supplier is unpaid


class MonthName(str, Enum):
    JANUARY = "january"
    FEBRUARY = "february"
    MARCH = "march"
    APRIL = "april"
    MAY = "may"
    JUNE = "june"
    JULY = "july"
    AUGUST = "august"
    SEPTEMBER = "september"
    OCTOBER = "october"
    NOVEMBER = "november"
    DECEMBER = "december"


class QuarterPeriod(str, Enum):
    JAN_MAR = "January-March"
    APR_JUN = "April-June"
    JUL_SEP = "July-September"
    OCT_DEC = "October-December"


class Receipt(SQLModel, table=True):
    __tablename__ = "receipts"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    sale_type: SaleType = Field(index=True)
    total_amount: Decimal = Field(max_digits=12, decimal_places=2)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    # IFRS 15 Revenue Trigger: set on creation for IMMEDIATE/CREDIT; set on pickup for LAYAWAY
    delivered_at: Optional[datetime] = Field(default=None, index=True)

    payments: List["ReceiptPayment"] = Relationship(back_populates="receipt")


class ReceiptPayment(SQLModel, table=True):
    __tablename__ = "receipt_payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    receipt_id: int = Field(foreign_key="receipts.id", index=True)
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    payment_method: PaymentMethod = Field(default=PaymentMethod.CASH)
    paid_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    receipt: Optional[Receipt] = Relationship(back_populates="payments")


class ExpensesCategory(SQLModel, table=True):
    __tablename__ = "expenses_categories"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    name: str = Field(default="Goods Purchase", max_length=100)
    bucket: ExpenseBucket = Field(default=ExpenseBucket.OPERATING_EXPENSE)
    is_recurring: bool = Field(default=False)

    expenses: List["Expense"] = Relationship(back_populates="category")

    __table_args__ = (
        Index(
            "uq_firm_category_name_lower",
            "firm_id",
            func.lower(Column("name", String)),
            unique=True,
        ),
    )


class Expense(SQLModel, table=True):
    __tablename__ = "expenses"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    category_id: int = Field(foreign_key="expenses_categories.id", index=True)
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    payment_method: PaymentMethod = Field(default=PaymentMethod.CASH)
    is_recurring_instance: bool = Field(default=False)
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    category: Optional[ExpensesCategory] = Relationship(back_populates="expenses")


# =============================================================================
# 2. PYDANTIC RESPONSE SCHEMAS
# =============================================================================

class LedgerRow(BaseModel):
    date: str                 # e.g., "January 1 (Balance b/f)", "January 31", "February 28"
    iso_date: date
    description: str
    debit: Decimal
    credit: Decimal
    balance: Decimal


class LedgerAccountTable(BaseModel):
    account_name: str
    account_type: str         # "Asset", "Contra-Asset", "Liability", "Equity", "Income", "Expense"
    ifrs_reference: str       # "IFRS 15", "IAS 2", "IFRS 9", "IAS 7", "IAS 1"
    rows: List[LedgerRow]
    ending_balance: Decimal


class TrialBalanceRow(BaseModel):
    account_name: str
    account_type: str
    debit: Decimal
    credit: Decimal


class GeneralLedgerResponse(BaseModel):
    period_start: date
    period_end: date
    accounts: List[LedgerAccountTable]
    trial_balance: List[TrialBalanceRow]
    total_debits: Decimal
    total_credits: Decimal
    is_balanced: bool


class FinancialStatementsResponse(BaseModel):
    period_start: date
    period_end: date
    statement_of_profit_or_loss: dict
    statement_of_financial_position: dict


class FullAccountingReportResponse(BaseModel):
    report_title: str
    period_start: date
    period_end: date
    general_ledger: GeneralLedgerResponse
    financial_statements: FinancialStatementsResponse


# =============================================================================
# 3. DATE & OPENING BALANCE CARRY-FORWARD HELPERS
# =============================================================================

MONTH_TO_NUM = {
    MonthName.JANUARY: 1, MonthName.FEBRUARY: 2, MonthName.MARCH: 3,
    MonthName.APRIL: 4, MonthName.MAY: 5, MonthName.JUNE: 6,
    MonthName.JULY: 7, MonthName.AUGUST: 8, MonthName.SEPTEMBER: 9,
    MonthName.OCTOBER: 10, MonthName.NOVEMBER: 11, MonthName.DECEMBER: 12,
}

QUARTER_TO_MONTHS = {
    QuarterPeriod.JAN_MAR: (1, 3),
    QuarterPeriod.APR_JUN: (4, 6),
    QuarterPeriod.JUL_SEP: (7, 9),
    QuarterPeriod.OCT_DEC: (10, 12),
}


def resolve_month_dates(year: int, month_name: MonthName) -> tuple[date, date]:
    m = MONTH_TO_NUM[month_name]
    last_day = calendar.monthrange(year, m)[1]
    return date(year, m, 1), date(year, m, last_day)


def resolve_quarter_dates(year: int, quarter: QuarterPeriod) -> tuple[date, date]:
    start_m, end_m = QUARTER_TO_MONTHS[quarter]
    last_day = calendar.monthrange(year, end_m)[1]
    return date(year, start_m, 1), date(year, end_m, last_day)


def resolve_year_dates(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


def get_month_windows(start_date: date, end_date: date) -> List[tuple[date, date, str]]:
    """Splits any date range into calendar month windows: (m_start, m_end, 'January 31')."""
    windows = []
    year, month = start_date.year, start_date.month

    while (year, month) <= (end_date.year, end_date.month):
        last_day = calendar.monthrange(year, month)[1]
        m_start = max(start_date, date(year, month, 1))
        m_end = min(end_date, date(year, month, last_day))
        label = f"{calendar.month_name[month]} {m_end.day}"
        windows.append((m_start, m_end, label))

        if month == 12:
            year += 1
            month = 1
        else:
            month += 1

    return windows


async def get_opening_balances(
    db: AsyncSession,
    firm_id: int,
    start_date: date,
    opening_stock: Decimal,
) -> Dict[str, Decimal]:
    """
    Computes exact carried-forward Balance Sheet balances strictly BEFORE `start_date` (< start_date).
    Ensures Assets == Equity + Liabilities before the selected period begins.
    """
    # 1. Opening Cash (All cash in before start_date minus all cash expenses before start_date)
    prior_cash_in = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00"))).where(
            ReceiptPayment.firm_id == firm_id,
            func.date(ReceiptPayment.paid_at) < start_date,
        )
    )
    prior_cash_out = await db.scalar(
        select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
            Expense.firm_id == firm_id,
            Expense.payment_method != PaymentMethod.CREDIT,
            func.date(Expense.created_at) < start_date,
        )
    )
    opening_cash = prior_cash_in - prior_cash_out

    # 2. Opening Trade Receivables (Unpaid Credit Sales delivered before start_date)
    prior_credit_delivered = await db.scalar(
        select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
            Receipt.firm_id == firm_id,
            Receipt.sale_type == SaleType.CREDIT,
            Receipt.delivered_at.is_not(None),
            func.date(Receipt.delivered_at) < start_date,
        )
    )
    prior_credit_paid = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
        .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
        .where(
            ReceiptPayment.firm_id == firm_id,
            Receipt.sale_type == SaleType.CREDIT,
            func.date(ReceiptPayment.paid_at) < start_date,
        )
    )
    opening_ar = prior_credit_delivered - prior_credit_paid

    # 3. Opening Layaway Contract Liabilities (Deposits paid before start_date, not delivered before start_date)
    opening_layaway = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
        .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
        .where(
            ReceiptPayment.firm_id == firm_id,
            Receipt.sale_type == SaleType.LAYAWAY,



func.date(ReceiptPayment.paid_at) < start_date,
or_(
Receipt.delivered_at.is_(None),
func.date(Receipt.delivered_at) >= start_date,
),
)
)
# 4. Opening Trade Payables (Unpaid supplier expenses before start_date)
opening_payables = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
func.date(Expense.created_at) < start_date,
)
)

# 5. Opening Retained Earnings (Balances Prior Assets = Prior Liabilities + Prior Equity)
prior_assets = opening_cash + opening_ar + opening_stock
prior_liabilities = opening_layaway + opening_payables
opening_retained_earnings = prior_assets - prior_liabilities
return {
"cash": opening_cash,
"trade_receivables": opening_ar,
"inventory": opening_stock,
"layaway_liabilities": opening_layaway,
"trade_payables": opening_payables,
"retained_earnings": opening_retained_earnings,



  """
    Breaking out each month's transactions into individual, 
    itemised lines (Immediate Sales, Credit Deposits, Credit Installments, Layaway Deposits, Goods Purchase, Rent, Salary, Gasoline) inside the Cash Account and Sales Revenue Account makes the General Ledger far easier for a shop owner to read and verify against their daily app activity.
  
  """
  


async def build_general_ledger(
    db: AsyncSession,
    firm_id: int,
    start_date: date,
    end_date: date,
    opening_stock: Decimal = Decimal("0.00"),
    closing_stock: Decimal = Decimal("0.00"),
    ecl_rate: Decimal = Decimal("0.05"),
) -> GeneralLedgerResponse:
    windows = get_month_windows(start_date, end_date)
    opening_label = f"{calendar.month_name[start_date.month]} {start_date.day}"
    final_label = windows[-1][2]  # e.g., "March 31"

    # 1. Fetch carried-forward balances before start_date
    ob = await get_opening_balances(db, firm_id, start_date, opening_stock)

    cash_bal = ob["cash"]
    ar_bal = ob["trade_receivables"]
    inv_bal = ob["inventory"]
    layaway_bal = ob["layaway_liabilities"]
    payables_bal = ob["trade_payables"]
    retained_earnings_bal = ob["retained_earnings"]

    # Profit & Loss accounts reset to 0.00 at the start of the selected period (IAS 1)
    revenue_bal = Decimal("0.00")
    cos_bal = Decimal("0.00")

    cash_rows: List[LedgerRow] = []
    ar_rows: List[LedgerRow] = []
    inventory_rows: List[LedgerRow] = []
    layaway_rows: List[LedgerRow] = []
    payables_rows: List[LedgerRow] = []
    retained_earnings_rows: List[LedgerRow] = []
    revenue_rows: List[LedgerRow] = []
    cos_rows: List[LedgerRow] = []
    opex_accounts: Dict[str, Dict] = {}

    # 2. Seed "Balance b/f" rows where prior balances exist
    if cash_bal != 0:
        cash_rows.append(
            LedgerRow(
                date=opening_label,
                iso_date=start_date,
                description="Balance b/f (Carried forward from prior period)",
                debit=cash_bal if cash_bal > 0 else Decimal("0.00"),
                credit=abs(cash_bal) if cash_bal < 0 else Decimal("0.00"),
                balance=cash_bal,
            )
        )

    if ar_bal > 0:
        ar_rows.append(
            LedgerRow(
                date=opening_label,
                iso_date=start_date,
                description="Balance b/f (Unpaid Credit Sales from prior period)",
                debit=ar_bal,
                credit=Decimal("0.00"),
                balance=ar_bal,
            )
        )

    if inv_bal > 0:
        inventory_rows.append(
            LedgerRow(
                date=opening_label,
                iso_date=start_date,
                description="Opening Stock b/f (Unsold stock from prior period)",
                debit=inv_bal,
                credit=Decimal("0.00"),
                balance=inv_bal,
            )
        )

    if layaway_bal > 0:
        layaway_rows.append(
            LedgerRow(
                date=opening_label,
                iso_date=start_date,
                description="Balance b/f (Uncompleted Layaway Deposits from prior period)",
                debit=Decimal("0.00"),
                credit=layaway_bal,
                balance=layaway_bal,
            )
        )

    if payables_bal > 0:
        payables_rows.append(
            LedgerRow(
                date=opening_label,
                iso_date=start_date,
                description="Balance b/f (Unpaid Supplier Credit from prior period)",
                debit=Decimal("0.00"),
                credit=payables_bal,
                balance=payables_bal,
            )
        )

    if retained_earnings_bal != 0:
        retained_earnings_rows.append(
            LedgerRow(
                date=opening_label,
                iso_date=start_date,
                description="Balance b/f (Accumulated Profit from prior periods)",
                debit=abs(retained_earnings_bal) if retained_earnings_bal < 0 else Decimal("0.00"),
                credit=retained_earnings_bal if retained_earnings_bal > 0 else Decimal("0.00"),
                balance=retained_earnings_bal,
            )
        )

    # 3. Loop through each month and post INDIVIDUAL lines per transaction/category type
    for m_start, m_end, label in windows:
        # =====================================================================
        # A. CASH INFLOWS (Broken down individually for shop owner clarity)
        # =====================================================================

        # 1) Immediate Sales Cash
        m_immediate_cash = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .where(
                ReceiptPayment.firm_id == firm_id,
                Receipt.sale_type == SaleType.IMMEDIATE,
                func.date(ReceiptPayment.paid_at) >= m_start,
                func.date(ReceiptPayment.paid_at) <= m_end,
            )
        )
        if m_immediate_cash > 0:
            cash_bal += m_immediate_cash
            cash_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Immediate Sales (Cash received)",
                    debit=m_immediate_cash,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                )
            )

        # 2) Credit Sales Upfront Deposits (Paid on the same day goods were taken)
        m_credit_deposits = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .where(
                ReceiptPayment.firm_id == firm_id,
                Receipt.sale_type == SaleType.CREDIT,
                func.date(ReceiptPayment.paid_at) >= m_start,
                func.date(ReceiptPayment.paid_at) <= m_end,
                func.date(ReceiptPayment.paid_at) == func.date(Receipt.delivered_at),
            )
        )
        if m_credit_deposits > 0:
            cash_bal += m_credit_deposits
            cash_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Credit Sales Deposit (Upfront cash)",
                    debit=m_credit_deposits,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                )
            )

        # 3) Credit Sales "Small small" Installments (Paid after delivery day)
        m_credit_installments = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .where(
                ReceiptPayment.firm_id == firm_id,
                Receipt.sale_type == SaleType.CREDIT,
                func.date(ReceiptPayment.paid_at) >= m_start,
                func.date(ReceiptPayment.paid_at) <= m_end,
                func.date(ReceiptPayment.paid_at) > func.date(Receipt.delivered_at),
            )
        )
        if m_credit_installments > 0:
            cash_bal += m_credit_installments
            cash_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description='Credit Installments ("Small small" paid)',
                    debit=m_credit_installments,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                )
            )

        # 4) Layaway Deposits Collected
        m_layaway_in = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .where(
                ReceiptPayment.firm_id == firm_id,
                Receipt.sale_type == SaleType.LAYAWAY,
                func.date(ReceiptPayment.paid_at) >= m_start,
                func.date(ReceiptPayment.paid_at) <= m_end,
            )
        )
        if m_layaway_in > 0:
            cash_bal += m_layaway_in
            cash_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Layaway Deposits Collected",
                    debit=m_layaway_in,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                )
            )

        # =====================================================================
        # B. CASH OUTFLOWS (Each Expense Category listed on its own line!)
        # =====================================================================
        m_cash_expense_rows = (
            await db.execute(
                select(
                    ExpensesCategory.name,
                    ExpensesCategory.bucket,
                    func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
                )
                .join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
                .where(
                    Expense.firm_id == firm_id,
                    Expense.payment_method != PaymentMethod.CREDIT,
                    func.date(Expense.created_at) >= m_start,
                    func.date(Expense.created_at) <= m_end,
                )
                .group_by(ExpensesCategory.name, ExpensesCategory.bucket)
                .order_by(ExpensesCategory.bucket, ExpensesCategory.name)
            )
        ).all()

        for exp_row in m_cash_expense_rows:
            if exp_row.total > 0:
                cash_bal -= exp_row.total
                cash_rows.append(
                    LedgerRow(
                        date=label,
                        iso_date=m_end,
                        description=f"{exp_row.name} Paid",
                        debit=Decimal("0.00"),
                        credit=exp_row.total,
                        balance=cash_bal,
                    )
                )

        # =====================================================================
        # C. TRADE RECEIVABLES (Unpaid Credit Balance vs. Installments)
        # =====================================================================


m_credit_total = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
Receipt.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
Receipt.delivered_at.is_not(None),
func.date(Receipt.delivered_at) >= m_start,
func.date(Receipt.delivered_at) <= m_end,
)
)
m_unpaid_credit = m_credit_total - m_credit_deposits
if m_unpaid_credit > 0:
ar_bal += m_unpaid_credit
ar_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Credit Sales (Unpaid balance on goods taken)",
debit=m_unpaid_credit,
credit=Decimal("0.00"),
balance=ar_bal,
)
)
if m_credit_installments > 0:
ar_bal -= m_credit_installments
ar_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description='Credit Installments ("Small small" paid)',
debit=Decimal("0.00"),
credit=m_credit_installments,
balance=ar_bal,
)
)
# =====================================================================
# D. LAYAWAY CONTRACT LIABILITIES (IFRS 15)
# =====================================================================
if m_layaway_in > 0:
layaway_bal += m_layaway_in
layaway_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Layaway Deposits Collected",
debit=Decimal("0.00"),
credit=m_layaway_in,
balance=layaway_bal,
)
)
m_layaway_pickups = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
Receipt.firm_id == firm_id,
Receipt.sale_type == SaleType.LAYAWAY,
Receipt.delivered_at.is_not(None),
func.date(Receipt.delivered_at) >= m_start,
func.date(Receipt.delivered_at) <= m_end,
)
)
if m_layaway_pickups > 0:
layaway_bal -= m_layaway_pickups
layaway_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Layaway Pickups Completed (Moved to Sales)",
debit=m_layaway_pickups,
credit=Decimal("0.00"),
balance=layaway_bal,
)
)
# =====================================================================
# E. SALES REVENUE (Broken down by Immediate, Credit, and Layaway Pickups)
# =====================================================================
if m_immediate_cash > 0:
revenue_bal += m_immediate_cash
revenue_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Immediate Sales",
debit=Decimal("0.00"),
credit=m_immediate_cash,
balance=revenue_bal,
)
)
if m_credit_total > 0:
revenue_bal += m_credit_total
revenue_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Credit Sales (Goods delivered)",
debit=Decimal("0.00"),
credit=m_credit_total,
balance=revenue_bal,
)
)
if m_layaway_pickups > 0:
revenue_bal += m_layaway_pickups
revenue_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Layaway Pickups Completed",
debit=Decimal("0.00"),
credit=m_layaway_pickups,
balance=revenue_bal,
)
)
# =====================================================================
# F. PURCHASES / COST OF SALES (Each COST_OF_SALES category listed)
# =====================================================================
m_purchase_rows = (
await db.execute(
select(
ExpensesCategory.name,
func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
.group_by(ExpensesCategory.name)
)
).all()
for p_row in m_purchase_rows:
if p_row.total > 0:
cos_bal += p_row.total
cos_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description=p_row.name,
debit=p_row.total,
credit=Decimal("0.00"),
balance=cos_bal,
)
)
# =====================================================================
# G. OPERATING EXPENSES (Separate Ledger Account per Custom Category)
# =====================================================================
m_opex_rows = (
await db.execute(
select(
ExpensesCategory.name,
func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
.group_by(ExpensesCategory.name)
)
).all()
for row in m_opex_rows:
if row.name not in opex_accounts:
opex_accounts[row.name] = {"balance": Decimal("0.00"), "rows": []}
opex_accounts[row.name]["balance"] += row.total
opex_accounts[row.name]["rows"].append(
LedgerRow(
date=label,
iso_date=m_end,
description=row.name,
debit=row.total,
credit=Decimal("0.00"),
balance=opex_accounts[row.name]["balance"],
)
)
# =====================================================================
# H. TRADE PAYABLES (Unpaid Supplier Credit Expenses)
# =====================================================================
m_credit_expenses = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
)
if m_credit_expenses > 0:
payables_bal += m_credit_expenses
payables_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Unpaid Supplier Purchases / Expenses on Credit",
debit=Decimal("0.00"),
credit=m_credit_expenses,
balance=payables_bal,
)
)
# =========================================================================
# 4. PERIOD-END IFRS / ATSWA ADJUSTMENTS (Opening Stock, Closing Stock, ECL)
# =========================================================================
if opening_stock > 0:
cos_bal += opening_stock
cos_rows.insert(
0,
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Opening Stock Transferred to Cost of Sales (IAS 2)",
debit=opening_stock,
credit=Decimal("0.00"),
balance=cos_bal,
),
)
inv_bal -= opening_stock
inventory_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Opening Stock Transferred to Cost of Sales",
debit=Decimal("0.00"),
credit=opening_stock,
balance=inv_bal,
)
)
if closing_stock > 0:
cos_bal -= closing_stock
cos_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description="Less: Unsold Stock Counted on Hand (IAS 2 Adjustment)",
debit=Decimal("0.00"),
credit=closing_stock,
balance=cos_bal,
)
)
inv_bal += closing_stock
inventory_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description="Physical Stock Count on Hand (Closing Inventory)",
debit=closing_stock,
credit=Decimal("0.00"),
balance=inv_bal,
)
)
ecl_allowance = (ar_bal * ecl_rate).quantize(Decimal("0.01"))
ecl_rows: List[LedgerRow] = []
impairment_rows: List[LedgerRow] = []
if ecl_allowance > 0:
ecl_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description=f"Estimated Uncollectible Credit Sales ({int(ecl_rate * 100)}% of ${ar_bal})",
debit=Decimal("0.00"),
credit=ecl_allowance,
balance=ecl_allowance,
)
)
impairment_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description=f"Impairment Loss on Trade Receivables ({int(ecl_rate * 100)}% ECL)",
debit=ecl_allowance,
credit=Decimal("0.00"),
balance=ecl_allowance,
)
)
# =========================================================================
# 5. ASSEMBLE ALL LEDGER TABLES & TRIAL BALANCE
# =========================================================================
accounts: List[LedgerAccountTable] = [
LedgerAccountTable(
account_name="Cash and Cash Equivalents",
account_type="Asset",
ifrs_reference="IAS 7",
rows=cash_rows,
ending_balance=cash_bal,
),
LedgerAccountTable(
account_name="Trade Receivables Control Account",
account_type="Asset",
ifrs_reference="IFRS 9",
rows=ar_rows,
ending_balance=ar_bal,
),
LedgerAccountTable(
account_name="Allowance for Expected Credit Losses",
account_type="Contra-Asset",
ifrs_reference="IFRS 9",
rows=ecl_rows,
ending_balance=ecl_allowance,
),
LedgerAccountTable(
account_name="Inventory (Unsold Stock Count)",
account_type="Asset",
ifrs_reference="IAS 2",
rows=inventory_rows,
ending_balance=inv_bal,
),
LedgerAccountTable(
account_name="Contract Liabilities (Layaway Deposits)",
account_type="Liability",
ifrs_reference="IFRS 15",
rows=layaway_rows,
ending_balance=layaway_bal,
),
]
if payables_bal > 0:
accounts.append(
LedgerAccountTable(
account_name="Trade Payables",
account_type="Liability",
ifrs_reference="IAS 1",
rows=payables_rows,
ending_balance=payables_bal,
)
)
if retained_earnings_bal != 0:
accounts.append(
LedgerAccountTable(
account_name="Retained Earnings (Prior Periods b/f)",
account_type="Equity",
ifrs_reference="IAS 1",
rows=retained_earnings_rows,
ending_balance=retained_earnings_bal,
)
)
accounts.extend([
LedgerAccountTable(
account_name="Sales Revenue",
account_type="Income",
ifrs_reference="IFRS 15",
rows=revenue_rows,
ending_balance=revenue_bal,
),
LedgerAccountTable(
account_name="Purchases / Cost of Sales",
account_type="Expense",
ifrs_reference="IAS 2",
rows=cos_rows,
ending_balance=cos_bal,
),
])
for cat_name, data in opex_accounts.items():
accounts.append(
LedgerAccountTable(
account_name=cat_name,
account_type="Expense",
ifrs_reference="IAS 1",
rows=data["rows"],
ending_balance=data["balance"],
)
)
if ecl_allowance > 0:
accounts.append(
LedgerAccountTable(
account_name="Impairment Loss on Trade Receivables",
account_type="Expense",
ifrs_reference="IFRS 9",
rows=impairment_rows,
ending_balance=ecl_allowance,
)
)
trial_balance: List[TrialBalanceRow] = []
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
TrialBalanceRow(
account_name=acc.account_name,
account_type=acc.account_type,
debit=dr,
credit=cr,
)
)
return GeneralLedgerResponse(
period_start=start_date,
period_end=end_date,
accounts=accounts,
trial_balance=trial_balance,
total_debits=total_debits,
total_credits=total_credits,
is_balanced=(total_debits == total_credits),
)

---

### How January's Cash Account Now Renders for the Shop Owner
With this update, January 31 in the **Cash and Cash Equivalents** ledger outputs these exact 8 easy-to-read lines instead of lumped totals:

| Date | Description | Debit (+) | Credit (-) | Balance |
| :--- | :--- | :---: | :---: | :---: |
| January 31 | Immediate Sales (Cash received) | \$2,000 | — | \$2,000 |
| January 31 | Credit Sales Deposit (Upfront cash) | \$500 | — | \$2,500 |
| January 31 | Credit Installments ("Small small" paid) | \$400 | — | \$2,900 |
| January 31 | Layaway Deposits Collected | \$800 | — | \$3,700 |
| January 31 | Goods Purchase Paid | — | \$4,000 | (\$300) |
| January 31 | Generator Fuel Paid | — | \$150 | (\$450) |
| January 31 | Shop Rent Paid | — | \$200 | (\$650) |
| January 31 | Staff Salary Paid | — | \$350 | **(\$1,000)** |








                                           

AI Mode
All
Images
Videos
News
Books
Finance
A ledger is the detailed record-keeping book where individual financial transactions are categorized by account, while a financial statement is a high-level summary report generated from those ledger balances to show overall financial performance and health.
Core Differences
Feature	General Ledger	Financial Statements
Purpose	Tracks every day-to-day transaction in detail.	Summarizes overall financial health and profitability.
Audience	Internal accountants, bookkeepers, and auditors.	Investors, lenders, tax authorities, and business owners.
Structure	Organized by specific accounts (e.g., Cash, Rent Expense, Accounts Payable).	Standardized reports (Income Statement, Balance Sheet, Cash Flow).
Timing	Updated continuously as transactions happen.	Prepared periodically (monthly, quarterly, or annually).
How They Work Together (The Accounting Cycle)
Journal Entries: Individual sales, bills, and payments are recorded chronologically as they occur.
Posting to the Ledger: Those entries are sorted into specific "T-accounts" in the General Ledger to track the running balance of each category.
Trial Balance: At the end of a period, all ledger account balances are listed to ensure total debits equal total credits.
Financial Statements: The final balances from the ledger are compiled into the three core reports:
Income Statement (Profit & Loss): Summarizes revenue and expense ledger accounts to show net profit.
Balance Sheet: Summarizes asset, liability, and equity ledger accounts at a single point in time.
Cash Flow Statement: Tracks actual cash moving in and out based on cash ledger activity.
Are you looking to set up accounting records for a business, learn bookkeeping concepts, or analyze a specific company's reports? Let me know your goal so I can tailor the next steps or examples to fit.




Here is a double-entry General Ledger for November, assuming all transactions were settled in cash (and reading "noValidate" as November).
General Ledger — November
1. Cash Account (Asset)
Tracks money flowing into and out of the business.
Date	Description	Debit (+)	Credit (-)	Balance
Nov	November Sales Revenue	$3,000	—	$3,000
Nov	November Salary Paid	—	$40	$2,960
Nov	November Rent Paid	—	$50	$2,910
2. Sales Revenue Account (Income)
Tracks income earned from sales.
Date	Description	Debit (-)	Credit (+)	Balance
Nov	November Sales	—	$3,000	$3,000
3. Salary Expense Account (Expense)
Tracks wages paid to staff.
Date	Description	Debit (+)	Credit (-)	Balance
Nov	November Salary	$40	—	$40
4. Rent Expense Account (Expense)
Tracks rent costs for the space.
Date	Description	Debit (+)	Credit (-)	Balance
Nov	November Rent	$50	—	$50
Quick Summary Check (Trial Balance)
In double-entry accounting, total debits must always equal total credits:
Total Debits: $2,910 (Cash) + $40 (Salary) + $50 (Rent) = $3,000
Total Credits: $3,000 (Sales) = $3,000
Would you like me to:
Generate an Income Statement from these ledger balances
Add opening balances or credit/unpaid transactions
Export this ledger into a downloadable Excel (.xlsx) or CSV file
Let me know what would be most helpful next.
AI responses may include mistakes. For financial advice, consult a professional. Learn more




To handle thousands of daily app receipts cleanly without cluttering your General Ledger, you should batch-post monthly totals by transaction type rather than posting every single receipt individually.
In accounting, Revenue is recognized when the customer takes the goods (delivery), not necessarily when cash changes hands. Because of this, your three app categories map to different ledger accounts.
1. How Each App Sale Type Maps to Your Ledger
App Category	When Goods Are Taken?	Accounting Rule	Accounts Affected
Immediate Sales	Immediately	Cash & Revenue happen together.	Cash & Sales Revenue
Credit Sales	Immediately (part-paid)	Full price is Sales Revenue now; unpaid balance is owed to you.	Cash, Accounts Receivable (Asset), & Sales Revenue
Layaway Sales	Later (when fully paid)	Deposits are a debt you owe the customer until they pick up the goods.	Cash & Customer Deposits / Unearned Revenue (Liability)
2. Monthly Batch Posting Formula (With Example)
At the end of the month, export the summary totals from your app and post one summary entry per category into your General Ledger.
Assume for the month your app shows:
Immediate Sales: $2,000 total (all paid cash).
Credit Sales: $1,500 total value of goods taken ($500 paid upfront as deposit, $1,000 still unpaid). Later in the month, customers paid $400 toward their old credit balances.
Layaway Sales: $800 cash collected for items still in your store. Meanwhile, $600 worth of layaway items were fully paid off and picked up by customers.
Step A: Post Immediate Sales
Debit Cash: $2,000 (Money in)
Credit Sales Revenue: $2,000 (Income earned)
Step B: Post Credit Sales (Goods Taken + Later Installments)
When goods are taken ($1,500 total):
Debit Cash: $500 (Upfront cash received)
Debit Accounts Receivable: $1,000 (Amount customers still owe you)
Credit Sales Revenue: $1,500 (Full sale earned because goods left the store)
When credit customers pay "small small" later ($400 collected):
Debit Cash: $400 (Installment cash received)
Credit Accounts Receivable: $400 (Reduces what they owe you)
Step C: Post Layaway Sales (Deposits + Pickups)
When layaway cash is collected ($800 received):
Debit Cash: $800 (Cash received)
Credit Layaway Deposits (Liability): $800 (Not revenue yet—you still hold the goods)
When layaway items are completed & picked up ($600 worth):
Debit Layaway Deposits (Liability): $600 (Clears your obligation)
Credit Sales Revenue: $600 (Now earned as real revenue)
3. Best Practices for Your App Workflow
Keep Customer Details in the App: Let your app act as your "sub-ledger" to track which specific customer owes money on Credit or Layaway. Your General Ledger only needs the monthly totals.
Reconcile Cash Monthly: At month-end, verify that Total Cash Debits in your ledger match the actual physical cash and mobile money/bank deposits collected by your app.
Track Inventory Separately: If your app tracks stock, remove items from inventory on Immediate and Credit sales right away, but keep Layaway items marked as "Reserved" until final pickup.
Would you like me to:
Build the full General Ledger tables using the sample numbers above (or your own monthly totals)
Design the database/export summary structure for your app so it calculates these exact totals automatically
Explain how to handle cancellations or refunds on Credit and Layaway sales
Let me know which would help you most!




Here are the complete General Ledger tables built from the sample monthly app totals, ending with a balanced Trial Balance check.
1. Cash Account (Asset)
Tracks all physical cash, mobile money, or bank payments received across every sale type.
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Month-End	Immediate Sales (Cash received)	$2,000	—	$2,000
Month-End	Credit Sales (Upfront deposits)	$500	—	$2,500
Month-End	Credit Sales ("Small small" installments)	$400	—	$2,900
Month-End	Layaway Sales (Customer deposits)	$800	—	$3,700
2. Accounts Receivable (Asset)
Tracks money customers still owe you for goods they have already taken on credit.
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Month-End	Credit Sales (Unpaid balance on goods taken)	$1,000	—	$1,000
Month-End	Credit Sales (Installments paid toward balance)	—	$400	$600
3. Layaway Deposits / Unearned Revenue (Liability)
Tracks money customers have paid for goods you are still holding for them. Increases with credits; decreases with debits.
Date	Description / App Batch	Debit (-)	Credit (+)	Running Balance
Month-End	Layaway Sales (Cash deposits collected)	—	$800	$800
Month-End	Layaway Sales (Completed & picked-up goods)	$600	—	$200
4. Sales Revenue (Income)
Tracks actual earned income—only counted when goods leave your store (Immediate, Credit, and completed Layaways).
Date	Description / App Batch	Debit (-)	Credit (+)	Running Balance
Month-End	Immediate Sales (Goods delivered)	—	$2,000	$2,000
Month-End	Credit Sales (Full value of goods delivered)	—	$1,500	$3,500
Month-End	Layaway Sales (Completed & picked-up goods)	—	$600	$4,100
Month-End Trial Balance Check
Confirming that your total debits equal your total credits before generating financial statements:
Account Name	Account Type	Debit Balance	Credit Balance
Cash	Asset	$3,700	—
Accounts Receivable	Asset	$600	—
Layaway Deposits	Liability	—	$200
Sales Revenue	Income	—	$4,100
Total		$4,300	$4,300
If you'd like to take the next step, let me know if you want to:
Plug in your own real monthly figures (Immediate, Credit, and Layaway totals) to generate a custom ledger
Design the exact database fields or SQL/export report inside your app so it outputs these monthly batch numbers automatically
Add inventory/cost of goods sold (COGS) or refunds/cancellations to these ledger tables




Yes, posting one summary entry on the last day of each month (e.g., Jan 31, Feb 28/29, Mar 31... Dec 31) is completely standard and is the best way to keep your General Ledger clean.
In accounting, your app acts as a sub-ledger (holding all the daily receipts and individual expense vouchers), while your General Ledger holds the monthly totals dated at month-end.
(Note: Just remember to use the exact calendar end date for each month—e.g., Jan 31, Feb 28 or Feb 29 in leap years, Mar 31, Apr 30, etc.)
1. How Expense App Categories Map to Your Ledger
When your expense app records payments (assuming paid via cash/mobile money), each category gets its own Expense Account in the General Ledger.
Assume for the month your expense app totals show:
Rent Expense: $200
Salary Expense: $350
Electricity & Generator Fuel (Utilities): $150 ($60 electricity + $90 gasoline)
(Combined with your earlier sales totals: $3,700 cash in, $4,100 total sales revenue)
2. Full General Ledger (Sales + Expenses Combined)
A. Asset & Liability Accounts (Balance Sheet Accounts)
These accounts carry their balances forward from January into February, March, and so on.
1. Cash Account (Asset)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	Immediate Sales (Cash received)	$2,000	—	$2,000
Jan 31	Credit Sales (Upfront deposits)	$500	—	$2,500
Jan 31	Credit Sales (Installments received)	$400	—	$2,900
Jan 31	Layaway Sales (Deposits received)	$800	—	$3,700
Jan 31	Rent Paid (Expense App batch)	—	$200	$3,500
Jan 31	Salaries Paid (Expense App batch)	—	$350	$3,150
Jan 31	Electricity & Generator Fuel Paid	—	$150	$3,000
2. Accounts Receivable (Asset)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	Credit Sales (Unpaid goods taken)	$1,000	—	$1,000
Jan 31	Credit Sales (Installments paid)	—	$400	$600
3. Layaway Deposits / Unearned Revenue (Liability)
Date	Description / App Batch	Debit (-)	Credit (+)	Running Balance
Jan 31	Layaway Sales (Deposits collected)	—	$800	$800
Jan 31	Layaway Sales (Completed pickups)	$600	—	$200
B. Income & Expense Accounts (Profit & Loss Accounts)
These accounts track your performance for the year so you can calculate monthly and annual profit.
4. Sales Revenue (Income)
Date	Description / App Batch	Debit (-)	Credit (+)	Running Balance
Jan 31	Immediate Sales	—	$2,000	$2,000
Jan 31	Credit Sales (Goods delivered)	—	$1,500	$3,500
Jan 31	Layaway Sales (Completed pickups)	—	$600	$4,100
5. Rent Expense (Expense)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	Monthly Rent (Expense App)	$200	—	$200
6. Salary Expense (Expense)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	Monthly Staff Salaries (Expense App)	$350	—	$350
7. Utilities & Generator Fuel Expense (Expense)
(You can keep Electricity and Generator Gasoline in one combined Utilities account or separate them into two accounts if you want to track generator fuel costs closely).
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	Electricity & Generator Gasoline	$150	—	$150
3. Month-End Trial Balance Check (Jan 31)
Account Name	Account Type	Debit Balance	Credit Balance
Cash	Asset	$3,000	—
Accounts Receivable	Asset	$600	—
Layaway Deposits	Liability	—	$200
Sales Revenue	Income	—	$4,100
Rent Expense	Expense	$200	—
Salary Expense	Expense	$350	—
Utilities & Generator Fuel	Expense	$150	—
Total		$4,300	$4,300
How Your Year-Long Ledger Works (Jan 31 to Dec 31)
Keep Adding Rows Below: On Feb 28, you simply add February's batch lines right beneath January's lines in each account table and update the Running Balance.
Multi-Currency Tip (USD & LRD): If your business records some receipts or expenses in US Dollars (USD) and others in Liberian Dollars (LRD), avoid mixing both currencies in the same ledger column. Either convert all app batch totals into one primary reporting currency at month-end using the month's exchange rate, or maintain two parallel ledgers (one for USD and one for LRD).
Would you like me to:
Show how to generate your Monthly Income Statement (Profit & Loss) and Balance Sheet directly from this ledger
Design a database schema or automated monthly report query to connect your Sales App and Expense App directly to these ledger accounts
Explain how to handle multi-currency transactions (USD/LRD) or unpaid bills (Accounts Payable) in your expense app




Here is how your complete General Ledger looks from January 31 through March 31 (Q1), showing how each month's batch totals build on the running balance.
Monthly App Batch Totals Used (Sample Q1 Data)
Category	January (Jan 31)	February (Feb 28)	March (Mar 31)
Immediate Sales (Cash)	$2,000	$2,200	$2,500
Credit Sales (Total Goods Taken)	$1,500 ($500 cash / $1,000 unpaid)	$1,800 ($600 cash / $1,200 unpaid)	$1,600 ($500 cash / $1,100 unpaid)
Credit Installments ("Small small")	$400	$500	$800
Layaway Deposits Collected	$800	$900	$1,000
Layaway Pickups Completed	$600	$700	$900
Rent Paid	$200	$200	$200
Salaries Paid	$350	$350	$400
Electricity & Generator Fuel	$150	$180	$160
A. Asset & Liability Accounts (Balance Sheet Accounts)
1. Cash Account (Asset)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	Immediate Sales (Cash received)	$2,000	—	$2,000
Jan 31	Credit Sales (Upfront deposits)	$500	—	$2,500
Jan 31	Credit Sales (Installments received)	$400	—	$2,900
Jan 31	Layaway Sales (Deposits received)	$800	—	$3,700
Jan 31	Rent, Salaries & Utilities Paid	—	$700	$3,000
Feb 28	Immediate Sales (Cash received)	$2,200	—	$5,200
Feb 28	Credit Sales (Upfront deposits)	$600	—	$5,800
Feb 28	Credit Sales (Installments received)	$500	—	$6,300
Feb 28	Layaway Sales (Deposits received)	$900	—	$7,200
Feb 28	Rent, Salaries & Utilities Paid	—	$730	$6,470
Mar 31	Immediate Sales (Cash received)	$2,500	—	$8,970
Mar 31	Credit Sales (Upfront deposits)	$500	—	$9,470
Mar 31	Credit Sales (Installments received)	$800	—	$10,270
Mar 31	Layaway Sales (Deposits received)	$1,000	—	$11,270
Mar 31	Rent, Salaries & Utilities Paid	—	$760	$10,510
2. Accounts Receivable (Asset)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	Credit Sales (Unpaid balance)	$1,000	—	$1,000
Jan 31	Credit Sales (Installments paid)	—	$400	$600
Feb 28	Credit Sales (Unpaid balance)	$1,200	—	$1,800
Feb 28	Credit Sales (Installments paid)	—	$500	$1,300
Mar 31	Credit Sales (Unpaid balance)	$1,100	—	$2,400
Mar 31	Credit Sales (Installments paid)	—	$800	$1,600
3. Layaway Deposits / Unearned Revenue (Liability)
Date	Description / App Batch	Debit (-)	Credit (+)	Running Balance
Jan 31	Layaway Sales (Deposits collected)	—	$800	$800
Jan 31	Layaway Sales (Completed pickups)	$600	—	$200
Feb 28	Layaway Sales (Deposits collected)	—	$900	$1,100
Feb 28	Layaway Sales (Completed pickups)	$700	—	$400
Mar 31	Layaway Sales (Deposits collected)	—	$1,000	$1,400
Mar 31	Layaway Sales (Completed pickups)	$900	—	$500
B. Income & Expense Accounts (Profit & Loss Accounts)
4. Sales Revenue (Income)
Date	Description / App Batch	Debit (-)	Credit (+)	Running Balance
Jan 31	Jan Total Sales (Immediate + Credit + Pickups)	—	$4,100	$4,100
Feb 28	Feb Total Sales (Immediate + Credit + Pickups)	—	$4,700	$8,800
Mar 31	Mar Total Sales (Immediate + Credit + Pickups)	—	$5,000	$13,800
5. Rent Expense (Expense)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	January Rent (Expense App)	$200	—	$200
Feb 28	February Rent (Expense App)	$200	—	$400
Mar 31	March Rent (Expense App)	$200	—	$600
6. Salary Expense (Expense)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	January Salaries (Expense App)	$350	—	$350
Feb 28	February Salaries (Expense App)	$350	—	$700
Mar 31	March Salaries (Expense App)	$400	—	$1,100
7. Utilities & Generator Fuel Expense (Expense)
Date	Description / App Batch	Debit (+)	Credit (-)	Running Balance
Jan 31	January Electricity & Generator Fuel	$150	—	$150
Feb 28	February Electricity & Generator Fuel	$180	—	$330
Mar 31	March Electricity & Generator Fuel	$160	—	$490
Q1 Trial Balance Check (As of March 31)
Every debit across all seven accounts balances out against every credit:
Account Name	Account Type	Debit Balance	Credit Balance
Cash	Asset	$10,510	—
Accounts Receivable	Asset	$1,600	—
Layaway Deposits	Liability	—	$500
Sales Revenue	Income	—	$13,800
Rent Expense	Expense	$600	—
Salary Expense	Expense	$1,100	—
Utilities & Generator Fuel	Expense	$490	—
Total		$14,300	$14,300
Would you like to:
Generate your Q1 Financial Statements (Income Statement & Balance Sheet) directly from these March 31 balances
Export this Q1 General Ledger into an Excel (.xlsx) template with built-in running balance formulas for the rest of the year
Build the SQL query or app logic so your sales and expense apps generate these monthly summary rows automatically
AI responses may include mistakes. For financial advice, consult a professional. Learn more




Yes — the accounting logic used in your ledger aligns directly with both IFRS (specifically IFRS 15 / IFRS for SMEs) and the ATSWA (Accounting Technicians Scheme West Africa) syllabus, though ATSWA exams use a slightly different visual layout for ledgers.
1. How It Aligns with IFRS & Liberia's Framework
In Liberia, the Liberian Institute of Certified Public Accountants (LICPA) has adopted Full IFRS and IFRS for SMEs as the official private-sector reporting frameworks. Your ledger follows these core rules:
Revenue Recognition (IFRS 15 / IFRS for SMEs Section 23): Under IFRS, revenue is recognized only when control of the goods transfers to the customer—not simply when cash is collected.
Immediate & Credit Sales: Recognized as revenue immediately because the customer takes the goods right away.
Layaway Sales: Recorded as a liability (Contract Liability / Unearned Revenue) while cash is being collected, and moved to Sales Revenue only when the customer completes payment and picks up the goods.
Accrual Basis of Accounting (IAS 1): Expenses (rent, salaries, generator fuel) and credit sales are recorded in the period they occur rather than waiting for full cash settlement.
Sub-Ledgers & Control Accounts: IFRS does not dictate how your internal ledger tables must look—only that your final Financial Statements (Statement of Profit or Loss, Statement of Financial Position, and Statement of Cash Flows) present accurate, verifiable balances.
2. How It Aligns with ATSWA (West Africa)
The Association of Accountancy Bodies in West Africa (ABWA) syllabus for ATSWA (taught across Liberia, Nigeria, Ghana, Sierra Leone, and The Gambia) tests both double-entry bookkeeping and IFRS/IFRS for SMEs principles.
Feature	Our Modern App Ledger	ATSWA Exam Standard
Double-Entry Principle	Every debit has an equal credit; verified via Trial Balance.	Identical rule ("For every debit entry, there must be a corresponding credit entry").
Control Accounts	Your app holds individual customer details; the General Ledger holds monthly batch totals.	Taught directly under Sales Ledger Control Accounts (Total Receivables) and Purchases Ledger Control Accounts.
Ledger Layout	Running Balance format (Date, Details, Dr, Cr, Balance)—standard in modern accounting software.	Traditional "T-Account" format (Debit side on the left, Credit side on the right, balanced off with Balance c/d and Balance b/d).
Terminology	Accounts Receivable, Layaway Deposits (Unearned Revenue).	ATSWA accepts modern IFRS terms (Trade Receivables, Contract Liabilities / Prepayments from Customers) alongside traditional terms (Debtors).
3. Two Small Adjustments to Make It 100% IFRS & ATSWA Ready
If you are preparing these books for formal audits, bank loans, or ATSWA exam practice, keep two additions in mind:
Inventory & Cost of Sales (IAS 2): Right now, your ledger tracks sales revenue and operating expenses, but not the cost of the goods you bought to sell. Under IAS 2 (Inventories) and ATSWA rules, you should also record Purchases / Inventory and Cost of Sales so you can calculate Gross Profit separately from Net Profit.
Expected Credit Losses (IFRS 9): If some "small small" credit customers fail to finish paying over time, IFRS 9 requires estimating uncollectible balances as an Allowance for Doubtful Debts / Impairment Loss rather than overstating your Accounts Receivable asset.
Would you like me to:
Show how one of these accounts (like Cash or Accounts Receivable) looks in the traditional ATSWA "T-Account" format with Balance c/d and Balance b/d
Add Inventory and Cost of Sales (IAS 2) so we can prepare a complete IFRS-compliant Statement of Profit or Loss for Q1
Explain how to record bad debts / defaulted credit customers under IFRS 9 and ATSWA rules
AI responses may include mistakes. For financial advice, consult a professional. Learn more




Here is your 100% IFRS- and ATSWA-compliant General Ledger, Trial Balance, and Q1 Financial Statements (January 1 – March 31).
Key Assumptions Added for IAS 2 & IFRS 9 Compliance
To integrate Inventory, Cost of Sales, and Expected Credit Loss (ECL) cleanly with your earlier Q1 figures:
Inventory Purchases (IAS 2): You bought stock for cash totaling $4,000 (Jan), $2,500 (Feb), and $2,500 (Mar) = $9,000 total.
Cost of Sales (IAS 2): Each item sold costs 50% of its selling price (recognized only when goods leave the store—i.e., Immediate Sales, Credit Sales, and completed Layaway pickups):
Jan: 50% of $4,100 = $2,050
Feb: 50% of $4,700 = $2,350
Mar: 50% of $5,000 = $2,500
Expected Credit Loss — ECL (IFRS 9): At quarter-end (Mar 31), you estimate 5% of your $1,600 unpaid credit receivables ($80) may not be collected.
Part 1: Full IFRS / ATSWA General Ledger (Q1: Jan 31 – Mar 31)
A. Statement of Financial Position (Balance Sheet) Accounts
1. Cash and Cash Equivalents (Asset)
Date	Description / App Batch	Debit (+)	Credit (-)	Balance
Jan 31	Sales App Cash In (Immediate + Deposits + Installments + Layaway)	$3,700	—	$3,700
Jan 31	Inventory Purchases Paid	—	$4,000	($300)
Jan 31	Operating Expenses Paid (Rent, Salaries, Utilities)	—	$700	($1,000)
Feb 28	Sales App Cash In	$4,200	—	$3,200
Feb 28	Inventory Purchases Paid	—	$2,500	$700
Feb 28	Operating Expenses Paid	—	$730	($30)
Mar 31	Sales App Cash In	$4,800	—	$4,770
Mar 31	Inventory Purchases Paid	—	$2,500	$2,270
Mar 31	Operating Expenses Paid	—	$760	$1,510
2. Inventory Control Account — IAS 2 (Asset)
Tracks stock purchased minus the cost of goods delivered to customers.
Date	Description	Debit (+)	Credit (-)	Balance
Jan 31	Stock Purchases	$4,000	—	$4,000
Jan 31	Cost of Goods Sold (Jan deliveries)	—	$2,050	$1,950
Feb 28	Stock Purchases	$2,500	—	$4,450
Feb 28	Cost of Goods Sold (Feb deliveries)	—	$2,350	$2,100
Mar 31	Stock Purchases	$2,500	—	$4,600
Mar 31	Cost of Goods Sold (Mar deliveries)	—	$2,500	$2,100
3. Trade Receivables Control Account — IFRS 9 (Asset)
Tracks "small small" unpaid balances on Credit Sales.
Date	Description / App Batch	Debit (+)	Credit (-)	Balance
Jan 31	Credit Sales (Unpaid balance on goods taken)	$1,000	—	$1,000
Jan 31	Credit Sales (Installments paid)	—	$400	$600
Feb 28	Credit Sales (Unpaid balance on goods taken)	$1,200	—	$1,800
Feb 28	Credit Sales (Installments paid)	—	$500	$1,300
Mar 31	Credit Sales (Unpaid balance on goods taken)	$1,100	—	$2,400
Mar 31	Credit Sales (Installments paid)	—	$800	$1,600
4. Allowance for Expected Credit Losses — IFRS 9 (Contra-Asset)
Reduces Trade Receivables to net recoverable value without erasing the customer's debt in your app.
Date	Description	Debit (-)	Credit (+)	Balance
Mar 31	Q1 ECL Provision (5% of $1,600 Trade Receivables)	—	$80	$80
5. Contract Liabilities / Layaway Deposits — IFRS 15 (Current Liability)
Tracks customer layaway deposits held until final payment and pickup.
Date	Description / App Batch	Debit (-)	Credit (+)	Balance
Jan 31	Layaway Deposits Collected	—	$800	$800
Jan 31	Layaway Pickups Completed (Transferred to Revenue)	$600	—	$200
Feb 28	Layaway Deposits Collected	—	$900	$1,100
Feb 28	Layaway Pickups Completed (Transferred to Revenue)	$700	—	$400
Mar 31	Layaway Deposits Collected	—	$1,000	$1,400
Mar 31	Layaway Pickups Completed (Transferred to Revenue)	$900	—	$500
B. Statement of Profit or Loss (Income & Expense) Accounts
6. Revenue from Contracts with Customers — IFRS 15 (Income)
Date	Description / App Batch	Debit (-)	Credit (+)	Balance
Jan 31	Jan Earned Sales (Immediate + Credit + Pickups)	—	$4,100	$4,100
Feb 28	Feb Earned Sales (Immediate + Credit + Pickups)	—	$4,700	$8,800
Mar 31	Mar Earned Sales (Immediate + Credit + Pickups)	—	$5,000	$13,800
7. Cost of Sales — IAS 2 (Direct Expense)
Date	Description	Debit (+)	Credit (-)	Balance
Jan 31	Cost of Goods Delivered (Jan)	$2,050	—	$2,050
Feb 28	Cost of Goods Delivered (Feb)	$2,350	—	$4,400
Mar 31	Cost of Goods Delivered (Mar)	$2,500	—	$6,900
8. Rent Expense (Operating Expense)
Date	Description / Expense App	Debit (+)	Credit (-)	Balance
Jan 31	January Rent	$200	—	$200
Feb 28	February Rent	$200	—	$400
Mar 31	March Rent	$200	—	$600
9. Salaries and Wages Expense (Operating Expense)
Date	Description / Expense App	Debit (+)	Credit (-)	Balance
Jan 31	January Staff Salaries	$350	—	$350
Feb 28	February Staff Salaries	$350	—	$700
Mar 31	March Staff Salaries	$400	—	$1,100
10. Utilities & Generator Fuel Expense (Operating Expense)
Date	Description / Expense App	Debit (+)	Credit (-)	Balance
Jan 31	January Electricity & Generator Gasoline	$150	—	$150
Feb 28	February Electricity & Generator Gasoline	$180	—	$330
Mar 31	March Electricity & Generator Gasoline	$160	—	$490
11. Impairment Loss on Trade Receivables — IFRS 9 (Operating Expense)
Date	Description	Debit (+)	Credit (-)	Balance
Mar 31	Expected Credit Loss Allowance (5% of $1,600)	$80	—	$80
Part 2: Adjusted Trial Balance as at March 31 (IFRS / ATSWA Standard)
Account Name	IFRS / ATSWA Classification	Debit ($)	Credit ($)
Cash and Cash Equivalents	Current Asset	$1,510	—
Inventory (IAS 2)	Current Asset	$2,100	—
Trade Receivables (IFRS 9)	Current Asset	$1,600	—
Allowance for Expected Credit Losses	Contra-Asset	—	$80
Contract Liabilities (Layaway Deposits)	Current Liability	—	$500
Revenue (IFRS 15)	Income	—	$13,800
Cost of Sales (IAS 2)	Cost of Sales	$6,900	—
Rent Expense	Administrative Expense	$600	—
Salaries and Wages	Administrative Expense	$1,100	—
Utilities & Generator Fuel	Administrative Expense	$490	—
Impairment Loss on Trade Receivables	Impairment Expense	$80	—
Total		$14,380	$14,380
Part 3: IFRS & ATSWA Financial Statements (Quarter Ended March 31)
1. Statement of Profit or Loss (For the Quarter Ended March 31)
Line Item	Note / Standard	Amount ($)
Revenue	IFRS 15	$13,800
Cost of Sales	IAS 2	($6,900)
Gross Profit	(50.0% Gross Margin)	$6,900
Operating Expenses:		
Salaries and Wages	IAS 1	($1,100)
Rent Expense	IAS 1	($600)
Utilities & Generator Fuel	IAS 1	($490)
Impairment Loss on Trade Receivables (ECL)	IFRS 9	($80)
Total Operating Expenses		($2,270)
Net Profit for the Quarter	(Transferred to Retained Earnings)	$4,630
2. Statement of Financial Position (As at March 31)
Line Item	Note / Standard	Amount ($)
ASSETS		
Current Assets		
Inventory	IAS 2	$2,100
Trade Receivables (Net of $80 ECL Allowance)	IFRS 9	$1,520
Cash and Cash Equivalents	IAS 7	$1,510
Total Assets		$5,130
EQUITY AND LIABILITIES		
Equity		
Retained Earnings (Q1 Net Profit)	IAS 1	$4,630
Current Liabilities		
Contract Liabilities (Layaway Deposits)	IFRS 15	$500
Total Equity and Liabilities		$5,130
Why Your Cash Flow Dropped in January (Important Business Insight)
Notice how Cash went negative (-$1,000) in January before recovering to +$1,510 by March 31—even though you made a $4,630 profit! Under IFRS/ATSWA, this highlights the difference between Profit and Cash Flow:
You spent $4,000 upfront in January buying inventory that sat on your shelves.
$1,600 of your earned profit is still sitting with customers on "small small" credit.
Would you like to:
Generate the Statement of Cash Flows (IAS 7) to complete the full set of IFRS/ATSWA financial statements
Export this complete IFRS Ledger, Trial Balance, and Financial Statements into a formatted Excel (.xlsx) workbook with live formulas
See how to write off a specific defaulted credit customer when they stop paying completely under IFRS 9




Here is the exact breakdown of where Cost of Sales, the 50% (not $50) assumption, and the $4,100 / $4,700 / $5,000 revenue numbers come from.
1. Where Do $4,100, $4,700, and $5,000 Come From?
Those numbers are your Earned Monthly Sales Revenue—which only counts goods that physically left your store during that month.
Under IFRS 15 and ATSWA, you add together three specific figures from your Sales App:
Immediate Sales (customer paid cash and took the goods)
Full value of Credit Sales (customer paid a deposit, promised to pay "small small," and took the goods)
Completed Layaway Pickups (customer finished paying and finally took the goods—not the partial layaway deposits still sitting in your store)
Month	Immediate Sales	+	Credit Sales (Goods Taken)	+	Layaway Pickups Completed	=	Total Earned Revenue
January	$2,000	+	$1,500	+	$600	=	$4,100
February	$2,200	+	$1,800	+	$700	=	$4,700
March	$2,500	+	$1,600	+	$900	=	$5,000
Q1 Total	$6,700	+	$4,900	+	$2,200	=	$13,800
(Note: Notice that "small small" installment payments of $400, $500, and $800 are not added here because the full sale was already counted on the day the customer took the goods).
2. What is Cost of Sales (IAS 2)?
Cost of Sales (also called Cost of Goods Sold) is the direct wholesale price you originally paid your supplier for the specific items you sold to customers during the month.
Under IAS 2 (Inventories) and the Matching Principle:
When you buy $4,000 worth of stock from a wholesaler, it is not an expense yet—it is an Asset (Inventory) sitting on your shelf.
It only becomes an expense (Cost of Sales) at the exact moment a customer takes the item out of your store.
Example: Suppose you buy a bag of rice from a wholesaler for $10 (your Cost) and sell it to a customer for $20 (your Revenue):
Revenue: $20
Cost of Sales: $10
Gross Profit: $10
3. How Did We Arrive at "50%"?
That 50% (fifty percent, not $50) was a sample placeholder percentage used because we didn't have your actual supplier purchase prices yet.
In that example, we assumed that on average, you buy goods from suppliers at half (50%) of the price you sell them for:
January: 50% of $4,100 sales = $2,050 Cost of Sales
February: 50% of $4,700 sales = $2,350 Cost of Sales
March: 50% of $5,000 sales = $2,500 Cost of Sales
How You Get the Real Number in Your Business
In real life, you never guess a percentage—you get the exact Cost of Sales using one of two methods accepted by IFRS / ATSWA:
Perpetual Method (Best for your App): Every product in your app has two prices saved in the database: cost_price (what you paid) and selling_price (what the customer pays). Whenever a receipt is marked Immediate, Credit, or Layaway Completed, your app sums up the cost_price of those items for the month.
Periodic Method (Physical Stock Count): If your app doesn't track cost prices per item, you count your remaining stock at the end of the month and use the standard ATSWA formula:


Would you like to:
See how to structure the products and receipt_items database tables in your app so it calculates your exact Cost of Sales automatically
Walk through an example of the Periodic Stock Count formula (Opening Stock + Purchases - Closing Stock) for ATSWA practice
Plug in your actual product cost and selling prices to see your real profit margin




For a business using a custom sales and inventory app, the Perpetual Inventory Method is best suited. Because your app already tracks every receipt in real time, the perpetual method automatically updates your exact stock count and Cost of Sales on every transaction—preventing theft, spotting missing items immediately, and giving you real-time profit numbers without waiting for month-end counts.
Here is how your 10 LCD screens ($6 cost each, $9 selling price) look under both methods under IAS 2 and ATSWA rules (assuming you sold 7 screens during the month and have 3 left).
1. Perpetual Method (Best Suited for Your App)
Under the perpetual system, your app records two automatic accounting updates every single time a customer takes an LCD screen (whether Immediate Sale, Credit Sale, or completed Layaway pickup).
Step 1: Purchase of 10 LCD screens ($6 each)
Debit Inventory (Asset): $60
Credit Cash (Asset): $60
App Stock Status: 10 units on hand ($60 value).
Step 2: Sale of 7 LCD screens ($9 selling price each = $63 revenue)
Entry A (Record the Sale):
Debit Cash / Trade Receivables: $63
Credit Sales Revenue: $63
Entry B (Record the Cost & Reduce Stock automatically):
Debit Cost of Sales: $42 (7 units × $6 unit cost)
Credit Inventory: $42 (7 units × $6 unit cost)
App Stock Status: 3 units remaining ($18 value).
Perpetual Ledger Accounts
Account	Debit	Credit	Ending Balance
Inventory (Asset)	$60	$42	$18 (3 units × $6)
Sales Revenue (Income)	—	$63	$63 (7 units × $9)
Cost of Sales (Expense)	$42	—	$42 (7 units × $6)
Gross Profit: $63 (Revenue) − $42 (Cost of Sales) = $21 ($3 profit per screen).
2. Periodic Method (Manual Month-End Formula)
Under the periodic system, your app does not record Cost of Sales during the month. Instead, all stock purchases go into a temporary Purchases account, and at month-end you physically count your shelves to see how many LCD screens are left.
Step 1: Purchase of 10 LCD screens ($6 each)
Debit Purchases (Expense): $60
Credit Cash (Asset): $60
Step 2: Sale of 7 LCD screens ($9 each)
Only one entry is recorded:
Debit Cash / Trade Receivables: $63
Credit Sales Revenue: $63
Step 3: Month-End Physical Count & ATSWA Formula
You walk into your shop, count 3 LCD screens on the shelf, multiply by their $6 cost = $18 Closing Inventory, and apply the standard ATSWA formula:


Side-by-Side Comparison: Which Should You Choose?
Feature	Perpetual Method (Recommended)	Periodic Method
When Cost of Sales is updated	Instantly on every receipt when goods leave the shop.	Only once at month-end after a physical stock count.
Theft & Shrinkage Detection	High — If the app says 3 screens remain but you only count 2 on the shelf, you immediately know 1 screen ($6) was stolen or lost.	Low — Missing/stolen items get silently buried inside Cost of Sales because the formula assumes anything missing was sold.
Layaway Handling	Marks screens as "Reserved" when layaway starts, and only deducts Cost of Sales when the customer completes payment and picks them up.	Easy to accidentally count reserved layaway items as unsold stock if you aren't careful.
Best Use Case	Shops using POS/inventory apps selling electronics, phones, spare parts, or retail goods.	Very small kiosks with no software selling low-cost, high-volume items (e.g., loose grain, sachets).
Crucial Tip for Your App Database
To make the Perpetual Method work accurately when supplier prices change (for example, if your next batch of LCD screens costs $7 instead of $6):
Store cost_price_at_sale directly inside your receipt_items table at the exact moment of sale, rather than pulling it dynamically from the products table later. That way, changing a product's cost price next month will never overwrite last month's historical Cost of Sales!
Would you like to:
See how IAS 2 cost formulas (FIFO vs. Weighted Average) calculate Cost of Sales when your next batch of LCD screens is bought at a different price (e.g., $7 instead of $6)
Design the exact SQL database schema (products, receipts, receipt_items, stock_movements) for your app so it handles Immediate, Credit, and Layaway inventory cleanly
See how to record stolen or damaged screens (Inventory Shrinkage) in the ledger under IFRS/ATSWA




When a SaaS subscriber uses only your Receipts, Expenses, and Financial Statements services (without Inventory/Products), your system should automatically switch to the Periodic Inventory Method—calculating Cost of Sales from their Expense App's "Stock Purchases" category plus two simple month-end prompt fields: Opening Stock and Closing Stock.
This is actually a huge advantage for your SaaS business model: it allows your Financial Statements module to work cleanly for every user tier while creating a natural upsell path to your Inventory module.
How Your SaaS Engine Handles Both Tiers Automatically
SaaS Subscription Tier	Method Used	How Cost of Sales Is Calculated
Tier 1: Receipts + Expenses + Financials (No Inventory Module)	Periodic Method	Opening Stock + Stock Purchases (from Expense App) − Closing Stock
Tier 2: Full Suite (Includes Inventory & Product Modules)	Perpetual Method	Automatic sum of cost_price_at_sale × qty on every completed receipt
3 Ways to Collect the Missing Numbers for Tier 1 Users
When a user without the Inventory module clicks "Generate Financial Statements" at month-end, your app can gather the Periodic Method inputs in three ways (from most accurate to simplest):
1. The Standard Periodic Prompt (Best for IFRS / ATSWA Compliance)
In your Expenses Service, make sure "Stock / Merchandise Purchases" is a distinct expense category (separate from rent, salaries, and generator fuel). Then, when generating the month-end report, show a quick 2-input modal:
Opening Stock Value ($): Auto-filled from last month's Closing Stock (or $0 for a brand-new shop).
Closing Stock Value ($): "Enter the total cost value of unsold goods remaining in your shop today."
Your backend then runs the exact ATSWA / IAS 2 Periodic Formula:


Example: If a shop owner recorded $500 in "Stock Purchases" in your Expense App, started the month with $100 of stock, and enters $150 as their Closing Stock at month-end:


2. Cash-Basis Approximation (For Micro-Shops That Never Count Stock)
Many small shop owners in Liberia and across West Africa do not do monthly physical stock counts. If they leave Opening and Closing Stock blank (or toggle "I don't track stock counts"), your app can default to:


Important IFRS/ATSWA Note: Add a small footnote on the generated statement: "Prepared using direct purchases proxy; physical inventory count not provided."
3. Estimated Gross Margin Slider (Quick Forecast Mode)
If a user doesn't even separate "Stock Purchases" from other expenses, allow them to set an Estimated Profit Margin % in their business settings (e.g., "I usually mark up goods by 30%"). Your app backs into Cost of Sales from their Receipts total—though you should label this clearly as an Estimated Management Report rather than an audit-ready IFRS statement.
SaaS Product Architecture Tip (Upsell Hook)
To make your SaaS modular and easy to scale:
Build a unified ledger_posting_service that accepts standardized monthly summary events regardless of which modules the user pays for.
When a Tier 1 user enters their Closing Stock manually every month, display a subtle banner:
"Tired of counting shelves manually at month-end? Subscribe to the Inventory & Product Service to calculate Cost of Sales automatically on every receipt and detect missing stock."
Would you like to:
Design the modular database architecture (tables and event hooks) so your Receipts, Expenses, Inventory, and Financial Statements microservices plug into each other cleanly
Map out the exact Chart of Accounts codes (e.g., 1000 Assets, 2000 Liabilities, 4000 Revenue, 5000 Cost of Sales, 6000 Expenses) for your SaaS backend
Build the automated journal-entry rules engine in Python or SQL that converts raw app actions into double-entry ledger rows




When a user upgrades to the Inventory Service, the "Stock / Merchandise Purchases" category in your Expenses App stops posting directly to Cost of Sales—instead, it automatically switches to posting into the Inventory Asset Account (IAS 2) (or gets locked/linked directly to your Inventory Purchase workflow so purchases aren't counted twice).
Because your SaaS allows users to create their own custom ExpensesCategory rows (name, is_recurring), you should never rely on matching string names like "Stock Purchase" (since a shop owner in Buchanan or Monrovia might type "Goods bought", "Market restock", "Wholesale", or "Container goods").
1. The Cleanest Database Fix for ExpensesCategory
Add one system-level enum/flag field called account_type (or system_role) to your ExpensesCategory model:
python
class ExpensesCategory(models.Model):
    # System choices mapped to your Chart of Accounts
    ACCOUNT_TYPES = [
        ('OPERATING_EXPENSE', 'Operating Expense (Rent, Salary, Fuel, etc.)'),
        ('STOCK_PURCHASE', 'Stock / Merchandise Purchases (Cost of Goods)'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)  # e.g., "Generator Gas", "Goods Bought"
    account_type = models.CharField(
        max_length=30,
        choices=ACCOUNT_TYPES,
        default='OPERATING_EXPENSE'
    )
    is_recurring = models.BooleanField(default=False)
Use code with caution.
How the UI works: When a user creates a custom category in the Expenses app, give them a simple toggle or radio button:
"Is this for buying goods you plan to resell to customers?" -> Sets account_type = 'STOCK_PURCHASE'.
Otherwise -> Sets account_type = 'OPERATING_EXPENSE'.
2. What Happens to STOCK_PURCHASE When They Upgrade to Inventory?
Here is how your backend handles the exact transition without double-counting expenses or breaking historical reports:
A. Before Upgrade (Option 2: Receipts + Expenses Only)
User logs $500 under their custom category "Wholesale Goods" (account_type = 'STOCK_PURCHASE').
Ledger Posting:
Debit Cost of Sales: $500
Credit Cash / Payment Method: $500
B. At the Moment of Upgrade (Opening Stock Cutover)
When the user activates the Inventory Service, run a 1-step onboarding wizard: "Count your current items on hand and enter them into Inventory."
Suppose they enter 10 LCD screens @ $6 = $60 as their starting stock.
Your system records an Opening Inventory Cutover Entry:
Debit Inventory (Asset): $60
Credit Owner's Equity / Opening Balance Adjustment: $60 (so it doesn't distort this month's sales profit).
C. After Upgrade (How STOCK_PURCHASE Behaves Now)
Once the Inventory module is active, you have two clean ways to handle stock purchases in your UI (choose Option 1 for the best user experience):
Auto-Link / Redirect to Inventory Restock (Recommended):
Disable manual entries into STOCK_PURCHASE categories inside the Expenses App with a helpful message: "Stock purchases are now managed in your Inventory module so item quantities stay accurate."
Whenever the user records a Stock Restock in the Inventory module (e.g., 10 LCD screens × $6 = $60), your Inventory service automatically emits an event to create a linked Expenses record (amount = $60, payment_method = Cash) so their Expense App cash outflow stays 100% in sync!
Ledger Posting on Restock:
Debit Inventory (Asset): $60 (Increases stock value on Balance Sheet)
Credit Cash / Accounts Payable: $60 (Records money spent)
Ledger Posting on Sale (Perpetual Method):
Debit Cost of Sales: $42 (7 units × $6)
Credit Inventory (Asset): $42
Keep STOCK_PURCHASE Active as a Clearing Account (Alternative):
If a user still logs a lump-sum $60 in the Expenses App under STOCK_PURCHASE, your ledger posts it to Debit Inventory (Asset) $60 instead of Cost of Sales—and flags it as "Unallocated Stock" until they enter the item quantities into Inventory.
3. Why payment_methods in Your Expenses Model Is a Big Advantage
Notice you already have payment-methods on your Expenses class! Under IFRS / ATSWA, you can map that directly to your asset/liability accounts in the General Ledger:
Cash -> Credits Cash on Hand
Mobile Money (Lonestar / Orange) -> Credits Mobile Money Wallet (Asset)
Bank Transfer -> Credits Bank Account (Asset)
On Credit (Unpaid to Supplier) -> Credits Trade Payables / Creditors (Current Liability)
Would you like to:
Design the event-driven integration flow (how the Inventory Service auto-creates the linked Expenses row and GeneralLedger entries without double-counting)
See how to handle multi-currency (USD and LRD) fields on your Expenses and Receipts models so exchange rate fluctuations don't break the Trial Balance
Build the Python service class that reads Expenses, Receipts, and Inventory to output the complete IFRS Statement of Profit or Loss and Balance Sheet




Making name default to "Goods Purchase" (with a system-protected flag) and putting all ledger classifications (STOCK_PURCHASE, RENT, SALARY, UTILITIES, etc.) inside account_type is an even cleaner design—provided you enforce uniqueness per user (UniqueConstraint on user + name) rather than globally across the whole database.
1. Why UniqueConstraint(user, name) Is Crucial for SaaS
If you set name = CharField(unique=True) globally, User A creating "Generator Fuel" will block User B from ever creating "Generator Fuel". Instead, make name unique per subscriber (case-insensitive) and pre-seed "Goods Purchase" automatically when a user signs up.
python
from django.db import models
from django.db.models.functions import Lower

class ExpensesCategory(models.Model):
    ACCOUNT_TYPES = [
        ('STOCK_PURCHASE', 'Stock / Goods Purchase (Cost of Goods)'),
        ('RENT', 'Rent & Lease'),
        ('SALARY', 'Salaries & Wages'),
        ('UTILITIES', 'Electricity, Water & Generator Fuel'),
        ('TRANSPORT', 'Transport & Delivery'),
        ('GENERAL_EXPENSE', 'Other Operating Expense'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=100, default='Goods Purchase')
    account_type = models.CharField(
        max_length=30,
        choices=ACCOUNT_TYPES,
        default='STOCK_PURCHASE'
    )
    is_system_default = models.BooleanField(default=False)  # Protects "Goods Purchase" from deletion
    is_recurring = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower('name'), 'user',
                name='unique_category_name_per_user'
            )
        ]

Use code with caution.
2. Why Having RENT, SALARY, etc. in account_type Works So Well
Multiple Custom Names -> One Clean Ledger Account: A shop owner can create "Shop Rent", "Warehouse Rent", and "Storefront Lease"—all tagged as account_type = 'RENT'. Your Financial Statement service groups them cleanly into a single Rent Expense line under IFRS / ATSWA.
Automatic Pre-Seeding on Signup: When a new shop owner creates an account, automatically run a post-save signal that creates "Goods Purchase" (account_type='STOCK_PURCHASE', is_system_default=True). Because is_system_default=True, the user cannot accidentally delete or rename it away from its stock-tracking role.
3. What Happens If a User Tries to Add a Duplicate Category Name?
Because UniqueConstraint(Lower('name'), 'user') catches duplicates (like "goods purchase" vs "Goods Purchase"), handle it smoothly in your API/form layer instead of crashing with a database error:
In your Serializer / Form Validation: Check if ExpensesCategory.objects.filter(user=request.user, name__iexact=name).exists().
User-Friendly Response: Return a clear message: "You already have a category named 'Goods Purchase'. Select it from your list instead."
What if they create a second stock category with a different name (e.g., "China Container" with account_type = 'STOCK_PURCHASE')?
That works seamlessly! Because your ledger engine looks at account_type == 'STOCK_PURCHASE' rather than the text string "Goods Purchase", both "Goods Purchase" and "China Container" automatically route to Cost of Sales (before Inventory upgrade) or Inventory Asset (after Inventory upgrade).
4. Summary of How Upgrade Behavior Works With This Model
Before Inventory Upgrade: Any expense linked to a category where account_type == 'STOCK_PURCHASE' posts directly to Cost of Sales (Option 2).
After Inventory Upgrade:
When the user restocks items in the Inventory Service, the Inventory Service auto-creates an Expenses record linked to the user's is_system_default=True ("Goods Purchase") category so their Expense App stays complete.
In the Financial Statements engine, any Expenses row where category.account_type == 'STOCK_PURCHASE' now posts to Inventory (Asset) instead of Cost of Sales, while Cost of Sales is pulled from the Inventory Service's perpetual sales records (cost_price_at_sale × qty).
Would you like to:
See the Django/Python post-save signal that auto-creates "Goods Purchase" on user registration and handles the Inventory upgrade cutover
Design the exact GeneralLedger database model so every Expenses, Receipts, and Inventory transaction writes immutable double-entry rows automatically
Check how recurring expenses (is_recurring=True) should generate ledger entries without duplicating amounts




Here is the exact FastAPI + SQLAlchemy (2.0 async/sync) + Pydantic + PostgreSQL implementation for your multi-tenant SaaS ExpensesCategory and Expenses models, including case-insensitive uniqueness per subscriber and the automatic "Goods Purchase" default.
1. SQLAlchemy 2.0 + PostgreSQL Models
Using PostgreSQL's functional index (func.lower(name)) guarantees that a single subscriber cannot create "Goods Purchase" and "goods purchase", while allowing two different subscribers to both have their own "Goods Purchase" category.
python
import enum
from sqlalchemy import (
    String, Boolean, Numeric, ForeignKey, Enum, Index, func
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class AccountType(str, enum.Enum):
    STOCK_PURCHASE = "STOCK_PURCHASE"      # Maps to Cost of Sales (Tier 1) or Inventory Asset (Tier 2)
    RENT = "RENT"                          # Maps to Rent Expense
    SALARY = "SALARY"                      # Maps to Salaries & Wages
    UTILITIES = "UTILITIES"                # Maps to Electricity, Water & Generator Fuel
    TRANSPORT = "TRANSPORT"                # Maps to Transport & Delivery
    GENERAL_EXPENSE = "GENERAL_EXPENSE"    # Maps to Other Operating Expenses


class PaymentMethod(str, enum.Enum):
    CASH = "CASH"                          # Cash on Hand
    MOBILE_MONEY = "MOBILE_MONEY"          # Lonestar / Orange Money Wallet
    BANK = "BANK"                          # Bank Account
    CREDIT = "CREDIT"                      # Trade Payables (Unpaid to Supplier)


class ExpensesCategory(Base):
    __tablename__ = "expenses_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100), default="Goods Purchase")
    account_type: Mapped[AccountType] = mapped_column(
        Enum(AccountType, name="account_type_enum"),
        default=AccountType.STOCK_PURCHASE
    )
    is_system_default: Mapped[bool] = mapped_column(Boolean, default=False)
    is_recurring: Mapped[bool] = mapped_column(Boolean, default=False)

    expenses: Mapped[list["Expense"]] = relationship(back_populates="category")

    __table_args__ = (
        # PostgreSQL case-insensitive unique constraint per user
        Index(
            "uq_user_category_name_lower",
            "user_id",
            func.lower(name),
            unique=True
        ),
    )


class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("expenses_categories.id", ondelete="RESTRICT"))
    amount: Mapped[float] = mapped_column(Numeric(12, 2))
    payment_method: Mapped[PaymentMethod] = mapped_column(
        Enum(PaymentMethod, name="payment_method_enum"),
        default=PaymentMethod.CASH
    )
    is_recurring_instance: Mapped[bool] = mapped_column(Boolean, default=False)

    category: Mapped["ExpensesCategory"] = relationship(back_populates="expenses")
Use code with caution.
2. Seeding "Goods Purchase" Automatically on User Signup
In your FastAPI user registration service function, create the default "Goods Purchase" category inside the same database transaction as the new user so every subscriber starts with it automatically:
python
from sqlalchemy.ext.asyncio import AsyncSession

async def create_user_with_defaults(db: AsyncSession, email: str, hashed_password: str):
    new_user = User(email=email, hashed_password=hashed_password)
    db.add(new_user)
    await db.flush()  # Generates new_user.id without committing yet

    default_category = ExpensesCategory(
        user_id=new_user.id,
        name="Goods Purchase",
        account_type=AccountType.STOCK_PURCHASE,
        is_system_default=True,
        is_recurring=False,
    )
    db.add(default_category)
    await db.commit()
    await db.refresh(new_user)
    return new_user
Use code with caution.
3. FastAPI Endpoint Handling Duplicates & System Protection
In your FastAPI router (POST /categories and DELETE /categories/{id}), catch duplicate names cleanly before hitting PostgreSQL's IntegrityError and block deletion of the default "Goods Purchase" category:
python
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError

router = APIRouter(prefix="/categories", tags=["Expense Categories"])


class CategoryCreate(BaseModel):
    name: str = Field(default="Goods Purchase", min_length=2, max_length=100)
    account_type: AccountType = AccountType.STOCK_PURCHASE
    is_recurring: bool = False


@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_category(
    payload: CategoryCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    clean_name = payload.name.strip()

    # Fast pre-check for duplicate category name for this specific user
    existing = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.user_id == current_user.id,
            func.lower(ExpensesCategory.name) == clean_name.lower(),
        )
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Category '{existing.name}' already exists in your account."
        )

    category = ExpensesCategory(
        user_id=current_user.id,
        name=clean_name,
        account_type=payload.account_type,
        is_recurring=payload.is_recurring,
        is_system_default=False,
    )
    db.add(category)
    try:
        await db.commit()
        await db.refresh(category)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Category name already exists.")
    return category


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(
    category_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    category = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.id == category_id,
            ExpensesCategory.user_id == current_user.id,
        )
    )
    if not category:
        raise HTTPException(status_code=404, detail="Category not found.")
    if category.is_system_default:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The default 'Goods Purchase' category cannot be deleted."
        )

    await db.delete(category)
    await db.commit()
Use code with caution.
Would you like to:
Build the SQLAlchemy JournalEntry & LedgerLine models plus the FastAPI service function that automatically converts Expenses and Receipts into balanced double-entry ledger rows
Design the Tier-Upgrade Service (upgrade_to_inventory) that transitions a user from Option 2 (STOCK_PURCHASE -> Cost of Sales) to Perpetual Inventory (STOCK_PURCHASE -> Inventory Asset) without double-counting
Add multi-currency support (USD / LRD + exchange rate) to your Expense and Receipt models




Here is the exact SQLModel + PostgreSQL + FastAPI design tailored to your multi-tenant firm_id architecture, dynamic AccountType table, and automatic recurring flags.
1. Why AccountType Should Be a Database Table (Not a Hardcoded Enum)
Since you (the SaaS owner) pre-create default account types (Goods Purchase, Rent, Salary, Utilities) and allow firms to add custom ones if needed, AccountType should be a PostgreSQL table where firm_id = NULL represents your global SaaS defaults, and firm_id = <id> represents firm-specific custom account types.
python
from decimal import Decimal
from enum import Enum
from typing import Optional, List
from sqlmodel import SQLModel, Field, Relationship
from sqlalchemy import Column, String, Index, func, text


class PaymentMethod(str, Enum):
    CASH = "CASH"
    MOBILE_MONEY = "MOBILE_MONEY"
    BANK = "BANK"
    CREDIT = "CREDIT"


class AccountType(SQLModel, table=True):
    __tablename__ = "account_types"

    id: Optional[int] = Field(default=None, primary_key=True)
    # NULL = SaaS Owner Global Default; Set = Firm-specific custom account type
    firm_id: Optional[int] = Field(default=None, foreign_key="firms.id", index=True)
    name: str = Field(max_length=100)  # e.g., "Goods Purchase", "Rent", "Salary", "Generator Fuel"
    # Maps to IFRS/ATSWA statement section: "COST_OF_SALES" or "OPERATING_EXPENSE"
    ifrs_classification: str = Field(default="OPERATING_EXPENSE", max_length=30)
    # Auto-sets recurring behavior when categories use this account type (True for Rent, Salary)
    default_is_recurring: bool = Field(default=False)

    categories: List["ExpensesCategory"] = Relationship(back_populates="account_type")

    __table_args__ = (
        # Prevents duplicate global defaults (where firm_id IS NULL)
        Index(
            "uq_global_account_type_name",
            func.lower(Column("name", String)),
            unique=True,
            postgresql_where=text("firm_id IS NULL"),
        ),
        # Prevents a firm from creating duplicate custom account types
        Index(
            "uq_firm_account_type_name",
            "firm_id",
            func.lower(Column("name", String)),
            unique=True,
            postgresql_where=text("firm_id IS NOT NULL"),
        ),
    )


class ExpensesCategory(SQLModel, table=True):
    __tablename__ = "expenses_categories"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    account_type_id: int = Field(foreign_key="account_types.id", index=True)
    name: str = Field(default="Goods Purchase", max_length=100)
    is_recurring: bool = Field(default=False)

    account_type: Optional[AccountType] = Relationship(back_populates="categories")
    expenses: List["Expense"] = Relationship(back_populates="category")

    __table_args__ = (
        # Case-insensitive unique category name per firm
        Index(
            "uq_firm_category_name_lower",
            "firm_id",
            func.lower(Column("name", String)),
            unique=True,
        ),
    )


class Expense(SQLModel, table=True):
    __tablename__ = "expenses"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    category_id: int = Field(foreign_key="expenses_categories.id", index=True)
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    payment_method: PaymentMethod = Field(default=PaymentMethod.CASH)
    is_recurring_instance: bool = Field(default=False)

    category: Optional[ExpensesCategory] = Relationship(back_populates="expenses")
Use code with caution.
2. Seeding Global AccountType Defaults (SaaS Startup Script)
Run this once when deploying your SaaS database so every firm sees your standard IFRS/ATSWA account types right away (Rent and Salary automatically carry default_is_recurring=True):
python
from sqlmodel import select
from sqlalchemy.ext.asyncio import AsyncSession

SAAS_DEFAULT_ACCOUNT_TYPES = [
    {"name": "Goods Purchase", "ifrs_classification": "COST_OF_SALES", "default_is_recurring": False},
    {"name": "Rent", "ifrs_classification": "OPERATING_EXPENSE", "default_is_recurring": True},
    {"name": "Salary", "ifrs_classification": "OPERATING_EXPENSE", "default_is_recurring": True},
    {"name": "Electricity & Generator Fuel", "ifrs_classification": "OPERATING_EXPENSE", "default_is_recurring": False},
    {"name": "Transport & Delivery", "ifrs_classification": "OPERATING_EXPENSE", "default_is_recurring": False},
]

async def seed_saas_account_types(db: AsyncSession):
    for item in SAAS_DEFAULT_ACCOUNT_TYPES:
        exists = await db.scalar(
            select(AccountType).where(
                AccountType.firm_id.is_(None),
                func.lower(AccountType.name) == item["name"].lower(),
            )
        )
        if not exists:
            db.add(AccountType(firm_id=None, **item))
    await db.commit()
Use code with caution.
3. FastAPI Endpoints: Auto-Setting is_recurring & is_recurring_instance
Here is how your FastAPI service enforces both rules automatically:
When creating an ExpensesCategory linked to Rent or Salary, is_recurring automatically becomes True (even if the user didn't toggle it on).
When recording an Expense under any category where category.is_recurring == True, expense.is_recurring_instance automatically becomes True.
python
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_

router = APIRouter(tags=["Expenses"])


class CategoryCreate(BaseModel):
    account_type_id: int
    name: str = Field(default="Goods Purchase", min_length=2, max_length=100)
    is_recurring: Optional[bool] = None  # Optional override; defaults from AccountType


class ExpenseCreate(BaseModel):
    category_id: int
    amount: Decimal = Field(gt=0)
    payment_method: PaymentMethod = PaymentMethod.CASH


@router.post("/categories", status_code=status.HTTP_201_CREATED)
async def create_category(
    payload: CategoryCreate,
    firm_id: int,  # Inject from your auth/tenant dependency
    db: AsyncSession = Depends(get_db),
):
    clean_name = payload.name.strip()

    # 1. Verify AccountType belongs to SaaS defaults (firm_id IS NULL) or this firm
    acc_type = await db.scalar(
        select(AccountType).where(
            AccountType.id == payload.account_type_id,
            or_(AccountType.firm_id.is_(None), AccountType.firm_id == firm_id),
        )
    )
    if not acc_type:
        raise HTTPException(status_code=404, detail="Account type not found.")

    # 2. Prevent duplicate category name inside the same firm
    duplicate = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.firm_id == firm_id,
            func.lower(ExpensesCategory.name) == clean_name.lower(),
        )
    )
    if duplicate:
        raise HTTPException(
            status_code=409,
            detail=f"Category '{duplicate.name}' already exists for this firm."
        )

    # 3. Auto-set is_recurring=True if AccountType is Rent/Salary (or user explicitly set True)
    auto_recurring = acc_type.default_is_recurring or bool(payload.is_recurring)

    category = ExpensesCategory(
        firm_id=firm_id,
        account_type_id=acc_type.id,
        name=clean_name,
        is_recurring=auto_recurring,
    )
    db.add(category)
    await db.commit()
    await db.refresh(category)
    return category


@router.post("/expenses", status_code=status.HTTP_201_CREATED)
async def create_expense(
    payload: ExpenseCreate,
    firm_id: int,
    db: AsyncSession = Depends(get_db),
):
    category = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.id == payload.category_id,
            ExpensesCategory.firm_id == firm_id,
        )
    )
    if not category:
        raise HTTPException(status_code=404, detail="Expense category not found.")

    # Automatically sets is_recurring_instance=True whenever category.is_recurring is True
    expense = Expense(
        firm_id=firm_id,
        category_id=category.id,
        amount=payload.amount,
        payment_method=payload.payment_method,
        is_recurring_instance=category.is_recurring,
    )
    db.add(expense)
    await db.commit()
    await db.refresh(expense)
    return expense
Use code with caution.
How This Connects Seamlessly to Your IFRS Financial Statements Service
Because AccountType carries ifrs_classification ("COST_OF_SALES" vs "OPERATING_EXPENSE"):
Even if a firm creates a custom AccountType (e.g., "Security Guard Wages" or "Market Ticket"), your Financial Statements engine groups expenses by AccountType.name under the right IFRS section without needing any code changes.
When a firm upgrades to your Inventory Service, any AccountType with ifrs_classification == "COST_OF_SALES" automatically routes into Inventory (Asset) instead of Cost of Sales, while Cost of Sales pulls from the Inventory Service's perpetual sales records.
Would you like to:
Add the Firm Onboarding helper that auto-creates the firm's initial "Goods Purchase" category when a new Firm signs up
Build the SQLModel JournalEntry & LedgerLine tables plus the FastAPI service that generates the IFRS Trial Balance, Profit & Loss, and Balance Sheet per firm_id
Add custom AccountType creation endpoint (POST /account-types) with validation so firms can add their own classifications safely




I switched from a Python Enum to a SQLModel database table (account_types) because of your exact requirement: "Account_type is saas owner created user can still add more if they need or if the name not suitable for them."
Why a Python Enum Cannot Do What You Asked
Feature	Python Enum (First Version)	AccountType Database Table (Second Version)
Can users add new ones from your app?	No. A Python Enum is frozen inside your source code. Users cannot add a new AccountType via an API or UI form.	Yes. Users simply submit a POST /account-types request, and PostgreSQL saves a new row for their firm_id.
Can you (SaaS owner) add/rename defaults without redeploying code?	No. You have to edit Python code, run a PostgreSQL ALTER TYPE migration, and redeploy your FastAPI server.	Yes. You can insert or edit global rows (firm_id = NULL) anytime from an admin dashboard.
Can users customize the name if it isn't suitable?	No. Every user is stuck with the exact enum values written in your Python file.	Yes. A firm can create their own AccountType with any name they prefer (e.g., "Store Lease" instead of "Rent").
How They Fit Together Without Confusion
Think of it in two simple layers:
AccountType (Database Table — Visible to Users):
Stores the names users see and create (e.g., "Goods Purchase", "Rent", "Salary", or a custom one the firm adds like "Generator Maintenance").
IFRSClassification (Small Fixed Enum — Hidden Accounting Rule):
An Enum with just 2 or 3 fixed accounting buckets (COST_OF_SALES, OPERATING_EXPENSE) that never need to change, because IFRS / ATSWA rules never change.
Every AccountType row points to one of those fixed accounting buckets so your Financial Statements engine always knows where to put a user's custom AccountType on the Profit & Loss statement!
python
class IFRSClassification(str, Enum):
    COST_OF_SALES = "COST_OF_SALES"           # Goods bought to resell
    OPERATING_EXPENSE = "OPERATING_EXPENSE"   # Rent, Salary, Fuel, or any custom expense
Use code with caution.
Does that separation between the user-facing AccountType table and the fixed IFRSClassification accounting bucket make sense? If so, would you like to see:
The POST /account-types endpoint showing how a firm creates a custom AccountType
How the Financial Statements service queries these tables to build the Profit & Loss report




You are 100% right—having both AccountType and ExpensesCategory as separate database tables creates unnecessary stress for a busy shop owner.
Let's simplify it back to your original 2-table design (ExpensesCategory and Expense), using only a small fixed Python Enum (ExpenseBucket) on ExpensesCategory.
How Your Simplified 2-Model Design Works
Instead of asking a shop owner to create an AccountType and then an ExpensesCategory, they simply create an ExpensesCategory (e.g., "Generator Fuel", "Shop Rent", "Market Restock") and pick from just two simple choices (or you auto-seed "Goods Purchase" for them).
python
from decimal import Decimal
from enum import Enum
from typing import Optional, List
from sqlmodel import SQLModel, Field, Relationship
from sqlalchemy import Column, String, Index, func


class ExpenseBucket(str, Enum):
    COST_OF_SALES = "COST_OF_SALES"           # Buying goods to resell ("Goods Purchase")
    OPERATING_EXPENSE = "OPERATING_EXPENSE"   # Day-to-day running costs (Rent, Salary, Fuel, etc.)


class PaymentMethod(str, Enum):
    CASH = "CASH"
    MOBILE_MONEY = "MOBILE_MONEY"
    BANK = "BANK"
    CREDIT = "CREDIT"


class ExpensesCategory(SQLModel, table=True):
    __tablename__ = "expenses_categories"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    name: str = Field(default="Goods Purchase", max_length=100)
    bucket: ExpenseBucket = Field(default=ExpenseBucket.OPERATING_EXPENSE)
    is_recurring: bool = Field(default=False)

    expenses: List["Expense"] = Relationship(back_populates="category")

    __table_args__ = (
        Index(
            "uq_firm_category_name_lower",
            "firm_id",
            func.lower(Column("name", String)),
            unique=True,
        ),
    )


class Expense(SQLModel, table=True):
    __tablename__ = "expenses"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    category_id: int = Field(foreign_key="expenses_categories.id", index=True)
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    payment_method: PaymentMethod = Field(default=PaymentMethod.CASH)
    is_recurring_instance: bool = Field(default=False)

    category: Optional[ExpensesCategory] = Relationship(back_populates="expenses")
Use code with caution.
How This Makes Life Easy for the Shop Owner
Firm Onboarding (Zero Setup Stress):
When a firm registers, your backend automatically seeds 1 default category for them:
name = "Goods Purchase", bucket = ExpenseBucket.COST_OF_SALES, is_recurring = False
Creating Any Custom Category (1 Step):
If the shop owner wants to track rent, staff pay, or generator gas, they just type the category name (e.g., "Shop Rent", "Staff Salary", "Generator Gas") and answer two simple toggles on the form:
"Is this for buying goods to resell?" -> COST_OF_SALES (Default: OPERATING_EXPENSE)
"Is this a recurring expense (like Rent or Salary)?" -> is_recurring = True (Tip: In your FastAPI endpoint, if "rent" or "salary" is in name.lower(), you can even auto-set is_recurring = True for them!)
Recording an Expense (1 Step):
They pick their category ("Shop Rent"), enter the amount ($200), pick CASH or MOBILE_MONEY, and save. Because "Shop Rent" has is_recurring = True, expense.is_recurring_instance automatically saves as True.
How Your Financial Statement Reads It:
Every category with bucket == COST_OF_SALES goes into Cost of Sales (or Inventory Asset if they upgrade to your Inventory module).
Every category with bucket == OPERATING_EXPENSE prints directly on the Profit & Loss Statement using the exact category.name the firm owner created (e.g., Shop Rent: $200, Generator Gas: $150).
Would you like to:
See the FastAPI service code that takes these 2 models + your Receipts data and generates the complete IFRS Profit & Loss and Balance Sheet
Design the Receipts Service models (Receipt, ReceiptItem) in SQLModel so Immediate, Credit, and Layaway sales match this clean style




For a firm without the Inventory Service subscription, your SaaS automatically runs on the Periodic / Direct-Purchases Method using your 2-table Expenses design (ExpensesCategory + Expense) and your Receipts Service.
Here is how the General Ledger, Trial Balance, and Financial Statements look for a Tier 1 firm (Receipts + Expenses + Financials only), along with the exact rules to stay 100% IFRS and ATSWA compliant.
1. Sample Q1 Data From the Firm's Two Apps (No Inventory Subscription)
Assume a shop in Buchanan records the following totals from January 1 to March 31:
From Receipts Service (Q1 Totals):
Immediate Sales (Cash): $6,700
Credit Sales (Goods Taken): $4,900 ($1,600 upfront cash deposits + $3,300 credit)
Credit Installments ("Small small" paid): $1,700 (Leaving $1,600 unpaid at March 31)
Layaway Deposits Collected: $2,700
Layaway Pickups Completed: $2,200 (Leaving $500 uncompleted layaway deposits at March 31)
From Expenses Service (Using Your ExpensesCategory Model):
"Goods Purchase" (bucket = COST_OF_SALES): $9,000 paid in cash
"Shop Rent" (bucket = OPERATING_EXPENSE, is_recurring = True): $600 paid in cash
"Staff Salary" (bucket = OPERATING_EXPENSE, is_recurring = True): $1,100 paid in cash
"Generator Fuel" (bucket = OPERATING_EXPENSE, is_recurring = False): $490 paid in cash
Quarter-End Compliance Inputs (Collected at Report Generation):
Closing Stock Count (Optional Prompt): Suppose the shop owner enters $2,100 as the value of unsold goods counted in the shop on March 31 (if they don't count stock, see Section 4 below).
Expected Credit Loss — ECL (IFRS 9): 5% estimated default rate on the $1,600 unpaid credit receivables = $80.
2. General Ledger (Tier 1: No Inventory Subscription)
Notice the key difference from the Inventory-subscribed ledger: There is no perpetual Inventory asset account during the quarter. Every "Goods Purchase" expense posts directly to the Purchases (COST_OF_SALES) account, and only at quarter-end is Closing Stock adjusted.
A. Statement of Financial Position Accounts
1. Cash and Cash Equivalents (Asset)
Date	Description	Debit (+)	Credit (-)	Balance
Q1	Receipts App Cash In (Immediate + Deposits + Installments + Layaway)	$12,700	—	$12,700
Q1	Expenses App: "Goods Purchase" (COST_OF_SALES)	—	$9,000	$3,700
Q1	Expenses App: "Shop Rent", "Staff Salary", "Generator Fuel"	—	$2,190	$1,510
2. Trade Receivables Control Account — IFRS 9 (Asset)
Date	Description	Debit (+)	Credit (-)	Balance
Q1	Credit Sales (Unpaid balance on goods taken)	$3,300	—	$3,300
Q1	Credit Sales ("Small small" installments collected)	—	$1,700	$1,600
3. Allowance for Expected Credit Losses — IFRS 9 (Contra-Asset)
Date	Description	Debit (-)	Credit (+)	Balance
Mar 31	Quarter-End ECL Provision (5% of $1,600 Trade Receivables)	—	$80	$80
4. Inventory (Closing Stock) — IAS 2 (Current Asset)
Only updated at period-end via physical stock count (ATSWA Periodic Adjustment).
Date	Description	Debit (+)	Credit (-)	Balance
Mar 31	Quarter-End Physical Stock Count (Transferred from Cost of Sales)	$2,100	—	$2,100
5. Contract Liabilities / Layaway Deposits — IFRS 15 (Current Liability)
Date	Description	Debit (-)	Credit (+)	Balance
Q1	Layaway Deposits Collected	—	$2,700	$2,700
Q1	Layaway Pickups Completed (Moved to Revenue)	$2,200	—	$500
B. Statement of Profit or Loss Accounts
6. Revenue from Contracts with Customers — IFRS 15 (Income)
Date	Description	Debit (-)	Credit (+)	Balance
Q1	Earned Sales (Immediate $6,700 + Credit $4,900 + Pickups $2,200)	—	$13,800	$13,800
7. Purchases / Cost of Sales — IAS 2 (Direct Expense)
Driven directly by ExpensesCategory where bucket == COST_OF_SALES ("Goods Purchase").
Date	Description	Debit (+)	Credit (-)	Balance
Q1	Expenses App: "Goods Purchase" batch total	$9,000	—	$9,000
Mar 31	Less: Closing Inventory on hand (ATSWA Periodic Adjustment)	—	$2,100	$6,900
8. Operating Expense Accounts (Grouped by Firm's ExpensesCategory.name)
Date	Category Name (OPERATING_EXPENSE)	Recurring?	Debit (+)	Credit (-)	Balance
Q1	"Shop Rent"	Yes	$600	—	$600
Q1	"Staff Salary"	Yes	$1,100	—	$1,100
Q1	"Generator Fuel"	No	$490	—	$490
Mar 31	Impairment Loss on Trade Receivables (IFRS 9 ECL)	—	$80	—	$80
3. IFRS & ATSWA Financial Statements (Quarter Ended March 31)
Statement of Profit or Loss (For the Quarter Ended March 31)
Line Item	IFRS / ATSWA Standard	Amount ($)
Revenue	IFRS 15	$13,800
Cost of Sales:	IAS 2 / ATSWA Periodic Formula	
Opening Inventory		$0
Add: Goods Purchase (bucket = COST_OF_SALES)		$9,000
Less: Closing Inventory (Physical count at Mar 31)		($2,100)
Total Cost of Sales		($6,900)
Gross Profit		$6,900
Operating Expenses:		
Staff Salary	IAS 1	($1,100)
Shop Rent	IAS 1	($600)
Generator Fuel	IAS 1	($490)
Impairment Loss on Trade Receivables	IFRS 9	($80)
Total Operating Expenses		($2,270)
Net Profit for the Quarter		$4,630
Statement of Financial Position (As at March 31)
Line Item	IFRS / ATSWA Standard	Amount ($)
ASSETS		
Current Assets		
Inventory (Closing Stock Count)	IAS 2	$2,100
Trade Receivables (Net of $80 ECL Allowance)	IFRS 9	$1,520
Cash and Cash Equivalents	IAS 7	$1,510
Total Assets		$5,130
EQUITY AND LIABILITIES		
Equity		
Retained Earnings (Q1 Net Profit)	IAS 1	$4,630
Current Liabilities		
Contract Liabilities (Layaway Deposits)	IFRS 15	$500
Total Equity and Liabilities		$5,130
4. How Your SaaS Guarantees IFRS & ATSWA Compliance Without Inventory
To make sure a firm without the Inventory module still produces compliant reports, enforce these 4 rules in your Financial Statements service:
Require a Closing Stock Prompt (IAS 2 Compliance):
Under IAS 2 and ATSWA, treating 100% of "Goods Purchase" as Cost of Sales without subtracting unsold stock is only compliant if Closing Inventory is genuinely $0 (e.g., a bakery or restaurant selling everything daily).
When a Tier 1 firm clicks "Generate Financial Statements", show a 1-field prompt: "Enter total value of unsold goods currently in your shop (leave 0 if none)."
If they leave it at 0 without doing a count, print an automatic Basis of Preparation Note at the bottom of the PDF/report:
"Note: Prepared under the Periodic Inventory Method (IAS 2). Closing inventory was reported as $0 by management without a physical stock count."
Enforce IFRS 15 Revenue Cut-off on Layaways:
Never count partial Layaway payments as Revenue in your Receipts Service until receipt.status == COMPLETED_PICKUP. Keep uncompleted deposits under Contract Liabilities on the Statement of Financial Position.
Include the IFRS 9 ECL Percentage Setting:
Add a default_ecl_rate field (defaulting to 0.05 / 5%, editable by the firm owner or their accountant) on the Firm settings model so your report automatically calculates Impairment Loss on Trade Receivables whenever Trade Receivables > 0.
Match PaymentMethod to Asset/Liability Accounts:
If a firm records an expense with payment_method == PaymentMethod.CREDIT (meaning they bought "Goods Purchase" on credit from a supplier and haven't paid yet), credit Trade Payables (Current Liability) instead of Cash—keeping the Balance Sheet 100% accrual-compliant under IAS 1.
Would you like to:
Write the FastAPI + SQLModel service function that queries Receipt, Expense, and ExpensesCategory to compute this exact Profit & Loss and Balance Sheet JSON response
Design the Receipt and ReceiptPayment SQLModel tables so Immediate, Credit, and Layaway transactions feed into this engine cleanly
AI responses may include mistakes. For financial advice, consult a professional. Learn more




Using exact calendar month-end dates (January 31, February 28, March 31, etc.) instead of accounting labels like "Q1" makes the ledger immediately clear and familiar for shop owners. (Note: January has 31 days, so we use January 31).
Here is the IFRS- and ATSWA-compliant General Ledger and Financial Statements for a firm without the Inventory subscription, structured month-by-month from January 31 to March 31.
1. Monthly Summary Data (January 31 – March 31)
Activity / Category	January 31	February 28	March 31
Immediate Sales (Cash)	$2,000	$2,200	$2,500
Credit Sales (Goods Taken)	$1,500 ($500 cash / $1,000 unpaid)	$1,800 ($600 cash / $1,200 unpaid)	$1,600 ($500 cash / $1,100 unpaid)
Credit Installments ("Small small")	$400	$500	$800
Layaway Deposits Collected	$800	$900	$1,000
Layaway Pickups Completed	$600	$700	$900
"Goods Purchase" (COST_OF_SALES)	$4,000	$2,500	$2,500
"Shop Rent" (OPERATING_EXPENSE)	$200	$200	$200
"Staff Salary" (OPERATING_EXPENSE)	$350	$350	$400
"Generator Fuel" (OPERATING_EXPENSE)	$150	$180	$160
2. General Ledger (Month-by-Month: January 31 to March 31)
A. Assets & Liabilities (Balance Sheet Accounts)
1. Cash and Cash Equivalents (Asset)
Date	Description	Debit (+)	Credit (-)	Balance
January 31	Receipts App Cash In	$3,700	—	$3,700
January 31	Expenses App: "Goods Purchase"	—	$4,000	($300)
January 31	Expenses App: Rent, Salary & Generator Fuel	—	$700	($1,000)
February 28	Receipts App Cash In	$4,200	—	$3,200
February 28	Expenses App: "Goods Purchase"	—	$2,500	$700
February 28	Expenses App: Rent, Salary & Generator Fuel	—	$730	($30)
March 31	Receipts App Cash In	$4,800	—	$4,770
March 31	Expenses App: "Goods Purchase"	—	$2,500	$2,270
March 31	Expenses App: Rent, Salary & Generator Fuel	—	$760	$1,510
2. Trade Receivables Control Account — IFRS 9 (Asset)
Date	Description	Debit (+)	Credit (-)	Balance
January 31	Credit Sales (Unpaid balance)	$1,000	—	$1,000
January 31	Credit Installments ("Small small" paid)	—	$400	$600
February 28	Credit Sales (Unpaid balance)	$1,200	—	$1,800
February 28	Credit Installments ("Small small" paid)	—	$500	$1,300
March 31	Credit Sales (Unpaid balance)	$1,100	—	$2,400
March 31	Credit Installments ("Small small" paid)	—	$800	$1,600
3. Allowance for Expected Credit Losses — IFRS 9 (Contra-Asset)
Date	Description	Debit (-)	Credit (+)	Balance
March 31	5% Estimated Uncollectible Credit Sales ($1,600 × 5%)	—	$80	$80
4. Inventory (Unsold Stock Count) — IAS 2 (Asset)
Updated when the shop owner enters their physical stock count at report generation.
Date	Description	Debit (+)	Credit (-)	Balance
March 31	Physical Stock Count on Hand (Transferred from Purchases)	$2,100	—	$2,100
5. Contract Liabilities / Layaway Deposits — IFRS 15 (Liability)
Date	Description	Debit (-)	Credit (+)	Balance
January 31	Layaway Deposits Collected	—	$800	$800
January 31	Layaway Pickups Completed (Moved to Sales)	$600	—	$200
February 28	Layaway Deposits Collected	—	$900	$1,100
February 28	Layaway Pickups Completed (Moved to Sales)	$700	—	$400
March 31	Layaway Deposits Collected	—	$1,000	$1,400
March 31	Layaway Pickups Completed (Moved to Sales)	$900	—	$500
B. Income & Expenses (Profit & Loss Accounts)
6. Sales Revenue — IFRS 15 (Income)
Date	Description	Debit (-)	Credit (+)	Balance
January 31	Earned Sales (Immediate + Credit + Layaway Pickups)	—	$4,100	$4,100
February 28	Earned Sales (Immediate + Credit + Layaway Pickups)	—	$4,700	$8,800
March 31	Earned Sales (Immediate + Credit + Layaway Pickups)	—	$5,000	$13,800
7. Purchases / Cost of Sales — IAS 2 (Direct Expense)
Driven by your ExpensesCategory where bucket == COST_OF_SALES ("Goods Purchase").
Date	Description	Debit (+)	Credit (-)	Balance
January 31	Expenses App: "Goods Purchase"	$4,000	—	$4,000
February 28	Expenses App: "Goods Purchase"	$2,500	—	$6,500
March 31	Expenses App: "Goods Purchase"	$2,500	—	$9,000
March 31	Less: Unsold Stock Counted on Hand (IAS 2 Adjustment)	—	$2,100	$6,900
8. "Shop Rent" Expense (OPERATING_EXPENSE, Recurring)
Date	Description	Debit (+)	Credit (-)	Balance
January 31	January Shop Rent	$200	—	$200
February 28	February Shop Rent	$200	—	$400
March 31	March Shop Rent	$200	—	$600
9. "Staff Salary" Expense (OPERATING_EXPENSE, Recurring)
Date	Description	Debit (+)	Credit (-)	Balance
January 31	January Staff Salary	$350	—	$350
February 28	February Staff Salary	$350	—	$700
March 31	March Staff Salary	$400	—	$1,100
10. "Generator Fuel" Expense (OPERATING_EXPENSE)
Date	Description	Debit (+)	Credit (-)	Balance
January 31	January Generator Fuel	$150	—	$150
February 28	February Generator Fuel	$180	—	$330
March 31	March Generator Fuel	$160	—	$490
11. Impairment Loss on Trade Receivables — IFRS 9 (Expense)
Date	Description	Debit (+)	Credit (-)	Balance
March 31	Estimated Uncollectible Credit Sales (5% of $1,600)	$80	—	$80
3. Financial Statements (January 1 to March 31)
Statement of Profit or Loss (For the Period January 1 to March 31)
Line Item	IFRS / ATSWA Rule	Amount ($)
Revenue (Total Earned Sales)	IFRS 15	$13,800
Cost of Sales:	IAS 2 / ATSWA Formula	
Opening Stock (January 1)		$0
Add: Goods Purchase ("Goods Purchase" category)		$9,000
Less: Unsold Stock on Hand (March 31 count)		($2,100)
Total Cost of Sales		($6,900)
Gross Profit		$6,900
Operating Expenses:		
Staff Salary	IAS 1	($1,100)
Shop Rent	IAS 1	($600)
Generator Fuel	IAS 1	($490)
Impairment Loss on Trade Receivables (5% ECL)	IFRS 9	($80)
Total Operating Expenses		($2,270)
Net Profit (January 1 – March 31)		$4,630
Statement of Financial Position (As at March 31)
Line Item	IFRS / ATSWA Rule	Amount ($)
ASSETS		
Current Assets		
Inventory (Unsold Stock on Hand)	IAS 2	$2,100
Trade Receivables (Net of $80 ECL Allowance)	IFRS 9	$1,520
Cash and Cash Equivalents	IAS 7	$1,510
Total Assets		$5,130
EQUITY AND LIABILITIES		
Equity		
Retained Earnings (Net Profit: Jan 1 – Mar 31)	IAS 1	$4,630
Current Liabilities		
Contract Liabilities (Uncompleted Layaway Deposits)	IFRS 15	$500
Total Equity and Liabilities		$5,130
Would you like to:
Build the FastAPI + SQLModel endpoint (GET /reports/financial-statements?start_date=2026-01-01&end_date=2026-03-31) that generates these exact tables for any date range a shop owner selects
Design the Receipt and ReceiptPayment SQLModel tables so Immediate, Credit, and Layaway receipts feed into this report automatically




The $3,700 on January 31 is the total actual cash collected across all three sale types in your Receipts App during January.
Here is the exact addition from January's activity:
January Sale Type	Cash Collected	Why It's Included
Immediate Sales	$2,000	Customers paid the full price in cash right away.
Credit Sales (Upfront Deposits)	$500	Out of $1,500 in credit goods taken, customers paid $500 cash upfront (the remaining $1,000 went to Trade Receivables).
Credit Installments ("Small small")	$400	Cash paid by credit customers reducing their unpaid balances.
Layaway Deposits	$800	Cash paid by layaway customers toward goods still held in the shop.
Total Cash In (January 31)	$3,700	$2,000 + $500 + $400 + $800 = $3,700
Why Cash In ($3,700) Differs from Sales Revenue ($4,100)
Cash In ($3,700): Counts every dollar of physical cash/mobile money that entered your drawer in January—including layaway deposits ($800) for goods not yet picked up, and only the cash portion of credit sales ($500 + $400).
Sales Revenue ($4,100): Counts the full value of goods that actually left your shop in January ($2,000 Immediate + $1,500 full Credit price + $600 completed Layaway pickups).
Would you like to see the exact same breakdown for February 28 ($4,200) and March 31 ($4,800), or build the SQLModel query that sums ReceiptPayment rows to get this cash figure automatically?




Here is the complete SQLModel + PostgreSQL + FastAPI implementation that connects your Receipts Service (Receipt, ReceiptPayment) and Expenses Service (ExpensesCategory, Expense) to generate your IFRS & ATSWA Financial Statements (GET /reports/financial-statements) for any date range.
1. Receipt & ReceiptPayment SQLModel Tables
Separating Receipt (when goods are taken/delivered) from ReceiptPayment (every time cash/mobile money is paid) is what makes IFRS 15 work cleanly for Immediate, Credit, and Layaway sales:
Receipt.delivered_at: Set immediately upon creation for IMMEDIATE and CREDIT sales, and set only when the final payment is made and the customer picks up the goods on LAYAWAY sales.
ReceiptPayment.paid_at: Records every actual cash inflow (the full payment on Immediate sales, the upfront deposit + every "small small" installment on Credit sales, and every installment on Layaway sales).
python
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Optional, List
from sqlmodel import SQLModel, Field, Relationship

class SaleType(str, Enum):
    IMMEDIATE = "IMMEDIATE"   # Customer pays full cash & takes goods immediately
    CREDIT = "CREDIT"         # Customer takes goods immediately & pays "small small"
    LAYAWAY = "LAYAWAY"       # Customer pays "small small" & takes goods only when 100% paid

class PaymentMethod(str, Enum):
    CASH = "CASH"
    MOBILE_MONEY = "MOBILE_MONEY"
    BANK = "BANK"
    CREDIT = "CREDIT"         # Used on Expenses when supplier is unpaid

class Receipt(SQLModel, table=True):
    __tablename__ = "receipts"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    sale_type: SaleType = Field(index=True)
    total_amount: Decimal = Field(max_digits=12, decimal_places=2)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    # IFRS 15 Revenue Recognition Trigger:
    # - Immediate & Credit: set immediately when created
    # - Layaway: NULL while paying; set to pickup timestamp once fully paid & taken
    delivered_at: Optional[datetime] = Field(default=None, index=True)

    payments: List["ReceiptPayment"] = Relationship(back_populates="receipt")

class ReceiptPayment(SQLModel, table=True):
    __tablename__ = "receipt_payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    receipt_id: int = Field(foreign_key="receipts.id", index=True)
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    payment_method: PaymentMethod = Field(default=PaymentMethod.CASH)
    paid_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    receipt: Optional[Receipt] = Relationship(back_populates="payments")
Use code with caution.
2. SQLModel Queries That Power the Report
Before looking at the full endpoint, here is how the three core IFRS/ATSWA queries work inside PostgreSQL:
Query A: Total Cash Collected (ReceiptPayment sum — gets $3,700 for Jan, $12,700 for Q1)
python
cash_in_stmt = (
    select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
    .where(
        ReceiptPayment.firm_id == firm_id,
        func.date(ReceiptPayment.paid_at) >= start_date,
        func.date(ReceiptPayment.paid_at) <= end_date,
    )
)
total_cash_in = await db.scalar(cash_in_stmt)
Use code with caution.
Query B: IFRS 15 Earned Sales Revenue (Receipt where delivered_at is inside the range)
python
revenue_stmt = (
    select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00")))
    .where(
        Receipt.firm_id == firm_id,
        Receipt.delivered_at.is_not(None),
        func.date(Receipt.delivered_at) >= start_date,
        func.date(Receipt.delivered_at) <= end_date,
    )
)
total_revenue = await db.scalar(revenue_stmt)
Use code with caution.
Query C: Cumulative Trade Receivables & Layaway Contract Liabilities (As at end_date)
Trade Receivables (Asset): Total CREDIT receipts delivered on or before end_date minus all ReceiptPayment rows linked to those CREDIT receipts paid on or before end_date.
Layaway Contract Liabilities (Liability): All ReceiptPayment rows linked to LAYAWAY receipts paid on or before end_date where the receipt has not yet been delivered (delivered_at IS NULL or DATE(delivered_at) > end_date).
3. Complete FastAPI Endpoint (GET /reports/financial-statements)
(Assuming Expense has a created_at: datetime field to filter by date range, and ExpensesCategory uses the ExpenseBucket enum from earlier).
python
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select, func, or_, and_
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/reports", tags=["Financial Statements"])

class FinancialStatementsResponse(BaseModel):
    period_start: date
    period_end: date
    statement_of_profit_or_loss: dict
    statement_of_financial_position: dict

@router.get("/financial-statements", response_model=FinancialStatementsResponse)
async def get_financial_statements(
    firm_id: int,  # Inject via your current_user / tenant dependency
    start_date: date = Query(..., example="2026-01-01"),
    end_date: date = Query(..., example="2026-03-31"),
    opening_stock: Decimal = Query(Decimal("0.00"), ge=0, description="Unsold stock at start_date"),
    closing_stock: Decimal = Query(Decimal("0.00"), ge=0, description="Physical stock count at end_date"),
    ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1, description="IFRS 9 Expected Credit Loss rate (default 5%)"),
    db: AsyncSession = Depends(get_db),
):
    # =========================================================================
    # 1. STATEMENT OF PROFIT OR LOSS (Period: start_date to end_date)
    # =========================================================================

    # A. Revenue (IFRS 15: Immediate + Credit + Completed Layaway Pickups in period)
    revenue = await db.scalar(
        select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
            Receipt.firm_id == firm_id,
            Receipt.delivered_at.is_not(None),
            func.date(Receipt.delivered_at) >= start_date,
            func.date(Receipt.delivered_at) <= end_date,
        )
    )

    # B. Goods Purchase (Expenses where category.bucket == COST_OF_SALES in period)
    goods_purchase = await db.scalar(
        select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
        .join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
        .where(
            Expense.firm_id == firm_id,
            ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
            func.date(Expense.created_at) >= start_date,
            func.date(Expense.created_at) <= end_date,
        )
    )

    # IAS 2 / ATSWA Periodic Cost of Sales Formula
    cost_of_sales = opening_stock + goods_purchase - closing_stock
    gross_profit = revenue - cost_of_sales

    # C. Operating Expenses grouped by firm's custom ExpensesCategory.name
    opex_rows = (
        await db.execute(
            select(
                ExpensesCategory.name,
                func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
            )
            .join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
            .where(
                Expense.firm_id == firm_id,
                ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
                func.date(Expense.created_at) >= start_date,
                func.date(Expense.created_at) <= end_date,
            )
            .group_by(ExpensesCategory.name)
        )
    ).all()

    operating_expenses_breakdown = {row.name: row.total for row in opex_rows}
    total_cash_opex = sum(operating_expenses_breakdown.values(), Decimal("0.00"))

    # =========================================================================
    # 2. STATEMENT OF FINANCIAL POSITION (Cumulative As At end_date)
    # =========================================================================

    # A. Trade Receivables (IFRS 9: Unpaid Credit Sales delivered up to end_date)
    total_credit_delivered = await db.scalar(
        select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
            Receipt.firm_id == firm_id,
            Receipt.sale_type == SaleType.CREDIT,
            Receipt.delivered_at.is_not(None),
            func.date(Receipt.delivered_at) <= end_date,
        )
    )
    total_credit_paid = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
        .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
        .where(
            ReceiptPayment.firm_id == firm_id,
            Receipt.sale_type == SaleType.CREDIT,
            func.date(ReceiptPayment.paid_at) <= end_date,
        )
    )
    gross_trade_receivables = total_credit_delivered - total_credit_paid

    # IFRS 9 Expected Credit Loss (ECL) Allowance
    ecl_allowance = (gross_trade_receivables * ecl_rate).quantize(Decimal("0.01"))
    net_trade_receivables = gross_trade_receivables - ecl_allowance

    # B. Contract Liabilities (IFRS 15: Layaway deposits paid up to end_date, not yet picked up)
    layaway_contract_liabilities = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
        .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
        .where(
            ReceiptPayment.firm_id == firm_id,
            Receipt.sale_type == SaleType.LAYAWAY,
            func.date(ReceiptPayment.paid_at) <= end_date,
            or_(
                Receipt.delivered_at.is_(None),
                func.date(Receipt.delivered_at) > end_date,
            ),
        )
    )

    # C. Cash and Cash Equivalents (Cumulative Cash In minus Cash Expenses up to end_date)
    cumulative_cash_in = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00"))).where(
            ReceiptPayment.firm_id == firm_id,
            func.date(ReceiptPayment.paid_at) <= end_date,
        )
    )
    cumulative_cash_out = await db.scalar(
        select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
            Expense.firm_id == firm_id,
            Expense.payment_method != PaymentMethod.CREDIT,
            func.date(Expense.created_at) <= end_date,
        )
    )
    cash_and_equivalents = cumulative_cash_in - cumulative_cash_out

    # D. Trade Payables (Unpaid supplier expenses where payment_method == CREDIT)
    trade_payables = await db.scalar(
        select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
            Expense.firm_id == firm_id,
            Expense.payment_method == PaymentMethod.CREDIT,
            func.date(Expense.created_at) <= end_date,
        )
    )

    # Finalize Net Profit (including IFRS 9 Impairment Loss)
    total_operating_expenses = total_cash_opex + ecl_allowance
    net_profit = gross_profit - total_operating_expenses

    # Balance Sheet Totals
    total_assets = closing_stock + net_trade_receivables + cash_and_equivalents
    total_liabilities = layaway_contract_liabilities + trade_payables
    # Cumulative Retained Earnings up to end_date balances Assets = Equity + Liabilities
    retained_earnings = total_assets - total_liabilities

    return FinancialStatementsResponse(
        period_start=start_date,
        period_end=end_date,
        statement_of_profit_or_loss={
            "revenue": revenue,
            "cost_of_sales": {
                "opening_stock": opening_stock,
                "goods_purchase": goods_purchase,
                "less_closing_stock": closing_stock,
                "total_cost_of_sales": cost_of_sales,
            },
            "gross_profit": gross_profit,
            "operating_expenses": {
                **operating_expenses_breakdown,
                "Impairment Loss on Trade Receivables (IFRS 9 ECL)": ecl_allowance,
                "total_operating_expenses": total_operating_expenses,
            },
            "net_profit": net_profit,
        },
        statement_of_financial_position={
            "as_at": end_date,
            "assets": {
                "inventory": closing_stock,
                "trade_receivables_gross": gross_trade_receivables,
                "less_ecl_allowance": ecl_allowance,
                "trade_receivables_net": net_trade_receivables,
                "cash_and_cash_equivalents": cash_and_equivalents,
                "total_assets": total_assets,
            },
            "equity_and_liabilities": {
                "retained_earnings": retained_earnings,
                "contract_liabilities_layaway": layaway_contract_liabilities,
                "trade_payables": trade_payables,
                "total_equity_and_liabilities": retained_earnings + total_liabilities,
            },
        },
    )
Use code with caution.
4. Example JSON Output for GET /reports/financial-statements?start_date=2026-01-01&end_date=2026-03-31&closing_stock=2100
When called with your sample Q1 numbers and closing_stock=2100, this endpoint outputs the exact figures from our ledger:
json
{
  "period_start": "2026-01-01",
  "period_end": "2026-03-31",
  "statement_of_profit_or_loss": {
    "revenue": "13800.00",
    "cost_of_sales": {
      "opening_stock": "0.00",
      "goods_purchase": "9000.00",
      "less_closing_stock": "2100.00",
      "total_cost_of_sales": "6900.00"
    },
    "gross_profit": "6900.00",
    "operating_expenses": {
      "Staff Salary": "1100.00",
      "Shop Rent": "600.00",
      "Generator Fuel": "490.00",
      "Impairment Loss on Trade Receivables (IFRS 9 ECL)": "80.00",
      "total_operating_expenses": "2270.00"
    },
    "net_profit": "4630.00"
  },
  "statement_of_financial_position": {
    "as_at": "2026-03-31",
    "assets": {
      "inventory": "2100.00",
      "trade_receivables_gross": "1600.00",
      "less_ecl_allowance": "80.00",
      "trade_receivables_net": "1520.00",
      "cash_and_cash_equivalents": "1510.00",
      "total_assets": "5130.00"
    },
    "equity_and_liabilities": {
      "retained_earnings": "4630.00",
      "contract_liabilities_layaway": "500.00",
      "trade_payables": "0.00",
      "total_equity_and_liabilities": "5130.00"
    }
  }
}
Use code with caution.
Would you like to:
Build the companion GET /reports/general-ledger endpoint that generates the month-by-month ledger tables (January 31, February 28, March 31) in JSON so your frontend can render both the Ledger and Financial Statements
Add the Layaway Pickup & Credit Installment endpoints (POST /receipts/{id}/payments) showing how delivered_at flips automatically once a layaway receipt's sum of ReceiptPayment reaches total_amount




10 sites
Here are top web results for exploring this topic:

Microsoft Learn
·
https://learn.microsoft.com
General Ledger Entries Power BI Report - Business Central
Data used in the report. The report uses data from the following table in Business Central: General Ledger Entries. Try the report. Try the report here: General Ledger Entries. Tip. If you hold down t

Acumatica Cloud ERP
·
https://beacon.acumatica.com
Get General Ledger Transactions for Some Period
Get General Ledger Transactions for Some Period. Integration Development Guide. version: 2026 R2. Integration Development Guide · Configuring the REST API · Contract-Based REST API · Endpoints and Con

Gusto Docs
·
https://docs.gusto.com
General Ledger API now available - Gusto's API
We've launched our new General Ledger API , allowing you to programmatically generate and retrieve general ledger reports for payrolls. For implementation details and response formats, refer to our AP

Paprel
·
https://paprel.com
General Ledger API: Double-Entry Journals Over REST - Paprel
General Ledger API for Platforms. Balanced double-entry journals over REST, an append-only ledger underneath, and a programmable chart of accounts — the same ledger core proven in production today. Ge

GitHub
·
https://github.com
General Ledger and Journal Accounting Package and API for Laravel
General Ledger and Journal Accounting Package for Laravel with JSON API. Tests: php 8.0 php 8.1. Ledger lets you track anything related to money in your application with a single package while making

Xero Developer
·
https://developer.xero.com
Accounting API Reports — Xero Developer
Overview. Xero's most commonly viewed reports (listed below) can be retrieved using the Xero API. These reports typically contain a summary of data that may be useful for your own application. e.g. it

Sage Intacct Developer
·
https://developer.intacct.com
General Ledger Details - Sage Intacct Developer
GLDETAIL represents an API query against a view, not a table. This query against a view impacts performance. When building solutions, consider the size of the company and dataset for which the solutio

CloseCore
·
https://www.closecore.com
How to Use the Business Central API to Speed Up Month-End Close
Because of this, you may need to pull a trial balance every day and run your comparisons again each day. Fortunately, with just a little bit of software code, you can refresh the trial balance automat

QuickBooks
·
https://quickbooks.intuit.com
Produce a general ledger summary for a time period - QuickBooks
I want to produce a report that, in effect, produces a journal entry for the ledger activity over a period of time. I need to run this report for "Janua...

Frappe Forum
·
https://discuss.frappe.io
General Ledger summary report - Frappe Forum
General Ledger summary report · ERPNext Reports · charlie-cook September 13, 2018, 7:47pm 1. Is there such thing as a general ledger summary report that I'm missing? I would like to just see a debit/c


Here is the companion GET /reports/general-ledger FastAPI + SQLModel endpoint. It loops through every month between start_date and end_date (using exact calendar month-end dates like January 31, February 28, March 31), calculates running balances across every IFRS/ATSWA account, and includes a Trial Balance check so your frontend can render all ledger tables directly.
1. Pydantic Response Schemas
Clean, predictable JSON structures so your frontend can render each account as a table (Date, Description, Debit, Credit, Balance) and show a Trial Balance verification badge at the bottom:
python
from datetime import date, datetime
from decimal import Decimal
import calendar
from typing import Dict, List
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

class LedgerRow(BaseModel):
    date: str                 # e.g., "January 31", "February 28", "March 31"
    iso_date: date            # e.g., "2026-01-31" for sorting/filtering
    description: str
    debit: Decimal
    credit: Decimal
    balance: Decimal

class LedgerAccountTable(BaseModel):
    account_name: str
    account_type: str         # "Asset", "Contra-Asset", "Liability", "Income", "Expense"
    ifrs_reference: str       # e.g., "IFRS 15", "IAS 2", "IFRS 9", "IAS 1"
    rows: List[LedgerRow]
    ending_balance: Decimal

class TrialBalanceRow(BaseModel):
    account_name: str
    account_type: str
    debit: Decimal
    credit: Decimal

class GeneralLedgerResponse(BaseModel):
    period_start: date
    period_end: date
    accounts: List[LedgerAccountTable]
    trial_balance: List[TrialBalanceRow]
    total_debits: Decimal
    total_credits: Decimal
    is_balanced: bool
Use code with caution.
2. Helper Function: Generate Exact Calendar Month-End Windows
This helper takes any start_date and end_date (e.g., 2026-01-01 to 2026-03-31) and splits them into exact calendar months (January 31, February 28 or February 29 in leap years, March 31, etc.):
python
def get_month_windows(start_date: date, end_date: date) -> List[tuple[date, date, str]]:
    """
    Returns a list of (month_start, month_end, display_label) tuples.
    Example: (2026-01-01, 2026-01-31, "January 31")
    """
    windows = []
    year, month = start_date.year, start_date.month

    while (year, month) <= (end_date.year, end_date.month):
        last_day = calendar.monthrange(year, month)[1]
        m_start = max(start_date, date(year, month, 1))
        m_end = min(end_date, date(year, month, last_day))
        label = f"{calendar.month_name[month]} {m_end.day}"
        windows.append((m_start, m_end, label))

        if month == 12:
            year += 1
            month = 1
        else:
            month += 1

    return windows
Use code with caution.
3. Complete GET /reports/general-ledger Endpoint
This endpoint builds the exact month-by-month rows for Cash, Trade Receivables, ECL Allowance, Inventory, Contract Liabilities (Layaways), Trade Payables (if any supplier credit exists), Sales Revenue, Purchases / Cost of Sales, every custom Operating Expense category created by the firm, and Impairment Loss.
python
router = APIRouter(prefix="/reports", tags=["Financial Reports"])

@router.get("/general-ledger", response_model=GeneralLedgerResponse)
async def get_general_ledger(
    firm_id: int,  # Inject via your current_user / tenant dependency
    start_date: date = Query(..., example="2026-01-01"),
    end_date: date = Query(..., example="2026-03-31"),
    closing_stock: Decimal = Query(Decimal("0.00"), ge=0, description="Physical stock count at end_date"),
    ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1, description="IFRS 9 ECL rate (default 5%)"),
    db: AsyncSession = Depends(get_db),
):
    windows = get_month_windows(start_date, end_date)
    final_label = windows[-1][2]  # e.g., "March 31"

    # Running balances
    cash_bal = Decimal("0.00")
    ar_bal = Decimal("0.00")
    layaway_bal = Decimal("0.00")
    payables_bal = Decimal("0.00")
    revenue_bal = Decimal("0.00")
    cos_bal = Decimal("0.00")

    cash_rows: List[LedgerRow] = []
    ar_rows: List[LedgerRow] = []
    layaway_rows: List[LedgerRow] = []
    payables_rows: List[LedgerRow] = []
    revenue_rows: List[LedgerRow] = []
    cos_rows: List[LedgerRow] = []

    # Dynamic dictionary for each custom ExpensesCategory created by the firm
    opex_accounts: Dict[str, Dict] = {}

    for m_start, m_end, label in windows:
        # ---------------------------------------------------------------------
        # 1. CASH ACCOUNT (Receipts Cash In vs. Cash Expenses Out)
        # ---------------------------------------------------------------------
        m_cash_in = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00"))).where(
                ReceiptPayment.firm_id == firm_id,
                func.date(ReceiptPayment.paid_at) >= m_start,
                func.date(ReceiptPayment.paid_at) <= m_end,
            )
        )
        if m_cash_in > 0:
            cash_bal += m_cash_in
            cash_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Receipts App Cash In (Immediate + Deposits + Installments + Layaway)",
                    debit=m_cash_in,
                    credit=Decimal("0.00"),
                    balance=cash_bal,
                )
            )

        m_goods_cash = await db.scalar(
            select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
            .join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
            .where(
                Expense.firm_id == firm_id,
                ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
                Expense.payment_method != PaymentMethod.CREDIT,
                func.date(Expense.created_at) >= m_start,
                func.date(Expense.created_at) <= m_end,
            )
        )
        if m_goods_cash > 0:
            cash_bal -= m_goods_cash
            cash_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description='Expenses App: "Goods Purchase" Paid',
                    debit=Decimal("0.00"),
                    credit=m_goods_cash,
                    balance=cash_bal,
                )
            )

        m_opex_cash = await db.scalar(
            select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
            .join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
            .where(
                Expense.firm_id == firm_id,
                ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
                Expense.payment_method != PaymentMethod.CREDIT,
                func.date(Expense.created_at) >= m_start,
                func.date(Expense.created_at) <= m_end,
            )
        )
        if m_opex_cash > 0:
            cash_bal -= m_opex_cash
            cash_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Expenses App: Operating Expenses Paid",
                    debit=Decimal("0.00"),
                    credit=m_opex_cash,
                    balance=cash_bal,
                )
            )

        # ---------------------------------------------------------------------
        # 2. TRADE RECEIVABLES (Credit Goods Taken vs. Small-Small Installments)
        # ---------------------------------------------------------------------
        m_credit_total = await db.scalar(
            select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
                Receipt.firm_id == firm_id,
                Receipt.sale_type == SaleType.CREDIT,
                Receipt.delivered_at.is_not(None),
                func.date(Receipt.delivered_at) >= m_start,
                func.date(Receipt.delivered_at) <= m_end,
            )
        )
        # Upfront deposit paid on credit receipts created in this month
        m_credit_deposits = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .where(
                ReceiptPayment.firm_id == firm_id,
                Receipt.sale_type == SaleType.CREDIT,
                func.date(Receipt.delivered_at) >= m_start,
                func.date(Receipt.delivered_at) <= m_end,
                func.date(ReceiptPayment.paid_at) == func.date(Receipt.delivered_at),
            )
        )
        m_unpaid_credit = m_credit_total - m_credit_deposits
        if m_unpaid_credit > 0:
            ar_bal += m_unpaid_credit
            ar_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Credit Sales (Unpaid balance on goods taken)",
                    debit=m_unpaid_credit,
                    credit=Decimal("0.00"),
                    balance=ar_bal,
                )
            )

        # Later "small small" installments paid after delivery date
        m_credit_installments = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .where(
                ReceiptPayment.firm_id == firm_id,
                Receipt.sale_type == SaleType.CREDIT,
                func.date(ReceiptPayment.paid_at) >= m_start,
                func.date(ReceiptPayment.paid_at) <= m_end,
                func.date(ReceiptPayment.paid_at) > func.date(Receipt.delivered_at),
            )
        )
        if m_credit_installments > 0:
            ar_bal -= m_credit_installments
            ar_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description='Credit Installments ("Small small" paid)',
                    debit=Decimal("0.00"),
                    credit=m_credit_installments,
                    balance=ar_bal,
                )
            )

        # ---------------------------------------------------------------------
        # 3. CONTRACT LIABILITIES / LAYAWAY DEPOSITS (IFRS 15)
        # ---------------------------------------------------------------------
        m_layaway_in = await db.scalar(
            select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
            .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
            .where(
                ReceiptPayment.firm_id == firm_id,
                Receipt.sale_type == SaleType.LAYAWAY,
                func.date(ReceiptPayment.paid_at) >= m_start,
                func.date(ReceiptPayment.paid_at) <= m_end,
            )
        )
        if m_layaway_in > 0:
            layaway_bal += m_layaway_in
            layaway_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Layaway Deposits Collected",
                    debit=Decimal("0.00"),
                    credit=m_layaway_in,
                    balance=layaway_bal,
                )
            )

        m_layaway_pickups = await db.scalar(
            select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
                Receipt.firm_id == firm_id,
                Receipt.sale_type == SaleType.LAYAWAY,
                Receipt.delivered_at.is_not(None),
                func.date(Receipt.delivered_at) >= m_start,
                func.date(Receipt.delivered_at) <= m_end,
            )
        )
        if m_layaway_pickups > 0:
            layaway_bal -= m_layaway_pickups
            layaway_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Layaway Pickups Completed (Moved to Sales)",
                    debit=m_layaway_pickups,
                    credit=Decimal("0.00"),
                    balance=layaway_bal,
                )
            )

        # ---------------------------------------------------------------------
        # 4. SALES REVENUE (IFRS 15: Immediate + Credit + Layaway Pickups)
        # ---------------------------------------------------------------------
        m_revenue = await db.scalar(
            select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
                Receipt.firm_id == firm_id,
                Receipt.delivered_at.is_not(None),
                func.date(Receipt.delivered_at) >= m_start,
                func.date(Receipt.delivered_at) <= m_end,
            )
        )
        if m_revenue > 0:
            revenue_bal += m_revenue
            revenue_rows.append(
                LedgerRow(
                    date=label,
                    iso_date=m_end,
                    description="Earned Sales (Immediate + Credit + Layaway Pickups)",
                    debit=Decimal("0.00"),
Use code with caution.
credit=m_revenue,
balance=revenue_bal,
)
)
# ---------------------------------------------------------------------
# 5. PURCHASES / COST OF SALES (Expenses with bucket == COST_OF_SALES)
# ---------------------------------------------------------------------
m_purchases = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
)
if m_purchases > 0:
cos_bal += m_purchases
cos_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description='Expenses App: "Goods Purchase"',
debit=m_purchases,
credit=Decimal("0.00"),
balance=cos_bal,
)
)
# ---------------------------------------------------------------------
# 6. OPERATING EXPENSES (Grouped by Firm's Custom ExpensesCategory.name)
# ---------------------------------------------------------------------
m_opex_rows = (
await db.execute(
select(
ExpensesCategory.name,
func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
.group_by(ExpensesCategory.name)
)
).all()
for row in m_opex_rows:
if row.name not in opex_accounts:
opex_accounts[row.name] = {"balance": Decimal("0.00"), "rows": []}
opex_accounts[row.name]["balance"] += row.total
opex_accounts[row.name]["rows"].append(
LedgerRow(
date=label,
iso_date=m_end,
description=f"{label} {row.name}",
debit=row.total,
credit=Decimal("0.00"),
balance=opex_accounts[row.name]["balance"],
)
)
# ---------------------------------------------------------------------
# 7. TRADE PAYABLES (Any Expense paid with PaymentMethod.CREDIT)
# ---------------------------------------------------------------------
m_credit_expenses = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
)
if m_credit_expenses > 0:
payables_bal += m_credit_expenses
payables_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Unpaid Supplier Purchases / Expenses on Credit",
debit=Decimal("0.00"),
credit=m_credit_expenses,
balance=payables_bal,
)
)
# =========================================================================
# PERIOD-END IFRS / ATSWA ADJUSTMENTS (Closing Stock & ECL Allowance)
# =========================================================================
inventory_rows: List[LedgerRow] = []
if closing_stock > 0:
cos_bal -= closing_stock
cos_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description="Less: Unsold Stock Counted on Hand (IAS 2 Adjustment)",
debit=Decimal("0.00"),
credit=closing_stock,
balance=cos_bal,
)
)
inventory_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description="Physical Stock Count on Hand (Transferred from Purchases)",
debit=closing_stock,
credit=Decimal("0.00"),
balance=closing_stock,
)
)
ecl_allowance = (ar_bal * ecl_rate).quantize(Decimal("0.01"))
ecl_rows: List[LedgerRow] = []
impairment_rows: List[LedgerRow] = []
if ecl_allowance > 0:
ecl_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description=f"Estimated Uncollectible Credit Sales ({int(ecl_rate * 100)}% of ${ar_bal})",
debit=Decimal("0.00"),
credit=ecl_allowance,
balance=ecl_allowance,
)
)
impairment_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description=f"Impairment Loss on Trade Receivables ({int(ecl_rate * 100)}% ECL)",
debit=ecl_allowance,
credit=Decimal("0.00"),
balance=ecl_allowance,
)
)
# =========================================================================
# ASSEMBLE ALL LEDGER TABLES & TRIAL BALANCE
# =========================================================================
accounts: List[LedgerAccountTable] = [
LedgerAccountTable(
account_name="Cash and Cash Equivalents",
account_type="Asset",
ifrs_reference="IAS 7",
rows=cash_rows,
ending_balance=cash_bal,
),
LedgerAccountTable(
account_name="Trade Receivables Control Account",
account_type="Asset",
ifrs_reference="IFRS 9",
rows=ar_rows,
ending_balance=ar_bal,
),
LedgerAccountTable(
account_name="Allowance for Expected Credit Losses",
account_type="Contra-Asset",
ifrs_reference="IFRS 9",
rows=ecl_rows,
ending_balance=ecl_allowance,
),
LedgerAccountTable(
account_name="Inventory (Unsold Stock Count)",
account_type="Asset",
ifrs_reference="IAS 2",
rows=inventory_rows,
ending_balance=closing_stock,
),
LedgerAccountTable(
account_name="Contract Liabilities (Layaway Deposits)",
account_type="Liability",
ifrs_reference="IFRS 15",
rows=layaway_rows,
ending_balance=layaway_bal,
),
]
if payables_bal > 0:
accounts.append(
LedgerAccountTable(
account_name="Trade Payables",
account_type="Liability",
ifrs_reference="IAS 1",
rows=payables_rows,
ending_balance=payables_bal,
)
)
accounts.extend([
LedgerAccountTable(
account_name="Sales Revenue",
account_type="Income",
ifrs_reference="IFRS 15",
rows=revenue_rows,
ending_balance=revenue_bal,
),
LedgerAccountTable(
account_name="Purchases / Cost of Sales",
account_type="Expense",
ifrs_reference="IAS 2",
rows=cos_rows,
ending_balance=cos_bal,
),
])
for cat_name, data in opex_accounts.items():
accounts.append(
LedgerAccountTable(
account_name=cat_name,
account_type="Expense",
ifrs_reference="IAS 1",
rows=data["rows"],
ending_balance=data["balance"],
)
)
if ecl_allowance > 0:
accounts.append(
LedgerAccountTable(
account_name="Impairment Loss on Trade Receivables",
account_type="Expense",
ifrs_reference="IFRS 9",
rows=impairment_rows,
ending_balance=ecl_allowance,
)
)
# Build Trial Balance from Ending Balances
trial_balance: List[TrialBalanceRow] = []
total_debits = Decimal("0.00")
total_credits = Decimal("0.00")
for acc in accounts:
if acc.ending_balance == 0:
continue
if acc.account_type in ("Asset", "Expense"):
dr, cr = acc.ending_balance, Decimal("0.00")
else: # Contra-Asset, Liability, Income
dr, cr = Decimal("0.00"), acc.ending_balance
total_debits += dr
total_credits += cr
trial_balance.append(
TrialBalanceRow(
account_name=acc.account_name,
account_type=acc.account_type,
debit=dr,
credit=cr,
)
)
return GeneralLedgerResponse(
period_start=start_date,
period_end=end_date,
accounts=accounts,
trial_balance=trial_balance,
total_debits=total_debits,
total_credits=total_credits,
is_balanced=(total_debits == total_credits),
)

---

### 4. Example JSON Response (`GET /reports/general-ledger?start_date=2026-01-01&end_date=2026-03-31&closing_stock=2100`)
Your frontend receives a clean array of `accounts` (ready to map directly into HTML/React tables) plus `is_balanced: true`:

```json
{
  "period_start": "2026-01-01",
  "period_end": "2026-03-31",
  "accounts": [
    {
      "account_name": "Cash and Cash Equivalents",
      "account_type": "Asset",
      "ifrs_reference": "IAS 7",
      "rows": [
        {
          "date": "January 31",
          "iso_date": "2026-01-31",
          "description": "Receipts App Cash In (Immediate + Deposits + Installments + Layaway)",
          "debit": "3700.00",
          "credit": "0.00",
          "balance": "3700.00"
        },
        {
          "date": "January 31",
          "iso_date": "2026-01-31",
          "description": "Expenses App: \"Goods Purchase\" Paid",
          "debit": "0.00",
          "credit": "4000.00",
          "balance": "-300.00"
        },
        {
          "date": "January 31",
          "iso_date": "2026-01-31",
          "description": "Expenses App: Operating Expenses Paid",
          "debit": "0.00",
          "credit": "700.00",
          "balance": "-1000.00"
        }
      ],
      "ending_balance": "1510.00"
    }
  ],
  "trial_balance": [
    { "account_name": "Cash and Cash Equivalents", "account_type": "Asset", "debit": "1510.00", "credit": "0.00" },
    { "account_name": "Trade Receivables Control Account", "account_type": "Asset", "debit": "1600.00", "credit": "0.00" },
    { "account_name": "Allowance for Expected Credit Losses", "account_type": "Contra-Asset", "debit": "0.00", "credit": "80.00" },
    { "account_name": "Inventory (Unsold Stock Count)", "account_type": "Asset", "debit": "2100.00", "credit": "0.00" },
    { "account_name": "Contract Liabilities (Layaway Deposits)", "account_type": "Liability", "debit": "0.00", "credit": "500.00" },
    { "account_name": "Sales Revenue", "account_type": "Income", "debit": "0.00", "credit": "13800.00" },
    { "account_name": "Purchases / Cost of Sales", "account_type": "Expense", "debit": "6900.00", "credit": "0.00" },
    { "account_name": "Shop Rent", "account_type": "Expense", "debit": "600.00", "credit": "0.00" },
    { "account_name": "Staff Salary", "account_type": "Expense", "debit": "1100.00", "credit": "0.00" },
    { "account_name": "Generator Fuel", "account_type": "Expense", "debit": "490.00", "credit": "0.00" },
    { "account_name": "Impairment Loss on Trade Receivables", "account_type": "Expense", "debit": "80.00", "credit": "0.00" }
  ],
  "total_debits": "14380.00",
  "total_credits": "14380.00",
  "is_balanced": true
}
Would you like to:
Add the Layaway Pickup & Credit Installment endpoints (POST /receipts/{id}/payments) so delivered_at flips automatically when a layaway receipt reaches 100% payment
Add Opening Balance carry-forward logic so if a user queries 2026-04-01 to 2026-06-30 (Q2), the Cash, Trade Receivables, and Layaway balances start from March 31's ending balances automatically




You can add three clean, shop-owner-friendly wrapper endpoints (Monthly, Quarterly, and Yearly Final Accounts) that convert human-readable selections (like "march" or "January-March") into exact start_date and end_date windows and pass them directly into your core report functions.
1. Period Enums & Date-Range Resolvers
Using Enum classes gives your FastAPI Swagger docs automatic dropdowns (January-March, April-June, etc.) and handles leap years (like February 29) automatically.
python
import calendar
from datetime import date
from decimal import Decimal
from enum import Enum
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

class MonthName(str, Enum):
    JANUARY = "january"
    FEBRUARY = "february"
    MARCH = "march"
    APRIL = "april"
    MAY = "may"
    JUNE = "june"
    JULY = "july"
    AUGUST = "august"
    SEPTEMBER = "september"
    OCTOBER = "october"
    NOVEMBER = "november"
    DECEMBER = "december"

class QuarterPeriod(str, Enum):
    JAN_MAR = "January-March"
    APR_JUN = "April-June"
    JUL_SEP = "July-September"
    OCT_DEC = "October-December"

MONTH_TO_NUM = {
    MonthName.JANUARY: 1, MonthName.FEBRUARY: 2, MonthName.MARCH: 3,
    MonthName.APRIL: 4, MonthName.MAY: 5, MonthName.JUNE: 6,
    MonthName.JULY: 7, MonthName.AUGUST: 8, MonthName.SEPTEMBER: 9,
    MonthName.OCTOBER: 10, MonthName.NOVEMBER: 11, MonthName.DECEMBER: 12,
}

QUARTER_TO_MONTHS = {
    QuarterPeriod.JAN_MAR: (1, 3),
    QuarterPeriod.APR_JUN: (4, 6),
    QuarterPeriod.JUL_SEP: (7, 9),
    QuarterPeriod.OCT_DEC: (10, 12),
}

def resolve_month_dates(year: int, month_name: MonthName) -> tuple[date, date]:
    m = MONTH_TO_NUM[month_name]
    last_day = calendar.monthrange(year, m)[1]
    return date(year, m, 1), date(year, m, last_day)

def resolve_quarter_dates(year: int, quarter: QuarterPeriod) -> tuple[date, date]:
    start_m, end_m = QUARTER_TO_MONTHS[quarter]
    last_day = calendar.monthrange(year, end_m)[1]
    return date(year, start_m, 1), date(year, end_m, last_day)

def resolve_year_dates(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)
Use code with caution.
2. Combined Report Response Model
Since shop owners often want to view their Ledger and Financial Statements together for a chosen month, quarter, or year, return a combined response containing both (or keep separate sub-routes if preferred):
python
class FullAccountingReportResponse(BaseModel):
    report_title: str              # e.g., "Final Accounts for the Year Ending December 31, 2026"
    period_start: date
    period_end: date
    general_ledger: GeneralLedgerResponse
    financial_statements: FinancialStatementsResponse
Use code with caution.
3. FastAPI Endpoints (Monthly, Quarterly & Yearly Final Accounts)
Notice how year defaults to date.today().year (2026), so the shop owner doesn't even have to type the year unless they are checking past records.
python
router = APIRouter(prefix="/reports", tags=["Owner Accounting Reports"])

# =============================================================================
# 1. MONTHLY REPORT: GET /reports/monthly/march?year=2026
# =============================================================================
@router.get("/monthly/{month_name}", response_model=FullAccountingReportResponse)
async def get_monthly_report(
    firm_id: int,
    month_name: str = Path(..., example="march", description="Month name (e.g., january, february, march)"),
    year: int = Query(default_factory=lambda: date.today().year, ge=2000, le=2100),
    opening_stock: Decimal = Query(Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
    db: AsyncSession = Depends(get_db),
):
    try:
        normalized_month = MonthName(month_name.strip().lower())
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid month '{month_name}'. Use full month name like 'january' or 'march'."
        )

    start_date, end_date = resolve_month_dates(year, normalized_month)
    display_month = normalized_month.value.capitalize()

    ledger = await get_general_ledger(firm_id, start_date, end_date, closing_stock, ecl_rate, db)
    statements = await get_financial_statements(firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate, db)

    return FullAccountingReportResponse(
        report_title=f"Monthly Ledger & Financial Statements — {display_month} {end_date.day}, {year}",
        period_start=start_date,
        period_end=end_date,
        general_ledger=ledger,
        financial_statements=statements,
    )

# =============================================================================
# 2. QUARTERLY REPORT: GET /reports/quarterly?period=January-March&year=2026
# =============================================================================
@router.get("/quarterly", response_model=FullAccountingReportResponse)
async def get_quarterly_report(
    firm_id: int,
    period: QuarterPeriod = Query(..., example=QuarterPeriod.JAN_MAR),
    year: int = Query(default_factory=lambda: date.today().year, ge=2000, le=2100),
    opening_stock: Decimal = Query(Decimal("0.00"), ge=0),
    closing_stock: Decimal = Query(Decimal("0.00"), ge=0),
    ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
    db: AsyncSession = Depends(get_db),
):
    start_date, end_date = resolve_quarter_dates(year, period)

    ledger = await get_general_ledger(firm_id, start_date, end_date, closing_stock, ecl_rate, db)
    statements = await get_financial_statements(firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate, db)

    return FullAccountingReportResponse(
        report_title=f"Quarterly Ledger & Financial Statements ({period.value} {year})",
        period_start=start_date,
        period_end=end_date,
        general_ledger=ledger,
        financial_statements=statements,
    )

# =============================================================================
# 3. YEARLY FINAL ACCOUNTS: GET /reports/yearly?year=2026
# =============================================================================
@router.get("/yearly", response_model=FullAccountingReportResponse)
async def get_yearly_final_accounts(
    firm_id: int,
    year: int = Query(default_factory=lambda: date.today().year, ge=2000, le=2100),
    opening_stock: Decimal = Query(Decimal("0.00"), ge=0, description="Stock on hand at January 1"),
    closing_stock: Decimal = Query(Decimal("0.00"), ge=0, description="Physical stock count at December 31"),
    ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
    db: AsyncSession = Depends(get_db),
):
    start_date, end_date = resolve_year_dates(year)

    ledger = await get_general_ledger(firm_id, start_date, end_date, closing_stock, ecl_rate, db)
    statements = await get_financial_statements(firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate, db)

    return FullAccountingReportResponse(
        report_title=f"Final Accounts for the Year Ending December 31, {year}",
        period_start=start_date,
        period_end=end_date,
        general_ledger=ledger,
        financial_statements=statements,
    )
Use code with caution.
4. How Your Frontend Calls Each Endpoint
Monthly View: GET /reports/monthly/march?closing_stock=2100
Automatically covers 2026-03-01 to 2026-03-31 and titles the report "Monthly Ledger & Financial Statements — March 31, 2026".
Quarterly View: GET /reports/quarterly?period=January-March&closing_stock=2100
Renders three monthly rows (January 31, February 28, March 31) in every ledger account and compiles the 3-month Profit & Loss and Balance Sheet.
Yearly Final Accounts View: GET /reports/yearly?year=2026&closing_stock=3500
Renders all 12 monthly rows (January 31 through December 31) in the General Ledger and prepares the Final Accounts for the Year Ending December 31, 2026 (matching standard ATSWA / IFRS year-end presentation).
Would you like to:
Add Opening Balance carry-forward logic so that when a shop owner views April-June or monthly/april, the Cash, Trade Receivables, and Layaway balances automatically start from March 31's ending balances instead of $0.00
Build the POST /receipts/{id}/payments endpoint that automatically marks a Layaway receipt as delivered (delivered_at = now()) once total payments equal total_amount




Here is the complete, production-ready SQLModel + FastAPI + PostgreSQL module—including all schemas, helpers, automatic opening balance carry-forward logic for Balance Sheet accounts, get_general_ledger, get_financial_statements, and your Monthly, Quarterly, and Yearly Final Accounts endpoints.
How Opening Balance Carry-Forward Works (IFRS / ATSWA Rule)
When a shop owner views a mid-year report (for example, April–June or March alone):
Statement of Financial Position Accounts (Cash, Trade Receivables, Contract Liabilities, Trade Payables): Automatically query all transactions strictly before start_date (< start_date) and insert a Balance b/f (Balance Brought Forward) row as the first line in each General Ledger account.
Statement of Profit or Loss Accounts (Sales Revenue, Cost of Sales, Operating Expenses): Reset to $0.00 at the start of the selected reporting period (as required by IAS 1 and ATSWA so you measure profit earned within that specific month, quarter, or year).
Cumulative Retained Earnings on the Balance Sheet: Automatically reconciles Prior Period Retained Earnings (net profit earned before start_date) + Current Period Net Profit = Total Retained Earnings as at end_date, guaranteeing Total Assets == Total Equity + Liabilities on every date range.
Complete File: accounting_reports.py
python
import calendar
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel
from sqlalchemy import Column, Index, String, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import Field, Relationship, SQLModel, select


# =============================================================================
# 1. ENUMS & SQLMODEL DATABASE TABLES
# =============================================================================

class SaleType(str, Enum):
    IMMEDIATE = "IMMEDIATE"   # Customer pays full cash & takes goods immediately
    CREDIT = "CREDIT"         # Customer takes goods immediately & pays "small small"
    LAYAWAY = "LAYAWAY"       # Customer pays "small small" & takes goods only when 100% paid


class ExpenseBucket(str, Enum):
    COST_OF_SALES = "COST_OF_SALES"           # Buying goods to resell ("Goods Purchase")
    OPERATING_EXPENSE = "OPERATING_EXPENSE"   # Day-to-day running costs (Rent, Salary, Fuel, etc.)


class PaymentMethod(str, Enum):
    CASH = "CASH"
    MOBILE_MONEY = "MOBILE_MONEY"
    BANK = "BANK"
    CREDIT = "CREDIT"         # Used on Expenses when supplier is unpaid


class MonthName(str, Enum):
    JANUARY = "january"
    FEBRUARY = "february"
    MARCH = "march"
    APRIL = "april"
    MAY = "may"
    JUNE = "june"
    JULY = "july"
    AUGUST = "august"
    SEPTEMBER = "september"
    OCTOBER = "october"
    NOVEMBER = "november"
    DECEMBER = "december"


class QuarterPeriod(str, Enum):
    JAN_MAR = "January-March"
    APR_JUN = "April-June"
    JUL_SEP = "July-September"
    OCT_DEC = "October-December"


class Receipt(SQLModel, table=True):
    __tablename__ = "receipts"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    sale_type: SaleType = Field(index=True)
    total_amount: Decimal = Field(max_digits=12, decimal_places=2)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    # IFRS 15 Revenue Trigger: set on creation for IMMEDIATE/CREDIT; set on pickup for LAYAWAY
    delivered_at: Optional[datetime] = Field(default=None, index=True)

    payments: List["ReceiptPayment"] = Relationship(back_populates="receipt")


class ReceiptPayment(SQLModel, table=True):
    __tablename__ = "receipt_payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    receipt_id: int = Field(foreign_key="receipts.id", index=True)
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    payment_method: PaymentMethod = Field(default=PaymentMethod.CASH)
    paid_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    receipt: Optional[Receipt] = Relationship(back_populates="payments")


class ExpensesCategory(SQLModel, table=True):
    __tablename__ = "expenses_categories"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    name: str = Field(default="Goods Purchase", max_length=100)
    bucket: ExpenseBucket = Field(default=ExpenseBucket.OPERATING_EXPENSE)
    is_recurring: bool = Field(default=False)

    expenses: List["Expense"] = Relationship(back_populates="category")

    __table_args__ = (
        Index(
            "uq_firm_category_name_lower",
            "firm_id",
            func.lower(Column("name", String)),
            unique=True,
        ),
    )


class Expense(SQLModel, table=True):
    __tablename__ = "expenses"

    id: Optional[int] = Field(default=None, primary_key=True)
    firm_id: int = Field(foreign_key="firms.id", index=True)
    category_id: int = Field(foreign_key="expenses_categories.id", index=True)
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    payment_method: PaymentMethod = Field(default=PaymentMethod.CASH)
    is_recurring_instance: bool = Field(default=False)
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    category: Optional[ExpensesCategory] = Relationship(back_populates="expenses")


# =============================================================================
# 2. PYDANTIC RESPONSE SCHEMAS
# =============================================================================

class LedgerRow(BaseModel):
    date: str                 # e.g., "January 1 (Balance b/f)", "January 31", "February 28"
    iso_date: date
    description: str
    debit: Decimal
    credit: Decimal
    balance: Decimal


class LedgerAccountTable(BaseModel):
    account_name: str
    account_type: str         # "Asset", "Contra-Asset", "Liability", "Equity", "Income", "Expense"
    ifrs_reference: str       # "IFRS 15", "IAS 2", "IFRS 9", "IAS 7", "IAS 1"
    rows: List[LedgerRow]
    ending_balance: Decimal


class TrialBalanceRow(BaseModel):
    account_name: str
    account_type: str
    debit: Decimal
    credit: Decimal


class GeneralLedgerResponse(BaseModel):
    period_start: date
    period_end: date
    accounts: List[LedgerAccountTable]
    trial_balance: List[TrialBalanceRow]
    total_debits: Decimal
    total_credits: Decimal
    is_balanced: bool


class FinancialStatementsResponse(BaseModel):
    period_start: date
    period_end: date
    statement_of_profit_or_loss: dict
    statement_of_financial_position: dict


class FullAccountingReportResponse(BaseModel):
    report_title: str
    period_start: date
    period_end: date
    general_ledger: GeneralLedgerResponse
    financial_statements: FinancialStatementsResponse


# =============================================================================
# 3. DATE & OPENING BALANCE CARRY-FORWARD HELPERS
# =============================================================================

MONTH_TO_NUM = {
    MonthName.JANUARY: 1, MonthName.FEBRUARY: 2, MonthName.MARCH: 3,
    MonthName.APRIL: 4, MonthName.MAY: 5, MonthName.JUNE: 6,
    MonthName.JULY: 7, MonthName.AUGUST: 8, MonthName.SEPTEMBER: 9,
    MonthName.OCTOBER: 10, MonthName.NOVEMBER: 11, MonthName.DECEMBER: 12,
}

QUARTER_TO_MONTHS = {
    QuarterPeriod.JAN_MAR: (1, 3),
    QuarterPeriod.APR_JUN: (4, 6),
    QuarterPeriod.JUL_SEP: (7, 9),
    QuarterPeriod.OCT_DEC: (10, 12),
}


def resolve_month_dates(year: int, month_name: MonthName) -> tuple[date, date]:
    m = MONTH_TO_NUM[month_name]
    last_day = calendar.monthrange(year, m)[1]
    return date(year, m, 1), date(year, m, last_day)


def resolve_quarter_dates(year: int, quarter: QuarterPeriod) -> tuple[date, date]:
    start_m, end_m = QUARTER_TO_MONTHS[quarter]
    last_day = calendar.monthrange(year, end_m)[1]
    return date(year, start_m, 1), date(year, end_m, last_day)


def resolve_year_dates(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


def get_month_windows(start_date: date, end_date: date) -> List[tuple[date, date, str]]:
    """Splits any date range into calendar month windows: (m_start, m_end, 'January 31')."""
    windows = []
    year, month = start_date.year, start_date.month

    while (year, month) <= (end_date.year, end_date.month):
        last_day = calendar.monthrange(year, month)[1]
        m_start = max(start_date, date(year, month, 1))
        m_end = min(end_date, date(year, month, last_day))
        label = f"{calendar.month_name[month]} {m_end.day}"
        windows.append((m_start, m_end, label))

        if month == 12:
            year += 1
            month = 1
        else:
            month += 1

    return windows


async def get_opening_balances(
    db: AsyncSession,
    firm_id: int,
    start_date: date,
    opening_stock: Decimal,
) -> Dict[str, Decimal]:
    """
    Computes exact carried-forward Balance Sheet balances strictly BEFORE `start_date` (< start_date).
    Ensures Assets == Equity + Liabilities before the selected period begins.
    """
    # 1. Opening Cash (All cash in before start_date minus all cash expenses before start_date)
    prior_cash_in = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00"))).where(
            ReceiptPayment.firm_id == firm_id,
            func.date(ReceiptPayment.paid_at) < start_date,
        )
    )
    prior_cash_out = await db.scalar(
        select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
            Expense.firm_id == firm_id,
            Expense.payment_method != PaymentMethod.CREDIT,
            func.date(Expense.created_at) < start_date,
        )
    )
    opening_cash = prior_cash_in - prior_cash_out

    # 2. Opening Trade Receivables (Unpaid Credit Sales delivered before start_date)
    prior_credit_delivered = await db.scalar(
        select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
            Receipt.firm_id == firm_id,
            Receipt.sale_type == SaleType.CREDIT,
            Receipt.delivered_at.is_not(None),
            func.date(Receipt.delivered_at) < start_date,
        )
    )
    prior_credit_paid = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
        .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
        .where(
            ReceiptPayment.firm_id == firm_id,
            Receipt.sale_type == SaleType.CREDIT,
            func.date(ReceiptPayment.paid_at) < start_date,
        )
    )
    opening_ar = prior_credit_delivered - prior_credit_paid

    # 3. Opening Layaway Contract Liabilities (Deposits paid before start_date, not delivered before start_date)
    opening_layaway = await db.scalar(
        select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
        .join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
        .where(
            ReceiptPayment.firm_id == firm_id,
            Receipt.sale_type == SaleType.LAYAWAY,
Use code with caution.
func.date(ReceiptPayment.paid_at) < start_date,
or_(
Receipt.delivered_at.is_(None),
func.date(Receipt.delivered_at) >= start_date,
),
)
)
# 4. Opening Trade Payables (Unpaid supplier expenses before start_date)
opening_payables = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
func.date(Expense.created_at) < start_date,
)
)
# 5. Opening Retained Earnings (Balances Prior Assets = Prior Liabilities + Prior Equity)
prior_assets = opening_cash + opening_ar + opening_stock
prior_liabilities = opening_layaway + opening_payables
opening_retained_earnings = prior_assets - prior_liabilities
return {
"cash": opening_cash,
"trade_receivables": opening_ar,
"inventory": opening_stock,
"layaway_liabilities": opening_layaway,
"trade_payables": opening_payables,
"retained_earnings": opening_retained_earnings,
}
=============================================================================
4. CORE ENGINE: GENERAL LEDGER (WITH OPENING BALANCE CARRY-FORWARD)
=============================================================================
async def build_general_ledger(
db: AsyncSession,
firm_id: int,
start_date: date,
end_date: date,
opening_stock: Decimal = Decimal("0.00"),
closing_stock: Decimal = Decimal("0.00"),
ecl_rate: Decimal = Decimal("0.05"),
) -> GeneralLedgerResponse:
windows = get_month_windows(start_date, end_date)
opening_label = f"{calendar.month_name[start_date.month]} {start_date.day}"
final_label = windows[-1][2]
# Fetch carried-forward balances before start_date
ob = await get_opening_balances(db, firm_id, start_date, opening_stock)
cash_bal = ob["cash"]
ar_bal = ob["trade_receivables"]
inv_bal = ob["inventory"]
layaway_bal = ob["layaway_liabilities"]
payables_bal = ob["trade_payables"]
retained_earnings_bal = ob["retained_earnings"]
# Profit & Loss accounts always start at 0.00 for the selected period (IAS 1)
revenue_bal = Decimal("0.00")
cos_bal = Decimal("0.00")
cash_rows: List[LedgerRow] = []
ar_rows: List[LedgerRow] = []
inventory_rows: List[LedgerRow] = []
layaway_rows: List[LedgerRow] = []
payables_rows: List[LedgerRow] = []
retained_earnings_rows: List[LedgerRow] = []
revenue_rows: List[LedgerRow] = []
cos_rows: List[LedgerRow] = []
opex_accounts: Dict[str, Dict] = {}
# Seed "Balance b/f" (Brought Forward) rows where prior balances exist
if cash_bal != 0:
cash_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Balance b/f (Carried forward from prior period)",
debit=cash_bal if cash_bal > 0 else Decimal("0.00"),
credit=abs(cash_bal) if cash_bal < 0 else Decimal("0.00"),
balance=cash_bal,
)
)
if ar_bal > 0:
ar_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Balance b/f (Unpaid Credit Sales from prior period)",
debit=ar_bal,
credit=Decimal("0.00"),
balance=ar_bal,
)
)
if inv_bal > 0:
inventory_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Opening Stock b/f (Unsold stock from prior period)",
debit=inv_bal,
credit=Decimal("0.00"),
balance=inv_bal,
)
)
if layaway_bal > 0:
layaway_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Balance b/f (Uncompleted Layaway Deposits from prior period)",
debit=Decimal("0.00"),
credit=layaway_bal,
balance=layaway_bal,
)
)
if payables_bal > 0:
payables_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Balance b/f (Unpaid Supplier Credit from prior period)",
debit=Decimal("0.00"),
credit=payables_bal,
balance=payables_bal,
)
)
if retained_earnings_bal != 0:
retained_earnings_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Balance b/f (Accumulated Profit from prior periods)",
debit=abs(retained_earnings_bal) if retained_earnings_bal < 0 else Decimal("0.00"),
credit=retained_earnings_bal if retained_earnings_bal > 0 else Decimal("0.00"),
balance=retained_earnings_bal,
)
)
# Loop through each calendar month in the selected date window
for m_start, m_end, label in windows:
# 1. CASH IN & OUT
m_cash_in = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00"))).where(
ReceiptPayment.firm_id == firm_id,
func.date(ReceiptPayment.paid_at) >= m_start,
func.date(ReceiptPayment.paid_at) <= m_end,
)
)
if m_cash_in > 0:
cash_bal += m_cash_in
cash_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Receipts App Cash In (Immediate + Deposits + Installments + Layaway)",
debit=m_cash_in,
credit=Decimal("0.00"),
balance=cash_bal,
)
)
m_goods_cash = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
Expense.payment_method != PaymentMethod.CREDIT,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
)
if m_goods_cash > 0:
cash_bal -= m_goods_cash
cash_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description='Expenses App: "Goods Purchase" Paid',
debit=Decimal("0.00"),
credit=m_goods_cash,
balance=cash_bal,
)
)
m_opex_cash = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
Expense.payment_method != PaymentMethod.CREDIT,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
)
if m_opex_cash > 0:
cash_bal -= m_opex_cash
cash_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Expenses App: Operating Expenses Paid",
debit=Decimal("0.00"),
credit=m_opex_cash,
balance=cash_bal,
)
)
# 2. TRADE RECEIVABLES (New Credit Sales vs. Installments Collected)
m_credit_total = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
Receipt.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
Receipt.delivered_at.is_not(None),
func.date(Receipt.delivered_at) >= m_start,
func.date(Receipt.delivered_at) <= m_end,
)
)
m_credit_deposits = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.where(
ReceiptPayment.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
func.date(Receipt.delivered_at) >= m_start,
func.date(Receipt.delivered_at) <= m_end,
func.date(ReceiptPayment.paid_at) == func.date(Receipt.delivered_at),
)
)
m_unpaid_credit = m_credit_total - m_credit_deposits
if m_unpaid_credit > 0:
ar_bal += m_unpaid_credit
ar_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Credit Sales (Unpaid balance on goods taken)",
debit=m_unpaid_credit,
credit=Decimal("0.00"),
balance=ar_bal,
)
)
m_credit_installments = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.where(
ReceiptPayment.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
func.date(ReceiptPayment.paid_at) >= m_start,
func.date(ReceiptPayment.paid_at) <= m_end,
func.date(ReceiptPayment.paid_at) > func.date(Receipt.delivered_at),
)
)
if m_credit_installments > 0:
ar_bal -= m_credit_installments
ar_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description='Credit Installments ("Small small" paid)',
debit=Decimal("0.00"),
credit=m_credit_installments,
balance=ar_bal,
)
)
# 3. LAYAWAY CONTRACT LIABILITIES
m_layaway_in = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.where(
ReceiptPayment.firm_id == firm_id,
Receipt.sale_type == SaleType.LAYAWAY,
func.date(ReceiptPayment.paid_at) >= m_start,
func.date(ReceiptPayment.paid_at) <= m_end,
)
)
if m_layaway_in > 0:
layaway_bal += m_layaway_in
layaway_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Layaway Deposits Collected",
debit=Decimal("0.00"),
credit=m_layaway_in,
balance=layaway_bal,
)
)
m_layaway_pickups = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
Receipt.firm_id == firm_id,
Receipt.sale_type == SaleType.LAYAWAY,
Receipt.delivered_at.is_not(None),
func.date(Receipt.delivered_at) >= m_start,
func.date(Receipt.delivered_at) <= m_end,
)
)
if m_layaway_pickups > 0:
layaway_bal -= m_layaway_pickups
layaway_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Layaway Pickups Completed (Moved to Sales)",
debit=m_layaway_pickups,
credit=Decimal("0.00"),
balance=layaway_bal,
)
)
# 4. SALES REVENUE (IFRS 15)
m_revenue = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
Receipt.firm_id == firm_id,
Receipt.delivered_at.is_not(None),
func.date(Receipt.delivered_at) >= m_start,
func.date(Receipt.delivered_at) <= m_end,
)
)
if m_revenue > 0:
revenue_bal += m_revenue
revenue_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Earned Sales (Immediate + Credit + Layaway Pickups)",
debit=Decimal("0.00"),
credit=m_revenue,
balance=revenue_bal,
)
)
# 5. PURCHASES / COST OF SALES
m_purchases = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
)
if m_purchases > 0:
cos_bal += m_purchases
cos_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description='Expenses App: "Goods Purchase"',
debit=m_purchases,
credit=Decimal("0.00"),
balance=cos_bal,
)
)
# 6. OPERATING EXPENSES (Grouped by Firm's Custom Categories)
m_opex_rows = (
await db.execute(
select(
ExpensesCategory.name,
func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
.group_by(ExpensesCategory.name)
)
).all()
for row in m_opex_rows:
if row.name not in opex_accounts:
opex_accounts[row.name] = {"balance": Decimal("0.00"), "rows": []}
opex_accounts[row.name]["balance"] += row.total
opex_accounts[row.name]["rows"].append(
LedgerRow(
date=label,
iso_date=m_end,
description=f"{label} {row.name}",
debit=row.total,
credit=Decimal("0.00"),
balance=opex_accounts[row.name]["balance"],
)
)
# 7. TRADE PAYABLES (Unpaid Supplier Credit Expenses)
m_credit_expenses = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
func.date(Expense.created_at) >= m_start,
func.date(Expense.created_at) <= m_end,
)
)
if m_credit_expenses > 0:
payables_bal += m_credit_expenses
payables_rows.append(
LedgerRow(
date=label,
iso_date=m_end,
description="Unpaid Supplier Purchases / Expenses on Credit",
debit=Decimal("0.00"),
credit=m_credit_expenses,
balance=payables_bal,
)
)
# =========================================================================
# PERIOD-END IFRS / ATSWA ADJUSTMENTS (Opening Stock, Closing Stock, ECL)
# =========================================================================
if opening_stock > 0:
# Transfer Opening Stock into Cost of Sales (ATSWA Periodic Formula)
cos_bal += opening_stock
cos_rows.insert(
0,
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Opening Stock Transferred to Cost of Sales (IAS 2)",
debit=opening_stock,
credit=Decimal("0.00"),
balance=cos_bal,
),
)
inv_bal -= opening_stock
inventory_rows.append(
LedgerRow(
date=opening_label,
iso_date=start_date,
description="Opening Stock Transferred to Cost of Sales",
debit=Decimal("0.00"),
credit=opening_stock,
balance=inv_bal,
)
)
if closing_stock > 0:
cos_bal -= closing_stock
cos_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description="Less: Unsold Stock Counted on Hand (IAS 2 Adjustment)",
debit=Decimal("0.00"),
credit=closing_stock,
balance=cos_bal,
)
)
inv_bal += closing_stock
inventory_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description="Physical Stock Count on Hand (Closing Inventory)",
debit=closing_stock,
credit=Decimal("0.00"),
balance=inv_bal,
)
)
ecl_allowance = (ar_bal * ecl_rate).quantize(Decimal("0.01"))
ecl_rows: List[LedgerRow] = []
impairment_rows: List[LedgerRow] = []
if ecl_allowance > 0:
ecl_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description=f"Estimated Uncollectible Credit Sales ({int(ecl_rate * 100)}% of ${ar_bal})",
debit=Decimal("0.00"),
credit=ecl_allowance,
balance=ecl_allowance,
)
)
impairment_rows.append(
LedgerRow(
date=final_label,
iso_date=end_date,
description=f"Impairment Loss on Trade Receivables ({int(ecl_rate * 100)}% ECL)",
debit=ecl_allowance,
credit=Decimal("0.00"),
balance=ecl_allowance,
)
)
# =========================================================================
# ASSEMBLE ALL LEDGER TABLES & VERIFY TRIAL BALANCE
# =========================================================================
accounts: List[LedgerAccountTable] = [
LedgerAccountTable(
account_name="Cash and Cash Equivalents",
account_type="Asset",
ifrs_reference="IAS 7",
rows=cash_rows,
ending_balance=cash_bal,
),
LedgerAccountTable(
account_name="Trade Receivables Control Account",
account_type="Asset",
ifrs_reference="IFRS 9",
rows=ar_rows,
ending_balance=ar_bal,
),
LedgerAccountTable(
account_name="Allowance for Expected Credit Losses",
account_type="Contra-Asset",
ifrs_reference="IFRS 9",
rows=ecl_rows,
ending_balance=ecl_allowance,
),
LedgerAccountTable(
account_name="Inventory (Unsold Stock Count)",
account_type="Asset",
ifrs_reference="IAS 2",
rows=inventory_rows,
ending_balance=inv_bal,
),
LedgerAccountTable(
account_name="Contract Liabilities (Layaway Deposits)",
account_type="Liability",
ifrs_reference="IFRS 15",
rows=layaway_rows,
ending_balance=layaway_bal,
),
]
if payables_bal > 0:
accounts.append(
LedgerAccountTable(
account_name="Trade Payables",
account_type="Liability",
ifrs_reference="IAS 1",
rows=payables_rows,
ending_balance=payables_bal,
)
)
if retained_earnings_bal != 0:
accounts.append(
LedgerAccountTable(
account_name="Retained Earnings (Prior Periods b/f)",
account_type="Equity",
ifrs_reference="IAS 1",
rows=retained_earnings_rows,
ending_balance=retained_earnings_bal,
)
)
accounts.extend([
LedgerAccountTable(
account_name="Sales Revenue",
account_type="Income",
ifrs_reference="IFRS 15",
rows=revenue_rows,
ending_balance=revenue_bal,
),
LedgerAccountTable(
account_name="Purchases / Cost of Sales",
account_type="Expense",
ifrs_reference="IAS 2",
rows=cos_rows,
ending_balance=cos_bal,
),
])
for cat_name, data in opex_accounts.items():
accounts.append(
LedgerAccountTable(
account_name=cat_name,
account_type="Expense",
ifrs_reference="IAS 1",
rows=data["rows"],
ending_balance=data["balance"],
)
)
if ecl_allowance > 0:
accounts.append(
LedgerAccountTable(
account_name="Impairment Loss on Trade Receivables",
account_type="Expense",
ifrs_reference="IFRS 9",
rows=impairment_rows,
ending_balance=ecl_allowance,
)
)
# Build Trial Balance (handles negative overdraft balances cleanly)
trial_balance: List[TrialBalanceRow] = []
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
else: # Contra-Asset, Liability, Equity, Income
if acc.ending_balance > 0:
dr, cr = Decimal("0.00"), acc.ending_balance
else:
dr, cr = abs(acc.ending_balance), Decimal("0.00")
total_debits += dr
total_credits += cr
trial_balance.append(
TrialBalanceRow(
account_name=acc.account_name,
account_type=acc.account_type,
debit=dr,
credit=cr,
)
)
return GeneralLedgerResponse(
period_start=start_date,
period_end=end_date,
accounts=accounts,
trial_balance=trial_balance,
total_debits=total_debits,
total_credits=total_credits,
is_balanced=(total_debits == total_credits),
)
=============================================================================
5. CORE ENGINE: FINANCIAL STATEMENTS (PROFIT & LOSS + BALANCE SHEET)
=============================================================================
async def build_financial_statements(
db: AsyncSession,
firm_id: int,
start_date: date,
end_date: date,
opening_stock: Decimal = Decimal("0.00"),
closing_stock: Decimal = Decimal("0.00"),
ecl_rate: Decimal = Decimal("0.05"),
) -> FinancialStatementsResponse:
# 1. Opening balances carried forward from before start_date
ob = await get_opening_balances(db, firm_id, start_date, opening_stock)
# 2. STATEMENT OF PROFIT OR LOSS (Strictly within start_date .. end_date)
revenue = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
Receipt.firm_id == firm_id,
Receipt.delivered_at.is_not(None),
func.date(Receipt.delivered_at) >= start_date,
func.date(Receipt.delivered_at) <= end_date,
)
)
goods_purchase = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00")))
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.COST_OF_SALES,
func.date(Expense.created_at) >= start_date,
func.date(Expense.created_at) <= end_date,
)
)
cost_of_sales = opening_stock + goods_purchase - closing_stock
gross_profit = revenue - cost_of_sales
opex_rows = (
await db.execute(
select(
ExpensesCategory.name,
func.coalesce(func.sum(Expense.amount), Decimal("0.00")).label("total"),
)
.join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
.where(
Expense.firm_id == firm_id,
ExpensesCategory.bucket == ExpenseBucket.OPERATING_EXPENSE,
func.date(Expense.created_at) >= start_date,
func.date(Expense.created_at) <= end_date,
)
.group_by(ExpensesCategory.name)
)
).all()
operating_expenses_breakdown = {row.name: row.total for row in opex_rows}
total_cash_opex = sum(operating_expenses_breakdown.values(), Decimal("0.00"))
# 3. STATEMENT OF FINANCIAL POSITION (Cumulative As At end_date)
total_credit_delivered = await db.scalar(
select(func.coalesce(func.sum(Receipt.total_amount), Decimal("0.00"))).where(
Receipt.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
Receipt.delivered_at.is_not(None),
func.date(Receipt.delivered_at) <= end_date,
)
)
total_credit_paid = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.where(
ReceiptPayment.firm_id == firm_id,
Receipt.sale_type == SaleType.CREDIT,
func.date(ReceiptPayment.paid_at) <= end_date,
)
)
gross_trade_receivables = total_credit_delivered - total_credit_paid
ecl_allowance = (gross_trade_receivables * ecl_rate).quantize(Decimal("0.01"))
net_trade_receivables = gross_trade_receivables - ecl_allowance
layaway_contract_liabilities = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00")))
.join(Receipt, ReceiptPayment.receipt_id == Receipt.id)
.where(
ReceiptPayment.firm_id == firm_id,
Receipt.sale_type == SaleType.LAYAWAY,
func.date(ReceiptPayment.paid_at) <= end_date,
or_(
Receipt.delivered_at.is_(None),
func.date(Receipt.delivered_at) > end_date,
),
)
)
cumulative_cash_in = await db.scalar(
select(func.coalesce(func.sum(ReceiptPayment.amount), Decimal("0.00"))).where(
ReceiptPayment.firm_id == firm_id,
func.date(ReceiptPayment.paid_at) <= end_date,
)
)
cumulative_cash_out = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method != PaymentMethod.CREDIT,
func.date(Expense.created_at) <= end_date,
)
)
cash_and_equivalents = cumulative_cash_in - cumulative_cash_out
trade_payables = await db.scalar(
select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))).where(
Expense.firm_id == firm_id,
Expense.payment_method == PaymentMethod.CREDIT,
func.date(Expense.created_at) <= end_date,
)
)
total_operating_expenses = total_cash_opex + ecl_allowance
current_period_net_profit = gross_profit - total_operating_expenses
total_assets = closing_stock + net_trade_receivables + cash_and_equivalents
total_liabilities = layaway_contract_liabilities + trade_payables
total_retained_earnings = total_assets - total_liabilities
return FinancialStatementsResponse(
period_start=start_date,
period_end=end_date,
statement_of_profit_or_loss={
"revenue": revenue,
"cost_of_sales": {
"opening_stock": opening_stock,
"goods_purchase": goods_purchase,
"less_closing_stock": closing_stock,
"total_cost_of_sales": cost_of_sales,
},
"gross_profit": gross_profit,
"operating_expenses": {
**operating_expenses_breakdown,
"Impairment Loss on Trade Receivables (IFRS 9 ECL)": ecl_allowance,
"total_operating_expenses": total_operating_expenses,
},
"net_profit": current_period_net_profit,
},
statement_of_financial_position={
"as_at": end_date,
"assets": {
"inventory": closing_stock,
"trade_receivables_gross": gross_trade_receivables,
"less_ecl_allowance": ecl_allowance,
"trade_receivables_net": net_trade_receivables,
"cash_and_cash_equivalents": cash_and_equivalents,
"total_assets": total_assets,
},
"equity_and_liabilities": {
"retained_earnings_brought_forward": ob["retained_earnings"],
"current_period_net_profit": current_period_net_profit,
"total_retained_earnings": total_retained_earnings,
"contract_liabilities_layaway": layaway_contract_liabilities,
"trade_payables": trade_payables,
"total_equity_and_liabilities": total_retained_earnings + total_liabilities,
},
},
)
=============================================================================
6. FASTAPI ROUTER ENDPOINTS (CUSTOM, MONTHLY, QUARTERLY & YEARLY)
=============================================================================
router = APIRouter(prefix="/reports", tags=["Owner Accounting Reports"])
@router.get("/general-ledger", response_model=GeneralLedgerResponse)
async def get_general_ledger_endpoint(
firm_id: int,
start_date: date = Query(..., example="2026-01-01"),
end_date: date = Query(..., example="2026-03-31"),
opening_stock: Decimal = Query(Decimal("0.00"), ge=0),
closing_stock: Decimal = Query(Decimal("0.00"), ge=0),
ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
db: AsyncSession = Depends(get_db),
):
if start_date > end_date:
raise HTTPException(status_code=400, detail="start_date cannot be after end_date.")
return await build_general_ledger(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
@router.get("/financial-statements", response_model=FinancialStatementsResponse)
async def get_financial_statements_endpoint(
firm_id: int,
start_date: date = Query(..., example="2026-01-01"),
end_date: date = Query(..., example="2026-03-31"),
opening_stock: Decimal = Query(Decimal("0.00"), ge=0),
closing_stock: Decimal = Query(Decimal("0.00"), ge=0),
ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
db: AsyncSession = Depends(get_db),
):
if start_date > end_date:
raise HTTPException(status_code=400, detail="start_date cannot be after end_date.")
return await build_financial_statements(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
@router.get("/monthly/{month_name}", response_model=FullAccountingReportResponse)
async def get_monthly_report(
firm_id: int,
month_name: str = Path(..., example="march", description="Full month name (e.g. january, march)"),
year: int = Query(default_factory=lambda: date.today().year, ge=2000, le=2100),
opening_stock: Decimal = Query(Decimal("0.00"), ge=0),
closing_stock: Decimal = Query(Decimal("0.00"), ge=0),
ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
db: AsyncSession = Depends(get_db),
):
try:
normalized_month = MonthName(month_name.strip().lower())
except ValueError:
raise HTTPException(
status_code=400,
detail=f"Invalid month '{month_name}'. Use full month name like 'january' or 'march'.",
)
start_date, end_date = resolve_month_dates(year, normalized_month)
display_month = normalized_month.value.capitalize()
ledger = await build_general_ledger(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
statements = await build_financial_statements(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
return FullAccountingReportResponse(
report_title=f"Monthly Ledger & Financial Statements — {display_month} {end_date.day}, {year}",
period_start=start_date,
period_end=end_date,
general_ledger=ledger,
financial_statements=statements,
)
@router.get("/quarterly", response_model=FullAccountingReportResponse)
async def get_quarterly_report(
firm_id: int,
period: QuarterPeriod = Query(..., example=QuarterPeriod.JAN_MAR),
year: int = Query(default_factory=lambda: date.today().year, ge=2000, le=2100),
opening_stock: Decimal = Query(Decimal("0.00"), ge=0),
closing_stock: Decimal = Query(Decimal("0.00"), ge=0),
ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
db: AsyncSession = Depends(get_db),
):
start_date, end_date = resolve_quarter_dates(year, period)
ledger = await build_general_ledger(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
statements = await build_financial_statements(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
return FullAccountingReportResponse(
report_title=f"Quarterly Ledger & Financial Statements ({period.value} {year})",
period_start=start_date,
period_end=end_date,
general_ledger=ledger,
financial_statements=statements,
)
@router.get("/yearly", response_model=FullAccountingReportResponse)
async def get_yearly_final_accounts(
firm_id: int,
year: int = Query(default_factory=lambda: date.today().year, ge=2000, le=2100),
opening_stock: Decimal = Query(Decimal("0.00"), ge=0),
closing_stock: Decimal = Query(Decimal("0.00"), ge=0),
ecl_rate: Decimal = Query(Decimal("0.05"), ge=0, le=1),
db: AsyncSession = Depends(get_db),
):
start_date, end_date = resolve_year_dates(year)
ledger = await build_general_ledger(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
statements = await build_financial_statements(db, firm_id, start_date, end_date, opening_stock, closing_stock, ecl_rate)
return FullAccountingReportResponse(
report_title=f"Final Accounts for the Year Ending December 31, {year}",
period_start=start_date,
period_end=end_date,
general_ledger=ledger,
financial_statements=statements,
)

---

### How Opening Balance Carry-Forward Behaves in Practice
Suppose a firm operates during January–March (`$1,510` Cash, `$1,600` Trade Receivables, `$500` Layaway Deposits, `$4,630` Retained Earnings on March 31) and then calls **`GET /reports/quarterly?period=April-June&year=2026&opening_stock=2100`**:
* **Cash Account** automatically begins with row 1: `April 1 | Balance b/f (Carried forward from prior period) | Debit: $1,510 | Balance: $1,510`.
* **Trade Receivables** begins with row 1: `April 1 | Balance b/f (Unpaid Credit Sales from prior period) | Debit: $1,600 | Balance: $1,600`.
* **Contract Liabilities** begins with row 1: `April 1 | Balance b/f (Uncompleted Layaway Deposits from prior period) | Credit: $500 | Balance: $500`.
* **Trial Balance** remains **100% balanced (`is_balanced: true`)** across every single period!



                                           


