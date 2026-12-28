"""The chip's packet filter: which frames wake the phone."""
import importlib.util
import socket
import struct
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("apf", Path(__file__).resolve().parents[1] / "scripts/arch/eidolon-apf.py")
apf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(apf)

ME, OTHER, GROUP, ALL = bytes.fromhex("020000000001"), bytes.fromhex("020000000002"), bytes.fromhex("01005e000001"), b"\xff" * 6
IP = "192.168.1.127"


def run(code: bytes, frame: bytes, memory=None) -> bool:
    """The instructions eidolon-apf emits, as hardware/google/apf runs them."""
    pc, reg = 0, [0, 0]
    memory = bytearray(16) if memory is None else memory
    while pc < len(code):
        byte = code[pc]
        op, r, width = byte >> 3, byte & 1, (0, 1, 2, 4)[byte >> 1 & 3]
        imm = int.from_bytes(code[pc + 1:pc + 1 + width], "big")
        pc += 1 + width
        if op in (apf.LDB, apf.LDH, apf.LDW, apf.LDBX, apf.LDHX, apf.LDWX):
            at = imm + (reg[1] if op in (apf.LDBX, apf.LDHX, apf.LDWX) else 0)
            size = {apf.LDB: 1, apf.LDBX: 1, apf.LDH: 2, apf.LDHX: 2, apf.LDW: 4, apf.LDWX: 4}[op]
            if at + size > len(frame):
                return True   # a frame too short is let through
            reg[r] = int.from_bytes(frame[at:at + size], "big")
        elif op == apf.LI:
            reg[r] = imm
        elif op == apf.ADD:
            reg[0] += imm
        elif op in (apf.LDDW, apf.STDW):
            at = reg[1 - r] + int.from_bytes(code[pc - width:pc], "big", signed=True)
            at += len(memory)   # a negative address counts from the end
            if op == apf.LDDW:
                reg[r] = int.from_bytes(memory[at:at + 4], "big")
            else:
                memory[at:at + 4] = reg[r].to_bytes(4, "big")
        elif op == apf.EXT:
            assert imm == 13
            reg[r] = (frame[14] & 15) * 4
        elif op == apf.JMP:
            pc += imm
        else:
            value = int.from_bytes(code[pc:pc + width], "big")
            pc += width
            if {apf.JEQ: reg[0] == value, apf.JNE: reg[0] != value, apf.JSET: reg[0] & value != 0}[op]:
                pc += imm
    assert pc in (len(code), len(code) + 1), pc
    return pc == len(code)


def eth(dst: bytes, kind: int, payload: bytes) -> bytes:
    return dst + OTHER + struct.pack("!H", kind) + payload.ljust(50, b"\0")


def ip4(dst: bytes, proto: int, data: bytes) -> bytes:
    return eth(dst, 0x0800, bytes([0x45, 0]) + bytes(7) + bytes([proto]) + bytes(10) + data)


def ports(src: int, dst: int) -> bytes:
    return struct.pack("!HH", src, dst)


def arp(target: str) -> bytes:
    return eth(ALL, 0x0806, bytes(24) + socket.inet_aton(target))


def ip6(dst: bytes, proto: int, kind: int) -> bytes:
    return eth(dst, 0x86dd, bytes(6) + bytes([proto]) + bytes(33) + bytes([kind]))


class ApfTests(unittest.TestCase):
    WAKES = {
        "EAPOL": eth(ME, 0x888e, b""), "wake-on-LAN frame": eth(ALL, 0x0842, b""),
        "ARP for us": arp(IP), "TCP to us": ip4(ME, 6, ports(443, 50000)),
        "UDP to us": ip4(ME, 17, ports(53, 40000)), "DHCP": ip4(ALL, 17, ports(67, 68)),
        "wake-on-LAN UDP": ip4(ALL, 17, ports(4000, 9)),
        "magic packet to another port": ip4(ALL, 17, ports(4000, 40000) + bytes(4) + b"\xff" * 6 + ME * 16), "IPv6 solicitation": ip6(GROUP, 58, 135),
        "IPv6 to us": ip6(ME, 6, 0),
    }
    SLEEPS = {
        "ARP for another": arp("192.168.1.5"), "ping": ip4(ME, 1, b"\x08"),
        "mDNS": ip4(GROUP, 17, ports(5353, 5353)), "SSDP": ip4(GROUP, 17, ports(5000, 1900)),
        "broadcast UDP": ip4(ALL, 17, ports(137, 137)),
        "Steam's search": ip4(ALL, 17, ports(27036, 27036) + bytes(4) + b"\xff\xff\xff\xff\x21\x4c\x5f\xa0"), "IPv6 multicast": ip6(GROUP, 17, 0),
        "router advertisement to all": ip6(GROUP, 58, 134), "another ethertype": eth(ME, 0x88cc, b""),
    }

    def test_what_wakes_and_what_does_not(self) -> None:
        code = apf.program(IP)
        self.assertLess(len(code), 512)
        for name, frame in self.WAKES.items():
            self.assertTrue(run(code, frame), name)
        for name, frame in self.SLEEPS.items():
            self.assertFalse(run(code, frame), name)

    def test_counts_what_it_saw_and_dropped(self) -> None:
        code, memory = apf.program(IP, [5228]), bytearray(16)
        for frame in [*self.WAKES.values(), *self.SLEEPS.values()]:
            run(code, frame, memory)
        dropped, seen = struct.unpack(">II", memory[-8:])
        self.assertEqual(seen, len(self.WAKES) + len(self.SLEEPS))
        self.assertEqual(dropped, len(self.SLEEPS) + 1)   # and TCP from another port

    def test_no_ipv6_where_it_is_off(self) -> None:
        code = apf.program(IP, ipv6=False)
        for name, frame in self.WAKES.items():
            self.assertEqual(run(code, frame), not name.startswith("IPv6"), name)

    def test_only_the_push_servers_tcp(self) -> None:
        code = apf.program(IP, [2586, 5228])
        for port in (2586, 5228):
            self.assertTrue(run(code, ip4(ME, 6, ports(port, 40000))))
        self.assertFalse(run(code, ip4(ME, 6, ports(443, 40000))))
        self.assertTrue(run(code, ip4(ME, 17, ports(53, 40000))))


if __name__ == "__main__":
    unittest.main()
