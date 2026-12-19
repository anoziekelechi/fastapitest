
# api/models/receipts.py

delivered_at: datetime | None = Field(
    default=None,
    sa_column=Column(nullable=True, index=True),
)



#in apply_payment do this
if (
    receipt.sale_type == SaleType.LAYAWAY
    and receipt.balance_due == Decimal("0.00")
    and not receipt.goods_delivered
):
    receipt.goods_delivered = True
    receipt.delivered_at = _utcnow()



For credit sales, set delivered_at = now at 
creation alongside goods_delivered=True. 
Then every "when was this delivered?" query
becomes exact:


#you also suggested 
8.2 The "initial credit deposit" detection

Current: ReceiptPayment.created_at == Receipt.created_at. Fragile — a microsecond difference between the two rows would drop the deposit from the "deposit" bucket.

Better: for credit sales, the first ReceiptPayment by created_at is the initial deposit. Use a subquery:

```sql
SELECT SUM(amount_base)
FROM receipt_payments rp
WHERE rp.receipt_id IN (
    SELECT r.id FROM receipts r
    WHERE r.firm_id = :firm_id
      AND r.sale_type = 'CREDIT_SALE'
      AND r.created_at BETWEEN :m_start AND :m_end
)
AND rp.created_at = (
    SELECT MIN(rp2.created_at)
    FROM receipt_payments rp2
    WHERE rp2.receipt_id = rp.receipt_id
)
