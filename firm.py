
#am going by this design its what i want list all active_debtors one row per receipt
async def list_active_debtors(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    overdue_only: bool = False,
) -> DebtorListRead:
    """
    List open credit receipts (balance_due > 0), one row per receipt.

    Flat ledger view — each row is a receipt, not an aggregated
    customer. The frontend can group by phone or customer name if
    it wants, but the raw data is one receipt per row.
    """
    firm, fid = await load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    today = date.today()

    # 1. Load open credit receipts
    try:
        result = await db.execute(
            select(Receipt)
            .where(
                col(Receipt.firm_id) == fid,
                col(Receipt.sale_type) == SaleType.CREDIT_SALE,
                col(Receipt.balance_due) > 0,
            )
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load debtors for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load debtors. Please try again.",
        ) from exc

    # 2. Batch-load branches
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

    # 3. Build flat rows
    debtor_rows: list[DebtorRowRead] = []
    overdue_count = 0

    for r in receipts:
        od = is_overdue(r.due_date, r.balance_due, today)
        if od:
            overdue_count += 1

        if overdue_only and not od:
            continue

        branch = branches_by_id.get(r.branch_id)

        debtor_rows.append(
            DebtorRowRead(
                created_at=r.created_at,
                branch_no=branch.branch_no if branch else None,
                customer_name=r.customer_fullname or "Unknown Customer",
                base_total=r.base_total,
                amount_paid=r.amount_paid_base,
                balance_due=r.balance_due,
                receipt_no=r.receipt_number,
                is_overdue=od,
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




in frontend async def list_active_debtors() will list all open receipt as a link so if 
shop owner click on it it will lead to async def get_debtor_statement() of that receipt_no  
Full statement for one debtor identified by receipt_no then in viewing the detail of that debtor_statement via frontend
his phone_number will have a link "view all active debt link to this number" when shop owner click on it it will now
filter all debt link to that particular number so we need that function plus modification of get_debtor_statement
just like in days i create blog app one user can have many post frontend will list all post heading and author name if you click detail 
you see the contents then we have a link to that username to view all post by this author which will then list all post made by the that author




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
    firm, fid = await load_debtor_scope(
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


got this error 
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


No overloads for "select" match the provided arguments
  Argument types: (Label[Unknown], Label[Unknown], Label[Unknown], Label[Unknown], Label[Unknown], Label[Unknown])PylancereportCallIssue
(variable) receipt_number: str






