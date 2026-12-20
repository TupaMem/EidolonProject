#!/bin/sh
# eidolon-modem-auto: starts the modem once at boot, for Wi-Fi without a PC
# (the Wi-Fi chip takes its MAC from the modem). Run by busybox init from the
# root's /usr/lib/eidolon/inittab. It only acts in a boot with the EFS mode
# (EIDOLON_EFS=1): then eidolon-modem-start reads the modem's EFS partitions from
# this phone read-only into RAM and serves them read-only (Isaac's yes,
# 2026-12-18). Nothing is written to the phone's storage. Without the EFS
# mode it says so and leaves the modem to eidolon-modem-start DIR by hand.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
RUN=/run/eidolon-live
MSG="$RUN/modem-auto.msg"
mkdir -p "$RUN" /var/log/eidolon
# say RUSSIAN ENGLISH: $MSG gets both (eidolon-installer state gives the screen
# the last line in its language), the kernel log the English one.
say() { printf '%s\t%s\n' "$1" "$2" >> "$MSG"; echo "eidolon-modem-auto: $2" > /dev/kmsg 2>/dev/null; }

[ -r /usr/lib/eidolon-live/efs/modules.load ] || {
    say "в этой загрузке модем только вручную (eidolon-modem-start)" \
        "no EFS mode in this boot: start the modem by hand (eidolon-modem-start DIR)"; exit 0; }
# The DSPs and the PD mapper first (eidolon-coproc, started by the same init).
say "жду DSP" "waiting for eidolon-coproc"
i=0
while [ ! -e "$RUN/coproc.done" ] && [ "$i" -lt 300 ]; do sleep 1; i=$((i + 1)); done
[ -e "$RUN/coproc.done" ] || say "DSP не готовы за 300 с, пробую всё равно" "eidolon-coproc did not finish in 300 s; trying anyway"
say "запускаю модем (EFS с телефона, только чтение)" "starting the modem (EFS read from this phone, read-only)"
if EIDOLON_MODEM_YES=1 eidolon-modem-start > /var/log/eidolon/modem.log 2>&1; then
    say "" "modem started"
else
    say "модем не запустился: $(grep 'stopped:' /var/log/eidolon/modem.log | tail -n 1)" \
        "the modem did not start: $(grep 'stopped:' /var/log/eidolon/modem.log | tail -n 1)"
fi
exit 0
