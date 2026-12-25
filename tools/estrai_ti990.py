#!/usr/bin/env python3
"""Estrae i file da un'immagine disco TI-990 / DS990 Model 1 (TX5) con settori da 288 byte.

Uso (dalla radice del laboratorio):
    python3 progetti/Emulatore-DS990/tools/estrai_ti990.py \
        --dsk estratti/DS990/dischi/mill_ok.dsk \
        --out estratti/DS990/dischi/estrazione_MILL

Formato implementato (verificato sui byte di mill_ok.dsk):
  - SC0 al settore 0: vnm[8] @0, tna @8, sbm @10, tbm @11, rl @12, slt @14,
    pi1[8] @46, pi2[8] @54, vda @64, vpl @66, spa @68.
  - DOR: nrc@0, nfl@2, nar@4, tfc@6, dnm@8[8], lvl@16, pnm@18[8], prs@32[2].
    I record FDR seguono il DOR nei settori successivi (nrc record).
  - FDR (134 byte): fnm@4[8], fl1@14, flg@16, prs@18, lrs@20, pas@22,
    paa@24, sas@26, saa@28, rfa@30, eom@32[4], bkm@36[4], ofm@40, fbq@42[4],
    btr@46, ebq@48[4], kdr@52, ud@54[6], cd@60[6], apb@66, bpa@67, mrs@68,
    sat@70[64] (16 coppie BE16: dimensione ADU, ADU iniziale).
  - Tipo file: fu = bit 14-15 di flg, ft = bit 9-10:
      fu=1 -> D (directory), fu=2 -> P (program), fu=0 e ft=1 -> S (sequenziale
      con tuple), fu=0 e ft=2 -> R (relative record).
  - Allocazione: extent primario (paa, pas) seguito dagli extent secondari
    presenti in sat (size>0).
  - Bitmap: `tbm` record da 256 byte a partire dal settore `sbm`.
    I bit degli ADU sono MSB-first dal byte 2 di ogni record.
  - File S: ogni ADU inizia con flag BE16 (0x4000 primo, 0xc000 intermedio,
    0x8000 ultimo); da offset 2 si susseguono tuple [len BE16][dati len]
    [len BE16]. Ci si ferma a flag 0x8000 o a tupla non valida.
  - File R non bloccati (senza blb=0x20): piu' record logici per ADU, agli
    offset 0, lrs, 2*lrs, ... (es. TABELLE lrs=140 -> offset 0 e 140).
  - File R bloccati / P / D (blb=0x20): un record logico per ADU a offset 0.
  - Numero record: R/P/D = eom; S = byte delle tuple / lrs (pari a eom-1).
  - Convenzione di output: dopo ogni record logico viene aggiunto un byte
    0x0a (newline), come nei file gia' presenti in 990_1 Floppy/mill/.
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

SECTOR = 288
RECORD_BITMAP = 256
TESTATA_BITMAP = 2


def be16(x: bytes, off: int) -> int:
    return struct.unpack_from(">H", x, off)[0]


def be32(x: bytes, off: int) -> int:
    return struct.unpack_from(">I", x, off)[0]


class Disco:
    def __init__(self, path: Path):
        self.path = path
        self.data = path.read_bytes()
        if len(self.data) % SECTOR:
            raise ValueError(f"dimensione immagine non multipla di {SECTOR}: {len(self.data)}")
        self.n_settori = len(self.data) // SECTOR
        self.sc0 = self.settore(0)
        self.vnm = self.sc0[0:8].decode("latin1").rstrip()
        self.tna = be16(self.sc0, 8)
        self.sbm = self.sc0[10]
        self.tbm = self.sc0[11]
        self.rl = be16(self.sc0, 12)
        self.slt = be16(self.sc0, 14)
        self.pi1 = self.sc0[46:54].decode("latin1").rstrip()
        self.pi2 = self.sc0[54:62].decode("latin1").rstrip()
        self.vda = be16(self.sc0, 64)
        self.vpl = be16(self.sc0, 66)
        self.spa = be16(self.sc0, 68)
        self.bitmap = b""
        self.hdr = 0
        if self.tbm and 0 < self.sbm <= self.n_settori - self.tbm:
            self.hdr = be16(self.settore(self.sbm), 0)
            # TX5 scrive record da 256 byte, uno per settore bitmap.
            # La word iniziale di ciascun record è esterna ai bit degli ADU.
            self.bitmap = b"".join(self.settore(n)[TESTATA_BITMAP:RECORD_BITMAP]
                                   for n in range(self.sbm, self.sbm + self.tbm))

    def settore(self, n: int) -> bytes:
        if not (0 <= n < self.n_settori):
            raise IndexError(f"settore {n} fuori immagine (0..{self.n_settori - 1})")
        return self.data[n * SECTOR : (n + 1) * SECTOR]

    def bit_allocato(self, adu: int) -> bool:
        """Bit bitmap MSB-first nella sequenza dei record, senza testate."""
        byte, posizione = divmod(adu, 8)
        if adu not in range(self.tna) or byte >= len(self.bitmap):
            return False
        return bool(self.bitmap[byte] & (0x80 >> posizione))


@dataclass
class Fdr:
    dir_sec: int
    slot: int
    fdr_sec: int
    raw: bytes
    hkc: int
    hkv: int
    nome: str
    fl1: int
    flg: int
    prs: int
    lrs: int
    pas: int
    paa: int
    sas: int
    saa: int
    rfa: int
    eom: int
    bkm: int
    ofm: int
    fbq: int
    btr: int
    ebq: int
    kdr: int
    ud: bytes
    cd: bytes
    apb: int
    bpa: int
    mrs: int
    sat: bytes

    @property
    def fu(self) -> int:
        return (self.flg >> 14) & 3

    @property
    def ft(self) -> int:
        return (self.flg >> 9) & 3

    @property
    def blb(self) -> bool:
        return bool(self.flg & 0x0020)

    @property
    def tipo(self) -> str:
        if self.fu == 1:
            return "D"
        if self.fu == 2:
            return "P"
        if self.fu == 0 and self.ft == 1:
            return "S"
        if self.fu == 0 and self.ft == 2:
            return "R"
        return "?"

    def extent(self) -> list[tuple[int, int]]:
        out = [(self.paa, self.pas)]
        for off in range(0, 64, 4):
            size = be16(self.sat, off)
            adu = be16(self.sat, off + 2)
            if size == 0 and adu == 0:
                continue
            if size > 0:
                out.append((adu, size))
        return out

    def adu_totali(self) -> int:
        return sum(sz for _, sz in self.extent())


@dataclass
class Dor:
    sec: int
    raw: bytes
    nrc: int
    nfl: int
    nar: int
    tfc: int
    dnm: str
    lvl: int
    pnm: str
    prs: int
    fdr: list[Fdr] = field(default_factory=list)


def leggi_fdr(disco: Disco, dir_sec: int, slot: int, fdr_sec: int) -> Fdr:
    x = disco.settore(fdr_sec)
    nome = x[4:12].decode("latin1").rstrip()
    return Fdr(
        dir_sec=dir_sec,
        slot=slot,
        fdr_sec=fdr_sec,
        raw=x,
        hkc=be16(x, 0),
        hkv=be16(x, 2),
        nome=nome,
        fl1=be16(x, 14),
        flg=be16(x, 16),
        prs=be16(x, 18),
        lrs=be16(x, 20),
        pas=be16(x, 22),
        paa=be16(x, 24),
        sas=be16(x, 26),
        saa=be16(x, 28),
        rfa=be16(x, 30),
        eom=be32(x, 32),
        bkm=be32(x, 36),
        ofm=be16(x, 40),
        fbq=be32(x, 42),
        btr=be16(x, 46),
        ebq=be32(x, 48),
        kdr=be16(x, 52),
        ud=x[54:60],
        cd=x[60:66],
        apb=x[66],
        bpa=x[67],
        mrs=be16(x, 68),
        sat=x[70:134],
    )


def leggi_dor(disco: Disco, sec: int) -> Dor:
    x = disco.settore(sec)
    d = Dor(
        sec=sec,
        raw=x,
        nrc=be16(x, 0),
        nfl=be16(x, 2),
        nar=be16(x, 4),
        tfc=be16(x, 6),
        dnm=x[8:16].decode("latin1").rstrip(),
        lvl=be16(x, 16),
        pnm=x[18:26].decode("latin1").rstrip(),
        prs=be16(x, 32),
    )
    for i in range(1, d.nrc + 1):
        f = leggi_fdr(disco, sec, i, sec + i)
        if f.nome.strip() and f.lrs > 0:
            d.fdr.append(f)
    return d


def estrai_s(disco: Disco, f: Fdr) -> tuple[bytes, list[str]]:
    """Restituisce il flusso dati concatenato delle tuple e note diagnostiche.

    Ogni gruppo di ADU inizia con flag 0x4000, prosegue con 0xc000 e termina
    con 0x8000; un file puo' avere piu' gruppi consecutivi (ciascuno riparte
    da 0x4000). Il flag 0x8000 non indica quindi la fine del file: la fine
    si riconosce quando un ADU non contiene tuple valide. Caso particolare
    osservato in TXROOT: l'ultimo ADU usato ha flag 0x0000 ma una tupla
    valida (record 95).
    """
    dati = bytearray()
    note: list[str] = []
    fine = False
    for base, size in f.extent():
        for k in range(size):
            adu = base + k
            if fine:
                note.append(f"ADU {adu} ignorato dopo la fine dei dati")
                continue
            x = disco.settore(adu)
            flag = be16(x, 0)
            pos = 2
            ntuple = 0
            while pos + 4 <= SECTOR:
                lung = be16(x, pos)
                if lung == 0 or pos + 4 + lung > SECTOR:
                    break
                if be16(x, pos + 2 + lung) != lung:
                    break
                dati.extend(x[pos + 2 : pos + 2 + lung])
                pos += 4 + lung
                ntuple += 1
            if ntuple == 0:
                if flag in (0x4000, 0xC000, 0x8000):
                    note.append(f"ADU {adu} flag={flag:04x} senza tuple valide: stop")
                else:
                    note.append(f"ADU {adu} flag={flag:04x} senza tuple valide: fine dati")
                fine = True
                continue
            if flag == 0:
                note.append(f"ADU {adu} flag=0000 ma tupla valida: incluso")
            elif flag not in (0x4000, 0xC000, 0x8000):
                note.append(f"ADU {adu} flag={flag:04x} anomalo ma tupla valida: incluso")
            if pos < SECTOR:
                note.append(
                    f"ADU {adu} residuo {SECTOR - pos} B a offset {pos}: "
                    f"{x[pos:].hex(' ')}"
                )
    return bytes(dati), note


def estrai_rpd(disco: Disco, f: Fdr) -> tuple[list[bytes], list[str]]:
    """Restituisce i record logici (senza newline) secondo extent e packing."""
    note: list[str] = []
    record: list[bytes] = []
    lrs = f.lrs
    if lrs <= 0:
        return [], [f"lrs={lrs} non valido"]
    if f.blb or f.tipo == "D":
        offset_list = [0]
    else:
        passo = max(1, SECTOR // lrs)
        offset_list = [i * lrs for i in range(passo) if (i + 1) * lrs <= SECTOR]
    for base, size in f.extent():
        for k in range(size):
            x = disco.settore(base + k)
            for off in offset_list:
                if off + lrs <= SECTOR:
                    record.append(x[off : off + lrs])
    if len(record) < f.eom:
        note.append(f"slot disponibili {len(record)} < eom {f.eom}")
    if len(record) > f.eom:
        note.append(f"slot disponibili {len(record)} > eom {f.eom}: uso i primi eom")
    return record[: f.eom], note


def sanitizza(nome: str | Path) -> str:
    n = str(nome).strip().lower()
    n = re.sub(r"[^a-z0-9_.-]", "_", n)
    return n


def scrivi_con_newline(path: Path, record: list[bytes]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        for r in record:
            fh.write(r)
            fh.write(b"\n")
    return sum(len(r) + 1 for r in record)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--dsk",
        default="estratti/DS990/dischi/mill_ok.dsk",
        help="immagine disco TI-990/DS990 Model 1 (default: estratti/DS990/dischi/mill_ok.dsk)",
    )
    ap.add_argument(
        "--out",
        default="estratti/DS990/dischi/estrazione_MILL",
        help="cartella di estrazione",
    )
    ap.add_argument(
        "--tsv",
        default=None,
        help="file TSV di riepilogo (default: <out>/_estrazione.tsv)",
    )
    args = ap.parse_args()

    dsk = Path(args.dsk)
    out = Path(args.out)
    tsv = Path(args.tsv) if args.tsv else out / "_estrazione.tsv"
    if not dsk.is_file():
        print(f"immagine non trovata: {dsk}", file=sys.stderr)
        return 2

    disco = Disco(dsk)
    print(
        f"volume {disco.vnm!r}: {disco.n_settori} settori, tna={disco.tna}, "
        f"sbm={disco.sbm}, vda={disco.vda}, vpl={disco.vpl}, pi1={disco.pi1!r}"
    )
    if disco.vda >= disco.n_settori:
        print("vda non valido", file=sys.stderr)
        return 2
    if not 0 < disco.tna <= min(disco.n_settori, len(disco.bitmap) * 8):
        print("bitmap mancante o troppo corta per il volume", file=sys.stderr)
        return 2

    out.mkdir(parents=True, exist_ok=True)
    (out / "_directory").mkdir(exist_ok=True)

    righe: list[list[str]] = []
    adu_mappa: dict[int, str] = {}
    errori: list[str] = []
    visti: set[int] = set()

    def percorri_dor(dor_sec: int, prefisso: Path, etichetta_dir: str) -> None:
        if dor_sec in visti:
            return
        visti.add(dor_sec)
        dor = leggi_dor(disco, dor_sec)
        print(
            f"directory {etichetta_dir!r} a settore {dor_sec}: "
            f"nrc={dor.nrc} nfl={dor.nfl} nar={dor.nar} dnm={dor.dnm!r}"
        )
        for f in dor.fdr:
            if not f.nome.strip():
                continue
            tipo = f.tipo
            sat_str = ",".join(f"{sz}@{ad}" for ad, sz in f.extent()[1:]) or "-"
            note: list[str] = []
            if f.lrs <= 0:
                errori.append(f"{etichetta_dir}/{f.nome}: lrs=0")
                continue
            if tipo == "S":
                flusso, note = estrai_s(disco, f)
                if len(flusso) % f.lrs:
                    note.append(
                        f"flusso {len(flusso)} B non multiplo di lrs {f.lrs} "
                        f"(resto {len(flusso) % f.lrs})"
                    )
                nrec = len(flusso) // f.lrs
                record = [flusso[i * f.lrs : (i + 1) * f.lrs] for i in range(nrec)]
                if flusso[nrec * f.lrs :]:
                    note.append(
                        f"scarto finale {len(flusso) - nrec * f.lrs} B: "
                        f"{flusso[nrec * f.lrs :].hex(' ')}"
                    )
                if f.eom != nrec + 1:
                    note.append(f"eom={f.eom} != nrec+1={nrec + 1}")
            else:
                record, note2 = estrai_rpd(disco, f)
                note.extend(note2)
            if tipo == "D":
                # File di directory: un record da lrs byte per ADU, salvato a parte.
                dest = out / "_directory" / (sanitizza(etichetta_dir) + "_" + sanitizza(f.nome) + ".dir")
            else:
                dest = prefisso / sanitizza(f.nome)
            nbytes = scrivi_con_newline(dest, record)
            # controllo bitmap e sovrapposizioni
            for base, size in f.extent():
                for k in range(size):
                    adu = base + k
                    if not disco.bit_allocato(adu):
                        note.append(f"ADU {adu} non marcato nel bitmap")
                    if adu in adu_mappa:
                        note.append(f"ADU {adu} condiviso con {adu_mappa[adu]}")
                    else:
                        adu_mappa[adu] = f"{etichetta_dir}/{f.nome}"
            riga = [
                str(etichetta_dir),
                f.nome,
                str(f.fdr_sec),
                f"0x{f.flg:04x}",
                tipo,
                str(f.prs),
                str(f.lrs),
                str(f.pas),
                str(f.paa),
                str(f.sas),
                str(f.saa),
                sat_str,
                str(f.eom),
                str(f.bkm),
                str(f.ofm),
                str(f.adu_totali()),
                str(len(record)),
                str(nbytes),
                str(dest.relative_to(out)),
                " | ".join(note),
            ]
            righe.append(riga)
            # ricorsione nei file di directory figli (escluso il self VCATALOG)
            if tipo == "D" and f.paa != disco.vda:
                percorri_dor(f.paa, prefisso / sanitizza(f.nome), f.nome)

    percorri_dor(disco.vda, out, Path("VCATALOG"))

    intest = [
        "dir",
        "nome",
        "settore_fdr",
        "flg",
        "tipo",
        "prs",
        "lrs",
        "pas",
        "paa",
        "sas",
        "saa",
        "sat_secondari",
        "eom",
        "bkm",
        "ofm",
        "adu_allocati",
        "record_scritti",
        "byte_scritti",
        "file",
        "note",
    ]
    with tsv.open("w", encoding="utf-8") as fh:
        fh.write("\t".join(intest) + "\n")
        for r in righe:
            fh.write("\t".join(r) + "\n")

    # statistiche bitmap e allocazione
    ones = sum(1 for a in range(disco.tna) if disco.bit_allocato(a))
    zeros = disco.tna - ones
    print(f"bitmap: {ones} ADU marcati, {zeros} liberi (tna={disco.tna}, hdr={disco.hdr})")
    print(f"ADU attribuiti a file: {len(adu_mappa)}")
    print(f"file estratti: {len(righe)} (inclusi file di directory)")
    if errori:
        for e in errori:
            print("ERRORE:", e, file=sys.stderr)
    print(f"riepilogo: {tsv}")
    return 1 if errori else 0


if __name__ == "__main__":
    raise SystemExit(main())
