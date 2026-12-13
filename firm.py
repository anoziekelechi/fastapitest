# api/receivables/logics.py

from sqlalchemy import select as sa_select
from sqlmodel import col, select as sm_select


# ... elsewhere in the module for simple entity queries ...

# For the debtor payments log query:
result = await db.execute(
    sa_select(
        col(ReceiptPayment.created_at).label("paid_at"),
        col(Receipt.receipt_number).label("receipt_no"),
        col(Receipt.branch_id).label("branch_id"),
        col(Receipt.customer_fullname).label("customer_name"),
        col(ReceiptPayment.amount_base).label("amount_received"),
        col(Receipt.balance_due).label("balance_remaining"),
    )
    .join(Receipt, col(ReceiptPayment.receipt_id) == col(Receipt.id))
    .where(
        col(Receipt.firm_id) == fid,
        col(Receipt.sale_type) == SaleType.CREDIT_SALE,
        col(ReceiptPayment.created_at) >= from_dt,
        col(ReceiptPayment.created_at) <= to_dt,
    )
    .order_by(col(ReceiptPayment.created_at).desc())
)
rows = list(result.all())









# api/receivables/logics.py

from api.core.phone import normalize_phone_for_firm









async def list_active_debtors(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    overdue_only: bool = False,
    phone_number: str | None = None,
) -> DebtorListRead:
    """
    List open credit receipts (balance_due > 0), one row per receipt.

    Optional filters:
        - `overdue_only`: return only overdue receipts.
        - `phone_number`: filter to one customer's open receipts
          (used by the "view all debts for this phone" link on the
          statement page).
    """
    firm, fid = await load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    today = date.today()

    query = (
        select(Receipt)
        .where(
            col(Receipt.firm_id) == fid,
            col(Receipt.sale_type) == SaleType.CREDIT_SALE,
            col(Receipt.balance_due) > 0,
        )
        .order_by(col(Receipt.created_at).desc())
    )

    if phone_number is not None:
        try:
            normalized_phone = normalize_phone_for_firm(
                phone_number, firm_country=firm.country,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid phone number: {exc}",
            ) from exc
        query = query.where(
            col(Receipt.customer_phone) == normalized_phone,
        )

    try:
        result = await db.execute(query)
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtors for firm_id=%s phone=%s",
            fid, phone_number,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtors. Please try again.",
        ) from exc

    # ... batch-load branches, build DebtorRowRead rows, return ...

    return DebtorListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total=len(debtor_rows),
        overdue_count=overdue_count,
        debtors=debtor_rows,
    )






