
#single layway endpoints routes
@router.get(
    "/firms/{firm_slug}/layaways/{receipt_no}",
    response_model=LayawayRead,
    summary="Get a layaway's full detail by receipt number",
)
async def layaway_detail(
    firm_slug: str,
    receipt_no: str,
    db: DBDep,
    current_user: CurrentUser,
):
    return await read_single_layaway(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        db=db,
        current_user=current_user,
    )


#updated record layway payment routes

@router.post(
    "/firms/{firm_slug}/layaways/{receipt_no}/pay",
    response_model=RecordLayawayPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a layaway payment by receipt number",
)
async def pay_layaway(
    firm_slug: str,
    receipt_no: str,
    data: InstallmentCreate,
    db: DBDep,
    current_user: CurrentUser,
):
    return await record_layaway_payment(
        firm_slug=firm_slug,
        receipt_no=receipt_no,
        data=data,
        db=db,
        current_user=current_user,
    )



#Read all layway

@router.get(
    "/firms/{firm_slug}/layaways",
    response_model=LayawayListRead,
    summary="List layaways for a firm (operational view)",
)
async def list_layaways(
    firm_slug: str,
    db: DBDep,
    current_user: CurrentUser,
    status_filter: Literal["open", "closed", "all"] = Query(
        default="open",
        alias="status",
        description=(
            "open   — only layaways with a remaining balance\n"
            "closed — only fully-paid layaways awaiting/pre-completed release\n"
            "all    — both"
        ),
    ),
    branch_slug: str | None = Query(
        default=None,
        description="Narrow to one branch",
    ),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    return await read_all_layaways(
        firm_slug=firm_slug,
        db=db,
        current_user=current_user,
        status_filter=status_filter,
        branch_slug=branch_slug,
        skip=skip,
        limit=limit,
    )


