-- Data-quality score per source per run (Task 24, requirement 3.4, ADR 0017).
--
--   EXEC audit.usp_score_run @run_id, @threshold, @sources_below OUTPUT;
--
-- "A data-quality score per source per run is stored and shown in the report" (brief 3.4); "alert a low
-- data-quality score" (brief, Should). Call it after audit.usp_reconcile_run (sql/silver/220): the score is
-- made from the run's reconciliation counts, so the two can never disagree. @threshold is
-- DQ_SCORE_ALERT_THRESHOLD from the settings (default 0.95), stored with the score, so a later change of the
-- setting does not change what an earlier run was judged against.
--
-- The score is the share of the rows received that are fit to use:
--   score = (rows_checked - rows_rejected - 0.5 * rows_warned) / rows_checked,   rounded to 4 decimals
--   - a rejected row counts 0: it is not loaded;
--   - a warned row counts 0.5: it is loaded, but with a gap (missing city);
--   - duplicates removed do not lower it: most are full snapshots sent again by design (stores, products);
--   - rows_checked = rows received minus rows waiting: rows whose silver load was skipped or failed in
--     the run (failure containment, Task 38) are not judged yet; the next run scores them;
--   - a source with no rows: 0 if a file of it was rejected whole (nothing usable arrived), else no score
--     (only a re-sent file was skipped, or only late returns of an earlier run were loaded).
-- Calling it again replaces the run's scores.
CREATE OR ALTER PROCEDURE audit.usp_score_run
    @run_id        int,
    @threshold     decimal(5,4),
    @sources_below int = NULL OUTPUT                 -- sources scoring below the threshold (they alert)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @message nvarchar(200);
    IF NOT EXISTS (SELECT 1 FROM audit.etl_run WHERE run_id = @run_id)
    BEGIN
        SET @message = CONCAT(N'usp_score_run: run ', @run_id, N' does not exist.');
        THROW 50051, @message, 1;
    END;
    IF @threshold IS NULL OR @threshold NOT BETWEEN 0 AND 1
    BEGIN
        SET @message = CONCAT(N'usp_score_run: the threshold must be between 0 and 1, not ', @threshold, N'.');
        THROW 50052, @message, 1;
    END;

    BEGIN TRANSACTION;

    DELETE audit.dq_score WHERE run_id = @run_id;

    INSERT audit.dq_score (run_id, source_name, rows_checked, rows_rejected, rows_warned, files_rejected, score,
                           threshold)
    SELECT r.run_id, r.source_name, c.rows_checked, r.rows_rejected, r.rows_warned, r.files_rejected,
           CASE WHEN c.rows_checked = 0 THEN 0
                ELSE CAST(ROUND((c.rows_checked - r.rows_rejected - 0.5 * r.rows_warned)
                                / CAST(c.rows_checked AS decimal(18,4)), 4) AS decimal(5,4))
           END,
           @threshold
    FROM audit.reconciliation AS r
    CROSS APPLY (SELECT r.rows_received - r.rows_waiting AS rows_checked) AS c
    WHERE r.run_id = @run_id
      AND (c.rows_checked > 0 OR r.files_rejected > 0);

    SELECT @sources_below = COUNT(*)
    FROM audit.dq_score
    WHERE run_id = @run_id AND is_below_threshold = 1;

    COMMIT TRANSACTION;
END;
GO
