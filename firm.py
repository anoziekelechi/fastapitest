# api/receipts/routes.py

from typing import Literal


@router.get(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts/csv",
    response_class=Response,
    summary="Download branch receipts as CSV (optionally filtered by sale type)",
)
async def branch_csv(
    firm_slug: str,
    branch_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    sale_type: Literal[
        "all", "immediate", "credit", "layaway",
    ] = Query(
        default="all",
        description=(
            "Filter by sale type. `all` returns every receipt; "
            "`immediate` returns only immediate sales, etc. The CSV "
            "columns vary by type — see the schema for details."
        ),
    ),
):
    csv_bytes, filename = await export_branch_receipt_csv(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        db=db,
        current_user=current_user,
        sale_type=sale_type,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/firms/{firm_slug}/receipts/csv",
    response_class=Response,
    summary="Download firm-wide receipts as CSV (optionally filtered by sale type)",
)
async def firm_csv(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    sale_type: Literal[
        "all", "immediate", "credit", "layaway",
    ] = Query(default="all"),
):
    csv_bytes, filename = await export_firm_receipt_csv(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        sale_type=sale_type,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )





# api/receipts/logics.py

from typing import Literal

SaleTypeFilter = Literal["all", "immediate", "credit", "layaway"]


def _sale_type_from_filter(
    sale_type: SaleTypeFilter,
) -> SaleType | None:
    """Map the API filter to a SQLAlchemy enum value, or None for all."""
    match sale_type:
        case "immediate":
            return SaleType.IMMEDIATE
        case "credit":
            return SaleType.CREDIT_SALE
        case "layaway":
            return SaleType.LAYAWAY
        case "all":
            return None
    raise ValueError(f"Unknown sale_type filter: {sale_type}")


async def export_branch_receipt_csv(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    sale_type: SaleTypeFilter = "all",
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

    # Build query with optional sale_type filter
    query = (
        select(Receipt)
        .where(col(Receipt.branch_id) == bid)
        .order_by(col(Receipt.created_at).desc())
    )
    enum_filter = _sale_type_from_filter(sale_type)
    if enum_filter is not None:
        query = query.where(col(Receipt.sale_type) == enum_filter)

    try:
        result = await db.execute(query)
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for CSV export branch_id=%s "
            "sale_type=%s", bid, sale_type,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        ) from exc

    csv_bytes = _build_receipts_csv(receipts, sale_type=sale_type)
    filename = (
        f"receipts-{firm.slug or fid}-branch-{branch.branch_no}"
        f"-{sale_type}.csv"
    )
    return csv_bytes, filename


async def export_firm_receipt_csv(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    sale_type: SaleTypeFilter = "all",
) -> tuple[bytes, str]:
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(404, f"Firm '{firm_slug}' not found")
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    query = (
        select(Receipt)
        .where(col(Receipt.firm_id) == fid)
        .order_by(col(Receipt.created_at).desc())
    )
    enum_filter = _sale_type_from_filter(sale_type)
    if enum_filter is not None:
        query = query.where(col(Receipt.sale_type) == enum_filter)

    try:
        result = await db.execute(query)
        receipts = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load receipts for CSV export firm_id=%s "
            "sale_type=%s", fid, sale_type,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        ) from exc

    csv_bytes = _build_receipts_csv(receipts, sale_type=sale_type)
    filename = f"receipts-{firm.slug or fid}-{sale_type}.csv"
    return csv_bytes, filename



def _build_receipts_csv(
    receipts: list[Receipt] | tuple[Receipt, ...],
    *,
    sale_type: SaleTypeFilter,
) -> bytes:
    """
    Serialize receipts to CSV.

    The column set is chosen based on `sale_type`:
        - all        : common columns only
        - immediate  : common columns, no balance/due_date/delivered
        - credit     : common columns + amount_paid/balance_due/due_date
        - layaway    : common columns + amount_paid/balance_due/delivered/due_date

    This keeps each CSV focused — an immediate-sales export has no
    empty `balance_due` column confusing the recipient, a layaway
    export has `delivered` front-and-center.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    # ------------------------------------------------------------------
    # Base columns — present in every export
    # ------------------------------------------------------------------
    header = [
        "Receipt Number",
        "Date",
        "Customer Name",
        "Customer Email",
        "Customer Phone",
        "Customer Address",
        "Sale Currency",
        "Sale Total",
        "Sale Exchange Rate",
        "Base Currency",
        "Base Total",
        "Prepared By",
    ]

    # ------------------------------------------------------------------
    # Type-specific columns appended in a fixed order
    # ------------------------------------------------------------------
    if sale_type in ("all", "immediate"):
        # Immediate sales are fully paid — no balance tracking
        pass

    if sale_type in ("credit",):
        header += [
            "Amount Paid (Base)",
            "Balance Due (Base)",
            "Due Date",
            "Status",
        ]

    if sale_type == "layaway":
        header += [
            "Amount Paid (Base)",
            "Balance Due (Base)",
            "Delivered",
            "Due Date",
            "Status",
        ]

    # For "all", we still need a way to distinguish rows —
    # include sale_type so the recipient can filter
    if sale_type == "all":
        header += [
            "Sale Type",
            "Status",
            "Goods Delivered",
            "Amount Paid (Base)",
            "Balance Due (Base)",
        ]

    writer.writerow(header)

    # ------------------------------------------------------------------
    # Rows — mirror the header exactly
    # ------------------------------------------------------------------
    for r in receipts:
        row = [
            r.receipt_number,
            r.created_at.strftime("%Y-%m-%d %H:%M:%S"),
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
            r.prepared_by,
        ]

        if sale_type in ("all", "immediate"):
            pass

        if sale_type == "credit":
            row += [
                f"{r.amount_paid_base:.4f}",
                f"{r.balance_due:.4f}",
                r.due_date.isoformat() if r.due_date else "",
                r.status.value if hasattr(r.status, "value") else r.status,
            ]

        if sale_type == "layaway":
            row += [
                f"{r.amount_paid_base:.4f}",
                f"{r.balance_due:.4f}",
                "Yes" if r.goods_delivered else "No",
                r.due_date.isoformat() if r.due_date else "",
                r.status.value if hasattr(r.status, "value") else r.status,
            ]

        if sale_type == "all":
            row += [
                r.sale_type.value if hasattr(r.sale_type, "value") else r.sale_type,
                r.status.value if hasattr(r.status, "value") else r.status,
                "Yes" if r.goods_delivered else "No",
                f"{r.amount_paid_base:.4f}",
                f"{r.balance_due:.4f}",
            ]

        writer.writerow(row)

    return buffer.getvalue().encode("utf-8")















can we do something like 
export branch_receipt_csv and export_firm_receipt_csv: by Salestype,Immediate,layway,credits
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







