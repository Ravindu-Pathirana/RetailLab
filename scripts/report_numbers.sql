/* The report's figures, worked out again from the cleaned source rows (requirement 7.2, Task 51).

   Net sales, order count and average order value for the company, per year, per month, and per month, region and
   store. Run it in SSMS on RetailDW and compare with the report; scripts\check_report.py does it for every figure.

   On purpose it reads silver, not the gold tables and views behind the report: a sale that is lost, doubled or put
   in the wrong month or store on the way to gold would otherwise be wrong on both sides and look right.
   The formulas are the brief's metric definitions, written out here once more:
   - net sales of a line = quantity x unit price x (1 - discount), rounded to the cent, half away from zero
   - order count = distinct order_id; average order value = net sales / order count */
WITH line AS (
    SELECT YEAR(s.order_date)                                                         AS sales_year,
           YEAR(s.order_date) * 100 + MONTH(s.order_date)                             AS sales_month,
           p.region, s.store_code, s.order_id,
           CAST(ROUND(s.quantity * s.unit_price * (1 - s.discount_pct), 2) AS decimal(12,2)) AS net_sales
    FROM silver.sales_line AS s
    LEFT JOIN silver.store AS p ON p.store_code = s.store_code
)
SELECT sales_year, sales_month, region, store_code,
       SUM(net_sales)                                                                 AS net_sales,
       COUNT(DISTINCT order_id)                                                       AS order_count,
       CAST(SUM(net_sales) / COUNT(DISTINCT order_id) AS decimal(12,4))               AS average_order_value
FROM line
GROUP BY GROUPING SETS ((), (sales_year), (sales_month), (sales_month, region, store_code))
HAVING COUNT(*) > 0   -- no sales at all: no rows, instead of a total of nothing
ORDER BY sales_year, sales_month, region, store_code;
