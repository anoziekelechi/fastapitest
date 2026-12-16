ifrs
Inventory & Cost of Sales (IAS 2):

Expected Credit Losses (IFRS 9)

To integrate Inventory, Cost of Sales, and Expected Credit Loss (ECL)

we have addedd 
class ExpenseBucket(str, Enum):
    COST_OF_SALES = "COST_OF_SALES"           # Buying goods to resell ("Goods Purchase")
    OPERATING_EXPENSE = "OPERATING_EXPENSE"   # Day-to-day running costs (Rent, Salary, Fuel, etc.)


currently we dont have inventory app so we are doing this
your app does not record Cost of Sales during the month. Instead, 
all stock purchases go into a temporary Purchases account, and 
at month-end you physically count your shelves to see how many LCD screens are left.
	
study this sample good and comes up with more robust 
approach or stick to this one 
this approach is inline with IFRS and ATSWA standard 
we.dont have Inventory app now but in future we will use Inventory to automatically 
calculation 

#2 ways to calculate cost of sales under ifrs
1. Perpetual Method,2 periodic method manually counting ur stock

# since we dont have inventory app we are doing this

Cash-Basis Approximation (For Micro-Shops That Never Count Stock)

Many small shop owners in Liberia and across West Africa do not do monthly physical stock counts. If they leave Opening and Closing Stock blank (or toggle "I don't track stock counts"), your app can default to:
\(\text{Cost\ of\ Sales}\approx \text{Total\ "Stock\ Purchases"\ recorded\ in\ Expense\ App}\)
• Important IFRS/ATSWA Note: Add a small footnote on the generated statement: "Prepared using direct purchases proxy; physical inventory count not provided."



Why payment_methods in Your Expenses Model Is a Big Advantage

Notice you already have payment-methods on your Expenses class! Under IFRS / ATSWA, you can map that directly to your asset/liability accounts in the General Ledger:
• Cash -> Credits Cash on Hand
• Mobile Money (Lonestar / Orange) -> Credits Mobile Money Wallet (Asset)
• Bank Transfer -> Credits Bank Account (Asset)
• On Credit (Unpaid to Supplier) -> Credits Trade Payables / Creditors (Current Liability)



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




1. Firm Onboarding (Zero Setup Stress):
When a firm registers, your backend automatically seeds 1 default category for them:
	• name = "Goods Purchase", bucket = ExpenseBucket.COST_OF_SALES, is_recurring = False
2. Creating Any Custom Category (1 Step):
If the shop owner wants to track rent, staff pay, or generator gas, they just type the category name (e.g., "Shop Rent", "Staff Salary", "Generator Gas") and answer two simple toggles on the form:
	• "Is this for buying goods to resell?" -> COST_OF_SALES (Default: OPERATING_EXPENSE)
	• "Is this a recurring expense (like Rent or Salary)?" -> is_recurring = True (Tip: In your FastAPI endpoint, if "rent" or "salary" is in name.lower(), you can even auto-set is_recurring = True for them!)
3. Recording an Expense (1 Step):
They pick their category ("Shop Rent"), enter the amount ($200), pick CASH or MOBILE_MONEY, and save. Because "Shop Rent" has is_recurring = True, expense.is_recurring_instance automatically saves as True.
4. How Your Financial Statement Reads It:
	• Every category with bucket == COST_OF_SALES goes into Cost of Sales (or Inventory Asset if they upgrade to your Inventory module).
	• Every category with bucket == OPERATING_EXPENSE prints directly on the Profit & Loss Statement using the exact category.name the firm owner created (e.g., Shop Rent: $200, Generator Gas: $150).







	from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class ExpenseBucket(str, Enum):
    COST_OF_SALES = "COST_OF_SALES"           # Internal bucket for "Goods Purchase"
    OPERATING_EXPENSE = "OPERATING_EXPENSE"   # Internal bucket for Rent, Salary, Fuel, etc.


class PaymentMethod(str, Enum):
    CASH = "CASH"
    MOBILE_MONEY = "MOBILE_MONEY"
    BANK = "BANK"
    CREDIT = "CREDIT"                         # Unpaid supplier bill (Trade Payables)


# =============================================================================
# EXPENSE CATEGORY SCHEMAS
# =============================================================================

class CategoryCreate(BaseModel):
    name: str = Field(
        ...,
        min_length=2,
        max_length=100,
        title="Category Name",
        description="Enter a name for this expense (e.g., Shop Rent, Workers Salary, Generator Fuel).",
        examples=["Shop Rent"],
    )
    is_recurring: bool = Field(
        default=False,
        title="Recurring Monthly Expense",
        description="Check this box if this expense is monthly fixed like shop rent, workers salary.",
    )


class CategoryUpdate(BaseModel):
    name: Optional[str] = Field(
        default=None,
        min_length=2,
        max_length=100,
        title="Category Name",
        description="Update the name of this expense category.",
    )
    is_recurring: Optional[bool] = Field(
        default=None,
        title="Recurring Monthly Expense",
        description="Check this box if this expense is monthly fixed like shop rent, workers salary.",
    )


class CategoryResponse(BaseModel):
    id: int
    firm_id: int
    name: str
    bucket: ExpenseBucket
    is_recurring: bool

    model_config = {"from_attributes": True}


# =============================================================================
# EXPENSE RECORD SCHEMAS
# =============================================================================

class ExpenseCreate(BaseModel):
    category_id: int = Field(
        ...,
        title="Expense Category",
        description="Select a category from your list (e.g., Goods Purchase, Shop Rent, Generator Fuel).",
        examples=[1],
    )
    amount: Decimal = Field(
        ...,
        gt=0,
        max_digits=12,
        decimal_places=2,
        title="Amount Spent",
        description="Enter the total amount spent or billed for this expense.",
        examples=[Decimal("200.00")],
    )
    payment_method: PaymentMethod = Field(
        default=PaymentMethod.CASH,
        title="Payment Method",
        description="How did you pay? Choose CASH, MOBILE_MONEY, BANK, or CREDIT (if unpaid to supplier).",
    )
    created_at: Optional[datetime] = Field(
        default=None,
        title="Expense Date",
        description="Optional date of the expense (defaults to today).",
    )


class ExpenseResponse(BaseModel):
    id: int
    firm_id: int
    category_id: int
    category_name: Optional[str] = None
    amount: Decimal
    payment_method: PaymentMethod
    is_recurring_instance: bool
    created_at: datetime

    model_config = {"from_attributes": True}


#logics

from datetime import date, datetime
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from models.expenses import ExpensesCategory, Expense
from schemas.expenses import (
    CategoryCreate,
    CategoryUpdate,
    ExpenseBucket,
    ExpenseCreate,
    ExpenseResponse,
)

RECURRING_KEYWORDS = ("rent", "salary", "salaries", "wage", "wages")


# =============================================================================
# FORM SCHEMA LOGICS
# =============================================================================

async def get_category_form_schema() -> dict:
    """Returns Pydantic JSON Schema so the frontend can display category field labels and helper descriptions."""
    return CategoryCreate.model_json_schema()


async def get_expense_form_schema() -> dict:
    """Returns Pydantic JSON Schema so the frontend can display expense field labels and helper descriptions."""
    return ExpenseCreate.model_json_schema()


# =============================================================================
# EXPENSE CATEGORY LOGICS
# =============================================================================

async def create_expense_category(
    payload: CategoryCreate,
    db: AsyncSession,
    current_user,
) -> ExpensesCategory:
    clean_name = payload.name.strip()

    existing = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.firm_id == current_user.firm_id,
            func.lower(ExpensesCategory.name) == clean_name.lower(),
        )
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Category '{existing.name}' already exists.",
        )

    lower_name = clean_name.lower()
    auto_recurring = payload.is_recurring or any(
        word in lower_name for word in RECURRING_KEYWORDS
    )

    category = ExpensesCategory(
        firm_id=current_user.firm_id,
        name=clean_name,
        bucket=ExpenseBucket.OPERATING_EXPENSE,
        is_recurring=auto_recurring,
    )
    db.add(category)
    await db.commit()
    await db.refresh(category)
    return category


async def list_expense_categories(
    db: AsyncSession,
    current_user,
) -> List[ExpensesCategory]:
    result = await db.scalars(
        select(ExpensesCategory)
        .where(ExpensesCategory.firm_id == current_user.firm_id)
        .order_by(ExpensesCategory.id.asc())
    )
    return list(result.all())


async def update_expense_category(
    category_id: int,
    payload: CategoryUpdate,
    db: AsyncSession,
    current_user,
) -> ExpensesCategory:
    category = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.id == category_id,
            ExpensesCategory.firm_id == current_user.firm_id,
        )
    )
    if not category:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found.")

    if payload.name is not None:
        clean_name = payload.name.strip()
        duplicate = await db.scalar(
            select(ExpensesCategory).where(
                ExpensesCategory.firm_id == current_user.firm_id,
                ExpensesCategory.id != category_id,
                func.lower(ExpensesCategory.name) == clean_name.lower(),
            )
        )
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Category '{duplicate.name}' already exists.",
            )
        category.name = clean_name

    if payload.is_recurring is not None:
        category.is_recurring = payload.is_recurring

    db.add(category)
    await db.commit()
    await db.refresh(category)
    return category


async def delete_expense_category(
    category_id: int,
    db: AsyncSession,
    current_user,
) -> dict:
    category = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.id == category_id,
            ExpensesCategory.firm_id == current_user.firm_id,
        )
    )
    if not category:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found.")

    if category.bucket == ExpenseBucket.COST_OF_SALES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The default 'Goods Purchase' category cannot be deleted.",
        )

    has_expenses = await db.scalar(
        select(Expense.id).where(
            Expense.category_id == category_id,
            Expense.firm_id == current_user.firm_id,
        )
    )
    if has_expenses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete a category that already has recorded expenses.",
        )

    await db.delete(category)
    await db.commit()
    return {"detail": "Category deleted successfully."}


# =============================================================================
# EXPENSE RECORD LOGICS
# =============================================================================

async def create_expense_record(
    payload: ExpenseCreate,
    db: AsyncSession,
    current_user,
) -> ExpenseResponse:
    category = await db.scalar(
        select(ExpensesCategory).where(
            ExpensesCategory.id == payload.category_id,
            ExpensesCategory.firm_id == current_user.firm_id,
        )
    )
    if not category:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Selected expense category not found.",
        )

    expense = Expense(
        firm_id=current_user.firm_id,
        category_id=category.id,
        amount=payload.amount,
        payment_method=payload.payment_method,
        is_recurring_instance=category.is_recurring,
        created_at=payload.created_at or datetime.utcnow(),
    )
    db.add(expense)
    await db.commit()
    await db.refresh(expense)

    return ExpenseResponse(
        id=expense.id,
        firm_id=expense.firm_id,
        category_id=expense.category_id,
        category_name=category.name,
        amount=expense.amount,
        payment_method=expense.payment_method,
        is_recurring_instance=expense.is_recurring_instance,
        created_at=expense.created_at,
    )


async def list_expense_records(
    db: AsyncSession,
    current_user,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    category_id: Optional[int] = None,
) -> List[ExpenseResponse]:
    stmt = (
        select(Expense, ExpensesCategory.name)
        .join(ExpensesCategory, Expense.category_id == ExpensesCategory.id)
        .where(Expense.firm_id == current_user.firm_id)
        .order_by(Expense.created_at.desc(), Expense.id.desc())
    )

    if start_date:
        stmt = stmt.where(func.date(Expense.created_at) >= start_date)
    if end_date:
        stmt = stmt.where(func.date(Expense.created_at) <= end_date)
    if category_id:
        stmt = stmt.where(Expense.category_id == category_id)

    rows = (await db.execute(stmt)).all()

    return [
        ExpenseResponse(
            id=exp.id,
            firm_id=exp.firm_id,
            category_id=exp.category_id,
            category_name=cat_name,
            amount=exp.amount,
            payment_method=exp.payment_method,
            is_recurring_instance=exp.is_recurring_instance,
            created_at=exp.created_at,
        )
        for exp, cat_name in rows
    ]


#routes

from datetime import date
from typing import List, Optional
from fastapi import APIRouter, Query, status

from dependencies import CurrentUser, DBDep
from logics.expenses import (
    create_expense_category,
    create_expense_record,
    delete_expense_category,
    get_category_form_schema,
    get_expense_form_schema,
    list_expense_categories,
    list_expense_records,
    update_expense_category,
)
from schemas.expenses import (
    CategoryCreate,
    CategoryResponse,
    CategoryUpdate,
    ExpenseCreate,
    ExpenseResponse,
)

categories_router = APIRouter(prefix="/categories", tags=["Expense Categories"])
expenses_router = APIRouter(prefix="/expenses", tags=["Expenses"])


# =============================================================================
# EXPENSE CATEGORY ROUTES
# =============================================================================

@categories_router.get(
    "/form-schema",
    status_code=status.HTTP_200_OK,
    summary="Pydantic JSON Schema for creating an expense category",
)
async def category_form_schema():
    """Returns Pydantic JSON Schema so the frontend can display field labels and helper descriptions dynamically."""
    return await get_category_form_schema()


@categories_router.post(
    "/",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new expense category for the firm",
)
async def create_category(
    payload: CategoryCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await create_expense_category(
        payload=payload, db=db, current_user=current_user
    )


@categories_router.get(
    "/",
    response_model=List[CategoryResponse],
    status_code=status.HTTP_200_OK,
    summary="List all expense categories belonging to the firm",
)
async def get_categories(
    db: DBDep,
    current_user: CurrentUser,
):
    return await list_expense_categories(db=db, current_user=current_user)


@categories_router.patch(
    "/{category_id}",
    response_model=CategoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Update an existing expense category",
)
async def update_category(
    category_id: int,
    payload: CategoryUpdate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await update_expense_category(
        category_id=category_id, payload=payload, db=db, current_user=current_user
    )


@categories_router.delete(
    "/{category_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete an unused custom expense category",
)
async def delete_category(
    category_id: int,
    db: DBDep,
    current_user: CurrentUser,
):
    return await delete_expense_category(
        category_id=category_id, db=db, current_user=current_user
    )


# =============================================================================
# EXPENSE RECORD ROUTES
# =============================================================================

@expenses_router.get(
    "/form-schema",
    status_code=status.HTTP_200_OK,
    summary="Pydantic JSON Schema for recording a business expense",
)
async def expense_form_schema():
    """Returns Pydantic JSON Schema so the frontend can display field labels and helper descriptions dynamically."""
    return await get_expense_form_schema()


@expenses_router.post(
    "/",
    response_model=ExpenseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a new business expense under a selected category",
)
async def create_expense(
    payload: ExpenseCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await create_expense_record(
        payload=payload, db=db, current_user=current_user
    )


@expenses_router.get(
    "/",
    response_model=List[ExpenseResponse],
    status_code=status.HTTP_200_OK,
    summary="List recorded expenses with optional date and category filters",
)
async def get_expenses(
    db: DBDep,
    current_user: CurrentUser,
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    category_id: Optional[int] = Query(default=None),
):
    return await list_expense_records(
        db=db,
        current_user=current_user,
        start_date=start_date,
        end_date=end_date,
        category_id=category_id,
    )


#main.py
from fastapi import FastAPI
from routes.expenses import categories_router, expenses_router

app = FastAPI()

app.include_router(categories_router)  # Exposes GET /categories/form-schema and POST /categories/
app.include_router(expenses_router)    # Exposes GET /expenses/form-schema and POST /expenses/




