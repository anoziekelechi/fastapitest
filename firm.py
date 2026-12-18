def slug_from_name(
    name: str,
    *,
    max_words: int = 8,
    max_chars: int = 100,
) -> str:
    """
    Build a URL slug from a display name.

    Truncation strategy:
        1. First `max_words` words — always applied. A 50-word
           name becomes 8 words.
        2. If the word-bounded slug still exceeds `max_chars`,
           trim whole words from the end until it fits.

    Edge cases:
        - Empty name: returns "" (caller should not accept this).
        - Single very-long word: trimmed by `max_chars` — a last
          resort, since word-boundary trimming can't help.
        - Name with leading/trailing spaces: stripped.
        - Name with multiple spaces between words: collapsed by
          `generate_slug`.
    """
    words = name.strip().split()
    if not words:
        return ""

    trimmed = " ".join(words[:max_words])
    slug = generate_slug(trimmed)

    if len(slug) > max_chars:
        parts = slug.split("-")
        while parts and len("-".join(parts)) > max_chars:
            parts.pop()
        slug = "-".join(parts)

    return slug



  async def generate_unique_firm_slug(
    db: AsyncSession,
    base_name: str,
) -> str:
    """
    Generate a firm slug that doesn't collide with any existing firm.

    Appends `-2`, `-3`, ... on collision. Same pattern as
    `generate_unique_branch_slug` and `generate_unique_tier_slug`.
    """
    base_slug = slug_from_name(base_name)
    candidate = base_slug
    n = 1

    while await get_firm_by_slug(db, candidate, must_exist=False):
        n += 1
        candidate = f"{base_slug}-{n}"

    return candidate


  firm = Firm(
    ...
    slug=await generate_unique_firm_slug(db, data.name),
    ...
)



# In ExpensesCategory model
slug: str = Field(
    sa_column=Column(
        String(120),   # 8 words × ~15 chars max is well under 120
        nullable=False,
        index=True,
    ),
)

# In Expense model
slug: str = Field(
    sa_column=Column(
        String(200),
        nullable=False,
        index=True,
    ),
)



# api/expenses/logics.py

from api.core.slug import slug_from_name


async def create_expense_category(
    firm_slug: str,
    data: CategoryCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> CreateCategoryResponse:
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
        slug=slug_from_name(data.name),           # <-- use the shared helper
        name=data.name,
        bucket=ExpenseBucket.OPERATING_EXPENSE,
        is_recurring=is_recurring,
    )
    db.add(category)

    # ... flush, commit, refresh, return




  # api/expenses/routes.py

# =============================================================================
# CATEGORIES
# =============================================================================

@router.patch(
    "/expenses-categories/{category_slug}",         # <-- was: {category_id}
    response_model=UpdateCategoryResponse,
    summary="Update an expense category (is_recurring only)",
)
async def update_category(
    firm_slug: str,
    category_slug: str,                             # <-- was: category_id: int
    data: CategoryUpdate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await update_expense_category(
        firm_slug=firm_slug,
        category_slug=category_slug,
        data=data,
        db=db,
        current_user=current_user,
    )


@router.delete(
    "/expenses-categories/{category_slug}",         # <-- was: {category_id}
    response_model=DeleteCategoryResponse,
    summary="Delete an unused expense category",
)
async def delete_category(
    firm_slug: str,
    category_slug: str,                             # <-- was: category_id: int
    db: DBDep,
    current_user: CurrentUser,
):
    return await delete_expense_category(
        firm_slug=firm_slug,
        category_slug=category_slug,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# EXPENSES
# =============================================================================

@router.delete(
    "/expenses/{expense_slug}",                     # <-- was: {expense_id}
    response_model=DeleteExpenseResponse,
    summary="Delete an expense record",
)
async def delete_expense(
    firm_slug: str,
    expense_slug: str,                              # <-- was: expense_id: int
    db: DBDep,
    current_user: CurrentUser,
):
    return await delete_expense_record(
        firm_slug=firm_slug,
        expense_slug=expense_slug,
        db=db,
        current_user=current_user,
    )

  
  



class ExpenseCreate(BaseModel):
    """
    Record an expense for a branch.

    `firm_slug` and `branch_slug` come from the URL. The category is
    identified by its slug (not int id) — consistent with the rest
    of the codebase's URL conventions.
    """
    model_config = ConfigDict(extra="forbid")

    category_slug: str = Field(           # <-- was: category_id
        ...,
        min_length=2,
        max_length=120,
        title="Expense Category",
        description=(
            "Select a category from your list (e.g., 'shop-rent', "
            "'generator-fuel', 'goods-purchase')."
        ),
        examples=["shop-rent"],
    )

    amount: Decimal = Field(
        ...,
        gt=0,
        max_digits=12,
        decimal_places=2,
        title="Amount Spent",
        description="Enter the total amount spent or billed.",
        examples=[Decimal("1200.00")],
    )
    currency: Currency | None = Field(
        default=None,
        title="Currency",
        description=(
            "Optional. Defaults to firm's base currency. "
            "Liberia firms can choose USD or LRD."
        ),
    )
    daily_exchange_rate: Decimal | None = Field(
        default=None,
        gt=0,
        title="Daily Exchange Rate",
        description=(
            "Required only when currency differs from the firm's "
            "base currency."
        ),
    )
    payment_method: ExpensePaymentMethod = Field(
        default=ExpensePaymentMethod.CASH,
        title="Payment Method",
        description="CASH, MOBILE_MONEY, BANK, or CREDIT.",
    )
    months_covered: int = Field(
        default=1,
        ge=1,
        le=24,
        title="Months Covered",
        description=(
            "How many months does this payment cover? 1 for normal "
            "expenses, or 6, 12, 24 for advance shop rent."
        ),
    )
    created_at: datetime | None = Field(
        default=None,
        title="Expense Date",
        description="Optional date. Defaults to current time.",
    )




async def create_expense_record(
    firm_slug: str,
    branch_slug: str,
    data: ExpenseCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> CreateExpenseResponse:
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    bid = branch_id_of(branch)

    category = await get_category_by_slug_in_firm(
        db, fid, data.category_slug,             # <-- was: category_id
    )

    if (
        category.bucket == ExpenseBucket.COST_OF_SALES
        and data.months_covered > 1
    ):
        raise HTTPException(...)

    currency, rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.currency,
        provided_rate=data.daily_exchange_rate,
        context_label="expense",
    )
    amount_base = convert_to_base(data.amount, rate)

    created_at = data.created_at or _utcnow()

    expense = Expense(
        firm_id=fid,
        branch_id=bid,
        category_id=category_id_of(category),
        slug=expense_slug_from_category_and_date(
            category_slug=category.slug,
            created_at=created_at,
        ),                                        # <-- NEW
        currency=currency,
        amount=data.amount,
        exchange_rate=rate,
        base_currency=firm.base_currency,
        amount_base=amount_base,
        payment_method=data.payment_method,
        months_covered=data.months_covered,
        is_recurring_instance=category.is_recurring,
        created_at=created_at,
    )
    db.add(expense)

    # ... flush, commit, refresh — unchanged

    return CreateExpenseResponse(
        message="Expense recorded successfully.",
        expense=to_expense_read(
            expense, branch=branch, category=category,
        ),
    )



# api/expenses/schemas.py

class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    slug: str                       # NEW
    name: str
    bucket: ExpenseBucket
    is_recurring: bool
    created_at: datetime
    updated_at: datetime


class ExpenseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    branch_id: int
    category_id: int

    slug: str                       # NEW
    created_at: datetime

    branch_no: str | None = None
    category_name: str | None = None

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




class DeleteExpenseResponse(BaseModel):
    message: str
    expense_slug: str               # was: expense_id: int
    category_name: str
    amount: Decimal

    @field_serializer("amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"



class DeleteCategoryResponse(BaseModel):
    message: str
    category_slug: str
    category_name: str



# api/expenses/logics.py

async def get_category_by_slug_in_firm(
    db: AsyncSession,
    firm_id: int,
    category_slug: str,
) -> ExpensesCategory:
    """Fetch a category by (firm_id, slug). Raises 404 if missing."""
    normalized_slug = category_slug.strip().lower()

    try:
        result = await db.execute(
            select(ExpensesCategory).where(
                col(ExpensesCategory.firm_id) == firm_id,
                col(ExpensesCategory.slug) == normalized_slug,
            )
        )
        category = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch category slug=%s firm_id=%s",
            normalized_slug, firm_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load category. Please try again.",
        ) from exc

    if category is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Category '{category_slug}' not found for this firm."
            ),
        )
    return category




async def get_expense_by_slug_in_firm(
    db: AsyncSession,
    firm_id: int,
    expense_slug: str,
) -> Expense:
    """Fetch an expense by (firm_id, slug). Raises 404 if missing."""
    normalized_slug = expense_slug.strip().lower()

    try:
        result = await db.execute(
            select(Expense).where(
                col(Expense.firm_id) == firm_id,
                col(Expense.slug) == normalized_slug,
            )
        )
        expense = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch expense slug=%s firm_id=%s",
            normalized_slug, firm_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load expense. Please try again.",
        ) from exc

    if expense is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Expense '{expense_slug}' not found for this firm."
            ),
        )
    return expense


#apply this changes in affected

async def create_expense_category(
    firm_slug: str,
    data: CategoryCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> CreateCategoryResponse:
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
        slug=category_slug_from_name(data.name),      # <-- NEW
        name=data.name,
        bucket=ExpenseBucket.OPERATING_EXPENSE,
        is_recurring=is_recurring,
    )
    db.add(category)

    # ... flush, commit, refresh — unchanged




async def update_expense_category(
    firm_slug: str,
    category_slug: str,              # <-- was: category_id: int
    data: CategoryUpdate,
    db: AsyncSession,
    current_user: ReadUser,
) -> UpdateCategoryResponse:
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    category = await get_category_by_slug_in_firm(
        db, fid, category_slug,      # <-- slug lookup
    )

    # ... rest of the logic unchanged


async def delete_expense_category(
    firm_slug: str,
    category_slug: str,              # <-- was: category_id: int
    db: AsyncSession,
    current_user: ReadUser,
) -> DeleteCategoryResponse:
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    category = await get_category_by_slug_in_firm(
        db, fid, category_slug,
    )
    cid = category_id_of(category)
    category_name = category.name
    category_slug_actual = category.slug

    # ... rest of the logic unchanged

    return DeleteCategoryResponse(
        message=f"Category '{category_name}' deleted successfully.",
        category_slug=category_slug_actual,
        category_name=category_name,
    )




async def create_expense_record(
    firm_slug: str,
    branch_slug: str,
    data: ExpenseCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> CreateExpenseResponse:
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    bid = branch_id_of(branch)

    category = await get_category_by_slug_in_firm(
        db, fid, data.category_slug,             # <-- was: category_id
    )

    if (
        category.bucket == ExpenseBucket.COST_OF_SALES
        and data.months_covered > 1
    ):
        raise HTTPException(...)

    currency, rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.currency,
        provided_rate=data.daily_exchange_rate,
        context_label="expense",
    )
    amount_base = convert_to_base(data.amount, rate)

    created_at = data.created_at or _utcnow()

    expense = Expense(
        firm_id=fid,
        branch_id=bid,
        category_id=category_id_of(category),
        slug=expense_slug_from_category_and_date(
            category_slug=category.slug,
            created_at=created_at,
        ),                                        # <-- NEW
        currency=currency,
        amount=data.amount,
        exchange_rate=rate,
        base_currency=firm.base_currency,
        amount_base=amount_base,
        payment_method=data.payment_method,
        months_covered=data.months_covered,
        is_recurring_instance=category.is_recurring,
        created_at=created_at,
    )
    db.add(expense)

    # ... flush, commit, refresh — unchanged

    return CreateExpenseResponse(
        message="Expense recorded successfully.",
        expense=to_expense_read(
            expense, branch=branch, category=category,
        ),
    )



async def delete_expense_record(
    firm_slug: str,
    expense_slug: str,               # <-- was: expense_id: int
    db: AsyncSession,
    current_user: ReadUser,
) -> DeleteExpenseResponse:
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    expense = await get_expense_by_slug_in_firm(
        db, fid, expense_slug,
    )
    eid = expense_id_of(expense)
    amount = expense.amount_base
    category_id = expense.category_id
    expense_slug_actual = expense.slug

    # Fetch category name for the response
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

    # ... delete + flush + commit — unchanged

    logger.info(
        "Expense deleted: slug=%s firm_id=%s category_name=%s "
        "amount_base=%s user_id=%s",
        expense_slug_actual, fid, expense_category_name,
        amount, current_user.id,
    )

    return DeleteExpenseResponse(
        message="Expense deleted successfully.",
        expense_slug=expense_slug_actual,          # <-- was: expense_id
        category_name=expense_category_name or "Expense",
        amount=amount,
    )










  
  





# =============================================================================
# FORM SCHEMAS — for frontend dynamic form rendering
# =============================================================================

async def get_category_form_schema() -> dict:
    """
    Return the Pydantic JSON Schema for `CategoryCreate`.

    The frontend uses this to render the category-creation form
    dynamically — labels, placeholders, helper text all come from
    the schema. No hardcoded UI metadata.
    """
    return CategoryCreate.model_json_schema()


async def get_expense_form_schema() -> dict:
    """
    Return the Pydantic JSON Schema for `ExpenseCreate`.
    """
    return ExpenseCreate.model_json_schema()







# api/expenses/routes.py

from api.expenses.logics import (
    create_expense_category,
    create_expense_record,
    delete_expense_category,
    delete_expense_record,
    get_category_form_schema,
    get_expense_form_schema,
    list_firm_expenses,
    list_firm_expenses_category,
    update_expense_category,
)


# =============================================================================
# FORM SCHEMAS — no firm context needed
# =============================================================================

@router.get(
    "/expenses-categories/form-schema",
    summary="Pydantic JSON Schema for creating an expense category",
)
async def category_form_schema():
    """
    Returns the JSON Schema for `CategoryCreate`.

    Used by the frontend to render the category form dynamically —
    labels, descriptions, and examples come from this response.
    """
    return await get_category_form_schema()


@router.get(
    "/expenses/form-schema",
    summary="Pydantic JSON Schema for recording a business expense",
)
async def expense_form_schema():
    """
    Returns the JSON Schema for `ExpenseCreate`.

    Used by the frontend to render the expense form dynamically —
    labels, descriptions, examples, and enum options come from this
    response.
    """
    return await get_expense_form_schema()





"""Expenses routes."""

from fastapi import APIRouter, status

from api.deps import CurrentUser, DBDep
from api.expenses.logics import (
    create_expense_category,
    create_expense_record,
    delete_expense_category,
    delete_expense_record,
    get_category_form_schema,
    get_expense_form_schema,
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
# CATEGORY FORM SCHEMA — must come before /{category_id}
# =============================================================================

@router.get(
    "/expenses-categories/form-schema",
    summary="Pydantic JSON Schema for creating an expense category",
)
async def category_form_schema():
    return await get_category_form_schema()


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
# EXPENSE FORM SCHEMA — must come before /{expense_id}
# =============================================================================

@router.get(
    "/expenses/form-schema",
    summary="Pydantic JSON Schema for recording a business expense",
)
async def expense_form_schema():
    return await get_expense_form_schema()


# =============================================================================
# EXPENSES — create for a branch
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
# EXPENSES — list all for a firm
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
# EXPENSES — delete by id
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
