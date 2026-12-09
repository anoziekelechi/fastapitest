async def create_quick_sale(
    firm_slug: str,
    branch_slug: str,
    data: QuickSaleCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record a bulk walk-in sale (no per-customer receipt issued).

    Same write path as `create_receipt` with three differences:
        - `is_bulk_daily_sale=True`
        - Customer fields are optional (walk-in defaults)
        - Always full payment (no credit / layaway)

    Gates:
        - User state (account active)
        - Firm ownership/admin
        - Firm state (not disabled)
        - Firm has active Receipt subscription (paid or trial)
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
    # 2. Subscription gate
    # ------------------------------------------------------------------
    subscription = await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )

    # ------------------------------------------------------------------
    # 3. Branch
    # ------------------------------------------------------------------
    branch = await get_branch_by_firm_and_slug(
        db, firm_id=fid, branch_slug=branch_slug,
    )
    assert branch is not None
    bid = branch_id_of(branch)

    # ------------------------------------------------------------------
    # 4. Payment method
    # ------------------------------------------------------------------
    payment_method = await get_firm_payment_method_by_id(
        db,
        data.payment_method_id,
        firm_country=firm.country,
    )

    # ------------------------------------------------------------------
    # 5. Build item rows
    # ------------------------------------------------------------------
    item_rows, base_total, display_currency, receipt_rate = (
        _build_item_rows(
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

    # ------------------------------------------------------------------
    # 6. Resolve payment currency + rate
    # ------------------------------------------------------------------
    payment_currency, payment_rate = resolve_currency_and_rate(
        firm_country=firm.country,
        base_currency=firm.base_currency,
        chosen_currency=data.payment_currency,
        provided_rate=data.daily_exchange_rate,
        context_label="payment",
    )

    # ------------------------------------------------------------------
    # 7. Prepare the parent receipt
    # ------------------------------------------------------------------
    product_name, total_qty, unit_price_placeholder = (
        _summarize_items_for_parent(item_rows)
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
        sale_exchange_rate=receipt_rate,
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
        prepared_by=current_user.email,
    )

    receipt.items = item_rows
    db.add(receipt)

    # ------------------------------------------------------------------
    # 8. Flush
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 9. Slug
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 10. Apply full payment
    # ------------------------------------------------------------------
    payment = _apply_payment(
        receipt=receipt,
        amount_base=base_total,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    # ------------------------------------------------------------------
    # 11. Commit
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 12. Refresh
    # ------------------------------------------------------------------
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
        "items=%s base_total=%s %s subscription=%s user_id=%s",
        receipt.receipt_number, fid, bid, len(item_rows),
        base_total, firm.base_currency.value,
        "trial" if subscription.is_on_trial else "paid",
        current_user.id,
    )

    # ------------------------------------------------------------------
    # 13. Return
    # ------------------------------------------------------------------
    methods_by_id = await _load_all_payment_methods_for_receipt(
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
