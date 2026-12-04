@echo off
rem HTTPS mode: same receiver over https://<this PC>:5443 with a self-signed certificate.
rem Browser notifications then work from other PCs once they trust /certificate.
call "%~dp0start.bat" --https %*
exit /b %errorlevel%
