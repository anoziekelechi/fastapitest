# api/receivables/logics.py

async def list_active_debtors(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    overdue_only: bool = False,
    phone_number: str | None = None,      # <-- optional filter
) -> DebtorListRead:
    """
    List open credit receipts (balance_due > 0), one row per receipt.

    Flat ledger view — each row is a receipt, not an aggregated
    customer. The frontend can group by phone or customer name if
    it wants, but the raw data is one receipt per row.

    Optional `phone_number` filter:
        When provided (e.g. from the "view all debts for this phone"
        link on a debtor statement), returns only that customer's
        open receipts. The result is the same shape — `DebtorListRead`
        — so the frontend reuses the list component verbatim.
    """
    firm, fid = await load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    today = date.today()

    # Build the query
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

    # Batch-load branches
    branch_ids = {r.branch_id for r in receipts}
    branches_by_id: dict[int, Branch] = {}
    if branch_ids:
        try:
            rows = await db.execute(
                select(Branch).where(col(Branch.id).in_(branch_ids))
            )
            branches_by_id = {
                b.id: b for b in rows.scalars().all() if b.id is not None
            }
        except Exception:
            logger.exception(
                "Failed to load branches for firm_id=%s", fid,
            )

    # Build flat rows
    debtor_rows: list[DebtorRowRead] = []
    overdue_count = 0

    for r in receipts:
        od = is_overdue(r.due_date, r.balance_due, today)
        if od:
            overdue_count += 1

        if overdue_only and not od:
            continue

        branch = branches_by_id.get(r.branch_id)
        days = days_overdue(r.due_date, today) if od else 0

        debtor_rows.append(
            DebtorRowRead(
                created_at=r.created_at,
                branch_no=branch.branch_no if branch else None,
                customer_name=r.customer_fullname or "Unknown Customer",
                customer_phone=r.customer_phone,
                base_total=r.base_total,
                amount_paid=r.amount_paid_base,
                balance_due=r.balance_due,
                receipt_no=r.receipt_number,
                is_overdue=od,
                days_overdue=days,
            )
        )

    return DebtorListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total=len(debtor_rows),
        overdue_count=overdue_count,
        debtors=debtor_rows,
    )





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






