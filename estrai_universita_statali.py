#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
===============================================================================
MODULO 1 — ESTRAZIONE DELL'ELENCO DELLE UNIVERSITÀ STATALI ITALIANE
===============================================================================

Cosa fa:
  Interroga le pagine istituzionali del MUR (fonte principale per l'elenco
  delle università statali e relativi siti web) e della CRUI (fonte
  complementare per recuperare eventuali indirizzi mancanti), applica filtri
  di pulizia e normalizzazione, integra indirizzi/URL certificati e salva il
  dataset ordinato in formato CSV.

Ruolo nella pipeline e nella tesi:
  Costituisce il primo stadio riproducibile della raccolta dati: definisce il
  perimetro degli atenei statali italiani da sottoporre all'acquisizione
  visiva (Modulo 2), alla simulazione CVD (Modulo 3) e all'analisi di
  contrasto WCAG 2.1 SC 1.4.3 (Modulo 4).

File in input:
  - Nessun file locale in input: acquisisce dati via HTTP/HTML da:
      * MUR: https://www.mur.gov.it/it/aree-tematiche/universita/le-universita/universita-statali
      * CRUI: https://www.crui.it/atenei-e-rettori-crui.html

Output generati:
  - elenco_universita_statali.csv : file CSV (separatore ';', codifica UTF-8
    con BOM) contenente l'elenco pulito e ordinato per nome degli atenei
    statali, con colonne `Nome;Indirizzo;Sito_Web`.

Istruzioni da terminale, dipendenze e import:
  1. Installazione dipendenze (se non già presenti):
       pip install pandas requests beautifulsoup4
  2. Esecuzione standard dal terminale (dalla directory del progetto):
       python estrai_universita_statali.py
  3. Import principali e relativo ruolo:
       - csv, re, logging, urllib.parse.urlparse, typing : formattazione CSV,
         pulizia stringhe/regex, parsing URL, log e tipizzazione statica.
       - pandas : strutturazione tabellare (DataFrame), ordinamento ed export CSV.
       - requests : richieste HTTP e gestione della sessione verso MUR e CRUI.
       - bs4.BeautifulSoup : parsing dell'HTML e individuazione dei link/voci.

Impianto metodologico (ragionamento progettuale):
  - Fonte primaria vs fonte complementare. Il perimetro del campione (quali
    atenei entrano nello studio) è determinato esclusivamente dalla pagina MUR
    «Università statali»: è la fonte con valore istituzionale più alto per la
    qualifica di ateneo statale. La CRUI non amplia il perimetro; interviene
    solo, a valle, come lookup per colmare un campo (`Indirizzo`) rimasto
    vuoto. Questa asimmetria evita che l'unione di due elenchi eterogenei
    (la CRUI comprende anche atenei non statali) contamini la popolazione di
    riferimento.
  - Chiave di identità = dominio. Poiché nome e URL degli atenei sono
    scritti in modo non uniforme tra fonti (virgolette, spazi, "Università di"
    vs "Università degli Studi di"), la deduplicazione non usa il nome ma un
    identificativo di dominio (`dominio_identificativo`). Il dominio è
    l'attributo più stabile e, soprattutto, è proprio ciò che i moduli
    successivi utilizzano (screenshot, analisi).
  - Correzioni dichiarative e non ad hoc nel flusso. Gli override manuali
    (indirizzi, URL canonici, casi speciali) sono raccolti in dizionari e in
    un'unica funzione (`applica_correzioni`) applicata DOPO la deduplicazione:
    ogni intervento umano sui dati è così tracciabile, circoscritto e
    revisionabile, invece di essere disperso nella logica di scraping.
  - Esito deterministico a parità di input. A parità di HTML delle due
    pagine il risultato è deterministico (ordine di inserimento del
    dizionario "first wins" e ordinamento finale per `Nome`). Tuttavia le
    pagine sono sorgenti vive: vedi limiti sotto.

Limiti metodologici e minacce alla validità (materiale per la discussione):
  - Dipendenza dalla struttura HTML corrente. Lo scraping assume che i link
    degli atenei compaiano come `<a href="http...">` con testo del collegamento
    contenente una delle PAROLE_ATENEO. Una riprogettazione del portale MUR
    cambierebbe silenziosamente la copertura. Il modulo non salva lo
    snapshot HTML grezzo né la data di acquisizione: per una piena
    riproducibilità sperimentale è opportuno archiviare esternamente (es.
    Wayback Machine/PDF della pagina) la versione consultata e riportare nella
    tesi la data di estrazione.
  - Copertura del perimetro. Il filtro per parola-chiave sul testo del link è
    un'euristica di precisione, non una garanzia di richiamo: denominazioni
    che non contengano alcuna parola di PAROLE_ATENEO verrebbero escluse (es.
    possibili denominazioni di scuole ad ordinamento speciale diverse da quelle
    elencate). Si raccomanda di verificare il numero di righe del CSV rispetto
    al conteggio dichiarato dal MUR e di citare l'esito del riscontro.
  - Link relativi scartati. Vengono considerati solo href che iniziano con
    "http": eventuali collegamenti relativi/protocol-relative nella pagina MUR
    non sono risolti (nessun `urljoin`).
  - Contributo marginale della CRUI sul campo `Indirizzo`. Sia per MUR sia per
    CRUI l'indirizzo è derivato dallo stesso dizionario INDIRIZZI_PULITI
    (stessa chiave di dominio): il fallback CRUI è quindi soprattutto una
    misura di robustezza strutturale e può risultare ridondante nel caso
    comune. Nella tesi è corretto descriverlo come tale, e non come fonte
    indipendente di verifica degli indirizzi.
  - Qualità dell'indirizzo. `Indirizzo` è un attributo di contorno, non
    entra nelle misure di accessibilità dei moduli successivi; il dizionario
    è stato curato manualmente e non è validato automaticamente.
"""

import csv
import logging
import re
from typing import Dict, List, Optional
from urllib.parse import urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup


# ============================================================================
# STEP 1 — CONFIGURAZIONE DELLE FONTI, DEL FILE DI OUTPUT E DEGLI HEADER HTTP
# ============================================================================
# Le costanti sono centralizzate in testa al modulo per rendere esplicito
# (e quindi citabile nel capitolo metodologico) quali sono le uniche due
# sorgenti remote del dataset e dove viene scritto l'unico artefatto di output.
# Nota: il nome `URL_MUR_STATATALI` contiene un refuso storico ("STATATALI");
# è lasciato invariato perché identificatore usato nel resto del modulo.

URL_CRUI = "https://www.crui.it/atenei-e-rettori-crui.html"

URL_MUR_STATATALI = (
    "https://www.mur.gov.it/it/aree-tematiche/universita/"
    "le-universita/universita-statali"
)

OUTPUT_CSV = "elenco_universita_statali.csv"

# User-Agent browser-like per evitare blocchi banali su portali istituzionali.
# Motivazione: l'UA di default di `requests` ("python-requests/x.y") viene
# talvolta respinto da WAF/CDN. Si tratta di una mitigazione minima, non di
# elusione di controlli di accesso: le pagine sono pubbliche e la frequenza
# di accesso è di sole due richieste per esecuzione. L'UA dichiara Chrome 124
# su Windows, versione indicativa e non vincolante per il risultato.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    )
}


# ============================================================================
# STEP 2 — INDIRIZZI CERTIFICATI E CORREZIONI MANUALI DEGLI URL
# ============================================================================
# Scelta metodologica: l'elenco MUR fornisce l'inquadramento istituzionale e i
# collegamenti ai siti, ma non sempre espone in modo uniforme l'indirizzo
# postale. Il dizionario INDIRIZZI_PULITI garantisce coerenza e completezza
# degli indirizzi per dominio istituzionale.
#
# Approfondimento:
#   - Chiave = dominio di secondo livello (output di `estrai_dominio_base`,
#     oppure `dominio_identificativo` per i casi speciali), valore = indirizzo
#     in forma testuale libera. Non è normalizzato secondo uno standard
#     (es. ISTAT/ANNCSU): la coerenza è garantita dalla curatela manuale,
#     non da un vincolo formale.
#   - Il dizionario è un SUPERSET del perimetro: contiene anche domini di enti
#     non necessariamente statali (es. atenei privati o telematici). La
#     presenza di una chiave NON implica appartenenza al campione: il
#     perimetro resta stabilito solo dai link effettivamente presenti nella
#     pagina MUR (vedi STEP 6). Le chiavi in eccesso non producono effetti.
#   - Alcune voci duplicano lo stesso indirizzo con chiavi alternative
#     (es. "uke.it"/"unikore.it", "uer.it"/"universitaeuropeadiroma.it",
#     "casd.it"/"unicasd.difesa.it"): il dominio può comparire in varianti
#     lungo la storia dell'ateneo e il lookup deve restare robusto.
#   - Le due chiavi "unisob.na.it" e "unisob" non sono ridondanti per caso:
#     `estrai_dominio_base("unisob.na.it")` produce "na.it" (vedi STEP 4), per
#     cui il lookup standard fallirebbe; la chiave "unisob" è usata dal
#     fallback per sottostringa in `trova_indirizzo` e in `applica_correzioni`.

INDIRIZZI_PULITI = {
    "univda.it": "Strada Cappuccini, 2A - 11100 Aosta",
    "univpm.it": "P.zza Roma, 22 - 60121 Ancona",
    "uniba.it": "P.zza Umberto I, s/n - 70121 Bari",
    "poliba.it": "Via Amendola, 126/B - 70126 Bari",
    "lum.it": "S.S. 100 - Km 18 70010 Casamassima (Bari)",
    "unisannio.it": "Piazza Guerrazzi, 1 - 82100 Benevento",
    "unibg.it": "Via Salvecchio, 19 - 24129 Bergamo",
    "unibo.it": "Via Zamboni, 33 - 40126 Bologna",
    "unibz.it": "Piazzetta Franz Innerhofer, 8 - 39100 Bolzano",
    "unibs.it": "Piazza del Mercato 15 - 25121 Brescia",
    "unica.it": "Via Università, 40 - 09124 Cagliari",
    "unicam.it": "Piazza Cavour, 19/F - 62032 Camerino (MC)",
    "unimol.it": "Via De Sanctis - 86100 Campobasso",
    "unicas.it": "Viale dell'Università snc loc. Folcara Cassino 03043",
    "liuc.it": "Corso Matteotti, 22 - 21053 Castellanza (VA)",
    "unict.it": "P.zza Università, 2 - 95131 Catania",
    "unicz.it": "Campus Universitario Salvatore Venuta Viale Europa Loc. Germaneto - 88100 Catanzaro",
    "unich.it": "Via dei Vestini, 31 - 66013 Chieti Scalo",
    "unical.it": "Università della Calabria Arcavacata di Rende 87036 Rende (CS)",
    "unisg.it": "Piazza Vittorio Emanuele, 9 Località Pollenzo, 12042, Bra (CN)",
    "uke.it": "Cittadella Universitaria s/n 94100 Enna",
    "unikore.it": "Cittadella Universitaria s/n 94100 Enna",
    "unife.it": "Via Ludovico Ariosto, 35 - 44121 Ferrara",
    "unifi.it": "P.zza S. Marco, 4 - 50121 Firenze",
    "unifg.it": "Via Gramsci, 89/91 - 71122 Foggia",
    "unige.it": "Via Balbi, 5 - 16126 Genova",
    "univaq.it": "Palazzo Camponeschi, Piazza Santa Margherita 2 67100 L'Aquila",
    "gssi.it": "Viale F. Crispi, 7 67100 L’Aquila",
    "unisalento.it": "Piazzetta Tancredi, 7 - 73100 Lecce",
    "imtlucca.it": "Piazza S. Ponziano, 6 - 55100 Lucca",
    "unimc.it": "Palazzo Romani Adami Via Crescimbeni 30/32 | 62100 Macerata",
    "unime.it": "P.zza Pugliatti, 1 - 98122 Messina",
    "unimi.it": "Via Festa del Perdono, 7 - 20122 Milano",
    "unimib.it": "P.zza dell'Ateneo Nuovo, 1 - 20126 Milano",
    "unibocconi.it": "Via Sarfatti, 25 - 20136 Milano",
    "iulm.it": "Via Carlo Bo, 1- 20143 Milano",
    "polimi.it": "P.zza Leonardo da Vinci, 32 - 20133 Milano",
    "unisr.it": "Via Olgettina, 58 20132 Milano",
    "hunimed.eu": "Via Rita Levi Montalcini – 20090 Pieve Emanuele (MI)",
    "unimore.it": "Via Università, 4 - 41100 Modena",
    "unina.it": "Corso Umberto I 40 80138 Napoli",
    "unicampania.it": "Viale Abraham Lincoln, 5 - 81100 Caserta",
    "unior.it": "Palazzo Du Mesnil - Via Chiatamone 61/62, 80121 Napoli",
    "uniparthenope.it": "Via Ammiraglio Acton, 38 - 80133 Napoli",
    "unisob.na.it": "Via Suor Orsola, 10 - 80135 Napoli",
    "unisob": "Via Suor Orsola, 10 - 80135 Napoli",
    "unipd.it": "Via VIII Febbraio, 2 - 35122 Padova",
    "unipa.it": "Palazzo Steri, P.zza Marina 61 - 90133 Palermo",
    "unipr.it": "Via Università, 12 - 43100 Parma",
    "unipv.it": "Strada Nuova, 65 - 27100 Pavia",
    "iusspavia.it": "Piazza della Vittoria, n. 15 - 27100 Pavia",
    "unipg.it": "P.zza dell'Università 1, 06123 Perugia",
    "unistrapg.it": "P.zza Fortebraccio, 4 - 06122 Perugia",
    "unipi.it": "Lungarno Pacinotti, 43 - 56126 Pisa",
    "sns.it": "P.zza dei Cavalieri, 7 - 56126 Pisa",
    "santannapisa.it": "P.zza Martiri della Libertà, 33 - 56127 Pisa",
    "unibas.it": "Via dell'Ateneo Lucano, 10 - 85100 Potenza",
    "unirc.it": "Via dell'Università n 25 89124 Reggio Calabria",
    "uniroma1.it": "P.le Aldo Moro, 5 - 00185 Roma",
    "uniroma2.it": "Via Roberto Raimondi, 18 - 00173 Roma",
    "uniroma3.it": "Via Ostiense, 159 - 00154 Roma",
    "unicampus.it": "Via Alvaro del Portillo, 21 00128 Roma",
    "luiss.it": "Viale Pola, 12 - 00198 Roma",
    "lumsa.it": "Via della Traspontina, 21 - 00193 Roma",
    "uniroma4.it": "P.zza Lauro De Bosis, 15 00135 Roma",
    "unint.eu": "Via Cristoforo Colombo 200 – 00147 Roma",
    "uer.it": "Via degli Aldobrandeschi, 190 00163 Roma",
    "universitaeuropeadiroma.it": "Via degli Aldobrandeschi, 190 00163 Roma",
    "unilink.it": "Via del Casale di S. Pio V, 44, 00165 Roma",
    "unisa.it": "Via Giovanni Paolo II, 132 84084 Fisciano (SA)",
    "uniss.it": "P.zza dell'Università, 21 - 07100 Sassari",
    "unisi.it": "Via Banchi di Sotto, 55 - 53100 Siena",
    "unistrasi.it": "Piazza Carlo Rosselli, 27-28 53100 Siena",
    "unite.it": "Via R. Balzarini 1 - 64100 Teramo",
    "unito.it": "Via Verdi, 8 - 10124 Torino",
    "polito.it": "C.so Duca degli Abruzzi, 24 - 10129 Torino",
    "unitn.it": "Via Calepina 14 - 38122 Trento",
    "units.it": "P.le Europa, 1 - 34127 Trieste",
    "sissa.it": "via Bonomea, 265 - 34136 Trieste",
    "uniud.it": "Palazzo Florio - Via Palladio, 8 33100 Udine",
    "uniurb.it": "Palazzo Bonaventura Via Saffi, 2 61029 Urbino (PU)",
    "uninsubria.it": "Via Ravasi 2, - 21100 Varese",
    "unive.it": "Dorsoduro, 3246 - 30123 Venezia",
    "iuav.it": "Via Santa Croce, 191 - 30135 Venezia",
    "uniupo.it": "Via Duomo, 6 - 13100 Vercelli",
    "univr.it": "Via dell'Artigliere, 8 - 37129 Verona",
    "unitus.it": "Via Santa Maria in Gradi, 4 - 01100 Viterbo",
    "ssmeridionale.it": "Via Mezzocannone, 4 80138 Napoli",
    "casd.it": "Piazza delle Rovere, 83 - 00165 ROMA",
    "unicasd.difesa.it": "Piazza delle Rovere, 83 - 00165 ROMA",
}


# ============================================================================
# STEP 3 — CORREZIONI MANUALI DEI SITI E REGOLE DI FILTRAGGIO
# ============================================================================
# Allinea URL istituzionali a quelli canonici/raggiungibili ed esclude link
# non pertinenti (portali ministeriali/enti, social, pagine amministrative
# come albo online o archivi) durante lo scraping.
#
# Approfondimento sul disegno del filtro (tre stadi in cascata, in
# `scarica_mur_statali`):
#   1. Filtro per HOST   -> DOMINI_NON_ATENEI_MUR (esclude link verso
#      ministeri, social, aggregatori). Stadio economico e ad alta precisione:
#      si applica per corrispondenza esatta di host o di suo sottodominio.
#   2. Filtro per TESTO  -> TESTI_ESCLUSI_MUR (esclude voci amministrative
#      che portano a siti di atenei ma non rappresentano l'ateneo, ad es.
#      "albo online"). Serve perché lo stesso dominio dell'ateneo può
#      comparire anche come link "di servizio" nella pagina.
#   3. Filtro per PAROLA-CHIAVE -> PAROLE_ATENEO (richiede che il testo del
#      link contenga una denominazione tipica). È il filtro di inclusione
#      positiva e quindi il principale determinante del RICHIAMO (vedi limiti
#      nel docstring di modulo).
# La deduplicazione per dominio a valle (in `main`) assorbe i link ripetuti
# allo stesso ateneo che superino i tre filtri.
#
# Nota su SITI_PULITI: contiene solo gli atenei per cui l'URL pubblicato dal
# MUR non coincide con quello canonico/raggiungibile (es. sottodomini "web.",
# omissione/presenza di "www.", slash finale). Il valore sostituisce l'URL
# MUR in `applica_correzioni`: è un intervento umano sul dato di partenza e,
# come tale, va dichiarato nella descrizione del metodo. L'URL finale, non
# quello MUR grezzo, è quello che i Moduli 2-4 utilizzeranno.

SITI_PULITI = {
    "univpm.it": "https://www.univpm.it/",
    "univaq.it": "https://www.univaq.it/",
    "uniroma1.it": "https://www.uniroma1.it/",
    "uniroma2.it": "https://web.uniroma2.it/",
    "unibas.it": "https://www.unibas.it/",
    "unibz.it": "https://www.unibz.it/",
    "unimol.it": "https://www.unimol.it/",
    "unipv.it": "https://www.unipv.it/",
    "unirc.it": "https://www.unirc.it/",
    "uniupo.it": "https://www.uniupo.it",
    "unisa.it": "https://web.unisa.it/",
}

# Domini da non considerare mai come siti di ateneo (usato su CRUI e, come
# base, anche su MUR). L'esclusione è per dominio + sottodomini
# (`dominio_escluso`), quindi "x.com" non esclude per errore "unix.com".
DOMINI_ESCLUSI = {
    "mur.gov.it",
    "miur.gov.it",
    "crui.it",
    "universitaly.it",
    "anvur.it",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "youtube.com",
    "linkedin.com",
    "google.com",
}

# Insieme più ampio, specifico della pagina MUR: all'elenco base si aggiunge
# (unione di insiemi `|`) il dominio di portali del sistema scolastico e di
# messaggistica, che nella pagina MUR compaiono come link di contorno.
DOMINI_NON_ATENEI_MUR = DOMINI_ESCLUSI | {
    "pubblica.istruzione.it",
    "istruzione.it",
    "t.me",
    "telegram.me",
}

# Parole-chiave in minuscolo, confrontate con `nome.lower()`. Sono presenti
# sia la forma accentata sia quella non accentata ("università"/"universita")
# perché il testo dei link può perdere l'accento (encoding, trascrizioni
# manuali); la forma non accentata è anche una sottostringa di "universitaria",
# quindi cattura denominazioni come "Scuola Universitaria Superiore". Sono
# presenti anche due varianti dell'apostrofo di "Sant'Anna" (ASCII e
# tipografico) e acronimi (SISSA, GSSI, IUAV) per istituzioni che nel testo
# del link potrebbero non riportare la parola "università".
# Limite noto: è una lista positiva a copertura manuale.
PAROLE_ATENEO = (
    "università",
    "universita",
    "politecnico",
    "scuola superiore",
    "sant'anna",
    "sant’anna",
    "sissa",
    "gssi",
    "iuav",
)

# Testi che identificano link amministrativi interni alla pagina MUR.
TESTI_ESCLUSI_MUR = (
    "albo online",
    "archivio disposizioni",
)


# Configurazione del logging eseguita a livello di modulo (effetto collaterale
# all'import): accettabile perché il file è concepito come script autonomo
# (`__main__`), non come libreria. Il formato con orario consente di
# correlare le righe di log alla data di estrazione nelle note di
# riproducibilità.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)


# ============================================================================
# STEP 4 — FUNZIONI DI UTILITÀ PER PULIZIA TESTI E NORMALIZZAZIONE DOMINI
# ============================================================================

def pulisci_testo(testo: Optional[str]) -> str:
    """Sostituisce spazi non-breaking/zero-width, compatta gli spazi e rifila.

    Ragionamento:
      - Il testo estratto da HTML contiene spesso U+00A0 (spazio non separabile)
        e U+200B (zero-width space): sono invisibili ma rompono i confronti
        tra stringhe e la deduplicazione. U+00A0 viene mappato a spazio normale
        (mantiene la separazione tra parole), U+200B viene rimosso (non
        separa nulla).
      - `\\s+` -> " " collassa tabulazioni, a-capo e sequenze di spazi.
      - Il `strip` finale rimuove anche punteggiatura di contorno (virgola,
        punto e virgola, trattini, pipe) tipica dei separatori di elenchi
        HTML: il nome risultante è quindi privo di residui del layout.
    Limite: la rimozione di "-" e "–" dai bordi non intacca trattini interni
    (es. "Roma - Tor Vergata"), ma elimina un eventuale trattino finale
    legittimo; per le denominazioni degli atenei il caso è trascurabile.
    """
    if not testo:
        return ""

    testo = testo.replace("\xa0", " ").replace("\u200b", "")

    return re.sub(r"\s+", " ", testo).strip(" ,;-–|\t\n\r")


def pulisci_nome_ateneo(nome: str) -> str:
    """Rimuove virgolette tipografiche/doppie e normalizza la denominazione.

    Ragionamento: alcune denominazioni compaiono racchiuse tra virgolette
    (es. nomi propri tra virgolette doppie ASCII o tipografiche). Poiché il
    CSV finale è scritto con `QUOTE_NONE` (vedi `main`), le virgolette
    residue nel campo Nome non potrebbero essere distinte dal quoting del
    formato e sarebbero una fonte di corruzione del file. Vengono tolte solo
    se avvolgono l'INTERA stringa; le doppie virgolette interne ("") sono
    ridotte a una sola. Eventuali virgolette interne singole non sono
    toccate.
    """
    nome = pulisci_testo(nome)

    if len(nome) >= 2 and nome[0] == '"' and nome[-1] == '"':
        nome = nome[1:-1]

    if len(nome) >= 2 and nome[0] == "“" and nome[-1] == "”":
        nome = nome[1:-1]

    return pulisci_testo(nome.replace('""', '"'))


def estrai_host(url: str) -> str:
    """Estrae l'hostname in minuscolo senza eventuale prefisso 'www.'.

    Nota: si usa `urlparse(...).netloc`, che conserva eventuale porta o
    credenziali. Per gli URL istituzionali di questo dataset il caso non
    si presenta; per URL privi di schema (`netloc` vuoto) il risultato è la
    stringa vuota, che i chiamanti trattano come "dominio non valido".
    """
    host = urlparse(url.lower()).netloc

    if host.startswith("www."):
        host = host[4:]

    return host


def estrai_dominio_base(url: str) -> str:
    """Ricava il dominio di secondo/primo livello (es. 'sub.unimi.it' -> 'unimi.it').

    Euristica: si prendono le ultime due etichette dell'host. Funziona
    correttamente per i domini degli atenei (".it", ".eu") e consente di
    unificare sottodomini diversi (es. "web.unisa.it" e "www.unisa.it" ->
    "unisa.it").
    LIMITE (importante): non usa la Public Suffix List, quindi per suffissi
    composti restituisce un valore troppo generico. Esempi rilevanti nel
    dataset: "unisob.na.it" -> "na.it" (suffisso provinciale) e
    "unicasd.difesa.it" -> "difesa.it" (sottodominio istituzionale). Il
    primo caso è gestito da fallback per sottostringa ("unisob"), il secondo
    da `dominio_identificativo`. Una collisione non gestita (due atenei con
    stesso suffisso composto) produrrebbe una falsa deduplicazione.
    """
    host = estrai_host(url)
    parti = host.split(".")

    if len(parti) >= 2:
        return f"{parti[-2]}.{parti[-1]}"

    return host


def dominio_identificativo(url: str) -> str:
    """Restituisce una chiave di dominio univoca per deduplicare gli atenei.

    Estende `estrai_dominio_base` con il solo caso speciale CASD (Centro Alti
    Studi per la Difesa), che ha due host equivalenti ("casd.it" e
    "unicasd.difesa.it") da ricondurre alla stessa chiave: senza questa
    mappatura il secondo ricadrebbe in "difesa.it" (vedi sopra) e lo stesso
    ente risulterebbe duplicato o non riconoscibile.
    """
    host = estrai_host(url)

    if host in {"casd.it", "unicasd.difesa.it"}:
        return "unicasd.difesa.it"

    return estrai_dominio_base(url)


def dominio_escluso(host: str, domini: set) -> bool:
    """Verifica se l'host coincide con un dominio escluso o è un suo sottodominio.

    Il confronto con il prefisso "." evita falsi positivi di tipo suffisso
    (es. "notmur.gov.it" non coincide con "mur.gov.it"), che si
    avrebbero con un semplice `endswith(dominio)`.
    """
    return any(
        host == dominio or host.endswith("." + dominio)
        for dominio in domini
    )


def trova_indirizzo(url: str) -> str:
    """Recupera l'indirizzo certificato associato al dominio dell'ateneo.

    Strategia a due livelli: (1) lookup per dominio base in INDIRIZZI_PULITI;
    (2) se fallisce e l'URL contiene "unisob", fallback per sottostringa
    (necessario perché "unisob.na.it" si riduce a "na.it", vedi
    `estrai_dominio_base`). Se non trova nulla restituisce stringa vuota
    (nessuna eccezione): sarà la fase di fallback CRUI a tentare di colmare.
    """
    dominio = estrai_dominio_base(url)

    indirizzo = INDIRIZZI_PULITI.get(dominio, "")

    if not indirizzo and "unisob" in url.lower():
        indirizzo = INDIRIZZI_PULITI["unisob"]

    return indirizzo


# ============================================================================
# STEP 5 — SCRAPING E INDICIZZAZIONE DEL PORTALE CRUI (FONTE COMPLEMENTARE)
# ============================================================================
# Ruolo: la CRUI NON definisce il perimetro (vedi docstring di modulo); è
# acquisita per prima in `main` per costruire un indice di lookup per
# dominio. Qualsiasi errore di rete/parsing degrada solo il fallback, non
# interrompe la pipeline (a differenza di quanto accade per il MUR).

def scarica_crui(session: requests.Session) -> List[Dict[str, str]]:
    """Estrae voci di atenei dal portale CRUI come supporto per i campi mancanti.

    Euristica di estrazione: si scorrono gli elementi `li`, `p`, `div`; per
    ciascuno si considera il primo link con href e si accetta la voce solo
    se il testo contiene "Rettore:", "Rettrice:" o "Università", segnali
    tipici della scheda di un ateneo CRUI. Il nome è il testo che precede
    l'etichetta del rettore.
    Limiti metodologici:
      - Gli elementi HTML sono annidati: un contenitore `div` che racchiude
        più schede produrrebbe una voce con il primo link del blocco e un
        "nome" composto da testo non pertinente. L'effetto è contenuto
        dalla deduplicazione "first wins" in `indicizza_crui`, ma non
        eliminato: il lookup per dominio è quindi affidabile solo nella
        misura in cui il markup separa le schede.
      - Gli href non assoluti sono scartati (come per il MUR).
      - Eccezioni catturate in modo generico: in caso di errore si registra
        il log e si restituisce l'elenco parziale (potenzialmente vuoto),
        senza segnalare all'utente un degrado della qualità del dataset oltre
        al messaggio di log.
    """
    logging.info("Scraping dinamico dal portale CRUI...")

    atenei = []

    try:
        # timeout=20 s: compromesso tra tolleranza a portali lenti e blocco
        # indefinito dello script (requests non ha timeout di default).
        response = session.get(
            URL_CRUI,
            headers=HEADERS,
            timeout=20,
        )
        # Solleva eccezione per stati 4xx/5xx: evita di fare parsing di
        # pagine di errore come se fossero contenuto valido.
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        for elemento in soup.find_all(["li", "p", "div"]):
            link = elemento.find("a", href=True)

            if not link:
                continue

            testo = pulisci_testo(elemento.get_text(" "))

            if not (
                "Rettore:" in testo
                or "Rettrice:" in testo
                or "Università" in testo
            ):
                continue

            href = link["href"].strip()

            if not href.startswith("http"):
                continue

            if dominio_escluso(estrai_host(href), DOMINI_ESCLUSI):
                continue

            nome = testo.split("Rettore:")[0]
            nome = nome.split("Rettrice:")[0]
            nome = pulisci_nome_ateneo(nome)

            if len(nome) <= 4:
                continue

            atenei.append({
                "Nome": nome,
                "Indirizzo": trova_indirizzo(href),
                "Sito_Web": href,
            })

    except Exception as errore:
        logging.error("Errore nello scraping CRUI: %s", errore)

    logging.info("Record CRUI recuperati: %d", len(atenei))

    return atenei


def indicizza_crui(
    dati_crui: List[Dict[str, str]]
) -> Dict[str, Dict[str, str]]:
    """Indicizza i record CRUI per dominio identificativo per un lookup rapido.

    Politica "first wins": in presenza di più record con lo stesso dominio si
    conserva il primo incontrato (ordine del documento HTML). La scelta è
    deterministica ma arbitraria rispetto alla qualità del record.
    Complessità: O(n) in costruzione, O(1) in interrogazione, contro un
    O(n·m) di una scansione lineare per ogni ateneo MUR.
    """
    indice = {}

    for item in dati_crui:
        sito = item.get("Sito_Web", "")

        if not sito:
            continue

        dominio = dominio_identificativo(sito)

        if dominio and dominio not in indice:
            indice[dominio] = item

    return indice


# ============================================================================
# STEP 6 — SCRAPING DEL PORTALE MUR (FONTE PRINCIPALE PER UNIVERSITÀ STATALI)
# ============================================================================

def scarica_mur_statali(
    session: requests.Session,
) -> List[Dict[str, str]]:
    """Estrae i collegamenti alle università statali dalla pagina ufficiale MUR.

    Ragionamento: la pagina MUR è un elenco di link a siti di ateneo. Ogni
    anchor con href assoluto è un candidato, poi sottoposto ai tre filtri in
    cascata descritti allo STEP 3 (host, testo escluso, parola-chiave); il
    testo dell'anchor, ripulito, diventa il campo `Nome`.
    Soglia `len(nome) <= 5`: scarta anchor con testo troppo breve per essere
    una denominazione (es. "Sito", "Vai", icone), riducendo il rumore prima
    dei filtri semantici più costosi.
    Gestione errori: a differenza della CRUI, un fallimento qui produce lista
    vuota e `main` interrompe senza scrivere il CSV (fail-fast sulla fonte
    primaria): preferibile produrre nessun dataset piuttosto che un
    dataset silenziosamente privo del perimetro.
    Limite: il perimetro è funzione del testo dei link; se il MUR modifica
    l'etichetta di un ateneo fino a non contenere alcuna PAROLA_ATENEO,
    quell'ateneo uscirebbe dal campione senza segnalazione.
    """
    logging.info("Scraping dal portale MUR - UNIVERSITÀ STATALI...")

    atenei = []

    try:
        response = session.get(
            URL_MUR_STATATALI,
            headers=HEADERS,
            timeout=20,
        )
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        for link in soup.find_all("a", href=True):
            href = link["href"].strip()
            nome = pulisci_nome_ateneo(link.get_text())

            # Filtri in ordine di costo crescente: i controlli su stringhe
            # corte precedono il parsing dell'URL e le scansioni sulle tuple.
            if not href.startswith("http"):
                continue

            if len(nome) <= 5:
                continue

            host = estrai_host(href)
            nome_lower = nome.lower()

            if dominio_escluso(host, DOMINI_NON_ATENEI_MUR):
                continue

            if any(
                testo in nome_lower
                for testo in TESTI_ESCLUSI_MUR
            ):
                continue

            if not any(
                parola in nome_lower
                for parola in PAROLE_ATENEO
            ):
                continue

            atenei.append({
                "Nome": nome,
                "Indirizzo": trova_indirizzo(href),
                "Sito_Web": href,
            })

    except Exception as errore:
        logging.error(
            "Errore nello scraping MUR statali: %s",
            errore,
        )

    logging.info(
        "Record MUR statali recuperati: %d",
        len(atenei),
    )

    return atenei


# ============================================================================
# STEP 7 — APPLICAZIONE DELLE CORREZIONI ISTITUZIONALI FINALI
# ============================================================================

def applica_correzioni(item: Dict[str, str]) -> None:
    """Uniforma indirizzi certificati, casi speciali (es. CASD) e URL istituzionali.

    Modifica `item` IN PLACE (ritorna None). L'ordine delle operazioni è
    significativo:
      1. Indirizzo certificato (basato su dominio e, per Suor Orsola Benincasa,
         su sottostringa).
      2. Caso speciale CASD: sovrascrive sito e indirizzo con i valori
         canonici. Viene PRIMA della correzione generica degli URL così che
         il valore canonico non venga alterato da regole successive.
      3. Correzione degli URL tramite SITI_PULITI, con `break` alla prima
         corrispondenza.
      4. Pulizia finale del nome.
    Limiti:
      - Il confronto in (3) è per SOTTOSTRINGA sull'URL minuscolo
        (`dominio_corretto in sito.lower()`) e non per host esatto: è
        sufficiente per i domini del campione, ma in teoria potrebbe
        corrispondere a URL non pertinenti che contengano la stessa stringa.
      - Il test CASD sul solo nome ("casd" in Nome) è volutamente largo:
        massimizza il richiamo per un ente con denominazioni diverse, ma
        potrebbe catturare nomi non correlati contenenti quella sequenza.
      - L'assegnazione `dominio = "unicasd.difesa.it"` nel blocco CASD non è
        successivamente letta: è un residuo innocuo (nessun effetto sul
        risultato) che non viene rimosso per preservare il codice originale.
    """
    sito = item.get("Sito_Web", "")
    dominio = dominio_identificativo(sito)

    # Indirizzo certificato
    # Caso Suor Orsola Benincasa: il dominio base risulterebbe "na.it"
    # (vedi `estrai_dominio_base`), quindi il riconoscimento avviene per
    # sottostringa su dominio o URL.
    if "unisob" in dominio or "unisob" in sito.lower():
        item["Indirizzo"] = INDIRIZZI_PULITI["unisob.na.it"]
    elif dominio in INDIRIZZI_PULITI:
        item["Indirizzo"] = INDIRIZZI_PULITI[dominio]

    
    # CASD
    # Doppio riconoscimento (per URL e per nome): il CASD è raggiungibile da
    # più host e la sua denominazione può non contenere il dominio.
    if (
        "casd.it" in sito.lower()
        or "unicasd.difesa.it" in sito.lower()
        or "casd" in item.get("Nome", "").lower()
    ):
        item["Sito_Web"] = "https://unicasd.difesa.it"
        item["Indirizzo"] = INDIRIZZI_PULITI["unicasd.difesa.it"]
        dominio = "unicasd.difesa.it"

    # Correzioni URL istituzionali
    # Il `break` interrompe alla prima chiave corrispondente: l'ordine di
    # inserimento in SITI_PULITI è quindi parte della semantica (qui le
    # chiavi sono mutuamente esclusive, per cui non vi sono ambiguità).
    for dominio_corretto, url_corretto in SITI_PULITI.items():
        if dominio_corretto in sito.lower():
            item["Sito_Web"] = url_corretto
            break

    item["Nome"] = pulisci_nome_ateneo(item["Nome"])


# ============================================================================
# STEP 8 — ORCHESTRAZIONE DELLA PIPELINE E SALVATAGGIO DEL CSV FINALE
# ============================================================================

def main():
    """Coordina scraping MUR/CRUI, deduplicazione, correzioni ed export CSV.

    Sequenza e motivazioni:
      1. CRUI per prima (fonte complementare, fallimento non bloccante).
      2. MUR (fonte primaria): se vuota, interruzione senza CSV.
      3. Deduplicazione per dominio identificativo, "first wins": il primo
         record incontrato per dominio nel documento MUR prevale.
      4. Fallback CRUI per l'indirizzo, solo se vuoto.
      5. Correzioni manuali (`applica_correzioni`) DOPO la deduplicazione,
         per applicarle una sola volta per ateneo e non su record scartati.
      6. Pulizia finale, ordinamento ed export.
    Ordinamento: `sort_values(by="Nome")` è lessicografico per codepoint
    Unicode (maiuscole prima delle minuscole, lettere accentate dopo "Z"):
    non è un ordinamento secondo le regole di collazione italiane. Serve a
    rendere stabile e confrontabile il CSV tra esecuzioni, non a offrire un
    ordine linguistico.
    """
    session = requests.Session()

    # CRUI: fonte complementare
    dati_crui = scarica_crui(session)
    crui_per_dominio = indicizza_crui(dati_crui)

    # MUR: fonte principale
    dati_mur = scarica_mur_statali(session)

    # Fail-fast sulla fonte primaria: nessun CSV parziale o fuorviante.
    if not dati_mur:
        logging.error(
            "Nessuna università statale recuperata dal MUR. "
            "Il CSV non verrà generato."
        )
        return

    atenei = {}

    for mur_item in dati_mur:
        sito_mur = mur_item.get("Sito_Web", "")

        if not sito_mur:
            continue

        dominio = dominio_identificativo(sito_mur)

        # Deduplicazione: dominio vuoto (URL non valido) o già visto.
        if not dominio or dominio in atenei:
            continue

        item = {
            "Nome": pulisci_nome_ateneo(mur_item["Nome"]),
            "Indirizzo": mur_item.get("Indirizzo", ""),
            "Sito_Web": sito_mur,
        }

        # CRUI viene usato solo se manca l'indirizzo
        if not item["Indirizzo"]:
            crui_item = crui_per_dominio.get(dominio)

            if crui_item:
                item["Indirizzo"] = crui_item.get(
                    "Indirizzo",
                    "",
                )

        atenei[dominio] = item

    # Correzioni manuali
    for item in atenei.values():
        applica_correzioni(item)

    # DataFrame finale
    df = pd.DataFrame(atenei.values())

    if df.empty:
        logging.error("Il dataset finale è vuoto.")
        return

    # Selezione e ordine esplicito delle colonne: contratto del CSV verso i
    # moduli successivi (`Nome;Indirizzo;Sito_Web`).
    df = df[
        [
            "Nome",
            "Indirizzo",
            "Sito_Web",
        ]
    ]

    # Pulizia finale del nome
    # Rimozione di virgolette e backslash residui: con QUOTE_NONE questi
    # caratteri richiederebbero escaping e renderebbero il CSV fragile nei
    # fogli di calcolo. Applicata dopo `applica_correzioni` per includere
    # anche i nomi eventualmente modificati.
    df["Nome"] = (
        df["Nome"]
        .astype(str)
        .str.replace('"', '', regex=False)
        .str.replace("“", "", regex=False)
        .str.replace("”", "", regex=False)
        .str.replace("\\", "", regex=False)
        .str.strip()
    )

    # Ordinamento
    df = df.sort_values(
        by="Nome"
    ).reset_index(drop=True)

    # Esportazione (QUOTE_NONE con escapechar e utf-8-sig per compatibilità fogli di calcolo)
    # Scelte di formato: separatore ';' (convenzione dei fogli di calcolo in
    # locale italiano, dove la virgola è separatore decimale); BOM UTF-8 per
    # il riconoscimento corretto delle lettere accentate in Excel; terminatore
    # di riga "\n" per output identico tra sistemi operativi. Con QUOTE_NONE un
    # eventuale ';' nei campi verrebbe preceduto da escapechar anziché
    # racchiuso tra virgolette: le correzioni a monte evitano che accada.
    df.to_csv(
        OUTPUT_CSV,
        sep=";",
        index=False,
        encoding="utf-8-sig",
        quoting=csv.QUOTE_NONE,
        escapechar="\\",
        lineterminator="\n",
    )

    logging.info("=" * 50)
    logging.info("PROCESSO COMPLETATO CON SUCCESSO!")
    logging.info(
        "Totale università statali estratte: %d",
        len(df),
    )
    logging.info(
        "File salvato in: '%s'",
        OUTPUT_CSV,
    )
    logging.info(
        "Colonne: Nome;Indirizzo;Sito_Web"
    )
    logging.info("=" * 50)


if __name__ == "__main__":
    main()
