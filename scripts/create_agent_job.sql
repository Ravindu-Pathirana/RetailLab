/*
  SQL Server Agent job "BrightMart daily pipeline" (Task 36, brief 5.1, ADR 0031).

  "A SQL Server Agent job runs the whole pipeline at 06:15, and the warehouse tables the report reads are
  loaded by 07:00."

  What the job does
    Every day at 06:15 one CmdExec step runs
        powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File <repo>\scripts\run_pipeline.ps1
    which runs  python -m brightmart run --as-of <yesterday> --catch-up --trigger AGENT : first every
    earlier date still waiting in Landing (a morning the laptop was off), then yesterday, each through
    bronze, silver, gold and the checks. A daily run takes about a second, Day 0 about 30 s.
    Exit code 0 = step succeeded; anything else = step failed (1 run failed, 2 settings, 3 another run held
    the lock). A failed step is retried once after 10 minutes (a manual run that held the lock, SQL Server
    restarting); a retry is a new run, so it also takes any file that failed and stayed in Landing. The
    retry still ends well before 07:00. A failure that remains is written to the Windows event log and
    shows in the job history; the e-mail alert comes from the pipeline itself (M4).
    The step's output (the pipeline's log lines) is kept in msdb for the last run:
        EXEC msdb.dbo.sp_help_jobsteplog @job_name = N'BrightMart daily pipeline';

  Who runs it
    Owner sa: Agent cannot look up the Azure AD login of the laptop's user (error 15404). The step runs
    as the Agent service account NT Service\SQLSERVERAGENT, which can run the venv's python, read .env,
    write in DATA_ROOT and is sysadmin on the instance (checked 2026-12-11 and 2026-12-24).

  How to install (re-runnable: the job is dropped and created again, so this file is the only definition;
  changes made in SSMS are lost, and so is the job's history in msdb; the runs stay in audit.etl_run):
        sqlcmd -S localhost -E -C -I -d msdb -i scripts\create_agent_job.sql
  Try it now:   EXEC msdb.dbo.sp_start_job @job_name = N'BrightMart daily pipeline';
  Switch off:   EXEC msdb.dbo.sp_update_job @job_name = N'BrightMart daily pipeline', @enabled = 0;
  Remove:       EXEC msdb.dbo.sp_delete_job @job_name = N'BrightMart daily pipeline';

  One batch on purpose (no GO): the e2e test (tests/e2e/test_agent_job.py) runs this same file with its own
  values for the settings below, and the unit test (tests/unit/test_agent_job.py) reads them.
*/
SET NOCOUNT ON;
SET XACT_ABORT ON;

-- Settings ----------------------------------------------------------------------------------------------
DECLARE @job_name       sysname        = N'BrightMart daily pipeline';
DECLARE @repo           nvarchar(260)  = N'C:\RetailLab';   -- folder that holds scripts\ and .venv\
DECLARE @script_args    nvarchar(1000) = N'';               -- extra run_pipeline.ps1 arguments, e.g. -AsOf
DECLARE @start_time     int            = 61500;             -- HHMMSS, server time: 06:15:00
DECLARE @retry_attempts int            = 1;
DECLARE @retry_minutes  int            = 10;
DECLARE @enabled        tinyint        = 1;
---------------------------------------------------------------------------------------------------------

IF @start_time NOT BETWEEN 0 AND 235959 OR @start_time % 100 > 59 OR @start_time / 100 % 100 > 59
    THROW 50201, 'create_agent_job: @start_time must be HHMMSS, e.g. 61500 for 06:15.', 1;

DECLARE @command nvarchar(2000) =
    N'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + @repo
    + N'\scripts\run_pipeline.ps1"' + IIF(@script_args = N'', N'', N' ' + @script_args);
DECLARE @schedule_name sysname = @job_name + N' - daily';
DECLARE @description nvarchar(512) =
    N'Runs the BrightMart pipeline for yesterday (and any earlier day still in Landing): bronze, silver, gold, '
    + N'checks. Created by scripts\create_agent_job.sql; edit that file, not this job. Runs: audit.etl_run.';
DECLARE @job_id uniqueidentifier;

BEGIN TRANSACTION;

IF NOT EXISTS (SELECT 1 FROM msdb.dbo.syscategories WHERE name = N'BrightMart' AND category_class = 1)
    EXEC msdb.dbo.sp_add_category @class = N'JOB', @type = N'LOCAL', @name = N'BrightMart';

IF EXISTS (SELECT 1 FROM msdb.dbo.sysjobs WHERE name = @job_name)
    EXEC msdb.dbo.sp_delete_job @job_name = @job_name, @delete_unused_schedule = 1;

EXEC msdb.dbo.sp_add_job
    @job_name              = @job_name,
    @enabled               = @enabled,
    @description           = @description,
    @category_name         = N'BrightMart',
    @owner_login_name      = N'sa',
    @notify_level_eventlog = 2,            -- write a failure to the Windows event log
    @job_id                = @job_id OUTPUT;

EXEC msdb.dbo.sp_add_jobstep
    @job_id               = @job_id,
    @step_name            = N'Run the pipeline (as-of yesterday, catch up)',
    @subsystem            = N'CmdExec',
    @command              = @command,
    @cmdexec_success_code = 0,
    @on_success_action    = 1,             -- quit, reporting success
    @on_fail_action       = 2,             -- quit, reporting failure
    @retry_attempts       = @retry_attempts,
    @retry_interval       = @retry_minutes,
    @flags                = 8;             -- keep the step's output in msdb (last run), sp_help_jobsteplog

EXEC msdb.dbo.sp_add_schedule
    @schedule_name     = @schedule_name,
    @enabled           = 1,
    @freq_type         = 4,                -- daily
    @freq_interval     = 1,                -- every day
    @active_start_time = @start_time;

EXEC msdb.dbo.sp_attach_schedule @job_id = @job_id, @schedule_name = @schedule_name;
EXEC msdb.dbo.sp_add_jobserver @job_id = @job_id, @server_name = N'(local)';

COMMIT;

SELECT j.name AS job_name, j.enabled, SUSER_SNAME(j.owner_sid) AS owner, s.active_start_time AS starts_at,
       st.command
FROM msdb.dbo.sysjobs AS j
JOIN msdb.dbo.sysjobsteps AS st ON st.job_id = j.job_id
JOIN msdb.dbo.sysjobschedules AS js ON js.job_id = j.job_id
JOIN msdb.dbo.sysschedules AS s ON s.schedule_id = js.schedule_id
WHERE j.job_id = @job_id;
