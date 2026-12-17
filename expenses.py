

import re


def normalize_expenses_category(value: str) -> str:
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







class CategoryCreate(BaseModel):
    """
    Create an expense category under a firm.

    `firm_slug` comes from the URL. `name` is unique within the firm
    (case-insensitive).
    """
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=100)
    is_recurring: bool = False

    @field_validator("category", mode="before")
    @classmethod
    def validate_category(cls, value: str) -> str:
        return normalize_expenses_category(value)


do i still needs this since i have a function that normalize name
def infer_recurring(name: str) -> bool:
    """
    True if the category name looks like a known recurring expense.

    Used at category creation: a name containing "rent" or "salary"
    is likely a monthly fixed cost, so `is_recurring` defaults to
    True unless the caller explicitly set it False.
    """
    lowered = name.lower()
    return any(word in lowered for word in RECURRING_KEYWORDS)


do i still needs this since i have a function that normalize name
# __table_args__ = (
    #     Index(
    #         "uq_expense_category_firm_name_lower",
    #         "firm_id",
    #         func.lower(Column("name", String)),
    #         unique=True,
    #     ),
    # )


also why using this method here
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
#dont think we need this 
    
    start_date: date | None = None,
    end_date: date | None = None,

this function only list firm expenses in format
created_at,branch_no,category.name,amount,payment_method 
i dont know where start_date and end_date
why not use schema as we have been using it in other function




# i already have func that normalize name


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


#in create_expense_record
 bid = branch_id_of(branch)
    #Argument of type "Branch | None" cannot be assigned to parameter "branch" of 
    # type "Branch" in function "branch_id_of
