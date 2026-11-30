#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===============================================================================
MODULO 2 — ACQUISIZIONE AUTOMATIZZATA DEGLI SCREENSHOT DELLE HOMEPAGE
===============================================================================

Cosa fa:
  Automatizza tramite browser headless (Chromium via Playwright) il caricamento
  delle homepage delle università statali e l'acquisizione di screenshot a
  pagina intera (full-page) a larghezza fissa di 1920 px, gestendo banner
  cookie, scorrimento per il lazy loading delle immagini, sblocco di layout
  bloccati a singola schermata (es. slide/sezioni a 100vh), attivazione di
  animazioni scroll-reveal, tentativi di recupero (retry/fallback http<->https)
  e cascata di cattura (FULL_PAGE -> TILED -> CAPPED_VIEWPORT).

Ruolo nella pipeline e nella tesi:
  Fornisce l'immagine raster di riferimento ("visione normale") su cui operano
  la simulazione dei deficit visivi cromatici (Modulo 3) e la localizzazione/
  misurazione del contrasto raster WCAG 2.1 SC 1.4.3 (Modulo 4). La fissazione
  del viewport iniziale a 1920x1080 garantisce replicabilità e uniformità del
  campione visivo tra tutti gli atenei.

File in input:
  - elenco_universita_statali.csv : elenco degli atenei con almeno le colonne
    `Nome` e `Sito_Web` (separatore ';', codifica UTF-8 con BOM).

Output generati:
  - screenshot_universita/ : cartella contenente i file PNG numerati a pagina
    intera (`<NN>_<slug_ateneo>.png`), con larghezza massima pari a 1920 px.
  - report_download_screenshot.csv : file CSV di tracciamento metodologico e
    tecnico (separatore ';') con esito, URL finale, metodo di cattura,
    eventuale troncamento, sblocco layout, elementi scroll-reveal attivati,
    stato cookie banner, rilevamento sfide anti-bot e log dettagliato.

Istruzioni da terminale, dipendenze e import:
  1. Installazione dipendenze e browser Chromium:
       pip install playwright pandas pillow
       playwright install chromium
  2. Esecuzione dal terminale:
       python screenshot_universita.py
     (Non richiede argomenti obbligatori; legge la configurazione dalle costanti
     del modulo).
  3. Import principali e relativo ruolo:
       - io, re, sys, time, unicodedata, dataclasses, datetime, pathlib : slug
         file, regex, pause/timeout, strutture dati, timestamp e percorsi.
       - pandas : lettura del CSV degli atenei e salvataggio del report finale.
       - PIL (Image) : ricomposizione a tasselli (TILED), controllo/ritaglio
         a 1920 px e disattivazione del limite decompression-bomb su pagine alte.
       - playwright.sync_api : controllo sincrono di Chromium, navigazione,
         esecuzione script DOM/CSSOM e cattura screenshot.

Note metodologiche per la sezione "Metodo" della tesi:
  - Viewport iniziale 1920x1080 e larghezza max 1920 px: riproduce l'area
    visibile senza scroll orizzontale; l'eventuale overflow orizzontale è
    registrato in `Dettaglio_Tentativi`.
  - Scroll-reveal e sblocco layout 100vh: rendono visibili contenuti nascosti da
    animazioni on-scroll o impilamenti a schermata singola, tracciando l'intervento
    in `Elementi_Rivelati` e `Layout_Sbloccato`.
  - Banner cookie e fallback di schema: tracciati in `Cookie_Banner` e
    `Fallback_Schema`; per default `FALLBACK_ON_SSL_ERRORS = False` perché gli
    errori di certificato/TLS sono essi stessi osservazioni rilevanti.
  - Metodo TILED: neutralizza elementi `fixed`/`sticky` e sfondi `background-attachment: fixed`
    prima di comporre i tasselli, evitando ripetizioni artificiali dell'header.

Ragionamento progettuale (perché la pipeline è fatta così):
  - Ordine delle fasi in `capture_screenshot`. La sequenza è: navigazione ->
    quiete di rete (best effort) -> chiusura banner cookie -> stabilizzazione
    DOM -> scroll lento (lazy loading) -> rilevazione anti-bot -> sblocco layout
    (condizionato) -> scroll-reveal -> limitazione della larghezza a 1920 px ->
    pausa finale -> scatto -> controllo post-scatto. Ogni passo dipende dal
    precedente: il banner va chiuso prima dello scroll (altrimenti oscura il
    contenuto e può bloccare lo scroll della pagina); lo scroll va fatto prima
    dello scatto per innescare i caricamenti pigri; lo scroll-reveal deve venire
    DOPO l'ultimo scroll perché alcune librerie (AOS con `once:false`)
    rinascondono gli elementi quando si risale in cima; la larghezza si fissa
    per ultima per non interferire con il calcolo dell'altezza dello sblocco.
  - Lettura prima, scrittura poi (script JavaScript). Nei frammenti JS iniettati
    le letture di stile/geometria (`getComputedStyle`, `offsetWidth`, `scrollHeight`)
    sono raccolte in un ciclo e le scritture (`style.setProperty`) applicate in un
    ciclo successivo. Alternare letture e scritture elemento per elemento
    costringerebbe il motore di rendering a ricalcolare il layout a ogni
    lettura (layout thrashing, costo O(n^2) in pagine con migliaia di nodi).
  - Contesto isolato per tentativo. Ogni tentativo usa un `browser.new_context`
    nuovo e lo chiude nel `finally`: nessun cookie, cache o localStorage si
    trasferisce tra tentativi o tra atenei, quindi ogni misura parte dallo
    stesso stato "primo accesso". Il costo (ricarica a freddo) è accettato in
    cambio dell'indipendenza dei campioni.
  - Cascata di cattura a costo/rischio crescente. FULL_PAGE è il metodo di
    riferimento (una sola immagine coerente nel tempo); TILED è il ripiego per
    pagine oltre il limite di dimensione delle texture di Chromium
    (16.384 px per lato) e lavora a tasselli da 8.000 px incollati su una tela
    pre-allocata (picco di RAM ~ tela + un tassello); CAPPED_VIEWPORT è
    l'ultima risorsa. Il metodo effettivamente usato è sempre registrato in
    `Metodo_Screenshot`, così l'analisi può stratificare i risultati.
  - Larghezza fissa e scala 1:1. Il viewport è 1920x1080 e non è impostato
    `device_scale_factor`, quindi vale il default 1: un pixel dell'immagine
    corrisponde a un pixel CSS. Questa proprietà è importante per i Moduli 3-4,
    perché le soglie dimensionali (altezza dei tratti, area delle regioni
    testuali) sono espresse in pixel raster e non in unità tipografiche.

Limiti metodologici e minacce alla validità (materiale per la discussione):
  - L'immagine NON è la pagina "così come la vede l'utente al primo caricamento".
    Gli interventi attivi (sblocco 100vh, forzatura di opacity/transform,
    neutralizzazione di fixed/sticky, clamp della larghezza) modificano il
    rendering per ottenere un'immagine completa. Ciò migliora la copertura ma
    può rivelare testo che l'utente non vedrebbe subito, o spostare elementi:
    il contrasto misurato su tali regioni descrive lo stato forzato, non quello
    di default. Gli interventi sono tracciati nel report per poter escludere o
    stratificare le pagine interessate.
  - Euristiche con soglie empiriche. I parametri UNLOCK_* (1,15; 0,85; 800x400;
    50 px), le 6 pressioni di PageDown e il limite di 3 passate dello sblocco
    leggero derivano da prove su casi concreti (nel codice è citato il caso
    Salerno): sono tarati sul campione e non validati su un insieme indipendente.
    Rischio di overfitting sul caso di sviluppo e di falsi positivi/negativi
    su layout atipici.
  - Stato volatile delle homepage. Caroselli, banner promozionali, notizie e
    video in autoplay cambiano nel tempo e tra esecuzioni: lo screenshot è un
    campione puntuale (registrato in `Timestamp`), non una grandezza stabile.
    `animations="disabled"` congela le animazioni CSS nello scatto ma non
    stabilizza i contenuti dinamici gestiti via JavaScript.
  - Banner cookie. La chiusura è euristica (testi IT/EN e selettori di CMP noti):
    un banner non riconosciuto resta nello scatto e può occultare o alterare
    il contrasto di parti della pagina; viceversa l'accettazione dei cookie può
    caricare contenuti di terze parti non presenti al primo accesso. Lo stato è
    in `Cookie_Banner` (CLICKED/NOT_FOUND/ERROR) ma NOT_FOUND non distingue
    "nessun banner" da "banner non riconosciuto".
  - Anti-bot e CAPTCHA. La rilevazione è una ricerca di sottostringhe in URL,
    titolo e (per pagine con poco testo) corpo visibile; non risolve né elude
    le sfide. Un esito SUCCESS può quindi riferirsi a una pagina di sfida,
    segnalata solo da `Anti_Bot_Rilevato`; risposte 403 immediate sono invece
    classificate come errore non ritentabile (FAILED). Le pagine marcate vanno
    ispezionate a mano ed eventualmente escluse dal campione di analisi.
  - Elementi fixed/sticky. In FULL_PAGE restano nella posizione del viewport di
    cattura (possono comparire una sola volta, in cima o in sovrimpressione);
    in TILED sono resi `absolute`/`relative`, con possibile spostamento o
    cambio di aspetto (es. header sticky che torna nel flusso).
  - Troncamento. Oltre MAX_STITCH_HEIGHT_PX (50.000 px) l'immagine è tagliata
    (`Screenshot_Troncato = YES`): le regioni in fondo (tipicamente il footer)
    non entrano nell'analisi di contrasto.
  - Dipendenza da rete e geografia. Esito e contenuto possono variare con
    posizione dell'IP (geo-blocking, banner diversi) e con la versione di
    Chromium usata; `locale`/`timezone_id` sono impostati su it-IT/Europe/Rome
    ma non garantiscono l'identica risposta lato server.
  - Persistenza del report. Il CSV di report è scritto una sola volta a fine
    esecuzione: un'interruzione a metà lascia i PNG ma non il report (non c'è
    ripresa incrementale). Le immagini sono sovrascritte a ogni esecuzione.
  - Numerazione dei file. Il prefisso `<NN>` deriva dalla posizione nel CSV
    del Modulo 1 (ordinato per `Nome`): l'aggiunta o la rimozione di un ateneo
    sposta la numerazione. I moduli successivi devono perciò associare i
    risultati tramite il nome file completo e non il solo indice.
"""

from __future__ import annotations

import io
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd
from PIL import Image
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

# Le immagini elaborate sono generate dallo script stesso (fiduciarie): si disattiva
# il controllo "decompression bomb" di Pillow, che altrimenti segnalerebbe come
# sospette le pagine molto alte (es. 1920x50.000 px).
Image.MAX_IMAGE_PIXELS = None

# --------------------------------------------------------------------------- #
# STEP 1 — CONFIGURAZIONE DI PERCORSI, VIEWPORT, SCROLL, RETRY E ANTI-BOT
# --------------------------------------------------------------------------- #
INPUT_CSV = Path("elenco_universita_statali.csv")
OUTPUT_DIR = Path("screenshot_universita")
REPORT_CSV = Path("report_download_screenshot.csv")


CSV_SEPARATOR = ";"
# Viewport iniziale Full HD: è la risoluzione desktop più diffusa e fissa il
# punto di rottura responsive in modo uniforme per tutti gli atenei (layout
# "desktop", non mobile). Altezza 1080 px = riferimento per 100vh e per le
# soglie UNLOCK_*. Nota: nessun `device_scale_factor` (default 1) -> 1 px
# immagine = 1 px CSS; con schermi HiDPI i bordi del testo avrebbero più
# livelli di grigio intermedi e le stime di contrasto raster cambierebbero.
VIEWPORT = {"width": 1920, "height": 1080}
MAX_WIDTH_PX = VIEWPORT["width"]  # larghezza massima di ogni screenshot / clip

# Timeout: 45 s per goto() è un compromesso tra siti istituzionali lenti e
# durata complessiva (fino a MAX_ATTEMPTS tentativi per URL, più eventuale
# fallback di schema). "networkidle" e "load" sono volutamente BEST EFFORT:
# siti con polling, chat o analytics non raggiungono mai la quiete di rete, e
# bloccarsi su tale evento produrrebbe falsi fallimenti.
# Navigazione e caricamento
NAVIGATION_TIMEOUT_MS = 45_000    # timeout massimo di goto() e delle operazioni
NETWORK_IDLE_TIMEOUT_MS = 10_000  # attesa (best effort) della quiete di rete
LOAD_STATE_TIMEOUT_MS = 10_000    # attesa (best effort) dell'evento "load" prima dello scroll
DOM_STABILIZE_PAUSE_MS = 2_000    # pausa di cortesia per stabilizzare il DOM

# Con passo 600 px < altezza viewport (1080 px) ogni zona della pagina entra
# almeno una volta nell'area visibile con sovrapposizione, condizione
# necessaria per attivare IntersectionObserver e `loading="lazy"`. La pausa di
# 300 ms per passo lascia iniziare il fetch delle immagini; il limite di 200
# passi (~120.000 px) è un freno contro lo scroll infinito.
# Scroll e lazy loading
SCROLL_STEP_PX = 600
SCROLL_PAUSE_MS = 300             # scorrimento lento per dare tempo al lazy loading
SCROLL_MAX_STEPS = 200            # limite di sicurezza contro l'infinite scroll
IMAGES_WAIT_TIMEOUT_MS = 10_000    # attesa massima del completamento delle <img>
FINAL_PAUSE_MS = 4_000            # pausa finale prima dello scatto (immagini tardive)

# Scelta di progetto: forzare la larghezza evita scroll orizzontale e immagini
# di larghezza variabile, che renderebbero non confrontabili le misure raster
# tra atenei. Costo: se la pagina sborda orizzontalmente, il contenuto oltre
# 1920 px viene tagliato (annotato in `Dettaglio_Tentativi`).
# Larghezza esatta a 1920 px
# Su <html> si usa sempre overflow-x: hidden. Su <body> si usa "clip" (default):
# a differenza di "hidden" non crea un contenitore di scroll e non forza
# overflow-y ad 'auto', quindi non può troncare in altezza i siti con
# `html, body { height: 100% }`. Impostare "hidden" per il comportamento letterale.
BODY_OVERFLOW_X = "clip"

# 4 tentativi a distanza di 8 s assorbono errori transitori (rate limiting,
# picchi di carico). IGNORE_HTTPS_ERRORS=False e FALLBACK_ON_SSL_ERRORS=False
# mantengono il comportamento di un browser "normale": un certificato scaduto o
# non valido è un dato osservabile sul sito (e un ostacolo reale per l'utente)
# e non va mascherato. Impostarli a True aumenta la copertura ma altera la
# natura del campione.
# Retry e fallback di schema
MAX_ATTEMPTS = 4                  # tentativi per ciascun URL
RETRY_SLEEP_S = 8                 # pausa tra un tentativo e il successivo
FALLBACK_ON_SSL_ERRORS = False    # se True, tenta http:// anche dopo errori SSL/certificato
IGNORE_HTTPS_ERRORS = False

# Mitigazioni minime e dichiarate: nascondere `navigator.webdriver`, usare un
# User-Agent coerente con la versione reale di Chromium e un argomento di
# avvio che disattiva il flag di automazione. NON si tenta di superare CAPTCHA
# né di imitare in modo avanzato il comportamento umano. Nota: `--start-maximized`
# non ha effetto in modalità headless (viewport governato da VIEWPORT).
# Anti-detection
BROWSER_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-infobars",
    "--start-maximized",
]
# Con None si usa il Chromium di Playwright; con "chrome" si usa Google Chrome
# installato sul sistema (più difficile da riconoscere come automazione).
BROWSER_CHANNEL: str | None = None
# Se valorizzato, sostituisce lo User-Agent calcolato automaticamente.
USER_AGENT_OVERRIDE: str | None = None
ANTI_DETECTION_SCRIPT = (
    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
)
# Indizi testuali di una pagina di sfida anti-bot (cercati in URL, titolo e,
# se la pagina è breve, nel testo visibile).
BOT_CHALLENGE_MARKERS = (
    "perfdrive", "radware", "captcha", "access denied", "are you a robot",
    "verify you are human", "just a moment", "attention required",
)

# I parametri UNLOCK_* costituiscono un'euristica a soglie: la regola
# "documento <= 1,15 x viewport" rende l'intervento condizionato a pagine
# davvero bloccate (basso rischio di alterare siti normali), a prezzo di un
# possibile mancato sblocco di layout bloccati ma con documento leggermente
# più alto.
# Sblocco dei layout bloccati a schermata singola (caso Salerno)
UNLOCK_FULLSCREEN_LAYOUT = True
# Lo sblocco si attiva SOLO se l'altezza del documento è <= viewport * questo rapporto
# (pagina effettivamente bloccata a schermata singola). Oltre, non interviene mai.
UNLOCK_MAX_DOC_HEIGHT_RATIO = 1.15
# Contenitore "a tutto schermo" se clientHeight >= viewport * questa frazione.
UNLOCK_MIN_FULLHEIGHT_FRACTION = 0.85
# Contenitore "ampio" (criteri overflow:hidden e fixed/absolute): dimensioni minime.
UNLOCK_LARGE_MIN_WIDTH_PX = 800
UNLOCK_LARGE_MIN_HEIGHT_PX = 400
# Un elemento è "troncato" se scrollHeight > clientHeight + questa soglia (px).
UNLOCK_MIN_OVERFLOW_PX = 50
# Attesa dopo lo sblocco, prima del nuovo scroll (assestamento di layout e transizioni).
UNLOCK_SETTLE_MS = 1_500

# Forzatura degli elementi scroll-reveal
REVEAL_HIDDEN_ELEMENTS = True

# Chromium limita a 16.384 px la dimensione di una singola texture: oltre,
# `full_page=True` può fallire. Tasselli da 8.000 px restano a distanza di
# sicurezza. Il tetto di 50.000 px bilancia completezza e memoria: 1920 x 50.000
# x 3 byte = ~288 MB per la tela RGB, più il tassello corrente (~46 MB).
# Screenshot di pagine lunghe
TILE_HEIGHT_PX = 8_000            # altezza di ogni tassello (ben sotto il limite di 16.384)
MAX_STITCH_HEIGHT_PX = 50_000     # altezza massima dell'immagine ricomposta (limite di RAM:
                                  # ~290 MB a 1920x50.000 in RGB)
MAX_VIEWPORT_HEIGHT_PX = 16_000   # altezza massima della viewport estesa (ultima risorsa)
FREEZE_SETTLE_MS = 500            # pausa dopo la neutralizzazione di fixed/sticky

# Attese in millisecondi calibrate sul comportamento tipico dei CMP: molti
# banner compaiono dopo un ritardo (script di terze parti) e si chiudono con
# un'animazione; limitare i frame (COOKIE_MAX_FRAMES) contiene il costo quando
# la pagina ha molti iframe pubblicitari.
# Banner cookie
COOKIE_WAIT_MS = 1_500            # attesa iniziale: molti banner compaiono con ritardo
COOKIE_POST_CLICK_MS = 800        # attesa dopo il click (animazione di chiusura)
COOKIE_MAX_FRAMES = 8             # numero massimo di frame ispezionati (CMP in iframe)

# --------------------------------------------------------------------------- #
# STEP 2 — PATTERN E SELETTORI PER LA GESTIONE DEI BANNER COOKIE
# --------------------------------------------------------------------------- #
# Testi di accettazione "sicuri": usati ovunque nella pagina.
# Disegno a due livelli per ridurre i falsi positivi (clic su pulsanti estranei
# al banner): il pattern STRICT è ancorato (^...$) a testi di sola accettazione
# e vale ovunque; il pattern LENIENT aggiunge etichette ambigue ("OK", "Chiudi",
# "×") ed è usato solo DENTRO contenitori riconoscibili come cookie/consenso.
# Limiti: copre solo italiano e inglese; non sceglie mai "rifiuta" o
# "personalizza" (scelta di progetto: accettare per ottenere la pagina
# completa, non per esprimere un consenso significativo).
_ACCEPT_STRICT = (
    r"accetta(?:\s+(?:tutti|tutto)(?:\s+i\s+cookie)?|\s+e\s+chiudi|\s+i\s+cookie)?"
    r"|accetto(?:\s+tutti)?"
    r"|acconsento"
    r"|consenti(?:\s+(?:tutti|tutto)(?:\s+i\s+cookie)?)?"
    r"|ho\s+capito"
    r"|accept(?:\s+all)?(?:\s+cookies)?"
    r"|allow\s+all(?:\s+cookies)?"
)
# Testi più generici ("OK", "Chiudi"...): usati SOLO dentro contenitori cookie/dialog,
# per evitare di cliccare pulsanti estranei al banner.
_ACCEPT_LENIENT_EXTRA = r"|ok|chiudi|close|agree|i\s+agree|got\s+it|[×✕✖]"

COOKIE_STRICT_REGEX = re.compile(rf"^\s*(?:{_ACCEPT_STRICT})\s*$", re.IGNORECASE)
COOKIE_LENIENT_REGEX = re.compile(
    rf"^\s*(?:{_ACCEPT_STRICT}{_ACCEPT_LENIENT_EXTRA})\s*$", re.IGNORECASE
)

# Selettori diretti dei principali Consent Management Platform e pattern comuni.
# I selettori sono in ordine di specificità decrescente: prima gli identificativi
# di CMP noti (azione quasi certamente corretta), poi pattern generici su
# id/class con flag `i` (case-insensitive). Un selettore generico troppo largo
# potrebbe cliccare un pulsante "accetta" non legato ai cookie: è il motivo per
# cui compaiono sia `cookie` sia `accept` nella stessa condizione.
COOKIE_KNOWN_SELECTORS = [
    "#onetrust-accept-btn-handler",                              # OneTrust
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",    # Cookiebot
    "#CybotCookiebotDialogBodyButtonAccept",
    ".iubenda-cs-accept-btn",                                    # iubenda
    "#iubenda-cs-banner .iubenda-cs-close-btn",
    ".cmplz-accept",                                             # Complianz
    ".cc-allow", ".cc-dismiss", ".cc-btn.cc-accept",             # Cookie Consent (Osano)
    "#cn-accept-cookie",                                         # Cookie Notice
    "#cookie-accept", "#cookie-accept-all", "#accept-cookies",
    ".cookie-accept", ".accept-cookies",
    "button[id*='accept' i][id*='cookie' i]",
    "button[class*='accept' i][class*='cookie' i]",
    "[id*='cookie' i] button[class*='accept' i]",
    "[class*='cookie' i] button[class*='accept' i]",
]

# Contenitori sospetti: al loro interno si cercano pulsanti con testo di accettazione.
COOKIE_CONTAINER_SELECTORS = [
    "[id*='cookie' i]", "[class*='cookie' i]",
    "[id*='consent' i]", "[class*='consent' i]",
    "[id*='gdpr' i]", "[class*='gdpr' i]",
    "[aria-label*='cookie' i]",
    "[role='dialog']", "[role='alertdialog']",
]
COOKIE_CLICKABLE = "button, a, [role='button']"

# Errori di screenshot legati a dimensioni/risorse (vedi take_robust_screenshot)
# Distingue gli errori "da dimensione/risorse" (che giustificano il ripiego su
# TILED) dagli errori strutturali (es. pagina chiusa), che vanno rilanciati.
SCREENSHOT_ERROR_REGEX = re.compile(r"screenshot|texture|too large|exceed", re.IGNORECASE)

NET_ERROR_REGEX = re.compile(r"net::(ERR_[A-Z0-9_]+)")

# Codici d'errore che giustificano il tentativo con lo schema opposto
# Solo errori di raggiungibilità/handshake giustificano l'inversione dello
# schema (http<->https): un 404 o un 403 sul primo schema non migliorerebbe
# cambiandolo. Gli errori TLS entrano nel set solo se FALLBACK_ON_SSL_ERRORS.
SCHEME_FALLBACK_CODES = {
    "TIMEOUT",
    "ERR_CONNECTION_REFUSED",
    "ERR_CONNECTION_RESET",
    "ERR_CONNECTION_CLOSED",
    "ERR_CONNECTION_TIMED_OUT",
    "ERR_TIMED_OUT",
    "ERR_EMPTY_RESPONSE",
    "ERR_HTTP2_PROTOCOL_ERROR",
    "ERR_TOO_MANY_REDIRECTS",
}

# --------------------------------------------------------------------------- #
# STEP 3 — SCRIPT JAVASCRIPT PER SBLOCCO LAYOUT, SCROLL-REVEAL, LARGHEZZA E TILES
# --------------------------------------------------------------------------- #

# Sblocco dei layout bloccati a schermata singola (caso Salerno: slide impilate
# con position fixed/absolute, height 100vh e transform translate3d).
#
# Regola di attivazione: interviene SOLO se l'altezza del documento è
# <= innerHeight * maxDocRatio. Se la pagina è già più alta non modifica nulla.
#
# Quando interviene:
#   1) <html> e <body>: height auto, max-height none, overflow-y visible,
#      position static (!important).
#   2) CONTENITORI PRINCIPALI (main, section, article, div) con almeno uno di:
#        - altezza a tutto schermo: clientHeight >= innerHeight * minHeightFraction;
#        - overflow hidden/clip E dimensioni ampie (>= minLargeWidth x minLargeHeight);
#        - position fixed/absolute E dimensioni ampie.
#      Esclusi modali, dialog, cookie/consenso, menu/navigazione, popup, tooltip,
#      dropdown e i loro discendenti. Ricevono (!important): position relative,
#      height auto, min-height 0, max-height none, overflow visible, transform none,
#      top/left/right/bottom auto: le slide sovrapposte si dispongono in verticale.
#   3) SBLOCCO LEGGERO (criterio v7) sugli elementi rimasti con
#      scrollHeight > clientHeight + minOverflowPx: height auto, max-height none,
#      overflow-y visible. Fino a 3 passate.
# Il criterio overflow:hidden richiede dimensioni ampie per non toccare i tanti
# piccoli contenitori (card, wrapper di immagini, clearfix) con overflow nascosto.
# <html>/<body> non vengono mai considerati contenitori da escludere.
# Nota progettuale sullo script che segue (non modificato):
#  - Fase di lettura separata dalla scrittura (vedi docstring di modulo): la
#    lista `heavy` è costruita senza alterare il DOM, poi trasformata in blocco.
#  - Ordine dei test dal meno al più costoso: le condizioni geometriche/di stile
#    precedono `closest(EXCLUDE)` (selettore composto, costoso su molti nodi).
#  - Lo sblocco leggero itera fino a 3 volte perché, impostando `height:auto`
#    su un elemento, cambia lo scrollHeight dei suoi antenati: occorre ripetere
#    finché non ci sono più elementi troncati (punto fisso con limite superiore
#    per garantire la terminazione).
#  - Gli elementi in EXCLUDE (menu, modali, cookie, popup, ecc.) sono esclusi
#    perché chiusi/sovrapposti per design: espanderli produrrebbe contenuto
#    che l'utente non vede mai.
#  - Rischio: la ricerca per sottostringa di classe (es. [class*="modal"])
#    può escludere, o includere, contenitori non pertinenti.
UNLOCK_LAYOUT_JS = """
({maxDocRatio, minOverflowPx, minHeightFraction, minLargeWidth, minLargeHeight}) => {
    const html = document.documentElement;
    const body = document.body;
    const vh = window.innerHeight;
    const docHeight = () => Math.max(
        body ? body.scrollHeight : 0,
        html ? html.scrollHeight : 0
    );
    const before = docHeight();

    // Pagina già più alta della viewport (oltre la tolleranza): NON intervenire mai.
    if (before > vh * maxDocRatio) {
        return {changed: 0, before: before, heavy: 0, light: 0};
    }

    // Componenti chiusi/sovrapposti per design: non vanno trasformati in sezioni.
    const EXCLUDE = [
        '[hidden]', 'dialog', 'nav', '[role="navigation"]', '[role="menu"]',
        '[role="menubar"]', '[role="dialog"]', '[role="alertdialog"]',
        '[aria-modal="true"]',
        '.menu', '.navbar', '.nav', '.navigation', '.dropdown-menu',
        '[class*="mobile-menu"]', '[class*="main-menu"]', '[class*="megamenu"]',
        '[class*="mega-menu"]', '[class*="submenu"]', '[class*="sub-menu"]',
        '[class*="menu-overlay"]', '[class*="dropdown"]',
        '[class*="modal"]', '[class*="cookie"]', '[class*="consent"]',
        '[class*="popup"]', '[class*="offcanvas"]', '[class*="off-canvas"]',
        '[class*="lightbox"]', '[class*="tooltip"]', '[class*="popover"]',
        '[id*="cookie"]', '[id*="consent"]', '[id*="modal"]', '[id*="popup"]'
    ].join(',');
    const insideExcluded = (el) => {
        const m = el.closest(EXCLUDE);
        return m !== null && m !== html && m !== body;
    };
    const SKIP = new Set(['TEXTAREA', 'SELECT', 'INPUT', 'OPTION']);

// ---- Fase di lettura: raccolta dei contenitori principali ----
    const heavy = [];
    for (const el of document.querySelectorAll('main, section, article, div, footer, header')) {
        const w = el.offsetWidth, h = el.offsetHeight;
        if (w === 0 || h === 0) continue;                      // display:none o vuoto
        const cs = getComputedStyle(el);
        const fullHeight = el.clientHeight >= vh * minHeightFraction;
        const large = w >= minLargeWidth && h >= minLargeHeight;
        const wideBar = w >= minLargeWidth && h >= 60;         // intercetta anche i footer bassi
        const clips = /hidden|clip/.test(cs.overflowX) || /hidden|clip/.test(cs.overflowY);
        const layered = cs.position === 'fixed' || cs.position === 'absolute';
        if (fullHeight || (clips && large) || (layered && wideBar)) {
            if (!insideExcluded(el)) heavy.push(el);           // controllo costoso per ultimo
        }
    }

    // ---- Fase di scrittura ----
    const unlockRoot = (el) => {
        el.style.setProperty('height', 'auto', 'important');
        el.style.setProperty('max-height', 'none', 'important');
        el.style.setProperty('overflow-y', 'visible', 'important');
        el.style.setProperty('position', 'static', 'important');
    };
    const unlockHeavy = (el) => {
        el.style.setProperty('position', 'relative', 'important');
        el.style.setProperty('height', 'auto', 'important');
        el.style.setProperty('min-height', '0', 'important');
        el.style.setProperty('max-height', 'none', 'important');
        el.style.setProperty('overflow', 'visible', 'important');
        el.style.setProperty('transform', 'none', 'important');
        el.style.setProperty('top', 'auto', 'important');
        el.style.setProperty('left', 'auto', 'important');
        el.style.setProperty('right', 'auto', 'important');
        el.style.setProperty('bottom', 'auto', 'important');
    };
    const unlockLight = (el) => {
        el.style.setProperty('height', 'auto', 'important');
        el.style.setProperty('max-height', 'none', 'important');
        el.style.setProperty('overflow-y', 'visible', 'important');
    };

    let changed = 0;
    if (html) { unlockRoot(html); changed++; }
    if (body) { unlockRoot(body); changed++; }
    const done = new Set(heavy);
    for (const el of heavy) { unlockHeavy(el); changed++; }

    // ---- Sblocco leggero (criterio v7) sugli elementi ancora troncati ----
    let light = 0;
    for (let pass = 0; pass < 3; pass++) {
        const batch = [];
        for (const el of document.querySelectorAll('body *')) {
            if (done.has(el) || SKIP.has(el.tagName)) continue;
            if (el.scrollHeight > el.clientHeight + minOverflowPx) batch.push(el);
        }
        if (batch.length === 0) break;
        for (const el of batch) { unlockLight(el); done.add(el); changed++; light++; }
    }

    return {changed: changed, before: before, heavy: heavy.length, light: light};
}
"""

# Forza la comparsa degli elementi nascosti da animazioni scroll-reveal
# (AOS, WOW.js, IntersectionObserver, ...).
#
# Due categorie di elementi:
#   - ESPLICITI: [data-aos], .wow, .fade-in, .animate, .scroll-reveal, solo se
#     risultano nascosti (opacity < 0.99 o visibility hidden). Quelli già visibili
#     non vengono toccati, per non alterare i transform "legittimi" del layout.
#   - GENERICI: elementi con opacity 0 renderizzati nel flusso normale
#     (position static/relative, dimensioni > 0, display diverso da none).
# Esclusioni (componenti chiusi per design, da non aprire):
#   - NEVER (esplicite e generiche): menu, dropdown, modali, dialog, tooltip,
#     popover, popup, offcanvas, lightbox, banner cookie/consenso e loro discendenti;
#   - solo GENERICI: aria-hidden, overlay, caroselli/slider (slide inattive con
#     opacity 0) e discendenti di elementi position:fixed.
# Gli elementi <html>/<body> non vengono mai considerati contenitori da escludere
# (alcuni siti mettono classi come "modal-open" sul <body>).
# Nota progettuale: la forzatura di opacity/visibility/transform ripristina
# l'aspetto "a fine animazione". Gli elementi ESPLICITI sono toccati solo se
# risultano effettivamente nascosti, per non rimuovere transform legittimi; i
# GENERICI (opacity ~0 nel flusso normale) sono più rischiosi e perciò filtrati
# per posizione, dimensioni e assenza di antenati fixed. Limite: un elemento
# volutamente a opacity 0 (es. testo per screen reader o stato iniziale di un
# componente) potrebbe essere reso visibile e alterare l'immagine.
REVEAL_JS = """
() => {
    const REVEAL_SELECTOR = '[data-aos], .wow, .fade-in, .animate, .scroll-reveal';
    const NEVER = [
        '[hidden]', 'dialog',
        '[role="menu"]', '[role="menubar"]', '[role="dialog"]',
        '[role="alertdialog"]', '[role="tooltip"]', '[aria-modal="true"]',
        '.modal', '.dropdown', '.dropdown-menu', '.tooltip', '.popover',
        '.offcanvas', '.lightbox',
        '[class*="dropdown"]', '[class*="submenu"]', '[class*="sub-menu"]',
        '[class*="megamenu"]', '[class*="mega-menu"]', '[class*="modal"]',
        '[class*="tooltip"]', '[class*="popup"]', '[class*="offcanvas"]',
        '[class*="off-canvas"]', '[class*="cookie"]', '[class*="consent"]',
        '[class*="lightbox"]'
    ].join(',');
    const GENERIC_EXCLUDE = [
        '[aria-hidden="true"]', '[class*="overlay"]',
        '[class*="swiper"]', '[class*="slick"]', '[class*="owl-"]',
        '[class*="carousel"]', '[class*="slider"]', '[class*="splide"]',
        '[class*="flickity"]', '[class*="glide"]'
    ].join(',');

    const root = document.documentElement;
    const body = document.body;
    const insideSelector = (el, selector) => {
        const m = el.closest(selector);
        return m !== null && m !== root && m !== body;
    };
    const hasFixedAncestor = (el) => {
        for (let p = el.parentElement; p && p !== body && p !== root; p = p.parentElement) {
            if (getComputedStyle(p).position === 'fixed') return true;
        }
        return false;
    };

    const targets = new Set();
    let explicit = 0, generic = 0;

    // Fase di lettura 1: elementi con attributi/classi di animazione
    for (const el of document.querySelectorAll(REVEAL_SELECTOR)) {
        if (el.getClientRects().length === 0) continue;        // display:none
        if (insideSelector(el, NEVER)) continue;
        const cs = getComputedStyle(el);
        if (parseFloat(cs.opacity) < 0.99 || cs.visibility === 'hidden') {
            targets.add(el);
            explicit++;
        }
    }

    // Fase di lettura 2: elementi con opacity 0 nel flusso normale
    for (const el of document.querySelectorAll('body *')) {
        if (targets.has(el)) continue;
        const cs = getComputedStyle(el);
        if (!(parseFloat(cs.opacity) < 0.01)) continue;
        if (cs.display === 'none') continue;
        if (cs.position !== 'static' && cs.position !== 'relative') continue;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1) continue;
        if (insideSelector(el, NEVER) || insideSelector(el, GENERIC_EXCLUDE)) continue;
        if (hasFixedAncestor(el)) continue;
        targets.add(el);
        generic++;
    }

    // Fase di scrittura
    for (const el of targets) {
        el.style.setProperty('opacity', '1', 'important');
        el.style.setProperty('visibility', 'visible', 'important');
        el.style.setProperty('transform', 'none', 'important');
    }
    return {explicit: explicit, generic: generic};
}
"""

# Larghezza esatta a maxWidth px su <html> e <body>:
# width, max-width, overflow-x e margin: 0 auto (tutti !important).
# Le proprietà sono impostate via CSSOM (style.setProperty), che non è bloccato
# dalle Content-Security-Policy, a differenza dell'iniezione di tag <style>.
# Restituisce lo scrollWidth rilevato PRIMA della modifica (per il report).
# Nota progettuale: si usa il CSSOM (`style.setProperty`) invece di iniettare
# `<style>` perché la CSP del sito può bloccare gli stili inline iniettati; la
# misura `scrollWidth` PRIMA della modifica permette di documentare l'overflow
# originale. Limite: forzare width/margin su <html> e <body> può alterare
# layout che dipendono da larghezze percentuali o da `100vw`.
CLAMP_X_JS = """
({maxWidth, bodyOverflowX}) => {
    const html = document.documentElement;
    const body = document.body;
    const scrollWidth = Math.max(
        html ? html.scrollWidth : 0,
        body ? body.scrollWidth : 0
    );
    const px = maxWidth + 'px';
    const apply = (el, overflowX) => {
        el.style.setProperty('width', px, 'important');
        el.style.setProperty('max-width', px, 'important');
        el.style.setProperty('overflow-x', overflowX, 'important');
        el.style.setProperty('margin', '0 auto', 'important');
    };
    if (html) apply(html, 'hidden');
    if (body) apply(body, bodyOverflowX);
    return {scrollWidth: scrollWidth};
}
"""

# Attende (max timeoutMs) che tutte le <img> renderizzate siano complete.
# Le immagini lazy ancora incomplete vengono forzate a loading="eager".
# Nota progettuale: oltre ad attendere `img.complete`, forza il caricamento di
# immagini con attributi non standard (`data-src`, `data-lazy-src`,
# `data-srcset`) usati da librerie di lazy loading che reagiscono solo a eventi
# di scroll. Sono attese solo le <img> effettivamente renderizzate; sfondi CSS e
# <video>/<canvas> non sono monitorati (limite: possibile contenuto tardivo).
WAIT_IMAGES_JS = """
async ({timeoutMs}) => {
    const sleep = (ms) => new Promise(r => setTimeout(r, ms));
    // Forza il caricamento delle immagini che usano attributi custom data-src
    for (const img of document.querySelectorAll('img[data-src], img[data-lazy-src]')) {
        const realSrc = img.getAttribute('data-src') || img.getAttribute('data-lazy-src');
        if (realSrc && (!img.src || img.src.startsWith('data:'))) {
            img.src = realSrc;
        }
    }
    for (const img of document.querySelectorAll('img[data-srcset]')) {
        const realSrcset = img.getAttribute('data-srcset');
        if (realSrcset && !img.srcset) {
            img.srcset = realSrcset;
        }
    }
    const isRendered = (img) =>
        img.getClientRects().length > 0 && getComputedStyle(img).visibility !== 'hidden';
    const pending = () =>
        Array.from(document.images).filter(img => isRendered(img) && !img.complete);

    for (const img of pending()) {
        if (img.loading === 'lazy') img.loading = 'eager';
    }
    const start = Date.now();
    while (Date.now() - start < timeoutMs && pending().length > 0) {
        await sleep(150);
    }
    return {pending: pending().length, total: document.images.length};
}
"""

# Prima dei tasselli (metodo TILED): evita che gli elementi ancorati al viewport
# vengano ripetuti in ogni tassello. Due fasi (lettura, poi scrittura).
#   fixed   -> absolute: resta fuori dal flusso, ma ancorato al documento
#   sticky  -> relative (+ offset azzerati): resta nel flusso, quindi il contenuto
#              sottostante non "scorre su" come accadrebbe con absolute
#   background-attachment: fixed -> scroll (sfondi parallax ripetuti nei tasselli)
# Nota progettuale: mappatura scelta per preservare l'ordine di lettura del
# contenuto. `sticky -> relative` lascia l'elemento nel flusso (nessuna
# sovrapposizione al contenuto sottostante), mentre `fixed -> absolute` lo
# ancora al documento (una sola copia, non una per tassello). L'intervento è
# distruttivo per l'aspetto originale (header che scorre con la pagina) ed è
# eseguito SOLO nel ripiego TILED.
FREEZE_FIXED_JS = """
() => {
    const fixedEls = [], stickyEls = [], bgEls = [];
    for (const el of document.querySelectorAll('*')) {
        const cs = getComputedStyle(el);
        if (cs.position === 'fixed') fixedEls.push(el);
        else if (cs.position === 'sticky') stickyEls.push(el);
        if (cs.backgroundAttachment.indexOf('fixed') !== -1) bgEls.push(el);
    }
    for (const el of fixedEls) {
        el.style.setProperty('position', 'absolute', 'important');
    }
    for (const el of stickyEls) {
        el.style.setProperty('position', 'relative', 'important');
        for (const side of ['top', 'right', 'bottom', 'left']) {
            el.style.setProperty(side, 'auto', 'important');
        }
    }
    for (const el of bgEls) {
        el.style.setProperty('background-attachment', 'scroll', 'important');
    }
    return {fixed: fixedEls.length, sticky: stickyEls.length, background: bgEls.length};
}
"""


# --------------------------------------------------------------------------- #
# STEP 4 — STRUTTURE DATI ED ECCEZIONI DI ACQUISIZIONE
# --------------------------------------------------------------------------- #
# Playwright non solleva eccezioni per risposte 4xx/5xx: `goto` restituisce la
# risposta. Per trattarle come errori classificabili (e decidere se ritentare)
# si usa un'eccezione dedicata sollevata esplicitamente in `capture_screenshot`.
class HttpStatusError(Exception):
    """Risposta HTTP con codice >= 400 (Playwright non la considera un errore)."""

    def __init__(self, status: int, url: str):
        super().__init__(f"HTTP {status} su {url}")
        self.status = status


# Contenitore mutabile dei metadati di una cattura: viene popolato lungo tutta
# la pipeline (stato cookie, sblocco, elementi rivelati, metodo, note) e alla
# fine travasato nel report CSV. `notes` è la traccia testuale delle deviazioni
# dal caso nominale (utile per l'audit del singolo ateneo).
@dataclass
class CaptureResult:
    """Esito di una singola acquisizione riuscita."""
    final_url: str = ""
    method: str = ""
    truncated: bool = False
    page_height: int = 0
    cookie_status: str = ""
    bot_challenge: bool = False
    layout_unlocked: str = "NO"
    revealed: int = 0
    image_size: str = ""
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# STEP 5 — FUNZIONI DI UTILITÀ, CLASSIFICAZIONE ERRORI E ANTI-DETECTION
# --------------------------------------------------------------------------- #
def normalize_name(name: str) -> str:
    """Slug sicuro per il filesystem (es. 'Università di Milano - Statale'
    -> 'universita_di_milano_statale').

    NFKD scompone le lettere accentate in base + segno diacritico; la codifica
    ASCII con `ignore` scarta i diacritici. Eventuali collisioni di slug tra
    atenei diversi sono evitate dal prefisso numerico del nome file.
    """
    decomposed = unicodedata.normalize("NFKD", str(name))
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_only.lower()).strip("_")
    return slug or "senza_nome"


def ensure_url_scheme(url: str) -> str:
    """Aggiunge 'https://' se lo schema è assente."""
    url = str(url).strip()
    if not re.match(r"^https?://", url, flags=re.IGNORECASE):
        url = "https://" + url
    return url


def flip_scheme(url: str) -> str:
    """Inverte lo schema dell'URL: http:// <-> https://."""
    if url.lower().startswith("https://"):
        return "http://" + url[len("https://"):]
    if url.lower().startswith("http://"):
        return "https://" + url[len("http://"):]
    return url


def short_error(exc: Exception, max_len: int = 300) -> str:
    """Messaggio d'errore compatto, su una sola riga."""
    message = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {message}"[:max_len]


def classify_error(exc: Exception) -> str:
    """Riduce un'eccezione a un codice sintetico (TIMEOUT, ERR_*, HTTP_xxx...)."""
    if isinstance(exc, PlaywrightTimeoutError):
        return "TIMEOUT"
    if isinstance(exc, HttpStatusError):
        return f"HTTP_{exc.status}"
    match = NET_ERROR_REGEX.search(str(exc))
    if match:
        return match.group(1)
    return type(exc).__name__


def is_retryable(code: str) -> bool:
    """Gli errori HTTP 4xx (tranne 429) sono definitivi: ritentare è inutile.

    Un 404/403 non cambia dopo 8 s; il 429 (Too Many Requests) è invece
    transitorio per definizione. Gli errori 5xx e di rete restano ritentabili.
    Limite: un 403 emesso da un sistema anti-bot è trattato come definitivo, e
    l'ateneo risulta FAILED invece che "anti-bot rilevato".
    """
    return not (code.startswith("HTTP_4") and code != "HTTP_429")


def should_fallback_scheme(code: str) -> bool:
    """True se conviene provare lo schema opposto dopo questo errore."""
    if code in SCHEME_FALLBACK_CODES:
        return True
    if FALLBACK_ON_SSL_ERRORS and code.startswith(("ERR_SSL", "ERR_CERT")):
        return True
    return False


def launch_browser(playwright):
    """Avvia Chromium con gli argomenti anti-detection.

    Headless = nessuna finestra; si può usare Google Chrome di sistema con
    BROWSER_CHANNEL="chrome". Cambiare browser/versione può modificare il
    rendering: la versione di Chromium usata va registrata nel metodo della tesi.
    """
    options = {"headless": True, "args": BROWSER_ARGS}
    if BROWSER_CHANNEL:
        options["channel"] = BROWSER_CHANNEL
    return playwright.chromium.launch(**options)


def build_user_agent(browser) -> str:
    """User-Agent di un Chrome reale (Windows), coerente con la versione del
    browser effettivamente in esecuzione: una versione incoerente con gli header
    `Sec-CH-UA` sarebbe essa stessa un indizio di automazione."""
    if USER_AGENT_OVERRIDE:
        return USER_AGENT_OVERRIDE
    major = browser.version.split(".")[0]
    return (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


def detect_bot_challenge(page) -> bool:
    """True se la pagina sembra una sfida anti-bot/captcha (euristica).

    Il test cerca i marcatori in URL e titolo, e nel testo visibile solo se
    la pagina contiene meno di 1.500 caratteri (le pagine di sfida sono quasi
    vuote; limitare il controllo evita falsi positivi su pagine ricche di testo
    che citano "captcha" in un modulo). Errori di valutazione -> False.
    Limiti: non riconosce sfide di vendor non elencati né sfide caricate dopo
    la rilevazione; è un indicatore di allerta, non una prova.
    """
    try:
        info = page.evaluate(
            """() => {
                const t = document.body ? document.body.innerText : '';
                return {len: t.length, head: t.slice(0, 1500)};
            }"""
        )
        haystack = f"{page.url} {page.title()}"
        if info["len"] < 1500:  # le pagine di sfida hanno pochissimo testo
            haystack += " " + info["head"]
        haystack = haystack.lower()
        return any(marker in haystack for marker in BOT_CHALLENGE_MARKERS)
    except PlaywrightError:
        return False


# --------------------------------------------------------------------------- #
# STEP 6 — CHIUSURA EURISTICA DEI BANNER COOKIE
# --------------------------------------------------------------------------- #
def _click_first_visible(locator, timeout_ms: int = 2_000) -> bool:
    """Clicca il primo elemento visibile del locator (max 5 candidati).
    Restituisce True se un click è andato a buon fine; non solleva mai eccezioni.

    Il limite di 5 candidati contiene il costo quando un selettore generico
    corrisponde a molti nodi; il timeout di 2 s per click evita blocchi su
    elementi intercettati da overlay.
    """
    try:
        for i in range(min(locator.count(), 5)):
            item = locator.nth(i)
            if item.is_visible():
                item.click(timeout=timeout_ms)
                return True
    except PlaywrightError:
        pass
    return False


def dismiss_cookie_banner(page) -> str:
    """Tenta di chiudere/accettare il banner cookie. Non blocca mai l'esecuzione.

    Strategia, in ordine di affidabilità (per ogni frame della pagina):
      1. selettori noti dei principali CMP (OneTrust, Cookiebot, iubenda, ...);
      2. pulsanti con testo di accettazione dentro contenitori 'cookie/consent/
         gdpr/dialog' (qui sono ammessi anche "OK" e "Chiudi");
      3. pulsanti/link con testo di accettazione esplicito in qualunque punto.

    Restituisce una stringa descrittiva per il report ('CLICKED ...', 'NOT_FOUND',
    'ERROR ...').

    Ragionamento e limiti: si cerca per frame perché molti CMP vivono in iframe;
    si ritorna al primo click riuscito (un solo banner per pagina). L'attesa
    iniziale (COOKIE_WAIT_MS) precede la ricerca, quindi un banner che compare
    dopo 1,5 s può non essere visto. NOT_FOUND è ambiguo (assenza di banner
    oppure banner non riconosciuto). L'eccezione generica è intenzionale: un
    errore nella gestione del banner non deve mai far perdere l'acquisizione.
    """
    try:
        page.wait_for_timeout(COOKIE_WAIT_MS)  # attesa dei banner a comparsa ritardata

        for frame in page.frames[:COOKIE_MAX_FRAMES]:
            # 1) Selettori noti
            for selector in COOKIE_KNOWN_SELECTORS:
                if _click_first_visible(frame.locator(selector)):
                    page.wait_for_timeout(COOKIE_POST_CLICK_MS)
                    return f"CLICKED selector={selector}"

            # 2) Testi di accettazione dentro contenitori sospetti
            for container in COOKIE_CONTAINER_SELECTORS:
                candidates = (
                    frame.locator(container)
                    .locator(COOKIE_CLICKABLE)
                    .filter(has_text=COOKIE_LENIENT_REGEX)
                )
                if _click_first_visible(candidates):
                    page.wait_for_timeout(COOKIE_POST_CLICK_MS)
                    return f"CLICKED container={container}"

            # 3) Testi di accettazione espliciti, ovunque
            for role in ("button", "link"):
                if _click_first_visible(frame.get_by_role(role, name=COOKIE_STRICT_REGEX)):
                    page.wait_for_timeout(COOKIE_POST_CLICK_MS)
                    return f"CLICKED role={role}"

        return "NOT_FOUND"
    except Exception as exc:  # il banner non deve mai far fallire l'acquisizione
        return f"ERROR {short_error(exc, 80)}"


# --------------------------------------------------------------------------- #
# STEP 7 — STABILIZZAZIONE, SCORRIMENTO, IMMAGINI, SBLOCCO LAYOUT E CATTURA
# --------------------------------------------------------------------------- #
def wait_for_dom_stable(page) -> None:
    """Attende il load completo della pagina e concede una pausa di cortesia.

    L'attesa dell'evento "load" è protetta da try/except (best effort): se scade
    o la pagina sta navigando, si prosegue comunque. La pausa successiva lascia
    stabilizzare il DOM prima dello scroll, evitando race condition con script
    che modificano la pagina o con redirect JavaScript tardivi.
    """
    try:
        page.wait_for_load_state("load", timeout=LOAD_STATE_TIMEOUT_MS)
    except PlaywrightError:  # include PlaywrightTimeoutError
        pass
    page.wait_for_timeout(DOM_STABILIZE_PAUSE_MS)


def scroll_to_bottom(page) -> None:
    """Scorre la pagina per attivare il lazy loading, poi torna in cima.

    L'altezza è rimisurata a ogni passo (la pagina può crescere durante lo
    scroll, es. contenuti caricati dinamicamente). Il ritorno in cima prima
    dello scatto riporta header/sezioni sticky nella posizione iniziale.
    """
    page.evaluate(
        """
        async ({step, pause, maxSteps}) => {
            const sleep = (ms) => new Promise(r => setTimeout(r, ms));
            let y = 0;
            for (let i = 0; i < maxSteps; i++) {
                const height = Math.max(
                    document.body ? document.body.scrollHeight : 0,
                    document.documentElement.scrollHeight
                );
                if (y >= height) break;
                y += step;
                window.scrollTo(0, y);
                await sleep(pause);
            }
            window.scrollTo(0, 0);
        }
        """,
        {"step": SCROLL_STEP_PX, "pause": SCROLL_PAUSE_MS, "maxSteps": SCROLL_MAX_STEPS},
    )


def wait_for_images(page, result: CaptureResult) -> None:
    """Attende (max IMAGES_WAIT_TIMEOUT_MS) che tutte le <img> renderizzate
    abbiano `complete === true`. Non solleva mai eccezioni: se alcune immagini
    restano incomplete, lo annota e prosegue."""
    try:
        info = page.evaluate(WAIT_IMAGES_JS, {"timeoutMs": IMAGES_WAIT_TIMEOUT_MS})
        if info["pending"] > 0:
            result.notes.append(
                f"{info['pending']}/{info['total']} immagini non completate dopo "
                f"{IMAGES_WAIT_TIMEOUT_MS // 1000}s"
            )
    except PlaywrightError as exc:
        result.notes.append(f"Attesa immagini fallita ({short_error(exc, 100)})")


def safe_scroll_to_bottom(page, result: CaptureResult) -> None:
    """Scroll protetto, seguito dall'attesa del completamento delle immagini.

    Al primo errore di scroll (es. 'Execution context was destroyed' per una
    navigazione in corso) riattende la stabilità e riprova una volta; se fallisce
    ancora si prosegue senza far fallire l'acquisizione. Una volta tornati in cima
    si attende che le <img> siano complete (wait_for_images)."""
    for attempt in (1, 2):
        try:
            scroll_to_bottom(page)
            wait_for_images(page, result)
            return
        except PlaywrightError as exc:
            result.notes.append(f"Scroll fallito (tentativo {attempt}): {short_error(exc, 100)}")
            if attempt == 1:
                wait_for_dom_stable(page)


def measure_scroll_height(page) -> int:
    """Altezza di scorrimento del documento (stessa formula di UNLOCK_LAYOUT_JS,
    per confrontare in modo coerente l'altezza prima e dopo lo sblocco)."""
    return int(page.evaluate(
        """() => Math.max(
            document.body ? document.body.scrollHeight : 0,
            document.documentElement ? document.documentElement.scrollHeight : 0
        )"""
    ))


def reveal_hidden_elements(page, result: CaptureResult) -> None:
    """Forza la comparsa degli elementi nascosti da animazioni scroll-reveal
    (AOS, WOW.js, IntersectionObserver...): opacity 1, visibility visible e
    transform none (!important). Va eseguita DOPO l'ultimo scroll, perché alcune
    librerie (es. AOS con once:false) rinascondono gli elementi quando si risale
    in cima. Esclude menu, modali, tooltip, caroselli ed elementi display:none
    (vedi REVEAL_JS). Non solleva mai eccezioni.

    Minaccia alla validità: il numero di elementi forzati (`Elementi_Rivelati`)
    indica quanto il rendering finale si discosti dal primo caricamento; pagine
    con valori alti andrebbero trattate come sottocampione distinto.
    """
    try:
        info = page.evaluate(REVEAL_JS)
    except PlaywrightError as exc:
        result.notes.append(f"Forzatura scroll-reveal fallita ({short_error(exc, 100)})")
        return

    revealed = info["explicit"] + info["generic"]
    result.revealed += revealed
    if revealed > 0:
        result.notes.append(
            f"Scroll-reveal: forzati {revealed} elementi "
            f"({info['explicit']} con selettori di animazione, "
            f"{info['generic']} con opacity 0)"
        )


def apply_layout_unlock(page, result: CaptureResult) -> bool:
    """Sblocca temporaneamente i layout bloccati a schermata singola (100vh),
    comprese le slide impilate con position fixed/absolute e transform.

    Esegue UNLOCK_LAYOUT_JS, che interviene SOLO se l'altezza del documento è
    <= viewport * UNLOCK_MAX_DOC_HEIGHT_RATIO (pagina davvero bloccata alla
    viewport; sulle pagine più alte non tocca nulla). In quel caso sblocca
    <html>/<body> e i contenitori principali (vedi UNLOCK_LAYOUT_JS).

    Dopo lo sblocco: attesa di UNLOCK_SETTLE_MS, nuovo scroll
    (`safe_scroll_to_bottom`, per attivare le immagini lazy) e
    `reveal_hidden_elements` prima dello scatto. `Layout_Sbloccato` è YES solo se
    l'altezza è effettivamente aumentata.

    Restituisce True se lo sblocco è stato applicato (e quindi lo scroll e la
    forzatura scroll-reveal sono già stati eseguiti). Non solleva mai eccezioni.

    Ragionamento: le pressioni di PageDown precedono lo sblocco perché molte
    pagine a schermata singola (full-page scroll) caricano o animano le sezioni
    solo in risposta alla navigazione da tastiera/rotella; "Home" riporta la
    vista in cima. Il numero (6) è empirico. Il valore restituito True non
    implica che l'altezza sia aumentata: `Layout_Sbloccato` è YES solo se
    `after > before`; negli altri casi resta una nota esplicativa.
    Limite: l'intervento modifica in modo permanente (per quel contesto) il
    DOM della pagina; l'immagine rappresenta quindi un layout "espanso" e non
    quello nativo.
    """
    try:

        # Se la pagina è bloccata a schermata singola (es. Salerno), simula 6 pressioni
    # di PageDown per attivare tutte le slide/sezioni dinamiche, incluso il footer
        if measure_scroll_height(page) <= VIEWPORT["height"] * UNLOCK_MAX_DOC_HEIGHT_RATIO:
            for _ in range(6):
                page.keyboard.press("PageDown")
                page.wait_for_timeout(400)
            page.keyboard.press("Home")
            page.wait_for_timeout(500)

        info = page.evaluate(UNLOCK_LAYOUT_JS, {
            "maxDocRatio": UNLOCK_MAX_DOC_HEIGHT_RATIO,
            "minOverflowPx": UNLOCK_MIN_OVERFLOW_PX,
            "minHeightFraction": UNLOCK_MIN_FULLHEIGHT_FRACTION,
            "minLargeWidth": UNLOCK_LARGE_MIN_WIDTH_PX,
            "minLargeHeight": UNLOCK_LARGE_MIN_HEIGHT_PX,
        })
    except PlaywrightError as exc:
        result.notes.append(f"Sblocco layout fallito ({short_error(exc, 100)})")
        return False

    if info["changed"] == 0:
        return False

    try:
        page.wait_for_timeout(UNLOCK_SETTLE_MS)       # assestamento del nuovo layout
        safe_scroll_to_bottom(page, result)           # lazy loading sulla pagina espansa
        if REVEAL_HIDDEN_ELEMENTS:
            reveal_hidden_elements(page, result)      # AOS & co. dopo l'ultimo scroll
        after = measure_scroll_height(page)
    except PlaywrightError as exc:
        result.notes.append(f"Post-sblocco layout fallito ({short_error(exc, 100)})")
        return True

    if after > info["before"]:
        result.layout_unlocked = (
            f"YES ({info['before']}->{after}px, {info['heavy']} contenitori, "
            f"{info['light']} elementi)"
        )
    else:
        result.notes.append(
            f"Sblocco layout applicato senza variazione di altezza "
            f"({info['before']}px, {info['heavy']} contenitori, {info['light']} elementi)"
        )
    return True


def clamp_horizontal_overflow(page, result: CaptureResult) -> None:
    """Imposta su <html> e <body> width/max-width 1920px, overflow-x e
    margin: 0 auto (!important). Se la pagina sbordava, annota l'ampiezza
    originale. Non solleva mai eccezioni.

    Eseguita dopo sblocco e scroll-reveal e prima della pausa finale, così il
    layout si assesta con la larghezza definitiva prima dello scatto.
    """
    try:
        info = page.evaluate(CLAMP_X_JS, {
            "maxWidth": MAX_WIDTH_PX,
            "bodyOverflowX": BODY_OVERFLOW_X,
        })
        if info["scrollWidth"] > MAX_WIDTH_PX:
            result.notes.append(
                f"Overflow orizzontale: scrollWidth {info['scrollWidth']}px "
                f"limitato a {MAX_WIDTH_PX}px"
            )
    except PlaywrightError as exc:
        result.notes.append(f"Limitazione larghezza fallita ({short_error(exc, 100)})")


def measure_page_height(page) -> int:
    """Altezza totale del documento in pixel CSS (stessa formula usata da
    Playwright per le pagine intere)."""
    return int(page.evaluate(
        """() => {
            const b = document.body, h = document.documentElement;
            return Math.max(
                b ? b.scrollHeight : 0, b ? b.offsetHeight : 0,
                h ? h.scrollHeight : 0, h ? h.offsetHeight : 0,
                h ? h.clientHeight : 0
            );
        }"""
    ))


def capture_tiled(page, output_path: Path, result: CaptureResult) -> None:
    """Cattura la pagina a tasselli verticali e li ricompone con Pillow.

    Prima dei tasselli neutralizza gli elementi fixed/sticky (FREEZE_FIXED_JS),
    altrimenti verrebbero ripetuti in ogni tassello ("effetto mosaico"), e
    rimisura l'altezza della pagina, che può essere cambiata.

    Ogni tassello è uno screenshot con `full_page=True` e `clip` (coordinate
    relative al documento), di larghezza MAX_WIDTH_PX (mai superiore a 1920 px) e
    altezza <= TILE_HEIGHT_PX, quindi ben al di sotto del limite di Chromium.
    Aggiorna `result.page_height` e `result.truncated` (True se l'immagine è stata
    troncata a MAX_STITCH_HEIGHT_PX).

    Ragionamento: la tela RGB è pre-allocata (bianca) e i tasselli sono incollati
    e rilasciati uno alla volta, così la RAM di picco resta limitata
    (~tela + un tassello) invece di crescere con il numero di tasselli.
    Limiti: i tasselli sono scattati in momenti diversi, quindi contenuti
    dinamici (carosello, video) possono risultare incoerenti tra tasselli
    adiacenti e produrre "giunture" visibili; la conversione in RGB scarta
    l'eventuale canale alfa (sfondi trasparenti diventano il bianco della tela);
    se l'altezza supera il tetto l'immagine è troncata e marcata.
    """
    # 1) Neutralizzazione di fixed/sticky (non fatale se fallisce)
    try:
        counts = page.evaluate(FREEZE_FIXED_JS)
        result.notes.append(
            "TILED: neutralizzati "
            f"{counts['fixed']} fixed, {counts['sticky']} sticky, "
            f"{counts['background']} sfondi fixed"
        )
        page.wait_for_timeout(FREEZE_SETTLE_MS)  # lascia assestare il layout
    except PlaywrightError as exc:
        result.notes.append(f"TILED: neutralizzazione fixed/sticky fallita ({short_error(exc, 100)})")

    # 2) Il layout può essere cambiato: rimisura l'altezza
    result.page_height = measure_page_height(page)
    page_height = result.page_height

    # 3) Cattura dei tasselli e ricomposizione
    width = MAX_WIDTH_PX
    total_height = min(page_height, MAX_STITCH_HEIGHT_PX)
    result.truncated = page_height > MAX_STITCH_HEIGHT_PX

    canvas = Image.new("RGB", (width, total_height), "white")
    for y in range(0, total_height, TILE_HEIGHT_PX):
        tile_height = min(TILE_HEIGHT_PX, total_height - y)
        png_bytes = page.screenshot(
            full_page=True,
            clip={"x": 0, "y": y, "width": width, "height": tile_height},
            animations="disabled",
        )
        with Image.open(io.BytesIO(png_bytes)) as tile:
            canvas.paste(tile.convert("RGB"), (0, y))
    canvas.save(output_path, format="PNG")
    canvas.close()


def take_robust_screenshot(page, output_path: Path, result: CaptureResult) -> None:
    """Screenshot a pagina intera con cascata di strategie di ripiego.

    Se `full_page=True` solleva un errore di protocollo legato allo screenshot
    (es. 'Protocol error (Page.captureScreenshot): Unable to capture screenshot'),
    l'errore viene intercettato qui e si passa a TILED e poi a CAPPED_VIEWPORT.
    Gli errori non attinenti allo screenshot (es. pagina chiusa) vengono rilanciati.
    In tutti i livelli la larghezza non supera mai MAX_WIDTH_PX.

    Ragionamento: la cascata privilegia la fedeltà (un solo scatto) e degrada
    verso metodi più invasivi. Il livello 3 ridimensiona la viewport (fino a
    16.000 px di altezza): ciò ricalcola le unità `vh` e può dilatare le sezioni
    "100vh", quindi l'immagine può differire sensibilmente dal rendering
    nativo; per questo `Metodo_Screenshot` va sempre riportato e le pagine
    CAPPED_VIEWPORT considerate a parte nell'analisi.
    """
    result.page_height = measure_page_height(page)

    # Livello 1: pagina intera con clip di larghezza <= 1920 px
    # (fixed/sticky restano intatti)
    try:
        page.screenshot(
            path=str(output_path),
            full_page=True,
            clip={"x": 0, "y": 0, "width": MAX_WIDTH_PX,
                  "height": max(result.page_height, 1)},
            animations="disabled",
        )
        result.method = "FULL_PAGE"
        return
    except PlaywrightError as exc:
        if not SCREENSHOT_ERROR_REGEX.search(str(exc)):
            raise
        result.notes.append(f"FULL_PAGE fallito ({short_error(exc, 120)})")

    # Livello 2: tasselli ricomposti, con fixed/sticky neutralizzati
    try:
        capture_tiled(page, output_path, result)
        result.method = "TILED"
        return
    except (PlaywrightError, OSError, MemoryError, ValueError) as exc:
        result.notes.append(f"TILED fallito ({short_error(exc, 120)})")

    # Livello 3: viewport estesa fino all'altezza massima consentita
    capped_height = max(VIEWPORT["height"], min(result.page_height, MAX_VIEWPORT_HEIGHT_PX))
    page.set_viewport_size({"width": VIEWPORT["width"], "height": capped_height})
    page.wait_for_timeout(1_000)  # lascia assestare il layout dopo il resize
    page.screenshot(path=str(output_path), full_page=False, animations="disabled")
    result.method = "CAPPED_VIEWPORT"
    result.truncated = result.page_height > capped_height


def finalize_image(output_path: Path, result: CaptureResult) -> None:
    """Controllo post-scatto con Pillow: se il PNG è più largo di MAX_WIDTH_PX lo
    ritaglia a (0, 0, MAX_WIDTH_PX, altezza) mantenendo l'intera altezza, quindi
    registra le dimensioni finali. Non solleva mai eccezioni.

    Il ritaglio è una rete di sicurezza: in condizioni normali la larghezza è
    già 1920 px per effetto di CLAMP_X_JS e del `clip`. Il ritaglio mantiene
    il bordo sinistro (0,0): il contenuto eccedente a destra è perso (annotato).
    """
    try:
        cropped = None
        with Image.open(output_path) as img:
            width, height = img.size
            if width > MAX_WIDTH_PX:
                cropped = img.crop((0, 0, MAX_WIDTH_PX, height))
        if cropped is not None:
            cropped.save(output_path, format="PNG")
            cropped.close()
            result.notes.append(f"Immagine ritagliata da {width}px a {MAX_WIDTH_PX}px")
            width = MAX_WIDTH_PX
        result.image_size = f"{width}x{height}"
    except (OSError, ValueError) as exc:
        result.notes.append(f"Controllo larghezza immagine fallito ({short_error(exc, 100)})")


# --------------------------------------------------------------------------- #
# STEP 8 — ACQUISIZIONE DI UNA SINGOLA PAGINA CON CONTESTO ISOLATO E RETRY
# --------------------------------------------------------------------------- #
def capture_screenshot(browser, url: str, output_path: Path) -> CaptureResult:
    """Un tentativo di acquisizione su un URL. Solleva eccezioni in caso di errore
    (gestite da acquire_with_retries).

    Ragionamento: `wait_until="domcontentloaded"` rende la navigazione rapida e
    deterministica; la quiete di rete è poi attesa in best effort (vedi STEP 1).
    Lo script anti-detection è registrato prima del `goto` perché viene eseguito
    a ogni caricamento di documento. La rilevazione anti-bot non cambia
    l'esito: l'immagine viene comunque prodotta e marcata, lasciando la
    decisione di esclusione all'analisi. Il `finally` chiude sempre il contesto
    (nessuna perdita di risorse tra tentativi).
    """
    result = CaptureResult()
    # Nuovo contesto per ogni tentativo: niente contaminazioni di cookie/cache
    context = browser.new_context(
        viewport=VIEWPORT,
        ignore_https_errors=IGNORE_HTTPS_ERRORS,
        user_agent=build_user_agent(browser),
        locale="it-IT",
        timezone_id="Europe/Rome",  # coerente con locale e provenienza dei siti
    )
    try:
        page = context.new_page()
        # Va registrato PRIMA della navigazione: viene eseguito a ogni caricamento
        page.add_init_script(ANTI_DETECTION_SCRIPT)
        page.set_default_timeout(NAVIGATION_TIMEOUT_MS)

        response = page.goto(url, wait_until="domcontentloaded",
                             timeout=NAVIGATION_TIMEOUT_MS)
        if response is not None and response.status >= 400:
            raise HttpStatusError(response.status, response.url)

        try:  # quiete di rete: best effort
            page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            pass

        result.cookie_status = dismiss_cookie_banner(page)

        # Stabilizzazione prima dello scroll: load completo + pausa di cortesia
        wait_for_dom_stable(page)
        # Scroll lento (lazy loading) + attesa del completamento delle immagini
        safe_scroll_to_bottom(page, result)

        # Segnalazione di eventuali pagine anti-bot (non cambia l'esito)
        result.bot_challenge = detect_bot_challenge(page)
        if result.bot_challenge:
            print("    [AVVISO] La pagina sembra una sfida anti-bot/captcha")
            result.notes.append("Possibile pagina anti-bot/captcha")

        # Sblocco dei layout bloccati a schermata singola (solo se doc <= viewport * 1.15).
        # Se applicato, include già nuovo scroll e forzatura scroll-reveal.
        unlocked = False
        if UNLOCK_FULLSCREEN_LAYOUT:
            unlocked = apply_layout_unlock(page, result)

        # Forzatura degli elementi scroll-reveal: DOPO l'ultimo scroll
        # (se lo sblocco è scattato, è già stata eseguita al suo interno)
        if REVEAL_HIDDEN_ELEMENTS and not unlocked:
            reveal_hidden_elements(page, result)

        # Larghezza esatta a 1920 px su <html> e <body>
        clamp_horizontal_overflow(page, result)

        # Pausa finale: assestamento di layout, font e immagini tardive prima dello scatto
        page.wait_for_timeout(FINAL_PAUSE_MS)

        result.final_url = page.url
        take_robust_screenshot(page, output_path, result)
        finalize_image(output_path, result)  # ritaglio di sicurezza a 1920 px
        return result
    finally:
        context.close()


def acquire_with_retries(browser, raw_url: str, output_path: Path) -> dict:
    """Acquisizione con retry e fallback di schema.

    Per ogni URL si effettuano fino a MAX_ATTEMPTS tentativi. Se tutti falliscono
    con un errore 'da connessione' (timeout, connessione rifiutata, ...) e non è
    ancora stato provato, si ripete l'intero ciclo con lo schema opposto.

    Ragionamento: il fallback di schema si prova una sola volta (`fallback_used`)
    per evitare cicli http<->https; ogni errore è classificato in un codice
    sintetico (`classify_error`) che guida sia il retry sia il fallback. Il
    totale dei tentativi (`attempts`) e il log completo finiscono nel report, per
    ricostruire a posteriori la storia di ogni acquisizione. L'`except Exception`
    è deliberatamente ampio: nessun singolo ateneo deve interrompere il batch.
    """
    url = ensure_url_scheme(raw_url)
    attempts = 0
    fallback_used = False
    log: list[str] = []
    last_error = ""

    while True:
        code = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            attempts += 1
            try:
                result = capture_screenshot(browser, url, output_path)
                log.append(f"[{url}] tentativo {attempt}: OK ({result.method})")
                log.extend(result.notes)
                return {"ok": True, "result": result, "attempts": attempts,
                        "fallback": fallback_used, "log": log, "error": ""}
            except Exception as exc:  # noqa: BLE001 - nessun errore deve fermare la pipeline
                code = classify_error(exc)
                last_error = f"{code} - {short_error(exc, 200)}"
                log.append(f"[{url}] tentativo {attempt}: {last_error}")
                print(f"    [AVVISO] tentativo {attempt}/{MAX_ATTEMPTS} fallito su {url}: {code}")
                if not is_retryable(code):
                    break
                if attempt < MAX_ATTEMPTS:
                    time.sleep(RETRY_SLEEP_S)

        if not fallback_used and should_fallback_scheme(code):
            new_url = flip_scheme(url)
            print(f"    [FALLBACK] {url} -> {new_url}")
            log.append(f"FALLBACK schema: {url} -> {new_url}")
            url, fallback_used = new_url, True
            continue
        break

    return {"ok": False, "result": None, "attempts": attempts,
            "fallback": fallback_used, "log": log, "error": last_error}


# --------------------------------------------------------------------------- #
# STEP 9 — PIPELINE PRINCIPALE E GENERAZIONE DEL REPORT CSV
# --------------------------------------------------------------------------- #
def main() -> int:
    """Esegue la cattura su tutti gli atenei del CSV e scrive il report.

    Ragionamento: l'elaborazione è sequenziale (un solo browser, un sito alla
    volta) per ridurre il carico sui server istituzionali e rendere i tempi e
    gli errori riproducibili; il browser è riavviato se termina in modo
    anomalo. Il file di un'acquisizione fallita viene rimosso per non lasciare
    immagini parziali o obsolete, che i moduli successivi potrebbero scambiare
    per valide. Il riepilogo a console elenca esplicitamente i casi da
    verificare a mano (falliti, sbloccati, anti-bot, larghezza != 1920 px),
    pensato come checklist di controllo qualità prima di passare al Modulo 3.
    Codici di ritorno: 0 = completato, 1 = file/colonne di input assenti.
    """
    if not INPUT_CSV.exists():
        print(f"[ERRORE] File non trovato: {INPUT_CSV.resolve()}", file=sys.stderr)
        return 1

    df = pd.read_csv(INPUT_CSV, sep=CSV_SEPARATOR, dtype=str,
                     encoding="utf-8-sig").fillna("")
    missing = {"Nome", "Sito_Web"} - set(df.columns)
    if missing:
        print(f"[ERRORE] Colonne mancanti nel CSV: {sorted(missing)}", file=sys.stderr)
        return 1

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    total = len(df)
    width = max(2, len(str(total)))  # numerazione: 01, 02, ..., 61
    records: list[dict] = []

    print(f"Avvio acquisizione di {total} siti - {datetime.now():%Y-%m-%d %H:%M:%S}\n")

    with sync_playwright() as playwright:
        browser = launch_browser(playwright)
        try:
            for idx, row in df.iterrows():
                # Ripristina il browser se è terminato in modo anomalo
                if not browser.is_connected():
                    print("    [AVVISO] Browser non connesso: riavvio di Chromium")
                    browser = launch_browser(playwright)

                number = str(idx + 1).zfill(width)

                name = row["Nome"].strip()
                raw_url = row["Sito_Web"].strip()
                filename = f"{number}_{normalize_name(name)}.png"
                output_path = OUTPUT_DIR / filename

                print(f"[{number}/{total}] {name} -> {raw_url}")

                record = {
                    "Numero": number,
                    "Nome": name,
                    "Sito_Web": raw_url,
                    "URL_Finale": "",
                    "File": filename,
                    "Esito": "FAILED",
                    "Tentativi": 0,
                    "Fallback_Schema": "NO",
                    "Metodo_Screenshot": "",
                    "Screenshot_Troncato": "",
                    "Altezza_Pagina_px": "",
                    "Dimensioni_Immagine": "",
                    "Layout_Sbloccato": "",
                    "Elementi_Rivelati": "",
                    "Anti_Bot_Rilevato": "",
                    "Cookie_Banner": "",
                    "Messaggio_Errore": "",
                    "Dettaglio_Tentativi": "",
                    "Timestamp": "",
                }

                if not raw_url:
                    record["Messaggio_Errore"] = "URL mancante nel CSV"
                    print("    [AVVISO] URL mancante nel CSV")
                else:
                    try:
                        outcome = acquire_with_retries(browser, raw_url, output_path)
                    except Exception as exc:  # rete di sicurezza finale
                        outcome = {"ok": False, "result": None, "attempts": 0,
                                   "fallback": False, "log": [],
                                   "error": short_error(exc)}
                        print(f"    [AVVISO] Errore imprevisto: {short_error(exc, 120)}")

                    record["Tentativi"] = outcome["attempts"]
                    record["Fallback_Schema"] = "YES" if outcome["fallback"] else "NO"
                    record["Dettaglio_Tentativi"] = " | ".join(outcome["log"])

                    if outcome["ok"]:
                        res: CaptureResult = outcome["result"]
                        record.update({
                            "Esito": "SUCCESS",
                            "URL_Finale": res.final_url,
                            "Metodo_Screenshot": res.method,
                            "Screenshot_Troncato": "YES" if res.truncated else "NO",
                            "Altezza_Pagina_px": res.page_height,
                            "Dimensioni_Immagine": res.image_size,
                            "Layout_Sbloccato": res.layout_unlocked,
                            "Elementi_Rivelati": res.revealed,
                            "Anti_Bot_Rilevato": "YES" if res.bot_challenge else "NO",
                            "Cookie_Banner": res.cookie_status,
                        })
                        print(f"    OK  [{res.method}] {res.image_size} salvato: {output_path} "
                              f"(cookie: {res.cookie_status}; layout sbloccato: "
                              f"{res.layout_unlocked}; elementi rivelati: {res.revealed})")
                    else:
                        record["Messaggio_Errore"] = outcome["error"]
                        print(f"    [FALLITO] {name}: {outcome['error'][:120]}")
                        if output_path.exists():  # evita file parziali ambigui
                            output_path.unlink(missing_ok=True)

                record["Timestamp"] = datetime.now().isoformat(timespec="seconds")
                records.append(record)
        finally:
            try:
                browser.close()
            except PlaywrightError:
                pass

    # --- Report finale ---------------------------------------------------- #
    report = pd.DataFrame(records)
    report.to_csv(REPORT_CSV, sep=CSV_SEPARATOR, index=False, encoding="utf-8-sig")

    ok = int((report["Esito"] == "SUCCESS").sum())
    revealed_pages = int(pd.to_numeric(report["Elementi_Rivelati"], errors="coerce")
                         .fillna(0).gt(0).sum())
    not_1920 = report[(report["Esito"] == "SUCCESS") &
                      (~report["Dimensioni_Immagine"].astype(str).str.startswith(f"{MAX_WIDTH_PX}x"))]
    unlocked_report = report[report["Layout_Sbloccato"].astype(str).str.startswith("YES")]
    print("\n" + "=" * 70)
    print(f"Completato: {ok}/{total} screenshot acquisiti, {total - ok} falliti.")
    print(f"  - recuperati con fallback di schema : "
          f"{int(((report['Esito'] == 'SUCCESS') & (report['Fallback_Schema'] == 'YES')).sum())}")
    print(f"  - acquisiti con TILED               : "
          f"{int((report['Metodo_Screenshot'] == 'TILED').sum())}")
    print(f"  - acquisiti con CAPPED_VIEWPORT     : "
          f"{int((report['Metodo_Screenshot'] == 'CAPPED_VIEWPORT').sum())}")
    print(f"  - screenshot troncati               : "
          f"{int((report['Screenshot_Troncato'] == 'YES').sum())}")
    print(f"  - layout fullscreen sbloccati       : {len(unlocked_report)}")
    print(f"  - pagine con elementi scroll-reveal : {revealed_pages}")
    print(f"  - immagini con larghezza != {MAX_WIDTH_PX}px : {len(not_1920)}")
    print(f"  - possibili sfide anti-bot          : "
          f"{int((report['Anti_Bot_Rilevato'] == 'YES').sum())}")
    failed = report[report["Esito"] == "FAILED"]
    if not failed.empty:
        print("\nAtenei non acquisiti:")
        for _, r in failed.iterrows():
            print(f"  {r['Numero']} {r['Nome']}: {r['Messaggio_Errore'][:100]}")
    if not unlocked_report.empty:
        print("\nAtenei con layout sbloccato (verificare che siano solo quelli attesi):")
        for _, r in unlocked_report.iterrows():
            print(f"  {r['Numero']} {r['Nome']}: {r['Layout_Sbloccato']}")
    flagged = report[report["Anti_Bot_Rilevato"] == "YES"]
    if not flagged.empty:
        print("\nAtenei con possibile pagina anti-bot (da verificare a mano):")
        for _, r in flagged.iterrows():
            print(f"  {r['Numero']} {r['Nome']}")
    if not not_1920.empty:
        print(f"\nImmagini con larghezza diversa da {MAX_WIDTH_PX}px (da verificare):")
        for _, r in not_1920.iterrows():
            print(f"  {r['Numero']} {r['Nome']}: {r['Dimensioni_Immagine']}")
    print(f"\nImmagini: {OUTPUT_DIR.resolve()}")
    print(f"Report:   {REPORT_CSV.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())