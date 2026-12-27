Apply trusted local or `salt://` SQL files with `win_mssql_script.applied`,
parse-only preview and optional reruns on SHA-256 changes. Uncertain executions
block automatic retries. Preserve the minion cache: losing it can replay SQL.
