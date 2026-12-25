"""Campi ID e dati del floppy sulle porte della scheda A3.

Il formato deriva dalle tabelle 1-15 e 1-16 di TI 2261885-9701.
La rotazione è discreta. Ogni apertura del gate passa alla prossima
marca, anche se il processore ha scartato il campo precedente.
"""

from __future__ import annotations

from binascii import crc_hqx
from collections import deque
from struct import iter_unpack, pack

from immagine_hfe import FIRME_HFE, crea_hfe, leggi_hfe


class LettoreA3:
    CILINDRI = 77
    SETTORI = 26

    def __init__(self, immagine: bytes, lato: int = 0, *, scrivibile: bool = False):
        self._hfe = None
        if immagine.startswith(FIRME_HFE):
            self._hfe = leggi_hfe(immagine)
            if scrivibile and not self._hfe.consente_scrittura:
                raise ValueError("L'intestazione HFE indica un disco protetto in scrittura")
            immagine = self._hfe.dati
        settori_per_lato = self.CILINDRI * self.SETTORI
        if len(immagine) == settori_per_lato * 128:
            self.lati = 1
            self.dimensione = 128
        elif len(immagine) == settori_per_lato * 2 * 288:
            self.lati = 2
            self.dimensione = 288
        else:
            raise ValueError("Immagine attesa SSSD da 256256 B o DSDD da 1153152 B")
        self.immagine = bytes(immagine)
        self.scrivibile = scrivibile
        self._overlay: dict[int, bytes] = {}
        self._ordini = dict(enumerate(self._hfe.ordini)) if self._hfe else {}
        self._marche_dati = self._hfe.marche_dati.copy() if self._hfe else {}
        self._riformattate: dict[int, tuple[int, ...]] = {}
        self._preamboli: dict[int, int] = {}
        self._ordine_standard = tuple(range(self.SETTORI))
        self.riporta_a_riposo()
        self.lato = lato

    @property
    def ha_scritture(self) -> bool:
        return bool(self._overlay)

    def riporta_a_riposo(self) -> None:
        """Azzera il drive lasciando montato il supporto con il suo overlay."""
        self.lato = 0
        self.cilindro = 0
        self._preamboli.clear()
        self._campo = 0
        self._parole: deque[int] = deque()
        self._gate = False
        self._step = False
        self._direzione = 0
        self._prima_parola = True
        self._resto_crc = 0xFFFF
        self.crc_valido = False
        self.crc_id_errato = False
        self._settore = 0
        self._indice = True
        self._inizio_giro = False
        self._preambolo: int | None = None
        self._scrittura = False
        self._dati_abilitati = False
        self._marca = 0
        self._uscita: list[int] = []
        self._id_scritti: list[int] = []
        self._dati_scritti: dict[int, bytes] = {}

    @property
    def lato(self) -> int:
        return self._lato

    @lato.setter
    def lato(self, valore: int) -> None:
        if valore not in range(self.lati):
            raise ValueError("Lato assente sull'immagine")
        self._lato = valore

    def _prossimo_campo(self) -> None:
        posizione, dati = divmod(self._campo, 2)
        settore = self.ordine_settori(self.traccia)[posizione]
        self._settore = settore
        self._campo = (self._campo + 1) % (2 * self.SETTORI)
        doppia = self.lati == 2
        adu = self.traccia * self.SETTORI + settore
        self.crc_id_errato = False
        if dati:
            marca = 0x550B if doppia else 0x00FB
            marca = self._marche_dati.get(adu, marca)
            campo = self.settore(adu)
        elif doppia:
            marca = 0x550A
            campo = pack(">HHH", self.cilindro | (self.lato << 11),
                         (self.SETTORI << 8) | settore, self.dimensione)
        else:
            marca = 0x00FE
            campo = pack(">BBBB", self.cilindro, 0, settore + 1, 0)

        # La prima metà della word di marca è esterna al calcolo del CRC.
        crc = crc_hqx(bytes([marca & 0xFF]) + campo, 0xFFFF)
        if self._hfe is not None:
            if dati and adu not in self._overlay:
                crc = self._hfe.crc_dati_errati.get(adu, crc)
            elif not dati and self.traccia not in self._riformattate:
                self.crc_id_errato = adu in self._hfe.crc_id_errati
                crc = self._hfe.crc_id_errati.get(adu, crc)
        self._parole.append(marca)
        self._parole.extend(w for w, in iter_unpack(">H", campo))
        self._parole.extend((crc, self._gap()))

    def _gap(self) -> int:
        return 0x5555 if self.lati == 2 else 0

    @property
    def traccia(self) -> int:
        return self.cilindro * self.lati + self.lato

    def ordine_settori(self, traccia: int) -> tuple[int, ...]:
        """Numeri di settore in ordine di passaggio sotto la testina."""
        return self._ordini.get(traccia, self._ordine_standard)

    def settore(self, adu: int) -> bytes:
        dati = self._overlay.get(adu)
        if dati is not None:
            return dati
        inizio = adu * self.dimensione
        return self.immagine[inizio:inizio + self.dimensione]

    def esporta(self) -> bytes:
        """Restituisce l'immagine logica con l'overlay applicato."""
        copia = bytearray(self.immagine)
        for adu, dati in self._overlay.items():
            inizio = adu * self.dimensione
            copia[inizio:inizio + self.dimensione] = dati
        return bytes(copia)

    def esporta_hfe(self) -> bytes:
        """Esporta l'overlay nel contenitore HFE o codifica un IMG."""
        if self._hfe is not None:
            return self._hfe.applica_overlay(self._overlay, self._riformattate, self._marche_dati)
        return crea_hfe(self.esporta(), self._ordini, marche_dati=self._marche_dati)

    @property
    def ha_record_cancellati(self) -> bool:
        return bool(self._marche_dati)

    @property
    def errori_crc_residui(self) -> bool:
        """Indica se servono i metadati HFE per conservare CRC errati."""
        if self._hfe is None:
            return False
        return (any(adu not in self._overlay for adu in self._hfe.crc_dati_errati)
                or any(adu // self.SETTORI not in self._riformattate
                       for adu in self._hfe.crc_id_errati))

    def leggi_indice(self) -> int:
        """Avanza al prossimo fronte di indice nel modello discreto."""
        self._indice = not self._indice
        self._inizio_giro = not self._indice
        return int(self._indice)

    def leggi(self) -> int:
        if self._preambolo is not None:
            return self._preambolo
        if not self._gate or not self._parole:
            return self._gap()
        parola = self._parole.popleft()
        if self._parole:
            # La prima word include la marca nel byte basso. Il CRC
            # appena inizializzato riceve qui solo quel byte.
            if self._prima_parola:
                valore = bytes([parola & 0xFF])
                self._prima_parola = False
            else:
                valore = pack(">H", parola)
            self._resto_crc = crc_hqx(valore, self._resto_crc)
            if len(self._parole) == 1:  # Rimane il gap, esterno al CRC.
                self.crc_valido = self._resto_crc == 0
        return parola

    def scrivi_porta(self, porta: int, parola: int) -> None:
        if not (self._scrittura and self._gate and self._dati_abilitati):
            return
        if porta == (0x8020 if self.lati == 2 else 0x80E0):
            self._marca = parola
            self._uscita.clear()
        elif porta == 0x8000 and self._marca and len(self._uscita) < self.dimensione // 2:
            self._uscita.append(parola)

    def _chiudi_campo_scrittura(self) -> None:
        if self._marca in (0x550A, 0x00FE):
            # La prima passata del format scrive un giro di riempimento.
            if self._uscita[:2] == [0xFFFF, 0xFFFF]:
                self._preamboli[self.traccia] = self._uscita[0]
            elif self._marca == 0x00FE and len(self._uscita) == 2:
                traccia, record = self._uscita
                settore = (record >> 8) - 1
                if traccia == self.cilindro << 8 and not (record & 0xFF) and settore in range(self.SETTORI):
                    self._id_scritti.append(settore)
            elif self._marca == 0x550A and len(self._uscita) == 3:
                traccia, settore, lunghezza = self._uscita
                if (traccia == (self.cilindro | (self.lato << 11))
                        and settore >> 8 == self.SETTORI
                        and (settore & 0xFF) < self.SETTORI
                        and lunghezza == self.dimensione):
                    self._id_scritti.append(settore & 0xFF)
        elif self._marca in (0x550B, 0x00FB, 0x00F8) and len(self._uscita) == self.dimensione // 2:
            dati = pack(f">{len(self._uscita)}H", *self._uscita)
            if self._id_scritti:
                self._dati_scritti[self._id_scritti[-1]] = dati
            else:
                adu = self.traccia * self.SETTORI + self._settore
                self._overlay[adu] = dati
                if self._marca == 0x00F8:
                    self._marche_dati[adu] = self._marca
                else:
                    self._marche_dati.pop(adu, None)
        self._marca = 0
        self._uscita.clear()

    def _chiudi_scrittura(self) -> None:
        self._chiudi_campo_scrittura()
        if (len(self._id_scritti) == self.SETTORI
                and len(self._dati_scritti) == self.SETTORI):
            self._ordini[self.traccia] = tuple(self._id_scritti)
            self._riformattate[self.traccia] = self._ordini[self.traccia]
            inizio = self.traccia * self.SETTORI
            for settore, dati in self._dati_scritti.items():
                self._overlay[inizio + settore] = dati
                self._marche_dati.pop(inizio + settore, None)
            self._preamboli.pop(self.traccia, None)
            self._campo = 0
        self._id_scritti.clear()
        self._dati_scritti.clear()
        self._inizio_giro = False

    def uscita_cru(self, bit: int, valore: int) -> None:
        """Ipotesi di cablaggio ricavate dai cicli della ROM A2."""
        if bit == 4:
            if not valore and not self._gate:
                self._parole.clear()
                if self._inizio_giro and not self._scrittura and self.traccia in self._preamboli:
                    self._preambolo = self._preamboli[self.traccia]
                else:
                    self._prossimo_campo()
                self._inizio_giro = False
                self._prima_parola = True
                self._resto_crc = 0xFFFF
                self.crc_valido = False
            elif valore:
                self._preambolo = None
                if self._scrittura:
                    self._chiudi_campo_scrittura()
            self._gate = not valore
        elif bit == 5:
            self._dati_abilitati = bool(valore)
        elif bit == 0x0F and self.scrivibile:
            if self._scrittura and not valore:
                self._chiudi_scrittura()
            self._scrittura = bool(valore)
        elif bit == 0x0D:
            self._direzione = valore
        elif bit == 0x0C:
            if self._step and not valore:
                delta = 1 if self._direzione else -1
                self.cilindro = max(0, min(self.cilindro + delta, self.CILINDRI - 1))
            self._step = bool(valore)
