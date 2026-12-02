async def delete_firm(
    slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Delete a firm and (via DB cascade) all of its branches.

    - Refused when any receipts exist. Receipts are financial
      records — deleting them (or their firm) would destroy audit
      history. Firms with receipts must be archived (disabled)
      instead.
    - Counts what will be deleted *before* deleting, so the report
      is accurate.
    - Reads and holds the firm's logo key so R2 can be cleaned up
      after a confirmed commit.
    - Distinguishes IntegrityError (a concurrent branch insert
      slipped in between the count and the flush) from generic
      DB errors.
    - Deletes the logo only after commit succeeds. On commit failure
      the row's state is uncertain, so we preserve the logo key for
      reconciliation.
    """
    guard_user_state(current_user)

    # ------------------------------------------------------------------
    # 1. Resolve the firm
    # ------------------------------------------------------------------
    firm = await get_firm_by_slug(db, slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{slug}' not found",
        )

    fid = firm_id_of(firm)  # raises 500 cleanly if firm.id is None
    firm = await require_firm_access(
        db=db, firm_id=fid, current_user=current_user,
    )

    # From here on, everything derives from the same `firm` object.
    firm_name = firm.name
    logo_key = firm.firm_logo_key

    # ------------------------------------------------------------------
    # 2. Refuse if any receipts exist
    #
    # The FK from Receipt → Firm is RESTRICT — receipts survive firm
    # deletions by design. That means any firm with receipts can't be
    # deleted at all. Surface that as a clear 409 now, instead of a
    # cryptic IntegrityError at flush time.
    #
    # Note: `count_receipts` is called with `strict=True` here, unlike
    # in the report path below. If we can't count, we can't safely
    # decide whether the firm has receipts — better to fail loudly
    # than proceed and let the FK reject it later.
    # ------------------------------------------------------------------
    try:
        receipt_count: int = (
            await db.execute(
                select(func.count())
                .select_from(Receipt)
                .where(col(Receipt.firm_id) == fid)
            )
        ).scalar() or 0
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to count receipts for firm_id=%s before delete", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete firm. Please try again.",
        ) from exc

    if receipt_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This firm has {receipt_count} "
                f"{'receipt' if receipt_count == 1 else 'receipts'} "
                f"and cannot be deleted. Disable it instead to "
                f"preserve your financial records."
            ),
        )

    # ------------------------------------------------------------------
    # 3. Snapshot branch count for the response report
    #
    # At this point we know there are no receipts, so any branches
    # are safe to cascade-delete. count_branches is best-effort —
    # if it hiccups, the report says 0 but the delete proceeds.
    # ------------------------------------------------------------------
    branches_deleted = await count_branches(db, fid)

    # ------------------------------------------------------------------
    # 4. Stage the delete + flush
    #
    # IntegrityError here can only fire if a branch was inserted
    # concurrently between step 2 and now AND that branch happens
    # to have a constraint that rejects the cascade. Realistically
    # unlikely, but we surface it as a clean 409.
    # ------------------------------------------------------------------
    try:
        await db.delete(firm)
        await db.flush()

    except IntegrityError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after firm delete IntegrityError: "
                "firm_id=%s", fid,
            )

        logger.warning(
            "Firm delete blocked by FK constraint: firm_id=%s, "
            "rollback_succeeded=%s",
            fid, rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Firm '{firm_name}' still has linked records that "
                f"cannot be deleted. Resolve them and try again."
            ),
        ) from exc

    except SQLAlchemyError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after firm delete flush error: "
                "firm_id=%s", fid,
            )

        logger.exception(
            "Database error while flushing firm delete: "
            "firm_id=%s, rollback_succeeded=%s",
            fid, rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to delete firm. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    except Exception as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after unexpected delete flush error: "
                "firm_id=%s", fid,
            )

        logger.exception(
            "Unexpected error while flushing firm delete: "
            "firm_id=%s, rollback_succeeded=%s",
            fid, rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while deleting firm.",
        ) from exc

    # ------------------------------------------------------------------
    # 5. Commit
    # ------------------------------------------------------------------
    try:
        await db.commit()

    except Exception as exc:
        # Do not delete the logo — the commit outcome is uncertain.
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: firm_id=%s",
                fid,
            )

        logger.exception(
            "Firm delete commit failed or has an uncertain outcome. "
            "Preserving logo key for reconciliation: "
            "firm_id=%s, logo_key=%s",
            fid, logo_key,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The firm deletion could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # 6. Commit succeeded. Clean up the logo.
    # ------------------------------------------------------------------
    if logo_key is not None:
        try:
            delete_from_r2(logo_key)
        except Exception:
            # DB state is already final; a failed R2 delete must not
            # turn a successful delete into a 500. Log for later
            # reconciliation.
            logger.exception(
                "Firm deleted, but its logo could not be removed: "
                "firm_id=%s, logo_key=%s",
                fid, logo_key,
            )

    logger.info(
        "Firm '%s' deleted by user_id=%s (branches_deleted=%s)",
        firm_name,
        current_user.id,
        branches_deleted,
    )

    return {
        "message": f"Firm '{firm_name}' deleted successfully",
        "receipts_deleted": 0,   # by definition — we refused if any existed
        "branches_deleted": branches_deleted,
    }




class DeleteFirmResponse(BaseModel):
    message: str
    receipts_deleted: int = Field(
        ...,
        description=(
            "Always 0 — firms with receipts cannot be deleted. "
            "Retained for backward compatibility with the previous "
            "response shape."
        ),
    )
    branches_deleted: int





async def create_branch(
    firm_slug: str,
    data: BranchCreate,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Create a branch under a firm.

    - First branch: no acknowledgment needed.
    - Subsequent branches: requires `acknowledge_shared_login_risk=True`.
      Owners who share their login with sales staff implicitly grant
      those staff access to all branches. The acknowledgment is
      logged for audit.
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
    guard_firm_state(firm)

    # ------------------------------------------------------------------
    # 1. Count existing branches
    # ------------------------------------------------------------------
    try:
        existing_count: int = (
            await db.execute(
                select(func.count())
                .select_from(Branch)
                .where(col(Branch.firm_id) == fid)
            )
        ).scalar() or 0
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to count branches for firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create branch. Please try again.",
        ) from exc

    # ------------------------------------------------------------------
    # 2. Second+ branch requires explicit acknowledgment
    # ------------------------------------------------------------------
    if existing_count >= 1 and not data.acknowledge_shared_login_risk:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Adding a branch requires acknowledging that any "
                "sales staff sharing your login will have access to "
                "all branches. Set acknowledge_shared_login_risk=true "
                "to proceed."
            ),
            headers={"X-Error-Code": "shared_login_ack_required"},
        )

    # ------------------------------------------------------------------
    # 3. Pre-check: (firm_id, branch_no) uniqueness
    # ------------------------------------------------------------------
    existing_branch = await get_branch_by_firm_and_no(
        db, firm_id=fid, branch_no=data.branch_no,
    )
    if existing_branch is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Branch {data.branch_no} already exists "
                f"for '{firm.name}'."
            ),
        )

    # ------------------------------------------------------------------
    # 4. Prepare the model
    # ------------------------------------------------------------------
    slug_base = firm.slug or firm.name
    branch = Branch(
        firm_id=fid,
        branch_no=data.branch_no,
        address=data.address,
        phone_number=data.phone_number,
        slug=generate_slug(f"{slug_base}-{data.branch_no}"),
    )

    db.add(branch)

    try:
        await db.flush()
    except IntegrityError as exc:
        ...  # 409 as before
    except SQLAlchemyError as exc:
        ...  # 500 as before

    try:
        await db.commit()
    except Exception as exc:
        ...  # uncertainty contract as before

    try:
        await db.refresh(branch)
    except Exception:
        logger.exception(
            "Failed to refresh branch after create: firm_id=%s", fid,
        )

    # ------------------------------------------------------------------
    # 5. Log the acknowledgment, if this was the second+ branch
    # ------------------------------------------------------------------
    if existing_count >= 1:
        logger.info(
            "Owner user_id=%s acknowledged shared-login risk for "
            "firm_id=%s while creating branch #%s (branch_id=%s)",
            current_user.id, fid,
            existing_count + 1, branch.id,
        )

    logger.info(
        "Branch %s (slug=%s) created for firm_id=%s by user_id=%s "
        "(branch #%s)",
        branch.branch_no, branch.slug, fid, current_user.id,
        existing_count + 1,
    )

    return {
        "message": (
            f"Branch {branch.branch_no} created successfully for "
            f"'{firm.name}'."
        ),
        "branch": to_branch_read(branch, receipt_count=0),
            }





class BranchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_no: str = Field(..., min_length=1, max_length=50)
    address: str = Field(..., min_length=5, max_length=500)
    phone_number: str

    acknowledge_shared_login_risk: bool = Field(
        default=False,
        description=(
            "Required when creating a second or subsequent branch. "
            "Confirms the owner understands that any staff sharing "
            "their login will have access to all branches."
        ),
    )

    # validators unchanged











"""Receipt schemas."""

from datetime import date, datetime
from decimal import Decimal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from api.core.country import (
    Currency,
    PaymentStatus,
    SaleType,
)
from api.core.validators import (
    normalize_email,
    validate_customer_fullname,
    validate_international_phone,
)


# =============================================================================
# REQUEST — CREATE
# =============================================================================

class InitialPaymentInput(BaseModel):
    """
    The initial payment made at receipt creation.

    Every sale requires at least a deposit — an "immediate" sale
    requires the deposit to equal the full total.
    """
    model_config = ConfigDict(extra="forbid")

    amount_base: Decimal = Field(..., ge=0)
    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)


class ReceiptCreate(BaseModel):
    """
    Create a receipt.

    `firm_slug`, `branch_slug` come from the URL.
    `sale_currency` defaults to the firm's base currency.
    """
    model_config = ConfigDict(extra="forbid")

    # Customer
    customer_fullname: str
    customer_email: str | None = None
    customer_address: str = Field(..., min_length=5)
    customer_phone: str

    # Product
    product_name: str = Field(..., min_length=1, max_length=200)
    serial_number: str = Field(..., min_length=1, max_length=100)
    quantity: int = Field(..., gt=0)
    unit_price: Decimal = Field(..., gt=0)
    discount: Decimal = Field(default=Decimal("0.00"), ge=0)
    tax: Decimal = Field(default=Decimal("0.00"), ge=0)
    shipping: Decimal = Field(default=Decimal("0.00"), ge=0)

    # Sale
    sale_type: SaleType = SaleType.IMMEDIATE
    sale_currency: Currency | None = None
    sale_total: Decimal = Field(..., gt=0)
    daily_exchange_rate: Decimal | None = Field(None, gt=0)
    due_date: date | None = None

    # Initial payment
    initial_payment: InitialPaymentInput

    @field_validator("customer_fullname", mode="before")
    @classmethod
    def validate_fullname(cls, v: str) -> str:
        return validate_customer_fullname(v)

    @field_validator("customer_email", mode="before")
    @classmethod
    def validate_email(cls, v: str | None) -> str | None:
        return normalize_email(v)

    @field_validator("customer_phone", mode="before")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        result = validate_international_phone(v)
        if result is None:
            raise ValueError("Customer phone is required")
        return result

    @field_validator("customer_address", mode="before")
    @classmethod
    def validate_address(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Customer address cannot be empty")
        return v.strip()

    @field_validator("product_name", "serial_number", mode="before")
    @classmethod
    def validate_str_field(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Field cannot be empty")
        return v.strip()

    @model_validator(mode="after")
    def check_sale_type_requirements(self):
        if self.sale_type in (
            SaleType.CREDIT_SALE, SaleType.LAYAWAY,
        ) and self.due_date is None:
            raise ValueError(
                f"due_date is required for {self.sale_type.value}."
            )
        return self


class InstallmentCreate(BaseModel):
    """
    Record an installment against an existing receipt.
    """
    model_config = ConfigDict(extra="forbid")

    amount_base: Decimal = Field(..., gt=0)
    payment_method_id: int = Field(..., gt=0)
    payment_currency: Currency | None = None
    daily_exchange_rate: Decimal | None = Field(None, gt=0)


# =============================================================================
# READ
# =============================================================================

class ReceiptPaymentRead(BaseModel):
    """A single installment slip."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    payment_slip_number: str
    payment_method_id: int

    amount_base: Decimal
    payment_currency: Currency
    exchange_rate: Decimal
    amount_foreign: Decimal

    created_at: datetime

    @field_serializer(
        "amount_base", "exchange_rate", "amount_foreign",
    )
    def serialize_decimal(self, v: Decimal) -> str:
        return f"{v:.4f}"


class ReceiptRead(BaseModel):
    """
    Full receipt detail, including the installment ledger.
    """
    model_config = ConfigDict(from_attributes=True)

    id: int
    firm_id: int
    branch_id: int
    payment_method_id: int
    receipt_number: str
    slug: str | None = None

    customer_fullname: str
    customer_email: str | None = None
    customer_address: str
    customer_phone: str

    product_name: str
    serial_number: str
    quantity: int
    unit_price: Decimal
    discount: Decimal
    tax: Decimal
    shipping: Decimal
    subtotal: Decimal
    net_total: Decimal
    grand_total: Decimal

    sale_type: SaleType
    goods_delivered: bool
    status: PaymentStatus
    due_date: date | None = None

    sale_currency: Currency
    sale_total: Decimal
    sale_exchange_rate: Decimal

    base_currency: Currency
    base_total: Decimal
    amount_paid_base: Decimal
    balance_due: Decimal

    prepared_by: str
    created_at: datetime
    updated_at: datetime

    payments: list[ReceiptPaymentRead] = []

    # Denormalized context (populated by the builder)
    branch_no: str | None = None
    firm_name: str | None = None
    firm_logo_url: str | None = None
    payment_method_name: str | None = None

    @field_serializer(
        "unit_price", "discount", "tax", "shipping",
        "subtotal", "net_total", "grand_total",
        "sale_total", "sale_exchange_rate",
        "base_total", "amount_paid_base", "balance_due",
    )
    def serialize_decimal(self, v: Decimal) -> str:
        return f"{v:.2f}"


# =============================================================================
# LIST — compact views
# =============================================================================

class ReceiptListItemRead(BaseModel):
    """Compact row for a branch's receipt list."""
    model_config = ConfigDict(from_attributes=True)

    receipt_number: str
    created_at: datetime


class BranchReceiptListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    branch_id: int
    branch_no: str
    total: int
    receipts: list[ReceiptListItemRead]


class FirmReceiptListItemRead(BaseModel):
    """Compact row for a firm-wide list — adds branch_no."""
    receipt_number: str
    branch_no: str
    created_at: datetime


class FirmReceiptListRead(BaseModel):
    firm_id: int
    firm_name: str
    firm_slug: str | None = None
    total: int
    receipts: list[FirmReceiptListItemRead]


# =============================================================================
# RESPONSE ENVELOPES
# =============================================================================

class CreateReceiptResponse(BaseModel):
    message: str
    receipt: ReceiptRead


class AddInstallmentResponse(BaseModel):
    message: str
    receipt: ReceiptRead
    payment: ReceiptPaymentRead


class ReceiptCsvResponse(BaseModel):
    filename: str
    row_count: int











