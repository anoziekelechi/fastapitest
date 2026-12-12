# =============================================================================
# SHARED BALANCE PAYMENT
# =============================================================================

async def _record_balance_payment(
    *,
    firm_slug: str,
    data: InstallmentCreate,
    expected_sale_type: SaleType,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Firm, Branch, FirmPaymentMethod, ReceiptPayment]:
    """
    Shared implementation for layaway / credit-sale balance payments.

    Used by:
        - record_layaway_payment     (expected_sale_type=LAYAWAY)
        - record_installment_payment (expected_sale_type=CREDIT_SALE)

    The receipt is identified by `data.receipt_number` — the
    cashier types the receipt number into the payment form. The
    caller's URL identifies the endpoint's purpose (installment vs.
    layaway), not a specific resource. This keeps the body as the
    single source of truth for the receipt number.

    Gates:
        - User state (account active)
        - Firm ownership/admin
        - Firm has active Receipt subscription (paid or trial)

    Sale-type enforcement:
        - `expected_sale_type` is enforced: the resolved receipt's
          `sale_type` must match. Prevents the cashier from recording
          a layaway payment through the installment endpoint (or
          vice versa).

    Returns:
        (receipt, firm, branch, payment_method, payment) after
        commit + refresh — callers use these to build the response
        without a second round-trip.
    """
    guard_user_state(current_user)

    # ------------------------------------------------------------------
    # 1. Firm + access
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

    # ------------------------------------------------------------------
    # 2. Subscription gate — firm must have active Receipt service
    # ------------------------------------------------------------------
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )

    # ------------------------------------------------------------------
    # 3. Resolve receipt (from body) + enforce sale_type
    # ------------------------------------------------------------------
    receipt_number = data.receipt_number

    receipt = await get_receipt_by_number(db, receipt_number)
    if receipt is None or receipt.firm_id != fid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Receipt '{receipt_number}' not found for this firm."
            ),
        )

    if receipt.sale_type != expected_sale_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Receipt '{receipt_number}' is a "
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

    # ------------------------------------------------------------------
    # 4. Resolve payment currency + method
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 5. Apply payment — updates receipt totals in memory
    # ------------------------------------------------------------------
    amount_base = money(data.amount_base)
    payment = apply_payment(
        receipt=receipt,
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    # ------------------------------------------------------------------
    # 6. Flush
    # ------------------------------------------------------------------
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
        logger.warning(
            "Balance payment violated a database integrity constraint: "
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
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after unexpected balance payment "
                "flush error: receipt_id=%s", receipt.id,
            )
        logger.exception(
            "Unexpected error while flushing balance payment: "
            "receipt_id=%s", receipt.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while recording payment.",
        ) from exc

    # ------------------------------------------------------------------
    # 7. Commit
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 8. Refresh — load relations for the response builder
    # ------------------------------------------------------------------
    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after balance payment: "
            "receipt_id=%s", receipt.id,
        )

    # ------------------------------------------------------------------
    # 9. Resolve branch for the response builder
    # ------------------------------------------------------------------
    branch = await db.get(Branch, receipt.branch_id)
    if branch is None:
        logger.error(
            "Branch id=%s referenced by receipt id=%s not found",
            receipt.branch_id, receipt.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Branch not found for this receipt.",
        )

    return receipt, firm, branch, payment_method, payment





# =============================================================================
# SHARED BALANCE PAYMENT
# =============================================================================

async def _record_balance_payment(
    *,
    firm_slug: str,
    #receipt_no: str,
    data: InstallmentCreate,
    expected_sale_type: SaleType,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[Receipt, Firm, Branch, FirmPaymentMethod,ReceiptPayment]:
    """
    Shared implementation for layaway / credit-sale balance payments.

    Used by:
        - record_layaway_payment    (expected_sale_type=LAYAWAY)
        - record_installment_payment (expected_sale_type=CREDIT_SALE)
        - record_debtor_payment     (expected_sale_type=CREDIT_SALE)

    Both sale types are structurally identical at the payment layer:
    money in → balance out → maybe release goods. The only difference
    is which sale_type the caller expects — enforced here so the
    wrappers stay thin.

    Gates:
        - User state
        - Firm ownership/admin
        - Firm has active Receipt subscription (paid or trial)

    Returns (receipt, firm, branch, payment_method) after commit + refresh.
    """
    guard_user_state(current_user)

    # ------------------------------------------------------------------
    # 1. Firm + access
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

    # ------------------------------------------------------------------
    # 2. Subscription gate
    # ------------------------------------------------------------------
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )

    # ------------------------------------------------------------------
    # 3. Resolve receipt + enforce sale_type
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 4. Resolve payment currency + method
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 5. Apply payment
    # ------------------------------------------------------------------
    amount_base = money(data.amount_base)
    payment = apply_payment(
        receipt=receipt,
        amount_base=amount_base,
        payment_currency=payment_currency,
        exchange_rate=payment_rate,
        payment_method=payment_method,
    )
    db.add(payment)

    # ------------------------------------------------------------------
    # 6. Flush
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 7. Commit
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # 8. Refresh
    # ------------------------------------------------------------------
    try:
        await db.refresh(receipt)
        await db.refresh(payment)
        await db.refresh(receipt, ["items", "payments"])
    except Exception:
        logger.exception(
            "Failed to refresh receipt after balance payment: "
            "receipt_id=%s", receipt.id,
        )

    # ------------------------------------------------------------------
    # 9. Resolve branch for the response builder
    # ------------------------------------------------------------------
    branch = await db.get(Branch, receipt.branch_id)
    assert branch is not None

    return receipt, firm, branch, payment_method,payment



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





from api.core.phone import normalize_phone_for_firm


async def create_receipt(
    firm_slug: str,
    branch_slug: str,
    data: ReceiptCreate,
    db: AsyncSession,
    current_user: ReadUser,
    mailer: FastMail,
    background_tasks: BackgroundTasks,
) -> dict:
    """..."""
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
    # 4. Normalize customer phone — cashier may have typed local or
    #    international format. Both resolve to E.164.
    # ------------------------------------------------------------------
    try:
        normalized_phone = normalize_phone_for_firm(
            data.customer_phone, firm_country=firm.country,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid customer phone: {exc}",
        ) from exc

    # ------------------------------------------------------------------
    # 5. Block new credit sale if the customer already owes
    # ------------------------------------------------------------------
    if data.sale_type == SaleType.CREDIT_SALE:
        await _assert_no_outstanding_credit(
            db, firm_id=fid, normalized_phone=normalized_phone,
        )

    # ------------------------------------------------------------------
    # 6. Reject stray daily_exchange_rate when nothing needs it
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
    # 7. Build item rows
    # ------------------------------------------------------------------
    item_rows, item_total_base, display_currency, receipt_rate = (
        _build_item_rows(
            raw_items=data.items,
            firm=firm,
            daily_exchange_rate=data.daily_exchange_rate,
        )
    )

    # ------------------------------------------------------------------
    # 8. Receipt-level adjustments
    # ------------------------------------------------------------------
    base_total = money(
        item_total_base - data.discount + data.tax + data.shipping
    )

    if base_total <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Receipt total must be greater than 0.",
        )

    # ------------------------------------------------------------------
    # 9. Resolve initial payment currency + rate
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
    # 10. Validate deposit against sale_type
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
    # 11. Payment method
    # ------------------------------------------------------------------
    payment_method = await get_firm_payment_method_by_id(
        db,
        data.initial_payment.payment_method_id,
        firm_country=firm.country,
    )

    # ------------------------------------------------------------------
    # 12. Prepare the parent receipt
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
        payment_method_id=data.initial_payment.payment_method_id,
        customer_fullname=data.customer_fullname,
        customer_email=data.customer_email,
        customer_address=data.customer_address,
        customer_phone=normalized_phone,          # <-- normalized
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
        sale_exchange_rate=receipt_rate,
        base_currency=firm.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
        prepared_by=current_user.email,
    )

    receipt.items = item_rows
    db.add(receipt)

    # ... flush, slug, apply initial payment, commit, refresh (unchanged) ...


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





















