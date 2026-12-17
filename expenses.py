# api/models/expenses.py

class Expense(SQLModel, table=True):
    """
    One recorded business expense.

    Dual-currency support (Liberia):
        - `currency` / `amount` / `exchange_rate` — what the cashier
          entered (e.g. 15,000 LRD at 190 LRD/USD).
        - `base_currency` / `amount_base` — the accounting value in
          the firm's base currency (e.g. 78.95 USD).

    Ghana and Nigeria (single-currency firms):
        - `currency == base_currency`
        - `exchange_rate` is NULL
        - `amount == amount_base`

    `months_covered` > 1 indicates a prepaid expense (e.g. 12 months
    of shop rent paid upfront). The `monthly_amortized_amount` on
    the response amortizes `amount_base` across the periods it
    covers — for a Liberia firm paying rent in LRD, the accounting
    view is USD, the cash flow was LRD.
    """

    __tablename__ = "expenses"

    id: int | None = Field(default=None, primary_key=True)

    firm_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("firms.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    branch_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("branches.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    category_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("expenses_categories.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
    )

    # ------------------------------------------------------------------
    # Dual-currency amounts
    # ------------------------------------------------------------------
    currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
        # "USD" (base), "LRD", "GHS", "NGN"
    )
    amount: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
        # Value entered by the cashier in `currency`
    )
    exchange_rate: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(19, 6), nullable=True),
        # NULL when currency == base_currency
    )

    base_currency: Currency = Field(
        sa_column=Column(String(3), nullable=False),
        # Always firm.base_currency
    )
    amount_base: Decimal = Field(
        sa_column=Column(Numeric(12, 2), nullable=False),
        # Accounting value in base currency
    )

    payment_method: ExpensePaymentMethod = Field(
        default=ExpensePaymentMethod.CASH,
        sa_column=Column(
            String(20),
            nullable=False,
            server_default=ExpensePaymentMethod.CASH.value,
        ),
    )
    months_covered: int = Field(
        default=1,
        sa_column=Column(
            Integer, nullable=False, server_default="1",
        ),
    )
    is_recurring_instance: bool = Field(
        default=False,
        sa_column=Column(
            Integer, nullable=False, server_default="0",
        ),
    )

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    # Relationships
    firm: "Firm" = Relationship(back_populates="expenses")
    branch: "Branch" = Relationship(back_populates="expenses")
    category: ExpensesCategory = Relationship(back_populates="expenses")




# api/expenses/schemas.py

class ExpenseCreate(BaseModel):
    """
    Record an expense for a branch.

    `firm_slug` and `branch_slug` come from the URL.

    Currency rules:
        - `currency` defaults to the firm's base currency.
        - Ghana (GHS) and Nigeria (NGN): `currency` must equal
          `firm.base_currency`. `daily_exchange_rate` must not be
          supplied.
        - Liberia (base USD): `currency` can be USD (base) or LRD
          (foreign). If LRD, `daily_exchange_rate` is required.
    """
    model_config = ConfigDict(extra="forbid")

    category_id: int = Field(..., gt=0)
    amount: Decimal = Field(..., gt=0, max_digits=12, decimal_places=2)
    currency: Currency | None = None      # defaults to firm.base_currency
    daily_exchange_rate: Decimal | None = Field(None, gt=0)
    payment_method: ExpensePaymentMethod = ExpensePaymentMethod.CASH
    months_covered: int = Field(default=1, ge=1, le=24)
    created_at: datetime | None = None


class ExpenseRead(BaseModel):
    """
    One expense row.

    Currency fields:
        - `currency` / `amount` / `exchange_rate` — what the cashier
          entered.
        - `base_currency` / `amount_base` — the accounting value in
          the firm's base currency.

    For single-currency firms, `currency == base_currency`,
    `exchange_rate` is null, and `amount == amount_base`.
    """
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    branch_id: int
    category_id: int

    created_at: datetime

    branch_no: str | None = None
    category_name: str | None = None

    # Dual-currency amounts
    currency: Currency
    amount: Decimal
    exchange_rate: Decimal | None = None
    base_currency: Currency
    amount_base: Decimal

    payment_method: ExpensePaymentMethod
    months_covered: int
    monthly_amortized_amount: Decimal
    is_recurring_instance: bool

    @field_serializer("amount", "amount_base", "monthly_amortized_amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"

    @field_serializer("exchange_rate")
    def serialize_rate(self, v: Decimal | None) -> str | None:
        return None if v is None else f"{v:.6f}"


class ExpenseListRead(BaseModel):
    """List envelope. Adds both total_amount and total_amount_base."""
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    branch_id: int | None = None
    branch_no: str | None = None

    base_currency: Currency
    total: int
    total_amount_base: Decimal      # sum of amount_base across rows
    expenses: list[ExpenseRead]

    @field_serializer("total_amount_base")
    def serialize_total(self, v: Decimal) -> str:
        return f"{v:.2f}"




"""Expense helpers."""

from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException, status

from api.core.country import (
    COUNTRY_ALLOWED_CURRENCIES,
    Currency,
)


def money(v: Decimal) -> Decimal:
    """Round to 2 dp using HALF_UP (accounting convention)."""
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def resolve_expense_currency_and_rate(
    *,
    firm_country,
    base_currency: Currency,
    chosen_currency: Currency | None,
    provided_rate: Decimal | None,
) -> tuple[Currency, Decimal | None]:
    """
    Resolve the expense's currency and exchange rate.

    Rules:
        - `chosen_currency` defaults to the firm's base currency.
        - Must be in COUNTRY_ALLOWED_CURRENCIES[firm.country].
        - If chosen == base: rate is None (no conversion).
        - If chosen != base: `provided_rate` is required (cashier
          enters the live LRD rate for Liberia).

    Raises 400 if:
        - currency not allowed for this country
        - currency != base and no rate supplied
        - currency == base and a rate was supplied (redundant)
    """
    currency = chosen_currency or base_currency

    allowed = COUNTRY_ALLOWED_CURRENCIES[firm_country]
    if currency not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"{currency.value} is not allowed for expenses "
                f"in {firm_country.value}."
            ),
        )

    if currency == base_currency:
        if provided_rate is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"daily_exchange_rate must not be provided when "
                    f"currency is {currency.value} (the firm's base "
                    f"currency). No conversion is needed."
                ),
            )
        return currency, None

    # Foreign currency
    if not provided_rate or provided_rate <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"daily_exchange_rate is required when currency is "
                f"{currency.value}."
            ),
        )

    return currency, provided_rate


def convert_amount_to_base(
    amount: Decimal,
    rate: Decimal | None,
) -> Decimal:
    """
    Convert a foreign amount to base using the exchange rate.

    `None` rate means "same currency" — return amount unchanged.
    Foreign: divide by rate (e.g. 15000 LRD / 190 = 78.95 USD).
    """
    if rate is None or rate == Decimal("1.000000"):
        return money(amount)
    return money(amount / rate)


def monthly_amortized_amount(
    amount_base: Decimal,
    months_covered: int,
) -> Decimal:
    """
    Compute the per-month cost of an expense spread over
    `months_covered`.

    Operates on `amount_base` — the accounting value.
    A 12-month rent of 1200.00 USD → 100.00 USD/month.
    """
    if months_covered <= 0:
        return money(amount_base)
    return money(amount_base / Decimal(months_covered))


RECURRING_KEYWORDS = ("rent", "salary", "salaries", "wage", "wages")


def infer_recurring(name: str) -> bool:
    """True if the category name looks like a known recurring expense."""
    lowered = name.lower()
    return any(word in lowered for word in RECURRING_KEYWORDS)



# api/expenses/builders.py

from api.expenses.helpers import monthly_amortized_amount
from api.expenses.schemas import CategoryRead, ExpenseRead
from api.models.expenses import Expense, ExpensesCategory
from api.models.firm import Branch


def to_category_read(category: ExpensesCategory) -> CategoryRead:
    return CategoryRead.model_validate(category)


def to_expense_read(
    expense: Expense,
    *,
    branch: Branch | None = None,
    category: ExpensesCategory | None = None,
) -> ExpenseRead:
    """
    Assemble an ExpenseRead with denormalized context.

    `monthly_amortized_amount` is computed from `amount_base` — the
    accounting value. For a Liberia firm paying rent in LRD, the
    amortized view is in USD (base), not LRD.
    """
    read = ExpenseRead.model_validate(expense)

    read.monthly_amortized_amount = monthly_amortized_amount(
        expense.amount_base, expense.months_covered,
    )

    if branch is not None:
        read.branch_no = branch.branch_no

    if category is not None:
        read.category_name = category.name

    return read




async def create_expense_record(
    firm_slug: str,
    branch_slug: str,
    data: ExpenseCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> CreateExpenseResponse:
    """
    Record an expense for a branch of a firm.

    Currency rules:
        - Ghana (GHS) / Nigeria (NGN): single currency, no rate.
        - Liberia (base USD): can pay in USD (no rate) or LRD
          (rate required).

    The expense stores both the cash amount (`amount` + `currency`)
    and the accounting value (`amount_base` + `base_currency`).
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    # ------------------------------------------------------------------
    # 1. Resolve branch
    # ------------------------------------------------------------------
    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    bid = branch_id_of(branch)

    # ------------------------------------------------------------------
    # 2. Resolve category
    # ------------------------------------------------------------------
    category = await get_category_by_id_in_firm(
        db, fid, data.category_id,
    )

    if (
        category.bucket == ExpenseBucket.COST_OF_SALES
        and data.months_covered > 1
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Goods Purchase expenses cannot be spread across "
                "multiple months. Set months_covered=1."
            ),
        )

    # ------------------------------------------------------------------
    # 3. Resolve currency + rate
    # ------------------------------------------------------------------
    currency, rate = resolve_expense_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.currency,
        provided_rate=data.daily_exchange_rate,
    )

    # ------------------------------------------------------------------
    # 4. Compute base amount
    # ------------------------------------------------------------------
    amount_base = convert_amount_to_base(data.amount, rate)

    # ------------------------------------------------------------------
    # 5. Build + persist
    # ------------------------------------------------------------------
    expense = Expense(
        firm_id=fid,
        branch_id=bid,
        category_id=category_id_of(category),
        currency=currency,
        amount=data.amount,
        exchange_rate=rate,
        base_currency=firm.base_currency,
        amount_base=amount_base,
        payment_method=data.payment_method,
        months_covered=data.months_covered,
        is_recurring_instance=category.is_recurring,
        created_at=data.created_at or _utcnow(),
    )
    db.add(expense)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after expense IntegrityError: "
                "firm_id=%s", fid,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The expense conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after expense flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing expense: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to record expense. "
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
                "Rollback attempt failed after commit error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Expense commit failed or has an uncertain outcome: "
            "firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The expense recording could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(expense)
    except Exception:
        logger.exception(
            "Failed to refresh expense after create: firm_id=%s", fid,
        )

    logger.info(
        "Expense recorded: id=%s firm_id=%s branch_id=%s "
        "category_id=%s amount=%s %s amount_base=%s %s "
        "exchange_rate=%s user_id=%s",
        expense.id, fid, bid, category_id_of(category),
        expense.amount, currency.value,
        expense.amount_base, firm.base_currency.value,
        rate if rate is not None else "none",
        current_user.id,
    )

    return CreateExpenseResponse(
        message="Expense recorded successfully.",
        expense=to_expense_read(
            expense, branch=branch, category=category,
        ),
    )


#Last updated 

async def create_expense_record(
    firm_slug: str,
    branch_slug: str,
    data: ExpenseCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> CreateExpenseResponse:
    """
    Record an expense for a branch of a firm.

    Currency rules (same as receipts):
        - `currency` defaults to the firm's base currency.
        - Ghana (GHS) / Nigeria (NGN): single currency, no rate.
        - Liberia (base USD): can pay in USD or LRD (rate required).

    `convert_to_base` and `resolve_currency_and_rate` come from
    `api.receipts.helpers` — same math, one implementation across
    both modules.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    # ------------------------------------------------------------------
    # 1. Resolve branch
    # ------------------------------------------------------------------
    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    bid = branch_id_of(branch)

    # ------------------------------------------------------------------
    # 2. Resolve category
    # ------------------------------------------------------------------
    category = await get_category_by_id_in_firm(
        db, fid, data.category_id,
    )

    if (
        category.bucket == ExpenseBucket.COST_OF_SALES
        and data.months_covered > 1
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Goods Purchase expenses cannot be spread across "
                "multiple months. Set months_covered=1."
            ),
        )

    # ------------------------------------------------------------------
    # 3. Resolve currency + rate (via receipts helper)
    # ------------------------------------------------------------------
    currency, rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.currency,
        provided_rate=data.daily_exchange_rate,
        context_label="expense",
    )

    # ------------------------------------------------------------------
    # 4. Convert to base (via receipts helper)
    # ------------------------------------------------------------------
    amount_base = convert_to_base(data.amount, rate)

    # ------------------------------------------------------------------
    # 5. Build + persist
    # ------------------------------------------------------------------
    expense = Expense(
        firm_id=fid,
        branch_id=bid,
        category_id=category_id_of(category),
        currency=currency,
        amount=data.amount,
        exchange_rate=rate,
        base_currency=firm.base_currency,
        amount_base=amount_base,
        payment_method=data.payment_method,
        months_covered=data.months_covered,
        is_recurring_instance=category.is_recurring,
        created_at=data.created_at or _utcnow(),
    )
    db.add(expense)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after expense IntegrityError: "
                "firm_id=%s", fid,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The expense conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after expense flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing expense: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to record expense. "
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
                "Rollback attempt failed after commit error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Expense commit failed or has an uncertain outcome: "
            "firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The expense recording could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(expense)
    except Exception:
        logger.exception(
            "Failed to refresh expense after create: firm_id=%s", fid,
        )

    logger.info(
        "Expense recorded: id=%s firm_id=%s branch_id=%s "
        "category_id=%s amount=%s %s amount_base=%s %s "
        "exchange_rate=%s user_id=%s",
        expense.id, fid, bid, category_id_of(category),
        expense.amount, currency.value,
        expense.amount_base, firm.base_currency.value,
        rate if rate is not None else "none",
        current_user.id,
    )

    return CreateExpenseResponse(
        message="Expense recorded successfully.",
        expense=to_expense_read(
            expense, branch=branch, category=category,
        ),
)



async def list_firm_expenses(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> ExpenseListRead:
    """
    List all expenses for a firm.

    Display fields per row:
        created_at, branch_no, category_name, amount_base, payment_method

    `amount_base` is always in `firm.base_currency` — even for Liberia
    firms paying in LRD, the row's amount_base is the USD equivalent.
    The frontend renders `amount_base` — not `amount` — for the
    accounting view.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    query = (
        select(Expense, Branch, ExpensesCategory)
        .join(Branch, col(Expense.branch_id) == col(Branch.id))
        .join(
            ExpensesCategory,
            col(Expense.category_id) == col(ExpensesCategory.id),
        )
        .where(col(Expense.firm_id) == fid)
        .order_by(col(Expense.created_at).desc())
    )

    try:
        result = await db.execute(query)
        rows = list(result.all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to list expenses firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load expenses. Please try again.",
        ) from exc

    total_amount_base = Decimal("0.00")
    expense_reads = []

    for expense, branch, category in rows:
        total_amount_base += expense.amount_base
        expense_reads.append(
            to_expense_read(expense, branch=branch, category=category),
        )

    return ExpenseListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total=len(expense_reads),
        total_amount_base=money(total_amount_base),
        expenses=expense_reads,
    )



class ExpenseListRead(BaseModel):
    """Firm-wide expense list. All amounts in firm's base currency."""
    firm_id: int
    firm_name: str
    firm_slug: str | None = None

    base_currency: Currency
    total: int
    total_amount_base: Decimal

    expenses: list[ExpenseRead]

    @field_serializer("total_amount_base")
    def serialize_total(self, v: Decimal) -> str:
        return f"{v:.2f}"






"""Expenses routes."""

from fastapi import APIRouter, status

from api.deps import CurrentUser, DBDep
from api.expenses.logics import (
    create_expense_category,
    create_expense_record,
    delete_expense_category,
    delete_expense_record,
    list_firm_expenses,
    list_firm_expenses_category,
    update_expense_category,
)
from api.expenses.schemas import (
    CategoryCreate,
    CategoryListRead,
    CategoryUpdate,
    CreateCategoryResponse,
    CreateExpenseResponse,
    DeleteCategoryResponse,
    DeleteExpenseResponse,
    ExpenseCreate,
    ExpenseListRead,
    UpdateCategoryResponse,
)


router = APIRouter(prefix="/firms/{firm_slug}", tags=["Expenses"])


# =============================================================================
# CATEGORIES — /firms/{firm_slug}/expenses-categories
# =============================================================================

@router.post(
    "/expenses-categories",
    response_model=CreateCategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an expense category",
)
async def create_category(
    firm_slug: str,
    data: CategoryCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await create_expense_category(
        firm_slug=firm_slug,
        data=data,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/expenses-categories",
    response_model=CategoryListRead,
    summary="List expense categories for a firm",
)
async def list_categories(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await list_firm_expenses_category(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
    )


@router.patch(
    "/expenses-categories/{category_id}",
    response_model=UpdateCategoryResponse,
    summary="Update an expense category (is_recurring only)",
)
async def update_category(
    firm_slug: str,
    category_id: int,
    data: CategoryUpdate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await update_expense_category(
        firm_slug=firm_slug,
        category_id=category_id,
        data=data,
        db=db,
        current_user=current_user,
    )


@router.delete(
    "/expenses-categories/{category_id}",
    response_model=DeleteCategoryResponse,
    summary="Delete an unused expense category",
)
async def delete_category(
    firm_slug: str,
    category_id: int,
    db: DBDep,
    current_user: CurrentUser,
):
    return await delete_expense_category(
        firm_slug=firm_slug,
        category_id=category_id,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# EXPENSES — /firms/{firm_slug}/branches/{branch_slug}/expenses (create)
# =============================================================================

@router.post(
    "/branches/{branch_slug}/expenses",
    response_model=CreateExpenseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record an expense for a branch",
)
async def create_expense(
    firm_slug: str,
    branch_slug: str,
    data: ExpenseCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await create_expense_record(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        data=data,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# EXPENSES — /firms/{firm_slug}/expenses (list, all branches)
# =============================================================================

@router.get(
    "/expenses",
    response_model=ExpenseListRead,
    summary="List all expenses for a firm",
)
async def list_expenses(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await list_firm_expenses(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# EXPENSES — /firms/{firm_slug}/expenses/{expense_id} (delete)
# =============================================================================

@router.delete(
    "/expenses/{expense_id}",
    response_model=DeleteExpenseResponse,
    summary="Delete an expense record",
)
async def delete_expense(
    firm_slug: str,
    expense_id: int,
    db: DBDep,
    current_user: CurrentUser,
):
    return await delete_expense_record(
        firm_slug=firm_slug,
        expense_id=expense_id,
        db=db,
        current_user=current_user,
    )













