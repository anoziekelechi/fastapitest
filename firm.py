
async def create_receipt(
    firm_slug: str,
    branch_slug: str,
    data: ReceiptCreate,
    db: AsyncSession,
    current_user: ReadUser,
    mailer: FastMail,
    background_tasks: BackgroundTasks,
) -> dict:
    """
    Create a receipt (multi-item) and record the initial payment.

    Every receipt — regardless of sale_type — has:
        - One or more items (in `receipt.items`)
        - One initial payment (in `receipt.payments`)
        - A primary payment method (on `receipt.payment_method_id`)

    Sale-type rules enforced here:
        - IMMEDIATE   : deposit == base_total, goods delivered, PAID
        - CREDIT_SALE : 0 < deposit < base_total, goods delivered, PARTIAL
        - LAYAWAY     : 0 < deposit < base_total, goods held, PARTIAL

    Exchange-rate rules enforced here:
        - `daily_exchange_rate` is rejected when no component needs
          conversion (Ghana/Nigeria always; Liberia when everything
          is in USD).
        - `resolve_currency_and_rate` rejects a rate passed for a
          component that's already in the base currency.
    """
    guard_user_state(current_user)

    # ------------------------------------------------------------------
    # 1. Firm + access + state
    # ------------------------------------------------------------------
    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )
    guard_firm_state(firm)

    # ------------------------------------------------------------------
    # 2. Branch
    # ------------------------------------------------------------------
    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    # ------------------------------------------------------------------
    # 3. Reject daily_exchange_rate when nothing needs conversion
    #
    # This is the "Ghana firm sends a rate they don't need" guard
    # AND the "Liberia firm pays in USD and sends an LRD rate" guard.
    # The rate is only meaningful when at least one component (item
    # or payment) is in a non-base currency.
    # ------------------------------------------------------------------
    all_currencies: set[Currency] = set()
    for item in data.items:
        all_currencies.add(item.item_currency or firm.base_currency)
    if data.initial_payment.payment_currency is not None:
        all_currencies.add(data.initial_payment.payment_currency)

    needs_rate = any(c != firm.base_currency for c in all_currencies)

    if data.daily_exchange_rate is not None and not needs_rate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"daily_exchange_rate must not be provided: every "
                f"item and payment is in {firm.base_currency.value}, "
                f"the firm's base currency. No conversion is needed."
            ),
        )

    # ------------------------------------------------------------------
    # 4. Build item rows — this ALSO rejects per-item rates for
    #    base-currency components via `resolve_currency_and_rate`.
    #
    # `_build_item_rows` returns:
    #     item_rows       : list[ReceiptItem] (not yet DB-attached)
    #     item_total_base : sum of line_total_base across all items
    #     display_currency: first item's resolved currency
    #     receipt_rate    : first item's rate (None if first is base)
    # ------------------------------------------------------------------
    item_rows, item_total_base, display_currency, receipt_rate = (
        _build_item_rows(
            raw_items=data.items,
            firm=firm,
            daily_exchange_rate=data.daily_exchange_rate,
        )
    )

    # ------------------------------------------------------------------
    # 5. Apply receipt-level discount / tax / shipping
    #
    # These are in the firm's base currency. base_total is the final
    # amount owed by the customer:
    #     base_total = item_total_base - discount + tax + shipping
    # ------------------------------------------------------------------
    base_total = money(
        item_total_base
        - data.discount
        + data.tax
        + data.shipping
    )

    if base_total <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Receipt total must be greater than 0.",
        )

    # ------------------------------------------------------------------
    # 6. Resolve initial payment currency + rate
    #
    # The top-level `daily_exchange_rate` is the fallback; the payment
    # can override it with its own rate. This is the case where the
    # sale is in LRD (so the top-level rate exists) but the customer
    # pays the deposit in USD (base) — the payment rate resolves to
    # None because payment_currency == base.
    # ------------------------------------------------------------------
    effective_payment_rate = (
        data.initial_payment.daily_exchange_rate
        or data.daily_exchange_rate
    )

    payment_currency, payment_rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.initial_payment.payment_currency,
        provided_rate=effective_payment_rate,
        context_label="initial payment",
    )

    # ------------------------------------------------------------------
    # 7. Validate deposit against sale_type
    # ------------------------------------------------------------------
    deposit = money(data.initial_payment.amount_base)

    if data.sale_type == SaleType.IMMEDIATE:
        if deposit != base_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Immediate sales must be paid in full "
                    f"({base_total} {firm.base_currency.value})."
                ),
            )
        initial_status = PaymentStatus.PAID
        goods_delivered = True

    elif data.sale_type == SaleType.CREDIT_SALE:
        if deposit <= 0 or deposit >= base_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{data.sale_type.value} requires a partial "
                    f"deposit between 0 and {base_total} "
                    f"{firm.base_currency.value}."
                ),
            )
        initial_status = PaymentStatus.PARTIAL
        goods_delivered = True

    elif data.sale_type == SaleType.LAYAWAY:
        if deposit <= 0 or deposit >= base_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{data.sale_type.value} requires a partial "
                    f"deposit between 0 and {base_total} "
                    f"{firm.base_currency.value}."
                ),
            )
        initial_status = PaymentStatus.PARTIAL
        goods_delivered = False

    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported sale type: {data.sale_type}.",
        )

    # ------------------------------------------------------------------
    # 8. Payment method — must belong to firm's country
    # ------------------------------------------------------------------
    payment_method = await get_firm_payment_method_by_id(
        db,
        data.initial_payment.payment_method_id,
        firm_country=firm.country,
    )

    # ------------------------------------------------------------------
    # 9. Prepare the parent receipt
    #
    # `product_name`, `quantity`, `unit_price` on the parent are
    # legacy fields kept for old PDF templates. We summarize the
    # item list into them.
    # ------------------------------------------------------------------
    product_name, total_qty, unit_price_placeholder = (
        _summarize_items_for_parent(item_rows)
    )

    # The receipt's `sale_total`:
    #   - base currency sale  : equals base_total
    #   - foreign sale        : sum of foreign line totals in the
    #                           display currency (mixed-currency
    #                           quick sales keep the foreign side
    #                           consistent with `display_currency`)
    sale_total_display = (
        base_total
        if display_currency == firm.base_currency
        else money(
            sum(
                (
                    i.line_total_foreign
                    for i in item_rows
                    if i.item_currency == display_currency
                ),
                start=Decimal("0.00"),
            )
        )
    )

    receipt = Receipt(
        firm_id=fid,
        branch_id=bid,
        payment_method_id=data.initial_payment.payment_method_id,

        # Customer
        customer_fullname=data.customer_fullname,
        customer_email=data.customer_email,
        customer_address=data.customer_address,
        customer_phone=data.customer_phone,

        # Legacy parent summary
        product_name=product_name,
        serial_number="N/A",
        quantity=total_qty,
        unit_price=unit_price_placeholder,
        discount=data.discount,
        tax=data.tax,
        shipping=data.shipping,
        subtotal=item_total_base,
        net_total=money(item_total_base - data.discount),
        grand_total=base_total,

        # Sale state
        sale_type=data.sale_type,
        goods_delivered=goods_delivered,
        status=initial_status,
        due_date=data.due_date,

        # Pricing currency
        sale_currency=display_currency,
        sale_total=sale_total_display,
        sale_exchange_rate=receipt_rate,

        # Accounting base currency
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,

        # Audit
        prepared_by=current_user.email,
    )

    # Attach items before add so they're flushed in the same INSERT batch
    receipt.items = item_rows

    db.add(receipt)

    # ------------------------------------------------------------------
    # 10. Flush
    # ------------------------------------------------------------------
    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after receipt IntegrityError: firm_id=%s",
                fid,
            )
        logger.warning(
            "Receipt creation violated a database integrity constraint: "
            "firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The receipt conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after receipt flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing receipt: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to create receipt. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after unexpected receipt flush error: "
                "firm_id=%s", fid,
            )
        logger.exception(
            "Unexpected error while flushing receipt: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while creating receipt.",
        ) from exc

    # ------------------------------------------------------------------
    # 11. Generate slug — depends on receipt.id, so post-flush
    # ------------------------------------------------------------------
    try:
        receipt.slug = generate_slug(
            receipt.receipt_number,
            receipt.id,  # type: ignore[arg-type]
        )
    except Exception:
        await db.rollback()
        logger.exception(
            "Failed to generate slug for receipt firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create receipt. Please try again.",
        )

    # ------------------------------------------------------------------
    # 12. Apply initial payment — updates receipt.amount_paid_base,
    #     receipt.balance_due, receipt.status, and (for layaway at
    #     100%) receipt.goods_delivered.
    #
    #     For IMMEDIATE sales, `_apply_payment` will set status=PAID
    #     because deposit == base_total. For credit/layaway it sets
    #     status=PARTIAL. Both already set above; _apply_payment
    #     re-confirms it via the same math.
    # ------------------------------------------------------------------
    payment = _apply_payment(
        receipt=receipt,
        amount_base=deposit,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    # ------------------------------------------------------------------
    # 13. Commit
    # ------------------------------------------------------------------
    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Receipt commit failed or has an uncertain outcome: "
            "firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The receipt creation could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 14. Refresh — load payments and items for the response
    # ------------------------------------------------------------------
    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after create: firm_id=%s", fid,
        )

    # ------------------------------------------------------------------
    # 15. Queue email (only when a customer email was provided)
    # ------------------------------------------------------------------
    if data.customer_email:
        background_tasks.add_task(
            send_receipt_email,
            receipt_number=receipt.receipt_number,
            firm_id=fid,
            mailer=mailer,
        )

    logger.info(
        "Receipt %s created: firm_id=%s branch_id=%s sale_type=%s "
        "items=%s base_total=%s %s deposit=%s %s "
        "sale_currency=%s sale_rate=%s user_id=%s",
        receipt.receipt_number, fid, bid, data.sale_type.value,
        len(item_rows), base_total, firm.base_currency.value,
        deposit, firm.base_currency.value,
        display_currency.value,
        receipt_rate if receipt_rate is not None else "none",
        current_user.id,
    )

    # ------------------------------------------------------------------
    # 16. Assemble and return
    # ------------------------------------------------------------------
    methods_by_id = await _load_all_payment_methods_for_receipt(
        receipt, db,
    )

    return {
        "message": "Receipt created successfully.",
        "receipt": to_receipt_read(
            receipt,
            firm=firm,
            branch=branch,
            payment_method=payment_method,
            payment_methods_by_id=methods_by_id,
        ),
    }


# up to date
async def read_receipt_per_branch(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> BranchReceiptListRead:
    """
    List a branch's receipts, split into three sale types.

    - `immediate_sales`: customers who paid in full and took goods
    - `credit_sales`: customers who paid partial and took goods
    - `layaways`: customers who paid partial and left goods with you

    Pagination applies to the union — the three buckets reflect
    whatever rows the current page returned.
    """
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.branch_id) == bid)
            .order_by(col(Receipt.created_at).desc())
            .offset(skip)
            .limit(limit)
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipts. Please try again.",
        ) from exc

    # ------------------------------------------------------------------
    # Bucket by sale_type — three mutually exclusive groups
    # ------------------------------------------------------------------
    immediate_sales: list[Receipt] = []
    credit_sales: list[Receipt] = []
    layaways: list[Receipt] = []

    for r in receipts:
        if r.sale_type == SaleType.IMMEDIATE:
            immediate_sales.append(r)
        elif r.sale_type == SaleType.CREDIT_SALE:
            credit_sales.append(r)
        elif r.sale_type == SaleType.LAYAWAY:
            layaways.append(r)

    return BranchReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        branch_id=bid,
        branch_no=branch.branch_no,
        immediate_sales_total=len(immediate_sales),
        credit_sales_total=len(credit_sales),
        layaways_total=len(layaways),
        immediate_sales=to_receipt_list(immediate_sales),
        credit_sales=to_receipt_list(credit_sales),
        layaways=to_layaway_list(layaways),
    )
# up to date
async def list_receipt_per_firm(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> FirmReceiptListRead:
    """Firm-wide receipts, split into three sale types."""
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.firm_id) == fid)
            .order_by(col(Receipt.created_at).desc())
            .offset(skip)
            .limit(limit)
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipts. Please try again.",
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
                branch_id_of(b): b for b in rows.scalars().all()
            }
        except Exception:
            logger.exception(
                "Failed to batch-load branches for firm_id=%s", fid,
            )

    # ------------------------------------------------------------------
    # Bucket by sale_type — three mutually exclusive groups
    # ------------------------------------------------------------------
    immediate_sales: list[Receipt] = []
    credit_sales: list[Receipt] = []
    layaways: list[Receipt] = []

    for r in receipts:
        if r.sale_type == SaleType.IMMEDIATE:
            immediate_sales.append(r)
        elif r.sale_type == SaleType.CREDIT_SALE:
            credit_sales.append(r)
        elif r.sale_type == SaleType.LAYAWAY:
            layaways.append(r)

    return FirmReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        immediate_sales_total=len(immediate_sales),
        credit_sales_total=len(credit_sales),
        layaways_total=len(layaways),
        immediate_sales=to_firm_receipt_list(
            immediate_sales, branches_by_id,
        ),
        credit_sales=to_firm_receipt_list(
            credit_sales, branches_by_id,
        ),
        layaways=[
            to_firm_layaway_list_item(r, branches_by_id.get(r.branch_id))
            for r in layaways
        ],
    )



async def read_cash_receipt(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> CashReceiptRead:
    """
    Full immediate-sale detail by receipt_no.

    Refused if the receipt is not an IMMEDIATE sale. Immediate
    sales are paid in full at creation — no installments, no
    balances. This endpoint serves as the reprint/audit view for
    completed cash sales.
    """
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    receipt = await get_receipt_by_number(db, receipt_no)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Receipt '{receipt_no}' not found for this firm.",
        )

    if receipt.sale_type != SaleType.IMMEDIATE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Receipt '{receipt_no}' is a "
                f"{receipt.sale_type.value}, not an Immediate sale."
            ),
        )

    try:
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to load cash receipt relations for %s", receipt_no,
        )

    branch = await db.get(Branch, receipt.branch_id)

    return to_cash_receipt_read(receipt, branch=branch)
