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
    
since this code turn  Liberian firm turns `0775555555` into `+231775555555`. A
    Nigerian firm turns `08031234567` into `+2348031234567 why not use it in _normalize_phone_for_lookup or can you explain 
different betwen the two function
also firm owners allowed one person to have multiple creditts under one phone number so am going back to our first design pattern

# api/receivables/logics.py

from api.core.country import Country
from api.core.phone import COUNTRY_TO_REGION, normalize_to_e164


def _normalize_phone_for_lookup(
    customer_phone: str,
    *,
    firm_country: Country,
) -> str:
    """
    Normalize an incoming phone number to E.164 — the same form
    `Receipt.customer_phone` is stored in.

    Accepts both local (`0771234567`) and international
    (`+232771234567`) input. The firm's country tells us which
    country a local number belongs to.
    """
    try:
        return normalize_to_e164(
            customer_phone,
            default_region=COUNTRY_TO_REGION[firm_country],
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid phone number: {exc}",
        ) from exc


















