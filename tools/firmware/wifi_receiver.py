"""Offline V3 socket receiver tests. No network access or physical flash."""

import struct
from hashlib import sha256

from unicorn import UC_ARCH_RISCV, UC_HOOK_CODE, UC_MODE_RISCV32, Uc
from unicorn import riscv_const as reg

BASE = 0x80080000
SLOT = 0x80200000


def validate(image):
    magic, _, header, length = struct.unpack_from("<IIII", image)
    if (magic, header) != (0x96F3B83D, 32) or length + header + 40 != len(image):
        raise ValueError("Invalid MCUboot header")
    if (
        image[-40:-32] != bytes.fromhex("0769280010002000")
        or sha256(image[:-40]).digest() != image[-32:]
    ):
        raise ValueError("Invalid MCUboot digest")
    if b"SOC: TLSR9118" not in image or b"BOARD: TLSR9118 QFN40 EVB" not in image:
        raise ValueError("Radio mismatch")


class Radio:
    """Run the V3 parser, receive loop, buffering and response logic.
    Model RAM runtime helpers and hardware. Stop at boot request, before reboot.
    """

    def __init__(self, receiver, payload, read_size):
        self.payload = payload
        self.read_size = read_size
        self.pos = 0
        self.pending = False
        self.responses = []
        self.saved = []
        self.written = 0
        self.vm = vm = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
        vm.mem_map(BASE, 0x300000)
        vm.mem_write(BASE, receiver)
        vm.mem_map(0x100000, 0x200000)
        vm.mem_write(0x202BD4, struct.pack("<I", 0x105000))
        vm.mem_write(0x20F4D0, struct.pack("<I", 4))
        self.heap = 0x220000
        for addr in [
            0x109E18,
            0x109E32,
            0x109E0A,
            0x109E42,
            0x109E56,
            0x109E4C,
            0x105000,
            0x117D50,
            0x10631C,
            0x10DCB8,
        ]:
            vm.mem_write(
                addr,
                bytes.fromhex("67800200" if addr in (0x109E18, 0x109E32, 0x109E0A) else "67800000"),
            )
            vm.hook_add(UC_HOOK_CODE, self.external, begin=addr, end=addr)
        for off in [
            0x131B2,
            0x8F4F2,
            0x33482,
            0x33508,
            0x8F222,
            0x8F1EC,
            0x8F1A8,
            0x8F07E,
        ]:
            vm.hook_add(UC_HOOK_CODE, self.external, begin=BASE + off, end=BASE + off)

    def external(self, vm, address, size, user):
        addr = address - BASE if address >= BASE else address
        a, b, c, d = [vm.reg_read(reg.UC_RISCV_REG_A0 + i) for i in range(4)]
        ret = 0
        if addr in (0x109E18, 0x109E32, 0x109E0A):
            regs = [
                reg.UC_RISCV_REG_RA,
                reg.UC_RISCV_REG_S0,
                reg.UC_RISCV_REG_S1,
            ] + list(range(reg.UC_RISCV_REG_S2, reg.UC_RISCV_REG_S11 + 1))
            self.saved.append([(r, vm.reg_read(r)) for r in regs])
            vm.reg_write(reg.UC_RISCV_REG_PC, vm.reg_read(reg.UC_RISCV_REG_T0))
            return
        if addr in (0x109E42, 0x109E56, 0x109E4C):
            for r, v in self.saved.pop():
                vm.reg_write(r, v)
            ret = a
        elif addr == 0x117D50:
            ret = self.heap
            self.heap += a
        elif addr == 0x10631C:
            vm.mem_write(a, bytes(vm.mem_read(b, c)))
            ret = a
        elif addr == 0x33482:
            piece = self.payload[self.pos : self.pos + min(c, self.read_size)]
            ret = len(piece)
            if ret:
                vm.mem_write(b, piece)
            self.pos += ret
        elif addr == 0x33508:
            self.responses.append(bytes(vm.mem_read(b, c)))
            ret = c
        elif addr == 0x8F1A8:
            if a != 1:
                raise ValueError("Unexpected slot")
            vm.mem_write(b, struct.pack("<I", BASE + 0xBA090))
        elif addr == 0x8F222:
            if a != BASE + 0xBA090 or b != self.written or b + d > 0x180000:
                raise ValueError("Unexpected write")
            vm.mem_write(SLOT + b, bytes(vm.mem_read(c, d)))
            self.written += d
        elif addr == 0x8F07E:
            self.pending = True
            vm.emu_stop()
            return
        vm.reg_write(reg.UC_RISCV_REG_A0, ret)
        vm.reg_write(reg.UC_RISCV_REG_PC, vm.reg_read(reg.UC_RISCV_REG_RA))

    def run(self, announced_size):
        vm = self.vm
        header = struct.pack(">BHBI", 3, 5, 0, announced_size)
        vm.mem_write(0x210000, header)
        vm.reg_write(reg.UC_RISCV_REG_A0, 0x210000)
        vm.reg_write(reg.UC_RISCV_REG_SP, 0x290000)
        vm.reg_write(reg.UC_RISCV_REG_RA, 0x108000)
        vm.emu_start(BASE + 0x12B2E, 0x108000, count=2000000)
        print(
            f"Read limit {self.read_size}, staged {self.written}/{announced_size} bytes, "
            f"replies {[s.hex() for s in self.responses]}, activation requested {self.pending}"
        )
        if self.responses != [bytes.fromhex("0300020100")] or not self.pending:
            raise ValueError("Unexpected receiver behavior")
        if len(self.payload) < announced_size:
            print("WARNING: V3 also requests activation after a truncated transfer")
        if (
            self.pos != len(self.payload)
            or self.written != len(self.payload)
            or vm.mem_read(SLOT, self.written) != self.payload
        ):
            raise ValueError("Staged image differs")


def run(receiver, update):
    validate(receiver)
    validate(update)
    for image, offset in [(receiver, 0xBA090), (update, 0xD7508)]:
        if struct.unpack_from("<6I", image, offset) != (
            1,
            SLOT,
            0x180000,
            0,
            BASE,
            0x180000,
        ):
            raise ValueError("Unexpected flash layout")
    for data, width in [(update, 2048), (update, 1379), (update[:-4096], 2048)]:
        Radio(receiver, data, width).run(len(update))
