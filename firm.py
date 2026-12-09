
# =============================================================================
# CREATE — standard receipt
# =============================================================================

async def create_receipt(
    firm_slug: str,
    branch_slug: str,
    data: ReceiptCreate,
    db: AsyncSession,
    current_user: ReadUser,
    mailer: FastMail,
    background_tasks: BackgroundTasks,
) -> dict:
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
    guard_firm_state(firm)
    
    subscription = await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    # Reject top-level daily_exchange_rate when nothing needs it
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

    item_rows, item_total_base, display_currency, receipt_rate = (
        build_item_rows(
            raw_items=data.items,
            firm=firm,
            daily_exchange_rate=data.daily_exchange_rate,
        )
    )

    base_total = money(
        item_total_base - data.discount + data.tax + data.shipping
    )

    if base_total <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Receipt total must be greater than 0.",
        )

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

    payment_method = await get_firm_payment_method_by_id(
        db,
        data.initial_payment.payment_method_id,
        firm_country=firm.country,
    )

    product_name, total_qty, unit_price_placeholder = (
        summarize_items_for_parent(item_rows)
    )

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
        customer_fullname=data.customer_fullname,
        customer_email=data.customer_email,
        customer_address=data.customer_address,
        customer_phone=data.customer_phone,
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
        sale_type=data.sale_type,
        goods_delivered=goods_delivered,
        status=initial_status,
        due_date=data.due_date,
        sale_currency=display_currency,
        sale_total=sale_total_display,
        exchange_rate=receipt_rate,
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
        prepared_by=current_user.email,
    )

    receipt.items = item_rows
    db.add(receipt)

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

    payment = apply_payment(
        receipt=receipt,
        amount_base=deposit,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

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

    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after create: firm_id=%s", fid,
        )

    if data.customer_email:
        background_tasks.add_task(
            send_receipt_email,
            receipt_number=receipt.receipt_number,
            firm_id=fid,
            mailer=mailer,
        )

    logger.info(
        "Receipt %s created: firm_id=%s branch_id=%s sale_type=%s "
        "items=%s base_total=%s %s deposit=%s %s user_id=%s",
        receipt.receipt_number, fid, bid, data.sale_type.value,
        len(item_rows), base_total, firm.base_currency.value,
        deposit, firm.base_currency.value, current_user.id,
    )

    methods_by_id = await load_all_payment_methods_for_receipt(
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





# =============================================================================
# CREATE — quick sale
# =============================================================================

async def create_quick_sale(
    firm_slug: str,
    branch_slug: str,
    data: QuickSaleCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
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
    guard_firm_state(firm)

    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    payment_method = await get_firm_payment_method_by_id(
        db,
        data.payment_method_id,
        firm_country=firm.country,
    )

    item_rows, base_total, display_currency, receipt_rate = (
        build_item_rows(
            raw_items=data.items,
            firm=firm,
            daily_exchange_rate=data.daily_exchange_rate,
        )
    )

    if base_total <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Quick sale total must be greater than 0.",
        )

    payment_currency, payment_rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.payment_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="payment",
    )

    product_name, total_qty, unit_price_placeholder = (
        summarize_items_for_parent(item_rows)
    )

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
        payment_method_id=data.payment_method_id,
        is_bulk_daily_sale=True,
        customer_fullname=data.customer_fullname or "Walk-in customer",
        customer_email=data.customer_email,
        customer_address=data.customer_address or "In-store",
        customer_phone=data.customer_phone or "N/A",
        product_name=product_name,
        serial_number="N/A",
        quantity=total_qty,
        unit_price=unit_price_placeholder,
        discount=Decimal("0.00"),
        tax=Decimal("0.00"),
        shipping=Decimal("0.00"),
        subtotal=base_total,
        net_total=base_total,
        grand_total=base_total,
        sale_type=SaleType.IMMEDIATE,
        goods_delivered=True,
        status=PaymentStatus.PAID,
        due_date=None,
        sale_currency=display_currency,
        sale_total=sale_total_display,
        exchange_rate=receipt_rate,
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
        prepared_by=current_user.email,
    )

    receipt.items = item_rows
    db.add(receipt)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after quick sale IntegrityError: "
                "firm_id=%s", fid,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The quick sale conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after quick sale flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing quick sale: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to record quick sale. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    try:
        receipt.slug = generate_slug(
            receipt.receipt_number,
            receipt.id,  # type: ignore[arg-type]
        )
    except Exception:
        await db.rollback()
        logger.exception(
            "Failed to generate slug for quick sale firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to record quick sale. Please try again.",
        )

    payment = apply_payment(
        receipt=receipt,
        amount_base=base_total,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after quick sale commit "
                "error: firm_id=%s", fid,
            )
        logger.exception(
            "Quick sale commit failed or has an uncertain outcome: "
            "firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The quick sale could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to refresh quick sale after create: firm_id=%s", fid,
        )

    logger.info(
        "Quick sale %s recorded: firm_id=%s branch_id=%s "
        "items=%s base_total=%s %s user_id=%s",
        receipt.receipt_number, fid, bid, len(item_rows),
        base_total, firm.base_currency.value, current_user.id,
    )

    methods_by_id = await load_all_payment_methods_for_receipt(
        receipt, db,
    )

    return {
        "message": "Quick sale recorded successfully.",
        "receipt": to_receipt_read(
            receipt,
            firm=firm,
            branch=branch,
            payment_method=payment_method,
            payment_methods_by_id=methods_by_id,
        ),
    }








# =============================================================================
# SHARED BALANCE PAYMENT
# =============================================================================

async def _record_balance_payment(
    *,
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    expected_sale_type: SaleType,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Firm, Branch, FirmPaymentMethod]:
    """Shared implementation for layaway / credit-sale balance payments."""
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

    if receipt.sale_type != expected_sale_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Receipt '{receipt_no}' is a "
                f"{receipt.sale_type.value}, not a "
                f"{expected_sale_type.value}."
            ),
        )

    if receipt.status == PaymentStatus.PAID:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This {expected_sale_type.value} is already fully "
                f"paid."
            ),
        )

    payment_currency, payment_rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.payment_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="payment",
    )

    payment_method = await get_firm_payment_method_by_id(
        db, data.payment_method_id, firm_country=firm.country,
    )

    amount_base = money(data.amount_base)
    payment = apply_payment(
        receipt=receipt,
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after balance payment IntegrityError: "
                "receipt_id=%s", receipt.id,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The payment conflicts with an existing record.",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after balance payment flush error: "
                "receipt_id=%s", receipt.id,
            )
        logger.exception(
            "Database error while flushing balance payment: "
            "receipt_id=%s", receipt.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to record payment. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: "
                "receipt_id=%s", receipt.id,
            )
        logger.exception(
            "Balance payment commit failed or has an uncertain "
            "outcome: receipt_id=%s", receipt.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The payment could not be confirmed. "
                "Check the receipt's current state before retrying."
            ),
        ) from exc

    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after balance payment: "
            "receipt_id=%s", receipt.id,
        )

    branch = await db.get(Branch, receipt.branch_id)
    assert branch is not None

    return receipt, firm, branch, payment_method






# also  is this an error when i hover over this i see
"payment_method" is not accessed



async def record_layaway_payment(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    receipt, firm, branch, payment_method = await _record_balance_payment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        expected_sale_type=SaleType.LAYAWAY,
        db=db,
        current_user=current_user,
    )

    logger.info(
        "Layaway payment recorded: receipt_no=%s amount_base=%s %s "
        "balance_due=%s delivered=%s user_id=%s",
        receipt.receipt_number,
        data.amount_base, firm.base_currency.value,
        receipt.balance_due, receipt.goods_delivered,
        current_user.id,
    )

    released = (
        receipt.goods_delivered
        and receipt.balance_due == Decimal("0.00")
    )
    return {
        "message": (
            "Payment recorded successfully. Goods are released."
            if released
            else "Payment recorded successfully."
        ),
        "layaway": to_layaway_read(receipt, branch=branch),
    }
    


async def record_installment_payment(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    receipt, firm, branch, payment_method = await _record_balance_payment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        expected_sale_type=SaleType.CREDIT_SALE,
        db=db,
        current_user=current_user,
    )

    logger.info(
        "Installment payment recorded: receipt_no=%s amount_base=%s %s "
        "balance_due=%s user_id=%s",
        receipt.receipt_number,
        data.amount_base, firm.base_currency.value,
        receipt.balance_due, current_user.id,
    )

    return {
        "message": "Installment payment recorded successfully.",
        "installment": to_installment_read(receipt, branch=branch),
    }



