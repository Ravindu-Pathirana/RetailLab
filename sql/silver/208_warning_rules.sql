-- Warning rules (Task 20, ADR 0013): rows that DO load into silver, but are flagged.
--
--   audit.dq_rule                    the same catalogue as the reject rules, with severity 'WARN'
--   silver.fn_warn_<bronze table>(@file_id)
--                                    one row per warning a bronze row raises:
--                                    (file_id, source_row_num, rule_code, column_name, bad_value)
--
-- Brief 3.1: "missing city flagged as a warning"; reconciliation: "rows loaded with a warning count as
-- loaded". A warning never stops a row. It is reported so the data owner can complete the value, and it
-- counts in the DQ score (Task 24) as a row that loaded with a problem (audit.dq_score.rows_warned).
--
-- A warning is only reported for a row that loads, so every function leaves out the rows that break a
-- reject rule (207): a rejected row's rejects already say why it is not in silver, and "warned" then always
-- means "loaded, but flagged". Like the reject rules, the functions read silver as it is when they run, so
-- the load (Task 22) asks for a file's rejects and warnings before it writes that file to silver.
--
-- Only values whose absence does not make the row wrong are warnings: an address detail and the reason of a
-- return. Everything a fact or a join needs (keys, dates, quantities, prices, codes) is a reject (207).

MERGE audit.dq_rule AS target
USING (VALUES
    ('STORE_CITY_MISSING',    'store_master',  'city',         'WARN', N'Store city is empty; the store is loaded without a city'),
    ('CUSTOMER_CITY_MISSING', 'crm_customers', 'address_city', 'WARN', N'Customer city is empty; the customer is loaded without a city'),
    ('RETURN_REASON_MISSING', 'returns',       'reason',       'WARN', N'Return reason is empty; the return is loaded without a reason')
) AS source (rule_code, source_name, column_name, severity, description)
ON target.rule_code = source.rule_code
WHEN MATCHED AND (target.source_name <> source.source_name OR target.column_name <> source.column_name
                  OR target.severity <> source.severity
                  OR target.description COLLATE Latin1_General_100_BIN2 <> source.description)
    THEN UPDATE SET source_name = source.source_name, column_name = source.column_name,
                    severity = source.severity, description = source.description
WHEN NOT MATCHED BY TARGET
    THEN INSERT (rule_code, source_name, column_name, severity, description)
         VALUES (source.rule_code, source.source_name, source.column_name, source.severity, source.description);
-- STORE_CITY_MISSING was a REJECT rule in Task 19: the MERGE turns it into a warning in an existing database.
GO

-- A store without a city still loads: rejecting it would turn every sale of that store into an orphan.
CREATE OR ALTER FUNCTION silver.fn_warn_store_master (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_store_master AS v
    JOIN bronze.store_master AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY (VALUES
        ('STORE_CITY_MISSING', 'city', b.city, IIF(v.city IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1
      AND NOT EXISTS (SELECT 1 FROM silver.fn_reject_store_master(@file_id) AS x
                      WHERE x.source_row_num = v.source_row_num);
GO

-- 61 customers in the provided data have "city": null.
CREATE OR ALTER FUNCTION silver.fn_warn_crm_customer (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_crm_customer AS v
    JOIN bronze.crm_customer AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY (VALUES
        ('CUSTOMER_CITY_MISSING', 'address_city', b.address_city, IIF(v.city IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1
      AND NOT EXISTS (SELECT 1 FROM silver.fn_reject_crm_customer(@file_id) AS x
                      WHERE x.source_row_num = v.source_row_num);
GO

-- 7 returns in the provided data have "reason": null. A reason that is given but unknown is a reject
-- (RETURN_REASON_UNKNOWN, 207); an empty one is only a warning.
CREATE OR ALTER FUNCTION silver.fn_warn_returns (@file_id int)
RETURNS TABLE
AS
RETURN
    SELECT v.file_id, v.source_row_num, r.rule_code, r.column_name, r.bad_value
    FROM silver.v_clean_returns AS v
    JOIN bronze.returns AS b ON b.file_id = v.file_id AND b.source_row_num = v.source_row_num
    CROSS APPLY silver.fn_clean_text(b.reason) AS reason_raw
    CROSS APPLY (VALUES
        ('RETURN_REASON_MISSING', 'reason', b.reason, IIF(reason_raw.value IS NULL, 1, 0))
    ) AS r (rule_code, column_name, bad_value, broken)
    WHERE v.file_id = @file_id AND r.broken = 1
      AND NOT EXISTS (SELECT 1 FROM silver.fn_reject_returns(@file_id) AS x
                      WHERE x.source_row_num = v.source_row_num);
GO
