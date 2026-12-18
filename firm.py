class ExpensesCategory(SQLModel, table=True):
    __tablename__ = "expenses_categories"

    __table_args__ = (
        Index(
            "uq_expense_category_firm_name_lower",
            "firm_id",
            func.lower(Column("name", String)),
            unique=True,
        ),
        UniqueConstraint(
            "firm_id", "slug",
            name="uq_expense_category_firm_slug",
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

    slug: str = Field(
        sa_column=Column(
            String(120), nullable=False, index=True,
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
        sa_column=Column(Integer, nullable=False, server_default="0"),
    )
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    firm: "Firm" = Relationship(back_populates="expense_categories")
    expenses: list["Expense"] = Relationship(
        back_populates="category",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


class Expense(SQLModel, table=True):
    """
    One recorded business expense.

    No slug — identified by `id` in URLs. Firm-internal records
    have no SEO/permalink need; `expenses/42` is stable and clean.
    """
    __tablename__ = "expenses"

    id: int | None = Field(default=None, primary_key=True)
    firm_id: int = Field(...)
    branch_id: int = Field(...)
    category_id: int = Field(...)

    # No `slug` column.

    currency: Currency = Field(...)
    amount: Decimal = Field(...)
    exchange_rate: Decimal | None = Field(...)
    base_currency: Currency = Field(...)
    amount_base: Decimal = Field(...)
    payment_method: ExpensePaymentMethod = Field(...)
    months_covered: int = Field(...)
    is_recurring_instance: bool = Field(...)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    firm: "Firm" = Relationship(back_populates="expenses")
    branch: "Branch" = Relationship(back_populates="expenses")
    category: ExpensesCategory = Relationship(back_populates="expenses")



class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    slug: str
    name: str
    bucket: ExpenseBucket
    is_recurring: bool
    created_at: datetime
    updated_at: datetime


class ExpenseRead(BaseModel):
    """
    One expense row.

    No `slug` — expenses use their integer `id` in URLs.
    """
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    branch_id: int
    category_id: int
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
    expense_id: int                # back to id
    category_name: str
    amount: Decimal

    @field_serializer("amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.2f}"


class DeleteCategoryResponse(BaseModel):
    message: str
    category_slug: str
    category_name: str




from api.core.slug import slug_from_name


async def create_expense_category(
    firm_slug: str,
    data: CategoryCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> CreateCategoryResponse:
    """
    Create an expense category under a firm.

    - Name unique per firm (case-insensitive).
    - Slug derived from name via `slug_from_name` — word-boundary
      truncated.
    - `is_recurring` auto-set if the name matches a known recurring
      keyword (rent, salary, wage) unless the caller overrode it.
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
        slug=slug_from_name(data.name),           # <-- shared helper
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
        "Expense category created: id=%s, slug=%s, name=%s, firm_id=%s, "
        "is_recurring=%s, user_id=%s",
        category.id, category.slug, category.name, fid,
        is_recurring, current_user.id,
    )

    return CreateCategoryResponse(
        message=f"Category '{category.name}' created successfully.",
        category=to_category_read(category),
    )




async def delete_expense_category(
    firm_slug: str,
    category_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> DeleteCategoryResponse:
    """
    Delete an expense category.

    Refused when:
        - The category is COST_OF_SALES (the seeded "Goods Purchase").
        - Any expense references it.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    category = await get_category_by_slug_in_firm(
        db, fid, category_slug,
    )
    cid = category_id_of(category)
    category_name = category.name
    category_slug_actual = category.slug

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
        "Expense category '%s' (slug=%s) deleted by user_id=%s",
        category_name, category_slug_actual, current_user.id,
    )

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
    """
    Record an expense for a branch.

    - `category_slug` identifies the category (firm-scoped).
    - `currency` defaults to firm's base currency.
    - Liberia firms can pay in LRD (rate required); Ghana/Nigeria
      single-currency.
    - `amount_base` is the accounting value in firm base currency.
    - No slug on the expense — the record is identified by its
      integer `id` in subsequent URLs.
    """
    firm, fid = await _load_firm_for_expenses(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    bid = branch_id_of(branch)

    category = await get_category_by_slug_in_firm(
        db, fid, data.category_slug,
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



async def delete_expense_record(
    firm_slug: str,
    expense_id: int,
    db: AsyncSession,
    current_user: ReadUser,
) -> DeleteExpenseResponse:
    """
    Delete an expense record.

    Refused when the record doesn't exist for this firm. No FK
    dependents — deletion is unconditional after lookup.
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
    amount_base = expense.amount_base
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
        "amount_base=%s user_id=%s",
        eid, fid, expense_category_name, amount_base,
        current_user.id,
    )

    return DeleteExpenseResponse(
        message="Expense deleted successfully.",
        expense_id=eid,
        category_name=expense_category_name or "Expense",
        amount=amount_base,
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


router = APIRouter(prefix="/firms/{firm_slug}", tags=["Expenses"])


# =============================================================================
# CATEGORY FORM SCHEMA — static, must precede /{category_slug}
# =============================================================================

@router.get(
    "/expenses-categories/form-schema",
    summary="Pydantic JSON Schema for creating an expense category",
)
async def category_form_schema():
    return await get_category_form_schema()


# =============================================================================
# CATEGORIES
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
    "/expenses-categories/{category_slug}",
    response_model=UpdateCategoryResponse,
    summary="Update an expense category (is_recurring only)",
)
async def update_category(
    firm_slug: str,
    category_slug: str,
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
    "/expenses-categories/{category_slug}",
    response_model=DeleteCategoryResponse,
    summary="Delete an unused expense category",
)
async def delete_category(
    firm_slug: str,
    category_slug: str,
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
# EXPENSE FORM SCHEMA — static, must precede /{expense_id}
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
# EXPENSES — list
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








