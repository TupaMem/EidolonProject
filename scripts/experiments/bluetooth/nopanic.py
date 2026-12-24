# Turn BT_CMD_KERNEL_PANIC (0xbfc1) into an ioctl number the driver rejects, in copies of the vendor libraries.
import struct, sys, pathlib
out = pathlib.Path("/tmp/nopanic"); out.mkdir(exist_ok=True)
for p in sys.argv[1:]:
    b = bytearray(open(p, "rb").read()); n = 0
    for i in range(0, len(b) - 3, 4):
        w = struct.unpack_from("<I", b, i)[0]
        if w & 0xFFFFFFE0 == 0x52800000 | (0xBFC1 << 5):  # movz wN, #0xbfc1
            struct.pack_into("<I", b, i, (w & 0x1F) | 0x52800000 | (0xBFFF << 5)); n += 1
    print(pathlib.Path(p).name, "patched", n)
    if n: (out / pathlib.Path(p).name).write_bytes(b)
