@echo off
rem The item mode's entry point for a native Windows shell, cmd.exe or
rem PowerShell. Claude Code's Bash tool runs Git Bash, which reads the
rem `knowledge-base-item` shim beside this file; both exist and stay in step.
uv run --script "%~dp0..\skills\knowledge-base\scripts\knowledge_base_item.py" %*
