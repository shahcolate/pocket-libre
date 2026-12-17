"""Run the stock Pocket 0.7 transfer handler offline. No Bluetooth or flash I/O."""

import lzma
import struct

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
)

DONE = b"APP&OT&OVER"

BASE, RAM = 0x10000000, 0x38000000
END = BASE + 0x1F0000
START = b"APP&OTA&"


def receiver_image(release):
    inner = lzma.LZMADecompressor().decompress(release[2064:], max_length=4000000)
    name, offset, size = struct.unpack_from("<16sII", inner, 544)
    if name.rstrip(b"\0") != b"app.bin":
        raise ValueError("Unexpected 0.7 package layout")
    return inner[offset : offset + size]


class Receiver:
    """Emulate the transfer callback in an already authenticated session.

    Model filesystem, heap, libc and notification calls. Stop at installer handoff.
    Addresses are specific to the pinned 0.7 firmware.
    """

    def __init__(self, image):
        self.file = bytearray()
        self.replies = []
        self.handoff = False
        self.vm = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.vm.mem_map(BASE, 0x200000)
        self.vm.mem_write(BASE, image)
        self.vm.mem_map(RAM, 0x40000)
        # Model a logged-in session, with no audio stream in progress.
        self.vm.mem_write(RAM + 0x17758, struct.pack("<I", 1))
        # Trap external calls before their first instruction.
        for off in (
            0x31420,
            0xF302C,
            0x13304,
            0x75514,
            0x75FD0,
            0xD8308,
            0xD8318,
            0xE547E,
            0xE548E,
            0xE5466,
            0x1030B0,
            0xE07AC,
            0xE1440,
            0x47FDC,
            0x48174,
            0xE54B6,
            0x103106,
            0x48258,
            0x4820C,
            0x312A0,
            0x48744,
            0xDE88,
        ):
            self.vm.hook_add(UC_HOOK_CODE, self.call, begin=BASE + off, end=BASE + off)

    def call(self, vm, address, size, user):
        off = address - BASE
        a, b, c, d = (
            vm.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
        )

        def string(ptr):
            return bytes(vm.mem_read(ptr, 64)).split(b"\0", 1)[0]

        result = 0
        if off == 0xF302C:
            result = 100  # simulated battery
        elif off == 0xD8308:
            result = RAM + (0x1000 if a == 12 else 0x2000)
        elif off == 0xE547E:
            result = len(string(a))
        elif off == 0xE548E:
            result = int(vm.mem_read(a, c) != vm.mem_read(b, c))
        elif off in (0xE5466, 0x103106):
            if off == 0x103106 and c > d:
                raise ValueError("Packet exceeds the receiver buffer")
            vm.mem_write(a, bytes(vm.mem_read(b, c)))
            result = a
        elif off == 0x1030B0:
            result = int(string(a), 10)
        elif off == 0xE54B6:
            vm.mem_write(a, bytes([b]) * c)
            result = a
        elif off == 0x47FDC:
            if string(b) != b"/SD:/ota.bin":
                raise ValueError("Unexpected staging path")
        elif off == 0x4820C:
            self.file.extend(vm.mem_read(b, c))
            result = c
        elif off == 0x48744:
            self.file.clear()
        elif off == 0x312A0:
            self.replies.append(bytes(vm.mem_read(a, b)))
        elif off == 0xDE88:
            self.handoff = True
            vm.emu_stop()
            return
        vm.reg_write(UC_ARM_REG_R0, result)
        vm.reg_write(UC_ARM_REG_PC, vm.reg_read(UC_ARM_REG_LR))

    def receive(self, packet):
        if not 0 < len(packet) <= 244 or self.handoff:
            raise ValueError("Invalid packet or transfer already complete")
        ptr = RAM + 0x3000
        self.vm.mem_write(ptr, packet.ljust(256, b"\0"))
        for reg, val in (
            (UC_ARM_REG_R0, 0),
            (UC_ARM_REG_R1, 0),
            (UC_ARM_REG_R2, ptr),
            (UC_ARM_REG_R3, len(packet)),
            (UC_ARM_REG_SP, RAM + 0x3F000),
            (UC_ARM_REG_LR, END | 1),
        ):
            self.vm.reg_write(reg, val)
        self.vm.emu_start(BASE + 0x320B1, END, count=500)
        if not self.handoff and self.vm.reg_read(UC_ARM_REG_PC) != END:
            raise RuntimeError("Emulation stopped unexpectedly")


def rehearse(image, package, width, truncate=False):
    receiver = Receiver(image)
    receiver.receive(START + str(len(package)).encode("ascii"))
    if receiver.replies != [b"MCU&OTA"]:
        raise RuntimeError(f"Unexpected start reply: {receiver.replies}")
    receiver.replies.clear()
    payload = package[:-1] if truncate else package
    count = 0
    for offset in range(0, len(payload), width):
        packet = payload[offset : offset + width]
        if packet.startswith(DONE):
            raise ValueError("Unexpected end marker in data")
        receiver.receive(packet)
        count += 1
    if receiver.file != payload or receiver.handoff:
        raise RuntimeError("Staged bytes differ or installer started early")
    receiver.receive(DONE)
    if truncate:
        if receiver.handoff or receiver.replies != [b"MCU&OT&ERR"] or receiver.file:
            raise RuntimeError("Incomplete transfer not rejected cleanly")
        print("PASS: one byte short, error returned, staged copy removed")
    elif receiver.file == package and receiver.handoff and receiver.replies == [b"MCU&OT&OVER"]:
        print(
            f"PASS: {count} packets up to {width} bytes, exact copy, installer handoff intercepted"
        )
    else:
        raise RuntimeError(f"Unexpected receiver result: {receiver.replies}")


def run(receiver, update):
    image = receiver_image(receiver)
    rehearse(image, update, 200)
    rehearse(image, update, 200, truncate=True)
