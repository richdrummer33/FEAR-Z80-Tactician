#!/usr/bin/env bash
# Copy a ROM to the USB-connected Android phone's Download folder
# (/sdcard/Download = "Internal shared storage\Download"), if one is there.
# Uses Windows' adb.exe from WSL (the phone is attached to Windows), else adb.
# Usage: push_phone.sh FILE.gg
F=$1
ADB=$(command -v adb.exe 2>/dev/null || ls /mnt/c/Users/*/AppData/Local/Android/Sdk/platform-tools/adb.exe 2>/dev/null | head -1 || true)
[ -z "$ADB" ] && ADB=$(command -v adb 2>/dev/null || true)
if [ -z "$ADB" ]; then echo "phone: no adb found, not copied"; exit 0; fi
if [ "$("$ADB" get-state 2>/dev/null | tr -d '\r')" != device ]; then
  echo "phone: no device connected (or not authorised for USB debugging), not copied"; exit 0
fi
SRC=$F
case "$ADB" in *.exe) SRC=$(wslpath -w "$F") ;; esac
echo "phone: copying $(basename "$F") to /sdcard/Download/ ..."
if "$ADB" push "$SRC" /sdcard/Download/ | tr -d '\r' | tail -1; then
  echo "phone: done ($("$ADB" shell ls -l "/sdcard/Download/$(basename "$F")" | tr -d '\r' | awk '{print $5}') bytes on the phone)"
else
  echo "phone: copy failed"
fi
