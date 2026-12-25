"""HFE v1 con settori TI FD1000 DSDD o FD800 SSSD."""

from __future__ import annotations

import re
from binascii import crc_hqx
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from struct import pack, pack_into, unpack_from

FIRME_HFE = (b"HXCPICFE", b"HXCHFEV3")
_BIT_LSB = tuple(f"{i:08b}"[::-1].encode() for i in range(256))
_MARCHE_MFM = re.compile(rb"0001000100010001001000100100010[01]")


def _bit_fm(byte: int, clock: int) -> bytes:
    # HFE registra il FM a doppio campionamento.
    return "".join(f"{c}0{d}0" for c, d in zip(f"{clock:08b}", f"{byte:08b}")).encode()


_MARCHE_FM = re.compile(b"|".join(_bit_fm(m, 0xC7) for m in (0xFE, 0xFB, 0xF8)))


@dataclass(frozen=True)
class TracciaHFE:
    inizio: int
    lunghezza: int
    campi: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class ImmagineHFE:
    dati: bytes
    ordini: tuple[tuple[int, ...], ...]
    crc_id_errati: dict[int, int]
    crc_dati_errati: dict[int, int]
    marche_dati: dict[int, int]
    contenitore: bytes
    tracce: tuple[TracciaHFE, ...]

    @property
    def consente_scrittura(self) -> bool:
        return self.contenitore[20] == 0xFF

    def applica_overlay(self, overlay: Mapping[int, bytes],
                        formattate: Mapping[int, Sequence[int]],
                        marche_dati: Mapping[int, int]) -> bytes:
        """Aggiorna i campi mantenendo la posizione dei record e dei gap."""
        if not overlay:
            return self.contenitore
        if not self.consente_scrittura:
            raise ValueError("L'overlay HFE richiede un disco scrivibile")
        lati = self.contenitore[10]
        copia = bytearray(self.contenitore)
        tracce = sorted({adu // SETTORI for adu in overlay})
        for n in tracce:
            traccia = self.tracce[n]
            flusso = bytearray(_leggi_lato(copia, traccia.inizio, traccia.lunghezza))
            riformatta = n in formattate
            ordine = formattate[n] if riformatta else self.ordini[n]
            cilindro, lato = divmod(n, lati)
            for settore, (pos_id, pos_dati) in zip(ordine, traccia.campi, strict=True):
                adu = n * SETTORI + settore
                dati = overlay.get(adu)
                if lati == 2:
                    if riformatta:
                        _scrivi_campo_mfm(flusso, pos_id, 0x0A, _id_dsdd(cilindro, lato, settore))
                    if dati is not None:
                        _scrivi_campo_mfm(flusso, pos_dati, 0x0B, dati)
                else:
                    if riformatta:
                        _scrivi_campo_fm(flusso, pos_id, 0xFE, _id_sssd(cilindro, settore))
                    if dati is not None:
                        _scrivi_campo_fm(flusso, pos_dati, marche_dati.get(adu, 0xFB), dati)
            for i in range(0, traccia.lunghezza, 256):
                spezzone = flusso[i:i + 256]
                base = traccia.inizio + i * 2
                copia[base:base + len(spezzone)] = spezzone
        return bytes(copia)


def _leggi_lato(immagine: bytes | bytearray, inizio: int, n: int) -> bytes:
    return b"".join(immagine[inizio + i * 2:inizio + i * 2 + min(256, n - i)]
                    for i in range(0, n, 256))


def _record(bit: bytes, inizio: int, n: int, passo: int) -> bytes:
    dati = bit[inizio + passo:inizio + n * 16 * passo:2 * passo]
    return bytes(int(dati[i:i + 8], 2) for i in range(0, len(dati), 8))


def _campi_traccia(flussi: bytes, lati: int, dimensione: int) -> list[tuple[int, bytes]]:
    bit = b"".join(_BIT_LSB[b] for b in flussi)
    mfm = lati == 2
    passo = 1 if mfm else 2
    dimensione_id = 6 if mfm else 4
    firma = _MARCHE_MFM if mfm else _MARCHE_FM
    # Una marca o un record possono attraversare l'indice del giro.
    prefisso = 16 if mfm else 0
    circolare = bit[-prefisso:] + bit if prefisso else bit
    circolare += bit[:(dimensione + 3) * 16 * passo]
    campi = []
    for marca in firma.finditer(circolare):
        inizio = marca.start() + prefisso
        if inizio >= prefisso + len(bit):
            break
        codice = _record(circolare, inizio, 1, passo)[0]
        n = dimensione_id if codice in (0x0A, 0xFE) else dimensione
        campi.append((marca.start(), _record(circolare, inizio, n + 3, passo)))
    if campi and campi[0][1][0] not in (0x0A, 0xFE):
        campi.append(campi.pop(0))
    return campi


def leggi_hfe(immagine: bytes) -> ImmagineHFE:
    if len(immagine) < 512 or immagine[:9] != b"HXCPICFE\x00":
        raise ValueError("È supportato il contenitore HFE v1")
    cilindri, lati = immagine[9:11]
    if cilindri != 77 or lati not in (1, 2):
        raise ValueError("Geometria HFE attesa di 77 cilindri e 1 o 2 lati")
    dimensione = 288 if lati == 2 else 128
    tabella = unpack_from("<H", immagine, 18)[0] * 512
    if tabella < 512 or tabella + cilindri * 4 > len(immagine):
        raise ValueError("Tabella tracce HFE fuori dal file")

    dati = bytearray(cilindri * lati * 26 * dimensione)
    ordini = []
    crc_id_errati = {}
    crc_dati_errati = {}
    marche_dati = {}
    tracce = []
    blocchi_usati: set[int] = set()
    for c in range(cilindri):
        blocco, lunghezza = unpack_from("<HH", immagine, tabella + c * 4)
        if blocco * 512 < tabella + cilindri * 4 or lunghezza == 0 or lunghezza % 2:
            raise ValueError(f"Tabella tracce HFE non valida al cilindro {c}")
        byte_lato = lunghezza // 2
        blocchi = range(blocco, blocco + (byte_lato + 255) // 256)
        if not blocchi_usati.isdisjoint(blocchi):
            raise ValueError(f"Tracce HFE sovrapposte al cilindro {c}")
        blocchi_usati.update(blocchi)
        for l in range(lati):
            inizio = blocco * 512 + l * 256
            flusso = _leggi_lato(immagine, inizio, byte_lato)
            if len(flusso) != byte_lato:
                raise ValueError(f"Traccia HFE incompleta al cilindro {c}, lato {l}")
            campi = _campi_traccia(flusso, lati, dimensione)
            if len(campi) != 52:
                raise ValueError(f"Attesi 26 settori TI al cilindro {c}, lato {l}")
            ordine = []
            posizioni = []
            for (pos_id, ident), (pos_dati, record) in zip(campi[::2], campi[1::2]):
                if lati == 2:
                    testata = ident[:4] == bytes((0x0A, l << 3, c, 26)) and ident[5:7] == b"\x01\x20"
                    settore = ident[4]
                    marca_valida = record[0] == 0x0B
                else:
                    testata = ident[:3] == bytes((0xFE, c, 0)) and ident[4] == 0
                    settore = ident[3] - 1
                    marca_valida = record[0] in (0xFB, 0xF8)
                if (not testata or not marca_valida or len(record) != dimensione + 3
                        or settore not in range(26) or settore in ordine):
                    raise ValueError(f"Indirizzo o campo TI incompatibile al cilindro {c}, lato {l}")

                ordine.append(settore)
                posizioni.append((pos_id, pos_dati))
                adu = (c * lati + l) * 26 + settore
                dati[adu * dimensione:(adu + 1) * dimensione] = record[1:-2]
                if crc_hqx(ident, 0xFFFF):
                    crc_id_errati[adu] = int.from_bytes(ident[-2:], "big")
                if crc_hqx(record, 0xFFFF):
                    crc_dati_errati[adu] = int.from_bytes(record[-2:], "big")
                if record[0] == 0xF8:
                    marche_dati[adu] = 0xF8
            ordini.append(tuple(ordine))
            tracce.append(TracciaHFE(inizio, byte_lato, tuple(posizioni)))

    return ImmagineHFE(bytes(dati), tuple(ordini), crc_id_errati, crc_dati_errati,
                      marche_dati, bytes(immagine), tuple(tracce))


CILINDRI = 77
LATI = 2
SETTORI = 26
BYTE_SETTORE = 288
BYTE_SETTORE_FM = 128
BITRATE_KBIT = 500
RPM = 360
BYTE_TRACCIA = round(BITRATE_KBIT * 1_000 * 60 / RPM / 8)
RIEMPIMENTO = bytes.fromhex("DB67") * (BYTE_SETTORE // 2)

BLOCCO_HFE = 512
RIBALTA_BIT = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))


def codifica_mfm(byte: int, precedente: int, clock_omesso: int = 0) -> int:
    word = 0
    for posizione in range(7, -1, -1):
        dato = (byte >> posizione) & 1
        clock = int(not (precedente or dato or (clock_omesso & (1 << posizione))))
        word = (word << 2) | (clock << 1) | dato
        precedente = dato
    return word


MFM = tuple(tuple(pack(">H", codifica_mfm(byte, precedente))
                  for byte in range(256)) for precedente in (0, 1))


def _id_dsdd(cilindro: int, lato: int, settore: int) -> bytes:
    return pack(">HHH", (lato << 11) | cilindro, (SETTORI << 8) | settore, BYTE_SETTORE)


def _id_sssd(cilindro: int, settore: int) -> bytes:
    return bytes((cilindro, 0, settore + 1, 0))


def _sostituisci_bit(flusso: bytearray, posizione: int, nuovo: bytes) -> tuple[int, int]:
    """Sostituisce una sequenza LSB-first nel giro, anche fuori allineamento."""
    n = len(flusso)
    byte, scarto = divmod(posizione, 8)
    byte %= n
    if scarto:
        maschera = (1 << scarto) - 1
        for dato in nuovo:
            flusso[byte] = (flusso[byte] & maschera) | ((dato << scarto) & 0xFF)
            byte = (byte + 1) % n
            flusso[byte] = (flusso[byte] & ~maschera) | (dato >> (8 - scarto))
    else:
        prima = min(n - byte, len(nuovo))
        flusso[byte:byte + prima] = nuovo[:prima]
        flusso[:len(nuovo) - prima] = nuovo[prima:]
        byte = (byte + len(nuovo)) % n
    return byte, scarto


def _scrivi_campo_mfm(flusso: bytearray, posizione: int, marca: int, dati: bytes) -> None:
    crc = crc_hqx(bytes([marca]) + dati, 0xFFFF)
    codificati = bytearray()
    precedente = marca & 1
    for dato in dati + pack(">H", crc):
        codificati.extend(MFM[precedente][dato])
        precedente = dato & 1
    byte, scarto = _sostituisci_bit(flusso, posizione + 16, codificati.translate(RIBALTA_BIT))

    # Il clock del primo bit che segue il CRC dipende dal nuovo
    # ultimo bit dati. Il resto del gap rimane quello dell'immagine.
    seguente, bit = divmod(byte * 8 + scarto + 1, 8)
    dato = (flusso[seguente % len(flusso)] >> bit) & 1
    flusso[byte] = ((flusso[byte] & ~(1 << scarto))
                    | (int(not (precedente or dato)) << scarto))


def _codifica_fm(byte: int, clock: int) -> bytes:
    return pack(">I", int(_bit_fm(byte, clock), 2))


FM = tuple(_codifica_fm(byte, 0xFF) for byte in range(256))


def _campo_fm(marca: int, dati: bytes) -> bytes:
    crc = crc_hqx(bytes([marca]) + dati, 0xFFFF)
    return _codifica_fm(marca, 0xC7) + b"".join(FM[b] for b in dati + pack(">H", crc))


def _scrivi_campo_fm(flusso: bytearray, posizione: int, marca: int, dati: bytes) -> None:
    # La scrittura di un record di controllo cambia anche la marca FB/F8.
    _sostituisci_bit(flusso, posizione, _campo_fm(marca, dati).translate(RIBALTA_BIT))


def codifica_traccia(cilindro: int, lato: int, dati: bytes,
                     ordine: Sequence[int]) -> bytes:
    traccia = bytearray()
    # Il gap attraversa l'indice, quindi l'ultimo dato del giro precedente è 1.
    precedente = 1

    def emetti(dati: bytes) -> None:
        nonlocal precedente
        for byte in dati:
            traccia.extend(MFM[precedente][byte])
            precedente = byte & 1

    def campo(marca: int, dati: bytes) -> None:
        nonlocal precedente
        # La marca TI omette l'impulso di clock del terzo bit zero.
        traccia.extend(pack(">H", codifica_mfm(marca, precedente, clock_omesso=0x20)))
        precedente = marca & 1
        crc = crc_hqx(bytes([marca]) + dati, 0xFFFF)
        emetti(dati + pack(">H", crc))

    emetti(b"\x55" * 80)
    for settore in ordine:
        emetti(b"\x55" * 12)
        campo(0x0A, _id_dsdd(cilindro, lato, settore))
        emetti(b"\x55" * (21 + 8))
        inizio = settore * BYTE_SETTORE
        campo(0x0B, dati[inizio:inizio + BYTE_SETTORE])
        emetti(b"\x55" * 51)

    emetti(b"\x55" * (BYTE_TRACCIA - len(traccia) // 2))
    return bytes(traccia).translate(RIBALTA_BIT)


def _codifica_traccia_fm(cilindro: int, dati: bytes, ordine: Sequence[int],
                         marche_dati: Mapping[int, int]) -> bytes:
    traccia = bytearray(FM[0] * 52 + _codifica_fm(0xFC, 0xD7) + FM[0] * 25)
    for settore in ordine:
        traccia.extend(FM[0] * 6 + _campo_fm(0xFE, _id_sssd(cilindro, settore)))
        inizio = settore * BYTE_SETTORE_FM
        adu = cilindro * SETTORI + settore
        marca = marche_dati.get(adu, 0xFB)
        traccia.extend(FM[0] * 17 + _campo_fm(marca, dati[inizio:inizio + BYTE_SETTORE_FM]))
        traccia.extend(FM[0] * 27)
    traccia.extend(FM[0] * (BYTE_TRACCIA // 2 - len(traccia) // 4))
    return bytes(traccia).translate(RIBALTA_BIT)


def crea_hfe(dati: bytes | None = None, ordini: Mapping[int, Sequence[int]] | None = None,
             *, marche_dati: Mapping[int, int] | None = None) -> bytes:
    if dati is None:
        dati = RIEMPIMENTO * (CILINDRI * LATI * SETTORI)
    if len(dati) == CILINDRI * SETTORI * BYTE_SETTORE_FM:
        n_lati, dimensione = 1, BYTE_SETTORE_FM
    elif len(dati) == CILINDRI * LATI * SETTORI * BYTE_SETTORE:
        n_lati, dimensione = LATI, BYTE_SETTORE
    else:
        raise ValueError("Immagine logica attesa SSSD da 256256 B o DSDD da 1153152 B")
    ordini = ordini or {}
    marche_dati = marche_dati or {}
    if marche_dati and (n_lati != 1 or any(
            adu not in range(CILINDRI * SETTORI) or marca != 0xF8
            for adu, marca in marche_dati.items())):
        raise ValueError("Marche dei record di controllo FM non valide")
    standard = tuple(range(SETTORI))
    for traccia, ordine in ordini.items():
        if traccia not in range(CILINDRI * n_lati) or sorted(ordine) != list(standard):
            raise ValueError(f"Ordine dei settori non valido sulla traccia {traccia}")

    byte_traccia = SETTORI * dimensione
    immagine = bytearray(b"\xff" * (2 * BLOCCO_HFE))
    immagine[:12] = b"HXCPICFE" + bytes((0, CILINDRI, n_lati, 2 if n_lati == 1 else 0))
    # Modalità Shugart generica, LUT nel blocco 1, scrittura abilitata.
    pack_into("<HHBBH", immagine, 12, BITRATE_KBIT, RPM, 7, 0, 1)
    for cilindro in range(CILINDRI):
        lati = []
        for lato in range(n_lati):
            traccia = cilindro * n_lati + lato
            inizio = traccia * byte_traccia
            settori = dati[inizio:inizio + byte_traccia]
            ordine = ordini.get(traccia, standard)
            if n_lati == 1:
                lati.append(_codifica_traccia_fm(cilindro, settori, ordine, marche_dati))
            else:
                lati.append(codifica_traccia(cilindro, lato, settori, ordine))
        lunghezza = len(lati[0])
        if n_lati == 1:
            # La tabella HFE conta sempre i due canali interlacciati.
            lati.append(bytes(lunghezza))
        pack_into("<HH", immagine, BLOCCO_HFE + 4 * cilindro,
                  len(immagine) // BLOCCO_HFE, lunghezza * 2)
        for i in range(0, lunghezza, BLOCCO_HFE // 2):
            for lato in lati:
                lato_blocco = lato[i:i + BLOCCO_HFE // 2]
                immagine.extend(lato_blocco.ljust(BLOCCO_HFE // 2, b"\0"))
    return bytes(immagine)
