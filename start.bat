@echo off
rem Keep the desktop shortcut from installations that use .venv working.
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0vivalab.py" %*
