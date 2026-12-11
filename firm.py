# api/core/phone.py

"""
Phone number utilities.

Storage convention: `Receipt.customer_phone`, `Firm.customer_phone`,
etc. are stored in **E.164** (`+232771234567`, with `+`).

Lookup inputs may be local (`0771234567`) or international
(`+232771234567`). This module normalizes both to the storage form.

Delivery outputs (WhatsApp, SMS) use `to_delivery_format` — E.164
without the `+`.
"""

import logging

import phonenumbers

from api.core.country import Country


logger = logging.getLogger(__name__)


# Maps our Country enum → ISO 3166-1 alpha-2 region code.
# `phonenumbers` uses ISO region codes to interpret local input.
COUNTRY_TO_REGION: dict[Country, str] = {
    Country.LIBERIA: "LR",
    Country.GHANA: "GH",
    Country.NIGERIA: "NG",
}


def normalize_to_e164(
    value: str,
    *,
    default_region: str | None = None,
) -> str:
    """
    Normalize a phone number to E.164 (with `+`).

    Accepts:
        - International input with `+`: `+232771234567`
        - Local input without `+`: `0771234567` — requires
          `default_region` (e.g. `"LR"` for Liberia)

    Raises:
        ValueError if the number can't be parsed or isn't valid.
    """
    if not value or not value.strip():
        raise ValueError("Phone number cannot be empty.")

    cleaned = value.strip()

    try:
        parsed = phonenumbers.parse(cleaned, default_region)

        if not phonenumbers.is_valid_number(parsed):
            raise ValueError(
                f"'{cleaned}' is not a valid phone number. "
                f"Please check the country code and number."
            )

        return phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.E164,
        )

    except phonenumbers.NumberParseException:
        raise ValueError(
            "Invalid phone number format. "
            "Provide either a local number (e.g. '0771234567') "
            "or an international one (e.g. '+2348071234567')."
        )


def to_delivery_format(e164_phone: str) -> str:
    """
    Convert E.164 (`+232771234567`) to the format WhatsApp / SMS
    gateways expect (`232771234567`, no `+`).

    Raises ValueError if the input isn't E.164.
    """
    if not e164_phone or not e164_phone.startswith("+"):
        raise ValueError(
            f"Expected E.164 with '+' prefix, got: {e164_phone!r}"
        )
    return e164_phone[1:]





# api/receipts/schemas.py

class ReceiptCreate(BaseModel):
    ...
    customer_phone: str
    ...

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










