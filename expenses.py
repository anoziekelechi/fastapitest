
async def get_branch_by_firm_and_slug(
    db: AsyncSession,
    firm_id: int,
    branch_slug: str,
) -> Branch:
    """
    Fetch a branch by (firm_id, slug). Raises 404 if missing.
    """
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





