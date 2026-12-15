"""Acquisizione sincronizzata di screenshot e metadati tipografici DOM/CSS.

Il modulo integra le procedure già utilizzate da screenshot_universita.py e
raccogli_metadati_testo.py, mantenendo invariata la sequenza operativa e i
parametri della cattura screenshot (cookie, lazy loading, scroll, sblocco layout,
scroll-reveal, larghezza, FULL_PAGE/TILED/CAPPED_VIEWPORT e retry).

Per ogni homepage viene utilizzata una sola navigazione e una sola pagina
Playwright. Dopo aver preparato la pagina e completato lo screenshot, i metadati
DOM/CSS vengono estratti immediatamente dalla stessa pagina e dalla stessa
sessione browser, senza una seconda navigazione. L'estrazione include DOM
ordinario, Shadow DOM aperti e contenuti same-origin degli iframe; i frame non
accessibili vengono registrati come limite. I timestamp distinguono il termine
dello screenshot, l'inizio/fine dello snapshot DOM e il salvataggio del JSON.

Condizione visiva di riferimento: tricromia.

Input:
  - 01_estrazione/elenco_universita_statali.csv (Nome, Indirizzo, Sito_Web)

Output principali (un'unica fonte tabellare):
  - 02_acquisizione/screenshot_universita/<NN>_<slug>.png             : screenshot originali
  - 02_acquisizione/metadati_testo_dom_css/<NN>_<slug>.json             : metadati DOM/CSS individuali
  - 02_acquisizione/report_acquisizione_unificata.csv : unico registro operativo per ateneo
  - 02_acquisizione/report_acquisizione_unificata.meta.json : manifest metodologico della sessione

Il modulo non genera report CSV separati per screenshot e metadati: i relativi
campi sono raccolti nel solo report_acquisizione_unificata.csv.

Per l'ID 48 (Università degli Studi di Salerno) è prevista una procedura di
cattura dedicata, attivata esclusivamente dopo la verifica congiunta di numero,
nome e dominio istituzionale. La procedura utilizza scroll reali, viewport
sovrapposte, ricomposizione PNG e verifica esplicita di altezza DOM e footer.
Per gli altri atenei resta invariato il percorso di acquisizione originale.

Dipendenze:
  pip install playwright pandas pillow
  playwright install chromium

Nota metodologica: l'acquisizione nella stessa sessione riduce le differenze
tra screenshot e DOM, ma non garantisce identità assoluta in presenza di
contenuti dinamici, animazioni, font tardivi, canvas, immagini o Shadow DOM
chiusi. Questi casi sono tracciati nei report.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import re
import sys
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import metadata as package_metadata
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
from PIL import Image
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

# Disattiva il limite decompression-bomb di Pillow per consentire l'elaborazione
# di screenshot molto alti (es. 1920x50.000 px) generati dallo script stesso.
Image.MAX_IMAGE_PIXELS = None

# ============================================================================
# CONFIGURAZIONE PERCORSI, VIEWPORT E PARAMETRI DI ACQUISIZIONE
# ============================================================================
INPUT_CSV = Path("01_estrazione/elenco_universita_statali.csv")
OUTPUT_DIR = Path("02_acquisizione/screenshot_universita")
METADATA_OUTPUT_DIR = Path("02_acquisizione/metadati_testo_dom_css")
REPORT_CSV = Path("02_acquisizione/report_acquisizione_unificata.csv")
RUN_METADATA_JSON = Path("02_acquisizione/report_acquisizione_unificata.meta.json")
BASE_VISUAL_CONDITION = "tricromia"
MAX_TEXT_RUNS = 200000
MAX_SHADOW_DEPTH = 20
MAX_IFRAME_DEPTH = 8


CSV_SEPARATOR = ";"
# Viewport desktop Full HD (scale factor default = 1 -> 1 px immagine = 1 px CSS)
VIEWPORT = {"width": 1920, "height": 1080}
MAX_WIDTH_PX = VIEWPORT["width"]  # larghezza massima di ogni screenshot / clip

# Timeout: "networkidle" e "load" sono gestiti in best-effort perché siti con
# analytics o chat attive potrebbero non raggiungere mai la quiete di rete.
NAVIGATION_TIMEOUT_MS = 45_000    # timeout massimo di goto() e delle operazioni
NETWORK_IDLE_TIMEOUT_MS = 10_000  # attesa (best effort) della quiete di rete
LOAD_STATE_TIMEOUT_MS = 10_000    # attesa (best effort) dell'evento "load" prima dello scroll
DOM_STABILIZE_PAUSE_MS = 2_000    # pausa di cortesia per stabilizzare il DOM

# Scroll graduale: passo < altezza viewport (600 < 1080) per far entrare ogni fascia
# nell'area visibile e attivare IntersectionObserver / loading="lazy".
SCROLL_STEP_PX = 600
SCROLL_PAUSE_MS = 300             # scorrimento lento per dare tempo al lazy loading
SCROLL_MAX_STEPS = 200            # limite di sicurezza contro l'infinite scroll
IMAGES_WAIT_TIMEOUT_MS = 10_000    # attesa massima del completamento delle <img>
FINAL_PAUSE_MS = 4_000            # pausa finale prima dello scatto (immagini tardive)

# Su <body> si usa "clip" invece di "hidden": a differenza di "hidden", "clip" non
# crea un nuovo scroll container e non forza overflow-y: auto (evita troncamenti
# verticali su pagine con html, body { height: 100% }).
BODY_OVERFLOW_X = "clip"

# Retry e fallback di schema (http <-> https)
MAX_ATTEMPTS = 3                  # tentativi per ciascun URL
RETRY_SLEEP_S = 8                 # pausa tra un tentativo e il successivo
FALLBACK_ON_SSL_ERRORS = False    # se True, tenta http:// anche dopo errori SSL/certificato
IGNORE_HTTPS_ERRORS = False

# Opzioni browser e rilevamento pagine di blocco anti-bot
BROWSER_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-infobars",
    "--start-maximized",
]

BROWSER_CHANNEL: str | None = None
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

# Soglie per lo sblocco di layout bloccati a singola schermata (100vh / slide impilate)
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


# Recupero dedicato UNISA (ID 48): questi parametri sono usati esclusivamente
# dalla cattura a viewport scrollate; il percorso standard degli altri atenei
# mantiene i parametri FULL_PAGE/TILED/CAPPED_VIEWPORT già esistenti.
SALERNO_TARGET_NUMBER = "48"
SALERNO_DOMAINS = ("unisa.it",)
SALERNO_STABILIZATION_MAX_ROUNDS = 7
SALERNO_STABLE_ROUNDS_REQUIRED = 2
SALERNO_HEIGHT_TOLERANCE_PX = 8
SALERNO_SCROLL_STEP_RATIO = 0.70
SALERNO_SCROLL_PAUSE_MS = 450
SALERNO_BOTTOM_PAUSE_MS = 1_000
SALERNO_TILE_OVERLAP_PX = 120
SALERNO_TILE_PAUSE_MS = 180
SALERNO_CAPTURE_VERIFY_ATTEMPTS = 3
SALERNO_BACKGROUND_WAIT_MS = 8_000

# Attese in millisecondi calibrate sul comportamento tipico dei CMP: molti
# banner compaiono dopo un ritardo (script di terze parti) e si chiudono con
# un'animazione; limitare i frame (COOKIE_MAX_FRAMES) contiene il costo quando
# la pagina ha molti iframe pubblicitari.
# Banner cookie
COOKIE_WAIT_MS = 1_500            # attesa iniziale: molti banner compaiono con ritardo
COOKIE_POST_CLICK_MS = 800        # attesa dopo il click (animazione di chiusura)
COOKIE_MAX_FRAMES = 8             # numero massimo di frame ispezionati (CMP in iframe)

# ----------------------------------------------------------------------------
# Rimozione mirata dei banner residui: agisce SOLO sui domini elencati, subito
# prima dello scatto. Per tutti gli altri atenei non viene eseguito nulla.
# ----------------------------------------------------------------------------
COOKIE_FORCE_HIDE_DOMAINS = (
    "unisannio.it",   # Sannio (Benevento)
    "unibg.it",       # Bergamo
    "unibs.it",       # Brescia
    "unicam.it",      # Camerino
    "unifg.it",       # Foggia
    "uniupo.it",      # Piemonte Orientale
)
# Contenitori del modulo Drupal "EU Cookie Compliance" (ipotesi sul CMP usato)
COOKIE_FORCE_HIDE_SELECTORS = ["#sliding-popup", ".eu-cookie-compliance-banner"]
# Testi dei pulsanti osservati nei 5 banner (confronto esatto, senza maiuscole):
# servono a individuare il banner se i selettori qui sopra non corrispondono.
COOKIE_FORCE_HIDE_BUTTON_TEXTS = [
    "solo cookie tecnici", "accept all",
    "rifiuta tutti", "accetta tutti",
    "impostazioni dei cookie", "impostazione dei cookie",
    "accetta cookie tecnici", "no, grazie",
]

# ----------------------------------------------------------------------------
# Attesa prolungata delle immagini: SOLO per i domini con caricamento lento.
# ----------------------------------------------------------------------------
SLOW_IMAGES_DOMAINS = (
    "unimol.it",      # Molise (Campobasso)
)
SLOW_IMAGES_TIMEOUT_MS = 60_000   # attesa massima di immagini e sfondi
SLOW_IMAGES_SCROLL_PAUSE_MS = 800 # secondo scorrimento, più lento

# ============================================================================
# PATTERN E SELETTORI PER BANNER COOKIE E CLASSIFICAZIONE ERRORI
# ============================================================================

# Pattern a due livelli: STRICT è ancorato a testi di sola accettazione e vale
# ovunque; LENIENT include etichette brevi ("OK", "Chiudi") ed è usato solo
# dentro contenitori identificati come banner cookie/dialog.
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

# Selettori diretti per i CMP più diffusi (OneTrust, Cookiebot, iubenda, ecc.)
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

# Errori di rete/connessione per cui ha senso tentare l'inversione http <-> https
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

# ============================================================================
# SCRIPT JAVASCRIPT INIETTATI NEL DOM
# ============================================================================

# Sblocca i layout bloccati a singola schermata (es. slide impilate con
# position: fixed/absolute e height: 100vh).
# Separazione lettura/scrittura: prima raccoglie i nodi target, poi applica
# gli stili in blocco per evitare ricalcoli ripetuti del layout (layout thrashing).

UNLOCK_LAYOUT_JS = """
({maxDocRatio, minOverflowPx, minHeightFraction, minLargeWidth, minLargeHeight, salernoMode}) => {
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
    ];
    // Solo per Salerno si proteggono esplicitamente le slide/carousel durante
    // l'eventuale sblocco dei layout a schermata singola.
    if (salernoMode) {
        EXCLUDE.push(
            '[id*="Carousel"]', '[id*="carousel"]', '[class*="carousel"]',
            '.carousel-inner', '.item'
        );
    }
    const EXCLUDE_SELECTOR = EXCLUDE.join(',');
    const insideExcluded = (el) => {
        const m = el.closest(EXCLUDE_SELECTOR);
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

# Impone la larghezza massima via CSSOM (style.setProperty) invece di iniettare
# un tag <style>, così funziona anche su siti con Content-Security-Policy restrittiva.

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

# Forza il caricamento delle immagini lazy (inclusi attributi custom data-src)
# e attende che tutte le <img> visibili risultino complete.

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

# Nasconde (display: none) il banner cookie residuo, senza cliccare nulla: così
# non si innescano ricaricamenti o nuovi script. Usato solo sui domini in
# COOKIE_FORCE_HIDE_DOMAINS.
HIDE_COOKIE_BANNER_JS = """
({selectors, buttonTexts}) => {
    const html = document.documentElement;
    const body = document.body;
    const visible = (el) => el.getClientRects().length > 0;
    const targets = new Set();

    // 1) Contenitori noti
    for (const el of document.querySelectorAll(selectors.join(','))) {
        if (el !== html && el !== body && visible(el)) targets.add(el);
    }

    // 2) Ripiego: si parte dai pulsanti del banner e si risale al contenitore
    const wanted = new Set(buttonTexts);
    const clickable = 'button, a, [role="button"], input[type="button"], input[type="submit"]';
    for (const btn of document.querySelectorAll(clickable)) {
        const label = (btn.textContent || btn.value || '')
            .replace(/\\s+/g, ' ').trim().toLowerCase();
        if (!wanted.has(label) || !visible(btn)) continue;
        if ([...targets].some(t => t.contains(btn))) continue;

        let floating = null, named = null;
        for (let p = btn.parentElement; p && p !== body && p !== html; p = p.parentElement) {
            // Mai nascondere contenitori che racchiudono la struttura della pagina
            if (p.querySelector('main, header, nav')) break;
            if (!/cookie/i.test(p.textContent)) continue;
            const position = getComputedStyle(p).position;
            if (position === 'fixed' || position === 'sticky') floating = p;
            const ident = p.id + ' ' + (p.getAttribute('class') || '');
            if (/cookie|consent|gdpr|compliance/i.test(ident)) named = p;
        }
        const target = floating || named;
        if (target) targets.add(target);
    }

    for (const el of targets) {
        el.style.setProperty('display', 'none', 'important');
    }
    return {hidden: targets.size};
}
"""


# Secondo passaggio per i siti lenti: forza il caricamento immediato, scorre di
# nuovo la pagina e attende immagini <img> e immagini di sfondo CSS.
SLOW_IMAGES_JS = """
async ({timeoutMs, scrollPauseMs}) => {
    const sleep = (ms) => new Promise(r => setTimeout(r, ms));
    const forceEager = () => {
        for (const img of document.images) {
            img.loading = 'eager';
            img.decoding = 'sync';
        }
    };

    forceEager();
    for (let y = 0, i = 0; i < 100 && y < document.documentElement.scrollHeight; i++) {
        window.scrollTo(0, y);
        await sleep(scrollPauseMs);
        y += 500;
    }
    forceEager();   // include le immagini aggiunte durante lo scorrimento

    // Immagini di sfondo CSS: document.images non le comprende
    const urls = new Set();
    for (const el of document.querySelectorAll('body *')) {
        const bg = getComputedStyle(el).backgroundImage;
        for (const m of bg.matchAll(/url\\(["']?(.*?)["']?\\)/g)) urls.add(m[1]);
    }
    const backgrounds = Array.from(urls, (url) => {
        const img = new Image();
        img.src = url;
        return img;
    });

    const pending = () => [...document.images, ...backgrounds]
        .filter(img => img.getAttribute('src') && !img.complete);
    const start = Date.now();
    while (Date.now() - start < timeoutMs && pending().length > 0) {
        await sleep(250);
    }
    window.scrollTo(0, 0);
    return {pending: pending().length};
}
"""


# ============================================================================
# STRUTTURE DATI ED ECCEZIONI DI ACQUISIZIONE
# ============================================================================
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
    """Metadati tecnici raccolti durante la cattura di una pagina."""
    final_url: str = ""
    method: str = ""
    truncated: bool = False
    page_height: int = 0
    cookie_status: str = ""
    bot_challenge: bool = False
    layout_unlocked: str = "NO"
    revealed: int = 0
    image_size: str = ""
    image_width: int = 0
    image_height: int = 0
    screenshot_sha256: str = ""
    screenshot_completed_utc: str = ""
    metadata_snapshot_started_utc: str = ""
    metadata_snapshot_completed_utc: str = ""
    metadata_json_saved_utc: str = ""
    notes: list[str] = field(default_factory=list)
    acquisition_id: str = ""
    metadata_status: str = "NOT_STARTED"
    metadata_file: str = ""
    metadata_text_runs: int = 0
    metadata_text_runs_truncated: bool = False
    metadata_shadow_text_runs: int = 0
    metadata_shadow_roots: int = 0
    metadata_iframes: int = 0
    metadata_pseudo_elements: int = 0
    metadata_seconds: float = 0.0
    metadata_error: str = ""
    capture_diagnostics: dict = field(default_factory=dict)

def normalize_name(name: str) -> str:
    """Normalizza il nome dell'ateneo in uno slug ASCII sicuro per il filesystem."""
    decomposed = unicodedata.normalize("NFKD", str(name))
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_only.lower()).strip("_")
    return slug or "senza_nome"



# ============================================================================
# RECUPERO FULL-PAGE DEDICATO SALERNO (ID 48)
# ============================================================================

SALERNO_PREPARE_CONTENT_JS = r"""
async ({backgroundWaitMs}) => {
    const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
    const html = document.documentElement;
    const body = document.body;

    // Disattiva solo gli scorrimenti animati e gli snap che possono impedire
    // di raggiungere coordinate verticali esatte durante la ricomposizione.
    for (const el of [html, body]) {
        if (!el) continue;
        el.style.setProperty('scroll-behavior', 'auto', 'important');
        el.style.setProperty('scroll-snap-type', 'none', 'important');
    }

    // Forza il caricamento delle immagini standard e dei principali attributi
    // lazy comuni; non apre menu, accordion o altri contenuti interattivi.
    let forcedImages = 0;
    for (const img of document.querySelectorAll('img')) {
        if (img.loading === 'lazy') {
            img.loading = 'eager';
            forcedImages++;
        }
        if (img.decoding === 'async') img.decoding = 'sync';
        const source = img.getAttribute('data-src') || img.getAttribute('data-lazy-src') ||
            img.getAttribute('data-original') || '';
        if (source && (!img.getAttribute('src') || img.getAttribute('src').startsWith('data:'))) {
            img.setAttribute('src', source);
            forcedImages++;
        }
        const srcset = img.getAttribute('data-srcset') || img.getAttribute('data-lazy-srcset') || '';
        if (srcset && !img.getAttribute('srcset')) {
            img.setAttribute('srcset', srcset);
            forcedImages++;
        }
    }

    // Alcuni temi assegnano le immagini di sfondo solo quando il componente
    // entra nel viewport. Lo scroll iterativo le farà attivare; qui si raccolgono
    // le URL già assegnate per attenderne il download senza alterare la grafica.
    const backgroundUrls = new Set();
    const elements = [document.documentElement, document.body,
        ...Array.from(document.querySelectorAll('body *'))];
    const extractUrls = (value) => {
        if (!value || value === 'none') return;
        for (const match of value.matchAll(/url\(["']?(.*?)["']?\)/g)) {
            if (match[1] && !match[1].startsWith('data:')) backgroundUrls.add(match[1]);
        }
    };
    for (const el of elements) {
        try {
            const cs = getComputedStyle(el);
            extractUrls(cs.backgroundImage);
            extractUrls(cs.maskImage);
            for (const pseudo of ['::before', '::after']) {
                extractUrls(getComputedStyle(el, pseudo).backgroundImage);
            }
        } catch (_) {}
    }

    const backgroundLoads = Array.from(backgroundUrls, url => new Promise(resolve => {
        const image = new Image();
        image.onload = () => resolve('loaded');
        image.onerror = () => resolve('error');
        image.src = url;
        if (image.complete) resolve(image.naturalWidth > 0 ? 'loaded' : 'error');
    }));
    let backgroundLoaded = 0;
    if (backgroundLoads.length) {
        const results = await Promise.race([
            Promise.all(backgroundLoads),
            sleep(backgroundWaitMs).then(() => null)
        ]);
        if (results) backgroundLoaded = results.filter(x => x === 'loaded').length;
    }

    if (document.fonts && document.fonts.ready) {
        await Promise.race([document.fonts.ready, sleep(3_000)]);
    }

    return {
        forcedImages,
        totalImages: document.images.length,
        backgroundUrls: backgroundUrls.size,
        backgroundLoaded,
        documentHeight: Math.max(
            html ? html.scrollHeight : 0,
            body ? body.scrollHeight : 0,
            html ? html.offsetHeight : 0,
            body ? body.offsetHeight : 0
        )
    };
}
"""

SALERNO_SCROLL_LOAD_PASS_JS = r"""
async ({stepPx, pauseMs, bottomPauseMs, maxSteps}) => {
    const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
    const height = () => {
        const html = document.documentElement;
        const body = document.body;
        return Math.max(
            html ? html.scrollHeight : 0,
            body ? body.scrollHeight : 0,
            html ? html.offsetHeight : 0,
            body ? body.offsetHeight : 0
        );
    };
    const viewportHeight = window.innerHeight || 1080;
    const before = height();
    let y = 0;
    let steps = 0;
    let maxSeen = before;
    let maxActualScroll = 0;

    while (steps < maxSteps && y <= maxSeen + stepPx) {
        window.scrollTo(0, y);
        await sleep(pauseMs);
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const actual = window.scrollY || document.documentElement.scrollTop || 0;
        maxActualScroll = Math.max(maxActualScroll, actual);
        maxSeen = Math.max(maxSeen, height());
        y += stepPx;
        steps++;
        if (y > maxSeen + stepPx && actual >= Math.max(0, maxSeen - viewportHeight - 4)) break;
    }

    const finalHeightBeforeBottom = height();
    const bottomTarget = Math.max(0, finalHeightBeforeBottom - viewportHeight);
    window.scrollTo(0, bottomTarget);
    await sleep(bottomPauseMs);
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const bottomActual = window.scrollY || document.documentElement.scrollTop || 0;
    maxActualScroll = Math.max(maxActualScroll, bottomActual);
    const after = height();
    window.scrollTo(0, 0);
    await sleep(120);

    return {
        before,
        after,
        maxSeen,
        steps,
        viewportHeight,
        maxActualScroll,
        expectedMaxScroll: Math.max(0, after - viewportHeight),
        reachedDocumentBottom: bottomActual >= Math.max(0, after - viewportHeight - 8)
    };
}
"""

SALERNO_SCROLL_DIAGNOSTICS_JS = r"""
() => {
    const html = document.documentElement;
    const body = document.body;
    const root = document.scrollingElement || html;
    const candidates = [];
    for (const el of Array.from(document.querySelectorAll('body *'))) {
        const cs = getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        const extra = el.scrollHeight - el.clientHeight;
        if (extra > 120 && el.clientHeight > 120 && rect.width > 250) {
            candidates.push({
                tag: el.tagName.toLowerCase(),
                id: el.id || '',
                classes: String(el.className || '').slice(0, 140),
                overflowY: cs.overflowY,
                position: cs.position,
                clientHeight: el.clientHeight,
                scrollHeight: el.scrollHeight,
                extraHeight: extra,
                rectTop: Math.round(rect.top),
                rectHeight: Math.round(rect.height),
                width: Math.round(rect.width)
            });
        }
    }
    candidates.sort((a, b) => b.extraHeight - a.extraHeight);
    return {
        innerHeight: window.innerHeight,
        scrollY: window.scrollY || 0,
        htmlScrollHeight: html ? html.scrollHeight : 0,
        bodyScrollHeight: body ? body.scrollHeight : 0,
        rootTag: root ? root.tagName : '',
        rootScrollHeight: root ? root.scrollHeight : 0,
        rootClientHeight: root ? root.clientHeight : 0,
        nestedScrollCandidates: candidates.slice(0, 12)
    };
}
"""

SALERNO_FOOTER_CHECK_JS = r"""
() => {
    const markers = [
        'privacy', 'note legali', 'campus map', 'amministrazione trasparente',
        'posta elettronica certificata', 'pec:', 'urP:'
    ];
    const visible = (el) => {
        if (!el || el.getClientRects().length === 0) return false;
        const style = getComputedStyle(el);
        return style.display !== 'none' && style.visibility !== 'hidden';
    };
    const markerCount = (text) => {
        const lower = String(text || '').toLowerCase();
        return markers.filter(marker => lower.includes(marker.toLowerCase())).length;
    };
    const semanticFooters = Array.from(document.querySelectorAll('footer, [role="contentinfo"]'))
        .filter(visible)
        .map(el => ({el, score: markerCount(el.innerText || el.textContent)}))
        .sort((a, b) => b.score - a.score);
    let candidate = semanticFooters.length ? semanticFooters[0].el : null;
    let source = candidate ? 'semantic_footer' : '';

    if (!candidate) {
        const named = Array.from(document.querySelectorAll('[id*="footer" i], [class*="footer" i]'))
            .filter(visible)
            .map(el => ({el, score: markerCount(el.innerText || el.textContent)}))
            .filter(x => x.score >= 2)
            .sort((a, b) => b.score - a.score);
        if (named.length) {
            candidate = named[0].el;
            source = 'footer_named_container';
        }
    }

    if (!candidate) {
        const candidates = Array.from(document.querySelectorAll('body *'))
            .filter(visible)
            .map(el => ({el, score: markerCount(el.innerText || el.textContent)}))
            .filter(x => x.score >= 3 && x.el.children.length < 80)
            .sort((a, b) => b.score - a.score);
        if (candidates.length) {
            candidate = candidates[0].el;
            source = 'footer_text_markers';
        }
    }

    if (!candidate) {
        return {found: false, source: '', marker_count: 0, bottom_document_px: null, text_length: 0};
    }
    const rect = candidate.getBoundingClientRect();
    const bottom = rect.bottom + (window.scrollY || 0);
    const text = candidate.innerText || candidate.textContent || '';
    return {
        found: true,
        source,
        marker_count: markerCount(text),
        bottom_document_px: Math.round(bottom),
        top_document_px: Math.round(rect.top + (window.scrollY || 0)),
        text_length: text.length,
        markers_present: markers.filter(marker => text.toLowerCase().includes(marker.toLowerCase()))
    };
}
"""


def stabilize_salerno_page(page, result: CaptureResult) -> dict:
    """Attiva lazy loading con scroll ripetuti e attende l'altezza stabile."""
    try:
        prepared = page.evaluate(SALERNO_PREPARE_CONTENT_JS, {
            "backgroundWaitMs": SALERNO_BACKGROUND_WAIT_MS
        })
    except PlaywrightError as exc:
        prepared = {"error": short_error(exc, 160)}
        result.notes.append(f"UNISA: preparazione immagini/font non completata ({prepared['error']})")

    previous_height = None
    stable_rounds = 0
    round_details = []
    final_height = measure_page_height(page)

    for round_number in range(1, SALERNO_STABILIZATION_MAX_ROUNDS + 1):
        before = measure_page_height(page)
        try:
            info = page.evaluate(SALERNO_SCROLL_LOAD_PASS_JS, {
                "stepPx": max(300, int(VIEWPORT["height"] * SALERNO_SCROLL_STEP_RATIO)),
                "pauseMs": SALERNO_SCROLL_PAUSE_MS,
                "bottomPauseMs": SALERNO_BOTTOM_PAUSE_MS,
                "maxSteps": SCROLL_MAX_STEPS,
            })
        except PlaywrightError as exc:
            result.notes.append(f"UNISA: scroll di stabilizzazione {round_number} fallito ({short_error(exc, 120)})")
            break

        wait_for_images(page, result)
        try:
            page.evaluate("""async () => { if (document.fonts?.ready) await Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 2000))]); }""")
        except PlaywrightError:
            pass
        page.wait_for_timeout(250)
        final_height = measure_page_height(page)
        round_details.append({
            "round": round_number,
            "height_before_px": before,
            "height_after_scroll_px": final_height,
            "scroll_steps": int(info.get("steps", 0)),
            "max_scroll_y_px": round(info.get("maxActualScroll", 0), 2),
            "reached_bottom": bool(info.get("reachedDocumentBottom", False)),
        })

        if previous_height is not None and abs(final_height - previous_height) <= SALERNO_HEIGHT_TOLERANCE_PX and abs(final_height - before) <= SALERNO_HEIGHT_TOLERANCE_PX:
            stable_rounds += 1
        else:
            stable_rounds = 0
        previous_height = final_height

        if stable_rounds >= SALERNO_STABLE_ROUNDS_REQUIRED:
            break

    try:
        nested = page.evaluate(SALERNO_SCROLL_DIAGNOSTICS_JS)
    except PlaywrightError:
        nested = {}
    try:
        page.evaluate("window.scrollTo(0, 0)")
    except PlaywrightError:
        pass

    diagnostics = {
        "preparation": prepared,
        "stabilization_rounds": round_details,
        "stable_rounds_observed": stable_rounds,
        "height_css_px_after_stabilization": final_height,
        "height_stabilized": stable_rounds >= SALERNO_STABLE_ROUNDS_REQUIRED,
        "scroll_diagnostics": nested,
    }
    if not diagnostics["height_stabilized"]:
        result.notes.append(
            f"UNISA: altezza non stabilizzata dopo {len(round_details)} passaggi; "
            f"altezza finale osservata {final_height}px"
        )
    else:
        result.notes.append(
            f"UNISA: altezza stabilizzata a {final_height}px dopo {len(round_details)} passaggi di scroll"
        )
    if nested.get("nestedScrollCandidates"):
        result.notes.append(
            f"UNISA: rilevati {len(nested['nestedScrollCandidates'])} contenitori con scroll interno; "
            "verificare scroll_diagnostics nel JSON se il footer non compare"
        )
    return diagnostics


def capture_scrolled_viewport_tiles(
    page,
    output_path: Path,
    result: CaptureResult,
    target_height: int,
) -> dict:
    """Cattura la pagina scorrendo realmente il viewport e ricompone le strisce.

    A differenza del TILED originario, ogni tassello usa `full_page=False` dopo
    uno scroll reale. Questo attiva IntersectionObserver/lazy loading e non
    richiede di espandere temporaneamente la viewport come fa full_page=True.
    """
    viewport = page.evaluate("() => ({width: window.innerWidth, height: window.innerHeight})")
    viewport_width = int(viewport.get("width") or VIEWPORT["width"])
    viewport_height = int(viewport.get("height") or VIEWPORT["height"])
    width = min(MAX_WIDTH_PX, viewport_width)
    if width <= 0 or viewport_height <= 0:
        raise ValueError(f"Viewport non valida: {viewport}")

    page_height = max(1, int(target_height))
    total_height = min(page_height, MAX_STITCH_HEIGHT_PX)
    capped = page_height > MAX_STITCH_HEIGHT_PX
    result.truncated = capped
    overlap = min(SALERNO_TILE_OVERLAP_PX, max(0, viewport_height // 4))
    step = max(1, viewport_height - overlap)
    max_scroll = max(0, total_height - viewport_height)

    positions = [0]
    while positions[-1] < max_scroll:
        next_position = min(positions[-1] + step, max_scroll)
        if next_position == positions[-1]:
            break
        positions.append(next_position)

    canvas = Image.new("RGB", (width, total_height), "white")
    written_until = 0
    maximum_actual_scroll = 0.0
    minimum_tile_width = width
    scroll_positions: list[dict] = []
    tile_count = 0

    try:
        for requested_y in positions:
            actual_y = page.evaluate(
                "y => { window.scrollTo(0, y); return window.scrollY || document.documentElement.scrollTop || 0; }",
                requested_y,
            )
            page.wait_for_timeout(SALERNO_TILE_PAUSE_MS)
            try:
                page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            except PlaywrightError:
                pass
            actual_y = float(page.evaluate("() => window.scrollY || document.documentElement.scrollTop || 0"))
            maximum_actual_scroll = max(maximum_actual_scroll, actual_y)
            scroll_positions.append({
                "requested_y_px": int(requested_y),
                "actual_y_px": round(actual_y, 2),
            })

            png_bytes = page.screenshot(full_page=False, animations="disabled")
            with Image.open(io.BytesIO(png_bytes)) as tile_source:
                tile = tile_source.convert("RGB")
                tile_width, tile_height = tile.size
                minimum_tile_width = min(minimum_tile_width, tile_width)
                paste_x_width = min(width, tile_width)
                crop_top = max(0, int(round(written_until - actual_y)))
                crop_bottom = min(tile_height, total_height - int(round(actual_y)))
                if crop_bottom > crop_top:
                    cropped = tile.crop((0, crop_top, paste_x_width, crop_bottom))
                    destination_y = int(round(actual_y)) + crop_top
                    canvas.paste(cropped, (0, destination_y))
                    written_until = max(written_until, destination_y + cropped.height)
                    cropped.close()
                tile.close()
            tile_count += 1
            if written_until >= total_height:
                break

        # Il reset a inizio pagina è importante perché anche il DOM viene
        # estratto da questa stessa pagina e deve mantenere coordinate documento.
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(120)

        if written_until < total_height:
            result.truncated = True
            result.notes.append(
                f"UNISA: copertura viewport incompleta ({written_until}/{total_height}px); "
                "il documento potrebbe usare un contenitore di scroll interno"
            )
            final_canvas = canvas.crop((0, 0, width, max(1, written_until)))
            canvas.close()
            final_canvas.save(output_path, format="PNG")
            final_canvas.close()
            output_height = max(1, written_until)
        else:
            canvas.save(output_path, format="PNG")
            canvas.close()
            output_height = total_height

        return {
            "document_height_measured_px": page_height,
            "image_height_px": output_height,
            "image_width_px": width,
            "minimum_tile_width_px": minimum_tile_width,
            "viewport_width_css_px": viewport_width,
            "viewport_height_css_px": viewport_height,
            "tile_overlap_px": overlap,
            "tile_step_px": step,
            "tile_count": tile_count,
            "maximum_actual_scroll_y_px": round(maximum_actual_scroll, 2),
            "requested_max_scroll_y_px": max_scroll,
            "scroll_positions": scroll_positions,
            "coverage_complete_before_cap": written_until >= total_height,
            "height_cap_applied": capped,
        }
    except Exception:
        canvas.close()
        raise


def take_salerno_verified_screenshot(page, output_path: Path, result: CaptureResult, after_capture=None) -> None:
    """Cattura Salerno con scroll reale, stitching e verifica screenshot/DOM."""
    # Neutralizza elementi fixed/sticky prima di unire viewport sovrapposte:
    # altrimenti header o barre fisse comparirebbero ripetuti in ogni tassello.
    try:
        fixed_info = page.evaluate(FREEZE_FIXED_JS)
        page.wait_for_timeout(FREEZE_SETTLE_MS)
    except PlaywrightError as exc:
        fixed_info = {"error": short_error(exc, 120)}
        result.notes.append(f"UNISA: neutralizzazione fixed/sticky non completata ({fixed_info['error']})")

    previous_dom_height = 0
    last_diagnostics = {}
    for attempt in range(1, SALERNO_CAPTURE_VERIFY_ATTEMPTS + 1):
        stabilization = stabilize_salerno_page(page, result)
        measured_height = measure_page_height(page)
        target_height = max(measured_height, previous_dom_height)
        tile_info = capture_scrolled_viewport_tiles(page, output_path, result, target_height)
        result.method = "TILED"
        result.page_height = max(target_height, int(tile_info["document_height_measured_px"]))
        result.screenshot_completed_utc = datetime.now(timezone.utc).isoformat()

        # Lo snapshot DOM viene acquisito dopo il PNG finale del tentativo,
        # mantenendo la medesima pagina Playwright e registrando il timestamp.
        snapshot = after_capture("TILED") if after_capture is not None else {}
        dom_height = int((snapshot or {}).get("page", {}).get("document_height_css_px") or measured_height)
        try:
            footer_info = page.evaluate(SALERNO_FOOTER_CHECK_JS)
        except PlaywrightError as exc:
            footer_info = {"found": False, "error": short_error(exc, 120)}
        with Image.open(output_path) as screenshot_image:
            image_height = screenshot_image.height
            image_width = screenshot_image.width

        footer_complete = (
            bool(footer_info.get("found"))
            and footer_info.get("bottom_document_px") is not None
            and int(footer_info["bottom_document_px"]) <= image_height + SALERNO_HEIGHT_TOLERANCE_PX
            and int(footer_info.get("marker_count", 0)) >= 2
        )
        complete = (
            not result.truncated
            and bool(stabilization.get("height_stabilized", False))
            and bool(tile_info.get("coverage_complete_before_cap", False))
            and image_height + SALERNO_HEIGHT_TOLERANCE_PX >= dom_height
            and image_width >= MAX_WIDTH_PX
            and int(tile_info.get("minimum_tile_width_px", 0)) >= MAX_WIDTH_PX
            and footer_complete
        )
        last_diagnostics = {
            "strategy": "SCROLLED_VIEWPORT_TILES",
            "verification_attempt": attempt,
            "fixed_sticky_neutralization": fixed_info,
            "stabilization": stabilization,
            "tile_capture": tile_info,
            "dom_height_after_capture_px": dom_height,
            "png_height_px": image_height,
            "png_width_px": image_width,
            "height_difference_dom_minus_png_px": dom_height - image_height,
            "footer_verification": footer_info,
            "footer_within_png": bool(footer_complete),
            "complete": bool(complete),
        }
        if complete:
            result.truncated = False
            result.page_height = dom_height
            result.notes.append(
                f"UNISA: screenshot completo verificato; PNG {image_width}x{image_height}px, "
                f"altezza DOM {dom_height}px, tasselli {tile_info['tile_count']}"
            )
            break

        result.notes.append(
            f"UNISA: verifica full-page {attempt}/{SALERNO_CAPTURE_VERIFY_ATTEMPTS} non superata; "
            f"PNG {image_height}px, DOM {dom_height}px, differenza {dom_height - image_height}px"
        )
        previous_dom_height = max(previous_dom_height, dom_height)
        result.truncated = True
        if attempt < SALERNO_CAPTURE_VERIFY_ATTEMPTS:
            # Un ulteriore ciclo di scroll reale può attivare contenuti che si
            # aggiungono soltanto dopo aver raggiunto il fondo del documento.
            page.wait_for_timeout(700)

    result.capture_diagnostics = last_diagnostics
    result.truncated = not bool(last_diagnostics.get("complete", False))
    result.page_height = int(last_diagnostics.get("dom_height_after_capture_px") or result.page_height)
    result.method = "TILED"



def ensure_url_scheme(url: str) -> str:
    """Aggiunge 'https://' se lo schema manca."""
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
    BROWSER_CHANNEL="chrome". 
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


# ============================================================================
# GESTIONE BANNER COOKIE, SCORRIMENTO E SBLOCCO LAYOUT
# ============================================================================
def _click_first_visible(locator, timeout_ms: int = 2_000) -> bool:
    """Clicca il primo elemento visibile del locator (max 5 candidati).
    Restituisce True se un click è andato a buon fine; non solleva mai eccezioni.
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


def url_in_domains(url: str, domains: tuple[str, ...]) -> bool:
    """True se l'URL appartiene a uno dei domini indicati (o a un sottodominio)."""
    host = (urlparse(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def is_salerno_target_record(numero: str, nome: str, url: str) -> bool:
    """Riconosce Salerno solo se ID, denominazione e dominio sono coerenti.

    Il controllo è fail-closed: se il numero 48 o il dominio unisa.it compare
    su una riga non coerente, l'acquisizione viene interrotta invece di applicare
    per errore la procedura speciale a un altro ateneo.
    """
    number_match = str(numero).strip().zfill(2) == SALERNO_TARGET_NUMBER
    domain_match = url_in_domains(url, SALERNO_DOMAINS)
    name_match = "salerno" in str(nome).casefold()
    if number_match or domain_match:
        if not (number_match and domain_match and name_match):
            raise ValueError(
                "Identità UNISA non coerente: la modalità speciale richiede "
                f"ID 48, nome contenente 'Salerno' e dominio unisa.it. "
                f"Ricevuti ID={numero!r}, Nome={nome!r}, URL={url!r}."
            )
        return True
    return False


def hide_residual_cookie_banner(page, result: CaptureResult) -> None:
    """Nasconde il banner ancora presente subito prima dello scatto.
    L'esito viene aggiunto alla colonna Cookie_Banner del report.
    Non solleva mai eccezioni.
    """
    try:
        info = page.evaluate(HIDE_COOKIE_BANNER_JS, {
            "selectors": COOKIE_FORCE_HIDE_SELECTORS,
            "buttonTexts": COOKIE_FORCE_HIDE_BUTTON_TEXTS,
        })
        result.cookie_status += f" + FORCE_HIDDEN={info['hidden']}"
        page.wait_for_timeout(COOKIE_POST_CLICK_MS)
    except PlaywrightError as exc:
        result.notes.append(f"Rimozione forzata banner fallita ({short_error(exc, 100)})")


# ============================================================================
# STABILIZZAZIONE, SCORRIMENTO, IMMAGINI, SBLOCCO LAYOUT E CATTURA
# ============================================================================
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


def wait_for_slow_images(page, result: CaptureResult) -> None:
    """Attesa prolungata per i siti in SLOW_IMAGES_DOMAINS. Non solleva eccezioni."""
    try:
        info = page.evaluate(SLOW_IMAGES_JS, {
            "timeoutMs": SLOW_IMAGES_TIMEOUT_MS,
            "scrollPauseMs": SLOW_IMAGES_SCROLL_PAUSE_MS,
        })
        result.notes.append(f"Attesa prolungata immagini: {info['pending']} ancora incomplete")
        if REVEAL_HIDDEN_ELEMENTS:
            reveal_hidden_elements(page, result)  # lo scroll può rinasconderli
        page.wait_for_timeout(FINAL_PAUSE_MS)
    except PlaywrightError as exc:
        result.notes.append(f"Attesa prolungata immagini fallita ({short_error(exc, 100)})")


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


def apply_layout_unlock(page, result: CaptureResult, *, is_salerno: bool = False) -> bool:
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
    """
    try:

        # Se la pagina è bloccata a schermata singola, simula 6 pressioni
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
            "salernoMode": bool(is_salerno),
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


# ============================================================================
# RACCOLTA METADATI DOM/CSS NELLA STESSA PAGINA DELLO SCREENSHOT
# ============================================================================

EXTRACT_TEXT_METADATA_JS = r"""
() => {
    const MAX_RUNS = 200000;
    const MAX_SHADOW_DEPTH = 20;
    const MAX_IFRAME_DEPTH = 8;
    const SKIP_TAGS = new Set([
        'SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'TITLE', 'META', 'LINK'
    ]);
    const records = [];
    const pseudoElements = [];
    const iframeElements = [];
    const visitedDocuments = new WeakSet();
    const stats = {
        document_text_run_count: 0,
        shadow_dom_text_run_count: 0,
        iframe_text_run_count: 0,
        iframe_shadow_text_run_count: 0,
        open_shadow_root_count: 0,
        iframe_count: 0,
        iframe_same_origin_count: 0,
        iframe_inaccessible_count: 0,
        pseudo_element_count: 0,
        text_runs_truncated: false,
        shadow_depth_limit_reached: false,
        iframe_depth_limit_reached: false
    };

    const normalizeText = (value) => String(value || '').replace(/\s+/gu, ' ').trim();
    const round = (value) => Number.isFinite(value)
        ? Math.round(value * 1000) / 1000 : null;

    const parseFontWeight = (value) => {
        if (value === 'normal') return 400;
        if (value === 'bold') return 700;
        const parsed = Number.parseFloat(value);
        return Number.isFinite(parsed) ? parsed : null;
    };

    const classifyLargeText = (fontSizePx, fontWeight) => {
        if (!Number.isFinite(fontSizePx)) return 'UNKNOWN';
        if (fontSizePx >= 24) return 'LARGE_18PT';
        if (fontSizePx >= (14 * 96 / 72) && fontWeight !== null && fontWeight >= 700) {
            return 'LARGE_14PT_BOLD';
        }
        return 'NORMAL';
    };

    const opacityAlongComposedAncestors = (element, win) => {
        let effective = 1;
        let current = element;
        let guard = 0;
        while (current && guard++ < 100) {
            if (current.nodeType === 1) {
                const style = win.getComputedStyle(current);
                const value = Number.parseFloat(style.opacity);
                if (Number.isFinite(value)) effective *= value;
            }
            if (current.parentElement) {
                current = current.parentElement;
            } else {
                const root = current.getRootNode ? current.getRootNode() : null;
                current = root && root.host ? root.host : null;
            }
        }
        return effective;
    };

    const isEligibleElement = (element, win) => {
        if (!element || !element.isConnected || SKIP_TAGS.has(element.tagName)) return false;
        const style = win.getComputedStyle(element);
        if (style.display === 'none') return false;
        if (style.visibility === 'hidden' || style.visibility === 'collapse') return false;
        if (opacityAlongComposedAncestors(element, win) <= 0.01) return false;
        return true;
    };

    const selectorPart = (element) => {
        let part = element.tagName.toLowerCase();
        if (element.id) return part + '#' + element.id;
        const classes = Array.from(element.classList || []).slice(0, 2);
        if (classes.length) {
            part += '.' + classes.map(c => {
                try { return CSS.escape(c); } catch (_) { return c; }
            }).join('.');
        }
        const parent = element.parentElement;
        if (parent) {
            const sameTag = Array.from(parent.children).filter(
                sibling => sibling.tagName === element.tagName
            );
            if (sameTag.length > 1) {
                part += ':nth-of-type(' + (sameTag.indexOf(element) + 1) + ')';
            }
        }
        return part;
    };

    // Il percorso attraversa i confini degli ShadowRoot usando il separatore >>>.
    const cssPath = (element) => {
        if (!element || element.nodeType !== 1) return '';
        const parts = [];
        let current = element;
        let guard = 0;
        while (current && guard++ < 40) {
            parts.unshift(selectorPart(current));
            if (current.parentElement) {
                current = current.parentElement;
                continue;
            }
            const root = current.getRootNode ? current.getRootNode() : null;
            if (root && root.host) {
                parts.unshift('>>>');
                current = root.host;
                continue;
            }
            break;
        }
        return parts.join(' > ').replace(/ > >>> > /g, ' >>> ');
    };

    // Converte i rettangoli di un documento/frame nelle coordinate del documento principale.
    // Le coordinate di partenza sono quelle viewport, cioè quelle effettivamente visibili.
    const mapRectToTopDocument = (frameWindow, rect) => {
        let x = rect.left, y = rect.top, width = rect.width, height = rect.height;
        let currentWindow = frameWindow;
        let guard = 0;
        try {
            while (currentWindow && currentWindow !== window && guard++ < MAX_IFRAME_DEPTH + 2) {
                const frameElement = currentWindow.frameElement;
                if (!frameElement) break;
                const parentWindow = currentWindow.parent;
                const frameRect = frameElement.getBoundingClientRect();
                const scaleX = frameElement.offsetWidth > 0
                    ? frameRect.width / frameElement.offsetWidth : 1;
                const scaleY = frameElement.offsetHeight > 0
                    ? frameRect.height / frameElement.offsetHeight : 1;
                x = frameRect.left + frameElement.clientLeft * scaleX + x * scaleX;
                y = frameRect.top + frameElement.clientTop * scaleY + y * scaleY;
                width *= scaleX;
                height *= scaleY;
                currentWindow = parentWindow;
            }
            return {
                x: x + (window.scrollX || 0),
                y: y + (window.scrollY || 0),
                width,
                height
            };
        } catch (_) {
            return null;
        }
    };

    const buildFramePrefix = (frameElement, parentPrefix) => {
        const src = (frameElement.getAttribute('src') || '').slice(0, 180);
        const id = frameElement.id ? '#' + frameElement.id : '';
        const name = frameElement.getAttribute('name') || '';
        const label = 'iframe' + id + (name ? `[name="${name}"]` : '') +
            (src ? `[src="${src}"]` : '');
        return parentPrefix ? parentPrefix + ' >>> ' + label : label;
    };

    const collectPseudoElements = (root, win, frameWindow, framePrefix) => {
        let elements = [];
        try { elements = Array.from(root.querySelectorAll('*')); } catch (_) {}
        for (const element of elements) {
            if (!isEligibleElement(element, win)) continue;
            for (const pseudo of ['::before', '::after']) {
                let style;
                try { style = win.getComputedStyle(element, pseudo); } catch (_) { continue; }
                const content = style.content;
                if (!content || content === 'none' || content === 'normal') continue;
                if (!/^(['"]).*\1$/s.test(content)) continue;
                const text = content.slice(1, -1).trim();
                if (!text) continue;
                const rect = element.getBoundingClientRect();
                const mapped = mapRectToTopDocument(frameWindow, rect);
                pseudoElements.push({
                    pseudo,
                    text_css_content: content,
                    text_normalized: normalizeText(text),
                    tag_name: element.tagName.toLowerCase(),
                    element_id: element.id || '',
                    selector_path: (framePrefix ? framePrefix + ' >>> ' : '') + cssPath(element),
                    font_size_css_px: round(Number.parseFloat(style.fontSize)),
                    font_weight_computed: style.fontWeight,
                    element_rect_document_css_px: mapped ? {
                        x: round(mapped.x), y: round(mapped.y),
                        width: round(mapped.width), height: round(mapped.height)
                    } : null,
                    note: 'Contenuto generato da CSS; il rettangolo è quello dell’elemento ospite, non del glifo.'
                });
                if (pseudoElements.length >= 20000) return;
            }
        }
    };

    const collectTextFromRoot = (root, context) => {
        if (records.length >= MAX_RUNS) {
            stats.text_runs_truncated = true;
            return;
        }
        const win = context.win;
        const doc = context.doc;
        let walker;
        try {
            walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        } catch (_) { return; }
        let node;
        while ((node = walker.nextNode())) {
            if (records.length >= MAX_RUNS) {
                stats.text_runs_truncated = true;
                break;
            }
            const rawText = node.nodeValue || '';
            const normalized = normalizeText(rawText);
            if (!normalized) continue;
            const element = node.parentElement;
            if (!isEligibleElement(element, win)) continue;

            let clientRects = [];
            try {
                const range = doc.createRange();
                range.selectNodeContents(node);
                clientRects = Array.from(range.getClientRects()).filter(
                    rect => rect.width > 0.5 && rect.height > 0.5
                );
                range.detach?.();
            } catch (_) { continue; }
            if (!clientRects.length) continue;

            const style = win.getComputedStyle(element);
            const fontSizePx = Number.parseFloat(style.fontSize);
            const fontWeight = parseFontWeight(style.fontWeight);
            const fontSizePt = Number.isFinite(fontSizePx) ? fontSizePx / (96 / 72) : null;
            const mappedRects = clientRects.map((rect, rectIndex) => {
                const mapped = mapRectToTopDocument(context.win, rect);
                if (!mapped) return null;
                return {
                    rect_index: rectIndex,
                    x: round(mapped.x), y: round(mapped.y),
                    width: round(mapped.width), height: round(mapped.height),
                    right: round(mapped.x + mapped.width),
                    bottom: round(mapped.y + mapped.height)
                };
            }).filter(Boolean);
            if (!mappedRects.length) continue;

            const x0 = Math.min(...mappedRects.map(r => r.x));
            const y0 = Math.min(...mappedRects.map(r => r.y));
            const x1 = Math.max(...mappedRects.map(r => r.right));
            const y1 = Math.max(...mappedRects.map(r => r.bottom));
            const classification = classifyLargeText(fontSizePx, fontWeight);
            const isShadow = context.treeScope === 'OPEN_SHADOW_DOM' ||
                context.treeScope === 'IFRAME_OPEN_SHADOW_DOM';
            const isFrame = Boolean(context.framePath);

            let sourceType = 'DOM_TEXT_NODE';
            if (isShadow) sourceType = isFrame ? 'IFRAME_SHADOW_DOM_TEXT_NODE' : 'SHADOW_DOM_TEXT_NODE';
            else if (isFrame) sourceType = 'IFRAME_DOM_TEXT_NODE';

            records.push({
                node_index: records.length + 1,
                source_type: sourceType,
                tree_scope: context.treeScope,
                frame_path: context.framePath || '',
                shadow_depth: context.shadowDepth || 0,
                text: rawText,
                text_normalized: normalized,
                text_length: normalized.length,
                tag_name: element.tagName.toLowerCase(),
                element_id: element.id || '',
                element_classes: Array.from(element.classList || []),
                selector_path: (context.framePath ? context.framePath + ' >>> ' : '') + cssPath(element),
                role: element.getAttribute('role') || '',
                aria_label: element.getAttribute('aria-label') || '',
                aria_hidden: element.getAttribute('aria-hidden') === 'true',
                font: {
                    font_size_css_px: round(fontSizePx),
                    font_size_css_pt: round(fontSizePt),
                    font_weight: fontWeight,
                    font_weight_computed: style.fontWeight,
                    is_bold_css: fontWeight !== null ? fontWeight >= 700 : null,
                    large_text_classification: classification,
                    required_contrast_ratio_wcag_143: classification === 'NORMAL' ? 4.5 :
                        (classification.startsWith('LARGE_') ? 3.0 : null),
                    font_family: style.fontFamily,
                    line_height: style.lineHeight,
                    letter_spacing: style.letterSpacing,
                    text_transform: style.textTransform,
                    writing_mode: style.writingMode,
                    font_style: style.fontStyle,
                    font_stretch: style.fontStretch,
                    font_variation_settings: style.fontVariationSettings
                },
                appearance: {
                    color: style.color,
                    background_color: style.backgroundColor,
                    background_image: style.backgroundImage,
                    opacity_element: style.opacity,
                    opacity_effective: round(opacityAlongComposedAncestors(element, win)),
                    transform: style.transform,
                    zoom: style.zoom,
                    text_shadow: style.textShadow,
                    webkit_text_stroke_width: style.webkitTextStrokeWidth,
                    webkit_text_stroke_color: style.webkitTextStrokeColor,
                    visibility: style.visibility
                },
                geometry_document_css_px: {
                    x: round(x0), y: round(y0),
                    width: round(x1 - x0), height: round(y1 - y0),
                    right: round(x1), bottom: round(y1),
                    rects: mappedRects
                }
            });

            if (isShadow) {
                stats.shadow_dom_text_run_count++;
                if (isFrame) stats.iframe_shadow_text_run_count++;
            } else if (isFrame) {
                stats.iframe_text_run_count++;
            } else {
                stats.document_text_run_count++;
            }
        }
    };

    const collectRootAndOpenShadows = (root, context) => {
        collectTextFromRoot(root, context);
        collectPseudoElements(root, context.win, context.win, context.framePath);
        let elements = [];
        try { elements = Array.from(root.querySelectorAll('*')); } catch (_) {}
        for (const element of elements) {
            if (element.shadowRoot) {
                stats.open_shadow_root_count++;
                if ((context.shadowDepth || 0) >= MAX_SHADOW_DEPTH) {
                    stats.shadow_depth_limit_reached = true;
                    continue;
                }
                collectRootAndOpenShadows(element.shadowRoot, {
                    doc: context.doc,
                    win: context.win,
                    treeScope: context.framePath ? 'IFRAME_OPEN_SHADOW_DOM' : 'OPEN_SHADOW_DOM',
                    framePath: context.framePath,
                    shadowDepth: (context.shadowDepth || 0) + 1
                });
            }
        }
    };

    const collectDocument = (doc, framePath, depth) => {
        if (!doc || visitedDocuments.has(doc)) return;
        visitedDocuments.add(doc);
        const win = doc.defaultView;
        if (!win) return;
        const isFrame = Boolean(framePath);
        collectRootAndOpenShadows(doc.body || doc.documentElement, {
            doc, win,
            treeScope: isFrame ? 'IFRAME_DOM' : 'DOCUMENT_DOM',
            framePath,
            shadowDepth: 0
        });

        let frameNodes = [];
        try { frameNodes = Array.from(doc.querySelectorAll('iframe, frame')); } catch (_) {}
        // Include iframe elements located inside open ShadowRoot.
        const roots = [];
        const collectRoots = (root, level) => {
            roots.push(root);
            if (level >= MAX_SHADOW_DEPTH) return;
            let els = [];
            try { els = Array.from(root.querySelectorAll('*')); } catch (_) {}
            for (const el of els) if (el.shadowRoot) collectRoots(el.shadowRoot, level + 1);
        };
        collectRoots(doc.body || doc.documentElement, 0);
        for (const root of roots) {
            let nodes = [];
            try { nodes = Array.from(root.querySelectorAll('iframe, frame')); } catch (_) {}
            for (const node of nodes) if (!frameNodes.includes(node)) frameNodes.push(node);
        }

        for (const frameElement of frameNodes) {
            if (iframeElements.length >= 2000) break;
            const rect = frameElement.getBoundingClientRect();
            const mapped = mapRectToTopDocument(win, rect);
            const src = frameElement.getAttribute('src') || '';
            const title = frameElement.getAttribute('title') || '';
            const name = frameElement.getAttribute('name') || '';
            const frameInfo = {
                src, title, name,
                selector_path: (framePath ? framePath + ' >>> ' : '') + cssPath(frameElement),
                rect_document_css_px: mapped ? {
                    x: round(mapped.x), y: round(mapped.y),
                    width: round(mapped.width), height: round(mapped.height)
                } : null,
                content_status: 'NOT_INSPECTED'
            };
            stats.iframe_count++;
            if (depth >= MAX_IFRAME_DEPTH) {
                stats.iframe_depth_limit_reached = true;
                frameInfo.content_status = 'MAX_DEPTH_REACHED';
                iframeElements.push(frameInfo);
                continue;
            }
            try {
                const childDoc = frameElement.contentDocument;
                if (childDoc && childDoc.documentElement) {
                    stats.iframe_same_origin_count++;
                    frameInfo.content_status = 'SAME_ORIGIN_EXTRACTED';
                    iframeElements.push(frameInfo);
                    const childPath = buildFramePrefix(frameElement, framePath);
                    collectDocument(childDoc, childPath, depth + 1);
                } else {
                    stats.iframe_inaccessible_count++;
                    frameInfo.content_status = 'CROSS_ORIGIN_OR_UNAVAILABLE';
                    iframeElements.push(frameInfo);
                }
            } catch (_) {
                stats.iframe_inaccessible_count++;
                frameInfo.content_status = 'CROSS_ORIGIN_OR_UNAVAILABLE';
                iframeElements.push(frameInfo);
            }
        }
    };

    collectDocument(document, '', 0);

    return {
        page: {
            url: location.href,
            title: document.title || '',
            language: document.documentElement.lang || '',
            viewport_width_css_px: window.innerWidth,
            viewport_height_css_px: window.innerHeight,
            device_pixel_ratio: window.devicePixelRatio,
            scroll_x_css_px: window.scrollX || 0,
            scroll_y_css_px: window.scrollY || 0,
            document_width_css_px: Math.max(
                document.documentElement.scrollWidth,
                document.body ? document.body.scrollWidth : 0,
                document.documentElement.clientWidth
            ),
            document_height_css_px: Math.max(
                document.documentElement.scrollHeight,
                document.body ? document.body.scrollHeight : 0,
                document.documentElement.offsetHeight,
                document.body ? document.body.offsetHeight : 0
            ),
            ready_state: document.readyState,
            fonts_status: document.fonts ? document.fonts.status : 'unsupported'
        },
        text_runs: records,
        pseudo_elements: pseudoElements,
        iframe_elements: iframeElements,
        extraction: {
            text_run_count: records.length,
            pseudo_element_count: pseudoElements.length,
            iframe_element_count: stats.iframe_count,
            text_runs_truncated: stats.text_runs_truncated,
            coordinate_system: 'top_document_css_px',
            text_run_unit: 'DOM text node; multiple client rects retained per node',
            traversal: 'document DOM + recursive open Shadow DOM + same-origin iframe documents',
            ...stats
        }
    };
}
"""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def extract_metadata_snapshot(page, screenshot_method: str) -> dict:
    """Estrae i metadati dalla pagina già preparata, senza navigazione aggiuntiva."""
    extracted = page.evaluate(EXTRACT_TEXT_METADATA_JS)
    extracted["extraction"]["capture_method"] = screenshot_method
    extracted["extraction"]["capture_phase"] = "immediately_after_screenshot_completion"
    extracted["extraction"]["single_page_session"] = True
    return extracted


def mark_geometry_visibility(text_runs: list[dict], image_width: int, image_height: int) -> None:
    """Aggiunge flag di intersezione/visibilità rispetto allo screenshot acquisito."""
    for item in text_runs:
        geometry = item.setdefault("geometry_document_css_px", {})
        x = geometry.get("x")
        y = geometry.get("y")
        width = geometry.get("width")
        height = geometry.get("height")
        valid = all(isinstance(v, (int, float)) for v in (x, y, width, height))
        if not valid:
            geometry["fully_within_screenshot"] = False
            geometry["intersects_screenshot"] = False
            continue
        geometry["fully_within_screenshot"] = bool(
            x >= 0 and y >= 0 and x + width <= image_width and y + height <= image_height
        )
        geometry["intersects_screenshot"] = bool(
            x < image_width and y < image_height and x + width > 0 and y + height > 0
        )


def build_metadata_payload(
    extracted: dict,
    result: CaptureResult,
    *,
    numero: str,
    nome: str,
    raw_url: str,
    output_path: Path,
    metadata_path: Path,
    acquisition_id: str,
    session_id: str,
    browser_version: str,
) -> dict:
    """Costruisce il JSON individuale collegando screenshot e snapshot DOM.

    Il PNG è stato già acquisito; lo snapshot DOM è stato eseguito subito dopo
    sulla stessa pagina. Dimensioni e hash vengono calcolati sul PNG finale.
    """
    with Image.open(output_path) as image:
        width, height = image.size

    screenshot_hash = sha256_file(output_path)
    result.image_width = int(width)
    result.image_height = int(height)
    result.screenshot_sha256 = screenshot_hash

    text_runs = extracted.get("text_runs", [])
    mark_geometry_visibility(text_runs, width, height)

    extraction_stats = extracted.get("extraction", {})
    light_count = sum(1 for run in text_runs if run.get("source_type") == "DOM_TEXT_NODE")
    shadow_count = sum(
        1 for run in text_runs
        if run.get("source_type") in {
            "SHADOW_DOM_TEXT_NODE", "IFRAME_SHADOW_DOM_TEXT_NODE"
        }
    )
    iframe_count = sum(
        1 for run in text_runs if run.get("source_type") == "IFRAME_DOM_TEXT_NODE"
    )

    json_payload_generated_utc = datetime.now(timezone.utc).isoformat()

    return {
        "schema_version": "2.1",
        "modulo": "acquisizione_screenshot_metadati.py",
        "acquisizione": {
            "numero": numero,
            "ateneo": nome,
            "acquisition_id": acquisition_id,
            "session_id": session_id,
            "condizione_visiva_base": BASE_VISUAL_CONDITION,
            "file_screenshot": output_path.name,
            "percorso_screenshot": str(output_path),
            "file_metadati": metadata_path.name,
            "percorso_metadati": str(metadata_path),
            "sha256_screenshot": screenshot_hash,
            "dimensioni_screenshot_px": {"width": width, "height": height},
            "url_iniziale_report": raw_url,
            "url_finale_report": result.final_url,
            "url_effettiva_estrazione": extracted.get("page", {}).get("url", result.final_url),
            "esito_acquisizione": "SUCCESS",
            "metodo_screenshot": result.method,
            "screenshot_troncato": "YES" if result.truncated else "NO",
            "altezza_pagina_css_px": result.page_height,
            "cookie_banner_report": result.cookie_status,
            "layout_sbloccato_report": result.layout_unlocked,
            "elementi_rivelati_report": result.revealed,
            "anti_bot_rilevato_report": result.bot_challenge,
            "timestamp_screenshot_completato_utc": result.screenshot_completed_utc,
            "timestamp_snapshot_dom_inizio_utc": result.metadata_snapshot_started_utc,
            "timestamp_snapshot_dom_fine_utc": result.metadata_snapshot_completed_utc,
            "timestamp_generazione_payload_json_utc": json_payload_generated_utc,
        },
        "ambiente_browser": {
            "browser": "Chromium tramite Playwright",
            "browser_version": browser_version,
            "viewport_configurata_css_px": VIEWPORT,
            "device_scale_factor": 1,
            "locale": "it-IT",
            "timezone": "Europe/Rome",
            "python_version": platform.python_version(),
            "playwright_version": _package_version("playwright"),
        },
        "preparazione_pagina": {
            "cookie_status": result.cookie_status,
            "layout_unlocked": result.layout_unlocked,
            "elements_revealed": result.revealed,
            "anti_bot_detected": result.bot_challenge,
            "capture_method": result.method,
            "single_navigation": True,
            "single_page_session": True,
            "dom_snapshot_phase": "immediately_after_screenshot_completion",
        },
        **({"verifica_completezza_screenshot": result.capture_diagnostics}
           if result.capture_diagnostics else {}),
        "pagina_dom": extracted.get("page", {}),
        "criterio_wcag_1_4_3_tipografia": {
            "fonte_dimensioni": "getComputedStyle(element).fontSize",
            "unita_dimensione": "CSS px",
            "conversione": "1 pt = 96/72 CSS px",
            "soglia_18pt_css_px": 24.0,
            "soglia_14pt_bold_css_px": 14.0 * 96.0 / 72.0,
            "regola_testo_grande": (
                "font-size >= 24 CSS px OR "
                "(font-size >= 18.6667 CSS px AND computed font-weight >= 700)"
            ),
            "nota": (
                "Classificazione tipografica preliminare; la corrispondenza con OCR "
                "e la valutazione cromatica sono eseguite dal modulo di contrasto."
            ),
        },
        "statistiche": {
            **extraction_stats,
            "text_run_count": len(text_runs),
            "light_dom_text_run_count": light_count,
            "shadow_dom_text_run_count": shadow_count,
            "iframe_dom_text_run_count": iframe_count,
            "pseudo_element_count": len(extracted.get("pseudo_elements", [])),
            "iframe_element_count": len(extracted.get("iframe_elements", [])),
            "coordinate_system": "top_document_css_px",
            "screenshot_sha256_verified": True,
        },
        "text_runs": text_runs,
        "pseudo_elements_css": extracted.get("pseudo_elements", []),
        "iframe_elements": extracted.get("iframe_elements", []),
        "limiti": [
            "I testi incorporati in immagini raster, canvas e video non sono nodi testuali DOM.",
            "Sono attraversati gli ShadowRoot aperti; gli ShadowRoot chiusi non sono accessibili tramite la normale API DOM.",
            "I documenti iframe same-origin accessibili vengono estratti; i frame cross-origin o non disponibili sono registrati senza inventare metadati.",
            "I pseudo-elementi CSS sono censiti separatamente; il loro rettangolo è quello dell'elemento ospite e non quello esatto dei glifi.",
            "Contenuti dinamici che cambiano tra il completamento dello screenshot e lo snapshot DOM possono ancora produrre differenze temporali residue.",
            "Le animazioni sono gestite dall'opzione animations='disabled' negli screenshot; lo snapshot DOM viene estratto immediatamente dopo, nella stessa pagina ancora aperta.",
        ],
        "avvisi": list(result.notes),
    }


def _package_version(package_name: str) -> str:
    try:
        return package_metadata.version(package_name)
    except package_metadata.PackageNotFoundError:
        return "non_installato"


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


def take_robust_screenshot(page, output_path: Path, result: CaptureResult, after_capture=None) -> None:
    """Screenshot a pagina intera con cascata di strategie di ripiego.

    Se `full_page=True` solleva un errore di protocollo legato allo screenshot
    (es. 'Protocol error (Page.captureScreenshot): Unable to capture screenshot'),
    l'errore viene intercettato qui e si passa a TILED e poi a CAPPED_VIEWPORT.
    Gli errori non attinenti allo screenshot (es. pagina chiusa) vengono rilanciati.
    In tutti i livelli la larghezza non supera mai MAX_WIDTH_PX.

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
        result.screenshot_completed_utc = datetime.now(timezone.utc).isoformat()
        if after_capture is not None:
            after_capture("FULL_PAGE")
        return
    except PlaywrightError as exc:
        if not SCREENSHOT_ERROR_REGEX.search(str(exc)):
            raise
        result.notes.append(f"FULL_PAGE fallito ({short_error(exc, 120)})")

    # Livello 2: tasselli ricomposti, con fixed/sticky neutralizzati
    try:
        capture_tiled(page, output_path, result)
        result.method = "TILED"
        result.screenshot_completed_utc = datetime.now(timezone.utc).isoformat()
        if after_capture is not None:
            after_capture("TILED")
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
    result.screenshot_completed_utc = datetime.now(timezone.utc).isoformat()
    if after_capture is not None:
        after_capture("CAPPED_VIEWPORT")


def finalize_image(output_path: Path, result: CaptureResult) -> None:
    """Controllo post-scatto con Pillow: se il PNG è più largo di MAX_WIDTH_PX lo
    ritaglia a (0, 0, MAX_WIDTH_PX, altezza) mantenendo l'intera altezza, quindi
    registra le dimensioni finali.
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
        result.image_width = int(width)
        result.image_height = int(height)
        result.image_size = f"{width}x{height}"
    except (OSError, ValueError) as exc:
        result.notes.append(f"Controllo larghezza immagine fallito ({short_error(exc, 100)})")


# ============================================================================
# ACQUISIZIONE DI UNA SINGOLA PAGINA CON CONTESTO ISOLATO E RETRY
# ============================================================================
def capture_screenshot(
    browser,
    url: str,
    output_path: Path,
    *,
    metadata_output_dir: Path = METADATA_OUTPUT_DIR,
    acquisition_id: str = "",
    session_id: str = "",
    numero: str = "",
    nome: str = "",
    raw_url: str = "",
) -> CaptureResult:
    """Acquisisce screenshot e metadati nella stessa pagina e nello stesso stato.

    La sequenza di preparazione e cattura screenshot è quella del modulo originale.
    L'unica integrazione è una callback di sola lettura invocata immediatamente
    dopo che il metodo FULL_PAGE/TILED/CAPPED_VIEWPORT ha prodotto il PNG finale.
    In questo modo l'estrazione non introduce ritardi prima dello screenshot e
    avviene sulla medesima pagina ancora aperta, nello stato lasciato dalla cattura.
    """
    result = CaptureResult()
    result.acquisition_id = acquisition_id or str(uuid.uuid4())
    is_salerno = is_salerno_target_record(numero, nome, raw_url or url)
    context = browser.new_context(
        viewport=VIEWPORT,
        ignore_https_errors=IGNORE_HTTPS_ERRORS,
        user_agent=build_user_agent(browser),
        locale="it-IT",
        timezone_id="Europe/Rome",
    )
    metadata_snapshot: dict = {}

    def capture_metadata_snapshot(method: str) -> dict:
        """Snapshot non invasivo; restituisce i metadati al verificatore Salerno."""
        nonlocal metadata_snapshot
        metadata_snapshot = {}
        result.metadata_text_runs = 0
        result.metadata_text_runs_truncated = False
        result.metadata_shadow_text_runs = 0
        result.metadata_shadow_roots = 0
        result.metadata_iframes = 0
        result.metadata_pseudo_elements = 0
        capture_started = time.perf_counter()
        result.metadata_snapshot_started_utc = datetime.now(timezone.utc).isoformat()
        try:
            snapshot = extract_metadata_snapshot(page, method)
            metadata_snapshot = snapshot
            result.metadata_snapshot_completed_utc = datetime.now(timezone.utc).isoformat()
            result.metadata_seconds = round(time.perf_counter() - capture_started, 3)
            result.metadata_error = ""
            result.metadata_status = "CAPTURED_IN_SESSION"
            result.metadata_text_runs = len(snapshot.get("text_runs", []))
            result.metadata_text_runs_truncated = bool(
                snapshot.get("extraction", {}).get("text_runs_truncated", False)
            )
            result.metadata_shadow_text_runs = int(
                snapshot.get("extraction", {}).get("shadow_dom_text_run_count", 0)
            )
            result.metadata_shadow_roots = int(
                snapshot.get("extraction", {}).get("open_shadow_root_count", 0)
            )
            result.metadata_iframes = len(snapshot.get("iframe_elements", []))
            result.metadata_pseudo_elements = len(snapshot.get("pseudo_elements", []))
        except Exception as exc:  # noqa: BLE001 - lo screenshot deve proseguire
            result.metadata_snapshot_completed_utc = datetime.now(timezone.utc).isoformat()
            result.metadata_seconds = round(time.perf_counter() - capture_started, 3)
            result.metadata_status = "EXTRACTION_FAILED"
            result.metadata_error = f"{type(exc).__name__}: {' '.join(str(exc).split())[:400]}"
            result.notes.append("Estrazione metadati fallita: " + result.metadata_error)
        return metadata_snapshot

    try:
        page = context.new_page()
        page.add_init_script(ANTI_DETECTION_SCRIPT)
        page.set_default_timeout(NAVIGATION_TIMEOUT_MS)

        response = page.goto(url, wait_until="domcontentloaded",
                             timeout=NAVIGATION_TIMEOUT_MS)
        if response is not None and response.status >= 400:
            raise HttpStatusError(response.status, response.url)

        try:
            page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            pass

        result.cookie_status = dismiss_cookie_banner(page)
        wait_for_dom_stable(page)
        safe_scroll_to_bottom(page, result)

        result.bot_challenge = detect_bot_challenge(page)
        if result.bot_challenge:
            print("    [AVVISO] La pagina sembra una sfida anti-bot/captcha")
            result.notes.append("Possibile pagina anti-bot/captcha")

        unlocked = False
        if UNLOCK_FULLSCREEN_LAYOUT:
            unlocked = apply_layout_unlock(page, result, is_salerno=is_salerno)

        if REVEAL_HIDDEN_ELEMENTS and not unlocked:
            reveal_hidden_elements(page, result)

        clamp_horizontal_overflow(page, result)
        page.wait_for_timeout(FINAL_PAUSE_MS)

        if url_in_domains(url, SLOW_IMAGES_DOMAINS):
            wait_for_slow_images(page, result)

        if url_in_domains(url, COOKIE_FORCE_HIDE_DOMAINS):
            hide_residual_cookie_banner(page, result)

        result.final_url = page.url
        # La strategia speciale è attivata esclusivamente per la riga 48 UNISA.
        # Tutti gli altri atenei percorrono esattamente il metodo originale.
        if is_salerno:
            if not url_in_domains(page.url, SALERNO_DOMAINS):
                raise RuntimeError(
                    f"Redirect inatteso per l'ID 48: URL finale {page.url!r} "
                    "non appartenente al dominio unisa.it."
                )
            take_salerno_verified_screenshot(
                page, output_path, result,
                after_capture=capture_metadata_snapshot,
            )
            if not result.capture_diagnostics.get("complete", False):
                diagnostics = result.capture_diagnostics
                raise RuntimeError(
                    "Screenshot UNISA non verificato come full-page: "
                    f"PNG={diagnostics.get('png_height_px')}px, "
                    f"DOM={diagnostics.get('dom_height_after_capture_px')}px, "
                    f"footer_within_png={diagnostics.get('footer_within_png')}."
                )
        else:
            take_robust_screenshot(
                page, output_path, result,
                after_capture=capture_metadata_snapshot,
            )
        finalize_image(output_path, result)

        # La callback viene eseguita soltanto dopo la strategia che ha prodotto
        # il PNG: i fallback falliti non generano metadati intermedi.
        if metadata_snapshot:
            try:
                metadata_path = metadata_output_dir / f"{output_path.stem}.json"
                payload = build_metadata_payload(
                    metadata_snapshot,
                    result,
                    numero=numero,
                    nome=nome,
                    raw_url=raw_url or url,
                    output_path=output_path,
                    metadata_path=metadata_path,
                    acquisition_id=result.acquisition_id,
                    session_id=session_id,
                    browser_version=browser.version,
                )
                atomic_write_json(metadata_path, payload)
                result.metadata_json_saved_utc = datetime.now(timezone.utc).isoformat()
                result.metadata_file = str(metadata_path)
                result.metadata_status = "SUCCESS"
            except Exception as exc:  # screenshot valido anche se l'export JSON fallisce
                result.metadata_status = "EXPORT_FAILED"
                result.metadata_error = f"{type(exc).__name__}: {' '.join(str(exc).split())[:400]}"
                result.notes.append("Salvataggio metadati fallito: " + result.metadata_error)
        elif result.metadata_status != "EXTRACTION_FAILED":
            result.metadata_status = "NOT_CAPTURED"
            result.metadata_error = "La callback DOM non ha prodotto uno snapshot valido."

        return result
    finally:
        context.close()


def acquire_with_retries(
    browser,
    raw_url: str,
    output_path: Path,
    *,
    metadata_output_dir: Path = METADATA_OUTPUT_DIR,
    acquisition_id: str = "",
    session_id: str = "",
    numero: str = "",
    nome: str = "",
) -> dict:
    """Acquisizione con retry e fallback di schema; metadati nella stessa visita."""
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
                result = capture_screenshot(
                    browser, url, output_path,
                    metadata_output_dir=metadata_output_dir,
                    acquisition_id=acquisition_id,
                    session_id=session_id,
                    numero=numero,
                    nome=nome,
                    raw_url=raw_url,
                )
                log.append(f"[{url}] tentativo {attempt}: OK ({result.method})")
                log.extend(result.notes)
                return {
                    "ok": True, "result": result, "attempts": attempts,
                    "fallback": fallback_used, "log": log, "error": ""
                }
            except Exception as exc:  # noqa: BLE001 - nessun errore deve fermare il batch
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

    return {
        "ok": False, "result": None, "attempts": attempts,
        "fallback": fallback_used, "log": log, "error": last_error
    }


# ============================================================================
# PIPELINE PRINCIPALE E GENERAZIONE DEL REPORT CSV
# ============================================================================
# ============================================================================
# REPORT METADATI / REPORT UNIFICATO
# ============================================================================

def atomic_write_csv(dataframe: pd.DataFrame, path: Path) -> None:
    """Scrive il CSV master in modo atomico, evitando file parziali in caso di interruzione."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        dataframe.to_csv(temporary, sep=CSV_SEPARATOR, index=False, encoding="utf-8-sig")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def merge_report_by_number(
    existing_path: Path,
    updates: pd.DataFrame,
    *,
    expected_rows: int | None = None,
) -> pd.DataFrame:
    """Sostituisce/aggiunge le sole righe aggiornate in un CSV master esistente.

    Le righe non selezionate sono conservate, nello stesso ordine e con gli
    stessi valori. La funzione rifiuta ID duplicati nel master per evitare
    integrazioni ambigue.
    """
    if not existing_path.is_file():
        raise FileNotFoundError(
            f"CSV master da aggiornare non trovato: {existing_path}. "
            "Eseguire senza --merge-existing-report solo se si desidera creare "
            "un report autonomo, non il master completo."
        )
    existing = pd.read_csv(
        existing_path, sep=CSV_SEPARATOR, dtype=str, encoding="utf-8-sig"
    ).fillna("")
    if "Numero" not in existing.columns or "Numero" not in updates.columns:
        raise ValueError("Il CSV master e il report aggiornato devono contenere la colonna Numero.")

    existing["Numero"] = existing["Numero"].astype(str).str.strip().str.zfill(2)
    updates = updates.copy().fillna("")
    updates["Numero"] = updates["Numero"].astype(str).str.strip().str.zfill(2)
    if expected_rows is not None and len(existing) != expected_rows:
        raise ValueError(
            f"Il CSV master contiene {len(existing)} righe, ma il CSV di input ne contiene "
            f"{expected_rows}. Il merge incrementale è interrotto per evitare di alterare "
            "un campione incompleto o differente."
        )
    if existing["Numero"].duplicated().any():
        duplicates = existing.loc[existing["Numero"].duplicated(keep=False), "Numero"].tolist()
        raise ValueError(f"ID duplicati nel CSV master: {duplicates}")
    if updates["Numero"].duplicated().any():
        duplicates = updates.loc[updates["Numero"].duplicated(keep=False), "Numero"].tolist()
        raise ValueError(f"ID duplicati nel report della sessione: {duplicates}")

    # Conserva lo schema esistente, aggiungendo soltanto eventuali colonne
    # mancanti nel master (nel Modulo 2 corrente normalmente non ce ne sono).
    columns = list(existing.columns)
    for column in updates.columns:
        if column not in columns:
            columns.append(column)
            existing[column] = ""
    for column in columns:
        if column not in updates.columns:
            updates[column] = ""
    existing = existing.reindex(columns=columns)
    updates = updates.reindex(columns=columns)

    existing_index = {value: index for index, value in enumerate(existing["Numero"].tolist())}
    append_rows = []
    for _, update_row in updates.iterrows():
        number = update_row["Numero"]
        if number in existing_index:
            row_index = existing_index[number]
            for column in columns:
                existing.at[row_index, column] = str(update_row[column])
        else:
            append_rows.append(update_row.to_dict())
    if append_rows:
        existing = pd.concat([existing, pd.DataFrame(append_rows, columns=columns)], ignore_index=True)
    if expected_rows is not None and len(existing) != expected_rows:
        raise ValueError(
            f"Dopo il merge il CSV contiene {len(existing)} righe anziché {expected_rows}."
        )
    return existing


def _safe_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def write_run_metadata(
    path: Path,
    *,
    session_id: str,
    started_utc: datetime,
    finished_utc: datetime,
    input_csv: Path,
    report_csv: Path,
    screenshot_dir: Path,
    metadata_dir: Path,
    browser_version: str,
    records: list[dict],
    run_parameters: dict,
) -> None:
    """Scrive il manifest metodologico della singola sessione di acquisizione."""
    success = [record for record in records if record.get("Esito") == "SUCCESS"]
    metadata_success = [
        record for record in success if record.get("Stato_Metadata") == "SUCCESS"
    ]

    method_counts = {
        method: sum(1 for record in success if record.get("Metodo_Screenshot") == method)
        for method in ("FULL_PAGE", "TILED", "CAPPED_VIEWPORT")
    }
    image_bytes_total = 0
    for record in success:
        image_path = screenshot_dir / str(record.get("File", ""))
        if image_path.is_file():
            image_bytes_total += image_path.stat().st_size

    script_path = Path(__file__).resolve()
    input_hash = sha256_file(input_csv) if input_csv.is_file() else None
    script_hash = sha256_file(script_path) if script_path.is_file() else None
    report_hash = sha256_file(report_csv) if report_csv.is_file() else None

    payload = {
        "modulo": "acquisizione_screenshot_metadati.py",
        "schema_version": "2.0",
        "session_id": session_id,
        "condizione_visiva_base": BASE_VISUAL_CONDITION,
        "descrizione": (
            "Acquisizione di screenshot e metadati DOM/CSS nella stessa navigazione, "
            "nella stessa pagina Playwright e nello stesso stato preparato. "
            "Lo snapshot DOM viene eseguito immediatamente dopo il completamento "
            "dello screenshot."
        ),
        "input": {
            "elenco_universita_csv": str(input_csv),
            "sha256_elenco_universita_csv": input_hash,
        },
        "output": {
            "cartella_screenshot": str(screenshot_dir),
            "cartella_metadati_dom_css": str(metadata_dir),
            "report_acquisizione_unificata_csv": str(report_csv),
            "manifest_sessione_json": str(path),
            "file_per_ateneo": {
                "screenshot": "<Numero>_<slug>.png",
                "metadati_dom_css": "<Numero>_<slug>.json",
            },
        },
        "parametri_esecuzione": run_parameters,
        "parametri_screenshot": {
            "viewport_css_px": VIEWPORT,
            "device_pixel_ratio": 1,
            "cookie_wait_ms": COOKIE_WAIT_MS,
            "scroll_step_px": SCROLL_STEP_PX,
            "scroll_pause_ms": SCROLL_PAUSE_MS,
            "final_pause_ms": FINAL_PAUSE_MS,
            "max_attempts": MAX_ATTEMPTS,
            "max_width_px": MAX_WIDTH_PX,
            "tile_height_px": TILE_HEIGHT_PX,
            "max_stitch_height_px": MAX_STITCH_HEIGHT_PX,
            "max_viewport_height_px": MAX_VIEWPORT_HEIGHT_PX,
            "screenshot_methods": ["FULL_PAGE", "TILED", "CAPPED_VIEWPORT"],
            "animations": "disabled",
        },
        "parametri_metadati": {
            "max_text_runs": MAX_TEXT_RUNS,
            "max_shadow_depth": MAX_SHADOW_DEPTH,
            "max_iframe_depth": MAX_IFRAME_DEPTH,
            "shadow_dom": "ricorsivo; solo ShadowRoot aperti",
            "iframe": "ricorsivo; documenti same-origin accessibili",
            "coordinate": "coordinate CSS del documento principale; frame trasformati rispetto al rettangolo iframe",
            "fase_snapshot_dom": "immediatamente dopo il completamento dello screenshot",
        },
        "ambiente": {
            "sistema": platform.platform(),
            "architettura": platform.machine(),
            "python": platform.python_version(),
            "pandas": pd.__version__,
            "pillow": _package_version("Pillow"),
            "playwright": _package_version("playwright"),
            "browser": "Chromium tramite Playwright",
            "browser_version": browser_version,
        },
        "codice": {
            "file_sorgente": script_path.name,
            "sha256_file_sorgente": script_hash,
            "versione_modulo": "2.1-single-master-report-salerno48",
        },
        "timestamp": {
            "inizio_sessione_utc": started_utc.isoformat(),
            "fine_sessione_utc": finished_utc.isoformat(),
        },
        "riepilogo": {
            "atenei_elaborati": len(records),
            "screenshot_success": len(success),
            "screenshot_failed": len(records) - len(success),
            "metadata_success": len(metadata_success),
            "metadata_non_success_su_screenshot_validi": len(success) - len(metadata_success),
            "metodi_screenshot": method_counts,
            "screenshot_troncati": sum(1 for record in success if record.get("Screenshot_Troncato") == "YES"),
            "fallback_schema": sum(1 for record in records if record.get("Fallback_Schema") == "YES"),
            "layout_sbloccati": sum(1 for record in records if str(record.get("Layout_Sbloccato", "")).startswith("YES")),
            "pagine_con_scroll_reveal": sum(1 for record in records if _safe_int(record.get("Elementi_Rivelati")) > 0),
            "sfide_anti_bot_rilevate": sum(1 for record in records if record.get("Anti_Bot_Rilevato") == "YES"),
            "larghezza_diversa_da_1920_px": sum(1 for record in success if _safe_int(record.get("Larghezza_Screenshot_px")) != MAX_WIDTH_PX),
            "nodi_testuali_dom_totali": sum(_safe_int(record.get("Nodi_Testuali_DOM")) for record in success),
            "atenei_con_metadati_dom_troncati": sum(1 for record in success if record.get("Metadati_DOM_Troncati") == "YES"),
            "nodi_testuali_shadow_dom_totali": sum(_safe_int(record.get("Nodi_Testuali_Shadow_DOM")) for record in success),
            "shadow_root_aperti_totali": sum(_safe_int(record.get("ShadowRoot_Aperti")) for record in success),
            "pseudo_elementi_css_totali": sum(_safe_int(record.get("Pseudo_Elementi_CSS")) for record in success),
            "iframe_totali": sum(_safe_int(record.get("Iframe")) for record in success),
            "byte_screenshot_totali": image_bytes_total,
        },
        "integrita": {
            "sha256_report_acquisizione_unificata_csv": report_hash,
            "sha256_input_csv": input_hash,
            "sha256_script": script_hash,
        },
        "nota_metodologica": (
            "L'acquisizione unificata elimina la seconda navigazione separata e riduce "
            "le discrepanze tra screenshot e DOM. Non implica identità temporale assoluta: "
            "contenuti dinamici, animazioni non controllabili, font tardivi, canvas, "
            "immagini e Shadow DOM chiusi possono ancora introdurre limiti. I timestamp "
            "individuali e gli avvisi per ateneo sono registrati nei rispettivi JSON e nel CSV master."
        ),
    }
    atomic_write_json(path, payload)



def consolidate_incremental_run_metadata(
    path: Path,
    previous_payload: dict | None,
    master_report: pd.DataFrame,
    *,
    input_csv: Path,
    screenshot_dir: Path,
    current_session_id: str,
    current_finished_utc: datetime,
) -> None:
    """Allinea il manifest JSON ai 61 record del CSV master dopo il merge incrementale.

    Conserva il timestamp iniziale della precedente acquisizione e aggiorna i
    conteggi sull'intero report master. La sessione corrente resta tracciata
    separatamente in `consolidamento_incrementale`.
    """
    if not previous_payload:
        return
    if "Esito" not in master_report.columns or "Numero" not in master_report.columns:
        raise ValueError("Impossibile consolidare il manifest: colonne Esito/Numero mancanti.")

    payload = json.loads(path.read_text(encoding="utf-8"))
    records = master_report.fillna("").to_dict("records")
    success = [record for record in records if str(record.get("Esito", "")).upper() == "SUCCESS"]
    metadata_success = [
        record for record in success
        if str(record.get("Stato_Metadata", "")).upper() == "SUCCESS"
    ]
    method_counts = {
        method: sum(1 for record in success if str(record.get("Metodo_Screenshot", "")).upper() == method)
        for method in ("FULL_PAGE", "TILED", "CAPPED_VIEWPORT")
    }
    image_bytes_total = 0
    for record in success:
        image_path = screenshot_dir / str(record.get("File", ""))
        if image_path.is_file():
            image_bytes_total += image_path.stat().st_size

    previous_timestamp = previous_payload.get("timestamp", {})
    previous_start = str(previous_timestamp.get("inizio_sessione_utc", ""))
    current_timestamp = payload.get("timestamp", {})
    current_end = str(current_timestamp.get("fine_sessione_utc", current_finished_utc.isoformat()))
    if previous_start:
        current_timestamp["inizio_sessione_utc"] = previous_start
    current_timestamp["fine_sessione_utc"] = current_end
    payload["timestamp"] = current_timestamp

    previous_sessions = previous_payload.get("sessioni_incluse") or [previous_payload.get("session_id", "")]
    sessions = [str(item) for item in previous_sessions if str(item)]
    if current_session_id and current_session_id not in sessions:
        sessions.append(current_session_id)
    payload["sessioni_incluse"] = sessions

    payload["riepilogo"] = {
        "atenei_elaborati": len(records),
        "screenshot_success": len(success),
        "screenshot_failed": len(records) - len(success),
        "metadata_success": len(metadata_success),
        "metadata_non_success_su_screenshot_validi": len(success) - len(metadata_success),
        "metodi_screenshot": method_counts,
        "screenshot_troncati": sum(1 for record in success if str(record.get("Screenshot_Troncato", "")).upper() == "YES"),
        "fallback_schema": sum(1 for record in records if str(record.get("Fallback_Schema", "")).upper() == "YES"),
        "layout_sbloccati": sum(1 for record in records if str(record.get("Layout_Sbloccato", "")).startswith("YES")),
        "pagine_con_scroll_reveal": sum(1 for record in records if _safe_int(record.get("Elementi_Rivelati")) > 0),
        "sfide_anti_bot_rilevate": sum(1 for record in records if str(record.get("Anti_Bot_Rilevato", "")).upper() == "YES"),
        "larghezza_diversa_da_1920_px": sum(1 for record in success if _safe_int(record.get("Larghezza_Screenshot_px")) != MAX_WIDTH_PX),
        "nodi_testuali_dom_totali": sum(_safe_int(record.get("Nodi_Testuali_DOM")) for record in success),
        "atenei_con_metadati_dom_troncati": sum(1 for record in success if str(record.get("Metadati_DOM_Troncati", "")).upper() == "YES"),
        "nodi_testuali_shadow_dom_totali": sum(_safe_int(record.get("Nodi_Testuali_Shadow_DOM")) for record in success),
        "shadow_root_aperti_totali": sum(_safe_int(record.get("ShadowRoot_Aperti")) for record in success),
        "pseudo_elementi_css_totali": sum(_safe_int(record.get("Pseudo_Elementi_CSS")) for record in success),
        "iframe_totali": sum(_safe_int(record.get("Iframe")) for record in success),
        "byte_screenshot_totali": image_bytes_total,
    }
    run_parameters = payload.setdefault("parametri_esecuzione", {})
    run_parameters["master_report_rows_after_merge"] = len(master_report)
    run_parameters["records_processed_in_current_session"] = 1
    run_parameters["merge_existing_report"] = True
    payload["consolidamento_incrementale"] = {
        "ateneo_aggiornato": "Università degli Studi di Salerno",
        "numero": SALERNO_TARGET_NUMBER,
        "sessione_aggiornamento": current_session_id,
        "sessioni_incluse_nel_manifest": sessions,
        "righe_master_totali": len(master_report),
        "righe_precedenti_conservate": max(0, len(master_report) - 1),
        "nota": (
            "Manifesto consolidato: riepilogo ricalcolato sull'intero CSV master; "
            "la sessione incrementale ha aggiornato esclusivamente l'ID 48."
        ),
    }

    # Ricalcola l'hash del report master aggiornato, senza modificare lo schema.
    if input_csv.is_file():
        payload.setdefault("input", {})["sha256_elenco_universita_csv"] = sha256_file(input_csv)
    payload.setdefault("integrita", {})["sha256_report_acquisizione_unificata_csv"] = (
        sha256_file(Path(payload["output"]["report_acquisizione_unificata_csv"]))
        if Path(payload["output"]["report_acquisizione_unificata_csv"]).is_file() else None
    )
    atomic_write_json(path, payload)

def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Acquisisce screenshot e metadati DOM/CSS nella stessa sessione Playwright; "
            "produce un solo CSV master e un manifest JSON."
        )
    )
    parser.add_argument("--input-csv", type=Path, default=INPUT_CSV)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR,
                        help="Cartella screenshot (default: screenshot_universita)")
    parser.add_argument("--metadata-dir", type=Path, default=METADATA_OUTPUT_DIR,
                        help="Cartella JSON metadati (default: metadati_testo_dom_css)")
    parser.add_argument(
        "--report-csv", type=Path, default=REPORT_CSV,
        help="Unico CSV master di acquisizione (default: 02_acquisizione/report_acquisizione_unificata.csv)",
    )
    parser.add_argument("--run-metadata-json", type=Path, default=RUN_METADATA_JSON)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--filter-ateneo", default=None)
    parser.add_argument(
        "--merge-existing-report", action="store_true",
        help="Aggiorna solo gli ID elaborati nel CSV master esistente, preservando tutte le altre righe. "
             "Usare con --filter-ateneo per il recupero incrementale di Salerno.",
    )
    parser.add_argument("--condition", default=BASE_VISUAL_CONDITION,
                        choices=["tricromia"],
                        help="Condizione base dello screenshot; per questa pipeline: tricromia")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit deve essere >= 1")
    if args.merge_existing_report and not args.filter_ateneo:
        parser.error("--merge-existing-report richiede --filter-ateneo per evitare aggiornamenti accidentali del master")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.verbose:
        import logging
        logging.basicConfig(level=logging.DEBUG, format="%(asctime)s [%(levelname)s] %(message)s")

    if not args.input_csv.is_file():
        print(f"[ERRORE] File non trovato: {args.input_csv.resolve()}", file=sys.stderr)
        return 1

    df = pd.read_csv(args.input_csv, sep=CSV_SEPARATOR, dtype=str,
                     encoding="utf-8-sig").fillna("")
    missing = {"Nome", "Sito_Web"} - set(df.columns)
    if missing:
        print(f"[ERRORE] Colonne mancanti nel CSV: {sorted(missing)}", file=sys.stderr)
        return 1

    # Mantiene l'ordine e la numerazione originaria dell'elenco; il filtro non rinumera gli atenei.
    if args.filter_ateneo:
        df = df[df["Nome"].astype(str).str.contains(args.filter_ateneo, case=False, na=False)]
    if args.limit is not None:
        df = df.head(args.limit)
    if df.empty:
        print("[ERRORE] Nessun ateneo selezionato.", file=sys.stderr)
        return 1
    previous_run_metadata = None
    if args.merge_existing_report:
        if args.run_metadata_json.is_file():
            try:
                previous_run_metadata = json.loads(args.run_metadata_json.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"[ERRORE] Manifest JSON precedente non leggibile: {exc}. Nessun file modificato.", file=sys.stderr)
                return 1
        if len(df) != 1:
            print("[ERRORE] Modalità merge: selezionare un solo ateneo (ID 48). Nessun file modificato.", file=sys.stderr)
            return 1
        selected_index = df.index[0]
        selected_number = str(int(selected_index) + 1).zfill(max(2, len(str(len(pd.read_csv(args.input_csv, sep=CSV_SEPARATOR, dtype=str, encoding="utf-8-sig"))))))
        selected_name = str(df.iloc[0]["Nome"]).strip()
        selected_url = str(df.iloc[0]["Sito_Web"]).strip()
        try:
            if not is_salerno_target_record(selected_number, selected_name, selected_url):
                raise ValueError("La modalità merge è riservata all'Università degli Studi di Salerno (ID 48).")
            if not args.report_csv.is_file():
                raise FileNotFoundError(f"CSV master da aggiornare non trovato: {args.report_csv}")
            existing_master = pd.read_csv(
                args.report_csv, sep=CSV_SEPARATOR, dtype=str, encoding="utf-8-sig"
            ).fillna("")
            if len(existing_master) != len(pd.read_csv(args.input_csv, sep=CSV_SEPARATOR, dtype=str, encoding="utf-8-sig")):
                raise ValueError(
                    "Il CSV master non contiene lo stesso numero di atenei del CSV di input. "
                    "Nessun aggiornamento incrementale eseguito."
                )
            if "Numero" not in existing_master.columns:
                raise ValueError("Il CSV master esistente non contiene la colonna Numero.")
            existing_ids = existing_master["Numero"].astype(str).str.strip().str.zfill(2)
            if existing_ids.duplicated().any() or (existing_ids == SALERNO_TARGET_NUMBER).sum() != 1:
                raise ValueError("Il CSV master deve avere ID univoci e una sola riga 48.")
        except Exception as exc:
            print(f"[ERRORE] {exc} Nessun file modificato.", file=sys.stderr)
            return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.metadata_dir.mkdir(parents=True, exist_ok=True)
    total = len(df)
    total_master = max(1, int(pd.read_csv(args.input_csv, sep=CSV_SEPARATOR, dtype=str,
                                         encoding="utf-8-sig").shape[0]))
    width = max(2, len(str(total_master)))
    records: list[dict] = []
    session_id = datetime.now(timezone.utc).strftime("batch_%Y%m%dT%H%M%SZ_") + uuid.uuid4().hex[:8]
    started_utc = datetime.now(timezone.utc)

    print(f"Avvio acquisizione unificata di {total} siti - {datetime.now():%Y-%m-%d %H:%M:%S}")
    print(f"Condizione visiva base: {BASE_VISUAL_CONDITION}")
    print("Screenshot e metadati saranno acquisiti nella stessa pagina Playwright.")
    print("Output tabellare: un solo CSV master + un manifest JSON.\n")

    browser_version = "non_disponibile"
    with sync_playwright() as playwright:
        browser = launch_browser(playwright)
        browser_version = browser.version
        try:
            for idx, row in df.iterrows():
                if not browser.is_connected():
                    print("    [AVVISO] Browser non connesso: riavvio di Chromium")
                    browser = launch_browser(playwright)
                    browser_version = browser.version

                number = str(int(idx) + 1).zfill(width)
                name = str(row["Nome"]).strip()
                raw_url = str(row["Sito_Web"]).strip()
                filename = f"{number}_{normalize_name(name)}.png"
                output_path = args.output_dir / filename
                metadata_path = args.metadata_dir / f"{output_path.stem}.json"
                acquisition_id = f"{number}_{normalize_name(name)}_{uuid.uuid4().hex[:10]}"

                # Evita che file di una precedente esecuzione vengano scambiati
                # per risultati della sessione corrente in caso di errore.
                output_path.unlink(missing_ok=True)
                metadata_path.unlink(missing_ok=True)

                print(f"[{number}/{total_master}] {name} -> {raw_url}")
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
                    "Larghezza_Screenshot_px": "",
                    "Altezza_Screenshot_px": "",
                    "Layout_Sbloccato": "",
                    "Elementi_Rivelati": "",
                    "Anti_Bot_Rilevato": "",
                    "Cookie_Banner": "",
                    "Messaggio_Errore": "",
                    "Dettaglio_Tentativi": "",
                    "Timestamp_Record_UTC": "",
                    "Timestamp_Screenshot_UTC": "",
                    "Timestamp_Metadata_Inizio_UTC": "",
                    "Timestamp_Metadata_Fine_UTC": "",
                    "Timestamp_JSON_UTC": "",
                    "SHA256_Screenshot": "",
                    "Acquisition_ID": acquisition_id,
                    "Session_ID": session_id,
                    "Condizione_Visiva_Base": BASE_VISUAL_CONDITION,
                    "File_Metadata": "",
                    "Stato_Metadata": "NOT_STARTED",
                    "Nodi_Testuali_DOM": 0,
                    "Metadati_DOM_Troncati": "",
                    "Nodi_Testuali_Shadow_DOM": 0,
                    "ShadowRoot_Aperti": 0,
                    "Pseudo_Elementi_CSS": 0,
                    "Iframe": 0,
                    "Durata_Metadata_s": "",
                    "Errore_Metadata": "",
                }

                if not raw_url:
                    record["Messaggio_Errore"] = "URL mancante nel CSV"
                    record["Stato_Metadata"] = "NOT_RUN"
                    print("    [AVVISO] URL mancante nel CSV")
                else:
                    try:
                        outcome = acquire_with_retries(
                            browser, raw_url, output_path,
                            metadata_output_dir=args.metadata_dir,
                            acquisition_id=acquisition_id,
                            session_id=session_id,
                            numero=number,
                            nome=name,
                        )
                    except Exception as exc:  # rete di sicurezza per singolo ateneo
                        outcome = {
                            "ok": False, "result": None, "attempts": 0,
                            "fallback": False, "log": [], "error": short_error(exc)
                        }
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
                            "Larghezza_Screenshot_px": res.image_width,
                            "Altezza_Screenshot_px": res.image_height,
                            "Layout_Sbloccato": res.layout_unlocked,
                            "Elementi_Rivelati": res.revealed,
                            "Anti_Bot_Rilevato": "YES" if res.bot_challenge else "NO",
                            "Cookie_Banner": res.cookie_status,
                            "File_Metadata": res.metadata_file,
                            "Stato_Metadata": res.metadata_status,
                            "Nodi_Testuali_DOM": res.metadata_text_runs,
                            "Metadati_DOM_Troncati": (
                                "YES" if res.metadata_text_runs_truncated else "NO"
                            ) if res.metadata_snapshot_completed_utc and res.metadata_status != "EXTRACTION_FAILED" else "",
                            "Nodi_Testuali_Shadow_DOM": res.metadata_shadow_text_runs,
                            "ShadowRoot_Aperti": res.metadata_shadow_roots,
                            "Pseudo_Elementi_CSS": res.metadata_pseudo_elements,
                            "Iframe": res.metadata_iframes,
                            "Durata_Metadata_s": res.metadata_seconds,
                            "Errore_Metadata": res.metadata_error,
                            "Timestamp_Screenshot_UTC": res.screenshot_completed_utc,
                            "Timestamp_Metadata_Inizio_UTC": res.metadata_snapshot_started_utc,
                            "Timestamp_Metadata_Fine_UTC": res.metadata_snapshot_completed_utc,
                            "Timestamp_JSON_UTC": res.metadata_json_saved_utc,
                            "SHA256_Screenshot": res.screenshot_sha256,
                        })
                        print(
                            f"    OK [{res.method}] {res.image_size} | "
                            f"cookie: {res.cookie_status} | "
                            f"DOM: {res.metadata_text_runs} | "
                            f"Shadow DOM: {res.metadata_shadow_text_runs} | "
                            f"metadata: {res.metadata_status}"
                        )
                    else:
                        record["Messaggio_Errore"] = outcome["error"]
                        record["Stato_Metadata"] = "SCREENSHOT_NOT_SUCCESS"
                        print(f"    [FALLITO] {name}: {outcome['error'][:120]}")
                        if output_path.exists():
                            output_path.unlink(missing_ok=True)

                record["Timestamp_Record_UTC"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                records.append(record)
        finally:
            try:
                browser.close()
            except PlaywrightError:
                pass

    # Unico registro operativo: contiene sia i dati di acquisizione screenshot
    # sia le statistiche e gli stati dell'estrazione DOM/CSS.
    report_columns = [
        "Numero", "Nome", "Sito_Web", "URL_Finale", "File", "File_Metadata",
        "Esito", "Stato_Metadata", "Tentativi", "Fallback_Schema",
        "Metodo_Screenshot", "Screenshot_Troncato", "Altezza_Pagina_px",
        "Larghezza_Screenshot_px", "Altezza_Screenshot_px",
        "Layout_Sbloccato", "Elementi_Rivelati", "Anti_Bot_Rilevato",
        "Cookie_Banner", "Messaggio_Errore", "Dettaglio_Tentativi",
        "Timestamp_Record_UTC", "Timestamp_Screenshot_UTC", "Timestamp_Metadata_Inizio_UTC",
        "Timestamp_Metadata_Fine_UTC", "Timestamp_JSON_UTC", "SHA256_Screenshot",
        "Acquisition_ID", "Session_ID", "Condizione_Visiva_Base",
        "Nodi_Testuali_DOM", "Metadati_DOM_Troncati", "Nodi_Testuali_Shadow_DOM", "ShadowRoot_Aperti",
        "Pseudo_Elementi_CSS", "Iframe", "Durata_Metadata_s", "Errore_Metadata",
    ]
    run_report = pd.DataFrame(records).reindex(columns=report_columns)
    if args.merge_existing_report:
        try:
            report = merge_report_by_number(args.report_csv, run_report, expected_rows=total_master)
        except Exception as exc:
            print(f"[ERRORE] Aggiornamento del CSV master non riuscito: {exc}", file=sys.stderr)
            return 2
        print(
            f"[MERGE] CSV master aggiornato: {len(run_report)} riga/e sostituita/e; "
            f"{len(report)} atenei totali conservati."
        )
    else:
        report = run_report
    atomic_write_csv(report, args.report_csv)

    finished_utc = datetime.now(timezone.utc)
    write_run_metadata(
        args.run_metadata_json,
        session_id=session_id,
        started_utc=started_utc,
        finished_utc=finished_utc,
        input_csv=args.input_csv,
        report_csv=args.report_csv,
        screenshot_dir=args.output_dir,
        metadata_dir=args.metadata_dir,
        browser_version=browser_version,
        records=records,
        run_parameters={
            "input_csv": str(args.input_csv),
            "screenshot_dir": str(args.output_dir),
            "metadata_dir": str(args.metadata_dir),
            "report_csv": str(args.report_csv),
            "limit": args.limit,
            "filter_ateneo": args.filter_ateneo,
            "condition": args.condition,
            "merge_existing_report": bool(args.merge_existing_report),
            "master_report_rows_after_merge": len(report),
            "records_processed_in_current_session": len(run_report),
        },
    )
    if args.merge_existing_report and previous_run_metadata:
        consolidate_incremental_run_metadata(
            args.run_metadata_json,
            previous_run_metadata,
            report,
            input_csv=args.input_csv,
            screenshot_dir=args.output_dir,
            current_session_id=session_id,
            current_finished_utc=finished_utc,
        )

    ok = int((run_report["Esito"] == "SUCCESS").sum())
    metadata_ok = int(((run_report["Esito"] == "SUCCESS") & (run_report["Stato_Metadata"] == "SUCCESS")).sum())
    revealed_pages = int(pd.to_numeric(run_report["Elementi_Rivelati"], errors="coerce").fillna(0).gt(0).sum())
    not_1920 = run_report[(run_report["Esito"] == "SUCCESS") &
                          (pd.to_numeric(run_report["Larghezza_Screenshot_px"], errors="coerce") != MAX_WIDTH_PX)]
    unlocked_report = run_report[run_report["Layout_Sbloccato"].astype(str).str.startswith("YES")]

    print("\n" + "=" * 72)
    print(f"Screenshot acquisiti nella sessione: {ok}/{len(run_report)}; falliti: {len(run_report) - ok}.")
    print(f"Metadati esportati: {metadata_ok}/{ok}; non completati: {ok - metadata_ok}.")
    print(f"  - recuperati con fallback schema : {int(((run_report['Esito'] == 'SUCCESS') & (run_report['Fallback_Schema'] == 'YES')).sum())}")
    print(f"  - acquisiti con TILED             : {int((run_report['Metodo_Screenshot'] == 'TILED').sum())}")
    print(f"  - acquisiti con CAPPED_VIEWPORT   : {int((run_report['Metodo_Screenshot'] == 'CAPPED_VIEWPORT').sum())}")
    print(f"  - screenshot troncati             : {int((run_report['Screenshot_Troncato'] == 'YES').sum())}")
    print(f"  - layout fullscreen sbloccati     : {len(unlocked_report)}")
    print(f"  - pagine con scroll-reveal        : {revealed_pages}")
    print(f"  - larghezza diversa da 1920 px    : {len(not_1920)}")
    print(f"  - possibili sfide anti-bot        : {int((run_report['Anti_Bot_Rilevato'] == 'YES').sum())}")
    print(f"  - nodi DOM testuali estratti      : {int(pd.to_numeric(run_report['Nodi_Testuali_DOM'], errors='coerce').fillna(0).sum())}")
    print(f"  - nodi Shadow DOM estratti        : {int(pd.to_numeric(run_report['Nodi_Testuali_Shadow_DOM'], errors='coerce').fillna(0).sum())}")

    failed = run_report[run_report["Esito"] == "FAILED"]
    if not failed.empty:
        print("\nAtenei non acquisiti:")
        for _, row in failed.iterrows():
            print(f"  {row['Numero']} {row['Nome']}: {str(row['Messaggio_Errore'])[:120]}")
    metadata_failed = run_report[(run_report["Esito"] == "SUCCESS") & (run_report["Stato_Metadata"] != "SUCCESS")]
    if not metadata_failed.empty:
        print("\nAtenei con screenshot valido ma metadati non completati:")
        for _, row in metadata_failed.iterrows():
            print(f"  {row['Numero']} {row['Nome']}: {row['Stato_Metadata']} - {row['Errore_Metadata']}")

    legacy_reports = [Path("report_download_screenshot.csv"), Path("report_metadati_testo.csv")]
    legacy_existing = [item for item in legacy_reports if item.exists() and item.resolve() != args.report_csv.resolve()]
    if legacy_existing:
        print("\n[NOTA] Sono presenti CSV legacy di esecuzioni precedenti, non aggiornati da questo modulo:")
        for legacy_path in legacy_existing:
            print(f"  - {legacy_path.resolve()}")
        print("  Dopo aver verificato il nuovo CSV master, archivia o rimuovi manualmente i file legacy.")

    print(f"\nScreenshot: {args.output_dir.resolve()}")
    print(f"Metadati:   {args.metadata_dir.resolve()}")
    print(f"CSV master: {args.report_csv.resolve()}")
    print(f"Manifest:   {args.run_metadata_json.resolve()}")
    return 0 if len(failed) == 0 and len(metadata_failed) == 0 else 2


if __name__ == "__main__":
    sys.exit(main())

