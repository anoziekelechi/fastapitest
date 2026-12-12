# api/receipts/logics.py

async def record_layaway_payment(
    firm_slug: str,
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record a layaway payment.

    The receipt is identified by `data.receipt_number` — the
    cashier types the receipt number into the payment form. The
    URL only identifies the endpoint's purpose ("record a
    layaway payment"), not a specific resource.
    """
    receipt, firm, branch, payment_method, payment = await _record_balance_payment(
        firm_slug=firm_slug,
        receipt_no=data.receipt_number,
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
    data: InstallmentCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Record a credit-sale installment payment.

    The receipt is identified by `data.receipt_number` — same
    pattern as the layaway payment.
    """
    receipt, firm, branch, payment_method, payment = await _record_balance_payment(
        firm_slug=firm_slug,
        receipt_no=data.receipt_number,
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




# api/receipts/routes.py

@router.post(
    "/firms/{firm_slug}/layaways/pay",
    response_model=RecordLayawayPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a layaway payment",
)
async def pay_layaway(
    firm_slug: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_layaway_payment(
        firm_slug=firm_slug,
        data=data,
        db=db,
        current_user=current_user,
    )


@router.post(
    "/firms/{firm_slug}/installments/pay",
    response_model=RecordInstallmentPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a credit-sale installment payment",
)
async def pay_installment(
    firm_slug: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_installment_payment(
        firm_slug=firm_slug,
        data=data,
        db=db,
        current_user=current_user,
    )

from api.core.phone import normalize_phone_for_firm


async def get_debtor_statement(
    firm_slug: str,
    customer_phone: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> DebtorStatementRead:
    """..."""
    firm, fid = await _load_debtor_scope(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

    # ------------------------------------------------------------------
    # Normalize input using the firm's country as regional context
    # ------------------------------------------------------------------
    try:
        normalized_phone = normalize_phone_for_firm(
            customer_phone, firm_country=firm.country,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid phone number: {exc}",
        ) from exc

    # ... existing query + build (unchanged) ...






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
from api.core.services import RECEIPT_SERVICE_CODE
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
from api.subscriptions.logics.access import (
    assert_firm_has_active_service,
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


def firm_payment_method_id_of(method: FirmPaymentMethod) -> int:
    if method.id is None:
        logger.error(
            "FirmPaymentMethod row has no id — data integrity issue",
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment method. Please try again.",
        )
    return method.id


# =============================================================================
# LOADERS
# =============================================================================

async def get_branch_by_firm_and_slug(
    db: AsyncSession,
    firm_id: int,
    branch_slug: str,
    *,
    must_exist: bool = True,
) -> Branch | None:
    normalized_slug = branch_slug.strip().lower()
    try:
        result = await db.execute(
            select(Branch).where(
                col(Branch.firm_id) == firm_id,
                col(Branch.slug) == normalized_slug,
            )
        )
        branch = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch branch firm_id=%s slug=%s",
            firm_id, normalized_slug,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load branch. Please try again.",
        ) from exc

    if branch is None and must_exist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Branch '{branch_slug}' not found for this firm.",
        )
    return branch


async def get_firm_payment_method_by_id(
    db: AsyncSession,
    method_id: int,
    *,
    firm_country,
) -> FirmPaymentMethod:
    try:
        method = await db.get(FirmPaymentMethod, method_id)
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch firm payment method id=%s", method_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment method. Please try again.",
        ) from exc

    if method is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Payment method id={method_id} not found.",
        )

    if method.country != firm_country:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Payment method '{method.name}' is not available "
                f"for firms in {firm_country.value}."
            ),
        )

    return method


async def get_receipt_by_number(
    db: AsyncSession,
    receipt_number: str,
) -> Receipt | None:
    normalized = receipt_number.strip().upper()
    try:
        result = await db.execute(
            select(Receipt).where(
                col(Receipt.receipt_number) == normalized,
            )
        )
        return result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch receipt number=%s", normalized,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipt. Please try again.",
        ) from exc


async def _load_all_payment_methods_for_receipt(
    receipt: Receipt,
    db: AsyncSession,
) -> dict[int, FirmPaymentMethod]:
    method_ids = {receipt.payment_method_id}
    for p in (receipt.payments or []):
        method_ids.add(p.payment_method_id)

    if not method_ids:
        return {}

    try:
        result = await db.execute(
            select(FirmPaymentMethod).where(
                col(FirmPaymentMethod.id).in_(method_ids)
            )
        )
        return {
            m.id: m for m in result.scalars().all() if m.id is not None
        }
    except SQLAlchemyError:
        logger.exception(
            "Failed to batch-load payment methods for receipt_id=%s",
            receipt.id,
        )
        return {}


# =============================================================================
# PAYMENT APPLICATION — shared write primitive
# =============================================================================

def _apply_payment(
    *,
    receipt: Receipt,
    amount_base: Decimal,
    payment_currency: Currency,
    exchange_rate: Decimal | None,
    payment_method: FirmPaymentMethod,
) -> ReceiptPayment:
    """
    Build a ReceiptPayment row and update the receipt's running
    totals in memory. Caller adds the result and commits.

    Invariants:
        - amount_base > 0
        - amount_base <= receipt.balance_due
        - amount_foreign preserves exact sale_total when paying a
          foreign receipt in the same currency at the same rate
        - status flips to PAID when balance hits 0
        - layaway goods are released when balance hits 0
    """
    if amount_base <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment amount must be greater than 0.",
        )
    if amount_base > receipt.balance_due:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Payment ({amount_base}) exceeds remaining balance "
                f"({receipt.balance_due})."
            ),
        )

    if (
        payment_currency == receipt.sale_currency
        and rates_match(exchange_rate, receipt.sale_exchange_rate)
        and amount_base == receipt.base_total
    ):
        paid_foreign = receipt.sale_total
    else:
        paid_foreign = convert_to_foreign(amount_base, exchange_rate)

    payment = ReceiptPayment(
        receipt_id=receipt_id_of(receipt),
        payment_method_id=firm_payment_method_id_of(payment_method),
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=exchange_rate,
        amount_foreign=paid_foreign,
    )

    receipt.amount_paid_base = money(
        receipt.amount_paid_base + amount_base
    )
    receipt.balance_due = money(
        receipt.base_total - receipt.amount_paid_base
    )
    receipt.status = (
        PaymentStatus.PAID
        if receipt.balance_due == Decimal("0.00")
        else PaymentStatus.PARTIAL
    )

    if (
        receipt.sale_type == SaleType.LAYAWAY
        and receipt.balance_due == Decimal("0.00")
    ):
        receipt.goods_delivered = True

    return payment


# =============================================================================
# ITEM ACCUMULATION
# =============================================================================

def _build_item_rows(
    *,
    raw_items,
    firm,
    daily_exchange_rate: Decimal | None,
) -> tuple[list[ReceiptItem], Decimal, Currency, Decimal | None]:
    """
    Turn the request's item list into ReceiptItem rows.

    ReceiptItems are constructed WITHOUT `receipt_id` — SQLAlchemy
    populates it on flush via `receipt.items = rows`. The model
    types `receipt_id: int | None` accordingly.

    Returns:
        (item_rows, total_base, display_currency, receipt_rate)

    `display_currency` is the currency of the FIRST item. If all
    items share the same currency (the common case), the receipt's
    `sale_currency` reflects that single currency.
    """
    display_currency = raw_items[0].item_currency or firm.base_currency
    total_base = Decimal("0.00")
    receipt_rate: Decimal | None = None
    rows: list[ReceiptItem] = []

    for idx, item in enumerate(raw_items):
        item_currency, item_rate = resolve_currency_and_rate(
            firm_country=firm.country,
            base_currency=firm.base_currency,
            chosen_currency=item.item_currency,
            provided_rate=daily_exchange_rate,
            context_label="item pricing",
        )

        line_foreign = money(item.unit_price * item.quantity)
        line_base = convert_to_base(line_foreign, item_rate)

        total_base += line_base

        if idx == 0:
            receipt_rate = item_rate

        rows.append(
            ReceiptItem(
                item_name=item.item_name,
                quantity=item.quantity,
                unit_price=item.unit_price,
                item_currency=item_currency,
                exchange_rate=item_rate,
                line_total_foreign=line_foreign,
                line_total_base=line_base,
            )
        )

    return rows, money(total_base), display_currency, receipt_rate


def _summarize_items_for_parent(
    item_rows: list[ReceiptItem],
) -> tuple[str, int, Decimal]:
    """
    Summarize item list for the parent receipt's legacy single-product
    fields. Keeps old PDF templates rendering.
    """
    count = len(item_rows)
    qty = sum(i.quantity for i in item_rows)
    product_name = (
        f"Multi-item sale ({count} "
        f"{'item' if count == 1 else 'items'})"
        if count > 1
        else item_rows[0].item_name
    )
    return product_name, qty, Decimal("0.00")





















