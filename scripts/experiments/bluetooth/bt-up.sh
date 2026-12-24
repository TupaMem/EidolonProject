#!/bin/bash
# Bring Bluetooth up on the phone (experiment, see README.md).
A=/usr/lib/eidolon/eidolon-android-mini
X() { nsenter -t 1 -a env PATH=/system/bin:/usr/local/bin:/usr/bin $A exec "$@"; }
sp=$(pgrep -x servicemanager | head -1)
R=/proc/$sp/root
if [ ! -d $R/vendor/bt_firmware/image ]; then
    X /system/bin/mount -t tmpfs -o mode=755 tmpfs /vendor/bt_firmware
    m=$(mktemp -d); mount -t vfat -o ro /dev/disk/by-partlabel/bluetooth_a $m
    cp -r $m/image $R/vendor/bt_firmware/; chmod -R a+rX $R/vendor/bt_firmware/image; umount $m; rmdir $m
fi
if [ ! -f $R/vendor/firmware_mnt/image/tmel_peach_20.elf ]; then
    mkdir -p /tmp/tmel; f=$(find /usr/lib/firmware -name "tmel_peach*" | head -20)
    if [ -z "$f" ]; then m=$(mktemp -d); mount -t vfat -o ro /dev/disk/by-partlabel/modem_a $m; cp $m/image/tmel_peach* /tmp/tmel/; umount $m; rmdir $m; else cp $f /tmp/tmel/; fi
    ls $R/vendor/firmware_mnt/image >/dev/null 2>&1 || X /system/bin/mount -t tmpfs -o mode=755 tmpfs /vendor/firmware_mnt
    mkdir -p $R/vendor/firmware_mnt/image; cp /tmp/tmel/* $R/vendor/firmware_mnt/image/; chmod -R a+rX $R/vendor/firmware_mnt/image
fi
echo "tmel: $(ls $R/vendor/firmware_mnt/image | grep tmel | tr "\n" " ")"
echo "fw files: $(ls $R/vendor/bt_firmware/image | wc -l)"
X /system/bin/setprop ctl.stop vendor.bluetooth-aidl-qti; sleep 3
X /system/bin/logcat -c
mkdir -p $R/data/vendor/bluetooth $R/data/vendor/ssrdump
chmod 770 $R/data/vendor/bluetooth $R/data/vendor/ssrdump
L=/vendor/lib64/hw/android.hardware.bluetooth@1.0-impl-qti.so
[ -f /tmp/nopanic/android.hardware.bluetooth@1.0-impl-qti.so ] ||
    python3 -I "$(dirname "$0")/nopanic.py" /run/eidolon/android/rootfs$L
cp /tmp/nopanic/android.hardware.bluetooth@1.0-impl-qti.so $R/data/local/tmp/bt-impl.so; chmod 644 $R/data/local/tmp/bt-impl.so
cmp -s $R$L $R/data/local/tmp/bt-impl.so || X /system/bin/mount --bind /data/local/tmp/bt-impl.so $L
cmp -s $R$L /tmp/nopanic/android.hardware.bluetooth@1.0-impl-qti.so || { echo "patched library not in place, stopping"; exit 1; }
cp /tmp/btbridge.jar $R/data/local/tmp/; chmod 644 $R/data/local/tmp/btbridge.jar
systemctl stop eidolon-bt eidolon-bt-hal 2>/dev/null
systemctl reset-failed eidolon-bt eidolon-bt-hal 2>/dev/null
# Android's own stack must let go of the chip: the HAL takes one client.
X /system/bin/cmd bluetooth_manager disable; X /system/bin/cmd bluetooth_manager wait-for-state:STATE_OFF
X /system/bin/settings put global bluetooth_on 0
X /system/bin/setprop ctl.stop vendor.bluetooth-aidl-qti; sleep 3
systemd-run --collect --unit eidolon-bt-hal nsenter -t 1 -a env PATH=/system/bin:/usr/bin $A exec /vendor/bin/hw/android.hardware.bluetooth@aidl-service-qti
sleep 5
systemd-run --collect --unit eidolon-bt python3 -u /usr/local/lib/eidolon-bt.py
sleep 30
journalctl -u eidolon-bt --since -40s -o cat --no-pager | cut -c1-200 | tail -8
ls /sys/class/bluetooth
systemctl start bluetooth; sleep 3
timeout 10 bluetoothctl show | head -8
timeout 10 bluetoothctl power on; sleep 2
timeout 20 bluetoothctl --timeout 12 scan on | grep -c "NEW.*Device"
timeout 10 bluetoothctl show | grep -E "Powered|Controller" 
