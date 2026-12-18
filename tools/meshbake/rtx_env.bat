@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Runs python with the RTX bake environment (MSVC, CUDA): rtx_env.bat SCRIPT ARGS, from the checkout root.
title Game Gear - RTX python
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"

rem Known working Python and CUDA environment
set "PYTHON_EXE=C:\Python311\python.exe"
set "TORCH_CUDA=12.6"
set "CUDA_HOME=%ProgramFiles%\NVIDIA GPU Computing Toolkit\CUDA\v%TORCH_CUDA%"
set "CUDA_PATH=%CUDA_HOME%"
set "PATH=%CUDA_HOME%\bin;%PATH%"
set "RESULT=1"

rem Verify PyTorch is actually working
"%PYTHON_EXE%" -c "import torch; assert torch.cuda.is_available(); assert torch.version.cuda == '12.6'; print('[PASS] PyTorch', torch.__version__)" 

if errorlevel 1 (
    echo [FAIL] PyTorch CUDA validation failed.
    goto finish
)

rem Clear stale global MSVC settings in this child shell only. No registry changes.
for %%V in (VSINSTALLDIR INCLUDE LIB LIBPATH EXTERNAL_INCLUDE VSCMD_VER VSCMD_DEBUG VCINSTALLDIR VCToolsInstallDir VCToolsVersion VisualStudioVersion DevEnvDir WindowsSdkDir WindowsSDKVersion WindowsSDKLibVersion UniversalCRTSdkDir UCRTVersion DISTUTILS_USE_SDK MSSdk) do set "%%V="
for /f "tokens=1 delims==" %%V in ('set VSCMD_ 2^>nul') do set "%%V="
for /f "tokens=1 delims==" %%V in ('set __VSCMD_ 2^>nul') do set "%%V="

set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
set "VSROOT="
if not exist "%VSWHERE%" goto no_msvc
for /f "usebackq delims=" %%I in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSROOT=%%I"
if not defined VSROOT goto no_msvc

if not exist "%VSROOT%\VC\Auxiliary\Build\vcvars64.bat" goto no_msvc
 echo [SETUP] MSVC x64: %VSROOT%
call "%VSROOT%\VC\Auxiliary\Build\vcvars64.bat"
if errorlevel 1 goto no_msvc
if /i not "%VSCMD_ARG_TGT_ARCH%"=="x64" goto no_msvc
if not exist "%VCToolsInstallDir%include\crtdefs.h" goto no_msvc

set "DISTUTILS_USE_SDK=1"
set "MSSdk=1"
set "TORCH_CUDA_ARCH_LIST=8.6"
set "MAX_JOBS=2"
 echo [SETUP] CUDA %TORCH_CUDA%: %CUDA_HOME%
cd /d "%~dp0..\.."
"%PYTHON_EXE%" -u %*
set "RESULT=%ERRORLEVEL%"

goto finish
:no_msvc
 echo [FAIL] Could not initialise a complete MSVC x64 environment.
:finish
 echo.

if "%RESULT%"=="0" (echo Exit code: 0 - PASS) else (echo Exit code: %RESULT% - FAIL)
if not defined NO_PAUSE pause

exit /b %RESULT%
