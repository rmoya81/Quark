# Billing rules

1. Prices are given as text with at most two decimals (`"19.99"`, `"5"`, `"0.3"`). Every
   calculation is done in whole cents; a price must be converted to cents exactly.
2. A line's net amount is its unit price times its quantity.
3. A discount code takes its percentage off each line's net amount. The discount is
   rounded half up to the cent (0.5 cent rounds up) and is applied **before** tax.
4. Tax is charged per line on the discounted net amount, at the rate of the line's category:
   `standard` 21 %, `reduced` 10 %, `super_reduced` 4 %. Tax is rounded half up to the cent.
5. The invoice total is the sum over its lines of discounted net amount plus tax.
6. An unknown discount code or category raises `BillingError`.
