# Пробный запуск и сбор логов (OnePlus 13, dodge)

**Ничего из этого ещё не запускалось на телефоне.** Всё проверено только
тестами на ПК и в CI (QEMU). Идём от безопасного к опасному: сначала режим
в оперативной памяти, который ничего не пишет, потом полная установка,
которая стирает данные.

Нужно: ПК с Linux, разблокированный загрузчик, `adb` и `fastboot`
(platform-tools), `gh` (GitHub CLI, вход в свой аккаунт), `picocom`,
`ssh`, `python3`. Команды ниже запускаются из корня этого репозитория.

## Общий скрипт: scripts/host/eidolon-test.sh

Один скрипт на ПК для всех шагов ниже. Логи пишутся в `./eidolon-test-logs/`.

```bash
S=scripts/host/eidolon-test.sh
bash $S fetch 49447586029 ~/eidolon-live-8   # скачать артефакты сборки в новую папку и проверить суммы
bash $S state                             # что телефон сейчас на USB: fastboot, android, recovery-adb, live-usb
bash $S watch                             # следить за USB и читать /dev/ttyACM* в лог, до Ctrl-C
bash $S boot ОБРАЗ.img                    # fastboot boot (не flash) и 3 минуты наблюдения
bash $S probes ~/eidolon-live-8              # пробные образы по очереди, затем обычный, всё в один лог
bash $S logs                              # собрать логи с телефона (collect_logs.sh)
bash $S backup ~/op13-backup              # резервная копия разделов
bash $S install ./eidolon-pkg ~/op13-backup/MANIFEST.txt --dry-run   # установщик, вывод сохраняется
```

В логе видно время каждого перехода: когда телефон ушёл из fastboot, что
появилось потом и через сколько секунд, и всё, что пришло с
последовательного порта.

## Шаг 1. Режим в RAM (ничего не прошивается)

Загружается только через `fastboot boot`: ни один раздел не пишется,
хранилище не открывается. Проверяет первую стадию, kexec и ядро LineageOS.
Контейнера Android и полной системы тут нет.

```bash
gh run download 49092647734 -R TupaMem/oneplus13-headless-linux-sm8750 -n eidolon-live-lineage-6-1 -D live
cd live && sha256sum -c SHA256SUMS && cd ..
adb reboot bootloader
fastboot boot live/eidolon-live-lineage-shell.img      # boot, не flash
```

Артефакт хранится до 27 декабря; позже запустите workflow
`live-lineage.yml` заново и возьмите новый. На ПК в `dmesg -w` должно
появиться USB-устройство `1d6b:0104` с сетью и последовательным портом.

```bash
picocom /dev/ttyACM0                 # консоль на телефоне
cat /run/eidolon-live.log /run/eidolon-modules.err; dmesg | tail -n 50
```

Логи: `bash scripts/host/collect_logs.sh ./logs` (если поднялась сеть и ssh),
иначе скопируйте вывод из picocom. Если ничего не появилось: через 60 с
телефон перезагрузится сам (или держите Питание + Громкость вверх ~10 с),
затем в Android нужен root adb: `adb root; adb shell 'cat /sys/fs/pstore/*' > pstore.txt`.
На EvolutionX root adb может не быть: тогда `adb reboot recovery`,
включите ADB в меню recovery и `bash scripts/host/collect_logs.sh ./logs`.

Возврат в Android: `reboot` в консоли или Питание + Громкость вверх.
Телефон загрузит свой обычный слот, ничего не изменено.

### Если телефон висит на логотипе без USB: пробные образы

В том же артефакте есть три пробных образа. Каждый перезагружает телефон в
одной точке цепочки, так что по перезагрузке видно, докуда дошла загрузка.
Ничего не пишется. Запускайте по очереди, после каждого ждите до 2 минут:

```bash
fastboot boot live/eidolon-live-probe-stage1.img    # 1: первая стадия работает
fastboot boot live/eidolon-live-probe-kexec.img     # 2: ядро LineageOS запустилось
fastboot boot live/eidolon-live-probe-modules.img   # 3: модули загружены
```

- Первый должен перезагрузить телефон в обычный Android секунд через 10.
- Второй и третий перезагружают в recovery. В recovery включите ADB и
  выполните `adb shell 'ls /sys/fs/pstore; cat /sys/fs/pstore/*' > pstore-kexec.txt`
  (или `-modules.txt`): там лог этой загрузки.
- Если образ не перезагрузился за 2 минуты: Питание + Громкость вверх ~10 с.
  Дальше пробовать следующий нет смысла, проблема на этом шаге.

Если USB-контроллер не появился, обычный образ `eidolon-live-lineage-shell.img`
сообщает о состоянии USB временем: перезагружает телефон через
180 + 30 × код с после старта второй ступени. Скрипт `eidolon-test.sh boot` пишет, через сколько секунд вернулся
Android (`+N s usb: android`); по таблице в [LIVE_MODE.md](LIVE_MODE.md)
это число переводится в код. Выключение не работает, пока подключён кабель:
телефон сразу включается снова.

Полный Arch в RAM (с ssh) описан в [LIVE_MODE.md](LIVE_MODE.md), шаги 2 и 3.

## Шаг 2. Полная установка (стирает все данные Android)

**Что теряется:** все приложения, фото и файлы на телефоне (userdata
форматируется), система EvolutionX на активном слоте. Сначала сохраните
свои файлы обычным способом: `backup_partitions.sh` их **не** сохраняет.

**Что пишется (только активный слот):** `system` (Halium GSI), `vendor`,
`odm`, `vendor_dlkm`, `system_dlkm`, новые `eidolon_seed` и `eidolon_extra`,
`boot`, `init_boot`, `vendor_boot`, `dtbo`, `vbmeta` (verity выключена),
удаляются `system_ext` и `product`, форматируется `userdata`. Никогда не
пишутся прошивка модема и калибровки (`persist`, `modemst*`, `fsg` и др.),
`recovery`, `metadata`, `misc` и второй слот.

### 2.1 Резервная копия разделов

```bash
adb reboot recovery          # в recovery: включите ADB (Advanced > Enable ADB)
bash scripts/host/backup_partitions.sh ~/op13-backup
```

В Android на EvolutionX `adb root` обычно не работает, поэтому копия
делается из recovery. Папка `~/op13-backup` содержит уникальные данные
телефона (IMEI, калибровки): храните у себя, никуда не загружайте.

### 2.2 Сборка пакета на ПК

Всё собирается в отдельной папке вне репозитория (`build_boot.sh` не
работает внутри него).

```bash
REPO="$PWD"; mkdir -p ~/eidolon-work && cd ~/eidolon-work
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -t ed25519     # ключ для ssh по кабелю

# LineageOS той же сборки, что закреплена в репозитории
python3 "$REPO/scripts/lineage/fetch_lineage.py" ./lineage-zip --file lineage-24.0-20261208-nightly-dodge-signed.zip
python3 "$REPO/scripts/lineage/lineage_extract.py" --os-images --system-apex com.android.tethering \
    ./lineage-zip/lineage-24.0-20261208-nightly-dodge-signed.zip ./eidolon-lineage

# GSI LuneOS Halium 16 (контрольная сумма из ci/halium/pins.env)
gh release download halium-luneos-20261116 -R webOS-ports/halium-images \
    -p halium-luneos-16.0-20261116-1-halium_arm64.tar.bz2 -D gsi
echo "65763124ec691ebb110f505a83f87d6f258b818c3b4087c4f392dfdebbcad9c2  gsi/halium-luneos-16.0-20261116-1-halium_arm64.tar.bz2" | sha256sum -c
tar -C gsi -xjf gsi/halium-luneos-16.0-20261116-1-halium_arm64.tar.bz2
GSI="$(find gsi -name 'system*.img' | head -n 1)"

# Ядро и eidolon_seed из CI (артефакты хранятся 14 дней)
gh run download 49102984576 -R TupaMem/oneplus13-headless-linux-sm8750 -n eidolon-linux-kernel-3-1 -D kernel
gh run download <SEED_RUN_ID> -R TupaMem/oneplus13-headless-linux-sm8750 -D seed
SEED_IMG="$(find seed -name eidolon-seed.erofs)"; SEED_SUM="$(find seed -name eidolon-seed.sha256)"

# boot, init_boot и vendor_boot собираются на ПК
LINEAGE_DIR=./eidolon-lineage KERNEL_DIR=./kernel SEED_SHA256="$SEED_SUM" \
    OUT=./boot WORKSPACE=./boot-work bash "$REPO/ci/boot/build_boot.sh"

bash "$REPO/installer/make_package.sh" --lineage ./eidolon-lineage --gsi "$GSI" \
    --seed "$SEED_IMG" --boot ./boot --out ./eidolon-pkg --ssh-key ~/.ssh/id_ed25519.pub
```

`<SEED_RUN_ID>` — последний успешный запуск `seed-image.yml` (в нём есть
пакет `eidolon-debug`). Пакет содержит файлы vendor и GSI: держите его у
себя, не публикуйте.

### 2.3 Установка

```bash
adb reboot recovery          # ADB включён в recovery
bash "$REPO/installer/install.sh" ./eidolon-pkg --backup ~/op13-backup/MANIFEST.txt --dry-run 2>&1 | tee install-dry.log
bash "$REPO/installer/install.sh" ./eidolon-pkg --backup ~/op13-backup/MANIFEST.txt 2>&1 | tee install.log
```

`--dry-run` ничего не пишет (только перезагружает в fastbootd и читает
разметку). Настоящая установка показывает план и ждёт, пока вы наберёте
`yes`. Установщик рассчитан на recovery LineageOS; работает ли recovery
EvolutionX (adb и `adb reboot fastboot`), не проверено — если нет,
`--dry-run` остановится до записи.

## Шаг 3. Первая загрузка и логи

Первая загрузка распаковывает Arch из `eidolon_seed` в userdata, это
несколько минут. Экрана пока нет: смотрите по кабелю.

```bash
picocom /dev/ttyACM0                         # журнал загрузки идёт сюда
ssh root@172.16.42.1                          # вход по ключу из пакета
bash scripts/host/collect_logs.sh ./logs      # один архив со всеми логами
```

`collect_logs.sh` сам выбирает путь: ssh в установленную систему
(`eidolon-collect-logs`: журнал этой и прошлой загрузки, dmesg, сбойные
службы, модули, контейнер Android и его logcat, pstore), иначе adb в
recovery (pstore прошлой загрузки и журнал Arch из
`/data/eidolon/arch/var/log/journal`), иначе adb в Android. В конце он печатает
путь к архиву `.tar.gz` — его и присылайте вместе с `install.log`.
Журнал с ПК читается так: `journalctl -D logs/.../journal`.

Если телефон не отвечает ни по сети, ни по ttyACM0: держите Питание +
Громкость вверх ~10 с, затем Питание + Громкость вниз, из загрузчика войдите в recovery и снова запустите
`collect_logs.sh` — ранний init пишет в журнал ядра, а он сохраняется в
pstore после принудительной перезагрузки.

## Как вернуться на Android

1. Выключите телефон (Питание + Громкость вверх ~10 с), зажмите
   Питание + Громкость вниз — откроется загрузчик, из него recovery.
2. Установите прошивку заново: официальный ZIP LineageOS через
   `adb sideload` в recovery или прошивку EvolutionX её способом. Либо
   верните разделы из `~/op13-backup` по `~/op13-backup/RESTORE.txt`.
3. Уберите раздел проекта: в fastbootd (`fastboot reboot fastboot`)
   `fastboot delete-logical-partition eidolon_seed_a` (или `_b`, по слоту),
   так же `eidolon_extra_a`.
4. Сбросьте данные (Format data в recovery), иначе Android не запустится
   на отформатированном под Arch userdata.

## Что не проверено

- Ни один шаг не выполнялся на телефоне.
- Recovery EvolutionX вместо LineageOS для копии и установки.
- Поднимется ли USB-сеть и ssh в установленной системе (`eidolon-debug`).
- Запуск контейнера Android (он ещё не включён по умолчанию:
  `systemctl start eidolon-android` вручную по ssh).
- Графика: композитор с `wlroots0.17-hwc` собран, но не запускался.
