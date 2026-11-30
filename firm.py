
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







