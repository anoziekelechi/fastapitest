from datetime import date, datetime
from decimal import Decimal
from enum import Enum
import uuid
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, Relationship, SQLModel


# ==========================================
# 1. ENUMS
# ==========================================

class Country(str, Enum):
    LIBERIA = "Liberia"
    GHANA = "Ghana"
    NIGERIA = "Nigeria"


class Currency(str, Enum):
    USD = "USD"
    LRD = "LRD"
    GHS = "GHS"
    NGN = "NGN"


class SaleType(str, Enum):
    IMMEDIATE = "Immediate"      # Paid 100% upfront & goods taken immediately
    CREDIT_SALE = "Credit Sale"  # Deposit paid, goods taken now, balance paid later
    LAYAWAY = "Layaway"          # Deposit paid, goods held until paid in full


class PaymentStatus(str, Enum):
    PAID = "Paid"
    PARTIAL = "Partial"


# ==========================================
# 2. COUNTRY CONFIGURATION RULES
# ==========================================

# Auto-assigned base reporting currency per country
COUNTRY_BASE_CURRENCY: dict[Country, Currency] = {
    Country.LIBERIA: Currency.USD,
    Country.GHANA: Currency.GHS,
    Country.NIGERIA: Currency.NGN,
}

# Allowed currencies for pricing & paying receipts (Liberia supports BOTH USD and LRD)
COUNTRY_ALLOWED_CURRENCIES: dict[Country, list[Currency]] = {
    Country.LIBERIA: [Currency.USD, Currency.LRD],
    Country.GHANA: [Currency.GHS],
    Country.NIGERIA: [Currency.NGN],
}




# 1. Master Bill / Order
class Receipt(SQLModel, table=True):
    __tablename__ = "receipts"

    firm_id fk to Firm
    branch_id fk to Branch
    paymethod_method_id fk to  FirmPaymentMethod
    
    receipt_number: str = Field(unique=True, index=True)  # e.g., "INV-A1B2C3" need func to auto generate this
     # Customer details
    customer_fullname: str = Field(
        sa_column=Column(String(200), nullable=False)
    )
    customer_email: str | None = Field(
        default=None,
        sa_column=Column(String(255), nullable=True)
    )
    customer_address: str = Field(
        sa_column=Column(Text, nullable=False)
    )
    customer_phone: str = Field(
        sa_column=Column(String(20), nullable=False)
    )
    # PRODUCT DETAIL
    product_name: str = Field(
        sa_column=Column(String(200), nullable=False)
    )
    serial_number: str = Field(
        sa_column=Column(String(100), nullable=False)
    )
    quantity: int = Field(
        sa_column=Column(Integer, nullable=False)
    )
    unit_price: Decimal = Field(
        sa_column=Column(Numeric(precision=12, scale=2), nullable=False)
    )
    discount: Decimal = Field(
    default=Decimal("0.00"),
    sa_column=Column(
        Numeric(precision=12, scale=2),
        nullable=False,
        server_default="0"
        ),
    )

    tax: Decimal = Field(
    default=Decimal("0.00"),
    sa_column=Column(
        Numeric(precision=12, scale=2),
        nullable=False,
        server_default="0",
        ),
    )
   
    shipping: Decimal = Field(
    default=Decimal("0.00"),
    sa_column=Column(
        Numeric(precision=12, scale=2),
        nullable=False,
        server_default="0"
        ),
    )

    # Sale & Delivery State
    sale_type: SaleType = Field(default=SaleType.IMMEDIATE)
    goods_delivered: bool = Field(default=True)  # False for Layaway until balance_due == 0 & released
    status: PaymentStatus = Field(default=PaymentStatus.PAID)
    due_date: date | None = Field(default=None)  # Required when status == PaymentStatus.PARTIAL
    #allow user to store date in YYYY-MM-DD in db and show customer DD MMM YYYY in receipt

    # 1. Display / Pricing Currency (What the cashier priced the item in, e.g. 500 LRD or 200 USD,20000NGN,500GHS)
    sale_currency: Currency = Field(nullable=False)# user select from COUNTRY_ALLOWED_CURRENCIES:
    sale_total: Decimal = Field(max_digits=19, decimal_places=4)
    sale_exchange_rate: Decimal = Field(default=Decimal("1.000000"), max_digits=19, decimal_places=6,nullable=True)#only Liberia needs this

    # 2. Accounting Base Currency Totals (Always in org.base_currency: USD, GHS, or NGN)
    base_currency: Currency = Field(nullable=False)
    base_total: Decimal = Field(max_digits=19, decimal_places=4)          # Converted total (e.g., 2.63 USD)
    amount_paid_base: Decimal = Field(default=Decimal("0.00"), max_digits=19, decimal_places=4)
    balance_due: Decimal = Field(max_digits=19, decimal_places=4)

      subtotal: Decimal = Field(
        sa_column=Column(Numeric(precision=12, scale=2), nullable=False)
    )
    
    net_total: Decimal = Field(
        sa_column=Column(Numeric(precision=12, scale=2), nullable=False)
    )
    grand_total: Decimal = Field(
        sa_column=Column(Numeric(precision=12, scale=2), nullable=False)
    )

    
    prepared_by: str = Field(
        sa_column=Column(String(200), nullable=False)
    )

   

 # Relationship to individual payment slips (initial deposit + future installments)
 # Relationships
    branch:Optional["Branch"] = Relationship(back_populates="receipts")
    firm: Optional["Firm"] = Relationship(back_populates="receipts")
    payment_method: Optional["FirmPaymentMethods"] = Relationship(
        back_populates="receipts"
    )
    # payments: list["ReceiptPayment"] = Relationship(
    #     back_populates="receipt",
    #     sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    # )

# for accepting installment and layway payment
# 2. Individual Payment Installment Slip (Printed each time buyer brings money)
class ReceiptPayment(SQLModel, table=True):
    __tablename__ = "receipt_payments"

    receipt_id: fk fro Receipt
    payment_method_id: fk to FirmpaymentMethod
    payment_slip_number: str = Field(unique=True, index=True)  # e.g., "01" auto generated via function

    # Accounting Base Equivalent (reduces Receipt.balance_due)
    amount_base: Decimal = Field(max_digits=19, decimal_places=4)

    # Actual Money Handed Over by Customer (e.g., 500.00 LRD via MTN MoMo)
    payment_currency: Currency = Field(nullable=False)
    exchange_rate: Decimal = Field(default=Decimal("1.000000"), max_digits=19, decimal_places=6)#optional field
    amount_foreign: Decimal = Field(max_digits=19, decimal_places=4)



    receipt: Receipt = Relationship(back_populates="payments")



from datetime import date, datetime
from decimal import Decimal
import uuid
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, SQLModel

router = APIRouter(prefix="/receipts", tags=["Receipts & Installments"])


# ==========================================
# 1. REQUEST & RESPONSE SCHEMAS
# ==========================================

class InitialPaymentInput(SQLModel):
    amount_base: Decimal                       # Amount paid in org base currency (USD, GHS, or NGN)
    payment_method_id: uuid.UUID
    payment_currency: Currency | None = None   # Optional: defaults to org.base_currency
    daily_exchange_rate: Decimal | None = None # Optional: cashier inputs live LRD rate when paying in LRD


class ReceiptCreate(SQLModel):
    organization_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    sale_type: SaleType = SaleType.IMMEDIATE
    sale_currency: Currency | None = None      # Optional: defaults to org.base_currency ("LRD" for LRD-priced goods)
    sale_total: Decimal                        # Total price in sale_currency (e.g., 500.00 LRD or 200.00 USD)
    daily_exchange_rate: Decimal | None = None # Optional: cashier inputs live LRD rate if sale_currency is LRD
    due_date: date | None = None               # Required for Credit Sale & Layaway
    initial_payment: InitialPaymentInput       # Required: every sale needs at least a deposit


class InstallmentCreate(SQLModel):
    amount_base: Decimal                       # Installment amount in org base currency (e.g., 3.00 USD)
    payment_method_id: uuid.UUID
    payment_currency: Currency | None = None   # Optional: defaults to org.base_currency
    daily_exchange_rate: Decimal | None = None # Optional: cashier inputs live LRD rate if paying in LRD


class ReceiptResponse(SQLModel):
    id: uuid.UUID
    receipt_number: str
    sale_type: SaleType
    goods_delivered: bool
    status: PaymentStatus
    due_date: date | None
    sale_currency: Currency
    sale_total: Decimal
    sale_exchange_rate: Decimal
    base_currency: Currency
    base_total: Decimal
    amount_paid_base: Decimal
    balance_due: Decimal
    created_at: datetime
    payments: list[ReceiptPayment]


# ==========================================
# 2. HELPER: RESOLVE & VALIDATE EXCHANGE RATE
# ==========================================

def _resolve_currency_and_rate(
    org: Organization,
    chosen_currency: Currency | None,
    provided_rate: Decimal | None,
    context_label: str,
) -> tuple[Currency, Decimal]:
    currency = chosen_currency or org.base_currency

    if currency not in COUNTRY_ALLOWED_CURRENCIES[org.country]:
        raise HTTPException(
            status_code=400,
            detail=f"{currency.value} is not allowed for {context_label} in {org.country.value}",
        )

    # Same as base currency (USD in Liberia, GHS in Ghana, NGN in Nigeria) -> rate is always 1.0
    if currency == org.base_currency:
        return currency, Decimal("1.000000")

    # Foreign currency (e.g., LRD in Liberia) -> cashier must input live daily_exchange_rate
    if not provided_rate or provided_rate <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"daily_exchange_rate is required when {context_label} currency is {currency.value}",
        )

    return currency, provided_rate


# ==========================================
# 3. HELPER: RECORD PAYMENT & UPDATE BALANCE
# ==========================================

def _process_payment(
    session: Session,
    org: Organization,
    receipt: Receipt,
    amount_base: Decimal,
    payment_method_id: uuid.UUID,
    payment_currency: Currency | None,
    daily_exchange_rate: Decimal | None,
) -> ReceiptPayment:
    if amount_base <= 0:
        raise HTTPException(status_code=400, detail="Payment amount must be greater than 0")
    if amount_base > receipt.balance_due:
        raise HTTPException(
            status_code=400,
            detail=f"Payment ({amount_base}) exceeds remaining balance ({receipt.balance_due})",
        )

    # Validate PaymentMethod belongs to Organization's Country & is active
    pm = session.get(PaymentMethod, payment_method_id)
    if not pm or not pm.active:
        raise HTTPException(status_code=400, detail="Invalid or inactive payment method")
    if pm.country != org.country:
        raise HTTPException(
            status_code=400,
            detail=f"{pm.name} is not available for organizations in {org.country.value}",
        )

    # Validate payment_currency & live daily_exchange_rate
    pay_currency, rate = _resolve_currency_and_rate(
        org=org,
        chosen_currency=payment_currency,
        provided_rate=daily_exchange_rate,
        context_label="payment",
    )

    # Exact foreign amount calculation:
    # If receipt was priced in LRD and paid in full in LRD at the same rate, preserve exact sale_total (e.g. 500.00 LRD)
    if (
        pay_currency == receipt.sale_currency
        and rate == receipt.sale_exchange_rate
        and amount_base == receipt.base_total
    ):
        paid_foreign = receipt.sale_total
    else:
        paid_foreign = (amount_base * rate).quantize(Decimal("0.01"))

    payment_slip = ReceiptPayment(
        receipt_id=receipt.id,
        payment_method_id=pm.id,
        payment_slip_number=f"PAY-{uuid.uuid4().hex[:6].upper()}",
        amount_base=amount_base,
        payment_currency=pay_currency,
        exchange_rate=rate,
        amount_foreign=paid_foreign,
    )
    session.add(payment_slip)

    # Update running totals & flip status to Paid when balance hits 0.00
    receipt.amount_paid_base = (receipt.amount_paid_base + amount_base).quantize(Decimal("0.01"))
    receipt.balance_due = (receipt.base_total - receipt.amount_paid_base).quantize(Decimal("0.01"))
    receipt.status = PaymentStatus.PAID if receipt.balance_due == 0 else PaymentStatus.PARTIAL

    return payment_slip


# ==========================================
# 4. ENDPOINT 1: CREATE RECEIPT (POST /receipts)
# ==========================================

@router.post("", response_model=ReceiptResponse)
def create_receipt(payload: ReceiptCreate, session: Session = Depends(get_session)):
    org = session.get(Organization, payload.organization_id)
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    # Plan Guard: Starter cannot create Credit Sales (Pro & Premium can)
    if payload.sale_type == SaleType.CREDIT_SALE and org.plan == SubscriptionPlan.STARTER:
        raise HTTPException(
            status_code=403,
            detail="Upgrade to Pro plan to issue Credit Sales and track debtors.",
        )

    if payload.sale_total <= 0:
        raise HTTPException(status_code=400, detail="Sale total must be greater than 0")

    # Resolve pricing currency & convert sale_total into org.base_currency (USD, GHS, or NGN)
    sale_curr, sale_rate = _resolve_currency_and_rate(
        org=org,
        chosen_currency=payload.sale_currency,
        provided_rate=payload.daily_exchange_rate,
        context_label="sale pricing",
    )

    base_total = (
        payload.sale_total
        if sale_curr == org.base_currency
        else (payload.sale_total / sale_rate).quantize(Decimal("0.01"))
    )

    deposit = payload.initial_payment.amount_base

    # Enforce deposit rules by SaleType
    if payload.sale_type == SaleType.IMMEDIATE:
        if deposit != base_total:
            raise HTTPException(
                status_code=400,
                detail=f"Immediate sales must be paid in full ({base_total} {org.base_currency.value}).",
            )
    else:  # CREDIT_SALE or LAYAWAY
        if deposit <= 0 or deposit >= base_total:
            raise HTTPException(
                status_code=400,
                detail=f"{payload.sale_type.value} requires a partial deposit between 0 and {base_total}.",
            )
        if not payload.due_date:
            raise HTTPException(
                status_code=400,
                detail=f"A due_date is required for {payload.sale_type.value}.",
            )

    goods_delivered = False if payload.sale_type == SaleType.LAYAWAY else True

    receipt = Receipt(
        organization_id=org.id,
        customer_id=payload.customer_id,
        receipt_number=f"INV-{uuid.uuid4().hex[:6].upper()}",
        sale_type=payload.sale_type,
        goods_delivered=goods_delivered,
        status=PaymentStatus.PARTIAL,
        due_date=payload.due_date,
        sale_currency=sale_curr,
        sale_total=payload.sale_total,
        sale_exchange_rate=sale_rate,
        base_currency=org.base_currency,
        base_total=base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=base_total,
    )
    session.add(receipt)
    session.flush()

    # Reuse sale's daily_exchange_rate for initial payment if cashier didn't re-enter it inside initial_payment
    effective_payment_rate = (
        payload.initial_payment.daily_exchange_rate or payload.daily_exchange_rate
    )

    _process_payment(
        session=session,
        org=org,
        receipt=receipt,
        amount_base=deposit,
        payment_method_id=payload.initial_payment.payment_method_id,
        payment_currency=payload.initial_payment.payment_currency,
        daily_exchange_rate=effective_payment_rate,
    )

    session.commit()
    session.refresh(receipt)
    return receipt


# ==========================================
# 5. ENDPOINT 2: RECORD INSTALLMENT (POST /receipts/{receipt_id}/payments)
# ==========================================

@router.post("/{receipt_id}/payments", response_model=ReceiptResponse)
def add_receipt_payment(
    receipt_id: uuid.UUID,
    payload: InstallmentCreate,
    session: Session = Depends(get_session),
):
    receipt = session.get(Receipt, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Receipt not found")







# previously we have this 



# =============================================================================
# BUILDERS — pure, no DB, no HTTP
# =============================================================================

def to_receipt_read(
    receipt: Receipt,
    *,
    firm: Firm | None = None,
    branch: Branch | None = None,
) -> ReceiptRead:
    """
    Assemble the full ReceiptRead.

    `firm` and `branch` are optional so callers who already have
    them loaded can avoid extra lookups. When omitted, denormalized
    context is left as None.
    """
    read = ReceiptRead.model_validate(receipt)

    if firm is not None:
        read.firm_name = firm.name
        read.firm_logo_url = resolve_logo_url(firm.firm_logo_key)

    if branch is not None:
        read.branch_no = branch.branch_no

    return read


def to_receipt_list_item(receipt: Receipt) -> ReceiptListItemRead:
    """Assemble a compact list item for a branch's receipt list."""
    return ReceiptListItemRead.model_validate(receipt)


def to_receipt_list(
    receipts: list[Receipt] | tuple[Receipt, ...],
) -> list[ReceiptListItemRead]:
    return [to_receipt_list_item(r) for r in receipts]


def to_firm_receipt_list_item(
    receipt: Receipt,
    branch: Branch | None,
) -> FirmReceiptListItemRead:
    """
    Assemble a compact list item for a firm-wide receipt list.

    `branch` is passed in so the caller can batch-load branches
    once instead of re-querying per receipt.
    """
    return FirmReceiptListItemRead(
        receipt_number=receipt.receipt_number,
        branch_no=branch.branch_no if branch else "—",
        created_at=receipt.created_at,
    )


def to_firm_receipt_list(
    receipts: list[Receipt] | tuple[Receipt, ...],
    branches_by_id: dict[int, Branch],
) -> list[FirmReceiptListItemRead]:
    return [
        to_firm_receipt_list_item(r, branches_by_id.get(r.branch_id))
        for r in receipts
    ]


# =============================================================================
# CALCULATIONS
# =============================================================================

def calculate_totals(
    quantity: int,
    unit_price: Decimal,
    discount: Decimal,
    tax: Decimal,
    shipping: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    subtotal = Decimal(quantity) * unit_price
    net_total = subtotal - discount
    grand_total = net_total + tax + shipping
    return subtotal, net_total, grand_total




# =============================================================================
# CREATE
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
    """
    Create a receipt for a branch.

    URL: POST /firms/{firm_slug}/branches/{branch_slug}/receipts
    """
    guard_user_state(current_user)

    # Firm + branch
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

    # Payment method
    try:
        payment_method = await db.get(
            PaymentMethods, data.payment_method_id,
        )
    except Exception:
        logger.exception(
            "Failed to load payment method id=%s",
            data.payment_method_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment method. Please try again.",
        )

    if not payment_method:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Payment method with ID "
                f"{data.payment_method_id} not found"
            ),
        )
    if not payment_method.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The selected payment method is inactive.",
        )

    # Totals
    subtotal, net_total, grand_total = calculate_totals(
        quantity=data.quantity,
        unit_price=data.unit_price,
        discount=data.discount,
        tax=data.tax,
        shipping=data.shipping,
    )

    # Persist
    receipt = Receipt(
        firm_id=fid,
        branch_id=bid,
        payment_method_id=data.payment_method_id,
        customer_fullname=data.customer_fullname,
        customer_email=data.customer_email,
        customer_address=data.customer_address,
        customer_phone=data.customer_phone,
        currency=data.currency.value,
        product_name=data.product_name,
        serial_number=data.serial_number,
        quantity=data.quantity,
        unit_price=data.unit_price,
        discount=data.discount,
        tax=data.tax,
        shipping=data.shipping,
        subtotal=subtotal,
        net_total=net_total,
        grand_total=grand_total,
        prepared_by=current_user.email,
    )

    db.add(receipt)

    try:
        await db.flush()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after receipt flush error: firm_id=%s",
                fid,
            )
        logger.exception(
            "Database error while flushing new receipt: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to create receipt. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    # Slug depends on id → set after flush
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
        "Receipt %s created for firm_id=%s branch_id=%s user_id=%s "
        "(email_queued=%s)",
        receipt.receipt_number, fid, bid, current_user.id,
        bool(data.customer_email),
    )

    return {
        "message": "Receipt created successfully",
        "receipt": to_receipt_read(receipt, firm=firm, branch=branch),
    }





# =============================================================================
# READ — LIST PER BRANCH
# =============================================================================

async def read_receipt_per_branch(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> BranchReceiptListRead:
    """
    List receipts for a single branch.

    URL: GET /firms/{firm_slug}/branches/{branch_slug}/receipts

    Compact items: receipt_number + created_at only. Ordered by
    created_at DESC (latest first).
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
        total: int = (
            await db.execute(
                select(func.count())
                .select_from(Receipt)
                .where(col(Receipt.branch_id) == bid)
            )
        ).scalar() or 0

        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.branch_id) == bid)
            .order_by(col(Receipt.created_at).desc())
            .offset(skip)
            .limit(limit)
        )
        receipts = list(result.scalars().all())
    except Exception:
        logger.exception(
            "Failed to load receipts for branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipts. Please try again.",
        )

    return BranchReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        branch_id=bid,
        branch_no=branch.branch_no,
        total=total,
        receipts=to_receipt_list(receipts),
    )




# =============================================================================
# READ — LIST PER FIRM (across all branches)
# =============================================================================

async def list_receipt_per_firm(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
    skip: int = 0,
    limit: int = 100,
) -> FirmReceiptListRead:
    """
    List all receipts for a firm, across all its branches.

    URL: GET /firms/{firm_slug}/receipts

    Compact items: receipt_number + branch_no + created_at only.
    Ordered by created_at DESC (latest first).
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

    try:
        total: int = (
            await db.execute(
                select(func.count())
                .select_from(Receipt)
                .where(col(Receipt.firm_id) == fid)
            )
        ).scalar() or 0

        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.firm_id) == fid)
            .order_by(col(Receipt.created_at).desc())
            .offset(skip)
            .limit(limit)
        )
        receipts = list(result.scalars().all())
    except Exception:
        logger.exception(
            "Failed to load receipts for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load receipts. Please try again.",
        )

    # Batch-load branches (one query) so we don't N+1 per receipt
    branch_ids = {r.branch_id for r in receipts}
    branches_by_id: dict[int, Branch] = {}
    if branch_ids:
        try:
            branch_rows = await db.execute(
                select(Branch).where(col(Branch.id).in_(branch_ids))
            )
            branches_by_id = {
                branch_id_of(b): b for b in branch_rows.scalars().all()
            }
        except Exception:
            logger.exception(
                "Failed to batch-load branches for firm_id=%s", fid,
            )
            # Non-fatal: branch_no falls back to "—"

    return FirmReceiptListRead(
        firm_id=fid,
        firm_name=firm.name,
        firm_slug=firm.slug,
        total=total,
        receipts=to_firm_receipt_list(receipts, branches_by_id),
    )




# =============================================================================
# READ — SINGLE BY RECEIPT NUMBER
# =============================================================================

async def read_single_receipt(
    receipt_number: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> ReceiptRead:
    """
    Read a single receipt's full detail by its receipt_number.

    URL: GET /receipts/{receipt_number}

    Owner or admin only.
    """
    receipt, firm, branch = await load_owned_receipt_by_number(
        receipt_number, db, current_user,
    )
    return to_receipt_read(receipt, firm=firm, branch=branch)


# =============================================================================
# CSV — receipts for a single branch
# =============================================================================

async def export_branch_receipt_csv(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[bytes, str]:
    """
    Build a CSV of every receipt for a branch.

    URL: GET /firms/{firm_slug}/branches/{branch_slug}/receipts/csv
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
        )
        receipts = list(result.scalars().all())
    except Exception:
        logger.exception(
            "Failed to load receipts for CSV export branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        )

    csv_bytes = _build_receipts_csv(receipts)
    filename = f"receipts-{firm.slug or fid}-branch-{branch.branch_no}.csv"

    logger.info(
        "Branch CSV export: firm_id=%s branch_id=%s rows=%s user_id=%s",
        fid, bid, len(receipts), current_user.id,
    )

    return csv_bytes, filename


# =============================================================================
# CSV — receipts for an entire firm (across branches)
# =============================================================================

async def export_firm_receipt_csv(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> tuple[bytes, str]:
    """
    Build a CSV of every receipt for a firm, across all its branches.

    URL: GET /firms/{firm_slug}/receipts/csv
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

    try:
        result = await db.execute(
            select(Receipt)
            .where(col(Receipt.firm_id) == fid)
            .order_by(col(Receipt.created_at).desc())
        )
        receipts = list(result.scalars().all())
    except Exception:
        logger.exception(
            "Failed to load receipts for CSV export firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export receipts. Please try again.",
        )

    csv_bytes = _build_receipts_csv(receipts)
    filename = f"receipts-{firm.slug or fid}.csv"

    logger.info(
        "Firm CSV export: firm_id=%s rows=%s user_id=%s",
        fid, len(receipts), current_user.id,
    )

    return csv_bytes, filename


# =============================================================================
# CSV — shared row builder
# =============================================================================

def _build_receipts_csv(
    receipts: list[Receipt] | tuple[Receipt, ...],
) -> bytes:
    """Serialize receipts to UTF-8 CSV bytes."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    writer.writerow([
        "Receipt Number",
        "Date",
        "Branch",
        "Customer Name",
        "Customer Email",
        "Customer Phone",
        "Customer Address",
        "Product",
        "Serial Number",
        "Quantity",
        "Unit Price",
        "Currency",
        "Subtotal",
        "Discount",
        "Net Total",
        "Tax",
        "Shipping",
        "Grand Total",
        "Status",
    ])

    for r in receipts:
        writer.writerow([
            r.receipt_number,
            r.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            r.branch.branch_no if r.branch else "",
            r.customer_fullname,
            r.customer_email or "",
            r.customer_phone,
            r.customer_address,
            r.product_name,
            r.serial_number,
            r.quantity,
            f"{r.unit_price:.2f}",
            r.currency,
            f"{r.subtotal:.2f}",
            f"{r.discount:.2f}",
            f"{r.net_total:.2f}",
            f"{r.tax:.2f}",
            f"{r.shipping:.2f}",
            f"{r.grand_total:.2f}",
            r.status,
        ])

    return buffer.getvalue().encode("utf-8")




lets start by modifying the receipt model and Receiptpayment model i added some fields 
then build the logics,routes,schemas,buildrs,helpers








