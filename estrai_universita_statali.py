#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Modulo 1: Estrazione dell'elenco delle università statali italiane.

Interroga il portale MUR (fonte primaria per definire il perimetro degli
atenei statali) e il portale CRUI (fonte secondaria usata solo per integrare
eventuali indirizzi mancanti). Normalizza nomi, domini e URL, quindi salva il
dataset ordinato in 'elenco_universita_statali.csv' (colonne: Nome;Indirizzo;Sito_Web).

File in input:
  - Nessun file locale in input: acquisisce dati via HTTP/HTML da:
      * MUR: https://www.mur.gov.it/it/aree-tematiche/universita/le-universita/universita-statali
      * CRUI: https://www.crui.it/atenei-e-rettori-crui.html

Output generati:
  - elenco_universita_statali.csv : file CSV (separatore ';', codifica UTF-8) 
  contenente l'elenco pulito e ordinato per nome degli atenei statali, con colonne `Nome;Indirizzo;Sito_Web`.

Istruzioni dipendenze e import:
  1. Installazione dipendenze (se non già presenti):
       pip install pandas requests beautifulsoup4
  2. Import principali e relativo ruolo:
       - csv, re, logging, urllib.parse.urlparse, typing : formattazione CSV,
         pulizia stringhe/regex, parsing URL, log e tipizzazione statica.
       - pandas : strutturazione tabellare (DataFrame), ordinamento ed export CSV.
       - requests : richieste HTTP e gestione della sessione verso MUR e CRUI.
       - bs4.BeautifulSoup : parsing dell'HTML e individuazione dei link/voci.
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
# CONFIGURAZIONE FONTI E OUTPUT
# ============================================================================

URL_CRUI = "https://www.crui.it/atenei-e-rettori-crui.html"

URL_MUR_STATALI = (
    "https://www.mur.gov.it/it/aree-tematiche/universita/"
    "le-universita/universita-statali"
)

OUTPUT_CSV = "elenco_universita_statali.csv"

# Header browser standard per evitare blocchi su richieste con User-Agent
# predefinito di python-requests da parte dei firewall dei portali istituzionali.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    )
}


# ============================================================================
# DIZIONARI DI NORMALIZZAZIONE E FILTRI
# ============================================================================

# Mappa dominio -> indirizzo postale verificato.
# Le pagine web di MUR e CRUI non espongono gli indirizzi in modo strutturato
# o uniforme; questo dizionario garantisce completezza e coerenza del campo.
# Contiene anche enti non statali (es. atenei privati) perché funge solo da
# tabella di lookup: il campione effettivo resta definito dai soli link MUR.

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


# Override per gli atenei il cui link pubblicato sul sito MUR non punta
# direttamente alla homepage canonica (es. sottodomini "web." o redirect).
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

# Domini istituzionali, social o aggregatori da scartare durante lo scraping.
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

DOMINI_NON_ATENEI_MUR = DOMINI_ESCLUSI | {
    "pubblica.istruzione.it",
    "istruzione.it",
    "t.me",
    "telegram.me",
}

# Parole chiave per riconoscere i link a veri atenei nella pagina MUR ed
# escludere link generici di navigazione. Include sia forme accentate che non,
# oltre agli acronimi delle scuole superiori ad ordinamento speciale.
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

# Testi di link amministrativi interni presenti nella pagina MUR che puntano
# ai domini degli atenei ma non rappresentano la homepage istituzionale.
TESTI_ESCLUSI_MUR = (
    "albo online",
    "archivio disposizioni",
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)


# ============================================================================
# FUNZIONI DI PULIZIA TESTI E NORMALIZZAZIONE DOMINI
# ============================================================================

def pulisci_testo(testo: Optional[str]) -> str:
    """Rimuove spazi non-breaking (\xa0), zero-width (\u200b) e punteggiatura ai bordi.

    I caratteri invisibili estratto dall'HTML possono alterare i confronti tra
    stringhe e sporcare l'export CSV.
    """
    if not testo:
        return ""

    testo = testo.replace("\xa0", " ").replace("\u200b", "")

    return re.sub(r"\s+", " ", testo).strip(" ,;-–|\t\n\r")


def pulisci_nome_ateneo(nome: str) -> str:
    """Rimuove virgolette tipografiche/doppie e normalizza la denominazione.

    Poiché il CSV viene esportato con quoting=csv.QUOTE_NONE, eventuali
    virgolette nel campo Nome causerebbero errori di parsing nei fogli di calcolo.
    """
    nome = pulisci_testo(nome)

    if len(nome) >= 2 and nome[0] == '"' and nome[-1] == '"':
        nome = nome[1:-1]

    if len(nome) >= 2 and nome[0] == "“" and nome[-1] == "”":
        nome = nome[1:-1]

    return pulisci_testo(nome.replace('""', '"'))


def estrai_host(url: str) -> str:
    """Estrae l'hostname in minuscolo senza eventuale prefisso 'www.'."""
    host = urlparse(url.lower()).netloc

    if host.startswith("www."):
        host = host[4:]

    return host


def estrai_dominio_base(url: str) -> str:
    """Ricava il dominio di secondo livello (es. 'web.unisa.it' -> 'unisa.it').
    
    Consente di unificare sottodomini diversi appartenenti allo stesso ateneo.
    Nota: per suffissi composti come '.na.it' (unisob.na.it) o '.difesa.it'
    (unicasd.difesa.it) sono previsti fallback dedicati in trova_indirizzo e
    dominio_identificativo.
    """
    host = estrai_host(url)
    parti = host.split(".")

    if len(parti) >= 2:
        return f"{parti[-2]}.{parti[-1]}"

    return host


def dominio_identificativo(url: str) -> str:
    """Restituisce una chiave univoca di dominio usata per deduplicare gli atenei.
    
    Il dominio è più stabile rispetto alla denominazione testuale (che spesso
    varia tra 'Università di...' e 'Università degli Studi di...'). Gestisce
    inoltre l'alias del CASD ('casd.it' / 'unicasd.difesa.it').
    """
    host = estrai_host(url)

    if host in {"casd.it", "unicasd.difesa.it"}:
        return "unicasd.difesa.it"

    return estrai_dominio_base(url)


def dominio_escluso(host: str, domini: set) -> bool:
    """Verifica se l'host coincide con un dominio escluso o è un suo sottodominio.
    
    Il controllo con il punto iniziale ('.' + dominio) evita falsi positivi
    su domini che terminano con le stesse lettere (es. 'x.com' vs 'unix.com').
    """
    return any(
        host == dominio or host.endswith("." + dominio)
        for dominio in domini
    )


def trova_indirizzo(url: str) -> str:
    """Cerca l'indirizzo certificato associato all'URL dell'ateneo."""
    dominio = estrai_dominio_base(url)

    indirizzo = INDIRIZZI_PULITI.get(dominio, "")

    if not indirizzo and "unisob" in url.lower():
        indirizzo = INDIRIZZI_PULITI["unisob"]

    return indirizzo


# ============================================================================
# SCRAPING DELLE FONTI (CRUI E MUR)
# ============================================================================

def scarica_crui(session: requests.Session) -> List[Dict[str, str]]:
    """Estrae i record dal portale CRUI come fonte complementare per gli indirizzi.
    
    La CRUI include anche università non statali, quindi non viene usata per
    definire il campione ma solo per costruire una mappa di lookup per dominio.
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
            # Isola la denominazione dell'ateneo troncando prima dell'indicazione del rettore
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
    """Indicizza i record CRUI per dominio identificativo (O(1) in ricerca).
    
    Mantiene la prima occorrenza incontrata nel documento ('first wins') per
    evitare che contenitori HTML annidati sovrascrivano record già estratti.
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
# SCRAPING DEL PORTALE MUR (FONTE PRINCIPALE PER UNIVERSITÀ STATALI)
# ============================================================================

def scarica_mur_statali(
    session: requests.Session,
) -> List[Dict[str, str]]:
    """Estrae l'elenco ufficiale delle università statali dal portale MUR.
    
    Applica tre filtri in cascata su ogni anchor:
    1. Esclusione per dominio (portali ministeriali, social, ecc.);
    2. Esclusione per testo amministrativo ('albo online', ecc.);
    3. Inclusione positiva tramite parole chiave di ateneo (PAROLE_ATENEO).
    """
    logging.info("Scraping dal portale MUR - UNIVERSITÀ STATALI...")

    atenei = []

    try:
        response = session.get(
            URL_MUR_STATALI,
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
# APPLICAZIONE DELLE CORREZIONI ISTITUZIONALI FINALI
# ============================================================================

def applica_correzioni(item: Dict[str, str]) -> None:
    """Applica gli override manuali su indirizzi, casi speciali e URL canonici.
    
    Viene eseguita dopo la deduplicazione in modo da centralizzare e rendere
    facilmente ispezionabili tutte le correzioni puntuali sui dati grezzi.
    """
    sito = item.get("Sito_Web", "")
    dominio = dominio_identificativo(sito)

    # 1. Allineamento indirizzo certificato
    if "unisob" in dominio or "unisob" in sito.lower():
        item["Indirizzo"] = INDIRIZZI_PULITI["unisob.na.it"]
    elif dominio in INDIRIZZI_PULITI:
        item["Indirizzo"] = INDIRIZZI_PULITI[dominio]

    
    # 2. Caso speciale CASD (raggiungibile da più domini e denominazioni)
    if (
        "casd.it" in sito.lower()
        or "unicasd.difesa.it" in sito.lower()
        or "casd" in item.get("Nome", "").lower()
    ):
        item["Sito_Web"] = "https://unicasd.difesa.it"
        item["Indirizzo"] = INDIRIZZI_PULITI["unicasd.difesa.it"]
        dominio = "unicasd.difesa.it"

    # 3. Normalizzazione URL verso le homepage canoniche/raggiungibili
    for dominio_corretto, url_corretto in SITI_PULITI.items():
        if dominio_corretto in sito.lower():
            item["Sito_Web"] = url_corretto
            break

    item["Nome"] = pulisci_nome_ateneo(item["Nome"])


# ============================================================================
# ORCHESTRAZIONE DELLA PIPELINE E SALVATAGGIO DEL CSV FINALE
# ============================================================================

def main():
    """Coordina scraping MUR/CRUI, deduplicazione, correzioni ed export CSV.

    Sequenza:
      1. CRUI per prima (fonte complementare, fallimento non bloccante).
      2. MUR (fonte primaria): se vuota, interruzione senza CSV.
      3. Deduplicazione per dominio identificativo, "first wins": il primo
         record incontrato per dominio nel documento MUR prevale.
      4. Fallback CRUI per l'indirizzo, solo se vuoto.
      5. Correzioni manuali (`applica_correzioni`) DOPO la deduplicazione,
         per applicarle una sola volta per ateneo e non su record scartati.
      6. Pulizia finale, ordinamento ed export.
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

    # Deduplicazione per dominio identificativo (mantiene la prima occorrenza MUR)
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

        # Fallback su CRUI solo se l'indirizzo non è stato risolto dal lookup MUR
        if not item["Indirizzo"]:
            crui_item = crui_per_dominio.get(dominio)

            if crui_item:
                item["Indirizzo"] = crui_item.get(
                    "Indirizzo",
                    "",
                )

        atenei[dominio] = item

    # Applicazione delle correzioni manuali sui record univoci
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

    # Ulteriore pulizia di virgolette/backslash residui per compatibilità con QUOTE_NONE
    df["Nome"] = (
        df["Nome"]
        .astype(str)
        .str.replace('"', '', regex=False)
        .str.replace("“", "", regex=False)
        .str.replace("”", "", regex=False)
        .str.replace("\\", "", regex=False)
        .str.strip()
    )

    # Ordinamento deterministico per nome ateneo
    df = df.sort_values(
        by="Nome"
    ).reset_index(drop=True)

    # Export con separatore ';' 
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
