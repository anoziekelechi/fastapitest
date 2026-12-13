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






class DebtorStatementReceiptRow(BaseModel):
    """One receipt in the debtor's statement."""
    created_at: datetime
    receipt_no: str
    branch_no: str | None = None

    phone_number: str                 # the link target on the statement page
    customer_name: str

    base_total: Decimal
    amount_paid: Decimal
    balance_due: Decimal

    due_date: date | None = None
    is_overdue: bool
    days_overdue: int

    items: list[ReceiptItemRead] = []
    payment_dates: PaymentDatesRead

    @field_serializer("base_total", "amount_paid", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"


class DebtorStatementRead(BaseModel):
    """
    Full statement for one customer — from a specific receipt's
    context.

    Endpoint: `GET /firms/{fs}/receivables/receipts/{receipt_no}`

    The statement resolves the receipt's customer phone and then
    returns every credit receipt for that customer. The
    `phone_number` field at top level drives the frontend's
    "view all debts for this phone" link.
    """
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency

    # Customer identity — derived from the receipt's customer
    phone_number: str                 # the "view all debts" link target
    customer_name: str
    email: str | None = None
    address: str | None = None

    total_balance_due: Decimal
    overdue_amount: Decimal
    credit_receipts_count: int

    receipts: list[DebtorStatementReceiptRow]

    @field_serializer("total_balance_due", "overdue_amount")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"




class DebtorListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    base_currency: Currency
    total: int
    overdue_count: int
    debtors: list[DebtorRowRead]



class DebtorRowRead(BaseModel):
    created_at: datetime
    branch_no: str | None = None
    customer_name: str
    customer_phone: str              # <-- NEW — for the "view all by phone" link
    base_total: Decimal
    amount_paid: Decimal
    balance_due: Decimal
    receipt_no: str
    is_overdue: bool
    days_overdue: int

    @field_serializer("base_total", "amount_paid", "balance_due")
    def serialize_money(self, v: Decimal) -> str:
        return f"{v:.4f}"






# api/receivables/logics.py

from api.core.phone import normalize_phone_for_firm


async def get_debtor_statement(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> DebtorStatementRead:
    """
    Full statement for one customer, entered via a specific receipt.

    Endpoint: `GET /firms/{fs}/receivables/receipts/{receipt_no}`

    Flow:
        1. Resolve the receipt by number (404 if not found, 400 if
           not a credit sale).
        2. Read `receipt.customer_phone` — already E.164 in storage.
        3. Return every credit receipt for that customer, with items,
           payment dates, and overdue info.

    This is the "post detail page" — it opens from the debtor list,
    shows the specific receipt's customer's full credit history, and
    exposes the phone number as a link to the filtered list.
    """
    firm, fid = await load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    # ------------------------------------------------------------------
    # 1. Resolve the receipt
    # ------------------------------------------------------------------
    receipt = await get_receipt_by_number(db, receipt_no)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Receipt '{receipt_no}' not found for this firm.",
        )

    if receipt.sale_type != SaleType.CREDIT_SALE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Receipt '{receipt_no}' is not a credit sale. "
                f"Only credit receipts belong to debtors."
            ),
        )

    # `receipt.customer_phone` is already E.164 (stored normalized).
    # No need to normalize — we're reading from the DB, not user input.
    normalized_phone = receipt.customer_phone

    # ------------------------------------------------------------------
    # 2. Load every credit receipt for this customer
    # ------------------------------------------------------------------
    try:
        result = await db.execute(
            select(Receipt)
            .where(
                col(Receipt.firm_id) == fid,
                col(Receipt.customer_phone) == normalized_phone,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
            )
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtor statement firm_id=%s phone=%s",
            fid, normalized_phone,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtor statement. Please try again.",
        ) from exc

    if not receipts:
        # Shouldn't happen — we already found one receipt above.
        # Defensive: if it does, the DB is inconsistent.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Debtor statement could not be loaded.",
        )

    # ------------------------------------------------------------------
    # 3. Eager-load items and payments per receipt
    # ------------------------------------------------------------------
    for r in receipts:
        try:
            await db.refresh(r, ["items", "payments"])
        except Exception:
            logger.exception(
                "Failed to load relations for receipt=%s",
                r.receipt_number,
            )

    # ------------------------------------------------------------------
    # 4. Batch-load payment method names
    # ------------------------------------------------------------------
    method_ids = set()
    for r in receipts:
        method_ids.add(r.payment_method_id)
        for p in (r.payments or []):
            method_ids.add(p.payment_method_id)

    methods_by_id: dict[int, str] = {}
    if method_ids:
        try:
            rows = await db.execute(
                select(FirmPaymentMethod)
                .where(col(FirmPaymentMethod.id).in_(method_ids))
            )
            methods_by_id = {
                m.id: m.name
                for m in rows.scalars().all()
                if m.id is not None
            }
        except Exception:
            logger.exception(
                "Failed to load payment methods for firm_id=%s", fid,
            )

    # ------------------------------------------------------------------
    # 5. Batch-load branches
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 6. Aggregate + build
    # ------------------------------------------------------------------
    today = date.today()
    total_balance_due = Decimal("0.00")
    overdue_amount = Decimal("0.00")

    receipt_rows: list[DebtorStatementReceiptRow] = []

    for r in receipts:
        total_balance_due += r.balance_due
        od = is_overdue(r.due_date, r.balance_due, today)
        days = days_overdue(r.due_date, today) if od else 0
        if od:
            overdue_amount += r.balance_due

        branch = branches_by_id.get(r.branch_id)

        payment_dates = to_payment_dates_read(
            receipt=r,
            payment_methods_by_id=methods_by_id,
        )

        receipt_rows.append(
            DebtorStatementReceiptRow(
                created_at=r.created_at,
                receipt_no=r.receipt_number,
                branch_no=branch.branch_no if branch else None,
                phone_number=r.customer_phone,
                customer_name=r.customer_fullname,
                base_total=r.base_total,
                amount_paid=r.amount_paid_base,
                balance_due=r.balance_due,
                due_date=r.due_date,
                is_overdue=od,
                days_overdue=days,
                items=[
                    to_receipt_item_read(i) for i in (r.items or [])
                ],
                payment_dates=payment_dates,
            )
        )

    latest = receipts[0]

    return DebtorStatementRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        phone_number=normalized_phone,
        customer_name=latest.customer_fullname or "Unknown Customer",
        email=latest.customer_email,
        address=latest.customer_address,
        total_balance_due=money(total_balance_due),
        overdue_amount=money(overdue_amount),
        credit_receipts_count=len(receipts),
        receipts=receipt_rows,
            )





@router.get(
    "/firms/{firm_slug}/receivables/receipts/{receipt_no}",
    response_model=DebtorStatementRead,
    summary="Full credit statement for the customer of one receipt",
)
async def get_debtor_statement_by_receipt(
    firm_slug: str,
    receipt_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await get_debtor_statement(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )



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




@router.get(
    "/firms/{firm_slug}/receivables/debtors",
    response_model=DebtorListRead,
    summary="List open credit receipts (optionally filtered by phone)",
)
async def list_debtors(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    overdue_only: bool = Query(
        default=False,
        description="Return only overdue receipts",
    ),
    phone_number: str | None = Query(
        default=None,
        description=(
            "Filter to one customer's open receipts. "
            "Accepts local or international format."
        ),
    ),
):
    return await list_active_debtors(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        overdue_only=overdue_only,
        phone_number=phone_number,
    )



