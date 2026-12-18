#expense_slug_from_category_and_date, where is this from do we still need it 
#why are you returning response schemas in logics,create_expense_record, delete_expense_category,delete_expense_record
#formely in our previous code 
# its on routes we normally call it via ResponseModel
# rewrite full logics on,create_expense_category, ,delete_expense_category,delete_expense_record
#create_expense_record,delete_expense_recor
#with its routes using our agreed pattern

# also in firm create i do this 
default_category = ExpensesCategory(
        firm_id=fid,
        name="Goods Purchase",
        slug=slug_from_name("Goods Purchase"),#added 
        bucket=ExpenseBucket.COST_OF_SALES,
        is_recurring=False,
    )
    db.add(default_category)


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
