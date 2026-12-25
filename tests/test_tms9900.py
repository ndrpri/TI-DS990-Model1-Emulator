#!/usr/bin/env python3
"""Test ISA unitari del core TMS9900.

I valori attesi sono ricavati dal manuale TI 9900 Family Systems Design
(cap. 6, Instruction Set) e riscontrati con il comportamento di MAME 0.285
(src/devices/cpu/tms9900/tms9900.cpp).

Esecuzione:
    python3 -m unittest discover -s progetti/Emulatore-DS990/tests -v
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "emulatore"))
from tms9900 import CPU, AGT, C, CRU_MASK, EQ, IM, LGT, OP, OV, X  # noqa: E402


class TestBus:
    """Bus di test: RAM piatta da 64K (byte), CRU a 4096 bit, ext op."""

    def __init__(self):
        self.ram = bytearray(65536)
        self.cru = [0] * 4096
        self.cru_ops = []
        self.ext_ops = []

    def read_word(self, addr: int) -> int:
        a = addr & 0xFFFE
        return (self.ram[a] << 8) | self.ram[a + 1]

    def read_byte(self, addr: int) -> int:
        return self.ram[addr & 0xFFFF]

    def write_word(self, addr: int, value: int) -> None:
        a = addr & 0xFFFE
        self.ram[a] = (value >> 8) & 0xFF
        self.ram[a + 1] = value & 0xFF

    def write_byte(self, addr: int, value: int) -> None:
        self.ram[addr & 0xFFFF] = value & 0xFF

    def cru_in(self, bit: int) -> int:
        return self.cru[bit & CRU_MASK]

    def cru_out(self, bit: int, value: int) -> None:
        bit &= CRU_MASK
        value &= 1
        self.cru[bit] = value
        self.cru_ops.append((bit, value))

    def external_op(self, code: int) -> None:
        self.ext_ops.append(code)


class Base(unittest.TestCase):
    def setUp(self):
        self.bus = TestBus()
        self.cpu = CPU(self.bus)
        self.cpu.wp = 0x0100
        self.cpu.pc = 0x1000
        self.cpu.st = 0

    # helper memoria
    def put(self, addr: int, *words: int) -> None:
        for i, w in enumerate(words):
            self.bus.write_word(addr + 2 * i, w)

    def put_bytes(self, addr: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.bus.write_byte(addr + i, b)

    def run1(self, op: int, *extra: int) -> None:
        self.put(0x1000, op, *extra)
        self.cpu.pc = 0x1000
        self.cpu.step()

    def run_at(self, addr: int, *words: int) -> None:
        self.put(addr, *words)
        self.cpu.pc = addr
        self.cpu.step()


def f1(op: int, td: int, d: int, ts: int, s: int) -> int:
    return (op & 0xF000) | ((td & 3) << 10) | ((d & 0xF) << 6) | ((ts & 3) << 4) | (s & 0xF)


class TestCicli(Base):
    def test_indirizzamento_e_istruzioni_a_durata_variabile(self):
        self.cpu.cicli = 0
        self.run1(0x0202, 0x3000)  # LI R2
        self.assertEqual(self.cpu.cicli, 12)
        self.run1(f1(0xD000, 3, 2, 0, 1))  # MOVB R1,*R2+
        self.assertEqual(self.cpu.cicli, 32)
        self.run1(0x1000)  # JMP con spostamento nullo, condizione vera
        self.assertEqual(self.cpu.cicli, 42)
        self.cpu.w(0, 3)
        self.run1(0x0901)  # SRL R1,R0
        self.assertEqual(self.cpu.cicli, 68)


class TestVectorsAndControl(Base):
    def test_load_vector(self):
        self.put(0xFFFC, 0x0200, 0xFF7E)
        self.cpu.wp = 0x0300
        self.cpu.pc = 0x1234
        self.cpu.st = 0x0005
        self.cpu.load()
        self.assertEqual((self.cpu.wp, self.cpu.pc, self.cpu.st), (0x0200, 0xFF7E, 0x0005))
        # R13/R14/R15 del nuovo workspace ricevono old WP, old PC, ST
        self.assertEqual(self.bus.read_word(0x0200 + 26), 0x0300)
        self.assertEqual(self.bus.read_word(0x0200 + 28), 0x1234)
        self.assertEqual(self.bus.read_word(0x0200 + 30), 0x0005)

    def test_load_vector_masks_wp_pc(self):
        self.put(0xFFFC, 0x0201, 0xFF7F)
        self.cpu.load()
        self.assertEqual(self.cpu.wp, 0x0200)
        self.assertEqual(self.cpu.pc, 0xFF7E)

    def test_reset_vector(self):
        self.put(0x0000, 0x0800, 0x1001)
        self.cpu.st = 0xFFFF
        self.cpu.reset()
        self.assertEqual(self.cpu.wp, 0x0800)
        self.assertEqual(self.cpu.pc, 0x1000)
        self.assertEqual(self.cpu.st, 0)

    def test_interrupt_vector(self):
        self.put(6 * 4, 0x0900, 0x2000)  # livello 6
        self.cpu.st = 0x000F
        self.cpu.interrupt(6)
        self.assertEqual((self.cpu.wp, self.cpu.pc), (0x0900, 0x2000))
        self.assertEqual(self.cpu.st & IM, 5)
        self.assertEqual(self.bus.read_word(0x0900 + 26), 0x0100)
        self.assertEqual(self.bus.read_word(0x0900 + 28), 0x1000)
        self.assertEqual(self.bus.read_word(0x0900 + 30), 0x000F)

    def test_external_ops(self):
        for op, code in ((0x0360, 3), (0x03A0, 5), (0x03C0, 6), (0x03E0, 7)):
            self.run1(op)
            self.assertEqual(self.bus.ext_ops[-1], code)
            self.assertFalse(self.cpu.fermo)
        self.run1(0x0340)
        self.assertEqual(self.bus.ext_ops[-1], 2)
        self.assertTrue(self.cpu.fermo)
        self.assertFalse(self.cpu.step())
        self.cpu.riprendi()
        self.assertFalse(self.cpu.fermo)


class TestImmediateFormats(Base):
    def test_li_lae(self):
        self.run1(0x0201, 0x0000)
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & EQ)
        self.run1(0x0201, 0x8000)
        self.assertTrue(self.cpu.st & LGT)
        self.assertFalse(self.cpu.st & AGT)
        self.run1(0x0201, 0x0001)
        self.assertTrue(self.cpu.st & LGT and self.cpu.st & AGT)

    def test_ai_flags(self):
        self.cpu.w(1, 0x7FFF)
        self.run1(0x0221, 0x0001)
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertTrue(self.cpu.st & OV and self.cpu.st & LGT and not (self.cpu.st & AGT))
        self.cpu.w(1, 0xFFFF)
        self.run1(0x0221, 0x0001)
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & EQ)
        self.cpu.w(1, 0x8000)
        self.run1(0x0221, 0x8000)
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & OV and self.cpu.st & EQ)

    def test_andi_ori_preserve_co(self):
        self.cpu.w(1, 0x1234)
        self.cpu.st = C | OV
        self.run1(0x0241, 0x00FF)
        self.assertEqual(self.cpu.r(1), 0x0034)
        self.assertTrue(self.cpu.st & C and self.cpu.st & OV)
        self.cpu.st = 0
        self.run1(0x0261, 0xFF00)
        self.assertEqual(self.cpu.r(1), 0xFF34)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))

    def test_ci(self):
        # Semantica manuale 9900: CI confronta il registro con l'immediato.
        # Esempio manuale: CI R9,>F330 con R9=2183 -> LGT=0, AGT=1, EQ=0.
        self.cpu.w(9, 2183)
        self.run1(0x0289, 0xF330)
        self.assertFalse(self.cpu.st & LGT)
        self.assertTrue(self.cpu.st & AGT)
        self.assertFalse(self.cpu.st & EQ)
        self.cpu.w(1, 3)
        self.run1(0x0281, 5)
        self.assertFalse(self.cpu.st & LGT)
        self.assertFalse(self.cpu.st & AGT)
        self.assertFalse(self.cpu.st & EQ)
        self.cpu.w(1, 7)
        self.run1(0x0281, 5)
        self.assertTrue(self.cpu.st & LGT and self.cpu.st & AGT and not (self.cpu.st & EQ))
        self.cpu.w(1, 5)
        self.run1(0x0281, 5)
        self.assertTrue(self.cpu.st & EQ)
        self.cpu.w(1, 1)
        self.run1(0x0281, 0x8000)
        self.assertFalse(self.cpu.st & LGT)
        self.assertTrue(self.cpu.st & AGT)

    def test_stwp_stst_lwpi_limi(self):
        self.run1(0x02A2)
        self.assertEqual(self.cpu.r(2), 0x0100)
        self.cpu.st = 0xABCD
        self.run1(0x02C2)
        self.assertEqual(self.cpu.r(2), 0xABCD)
        self.run1(0x02E0, 0x0301)
        self.assertEqual(self.cpu.wp, 0x0300)
        self.cpu.st = 0xFFF5
        self.run1(0x0300, 0x000A)
        self.assertEqual(self.cpu.st, 0xFFFA)


class TestFormat1(Base):
    def test_mov_and_movb(self):
        self.cpu.w(1, 0x8000)
        self.cpu.w(2, 0x1234)
        self.run1(f1(0xC000, 0, 2, 0, 1))  # MOV R1,R2
        self.assertEqual(self.cpu.r(2), 0x8000)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))
        # MOVB R1,R2: byte alto, low byte preservato
        self.cpu.w(1, 0x7F00)
        self.cpu.w(2, 0x1234)
        self.run1(f1(0xD000, 0, 2, 0, 1))
        self.assertEqual(self.cpu.r(2), 0x7F34)
        self.assertTrue(self.cpu.st & OP)  # 0x7F = 7 bit a 1 (dispari)
        self.assertTrue(self.cpu.st & LGT and self.cpu.st & AGT)
        # MOVB verso memoria dispari: scrive il byte basso, high preservato
        self.bus.write_word(0x2000, 0xAABB)
        self.cpu.w(3, 0x2001)
        self.run1(f1(0xD000, 1, 3, 0, 1))  # MOVB R1,*R3
        self.assertEqual(self.bus.read_word(0x2000), 0xAA7F)

    def test_add_sub_word_byte(self):
        self.cpu.w(1, 0x7FFF)
        self.cpu.w(2, 0x0001)
        self.run1(f1(0xA000, 0, 2, 0, 1))  # A R1,R2
        self.assertEqual(self.cpu.r(2), 0x8000)
        self.assertTrue(self.cpu.st & OV and not (self.cpu.st & C))

        self.cpu.w(1, 0x0100)
        self.cpu.w(2, 0x8000)
        self.run1(f1(0x6000, 0, 2, 0, 1))  # S R1,R2: 0x8000 - 0x0100
        self.assertEqual(self.cpu.r(2), 0x7F00)
        self.assertTrue(self.cpu.st & C and self.cpu.st & OV)

        # AB: 0x7F + 0x01 = 0x80 in alto, OV, OP dispari
        self.cpu.w(1, 0x7F00)
        self.cpu.w(2, 0x0100)
        self.run1(f1(0xB000, 0, 2, 0, 1))
        self.assertEqual(self.cpu.r(2) & 0xFF00, 0x8000)
        self.assertTrue(self.cpu.st & OV and self.cpu.st & LGT and not (self.cpu.st & AGT))
        self.assertTrue(self.cpu.st & OP)

        # SB: 0x10 - 0x01 = 0x0F, C=1 (nessun prestito)
        self.cpu.w(1, 0x0100)
        self.cpu.w(2, 0x1000)
        self.run1(f1(0x7000, 0, 2, 0, 1))
        self.assertEqual(self.cpu.r(2) & 0xFF00, 0x0F00)
        self.assertTrue(self.cpu.st & C)
        self.assertFalse(self.cpu.st & OV)

    def test_sb_parity(self):
        self.cpu.w(1, 0x0100)
        self.cpu.w(2, 0x1000)
        self.run1(f1(0x7000, 0, 2, 0, 1))
        self.assertEqual(self.cpu.r(2) & 0xFF00, 0x0F00)
        self.assertFalse(self.cpu.st & OP)  # 0x0F = 1111: 4 bit, parita' pari

    def test_compare(self):
        # C: sorgente 5, destinazione 3 -> LGT|AGT
        self.cpu.w(1, 5)
        self.cpu.w(2, 3)
        self.run1(f1(0x8000, 0, 2, 0, 1))
        self.assertTrue(self.cpu.st & LGT and self.cpu.st & AGT and not (self.cpu.st & EQ))
        # CB esempio manuale: 0x7F vs 0xFF -> LGT=0, AGT=1, EQ=0, OP=1
        self.cpu.w(1, 0x7F00)
        self.cpu.w(2, 0xFF00)
        self.run1(f1(0x9000, 0, 2, 0, 1))
        self.assertFalse(self.cpu.st & LGT)
        self.assertTrue(self.cpu.st & AGT)
        self.assertFalse(self.cpu.st & EQ)
        self.assertTrue(self.cpu.st & OP)

    def test_szc_soc(self):
        self.cpu.w(1, 0x00F0)
        self.cpu.w(2, 0x1234)
        self.run1(f1(0x4000, 0, 2, 0, 1))  # SZC
        self.assertEqual(self.cpu.r(2), 0x1204)
        self.cpu.w(1, 0x00F0)
        self.run1(f1(0xE000, 0, 2, 0, 1))  # SOC
        self.assertEqual(self.cpu.r(2), 0x12F4)
        # SZCB/SOCB
        self.cpu.w(1, 0x0F00)
        self.cpu.w(2, 0xF000)
        self.run1(f1(0x5000, 0, 2, 0, 1))
        self.assertEqual(self.cpu.r(2) & 0xFF00, 0xF000)
        self.cpu.w(1, 0x0F00)
        self.cpu.w(2, 0x1000)
        self.run1(f1(0xF000, 0, 2, 0, 1))
        self.assertEqual(self.cpu.r(2) & 0xFF00, 0x1F00)


class TestBranches(Base):
    def _cond(self, code: int, st: int) -> bool:
        self.cpu.st = st
        self.cpu.pc = 0x2000
        self.run_at(0x2000, code | 0x02)  # salta di +4 se vera
        return self.cpu.pc == 0x2006

    def test_conditions(self):
        # JLT = !(AGT|EQ); JLE = !LGT; JEQ; JHE = LGT|EQ; JGT=AGT; JNE=!EQ
        # JNC=!C; JOC=C; JNO=!OV; JL=!(LGT|EQ); JH=LGT; JOP=OP
        self.assertTrue(self._cond(0x1100, 0))            # JLT
        self.assertFalse(self._cond(0x1100, EQ))
        self.assertTrue(self._cond(0x1200, AGT))           # JLE
        self.assertFalse(self._cond(0x1200, LGT))
        self.assertTrue(self._cond(0x1300, EQ))            # JEQ
        self.assertFalse(self._cond(0x1300, 0))
        self.assertTrue(self._cond(0x1400, LGT))           # JHE
        self.assertTrue(self._cond(0x1500, AGT))           # JGT
        self.assertFalse(self._cond(0x1500, EQ))
        self.assertTrue(self._cond(0x1600, 0))             # JNE
        self.assertTrue(self._cond(0x1700, 0))             # JNC
        self.assertFalse(self._cond(0x1700, C))
        self.assertTrue(self._cond(0x1800, C))             # JOC
        self.assertTrue(self._cond(0x1900, 0))             # JNO
        self.assertTrue(self._cond(0x1A00, AGT))           # JL: !(LGT|EQ)
        self.assertFalse(self._cond(0x1A00, LGT))
        self.assertTrue(self._cond(0x1B00, LGT))           # JH
        self.assertTrue(self._cond(0x1C00, OP))            # JOP

    def test_jmp_negative(self):
        self.run_at(0x2000, 0x1000 | 0xFF)  # JMP $
        self.assertEqual(self.cpu.pc, 0x2000)
        self.run_at(0x2000, 0x1000 | 0x80)  # disp -128 -> -256
        self.assertEqual(self.cpu.pc, (0x2002 - 256) & 0xFFFE)


class TestShift(Base):
    def test_shift_right_left_rotate(self):
        self.cpu.w(1, 0x8000)
        self.run1(0x0800 | (4 << 4) | 1)  # SRA R1,4
        self.assertEqual(self.cpu.r(1), 0xF800)
        self.assertFalse(self.cpu.st & C)
        self.cpu.w(1, 0x000F)
        self.run1(0x0900 | (4 << 4) | 1)  # SRL R1,4
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & EQ)
        self.cpu.w(1, 0x4000)
        self.run1(0x0A00 | (1 << 4) | 1)  # SLA R1,1
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertFalse(self.cpu.st & C)
        self.assertTrue(self.cpu.st & OV)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))
        self.cpu.w(1, 0xC000)
        self.run1(0x0A00 | (1 << 4) | 1)
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertTrue(self.cpu.st & C)
        self.assertFalse(self.cpu.st & OV)  # segno resta 1
        self.cpu.w(1, 0x0001)
        self.run1(0x0B00 | (1 << 4) | 1)  # SRC R1,1
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertTrue(self.cpu.st & C)

    def test_shift_count_from_r0(self):
        self.cpu.w(0, 0x0003)
        self.cpu.w(1, 0x0010)
        self.run1(0x0900 | (0 << 4) | 1)
        self.assertEqual(self.cpu.r(1), 0x0002)
        self.cpu.w(0, 0)
        self.cpu.w(1, 0xFFFF)
        self.run1(0x0900 | (0 << 4) | 1)
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & EQ)


class TestFormat6(Base):
    def test_no_status_instructions(self):
        for op, expected in ((0x04C1, 0), (0x0701, 0xFFFF)):
            self.cpu.w(1, 0x1234)
            self.cpu.st = LGT | C | OV
            self.run1(op)
            self.assertEqual(self.cpu.r(1), expected)
            self.assertEqual(self.cpu.st, LGT | C | OV)
        self.cpu.w(1, 0x1234)
        self.cpu.st = LGT | C | OV
        self.run1(0x06C1)  # SWPB
        self.assertEqual(self.cpu.r(1), 0x3412)
        self.assertEqual(self.cpu.st, LGT | C | OV)

    def test_inv_neg_abs(self):
        self.cpu.w(1, 0x00FF)
        self.run1(0x0541)  # INV
        self.assertEqual(self.cpu.r(1), 0xFF00)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))
        # NEG 0
        self.cpu.w(1, 0)
        self.cpu.st = 0
        self.run1(0x0501)
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & EQ and not (self.cpu.st & OV))
        # NEG 1
        self.cpu.w(1, 1)
        self.run1(0x0501)
        self.assertEqual(self.cpu.r(1), 0xFFFF)
        self.assertFalse(self.cpu.st & C)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))
        # NEG 0x8000
        self.cpu.w(1, 0x8000)
        self.run1(0x0501)
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertTrue(self.cpu.st & OV and not (self.cpu.st & C))
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))
        # ABS 0x8000
        self.cpu.w(1, 0x8000)
        self.run1(0x0741)
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertTrue(self.cpu.st & OV and not (self.cpu.st & C))
        # ABS -2 -> 2, LAE calcolato sul valore originale negativo
        self.cpu.w(1, 0xFFFE)
        self.run1(0x0741)
        self.assertEqual(self.cpu.r(1), 2)
        self.assertFalse(self.cpu.st & OV or self.cpu.st & C)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))

    def test_inc_dec(self):
        self.cpu.w(1, 0x7FFF)
        self.run1(0x0581)  # INC
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertTrue(self.cpu.st & OV and not (self.cpu.st & C))
        self.cpu.w(1, 0x7FFE)
        self.run1(0x05C1)  # INCT
        self.assertEqual(self.cpu.r(1), 0x8000)
        self.assertTrue(self.cpu.st & OV and not (self.cpu.st & C))
        self.cpu.w(1, 0xFFFE)
        self.run1(0x05C1)
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & EQ and not (self.cpu.st & OV))
        self.cpu.w(1, 1)
        self.run1(0x0601)  # DEC
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & EQ)
        self.cpu.w(1, 0)
        self.run1(0x0601)
        self.assertEqual(self.cpu.r(1), 0xFFFF)
        self.assertFalse(self.cpu.st & C)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))
        self.cpu.w(1, 0x8000)
        self.run1(0x0601)
        self.assertEqual(self.cpu.r(1), 0x7FFF)
        self.assertTrue(self.cpu.st & OV)
        self.cpu.w(1, 0x8001)
        self.run1(0x0641)  # DECT
        self.assertEqual(self.cpu.r(1), 0x7FFF)
        self.assertTrue(self.cpu.st & OV)
        self.cpu.w(1, 2)
        self.run1(0x0641)
        self.assertEqual(self.cpu.r(1), 0)
        self.assertTrue(self.cpu.st & C and self.cpu.st & EQ)


class TestFormats39(Base):
    def test_coc_czc_xor(self):
        self.cpu.w(1, 0x000F)
        self.cpu.w(2, 0x00FF)
        self.run1(0x2000 | (2 << 6) | 1)  # COC R1,R2
        self.assertTrue(self.cpu.st & EQ)
        self.run1(0x2400 | (2 << 6) | 1)  # CZC R1,R2
        self.assertFalse(self.cpu.st & EQ)
        self.cpu.w(1, 0x000F)
        self.cpu.w(2, 0x00F0)
        self.run1(0x2000 | (2 << 6) | 1)
        self.assertFalse(self.cpu.st & EQ)
        self.run1(0x2400 | (2 << 6) | 1)
        self.assertTrue(self.cpu.st & EQ)
        self.cpu.st = 0
        self.cpu.w(1, 0xAAAA)
        self.cpu.w(2, 0x5555)
        self.run1(0x2800 | (2 << 6) | 1)  # XOR R1,R2
        self.assertEqual(self.cpu.r(2), 0xFFFF)
        self.assertTrue(self.cpu.st & LGT and not (self.cpu.st & AGT))
        self.cpu.w(1, 0xFFFF)
        self.cpu.w(2, 0xFFFF)
        self.run1(0x2800 | (2 << 6) | 1)
        self.assertEqual(self.cpu.r(2), 0)
        self.assertTrue(self.cpu.st & EQ)

    def test_xop(self):
        self.put(0x40 + 4 * 2, 0x0500, 0x0600)  # XOP 2
        self.cpu.w(1, 0x3000)
        self.cpu.st = 0x000A
        self.run1(0x2C00 | (2 << 6) | (1 << 4) | 1)  # XOP *R1,2
        self.assertEqual(self.cpu.wp, 0x0500)
        self.assertEqual(self.cpu.pc, 0x0600)
        self.assertEqual(self.bus.read_word(0x0500 + 22), 0x3000)  # R11 = EA
        self.assertEqual(self.bus.read_word(0x0500 + 26), 0x0100)  # old WP
        self.assertEqual(self.bus.read_word(0x0500 + 28), 0x1002)  # old PC dopo fetch
        self.assertEqual(self.bus.read_word(0x0500 + 30), 0x000A)  # old ST
        self.assertTrue(self.cpu.st & X)

    def test_mpy_div(self):
        self.cpu.w(1, 0xFFFF)
        self.cpu.w(2, 0xFFFF)
        self.cpu.st = LGT | C
        self.run1(0x3800 | (2 << 6) | 1)  # MPY R1,R2
        self.assertEqual(self.cpu.r(2), 0xFFFE)
        self.assertEqual(self.cpu.r(3), 0x0001)
        self.assertEqual(self.cpu.st, LGT | C)
        self.cpu.w(1, 3)
        self.cpu.w(2, 1)
        self.cpu.w(3, 0)
        self.cpu.st = 0
        self.run1(0x3C00 | (2 << 6) | 1)  # DIV R1,R2
        self.assertEqual(self.cpu.r(2), 0x5555)
        self.assertEqual(self.cpu.r(3), 1)
        self.assertFalse(self.cpu.st & OV)
        self.cpu.w(1, 3)
        self.cpu.w(2, 3)
        self.cpu.w(3, 0)
        self.run1(0x3C00 | (2 << 6) | 1)
        self.assertTrue(self.cpu.st & OV)
        self.assertEqual((self.cpu.r(2), self.cpu.r(3)), (3, 0))
        self.cpu.w(1, 0)
        self.cpu.w(2, 1)
        self.cpu.w(3, 0)
        self.run1(0x3C00 | (2 << 6) | 1)
        self.assertTrue(self.cpu.st & OV)
        self.assertEqual((self.cpu.r(2), self.cpu.r(3)), (1, 0))


class TestCRU(Base):
    def test_sbo_sbz_tb(self):
        self.cpu.w(12, 0x0130)  # base 0x98
        self.run1(0x1D00 | 0x0C)  # SBO +12 -> 0xA4
        self.assertEqual(self.bus.cru_ops[-1], (0x98 + 12, 1))
        self.run1(0x1E00 | 0x0C)  # SBZ +12
        self.assertEqual(self.bus.cru_ops[-1], (0x98 + 12, 0))
        self.cpu.w(12, 0x0120)  # base 0x90
        self.run1(0x1D00 | 0xAD)  # SBO >FFAD (disp -83) -> 0x3D
        self.assertEqual(self.bus.cru_ops[-1], (0x90 - 83, 1))
        self.cpu.w(12, 0x01E0)  # base 0xF0
        self.bus.cru[0xFC] = 1
        self.cpu.st = 0
        self.run1(0x1F00 | 0x0C)  # TB +12 -> 0xFC
        self.assertTrue(self.cpu.st & EQ)
        self.bus.cru[0xFC] = 0
        self.cpu.st = EQ
        self.run1(0x1F00 | 0x0C)
        self.assertFalse(self.cpu.st & EQ)

    def test_ldcr_16(self):
        self.cpu.w(12, 0x00A0)  # base 0x50
        self.cpu.w(8, 0x0012)
        self.run1(0x3000 | (0 << 6) | (0 << 4) | 8)  # LDCR R8,16
        self.assertEqual(self.bus.cru[0x50:0x60], [0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        self.assertTrue(self.cpu.st & LGT and self.cpu.st & AGT)  # LAE su 0x0012
        self.assertFalse(self.cpu.st & OP)  # >8 bit: OP non cambia
        self.assertEqual(self.cpu.pc, 0x1002)
        self.assertEqual(self.cpu.r(8), 0x0012)

    def test_stcr_7_bits_register(self):
        self.cpu.w(12, 0x00A0)
        for i in (0, 2, 4, 6):
            self.bus.cru[0x50 + i] = 1
        self.cpu.w(1, 0x12FF)
        self.cpu.st = 0
        self.run1(0x3400 | (7 << 6) | (0 << 4) | 1)  # STCR R1,7
        self.assertEqual(self.cpu.r(1), 0x55FF)  # low byte preservato
        self.assertFalse(self.cpu.st & OP)  # 0x55 ha 4 bit a 1
        self.assertTrue(self.cpu.st & LGT and self.cpu.st & AGT)

    def test_stcr_memory_byte(self):
        self.cpu.w(12, 0x00A0)
        for i in (1, 3):
            self.bus.cru[0x50 + i] = 1
        self.bus.write_word(0x2000, 0xAABB)
        self.cpu.w(3, 0x2001)
        self.cpu.st = 0
        self.run1(0x3400 | (8 << 6) | (1 << 4) | 3)
        self.assertEqual(self.bus.read_word(0x2000), 0xAA0A)
        self.assertFalse(self.cpu.st & OP)

    def test_ldcr_byte_source_and_stcr_word(self):
        self.cpu.w(12, 0x00A0)
        # sorgente odd: byte basso della word
        self.bus.write_word(0x2000, 0x12FF)
        self.cpu.w(3, 0x2001)
        self.run1(0x3000 | (4 << 6) | (1 << 4) | 3)  # LDCR *R3,4
        self.assertEqual(self.bus.cru[0x50:0x54], [1, 1, 1, 1])
        # LDCR 16 bit da indirizzo dispari: word allineata pari
        self.bus.write_word(0x2000, 0x0001)
        self.cpu.w(3, 0x2001)
        self.run1(0x3000 | (0 << 6) | (1 << 4) | 3)
        self.assertEqual(self.bus.cru[0x50], 1)
        self.assertEqual(self.bus.cru[0x51], 0)
        # STCR 16 bit su indirizzo dispari: scrive word a indirizzo pari
        self.bus.write_word(0x3000, 0)
        self.cpu.w(3, 0x3001)
        self.run1(0x3400 | (0 << 6) | (1 << 4) | 3)
        self.assertEqual(self.bus.read_word(0x3001), 0x0001)


class TestFlowAndAddressing(Base):
    def test_b_bl_blwp_x_rtwp(self):
        self.cpu.st = LGT | EQ
        self.run1(0x0440 | 0x0020, 0x2345)  # B @0x2345 (pari mask)
        self.assertEqual(self.cpu.pc, 0x2344)
        self.assertEqual(self.cpu.st, LGT | EQ)
        # B R11: salta alla cella del registro, non al contenuto
        self.cpu.wp = 0x0100
        self.cpu.w(11, 0x0003)
        self.run1(0x0440 | 0x000B)  # B R11
        self.assertEqual(self.cpu.pc, 0x0100 + 22)  # cella R11 (WP+22)
        # BL: R11 = PC successivo, PC = EA
        self.cpu.wp = 0x0100
        self.run1(0x0680 | 0x0020, 0x2400)  # BL @0x2400
        self.assertEqual(self.cpu.pc, 0x2400)
        self.assertEqual(self.cpu.r(11), 0x1004)
        # BLWP
        self.put(0x4000, 0x0501, 0x0601)
        self.cpu.st = 0x000A
        self.run1(0x0400 | 0x0020, 0x4000)
        self.assertEqual((self.cpu.wp, self.cpu.pc, self.cpu.st), (0x0500, 0x0600, 0x000A))
        self.assertEqual(self.bus.read_word(0x0500 + 26), 0x0100)
        self.assertEqual(self.bus.read_word(0x0500 + 28), 0x1004)
        self.assertEqual(self.bus.read_word(0x0500 + 30), 0x000A)
        # X: esegue LI R1,0x1234; l'immediato della LI e' letto dal flusso
        # normale dopo la X (PC=0x1004), non dall'indirizzo dell'istruzione.
        self.put(0x3000, 0x0201)
        self.put(0x1004, 0x1234)
        self.cpu.wp = 0x0100
        self.cpu.st = 0
        self.put(0x1000, 0x0480 | 0x0020, 0x3000)
        self.cpu.pc = 0x1000
        self.cpu.step()
        self.assertEqual(self.cpu.r(1), 0x1234)
        self.assertEqual(self.cpu.pc, 0x1006)
        # RTWP
        self.cpu.wp = 0x0700
        self.cpu.w(13, 0x0300)
        self.cpu.w(14, 0x0401)
        self.cpu.w(15, 0xBFFF)
        self.run1(0x0380)
        self.assertEqual((self.cpu.wp, self.cpu.pc, self.cpu.st), (0x0300, 0x0400, 0xBFFF))

    def test_unused_opcode_nop(self):
        # TI MP702 sez. 6.1: gli opcode non usati sul TMS9900 eseguono un
        # NOP (PC avanza alla word successiva, status invariato).
        for op in (0x0000, 0x0005, 0x0100, 0x0320, 0x0341, 0x0780, 0x07C0, 0x0C00):
            self.cpu.pc = 0x1000
            self.cpu.st = 0xFFFF
            self.put(0x1000, op, 0x0000)
            self.cpu.step()
            self.assertEqual(self.cpu.pc, 0x1002, f"opcode >{op:04X}")
            self.assertEqual(self.cpu.st, 0xFFFF, f"opcode >{op:04X}")

    def test_addressing_modes(self):
        self.bus.write_word(0x1234, 0xABCD)
        # @>1234
        self.run1(f1(0xC000, 0, 1, 2, 0), 0x1234)
        self.assertEqual(self.cpu.r(1), 0xABCD)
        # @>0010(R2)
        self.cpu.w(2, 0x2000)
        self.bus.write_word(0x2010, 0x5555)
        self.run1(f1(0xC000, 0, 1, 2, 2), 0x0010)
        self.assertEqual(self.cpu.r(1), 0x5555)
        # *R2
        self.cpu.w(2, 0x2010)
        self.run1(f1(0xC000, 0, 1, 1, 2))
        self.assertEqual(self.cpu.r(1), 0x5555)
        # *R2+ word: +2
        self.cpu.w(2, 0x2000)
        self.bus.write_word(0x2000, 0x7777)
        self.run1(f1(0xC000, 0, 1, 3, 2))
        self.assertEqual(self.cpu.r(1), 0x7777)
        self.assertEqual(self.cpu.r(2), 0x2002)
        # *R2+ byte: +1 e legge il byte all'indirizzo originale
        self.bus.write_word(0x2000, 0x1234)
        self.cpu.w(2, 0x2001)
        self.run1(f1(0xD000, 0, 1, 3, 2))
        self.assertEqual(self.cpu.r(1) & 0xFF00, 0x3400)
        self.assertEqual(self.cpu.r(2), 0x2002)
        # word *R2+ con R2 dispari: legge word pari e incrementa di 2
        self.cpu.w(2, 0x2001)
        self.bus.write_word(0x2000, 0xCAFE)
        self.run1(f1(0xC000, 0, 1, 3, 2))
        self.assertEqual(self.cpu.r(1), 0xCAFE)
        self.assertEqual(self.cpu.r(2), 0x2003)

    def test_operand_order_autoincrement(self):
        # MOV *R2+,*R2+: il sorgente viene letto prima di risolvere il destino
        self.cpu.w(2, 0x2000)
        self.bus.write_word(0x2000, 0x1111)
        self.bus.write_word(0x2002, 0x2222)
        self.run1(f1(0xC000, 3, 2, 3, 2))
        self.assertEqual(self.cpu.r(2), 0x2004)
        self.assertEqual(self.bus.read_word(0x2002), 0x1111)

    def test_pc_even_fetch(self):
        # PC viene mascherato pari dopo salto
        self.run1(0x0440 | 0x0020, 0x1001)
        self.assertEqual(self.cpu.pc, 0x1000)


if __name__ == "__main__":
    unittest.main()
