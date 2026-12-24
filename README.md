# Медия Контрол — мобилното приложение

Приложението на Медия Груп за App Store и Google Play: **панелът** (https://mediagrup.bg/mediacontrol/) и **режим „Екран“**
(плейърът `/mediacontrol/player`) в едно. Capacitor 8; съдържанието идва от сървъра, затова промените в панела
не искат нова версия в магазините.

- `bg.mediagrup.mediacontrol` · име „Медия Контрол“
- начален екран: `https://mediagrup.bg/mediacontrol/app/` (сървърът: `/srv/mediacontrol/app/` на vmi3452274)
- без интернет: `www/offline.html` (опитва пак на 15 с)
- Android TV: в лаунчера (банер), по подразбиране избира „Този екран“

## Билдове (GitHub Actions)
- **Android** — при всяко качване в `main` или на ръка: AAB за Google Play + APK, после проверка на емулатор
  (телефон и Android TV, снимки в artifacts). Подписва се с `keystore/upload.jks` (създава се сам при първия
  билд с паролата от тайната `ANDROID_KEYSTORE_PASSWORD`). Google Play пази собствен ключ (Play App Signing).
- **iOS** — на ръка (Actions → iOS → Run workflow): архив с Xcode 26 на облачен Mac, подписване автоматично с
  App Store Connect API ключа, качване в TestFlight. `task: store` попълва текстовете и снимките в App Store Connect
  и закача последния билд (без да подава за преглед).

## Тайни (Settings → Secrets and variables → Actions)
| Тайна | Какво |
|---|---|
| `ANDROID_KEYSTORE_PASSWORD` | парола на ключа за качване в Google Play (измисля се веднъж, пази се) |
| `ASC_KEY_P8` | App Store Connect API ключ — цялото съдържание на `AuthKey_<ID>.p8` (по подразбиране ключът „GitHub Actions“, роля Admin, ID 4TTC5W5J54) |
| `ASC_KEY_ID`, `ASC_ISSUER_ID` | само ако се ползва друг ключ |

## Файлове
- `capacitor.config.json` — адресът, цветовете, splash
- `scripts/native.mjs` — нагласява генерираните `android/` и `ios/` (TV, подписване, версии, Info.plist)
- `native/` — иконите, splash и TV банерът, които се копират върху проектите
- `assets/` — изходните картинки (1024 икона, 2732 splash, TV банер)
- `scripts/asc.py` — App Store Connect API (Bundle ID, екип, има ли приложение)
- `scripts/store.py`, `store/appstore.json`, `store/screenshots/` — страницата в App Store (Actions → iOS → task: store)
- `scripts/smoke.sh` — проверката на емулатора
