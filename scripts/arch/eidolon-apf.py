#!/usr/bin/env python3
"""eidolon-apf: a packet filter inside the Wi-Fi chip, for a sleeping phone.

    eidolon-apf info                  the chip's APF version and program space
    eidolon-apf on [--tcp-from PORT]  load the filter; with ports, the only TCP
                                      let through is from those (a push server);
                                      with --no-ipv6 nothing by IPv6 is
    eidolon-apf off                   remove it
    eidolon-apf count                 frames the chip ran it on, and dropped
    eidolon-apf show [--tcp-from PORT]  print the program, load nothing

The chip runs the program on every frame and wakes the phone only for what it
passes (Android's APF, loaded by qcacld's vendor command). It passes what keeps
the phone reachable: EAPOL, ARP for our address, IPv6 neighbor solicitations,
DHCP, wake-on-LAN (a magic packet to any UDP port) and unicast. Other broadcast and multicast, pings and other
ethertypes are dropped. See docs/POWER.md.

The program counts in the last 8 bytes of its memory. Those can only be read
with the interpreter paused, so "count" filters nothing for a moment.
"""
import argparse
import os
import socket
import struct
import subprocess
import sys

LDB, LDH, LDW, LDBX, LDHX, LDWX, JMP, JEQ, JNE, JSET, EXT = 1, 2, 3, 4, 5, 6, 14, 15, 16, 19, 21
ADD, LI, LDDW, STDW = 7, 13, 22, 23
SEEN, DROPPED = -4, -8   # the counters, from the end of the chip's memory
PASS, DROP = "pass", "drop"


def assemble(lines):
    """[(label,), (op, imm), (jump, value, label)] to APF bytecode. Jumping to the
    end passes the frame, one past it drops it."""
    def size(ins):
        if len(ins) == 1:
            return 0
        if ins[0] in (JEQ, JNE, JSET):
            return 1 + 2 * (4 if ins[1] > 0xffff else 2)
        return 3
    at, pos = {}, 0
    for ins in lines:
        if len(ins) == 1:
            at[ins[0]] = pos
        pos += size(ins)
    at[PASS], at[DROP] = pos, pos + 1
    out = bytearray()
    for ins in lines:
        if len(ins) == 1:
            continue
        op, end = ins[0], len(out) + size(ins)
        if op in (JEQ, JNE, JSET):
            width = 4 if ins[1] > 0xffff else 2
            jump = at[ins[2]] - end
            assert jump >= 0, "jumps go forward"
            out.append(op << 3 | (3 if width == 4 else 2) << 1)
            out += jump.to_bytes(width, "big") + ins[1].to_bytes(width, "big")
        elif op == JMP:
            out.append(op << 3 | 2 << 1)
            out += (at[ins[1]] - end).to_bytes(2, "big")
        else:   # loads, "add", "li R1" and "ldm R1": R1 for the last two
            out.append(op << 3 | 2 << 1 | (1 if op in (EXT, LI) else 0))
            out += ins[1].to_bytes(2, "big", signed=ins[1] < 0)
    return bytes(out)


def count(at):
    return [(LI, 0), (LDDW, at), (ADD, 1), (STDW, at)]   # R1 = 0: the address is "at" alone


def program(ipv4, tcp_from=(), ipv6=True):
    ip_len = (EXT, 13)   # R1 = the IPv4 header's length, from the interpreter's memory
    ours = int.from_bytes(socket.inet_aton(ipv4), "big")
    lines = count(SEEN) + [
        (LDH, 12),
        (JEQ, 0x888e, PASS), (JEQ, 0x0842, PASS),
        (JEQ, 0x0806, "arp"), (JEQ, 0x0800, "ip4"), (JEQ, 0x86dd, "ip6" if ipv6 else DROP),
        (JMP, DROP),
        ("arp",), (LDW, 38), (JEQ, ours, PASS), (JMP, DROP),
        ("ip4",), (LDB, 23), (JEQ, 17, "udp"), (LDB, 0), (JSET, 1, DROP),
        (LDB, 23), (JEQ, 1, "icmp"),
    ]
    if tcp_from:
        lines += [(JNE, 6, PASS), ip_len, (LDHX, 14)] + [(JEQ, p, PASS) for p in tcp_from] + [(JMP, DROP)]
    lines += [
        (JMP, PASS),
        ("icmp",), ip_len, (LDBX, 14), (JEQ, 8, DROP), (JMP, PASS),
        ("udp",), ip_len, (LDHX, 16), (JEQ, 68, PASS), (JEQ, 9, PASS), (JEQ, 7, PASS),
        (LDB, 0), (JSET, 1, "group"), (JMP, PASS),
        # A magic packet to any other port: six bytes of ff (Steam's search begins with four).
        ("group",), (LDWX, 22), (JNE, 0xffffffff, DROP), (LDHX, 26), (JNE, 0xffff, DROP), (JMP, PASS),
        ("ip6",), (LDB, 20), (JNE, 58, "ip6other"), (LDB, 54), (JEQ, 135, PASS),
        ("ip6other",), (LDB, 0), (JSET, 1, DROP), (JMP, PASS),
    ]
    lines = [ins[:-1] + ("counted",) if len(ins) > 1 and ins[-1] == DROP else ins for ins in lines]
    return assemble(lines + [("counted",)] + count(DROPPED) + [(JMP, DROP)])


# nl80211, only what a vendor command needs.
OUI_QCA, PACKET_FILTER = 0x001374, 83
SET, GET, WRITE, READ, ENABLE, DISABLE = 1, 2, 3, 4, 5, 6
A_SUBCMD, A_VERSION, A_ID, A_SIZE, A_OFFSET, A_PROGRAM, A_PROG_LEN = 1, 2, 3, 4, 5, 6, 7


def attr(kind, data):
    if isinstance(data, int):
        data = struct.pack("=I", data)
    return struct.pack("=HH", 4 + len(data), kind) + data + bytes(-len(data) % 4)


def attrs(data):
    out = {}
    while len(data) >= 4:
        length, kind = struct.unpack_from("=HH", data)
        if length < 4:
            break
        out[kind & 0x3fff] = data[4:length]
        data = data[length + 3 & ~3:]
    return out


def talk(sock, family, cmd, payload):
    """One request: the replies' attributes, up to the kernel's acknowledgement."""
    body = struct.pack("=BBH", cmd, 1, 0) + payload
    sock.send(struct.pack("=IHHII", 16 + len(body), family, 1 | 4, 1, 0) + body)
    got = {}
    while True:
        data = sock.recv(65536)
        while len(data) >= 16:
            length, kind = struct.unpack_from("=IH", data)
            if kind == 2:
                error = struct.unpack_from("=i", data, 16)[0]
                if error:
                    raise OSError(-error, os.strerror(-error))
                return got
            got.update(attrs(data[20:length]))
            data = data[length + 3 & ~3:]


def vendor(interface, request):
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 16)
    sock.settimeout(10)
    family = struct.unpack("=H", talk(sock, 16, 3, attr(2, b"nl80211\0"))[1][:2])[0]
    reply = talk(sock, family, 103, attr(3, socket.if_nametoindex(interface)) + attr(195, OUI_QCA)
                 + attr(196, PACKET_FILTER) + attr(197 | 0x8000, request))
    return attrs(reply.get(197, b""))


def paused(interface, request):
    """The chip's memory is closed while the interpreter runs."""
    vendor(interface, attr(A_SUBCMD, DISABLE))
    try:
        return vendor(interface, request)
    finally:
        vendor(interface, attr(A_SUBCMD, ENABLE))


def address(interface):
    out = subprocess.run(["ip", "-4", "-o", "addr", "show", interface], capture_output=True, text=True).stdout.split()
    if "inet" not in out:
        sys.exit(f"eidolon-apf: {interface} has no IPv4 address")
    return out[out.index("inet") + 1].split("/")[0]


def main():
    p = argparse.ArgumentParser(prog="eidolon-apf")
    p.add_argument("what", choices=["info", "on", "off", "show", "count"])
    p.add_argument("--interface", default="wlan0")
    p.add_argument("--tcp-from", type=int, action="append", default=[], metavar="PORT")
    p.add_argument("--no-ipv6", action="store_true")
    a = p.parse_args()
    if a.what == "show":
        print(program(address(a.interface), a.tcp_from, not a.no_ipv6).hex())
        return
    info = vendor(a.interface, attr(A_SUBCMD, GET))
    version, space = (struct.unpack("=I", info[k])[0] for k in (A_VERSION, A_SIZE))
    if a.what == "info":
        print(f"APF version {version}, {space} bytes of program")
    elif a.what == "count":
        data = paused(a.interface, attr(A_SUBCMD, READ) + attr(A_OFFSET, space - 8) + attr(A_SIZE, 8))[A_PROGRAM]
        dropped, seen = struct.unpack(">II", data[:8])
        print(f"{seen} frames seen, {dropped} dropped")
    elif a.what == "off":
        vendor(a.interface, attr(A_SUBCMD, SET) + attr(A_SIZE, 0))
    else:
        code = program(address(a.interface), a.tcp_from, not a.no_ipv6)
        if version < 4 or len(code) > space - 8:
            sys.exit(f"eidolon-apf: the chip has APF {version} with {space} bytes, the program needs {len(code)}")
        vendor(a.interface, attr(A_SUBCMD, SET) + attr(A_ID, 0) + attr(A_SIZE, len(code))
               + attr(A_OFFSET, 0) + attr(A_PROGRAM, code))
        if version > 2:   # older chips have no memory to count in
            paused(a.interface, attr(A_SUBCMD, WRITE) + attr(A_PROG_LEN, len(code))
                   + attr(A_OFFSET, space - 8) + attr(A_PROGRAM, bytes(8)))
        print(f"filter loaded, {len(code)} bytes")


if __name__ == "__main__":
    main()
