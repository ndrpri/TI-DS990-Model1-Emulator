"use strict";

const elemento = id => document.getElementById(id);
const monitor = elemento("monitor");
const unita = elemento("unita");
const esempio = elemento("esempio");
const file = elemento("file");
const messaggio = elemento("messaggio");
const gruppoSpie = elemento("spie-ti");
const spie = gruppoSpie.querySelectorAll("span");
const flussoSpie = new EventSource("/spie");
const velocitaMax = elemento("velocita-max");
const tabulato = elemento("tabulato-lp01");
const tasti = [];
const speciali = {
  Enter: "\r", Tab: "\t", Escape: "\x1b", Backspace: "\x7f", Delete: "\x7f",
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  Home: "home", Insert: "insert-char",
};
const funzioneTI = /^F(?:[1-9]|10)$/;
const tastoRipeti = elemento("ripeti");
const modificatori = {ucl: true, shift: false, control: false};
const tastiModificatori = document.querySelectorAll("[data-modificatore]");
const tastiCarattere = new Map();
for (const pulsante of document.querySelectorAll(".ti-centro [data-scan]")) {
  const base = pulsante.lastChild?.textContent.trim().toLowerCase() || " ";
  const alternativo = pulsante.querySelector("span")?.textContent.trim();
  tastiCarattere.set(base, pulsante);
  if (alternativo) tastiCarattere.set(alternativo, pulsante);
}
const comandiVirtuali = {esc: "\x1b", return: "\r", skip: "\t"};
let ripetizione;
let dati;
let fotogramma;
let lunghezzaStampaVista;
let ultimoByteStampa = 0;
let occupata = false;
let invioTasti = false;
let erroreConnessione = false;
let spieInDiretta = false;

function mostraMessaggio(testo, errore = false) {
  messaggio.textContent = testo;
  messaggio.hidden = !testo;
  messaggio.classList.toggle("errore", errore);
}

async function richiesta(percorso, opzioni) {
  const risposta = await fetch(percorso, opzioni);
  if (!risposta.ok) {
    const problema = await risposta.json();
    throw new Error(problema.errore);
  }
  return risposta;
}

function aggiornaControlli() {
  const disco = dati?.unita[Number(unita.value)];
  elemento("monta-file").disabled = occupata || !file.files.length;
  elemento("monta-esempio").disabled = occupata || !esempio.value;
  elemento("espelli").disabled = occupata || !disco?.nome;
  elemento("scarica").disabled = occupata || !disco?.scrivibile;
  elemento("riavvia").disabled = occupata;
  velocitaMax.disabled = occupata || dati?.ritmo_reale === undefined;
}

function aggiornaEsempi() {
  const precedente = esempio.value;
  const esempi = (dati?.esempi ?? []).filter(voce => unita.value !== "0" || voce.avviabile);
  esempio.replaceChildren(...esempi.map(voce => new Option(voce.nome, voce.id)));
  if (esempi.some(voce => voce.id === precedente)) esempio.value = precedente;
  aggiornaControlli();
}

function aggiornaSpie(livelli, massimo = 15) {
  const attive = [];
  spie.forEach((spia, indice) => {
    const livello = livelli[indice] ?? 0;
    spia.style.setProperty("--luce", livello / massimo);
    spia.classList.toggle("accesa", livello === massimo);
    if (livello) attive.push(spia.textContent);
  });
  gruppoSpie.setAttribute("aria-label", attive.length ? `Spie attive ${attive.join(", ")}` : "Spie spente");
}

flussoSpie.onmessage = ({data}) => {
  spieInDiretta = true;
  aggiornaSpie(JSON.parse(data));
};
flussoSpie.onerror = () => { spieInDiretta = false; };

async function aggiornaStampante({sessione_stampa: sessione, lunghezza_stampa: fine}) {
  if (!sessione) return;
  const chiave = `lp01-${sessione}`;
  const inizio = localStorage.getItem(chiave);
  if (inizio === null) localStorage.setItem(chiave, String(fine));
  if (lunghezzaStampaVista !== fine) {
    lunghezzaStampaVista = fine;
    ultimoByteStampa = performance.now();
  }
  // LP01 trasmette caratteri senza un segnale di fine tabulato.
  if (inizio === null || Number(inizio) >= fine || performance.now() - ultimoByteStampa < 1200
      || !document.hasFocus() || document.body.classList.contains("stampa-lp01")) return;
  const risposta = await richiesta(`/stampa?da=${inizio}&a=${fine}`);
  const testo = await risposta.text();
  if (!document.hasFocus() || localStorage.getItem(chiave) !== inizio) return;
  localStorage.setItem(chiave, String(fine));
  if (!testo.trim()) return;

  const pagine = testo.split("\f");
  if (pagine.length > 1 && !pagine.at(-1).trim()) pagine.pop();
  tabulato.replaceChildren(...pagine.map(pagina => {
    const foglio = document.createElement("pre");
    foglio.textContent = pagina;
    return foglio;
  }));
  document.body.classList.add("stampa-lp01");
  window.print();
}

async function stato() {
  const prima = dati;
  const risposta = await richiesta("/stato");
  dati = await risposta.json();
  if (erroreConnessione) {
    mostraMessaggio("");
    erroreConnessione = false;
  }
  elemento("stato").textContent = occupata ? "Attendere…" : dati.stato;
  if (!occupata) velocitaMax.checked = dati.ritmo_reale === false;
  if (!spieInDiretta) {
    if (dati.spie_intensita) aggiornaSpie(dati.spie_intensita);
    else aggiornaSpie(dati.spie ?? [], 2);
  }
  if (fotogramma !== dati.fotogramma) {
    fotogramma = dati.fotogramma;
    elemento("video").src = `/video.png?v=${fotogramma}`;
    elemento("testo-video").textContent = dati.testo;
  }
  if (JSON.stringify(prima?.unita) !== JSON.stringify(dati.unita)) {
    elemento("unita-montate").replaceChildren(...dati.unita.map((disco, indice) => {
      const riga = document.createElement("li");
      const nome = document.createElement("strong");
      const dettaglio = document.createElement("span");
      nome.textContent = `DS0${indice + 1}`;
      dettaglio.className = "dettaglio";
      const modificata = disco.modificata ? " · modificato" : "";
      dettaglio.textContent = disco.nome ? `${disco.nome} · ${disco.formato}${modificata}` : "Vuota";
      riga.append(nome, dettaglio);
      return riga;
    }));
  }
  if (!prima) aggiornaEsempi();
  aggiornaControlli();
  await aggiornaStampante(dati);
}

async function interroga() {
  try {
    if (!occupata) await stato();
  } catch {
    erroreConnessione = true;
    elemento("stato").textContent = "Disconnesso";
    aggiornaSpie([]);
    mostraMessaggio("Console locale non raggiungibile.", true);
  } finally {
    setTimeout(interroga, 75);
  }
}

async function inviaTasti() {
  if (invioTasti) return;
  invioTasti = true;
  try {
    while (tasti.length) {
      await richiesta("/tasti", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(tasti.splice(0, 256)),
      });
    }
  } catch (errore) {
    tasti.length = 0;
    clearInterval(ripetizione);
    mostraMessaggio(errore.message, true);
  } finally {
    invioTasti = false;
  }
}

function digita(...sequenza) {
  if (occupata || !dati?.unita[0].nome) return;
  tasti.push(...sequenza);
  inviaTasti();
}

function premi(tasto) {
  if (occupata) return;
  modificatori.shift = false;
  modificatori.control = false;
  aggiornaModificatori();
  clearInterval(ripetizione);
  digita(tasto);
  if (tastoRipeti.getAttribute("aria-pressed") === "true"
      && (Array.isArray(tasto) || /^[ -~]$/.test(tasto)
          || ["up", "down", "left", "right", "delete-char"].includes(tasto))) {
    ripetizione = setInterval(() => digita(tasto), 200);
  }
}

document.addEventListener("keydown", evento => {
  if (evento.altKey || evento.ctrlKey || evento.metaKey || evento.shiftKey
      || !funzioneTI.test(evento.key)) return;
  evento.preventDefault();
  monitor.focus();
  if (!evento.repeat) premi(evento.key);
});

monitor.addEventListener("keydown", evento => {
  if (evento.metaKey || evento.altKey || (evento.shiftKey && evento.key === "Tab")) return;
  let tasto;
  if (evento.ctrlKey) {
    if (evento.key.toLowerCase() === "g") tasto = "\x07";
  } else {
    tasto = evento.code === "NumpadEnter" ? "enter" : speciali[evento.key];
    if (!tasto && /^[ -~]$/.test(evento.key)) {
      const pulsante = tastiCarattere.get(evento.key.toLowerCase());
      if (pulsante && (modificatori.shift || modificatori.control)) {
        tasto = scansione(pulsante);
      } else {
        tasto = modificatori.ucl ? evento.key.toUpperCase() : evento.key;
      }
    }
  }
  if (tasto) {
    evento.preventDefault();
    if (!evento.repeat || tastoRipeti.getAttribute("aria-pressed") !== "true") premi(tasto);
  }
});

monitor.addEventListener("paste", evento => {
  evento.preventDefault();
  const testo = evento.clipboardData.getData("text").replace(/\r\n|\n/g, "\r");
  if (/[^ -~\t\r]/.test(testo) || testo.length > 1024) {
    mostraMessaggio("Incolla fino a 1024 caratteri ASCII.", true);
    return;
  }
  digita(...testo);
});

monitor.addEventListener("click", () => monitor.focus());
monitor.addEventListener("blur", () => clearInterval(ripetizione));
tastoRipeti.addEventListener("click", () => {
  clearInterval(ripetizione);
  const attivo = tastoRipeti.getAttribute("aria-pressed") === "true";
  tastoRipeti.setAttribute("aria-pressed", String(!attivo));
  monitor.focus();
});
function aggiornaModificatori() {
  for (const pulsante of tastiModificatori) {
    pulsante.setAttribute("aria-pressed", String(modificatori[pulsante.dataset.modificatore]));
  }
}

function scansione(pulsante, shiftFisico = false) {
  let variante = 1;
  if (modificatori.control) variante = 3;
  else if (modificatori.shift || shiftFisico) variante = 2;
  else if (pulsante.hasAttribute("data-lettera") && modificatori.ucl) variante = 0;
  return [Number.parseInt(pulsante.dataset.scan, 16), variante];
}

for (const pulsante of tastiModificatori) {
  pulsante.addEventListener("click", () => {
    clearInterval(ripetizione);
    const nome = pulsante.dataset.modificatore;
    modificatori[nome] = !modificatori[nome];
    aggiornaModificatori();
    monitor.focus();
  });
}

elemento("tastiera").addEventListener("click", evento => {
  const pulsante = evento.target.closest("button[data-tasto], button[data-scan]");
  if (!pulsante || occupata) return;
  const tasto = pulsante.dataset.tasto;
  const codice = pulsante.hasAttribute("data-scan")
    ? scansione(pulsante, evento.shiftKey)
    : comandiVirtuali[tasto] ?? tasto;
  monitor.focus();
  premi(codice);
});

async function operazione(percorso, corpo) {
  if (occupata) return;
  occupata = true;
  clearInterval(ripetizione);
  elemento("stato").textContent = "Attendere…";
  aggiornaControlli();
  mostraMessaggio("");
  try {
    const risposta = await richiesta(percorso, {method: "POST", body: corpo});
    const risultato = await risposta.json();
    mostraMessaggio(risultato.messaggio);
    monitor.focus();
  } catch (errore) {
    mostraMessaggio(errore.message, true);
  } finally {
    occupata = false;
    if (dati) elemento("stato").textContent = dati.stato;
    aggiornaControlli();
  }
}

unita.addEventListener("change", aggiornaEsempi);
file.addEventListener("change", aggiornaControlli);
elemento("monta-esempio").addEventListener("click", () => {
  const query = new URLSearchParams({unita: unita.value, id: esempio.value});
  operazione(`/esempio?${query}`);
});
elemento("montaggio").addEventListener("submit", evento => {
  evento.preventDefault();
  const immagine = file.files[0];
  if (immagine) {
    const query = new URLSearchParams({
      unita: unita.value,
      nome: immagine.name,
      scrittura: elemento("scrivibile").checked ? "1" : "0",
    });
    operazione(`/monta?${query}`, immagine);
  }
});
elemento("espelli").addEventListener("click", () => operazione(`/espelli?unita=${unita.value}`));
elemento("scarica").addEventListener("click", async () => {
  const numero = Number(unita.value) + 1;
  try {
    const risposta = await richiesta(`/disco?unita=${unita.value}`);
    const url = URL.createObjectURL(await risposta.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = `DS0${numero}.hfe`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (errore) {
    mostraMessaggio(errore.message, true);
  }
});
window.addEventListener("afterprint", () => {
  document.body.classList.remove("stampa-lp01");
  tabulato.replaceChildren();
});
elemento("riavvia").addEventListener("click", () => operazione("/riavvia"));
velocitaMax.addEventListener("change", () => operazione(`/ritmo?attivo=${velocitaMax.checked ? 0 : 1}`));
monitor.focus();
interroga();
