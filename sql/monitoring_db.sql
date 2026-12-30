/* Request log of the WorkProvider360 MCP server.
   Run this once in the MONITORING database (the one in MonitoringDb:ConnectionString of the API), never in an agency
   database. It can be run again safely: it only adds what is missing and never deletes existing log lines. */
SET ANSI_NULLS ON;
SET QUOTED_IDENTIFIER ON;
GO

IF OBJECT_ID(N'dbo.McpLogs', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.McpLogs
    (
        LogId         bigint IDENTITY(1,1) NOT NULL CONSTRAINT PK_McpLogs PRIMARY KEY,
        EventTime     datetime2(6)   NOT NULL,  -- UTC, when the step started
        RequestId     char(32)       NOT NULL,  -- the same for every line of one request
        Step          varchar(10)    NOT NULL,  -- Request, Tool, API or Groq
        AgencyId      int            NULL,      -- from the checked token; NULL when the token was refused
        UserId        int            NULL,
        CallerIp      varchar(45)    NULL,
        CallerAgent   nvarchar(200)  NULL,
        Target        nvarchar(1000) NOT NULL,  -- method and full address, or the name of the tool
        StatusCode    int            NULL,
        Success       bit            NOT NULL,
        DurationMs    int            NOT NULL,
        Input         nvarchar(max)  NULL,
        Output        nvarchar(max)  NULL,
        Error         nvarchar(2000) NULL,
        ErrorLocation nvarchar(200)  NULL       -- file, line and function in the Python code
    );
    CREATE INDEX IX_McpLogs_RequestId ON dbo.McpLogs (RequestId) INCLUDE (Success);
    CREATE INDEX IX_McpLogs_EventTime ON dbo.McpLogs (EventTime);
END
GO

/* Saves lines, given as a JSON array, and removes old ones a few at a time. */
CREATE OR ALTER PROCEDURE dbo.usp_McpLog_Add
    @Lines    nvarchar(max),
    @KeepDays int = 30
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    INSERT INTO dbo.McpLogs (EventTime, RequestId, Step, AgencyId, UserId, CallerIp, CallerAgent, Target, StatusCode,
                             Success, DurationMs, Input, Output, Error, ErrorLocation)
    SELECT EventTime, RequestId, Step, AgencyId, UserId, CallerIp, CallerAgent, Target, StatusCode,
           Success, DurationMs, Input, Output, Error, ErrorLocation
    FROM OPENJSON(@Lines) WITH
    (
        EventTime     datetime2(6)   '$.EventTime',
        RequestId     char(32)       '$.RequestId',
        Step          varchar(10)    '$.Step',
        AgencyId      int            '$.AgencyId',
        UserId        int            '$.UserId',
        CallerIp      varchar(45)    '$.CallerIp',
        CallerAgent   nvarchar(200)  '$.CallerAgent',
        Target        nvarchar(1000) '$.Target',
        StatusCode    int            '$.StatusCode',
        Success       bit            '$.Success',
        DurationMs    int            '$.DurationMs',
        Input         nvarchar(max)  '$.Input',
        Output        nvarchar(max)  '$.Output',
        Error         nvarchar(2000) '$.Error',
        ErrorLocation nvarchar(200)  '$.ErrorLocation'
    );

    DELETE TOP (1000) FROM dbo.McpLogs WHERE EventTime < DATEADD(DAY, -@KeepDays, SYSUTCDATETIME());
END
GO

/* The newest requests that match, each with all of its lines. */
CREATE OR ALTER PROCEDURE dbo.usp_McpLog_Get
    @AgencyId   int = NULL,
    @UserId     int = NULL,
    @OnlyFailed bit = 0,
    @BeforeId   bigint = NULL,  -- for the next page: the LogId of the last request on this page
    @Requests   int = 50
AS
BEGIN
    SET NOCOUNT ON;

    WITH Found AS
    (
        SELECT TOP (@Requests) r.LogId, r.RequestId
        FROM dbo.McpLogs r
        WHERE r.Step = 'Request'
          AND (@BeforeId IS NULL OR r.LogId < @BeforeId)
          AND (@AgencyId IS NULL OR r.AgencyId = @AgencyId)
          AND (@UserId IS NULL OR r.UserId = @UserId)
          AND (@OnlyFailed = 0 OR EXISTS (SELECT 1 FROM dbo.McpLogs f WHERE f.RequestId = r.RequestId AND f.Success = 0))
        ORDER BY r.LogId DESC
    )
    SELECT l.LogId, l.EventTime, l.RequestId, l.Step, l.AgencyId, l.UserId, l.CallerIp, l.CallerAgent, l.Target,
           l.StatusCode, l.Success, l.DurationMs, l.Input, l.Output, l.Error, l.ErrorLocation
    FROM Found
    JOIN dbo.McpLogs l ON l.RequestId = Found.RequestId
    ORDER BY Found.LogId DESC, CASE WHEN l.Step = 'Request' THEN 0 ELSE 1 END, l.EventTime, l.LogId
    OPTION (RECOMPILE);
END
GO
