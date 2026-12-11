

# api/receipts/schemas.py

import re


@field_validator("customer_phone", mode="before")
@classmethod
def validate_phone_shape(cls, v: str) -> str:
    """
    Lightweight phone-shape check.

    Accepts local (`0775555555`, `0881100666`) or international
    (`+231775555555`) input. The definitive parse happens in the
    service layer, where the firm's country is known.

    Rejects empty strings and non-phone characters — anything else
    is a caller bug worth a 422.
    """
    if not v or not v.strip():
        raise ValueError("Customer phone is required")

    cleaned = re.sub(r"[\s().-]", "", v.strip())

    # Allow digits, optional leading +
    if not re.fullmatch(r"\+?\d{7,15}", cleaned):
        raise ValueError(
            "Phone number must be digits only (7-15 digits), "
            "optionally starting with '+'."
        )

    return cleaned






# api/core/phone.py

def normalize_customer_phone_for_receipt(
    value: str,
    *,
    firm_country: Country,
) -> str:
    """
    Normalize a customer phone typed by a cashier at receipt creation.

    Accepts:
        - Local format: `0775555555`, `0881100666` (most common —
          cashiers type what the customer says)
        - International format: `+231775555555`, `231775555555`
          (when the customer is from out of country)

    Returns:
        E.164 with `+` prefix — the canonical storage form.

    The firm's country resolves local input's country code. A
    Liberian firm turns `0775555555` into `+231775555555`. A
    Nigerian firm turns `08031234567` into `+2348031234567`.

    Raises ValueError on unparseable input.
    """
    region = COUNTRY_TO_REGION[firm_country]
    return normalize_to_e164(value, default_region=region)










