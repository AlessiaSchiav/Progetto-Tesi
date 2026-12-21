#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Modulo 1 – Estrazione riproducibile dell'elenco delle università statali italiane.

PERIMETRO DEL CAMPIONE
----------------------
Il portale MUR è la fonte primaria e unica per determinare quali istituzioni
appartengono al campione delle università statali. La consistenza del campione
è determinata dinamicamente dai record univoci estratti dalla pagina MUR a ogni
esecuzione; non viene applicato un numero atteso fisso.

La CRUI è utilizzata esclusivamente come fonte complementare per recuperare,
per gli atenei già individuati dal MUR:
  - il collegamento istituzionale al sito dell'ateneo;
  - l'indirizzo postale pubblicato nella scheda CRUI, se non disponibile nella
    tabella di normalizzazione manuale.

La CRUI NON determina l'appartenenza al campione: il suo elenco comprende
atenei associati statali e non statali. Nessun record presente solo in CRUI
viene aggiunto al dataset finale.

RISOLUZIONE DEGLI URL
--------------------
Per ciascun ateneo MUR:
  1. verifica l'URL pubblicato dal MUR con una richiesta HTTP GET (non HEAD),
     seguendo i redirect;
  2. se il link MUR è raggiungibile, lo conserva;
  3. se il link MUR è non raggiungibile o la verifica è inconcludente, tenta
     l'URL CRUI associato allo stesso ateneo (prima per dominio, poi tramite
     corrispondenza univoca del nome);
  4. se anche CRUI non fornisce un URL utilizzabile, prova l'eventuale override
     canonico manuale della tabella SITI_PULITI;
  5. se nessun candidato è verificabile, conserva l'URL MUR originale e lo
     marca come MUR_NON_VERIFICATO nel report delle fonti. Non elimina l'ateneo
     dal perimetro per il solo fatto che il sito non risponde alla richiesta HTTP.

NOTA SULLA VERIFICA HTTP
------------------------
Un esito HTTP 200 con contenuto HTML è considerato raggiungibile. Risposte
401/403/405/429 sono trattate come INCONCLUSIVE: possono dipendere da firewall,
anti-bot o limitazioni del client e non dimostrano che il sito sia offline.
La verifica HTTP è un controllo tecnico di raggiungibilità, non una garanzia
che la homepage sia semanticamente corretta o priva di errori applicativi.

TRACCIABILITÀ
-------------
Il modulo genera esclusivamente due CSV nella cartella 01_estrazione:
  - elenco_universita_statali.csv: dataset principale compatibile con i moduli
    successivi, con le sole colonne Nome;Indirizzo;Sito_Web;
  - report_fonti_estrazione.csv: provenienza dei dati e risultati delle
    verifiche HTTP per ciascun ateneo.

Le tabelle INDIRIZZI_PULITI e SITI_PULITI sono lookup manuali preesistenti,
limitate ai domini mantenuti nel perimetro degli atenei statali MUR. Gli indirizzi
manuali hanno priorità rispetto a quelli eventualmente ricavati dalle schede CRUI.

Dipendenze:
    pip install requests beautifulsoup4

Esecuzione:
    python estrai_universita_statali.py

"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup, Tag


# ============================================================================
# 1. CONFIGURAZIONE DELLE FONTI E DEGLI OUTPUT
# ============================================================================

SCRIPT_VERSION = "3.0-dynamic-mur-sample-two-csv-report"
URL_CRUI = "https://www.crui.it/atenei-e-rettori-crui.html"
URL_MUR_STATALI = (
    "https://www.mur.gov.it/it/aree-tematiche/universita/"
    "le-universita/universita-statali"
)

OUTPUT_DIR = Path("01_estrazione")
OUTPUT_CSV = OUTPUT_DIR / "elenco_universita_statali.csv"
REPORT_CSV = OUTPUT_DIR / "report_fonti_estrazione.csv"

DEFAULT_CONNECT_TIMEOUT_S = 5
DEFAULT_READ_TIMEOUT_S = 12
DEFAULT_SOURCE_TIMEOUT_S = 25

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.7",
}

CSV_DELIMITER = ";"
CSV_ENCODING = "utf-8-sig"


# ============================================================================
# 2. TABELLE MANUALI DI NORMALIZZAZIONE PREESISTENTI
# ============================================================================

# Mappa dominio -> indirizzo postale pulito e verificato manualmente nella
# versione precedente del progetto. Contiene esclusivamente le chiavi mantenute
# per gli atenei del perimetro statale MUR; non determina il campione.
INDIRIZZI_PULITI = {'iuav.it': 'Via Santa Croce, 191 - 30135 Venezia',
 'poliba.it': 'Via Amendola, 126/B - 70126 Bari',
 'polimi.it': 'P.zza Leonardo da Vinci, 32 - 20133 Milano',
 'polito.it': 'C.so Duca degli Abruzzi, 24 - 10129 Torino',
 'uniba.it': 'P.zza Umberto I, s/n - 70121 Bari',
 'unibas.it': "Via dell'Ateneo Lucano, 10 - 85100 Potenza",
 'unibg.it': 'Via Salvecchio, 19 - 24129 Bergamo',
 'unibo.it': 'Via Zamboni, 33 - 40126 Bologna',
 'unibs.it': 'Piazza del Mercato 15 - 25121 Brescia',
 'unica.it': 'Via Università, 40 - 09124 Cagliari',
 'unical.it': 'Università della Calabria Arcavacata di Rende 87036 Rende (CS)',
 'unicam.it': 'Piazza Cavour, 19/F - 62032 Camerino (MC)',
 'unicampania.it': 'Viale Abraham Lincoln, 5 - 81100 Caserta',
 'unicas.it': "Viale dell'Università snc loc. Folcara Cassino 03043",
 'unich.it': 'Via dei Vestini, 31 - 66013 Chieti Scalo',
 'unict.it': 'P.zza Università, 2 - 95131 Catania',
 'unicz.it': 'Campus Universitario Salvatore Venuta Viale Europa Loc. Germaneto - 88100 Catanzaro',
 'unife.it': 'Via Ludovico Ariosto, 35 - 44121 Ferrara',
 'unifg.it': 'Via Gramsci, 89/91 - 71122 Foggia',
 'unifi.it': 'P.zza S. Marco, 4 - 50121 Firenze',
 'unige.it': 'Via Balbi, 5 - 16126 Genova',
 'unimc.it': 'Palazzo Romani Adami Via Crescimbeni 30/32 | 62100 Macerata',
 'unime.it': 'P.zza Pugliatti, 1 - 98122 Messina',
 'unimi.it': 'Via Festa del Perdono, 7 - 20122 Milano',
 'unimib.it': "P.zza dell'Ateneo Nuovo, 1 - 20126 Milano",
 'unimol.it': 'Via De Sanctis - 86100 Campobasso',
 'unimore.it': 'Via Università, 4 - 41100 Modena',
 'unina.it': 'Corso Umberto I 40 80138 Napoli',
 'uninsubria.it': 'Via Ravasi 2, - 21100 Varese',
 'unior.it': 'Palazzo Du Mesnil - Via Chiatamone 61/62, 80121 Napoli',
 'unipa.it': 'Palazzo Steri, P.zza Marina 61 - 90133 Palermo',
 'uniparthenope.it': 'Via Ammiraglio Acton, 38 - 80133 Napoli',
 'unipd.it': 'Via VIII Febbraio, 2 - 35122 Padova',
 'unipg.it': "P.zza dell'Università 1, 06123 Perugia",
 'unipi.it': 'Lungarno Pacinotti, 43 - 56126 Pisa',
 'unipr.it': 'Via Università, 12 - 43100 Parma',
 'unipv.it': 'Strada Nuova, 65 - 27100 Pavia',
 'unirc.it': "Via dell'Università n 25 89124 Reggio Calabria",
 'uniroma1.it': 'P.le Aldo Moro, 5 - 00185 Roma',
 'uniroma2.it': 'Via Roberto Raimondi, 18 - 00173 Roma',
 'uniroma3.it': 'Via Ostiense, 159 - 00154 Roma',
 'uniroma4.it': 'P.zza Lauro De Bosis, 15 00135 Roma',
 'unisa.it': 'Via Giovanni Paolo II, 132 84084 Fisciano (SA)',
 'unisalento.it': 'Piazzetta Tancredi, 7 - 73100 Lecce',
 'unisannio.it': 'Piazza Guerrazzi, 1 - 82100 Benevento',
 'unisi.it': 'Via Banchi di Sotto, 55 - 53100 Siena',
 'uniss.it': "P.zza dell'Università, 21 - 07100 Sassari",
 'unistrapg.it': 'P.zza Fortebraccio, 4 - 06122 Perugia',
 'unistrasi.it': 'Piazza Carlo Rosselli, 27-28 53100 Siena',
 'unite.it': 'Via R. Balzarini 1 - 64100 Teramo',
 'unitn.it': 'Via Calepina 14 - 38122 Trento',
 'unito.it': 'Via Verdi, 8 - 10124 Torino',
 'units.it': 'P.le Europa, 1 - 34127 Trieste',
 'unitus.it': 'Via Santa Maria in Gradi, 4 - 01100 Viterbo',
 'uniud.it': 'Palazzo Florio - Via Palladio, 8 33100 Udine',
 'uniupo.it': 'Via Duomo, 6 - 13100 Vercelli',
 'uniurb.it': 'Palazzo Bonaventura Via Saffi, 2 61029 Urbino (PU)',
 'univaq.it': "Palazzo Camponeschi, Piazza Santa Margherita 2 67100 L'Aquila",
 'unive.it': 'Dorsoduro, 3246 - 30123 Venezia',
 'univpm.it': 'P.zza Roma, 22 - 60121 Ancona',
 'univr.it': "Via dell'Artigliere, 8 - 37129 Verona"}
# Override canonici preesistenti. Nella nuova logica vengono usati come ultima
# risorsa, dopo il test del link MUR e l'eventuale fallback CRUI.
SITI_PULITI = {'unibas.it': 'https://www.unibas.it/',
 'unimol.it': 'https://www.unimol.it/',
 'unipv.it': 'https://www.unipv.it/',
 'unirc.it': 'https://www.unirc.it/',
 'uniroma1.it': 'https://www.uniroma1.it/',
 'uniroma2.it': 'https://web.uniroma2.it/',
 'unisa.it': 'https://web.unisa.it/',
 'uniupo.it': 'https://www.uniupo.it',
 'univaq.it': 'https://www.univaq.it/',
 'univpm.it': 'https://www.univpm.it/'}
DOMINI_ESCLUSI = {
    "mur.gov.it", "miur.gov.it", "crui.it", "universitaly.it", "anvur.it",
    "facebook.com", "twitter.com", "x.com", "instagram.com", "youtube.com",
    "linkedin.com", "google.com",
}
DOMINI_NON_ATENEI_MUR = DOMINI_ESCLUSI | {
    "pubblica.istruzione.it", "istruzione.it", "t.me", "telegram.me",
}

# Indicatori positivi applicati al testo del link o al titolo del contenitore.
# Sono inclusi acronimi e denominazioni delle scuole superiori a ordinamento
# speciale, per non limitarne l'individuazione alla sola parola "Università".
PAROLE_ATENEO = (
    "università", "universita", "politecnico", "scuola superiore",
    "scuola internazionale", "sant'anna", "sant’anna", "sissa", "gssi",
    "iuav", "foro italico", "l'orientale", "l’orientale", "orientale",
    "scuola normale", "gran sasso science",
)
TESTI_ESCLUSI_MUR = (
    "albo online", "archivio disposizioni", "amministrazione trasparente",
)


NAME_STOPWORDS = {
    "universita", "degli", "studi", "di", "del", "della", "delle", "dei",
    "degli", "per", "la", "il", "lo", "gli", "e", "ateneo", "italiana",
    "italiano", "the",
}

ADDRESS_STREET_HINTS = (
    "via ", "viale ", "piazza ", "piazzetta ", "p.zza", "p.le", "corso ",
    "c.so", "lungarno", "strada ", "palazzo ", "località ", "loc. ",
    "borgo ", "rione ", "s.s.", "ss ",
)


# ============================================================================
# 3. STRUTTURE DATI
# ============================================================================

@dataclass
class SourceSnapshot:
    source: str
    requested_url: str
    final_url: str = ""
    status_code: Optional[int] = None
    fetched_at_utc: str = ""
    content_length_bytes: int = 0
    error: str = ""


@dataclass
class UrlCheck:
    requested_url: str
    status: str
    http_status: Optional[int] = None
    final_url: str = ""
    content_type: str = ""
    redirect_count: int = 0
    detail: str = ""


@dataclass
class MurCandidate:
    nome: str
    url: str
    dominio: str
    testo_link: str
    testo_contenitore: str
    motivo_inclusione: str
    indice_sorgente: int
    duplicati_url: list[str] = field(default_factory=list)


@dataclass
class CruiRecord:
    nome: str
    url: str
    dominio: str
    indirizzo: str
    testo_contenitore: str = ""


# ============================================================================
# 4. NORMALIZZAZIONE DI NOMI, HOST E URL
# ============================================================================

def pulisci_testo(testo: Optional[str]) -> str:
    if not testo:
        return ""
    testo = str(testo).replace("\xa0", " ").replace("\u200b", "")
    testo = re.sub(r"\s+", " ", testo)
    return testo.strip(" ,;-–|\t\n\r")


def pulisci_nome_ateneo(nome: str) -> str:
    nome = pulisci_testo(nome)
    # Rimuove tutte le virgolette dritte (") e tipografiche (“ ”)
    nome = nome.replace('"', "").replace("“", "").replace("”", "")
    return pulisci_testo(nome)


def normalizza_testo_confronto(value: str) -> str:
    value = unicodedata.normalize("NFKD", pulisci_testo(value).casefold())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("’", "'")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def chiave_nome_ateneo(value: str) -> tuple[str, ...]:
    return tuple(
        token for token in normalizza_testo_confronto(value).split()
        if token not in NAME_STOPWORDS
    )


def estrai_host(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url.strip() if "://" in url else "https://" + url.strip())
    host = (parsed.hostname or "").casefold().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def estrai_dominio_base(url: str) -> str:
    host = estrai_host(url)
    if not host:
        return ""

    return ".".join(host.split(".")[-2:]) if "." in host else host


def dominio_identificativo(url: str) -> str:
    """Restituisce il dominio registrabile secondo la regola SLD+TLD del progetto."""
    return estrai_dominio_base(url)


def dominio_escluso(host: str, domini: Iterable[str]) -> bool:
    host = (host or "").casefold().strip(".")
    return any(host == d or host.endswith("." + d) for d in domini)


def normalizza_url(url: str, base_url: str = "") -> str:
    if not url:
        return ""
    value = urljoin(base_url, str(url).strip()) if base_url else str(url).strip()
    parsed = urlparse(value)
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        return ""
    # Rimuove il frammento, che non identifica una risorsa diversa sul server.
    parsed = parsed._replace(fragment="")
    return urlunparse(parsed)


def trova_indirizzo(url: str) -> str:
    dominio = dominio_identificativo(url)
    if dominio in INDIRIZZI_PULITI:
        return INDIRIZZI_PULITI[dominio]
    host = estrai_host(url)
    # Fallback per domini/sottodomini particolari già presenti nella lookup.
    for key in sorted(INDIRIZZI_PULITI, key=len, reverse=True):
        if host == key or host.endswith("." + key):
            return INDIRIZZI_PULITI[key]

    return ""


def trova_override_sito(url: str) -> str:
    dominio = dominio_identificativo(url)
    if dominio in SITI_PULITI:
        return SITI_PULITI[dominio]
    host = estrai_host(url)
    for key in sorted(SITI_PULITI, key=len, reverse=True):
        if host == key or host.endswith("." + key):
            return SITI_PULITI[key]
    return ""


# ============================================================================
# 5. ACQUISIZIONE HTTP E SNAPSHOT DELLE FONTI
# ============================================================================

def crea_sessione() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def acquisisci_pagina(
    session: requests.Session,
    url: str,
    timeout_s: int = DEFAULT_SOURCE_TIMEOUT_S,
) -> tuple[Optional[bytes], SourceSnapshot]:
    snapshot = SourceSnapshot(
        source="",
        requested_url=url,
        fetched_at_utc=datetime.now(timezone.utc).isoformat(),
    )
    try:
        response = session.get(url, timeout=timeout_s, allow_redirects=True)
        snapshot.final_url = response.url
        snapshot.status_code = response.status_code
        response.raise_for_status()
        content = response.content
        snapshot.content_length_bytes = len(content)
        return content, snapshot
    except requests.RequestException as exc:
        snapshot.error = f"{type(exc).__name__}: {pulisci_testo(str(exc))[:500]}"
        logging.error("Impossibile acquisire %s: %s", url, snapshot.error)
        return None, snapshot


def verifica_url(
    session: requests.Session,
    url: str,
    connect_timeout_s: int,
    read_timeout_s: int,
) -> UrlCheck:
    """Verifica un sito con GET e redirect seguiti.

    Se la catena termina su un dominio registrabile diverso da quello richiesto,
    il redirect viene considerato inconcludente: potrebbe essere un challenge
    anti-bot o un servizio terzo. In tal caso final_url resta l'URL istituzionale
    originale, così non viene salvato il dominio esterno come homepage.
    """
    normalized = normalizza_url(url)
    if not normalized:
        return UrlCheck(url, "INVALID_URL", detail="URL assente o schema non HTTP(S).")

    try:
        response = session.get(
            normalized,
            allow_redirects=True,
            stream=True,
            timeout=(connect_timeout_s, read_timeout_s),
        )
        status = int(response.status_code)
        observed_final_url = normalizza_url(response.url) or response.url
        content_type = (
            response.headers.get("Content-Type", "")
            .split(";", 1)[0].strip().casefold()
        )
        history_count = len(response.history)
        response.close()

        requested_domain = estrai_dominio_base(normalized)
        observed_domain = estrai_dominio_base(observed_final_url)
        external_redirect = bool(
            requested_domain and observed_domain and requested_domain != observed_domain
        )
        if external_redirect:
            return UrlCheck(
                normalized,
                "INCONCLUSIVE",
                status,
                normalized,
                content_type,
                history_count,
                f"Redirect verso dominio esterno ({observed_domain}); mantenuto l'URL istituzionale originale.",
            )

        if 200 <= status < 400:
            if content_type and not any(token in content_type for token in (
                "text/html", "application/xhtml+xml", "text/plain",
            )):
                return UrlCheck(
                    normalized, "NON_HTML", status, observed_final_url, content_type,
                    history_count, "La risorsa risponde ma non dichiara un contenuto HTML.",
                )
            return UrlCheck(
                normalized, "REACHABLE", status, observed_final_url, content_type,
                history_count, "Risposta HTTP positiva.",
            )

        if status in {401, 403, 405, 407, 408, 425, 429}:
            return UrlCheck(
                normalized, "INCONCLUSIVE", status, observed_final_url, content_type,
                history_count,
                "Risposta che può dipendere da protezioni, rate limiting o policy del server.",
            )

        return UrlCheck(
            normalized, "UNREACHABLE", status, observed_final_url, content_type,
            history_count, f"Risposta HTTP {status}.",
        )
    except requests.RequestException as exc:
        return UrlCheck(
            normalized,
            "UNREACHABLE",
            detail=f"{type(exc).__name__}: {pulisci_testo(str(exc))[:350]}",
        )


# ============================================================================
# 6. PARSING DELLA PAGINA MUR: FONTE PRIMARIA DEL PERIMETRO
# ============================================================================

def seleziona_contenitore_mur(soup: BeautifulSoup) -> Tag:
    """Preferisce l'area contenutistica, evitando header, menu e footer."""
    selectors = (
        ".field--name-body", "main article", "main", "article",
        "[role='main']", ".region-content", "#content",
    )
    for selector in selectors:
        candidates = soup.select(selector)
        for candidate in candidates:
            external = 0
            for anchor in candidate.find_all("a", href=True):
                full_url = normalizza_url(anchor.get("href", ""), URL_MUR_STATALI)
                if full_url and not dominio_escluso(estrai_host(full_url), {"mur.gov.it"}):
                    external += 1
            if external >= 5:
                return candidate
    return soup.body or soup


def testo_anchor(anchor: Tag) -> str:
    text = pulisci_nome_ateneo(anchor.get_text(" ", strip=True))
    if text:
        return text
    for attribute in ("aria-label", "title"):
        value = pulisci_nome_ateneo(anchor.get(attribute, ""))
        if value:
            return value
    image = anchor.find("img", alt=True)
    if image:
        return pulisci_nome_ateneo(image.get("alt", ""))
    return ""


def testo_contenitore_vicino(anchor: Tag, max_depth: int = 7) -> str:
    fallback = ""
    for ancestor in list(anchor.parents)[:max_depth]:
        if not isinstance(ancestor, Tag):
            continue
        if ancestor.name not in {"li", "article", "div", "section", "p", "td"}:
            continue
        text = pulisci_testo(ancestor.get_text(" ", strip=True))
        if not (5 < len(text) <= 1200):
            continue
        if not fallback:
            fallback = text
        # Preferisce il contenitore più vicino che contiene un indicatore
        # istituzionale, anziché un paragrafo generico come "Sito web".
        if contiene_indicatore_ateneo(text):
            return text
    return fallback


def nome_da_contenitore(anchor: Tag, context_text: str) -> str:
    # Prima prova: testo del link, purché non sia una label generica.
    name = testo_anchor(anchor)
    generic_labels = {
        "sito", "sito web", "sito ateneo", "visita il sito", "homepage",
        "home page", "sito ufficiale", "website", "clicca qui", "scopri di piu",
    }
    if name and len(name) > 5 and normalizza_testo_confronto(name) not in generic_labels:
        return name

    # Seconda prova: intestazione del blocco che contiene il link.
    for ancestor in list(anchor.parents)[:7]:
        if not isinstance(ancestor, Tag):
            continue
        heading = ancestor.find(["h1", "h2", "h3", "h4", "h5"])
        if heading:
            heading_text = pulisci_nome_ateneo(heading.get_text(" ", strip=True))
            if len(heading_text) > 5:
                return heading_text

    # Ultimo fallback: parte iniziale del testo del contenitore, prima di note
    # amministrative o della descrizione del collegamento.
    text = context_text
    text = re.split(r"\b(?:albo online|archivio disposizioni|sito web|sito ateneo)\b", text, flags=re.I)[0]
    text = re.split(r"\b(?:rettore|rettrice|direttore)\s*:", text, flags=re.I)[0]
    return pulisci_nome_ateneo(text)


def contiene_indicatore_ateneo(text: str) -> bool:
    normalized = normalizza_testo_confronto(text)
    return any(normalizza_testo_confronto(term) in normalized for term in PAROLE_ATENEO)


def analizza_link_mur(soup: BeautifulSoup) -> tuple[list[MurCandidate], list[dict[str, Any]], dict[str, int]]:
    root = seleziona_contenitore_mur(soup)
    raw_links = root.find_all("a", href=True)
    candidates: list[MurCandidate] = []
    audit: list[dict[str, Any]] = []
    stats = {
        "anchor_nell_area_contenuto": len(raw_links),
        "link_http_esterni": 0,
        "scartati_dominio": 0,
        "scartati_testo_amministrativo": 0,
        "scartati_senza_indicatore": 0,
        "candidati_pre_deduplicazione": 0,
        "candidati_univoci": 0,
    }

    known_lookup_domains = set(INDIRIZZI_PULITI) | set(SITI_PULITI)

    for index, anchor in enumerate(raw_links, start=1):
        href_raw = anchor.get("href", "").strip()
        href = normalizza_url(href_raw, URL_MUR_STATALI)
        anchor_text = testo_anchor(anchor)
        context_text = testo_contenitore_vicino(anchor)
        name = nome_da_contenitore(anchor, context_text)
        combined = f"{anchor_text} {name} {context_text}"
        reason = ""

        if not href:
            reason = "URL_NON_HTTP_O_ASSENTE"
        else:
            host = estrai_host(href)
            if dominio_escluso(host, DOMINI_NON_ATENEI_MUR):
                stats["scartati_dominio"] += 1
                reason = "DOMINIO_ESCLUSO"
            elif any(term in normalizza_testo_confronto(combined)
                     for term in (normalizza_testo_confronto(x) for x in TESTI_ESCLUSI_MUR)):
                stats["scartati_testo_amministrativo"] += 1
                reason = "TESTO_AMMINISTRATIVO"
            else:
                stats["link_http_esterni"] += 1
                domain_key = dominio_identificativo(href)
                # I domini nella lookup sono un supporto secondario: non allargano
                # il perimetro; il link deve comunque provenire dalla pagina MUR.
                is_candidate = (
                    contiene_indicatore_ateneo(anchor_text)
                    or contiene_indicatore_ateneo(name)
                    or contiene_indicatore_ateneo(context_text)
                    or domain_key in known_lookup_domains
                )
                if not is_candidate:
                    stats["scartati_senza_indicatore"] += 1
                    reason = "NESSUN_INDICATORE_DI_ATENEO"
                else:
                    stats["candidati_pre_deduplicazione"] += 1
                    reason = "CANDIDATO_MUR"
                    candidates.append(MurCandidate(
                        nome=name or anchor_text,
                        url=href,
                        dominio=domain_key,
                        testo_link=anchor_text,
                        testo_contenitore=context_text[:1200],
                        motivo_inclusione=(
                            "DOMINIO_IN_LOOKUP" if domain_key in known_lookup_domains
                            and not (contiene_indicatore_ateneo(anchor_text) or contiene_indicatore_ateneo(name)
                                     or contiene_indicatore_ateneo(context_text))
                            else "INDICATORE_TESTUALE"
                        ),
                        indice_sorgente=index,
                    ))

        audit.append({
            "Indice_Link_MUR": index,
            "Testo_Link": anchor_text,
            "Nome_Stimato": name,
            "URL_Raw": href_raw,
            "URL_Normalizzato": href,
            "Dominio": dominio_identificativo(href) if href else "",
            "Esito_Filtro": reason,
            "Testo_Contesto": context_text[:1200],
        })

    # Deduplicazione per dominio identificativo. Si conserva il primo link
    # nell'ordine della fonte, registrando gli URL alternativi per audit.
    by_domain: dict[str, MurCandidate] = {}
    for candidate in candidates:
        key = candidate.dominio or f"NAME:{normalizza_testo_confronto(candidate.nome)}"
        if key not in by_domain:
            by_domain[key] = candidate
        else:
            if candidate.url != by_domain[key].url:
                by_domain[key].duplicati_url.append(candidate.url)

    unique = list(by_domain.values())
    stats["candidati_univoci"] = len(unique)
    return unique, audit, stats


def scarica_mur_statali(session: requests.Session, timeout_s: int) -> tuple[list[MurCandidate], SourceSnapshot, list[dict[str, Any]], dict[str, int]]:
    logging.info("Acquisizione della pagina MUR (fonte primaria del campione)...")
    content, snapshot = acquisisci_pagina(session, URL_MUR_STATALI, timeout_s)
    snapshot.source = "MUR_UNIVERSITA_STATALI"
    if content is None:
        return [], snapshot, [], {}
    soup = BeautifulSoup(content, "html.parser")
    candidates, audit, stats = analizza_link_mur(soup)
    logging.info("MUR: %d candidati univoci dopo i filtri.", len(candidates))
    return candidates, snapshot, audit, stats


# ============================================================================
# 7. PARSING CRUI: FONTE COMPLEMENTARE URL E INDIRIZZI
# ============================================================================

def _ancestor_card_for_crui(anchor: Tag) -> Optional[Tag]:
    for ancestor in list(anchor.parents)[:10]:
        if not isinstance(ancestor, Tag):
            continue
        if ancestor.name not in {"li", "article", "div", "section", "td"}:
            continue
        text = pulisci_testo(ancestor.get_text(" ", strip=True))
        if len(text) > 2200:
            continue
        has_contact_role = bool(
            re.search(r"\b(?:Rettore|Rettrice|Direttore)\s*:", text, re.I)
        )
        has_university_indicator = contiene_indicatore_ateneo(text)
        if has_contact_role or has_university_indicator:
            return ancestor
    return None


def estrai_indirizzo_crui(card: Optional[Tag]) -> str:
    """Estrae una riga di sede dalla scheda CRUI, che contiene CAP e città."""
    if card is None:
        return ""
    lines = [pulisci_testo(line) for line in card.get_text("\n", strip=True).splitlines()]
    lines = [line for line in lines if line]
    for index, line in enumerate(lines):
        if not re.search(r"\b\d{5}\b", line):
            continue
        if re.search(r"\b(?:tel|telefono|email|pec)\b", line, re.I):
            continue
        address = line
        if index > 0:
            previous = lines[index - 1]
            previous_lower = previous.casefold()
            if any(hint in previous_lower for hint in ADDRESS_STREET_HINTS):
                address = f"{previous} {line}"
        address = re.sub(r"\s+", " ", address).strip(" ,;-–")
        if 8 <= len(address) <= 220:
            return address
    return ""


def nome_crui_da_scheda(anchor: Tag, card: Optional[Tag]) -> str:
    if card is not None:
        heading = card.find(["h1", "h2", "h3", "h4", "h5"])
        if heading:
            heading_text = pulisci_nome_ateneo(heading.get_text(" ", strip=True))
            if heading_text:
                return heading_text
    return testo_anchor(anchor)


def scarica_crui(session: requests.Session, timeout_s: int) -> tuple[list[CruiRecord], SourceSnapshot, dict[str, int]]:
    """Legge schede CRUI e recupera davvero link e indirizzi dal relativo HTML."""
    logging.info("Acquisizione della pagina CRUI (fonte complementare)...")
    content, snapshot = acquisisci_pagina(session, URL_CRUI, timeout_s)
    snapshot.source = "CRUI_ATENEI_ASSOCIATI"
    if content is None:
        return [], snapshot, {"link_analizzati": 0, "record_crui": 0}

    soup = BeautifulSoup(content, "html.parser")
    records: list[CruiRecord] = []
    stats = {"link_analizzati": 0, "link_esterni": 0, "schede_con_indirizzo": 0, "record_crui": 0}

    for anchor in soup.find_all("a", href=True):
        stats["link_analizzati"] += 1
        href = normalizza_url(anchor.get("href", ""), snapshot.final_url or URL_CRUI)
        if not href:
            continue
        host = estrai_host(href)
        if dominio_escluso(host, DOMINI_ESCLUSI):
            continue
        stats["link_esterni"] += 1

        card = _ancestor_card_for_crui(anchor)
        # Esclude link esterni di navigazione (patrocini, social, partner, ecc.):
        # il contenitore deve indicare un ruolo istituzionale oppure contenere
        # un indicatore testuale che lo identifichi come scheda di ateneo.
        # Il CAP non è obbligatorio per riconoscere la scheda; può mancare anche
        # quando il link istituzionale è comunque presente.
        if card is None:
            continue
        name = nome_crui_da_scheda(anchor, card)
        card_text = pulisci_testo(card.get_text(" ", strip=True))
        address = estrai_indirizzo_crui(card)
        if address:
            stats["schede_con_indirizzo"] += 1

        records.append(CruiRecord(
            nome=name,
            url=href,
            dominio=dominio_identificativo(href),
            indirizzo=address,
            testo_contenitore=card_text[:1600],
        ))

    # Deduplicazione CRUI per dominio, privilegiando il record con indirizzo.
    by_domain: dict[str, CruiRecord] = {}
    for record in records:
        key = record.dominio or f"NAME:{normalizza_testo_confronto(record.nome)}"
        existing = by_domain.get(key)
        if existing is None or (not existing.indirizzo and record.indirizzo):
            by_domain[key] = record
    result = list(by_domain.values())
    stats["record_crui"] = len(result)
    logging.info("CRUI: %d record indicizzati (non usati per definire il campione).", len(result))
    return result, snapshot, stats


def similarita_nomi(nome_a: str, nome_b: str, crui_names: Optional[list[str]] = None) -> float:
    tokens_a = set(chiave_nome_ateneo(nome_a))
    tokens_b = set(chiave_nome_ateneo(nome_b))
    if not tokens_a or not tokens_b:
        return 0.0
    seq = SequenceMatcher(None, " ".join(sorted(tokens_a)), " ".join(sorted(tokens_b))).ratio()
    union = tokens_a | tokens_b
    jaccard = len(tokens_a & tokens_b) / len(union) if union else 0.0
    containment = len(tokens_a & tokens_b) / min(len(tokens_a), len(tokens_b))

    score = max(seq, jaccard, 0.92 * containment)
    # Un singolo token distintivo è ammesso solo se compare una sola volta nella
    # collezione CRUI (es. "Salento"), evitando match ambigui come "Roma".
    if len(tokens_a) == 1 and tokens_a.issubset(tokens_b) and crui_names is not None:
        token = next(iter(tokens_a))
        occurrences = sum(token in set(chiave_nome_ateneo(name)) for name in crui_names)
        if occurrences == 1:
            score = max(score, 0.94)
    return score


def abbina_record_crui(mur: MurCandidate, crui_records: list[CruiRecord]) -> tuple[Optional[CruiRecord], str, float]:
    same_domain = [record for record in crui_records if record.dominio == mur.dominio and mur.dominio]
    if len(same_domain) == 1:
        return same_domain[0], "DOMINIO_ESATTO", 1.0
    if len(same_domain) > 1:
        same_domain.sort(key=lambda r: similarita_nomi(mur.nome, r.nome))
        return same_domain[-1], "DOMINIO_ESATTO_NOME_DISAMBIGUATO", similarita_nomi(mur.nome, same_domain[-1].nome)

    crui_names = [record.nome for record in crui_records]
    ranked = sorted(
        ((similarita_nomi(mur.nome, record.nome, crui_names), record) for record in crui_records),
        key=lambda pair: pair[0], reverse=True,
    )
    if not ranked:
        return None, "NESSUN_MATCH", 0.0
    best_score, best_record = ranked[0]
    second_score = ranked[1][0] if len(ranked) > 1 else 0.0
    if best_score >= 0.86 and (best_score - second_score) >= 0.08:
        return best_record, "NOME_UNIVOCO", best_score
    return None, "MATCH_ASSENTE_O_AMBIGUO", best_score


# ============================================================================
# 8. RISOLUZIONE INDIRIZZI E URL PER I SOLI RECORD MUR
# ============================================================================


def risolvi_indirizzo(mur: MurCandidate, crui: Optional[CruiRecord]) -> tuple[str, str]:
    """Priorità indirizzo: lookup manuale pulita, poi scheda CRUI."""
    manual = trova_indirizzo(mur.url)
    if manual:
        return manual, "LOOKUP_MANUALE"
    if crui and crui.indirizzo:
        return crui.indirizzo, "CRUI"
    return "", "MANCANTE"


def risolvi_url(
    mur: MurCandidate,
    crui: Optional[CruiRecord],
    crui_match_method: str,
    session: requests.Session,
    connect_timeout_s: int,
    read_timeout_s: int,
    skip_validation: bool = False,
) -> dict[str, Any]:
    """Seleziona URL secondo la gerarchia MUR -> CRUI -> override manuale.

    Se nessun candidato supera la verifica, non elimina l'ateneo e conserva
    l'URL MUR originale con Fonte_Sito_Web=MUR_NON_VERIFICATO.
    """
    mur_url = normalizza_url(mur.url)
    crui_url = normalizza_url(crui.url) if crui else ""
    manual_url = normalizza_url(trova_override_sito(mur.url))

    result: dict[str, Any] = {
        "url_mur": mur_url,
        "url_crui": crui_url,
        "url_override_manuale": manual_url,
        "check_mur": None,
        "check_crui": None,
        "check_override": None,
        "url_selezionato": "",
        "fonte_url": "MUR_NON_VERIFICATO",
        "nota_url": "",
    }

    if skip_validation:
        result.update(
            url_selezionato=mur_url,
            fonte_url="MUR_NON_VERIFICATO",
            nota_url="Verifica HTTP disabilitata; conservato l'URL MUR senza dichiararlo raggiungibile.",
        )
        return result

    # 1. MUR: fonte primaria.
    if mur_url:
        check_mur = verifica_url(session, mur_url, connect_timeout_s, read_timeout_s)
        result["check_mur"] = asdict(check_mur)
        if check_mur.status == "REACHABLE":
            result.update(
                url_selezionato=check_mur.final_url or mur_url,
                fonte_url="MUR",
                nota_url="URL MUR raggiungibile; mantenuto il collegamento della fonte primaria.",
            )
            return result

    # 2. CRUI: si verifica solo se MUR non è stato riconosciuto come raggiungibile.
    # Se i due URL coincidono, si riutilizza il risultato MUR senza una seconda GET.
    if crui_url:
        if crui_url == mur_url and result["check_mur"] is not None:
            result["check_crui"] = result["check_mur"]
        else:
            check_crui = verifica_url(session, crui_url, connect_timeout_s, read_timeout_s)
            result["check_crui"] = asdict(check_crui)
        if (result["check_crui"] or {}).get("status") == "REACHABLE":
            crui_check = result["check_crui"] or {}
            result.update(
                url_selezionato=crui_check.get("final_url") or crui_url,
                fonte_url="CRUI_FALLBACK",
                nota_url=(
                    "URL MUR non raggiungibile o verifica inconcludente; utilizzato il link CRUI "
                    f"associato allo stesso ateneo ({crui_match_method}) dopo verifica positiva."
                ),
            )
            return result

    # 3. Override manuale: ultima risorsa, soltanto dopo test positivo.
    if manual_url and manual_url not in {mur_url, crui_url}:
        check_override = verifica_url(session, manual_url, connect_timeout_s, read_timeout_s)
        result["check_override"] = asdict(check_override)
        if check_override.status == "REACHABLE":
            result.update(
                url_selezionato=check_override.final_url or manual_url,
                fonte_url="OVERRIDE_MANUALE",
                nota_url="MUR e CRUI non verificati; utilizzato l'URL canonico manuale verificato.",
            )
            return result

    # 4. Fallback conservativo: il record MUR resta nel campione anche se il sito
    # non supera il controllo automatico. Non viene sostituito da un challenge esterno.
    result.update(
        url_selezionato=mur_url,
        fonte_url="MUR_NON_VERIFICATO",
        nota_url="Nessun candidato ha superato la verifica HTTP; conservato l'URL MUR originale.",
    )
    return result


# ============================================================================
# 9. EXPORT DEI DUE CSV
# ============================================================================

CORE_FIELDS = ["Nome", "Indirizzo", "Sito_Web"]
REPORT_FIELDS = [
    "ID",
    "Nome",
    "Sito_Web_Finale",
    "Fonte_Sito_Web",
    "URL_MUR",
    "Esito_MUR",
    "URL_CRUI",
    "Esito_CRUI",
    "Indirizzo",
    "Fonte_Indirizzo",
]


def scrivi_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    """Scrittura atomica CSV con separatore e codifica definiti dal progetto."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding=CSV_ENCODING, newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=fieldnames,
            delimiter=CSV_DELIMITER,
            quoting=csv.QUOTE_MINIMAL,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})
    temp.replace(path)


def formatta_esito_verifica(check: Optional[dict[str, Any]], url_disponibile: bool) -> str:
    """Formatta stato HTTP e codice; distingue URL assente da URL non testato."""
    if check is None:
        return "NOT_CHECKED" if url_disponibile else "NOT_FOUND"
    status = str(check.get("status", "UNKNOWN"))
    http_status = check.get("http_status")
    return f"{status} (HTTP {http_status})" if http_status is not None else status


def esegui_estrazione(args: argparse.Namespace) -> int:
    session = crea_sessione()
    try:
        # 1. Il MUR viene interrogato per primo ed è l'unica fonte del campione.
        mur_records, mur_snapshot, _mur_link_audit, mur_stats = scarica_mur_statali(
            session, args.source_timeout
        )
        if not mur_records:
            logging.error(
                "Il MUR non ha restituito alcun ateneo: esecuzione interrotta (fail-fast). "
                "I CSV esistenti non vengono sovrascritti."
            )
            return 2

        # 2. Solo dopo un'estrazione MUR non vuota viene interrogata la CRUI.
        crui_records, crui_snapshot, crui_stats = scarica_crui(
            session, args.source_timeout
        )

        logging.info(
            "Risoluzione URL e indirizzi per %d atenei estratti dinamicamente dal MUR...",
            len(mur_records),
        )
        final_rows: list[dict[str, str]] = []
        report_rows: list[dict[str, Any]] = []

        for index, mur in enumerate(mur_records, start=1):
            crui_match, match_method, match_score = abbina_record_crui(mur, crui_records)
            address, address_source = risolvi_indirizzo(mur, crui_match)
            url_result = risolvi_url(
                mur,
                crui_match,
                match_method,
                session,
                args.connect_timeout,
                args.read_timeout,
                skip_validation=args.skip_url_validation,
            )

            name = pulisci_nome_ateneo(mur.nome)
            site = url_result.get("url_selezionato", "")
            mur_url = url_result.get("url_mur", "")
            crui_url = url_result.get("url_crui", "")
            check_mur = url_result.get("check_mur")
            check_crui = url_result.get("check_crui")

            final_rows.append({
                "Nome": name,
                "Indirizzo": address,
                "Sito_Web": site,
            })
            mur_already_reachable = bool(
                check_mur and check_mur.get("status") == "REACHABLE"
            )
            crui_outcome = (
                "NOT_CHECKED"
                if mur_already_reachable
                else formatta_esito_verifica(check_crui, bool(crui_url))
            )
            report_rows.append({
                "ID": "",  # assegnato dopo ordinamento alfabetico definitivo
                "Nome": name,
                "Sito_Web_Finale": site,
                "Fonte_Sito_Web": url_result.get("fonte_url", "MUR_NON_VERIFICATO"),
                "URL_MUR": mur_url,
                "Esito_MUR": formatta_esito_verifica(check_mur, bool(mur_url)),
                "URL_CRUI": crui_url,
                "Esito_CRUI": crui_outcome,
                "Indirizzo": address,
                "Fonte_Indirizzo": address_source,
            })

            logging.info(
                "[%02d/%02d] %-55s | fonte URL=%s | esito MUR=%s | esito CRUI=%s | indirizzo=%s",
                index,
                len(mur_records),
                name[:55],
                url_result.get("fonte_url"),
                report_rows[-1]["Esito_MUR"],
                report_rows[-1]["Esito_CRUI"],
                address_source,
            )

        # Ordinamento alfabetico deterministico. Gli ID sono assegnati soltanto
        # dopo l'ordinamento e sono quindi coerenti con il CSV principale.
        combined = sorted(
            zip(final_rows, report_rows),
            key=lambda pair: (
                normalizza_testo_confronto(pair[0]["Nome"]),
                pair[0]["Nome"].casefold(),
            ),
        )
        final_rows = [pair[0] for pair in combined]
        report_rows = [pair[1] for pair in combined]
        for index, row in enumerate(report_rows, start=1):
            row["ID"] = f"{index:02d}"

        # Unici output del modulo: CSV principale e report fonti.
        scrivi_csv(args.output_csv, final_rows, CORE_FIELDS)
        scrivi_csv(args.report_csv, report_rows, REPORT_FIELDS)

        fonte_counts: dict[str, int] = {}
        for row in report_rows:
            source = row["Fonte_Sito_Web"]
            fonte_counts[source] = fonte_counts.get(source, 0) + 1
        address_counts = {
            key: sum(row["Fonte_Indirizzo"] == key for row in report_rows)
            for key in ("LOOKUP_MANUALE", "CRUI", "MANCANTE")
        }

        logging.info("=" * 72)
        logging.info("Atenei statali estratti dal MUR: %d", len(final_rows))
        logging.info("Record CRUI disponibili per integrazione: %d", len(crui_records))
        logging.info("Fonti URL: %s", " | ".join(f"{key}={value}" for key, value in sorted(fonte_counts.items())))
        logging.info("Indirizzi: %s", " | ".join(f"{key}={value}" for key, value in address_counts.items()))
        logging.info("CSV principale: %s", args.output_csv)
        logging.info("Report fonti: %s", args.report_csv)
        logging.info("=" * 72)
        return 0
    finally:
        session.close()


# ============================================================================
# 10. CLI
# ============================================================================


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Estrae dinamicamente le università statali dal MUR e utilizza la CRUI "
            "come fonte complementare per URL e indirizzi. Produce due CSV."
        )
    )
    parser.add_argument("--output-csv", type=Path, default=OUTPUT_CSV,
                        help="CSV principale: Nome;Indirizzo;Sito_Web.")
    parser.add_argument("--report-csv", type=Path, default=REPORT_CSV,
                        help="Report delle fonti e degli esiti di verifica URL.")
    parser.add_argument(
        "--skip-url-validation",
        action="store_true",
        help="Salta le richieste HTTP ai siti; conserva l'URL MUR e lo marca MUR_NON_VERIFICATO.",
    )
    parser.add_argument("--source-timeout", type=int, default=DEFAULT_SOURCE_TIMEOUT_S)
    parser.add_argument("--connect-timeout", type=int, default=DEFAULT_CONNECT_TIMEOUT_S)
    parser.add_argument("--read-timeout", type=int, default=DEFAULT_READ_TIMEOUT_S)
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    args = parser.parse_args(argv)
    return args


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    args.output_csv.parent.mkdir(parents=True, exist_ok=True)
    args.report_csv.parent.mkdir(parents=True, exist_ok=True)
    return esegui_estrazione(args)


if __name__ == "__main__":
    raise SystemExit(main())
