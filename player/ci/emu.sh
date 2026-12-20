#!/usr/bin/env bash
# Медия Контрол Плейър — проверка на емулатор (GitHub Actions): инсталира debug APK-то, свързва го с код от фалшив
# панел (ci/mockpanel.py на хоста = 10.0.2.2), показва снимка и видео, менюто за поддръжка, връщане отпред и
# пускане само след рестарт на устройството.   bash player/ci/emu.sh phone|tv|old
set -u
KIND="${1:-phone}"
PKG=bg.mediagrup.mediacontrol.player
ACT=$PKG/bg.mediagrup.player.PlayerActivity
OUT=shots; mkdir -p "$OUT"
REPORT="$OUT/$KIND-report.txt"; : > "$REPORT"
OK=0; BAD=0
check() {   # check "име" "условие (bash)" [подробности]
  if eval "$2"; then OK=$((OK+1)); echo "PASS $1" | tee -a "$REPORT"
  else BAD=$((BAD+1)); echo "FAIL $1 ${3:-}" | tee -a "$REPORT"; echo "::error title=$KIND::$1"; fi
}
hits() { curl -s --max-time 5 http://127.0.0.1:18080/_hits; }
st() { curl -s --max-time 5 http://127.0.0.1:18765/local/status; }
js() { python3 -c "import json,sys
try: d=json.load(sys.stdin)
except Exception: d={}
print(eval(sys.argv[1], {'d': d}))" "$1" 2>/dev/null; }
page() {   # какво показва WebView-ът (DevTools на debug APK-то)
  local pid; pid=$(adb shell pidof $PKG | tr -d '\r' | awk '{print $1}')
  [ -n "$pid" ] || { echo "$1: няма процес" >> "$OUT/$KIND-pages.txt"; return; }
  adb forward tcp:9222 localabstract:webview_devtools_remote_$pid >/dev/null 2>&1
  echo "$1: $(timeout 15 node player/ci/devtools.mjs 9222 "${2:-}" 2>&1 | head -c 1500)" | tee -a "$OUT/$KIND-pages.txt"
}
url() { grep "^$1: " "$OUT/$KIND-pages.txt" | tail -1 | sed "s/^$1: //" | js "d.get('url')"; }
shot() { adb exec-out screencap -p > "$OUT/$KIND-$1.png"; echo "снимка $KIND-$1"; }
dump() { adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1; adb shell cat /sdcard/ui.xml > "$OUT/$KIND-$1.xml" 2>/dev/null; }
front() { adb shell dumpsys activity activities | grep -m1 -E "topResumedActivity|mResumedActivity" | grep -q "$PKG"; }
logs() {
  adb logcat -d | grep -E "MCPlayer|mcplayer|python|screenbridge|AndroidRuntime|FATAL|chromium|ActivityTaskManager: (START|Background)|BackgroundActivityStart" \
    | tail -600 >> "$OUT/$KIND-logcat.txt"
  adb logcat -d -b main,system,crash 2>/dev/null | gzip -c > "$OUT/$KIND-logcat-full-$1.txt.gz"
  adb shell run-as $PKG cat files/data/logs/agent.log > "$OUT/$KIND-agent.log" 2>/dev/null
  adb shell run-as $PKG cat files/data/logs/update.log > "$OUT/$KIND-update.log" 2>/dev/null
}
wait_boot() { adb wait-for-device; for i in $(seq 1 90); do [ "$(adb shell getprop sys.boot_completed | tr -d '\r')" = 1 ] && return 0; sleep 2; done; return 1; }

python3 player/ci/mockpanel.py 18080 media > "$OUT/$KIND-mock.log" 2>&1 &
wait_boot
adb shell settings put global window_animation_scale 0 >/dev/null 2>&1
adb shell settings put system screen_off_timeout 1800000 >/dev/null 2>&1
# Android TV емулаторът обновява Google Play services веднага след пускане — тогава Android спира и приложенията с
# WebView (зависят от шрифтовете на GMS). Пазачът ги връща, но проверката изчаква обновяването да мине.
[ "$KIND" = tv ] && sleep 120
API=$(adb shell getprop ro.build.version.sdk | tr -d '\r')
echo "API $API, $(adb shell getprop ro.product.cpu.abi | tr -d '\r'), WebView $(adb shell dumpsys webviewupdate | grep -m1 -o 'Current WebView package.*' )" | tee -a "$REPORT"
adb install -r apk/player-debug.apk > "$OUT/$KIND-install.txt" 2>&1
check "инсталиране" "grep -q Success $OUT/$KIND-install.txt" "$(tail -2 $OUT/$KIND-install.txt)"
adb shell pm grant $PKG android.permission.POST_NOTIFICATIONS >/dev/null 2>&1
adb shell appops set $PKG SYSTEM_ALERT_WINDOW allow                     # „Показване върху други приложения“
adb shell appops write-settings >/dev/null 2>&1                         # (кара Android да го запише веднага — иначе до 30 мин.)
adb shell settings put secure immersive_mode_confirmations confirmed    # без съобщението „Viewing full screen“ (на живо — веднъж)
echo "SAW: $(adb shell appops get $PKG SYSTEM_ALERT_WINDOW | tr -d '\r')" | tee -a "$REPORT"
adb logcat -c
T0=$(date +%s)
adb shell am start -n $ACT --es server http://10.0.2.2:18080 --ez insecure true >/dev/null
sleep 1; shot 0a-splash; sleep 2; shot 0b-splash                           # черно, логото и кръгчето, без текст
adb forward tcp:18765 tcp:8765 >/dev/null
for i in $(seq 1 120); do [ -n "$(st)" ] && break; sleep 2; done
S=$(st); V=$(echo "$S" | js "d.get('version')"); P=$(echo "$S" | js "d.get('paired')")
echo "плейърът отговори след $(( $(date +%s) - T0 )) с: $V, paired $P, $(echo "$S" | js "d.get('server')")" | tee -a "$REPORT"
check "плейърът (Python) тръгна, 2.6.17, още не е свързан" '[ "$V" = 2.6.17 ] && [ "$P" = False ]'
sleep 6
adb shell ps -A | grep -i mediacontrol > "$OUT/$KIND-ps.txt"; adb shell dumpsys activity activities | grep -m3 -E "topResumedActivity|mResumedActivity" >> "$OUT/$KIND-ps.txt"
shot 1-pair; page 1-pair
check "екранът показва страницата за свързване" '[ "$(url 1-pair)" = http://127.0.0.1:8765/pair ]'

# кодът се въвежда на екрана (клавиатура / дистанционно)
page focus "document.getElementById('code').focus(), document.activeElement.id" >/dev/null
adb shell input text x; sleep 3                                         # the first key opens the keyboard (and may be lost)
page clear "document.getElementById('code').value = '', document.getElementById('code').focus(), 'cleared'" >/dev/null
adb shell input text EMUTEST12345; sleep 1; shot 2-code
adb shell input keyevent KEYCODE_ENTER
for i in $(seq 1 30); do [ "$(st | js "d.get('paired')")" = True ] && break; sleep 1; done
if [ "$(st | js "d.get('paired')")" != True ]; then
  echo "::warning::$KIND: въвеждането от екрана не свърза — свързвам през /local/pair" | tee -a "$REPORT"
  curl -s -X POST -H 'Content-Type: application/json' -d '{"code":"EMUTEST12345"}' http://127.0.0.1:18765/local/pair | tee -a "$REPORT"; echo
  SCREEN_PAIR=0
else SCREEN_PAIR=1; fi
check "свързване с кода от екрана" "[ $SCREEN_PAIR = 1 ]"
sleep 3; shot 3-paired
for i in $(seq 1 30); do hits | grep -q 'sbr-2.6.17-android' && break; sleep 1; done
check "панелът вижда екрана: sbr-2.6.17-android" 'hits | grep -q sbr-2.6.17-android'
for i in $(seq 1 60); do [ "$(hits | js "len(d.get('media', {}))")" = 2 ] && break; sleep 1; done
check "снимката и видеото са свалени" '[ "$(hits | js "len(d.get(\"media\", {}))")" = 2 ]' "$(hits | js "d.get('media')")"
sleep 4; shot 4-content; page 4-content
check "плейърът е на началната страница" '[ "$(url 4-content)" = http://127.0.0.1:8765/ ]'
for i in $(seq 1 120); do hits | js "d.get('events')" | grep -q img1 && break; sleep 1; done
check "доклад: снимката е показана (event img1)" 'hits | js "d.get(\"events\")" | grep -q img1' "$(hits | js "d.get('events')")"
sleep 2; shot 5-video
page 5-video "JSON.stringify([...document.querySelectorAll('video')].map(v => ({t: +v.currentTime.toFixed(1), paused: v.paused, muted: v.muted, err: v.error && v.error.code, w: v.videoWidth})))"
for i in $(seq 1 60); do hits | js "d.get('events')" | grep -q vid1 && break; sleep 1; done
check "доклад: видеото е изиграно (event vid1)" 'hits | js "d.get(\"events\")" | grep -q vid1' "$(hits | js "d.get('events')")"
RH=$(st | js "(d.get('renderer') or {}).get('last_health') is not None")
check "страницата докладва (renderer health)" '[ "$RH" = True ]'
check "LAN управление на дисплея: os android" '[ "$(hits | js "(d.get(\"caps\") or {}).get(\"os\")")" = android ]'
check "без срив (FATAL)" '! adb logcat -d | grep -q "FATAL EXCEPTION"'

# поддръжка: Назад ×5 → менюто
for k in 1 2 3 4 5; do adb shell input keyevent KEYCODE_BACK; done
sleep 2; shot 6-menu; dump 6-menu
check "Назад ×5 отваря менюто за поддръжка" 'grep -q "Излез за 10 минути" $OUT/$KIND-6-menu.xml'
adb shell input keyevent KEYCODE_BACK; sleep 2
check "плейърът остава отпред (Назад не го затваря)" "front"

# някой излиза на началния екран → плейърът се връща сам
adb shell input keyevent KEYCODE_HOME; sleep 3
front && echo "::warning::$KIND: HOME не изведе плейъра отзад"
for i in $(seq 1 50); do front && break; sleep 2; done
check "връща се отпред сам след HOME (до ~100 с)" "front"
shot 7-back-front

# обновяване: проверката към mediagrup.bg (TLS с корените на Android)
for i in $(seq 1 60); do adb shell run-as $PKG cat files/data/logs/update.log 2>/dev/null | grep -q 'update check' && break; sleep 2; done
check "проверка за нова версия в mediagrup.bg (TLS)" 'adb shell run-as $PKG cat files/data/logs/update.log 2>/dev/null | grep -q "update check ok"' "$(adb shell run-as $PKG cat files/data/logs/update.log 2>/dev/null | tail -3)"
logs before-reboot
HB=$(hits | js "d.get('heartbeats')")

# рестарт на устройството (спиране на тока) → тръгва сам, свързан, без пипане
adb reboot
sleep 10; wait_boot; sleep 50
adb forward tcp:18765 tcp:8765 >/dev/null
for i in $(seq 1 40); do front && [ -n "$(st)" ] && break; sleep 3; done
shot 8-after-reboot; dump 8-after-reboot
check "след рестарт: плейърът е отпред сам" "front"
check "след рестарт: свързан, без нов код" '[ "$(st | js "d.get(\"paired\")")" = True ]'
for i in $(seq 1 30); do [ "$(hits | js "d.get('heartbeats')")" -gt "$HB" ] 2>/dev/null && break; sleep 2; done
check "след рестарт: пак докладва на панела" '[ "$(hits | js "d.get(\"heartbeats\")")" -gt "$HB" ]'
sleep 15; page 9-after-reboot; shot 9-after-reboot
check "след рестарт: показва съдържанието" '[ "$(url 9-after-reboot)" = http://127.0.0.1:8765/ ]'
echo "SAW след рестарт: $(adb shell appops get $PKG SYSTEM_ALERT_WINDOW | tr -d '\r')" | tee -a "$REPORT"
logs end
hits > "$OUT/$KIND-hits.json"
echo "RESULT $KIND: $OK ok, $BAD fail" | tee -a "$REPORT"
[ $BAD -eq 0 ]
