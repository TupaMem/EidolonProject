/*
 * eidolon-reboot [REASON | poweroff]
 *
 * "poweroff" turns the phone off. Otherwise restart the phone, passing REASON ("recovery", "bootloader") to the
 * kernel's reboot-mode handler when there is one. Busybox's reboot cannot
 * pass a reason. A kernel without a handler for REASON restarts normally,
 * so the worst case is the ordinary boot. A failed restart2 is reported,
 * not retried as an unreasoned restart. Used by the live-mode probes and
 * by stage 2 when the USB link never comes up, so that the next kernel can
 * show this boot's log under /sys/fs/pstore.
 */
#include <linux/reboot.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

int main(int argc, char **argv)
{
    const char *reason = argc > 1 ? argv[1] : "";

    if (strlen(reason) > 32) {
        fprintf(stderr, "eidolon-reboot: reason too long\n");
        return 2;
    }
    sync();
    if (strcmp(reason, "poweroff") == 0) {
        syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2,
                LINUX_REBOOT_CMD_POWER_OFF, NULL);
        perror("eidolon-reboot: power off");
        return 1;
    }
    if (*reason) {
        syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2,
                LINUX_REBOOT_CMD_RESTART2, reason);
        perror("eidolon-reboot: restart2");
        return 1;
    }
    syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2,
            LINUX_REBOOT_CMD_RESTART, NULL);
    perror("eidolon-reboot: restart");
    return 1;
}
