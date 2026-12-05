@echo off
setlocal
rem Portable development bundle only: no installation or PATH changes.
for %%I in ("%~dp0..") do set "PIPHI_BUNDLE_ROOT=%%~fI"
"%PIPHI_BUNDLE_ROOT%\bin\node.exe" "%~dp0dist\src\native-cli.js" --development --bundle-root "%PIPHI_BUNDLE_ROOT%" %*
exit /b %errorlevel%
