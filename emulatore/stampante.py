"""Stampante LP01 sul canale seriale del DS990/1, vista da TX5 LP771."""

BASE_CRU_LP01 = 0xB0
BIT_LP01_PRONTA = BASE_CRU_LP01 + 15
BIT_LP01_INVIA = BASE_CRU_LP01 + 18
BIT_LP01_TRASMESSO = BASE_CRU_LP01 + 22
IRQ_LP01 = 7


class StampanteLP01:
    """Riceve record ASCII a 7 bit e conferma ogni carattere via IRQ7."""

    def __init__(self) -> None:
        self._carta = bytearray()

    def collega(self, macchina) -> None:
        """Azzera l'interfaccia, conservando quanto già stampato."""
        self._dati = 0
        self._in_attesa = 0
        self._trasmesso = False
        self.irq_pendente = False
        macchina.imposta_ingresso_cru(BIT_LP01_PRONTA, 1)
        macchina.imposta_ingresso_cru(BIT_LP01_TRASMESSO, self._leggi_trasmesso)
        macchina.aggiungi_callback_scrittura_cru(self._scrivi)

    def _leggi_trasmesso(self, _bit: int) -> int:
        return int(self._trasmesso)

    def _scrivi(self, bit: int, valore: int) -> None:
        indice = bit - BASE_CRU_LP01
        if 0 <= indice < 8:
            maschera = 1 << indice
            self._dati = (self._dati & ~maschera) | (valore << indice)
        elif bit == BIT_LP01_INVIA and valore:
            # LP771 scrive anche il bit di parità. La carta riceve 7 bit ASCII.
            self._in_attesa = self._dati & 0x7F
            self.irq_pendente = True
        elif bit == BIT_LP01_TRASMESSO and not valore:
            self._trasmesso = False

    def conferma_carattere(self) -> None:
        self._carta.append(self._in_attesa)
        self.irq_pendente = False
        self._trasmesso = True

    @property
    def lunghezza(self) -> int:
        return len(self._carta)

    def testo(self, *, da: int = 0, a: int | None = None) -> str:
        dati = self._carta[da:a]
        testo = dati.decode("ascii").replace("\r\n", "\n").replace("\r", "\n")
        return "".join(c for c in testo if c in "\n\t\f" or " " <= c <= "~")
