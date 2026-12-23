# api/models/receipts.py

class Receipt(SQLModel, table=True):
    ...
    goods_delivered: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default="1"),
    )
    delivered_at: datetime | None = Field(
        default=None,
        sa_column=Column(nullable=True, index=True),
    )
    ...




# api/receipts/logics.py — create_receipt

receipt = Receipt(
    ...
    sale_type=data.sale_type,
    goods_delivered=goods_delivered,
    delivered_at=_utcnow() if goods_delivered else None,   # <-- NEW
    status=initial_status,
    ...
)



# api/receipts/logics.py — _apply_payment

def _apply_payment(
    *,
    receipt: Receipt,
    amount_base: Decimal,
    payment_currency: Currency,
    exchange_rate: Decimal | None,
    payment_method: FirmPaymentMethod,
) -> ReceiptPayment:
    ...
    # Update running totals
    receipt.amount_paid_base = money(receipt.amount_paid_base + amount_base)
    receipt.balance_due = money(receipt.base_total - receipt.amount_paid_base)
    receipt.status = (
        PaymentStatus.PAID
        if receipt.balance_due == Decimal("0.00")
        else PaymentStatus.PARTIAL
    )

    # Layaway release: goods delivered when balance hits zero
    if (
        receipt.sale_type == SaleType.LAYAWAY
        and receipt.balance_due == Decimal("0.00")
        and not receipt.goods_delivered
    ):
        receipt.goods_delivered = True
        receipt.delivered_at = _utcnow()   # <-- NEW — exact release timestamp

    return payment



# api/receipts/logics.py — create_quick_sale

receipt = Receipt(
    ...
    sale_type=SaleType.IMMEDIATE,
    goods_delivered=True,
    delivered_at=_utcnow(),          # <-- NEW
    status=PaymentStatus.PAID,
    ...
)



#in create_receipt after _apply_payment 

payment = _apply_payment(
    receipt=receipt,
    amount_base=deposit,
    payment_currency=payment_currency,
    exchange_rate=payment_rate,
    payment_method=payment_method,
)
payment.created_at = receipt.created_at    # <-- exact match
db.add(payment)


