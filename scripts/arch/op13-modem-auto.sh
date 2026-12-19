#!/bin/sh
# op13-modem-auto: starts the modem once at boot, for Wi-Fi without a PC
# (the Wi-Fi chip takes its MAC from the modem). Run by busybox init from the
# root's /usr/lib/op13/inittab. It only acts in a boot with the EFS mode
# (OP13_EFS=1): then op13-modem-start reads the modem's EFS partitions from
# this phone read-only into RAM and serves them read-only (Isaac's yes,
# 2026-12-18). Nothing is written to the phone's storage. Without the EFS
# mode it says so and leaves the modem to op13-modem-start DIR by hand.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
RUN=/run/op13-live
MSG="$RUN/modem-auto.msg"
mkdir -p "$RUN" /var/log/op13
# say RUSSIAN ENGLISH: $MSG gets both (op13-installer state gives the screen
# the last line in its language), the kernel log the English one.
say() { printf '%s\t%s\n' "$1" "$2" >> "$MSG"; echo "op13-modem-auto: $2" > /dev/kmsg 2>/dev/null; }

[ -r /usr/lib/op13-live/efs/modules.load ] || {
    say "в этой загрузке модем только вручную (op13-modem-start)" \
        "no EFS mode in this boot: start the modem by hand (op13-modem-start DIR)"; exit 0; }
# The DSPs and the PD mapper first (op13-coproc, started by the same init).
say "жду DSP" "waiting for op13-coproc"
i=0
while [ ! -e "$RUN/coproc.done" ] && [ "$i" -lt 300 ]; do sleep 1; i=$((i + 1)); done
[ -e "$RUN/coproc.done" ] || say "DSP не готовы за 300 с, пробую всё равно" "op13-coproc did not finish in 300 s; trying anyway"
say "запускаю модем (EFS с телефона, только чтение)" "starting the modem (EFS read from this phone, read-only)"
if OP13_MODEM_YES=1 op13-modem-start > /var/log/op13/modem.log 2>&1; then
    say "" "modem started"
else
    say "модем не запустился: $(grep 'stopped:' /var/log/op13/modem.log | tail -n 1)" \
        "the modem did not start: $(grep 'stopped:' /var/log/op13/modem.log | tail -n 1)"
fi
exit 0
