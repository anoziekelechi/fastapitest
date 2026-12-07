async def delete_branch(
    firm_slug: str,
    branch_slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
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
    branch_no = branch.branch_no

    # Snapshot the cascade count BEFORE the delete — once receipts are
    # cascaded away, we can't count them.
    receipts_deleted = await count_receipts_for_branch(db, bid)

    try:
        await db.delete(branch)
        await db.flush()

    except IntegrityError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after branch IntegrityError: "
                "branch_id=%s", bid,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Branch {branch_no} cannot be deleted because a "
                f"linked record outside the branch's own data is "
                f"referencing it."
            ),
        ) from exc

    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after branch delete flush error: "
                "branch_id=%s", bid,
            )
        logger.exception(
            "Database error while flushing branch delete: "
            "branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to delete branch. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc

    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after unexpected branch delete error: "
                "branch_id=%s", bid,
            )
        logger.exception(
            "Unexpected error while deleting branch: branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while deleting branch.",
        ) from exc

    try:
        await db.commit()
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback attempt failed after commit error: "
                "branch_id=%s", bid,
            )
        logger.exception(
            "Branch delete commit failed or has an uncertain outcome: "
            "branch_id=%s", bid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The branch deletion could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    logger.info(
        "Branch %s (firm '%s') deleted by user_id=%s — cascaded: "
        "receipts=%s",
        branch_no, firm.name, current_user.id, receipts_deleted,
    )

    return {
        "message": (
            f"Branch {branch_no} and all its data were deleted. "
            f"{receipts_deleted} "
            f"{'receipt' if receipts_deleted == 1 else 'receipts'} "
            f"were removed."
        ),
        "branch_no": branch_no,
        "receipts_deleted": receipts_deleted,
    }







async def delete_firm(
    slug: str,
    db: AsyncSession,
    current_user: ReadUser,
) -> dict:
    """
    Delete a firm and everything under it.

    - Branches: CASCADE (DB-level).
    - Receipts: CASCADE (DB-level), including their payments and items.
    - Logo: deleted from R2 after confirmed commit.

    The caller is expected to have called `GET /firms/{slug}/deletion-summary`
    first and shown the user a warning + CSV download option. This
    endpoint does not refuse the delete — it trusts the user has
    made an informed decision.
    """
    guard_user_state(current_user)

    firm = await get_firm_by_slug(db, slug)
    if firm is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Firm '{slug}' not found",
        )
    fid = firm_id_of(firm)
    firm = await require_firm_access(
        db, firm_id=fid, current_user=current_user,
    )

    firm_name = firm.name
    logo_key = firm.firm_logo_key

    # Snapshot counts for the response report
    branches_deleted = await count_branches(db, fid)
    receipts_deleted = await count_receipts(db, fid)

    # ------------------------------------------------------------------
    # Stage delete + flush
    #
    # With CASCADE now in place, this succeeds regardless of how many
    # branches / receipts exist. IntegrityError can still fire if some
    # *other* table holds a RESTRICT FK to firms (none do today, but
    # defensive).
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
            "Firm delete blocked by a RESTRICT FK: firm_id=%s, "
            "rollback_succeeded=%s",
            fid, rollback_succeeded,
        )

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Firm '{firm_name}' cannot be deleted because a "
                f"linked record outside the firm's own data is "
                f"referencing it."
            ),
        ) from exc
    except SQLAlchemyError as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after firm delete flush error: "
                "firm_id=%s", fid,
            )
        logger.exception(
            "Database error while flushing firm delete: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Failed to delete firm. "
                "Check its state if the database could not be recovered."
            ),
        ) from exc
    except Exception as exc:
        try:
            await db.rollback()
        except Exception:
            logger.exception(
                "Rollback failed after unexpected firm delete error: "
                "firm_id=%s", fid,
            )
        logger.exception(
            "Unexpected error while deleting firm: firm_id=%s", fid,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while deleting firm.",
        ) from exc

    # ------------------------------------------------------------------
    # Commit
    # ------------------------------------------------------------------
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
            "Firm delete commit failed or has an uncertain outcome. "
            "Preserving logo key for reconciliation: firm_id=%s, "
            "logo_key=%s", fid, logo_key,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "The firm deletion could not be confirmed. "
                "Check its current state before retrying."
            ),
        ) from exc

    # ------------------------------------------------------------------
    # Post-commit cleanup
    # ------------------------------------------------------------------
    if logo_key is not None:
        try:
            delete_from_r2(logo_key)
        except Exception:
            logger.exception(
                "Firm deleted, but its logo could not be removed: "
                "firm_id=%s, logo_key=%s", fid, logo_key,
            )

    logger.info(
        "Firm '%s' (id=%s) deleted by user_id=%s — cascaded: "
        "branches=%s, receipts=%s",
        firm_name, fid, current_user.id,
        branches_deleted, receipts_deleted,
    )

    return {
        "message": (
            f"Firm '{firm_name}' and all its data were deleted. "
            f"{branches_deleted} "
            f"{'branch' if branches_deleted == 1 else 'branches'} and "
            f"{receipts_deleted} "
            f"{'receipt' if receipts_deleted == 1 else 'receipts'} "
            f"were removed."
        ),
        "receipts_deleted": receipts_deleted,
        "branches_deleted": branches_deleted,
    }






















