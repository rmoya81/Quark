# Reconciliation rules

We receive bank statements as CSV files and match each payment to one of our open invoices.

## Statements

Each line is `date,description,amount,currency` (no header). Amounts use a `.` decimal point
and have at most two decimals.

| Bank | Date format | Example |
|---|---|---|
| ACME | day/month/year, `DD/MM/YYYY` | `05/03/2027` is 5 March 2027 |
| BETA | ISO, `YYYY-MM-DD` | `2027-03-05` |

## Converting to euros

Every amount is converted to EUR with the rate table (EUR per unit of the currency; EUR itself
is 1). The conversion is exact decimal arithmetic, and the result is rounded to cents with
halves rounded up (away from zero): 33.30 USD at 1.15 is 38.295, which becomes 38.30 EUR.
An unknown currency is an error (`ReconError`).

## Matching

Payments are taken in statement order. For each payment:

1. If its description contains an invoice reference, `INV-` followed by digits (case does not
   matter: `inv-1002` is invoice `INV-1002`), it matches that invoice if the invoice is still
   open and the payment's EUR amount differs from the invoice amount by at most 0.01 EUR
   (0.01 itself counts as a match).
2. If the description has no reference, it matches the open invoice whose amount is exactly the
   payment's EUR amount; if several are, the one due first, and on equal due dates the lowest
   invoice number.
3. A matched invoice is closed: it can't be matched by any later payment.
4. A payment that matches nothing is reported as unmatched.

## Report

`report.summarize()` gives the total received (sum of every payment's EUR amount, matched or
not), the number of matched payments, and the unmatched payments in statement order.
