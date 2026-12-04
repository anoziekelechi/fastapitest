







# =============================================================================
# READ — single generic (any sale_type)
# =============================================================================

async def read_single_receipt(
    receipt_number: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> ReceiptRead:
    receipt, firm, branch = await _load_owned_receipt(
        receipt_number, db, current_user,
    )

    try:
        await db.refresh(receipt, ["payments", "items"])
    except Exception:
        logger.exception(
            "Failed to load relations for receipt=%s", receipt_number,
        )

    methods_by_id = await _load_all_payment_methods_for_receipt(
        receipt, db,
    )
    primary_method = methods_by_id.get(receipt.payment_method_id)

    return to_receipt_read(
        receipt,
        firm=firm,
        branch=branch,
        payment_method=primary_method,
        payment_methods_by_id=methods_by_id,
    )


# =============================================================================
# CSV EXPORTS
# =============================================================================

async def export_branch_receipt_csv(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[bytes, str]:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(404, f"Firm '{firm_slug}' not found")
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
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for CSV export branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        ) from exc

    csv_bytes = _build_receipts_csv(receipts)
    filename = (
        f"receipts-{firm.slug or fid}-branch-{branch.branch_no}.csv"
    )
    return csv_bytes, filename


async def export_firm_receipt_csv(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[bytes, str]:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(404, f"Firm '{firm_slug}' not found")
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.firm_id) == fid)
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for CSV export firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        ) from exc

    csv_bytes = _build_receipts_csv(receipts)
    filename = f"receipts-{firm.slug or fid}.csv"
    return csv_bytes, filename


def _build_receipts_csv(
    receipts: list[Receipt] | tuple[Receipt, ...],
) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    writer.writerow([
        "Receipt Number",
        "Date",
        "Sale Type",
        "Status",
        "Goods Delivered",
        "Due Date",
        "Customer Name",
        "Customer Email",
        "Customer Phone",
        "Customer Address",
        "Sale Currency",
        "Sale Total",
        "Sale Exchange Rate",
        "Base Currency",
        "Base Total",
        "Amount Paid (Base)",
        "Balance Due (Base)",
        "Is Quick Sale",
        "Prepared By",
    ])

    for r in receipts:
        writer.writerow([
            r.receipt_number,
            r.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            r.sale_type.value if hasattr(r.sale_type, "value") else r.sale_type,
            r.status.value if hasattr(r.status, "value") else r.status,
            "Yes" if r.goods_delivered else "No",
            r.due_date.isoformat() if r.due_date else "",
            r.customer_fullname,
            r.customer_email or "",
            r.customer_phone,
            r.customer_address,
            r.sale_currency.value if hasattr(r.sale_currency, "value") else r.sale_currency,
            f"{r.sale_total:.4f}",
            (
                ""
                if r.sale_exchange_rate is None
                else f"{r.sale_exchange_rate:.6f}"
            ),
            r.base_currency.value if hasattr(r.base_currency, "value") else r.base_currency,
            f"{r.base_total:.4f}",
            f"{r.amount_paid_base:.4f}",
            f"{r.balance_due:.4f}",
            "Yes" if r.is_bulk_daily_sale else "No",
            r.prepared_by,
        ])

    return buffer.getvalue().encode("utf-8")




"""Receipt routes."""







