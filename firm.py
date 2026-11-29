



class FirmUpdate(BaseModel):
    """
    Update a firm (registration_number, deals_on).

    Immutable (deliberately not exposed here):
        - name             (URLs and receipts key on it)
        - slug             (derived from name at creation)
        - country          (moving firms between countries is a
                            legal/audit event, not a PATCH)
        - base_currency    (derived from country)

    The logo is updated via the `firm_logo_key` file parameter on
    the route, not through this schema.
    """
    model_config = ConfigDict(extra="forbid")

    registration_number: str | None = Field(
        default=None, min_length=2, max_length=50,
    )
    deals_on: str | None = Field(None, min_length=10, max_length=2000)

    @field_validator("deals_on", mode="before")
    @classmethod
    def validate_deal_on_fields(
        cls, v: str | None, info: FieldValidationInfo,
    ) -> str | None:
        if v is None:
            return None
        raw_name = info.field_name or "field"
        display_name = raw_name.replace("_", " ").capitalize()
        return normalize_user_message(v, field_name=display_name)

    @model_validator(mode="after")
    def reject_explicit_nulls(self):
        for field in ("registration_number", "deals_on"):
            if (
                field in self.model_fields_set
                and getattr(self, field) is None
            ):
                raise ValueError(f"{field} cannot be null.")
        return self




async def update_firm(
    slug: str,
    data: FirmUpdate,
    db: AsyncSession,
    current_user: ReadUser,
    firm_logo_key: UploadFile | None = None,
) -> dict:
    """
    Update a firm (registration_number, deals_on, logo).

    Mutable:
        - registration_number   (unique; set-once in practice —
                                 cannot be cleared, can be corrected)
        - deals_on
        - firm_logo             (uploadable any time; replaces the
                                 existing logo if one is present)

    Immutable (deliberately not exposed):
        - name             (URLs and receipts key on it)
        - slug             (derived from name at creation)
        - country          (moving firms between countries is a
                            legal/audit event, not a PATCH)
        - base_currency    (derived from country)

    Logo flow:
        - Old key preserved before upload.
        - New key uploaded before touching the DB.
        - New key deleted on confirmed rollback if flush/commit fails.
        - New key preserved on uncertain commit for reconciliation.
        - Old key deleted only after a confirmed successful commit.

    Contracts:
        - Empty payload (no fields + no logo) rejected at the route.
        - No-op rejected.
        - flush → commit → refresh.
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

    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db=db, firm_id=fid, current_user=current_user,
    )

    # ==============================================================
    # 2. Reject completely empty update payload
    #
    # The route should have already rejected this — kept here as a
    # defensive net for callers that bypass the route (tests,
    # scripts, internal tools).
    # ==============================================================
    if all(
        v is None
        for v in (
            data.registration_number,
            data.deals_on,
            firm_logo_key,
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one field must be provided for update",
        )

    # ------------------------------------------------------------------
    # 3. Pre-check registration number uniqueness (before any side
    #    effects — no upload should happen for a request that will
    #    409 anyway)
    # ------------------------------------------------------------------
    if (
        data.registration_number is not None
        and data.registration_number != firm.registration_number
    ):
        existing_reg = await get_firm_by_registration_number(
            db, data.registration_number,
        )
        if (
            existing_reg is not None
            and firm_id_of(existing_reg) != fid
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Registration number "
                    f"'{data.registration_number}' is already "
                    f"registered."
                ),
            )

    # ------------------------------------------------------------------
    # 4. Preserve old logo key, upload new (if supplied)
    # ------------------------------------------------------------------
    old_logo_key = firm.firm_logo_key
    new_logo_key: str | None = None

    if firm_logo_key is not None:
        try:
            new_logo_key = await handle_file_update(
                file=firm_logo_key,
                current_key=None,   # upload fresh; old key is
                                    # deleted only after commit
                prefix=FIRM_LOGO,
                max_size=FIRM_LOGO_MAX_SIZE,
            )
            if not new_logo_key:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Failed to upload the firm logo.",
                )
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception(
                "Firm logo upload failed: firm_id=%s", fid,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to upload firm logo.",
            ) from exc

    # ==============================================================
    # 5. Update only fields that actually changed
    # ==============================================================
    updated_fields: list[str] = []

    # --- registration_number ---
    if (
        data.registration_number is not None
        and data.registration_number != firm.registration_number
    ):
        firm.registration_number = data.registration_number
        updated_fields.append("registration_number")

    # --- deals_on ---
    if data.deals_on is not None and data.deals_on != firm.deals_on:
        firm.deals_on = data.deals_on
        updated_fields.append("deals_on")

    # --- firm_logo ---
    if new_logo_key is not None and new_logo_key != firm.firm_logo_key:
        firm.firm_logo_key = new_logo_key
        updated_fields.append("firm_logo_key")

    # ==============================================================
    # 6. Reject no-op
    # ==============================================================
    if not updated_fields:
        # Clean up an uploaded-but-unused logo so we don't leak it.
        if new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up unused logo after no-op "
                    "update: firm_id=%s, logo_key=%s",
                    fid, new_logo_key,
                )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "No changes detected — all supplied values are "
                "identical to the current ones"
            ),
        )

    # ---------------------------------------------------------
    # 7. Flush
    # ---------------------------------------------------------
    try:
        await db.flush()

    except IntegrityError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after firm IntegrityError: firm_id=%s",
                fid,
            )

        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after IntegrityError: "
                    "firm_id=%s, logo_key=%s", fid, new_logo_key,
                )

        logger.warning(
            "Firm update violated a database integrity constraint: "
            "firm_id=%s, fields=%s, rollback_succeeded=%s",
            fid, ",".join(updated_fields), rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The registration number conflicts with an existing "
                "firm."
            ),
        ) from exc

    except SQLAlchemyError as exc:
        rollback_succeeded = False
        try:
            await db.rollback()
            rollback_succeeded = True
        except Exception:
            logger.exception(
                "Rollback failed after firm flush error: firm_id=%s", fid,
            )

        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after flush error: "
                    "firm_id=%s, logo_key=%s", fid, new_logo_key,
                )

        logger.exception(
            "Database error while flushing firm update: "
            "firm_id=%s, rollback_succeeded=%s",
            fid, rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to update firm. "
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
                "Rollback failed after unexpected flush error: firm_id=%s",
                fid,
            )

        if rollback_succeeded and new_logo_key is not None:
            try:
                delete_from_r2(new_logo_key)
            except Exception:
                logger.exception(
                    "Failed to clean up logo after unexpected error: "
                    "firm_id=%s, logo_key=%s", fid, new_logo_key,
                )

        logger.exception(
            "Unexpected error while flushing firm update: "
            "firm_id=%s, rollback_succeeded=%s",
            fid, rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while updating firm.",
        ) from exc

    # ---------------------------------------------------------
    # 8. Commit
    # ---------------------------------------------------------
    try:
        await db.commit()

    except Exception as exc:
        # Do not delete new_logo_key — commit outcome uncertain.
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: firm_id=%s",
                fid,
            )

        logger.exception(
            "Firm commit failed or has an uncertain outcome. "
            "Preserving replacement logo for reconciliation: "
            "firm_id=%s, new_logo_key=%s", fid, new_logo_key,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The firm update could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    # ---------------------------------------------------------
    # 9. Refresh (best-effort) + delete old logo after commit
    # ---------------------------------------------------------
    try:
        await db.refresh(firm)
    except Exception:
        logger.exception(
            "Failed to refresh firm after update: firm_id=%s", fid,
        )

    if (
        new_logo_key is not None
        and old_logo_key is not None
        and old_logo_key != new_logo_key
    ):
        try:
            delete_from_r2(old_logo_key)
        except Exception:
            logger.exception(
                "Firm updated, but the old logo could not be "
                "deleted: firm_id=%s, old_logo_key=%s",
                fid, old_logo_key,
            )

    # ---------------------------------------------------------
    # 10. Return via builder
    # ---------------------------------------------------------
    logger.info(
        "Firm updated successfully: firm_id=%s, fields=%s",
        fid, ",".join(updated_fields),
    )

    branch_count = await count_branches(db, fid)
    receipt_count = await count_receipts(db, fid)

    read = to_firm_detail(firm, branches=[], receipt_counts={})
    read.branch_count = branch_count
    read.receipt_count = receipt_count

    return {
        "message": f"Firm '{firm.name}' updated successfully",
        "firm": read,
        }





from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status

from api.deps import CurrentUser, DBDep
from api.firms.logics import update_firm
from api.firms.schemas import FirmUpdate, UpdateFirmResponse


@router.patch(
    "/{slug}",
    response_model=UpdateFirmResponse,
    summary="Update a firm (registration_number, deals_on, logo)",
)
async def update(
    slug: str,
    db: DBDep,
    current_user: CurrentUser,
    data: Annotated[FirmUpdate, Form()],
    firm_logo_key: Annotated[UploadFile | None, File()] = None,
):
    """
    Update a firm.

    Accepts any combination of:
        - registration_number
        - deals_on
        - firm_logo_key (file)

    At least one must be supplied. Sending an empty body or only
    a file with no fields is valid — an upload-only request is
    how a firm adds or replaces its logo.
    """
    # FastAPI parses Form fields into FirmUpdate. If neither a
    # field nor a file was supplied, reject before hitting the
    # service — clearer error, no DB round-trip.
    if not data.model_fields_set and firm_logo_key is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "At least one field or a firm_logo_key file must be "
                "provided."
            ),
        )

    return await update_firm(
        slug=slug,
        data=data,
        db=db,
        current_user=current_user,
        firm_logo_key=firm_logo_key,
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







