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


class SubscriptionPlan(str, Enum):
    STARTER = "Starter"
    PRO = "Pro"
    PREMIUM = "Premium"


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


# ==========================================
# 3. DATABASE MODELS (SQLModel)
# ==========================================

class Organization(SQLModel, table=True):
    __tablename__ = "organizations"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    name: str = Field(max_length=255)
    country: Country = Field(default=Country.LIBERIA)
    base_currency: Currency = Field(nullable=False)  # Auto-filled from COUNTRY_BASE_CURRENCY
    plan: SubscriptionPlan = Field(default=SubscriptionPlan.STARTER)

    # Optional: Saves cashier from typing LRD rate repeatedly on small LRD items (e.g., 190.00)
    daily_exchange_rate: Decimal | None = Field(default=None, max_digits=19, decimal_places=6)

    created_at: datetime = Field(default_factory=datetime.utcnow)


class PaymentMethod(SQLModel, table=True):
    __tablename__ = "payment_methods"
    __table_args__ = (
        UniqueConstraint("name", "country", name="uq_payment_method_name_country"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    name: str = Field(max_length=100)                    # e.g., "Cash", "MTN MoMo", "OPay"
    provider_code: str = Field(unique=True, index=True)  # e.g., "cash_lr", "mtn_momo_lr", "opay_ng"
    logo: str | None = Field(default=None)
    active: bool = Field(default=True)
    country: Country = Field(index=True)                 # Required: ties method to one country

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








class SaleType(str, Enum):
    IMMEDIATE = "Immediate"      # Paid in full & taken immediately
    CREDIT_SALE = "Credit Sale"  # Deposit paid, goods taken now, balance paid later
    LAYAWAY = "Layaway"          # Deposit paid, goods held until paid in full


class PaymentStatus(str, Enum):
    PAID = "Paid"
    PARTIAL = "Partial"






class Country(str, Enum):
    LIBERIA = "Liberia"
    GHANA = "Ghana"
    NIGERIA = "Nigeria"


class Currency(str, Enum):
    USD = "USD"
    LRD = "LRD"
    GHS = "GHS"
    NGN = "NGN"


# 1. Auto-assigned base reporting currency per country
COUNTRY_BASE_CURRENCY: dict[Country, Currency] = {
    Country.LIBERIA: Currency.USD,
    Country.GHANA: Currency.GHS,
    Country.NIGERIA: Currency.NGN,
}

# 2. Allowed payment currencies on receipts (Liberia still supports BOTH USD and LRD)
COUNTRY_ALLOWED_CURRENCIES: dict[Country, list[Currency]] = {
    Country.LIBERIA: [Currency.USD, Currency.LRD],
    Country.GHANA: [Currency.GHS],
    Country.NIGERIA: [Currency.NGN],
}





2. Individual Payment Installment Slip (Printed each time buyer brings money)
class ReceiptPayment(SQLModel, table=True):
    __tablename__ = "receipt_payments"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    receipt_id: uuid.UUID = Field(foreign_key="receipts.id", index=True)
    payment_method_id: uuid.UUID = Field(foreign_key="payment_methods.id", index=True)
    payment_slip_number: str = Field(index=True)  # e.g., "PAY-0001", "PAY-0002"

    # Amount paid in this specific installment
    amount_base: Decimal = Field(max_digits=19, decimal_places=4)       # e.g., 3.00 USD
    payment_currency: Currency                                          # e.g., LRD or USD
    exchange_rate: Decimal = Field(default=Decimal("1.000000"), max_digits=19, decimal_places=6)
    amount_foreign: Decimal = Field(max_digits=19, decimal_places=4)    # e.g., 570.00 LRD
    paid_at: datetime = Field(default_factory=datetime.utcnow)

    receipt: Receipt = Relationship(back_populates="payments")





from datetime import date, datetime
from decimal import Decimal
from enum import Enum
import uuid
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, SQLModel

router = APIRouter(prefix="/receipts", tags=["Receipts & Installments"])


# --- 1. Request & Response Schemas ---

class InitialPaymentInput(SQLModel):
    amount_base: Decimal                       # e.g., 15.00 (USD)
    payment_method_id: uuid.UUID
    payment_currency: Currency | None = None   # Optional: defaults to org.base_currency
    exchange_rate: Decimal | None = None       # Optional: ONLY required if Liberia pays in LRD


class ReceiptCreate(SQLModel):
    organization_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    sale_type: SaleType = SaleType.IMMEDIATE   # Immediate, Credit Sale, or Layaway
    base_total: Decimal                        # Total bill: e.g., 20.00 or 100.00
    due_date: date | None = None               # Required if balance remains
    initial_payment: InitialPaymentInput | None = None  # Omit if $0 paid upfront


class InstallmentCreate(SQLModel):
    amount_base: Decimal                       # e.g., 3.00 (USD)
    payment_method_id: uuid.UUID
    payment_currency: Currency | None = None
    exchange_rate: Decimal | None = None


class ReceiptResponse(SQLModel):
    id: uuid.UUID
    receipt_number: str
    sale_type: SaleType
    goods_delivered: bool
    base_currency: Currency
    base_total: Decimal
    amount_paid_base: Decimal
    balance_due: Decimal
    status: PaymentStatus
    due_date: date | None
    payments: list[ReceiptPayment]


# --- 2. Shared Payment Helper (Used by BOTH Endpoints) ---

def _process_payment(
    session: Session,
    org: Organization,
    receipt: Receipt,
    amount_base: Decimal,
    payment_method_id: uuid.UUID,
    payment_currency: Currency | None,
    exchange_rate: Decimal | None,
) -> ReceiptPayment:
    # A. Validate amount
    if amount_base <= 0:
        raise HTTPException(status_code=400, detail="Payment amount must be greater than 0")
    if amount_base > receipt.balance_due:
        raise HTTPException(
            status_code=400,
            detail=f"Payment ({amount_base}) exceeds remaining balance ({receipt.balance_due})",
        )

    # B. Validate PaymentMethod belongs to Organization's Country & is active
    pm = session.get(PaymentMethod, payment_method_id)
    if not pm or not pm.active:
        raise HTTPException(status_code=400, detail="Invalid or inactive payment method")
    if pm.country != org.country:
        raise HTTPException(
            status_code=400,
            detail=f"{pm.name} is not available for businesses in {org.country.value}",
        )

    # C. Validate Currency against Organization's Country
    pay_currency = payment_currency or org.base_currency
    if pay_currency not in COUNTRY_ALLOWED_CURRENCIES[org.country]:
        raise HTTPException(
            status_code=400,
            detail=f"{pay_currency.value} is not accepted in {org.country.value}",
        )

    # D. Validate Exchange Rate (only needed when paying in a different currency, e.g. LRD on USD base)
    if pay_currency == org.base_currency:
        rate = Decimal("1.0")
    else:
        if not exchange_rate or exchange_rate <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"Exchange rate is required when paying in {pay_currency.value}",
            )
        rate = exchange_rate

    paid_foreign = (amount_base * rate).quantize(Decimal("0.01"))

    # E. Create Payment Slip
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

    # F. Update Master Receipt Running Totals & Status
    receipt.amount_paid_base = (receipt.amount_paid_base + amount_base).quantize(Decimal("0.01"))
    receipt.balance_due = (receipt.base_total - receipt.amount_paid_base).quantize(Decimal("0.01"))
    receipt.status = PaymentStatus.PAID if receipt.balance_due == 0 else PaymentStatus.PARTIAL

    return payment_slip


# --- 3. Endpoint 1: Create Master Receipt (Immediate, Credit Sale, or Layaway) ---

@router.post("", response_model=ReceiptResponse)
def create_receipt(payload: ReceiptCreate, session: Session = Depends(get_session)):
    org = session.get(Organization, payload.organization_id)
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    if payload.base_total <= 0:
        raise HTTPException(status_code=400, detail="Total bill must be greater than 0")

    # Layaway items are NOT delivered until paid in full; Credit/Immediate sales are delivered now
    goods_delivered = False if payload.sale_type == SaleType.LAYAWAY else True

    receipt = Receipt(
        organization_id=org.id,
        customer_id=payload.customer_id,
        receipt_number=f"INV-{uuid.uuid4().hex[:6].upper()}",
        sale_type=payload.sale_type,
        goods_delivered=goods_delivered,
        base_currency=org.base_currency,
        base_total=payload.base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=payload.base_total,
        status=PaymentStatus.UNPAID,
        due_date=payload.due_date,
    )
    session.add(receipt)
    session.flush()  # Generates receipt.id without committing yet

    # Process initial deposit/payment if customer paid anything today
    if payload.initial_payment:
        _process_payment(
            session=session,
            org=org,
            receipt=receipt,
            amount_base=payload.initial_payment.amount_base,
            payment_method_id=payload.initial_payment.payment_method_id,
            payment_currency=payload.initial_payment.payment_currency,
            exchange_rate=payload.initial_payment.exchange_rate,
        )

    # Enforce rules by sale type
    if receipt.balance_due > 0:
        if payload.sale_type == SaleType.IMMEDIATE:
            raise HTTPException(status_code=400, detail="Immediate sales must be paid in full")
        if not payload.due_date:
            raise HTTPException(status_code=400, detail="A due_date is required when a balance remains")

    # TODO: Post initial JournalEntry to Ledger here before committing!
    # - Immediate / Credit Sale: Debit Cash (paid), Debit AR (balance), Credit Sales Revenue (total)
    # - Layaway: Debit Cash (paid), Credit Customer Deposits Liability (paid)

    session.commit()
    session.refresh(receipt)
    return receipt


# --- 4. Endpoint 2: Record Subsequent Installment Payment ($3 next week) ---

@router.post("/{receipt_id}/payments", response_model=ReceiptResponse)
def add_receipt_payment(
    receipt_id: uuid.UUID,
    payload: InstallmentCreate,
    session: Session = Depends(get_session),
):
    receipt = session.get(Receipt, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Receipt not found")

    if receipt.balance_due <= 0:
        raise HTTPException(status_code=400, detail="This receipt is already paid in full")

    org = session.get(Organization, receipt.organization_id)

    _process_payment(
        session=session,
        org=org,
        receipt=receipt,
        amount_base=payload.amount_base,
        payment_method_id=payload.payment_method_id,
        payment_currency=payload.payment_currency,
        exchange_rate=payload.exchange_rate,
    )

    # TODO: Post installment JournalEntry to Ledger here before committing!
    # - If receipt.sale_type == SaleType.CREDIT_SALE:
    #       Debit Cash/MoMo (amount_base) | Credit Accounts Receivable (amount_base)
    # - If receipt.sale_type == SaleType.LAYAWAY:
    #       Debit Cash/MoMo (amount_base) | Credit Customer Deposits Liability (amount_base)

    session.commit()
    session.refresh(receipt)
    return receipt


# --- 5. Endpoint 3: Mark Layaway Goods Delivered (Once Paid in Full) ---

@router.post("/{receipt_id}/deliver", response_model=ReceiptResponse)
def mark_layaway_delivered(receipt_id: uuid.UUID, session: Session = Depends(get_session)):
    receipt = session.get(Receipt, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Receipt not found")

    if receipt.goods_delivered:
        raise HTTPException(status_code=400, detail="Goods have already been delivered")

    if receipt.balance_due > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot release Layaway goods while balance of {receipt.balance_due} remains",
        )

    receipt.goods_delivered = True

    # TODO: Post revenue recognition JournalEntry to Ledger here!
    # Debit Customer Deposits Liability (base_total) | Credit Sales Revenue (base_total)

    session.commit()
    session.refresh(receipt)
    return receipt


#latest 
class SaleType(str, Enum):
    IMMEDIATE = "Immediate"      # Paid in full & taken immediately
    CREDIT_SALE = "Credit Sale"  # Deposit paid, goods taken now, balance paid later
    LAYAWAY = "Layaway"          # Deposit paid, goods held until paid in full


class PaymentStatus(str, Enum):
    PAID = "Paid"
    PARTIAL = "Partial"


class ReceiptCreate(SQLModel):
    organization_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    sale_type: SaleType = SaleType.IMMEDIATE
    base_total: Decimal
    due_date: date | None = None
    initial_payment: InitialPaymentInput  # Required! Every receipt needs at least a deposit



@router.post("", response_model=ReceiptResponse)
def create_receipt(payload: ReceiptCreate, session: Session = Depends(get_session)):
    org = session.get(Organization, payload.organization_id)
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    if payload.base_total <= 0:
        raise HTTPException(status_code=400, detail="Total bill must be greater than 0")

    deposit = payload.initial_payment.amount_base

    # 1. Enforce exact payment rules per SaleType
    if payload.sale_type == SaleType.IMMEDIATE:
        if deposit != payload.base_total:
            raise HTTPException(
                status_code=400,
                detail="Immediate sales must be paid in full upfront.",
            )
    else:  # CREDIT_SALE or LAYAWAY
        if deposit <= 0 or deposit >= payload.base_total:
            raise HTTPException(
                status_code=400,
                detail=f"{payload.sale_type.value} requires a partial deposit greater than 0 and less than {payload.base_total}.",
            )
        if not payload.due_date:
            raise HTTPException(
                status_code=400,
                detail=f"A due_date is required for {payload.sale_type.value}.",
            )

    # 2. Layaway goods stay in the shop until paid in full; Immediate & Credit Sale leave now
    goods_delivered = False if payload.sale_type == SaleType.LAYAWAY else True

    receipt = Receipt(
        organization_id=org.id,
        customer_id=payload.customer_id,
        receipt_number=f"INV-{uuid.uuid4().hex[:6].upper()}",
        sale_type=payload.sale_type,
        goods_delivered=goods_delivered,
        base_currency=org.base_currency,
        base_total=payload.base_total,
        amount_paid_base=Decimal("0.00"),
        balance_due=payload.base_total,
        status=PaymentStatus.PARTIAL,  # _process_payment flips this to PAID if balance_due == 0
        due_date=payload.due_date,
    )
    session.add(receipt)
    session.flush()

    # 3. Record the mandatory initial payment/deposit
    _process_payment(
        session=session,
        org=org,
        receipt=receipt,
        amount_base=deposit,
        payment_method_id=payload.initial_payment.payment_method_id,
        payment_currency=payload.initial_payment.payment_currency,
        exchange_rate=payload.initial_payment.exchange_rate,
    )

    session.commit()
    session.refresh(receipt)
    return receipt








class FirmPaymentMethod(SQLModel, table=True):
    """
    Catalogue of payment-method LABELS the platform offers to firms.

    Descriptive — does NOT process payment. Only says "the customer
    paid by <label>" on a receipt. Firms choose which of these to
    enable for their receipts; the chosen label is stored on
    `receipt.payment_method_id`.

    Country-scoped:
        - A firm in Liberia sees only Liberia's labels.
        - A firm in Ghana sees only Ghana's labels.
        - No crossover.

    Fields are minimal because the sales girl's job is to pick one
    label and move on. No logos, no provider codes, no is_active —
    the platform decides what's in the catalogue, and if it's in the
    catalogue, it's selectable.
    """
    __tablename__ = "firm_payment_methods"

    __table_args__ = (
        UniqueConstraint(
            "country", "name",
            name="uq_firm_payment_methods_country_name",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)

    name: str = Field(
        sa_column=Column(String(100), nullable=False, index=True),
        # "Cash", "Bank Transfer", "Mobile Money", "Cheque", ...
    )

    slug: str = Field(
        sa_column=Column(
            String(200), nullable=False, unique=True, index=True,
        ),
        # "liberia-cash", "ghana-cash", "nigeria-bank-transfer", ...
    )

    country: Country = Field(
        sa_column=Column(
            SAEnum(Country, name="country_enum"),
            nullable=False,
            index=True,
        ),
    )

    # Relationships
    receipts: list["Receipt"] = Relationship(
        back_populates="payment_method",
    )



class PaymentMethod(SQLModel, table=True):
    """
    Gateway integrations used to CHARGE firms for their subscriptions.

    Executable — the platform calls a real payment provider
    (Paystack, MTN MoMo, Opay, etc.) to move money.

    Globally reachable — NOT country-scoped:
        - A user in the USA can pay for their Ghana firm via Paystack.
        - A user in Liberia can pay for their Liberia firm via Paystack.
        - A user in Nigeria can pay for their Nigeria firm via Opay.

    The gateway is selected based on what the user can pay with, not
    where the firm is. Currency compatibility is decided at charge
    time by the gateway itself (Stripe/Paystack/MoMo each declare
    supported currencies per merchant account).

    Fields:
        - name           display label ("Paystack", "MTN MoMo", "Opay")
        - slug           globally unique identifier ("paystack", "momo", "opay")
        - logo           branding shown on the checkout page
        - is_active      platform-level toggle ("gateway is down / deprecated")
        - provider_code  internal integration identifier ("paystack", "mtn-momo", "opay")
    """
    __tablename__ = "payment_methods"

    __table_args__ = (
        UniqueConstraint(
            "provider_code",
            name="uq_payment_methods_provider_code",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)

    name: str = Field(
        sa_column=Column(String(100), nullable=False, index=True),
    )

    slug: str = Field(
        sa_column=Column(
            String(200), nullable=False, unique=True, index=True,
        ),
    )

    logo_key: str | None = Field(
        default=None,
        sa_column=Column(String(500), nullable=True),
    )

    is_active: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default="true"),
    )

    provider_code: str = Field(
        sa_column=Column(String(50), nullable=False, index=True),
        # "paystack", "mtn-momo", "opay", "orange-money", "stripe"
    )

    # Relationships
    subscription_payments: list["SubscriptionPayment"] = Relationship(
        back_populates="payment_method",
    )





"""Firm payment method schemas."""

from datetime import datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from api.core.country import Country
from api.core.validators import normalize_field


# =============================================================================
# REQUEST
# =============================================================================

class FirmPaymentMethodCreate(BaseModel):
    """
    Create a payment-method label for a country.

    Admin-only. Labels are curated by the platform, not by firms.
    """
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=100)
    country: Country

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        return normalize_field(v)


# =============================================================================
# READ
# =============================================================================

class FirmPaymentMethodRead(BaseModel):
    """A single payment-method label."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    country: Country
    created_at: datetime
    updated_at: datetime


class CountryFirmPaymentMethodsRead(BaseModel):
    """Group for one country in the admin grouped listing."""
    country: Country
    total: int
    methods: list[FirmPaymentMethodRead]


class AllFirmPaymentMethodsGroupedRead(BaseModel):
    """
    All labels, grouped by country.

    Groups are ordered by the `Country` enum's declaration order
    (Liberia → Ghana → Nigeria) so the admin UI is stable across
    sessions.
    """
    total: int
    groups: list[CountryFirmPaymentMethodsRead]


class AvailableFirmPaymentMethodsRead(BaseModel):
    """
    Flat list for one country (public or firm-facing).

    Example:
        {
          "country": "Liberia",
          "total": 3,
          "methods": [
            { "id": 1, "name": "Cash", ... },
            { "id": 2, "name": "Bank Transfer", ... },
            { "id": 3, "name": "Mobile Money", ... }
          ]
        }
    """
    country: Country
    total: int
    methods: list[FirmPaymentMethodRead]


# =============================================================================
# RESPONSE ENVELOPES
# =============================================================================

class CreateFirmPaymentMethodResponse(BaseModel):
    message: str
    firm_payment_method: FirmPaymentMethodRead


class DeleteFirmPaymentMethodResponse(BaseModel):
    message: str
    name: str
    country: Country




"""Firm payment method logic."""

import logging

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from api.core.country import Country
from api.core.slug import generate_slug
from api.firms.logics import firm_id_of, get_firm_by_slug
from api.models.firm import Firm
from api.models.firm_payment_method import FirmPaymentMethod
from api.models.receipts import Receipt
from api.firm_payment_methods.schemas import (
    AvailableFirmPaymentMethodsRead,
    AllFirmPaymentMethodsGroupedRead,
    CountryFirmPaymentMethodsRead,
    FirmPaymentMethodCreate,
    FirmPaymentMethodRead,
)
from api.users.schemas import ReadUser


logger = logging.getLogger(__name__)


# =============================================================================
# ID NARROWING
# =============================================================================

def firm_payment_method_id_of(
    method: FirmPaymentMethod,
) -> int:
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

async def get_firm_payment_method_by_slug(
    db: AsyncSession,
    slug: str,
    *,
    must_exist: bool = True,
) -> FirmPaymentMethod | None:
    """
    Fetch a label by globally unique slug.

    Slug is prefixed by country (`liberia-cash`), so `.first()` is
    deterministic.
    """
    normalized_slug = slug.strip().lower()
    try:
        result = await db.execute(
            select(FirmPaymentMethod).where(
                col(FirmPaymentMethod.slug) == normalized_slug,
            )
        )
        method = result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch firm payment method slug=%s",
            normalized_slug,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment method. Please try again.",
        ) from exc

    if method is None and must_exist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Payment method '{slug}' not found.",
        )
    return method


async def get_firm_payment_method_by_country_and_name(
    db: AsyncSession,
    country: Country,
    name: str,
) -> FirmPaymentMethod | None:
    """Fetch a label by (country, name) — for uniqueness pre-checks."""
    try:
        result = await db.execute(
            select(FirmPaymentMethod).where(
                col(FirmPaymentMethod.country) == country,
                col(FirmPaymentMethod.name) == name,
            )
        )
        return result.scalars().first()
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to fetch firm payment method country=%s name=%s",
            country.value, name,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment method. Please try again.",
        ) from exc


async def count_receipts_for_firm_payment_method(
    db: AsyncSession,
    firm_payment_method_id: int,
) -> int:
    """Count receipts referencing this label (FK guard for delete)."""
    try:
        result = await db.execute(
            select(func.count())
            .select_from(Receipt)
            .where(
                col(Receipt.payment_method_id) == firm_payment_method_id,
            )
        )
        return result.scalar() or 0
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to count receipts for firm_payment_method_id=%s",
            firm_payment_method_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment method. Please try again.",
        ) from exc


# =============================================================================
# BUILDERS — pure, no DB, no HTTP
# =============================================================================

def to_firm_payment_method_read(
    method: FirmPaymentMethod,
) -> FirmPaymentMethodRead:
    """Assemble a FirmPaymentMethodRead from an ORM row."""
    return FirmPaymentMethodRead.model_validate(method)


def to_country_group(
    country: Country,
    methods: list[FirmPaymentMethod] | tuple[FirmPaymentMethod, ...],
) -> CountryFirmPaymentMethodsRead:
    """Assemble one country group for the admin grouped listing."""
    items = [to_firm_payment_method_read(m) for m in methods]
    return CountryFirmPaymentMethodsRead(
        country=country,
        total=len(items),
        methods=items,
    )


def to_available_firm_payment_methods(
    country: Country,
    methods: list[FirmPaymentMethod] | tuple[FirmPaymentMethod, ...],
) -> AvailableFirmPaymentMethodsRead:
    """Assemble the flat per-country response for public/firm use."""
    items = [to_firm_payment_method_read(m) for m in methods]
    return AvailableFirmPaymentMethodsRead(
        country=country,
        total=len(items),
        methods=items,
    )


# =============================================================================
# CREATE — ADMIN ONLY
# =============================================================================

async def create_firm_payment_method(
    data: FirmPaymentMethodCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Create a payment-method label for a country.

    - Admin-only via the route (AdminUser dependency).
    - `(country, name)` unique — "Cash" once per country.
    - Slug is `{country}-{name}` — globally unique by construction.
    - No file upload — the model has no logo.
    """

    # ------------------------------------------------------------------
    # 1. Pre-check: (country, name) uniqueness
    # ------------------------------------------------------------------
    existing = await get_firm_payment_method_by_country_and_name(
        db, country=data.country, name=data.name,
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Payment method '{data.name}' already exists "
                f"for {data.country.value}."
            ),
        )

    # ------------------------------------------------------------------
    # 2. Prepare the model
    # ------------------------------------------------------------------
    method = FirmPaymentMethod(
        name=data.name,
        country=data.country,
        slug=generate_slug(f"{data.country.value}-{data.name}"),
    )
    db.add(method)

    # ------------------------------------------------------------------
    # 3. Flush
    # ------------------------------------------------------------------
    try:
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after firm payment method IntegrityError: "
                "name=%s country=%s",
                data.name, data.country.value,
            )
        logger.warning(
            "Firm payment method creation violated a database "
            "integrity constraint: name=%s, country=%s",
            data.name, data.country.value,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Payment method '{data.name}' already exists "
                f"for {data.country.value}."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after firm payment method flush error: "
                "name=%s", data.name,
            )
        logger.exception(
            "Database error while flushing firm payment method: "
            "name=%s", data.name,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to create payment method. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after unexpected firm payment method "
                "flush error: name=%s", data.name,
            )
        logger.exception(
            "Unexpected error while flushing firm payment method: "
            "name=%s", data.name,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "An unexpected error occurred while creating "
                "payment method."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 4. Commit
    # ------------------------------------------------------------------
    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: name=%s",
                data.name,
            )
        logger.exception(
            "Firm payment method commit failed or has an uncertain "
            "outcome: name=%s, country=%s",
            data.name, data.country.value,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The payment method creation could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 5. Refresh (best-effort) + return
    # ------------------------------------------------------------------
    try:
        await db.refresh(method)
    except Exception:
        logger.exception(
            "Failed to refresh firm payment method after create: name=%s",
            data.name,
        )

    logger.info(
        "Firm payment method created: id=%s, name=%s, country=%s, "
        "slug=%s, admin_user_id=%s",
        method.id, method.name, method.country.value,
        method.slug, current_user.id,
    )

    return {
        "message": (
            f"Payment method '{method.name}' created successfully "
            f"for {method.country.value}."
        ),
        "firm_payment_method": to_firm_payment_method_read(method),
    }


# =============================================================================
# DELETE — ADMIN ONLY
# =============================================================================

async def delete_firm_payment_method(
    slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Delete a payment-method label.

    - Admin-only via the route.
    - Refused if any receipt still references it (FK RESTRICT).
    - Pre-check backs the FK against the concurrent-receipt race.
    - No file to clean up.
    """
    method = await get_firm_payment_method_by_slug(db, slug)
    assert method is not None
    mid = firm_payment_method_id_of(method)
    method_name = method.name
    method_country = method.country

    # ------------------------------------------------------------------
    # 1. Refuse if receipts reference it
    # ------------------------------------------------------------------
    count = await count_receipts_for_firm_payment_method(db, mid)
    if count:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Payment method '{method_name}' cannot be deleted "
                f"because {count} "
                f"{'receipt references' if count == 1 else 'receipts reference'} "
                f"it."
            ),
        )

    # ------------------------------------------------------------------
    # 2. Stage the delete + flush
    # ------------------------------------------------------------------
    try:
        await db.delete(method)
        await db.flush()
    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after firm payment method "
                "IntegrityError: id=%s", mid,
            )
        logger.warning(
            "Firm payment method delete blocked by FK constraint: "
            "id=%s", mid,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Payment method '{method_name}' now has receipts and "
                f"cannot be deleted. Refresh and try again."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after firm payment method delete "
                "flush error: id=%s", mid,
            )
        logger.exception(
            "Database error while flushing firm payment method delete: "
            "id=%s", mid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to delete payment method. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after unexpected firm payment method "
                "delete flush error: id=%s", mid,
            )
        logger.exception(
            "Unexpected error while flushing firm payment method "
            "delete: id=%s", mid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "An unexpected error occurred while deleting "
                "payment method."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 3. Commit
    # ------------------------------------------------------------------
    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: id=%s", mid,
            )
        logger.exception(
            "Firm payment method delete commit failed or has an "
            "uncertain outcome: id=%s", mid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The payment method deletion could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    logger.info(
        "Firm payment method '%s' (id=%s, country=%s) deleted by "
        "admin user_id=%s",
        method_name, mid, method_country.value, current_user.id,
    )

    return {
        "message": f"Payment method '{method_name}' deleted successfully.",
        "name": method_name,
        "country": method_country,
    }


# =============================================================================
# READ — ALL, GROUPED BY COUNTRY (admin)
# =============================================================================

async def read_all_firm_payment_methods(
    db: AsyncSession,
) -> AllFirmPaymentMethodsGroupedRead:
    """
    List every label, grouped by country.

    - Admin-only via the route.
    - One group per country that has any labels defined.
    - Groups ordered by the `Country` enum declaration order
      (Liberia → Ghana → Nigeria), not alphabetical, so the admin
      UI is stable across sessions.
    - Methods within each group ordered by name.
    """
    try:
        result = await db.execute(
            select(FirmPaymentMethod)
            .order_by(
                col(FirmPaymentMethod.country).asc(),
                col(FirmPaymentMethod.name).asc(),
            )
        )
        methods = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception("Failed to list firm payment methods")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment methods. Please try again.",
        ) from exc

    # Group by country
    grouped: dict[Country, list[FirmPaymentMethod]] = {}
    for m in methods:
        grouped.setdefault(m.country, []).append(m)

    # Order groups by the enum's declaration order
    ordered_groups = [
        to_country_group(country, grouped[country])
        for country in Country
        if country in grouped
    ]

    return AllFirmPaymentMethodsGroupedRead(
        total=len(methods),
        groups=ordered_groups,
    )


# =============================================================================
# READ — ONE COUNTRY (public)
# =============================================================================

async def read_firm_payment_methods_for_country(
    country: Country,
    db: AsyncSession,
) -> AvailableFirmPaymentMethodsRead:
    """
    List labels for a single country (public).

    No auth required — the catalogue is public info (used by the
    receipt-creation dropdown). Ordered by name.

    A firm in Liberia will call this with `country=Liberia` and see
    only Liberia's labels — no crossover.
    """
    try:
        result = await db.execute(
            select(FirmPaymentMethod)
            .where(col(FirmPaymentMethod.country) == country)
            .order_by(col(FirmPaymentMethod.name).asc())
        )
        methods = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load firm payment methods for country=%s",
            country.value,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment methods. Please try again.",
        ) from exc

    return to_available_firm_payment_methods(country, methods)


# =============================================================================
# READ — FOR A FIRM (resolved via firm.country)
# =============================================================================

async def read_firm_payment_methods_for_firm(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> AvailableFirmPaymentMethodsRead:
    """
    List labels available to a specific firm — filtered by the
    firm's country.

    - Requires auth (the firm must be resolvable and, if not
      public, accessible to the caller).
    - Country is derived from `firm.country` — the caller can't
      override it.
    - Used by the receipt-creation dropdown: the sales girl sees
      only the labels valid for her firm's country.
    """
    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )

    # Lighter access check than `require_firm_access` — reading
    # the catalogue is not the same as touching firm data. But
    # we still gate on the firm being discoverable.
    #
    # If you want strict owner/admin-only access, replace this
    # with `await require_firm_access(db, firm_id, current_user)`.
    # For a receipt-creation dropdown, any authenticated user
    # who can load the firm can load its catalogue.
    fid = firm_id_of(firm)  # narrows + fails cleanly if id is None
    _ = fid  # referenced for the narrowing side-effect

    country = firm.country

    try:
        result = await db.execute(
            select(FirmPaymentMethod)
            .where(col(FirmPaymentMethod.country) == country)
            .order_by(col(FirmPaymentMethod.name).asc())
        )
        methods = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load firm payment methods for firm_slug=%s",
            firm_slug,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment methods. Please try again.",
        ) from exc

    return to_available_firm_payment_methods(country, methods)






"""Firm payment method routes."""

from fastapi import APIRouter, status

from api.core.country import Country
from api.deps import AdminUser, CurrentUser, DBDep
from api.firm_payment_methods.logics import (
    create_firm_payment_method,
    delete_firm_payment_method,
    read_all_firm_payment_methods,
    read_firm_payment_methods_for_country,
    read_firm_payment_methods_for_firm,
)
from api.firm_payment_methods.schemas import (
    AllFirmPaymentMethodsGroupedRead,
    AvailableFirmPaymentMethodsRead,
    CreateFirmPaymentMethodResponse,
    DeleteFirmPaymentMethodResponse,
    FirmPaymentMethodCreate,
)


router = APIRouter(tags=["Firm Payment Methods"])


# =============================================================================
# CREATE — admin
# =============================================================================

@router.post(
    "/admin/firm-payment-methods",
    response_model=CreateFirmPaymentMethodResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a firm payment-method label (admin)",
)
async def create(
    data: FirmPaymentMethodCreate,
    db: DBDep,
    current_user: AdminUser,
):
    return await create_firm_payment_method(
        data=data, db=db, current_user=current_user,
    )


# =============================================================================
# DELETE — admin
# =============================================================================

@router.delete(
    "/admin/firm-payment-methods/{slug}",
    response_model=DeleteFirmPaymentMethodResponse,
    summary="Delete a firm payment-method label (admin)",
)
async def delete(
    slug: str,
    db: DBDep,
    current_user: AdminUser,
):
    return await delete_firm_payment_method(
        slug=slug, db=db, current_user=current_user,
    )


# =============================================================================
# READ — all, grouped by country (admin)
# =============================================================================

@router.get(
    "/admin/firm-payment-methods",
    response_model=AllFirmPaymentMethodsGroupedRead,
    summary="List all firm payment-method labels grouped by country (admin)",
)
async def list_all(
    db: DBDep,
    current_user: AdminUser,
):
    return await read_all_firm_payment_methods(db=db)


# =============================================================================
# READ — one country (public)
# =============================================================================

@router.get(
    "/firm-payment-methods/by-country/{country}",
    response_model=AvailableFirmPaymentMethodsRead,
    summary="List firm payment-method labels for a country (public)",
)
async def list_by_country(
    country: Country,
    db: DBDep,
):
    return await read_firm_payment_methods_for_country(
        country=country, db=db,
    )


# =============================================================================
# READ — for a firm (firm's country, auth)
# =============================================================================

@router.get(
    "/firms/{firm_slug}/payment-methods",
    response_model=AvailableFirmPaymentMethodsRead,
    summary="List payment-method labels available to a firm",
)
async def list_for_firm(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_firm_payment_methods_for_firm(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )


#use this as final 

# api/firm_payment_methods/logics.py

async def read_firm_payment_methods_for_firm(
    firm_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> AvailableFirmPaymentMethodsRead:
    """
    List the firm payment-method labels available to a firm.

    Country is derived from `firm.country` — the caller never
    supplies it. This is the endpoint that feeds the receipt-creation
    dropdown:

        GET /firms/{firm_slug}/payment-methods

    Access:
        - Any authenticated user who can resolve the firm.
        - The owner sees their firm's labels.
        - A sales girl at the firm sees the same labels.
        - A user in a different firm gets 404 (the firm isn't
          discoverable to them via `get_firm_by_slug` when it's
          scoped by ownership — or 404 if you prefer strict
          isolation, see `require_firm_access` note below).

    A Liberian firm sees only Liberia's labels; a Nigerian firm sees
    only Nigeria's — no crossover, no possibility of sending the
    wrong country.
    """
    firm = await get_firm_by_slug(db, firm_slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{firm_slug}' not found",
        )

    fid = firm_id_of(firm)  # narrows; raises 500 on corrupt row

    # Optional strict scoping — uncomment if you want owner/admin-only
    # access to the dropdown. For a receipt-creation lookup, most
    # teams leave it open to any authenticated user who can see the
    # firm. The firm itself is the discovery gate.
    #
    # await require_firm_access(db, firm_id=fid, current_user=current_user)

    country = firm.country

    try:
        result = await db.execute(
            select(FirmPaymentMethod)
            .where(col(FirmPaymentMethod.country) == country)
            .order_by(col(FirmPaymentMethod.name).asc())
        )
        methods = list(result.scalars().all())
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to load firm payment methods for firm_slug=%s",
            firm_slug,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load payment methods. Please try again.",
        ) from exc

    return to_available_firm_payment_methods(country, methods)



# api/firm_payment_methods/routes.py

@router.get(
    "/firms/{firm_slug}/payment-methods",
    response_model=AvailableFirmPaymentMethodsRead,
    summary="List payment-method labels available to a firm",
)
async def list_for_firm(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_firm_payment_methods_for_firm(
        firm_slug=firm_slug, db=db, current_user=current_user,
    )

















async def buy_subscription_now(
    data: BuyNowRequest,
    db: AsyncSession,
    current_user: ReadUser,
) -> BuyNowResponse:
    """
    Add a subscription purchase to the user's pending checkout order.

    Rules:
        - A user must select the firm for the purchase.
        - The selected firm must belong to the user or be accessible
          to an administrator.
        - Disabled firms cannot make new purchases.
        - Only active plans, tiers and services can be purchased.
        - The same firm cannot add the same service to another
          unfinished order.
        - Different firms can purchase the same service.
        - Different services can be added for the same firm.
        - Purchases are saved as OrderItem snapshots.
        - No payment is initiated here.
    """

    guard_user_state(current_user)

    try:
        # --------------------------------------------------
        # 1. Validate and lock the selected firm
        # --------------------------------------------------

        firm = await require_firm_access(
            db,
            firm_id=data.firm_id,
            current_user=current_user,
            require_active=True,
            for_update=True,
        )

        # --------------------------------------------------
        # 2. Load and validate the selected plan
        # --------------------------------------------------

        plan_result = await db.execute(
            select(SubscriptionPlan)
            .where(
                SubscriptionPlan.id == data.plan_id,
                SubscriptionPlan.is_active.is_(True),
            )
            .with_for_update()
        )

        plan = plan_result.scalar_one_or_none()

        if plan is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Subscription plan not found or inactive.",
            )

        # --------------------------------------------------
        # 3. Load and validate the plan's tier
        # --------------------------------------------------

        tier_result = await db.execute(
            select(SubscriptionTier).where(
                SubscriptionTier.id == plan.tier_id,
                SubscriptionTier.is_active.is_(True),
            )
        )

        tier = tier_result.scalar_one_or_none()

        if tier is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The subscription tier is inactive or unavailable.",
            )

        # --------------------------------------------------
        # 4. Load and validate the tier's service
        # --------------------------------------------------

        service_result = await db.execute(
            select(SubscriptionService).where(
                SubscriptionService.id == tier.service_id,
                SubscriptionService.is_active.is_(True),
            )
        )

        service = service_result.scalar_one_or_none()

        if service is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The subscription service is inactive or unavailable.",
            )

        # --------------------------------------------------
        # 5. Prevent duplicate service purchases in unfinished
        #    orders for the same firm
        # --------------------------------------------------

        duplicate_result = await db.execute(
            select(OrderItem.id)
            .join(
                Order,
                Order.id == OrderItem.order_id,
            )
            .where(
                Order.user_id == current_user.id,
                Order.status.in_(UNFINISHED_ORDER_STATUSES),
                OrderItem.firm_id == firm.id,
                OrderItem.service_id == service.id,
            )
            .limit(1)
        )

        duplicate_item_id = duplicate_result.scalar_one_or_none()

        if duplicate_item_id is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"The {service.name} service is already in "
                    f"an unfinished order for firm '{firm.name}'."
                ),
            )

        # --------------------------------------------------
        # 6. Find an existing editable order
        # --------------------------------------------------
        # Only pending_checkout orders can receive new items.
        # Never modify an order that is already pending_payment.

        order_result = await db.execute(
            select(Order)
            .where(
                Order.user_id == current_user.id,
                Order.status == "pending_checkout",
            )
            .order_by(Order.id.desc())
            .with_for_update()
            .limit(1)
        )

        order = order_result.scalar_one_or_none()

        # --------------------------------------------------
        # 7. Create an order if no editable order exists
        # --------------------------------------------------

        if order is None:
            order = Order(
                order_number=generate_order_number(),
                user_id=current_user.id,
                status="pending_checkout",
            )

            db.add(order)
            await db.flush()

        # --------------------------------------------------
        # 8. Capture purchase-time price and details
        # --------------------------------------------------
        # These values are saved so that later plan price/name
        # changes cannot alter an existing checkout.

        price = Decimal(str(plan.price)).quantize(
            Decimal("0.01")
        )

        discount = Decimal("0.00")

        total = price - discount

        # Use the application's configured currency if you have
        # one. This assumes your subscription prices are in LRD.
        currency = "LRD"

        # --------------------------------------------------
        # 9. Create the order item
        # --------------------------------------------------

        order_item = OrderItem(
            order_id=order.id,
            firm_id=firm.id,
            service_id=service.id,
            tier_id=tier.id,
            plan_id=plan.id,

            # Purchase-time snapshots
            service_name=service.name,
            tier_name=tier.name,
            plan_name=plan.name,
            duration_months=plan.duration_months,

            # Purchase-time financial values
            unit_price=price,
            discount_amount=discount,
            total_amount=total,
            currency=currency,
        )

        db.add(order_item)

        await db.flush()

        # --------------------------------------------------
        # 10. Prepare response
        # --------------------------------------------------

        response = BuyNowResponse(
            order_number=order.order_number,
            order_item_id=order_item.id,
            firm_id=firm.id,
            firm_name=firm.name,
            service_name=service.name,
            tier_name=tier.name,
            plan_name=plan.name,
            duration_months=plan.duration_months,
            amount=total,
            currency=currency,
        )

        # --------------------------------------------------
        # 11. Commit
        # --------------------------------------------------

        await db.commit()

        return response

    except HTTPException:
        await db.rollback()
        raise

    except SQLAlchemyError as exc:
        await db.rollback()

        logger.exception(
            "Database error while adding subscription to cart "
            "for user_id=%s, firm_id=%s, plan_id=%s",
            current_user.id,
            data.firm_id,
            data.plan_id,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to add this subscription to your cart.",
        ) from exc

    except Exception as exc:
        await db.rollback()

        logger.exception(
            "Unexpected error while adding subscription to cart "
            "for user_id=%s, firm_id=%s, plan_id=%s",
            current_user.id,
            data.firm_id,
            data.plan_id,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred. Please try again.",
        ) from exc







