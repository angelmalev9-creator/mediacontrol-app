#!/usr/bin/env bash
# Медия Контрол — бърза проверка на емулатор (GitHub Actions): инсталира debug APK-то, пуска го, снима.
# bash scripts/smoke.sh phone|tv
set -u
KIND="${1:-phone}"
PKG=bg.mediagrup.mediacontrol
OUT=smoke; mkdir -p "$OUT"
page() {   # какво е отворено в WebView-а (debug APK → DevTools)
  local pid; pid=$(adb shell pidof $PKG | tr -d '\r' | awk '{print $1}')
  [ -n "$pid" ] || { echo "$1: няма процес" >> "$OUT/$KIND-pages.txt"; return; }
  adb forward tcp:9222 localabstract:webview_devtools_remote_$pid >/dev/null 2>&1
  echo "$1: $(timeout 15 node scripts/devtools.mjs 9222 2>&1 | head -c 1500)" >> "$OUT/$KIND-pages.txt"
}
shot() { adb exec-out screencap -p > "$OUT/$KIND-$1.png"; echo "снимка $KIND-$1"; page "$1"; }
dump() { adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1; adb shell cat /sdcard/ui.xml > "$OUT/$KIND-$1.xml" 2>/dev/null; }
# центъра на първия елемент с този текст (от uiautomator) → "x y"
center() {
  python3 - "$OUT/$KIND-$1.xml" "$2" <<'PY'
import re, sys
xml = open(sys.argv[1], encoding='utf-8', errors='replace').read()
for m in re.finditer(r'<node [^>]*>', xml):
    n = m.group(0)
    t = re.search(r' text="([^"]*)"', n); d = re.search(r' content-desc="([^"]*)"', n)
    txt = (t.group(1) if t else '') + ' ' + (d.group(1) if d else '')
    if sys.argv[2] in txt:
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', n)
        if b:
            x1, y1, x2, y2 = map(int, b.groups()); print((x1 + x2) // 2, (y1 + y2) // 2); break
PY
}
adb wait-for-device
adb shell settings put global window_animation_scale 0 >/dev/null 2>&1
adb install -r apk/app-debug.apk || { echo "::error::инсталирането не стана"; exit 1; }
adb logcat -c
if [ "$KIND" = tv ]; then
  adb shell monkey -p $PKG -c android.intent.category.LEANBACK_LAUNCHER 1 >/dev/null 2>&1
else
  adb shell monkey -p $PKG -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1
fi
sleep 20
front() { adb shell dumpsys activity activities | grep -m1 -E "topResumedActivity|mResumedActivity" | grep -q "$PKG"; }
if ! front; then echo "::warning::$KIND: приложението не е отпред след 20 с — пускам го пак"; adb shell am start -n $PKG/.MainActivity >/dev/null 2>&1; sleep 12; fi
read W H <<<"$(adb shell wm size | grep -o '[0-9]*x[0-9]*' | tail -1 | tr x ' ')"
tapp() { adb shell input tap $(( W * $1 / 1000 )) $(( H * $2 / 1000 )); }
shot 1-start; dump 1-start
adb shell dumpsys activity activities | grep -m3 -E "mResumedActivity|topResumedActivity" > "$OUT/$KIND-activity.txt"
grep -q "$PKG" "$OUT/$KIND-activity.txt" && echo "приложението е отпред" || echo "::warning::приложението не е отпред"

if [ "$KIND" = tv ]; then
  adb shell input keyevent KEYCODE_DPAD_CENTER; sleep 15; shot 2-player; dump 2-player
  adb shell input keyevent KEYCODE_BACK; sleep 3; shot 3-back-sheet
else
  XY=$(center 1-start "Управление")
  if [ -n "$XY" ]; then adb shell input tap $XY; else tapp 500 490; fi
  sleep 15; shot 2-panel
  adb shell input keyevent KEYCODE_BACK; sleep 6; shot 3-after-back
  adb shell pm clear $PKG >/dev/null; adb shell monkey -p $PKG -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1; sleep 20
  dump 3-fresh
  shot 3-fresh
  XY=$(center 3-fresh "Този екран")
  if [ -n "$XY" ]; then adb shell input tap $XY; else tapp 500 632; fi
  sleep 15; shot 4-player
  adb shell input keyevent KEYCODE_BACK; sleep 3; shot 5-back-sheet
  adb shell svc wifi disable; adb shell svc data disable
  adb shell am force-stop $PKG; sleep 2
  adb shell monkey -p $PKG -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1; sleep 15; shot 6-offline
  adb shell svc wifi enable; adb shell svc data enable
fi
adb logcat -d | grep -E "Capacitor|chromium|AndroidRuntime|FATAL|ActivityTaskManager|WindowManager: .*(Focus|focus)" | tail -400 > "$OUT/$KIND-logcat.txt"
if grep -q "FATAL EXCEPTION" "$OUT/$KIND-logcat.txt"; then
  echo "::error title=Срив::$(grep -A6 'FATAL EXCEPTION' "$OUT/$KIND-logcat.txt" | head -8 | sed ':a;N;$!ba;s/\n/%0A/g')"
fi
exit 0
