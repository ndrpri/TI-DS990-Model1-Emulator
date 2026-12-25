"""Cicli nominali del TMS9900, TI Product Data Book §3.6 e tabella 3.

Il tempo di memoria aggiuntivo della scheda e dei dispositivi ha bisogno
di misure dedicate. Il core aggiunge i cicli che dipendono dall'esecuzione.
"""

_INDIRIZZO_WORD = (0, 4, 8, 8)
_INDIRIZZO_BYTE = (0, 4, 8, 6)
_SINGOLO_OPERANDO = (
    26, 8, 4, 10, 12, 10, 10, 10, 10, 10, 12, 10, 10, 12, 6, 6,
)
_IMMEDIATO = (12, 14, 14, 14, 14, 8, 8, 10, 16, 6, 12, 12, 14, 12, 12, 12)


def cicli_base(op: int) -> int:
    if op >= 0x4000:
        indirizzo = _INDIRIZZO_BYTE if op & 0x1000 else _INDIRIZZO_WORD
        return 14 + indirizzo[(op >> 4) & 3] + indirizzo[(op >> 10) & 3]
    if op >= 0x2000:
        gruppo = (op >> 10) & 7
        modo = (op >> 4) & 3
        if gruppo == 4 or gruppo == 5:
            quanti = (op >> 6) & 15 or 16
            indirizzo = _INDIRIZZO_BYTE if quanti <= 8 else _INDIRIZZO_WORD
            if gruppo == 4:  # LDCR
                base = 20 + 2 * quanti
            else:  # STCR
                base = 42 if quanti < 8 else 44 if quanti == 8 else 60 if quanti == 16 else 58
            return base + indirizzo[modo]
        # COC, CZC, XOR, XOP, LDCR, STCR, MPY, DIV con overflow.
        return (14, 14, 14, 36, 0, 0, 52, 16)[gruppo] + _INDIRIZZO_WORD[modo]
    if op >= 0x1000:
        return 12 if op >= 0x1D00 else 8
    if 0x0800 <= op < 0x0C00:
        quanti = (op >> 4) & 15
        return 12 + 2 * quanti if quanti else 20
    if 0x0400 <= op < 0x0800:
        base = _SINGOLO_OPERANDO[(op >> 6) & 15]
        return base + _INDIRIZZO_WORD[(op >> 4) & 3] if base != 6 else base
    if 0x0200 <= op < 0x0400:
        return _IMMEDIATO[(op >> 5) & 15]
    return 6


CICLI_BASE = bytes(cicli_base(op) for op in range(0x10000))
