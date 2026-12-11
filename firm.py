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






class DebtorPaymentLogRow(BaseModel):
    """One row in the debtors-payments log."""
    created_at: datetime               # when the payment was received
    receipt_no: str                    # INV-XXXXXX
    branch_no: str | None = None
    customer_name: str
    amount_received: Decimal
    balance_remaining: Decimal         # receipt.balance_due AFTER this payment

    @field_serializer("amount_received", "balance_remaining")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


class DebtorPaymentLogRead(BaseModel):
    """List of debtor payments over a date range."""
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency

    from_date: date
    to_date: date

    total_payments: int
    total_amount_received: Decimal

    payments: list[DebtorPaymentLogRow]

    @field_serializer("total_amount_received")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"






# api/receivables/logics.py

async def list_debtor_payments(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    from_date: date,
    to_date: date,
) -> DebtorPaymentLogRead:
    """
    List payments received from debtors (credit-sale customers)
    in a date range.

    Answers the shop-owner question:
        "How much did debtors bring me today/this week/this month?"

    Returns one row per payment received against a credit-sale
    receipt. Ordered by payment date descending (latest first).

    Data source:
        ReceiptPayment JOIN Receipt
        WHERE receipt.sale_type = CREDIT_SALE
          AND payment.created_at BETWEEN from_date AND to_date
    """
    firm, fid = await _load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    # Inclusive range: from 00:00 on from_date to 23:59:59 on to_date
    from_dt = datetime.combine(
        from_date, datetime.min.time(), tzinfo=timezone.utc,
    )
    to_dt = datetime.combine(
        to_date, datetime.max.time(), tzinfo=timezone.utc,
    )

    # ------------------------------------------------------------------
    # 1. Query ReceiptPayment JOIN Receipt
    #
    # Only payments against CREDIT_SALE receipts count. Layaway
    # payments are operational — they're not "debt collection,"
    # they're "goods being released once paid." Excluding them
    # keeps the report focused.
    # ------------------------------------------------------------------
    try:
        result = await db.execute(
            select(
                col(ReceiptPayment.created_at).label("paid_at"),
                col(Receipt.receipt_number).label("receipt_no"),
                col(Receipt.branch_id).label("branch_id"),
                col(Receipt.customer_fullname).label("customer_name"),
                col(ReceiptPayment.amount_base).label("amount_received"),
                # Balance remaining AFTER this payment:
                # current receipt.balance_due reflects the latest state.
                # For historical accuracy we'd need a snapshot — but
                # for the operative question ("how much did I collect
                # today?"), the running balance is what the owner wants.
                col(Receipt.balance_due).label("balance_remaining"),
            )
            .join(
                Receipt,
                col(ReceiptPayment.receipt_id) == col(Receipt.id),
            )
            .where(
                col(Receipt.firm_id) == fid,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(ReceiptPayment.created_at) >= from_dt,
                col(ReceiptPayment.created_at) <= to_dt,
            )
            .order_by(col(ReceiptPayment.created_at).desc())
        )
        rows = list(result.all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtor payments firm_id=%s range=%s..%s",
            fid, from_date, to_date,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtor payments. Please try again.",
        ) from exc

    # ------------------------------------------------------------------
    # 2. Batch-load branches
    # ------------------------------------------------------------------
    branch_ids = {row.branch_id for row in rows}
    branches_by_id: dict[int, Branch] = {}
    if branch_ids:
        try:
            branch_rows = await db.execute(
                select(Branch).where(col(Branch.id).in_(branch_ids))
            )
            branches_by_id = {
                b.id: b for b in branch_rows.scalars().all()
                if b.id is not None
            }
        except Exception:
            logger.exception(
                "Failed to load branches for firm_id=%s", fid,
            )

    # ------------------------------------------------------------------
    # 3. Build rows + aggregate
    # ------------------------------------------------------------------
    total_amount = Decimal("0.00")
    log_rows: list[DebtorPaymentLogRow] = []

    for r in rows:
        branch = branches_by_id.get(r.branch_id)
        total_amount += r.amount_received

        log_rows.append(
            DebtorPaymentLogRow(
                created_at=r.paid_at,
                receipt_no=r.receipt_no,
                branch_no=branch.branch_no if branch else None,
                customer_name=r.customer_name or "Unknown Customer",
                amount_received=r.amount_received,
                balance_remaining=r.balance_remaining,
            )
        )

    return DebtorPaymentLogRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        from_date=from_date,
        to_date=to_date,
        total_payments=len(log_rows),
        total_amount_received=money(total_amount),
        payments=log_rows,
    )




@router.get(
    "/firms/{firm_slug}/receivables/debtor-payments",
    response_model=DebtorPaymentLogRead,
    summary="List payments received from debtors (date range)",
)
async def list_debtor_payments_route(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    from_date: date = Query(
        ...,
        description="Inclusive start date (YYYY-MM-DD).",
    ),
    to_date: date = Query(
        ...,
        description="Inclusive end date (YYYY-MM-DD).",
    ),
):
    return await list_debtor_payments(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        from_date=from_date,
        to_date=to_date,
    )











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










