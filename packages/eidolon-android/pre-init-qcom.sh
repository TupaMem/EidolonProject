# Sourced by eidolon-android-mini in the container's mount namespace, before
# init starts, for profile qcom. $N is Android's root, $W the work folder.
# Files of the phone's own partitions the sensor and Bluetooth HALs need, copied
# to RAM (the partitions are only read) before any service starts: the sensor
# DSP reads its calibration once, when its first daemon comes.
slot="$(cat /proc/cmdline /proc/bootconfig 2>/dev/null | tr -d ' "' | sed -n 's/.*androidboot.slot_suffix=\(_[ab]\).*/\1/p' | head -n 1)"
from_part() {  # LABEL TYPE OPTIONS FROM TO: copy FROM of the partition to TO
    dev="/dev/disk/by-partlabel/$1"
    [ -b "$dev" ] || return 0
    m="$(mktemp -d)"
    blockdev --setro "$dev" 2>/dev/null || true
    if mount -t "$2" -o "$3" "$dev" "$m"; then
        mkdir -p "$5"
        cp -R "$m"/$4 "$5/" || echo "eidolon-android-mini: cannot copy $4 of $1" >&2
        chmod -R a+rX "$5"
        umount "$m"
    fi
    rmdir "$m"
}
# init mounts its own tmpfs on /mnt, so the calibration waits in /data and init
# binds it into place before any service starts.
from_part persist ext4 ro,noload sensors "$N/data/vendor/persist"
mkdir -p "$N/data/vendor/persist" "$N/data/vendor/sensors/scripts" "$N/data/vendor/sensors/diag_cfg"
chown -R 1000:1000 "$N/data/vendor/persist" "$N/data/vendor/sensors"
chmod 0777 "$N/data/vendor/sensors"
cat >> "$W/rc/framework.rc" <<'RC'

on post-fs-data
    mkdir /mnt/vendor 0755 root root
    mkdir /mnt/vendor/persist 0771 root system
    mount none /data/vendor/persist /mnt/vendor/persist bind
RC
if [ -d "$N/vendor/bt_firmware" ]; then
    mount -t tmpfs -o mode=0755 bt_firmware "$N/vendor/bt_firmware"
    from_part "bluetooth$slot" vfat ro image "$N/vendor/bt_firmware"
fi
if [ -d "$N/vendor/firmware_mnt" ]; then
    mount -t tmpfs -o mode=0755 firmware_mnt "$N/vendor/firmware_mnt"
    from_part "modem$slot" vfat ro 'image/tmel_*' "$N/vendor/firmware_mnt/image"
fi
# Without this folder the Bluetooth HAL cannot store its calibration, and then
# it panics the kernel. The call that does so is patched out of a copy of its
# library; if that fails the library is hidden, so the HAL does not run at all.
mkdir -p "$N/data/vendor/bluetooth" "$N/data/vendor/ssrdump"
chown 1002:1002 "$N/data/vendor/bluetooth" "$N/data/vendor/ssrdump"
chmod 0770 "$N/data/vendor/bluetooth" "$N/data/vendor/ssrdump"
bt_lib="$N/vendor/lib64/hw/android.hardware.bluetooth@1.0-impl-qti.so"
if [ -f "$bt_lib" ]; then
    if python3 -I - "$bt_lib" "$W/bt-impl.so" <<'PY'
import struct, sys
b = bytearray(open(sys.argv[1], "rb").read())
found = 0
for i in range(0, len(b) - 3, 4):
    w = struct.unpack_from("<I", b, i)[0]
    if w & 0xFFFFFFE0 == 0x52800000 | 0xBFC1 << 5:  # movz wN, #BT_CMD_KERNEL_PANIC
        struct.pack_into("<I", b, i, w & 0x1F | 0x52800000 | 0xBFFF << 5)
        found += 1
if not found:
    sys.exit("no BT_CMD_KERNEL_PANIC call found")
open(sys.argv[2], "wb").write(b)
PY
    then chmod 0644 "$W/bt-impl.so"; mount --bind "$W/bt-impl.so" "$bt_lib"
    else
        echo "eidolon-android-mini: Bluetooth stays off: its HAL could not be patched" >&2
        mount --bind /dev/null "$bt_lib"
    fi
fi
