async def search_debtors_by_phone_number(
    firm_slug: str,
    customer_phone: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> DebtorListRead:
    """
    Search for a debtor by phone number — returns the filtered list
    of open credit receipts for that customer.

    Endpoint: `GET /firms/{fs}/receivables/search/phone/{customer_phone}`

    This is functionally identical to
    `list_active_debtors(phone_number=customer_phone)` — it returns
    the same `DebtorListRead` shape with the same rows. The
    `/search/phone/{phone}` URL exists so the frontend's search box
    can post to a "search" prefix while the result page reuses the
    list component.

    Returns an empty `DebtorListRead` (total=0) when the phone has
    no open credit receipts — the frontend shows "no results"
    instead of a 404, because "this phone has no debts" is a valid
    search outcome, not an error.
    """
    # Delegate to the list — same query, same shape.
    return await list_active_debtors(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        phone_number=customer_phone,
    )




# api/receivables/routes.py

@router.get(
    "/firms/{firm_slug}/receivables/search/receipt/{receipt_no}",
    response_model=DebtorStatementRead,
    summary="Search for a debtor by receipt number",
)
async def search_by_receipt(
    firm_slug: str,
    receipt_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await search_debtors_by_receipt_no(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/firms/{firm_slug}/receivables/search/phone/{customer_phone}",
    response_model=DebtorListRead,
    summary="Search for a debtor's open credit receipts by phone number",
)
async def search_by_phone(
    firm_slug: str,
    customer_phone: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await search_debtors_by_phone_number(
        firm_slug=firm_slug,
        customer_phone=customer_phone,
        db=db,
        current_user=current_user,
    )




async def search_debtors_by_receipt_no(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> DebtorStatementRead:
    """
    Search for a debtor by receipt number.

    Endpoint: `GET /firms/{fs}/receivables/search/receipt/{receipt_no}`

    Resolves to the same `DebtorStatementRead` that
    `get_debtor_statement(receipt_no)` returns. The distinct URL
    exists so the frontend's search box can post to a "search"
    prefix, but the data and shape are identical.

    Error behavior:
        - 404 if the receipt doesn't exist for this firm.
        - 400 if the receipt is not a credit sale.
    """
    # Delegate directly — `get_debtor_statement` already does the
    # receipt lookup, credit-sale check, and statement assembly.
    return await get_debtor_statement(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )


#split deb read into 2 overdues and non
class DebtorRowRead(BaseModel):
    created_at: datetime
    branch_no: str | None = None
    customer_name: str
    customer_phone: str
    base_total: Decimal
    amount_paid: Decimal
    balance_due: Decimal
    receipt_no: str

    is_overdue: bool
    days_overdue: int          # > 0 when overdue; 0 otherwise
    days_remaining: int        # > 0 when not overdue & has due date; 0 otherwise

    @field_serializer("base_total", "amount_paid", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"



class DebtorListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency

    total: int
    overdue_count: int
    non_overdue_count: int

    overdue: list[DebtorRowRead]
    non_overdue: list[DebtorRowRead]




def days_remaining(due_date: date | None, today: date) -> int:
    """
    Days until the due date (positive) or 0 if already overdue / no due date.
    """
    if due_date is None:
        return 0
    delta = (due_date - today).days
    return delta if delta > 0 else 0



def days_overdue(due_date: date | None, today: date) -> int:
    if due_date is None:
        return 0
    delta = (today - due_date).days
    return delta if delta > 0 else 0




async def list_active_debtors(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    phone_number: str | None = None,
) -> DebtorListRead:
    """
    List open credit receipts, split into two buckets:

        - `overdue`      — receipts past their due date, sorted by
                           days_overdue DESC (oldest first)
        - `non_overdue`  — receipts with a due date in the future OR
                           no due date, sorted by days_remaining ASC
                           (due soonest first)

    Both buckets are returned in one response so the frontend renders
    the two sections without client-side partitioning.

    Optional `phone_number` filter narrows both buckets to one
    customer's open receipts.
    """
    firm, fid = await load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    today = date.today()

    # Build the query
    query = (
        select(Receipt)
        .where(
            col(Receipt.firm_id) == fid,
            col(Receipt.sale_type) == SaleType.CREDIT_SALE,
            col(Receipt.balance_due) > 0,
        )
    )

    if phone_number is not None:
        try:
            normalized_phone = normalize_phone_for_firm(
                phone_number, firm_country=firm.country,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid phone number: {exc}",
            ) from exc
        query = query.where(
            col(Receipt.customer_phone) == normalized_phone,
        )

    try:
        result = await db.execute(query)
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtors for firm_id=%s phone=%s",
            fid, phone_number,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtors. Please try again.",
        ) from exc

    # Batch-load branches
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

    # ------------------------------------------------------------------
    # Partition into overdue and non-overdue
    # ------------------------------------------------------------------
    overdue_rows: list[DebtorRowRead] = []
    non_overdue_rows: list[DebtorRowRead] = []

    for r in receipts:
        od = is_overdue(r.due_date, r.balance_due, today)

        branch = branches_by_id.get(r.branch_id)
        row = DebtorRowRead(
            created_at=r.created_at,
            branch_no=branch.branch_no if branch else None,
            customer_name=r.customer_fullname or "Unknown Customer",
            customer_phone=r.customer_phone,
            base_total=r.base_total,
            amount_paid=r.amount_paid_base,
            balance_due=r.balance_due,
            receipt_no=r.receipt_number,
            is_overdue=od,
            days_overdue=days_overdue(r.due_date, today) if od else 0,
            days_remaining=days_remaining(r.due_date, today) if not od else 0,
        )

        if od:
            overdue_rows.append(row)
        else:
            non_overdue_rows.append(row)

    # ------------------------------------------------------------------
    # Sort each bucket by urgency
    # ------------------------------------------------------------------
    # Overdue: oldest first (largest days_overdue)
    overdue_rows.sort(key=lambda r: r.days_overdue, reverse=True)

    # Non-overdue: due soonest first (smallest days_remaining);
    # rows with no due date go last (days_remaining=0 sorts before
    # days_remaining>0, so we partition those out and append).
    with_due = [r for r in non_overdue_rows if r.days_remaining > 0]
    without_due = [r for r in non_overdue_rows if r.days_remaining == 0]

    with_due.sort(key=lambda r: r.days_remaining)
    non_overdue_rows = with_due + without_due

    return DebtorListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total=len(overdue_rows) + len(non_overdue_rows),
        overdue_count=len(overdue_rows),
        non_overdue_count=len(non_overdue_rows),
        overdue=overdue_rows,
        non_overdue=non_overdue_rows,
    )



@router.get(
    "/firms/{firm_slug}/receivables/debtors",
    response_model=DebtorListRead,
    summary="List open credit receipts, split by overdue status",
)
async def list_debtors(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    phone_number: str | None = Query(
        default=None,
        description=(
            "Filter to one customer's open receipts. "
            "Accepts local or international format."
        ),
    ),
):
    return await list_active_debtors(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        phone_number=phone_number,
    )


# use this logic
# api/receivables/logics.py

async def list_active_debtors(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    phone_number: str | None = None,
) -> DebtorListRead:
    """
    List open credit receipts, split into two buckets:

        - `overdue`      — receipts past their due date, sorted by
                           `days_overdue` DESC (oldest first — the
                           most urgent collection cases appear first)
        - `non_overdue`  — receipts with a due date in the future or
                           no due date, sorted by `days_remaining` ASC
                           (due soonest first — with no-due-date rows
                           pushed to the end of the list)

    Both buckets are returned in one response so the frontend renders
    two sections without client-side partitioning. Each row carries
    both `days_overdue` and `days_remaining`; exactly one is > 0.

    Optional `phone_number` filter narrows both buckets to one
    customer's open credit receipts. Accepts local or international
    format.

    Query cost: 1 SELECT for receipts + 1 batched SELECT for branches.
    """
    firm, fid = await load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    today = date.today()

    # ------------------------------------------------------------------
    # 1. Build query — all open credit receipts for this firm
    # ------------------------------------------------------------------
    query = (
        select(Receipt)
        .where(
            col(Receipt.firm_id) == fid,
            col(Receipt.sale_type) == SaleType.CREDIT_SALE,
            col(Receipt.balance_due) > 0,
        )
    )

    # Optional phone filter
    if phone_number is not None:
        try:
            normalized_phone = normalize_phone_for_firm(
                phone_number, firm_country=firm.country,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid phone number: {exc}",
            ) from exc
        query = query.where(
            col(Receipt.customer_phone) == normalized_phone,
        )

    # ------------------------------------------------------------------
    # 2. Execute
    # ------------------------------------------------------------------
    try:
        result = await db.execute(query)
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtors for firm_id=%s phone=%s",
            fid, phone_number,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtors. Please try again.",
        ) from exc

    # ------------------------------------------------------------------
    # 3. Batch-load branches (one query for all referenced branches)
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 4. Partition into overdue / non-overdue, computing days fields
    # ------------------------------------------------------------------
    overdue_rows: list[DebtorRowRead] = []
    non_overdue_rows: list[DebtorRowRead] = []

    for r in receipts:
        od = is_overdue(r.due_date, r.balance_due, today)

        branch = branches_by_id.get(r.branch_id)
        row = DebtorRowRead(
            created_at=r.created_at,
            branch_no=branch.branch_no if branch else None,
            customer_name=r.customer_fullname or "Unknown Customer",
            customer_phone=r.customer_phone,
            base_total=r.base_total,
            amount_paid=r.amount_paid_base,
            balance_due=r.balance_due,
            receipt_no=r.receipt_number,
            is_overdue=od,
            days_overdue=days_overdue(r.due_date, today) if od else 0,
            days_remaining=days_remaining(r.due_date, today) if not od else 0,
        )

        if od:
            overdue_rows.append(row)
        else:
            non_overdue_rows.append(row)

    # ------------------------------------------------------------------
    # 5. Sort each bucket by urgency
    # ------------------------------------------------------------------
    # Overdue: oldest first → largest days_overdue at the top
    overdue_rows.sort(key=lambda r: r.days_overdue, reverse=True)

    # Non-overdue: due soonest first → smallest days_remaining at the top.
    # The sort key `(r.days_remaining == 0, r.days_remaining)` puts:
    #   - (False, 5)  → due in 5 days      → first
    #   - (False, 12) → due in 12 days     → middle
    #   - (True,  0)  → no due date        → last
    # The `False < True` ordering ensures rows with a real future due
    # date come before rows with no due date. Within each partition,
    # days_remaining is ascending.
    non_overdue_rows.sort(
        key=lambda r: (r.days_remaining == 0, r.days_remaining),
    )

    # ------------------------------------------------------------------
    # 6. Assemble response
    # ------------------------------------------------------------------
    return DebtorListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total=len(overdue_rows) + len(non_overdue_rows),
        overdue_count=len(overdue_rows),
        non_overdue_count=len(non_overdue_rows),
        overdue=overdue_rows,
        non_overdue=non_overdue_rows,
    )
    



# combine the search box in frontend 
function SearchBox() {
  const [q, setQ] = useState("");

  function handleSubmit() {
    // Heuristic: starts with INV- or QCK- → receipt; else → phone
    if (/^(INV|QCK)-/i.test(q)) {
      navigate(`/receivables/search/receipt/${q}`);
    } else {
      navigate(`/receivables/search/phone/${encodeURIComponent(q)}`);
    }
  }

  return (
    <input
      value={q}
      onChange={e => setQ(e.target.value)}
      placeholder="Receipt number or phone number"
      onSubmit={handleSubmit}
    />
  );
}





"""Expense and expense category models."""

from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum

from sqlalchemy import Column, ForeignKey, Index, Integer, Numeric, String, func
from sqlmodel import Field, Relationship, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================
# ENUMS
# =============================================================================

class ExpenseBucket(str, Enum):
    """Accounting bucket for grouping expenses."""
    COST_OF_SALES = "COST_OF_SALES"
    OPERATING_EXPENSE = "OPERATING_EXPENSE"


class ExpensePaymentMethod(str, Enum):
    """
    How the expense was paid.

    Named `ExpensePaymentMethod` (not `PaymentMethod`) to avoid
    collision with the `PaymentMethods` model — which is the
    platform's subscription gateway table.
    """
    CASH = "CASH"
    MOBILE_MONEY = "MOBILE_MONEY"
    BANK = "BANK"
    CREDIT = "CREDIT"


# =============================================================================
# EXPENSE CATEGORY — firm-scoped grouping
# =============================================================================

class ExpensesCategory(SQLModel, table=True):
    """
    A firm's expense category (e.g. "Shop Rent", "Generator Fuel",
    "Goods Purchase").

    Scoped to a firm. The name is unique within the firm,
    case-insensitively — enforced by a functional index on
    `(firm_id, lower(name))`.

    `bucket` is set at creation (defaults to OPERATING_EXPENSE for
    custom categories, COST_OF_SALES for the seeded "Goods Purchase").
    It's immutable — changing a category's bucket after expenses have
    been recorded would silently misreport historical figures.
    """

    __tablename__ = "expenses_categories"

    __table_args__ = (
        Index(
            "uq_expense_category_firm_name_lower",
            "firm_id",
            func.lower(Column("name", String)),
            unique=True,
        ),
    )

    id: int | None = Field(default=None, primary_key=True)

    firm_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("firms.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )

    name: str = Field(
        sa_column=Column(String(100), nullable=False),
    )

    bucket: ExpenseBucket = Field(
        default=ExpenseBucket.OPERATING_EXPENSE,
        sa_column=Column(
            String(30),
            nullable=False,
            server_default=ExpenseBucket.OPERATING_EXPENSE.value,
        ),
    )

    is_recurring: bool = Field(
        default=False,
        sa_column=Column(
            Integer,
            nullable=False,
            server_default="0",
        ),
    )

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    # Relationships
    firm: "Firm" = Relationship(back_populates="expense_categories")
    expenses: list["Expense"] = Relationship(
        back_populates="category",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


# =============================================================================
# EXPENSE — one recorded spend
# =============================================================================

class Expense(SQLModel, table=True):
    """
    One recorded business expense.

    Scoped to a firm, a branch within the firm, and a category within
    the firm. `created_at` is set at creation and immutable.

    `months_covered` > 1 indicates a prepaid expense (e.g. 12 months
    of shop rent paid upfront). The `monthly_amortized_amount`
    derived field on the response helps reports spread the cost
    across the periods it covers.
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

    amount: Decimal = Field(
        sa_column=Column(
            Numeric(12, 2), nullable=False,
        ),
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





# api/models/firm.py

class Firm(SQLModel, table=True):
    ...
    # existing relationships
    receipts: list["Receipt"] = Relationship(back_populates="firm")
    ...
    expense_categories: list["ExpensesCategory"] = Relationship(
        back_populates="firm",
    )
    expenses: list["Expense"] = Relationship(
        back_populates="firm",
    )


# api/models/firm.py — Branch

class Branch(SQLModel, table=True):
    ...
    receipts: list["Receipt"] = Relationship(back_populates="branch")
    ...
    expenses: list["Expense"] = Relationship(
        back_populates="branch",
    )





"""Expenses schemas."""

from datetime import datetime
from decimal import Decimal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from api.models.expenses import ExpenseBucket, ExpensePaymentMethod


# =============================================================================
# CATEGORY — REQUEST
# =============================================================================

class CategoryCreate(BaseModel):
    """
    Create an expense category under a firm.

    `firm_slug` comes from the URL. `name` is unique within the firm
    (case-insensitive).
    """
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=100)
    is_recurring: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Category name cannot be empty")
        return v.strip()


class CategoryUpdate(BaseModel):
    """
    Update an expense category.

    Mutable:
        - is_recurring

    Immutable (deliberately not exposed):
        - name      (excluded from update per business rules)
        - bucket    (changing a bucket after expenses exist would
                     misreport historical figures)
        - firm_id   (a category never moves between firms)
    """
    model_config = ConfigDict(extra="forbid")

    is_recurring: bool | None = None

    @model_validator(mode="after")
    def reject_no_fields(self):
        if self.is_recurring is None:
            raise ValueError(
                "At least one field must be provided for update."
            )
        return self


# =============================================================================
# EXPENSE — REQUEST
# =============================================================================

class ExpenseCreate(BaseModel):
    """
    Record an expense for a branch of a firm.

    `firm_slug` and `branch_slug` come from the URL. Only the
    category (by id), amount, payment method, months covered, and
    optional date are supplied.
    """
    model_config = ConfigDict(extra="forbid")

    category_id: int = Field(..., gt=0)
    amount: Decimal = Field(..., gt=0, max_digits=12, decimal_places=2)
    payment_method: ExpensePaymentMethod = ExpensePaymentMethod.CASH
    months_covered: int = Field(default=1, ge=1, le=24)
    created_at: datetime | None = None


# =============================================================================
# CATEGORY — READ
# =============================================================================

class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    name: str
    bucket: ExpenseBucket
    is_recurring: bool
    created_at: datetime
    updated_at: datetime


# =============================================================================
# EXPENSE — READ
# =============================================================================

class ExpenseRead(BaseModel):
    """
    One expense row.

    Display fields the frontend renders:
        created_at, branch_no, category_name, amount, payment_method

    `category_name` is the single display field for the expense's
    name — no redundant `expense_name` alias. Denormalized from
    `Expense.category.name` by the builder.
    """
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    branch_id: int
    category_id: int

    created_at: datetime

    # Denormalized context (populated by the builder)
    branch_no: str | None = None
    category_name: str | None = None

    amount: Decimal
    payment_method: ExpensePaymentMethod
    months_covered: int
    monthly_amortized_amount: Decimal
    is_recurring_instance: bool

    @field_serializer("amount", "monthly_amortized_amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"


# =============================================================================
# RESPONSE ENVELOPES
# =============================================================================

class CreateCategoryResponse(BaseModel):
    message: str
    category: CategoryRead


class UpdateCategoryResponse(BaseModel):
    message: str
    category: CategoryRead


class DeleteCategoryResponse(BaseModel):
    message: str
    category_name: str


class CategoryListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    total: int
    categories: list[CategoryRead]


class CreateExpenseResponse(BaseModel):
    message: str
    expense: ExpenseRead


class DeleteExpenseResponse(BaseModel):
    message: str
    expense_id: int
    category_name: str
    amount: Decimal

    @field_serializer("amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"


class ExpenseListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    branch_id: int | None = None
    branch_no: str | None = None
    total: int
    total_amount: Decimal
    expenses: list[ExpenseRead]

    @field_serializer("total_amount")
    def serialize_total(self, v: Decimal) -> str:
        return f"{v:.2f}"





"""Expense helpers — pure math and pure business-rule inference. No DB, no HTTP."""

from decimal import Decimal, ROUND_HALF_UP


def money(v: Decimal) -> Decimal:
    """Round to 2 dp using HALF_UP (accounting convention)."""
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def monthly_amortized_amount(
    amount: Decimal,
    months_covered: int,
) -> Decimal:
    """
    Compute the per-month cost of an expense spread over
    `months_covered`.

    A 12-month rent of 1200.00 → 100.00/month.
    """
    if months_covered <= 0:
        return money(amount)
    return money(amount / Decimal(months_covered))


RECURRING_KEYWORDS = ("rent", "salary", "salaries", "wage", "wages")


def infer_recurring(name: str) -> bool:
    """
    True if the category name looks like a known recurring expense.

    Used at category creation: a name containing "rent" or "salary"
    is likely a monthly fixed cost, so `is_recurring` defaults to
    True unless the caller explicitly set it False.
    """
    lowered = name.lower()
    return any(word in lowered for word in RECURRING_KEYWORDS)




"""Expense builders — pure assembly, no DB, no HTTP."""

from api.expenses.helpers import monthly_amortized_amount
from api.expenses.schemas import CategoryRead, ExpenseRead
from api.models.expenses import Expense, ExpensesCategory
from api.models.firm import Branch


def to_category_read(category: ExpensesCategory) -> CategoryRead:
    """Assemble a CategoryRead from a category row."""
    return CategoryRead.model_validate(category)


def to_expense_read(
    expense: Expense,
    *,
    branch: Branch | None = None,
    category: ExpensesCategory | None = None,
) -> ExpenseRead:
    """
    Assemble an ExpenseRead with denormalized context.

    `branch` and `category` are optional so callers who've already
    resolved them pass them in — no extra queries needed. If omitted
    the denormalized fields stay None.
    """
    read = ExpenseRead.model_validate(expense)

    read.monthly_amortized_amount = monthly_amortized_amount(
        expense.amount, expense.months_covered,
    )

    if branch is not None:
        read.branch_no = branch.branch_no

    if category is not None:
        read.category_name = category.name

    return read




"""Expense business logic."""

import logging
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from api.core.guards import guard_firm_state, guard_user_state
from api.core.services import EXPENSES_SERVICE_CODE
from api.expenses.builders import to_category_read, to_expense_read
from api.expenses.helpers import infer_recurring, money
from api.expenses.schemas import (
    CategoryCreate,
    CategoryUpdate,
    ExpenseCreate,
)
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.models.expenses import (
    Expense,
    ExpenseBucket,
    ExpensesCategory,
)
from api.models.firm import Branch
from api.subscriptions.logics.access import (
    assert_firm_has_active_service,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================
# ID NARROWING
# =============================================================================

def category_id_of(category: ExpensesCategory) -> int:
    if category.id is None:
        logger.error(
            "ExpensesCategory row has no id — data integrity issue",
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load category. Please try again.",
        )
    return category.id


def expense_id_of(expense: Expense) -> int:
    if expense.id is None:
        logger.error("Expense row has no id — data integrity issue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load expense. Please try again.",
        )
    return expense.id


def branch_id_of(branch: Branch) -> int:
    if branch.id is None:
        logger.error("Branch row has no id — data integrity issue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load branch. Please try again.",
        )
    return branch.id


# =============================================================================
# LOADERS
# =============================================================================

async def get_category_by_firm_and_name(
    db: AsyncSession,
    firm_id: int,
    name: str,
    *,
    exclude_category_id: int | None = None,
) -> ExpensesCategory | None:
    """Case-insensitive name lookup within a firm."""
    try:
        stmt = select(ExpensesCategory).where(
            col(ExpensesCategory.firm_id) == firm_id,
            func.lower(col(ExpensesCategory.name)) == name.lower(),
        )
        if exclude_category_id is not None:
            stmt = stmt.where(
                col(ExpensesCategory.id) != exclude_category_id,
            )
        result = await db.execute(stmt)
        return result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch category firm_id=%s name=%s",
            firm_id, name,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load category. Please try again.",
        ) from exc


async def get_category_by_id_in_firm(
    db: AsyncSession,
    firm_id: int,
    category_id: int,
) -> ExpensesCategory:
    """Fetch a category, scoped to a firm; 404 if missing."""
    try:
        result = await db.execute(
            select(ExpensesCategory).where(
                col(ExpensesCategory.id) == category_id,
                col(ExpensesCategory.firm_id) == firm_id,
            )
        )
        category = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch category id=%s firm_id=%s",
            category_id, firm_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load category. Please try again.",
        ) from exc

    if category is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Category id={category_id} not found for this firm.",
        )
    return category


async def get_branch_by_firm_and_slug(
    db: AsyncSession,
    firm_id: int,
    branch_slug: str,
) -> Branch:
    """Fetch a branch by (firm_id, slug) or raise 404."""
    normalized_slug = branch_slug.strip().lower()
    try:
        result = await db.execute(
            select(Branch).where(
                col(Branch.firm_id) == firm_id,
                col(Branch.slug) == normalized_slug,
            )
        )
        branch = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch branch firm_id=%s slug=%s",
            firm_id, normalized_slug,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load branch. Please try again.",
        ) from exc

    if branch is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Branch '{branch_slug}' not found for this firm.",
        )
    return branch


async def _load_firm_for_expenses(
    *,
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
):
    """
    Resolve the firm + enforce access + guard firm state + verify
    the firm has an active Expenses subscription.

    Called by every expense endpoint. Every path requires the
    subscription — expenses is a paid product with no
    customer-facing obligation to preserve read access after expiry.

    Returns (firm, firm_id).
    """
    # 1. User state — account must be active
    guard_user_state(current_user)

    # 2. Resolve the firm
    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )

    fid = firm_id_of(firm)

    # 3. Ownership / admin check + firm state + subscription gate
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )
    guard_firm_state(firm)
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=EXPENSES_SERVICE_CODE,
    )

    return firm, fid


# =============================================================================
# CATEGORY — CREATE
# =============================================================================

async def create_expense_category(
    firm_slug: str,
    data: CategoryCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Create a category under a firm.

    - Name is unique within the firm (case-insensitive).
    - `bucket` defaults to OPERATING_EXPENSE.
    - `is_recurring` is auto-set to True if the name looks like a
      recurring expense (rent, salary, wage).
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    existing = await get_category_by_firm_and_name(db, fid, data.name)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Category '{existing.name}' already exists for "
                f"this firm."
            ),
        )

    is_recurring = data.is_recurring or infer_recurring(data.name)

    category = ExpensesCategory(
        firm_id=fid,
        name=data.name,
        bucket=ExpenseBucket.OPERATING_EXPENSE,
        is_recurring=is_recurring,
    )
    db.add(category)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after category IntegrityError: "
                "firm_id=%s name=%s", fid, data.name,
            )
        logger.warning(
            "Category creation violated a database integrity "
            "constraint: firm_id=%s, name=%s", fid, data.name,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Category '{data.name}' already exists for "
                f"this firm."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after category flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing category: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to create category. "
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
            "Category commit failed or has an uncertain outcome: "
            "firm_id=%s name=%s", fid, data.name,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The category creation could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(category)
    except Exception:
        logger.exception(
            "Failed to refresh category after create: firm_id=%s", fid,
        )

    logger.info(
        "Expense category created: id=%s, name=%s, firm_id=%s, "
        "is_recurring=%s, user_id=%s",
        category.id, category.name, fid, is_recurring,
        current_user.id,
    )

    return {
        "message": f"Category '{category.name}' created successfully.",
        "category": to_category_read(category),
    }


# =============================================================================
# CATEGORY — UPDATE (is_recurring only)
# =============================================================================

async def update_expense_category(
    firm_slug: str,
    category_id: int,
    data: CategoryUpdate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Update an expense category.

    Only `is_recurring` is mutable. Name is immutable per business
    rules. Bucket is immutable.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    category = await get_category_by_id_in_firm(db, fid, category_id)

    if data.is_recurring is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one field must be provided for update.",
        )

    if data.is_recurring == category.is_recurring:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No changes were made.",
        )

    category.is_recurring = data.is_recurring
    category.updated_at = _utcnow()

    try:
        await db.flush()
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after category update flush error: "
                "category_id=%s", category_id,
            )
        logger.exception(
            "Database error while flushing category update: "
            "category_id=%s", category_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to update category. "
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
                "category_id=%s", category_id,
            )
        logger.exception(
            "Category commit failed or has an uncertain outcome: "
            "category_id=%s", category_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The category update could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(category)
    except Exception:
        logger.exception(
            "Failed to refresh category after update: category_id=%s",
            category_id,
        )

    logger.info(
        "Expense category updated: id=%s, is_recurring=%s, user_id=%s",
        category.id, category.is_recurring, current_user.id,
    )

    return {
        "message": f"Category '{category.name}' updated successfully.",
        "category": to_category_read(category),
    }


# =============================================================================
# CATEGORY — LIST
# =============================================================================

async def list_firm_expenses_category(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    List all expense categories for a firm.

    Ordered by name ascending.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    try:
        result = await db.execute(
            select(ExpensesCategory)
            .where(col(ExpensesCategory.firm_id) == fid)
            .order_by(col(ExpensesCategory.name).asc())
        )
        categories = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to list expense categories firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load categories. Please try again.",
        ) from exc

    return {
        "firm_id": fid,
        "firm_name": firm.name,
        "firm_slug": firm.slug,
        "total": len(categories),
        "categories": [to_category_read(c) for c in categories],
    }


# =============================================================================
# CATEGORY — DELETE
# =============================================================================

async def delete_expense_category(
    firm_slug: str,
    category_id: int,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Delete an expense category.

    Refused when:
        - The category is `COST_OF_SALES` (seeded "Goods Purchase").
        - Any expense references it (FK RESTRICT backs the pre-check
          against the concurrent-insert race).
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    category = await get_category_by_id_in_firm(db, fid, category_id)
    cid = category_id_of(category)
    category_name = category.name

    if category.bucket == ExpenseBucket.COST_OF_SALES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The default 'Goods Purchase' category cannot be "
                "deleted."
            ),
        )

    try:
        result = await db.execute(
            select(func.count())
            .select_from(Expense)
            .where(
                col(Expense.category_id) == cid,
                col(Expense.firm_id) == fid,
            )
        )
        expense_count = result.scalar() or 0
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to count expenses for category_id=%s", cid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete category. Please try again.",
        ) from exc

    if expense_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Category '{category_name}' cannot be deleted "
                f"because {expense_count} "
                f"{'expense references' if expense_count == 1 else 'expenses reference'} "
                f"it."
            ),
        )

    try:
        await db.delete(category)
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after category delete IntegrityError: "
                "category_id=%s", cid,
            )
        logger.warning(
            "Category delete blocked by FK constraint: category_id=%s",
            cid,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Category '{category_name}' now has expenses and "
                f"cannot be deleted. Refresh and try again."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after category delete flush error: "
                "category_id=%s", cid,
            )
        logger.exception(
            "Database error while flushing category delete: "
            "category_id=%s", cid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to delete category. "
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
                "category_id=%s", cid,
            )
        logger.exception(
            "Category delete commit failed or has an uncertain outcome: "
            "category_id=%s", cid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The category deletion could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    logger.info(
        "Expense category '%s' (id=%s) deleted by user_id=%s",
        category_name, cid, current_user.id,
    )

    return {
        "message": f"Category '{category_name}' deleted successfully.",
        "category_name": category_name,
    }


# =============================================================================
# EXPENSE — CREATE
# =============================================================================

async def create_expense_record(
    firm_slug: str,
    branch_slug: str,
    data: ExpenseCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record an expense for a branch of a firm.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    bid = branch_id_of(branch)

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

    expense = Expense(
        firm_id=fid,
        branch_id=bid,
        category_id=category_id_of(category),
        amount=data.amount,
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
        "category_id=%s amount=%s %s user_id=%s",
        expense.id, fid, bid, category_id_of(category),
        expense.amount, firm.base_currency.value, current_user.id,
    )

    return {
        "message": "Expense recorded successfully.",
        "expense": to_expense_read(
            expense, branch=branch, category=category,
        ),
    }


# =============================================================================
# EXPENSE — LIST
# =============================================================================

async def list_firm_expenses(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    branch_slug: str | None = None,
    category_id: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    """
    List expenses for a firm.

    Display fields per row:
        created_at, branch_no, category_name, amount, payment_method
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    branch_filter_id: int | None = None
    branch_filter_obj: Branch | None = None
    if branch_slug is not None:
        branch_filter_obj = await get_branch_by_firm_and_slug(
            db, firm_id=fid, branch_slug=branch_slug,
        )
        branch_filter_id = branch_id_of(branch_filter_obj)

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

    if branch_filter_id is not None:
        query = query.where(
            col(Expense.branch_id) == branch_filter_id,
        )
    if category_id is not None:
        query = query.where(
            col(Expense.category_id) == category_id,
        )
    if start_date is not None:
        start_dt = datetime.combine(
            start_date, datetime.min.time(), tzinfo=timezone.utc,
        )
        query = query.where(col(Expense.created_at) >= start_dt)
    if end_date is not None:
        end_dt = datetime.combine(
            end_date, datetime.max.time(), tzinfo=timezone.utc,
        )
        query = query.where(col(Expense.created_at) <= end_dt)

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

    total_amount = Decimal("0.00")
    expense_reads = []

    for expense, branch, category in rows:
        total_amount += expense.amount
        expense_reads.append(
            to_expense_read(expense, branch=branch, category=category),
        )

    return {
        "firm_id": fid,
        "firm_name": firm.name,
        "firm_slug": firm.slug,
        "branch_id": branch_filter_id,
        "branch_no": (
            branch_filter_obj.branch_no
            if branch_filter_obj is not None
            else None
        ),
        "total": len(expense_reads),
        "total_amount": money(total_amount),
        "expenses": expense_reads,
    }


# =============================================================================
# EXPENSE — DELETE
# =============================================================================

async def delete_expense_record(
    firm_slug: str,
    expense_id: int,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Delete an expense record.

    Expense records have no FK dependents — deletion is
    unconditional once the record is found and belongs to this firm.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    try:
        result = await db.execute(
            select(Expense).where(
                col(Expense.id) == expense_id,
                col(Expense.firm_id) == fid,
            )
        )
        expense = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch expense id=%s firm_id=%s",
            expense_id, fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete expense. Please try again.",
        ) from exc

    if expense is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Expense id={expense_id} not found for this firm.",
        )

    eid = expense_id_of(expense)
    amount = expense.amount
    category_id = expense.category_id

    expense_category_name: str | None = None
    try:
        category = await db.get(ExpensesCategory, category_id)
        if category is not None:
            expense_category_name = category.name
    except Exception:
        logger.exception(
            "Failed to fetch category %s for delete response",
            category_id,
        )

    try:
        await db.delete(expense)
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after expense delete IntegrityError: "
                "expense_id=%s", eid,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This expense cannot be deleted because a linked "
                "record references it."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after expense delete flush error: "
                "expense_id=%s", eid,
            )
        logger.exception(
            "Database error while flushing expense delete: "
            "expense_id=%s", eid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to delete expense. "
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
                "expense_id=%s", eid,
            )
        logger.exception(
            "Expense delete commit failed or has an uncertain outcome: "
            "expense_id=%s", eid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The expense deletion could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    logger.info(
        "Expense deleted: id=%s firm_id=%s category_name=%s "
        "amount=%s user_id=%s",
        eid, fid, expense_category_name, amount, current_user.id,
    )

    return {
        "message": "Expense deleted successfully.",
        "expense_id": eid,
        "category_name": expense_category_name or "Expense",
        "amount": amount,
            }





"""Expenses routes."""

from datetime import date
from fastapi import APIRouter, Query, status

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
# EXPENSES — /firms/{firm_slug}/branches/{branch_slug}/expenses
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
# EXPENSES — /firms/{firm_slug}/expenses
# =============================================================================

@router.get(
    "/expenses",
    response_model=ExpenseListRead,
    summary="List expenses for a firm (optionally filtered)",
)
async def list_expenses(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    branch_slug: str | None = Query(
        default=None,
        description="Filter to one branch (by slug).",
    ),
    category_id: int | None = Query(
        default=None,
        description="Filter to one category.",
    ),
    start_date: date | None = Query(
        default=None,
        description="Inclusive start date (YYYY-MM-DD).",
    ),
    end_date: date | None = Query(
        default=None,
        description="Inclusive end date (YYYY-MM-DD).",
    ),
):
    return await list_firm_expenses(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        branch_slug=branch_slug,
        category_id=category_id,
        start_date=start_date,
        end_date=end_date,
    )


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




# api/firms/logics.py

from api.models.expenses import ExpensesCategory, ExpenseBucket
# ... other imports


async def create_firm(
    data: FirmCreate,
    db: AsyncSession,
    firm_logo_key: UploadFile | None,
    current_user: ReadUser,
) -> dict:
    """
    Create a firm and seed its default "Goods Purchase" expense
    category (COST_OF_SALES bucket).

    Atomicity:
        - Both the Firm and the default ExpensesCategory are inserted
          in one transaction.
        - If either fails, both roll back — no firm without its
          default category, no orphan category.
        - The `ExpensesCategory.bucket = COST_OF_SALES` is treated
          as a system-required row: it can't be deleted, and the
          expenses module assumes it exists.

    Gates:
        - User state (account active).

    Pre-checks:
        - (country, name) uniqueness
        - registration_number uniqueness (if supplied)
    """
    guard_user_state(current_user)

    if current_user.id is None:
        logger.error("Current user has no id — data integrity issue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create firm. Please try again.",
        )
    owner_id = current_user.id

    # ------------------------------------------------------------------
    # 1. Pre-check: (country, name) uniqueness
    # ------------------------------------------------------------------
    existing = await get_firm_by_name_and_country(
        db, name=data.name, country=data.country,
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"A firm named '{data.name}' is already registered "
                f"in {data.country.value}."
            ),
        )

    # ------------------------------------------------------------------
    # 2. Pre-check: registration_number uniqueness
    # ------------------------------------------------------------------
    if data.registration_number is not None:
        existing_reg = await get_firm_by_registration_number(
            db, data.registration_number,
        )
        if existing_reg is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Registration number "
                    f"'{data.registration_number}' is already "
                    f"registered."
                ),
            )

    # ------------------------------------------------------------------
    # 3. Upload the optional logo
    # ------------------------------------------------------------------
    new_logo_key: str | None = None
    if firm_logo_key is not None:
        try:
            new_logo_key = await handle_file_update(
                file=firm_logo_key,
                current_key=None,
                prefix=FIRM_LOGO,
                max_size=FIRM_LOGO_MAX_SIZE,
            )
            if not new_logo_key:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Failed to upload the firm logo.",
                )
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception(
                "Firm logo upload failed for name=%s", data.name,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to upload firm logo.",
            ) from exc

    # ------------------------------------------------------------------
    # 4. Build the firm
    # ------------------------------------------------------------------
    firm = Firm(
        user_id=owner_id,
        name=data.name,
        registration_number=data.registration_number,
        country=data.country,
        base_currency=COUNTRY_BASE_CURRENCY[data.country],
        slug=generate_slug(data.name),
        deals_on=data.deals_on,
        firm_logo_key=new_logo_key,
        disabled=False,
    )

    db.add(firm)

    # ------------------------------------------------------------------
    # 5. Flush — get firm.id without committing
    #
    # The default "Goods Purchase" category needs `firm.id` as its
    # FK. Flush assigns it; commit happens after both inserts.
    # ------------------------------------------------------------------
    try:
        await db.flush()
    except IntegrityError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after firm IntegrityError: name=%s",
                data.name,
            )

        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after IntegrityError: "
                    "name=%s, logo_key=%s", data.name, new_logo_key,
                )

        logger.warning(
            "Firm creation violated a database integrity constraint: "
            "name=%s, country=%s, rollback_succeeded=%s",
            data.name, data.country.value, rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"A firm named '{data.name}' is already registered "
                f"in {data.country.value}, or the registration "
                f"number conflicts."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after firm flush error: name=%s",
                data.name,
            )
        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after flush error: "
                    "name=%s, logo_key=%s", data.name, new_logo_key,
                )
        logger.exception(
            "Database error while flushing new firm: "
            "name=%s, rollback_succeeded=%s",
            data.name, rollback_succeeded,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to create firm. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc
    except Exception as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after unexpected flush error: name=%s",
                data.name,
            )
        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after unexpected error: "
                    "name=%s, logo_key=%s", data.name, new_logo_key,
                )
        logger.exception(
            "Unexpected error while flushing new firm: "
            "name=%s, rollback_succeeded=%s",
            data.name, rollback_succeeded,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while creating firm.",
        ) from exc

    fid = firm_id_of(firm)

    # ------------------------------------------------------------------
    # 6. Seed the default "Goods Purchase" expense category
    #
    # Same transaction as the firm insert. The category is
    # structural — the expenses module assumes it exists and
    # refuses to delete COST_OF_SALES categories.
    # ------------------------------------------------------------------
    default_category = ExpensesCategory(
        firm_id=fid,
        name="Goods Purchase",
        bucket=ExpenseBucket.COST_OF_SALES,
        is_recurring=False,
    )
    db.add(default_category)

    try:
        await db.flush()
    except IntegrityError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after default-category IntegrityError: "
                "firm_id=%s", fid,
            )

        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after category "
                    "IntegrityError: firm_id=%s, logo_key=%s",
                    fid, new_logo_key,
                )

        logger.error(
            "Failed to seed default Goods Purchase category: "
            "firm_id=%s, firm_name=%s", fid, data.name,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to complete firm setup. Please try again."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after default-category flush error: "
                "firm_id=%s", fid,
            )
        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after category flush error: "
                    "firm_id=%s, logo_key=%s", fid, new_logo_key,
                )
        logger.exception(
            "Database error seeding default category: firm_id=%s, "
            "rollback_succeeded=%s", fid, rollback_succeeded,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to complete firm setup. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc
    except Exception as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after unexpected category flush error: "
                "firm_id=%s", fid,
            )
        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after category flush error: "
                    "firm_id=%s, logo_key=%s", fid, new_logo_key,
                )
        logger.exception(
            "Unexpected error seeding default category: firm_id=%s",
            fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "An unexpected error occurred while setting up "
                "the firm."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 7. Commit — atomic: firm + default category
    # ------------------------------------------------------------------
    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: name=%s",
                data.name,
            )

        logger.exception(
            "Firm commit failed or has an uncertain outcome. "
            "Preserving logo for reconciliation: "
            "name=%s, new_logo_key=%s", data.name, new_logo_key,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The firm creation could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 8. Refresh — both rows
    # ------------------------------------------------------------------
    try:
        await db.refresh(firm)
        await db.refresh(default_category)
    except Exception:
        logger.exception(
            "Failed to refresh firm/category after create: name=%s",
            data.name,
        )

    logger.info(
        "Firm created: firm_id=%s, name=%s, country=%s, "
        "base_currency=%s, default_category_id=%s, owner_id=%s",
        fid, firm.name, firm.country.value,
        firm.base_currency.value, default_category.id, owner_id,
    )

    read = to_firm_detail(firm, branches=[], receipt_counts={})
    read.branch_count = 0
    read.receipt_count = 0

    return {
        "message": f"Firm '{firm.name}' created successfully",
        "firm": read,
    }







import re


def normalize_purchase_category(value: str) -> str:
    """
    Normalize purchase category.

    Rules:
        - Accept only English alphabet letters (A-Z, a-z).
        - Allow spaces between words.
        - Convert multiple spaces into a single space.
        - Remove leading and trailing spaces.
        - Convert to Title Case.
        - Reject numbers and special characters.
    """
    if not isinstance(value, str):
        raise ValueError("Purchase category must be a string.")

    value = value.strip()

    if not value:
        raise ValueError("Purchase category cannot be empty.")

    if not re.fullmatch(r"[a-zA-Z ]+", value):
        raise ValueError(
            "Purchase category must contain only alphabet letters and spaces."
        )

    value = re.sub(r"\s+", " ", value)

    return value.title()






from pydantic import BaseModel, field_validator


class PurchaseCreate(BaseModel):
    category: str

    @field_validator("category", mode="before")
    @classmethod
    def validate_category(cls, value: str) -> str:
        return normalize_purchase_category(value)






