"""Fixed, read-only SQL Server inventory projections for detailed server_info."""

SERVER = """
SELECT CAST(SERVERPROPERTY('MachineName') AS nvarchar(128)) AS machine_name,
       CAST(SERVERPROPERTY('ServerName') AS nvarchar(128)) AS server_name,
       CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128)) AS instance_name,
       CAST(SERVERPROPERTY('ComputerNamePhysicalNetBIOS') AS nvarchar(128)) AS physical_machine_name,
       CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition,
       CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine_edition,
       CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)) AS product_version,
       CAST(SERVERPROPERTY('ProductMajorVersion') AS nvarchar(128)) AS product_major_version,
       CAST(SERVERPROPERTY('ProductLevel') AS nvarchar(128)) AS product_level,
       CAST(SERVERPROPERTY('ProductUpdateLevel') AS nvarchar(128)) AS product_update_level,
       CAST(SERVERPROPERTY('ProductUpdateReference') AS nvarchar(128)) AS product_update_reference,
       CAST(SERVERPROPERTY('Collation') AS nvarchar(128)) AS collation,
       CAST(SERVERPROPERTY('ProcessID') AS int) AS process_id,
       CAST(SERVERPROPERTY('IsHadrEnabled') AS int) AS is_hadr_enabled,
       CAST(SERVERPROPERTY('IsClustered') AS int) AS is_clustered,
       CAST(SERVERPROPERTY('IsFullTextInstalled') AS int) AS is_full_text_installed,
       CAST(SERVERPROPERTY('IsIntegratedSecurityOnly') AS int) AS is_integrated_security_only,
       CASE CAST(SERVERPROPERTY('IsIntegratedSecurityOnly') AS int)
           WHEN 1 THEN N'Windows' WHEN 0 THEN N'Mixed' END AS authentication_mode,
       CAST(SERVERPROPERTY('InstanceDefaultDataPath') AS nvarchar(4000)) AS default_data_path,
       CAST(SERVERPROPERTY('InstanceDefaultLogPath') AS nvarchar(4000)) AS default_log_path,
       CAST(SERVERPROPERTY('InstanceDefaultBackupPath') AS nvarchar(4000)) AS default_backup_path,
       CAST(SERVERPROPERTY('ErrorLogFileName') AS nvarchar(4000)) AS error_log_path,
       @@VERSION AS version_string, sqlserver_start_time,
       DATEDIFF_BIG(SECOND, sqlserver_start_time, SYSDATETIME()) AS uptime_seconds
FROM sys.dm_os_sys_info
"""

SERVICES = """
SELECT servicename AS service_name, process_id, status_desc AS status
FROM sys.dm_server_services
ORDER BY servicename
"""

SERVER_FIELDS = {
    "machine_name", "server_name", "instance_name", "physical_machine_name", "edition",
    "engine_edition", "product_version", "product_major_version", "product_level",
    "product_update_level", "product_update_reference", "collation", "process_id",
    "is_hadr_enabled", "is_clustered", "is_full_text_installed", "is_integrated_security_only",
    "authentication_mode", "default_data_path", "default_log_path", "default_backup_path",
    "error_log_path", "version_string", "sqlserver_start_time", "uptime_seconds",
}
SERVICE_FIELDS = {"service_name", "process_id", "status"}
