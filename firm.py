
# api/receipts/logics.py

async def read_all_layaways(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    *,
    status_filter: str = "open",   # "open" | "closed" | "all"
    branch_slug: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> LayawayListRead:
    """
    List layaways for a firm.

    Layaways aren't daily events, so this list is the operational
    view: "what's still waiting to be collected?" Default filter
    is `open` (balance_due > 0). Pass `status_filter="all"` to see
    closed ones too, or `status_filter="closed"` for history.

    Filter by branch with `branch_slug` — useful when a manager only
    wants the layaways physically sitting at one shop.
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

    # Optional branch narrowing
    branch_filter_id: int | None = None
    if branch_slug is not None:
        branch = await get_branch_by_firm_and_slug(
            db, firm_id=fid, branch_slug=branch_slug,
        )
        assert branch is not None
        branch_filter_id = branch_id_of(branch)

    # Build query
    base_conditions = [
        col(Receipt.firm_id) == fid,
        col(Receipt.sale_type) == SaleType.LAYAWAY,
    ]
    if branch_filter_id is not None:
        base_conditions.append(col(Receipt.branch_id) == branch_filter_id)

    query = select(Receipt).where(*base_conditions)

    if status_filter == "open":
        query = query.where(col(Receipt.balance_due) > 0)
    elif status_filter == "closed":
        query = query.where(col(Receipt.balance_due) == 0)
    # "all" → no balance filter

    query = (
        query
        .order_by(col(Receipt.created_at).desc())
        .offset(skip)
        .limit(limit)
    )

    try:
        result = await db.execute(query)
        layaways = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load layaways for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load layaways. Please try again.",
        ) from exc

    # Batch-load branches
    branch_ids = {r.branch_id for r in layaways}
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

    # Counters — computed against the same filter (branch-scoped if
    # branch_slug was provided)
    open_count = sum(1 for r in layaways if r.balance_due > 0)
    closed_count = len(layaways) - open_count

    return LayawayListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        base_currency=firm.base_currency,
        total_count=len(layaways),
        open_count=open_count,
        closed_count=closed_count,
        layaways=[
            to_layaway_list_item_detail(
                r, branches_by_id.get(r.branch_id),
            )
            for r in layaways
        ],
    )



async def read_single_layaway(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> LayawayRead:
    """
    Full layaway detail by receipt_no.

    Refused if the receipt is not a LAYAWAY.
    """
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    receipt = await get_receipt_by_number(db, receipt_no)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Layaway '{receipt_no}' not found for this firm.",
        )

    if receipt.sale_type != SaleType.LAYAWAY:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Receipt '{receipt_no}' is not a layaway.",
        )

    try:
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to load layaway relations for %s", receipt_no,
        )

    branch = await db.get(Branch, receipt.branch_id)

    return to_layaway_read(receipt, branch=branch)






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
    payment = _apply_payment(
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


async def record_layaway_payment(
    firm_slug: str,
    invoice_no: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    receipt, firm, branch, payment_method = await _record_balance_payment(
        firm_slug=firm_slug,
        receipt_no=invoice_no,
        data=data,
        expected_sale_type=SaleType.LAYAWAY,
        db=db,
        current_user=current_user,
    )

    logger.info(
        "Layaway payment recorded: invoice=%s amount_base=%s %s "
        "balance_due=%s goods_delivered=%s user_id=%s",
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


# =============================================================================
# READ — single-by-kind (cash / installment / layaway)
# =============================================================================

async def _load_firm_receipt_for_kind(
    *,
    firm_slug: str,
    receipt_no: str,
    expected_sale_type: SaleType,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Branch]:
    """Resolve firm + receipt + branch + enforce sale_type."""
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )
    fid = firm_id_of(firm)
    await require_firm_access(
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

    try:
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to load relations for receipt %s", receipt_no,
        )

    branch = await db.get(Branch, receipt.branch_id)
    if branch is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Branch not found for this receipt.",
        )

    return receipt, branch


async def read_cash_receipt(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> CashReceiptRead:
    receipt, branch = await _load_firm_receipt_for_kind(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        expected_sale_type=SaleType.IMMEDIATE,
        db=db,
        current_user=current_user,
    )
    return to_cash_receipt_read(receipt, branch=branch)


async def read_single_installment(
    firm_slug: str,
    receipt_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> InstallmentRead:
    receipt, branch = await _load_firm_receipt_for_kind(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        expected_sale_type=SaleType.CREDIT_SALE,
        db=db,
        current_user=current_user,
    )
    return to_installment_read(receipt, branch=branch)


async def read_single_layaway(
    firm_slug: str,
    invoice_no: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> LayawayRead:
    receipt, branch = await _load_firm_receipt_for_kind(
        firm_slug=firm_slug,
        receipt_no=invoice_no,
        expected_sale_type=SaleType.LAYAWAY,
        db=db,
        current_user=current_user,
    )
    return to_layaway_read(receipt, branch=branch)


# =============================================================================
# READ — list per branch (three-bucket)
# =============================================================================

async def read_receipt_per_branch(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> BranchReceiptListRead:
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


# =============================================================================
# READ — list per firm (three-bucket)
# =============================================================================

async def list_receipt_per_firm(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> FirmReceiptListRead:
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
            to_firm_layaway_list_item(
                r, branches_by_id.get(r.branch_id),
            )
            for r in layaways
        ],
    )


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



