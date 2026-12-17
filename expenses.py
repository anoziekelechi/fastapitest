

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





