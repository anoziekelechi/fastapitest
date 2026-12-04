
)

"""Receipt business logic."""

import csv
import io
import logging
from decimal import Decimal

from fastapi import BackgroundTasks, HTTPException, status
from fastapi_mail import FastMail
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from api.core.country import Currency, PaymentStatus, SaleType
from api.core.guards import guard_firm_state, guard_user_state
from api.core.slug import generate_slug
from api.firms.logics import (
    firm_id_of,
    get_firm_by_slug,
    require_firm_access,
)
from api.models.firm import Branch, Firm
from api.models.firm_payment_method import FirmPaymentMethod
from api.models.receipts import Receipt, ReceiptItem, ReceiptPayment
from api.receipts.builders import (
    to_cash_receipt_read,
    to_firm_layaway_list_item,
    to_firm_receipt_list,
    to_installment_read,
    to_layaway_list,
    to_layaway_read,
    to_receipt_list,
    to_receipt_payment_read,
    to_receipt_read,
)
from api.receipts.helpers import (
    convert_to_base,
    convert_to_foreign,
    money,
    rates_match,
    resolve_currency_and_rate,
)
from api.receipts.schemas import (
    BranchReceiptListRead,
    CashReceiptRead,
    FirmReceiptListRead,
    InstallmentCreate,
    InstallmentRead,
    LayawayRead,
    QuickSaleCreate,
    ReceiptCreate,
    ReceiptRead,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


# =============================================================================
# ID NARROWING
# =============================================================================

def receipt_id_of(receipt: Receipt) -> int:
    if receipt.id is None:
        logger.error("Receipt row has no id — data integrity issue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipt. Please try again.",
        )
    return receipt.id


def branch_id_of(branch: Branch) -> int:
    if branch.id is None:
        logger.error("Branch row has no id — data integrity issue")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load branch. Please try again.",
        )
    return branch.id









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

from fastapi import (
    APIRouter, BackgroundTasks, Query, Response, status,
)

from api.core.database import DBDep
from api.core.mail import MailDep
from api.receipts.logics import (
    create_quick_sale,
    create_receipt,
    export_branch_receipt_csv,
    export_firm_receipt_csv,
    list_receipt_per_firm,
    read_cash_receipt,
    read_receipt_per_branch,
    read_single_installment,
    read_single_layaway,
    read_single_receipt,
    record_installment_payment,
    record_layaway_payment,
)
from api.receipts.schemas import (
    BranchReceiptListRead,
    CashReceiptRead,
    CreateQuickSaleResponse,
    CreateReceiptResponse,
    FirmReceiptListRead,
    InstallmentCreate,
    InstallmentRead,
    LayawayRead,
    QuickSaleCreate,
    ReceiptCreate,
    ReceiptRead,
    RecordInstallmentPaymentResponse,
    RecordLayawayPaymentResponse,
)
from api.users.deps import CurrentUser


router = APIRouter(tags=["Receipts"])


# =============================================================================
# CREATE — standard receipt
# =============================================================================

@router.post(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts",
    response_model=CreateReceiptResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a receipt with one or more items",
)
async def create(
    firm_slug: str,
    branch_slug: str,
    data: ReceiptCreate,
    background_tasks: BackgroundTasks,
    db: DBDep,
    mailer: MailDep,
    current_user: CurrentUser,
):
    return await create_receipt(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        data=data,
        db=db,
        current_user=current_user,
        mailer=mailer,
        background_tasks=background_tasks,
    )


# =============================================================================
# CREATE — quick sale
# =============================================================================

@router.post(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts/quick-sale",
    response_model=CreateQuickSaleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a bulk walk-in sale",
)
async def quick_sale(
    firm_slug: str,
    branch_slug: str,
    data: QuickSaleCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await create_quick_sale(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        data=data,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# READ — single-by-kind (cash / installment / layaway)
# =============================================================================

@router.get(
    "/firms/{firm_slug}/cash-receipts/{receipt_no}",
    response_model=CashReceiptRead,
    summary="Get an immediate-sale receipt by receipt number",
)
async def cash_detail(
    firm_slug: str,
    receipt_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_cash_receipt(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/firms/{firm_slug}/installments/{receipt_no}",
    response_model=InstallmentRead,
    summary="Get a credit-sale installment by receipt number",
)
async def installment_detail(
    firm_slug: str,
    receipt_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_single_installment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/firms/{firm_slug}/layaways/{invoice_no}",
    response_model=LayawayRead,
    summary="Get a layaway's full detail by invoice number",
)
async def layaway_detail(
    firm_slug: str,
    invoice_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_single_layaway(
        firm_slug=firm_slug,
        invoice_no=invoice_no,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# PAYMENTS — layaway / installment
# =============================================================================

@router.post(
    "/firms/{firm_slug}/layaways/{invoice_no}/pay",
    response_model=RecordLayawayPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a layaway payment by invoice number",
)
async def pay_layaway(
    firm_slug: str,
    invoice_no: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_layaway_payment(
        firm_slug=firm_slug,
        invoice_no=invoice_no,
        data=data,
        db=db,
        current_user=current_user,
    )


@router.post(
    "/firms/{firm_slug}/installments/{receipt_no}/pay",
    response_model=RecordInstallmentPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a credit-sale payment by receipt number",
)
async def pay_installment(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_installment_payment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# READ — lists (three-bucket)
# =============================================================================

@router.get(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts",
    response_model=BranchReceiptListRead,
    summary="List receipts for a branch, split by sale type",
)
async def list_per_branch(
    firm_slug: str,
    branch_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    return await read_receipt_per_branch(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        db=db,
        current_user=current_user,
        skip=skip,
        limit=limit,
    )


@router.get(
    "/firms/{firm_slug}/receipts",
    response_model=FirmReceiptListRead,
    summary="List all receipts for a firm, split by sale type",
)
async def list_per_firm(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    return await list_receipt_per_firm(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        skip=skip,
        limit=limit,
    )


# =============================================================================
# READ — generic single receipt
# =============================================================================

@router.get(
    "/receipts/{receipt_number}",
    response_model=ReceiptRead,
    summary="Get a receipt's full detail (any sale type)",
)
async def read_one(
    receipt_number: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_single_receipt(
        receipt_number=receipt_number,
        db=db,
        current_user=current_user,
    )


# =============================================================================
# CSV
# =============================================================================

@router.get(
    "/firms/{firm_slug}/branches/{branch_slug}/receipts/csv",
    response_class=Response,
    summary="Download branch receipts as CSV",
)
async def branch_csv(
    firm_slug: str,
    branch_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    csv_bytes, filename = await export_branch_receipt_csv(
        firm_slug=firm_slug,
        branch_slug=branch_slug,
        db=db,
        current_user=current_user,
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
    summary="Download firm-wide receipts as CSV",
)
async def firm_csv(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    csv_bytes, filename = await export_firm_receipt_csv(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
)



