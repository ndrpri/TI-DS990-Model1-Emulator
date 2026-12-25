#!/usr/bin/env python3
"""Core del TMS9900 (word a 16 bit, big endian).

Riferimenti usati per la semantica:
- TI, 9900 Family Systems Design, cap. 6 (Instruction Set): formato delle
  istruzioni, flag di stato, indirizzamento CRU (base = R12 / 2), vettori.
- TI, 9900 Family Systems Design, Product Data Book: vettori RESET
  (>0000/>0002), LOAD (>FFFC/>FFFE), XOP (>0040 + 4n).
- MAME 0.285, src/devices/cpu/tms9900/tms9900.cpp: riscontro indipendente
  per ALU, shift, CRU, vettori, derivazione degli operandi e allineamento.

Il core non conosce la macchina: dialoga con un bus che espone
read_word/read_byte/write_word/write_byte, cru_in/cru_out ed eventualmente
external_op. Le word sono sempre lette/scritte su indirizzo pari (il bit 0
dell'indirizzo viene ignorato, come sul TMS9900); i byte usano l'indirizzo
esatto: indirizzo pari = byte alto della word, dispari = byte basso.
"""

from __future__ import annotations

from tempo9900 import CICLI_BASE

# Flag dello status register (maschere a 16 bit)
LGT = 0x8000  # logical greater than (confronto unsigned)
AGT = 0x4000  # arithmetic greater than (confronto signed)
EQ = 0x2000
C = 0x1000
OV = 0x0800
OP = 0x0400
X = 0x0200
IM = 0x000F

# Maschera degli indirizzi word: il TMS9900 ignora il bit meno significativo
WORD_MASK = 0xFFFE
# La base CRU e' un campo di 12 bit (R12 bit 3..14 -> (R12 >> 1) & 0x0FFF)
CRU_MASK = 0x0FFF


class Bus:
    """Interfaccia minima richiesta dal core."""

    def read_word(self, addr: int) -> int:  # pragma: no cover - interfaccia
        raise NotImplementedError

    def read_byte(self, addr: int) -> int:  # pragma: no cover
        raise NotImplementedError

    def write_word(self, addr: int, value: int) -> None:  # pragma: no cover
        raise NotImplementedError

    def write_byte(self, addr: int, value: int) -> None:  # pragma: no cover
        raise NotImplementedError

    def cru_in(self, bit: int) -> int:  # pragma: no cover
        raise NotImplementedError

    def cru_out(self, bit: int, value: int) -> None:  # pragma: no cover
        raise NotImplementedError

    def external_op(self, code: int) -> None:  # pragma: no cover
        """Operazione esterna (RSET/CKON/CKOF/LREX/IDLE): default no-op."""
        return None


class CPU:
    def __init__(self, bus: Bus, trace=None):
        self.bus = bus
        self.pc = 0
        self.wp = 0
        self.st = 0
        self.trace = trace
        self.istruzioni = 0
        self.cicli: int | None = None
        self.fermo = False

    # ------------------------------------------------------------------ stato
    def _flag(self, mask: int) -> bool:
        return (self.st & mask) != 0

    def _set_flag(self, mask: int, cond: bool) -> None:
        if cond:
            self.st |= mask
        else:
            self.st &= ~mask & 0xFFFF

    def _set_lae(self, word: int) -> None:
        """Imposta LGT/AGT/EQ confrontando la word (normalizzata) con zero.

        Per le operazioni byte il valore va passato in posizione alta
        (byte << 8), come fa il TMS9900/MAME: un byte >= 0x80 e' negativo
        ai fini di AGT.
        """
        word &= 0xFFFF
        self.st &= ~(LGT | AGT | EQ) & 0xFFFF
        if word == 0:
            self.st |= EQ
        else:
            self.st |= LGT
            if (word & 0x8000) == 0:
                self.st |= AGT

    def _set_compare(self, src: int, dst: int) -> None:
        """Imposta LGT/AGT/EQ per source (src) rispetto a destination (dst)."""
        src &= 0xFFFF
        dst &= 0xFFFF
        self.st &= ~(LGT | AGT | EQ) & 0xFFFF
        if src == dst:
            self.st |= EQ
        if src > dst:
            self.st |= LGT
        ss = src if src < 0x8000 else src - 0x10000
        sd = dst if dst < 0x8000 else dst - 0x10000
        if ss > sd:
            self.st |= AGT

    @staticmethod
    def _parity(value: int) -> bool:
        """OP = 1 se il numero di bit a 1 nel byte e' dispari."""
        return ((value & 0xFF).bit_count() & 1) != 0

    def _set_parity(self, value: int) -> None:
        self._set_flag(OP, self._parity(value))

    # ------------------------------------------------------------- registri
    def r(self, n: int) -> int:
        addr = (self.wp + 2 * (n & 0xF)) & 0xFFFF
        return self._read_word(addr)

    def w(self, n: int, value: int) -> None:
        addr = (self.wp + 2 * (n & 0xF)) & 0xFFFF
        self._write_word(addr, value & 0xFFFF)

    # ------------------------------------------------------------- memoria
    def _read_word(self, addr: int) -> int:
        return self.bus.read_word(addr & WORD_MASK) & 0xFFFF

    def _write_word(self, addr: int, value: int) -> None:
        self.bus.write_word(addr & WORD_MASK, value & 0xFFFF)

    def fetch(self) -> int:
        v = self._read_word(self.pc)
        self.pc = (self.pc + 2) & WORD_MASK
        return v

    # --------------------------------------------------------- indirizzamento
    def _resolve(self, mode: int, reg: int, byte: bool):
        """Risolve un campo operando: ritorna (tipo, valore).

        tipo 'reg' -> numero di registro nel workspace corrente;
        tipo 'mem' -> indirizzo effettivo (anche dispari per le operazioni byte).
        """
        if mode == 0:  # workspace register
            return ("reg", reg)
        if mode == 1:  # *Rn
            return ("mem", self.r(reg))
        if mode == 2:  # simbolico (reg=0) o indicizzato @disp(Rn)
            disp = self.fetch()
            if reg == 0:
                return ("mem", disp)
            return ("mem", (self.r(reg) + disp) & 0xFFFF)
        # mode == 3: *Rn+ (incremento 1 per byte, 2 per word)
        addr = self.r(reg)
        self.w(reg, (addr + (1 if byte else 2)) & 0xFFFF)
        return ("mem", addr)

    def _effective_address(self, desc) -> int:
        """Indirizzo effettivo dell'operando (per B/BL/BLWP/X/XOP).

        In modalita' workspace register l'effettivo e' la cella del registro
        nel workspace (WP + 2*reg), non il suo contenuto: e' il motivo per cui
        il ritorno standard e' ``B *R11`` e non ``B R11``.
        """
        kind, v = desc
        if kind == "reg":
            return (self.wp + 2 * (v & 0xF)) & 0xFFFF
        return v & 0xFFFF

    def _read_op(self, desc, byte: bool) -> int:
        kind, v = desc
        if kind == "reg":
            word = self.r(v)
            return (word >> 8) & 0xFF if byte else word
        if byte:
            return self.bus.read_byte(v) & 0xFF
        return self._read_word(v)

    def _write_op(self, desc, value: int, byte: bool) -> None:
        kind, v = desc
        if kind == "reg":
            if byte:
                old = self.r(v)
                self.w(v, ((value & 0xFF) << 8) | (old & 0x00FF))
            else:
                self.w(v, value & 0xFFFF)
        elif byte:
            self.bus.write_byte(v, value & 0xFF)
        else:
            self._write_word(v, value & 0xFFFF)

    # --------------------------------------------------------------- CRU
    def cru_base(self) -> int:
        """Base hardware CRU: bit 3..14 di R12 = (R12 >> 1) & 0x0FFF."""
        return (self.r(12) >> 1) & CRU_MASK

    def cru_bit(self, disp: int) -> int:
        if disp & 0x80:
            disp -= 0x100
        return (self.cru_base() + disp) & CRU_MASK

    # --------------------------------------------------------------- ALU
    def _add_word(self, dst: int, src: int) -> int:
        a = dst & 0xFFFF
        b = src & 0xFFFF
        total = a + b
        res = total & 0xFFFF
        self._set_flag(C, (total & 0x10000) != 0)
        self._set_flag(OV, ((total ^ a) & (total ^ b) & 0x8000) != 0)
        self._set_lae(res)
        return res

    def _sub_word(self, dst: int, src: int) -> int:
        a = dst & 0xFFFF
        b = src & 0xFFFF
        total = a + ((~b) & 0xFFFF) + 1
        res = total & 0xFFFF
        self._set_flag(C, (total & 0x10000) != 0)
        self._set_flag(OV, ((a ^ b) & (a ^ total) & 0x8000) != 0)
        self._set_lae(res)
        return res

    # --------------------------------------------------------------- esecuzione
    def step(self) -> bool:
        """Esegue una istruzione. Ritorna False se la CPU e' ferma."""
        if self.fermo:
            return False
        pc_iniziale = self.pc
        op = self.fetch()
        if self.trace is not None:
            self.trace(self, pc_iniziale, op)
        self.istruzioni += 1
        self._execute(op)
        return not self.fermo

    def _execute(self, op: int) -> None:
        if self.cicli is not None:
            self.cicli += CICLI_BASE[op]
        if op >= 0x4000:
            self._format1(op)
        elif op >= 0x2000:
            self._format39(op)
        elif op >= 0x1000:
            self._jump_cru(op)
        elif op >= 0x0C00:
            self._nop(op)
        elif op >= 0x0800:
            self._shift(op)
        elif op >= 0x0400:
            self._format6(op)
        elif op >= 0x0200:
            self._format89(op)
        else:
            self._nop(op)

    def _nop(self, op: int) -> None:
        """Opcode non assegnato sul TMS9900: si comporta da NOP.

        TI MP702 sez. 6.1 (Unused Op Codes): un'istruzione con uno degli
        opcode non usati non fa nulla salvo aggiornare il PC alla parola
        successiva e gestire RESET/LOAD/interrupt. Anche MAME, quando la
        decodifica non trova il comando, lo tratta come NOP. Il PC e' gia'
        avanzato in fetch(); lo status non viene modificato.
        """
        return None

    def _illegal(self, op: int) -> None:  # pragma: no cover - non piu' usato
        self.fermo = True
        raise RuntimeError(f"istruzione illegale >{op:04X} a >{self.pc - 2:04X}")

    # ---- format 1: due operandi (0x4000-0xFFFF)
    def _format1(self, op: int) -> None:
        gruppo = op & 0xF000
        byte = gruppo in (0x5000, 0x7000, 0x9000, 0xB000, 0xD000, 0xF000)
        td = (op >> 10) & 0x3
        d = (op >> 6) & 0xF
        ts = (op >> 4) & 0x3
        s = op & 0xF

        # Ordine TMS9900/MAME: il sorgente viene risolto e letto prima di
        # risolvere il destinatario (rilevante con autoincremento e alias).
        src = self._resolve(ts, s, byte)
        src_val = self._read_op(src, byte)
        dst = self._resolve(td, d, byte)
        dst_val = self._read_op(dst, byte)

        if byte:
            # Il TMS9900/MAME normalizza sempre il byte in posizione alta.
            a = (src_val & 0xFF) << 8
            b = (dst_val & 0xFF) << 8
        else:
            a = src_val & 0xFFFF
            b = dst_val & 0xFFFF

        if gruppo == 0x4000:  # SZC
            raw = b & (~a & 0xFFFF)
            self._write_op(dst, raw, False)
            self._set_lae(raw)
        elif gruppo == 0x5000:  # SZCB
            raw = (b & ~a) & 0xFF00
            self._write_op(dst, (raw >> 8) & 0xFF, True)
            self._set_parity(raw >> 8)
            self._set_lae(raw)
        elif gruppo == 0x6000:  # S
            res = self._sub_word(b, a)
            self._write_op(dst, res, False)
        elif gruppo == 0x7000:  # SB
            total = b + ((~a) & 0xFFFF) + 1
            self._set_flag(C, (total & 0x10000) != 0)
            self._set_flag(OV, ((b ^ a) & (b ^ total) & 0x8000) != 0)
            raw = total & 0xFF00
            self._write_op(dst, (raw >> 8) & 0xFF, True)
            self._set_parity(raw >> 8)
            self._set_lae(raw)
        elif gruppo == 0x8000:  # C
            self._set_compare(a, b)
        elif gruppo == 0x9000:  # CB
            self._set_compare(a, b)
            self._set_parity(a >> 8)
        elif gruppo == 0xA000:  # A
            res = self._add_word(b, a)
            self._write_op(dst, res, False)
        elif gruppo == 0xB000:  # AB
            total = b + a
            self._set_flag(C, (total & 0x10000) != 0)
            self._set_flag(OV, ((total ^ b) & (total ^ a) & 0x8000) != 0)
            raw = total & 0xFF00
            self._write_op(dst, (raw >> 8) & 0xFF, True)
            self._set_parity(raw >> 8)
            self._set_lae(raw)
        elif gruppo == 0xC000:  # MOV
            self._write_op(dst, a, False)
            self._set_lae(a)
        elif gruppo == 0xD000:  # MOVB
            self._write_op(dst, (a >> 8) & 0xFF, True)
            self._set_lae(a & 0xFF00)
            self._set_parity(a >> 8)
        elif gruppo == 0xE000:  # SOC
            res = b | a
            self._write_op(dst, res, False)
            self._set_lae(res)
        elif gruppo == 0xF000:  # SOCB
            raw = (b | a) & 0xFF00
            self._write_op(dst, (raw >> 8) & 0xFF, True)
            self._set_parity(raw >> 8)
            self._set_lae(raw)
        else:  # pragma: no cover - tutti i gruppi sono coperti
            self._nop(op)

    # ---- format 3/4/9: 0x2000-0x3FFF
    def _format39(self, op: int) -> None:
        gruppo = op & 0xFC00
        ts = (op >> 4) & 0x3
        s = op & 0xF
        d = (op >> 6) & 0xF
        if gruppo in (0x2000, 0x2400, 0x2800):  # COC, CZC, XOR
            src = self._resolve(ts, s, False)
            a = self._read_op(src, False)
            b = self.r(d)
            if gruppo == 0x2000:  # COC: tutti i bit della sorgente in destinazione
                self._set_flag(EQ, (b & a) == a)
            elif gruppo == 0x2400:  # CZC: tutti i bit della sorgente a 0 in destinazione
                self._set_flag(EQ, ((~b) & a & 0xFFFF) == a)
            else:
                res = a ^ b
                self.w(d, res)
                self._set_lae(res)
        elif gruppo == 0x2C00:  # XOP
            src = self._resolve(ts, s, False)
            ea = self._effective_address(src)
            v = 0x40 + 4 * d
            new_wp = self._read_word(v)
            old_wp, old_pc, old_st = self.wp, self.pc, self.st
            self.wp = new_wp & WORD_MASK
            self.w(11, ea)
            self.w(13, old_wp)
            self.w(14, old_pc)
            self.w(15, old_st)
            self.st |= X
            self.pc = self._read_word((v + 2) & 0xFFFF) & WORD_MASK
        elif gruppo == 0x3000:  # LDCR
            cnt = d if d != 0 else 16
            byte = cnt <= 8
            src = self._resolve(ts, s, byte)
            val = self._read_op(src, byte)
            if byte:
                self._set_parity(val)
                self._set_lae((val & 0xFF) << 8)
            else:
                self._set_lae(val)
            base = self.cru_base()
            for i in range(cnt):
                self.bus.cru_out((base + i) & CRU_MASK, (val >> i) & 1)
        elif gruppo == 0x3400:  # STCR
            cnt = d if d != 0 else 16
            byte = cnt <= 8
            dst = self._resolve(ts, s, byte)
            val = 0
            base = self.cru_base()
            for i in range(cnt):
                if self.bus.cru_in((base + i) & CRU_MASK):
                    val |= 1 << i
            self._write_op(dst, val, byte)
            if byte:
                self._set_parity(val)
                self._set_lae((val & 0xFF) << 8)
            else:
                self._set_lae(val)
        elif gruppo == 0x3800:  # MPY
            src = self._resolve(ts, s, False)
            a = self._read_op(src, False)
            b = self.r(d)
            prod = a * b
            self.w(d, (prod >> 16) & 0xFFFF)
            # il secondo registro e' la word successiva nel workspace
            self._write_word((self.wp + 2 * d + 2) & 0xFFFF, prod & 0xFFFF)
        elif gruppo == 0x3C00:  # DIV
            src = self._resolve(ts, s, False)
            divisor = self._read_op(src, False)
            hi = self.r(d)
            lo = self._read_word((self.wp + 2 * d + 2) & 0xFFFF)
            if divisor == 0 or divisor <= hi:
                self._set_flag(OV, True)
            else:
                dividend = (hi << 16) | lo
                self.w(d, (dividend // divisor) & 0xFFFF)
                self._write_word((self.wp + 2 * d + 2) & 0xFFFF,
                                 (dividend % divisor) & 0xFFFF)
                self._set_flag(OV, False)
                if self.cicli is not None:
                    self.cicli += 92  # stima di 108 nel campo documentato 92–124
        else:  # pragma: no cover - tutti i gruppi sono coperti
            self._nop(op)

    # ---- format 2: salti e CRU singolo bit (0x1000-0x1FFF)
    def _jump_cru(self, op: int) -> None:
        codice = (op >> 8) & 0xF
        disp8 = op & 0xFF
        if codice <= 0xC:
            if codice == 0:  # JMP
                cond = True
            elif codice == 1:  # JLT: !(AGT | EQ)
                cond = not self._flag(AGT) and not self._flag(EQ)
            elif codice == 2:  # JLE: !LGT
                cond = not self._flag(LGT)
            elif codice == 3:  # JEQ
                cond = self._flag(EQ)
            elif codice == 4:  # JHE: LGT | EQ
                cond = self._flag(LGT) or self._flag(EQ)
            elif codice == 5:  # JGT
                cond = self._flag(AGT)
            elif codice == 6:  # JNE
                cond = not self._flag(EQ)
            elif codice == 7:  # JNC
                cond = not self._flag(C)
            elif codice == 8:  # JOC
                cond = self._flag(C)
            elif codice == 9:  # JNO
                cond = not self._flag(OV)
            elif codice == 0xA:  # JL: !(LGT | EQ)
                cond = not self._flag(LGT) and not self._flag(EQ)
            elif codice == 0xB:  # JH: LGT
                cond = self._flag(LGT)
            else:  # JOP
                cond = self._flag(OP)
            if cond:
                if self.cicli is not None:
                    self.cicli += 2
                d = disp8 if disp8 < 0x80 else disp8 - 0x100
                self.pc = (self.pc + 2 * d) & WORD_MASK
            return
        disp = disp8 if disp8 < 0x80 else disp8 - 0x100
        bit = (self.cru_base() + disp) & CRU_MASK
        if codice == 0xD:  # SBO
            self.bus.cru_out(bit, 1)
        elif codice == 0xE:  # SBZ
            self.bus.cru_out(bit, 0)
        elif codice == 0xF:  # TB
            self._set_flag(EQ, self.bus.cru_in(bit) != 0)
        else:  # pragma: no cover - codice 0..0xF sempre coperto
            self._nop(op)

    # ---- format 5: shift (0x0800-0x0BFF)
    def _shift(self, op: int) -> None:
        gruppo = (op >> 8) & 0xF
        reg = op & 0xF
        cnt = (op >> 4) & 0xF
        if cnt == 0:
            cnt = (self.r(0) & 0xF) or 16
            if self.cicli is not None:
                self.cicli += 2 * cnt
        val = self.r(reg)
        carry = 0
        overflow = False
        sign = val & 0x8000 if gruppo == 0x8 else 0
        for _ in range(cnt):
            if gruppo == 0x8:  # SRA
                carry = val & 1
                val = (val >> 1) | sign
            elif gruppo == 0x9:  # SRL
                carry = val & 1
                val >>= 1
            elif gruppo == 0xA:  # SLA
                carry = (val >> 15) & 1
                val = (val << 1) & 0xFFFF
                if bool(carry) != bool(val & 0x8000):
                    overflow = True
            elif gruppo == 0xB:  # SRC
                carry = val & 1
                val = ((val >> 1) | (carry << 15)) & 0xFFFF
            else:  # pragma: no cover - gruppo 0x8..0xB sempre coperto
                self._nop(op)
        self.w(reg, val)
        self._set_flag(C, carry != 0)
        if gruppo == 0xA:
            self._set_flag(OV, overflow)
        self._set_lae(val)

    # ---- format 6: singolo operando (0x0400-0x07FF)
    def _format6(self, op: int) -> None:
        gruppo = op & 0xFFC0
        ts = (op >> 4) & 0x3
        s = op & 0xF

        if gruppo in (0x0400, 0x0440, 0x0480, 0x0680):  # BLWP/B/X/BL
            src = self._resolve(ts, s, False)
            ea = self._effective_address(src)
            if gruppo == 0x0400:  # BLWP
                new_wp = self._read_word(ea)
                old_wp, old_pc, old_st = self.wp, self.pc, self.st
                self.wp = new_wp & WORD_MASK
                self.w(13, old_wp)
                self.w(14, old_pc)
                self.w(15, old_st)
                self.pc = self._read_word((ea + 2) & 0xFFFF) & WORD_MASK
            elif gruppo == 0x0440:  # B
                self.pc = ea & WORD_MASK
            elif gruppo == 0x0680:  # BL
                self.w(11, self.pc)
                self.pc = ea & WORD_MASK
            else:  # X
                instr = self._read_word(ea)
                if self.trace is not None:
                    self.trace(self, ea, instr)
                self._execute(instr)
            return

        dst = self._resolve(ts, s, False)
        v = self._read_op(dst, False)
        if gruppo == 0x04C0:  # CLR
            self._write_op(dst, 0, False)
        elif gruppo == 0x06C0:  # SWPB
            self._write_op(dst, ((v & 0xFF) << 8) | ((v >> 8) & 0xFF), False)
        elif gruppo == 0x0500:  # NEG
            res = ((~v) & 0xFFFF) + 1
            self._set_flag(OV, v == 0x8000)
            # C e' il riporto di (~v)+1: vale 1 solo quando v == 0
            self._set_flag(C, v == 0)
            res &= 0xFFFF
            self._write_op(dst, res, False)
            self._set_lae(res)
        elif gruppo == 0x0540:  # INV
            res = (~v) & 0xFFFF
            self._write_op(dst, res, False)
            self._set_lae(res)
        elif gruppo == 0x0580:  # INC
            total = v + 1
            res = total & 0xFFFF
            self._set_flag(OV, (v & 0x8000) == 0 and (res & 0x8000) != 0)
            self._set_flag(C, (total & 0x10000) != 0)
            self._write_op(dst, res, False)
            self._set_lae(res)
        elif gruppo == 0x05C0:  # INCT
            total = v + 2
            res = total & 0xFFFF
            self._set_flag(OV, (v & 0x8000) == 0 and (res & 0x8000) != 0)
            self._set_flag(C, (total & 0x10000) != 0)
            self._write_op(dst, res, False)
            self._set_lae(res)
        elif gruppo == 0x0600:  # DEC
            total = v + 0xFFFF
            res = total & 0xFFFF
            self._set_flag(OV, v == 0x8000)
            self._set_flag(C, (total & 0x10000) != 0)
            self._write_op(dst, res, False)
            self._set_lae(res)
        elif gruppo == 0x0640:  # DECT
            total = v + 0xFFFE
            res = total & 0xFFFF
            self._set_flag(OV, v == 0x8000 or v == 0x8001)
            self._set_flag(C, (total & 0x10000) != 0)
            self._write_op(dst, res, False)
            self._set_lae(res)
        elif gruppo == 0x0700:  # SETO
            self._write_op(dst, 0xFFFF, False)
        elif gruppo == 0x0740:  # ABS
            self._set_flag(OV, v == 0x8000)
            self._set_flag(C, False)
            self._set_lae(v)
            if v & 0x8000:
                if self.cicli is not None:
                    self.cicli += 2
                self._write_op(dst, ((~v) & 0xFFFF) + 1 & 0xFFFF, False)
        else:
            # 0x0780/0x07C0 (LDS/LDD, non presenti sul TMS9900): NOP
            self._nop(op)

    # ---- format 8/7: immediati e controllo (0x0200-0x03FF)
    def _format89(self, op: int) -> None:
        gruppo = op & 0xFFF0
        reg = op & 0xF
        if gruppo == 0x0200:  # LI
            val = self.fetch()
            self.w(reg, val)
            self._set_lae(val)
        elif gruppo == 0x0220:  # AI
            val = self.fetch()
            dst = self.r(reg)
            total = dst + val
            res = total & 0xFFFF
            self._set_flag(C, (total & 0x10000) != 0)
            self._set_flag(OV, ((total ^ dst) & (total ^ val) & 0x8000) != 0)
            self.w(reg, res)
            self._set_lae(res)
        elif gruppo == 0x0240:  # ANDI
            val = self.fetch()
            res = self.r(reg) & val
            self.w(reg, res)
            self._set_lae(res)
        elif gruppo == 0x0260:  # ORI
            val = self.fetch()
            res = self.r(reg) | val
            self.w(reg, res)
            self._set_lae(res)
        elif gruppo == 0x0280:  # CI
            # Semantica manuale 9900 (esempio CI R9,>F330 con R9=2183:
            # LGT=0, AGT=1, EQ=0): si confronta il registro con l'immediato,
            # non l'immediato con il registro.
            val = self.fetch()
            self._set_compare(self.r(reg), val)
        elif gruppo == 0x02A0:  # STWP
            self.w(reg, self.wp)
        elif gruppo == 0x02C0:  # STST
            self.w(reg, self.st)
        elif gruppo == 0x02E0:  # LWPI
            self.wp = self.fetch() & WORD_MASK
        elif gruppo == 0x0300:  # LIMI
            val = self.fetch()
            self.st = (self.st & 0xFFF0) | (val & IM)
        elif gruppo == 0x0320:  # LMF (990/12) non presente sul TMS9900: NOP
            self._nop(op)
        elif gruppo == 0x0340:  # IDLE
            if op & 0x000F:
                self._nop(op)
                return
            self._call_external(2)
            self.fermo = True
        elif gruppo == 0x0360:  # RSET
            if op & 0x000F:
                self._nop(op)
                return
            self._call_external(3)
        elif gruppo == 0x0380:  # RTWP
            if op & 0x000F:
                self._nop(op)
                return
            new_st = self.r(15)
            new_pc = self.r(14)
            new_wp = self.r(13)
            self.st = new_st & 0xFFFF
            self.pc = new_pc & WORD_MASK
            self.wp = new_wp & WORD_MASK
        elif gruppo == 0x03A0:  # CKON
            if op & 0x000F:
                self._nop(op)
                return
            self._call_external(5)
        elif gruppo == 0x03C0:  # CKOF
            if op & 0x000F:
                self._nop(op)
                return
            self._call_external(6)
        elif gruppo == 0x03E0:  # LREX
            if op & 0x000F:
                self._nop(op)
                return
            self._call_external(7)
        else:
            self._nop(op)

    def _call_external(self, code: int) -> None:
        ext = getattr(self.bus, "external_op", None)
        if ext is not None:
            ext(code)

    # ---------------------------------------------------- reset/LOAD/interrupt
    def _enter_vector(self, vector_addr: int) -> None:
        """Context switch da vettore (RESET/LOAD/interrupt): come BLWP.

        Ordine conforme al TMS9900/MAME: prima WP dal vettore, poi si salvano
        ST, PC e old WP in R15/R14/R13 del nuovo workspace, infine si carica
        il PC dalla seconda word del vettore.
        """
        new_wp = self._read_word(vector_addr)
        old_wp, old_pc, old_st = self.wp, self.pc, self.st
        self.wp = new_wp & WORD_MASK
        self.w(15, old_st)
        self.w(14, old_pc)
        self.w(13, old_wp)
        self.pc = self._read_word((vector_addr + 2) & 0xFFFF) & WORD_MASK

    def reset(self) -> None:
        """RESET hardware: ST=0, vettore WP/PC a >0000/>0002."""
        if self.cicli is not None:
            self.cicli += 26
        self.fermo = False
        self.st = 0
        self._enter_vector(0x0000)

    def load(self) -> None:
        """Segnale LOAD: vettore WP/PC a >FFFC/>FFFE (ST preservato)."""
        if self.cicli is not None:
            self.cicli += 22
        self.fermo = False
        self._enter_vector(0xFFFC)

    def interrupt(self, level: int) -> None:
        """Interrupt di livello 1..15: vettore a level*4, maschera = level-1."""
        if not (1 <= level <= 15):
            raise ValueError("livello interrupt non valido")
        if self.cicli is not None:
            self.cicli += 22
        self._enter_vector((level << 2) & 0xFFFF)
        self.st = (self.st & 0xFFF0) | ((level - 1) & IM)

    def riprendi(self) -> None:
        """Riprende la CPU dopo IDLE."""
        self.fermo = False
