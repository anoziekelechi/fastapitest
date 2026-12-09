from api.core.services import RECEIPT_SERVICE_CODE
from api.subscriptions.logics.access import assert_firm_has_active_service

# In create_receipt:
async def create_receipt(...):
    ...
    firm = await require_firm_access(db, firm_id=fid, current_user=current_user)
    guard_firm_state(firm)

    subscription = await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )

    # ... rest of create_receipt

# In create_quick_sale:
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )

# In _record_balance_payment:
    await assert_firm_has_active_service(
        db, firm_id=fid, service_code=RECEIPT_SERVICE_CODE,
    )





