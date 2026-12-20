@echo off
rem ?????? RDP ??.NET Framework 4.x ?? csc??? Visual Studio?
cd /d "%~dp0"
"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /out:RdpCloneHost.exe /r:System.Windows.Forms.dll /r:System.Drawing.dll RdpCloneHost.cs
if errorlevel 1 exit /b 1
echo built RdpCloneHost.exe
