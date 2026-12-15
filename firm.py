study this sample good and comes up with more robust 
approach or stick to this one 
this approach is inline with IFRS and ATSWA standard 
we.dont have Inventory app now but in future we will use Inventory to automatically 
calculation 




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


  
