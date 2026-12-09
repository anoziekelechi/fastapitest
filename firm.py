async def record_layaway_payment(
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
