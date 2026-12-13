ScreenBridge Receiver 2.2
=========================

Приемник за физически екрани: агент (sbagent.py, само стандартна библиотека на Python 3.7+)
+ многозонов HTML5 рендерер (renderer/), показван в Chromium / Chrome / Edge в киоск режим
с хардуерно декодиране на видео.

Инсталиране (препоръчително - от панела: „Инсталиране на устройство“):
  Linux / Raspberry Pi:  curl -fsSL https://mediagrup.bg/mediacontrol/install/linux.sh | sudo bash -s -- КОД
  Windows (админ):       $env:SB_CODE="КОД"; irm https://mediagrup.bg/mediacontrol/install/windows.ps1 | iex

Команди:
  sbagent.py pair КОД     сдвояване с регистрационен код от панела
  sbagent.py run          стартиране (systemd / Task Scheduler го правят автоматично)
  sbagent.py status       състояние на работещия агент
  sbagent.py doctor       проверка на връзка, токен, браузър, диск

Данни: /var/lib/screenbridge (Linux), %ProgramData%\ScreenBridge\data (Windows)
  config.json        сървър, токен, настройки (heartbeat_interval, audio, daily_restart, power_driver ...)
  machine_id.txt     постоянен идентификатор на устройството
  manifest.active.json  последното активирано съдържание (работи и без интернет)
  cache/media/       проверени (sha256) медийни файлове
  queue.json         офлайн опашка за отчети за излъчване
  logs/agent.log     логове

Механизми: постоянен ID, heartbeat с потвърждение на команди, WebSocket за моментални команди
(при наличие на сървъра), локален кеш и офлайн работа, офлайн опашка, следене за забиване на видео,
watchdog на браузъра, ежедневно опресняване, HDMI-CEC / Samsung MDC / Wake-on-LAN.
Не използва токени или API на Vizitec / MediaGrup и няма FTP.

2.2.0
-----
* Windows: the taskbar is hidden while the player runs, and the kiosk window is kept in front,
  borderless over the whole monitor (checked every few seconds). Config: "hide_taskbar",
  "force_fullscreen" (both true by default). Show the taskbar by hand: sbagent.py show-taskbar
* Automatic updates: sbupdate.py runs with administrator rights (Windows task "ScreenBridge
  Updater" as SYSTEM, Linux timer screenbridge-update.timer) at start-up and every 30 minutes.
  It reads install/latest.json, checks the SHA-256 of the new bundle and replaces the program
  files; the agent restarts itself within a minute and stays paired. Log: data/logs/update.log
* A completely black screen when the server says so (outside the channel's working hours,
  an empty template): already supported by the renderer as "out_of_hours".

2.4.3
-----
* Автоматичен рестарт на компютъра по график: дните и часът се задават в панела за всяко
  устройство (Екрани -> устройство -> "Автоматичен рестарт"). Графикът идва с heartbeat,
  пази се в reboot.json и се изпълнява и без интернет. Пропуска се при спрян за поддръжка
  плейър (Ctrl+Alt+F10), в първите 10 минути след включване и ако часът е изпуснат с повече
  от 10 минути. Панелът получава събитие "Компютърът се рестартира по график" и след
  включване "Компютърът беше рестартиран по график". Изключване само на това устройство:
  "scheduled_reboot": false в config.json. Windows: shutdown /r /f; Linux: systemctl reboot.
  За да тръгне плейърът сам след рестарт на Windows, акаунтът трябва да влиза автоматично.

2.5.0
-----
* Промяна от панела се вижда веднага: клип, който го нямаше в зоната (нов клип или плейлист,
  график, който току-що започва или е току-що запазен), прекъсва текущия клип и тръгва
  веднага, вместо да чака той да свърши (до цялата му дължина, напр. 20 s). Клип на график,
  който се връща след лимита си ("N пъти на час" ...), изчаква края на текущия клип.
* Часовникът на платформата: проверка всяка минута (беше на 5), най-точната от 3 проби,
  поправка от 150 ms (беше 500 ms). Графиците и "Активен от / до" сменят по него, дори
  часовникът на компютъра да е сбъркан.
* Съдържание, планирано за даден момент (график започва или свършва), се пуска в точната
  секунда по часовника на платформата от плана (timeline), без да чака панелът да забележи
  момента; отговорът на панела идва секунда-две по-късно и само го потвърждава. Планът се
  взима отново точно преди момента и веднага след промяна в панела (панел 0.23: "plan").
* Heartbeat-ът казва на панела дали каналът за мигновени промени е свързан и с колко
  часовникът на компютъра се различава от този на платформата.

2.4.4
-----
* Промяна от панела (нов клип, нов плейлист в зона, нов шаблон) тръгва на екрана веднага.
  Файловете, които още не са на компютъра, се пускат направо от панела през агента
  (/remote/..., с части на файла), докато се свалят; щом локалното копие е готово, клипът
  тръгва от него при следващото си пускане. Следваща промяна се приема веднага и докато
  голям файл още се сваля (свалянето е в отделна нишка). Без интернет: само локалните файлове.
  Изключване: "stream_missing": false в config.json (новото пак тръгва веднага, но само с
  файловете, които вече са на компютъра).
* График "Заедно с обичайното съдържание": клиповете на графика остават в редуването през
  цялото време на графика (преди се пускаха по веднъж и зоната се връщаше към обичайния
  плейлист). Ограниченията "до N пъти", "на всеки N мин" и "% от времето" ги следи сървърът.
