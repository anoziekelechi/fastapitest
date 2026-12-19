Here is the exact visual layout showing how the output looks when rendered by your frontend from the JSON returned by your FastAPI endpoints—using Abc Firm (consolidating Branch 1 and Branch 2) with $0.00 closing stock (Tier 1 non-inventory subscription) and 12-month upfront shop rent ($1,200 paid in January = $100/month).

Part 1: General Ledger Output Layouts


1. Monthly View: Abc Firm — Ledger Report for Month Ending January 2026

(Returned by GET /ledger/1/monthly/January-2026 — posted at January 31, 2026 23:59)

Cash Account (Asset)


Date	Description	Debit (+)	Credit (-)	Balance
January 31, 2026 23:59
	Cash Sales	$2,000.00	—	$2,000.00
January 31, 2026 23:59
	Credit Sales Deposit	$500.00	—	$2,500.00
January 31, 2026 23:59
	Debt Received from Customers	$400.00	—	$2,900.00
January 31, 2026 23:59
	Layaway Collected	$800.00	—	$3,700.00
January 31, 2026 23:59
	Goods Purchase Paid	—	$2,000.00	$1,700.00
January 31, 2026 23:59
	Shop Rent Paid (12 Months Prepaid)	—	$1,200.00	$500.00
January 31, 2026 23:59
	Staff Salary Paid	—	$350.00	$150.00
January 31, 2026 23:59
	Gasoline Paid	—	$100.00	$50.00


Total Unpaid Debt — Trade Receivables (Asset)


Date	Description	Debit (+)	Credit (-)	Balance
January 31, 2026 23:59
	Credit Sales (Unpaid Debt Added)	$1,000.00	—	$1,000.00
January 31, 2026 23:59
	Debt Received from Customers	—	$400.00	$600.00


Allowance for Expected Credit Losses — IFRS 9 (Contra-Asset)


Date	Description	Debit (-)	Credit (+)	Balance
January 31, 2026 23:59
	Expected Credit Loss Provision (5% of $600.00 Unpaid Debt)	—	$30.00	$30.00


Prepaid Rent — Unexpired Months (Asset)


Date	Description	Debit (+)	Credit (-)	Balance
January 31, 2026 23:59
	Shop Rent Paid Upfront (12 Months)	$1,200.00	—	$1,200.00
January 31, 2026 23:59
	Shop Rent Used (January)	—	$100.00	$1,100.00


Layaway Deposits — Contract Liabilities (Liability)


Date	Description	Debit (-)	Credit (+)	Balance
January 31, 2026 23:59
	Layaway Collected	—	$800.00	$800.00
January 31, 2026 23:59
	Layaway Completed & Picked Up (Moved to Sales)	$600.00	—	$200.00


Sales Revenue (Income)


Date	Description	Debit (-)	Credit (+)	Balance
January 31, 2026 23:59
	Cash Sales	—	$2,000.00	$2,000.00
January 31, 2026 23:59
	Credit Sales	—	$1,500.00	$3,500.00
January 31, 2026 23:59
	Layaway Sales Completed	—	$600.00	$4,100.00


Itemised Expense Accounts (Profit & Loss Accounts)


Account Name	Date	Description	Debit (+)	Credit (-)	Balance
Goods Purchase / Cost of Sales
	January 31, 2026 23:59	Goods Purchase	$2,000.00	—	$2,000.00
Shop Rent
	January 31, 2026 23:59	Shop Rent (1/12 of $1,200)	$100.00	—	$100.00
Staff Salary
	January 31, 2026 23:59	Staff Salary	$350.00	—	$350.00
Gasoline
	January 31, 2026 23:59	Gasoline	$100.00	—	$100.00
Impairment Loss on Unpaid Debt
	January 31, 2026 23:59	Impairment Loss (5% ECL)	$30.00	—	$30.00


January 2026 Trial Balance Check (is_balanced: true)


Account Name	Debit ($)	Credit ($)
Cash Account
	$50.00	—
Total Unpaid Debt (Trade Receivables)
	$600.00	—
Allowance for Expected Credit Losses
	—	$30.00
Prepaid Rent (Unexpired Months)
	$1,100.00	—
Layaway Deposits (Contract Liabilities)
	—	$200.00
Sales Revenue
	—	$4,100.00
Goods Purchase / Cost of Sales
	$2,000.00	—
Shop Rent
	$100.00	—
Staff Salary
	$350.00	—
Gasoline
	$100.00	—
Impairment Loss on Unpaid Debt
	$30.00	—
Total
	$4,330.00	$4,330.00


2. Quarterly View: Abc Firm — Quarterly General Ledger for January-March 2026

(Returned by GET /ledger/1/quarterly/January-March-2026 — stacks January 31, February 28, and March 31 in each account)

Cash Account (Example Showing All 3 Month-End Cut-Offs)


Date	Description	Debit (+)	Credit (-)	Balance
January 31, 2026 23:59
	Cash Sales	$2,000.00	—	$2,000.00
January 31, 2026 23:59
	Credit Sales Deposit	$500.00	—	$2,500.00
January 31, 2026 23:59
	Debt Received from Customers	$400.00	—	$2,900.00
January 31, 2026 23:59
	Layaway Collected	$800.00	—	$3,700.00
January 31, 2026 23:59
	Goods Purchase Paid	—	$2,000.00	$1,700.00
January 31, 2026 23:59
	Shop Rent Paid (12 Months Prepaid)	—	$1,200.00	$500.00
January 31, 2026 23:59
	Staff Salary Paid	—	$350.00	$150.00
January 31, 2026 23:59
	Gasoline Paid	—	$100.00	$50.00
February 28, 2026 23:59
	Cash Sales	$2,200.00	—	$2,250.00
February 28, 2026 23:59
	Credit Sales Deposit	$600.00	—	$2,850.00
February 28, 2026 23:59
	Debt Received from Customers	$500.00	—	$3,350.00
February 28, 2026 23:59
	Layaway Collected	$900.00	—	$4,250.00
February 28, 2026 23:59
	Goods Purchase Paid	—	$2,300.00	$1,950.00
February 28, 2026 23:59
	Staff Salary Paid	—	$350.00	$1,600.00
February 28, 2026 23:59
	Gasoline Paid	—	$120.00	$1,480.00
March 31, 2026 23:59
	Cash Sales	$2,500.00	—	$3,980.00
March 31, 2026 23:59
	Credit Sales Deposit	$500.00	—	$4,480.00
March 31, 2026 23:59
	Debt Received from Customers	$800.00	—	$5,280.00
March 31, 2026 23:59
	Layaway Collected	$1,000.00	—	$6,280.00
March 31, 2026 23:59
	Goods Purchase Paid	—	$2,500.00	$3,780.00
March 31, 2026 23:59
	Staff Salary Paid	—	$400.00	$3,380.00
March 31, 2026 23:59
	Gasoline Paid	—	$110.00	$3,270.00


Shop Rent Account (Showing Monthly Amortization Across Q1)


Date	Description	Debit (+)	Credit (-)	Balance
January 31, 2026 23:59
	Shop Rent	$100.00	—	$100.00
February 28, 2026 23:59
	Shop Rent	$100.00	—	$200.00
March 31, 2026 23:59
	Shop Rent	$100.00	—	$300.00


3. Yearly View: Abc Firm — Yearly General Ledger for 2026 (Ending December 31, 2026)

(Returned by GET /ledger/1/yearly/2026 — displays all 12 month-end cut-offs sequentially from January 31, 2026 23:59 through December 31, 2026 23:59)
• January 31, 2026 23:59 → Itemised Cash Sales, Credit Deposits, Debt Received, Layaway Collected, Goods Purchase, Rent, Salary, Gasoline...
• February 28, 2026 23:59 → Itemised entries...
• March 31, 2026 23:59 → Itemised entries...
• ... (April 30 through November 30) ...
• December 31, 2026 23:59 → Itemised entries + Final Year-End Trial Balance (Total Debits == Total Credits).

Part 2: Financial Statements Output Layouts

(Returned by GET /statements/1/monthly/January-2026, GET /statements/1/quarterly/January-March-2026, and GET /statements/1/yearly/2026)

1. Monthly Financial Statements: Abc Firm — Monthly Financial Statements for January 2026


A. Statement of Profit or Loss (For the Period Ended January 31, 2026)


Line Item	Amount ($)
Revenue
	Cash Sales
	$2,000.00
Credit Sales
	$1,500.00
Layaway Sales Completed
	$600.00
Total Revenue
	$4,100.00
Cost of Sales (Direct Purchases Proxy — Closing Stock $0.00)
	Opening Stock
	$0.00
Goods Purchase
	$2,000.00
Less: Closing Stock
	($0.00)
Total Cost of Sales
	($2,000.00)
Gross Profit (51.22% Margin)
	$2,100.00
Operating Expenses
	Staff Salary
	($350.00)
Shop Rent (1/12 of $1,200 prepaid)
	($100.00)
Gasoline
	($100.00)
Impairment Loss on Trade Receivables (5% ECL)
	($30.00)
Total Operating Expenses
	($580.00)
Net Profit for January 2026
	$1,520.00


B. Statement of Financial Position / Balance Sheet (As at January 31, 2026)


Line Item	Amount ($)
ASSETS (Current Assets)
	Inventory (Closing Stock)
	$0.00
Total Unpaid Debt (Gross Trade Receivables)
	$600.00
Less: Expected Credit Loss Allowance (5%)
	($30.00)
Net Trade Receivables
	$570.00
Prepaid Rent (11 Months Unexpired)
	$1,100.00
Cash and Cash Equivalents
	$50.00
Total Assets
	$1,720.00
EQUITY & LIABILITIES
	Equity:
	Retained Earnings Brought Forward
	$0.00
Current Period Net Profit
	$1,520.00
Total Equity
	$1,520.00
Current Liabilities:
	Layaway Deposits Held
	$200.00
Trade Payables (Supplier Credit)
	$0.00
Total Liabilities
	$200.00
Total Equity and Liabilities (is_balanced: true)
	$1,720.00


C. Statement of Cash Flows — IAS 7 (For the Period Ended January 31, 2026)


Cash Flow Activity	Amount ($)
Operating Activities
	Net Profit
	$1,520.00
Add: Non-Cash Impairment Loss (ECL)
	$30.00
Increase in Unpaid Debt ($0 -> $600)
	($600.00)
Increase in Prepaid Rent ($0 -> $1,100)
	($1,100.00)
Increase in Layaway Deposits Held ($0 -> $200)
	$200.00
Net Cash from Operating Activities
	$50.00
Investing Activities
	$0.00
Financing Activities
	$0.00
Net Increase in Cash
	$50.00
Opening Cash Balance (January 1, 2026)
	$0.00
Closing Cash Balance (January 31, 2026)
	$50.00


2. Quarterly & Yearly Financial Statements Layout

When the user selects Quarterly (January-March 2026) or Yearly (2026 ending December 31, 2026), the exact same 3 statements render with aggregated period totals:
• Quarterly (January-March 2026):
	• Profit & Loss: Sums all revenue, Goods Purchase, and 3 months of amortized rent ($300.00), salaries, and fuel across January, February, and March.
	• Balance Sheet (As at March 31, 2026): Shows exact ending Cash ($3,270.00), remaining Prepaid Rent (9 months × $100 = $900.00), ending Unpaid Debt, ending Layaway Deposits, and cumulative Retained Earnings.
	• Cash Flow Statement (For the Period Ended March 31, 2026): Reconciles Q1 Net Profit to March 31 Cash ($3,270.00).
• Yearly Final Accounts (Year Ending December 31, 2026):
	• Profit & Loss: Full 12-month revenue, Goods Purchase, full $1,200.00 Shop Rent expensed across all 12 months, and full-year Net Profit.
	• Balance Sheet (As at December 31, 2026): Shows Prepaid Rent = $0.00 (all 12 months used up by December 31), ending Cash, ending Unpaid Debt, and total Retained Earnings.
	• Cash Flow Statement (For the Year Ended December 31, 2026): Reconciles full-year Net Profit to December 31 Cash balance.


