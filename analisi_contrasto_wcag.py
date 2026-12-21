#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Modulo 4: Analisi raster del contrasto con integrazione tipografica DOM/CSS.

Rileva le regioni testuali sugli screenshot originali tramite PaddleOCR
(PP-OCRv6), stima il contrasto locale sui pixel e associa le regioni OCR ai
metadati tipografici DOM/CSS prodotti da `acquisizione_screenshot_metadati.py`.
La dimensione e il peso del font, quando l'associazione è sufficientemente
attendibile, determinano la soglia operativa WCAG 1.4.3 applicabile alla regione.
Le stesse geometrie OCR e le stesse informazioni tipografiche sono riutilizzate
sulle tre simulazioni Machado.

Input previsti (coerenti con i tre moduli esistenti):
  - 02_acquisizione/report_acquisizione_unificata.csv
  - 02_acquisizione/screenshot_universita/<File>                         (visione tricromatica)
  - 03_simulazione/simulazione_vista_daltonismo/protanopia/<File>
  - 03_simulazione/simulazione_vista_daltonismo/deuteranopia/<File>
  - 03_simulazione/simulazione_vista_daltonismo/tritanopia/<File>

Output:
  - 04_analisi_contrasto/{tricromia,protanopia,deuteranopia,tritanopia}/<File>
  - 04_analisi_contrasto/report_contrasto.csv
  - 04_analisi_contrasto/report_contrasto.meta.json

Metodo operativo:
  1. PaddleOCR PP-OCRv6 rileva le regioni testuali una sola volta sull'originale.
  2. Per il testo ruotato di 90/270 gradi si esegue, facoltativamente, una seconda
     analisi delle sole fasce laterali; non si ruota l'intera homepage.
  3. Il preprocessing (CLAHE in luminanza LAB e, facoltativamente, variante
     invertita per testo chiaro) è applicato esclusivamente agli input OCR.
     I poligoni sono rimappati alle coordinate originali e deduplicati tra varianti.
  4. Le stesse geometrie vengono riutilizzate, senza ri-eseguire OCR, sulle tre
     immagini Machado. Il contrasto è sempre misurato sui PNG non alterati.
  5. Quando disponibile, dt_polys conserva anche regioni rilevate dal detector ma
     non trascritte dal recognizer: sono marcate come candidati non riconosciuti.
  6. Dopo la deduplicazione, il filtro anti-icone protegge le regioni realmente
     allungate in verticale e le sigle composte note; la sola provenienza da una
     scansione ruotata non protegge piccoli box quadrati. Le esclusioni restano tracciate.
  7. La luminanza è calcolata in sRGB linearizzato (IEC 61966-2-1). La polarità viene
     stimata confrontando le code scure/chiare della distribuzione nella regione OCR;
     i tratti sono poi isolati e il fondo sottostante ricostruito localmente con inpainting.
  8. Ogni regione OCR misurabile contribuisce al massimo una volta per condizione.

Limiti scientifici fondamentali:
  Il metodo integra screenshot e DOM/CSS, ma non costituisce una certificazione
  automatica di conformità WCAG 1.4.3. Le regioni OCR con associazione DOM affidabile
  usano la soglia corrispondente alla dimensione tipografica recuperata. Tutte le
  violazioni sotto soglia prive di associazione tipografica DOM affidabile o ambigue
  sono evidenziate con bordo verde di revisione manuale: rosso per CR <3.0 e arancione
  provvisorio per 3.0<=CR<4.5. Per i casi rossi la revisione riguarda l'associazione
  DOM, non la dimensione, poiché CR <3.0 è insufficiente anche per il testo grande.
  Una differenza dell'altezza complessiva del documento non annulla globalmente i
  metadati: offset verticali locali sono stimati da ancore OCR-DOM testualmente
  affidabili, senza imporre uno shift globale. Il matching richiede coerenza testuale
  e geometrica; le classi DOM tipograficamente nascoste sono escluse. Logotipi,
  immagini di testo, pseudo-elementi,
  canvas, iframe e contenuti dinamici richiedono comunque una revisione specifica.
  La classificazione usa la mediana dei rapporti locali; p10 e p90 restano indicatori
  di variabilità. Le soglie 4.5:1 e 3:1 derivano da WCAG 1.4.3; score e matching
  OCR-DOM sono euristiche implementative del progetto, non criteri normativi.

Dipendenze:
  pip install numpy pandas pillow opencv-python-headless paddleocr "paddlepaddle>=3.2.0,<3.3.0"

L'API utilizzata è quella di PaddleOCR 3.x (PaddleOCR.predict). Il modulo inizializza
un solo motore OCR per l'intera esecuzione. I risultati vengono salvati cumulativamente
a gruppi di dimensione configurabile (default 5), con checkpoint per la ripresa. 
Le homepage sono analizzate a tasselli sovrapposti per mantenere leggibili i caratteri 
senza ridurre tutta la pagina al lato massimo.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import logging
import math
import os
import platform
import re
import shutil
import sys
import time
import tempfile
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from importlib import metadata
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import cv2
import numpy as np
import pandas as pd
from PIL import Image, ImageCms, ImageDraw, ImageFile

# Gli screenshot del progetto sono file locali generati dalla pipeline stessa e
# possono essere molto alti (p.es. 1920x50.000 px). Disabilitare il limite di
# decompression bomb di Pillow ed evitare la lettura di immagini troncate impedisce
# interruzioni spurie su pagine full-page molto estese in verticale.
Image.MAX_IMAGE_PIXELS = None
ImageFile.LOAD_TRUNCATED_IMAGES = False

LOG = logging.getLogger("analisi_contrasto_wcag")

# -----------------------------------------------------------------------------
# Convenzioni e costanti
# -----------------------------------------------------------------------------
# Percorsi predefiniti allineati agli output dei moduli precedenti
# (acquisizione screenshot, simulazione CVD Machado et al., report e
# cartelle di diagnostica visiva e tabellare).
DEFAULT_REPORT = Path("02_acquisizione/report_acquisizione_unificata.csv")
DEFAULT_INPUT_DIR = Path("02_acquisizione/screenshot_universita")
DEFAULT_SIMULATION_DIR = Path("03_simulazione/simulazione_vista_daltonismo")
DEFAULT_SIMULATION_MANIFEST = Path("03_simulazione/report_simulazione.csv")
DEFAULT_OUTPUT_DIR = Path("04_analisi_contrasto")
DEFAULT_SUMMARY = Path("04_analisi_contrasto/report_contrasto.csv")
DEFAULT_METADATA = Path("04_analisi_contrasto/report_contrasto.meta.json")
DEFAULT_TEXT_METADATA_DIR = Path("02_acquisizione/metadati_testo_dom_css")

CSV_SEPARATOR = ";"
SEPARATOR_CANDIDATES = (";", ",", "\t")
REQUIRED_REPORT_COLUMNS = {"Nome", "File", "Esito"}

# Condizioni visive confrontate: tricromia e simulazioni delle tre principali
# forme di deficit della visione dei colori.
CONDITIONS = ("tricromia", "protanopia", "deuteranopia", "tritanopia")
SIMULATED_CONDITIONS = ("protanopia", "deuteranopia", "tritanopia")

# Soglie tipografiche WCAG 1.4.3 espresse in CSS px (96 CSS px = 1 in).
LARGE_TEXT_18PT_CSS_PX = 24.0
LARGE_TEXT_14PT_BOLD_CSS_PX = 14.0 * 96.0 / 72.0

# Parametri di associazione OCR-DOM. Sono criteri euristici del progetto,
# non soglie normative WCAG; i casi incerti restano esplicitamente non risolti.
DOM_SPATIAL_CELL_PX = 512
DOM_MATCH_MIN_SCORE = 0.48
DOM_MATCH_NEAR_TIE = 0.06
# Copertura minima OCR coperta da un singolo text node DOM esatto per
# prevalere su candidati aggregati concorrenti. Euristica interna, non WCAG.
DOM_EXACT_RUN_MIN_GEOMETRY = 0.65
DOM_MATCH_MIN_TEXT_SIMILARITY = 0.78

# Recupero controllato dei nodi DOM il cui testo va a capo in più rect.
# Il text_run conserva il testo completo, mentre ogni getClientRects()
# descrive una singola riga: il box OCR può quindi contenere solo una
# sottosequenza di parole del nodo. Questi parametri si applicano SOLO
# ai nodi con almeno due rect e non abbassano il matching dei nodi semplici.
DOM_MULTILINE_QUERY_PAD_PX = 42.0
DOM_MULTILINE_MAX_VERTICAL_GAP_PX = 34.0
DOM_MULTILINE_MIN_HORIZONTAL_COVERAGE = 0.58
DOM_MULTILINE_MAX_LEFT_EDGE_DELTA_PX = 32.0
DOM_MULTILINE_MIN_TEXT_SCORE = 0.90
DOM_MULTILINE_MIN_GEOMETRY_SCORE = 0.35
DOM_MULTILINE_MIN_OVERRIDE_GEOMETRY = 0.42

# Registrazione geometrica screenshot/DOM. Le visite separate possono produrre
# spostamenti verticali locali (slider, contenuti asincroni, font o blocchi dinamici).
# Gli offset sono stimati da ancore OCR-DOM testualmente forti e orizzontalmente
# coerenti; non viene applicato un offset globale alla pagina.
DOM_ALIGNMENT_MAX_DELTA_PX = 180.0
DOM_ALIGNMENT_LOCAL_RADIUS_PX = 700.0
DOM_ALIGNMENT_FALLBACK_RADIUS_PX = 1_200.0
DOM_ALIGNMENT_MIN_ANCHORS = 3
DOM_ALIGNMENT_MIN_TEXT_SCORE = 0.90
DOM_ALIGNMENT_MIN_HORIZONTAL_OVERLAP = 0.40
DOM_ALIGNMENT_MIN_ANCHOR_MARGIN = 0.04
DOM_ALIGNMENT_MIN_TEXT_LENGTH = 7
# Tolleranza adattiva per ancore testuali esatte quando DOM e screenshot hanno altezze diverse.
DOM_ALIGNMENT_HEIGHT_MISMATCH_MARGIN_PX = 180.0
DOM_ALIGNMENT_MAX_HEIGHT_MISMATCH_ANCHOR_DY_PX = 900.0

# Classi comunemente impiegate per testo solo per screen reader / accessibilità.
# Non devono essere usate per attribuire la tipografia di testo visivamente
# riconosciuto nello screenshot, perché il loro rettangolo DOM può non descrivere
# l'area effettivamente dipinta.
DOM_NONVISUAL_TEXT_CLASSES = frozenset({
    "visually-hidden", "visually-hidden-focusable", "visuallyhidden",
    "sr-only", "sr-only-focusable", "screen-reader-only",
    "screenreader-only", "screen-reader-text", "element-invisible",
    "u-visually-hidden",
})

# LUT esatta per i valori sRGB codificati a 8 bit: applica la funzione di
# trasferimento inversa IEC 61966-2-1 (linearizzazione del gamma sRGB) una sola
# volta per tutti i 256 livelli possibili, evitando il ricalcolo esponenziale
# pixel per pixel durante l'analisi delle 61 homepage su quattro condizioni.
_SRGB8 = np.arange(256, dtype=np.float64) / 255.0
SRGB_TO_LINEAR_LUT = np.where(
    _SRGB8 <= 0.04045,
    _SRGB8 / 12.92,
    ((_SRGB8 + 0.055) / 1.055) ** 2.4,
)
# Pesi della luminanza relativa (asse Y nello spazio CIE XYZ / specifiche WCAG 2.x)
# per lo spazio colore sRGB, calcolati a partire dalle cromaticità primarie.
LUMINANCE_WEIGHTS = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)

# Colori diagnostici RGBA. Alpha viene fuso sull'immagine originale.
OVERLAY_COLORS = {
    "grave": (226, 45, 50, 105),      # rosso semitrasparente
    "base": (255, 145, 0, 105),       # arancione semitrasparente
}
OUTLINE_COLORS = {
    "grave": (190, 20, 28, 230),
    "base": (210, 105, 0, 230),
}
# Il bordo verde identifica una regione sotto soglia per la quale non è stata
# recuperata una classificazione tipografica DOM affidabile. Non significa,
# da solo, che il testo sia incorporato in un'immagine: può anche dipendere da
# contenuti dinamici, mismatch geometrico, iframe o limiti dell'OCR/DOM.
GREEN_REVIEW_OUTLINE = (0, 170, 80, 255)

# Avvertenza metodologica standard allegata ai risultati per ricordare che il
# solo livello pixel/OCR non può certificare le eccezioni previste da WCAG 2.1
# (come logotipi, marchi o elementi puramente decorativi).
LOGO_TEXT_NOTE = (
    "Possibili logotipi, marchi, testo decorativo o testo raster in immagini: "
    "l'OCR non determina autonomamente le esclusioni WCAG. Verificare manualmente."
)

# Token corti spesso prodotti dal recognizer su icone social/UI o forme circolari.
# Sono esclusi solo se il box è quasi quadrato e rimane entro --icon-text-max-size.
ICON_LIKE_TOKENS = frozenset({
    "o", "0", "i", "l", "1", "x", "f", "in", "ig", "fb", "li", "yt", "tw",
})
ICON_NOISE_GLYPHS = frozenset({"o", "0", "i", "l", "1", "x", "f"})


class OCRUnavailableError(RuntimeError):
    """PaddleOCR non installato o API non compatibile."""


class InputDataError(RuntimeError):
    """Report o dataset d'ingresso non valido."""


class Condition(str, Enum):
    """Enumerazione delle condizioni visive (originale e simulazioni CVD)."""
    TRICROMIA = "tricromia"
    PROTANOPIA = "protanopia"
    DEUTERANOPIA = "deuteranopia"
    TRITANOPIA = "tritanopia"


@dataclass
class OCRRegion:
    """Regione testuale OCR riportata nelle coordinate dello screenshot originale."""
    index: int
    text: str
    confidence: float
    polygon: list[list[float]]
    source: str = "normal"
    preprocess_variant: str = "original"
    recognized: bool = True

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        """Restituisce il rettangolo assi-allineato (x0, y0, x1, y1) che circoscrive il poligono."""
        pts = np.asarray(self.polygon, dtype=np.float64)
        x0 = int(math.floor(float(pts[:, 0].min())))
        y0 = int(math.floor(float(pts[:, 1].min())))
        x1 = int(math.ceil(float(pts[:, 0].max())))
        y1 = int(math.ceil(float(pts[:, 1].max())))
        return x0, y0, x1, y1


@dataclass
class ContrastEstimate:
    """Esito della stima raster del rapporto di contrasto su una singola regione."""
    status: str
    contrast_ratio: Optional[float] = None
    contrast_median: Optional[float] = None
    foreground_luminance: Optional[float] = None
    background_luminance: Optional[float] = None
    polarity: str = ""
    core_pixels: int = 0
    core_fraction: Optional[float] = None
    contrast_p10: Optional[float] = None
    contrast_p90: Optional[float] = None
    note: str = ""

    def classification(self, severe_threshold: float, base_threshold: float) -> str:
        """Assegna la classe operativa di screening in base alle soglie configurate.

        In assenza di informazioni DOM/CSS sulla dimensione tipografica effettiva,
        un rapporto < severe_threshold (default 3.0) è critico anche per il testo
        grande, mentre valori in [severe_threshold, base_threshold) (default 3.0–<4.5)
        richiedono attenzione perché conformi solo se il testo è "grande" secondo WCAG.
        """
        if self.status != "MEASURABLE" or self.contrast_ratio is None:
            return "non_misurabile"
        if self.contrast_ratio < severe_threshold:
            return "grave"
        if self.contrast_ratio < base_threshold:
            return "base"
        return "conforme_soglia_operativa"


@dataclass
class UniversityResult:
    """Riepilogo strutturato dell'analisi per ciascun ateneo del dataset."""
    numero: str
    nome: str
    file_name: str
    acquisition_status: str
    status: str = "PENDING"
    elapsed_seconds: float = 0.0
    ocr_region_count: int = 0
    measurable: dict[str, int] = field(default_factory=dict)
    ambiguous: dict[str, int] = field(default_factory=dict)
    grave: dict[str, int] = field(default_factory=dict)
    base: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ocr_stats: dict[str, Any] = field(default_factory=dict)
    region_details_file: str = ""
    typography_unresolved: dict[str, int] = field(default_factory=dict)
    green_border: dict[str, int] = field(default_factory=dict)
    grave_dom: dict[str, int] = field(default_factory=dict)
    grave_non_dom: dict[str, int] = field(default_factory=dict)
    base_dom: dict[str, int] = field(default_factory=dict)
    base_non_dom: dict[str, int] = field(default_factory=dict)
    dom_matched: int = 0
    dom_ambiguous: int = 0
    dom_unmatched: int = 0
    dom_metadata_status: str = "NOT_CHECKED"
    dom_text_runs_truncated: bool = False
    dom_alignment_anchors: int = 0
    dom_alignment_offset_median_px: float = 0.0
    dom_alignment_offset_max_abs_px: float = 0.0
    dom_style_proxy: int = 0


@dataclass(frozen=True)
class DOMTextFragment:
    """Frammento geometrico di un nodo testuale DOM, in coordinate screenshot."""
    run_index: int
    text: str
    normalized_text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size_class: str
    font_size_css_px: Optional[float]
    font_weight: Optional[float]
    tag_name: str
    selector_path: str
    alignment_offset_px: float = 0.0
    role_signature: str = ""
    component_signature: str = ""
    parent_signature: str = ""
    element_classes: tuple[str, ...] = ()
    source_type: str = "DOM_TEXT_NODE"


class DOMTypographyIndex:
    """Indice spaziale leggero per interrogare i frammenti DOM vicini a un box OCR."""

    def __init__(
        self,
        fragments: list[DOMTextFragment],
        cell_size: int = DOM_SPATIAL_CELL_PX,
        screenshot_width: Optional[int] = None,
        screenshot_height: Optional[int] = None,
        document_height: Optional[float] = None,
    ):
        self.fragments = fragments
        self.cell_size = max(64, int(cell_size))
        self.screenshot_width = screenshot_width
        self.screenshot_height = screenshot_height
        self.document_height = document_height
        self.grid: dict[int, list[int]] = {}
        self.fragments_by_run: dict[int, list[DOMTextFragment]] = {}
        for fragment in fragments:
            self.fragments_by_run.setdefault(fragment.run_index, []).append(fragment)
        self.run_fragment_counts = {key: len(value) for key, value in self.fragments_by_run.items()}
        for index, fragment in enumerate(fragments):
            first = math.floor(fragment.y0 / self.cell_size)
            last = math.floor(max(fragment.y0, fragment.y1 - 1e-6) / self.cell_size)
            # Un frammento molto alto può attraversare molte celle: il limite
            # mantiene contenuta la memoria senza impedirne l'associazione.
            if last - first > 256:
                last = first + 256
            for cell in range(first, last + 1):
                self.grid.setdefault(cell, []).append(index)

    def candidates(self, x0: float, y0: float, x1: float, y1: float) -> list[DOMTextFragment]:
        first = math.floor(y0 / self.cell_size)
        last = math.floor(max(y0, y1 - 1e-6) / self.cell_size)
        indices: set[int] = set()
        for cell in range(first, last + 1):
            indices.update(self.grid.get(cell, ()))
        output = []
        for index in indices:
            item = self.fragments[index]
            if item.x1 > x0 and item.x0 < x1 and item.y1 > y0 and item.y0 < y1:
                output.append(item)
        return output


# -----------------------------------------------------------------------------
# Utility di serializzazione, versioni e file atomici
# -----------------------------------------------------------------------------
def package_version(name: str) -> str:
    """Restituisce la versione installata del pacchetto Python o un segnaposto esplicito."""
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "non_installato"


def version_at_least(installed_version: str, minimum_version: str) -> bool:
    """Confronta versioni PEP 440, con fallback numerico se packaging non è disponibile."""
    if not installed_version or installed_version == "non_installato":
        return False

    try:
        from packaging.version import InvalidVersion, Version
        try:
            return Version(installed_version) >= Version(minimum_version)
        except InvalidVersion:
            return False
    except ImportError:
        # Fallback senza dipendenze aggiuntive: sufficiente per le versioni
        # numeriche ufficiali di PaddlePaddle (es. 3.2.0, 3.3.1, 4.0.0).
        installed_match = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?", installed_version)
        minimum_match = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?", minimum_version)
        if not installed_match or not minimum_match:
            return False
        installed = tuple(int(value or 0) for value in installed_match.groups())
        minimum = tuple(int(value or 0) for value in minimum_match.groups())
        return installed >= minimum


def json_safe(value: Any) -> Any:
    """Converte ricorsivamente tipi NumPy, Path, Enum e float non finiti in tipi JSON standard."""
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def atomic_write_text(path: Path, content: str) -> None:
    """Scrive un file di testo tramite file temporaneo e sostituzione atomica (os.replace).

    Garantisce che report, metadati e checkpoint non rimangano troncati o corrotti
    in caso di interruzione improvvisa durante una sessione batch lunga.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(content, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    """Calcola l'impronta SHA-256 di un file leggendolo a blocchi di dimensione fissa."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(chunk_size), b""):
            digest.update(block)
    return digest.hexdigest()


def configure_logging(verbose: bool) -> None:
    """Configura il logger del modulo con formattazione uniforme su stdout."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
        force=True,
    )


# -----------------------------------------------------------------------------
# Lettura del report di acquisizione
# -----------------------------------------------------------------------------
def read_acquisition_report(path: Path, separator: Optional[str] = None) -> pd.DataFrame:
    """Legge il CSV di acquisizione verificando il separatore e le colonne obbligatorie."""
    if not path.is_file():
        raise InputDataError(f"Report di acquisizione non trovato: {path.resolve()}")

    candidates = (separator,) if separator else SEPARATOR_CANDIDATES
    last_error: Optional[Exception] = None
    for sep in candidates:
        try:
            df = pd.read_csv(
                path,
                sep=sep,
                dtype=str,
                encoding="utf-8-sig",
                keep_default_na=False,
            )
        except (pd.errors.ParserError, UnicodeDecodeError, pd.errors.EmptyDataError) as exc:
            last_error = exc
            continue
        df.columns = [str(c).strip().replace("\ufeff", "") for c in df.columns]
        if REQUIRED_REPORT_COLUMNS.issubset(df.columns):
            LOG.info("Report letto con separatore %r: %d righe", sep, len(df))
            return df
    raise InputDataError(
        f"Impossibile leggere {path.name}: colonne richieste "
        f"{sorted(REQUIRED_REPORT_COLUMNS)}; ultimo errore: {last_error}"
    )


def read_simulation_manifest(
    path: Path, separator: Optional[str] = None
) -> Optional[dict[str, dict[str, str]]]:
    """Legge il manifesto Machado per evitare di usare output dichiarati FAILED.

    Se il file non esiste, la pipeline resta compatibile con dataset più vecchi e
    verifica comunque presenza e dimensioni delle immagini simulate.
    """
    if not path.is_file():
        LOG.warning(
            "Manifesto simulazioni non trovato (%s): verranno verificati solo file e dimensioni.",
            path,
        )
        return None

    candidates = (separator,) if separator else SEPARATOR_CANDIDATES
    required = {
        "File_Originale", "Stato_Protanopia", "Stato_Deuteranopia", "Stato_Tritanopia"
    }
    last_error: Optional[Exception] = None
    for sep in candidates:
        try:
            frame = pd.read_csv(
                path, sep=sep, dtype=str, encoding="utf-8-sig", keep_default_na=False
            )
        except (pd.errors.ParserError, UnicodeDecodeError, pd.errors.EmptyDataError) as exc:
            last_error = exc
            continue
        frame.columns = [str(c).strip().replace("\ufeff", "") for c in frame.columns]
        if required.issubset(frame.columns):
            result: dict[str, dict[str, str]] = {}
            for _, row in frame.iterrows():
                file_name = normalize_filename(row.get("File_Originale", ""))
                if not file_name:
                    continue
                result[file_name] = {
                    "protanopia": str(row.get("Stato_Protanopia", "")).strip().upper(),
                    "deuteranopia": str(row.get("Stato_Deuteranopia", "")).strip().upper(),
                    "tritanopia": str(row.get("Stato_Tritanopia", "")).strip().upper(),
                    "sha256": str(row.get("SHA256_Originale", "")).strip().lower(),
                }
            LOG.info("Manifesto Machado letto con separatore %r: %d righe", sep, len(frame))
            return result
    raise InputDataError(
        f"Manifesto simulazioni non interpretabile ({path}): colonne richieste "
        f"{sorted(required)}; ultimo errore: {last_error}"
    )


def normalize_filename(value: str) -> str:
    # Il report storico contiene solo nomi file, non percorsi. Path.name impedisce
    # di interpretare accidentalmente path assoluti o traversal.
    return Path(str(value).strip()).name


def build_rows(
    df: pd.DataFrame,
    limit: Optional[int],
    filter_name: Optional[str] = None,
) -> list[dict[str, str]]:
    """Costruisce i record, con filtro facoltativo per testare un singolo ateneo."""
    rows: list[dict[str, str]] = []
    for pos, row in df.iterrows():
        item = {
            "Numero": str(row.get("Numero", pos + 1)).strip() or str(pos + 1),
            "Nome": str(row.get("Nome", "")).strip(),
            "File": normalize_filename(str(row.get("File", ""))),
            "Esito": str(row.get("Esito", "")).strip().upper(),
        }
        if filter_name and filter_name.casefold() not in item["Nome"].casefold():
            continue
        rows.append(item)
    if limit is not None:
        rows = rows[:limit]
    return rows


# -----------------------------------------------------------------------------
# Gestione immagini e conversione sRGB
# -----------------------------------------------------------------------------
def image_dimensions(path: Path) -> tuple[int, int]:
    """Legge solo le dimensioni dall'header: non decodifica l'intero PNG."""
    with Image.open(path) as image:
        return image.size


def load_rgb_image(path: Path) -> Image.Image:
    """Apre un'immagine RGB, gestendo alpha/ICC senza copie superflue.

    Per un PNG RGB già sRGB si conserva l'oggetto Pillow decodificato e si chiude
    soltanto il file descriptor: il buffer pixel resta disponibile al chiamante.
    Gli altri formati vengono convertiti in una singola immagine RGB indipendente.
    """
    source = Image.open(path)
    image: Optional[Image.Image] = None
    try:
        icc_profile = source.info.get("icc_profile")
        has_alpha = "A" in source.getbands() or "transparency" in source.info

        if not has_alpha and source.mode == "RGB":
            image = source
            image.load()
            # I pixel sono interamente in memoria; si può chiudere il file senza
            # chiudere l'oggetto Image che verrà restituito.
            if getattr(source, "fp", None) is not None:
                source.fp.close()
                source.fp = None
        elif has_alpha:
            # L'eventuale canale alpha viene composto su sfondo bianco opaco prima di
            # passare all'analisi di luminanza, così i pixel risultanti riflettono
            # la resa visiva effettiva sullo schermo e non valori RGB premoltiplicati
            # o mascherati da trasparenza.
            rgba = source.convert("RGBA")
            alpha = rgba.getchannel("A")
            if alpha.getextrema()[0] < 255:
                background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                composed = Image.alpha_composite(background, rgba)
                image = composed.convert("RGB")
                composed.close()
                background.close()
            else:
                image = rgba.convert("RGB")
            rgba.close()
        else:
            image = source.convert("RGB")
    finally:
        if image is not source:
            source.close()

    assert image is not None
    # Se è presente un profilo ICC non sRGB, viene convertito in sRGB standard
    # affinché i coefficienti di luminanza e i rapporti di contrasto operino su
    # coordinate colorimetriche omogenee.
    if icc_profile:
        try:
            import io
            icc = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
            description = (ImageCms.getProfileDescription(icc) or "").lower()
            if "srgb" not in description:
                converted = ImageCms.profileToProfile(
                    image,
                    icc,
                    ImageCms.createProfile("sRGB"),
                    outputMode="RGB",
                    renderingIntent=ImageCms.Intent.PERCEPTUAL,
                )
                if converted is not image:
                    image.close()
                image = converted
        except (ImageCms.PyCMSError, OSError, ValueError) as exc:
            LOG.warning("Profilo ICC non convertito per %s: %s", path.name, exc)
    return image


def scaled_array_for_ocr(image: Image.Image, max_side: int) -> tuple[np.ndarray, float]:
    """Ridimensiona esplicitamente l'input OCR e restituisce il fattore di scala.

    L'immagine sorgente non viene mai modificata. La riduzione esplicita evita il
    messaggio automatico 'max_side_limit' e rende tracciabile la trasformazione.
    L'array prodotto è BGR, come richiesto dall'API PaddleOCR 3.x. Le coordinate dei
    poligoni OCR saranno divise per scale per tornare all'origine.
    """
    width, height = image.size
    scale = min(1.0, float(max_side) / float(max(width, height)))
    if scale < 1.0:
        new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
        resized = image.resize(new_size, Image.Resampling.LANCZOS)
    else:
        resized = image.copy()
    # PaddleOCR 3.x documenta ndarray in ordine BGR (convenzione OpenCV).
    # Pillow restituisce RGB: si converte esplicitamente, senza alterare l'immagine
    # originale utilizzata più avanti per la misurazione cromatica.
    rgb_array = np.asarray(resized, dtype=np.uint8)
    array = np.ascontiguousarray(cv2.cvtColor(rgb_array, cv2.COLOR_RGB2BGR))
    resized.close()
    return array, scale


def build_ocr_preprocessing_variants(
    bgr: np.ndarray,
    mode: str,
    clahe_clip_limit: float = 2.5,
    clahe_grid_size: int = 8,
) -> list[tuple[str, np.ndarray]]:
    """Genera varianti SOLO per OCR; non modifica mai l'array sorgente.

    ``off``: originale.
    ``clahe``: originale + CLAHE sul canale L dello spazio CIELAB.
    ``dual``: le due precedenti + immagine in scala di grigi invertita e
    equalizzata localmente, utile per rendere scuro il testo originariamente chiaro.

    Il CLAHE di OpenCV opera su una singola immagine a 8/16 bit. Applicarlo al solo
    canale L limita le alterazioni cromatiche; a e b rimangono invariati. La variante
    invertita è intenzionalmente acromatica: è un canale di detection supplementare,
    non un'immagine da misurare o mostrare come risultato.
    """
    if mode not in {"off", "clahe", "dual", "multi"}:
        raise ValueError(f"Modalità preprocessing OCR non valida: {mode}")
    source = np.asarray(bgr, dtype=np.uint8)
    if source.ndim != 3 or source.shape[2] != 3:
        raise ValueError(f"Input OCR BGR non valido: shape={source.shape}")

    variants: list[tuple[str, np.ndarray]] = [("original", source)]
    if mode == "off":
        return variants

    lab = cv2.cvtColor(source, cv2.COLOR_BGR2LAB)
    lightness, channel_a, channel_b = cv2.split(lab)
    clahe = cv2.createCLAHE(
        clipLimit=float(clahe_clip_limit),
        tileGridSize=(int(clahe_grid_size), int(clahe_grid_size)),
    )
    enhanced_l = clahe.apply(lightness)
    enhanced_lab = cv2.merge((enhanced_l, channel_a, channel_b))
    enhanced_bgr = cv2.cvtColor(enhanced_lab, cv2.COLOR_LAB2BGR)
    variants.append(("clahe_lab", np.ascontiguousarray(enhanced_bgr)))

    if mode in {"dual", "multi"}:
        gray = cv2.cvtColor(source, cv2.COLOR_BGR2GRAY)
        inverted = cv2.subtract(np.full_like(gray, 255), gray)
        enhanced_inverted = clahe.apply(inverted)
        light_text_bgr = cv2.cvtColor(enhanced_inverted, cv2.COLOR_GRAY2BGR)
        variants.append(("light_text_inverted_clahe", np.ascontiguousarray(light_text_bgr)))
        del gray, inverted, enhanced_inverted, light_text_bgr

    if mode == "multi":
        b_channel, g_channel, r_channel = cv2.split(source)
        enhanced_channels = cv2.merge((
            clahe.apply(b_channel),
            clahe.apply(g_channel),
            clahe.apply(r_channel),
        ))
        variants.append(("clahe_per_channel", np.ascontiguousarray(enhanced_channels)))
        del b_channel, g_channel, r_channel, enhanced_channels

    del lab, lightness, channel_a, channel_b, enhanced_l, enhanced_lab, enhanced_bgr
    return variants


def build_vertical_edge_inputs(
    image: Image.Image,
    edge_ratio: float,
    max_side: int,
) -> list[tuple[np.ndarray, float, str, int]]:
    """Crea due input OCR (90° e 270°) dalle sole fasce laterali.

    Le fasce sinistra/destra vengono ruotate e impilate. Per ogni input si conserva
    la scala e la trasformazione inversa per riportare i poligoni allo screenshot.
    Il costo è proporzionale alla larghezza delle fasce, non a tutta la pagina.
    """
    width, height = image.size
    edge_width = max(48, min(width // 3, int(round(width * edge_ratio))))
    left = image.crop((0, 0, edge_width, height))
    right = image.crop((width - edge_width, 0, width, height))
    outputs: list[tuple[np.ndarray, float, str, int]] = []
    gap = max(8, edge_width // 20)

    for direction, angle in (("ccw", 90), ("cw", -90)):
        left_rot = left.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        right_rot = right.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        # Le immagini ruotate sono (larghezza=H, altezza=edge_width); impilarle
        # verticalmente forma un'unica immagine con due bande ben separate.
        canvas = Image.new("RGB", (height, edge_width * 2 + gap), "white")
        canvas.paste(left_rot, (0, 0))
        canvas.paste(right_rot, (0, edge_width + gap))
        arr, scale = scaled_array_for_ocr(canvas, max_side)
        outputs.append((arr, scale, direction, gap))
        left_rot.close()
        right_rot.close()
        canvas.close()

    left.close()
    right.close()
    return outputs


# -----------------------------------------------------------------------------
# Adattatore PaddleOCR 3.x e normalizzazione dei risultati
# -----------------------------------------------------------------------------
class PaddleOCRAdapter:
    """Incapsula l'inizializzazione e l'inferenza di PaddleOCR 3.x (PP-OCRv6).

    Centralizza la configurazione del motore in modo che il resto della pipeline
    lavori su strutture dati normalizzate e indipendenti dalla forma specifica
    restituita dalla singola versione della libreria.
    """

    def __init__(
        self,
        tier: str,
        language: str,
        device: str,
        cpu_threads: int,
        rec_batch_size: int,
        max_side: int,
        min_confidence: float,
        det_thresh: float = 0.25,
        det_box_thresh: float = 0.45,
        enable_mkldnn: bool = True,
    ) -> None:
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise OCRUnavailableError(
                "PaddleOCR 3.x non è installato. Installare paddleocr e paddlepaddle "
                "nell'ambiente Python."
            ) from exc

        # PaddlePaddle 3.3.x può produrre anomalie numeriche con MKL-DNN attivo.
        # Manteniamo il valore richiesto su 3.2.x; da 3.3 in poi la disattivazione
        # è automatica e viene registrata nel manifest come configurazione effettiva.
        self.paddlepaddle_version = package_version("paddlepaddle")
        self.enable_mkldnn = bool(enable_mkldnn)
        if version_at_least(self.paddlepaddle_version, "3.3.0") and self.enable_mkldnn:
            self.enable_mkldnn = False
            LOG.warning(
                "PaddlePaddle %s rilevato: MKL-DNN è stato disattivato automaticamente "
                "per evitare anomalie numeriche su PaddlePaddle 3.3.x. Per tempi di "
                "esecuzione ottimali si consiglia il downgrade a "
                "paddlepaddle>=3.2.0,<3.3.0.",
                self.paddlepaddle_version,
            )

        model_suffix = "medium" if tier == "medium" else "small"
        kwargs = {
            "ocr_version": "PP-OCRv6",
            "lang": language,
            "text_detection_model_name": f"PP-OCRv6_{model_suffix}_det",
            "text_recognition_model_name": f"PP-OCRv6_{model_suffix}_rec",
            "use_doc_orientation_classify": False,
            "use_doc_unwarping": False,
            # Il classificatore ufficiale supporta 0°/180°, non 90°/270°.
            # Le rotazioni verticali sono gestite in modo mirato dalle fasce laterali.
            "use_textline_orientation": False,
            "device": device,
            "cpu_threads": cpu_threads,
            "enable_mkldnn": self.enable_mkldnn,
            "text_recognition_batch_size": rec_batch_size,
            "text_det_limit_side_len": max_side,
            "text_det_limit_type": "max",
            "text_det_thresh": det_thresh,
            "text_det_box_thresh": det_box_thresh,
            "text_rec_score_thresh": 0.0,
        }
        try:
            self.engine = PaddleOCR(**kwargs)
        except TypeError as exc:
            raise OCRUnavailableError(
                "La versione PaddleOCR installata non accetta i parametri previsti "
                "dall'API 3.x. Verificare paddleocr --version e aggiornare il pacchetto."
            ) from exc
        self.min_confidence = min_confidence
        self.max_side = max_side
        self.det_thresh = det_thresh
        self.det_box_thresh = det_box_thresh
        self.model = f"PP-OCRv6_{model_suffix}"

    @staticmethod
    def _to_payload(result: Any) -> dict[str, Any]:
        """Estrae il dizionario dei risultati OCR indipendentemente dal wrapper restituito."""
        payload = getattr(result, "json", None)
        if callable(payload):
            payload = payload()
        if payload is None and isinstance(result, dict):
            payload = result
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        if not isinstance(payload, dict):
            return {}
        if isinstance(payload.get("res"), dict):
            return payload["res"]
        return payload

    def predict(self, images: list[np.ndarray]) -> list[dict[str, Any]]:
        """Esegue l'inferenza OCR su una lista di array BGR già preparati."""
        if not images:
            return []
        try:
            raw_results = self.engine.predict(
                images,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                text_det_limit_side_len=self.max_side,
                text_det_limit_type="max",
                text_det_thresh=self.det_thresh,
                text_det_box_thresh=self.det_box_thresh,
                text_rec_score_thresh=0.0,
                # La soglia di riconoscimento resta a 0.0 (default Paddle): tutti i
                # punteggi sono restituiti e il filtro min_confidence è applicato
                # esplicitamente qui sotto, rendendo visibili i candidati scartati.
            )
        except TypeError:
            # In versioni 3.x precedenti alcuni parametri sono impostabili solo nel
            # costruttore. L'istanza contiene comunque gli stessi valori essenziali.
            raw_results = self.engine.predict(images)
        except Exception as exc:
            raise RuntimeError(f"Errore inferenza PaddleOCR: {exc}") from exc
        return [self._to_payload(item) for item in raw_results]


def _as_python_list(value: Any) -> list[Any]:
    """Converte in lista Python array NumPy o sequenze restituite dal motore OCR."""
    if value is None:
        return []
    if isinstance(value, np.ndarray):
        return value.tolist()
    if hasattr(value, "tolist"):
        try:
            return value.tolist()
        except Exception:
            pass
    return list(value) if isinstance(value, (tuple, list)) else []


def _box_to_polygon(box: Sequence[float]) -> list[list[float]]:
    """Converte un bounding box rettangolare (x0, y0, x1, y1) in poligono a 4 vertici."""
    x0, y0, x1, y1 = [float(v) for v in box[:4]]
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def parse_ocr_payload(
    payload: dict[str, Any],
    include_detection_only: bool = True,
) -> list[tuple[str, float, list[list[float]], bool, Optional[float]]]:
    """Estrae regioni riconosciute e, se richiesto, box detector-only.

    PaddleOCR 3.x distingue ``rec_polys`` (regioni trascritte) da ``dt_polys``
    (tutte le regioni proposte dal detector). Per i box riconosciuti viene associato,
    quando possibile, anche il confidence del detector tramite sovrapposizione
    geometrica. Un box presente solo in ``dt_polys`` viene conservato come candidato
    con testo segnaposto, senza inventare una trascrizione.
    """
    texts = _as_python_list(payload.get("rec_texts"))
    scores = _as_python_list(payload.get("rec_scores"))
    rec_polys = _as_python_list(payload.get("rec_polys"))
    if not rec_polys:
        rec_boxes = _as_python_list(payload.get("rec_boxes"))
        rec_polys = [_box_to_polygon(box) for box in rec_boxes]

    dt_polys = _as_python_list(payload.get("dt_polys"))
    dt_scores = _as_python_list(payload.get("dt_scores"))
    detector_items: list[tuple[np.ndarray, float]] = []
    for i, raw_poly in enumerate(dt_polys):
        try:
            points = np.asarray(raw_poly, dtype=np.float64).reshape(-1, 2)
            score = float(dt_scores[i]) if i < len(dt_scores) else 0.0
        except (ValueError, TypeError):
            continue
        if len(points) >= 4 and np.isfinite(points).all():
            detector_items.append((points[:4], score))

    parsed: list[tuple[str, float, list[list[float]], bool, Optional[float]]] = []
    recognized_polygons: list[np.ndarray] = []
    count = min(len(texts), len(rec_polys))
    for i in range(count):
        text = re.sub(r"\s+", " ", str(texts[i])).strip()
        try:
            confidence = float(scores[i]) if i < len(scores) else 0.0
            points = np.asarray(rec_polys[i], dtype=np.float64).reshape(-1, 2)
        except (ValueError, TypeError):
            continue
        if len(points) < 4 or not np.isfinite(points).all():
            continue
        points = points[:4]
        det_conf: Optional[float] = None
        rec_bbox = _points_bbox(points)
        for det_points, det_score in detector_items:
            if _bbox_iou_points(rec_bbox, _points_bbox(det_points)) >= 0.35:
                det_conf = max(det_conf or 0.0, det_score)
        points_list = points.tolist()
        has_alphanumeric = any(ch.isalnum() for ch in text)
        if has_alphanumeric:
            parsed.append((text, confidence, points_list, True, det_conf))
        else:
            # Il recognizer ha prodotto una stringa vuota/non testuale, ma il box
            # geometrico è comunque un'indicazione del detector da poter rivedere.
            unresolved_conf = det_conf if det_conf is not None else confidence
            parsed.append(("[non_riconosciuto]", unresolved_conf, points_list, False, det_conf))
        recognized_polygons.append(points)

    if not include_detection_only:
        return parsed

    for points, confidence in detector_items:
        # Le regioni già abbinate al recognizer non vanno duplicate.
        duplicate = False
        candidate_bbox = _points_bbox(points)
        for recognized in recognized_polygons:
            if _bbox_iou_points(candidate_bbox, _points_bbox(recognized)) >= 0.35:
                duplicate = True
                break
        if duplicate:
            continue
        parsed.append(("[non_riconosciuto]", confidence, points.tolist(), False, confidence))
    return parsed


def _points_bbox(points: np.ndarray) -> tuple[float, float, float, float]:
    """Calcola gli estremi (min_x, min_y, max_x, max_y) di un array di punti 2D."""
    return (
        float(np.min(points[:, 0])), float(np.min(points[:, 1])),
        float(np.max(points[:, 0])), float(np.max(points[:, 1])),
    )


def _bbox_iou_points(a: tuple[float, float, float, float],
                     b: tuple[float, float, float, float]) -> float:
    """Calcola l'Intersection-over-Union tra due bounding box espressi come tuple."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = ix * iy
    union = max(0.0, ax1-ax0) * max(0.0, ay1-ay0) + max(0.0, bx1-bx0) * max(0.0, by1-by0) - inter
    return inter / union if union > 0 else 0.0


def _is_text_candidate(text: str) -> bool:
    # Mantiene anche etichette di un solo carattere (es. voci di menu o lettere),
    # ma scarta riquadri composti esclusivamente da segni grafici/punteggiatura.
    return any(ch.isalnum() for ch in text)


def _map_vertical_polygon(
    polygon: list[list[float]],
    direction: str,
    image_width: int,
    image_height: int,
    edge_width: int,
    gap: int,
    scale: float,
) -> list[list[float]]:
    """Riporta alle coordinate del tassello originale un poligono dalle fasce laterali."""
    pts = np.asarray(polygon, dtype=np.float64) / max(scale, 1e-12)
    # L'input combinato ha due bande verticali, una per lato.
    centroid_y = float(np.mean(pts[:, 1]))
    right_band = centroid_y >= edge_width + gap
    local_y = pts[:, 1] - (edge_width + gap if right_band else 0)

    if direction == "ccw":
        # Inversa di PIL.Image.rotate(90): x_orig = E-1-y_rot, y_orig = x_rot.
        x_local = edge_width - 1 - local_y
        y_orig = pts[:, 0]
    else:
        # Inversa di PIL.Image.rotate(-90): x_orig = y_rot, y_orig = H-1-x_rot.
        x_local = local_y
        y_orig = image_height - 1 - pts[:, 0]

    x_orig = x_local + (image_width - edge_width if right_band else 0)
    mapped = np.column_stack([x_orig, y_orig])
    mapped[:, 0] = np.clip(mapped[:, 0], 0, image_width - 1)
    mapped[:, 1] = np.clip(mapped[:, 1], 0, image_height - 1)
    return mapped.tolist()


def polygon_area(points: Sequence[Sequence[float]]) -> float:
    """Restituisce l'area in pixel quadrati di un poligono a 4 vertici tramite formula di Gauss."""
    pts = np.asarray(points, dtype=np.float64)
    if pts.shape != (4, 2):
        return 0.0
    return abs(float(cv2.contourArea(pts.astype(np.float32))))


def bbox_iou(a: OCRRegion, b: OCRRegion) -> float:
    """Calcola l'IoU tra i bounding box di due regioni OCR."""
    ax0, ay0, ax1, ay1 = a.bbox
    bx0, by0, bx1, by1 = b.bbox
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw, ih = max(0, ix1 - ix0), max(0, iy1 - iy0)
    intersection = iw * ih
    area_a = max(0, ax1 - ax0) * max(0, ay1 - ay0)
    area_b = max(0, bx1 - bx0) * max(0, by1 - by0)
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


def bbox_overlap_smaller(a: OCRRegion, b: OCRRegion) -> float:
    """Intersezione divisa per l'area del box più piccolo (test di contenimento)."""
    ax0, ay0, ax1, ay1 = a.bbox
    bx0, by0, bx1, by1 = b.bbox
    ix = max(0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0, min(ay1, by1) - max(ay0, by0))
    intersection = ix * iy
    area_a = max(0, ax1 - ax0) * max(0, ay1 - ay0)
    area_b = max(0, bx1 - bx0) * max(0, by1 - by0)
    smaller = min(area_a, area_b)
    return intersection / smaller if smaller > 0 else 0.0


def deduplicate_regions(regions: list[OCRRegion], iou_threshold: float = 0.55) -> list[OCRRegion]:
    """Deduplica varianti OCR e tasselli, privilegiando trascrizioni affidabili.

    Oltre all'IoU usa l'intersezione rispetto al box più piccolo: questo riconosce
    come duplicati due box uno quasi contenuto nell'altro (caso tipico quando CLAHE
    fa rilevare un riquadro più largo rispetto all'immagine originale).
    """
    ordered = sorted(regions, key=lambda r: (r.recognized, r.confidence), reverse=True)
    kept: list[OCRRegion] = []
    for region in ordered:
        duplicate = False
        text_key = re.sub(r"\W+", "", region.text.casefold())
        for existing in kept:
            if (bbox_iou(region, existing) >= iou_threshold
                    or bbox_overlap_smaller(region, existing) >= 0.80):
                duplicate = True
                break
            existing_key = re.sub(r"\W+", "", existing.text.casefold())
            if text_key and text_key == existing_key:
                ax0, ay0, ax1, ay1 = region.bbox
                bx0, by0, bx1, by1 = existing.bbox
                ix = max(0, min(ax1, bx1) - max(ax0, bx0))
                iy = max(0, min(ay1, by1) - max(ay0, by0))
                area_min = max(1, min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0)))
                if (ix * iy) / area_min >= 0.55:
                    duplicate = True
                    break
        if not duplicate:
            kept.append(region)
    kept.sort(key=lambda r: (r.bbox[1], r.bbox[0]))
    for index, region in enumerate(kept, start=1):
        region.index = index
    return kept


def _normalized_region_token(text: str) -> str:
    """Normalizza il contenuto OCR lasciando solo lettere e numeri Unicode."""
    return "".join(ch for ch in str(text).upper() if ch.isalnum())


def _region_geometry(region: OCRRegion) -> dict[str, float]:
    """Calcola misure geometriche essenziali (dimensioni, aree, rapporto w/h) di una regione."""
    x0, y0, x1, y1 = region.bbox
    width = max(0.0, float(x1 - x0))
    height = max(0.0, float(y1 - y0))
    return {
        "width_px": width,
        "height_px": height,
        "max_side_px": max(width, height),
        "bbox_area_px2": width * height,
        "polygon_area_px2": float(polygon_area(region.polygon)),
        "width_height_ratio": width / max(height, 1e-9),
    }


def _has_vertical_evidence(region: OCRRegion, geometry: dict[str, float]) -> bool:
    """Riconosce l'orientamento verticale dalla geometria rimappata sullo screenshot.

    La sola provenienza da una scansione ruotata NON è una prova di testo verticale:
    anche icone e forme geometriche vengono rilevate nelle scansioni a 90/270 gradi.
    Dopo la rimappatura, una vera riga verticale tende invece ad avere un bbox alto
    e stretto. Le sigle note vengono gestite separatamente nel filtro.
    """
    return geometry["height_px"] > geometry["width_px"] * 1.35


def _is_repeated_icon_glyph(token: str) -> bool:
    """Rileva sequenze brevi di glifi ambigui (OOO, xxx, lll, 000)."""
    if len(token) < 2 or len(token) > 5:
        return False
    folded = token.casefold()
    return len(set(folded)) == 1 and folded[0] in ICON_NOISE_GLYPHS


def _filtered_region_record(region: OCRRegion, rule: str, reason: str) -> dict[str, Any]:
    """Forma JSON-safe di una regione esclusa, per audit e revisione manuale."""
    geometry = _region_geometry(region)
    return {
        "region_id_pre_filter": int(region.index),
        "text": region.text,
        "text_normalized": _normalized_region_token(region.text),
        "ocr_confidence": round(float(region.confidence), 5),
        "text_recognized": bool(region.recognized),
        "source": region.source,
        "preprocessing_variant": region.preprocess_variant,
        "bbox_xyxy": list(region.bbox),
        "polygon": [[round(float(x), 2), round(float(y), 2)] for x, y in region.polygon],
        "geometry": {key: round(float(value), 3) for key, value in geometry.items()},
        "filter_rule": rule,
        "filter_reason": reason,
    }


def filter_icon_regions(
    regions: list[OCRRegion],
    *,
    enabled: bool = True,
    max_size: int = 28,
    max_area: float = 450.0,
    aspect_min: float = 0.65,
    aspect_max: float = 1.55,
    text_max_size: int = 44,
    single_letter_min_size: int = 16,
) -> tuple[list[OCRRegion], list[dict[str, Any]], dict[str, Any]]:
    """Filtra piccoli box iconici, preservando geometrie verticali e acronimi.

    Sono protetti gli acronimi riconosciuti composti da 1–6 lettere maiuscole,
    con confidenza almeno 0.72, indipendentemente dal portale analizzato. I token
    tipici delle icone restano esclusi da questa regola.
    Le regioni escluse sono restituite con motivo e geometria per l'audit.
    """
    accepted: list[OCRRegion] = []
    rejected: list[dict[str, Any]] = []
    geometry_count = 0
    text_count = 0
    vertical_protected_count = 0
    acronym_protected_count = 0

    for region in regions:
        if not enabled:
            accepted.append(region)
            continue

        geometry = _region_geometry(region)
        token = _normalized_region_token(region.text)
        ratio = geometry["width_height_ratio"]
        near_square = aspect_min <= ratio <= aspect_max
        vertical = _has_vertical_evidence(region, geometry)
        is_acronym = (
            region.recognized
            and 1 <= len(token) <= 6
            and token.isalpha()
            and token.isupper()
            and float(region.confidence) >= 0.72
            and token.casefold() not in ICON_LIKE_TOKENS
        )

        max_side = geometry["max_side_px"]

        # Una regione realmente allungata in verticale viene protetta prima delle
        # regole anti-icone: è il caso importante delle scritte UNIMI ruotate.
        # La provenienza da full_ccw/full_cw, da sola, non basta più.
        if vertical:
            vertical_protected_count += 1
            accepted.append(region)
            continue

        # Protezione generalizzata degli acronimi maiuscoli riconosciuti.
        if is_acronym:
            acronym_protected_count += 1
            accepted.append(region)
            continue

        small_for_text_rule = near_square and max_side <= text_max_size
        if region.recognized and small_for_text_rule:
            token_folded = token.casefold()
            if (token_folded in ICON_LIKE_TOKENS or _is_repeated_icon_glyph(token)):
                rejected.append(_filtered_region_record(
                    region, "icon_text",
                    f"Token breve/ambiguo '{region.text}' in box quasi quadrato "
                    f"({geometry['width_px']:.1f}x{geometry['height_px']:.1f}px; "
                    f"lato max {max_side:.1f}px)."
                ))
                text_count += 1
                continue

        small_geometry = geometry["polygon_area_px2"] <= max_area or max_side <= max_size
        if near_square and small_geometry:
            rejected.append(_filtered_region_record(
                region, "geometry",
                f"Box quasi quadrato e piccolo: rapporto w/h={ratio:.3f}, "
                f"area poligono={geometry['polygon_area_px2']:.1f}px², "
                f"lato massimo={max_side:.1f}px."
            ))
            geometry_count += 1
            continue

        accepted.append(region)

    # Gli ID finali sono consecutivi e stabili dopo la rimozione dei candidati iconici.
    for index, region in enumerate(accepted, start=1):
        region.index = index

    stats = {
        "icon_filter_enabled": bool(enabled),
        "regions_before_icon_filter": len(regions),
        "regions_after_icon_filter": len(accepted),
        "regions_filtered_as_icons_geometry": geometry_count,
        "regions_filtered_as_icon_text": text_count,
        "regions_filtered_as_icons_total": geometry_count + text_count,
        "regions_protected_vertical": vertical_protected_count,
        "regions_protected_acronyms": acronym_protected_count,
        "icon_max_size_px": int(max_size),
        "icon_max_polygon_area_px2": float(max_area),
        "icon_aspect_ratio_min": float(aspect_min),
        "icon_aspect_ratio_max": float(aspect_max),
        "icon_text_max_size_px": int(text_max_size),
        "icon_single_letter_min_size_px": int(single_letter_min_size),
        "icon_acronym_protection": "recognized; 1-6 uppercase alphabetic characters; confidence >= 0.72; excludes ICON_LIKE_TOKENS",
        "icon_filter_rule_note": (
            "Filtro applicato dopo la deduplicazione OCR. Priorità di conservazione: "
            "regioni con bbox verticale e acronimi riconosciuti (1-6 lettere maiuscole, "
            "confidenza >= 0.72, esclusi i token iconici). La sola provenienza da "
            "scansione ruotata non protegge un box quadrato. "
            "Token iconici brevi vengono esclusi solo in box "
            "quasi quadrati entro icon_text_max_size; gli altri piccoli box quasi "
            "quadrati sono esclusi per area o lato massimo. Le esclusioni sono salvate "
            "nel JSON per revisione e non entrano nei conteggi WCAG."
        ),
    }
    return accepted, rejected, stats


def _map_full_vertical_polygon(
    polygon: list[list[float]],
    direction: str,
    image_width: int,
    image_height: int,
    scale: float,
) -> list[list[float]]:
    """Riporta a coordinate originali un poligono da una rotazione dell'intera pagina."""
    pts = np.asarray(polygon, dtype=np.float64) / max(scale, 1e-12)
    if direction == "full_ccw":
        # Inversa di rotate(90): x_orig = W-1-y_rot, y_orig = x_rot.
        x_orig = image_width - 1 - pts[:, 1]
        y_orig = pts[:, 0]
    else:
        # Inversa di rotate(-90): x_orig = y_rot, y_orig = H-1-x_rot.
        x_orig = pts[:, 1]
        y_orig = image_height - 1 - pts[:, 0]
    mapped = np.column_stack([x_orig, y_orig])
    mapped[:, 0] = np.clip(mapped[:, 0], 0, image_width - 1)
    mapped[:, 1] = np.clip(mapped[:, 1], 0, image_height - 1)
    return mapped.tolist()

def build_full_vertical_inputs(
    image: Image.Image, max_side: int
) -> list[tuple[np.ndarray, float, str, int]]:
    """Prepara due input aggiuntivi ruotando l'intera homepage di ±90 gradi."""
    outputs: list[tuple[np.ndarray, float, str, int]] = []
    for direction, angle in (("full_ccw", 90), ("full_cw", -90)):
        rotated = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        arr, scale = scaled_array_for_ocr(rotated, max_side)
        outputs.append((arr, scale, direction, 0))
        rotated.close()
    return outputs

def iter_vertical_tiles(height: int, tile_height: int, overlap: int) -> list[tuple[int, int]]:
    """Genera intervalli verticali sovrapposti che coprono l'intera homepage."""
    if tile_height < 500:
        raise ValueError("tile_height deve essere almeno 500 px")
    if overlap < 0 or overlap >= tile_height // 2:
        raise ValueError("overlap deve essere >= 0 e inferiore a metà tile_height")
    if height <= tile_height:
        return [(0, height)]
    step = tile_height - overlap
    intervals: list[tuple[int, int]] = []
    y0 = 0
    while y0 < height:
        y1 = min(height, y0 + tile_height)
        intervals.append((y0, y1))
        if y1 >= height:
            break
        y0 += step
    return intervals


def detect_text_regions(
    image_path: Path,
    ocr: PaddleOCRAdapter,
    min_confidence: float,
    vertical_scan: str,
    vertical_edge_ratio: float,
    max_side: int,
    tile_height: int,
    tile_overlap: int,
    ocr_preprocess: str = "clahe",
    clahe_clip_limit: float = 2.5,
    clahe_grid_size: int = 8,
    min_detector_confidence: float = 0.35,
    include_detection_only: bool = True,
    icon_filter_enabled: bool = True,
    icon_max_size: int = 28,
    icon_max_area: float = 450.0,
    icon_aspect_min: float = 0.65,
    icon_aspect_max: float = 1.55,
    icon_text_max_size: int = 44,
    icon_single_letter_min_size: int = 16,
) -> tuple[list[OCRRegion], dict[str, Any], list[dict[str, Any]]]:
    """Rileva regioni testuali con varianti OCR, senza alterare i pixel sorgente.

    Ogni tassello originale genera input OCR indipendenti (originale/CLAHE/
    inversione locale). Le stesse trasformazioni sono applicate ai tasselli
    verticali. Tutti i poligoni vengono riportati alle coordinate del PNG originale
    prima della deduplicazione tra tasselli, orientamenti e preprocessing.
    """
    regions: list[OCRRegion] = []
    raw_count = 0
    below_confidence_count = 0
    below_detector_count = 0
    non_text_candidate_count = 0
    kept_before_dedup = 0
    tile_scales: list[float] = []
    inference_batches = 0
    vertical_edge_widths: list[int] = []
    variant_raw_counts: dict[str, int] = {}
    variant_kept_counts: dict[str, int] = {}
    variant_names_seen: set[str] = set()

    with load_rgb_image(image_path) as image:
        width, height = image.size
        intervals = iter_vertical_tiles(height, tile_height, tile_overlap)
        LOG.info(
            "    OCR a tasselli: %d segmenti | %dx%d px | tile=%d px | overlap=%d px | preprocess=%s",
            len(intervals), width, height, tile_height, tile_overlap, ocr_preprocess,
        )

        for tile_index, (tile_y0, tile_y1) in enumerate(intervals, start=1):
            tile = image.crop((0, tile_y0, width, tile_y1))
            tile_h = tile.height
            base_inputs: list[tuple[str, np.ndarray, float, int]] = []

            main_arr, main_scale = scaled_array_for_ocr(tile, max_side)
            base_inputs.append(("normal", main_arr, main_scale, 0))
            tile_scales.append(main_scale)

            edge_width = max(48, min(width // 3, int(round(width * vertical_edge_ratio))))
            if vertical_scan == "edges":
                edge_inputs = build_vertical_edge_inputs(tile, vertical_edge_ratio, max_side)
                for arr, scale, direction, current_gap in edge_inputs:
                    base_inputs.append((direction, arr, scale, current_gap))
                    tile_scales.append(scale)
                vertical_edge_widths.append(edge_width)
            elif vertical_scan == "full":
                full_inputs = build_full_vertical_inputs(tile, max_side)
                for arr, scale, direction, _ in full_inputs:
                    base_inputs.append((direction, arr, scale, 0))
                    tile_scales.append(scale)

            inputs: list[np.ndarray] = []
            transforms: list[tuple[str, float, int, str]] = []
            try:
                for source_kind, base_arr, scale, current_gap in base_inputs:
                    variants = build_ocr_preprocessing_variants(
                        base_arr, ocr_preprocess, clahe_clip_limit, clahe_grid_size
                    )
                    for variant_name, variant_array in variants:
                        inputs.append(variant_array)
                        transforms.append((source_kind, scale, current_gap, variant_name))
                        variant_names_seen.add(variant_name)
                    # La prima variante punta allo stesso array; se off, Paddle lo
                    # userà direttamente. In caso contrario base_arr può essere liberato.
                payloads = ocr.predict(inputs)
            finally:
                # Non accumulare input OCR tra tasselli: il picco RAM resta limitato.
                for _, base_arr, _, _ in base_inputs:
                    del base_arr
                del inputs
                del base_inputs
                del main_arr
            inference_batches += 1

            for payload_index, payload in enumerate(payloads):
                if payload_index >= len(transforms):
                    continue
                source_kind, scale, current_gap, variant_name = transforms[payload_index]
                parsed = parse_ocr_payload(payload, include_detection_only=include_detection_only)
                raw_count += len(parsed)
                variant_raw_counts[variant_name] = variant_raw_counts.get(variant_name, 0) + len(parsed)
                for text, confidence, polygon, recognized, detector_confidence in parsed:
                    if recognized:
                        if confidence < min_confidence:
                            below_confidence_count += 1
                            # Una trascrizione debole non viene scartata subito:
                            # preferisce il confidence del detector, se associabile,
                            # per decidere se mantenere il box come candidato.
                            recovery_confidence = (
                                detector_confidence if detector_confidence is not None else confidence
                            )
                            if include_detection_only and recovery_confidence >= min_detector_confidence:
                                recognized = False
                                # Conserva la stringa proposta dal recognizer come
                                # ipotesi non confermata; il flag recognized=False
                                # evita di presentarla come trascrizione affidabile.
                                confidence = recovery_confidence
                            else:
                                continue
                        if recognized and not _is_text_candidate(text):
                            non_text_candidate_count += 1
                            continue
                    if not recognized and confidence < min_detector_confidence:
                        below_detector_count += 1
                        continue

                    if source_kind == "normal":
                        pts = np.asarray(polygon, dtype=np.float64) / max(scale, 1e-12)
                        pts[:, 0] = np.clip(pts[:, 0], 0, width - 1)
                        pts[:, 1] = np.clip(pts[:, 1], 0, tile_h - 1)
                        pts[:, 1] += tile_y0
                        mapped = pts.tolist()
                        source = "normal"
                    elif source_kind.startswith("full_"):
                        mapped = _map_full_vertical_polygon(
                            polygon, source_kind, width, tile_h, scale
                        )
                        mapped_array = np.asarray(mapped, dtype=np.float64)
                        mapped_array[:, 1] += tile_y0
                        mapped = mapped_array.tolist()
                        source = source_kind
                    else:
                        mapped = _map_vertical_polygon(
                            polygon,
                            direction=source_kind,
                            image_width=width,
                            image_height=tile_h,
                            edge_width=edge_width,
                            gap=current_gap,
                            scale=scale,
                        )
                        mapped_array = np.asarray(mapped, dtype=np.float64)
                        mapped_array[:, 1] += tile_y0
                        mapped = mapped_array.tolist()
                        source = f"vertical_{source_kind}"

                    region = OCRRegion(
                        index=0, text=text, confidence=confidence, polygon=mapped,
                        source=source, preprocess_variant=variant_name,
                        recognized=recognized,
                    )
                    x0, y0, x1, y1 = region.bbox
                    if x1 - x0 < 2 or y1 - y0 < 2 or polygon_area(mapped) < 8:
                        continue
                    regions.append(region)
                    kept_before_dedup += 1
                    variant_kept_counts[variant_name] = variant_kept_counts.get(variant_name, 0) + 1
            tile.close()
            LOG.debug(
                "    Tassello OCR %d/%d elaborato: y=%d..%d, input=%d",
                tile_index, len(intervals), tile_y0, tile_y1, len(transforms),
            )

    unique = deduplicate_regions(regions)
    pre_filter_count = len(unique)
    pre_filter_recognized = sum(1 for item in unique if item.recognized)
    pre_filter_detector_only = pre_filter_count - pre_filter_recognized
    unique, rejected_icon_regions, icon_stats = filter_icon_regions(
        unique,
        enabled=icon_filter_enabled,
        max_size=icon_max_size,
        max_area=icon_max_area,
        aspect_min=icon_aspect_min,
        aspect_max=icon_aspect_max,
        text_max_size=icon_text_max_size,
        single_letter_min_size=icon_single_letter_min_size,
    )
    unique_recognized = sum(1 for item in unique if item.recognized)
    unique_detector_only = len(unique) - unique_recognized
    stats = {
        "input_width_px": width,
        "input_height_px": height,
        "ocr_max_side_px": max_side,
        "ocr_tile_height_px": tile_height,
        "ocr_tile_overlap_px": tile_overlap,
        "ocr_tile_count": len(intervals),
        "ocr_inference_batches": inference_batches,
        "minimum_input_scale": round(min(tile_scales), 6) if tile_scales else None,
        "maximum_input_scale": round(max(tile_scales), 6) if tile_scales else None,
        "vertical_scan": vertical_scan,
        "vertical_edge_ratio": vertical_edge_ratio if vertical_scan == "edges" else None,
        "vertical_edge_width_px": sorted(set(vertical_edge_widths)),
        "ocr_preprocess": ocr_preprocess,
        "clahe_clip_limit": clahe_clip_limit if ocr_preprocess != "off" else None,
        "clahe_grid_size": clahe_grid_size if ocr_preprocess != "off" else None,
        "preprocessing_variants": sorted(variant_names_seen),
        "raw_ocr_regions": raw_count,
        "regions_below_min_recognition_confidence": below_confidence_count,
        "regions_below_min_detector_confidence": below_detector_count,
        "regions_without_alphanumeric_text": non_text_candidate_count,
        "regions_after_confidence_and_geometry_filter": kept_before_dedup,
        "regions_after_deduplication": pre_filter_count,
        "recognized_regions_after_deduplication": pre_filter_recognized,
        "detector_only_regions_after_deduplication": pre_filter_detector_only,
        "raw_regions_by_preprocessing_variant": variant_raw_counts,
        "kept_regions_by_preprocessing_variant_before_dedup": variant_kept_counts,
        "detection_only_boxes_included": include_detection_only,
        "vertical_coverage_note": (
            "Le scritte ruotate vengono cercate nelle fasce laterali sinistra/destra "
            "di ogni tassello. Il testo verticale nella zona centrale può non essere rilevato."
            if vertical_scan == "edges" else
            ("Ogni tassello viene analizzato anche a 90° e 270° sull'intera larghezza; "
             "copertura più ampia ma costo OCR maggiore."
             if vertical_scan == "full" else "Scansione verticale disattivata.")
        ),
        "preprocessing_method_note": (
            "CLAHE su L in CIELAB e variante grigia invertita sono usati esclusivamente "
            "per il detector/recognizer. Tutte le misure CR e le diagnostiche leggono "
            "i PNG originali non modificati. Le varianti possono aumentare i falsi positivi."
        ),
    }
    stats.update(icon_stats)
    stats["regions_after_deduplication_before_icon_filter"] = pre_filter_count
    stats["recognized_regions_after_icon_filter"] = unique_recognized
    stats["detector_only_regions_after_icon_filter"] = unique_detector_only
    return unique, stats, rejected_icon_regions


# -----------------------------------------------------------------------------
# Stima raster del contrasto locale
# -----------------------------------------------------------------------------
def rgb_to_linear_luminance(rgb: np.ndarray) -> np.ndarray:
    """Converte un array RGB a 8 bit in luminanza relativa lineare secondo IEC 61966-2-1."""
    rgb_u8 = np.asarray(rgb, dtype=np.uint8)
    linear = SRGB_TO_LINEAR_LUT[rgb_u8]
    return np.tensordot(linear, LUMINANCE_WEIGHTS, axes=([-1], [0]))


def _odd_clamped(value: int, low: int, high: int) -> int:
    """Riporta un intero entro [low, high] forzandolo a dispari per i kernel morfologici."""
    value = max(low, min(high, int(value)))
    if value % 2 == 0:
        value += 1
    return min(value, high if high % 2 else high - 1)


def _polygon_mask(points: list[list[float]], width: int, height: int) -> np.ndarray:
    """Rasterizza un poligono OCR in una maschera booleana locale (larghezza, altezza)."""
    mask = np.zeros((height, width), dtype=np.uint8)
    pts = np.rint(np.asarray(points, dtype=np.float64)).astype(np.int32)
    pts[:, 0] = np.clip(pts[:, 0], 0, width - 1)
    pts[:, 1] = np.clip(pts[:, 1], 0, height - 1)
    cv2.fillPoly(mask, [pts], 1)
    return mask.astype(bool)


def estimate_local_contrast(image: Image.Image, polygon: list[list[float]]) -> ContrastEstimate:
    """Stima il contrasto raster con polarità ricavata dalla distribuzione dei pixel.

    La polarità viene prima stimata dalla coda della distribuzione di luminanza
    interna al poligono (p2, mediana, p98): se la coda inferiore si allontana di più
    dalla mediana, il testo è considerato più scuro; se prevale quella superiore, più
    chiaro. Gli operatori morfologici vengono poi usati per localizzare i tratti,
    non per decidere da soli la polarità.

    Il background sotto i tratti è ricostruito con inpainting Telea in una piccola
    finestra attorno alla regione. Il foreground è stimato sul nucleo dei tratti,
    limitando l'influenza dei pixel anti-aliased più chiari/scuri di bordo. Il rapporto
    principale è la mediana dei rapporti locali; p10 e p90 restano disponibili per
    descrivere l'eterogeneità della regione.

    Tutte le misure sono eseguite sui pixel originali della condizione analizzata,
    mai sulle varianti di preprocessing usate da PaddleOCR.
    """
    points = np.asarray(polygon, dtype=np.float64)
    if points.ndim != 2 or points.shape[0] < 4 or points.shape[1] != 2:
        return ContrastEstimate(status="UNMEASURABLE", note="poligono OCR non valido")

    x0 = max(0, int(math.floor(float(points[:, 0].min()))))
    y0 = max(0, int(math.floor(float(points[:, 1].min()))))
    x1 = min(image.width, int(math.ceil(float(points[:, 0].max()))) + 1)
    y1 = min(image.height, int(math.ceil(float(points[:, 1].max()))) + 1)
    if x1 - x0 < 5 or y1 - y0 < 5:
        return ContrastEstimate(status="UNMEASURABLE", note="regione troppo piccola")

    region_w = max(5, x1 - x0)
    region_h = max(5, y1 - y0)
    vertical = region_h > region_w * 1.35
    glyph_scale = region_w if vertical else region_h

    # Finestra stretta: privilegia il fondo immediatamente adiacente evitando di
    # includere, per quanto possibile, altri blocchi grafici della homepage.
    pad = max(4, min(12, int(round(glyph_scale * 0.35))))
    cx0, cy0 = max(0, x0 - pad), max(0, y0 - pad)
    cx1, cy1 = min(image.width, x1 + pad), min(image.height, y1 + pad)

    crop = image.crop((cx0, cy0, cx1, cy1)).convert("RGB")
    rgb = np.asarray(crop, dtype=np.uint8)
    crop.close()
    ch, cw = rgb.shape[:2]

    local_polygon = (points - np.array([cx0, cy0], dtype=np.float64)).tolist()
    mask = _polygon_mask(local_polygon, cw, ch)

    # Rientro leggero della maschera sulle regioni sufficientemente ampie per evitare
    # che il bordo del poligono OCR catturi lo sfondo esterno adiacente a badge o card.
    if min(region_w, region_h) >= 18:
        erode_k = 5 if min(region_w, region_h) >= 45 else 3
        eroded_u8 = cv2.erode(
            mask.astype(np.uint8),
            np.ones((erode_k, erode_k), dtype=np.uint8),
            iterations=1,
        )
        if int(eroded_u8.sum()) >= 20:
            mask = eroded_u8.astype(bool)

    area = int(mask.sum())
    if area < 12:
        return ContrastEstimate(status="UNMEASURABLE", note="maschera OCR insufficiente")

    luminance = rgb_to_linear_luminance(rgb).astype(np.float32)
    region_luminance = luminance[mask].astype(np.float64)
    q02, q50, q98 = np.percentile(region_luminance, (2, 50, 98))
    dark_tail = max(0.0, float(q50 - q02))
    light_tail = max(0.0, float(q98 - q50))

    # La mediana rappresenta normalmente il fondo, perché i tratti occupano una
    # porzione minoritaria del box OCR. Il confronto delle due code è più stabile
    # della sola frequenza di risposta close/open, specialmente per testi piccoli.
    polarity_strength = max(dark_tail, light_tail)
    if polarity_strength < 0.004:
        return ContrastEstimate(
            status="UNMEASURABLE",
            note="separazione testo/sfondo inferiore alla risoluzione raster utile",
        )
    dark_polarity = dark_tail >= light_tail

    # Kernel adattato all'orientamento del box: per una scritta verticale il corpo
    # del carattere si sviluppa principalmente sull'asse orizzontale.
    if vertical:
        kernel_h = _odd_clamped(max(7, int(round(glyph_scale * 0.85))), 5, 41)
        kernel_w = _odd_clamped(max(7, int(round(glyph_scale * 0.45))), 5, 61)
    else:
        kernel_h = _odd_clamped(max(7, int(round(glyph_scale * 0.45))), 5, 41)
        kernel_w = _odd_clamped(max(9, int(round(glyph_scale * 0.85))), 7, 61)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_w, kernel_h))

    # Closing approssima il fondo dietro testo scuro; opening quello dietro testo
    # chiaro. La polarità è già stata scelta dalla distribuzione dei pixel.
    if dark_polarity:
        background_morph = cv2.morphologyEx(luminance, cv2.MORPH_CLOSE, kernel)
        delta = background_morph - luminance
    else:
        background_morph = cv2.morphologyEx(luminance, cv2.MORPH_OPEN, kernel)
        delta = luminance - background_morph

    positive = delta[mask]
    positive = positive[positive > 0]
    if positive.size < 5:
        return ContrastEstimate(status="UNMEASURABLE", note="nessun tratto distinguibile dal fondo")

    # Soglia permissiva ma relativa alla regione: conserva anche testi a contrasto
    # basso; la soglia assoluta evita che il rumore di quantizzazione diventi testo.
    adaptive = float(np.percentile(positive, 75)) * 0.60
    pixel_threshold = max(0.006, adaptive)
    core = mask & (delta >= pixel_threshold)
    core_count = int(core.sum())
    core_fraction = core_count / float(area)
    if core_count < 6:
        return ContrastEstimate(
            status="UNMEASURABLE",
            core_pixels=core_count,
            core_fraction=core_fraction,
            note="troppi pochi pixel interni assimilabili ai tratti",
        )
    if core_fraction > 0.62:
        return ContrastEstimate(
            status="AMBIGUOUS",
            core_pixels=core_count,
            core_fraction=core_fraction,
            note="regione troppo testurizzata: i pixel candidati non sono selettivi",
        )


    # Sui caratteri piccoli (<= 22 px) il sub-pixel rendering scurisce o schiarisce
    # artificialmente i pixel centrali dei tratti sottili: un percentile leggermente
    # più interno evita oscillazioni casuali attorno alla soglia 4.5:1.
    fg_pixels = luminance[core].astype(np.float64)
    glyph_thickness = region_w if vertical else region_h
    fg_pct = 28 if glyph_thickness <= 22 else 10
    foreground_estimate = float(np.percentile(fg_pixels, fg_pct if dark_polarity else (100 - fg_pct)))


    # Rimuove temporaneamente i tratti e un solo pixel di frangia anti-alias. Il
    # padding contenuto impedisce all'inpainting di ricostruire usando colori lontani.
    inpaint_core = cv2.dilate(
        core.astype(np.uint8),
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
        iterations=1,
    )
    luminance_u8 = np.rint(np.clip(luminance, 0.0, 1.0) * 255.0).astype(np.uint8)
    inpaint_radius = float(max(2, min(5, int(round(glyph_scale * 0.10)))) )
    try:
        background_u8 = cv2.inpaint(
            luminance_u8, inpaint_core, inpaint_radius, cv2.INPAINT_TELEA
        )
        background_map = background_u8.astype(np.float32) / 255.0
        background_method = "inpainting locale Telea"
    except cv2.error:
        background_map = background_morph.astype(np.float32)
        background_method = "fallback morfologico locale"

    bg_samples = background_map[core].astype(np.float64)
    if bg_samples.size < 6:
        bg_samples = background_morph[core].astype(np.float64)
        background_method = "fallback morfologico locale (campioni)"
    if bg_samples.size < 6:
        return ContrastEstimate(
            status="UNMEASURABLE",
            core_pixels=core_count,
            core_fraction=core_fraction,
            note="campioni di sfondo locale insufficienti",
        )

    # Formula del rapporto di contrasto WCAG (con offset 0.05 per la luminanza
    # residua / soglia di adattamento visivo), calcolata punto per punto sul nucleo
    # del testo per tener conto di eventuali variazioni locali del fondo.
    high = np.maximum(foreground_estimate, bg_samples)
    low = np.minimum(foreground_estimate, bg_samples)
    ratios = (high + 0.05) / (low + 0.05)
    ratios = ratios[np.isfinite(ratios)]
    if ratios.size < 6:
        return ContrastEstimate(status="UNMEASURABLE", note="campioni di contrasto insufficienti")

    cr_p10 = float(np.percentile(ratios, 10))
    cr_median = float(np.median(ratios))
    cr_p90 = float(np.percentile(ratios, 90))
    return ContrastEstimate(
        status="MEASURABLE",
        contrast_ratio=cr_median,
        contrast_median=cr_median,
        foreground_luminance=foreground_estimate,
        background_luminance=float(np.median(bg_samples)),
        polarity="testo_scuro" if dark_polarity else "testo_chiaro",
        core_pixels=core_count,
        core_fraction=core_fraction,
        contrast_p10=cr_p10,
        contrast_p90=cr_p90,
        note=(
            f"CR raster: mediana dei rapporti locali; polarità da code p2/p50/p98; "
            f"foreground p{'10' if dark_polarity else '90'} del nucleo; "
            f"sfondo {background_method}"
        ),
    )

# -----------------------------------------------------------------------------
# Diagnostiche: overlay puntuale dei poligoni OCR
# -----------------------------------------------------------------------------
def draw_diagnostic(
    image: Image.Image,
    output_path: Path,
    region_results: list[dict[str, Any]],
    condition: str,
    alpha: int,
) -> None:
    """Disegna e salva sull'immagine già aperta, evitando una seconda decodifica."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    draw = ImageDraw.Draw(image, "RGBA")
    for item in region_results:
        result = item["conditions"].get(condition, {})
        classification = result.get("classification")
        if classification not in OVERLAY_COLORS:
            continue
        points = [tuple(map(float, p)) for p in item["polygon"]]
        fill = (*OVERLAY_COLORS[classification][:3], alpha)
        needs_manual_review = bool(
            result.get("needs_manual_review", result.get("green_border", False))
        )
        # Compatibilità con risultati/checkpoint precedenti che conservano solo
        # green_border: il nuovo flag needs_manual_review è la sorgente primaria.
        green_border = needs_manual_review
        outline = GREEN_REVIEW_OUTLINE if green_border else OUTLINE_COLORS[classification]
        # Il bordo verde è intenzionalmente più spesso per restare distinguibile
        # anche sulle regioni piccole e sugli overlay semitrasparenti.
        draw.polygon(points, fill=fill, outline=outline, width=4 if green_border else 2)
    temp = output_path.with_name(output_path.name + ".tmp")
    try:
        image.save(temp, format="PNG", optimize=False, compress_level=4)
        os.replace(temp, output_path)
    finally:
        temp.unlink(missing_ok=True)


def _draw_dashed_polygon(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    fill: tuple[int, int, int, int],
    dash_px: float = 8.0,
    gap_px: float = 5.0,
    width: int = 3,
) -> None:
    """Disegna un contorno tratteggiato senza dipendenze aggiuntive."""
    if len(points) < 3:
        return
    closed = points + [points[0]]
    for start, end in zip(closed[:-1], closed[1:]):
        x0, y0 = start
        x1, y1 = end
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length <= 0:
            continue
        position = 0.0
        while position < length:
            stop = min(length, position + dash_px)
            p0 = (x0 + dx * (position / length), y0 + dy * (position / length))
            p1 = (x0 + dx * (stop / length), y0 + dy * (stop / length))
            draw.line((p0, p1), fill=fill, width=width)
            position = stop + gap_px


def save_ocr_review(
    source_path: Path,
    output_path: Path,
    regions: list[OCRRegion],
    rejected_regions: Optional[list[dict[str, Any]]] = None,
    show_filtered_icons: bool = False,
) -> None:
    """Review OCR: blu=validi, magenta=detector-only, giallo tratteggiato=icone escluse."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image = load_rgb_image(source_path)
    draw = ImageDraw.Draw(image, "RGBA")
    for region in regions:
        points = [tuple(map(float, p)) for p in region.polygon]
        if region.recognized:
            fill, outline = (30, 120, 255, 32), (0, 70, 190, 230)
        else:
            # Magenta = box rilevato dal detector ma non trascritto dal recognizer.
            fill, outline = (205, 40, 210, 45), (145, 0, 150, 240)
        draw.polygon(points, fill=fill, outline=outline)

    if show_filtered_icons:
        for item in rejected_regions or []:
            points = [tuple(map(float, p)) for p in item.get("polygon", [])]
            if len(points) >= 3:
                # Giallo tratteggiato = regione esclusa dal filtro anti-icone.
                _draw_dashed_polygon(draw, points, (245, 205, 35, 245), width=3)

    temp = output_path.with_name(output_path.name + ".tmp")
    try:
        image.save(temp, format="PNG", optimize=False, compress_level=4)
        os.replace(temp, output_path)
    finally:
        image.close()
        temp.unlink(missing_ok=True)

def copy_unannotated_diagnostics(image_paths: dict[str, Path], output_dir: Path, file_name: str) -> None:
    """Garantisce un output diagnostico anche quando l'OCR non trova testo."""
    for condition, source in image_paths.items():
        target = output_dir / condition / file_name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _normalize_match_text(value: Any) -> str:
    """Normalizza testo OCR/DOM per un confronto robusto a maiuscole e accenti."""
    value = unicodedata.normalize("NFKD", str(value or "")).casefold()
    value = "".join(char for char in value if not unicodedata.combining(char))
    return " ".join("".join(char if char.isalnum() else " " for char in value).split())


def _parse_numeric(value: Any) -> Optional[float]:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _typographic_size_class(font_size_css_px: Optional[float], font_weight: Optional[float]) -> str:
    """Classifica il testo grande secondo le soglie WCAG 1.4.3 in CSS px."""
    if font_size_css_px is None:
        return "UNKNOWN"
    if font_size_css_px >= LARGE_TEXT_18PT_CSS_PX:
        return "LARGE"
    if (
        font_size_css_px >= LARGE_TEXT_14PT_BOLD_CSS_PX
        and font_weight is not None
        and font_weight >= 700
    ):
        return "LARGE"
    return "NORMAL" if font_weight is not None else "UNKNOWN"


def _dom_role_for_values(tag_name: str, selector_path: str, classes: Sequence[str]) -> str:
    """Inferisce un ruolo tipografico da semantica HTML e parole chiave generiche."""
    path = str(selector_path or "").casefold()
    tag = str(tag_name or "").casefold()
    class_text = " ".join(str(value).strip().casefold() for value in (classes or ()))
    semantic = f"{path} {class_text}"

    if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        if any(key in semantic for key in ("news", "notizi")):
            return "news_title"
        if any(key in semantic for key in ("event", "eventi")):
            return "event_title"
        if any(key in semantic for key in ("avvis", "notice")):
            return "notice_title"
        return "heading"
    if tag == "p":
        if any(key in semantic for key in ("subtitle", "descrizione", "summary")):
            return "summary"
        return "paragraph"
    if tag == "a":
        if "nav" in semantic or "navigation" in semantic:
            return "nav_link"
        if "footer" in semantic:
            return "footer_link"
        return "link"

    if any(key in semantic for key in ("news", "notizi")):
        if any(key in semantic for key in ("date", "data")):
            return "news_date"
        if any(key in semantic for key in ("subtitle", "descrizione", "summary")):
            return "news_summary"
        if any(key in semantic for key in ("title", "titol")):
            return "news_title"
        return "news_text"
    if any(key in semantic for key in ("event", "eventi")):
        if any(key in semantic for key in ("date", "data")):
            return "event_date"
        if any(key in semantic for key in ("subtitle", "descrizione", "summary")):
            return "event_summary"
        if any(key in semantic for key in ("title", "titol")):
            return "event_title"
        return "event_text"
    if any(key in semantic for key in ("avvis", "notice")):
        if any(key in semantic for key in ("date", "data")):
            return "notice_date"
        if any(key in semantic for key in ("title", "titol")):
            return "notice_title"
        return "notice_text"
    if "calendar" in semantic or "calendario" in semantic:
        if any(key in semantic for key in ("month", "mese")):
            return "calendar_month"
        if any(key in semantic for key in ("date", "data", "day")):
            return "calendar_date"
        return "calendar_text"
    if any(key in semantic for key in ("subtitle", "descrizione", "summary")):
        return "summary"
    if any(key in semantic for key in ("date", "data")):
        return "metadata"
    if any(key in semantic for key in ("title", "titol")):
        return "card_title" if "card" in semantic else "title"
    if "card" in semantic:
        return "card_text"
    if tag in {"nav", "footer"}:
        return "navigation" if tag == "nav" else "footer_content"
    return ""


def _dom_component_for_values(selector_path: str, role: str) -> str:
    """Raggruppa componenti ricorrenti usando indicatori semantici generici."""
    path = str(selector_path or "").casefold()
    if any(key in path for key in ("news", "notizi")) or role.startswith("news_"):
        return "news"
    if any(key in path for key in ("event", "eventi")) or role.startswith("event_"):
        return "events"
    if any(key in path for key in ("avvis", "notice")) or role.startswith("notice_"):
        return "notices"
    if "calendar" in path or "calendario" in path or role.startswith("calendar_"):
        return "calendar"
    if "footer" in path or role.startswith("footer"):
        return "footer"
    if "nav" in path or "navigation" in path or role == "nav_link":
        return "navigation"
    if "card" in path or role in {"card_title", "card_text"}:
        return "card"
    if role in {"heading", "paragraph", "summary", "title", "body_text", "link"}:
        return "general_content"
    return ""


def _dom_parent_signature(selector_path: str) -> str:
    """Selettore del contenitore immediato, utile per riconoscere testo composto."""
    parts = [part.strip() for part in str(selector_path or "").split(">") if part.strip()]
    return " > ".join(parts[:-1]) if len(parts) >= 2 else ""


def _ocr_role_hint(text: str) -> str:
    """Riconosce pattern testuali fortemente caratteristici dei componenti evento."""
    value = _normalize_match_text(text)
    if value in {"inizia", "inizio"}:
        return "event_status"
    if value in {"lun", "mar", "mer", "gio", "ven", "sab", "dom"}:
        return "event_weekday"
    if value in {"online", "in presenza", "in remoto", "a distanza", "online e in presenza"}:
        return "event_location"
    if re.fullmatch(r"\d{1,2}\s*(gen|feb|mar|apr|mag|giu|lug|ago|set|ott|nov|dic)", value):
        return "event_date"
    if re.fullmatch(r"(lun|mar|mer|gio|ven|sab|dom)\s*\d{1,2}", value):
        return "event_weekday"
    return ""


def load_dom_typography(
    metadata_path: Path,
    screenshot_path: Path,
    expected_file_name: str,
    expected_sha256: str,
    expected_dimensions: tuple[int, int],
) -> tuple[Optional[DOMTypographyIndex], str, dict[str, Any]]:
    """Carica i metadati DOM e conserva i nodi anche oltre il bordo inferiore PNG.

    Screenshot e snapshot DOM sono acquisiti nella stessa sessione Playwright,
    ma in sequenza: contenuti dinamici possono ancora cambiare nell'intervallo
    tra il completamento del PNG e la lettura del DOM. I frammenti DOM oltre
    l'altezza dello screenshot non vengono eliminati subito: possono essere ricollocati tramite ancore testuali esatte
    (per esempio link del footer). L'estensione verticale è comunque limitata
    all'altezza del documento registrata nel JSON, più un margine tecnico.
    """
    info: dict[str, Any] = {
        "file_json": str(metadata_path),
        "file_screenshot": expected_file_name,
        "sha256_screenshot_atteso": expected_sha256,
        "dimensioni_screenshot_attese": {
            "width": expected_dimensions[0], "height": expected_dimensions[1]
        },
    }
    if not metadata_path.is_file():
        info["motivo"] = "file JSON DOM/CSS non trovato"
        return None, "MISSING", info
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        info["motivo"] = f"JSON non leggibile: {type(exc).__name__}: {exc}"
        return None, "INVALID_JSON", info

    acquisition = payload.get("acquisizione") or {}
    page_data = payload.get("pagina_dom") or {}
    statistics_data = payload.get("statistiche") or {}
    extraction_data = payload.get("extraction") or {}

    # Il Modulo 2 precedente incorpora le statistiche dell'estrazione dentro
    # payload["statistiche"]. Per compatibilità si accetta anche il campo
    # payload["extraction"], presente negli snapshot intermedi precedenti.
    if extraction_data.get("text_runs_truncated") is not None:
        truncation_raw = extraction_data.get("text_runs_truncated")
        truncation_source = "extraction.text_runs_truncated"
    elif statistics_data.get("text_runs_truncated") is not None:
        truncation_raw = statistics_data.get("text_runs_truncated")
        truncation_source = "statistiche.text_runs_truncated"
    else:
        truncation_raw = None
        truncation_source = "NOT_PRESENT"

    if isinstance(truncation_raw, bool):
        text_runs_truncated = truncation_raw
    elif isinstance(truncation_raw, (int, float)):
        text_runs_truncated = bool(truncation_raw)
    elif isinstance(truncation_raw, str):
        text_runs_truncated = truncation_raw.strip().casefold() in {
            "1", "true", "yes", "y", "si", "sì"
        }
    else:
        text_runs_truncated = False

    info["text_runs_truncated"] = text_runs_truncated
    info["text_runs_truncated_field_present"] = truncation_raw is not None
    info["text_runs_truncated_source"] = truncation_source
    info["text_run_count_metadata"] = (
        statistics_data.get("text_run_count")
        if statistics_data.get("text_run_count") is not None
        else extraction_data.get("text_run_count")
    )
    if not text_runs_truncated and truncation_raw is None:
        info["avviso_troncamento"] = (
            "Il JSON DOM non contiene il campo text_runs_truncated: "
            "la completezza della raccolta dei text run non è verificabile."
        )

    if str(acquisition.get("file_screenshot", "")) != expected_file_name:
        info["motivo"] = "nome screenshot nel JSON DOM diverso dal file in analisi"
        return None, "FILE_MISMATCH", info

    metadata_hash = str(acquisition.get("sha256_screenshot", "")).strip().lower()
    info["sha256_screenshot_dom"] = metadata_hash
    if not metadata_hash or metadata_hash != expected_sha256.lower():
        info["motivo"] = "SHA-256 DOM non coincidente con lo screenshot in analisi"
        return None, "HASH_MISMATCH", info

    dimensions = acquisition.get("dimensioni_screenshot_px") or {}
    try:
        metadata_dimensions = (int(dimensions["width"]), int(dimensions["height"]))
    except (KeyError, TypeError, ValueError):
        info["motivo"] = "dimensioni screenshot assenti o non valide nel JSON DOM"
        return None, "DIMENSIONS_MISSING", info
    info["dimensioni_screenshot_dom"] = {
        "width": metadata_dimensions[0], "height": metadata_dimensions[1]
    }
    if metadata_dimensions != expected_dimensions:
        info["motivo"] = (
            f"dimensioni DOM {metadata_dimensions} diverse da quelle dello screenshot {expected_dimensions}"
        )
        return None, "DIMENSIONS_MISMATCH", info

    dpr = _parse_numeric(page_data.get("device_pixel_ratio"))
    viewport_width = _parse_numeric(page_data.get("viewport_width_css_px"))
    if dpr is None or dpr <= 0 or viewport_width is None or viewport_width <= 0:
        info["motivo"] = "devicePixelRatio o larghezza viewport mancanti"
        return None, "COORDINATES_UNVERIFIABLE", info
    if abs(viewport_width * dpr - expected_dimensions[0]) > 2.0:
        info["motivo"] = "larghezza screenshot non coerente con viewport CSS e devicePixelRatio"
        return None, "COORDINATES_MISMATCH", info

    screenshot_method = str(acquisition.get("metodo_screenshot", "")).upper()
    screenshot_truncated = str(acquisition.get("screenshot_troncato", "")).upper() == "YES"
    document_height = _parse_numeric(page_data.get("document_height_css_px"))
    info["metodo_screenshot"] = screenshot_method
    info["screenshot_troncato"] = screenshot_truncated
    info["altezza_documento_dom_css_px"] = document_height

    height_mismatch = False
    if screenshot_method in {"FULL_PAGE", "TILED"} and not screenshot_truncated and document_height is not None:
        delta = abs(document_height * dpr - expected_dimensions[1])
        tolerance = max(8.0, expected_dimensions[1] * 0.001)
        info["differenza_altezza_dom_screenshot_px"] = round(delta, 2)
        info["tolleranza_altezza_px"] = round(tolerance, 2)
        if delta > tolerance:
            height_mismatch = True
            info["avviso_altezza"] = (
                "L'altezza complessiva del documento DOM differisce dallo screenshot. "
                "I frammenti oltre il bordo PNG sono conservati entro l'estensione del documento "
                "e possono essere riallineati soltanto tramite ancore esatte e verifiche locali."
            )

    screenshot_width, screenshot_height = expected_dimensions
    # Non usare screenshot_height come limite: il DOM può essere più alto a causa
    # di slider/contenuti caricati diversamente. Il limite è il documentHeight DOM.
    max_document_y = (
        max(float(screenshot_height), document_height * dpr) + 60.0
        if document_height is not None else float(screenshot_height) + 60.0
    )
    fragments: list[DOMTextFragment] = []
    invalid_runs = skipped_hidden = skipped_nonvisual_classes = 0
    clipped_x = out_of_document = retained_below_screenshot = 0
    for run in payload.get("text_runs", []):
        if not isinstance(run, dict):
            invalid_runs += 1
            continue
        if bool(run.get("aria_hidden", False)):
            skipped_hidden += 1
            continue
        class_list = tuple(
            str(value).strip() for value in (run.get("element_classes") or []) if str(value).strip()
        )
        class_tokens = {value.casefold() for value in class_list}
        if class_tokens.intersection(DOM_NONVISUAL_TEXT_CLASSES):
            skipped_nonvisual_classes += 1
            continue
        appearance = run.get("appearance") or {}
        visibility = str(appearance.get("visibility", "visible")).lower()
        opacity = _parse_numeric(appearance.get("opacity_effective"))
        if visibility != "visible" or (opacity is not None and opacity <= 0.01):
            skipped_hidden += 1
            continue

        font = run.get("font") or {}
        font_size = _parse_numeric(font.get("font_size_css_px"))
        font_weight = _parse_numeric(font.get("font_weight"))
        size_class = _typographic_size_class(font_size, font_weight)
        raw_text = str(run.get("text_normalized") or run.get("text") or "")
        normalized_text = _normalize_match_text(raw_text)
        if not normalized_text:
            continue

        tag_name = str(run.get("tag_name", ""))
        selector_path = str(run.get("selector_path", ""))
        role = _dom_role_for_values(tag_name, selector_path, class_list)
        component = _dom_component_for_values(selector_path, role)
        parent = _dom_parent_signature(selector_path)
        geometry = run.get("geometry_document_css_px") or {}
        rects = geometry.get("rects") or [geometry]
        for rect in rects:
            x = _parse_numeric(rect.get("x"))
            y = _parse_numeric(rect.get("y"))
            width = _parse_numeric(rect.get("width"))
            height = _parse_numeric(rect.get("height"))
            if None in (x, y, width, height) or width <= 0.5 or height <= 0.5:
                continue
            raw_x0, raw_y0 = x * dpr, y * dpr
            raw_x1, raw_y1 = (x + width) * dpr, (y + height) * dpr
            if raw_x1 <= 0 or raw_y1 <= -20 or raw_x0 >= screenshot_width or raw_y0 >= max_document_y:
                out_of_document += 1
                continue
            x0, x1 = max(0.0, raw_x0), min(float(screenshot_width), raw_x1)
            if (x0, x1) != (raw_x0, raw_x1):
                clipped_x += 1
            if x1 - x0 <= 0.5:
                continue
            if raw_y0 >= screenshot_height:
                retained_below_screenshot += 1
            fragments.append(DOMTextFragment(
                run_index=int(run.get("node_index", len(fragments) + 1)),
                text=raw_text,
                normalized_text=normalized_text,
                x0=x0, y0=raw_y0, x1=x1, y1=raw_y1,
                size_class=size_class,
                font_size_css_px=font_size,
                font_weight=font_weight,
                tag_name=tag_name,
                selector_path=selector_path,
                role_signature=role,
                component_signature=component,
                parent_signature=parent,
                element_classes=class_list,
                source_type=str(run.get("source_type", "DOM_TEXT_NODE")),
            ))

    status = "VALID_HEIGHT_MISMATCH" if height_mismatch else "VALID"
    info.update({
        "stato": status,
        "device_pixel_ratio": dpr,
        "viewport_width_css_px": viewport_width,
        "frammenti_dom_indicizzabili": len(fragments),
        "nodi_dom_non_validi": invalid_runs,
        "nodi_dom_nascosti_esclusi": skipped_hidden,
        "nodi_dom_classi_solo_screen_reader_esclusi": skipped_nonvisual_classes,
        "frammenti_x_ritagliati": clipped_x,
        "frammenti_fuori_documento_esclusi": out_of_document,
        "frammenti_dom_oltre_screenshot_conservati": retained_below_screenshot,
        "limite_y_documento_px": round(max_document_y, 2),
        "altezza_mismatch_gestita_localmente": height_mismatch,
    })
    index = DOMTypographyIndex(
        fragments,
        screenshot_width=screenshot_width,
        screenshot_height=screenshot_height,
        document_height=(document_height * dpr if document_height is not None else None),
    )
    if not fragments:
        info["motivo"] = "nessun frammento testuale DOM visibile con geometria utilizzabile"
        return index, ("VALID_HEIGHT_MISMATCH_EMPTY" if height_mismatch else "VALID_EMPTY"), info
    return index, status, info


def _text_match_score(ocr_text: str, dom_text: str) -> float:
    """Similarità prudente tra OCR e DOM, evitando corrispondenze per sottostringhe brevi.

    Una parola breve o un numero (per esempio "2027") non viene considerato
    equivalente a un intero titolo che lo contiene. Le sottostringhe sono ammesse
    solo quando coprono una parte sostanziale del testo DOM/OCR. Per le altre
    situazioni si usa una combinazione di copertura dei token e similarità di
    sequenza, senza attribuire automaticamente score=1.
    """
    if not ocr_text or not dom_text:
        return 0.0
    if ocr_text == dom_text:
        return 1.0

    # Sottostringa: richiede lunghezza e copertura sostanziali su entrambi i lati.
    if ocr_text in dom_text:
        ratio = len(ocr_text) / max(1, len(dom_text))
        # Una singola parola lunga (es. "Benvenuti") può essere un OCR
        # parziale corretto di un nodo DOM più esteso; numeri/etichette brevi
        # (es. "2027") non diventano invece match solo perché contenuti in un titolo.
        one_long_token = (
            len(ocr_text.split()) == 1 and len(ocr_text) >= 8
            and re.search(r"(?<!\w)" + re.escape(ocr_text) + r"(?!\w)", dom_text)
        )
        if one_long_token and ratio >= 0.18:
            return min(0.96, 0.86 + 0.10 * min(1.0, ratio))
        if len(ocr_text.replace(" ", "")) >= 8 and ratio >= 0.68:
            return min(0.98, 0.88 + 0.10 * ratio)
    if dom_text in ocr_text:
        ratio = len(dom_text) / max(1, len(ocr_text))
        if len(dom_text.replace(" ", "")) >= 8 and ratio >= 0.68:
            return min(0.96, 0.86 + 0.10 * ratio)

    ocr_tokens = [token for token in ocr_text.split() if len(token) >= 2]
    dom_tokens = [token for token in dom_text.split() if len(token) >= 2]
    if not ocr_tokens or not dom_tokens:
        return difflib.SequenceMatcher(None, ocr_text, dom_text, autojunk=False).ratio()

    ocr_set, dom_set = set(ocr_tokens), set(dom_tokens)
    common = len(ocr_set & dom_set)
    precision = common / max(1, len(ocr_set))
    recall = common / max(1, len(dom_set))
    token_f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    sequence_ratio = difflib.SequenceMatcher(None, ocr_text, dom_text, autojunk=False).ratio()
    return max(token_f1, sequence_ratio)



def _multiline_token_subsequence_score(ocr_text: str, dom_text: str) -> float:
    """Punteggio per una riga OCR che è una sottosequenza contigua di un nodo DOM multilinea.

    ``getClientRects()`` può restituire un rettangolo per riga ma il JSON mantiene
    il testo completo del Text node. Un OCR per riga (es. ``LAUREATE E`` oppure
    ``E DI RICERCA``) non coincide quindi con l'intera stringa DOM. Si ammette
    soltanto una sequenza contigua di token, con almeno un token informativo
    (>=4 caratteri); non si accettano articoli/preposizioni isolati.

    Questo punteggio è utilizzato esclusivamente quando lo stesso run DOM ha
    almeno due rettangoli distinti e la geometria della riga è verificata a parte.
    """
    needle = _normalize_match_text(ocr_text).split()
    haystack = _normalize_match_text(dom_text).split()
    if not needle or not haystack or len(needle) > len(haystack):
        return 0.0
    if not any(len(token) >= 4 for token in needle):
        return 0.0
    width = len(needle)
    for start in range(len(haystack) - width + 1):
        if haystack[start:start + width] == needle:
            coverage = width / max(1, len(haystack))
            return min(0.97, 0.90 + 0.06 * coverage)
    return 0.0

def _rectangle_union_area(rectangles: list[tuple[float, float, float, float]]) -> float:
    """Area dell'unione di rettangoli assi-allineati, senza doppio conteggio."""
    valid = [
        (float(x0), float(y0), float(x1), float(y1))
        for x0, y0, x1, y1 in rectangles
        if x1 > x0 and y1 > y0
    ]
    if not valid:
        return 0.0

    x_edges = sorted({coord for rect in valid for coord in (rect[0], rect[2])})
    area = 0.0
    for left, right in zip(x_edges[:-1], x_edges[1:]):
        if right <= left:
            continue
        midpoint = (left + right) / 2.0
        intervals = sorted(
            (y0, y1)
            for x0, y0, x1, y1 in valid
            if x0 < midpoint < x1
        )
        if not intervals:
            continue
        covered = 0.0
        current_start, current_end = intervals[0]
        for y0, y1 in intervals[1:]:
            if y0 <= current_end:
                current_end = max(current_end, y1)
            else:
                covered += current_end - current_start
                current_start, current_end = y0, y1
        covered += current_end - current_start
        area += (right - left) * covered
    return area


def _build_dom_candidate(
    fragments: list[DOMTextFragment],
    ocr_bbox: tuple[int, int, int, int],
    normalized_ocr: str,
    recognized: bool,
    candidate_key: str,
    allow_multiline_subspan: bool = False,
) -> Optional[dict[str, Any]]:
    """Valuta un candidato DOM singolo o aggregato su testo e geometria.

    Per i Text node multilinea consente un OCR che riconosce una singola riga
    (sottosequenza contigua dei token del nodo). Se il rect DOM è appena adiacente
    al box OCR, ammette un piccolo gap verticale solo con forte allineamento X.
    Il recupero non viene applicato ai nodi DOM a riga singola.
    """
    if not fragments:
        return None
    x0, y0, x1, y1 = ocr_bbox
    ocr_width = max(1.0, float(x1 - x0))
    ocr_area = max(1.0, ocr_width * float(y1 - y0))

    rectangles = [(f.x0, f.y0, f.x1, f.y1) for f in fragments]
    intersections = [
        (max(x0, f.x0), max(y0, f.y0), min(x1, f.x1), min(y1, f.y1))
        for f in fragments
    ]
    intersection_area = _rectangle_union_area(intersections)
    dom_union_area = _rectangle_union_area(rectangles)
    geometry_score = min(1.0, intersection_area / ocr_area)
    dom_coverage = min(1.0, intersection_area / max(1.0, dom_union_area))

    # Ogni nodo testuale può produrre più rettangoli (a capo). La sua trascrizione
    # va quindi aggiunta una sola volta, ordinando i nodi secondo l'ordine DOM.
    unique_runs: dict[int, DOMTextFragment] = {}
    for fragment in fragments:
        unique_runs.setdefault(fragment.run_index, fragment)
    ordered_runs = [unique_runs[key] for key in sorted(unique_runs)]
    combined_text = _normalize_match_text(" ".join(item.text for item in ordered_runs))
    text_score = _text_match_score(normalized_ocr, combined_text) if normalized_ocr else None

    multiline_subspan = False
    best_line_gap: Optional[float] = None
    best_line_horizontal: Optional[float] = None
    best_line_left_delta: Optional[float] = None

    # Recupero specifico dei run multilinea: il box OCR può essere una singola
    # riga e avere un gap di pochi pixel rispetto a getClientRects().
    if recognized and allow_multiline_subspan and len(ordered_runs) == 1:
        run_text = ordered_runs[0].normalized_text
        multi_text_score = _multiline_token_subsequence_score(normalized_ocr, run_text)
        line_candidates: list[tuple[float, float, float, DOMTextFragment]] = []
        for fragment in fragments:
            overlap_x = max(0.0, min(float(x1), fragment.x1) - max(float(x0), fragment.x0))
            horizontal_ocr = overlap_x / ocr_width
            horizontal_dom = overlap_x / max(1.0, fragment.x1 - fragment.x0)
            horizontal = max(horizontal_ocr, horizontal_dom)
            vertical_gap = max(0.0, float(fragment.y0) - float(y1), float(y0) - float(fragment.y1))
            left_delta = abs(float(x0) - float(fragment.x0))
            if (
                horizontal >= DOM_MULTILINE_MIN_HORIZONTAL_COVERAGE
                and vertical_gap <= DOM_MULTILINE_MAX_VERTICAL_GAP_PX
                and left_delta <= max(DOM_MULTILINE_MAX_LEFT_EDGE_DELTA_PX, ocr_width * 0.22)
            ):
                line_candidates.append((horizontal, vertical_gap, left_delta, fragment))

        if multi_text_score >= DOM_MULTILINE_MIN_TEXT_SCORE and line_candidates:
            line_candidates.sort(
                key=lambda item: (item[0] - item[1] / max(1.0, DOM_MULTILINE_MAX_VERTICAL_GAP_PX), -item[2]),
                reverse=True,
            )
            horizontal, gap, left_delta, _ = line_candidates[0]
            # Geometria composita: copertura orizzontale, prossimità verticale e
            # allineamento del bordo sinistro. Non viene trattata come IoU.
            near_geometry = (
                0.34
                + 0.38 * min(1.0, horizontal)
                + 0.18 * max(0.0, 1.0 - gap / max(1.0, DOM_MULTILINE_MAX_VERTICAL_GAP_PX))
                + 0.10 * max(0.0, 1.0 - left_delta / max(1.0, DOM_MULTILINE_MAX_LEFT_EDGE_DELTA_PX, ocr_width * 0.22))
            )
            geometry_score = max(geometry_score, min(0.96, near_geometry))
            text_score = max(text_score or 0.0, multi_text_score)
            multiline_subspan = True
            best_line_gap = round(gap, 2)
            best_line_horizontal = round(horizontal, 4)
            best_line_left_delta = round(left_delta, 2)

    if intersection_area <= 0.0 and not multiline_subspan:
        return None

    if recognized:
        text_value = text_score or 0.0
        normal_plausible = (
            (text_value >= DOM_MATCH_MIN_TEXT_SIMILARITY and geometry_score >= 0.35)
            or (text_value >= 0.92 and geometry_score >= 0.15)
        )
        multiline_plausible = (
            multiline_subspan
            and text_value >= DOM_MULTILINE_MIN_TEXT_SCORE
            and geometry_score >= DOM_MULTILINE_MIN_GEOMETRY_SCORE
        )
        plausible = normal_plausible or multiline_plausible
        score = 0.55 * geometry_score + 0.45 * text_value
    else:
        plausible = geometry_score >= 0.78
        score = geometry_score

    if not plausible or score < DOM_MATCH_MIN_SCORE:
        return None

    size_classes = {item.size_class for item in ordered_runs}
    size_class = next(iter(size_classes)) if len(size_classes) == 1 else "MIXED"
    font_sizes = {item.font_size_css_px for item in ordered_runs}
    font_weights = {item.font_weight for item in ordered_runs}
    font_size = next(iter(font_sizes)) if len(font_sizes) == 1 else None
    font_weight = next(iter(font_weights)) if len(font_weights) == 1 else None

    return {
        "candidate_key": candidate_key,
        "score": score,
        "geometry_score": geometry_score,
        "text_similarity": text_score,
        "ocr_coverage": geometry_score,
        "dom_coverage": dom_coverage,
        "size_class": size_class,
        "font_size_css_px": font_size,
        "font_weight": font_weight,
        "tag_name": ordered_runs[0].tag_name if len({r.tag_name for r in ordered_runs}) == 1 else "",
        "selector_path": ordered_runs[0].selector_path if len({r.selector_path for r in ordered_runs}) == 1 else "",
        "run_indices": [item.run_index for item in ordered_runs],
        "candidate_fragment_count": len(fragments),
        "candidate_run_count": len(ordered_runs),
        "vertical_alignment_offset_px": (
            round(float(np.median([item.alignment_offset_px for item in fragments])), 2)
            if fragments else 0.0
        ),
        "multiline_subspan_match": multiline_subspan,
        "geometry_mode": (
            ("MULTILINE_RECT_PROXIMITY" if (best_line_gap or 0.0) > 0 else "MULTILINE_RECT_INTERSECTION")
            if multiline_subspan else "RECT_INTERSECTION"
        ),
        "multiline_line_vertical_gap_px": best_line_gap,
        "multiline_horizontal_coverage": best_line_horizontal,
        "multiline_left_edge_delta_px": best_line_left_delta,
    }

def _build_dom_alignment_anchors(
    regions: list[OCRRegion],
    dom_index: DOMTypographyIndex,
) -> list[dict[str, Any]]:
    """Costruisce ancore di allineamento usando esclusivamente testi normalizzati esatti.

    Le corrispondenze parziali o basate su poche parole non vengono usate come
    ancore: un falso anchor può spostare interi blocchi DOM. I testi esatti possono
    essere cercati oltre il bordo inferiore dello screenshot solo quando il
    frammento DOM è fuori dall'area raster e la posizione orizzontale è forte.
    """
    by_run: dict[int, list[DOMTextFragment]] = {}
    for fragment in dom_index.fragments:
        by_run.setdefault(fragment.run_index, []).append(fragment)
    screenshot_height = float(dom_index.screenshot_height or 0)
    document_height = float(dom_index.document_height or screenshot_height)
    height_mismatch = abs(document_height - screenshot_height)
    # Tolleranza adattiva limitata: non rende globale lo shift e non accetta
    # corrispondenze parziali. Recupera soltanto ancore ESATTE.
    adaptive_anchor_dy = min(
        DOM_ALIGNMENT_MAX_HEIGHT_MISMATCH_ANCHOR_DY_PX,
        max(180.0, height_mismatch + DOM_ALIGNMENT_HEIGHT_MISMATCH_MARGIN_PX),
    )
    anchors: list[dict[str, Any]] = []

    for region in regions:
        if not region.recognized:
            continue
        ocr_text = _normalize_match_text(region.text)
        if len(ocr_text.replace(" ", "")) < 4:
            continue
        x0, y0, x1, y1 = region.bbox
        ocr_width = max(1.0, float(x1 - x0))
        ocr_cx, ocr_cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        local_candidates: list[dict[str, Any]] = []
        distant_candidates: list[dict[str, Any]] = []

        # Le ancore di registrazione restano esclusivamente testuali esatte.
        # Una singola riga OCR di un nodo multilinea non ha una corrispondenza
        # uno-a-uno con il centro di tutti i rect DOM: usarla come ancora può
        # scegliere il rect sbagliato della stessa Text node e introdurre offset
        # discordanti. Le sottosequenze multilinea sono usate solo nel matching
        # finale, dopo che l'allineamento è stato stimato da ancore esatte vicine.
        for run_index, fragments in by_run.items():
            if not fragments or fragments[0].normalized_text != ocr_text:
                continue
            text_anchor_score = 1.0
            for fragment in fragments:
                overlap_x = max(0.0, min(float(x1), fragment.x1) - max(float(x0), fragment.x0))
                overlap_ocr = overlap_x / ocr_width
                overlap_dom = overlap_x / max(1.0, fragment.x1 - fragment.x0)
                left_delta = abs(float(x0) - fragment.x0)
                dx = abs(ocr_cx - (fragment.x0 + fragment.x1) / 2.0)
                dom_cy = (fragment.y0 + fragment.y1) / 2.0
                dy = abs(ocr_cy - dom_cy)
                if max(overlap_ocr, overlap_dom) < 0.60:
                    continue
                if left_delta > max(90.0, ocr_width * 0.30) and dx > max(100.0, ocr_width * 0.30):
                    continue
                local = dy <= adaptive_anchor_dy
                offscreen = (
                    screenshot_height > 0
                    and fragment.y0 >= screenshot_height - 40.0
                    and fragment.y0 <= document_height + 40.0
                    and dy <= max(250.0, document_height - screenshot_height + 180.0)
                )
                if not local and not offscreen:
                    continue
                score = (
                    0.48 * max(overlap_ocr, overlap_dom)
                    + 0.27 * max(0.0, 1.0 - left_delta / max(1.0, max(90.0, ocr_width * 0.30)))
                    + 0.25 * (max(0.0, 1.0 - dy / max(180.0, adaptive_anchor_dy)) if local else 0.70)
                )
                item = {
                    "score": score,
                    "text_anchor_score": text_anchor_score,
                    "run_index": run_index,
                    "fragment": fragment,
                    "overlap_x_ocr": overlap_ocr,
                    "overlap_x_dom": overlap_dom,
                    "left_delta": left_delta,
                    "dx": dx,
                    "dy": dy,
                    "local": local,
                }
                (local_candidates if local else distant_candidates).append(item)

        # Una corrispondenza in pagina ha precedenza su una possibile omonimia
        # fuori pagina. Più rect della STESSA Text node non sono candidati
        # indipendenti: rappresentano le diverse righe dello stesso elemento.
        # Prima del controllo di ambiguità si conserva quindi il rect migliore
        # per run_index; soltanto run DOM distinti possono competere tra loro.
        raw_candidates = local_candidates if local_candidates else distant_candidates
        best_by_run: dict[int, dict[str, Any]] = {}
        for candidate in raw_candidates:
            run_id = int(candidate["run_index"])
            previous = best_by_run.get(run_id)
            candidate_key = (
                float(candidate["score"]),
                -float(candidate["dy"]),
                -float(candidate["left_delta"]),
            )
            previous_key = (
                float(previous["score"]),
                -float(previous["dy"]),
                -float(previous["left_delta"]),
            ) if previous is not None else None
            if previous is None or candidate_key > previous_key:
                best_by_run[run_id] = candidate
        candidates = sorted(best_by_run.values(), key=lambda item: item["score"], reverse=True)
        if not candidates:
            continue
        top = candidates[0]
        second = candidates[1] if len(candidates) > 1 else None
        if second and top["score"] - second["score"] < 0.07:
            continue
        fragment = top["fragment"]
        dom_cy = (fragment.y0 + fragment.y1) / 2.0
        anchors.append({
            "region_id": region.index,
            "dom_run_index": fragment.run_index,
            "dom_y_center_px": dom_cy,
            "dom_x_center_px": (fragment.x0 + fragment.x1) / 2.0,
            "ocr_y_center_px": ocr_cy,
            "ocr_x_center_px": ocr_cx,
            "delta_y_px": ocr_cy - dom_cy,
            "score": top["score"],
            "text_similarity": round(float(top.get("text_anchor_score", 1.0)), 4),
            "horizontal_overlap": max(top["overlap_x_ocr"], top["overlap_x_dom"]),
            "anchor_kind": (
                ("exact_local" if top["local"] and top["dy"] <= 180.0
                 else "exact_height_mismatch" if top["local"] else "exact_offscreen")
                if top.get("text_anchor_score", 1.0) >= 0.999
                else ("multiline_substring_local" if top["local"] else "multiline_substring_offscreen")
            ),
            "dom_role": fragment.role_signature,
            "dom_component": fragment.component_signature,
        })
    return anchors


def _weighted_median(values: list[float], weights: list[float]) -> float:
    """Mediana pesata deterministica per gli offset locali."""
    if not values:
        return 0.0
    pairs = sorted(zip(values, weights), key=lambda item: item[0])
    total = sum(max(0.0, float(weight)) for _, weight in pairs)
    if total <= 0.0:
        return float(np.median(values))
    cumulative = 0.0
    for value, weight in pairs:
        cumulative += max(0.0, float(weight))
        if cumulative >= total / 2.0:
            return float(value)
    return float(pairs[-1][0])


def _cluster_dom_anchors(anchors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Raggruppa ancore della stessa riga/area, senza fondere colonne distinte."""
    groups: list[list[dict[str, Any]]] = []
    for anchor in sorted(anchors, key=lambda a: (a["dom_y_center_px"], a["dom_x_center_px"])):
        selected = None
        for group in reversed(groups[-8:]):
            gy = float(np.median([item["dom_y_center_px"] for item in group]))
            gx = float(np.median([item["dom_x_center_px"] for item in group]))
            if abs(anchor["dom_y_center_px"] - gy) <= 16.0 and abs(anchor["dom_x_center_px"] - gx) <= 420.0:
                selected = group
                break
        if selected is None:
            groups.append([anchor])
        else:
            selected.append(anchor)

    output: list[dict[str, Any]] = []
    for group in groups:
        deltas = [float(item["delta_y_px"]) for item in group]
        median = float(np.median(deltas))
        spread = max(deltas) - min(deltas)
        # Un gruppo con offset contraddittori può riflettere contenuti duplicati:
        # non deve essere propagato agli altri frammenti.
        if spread > 18.0:
            continue
        weights = [max(0.1, float(item["score"])) for item in group]
        output.append({
            "x": float(np.median([item["dom_x_center_px"] for item in group])),
            "y": float(np.median([item["dom_y_center_px"] for item in group])),
            "delta": _weighted_median(deltas, weights),
            "score": float(np.median([item["score"] for item in group])),
            "count": len(group),
            "anchor_kinds": sorted({str(item["anchor_kind"]) for item in group}),
            "roles": sorted({str(item.get("dom_role", "")) for item in group if item.get("dom_role")}),
        })
    return output


def _estimate_spatial_dom_offset(
    dom_x: float,
    dom_y: float,
    groups: list[dict[str, Any]],
) -> float:
    """Stima uno shift verticale con vicinanza bidimensionale (x,y).

    La componente orizzontale evita di mediare ancore appartenenti a colonne
    diverse, ad esempio un calendario laterale e le card degli eventi. La stima
    usa poche ancore vicine e non interpola attraverso vuoti molto ampi.
    """
    candidates = []
    for group in groups:
        dx = abs(float(group["x"]) - dom_x)
        dy = abs(float(group["y"]) - dom_y)
        if dx > 900.0 or dy > 620.0:
            continue
        distance = math.sqrt((dx / 500.0) ** 2 + (dy / 260.0) ** 2)
        if distance > 2.25:
            continue
        weight = (
            max(0.1, float(group["score"]))
            * math.sqrt(min(int(group["count"]), 4))
            / (1.0 + distance)
        )
        candidates.append((distance, weight, float(group["delta"]), group))
    if not candidates:
        return 0.0
    candidates.sort(key=lambda item: item[0])
    nearest = candidates[:5]
    # Se due ancore quasi equidistanti danno offset incompatibili, scegliere la
    # più vicina è più prudente di una media che sposterebbe la regione a metà.
    if (
        len(nearest) >= 2
        and abs(nearest[0][2] - nearest[1][2]) > 28.0
        and nearest[1][0] - nearest[0][0] < 0.25
    ):
        return float(nearest[0][2])
    return _weighted_median(
        [item[2] for item in nearest], [item[1] for item in nearest]
    )


def align_dom_index_to_screenshot(
    regions: list[OCRRegion],
    dom_index: DOMTypographyIndex,
) -> tuple[DOMTypographyIndex, dict[str, Any]]:
    """Registra i frammenti DOM con ancore testuali esatte e localmente distribuite."""
    anchors = _build_dom_alignment_anchors(regions, dom_index)
    groups = _cluster_dom_anchors(anchors)
    if not groups:
        return dom_index, {
            "alignment_method": "exact_anchors_insufficient",
            "alignment_anchors_used": len(anchors),
            "alignment_anchor_groups": 0,
            "alignment_fragments_shifted": 0,
            "alignment_offset_median_px": 0.0,
            "alignment_offset_min_px": 0.0,
            "alignment_offset_max_px": 0.0,
            "alignment_anchors": anchors,
        }

    aligned: list[DOMTextFragment] = []
    offsets: list[float] = []
    shifted = 0
    for fragment in dom_index.fragments:
        cx = (fragment.x0 + fragment.x1) / 2.0
        cy = (fragment.y0 + fragment.y1) / 2.0
        offset = _estimate_spatial_dom_offset(cx, cy, groups)
        offsets.append(offset)
        if abs(offset) >= 1.0:
            shifted += 1
        aligned.append(DOMTextFragment(
            run_index=fragment.run_index,
            text=fragment.text,
            normalized_text=fragment.normalized_text,
            x0=fragment.x0,
            y0=fragment.y0 + offset,
            x1=fragment.x1,
            y1=fragment.y1 + offset,
            size_class=fragment.size_class,
            font_size_css_px=fragment.font_size_css_px,
            font_weight=fragment.font_weight,
            tag_name=fragment.tag_name,
            selector_path=fragment.selector_path,
            alignment_offset_px=offset,
            role_signature=fragment.role_signature,
            component_signature=fragment.component_signature,
            parent_signature=fragment.parent_signature,
            element_classes=fragment.element_classes,
            source_type=fragment.source_type,
        ))

    info = {
        "alignment_method": "spatial_exact_text_anchors",
        "alignment_anchors_used": len(anchors),
        "alignment_anchor_groups": len(groups),
        "alignment_fragments_shifted": shifted,
        "alignment_offset_median_px": round(float(np.median(offsets)), 2) if offsets else 0.0,
        "alignment_offset_min_px": round(float(np.min(offsets)), 2) if offsets else 0.0,
        "alignment_offset_max_px": round(float(np.max(offsets)), 2) if offsets else 0.0,
        "alignment_anchors": [
            {
                **anchor,
                "dom_y_center_px": round(float(anchor["dom_y_center_px"]), 2),
                "dom_x_center_px": round(float(anchor["dom_x_center_px"]), 2),
                "ocr_y_center_px": round(float(anchor["ocr_y_center_px"]), 2),
                "ocr_x_center_px": round(float(anchor["ocr_x_center_px"]), 2),
                "delta_y_px": round(float(anchor["delta_y_px"]), 2),
                "score": round(float(anchor["score"]), 4),
                "horizontal_overlap": round(float(anchor["horizontal_overlap"]), 4),
            }
            for anchor in anchors
        ],
        "alignment_anchor_groups_summary": [
            {key: (round(value, 2) if isinstance(value, float) else value)
             for key, value in group.items()}
            for group in groups
        ],
    }
    return DOMTypographyIndex(
        aligned,
        cell_size=dom_index.cell_size,
        screenshot_width=dom_index.screenshot_width,
        screenshot_height=dom_index.screenshot_height,
        document_height=dom_index.document_height,
    ), info


def _style_proxy_candidate(
    fragments: list[DOMTextFragment],
    ocr_bbox: tuple[int, int, int, int],
    candidate_key: str,
    role_hint: str = "",
) -> Optional[dict[str, Any]]:
    """Associa la classe tipografica a un ruolo DOM vicino, senza fingere testo identico.

    Il candidato è ammesso quando:
    - il box OCR è contenuto in un frammento DOM più ampio (OCR può aver riconosciuto
      soltanto una parte di una riga); oppure
    - esiste una sovrapposizione geometrica forte; oppure
    - i rettangoli sono adiacenti per pochi pixel ma hanno bordo sinistro e posizione
      verticale compatibili (arrotondamenti e differenze di rendering).
    Il ruolo CSS deve essere identificabile e la classe WCAG non deve essere mista.
    """
    if not fragments:
        return None
    x0, y0, x1, y1 = ocr_bbox
    ow, oh = max(1.0, x1 - x0), max(1.0, y1 - y0)
    rects = [(f.x0, f.y0, f.x1, f.y1) for f in fragments]
    ix_rects = [
        (max(x0, f.x0), max(y0, f.y0), min(x1, f.x1), min(y1, f.y1))
        for f in fragments
    ]
    ix_area = _rectangle_union_area(ix_rects)
    ocr_area = ow * oh
    x_intersections = [max(0.0, min(x1, f.x1) - max(x0, f.x0)) for f in fragments]
    best_index = max(range(len(fragments)), key=lambda i: x_intersections[i])
    best_fragment = fragments[best_index]
    x_intersection = x_intersections[best_index]
    x_ocr = min(1.0, x_intersection / ow)
    x_dom = min(1.0, x_intersection / max(1.0, best_fragment.x1 - best_fragment.x0))
    ocr_coverage = min(1.0, ix_area / ocr_area) if ix_area > 0 else 0.0

    left_delta = abs(x0 - best_fragment.x0)
    left_tolerance = max(24.0, ow * 0.12)
    left_alignment = max(0.0, 1.0 - left_delta / left_tolerance)
    gap_y = min(max(0.0, max(f.y0 - y1, y0 - f.y1)) for f in fragments)
    center_y_distance = min(
        abs((y0 + y1) / 2.0 - (f.y0 + f.y1) / 2.0) for f in fragments
    )
    vertical_overlap = ocr_coverage

    # Tre percorsi geometrici: box OCR dentro una riga DOM; sovrapposizione
    # bidirezionale; righe adiacenti con offset inferiore a 20 px e allineamento.
    contained_in_dom_line = (
        x_ocr >= 0.78
        and x0 >= best_fragment.x0 - 8.0
        and x1 <= best_fragment.x1 + 8.0
        and vertical_overlap >= 0.45
    )
    left_aligned_subspan = (
        x_ocr >= 0.78 and left_delta <= left_tolerance
        and (vertical_overlap >= 0.45 or (gap_y <= 4.0 and center_y_distance <= max(34.0, oh * 1.2)))
    )
    contained_subspan = contained_in_dom_line or left_aligned_subspan
    bidirectional_overlap = x_ocr >= 0.42 and x_dom >= 0.62 and vertical_overlap >= 0.30
    adjacent_same_line = (
        gap_y <= 24.0
        and center_y_distance <= max(48.0, oh * 1.8)
        and left_delta <= left_tolerance
        and x_ocr >= 0.52
        and x_dom >= 0.55
    )
    if not (contained_subspan or bidirectional_overlap or adjacent_same_line):
        return None

    roles = {fragment.role_signature for fragment in fragments if fragment.role_signature}
    if role_hint and role_hint not in roles:
        return None
    if not roles:
        return None
    size_classes = {fragment.size_class for fragment in fragments}
    if len(size_classes) != 1 or next(iter(size_classes)) not in {"NORMAL", "LARGE"}:
        return None
    size_class = next(iter(size_classes))

    geometry_component = max(
        vertical_overlap,
        min(1.0, max(0.0, 1.0 - gap_y / 22.0)),
    )
    score = (
        0.35 * max(x_ocr, x_dom)
        + 0.30 * geometry_component
        + 0.20 * left_alignment
        + 0.15 * (1.0 if role_hint and role_hint in roles else 0.88)
    )
    # Box OCR talvolta copre una parola o una riga di un titolo dinamico, mentre
    # il DOM della seconda visita mantiene il rettangolo del titolo intero. Se
    # l'allineamento orizzontale è quasi perfetto e la distanza verticale resta
    # entro la soglia di adiacenza, il solo basso overlap verticale non deve
    # annullare una corrispondenza di ruolo altrimenti molto forte.
    if (
        adjacent_same_line
        and x_ocr >= 0.90
        and left_delta <= 8.0
        and gap_y <= 24.0
    ):
        score = max(score, 0.70)
    if score < 0.68:
        return None

    unique_runs = sorted({fragment.run_index for fragment in fragments})
    reference_sizes = sorted({fragment.font_size_css_px for fragment in fragments if fragment.font_size_css_px is not None})
    reference_weights = sorted({fragment.font_weight for fragment in fragments if fragment.font_weight is not None})
    return {
        "candidate_key": candidate_key,
        "score": score,
        "geometry_score": ocr_coverage,
        "text_similarity": None,
        "size_class": size_class,
        "font_size_css_px": None,
        "font_weight": None,
        "reference_font_sizes_css_px": reference_sizes,
        "reference_font_weights": reference_weights,
        "tag_name": best_fragment.tag_name,
        "selector_path": best_fragment.selector_path,
        "run_indices": unique_runs,
        "candidate_fragment_count": len(fragments),
        "candidate_run_count": len(unique_runs),
        "role_signatures": sorted(roles),
        "component_signatures": sorted({f.component_signature for f in fragments if f.component_signature}),
        "vertical_alignment_offset_px": round(float(np.median([f.alignment_offset_px for f in fragments])), 2),
        "proxy_horizontal_ocr_coverage": round(x_ocr, 4),
        "proxy_horizontal_dom_coverage": round(x_dom, 4),
        "proxy_vertical_coverage": round(vertical_overlap, 4),
        "proxy_vertical_gap_px": round(gap_y, 2),
        "proxy_left_edge_delta_px": round(left_delta, 2),
        "proxy_geometry_mode": (
            "CONTAINED_SUBSPAN" if contained_subspan else
            "BIDIRECTIONAL_OVERLAP" if bidirectional_overlap else "ADJACENT_SAME_LINE"
        ),
    }


def _build_style_proxy_candidates(
    nearby: list[DOMTextFragment],
    ocr_bbox: tuple[int, int, int, int],
    role_hint: str = "",
) -> list[dict[str, Any]]:
    """Genera candidati per nodo singolo e per più Text node dello stesso elemento."""
    candidates: dict[str, dict[str, Any]] = {}
    by_run: dict[int, list[DOMTextFragment]] = {}
    for fragment in nearby:
        by_run.setdefault(fragment.run_index, []).append(fragment)
    for run_index, fragments in by_run.items():
        candidate = _style_proxy_candidate(
            fragments, ocr_bbox, f"style_run:{run_index}", role_hint
        )
        if candidate is not None:
            candidates[candidate["candidate_key"]] = candidate

    # Testo composito (es. data + titolo in un h3) prodotto da nodi fratelli.
    by_parent: dict[str, list[DOMTextFragment]] = {}
    for fragment in nearby:
        if fragment.parent_signature:
            by_parent.setdefault(fragment.parent_signature, []).append(fragment)
    for parent, fragments in by_parent.items():
        unique_runs = {fragment.run_index for fragment in fragments}
        if len(unique_runs) < 2 or len(unique_runs) > 5:
            continue
        # Non aggregare elementi che appartengono a componenti semanticamente
        # differenti; le combinazioni news date+title sono un caso esplicito.
        path = parent.casefold()
        if "news-mag__titolo" in path:
            composite_role = "news_title_group"
            if role_hint and role_hint not in {"news_title", "news_date"}:
                continue
        else:
            roles = {fragment.role_signature for fragment in fragments if fragment.role_signature}
            if len(roles) != 1:
                continue
            composite_role = next(iter(roles))
            if role_hint and role_hint != composite_role:
                continue
        size_classes = {fragment.size_class for fragment in fragments}
        if len(size_classes) != 1:
            continue
        candidate = _style_proxy_candidate(
            fragments, ocr_bbox, f"style_parent:{parent}", role_hint
        )
        if candidate is not None:
            candidate["role_signatures"] = sorted(
                {fragment.role_signature for fragment in fragments if fragment.role_signature}
            ) or [composite_role]
            candidates[candidate["candidate_key"]] = candidate
    return sorted(candidates.values(), key=lambda item: item["score"], reverse=True)



def _global_event_role_style_proxy(
    region: OCRRegion,
    dom_index: DOMTypographyIndex,
    role_hint: str,
) -> Optional[dict[str, Any]]:
    """Recupera la classe WCAG da un template CSS di ruolo evento univoco.

    Ammesso solo per etichette lessicalmente non ambigue (INIZIA, giorni, date,
    ONLINE/IN PRESENZA), solo quando il box OCR ricade nell'area del componente
    eventi individuata dai metadati DOM e tutti i nodi DOM dello stesso ruolo
    condividono la medesima classe WCAG.

    Non trasferisce font-size/font-weight al testo corrente: riporta soltanto la
    classe e i valori tipografici di riferimento del ruolo, marcando il match come
    template strutturale globale.
    """
    allowed_roles = {"event_status", "event_weekday", "event_date", "event_location"}
    if role_hint not in allowed_roles:
        return None

    event_fragments = [f for f in dom_index.fragments if f.component_signature == "eventi"]
    role_fragments = [
        f for f in dom_index.fragments
        if f.role_signature == role_hint and f.size_class in {"NORMAL", "LARGE"}
    ]
    if not role_fragments:
        return None
    classes = {f.size_class for f in role_fragments}
    if len(classes) != 1:
        return None
    size_class = next(iter(classes))

    # Il componente deve essere identificabile nello screenshot e il box OCR
    # deve ricadere nella sua fascia spaziale; evita di usare un template evento
    # per una parola omonima in una sezione diversa della homepage.
    envelope_source = event_fragments or role_fragments
    min_x = min(f.x0 for f in envelope_source) - 48.0
    max_x = max(f.x1 for f in envelope_source) + 48.0
    min_y = min(f.y0 for f in envelope_source) - 55.0
    max_y = max(f.y1 for f in envelope_source) + 55.0
    x0, y0, x1, y1 = region.bbox
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    if not (min_x <= cx <= max_x and min_y <= cy <= max_y):
        return None

    reference_sizes = sorted({f.font_size_css_px for f in role_fragments if f.font_size_css_px is not None})
    reference_weights = sorted({f.font_weight for f in role_fragments if f.font_weight is not None})
    run_indices = sorted({f.run_index for f in role_fragments})
    return {
        "candidate_key": f"global_event_role:{role_hint}",
        "score": 0.76,
        "geometry_score": 0.0,
        "text_similarity": None,
        "size_class": size_class,
        "font_size_css_px": None,
        "font_weight": None,
        "reference_font_sizes_css_px": reference_sizes,
        "reference_font_weights": reference_weights,
        "tag_name": "",
        "selector_path": role_fragments[0].selector_path,
        "run_indices": run_indices,
        "candidate_fragment_count": len(role_fragments),
        "candidate_run_count": len(run_indices),
        "role_signatures": [role_hint],
        "component_signatures": ["eventi"],
        "vertical_alignment_offset_px": None,
        "proxy_geometry_mode": "GLOBAL_ROLE_TEMPLATE",
    }


def associate_ocr_regions_with_dom(
    regions: list[OCRRegion],
    dom_index: Optional[DOMTypographyIndex],
    metadata_status: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Associa OCR-DOM con tre livelli: testo esatto, testo geometrico, proxy CSS strutturale.

    Il matching strutturale non afferma che la trascrizione OCR coincida con il
    vecchio contenuto DOM: deduce soltanto la classe tipografica dalla stessa
    posizione/ruolo del componente, e la registra esplicitamente come proxy.
    """
    matches: list[dict[str, Any]] = []
    stats: dict[str, Any] = {
        "matched_normal": 0,
        "matched_large": 0,
        "matched_unknown": 0,
        "matched_style_proxy": 0,
        "matched_style_proxy_normal": 0,
        "matched_style_proxy_large": 0,
        "matched_global_role_proxy": 0,
        "matched_composite": 0,
        "ambiguous": 0,
        "unmatched": 0,
        "metadata_unavailable": 0,
        "matched_textual": 0,
        "matched_exact": 0,
        "matched_exact_unique_run_override": 0,
        "matched_multiline_subspan": 0,
    }
    alignment_info: dict[str, Any] = {
        "alignment_method": "not_applied",
        "alignment_anchors_used": 0,
        "alignment_anchor_groups": 0,
        "alignment_fragments_shifted": 0,
        "alignment_offset_median_px": 0.0,
        "alignment_offset_min_px": 0.0,
        "alignment_offset_max_px": 0.0,
        "alignment_anchors": [],
    }
    if dom_index is not None and dom_index.fragments and regions:
        dom_index, alignment_info = align_dom_index_to_screenshot(regions, dom_index)

    for region in regions:
        empty = {
            "status": "UNMATCHED",
            "size_class": "UNKNOWN",
            "required_contrast_ratio": None,
            "font_size_css_px": None,
            "font_weight": None,
            "tag_name": "",
            "selector_path": "",
            "dom_run_index": None,
            "dom_run_indices": [],
            "match_score": None,
            "geometry_score": None,
            "text_similarity": None,
            "candidate_count": 0,
            "candidate_method": "none",
            "association_kind": "UNMATCHED",
        }
        if dom_index is None:
            item = dict(empty)
            item["status"] = "METADATA_UNAVAILABLE"
            item["association_kind"] = "METADATA_UNAVAILABLE"
            matches.append(item)
            stats["metadata_unavailable"] += 1
            continue

        x0, y0, x1, y1 = region.bbox
        normalized_ocr = _normalize_match_text(region.text) if region.recognized else ""
        # Un margine contenuto recupera box OCR leggermente più stretti o spostati
        # rispetto ai rect CSS, senza attribuire la tipografia a elementi lontani.
        # I nodi multilinea possono avere rect getClientRects() separati dal box
        # OCR di una singola riga. L'indice cerca quindi in una fascia verticale
        # più ampia; l'associazione resta vincolata dal controllo locale del gap,
        # dell'allineamento orizzontale e della sottosequenza testuale.
        nearby = dom_index.candidates(
            x0 - 24, y0 - DOM_MULTILINE_QUERY_PAD_PX,
            x1 + 24, y1 + DOM_MULTILINE_QUERY_PAD_PX,
        )
        candidates: dict[str, dict[str, Any]] = {}

        # 1. Matching testuale/geometrico tradizionale, invariato nella sostanza.
        by_run: dict[int, list[DOMTextFragment]] = {}
        for fragment in nearby:
            by_run.setdefault(fragment.run_index, []).append(fragment)
        for run_index, fragments in by_run.items():
            candidate = _build_dom_candidate(
                fragments, region.bbox, normalized_ocr, region.recognized,
                candidate_key=f"run:{run_index}",
                allow_multiline_subspan=(dom_index.run_fragment_counts.get(run_index, 0) >= 2),
            )
            if candidate is not None:
                candidates[candidate["candidate_key"]] = candidate

        by_selector: dict[str, list[DOMTextFragment]] = {}
        for fragment in nearby:
            if fragment.selector_path:
                by_selector.setdefault(fragment.selector_path, []).append(fragment)
        for selector, fragments in by_selector.items():
            if len({item.run_index for item in fragments}) < 2:
                continue
            candidate = _build_dom_candidate(
                fragments, region.bbox, normalized_ocr, region.recognized,
                candidate_key=f"element:{selector}",
            )
            if candidate is not None:
                candidates[candidate["candidate_key"]] = candidate

        by_parent: dict[str, list[DOMTextFragment]] = {}
        for fragment in nearby:
            if fragment.parent_signature:
                by_parent.setdefault(fragment.parent_signature, []).append(fragment)
            else:
                parts = [part.strip() for part in fragment.selector_path.split(">") if part.strip()]
                if len(parts) >= 2:
                    by_parent.setdefault(" > ".join(parts[:-1]), []).append(fragment)
        for parent_selector, fragments in by_parent.items():
            if len({item.run_index for item in fragments}) < 2:
                continue
            if len({item.selector_path for item in fragments}) < 2:
                continue
            candidate = _build_dom_candidate(
                fragments, region.bbox, normalized_ocr, region.recognized,
                candidate_key=f"parent:{parent_selector}",
            )
            if candidate is not None:
                candidates[candidate["candidate_key"]] = candidate

        ranked = sorted(candidates.values(), key=lambda item: item["score"], reverse=True)
        selected: Optional[dict[str, Any]] = None
        proxy_ranked: list[dict[str, Any]] = []
        association_kind = "TEXT_GEOMETRY"
        status = ""
        size_class = "UNKNOWN"
        required: Optional[float] = None

        if ranked:
            best_score = ranked[0]["score"]
            near_ranked = [item for item in ranked if item["score"] >= best_score - DOM_MATCH_NEAR_TIE]
            near_classes = {item["size_class"] for item in near_ranked}
            top = ranked[0]

            # Nota: un nodo DOM che contiene ESATTAMENTE l'intera trascrizione OCR
            # deve prevalere su un candidato aggregato (elemento/parent) che ingloba
            # anche altri nodi e per questo risulta MIXED. Il conflitto precedente
            # produceva falsi AMBIGUOUS anche quando esisteva un unico text node
            # esatto, visibile e geometricamente ben sovrapposto.
            # La precedenza è deliberatamente stretta: testo normalizzato identico,
            # un solo run DOM esatto nell'intera pagina, un solo run nel candidato,
            # classe tipografica univoca e copertura geometrica forte. Se il testo
            # esatto compare più volte o la geometria è debole, resta la policy
            # conservativa precedente (incluso AMBIGUOUS).
            exact_dom_run_ids = {
                fragment.run_index
                for fragment in dom_index.fragments
                if normalized_ocr and fragment.normalized_text == normalized_ocr
            }
            exact_single_run = [
                candidate for candidate in ranked
                if candidate.get("candidate_key", "").startswith("run:")
                and candidate.get("text_similarity") is not None
                and candidate.get("text_similarity") >= 0.999
                and candidate.get("candidate_run_count") == 1
                and candidate.get("size_class") in {"NORMAL", "LARGE"}
                and candidate.get("geometry_score", 0.0) >= DOM_EXACT_RUN_MIN_GEOMETRY
                and len(exact_dom_run_ids) == 1
                and candidate.get("run_indices", [None])[0] in exact_dom_run_ids
            ]

            exact_override = False
            if len(exact_single_run) == 1:
                exact_candidate = exact_single_run[0]
                exact_run_index = exact_candidate.get("run_indices", [None])[0]
                # Il tie-break è ammesso soltanto quando i candidati concorrenti
                # sono aggregazioni dello STESSO nodo esatto (parent/element) e
                # non un altro text node indipendente con tipografia differente.
                # Quest'ultima situazione, ad esempio un titolo "Benvenuti" sopra
                # un paragrafo "Benvenuti all'Università", deve restare ambigua.
                competing_near = [item for item in near_ranked if item is not exact_candidate]
                aggregation_only = all(
                    item.get("candidate_key", "").split(":", 1)[0] in {"element", "parent"}
                    and exact_run_index in item.get("run_indices", [])
                    for item in competing_near
                )
                exact_override = (
                    exact_candidate in near_ranked
                    and aggregation_only
                )

            # Nota: una regione OCR può rappresentare una singola riga di un
            # Text node DOM che va a capo su più rect. Se la sottosequenza di
            # parole identifica un unico run multilinea nel documento e la
            # geometria della riga è forte, il run prevale sugli aggregati dello
            # stesso nodo (element/parent), ma non su un altro nodo indipendente.
            multiline_subspan_candidates = [
                candidate for candidate in ranked
                if candidate.get("candidate_key", "").startswith("run:")
                and candidate.get("multiline_subspan_match") is True
                and candidate.get("candidate_run_count") == 1
                and candidate.get("size_class") in {"NORMAL", "LARGE"}
                and candidate.get("geometry_score", 0.0) >= DOM_MULTILINE_MIN_OVERRIDE_GEOMETRY
                and candidate.get("text_similarity", 0.0) >= DOM_MULTILINE_MIN_TEXT_SCORE
                and dom_index.run_fragment_counts.get(candidate.get("run_indices", [None])[0], 0) >= 2
            ]
            multiline_override = False
            if len(multiline_subspan_candidates) == 1:
                multiline_candidate = multiline_subspan_candidates[0]
                multiline_run_index = multiline_candidate.get("run_indices", [None])[0]
                # La disambiguazione è locale alla regione: una parola può
                # comparire anche in altri punti della homepage, ma quei nodi
                # lontani non sono candidati geometrici per questo box OCR.
                # Se un secondo run indipendente è realmente vicino, compare in
                # near_ranked e l'override viene negato; se competono solo
                # aggregazioni dello stesso run, prevale il Text node multilinea.
                competing_near = [item for item in near_ranked if item is not multiline_candidate]
                aggregation_only = all(
                    item.get("candidate_key", "").split(":", 1)[0] in {"element", "parent"}
                    and multiline_run_index in item.get("run_indices", [])
                    for item in competing_near
                )
                multiline_override = (
                    multiline_candidate in near_ranked
                    and aggregation_only
                )

            if exact_override:
                selected = exact_single_run[0]
                size_class = selected["size_class"]
                status = "MATCHED_NORMAL" if size_class == "NORMAL" else "MATCHED_LARGE"
                required = 4.5 if size_class == "NORMAL" else 3.0
                association_kind = "EXACT_UNIQUE_DOM_TEXT"
                stats["matched_textual"] += 1
                stats["matched_exact"] += 1
                stats["matched_exact_unique_run_override"] = (
                    stats.get("matched_exact_unique_run_override", 0) + 1
                )
            elif multiline_override:
                selected = multiline_subspan_candidates[0]
                size_class = selected["size_class"]
                status = "MATCHED_NORMAL" if size_class == "NORMAL" else "MATCHED_LARGE"
                required = 4.5 if size_class == "NORMAL" else 3.0
                association_kind = "MULTILINE_RUN_SUBSPAN"
                stats["matched_textual"] += 1
                stats["matched_multiline_subspan"] = stats.get("matched_multiline_subspan", 0) + 1
            elif len(near_classes) > 1 or top["size_class"] == "MIXED":
                status = "AMBIGUOUS"
                stats["ambiguous"] += 1
                item = dict(empty)
                item.update({
                    "status": status,
                    "candidate_count": len(ranked),
                    "candidate_method": "text_geometry",
                    "candidate_classes": sorted(near_classes),
                    "association_kind": "AMBIGUOUS",
                })
                matches.append(item)
                continue
            else:
                selected = top
                size_class = top["size_class"]
                status = "MATCHED_NORMAL" if size_class == "NORMAL" else (
                    "MATCHED_LARGE" if size_class == "LARGE" else "MATCHED_UNKNOWN"
                )
                required = 4.5 if size_class == "NORMAL" else 3.0 if size_class == "LARGE" else None
                stats["matched_textual"] += 1
                if top.get("text_similarity") is not None and top.get("text_similarity", 0.0) >= 0.92:
                    stats["matched_exact"] += 1
                if top.get("candidate_run_count", 1) > 1:
                    stats["matched_composite"] += 1

        # 2. Proxy strutturale: solo se non esiste un matching testuale affidabile.
        if selected is None and region.recognized:
            role_hint = _ocr_role_hint(region.text)
            proxy_ranked = _build_style_proxy_candidates(nearby, region.bbox, role_hint)
            if not proxy_ranked:
                global_proxy = _global_event_role_style_proxy(region, dom_index, role_hint)
                if global_proxy is not None:
                    proxy_ranked = [global_proxy]

            if proxy_ranked:
                best_score = proxy_ranked[0]["score"]
                near_proxy = [item for item in proxy_ranked if item["score"] >= best_score - 0.08]
                proxy_classes = {item["size_class"] for item in near_proxy}
                if len(proxy_classes) > 1:
                    stats["ambiguous"] += 1
                    item = dict(empty)
                    item.update({
                        "status": "AMBIGUOUS",
                        "candidate_count": len(proxy_ranked),
                        "candidate_method": "component_style_proxy",
                        "candidate_classes": sorted(proxy_classes),
                        "association_kind": "AMBIGUOUS_STYLE_PROXY",
                    })
                    matches.append(item)
                    continue
                selected = proxy_ranked[0]
                size_class = selected["size_class"]
                status = "MATCHED_STYLE_NORMAL" if size_class == "NORMAL" else "MATCHED_STYLE_LARGE"
                required = 4.5 if size_class == "NORMAL" else 3.0
                association_kind = (
                    "GLOBAL_ROLE_STYLE_TEMPLATE"
                    if selected.get("proxy_geometry_mode") == "GLOBAL_ROLE_TEMPLATE"
                    else "COMPONENT_STYLE_PROXY"
                )
                stats["matched_style_proxy"] += 1
                if association_kind == "GLOBAL_ROLE_STYLE_TEMPLATE":
                    stats["matched_global_role_proxy"] = stats.get("matched_global_role_proxy", 0) + 1
                if size_class == "NORMAL":
                    stats["matched_style_proxy_normal"] += 1
                else:
                    stats["matched_style_proxy_large"] += 1

        if selected is None:
            stats["unmatched"] += 1
            item = dict(empty)
            item["candidate_count"] = len(ranked)
            matches.append(item)
            continue

        if status in {"MATCHED_NORMAL", "MATCHED_STYLE_NORMAL"}:
            stats["matched_normal"] += 1
        elif status in {"MATCHED_LARGE", "MATCHED_STYLE_LARGE"}:
            stats["matched_large"] += 1
        else:
            stats["matched_unknown"] += 1

        run_indices = selected.get("run_indices", [])
        if not run_indices:
            # I proxy composti conservano la lista dei nodi partecipanti.
            run_indices = []
        item = {
            "status": status,
            "size_class": size_class,
            "required_contrast_ratio": required,
            "font_size_css_px": selected.get("font_size_css_px"),
            "font_weight": selected.get("font_weight"),
            "reference_font_sizes_css_px": selected.get("reference_font_sizes_css_px", []),
            "reference_font_weights": selected.get("reference_font_weights", []),
            "tag_name": selected.get("tag_name", ""),
            "selector_path": selected.get("selector_path", ""),
            "dom_run_index": run_indices[0] if run_indices else None,
            "dom_run_indices": run_indices,
            "match_score": round(float(selected["score"]), 4),
            "geometry_score": round(float(selected.get("geometry_score", 0.0)), 4),
            "text_similarity": (
                round(float(selected["text_similarity"]), 4)
                if selected.get("text_similarity") is not None else None
            ),
            "candidate_count": (
                len(ranked)
                if association_kind in {"TEXT_GEOMETRY", "EXACT_UNIQUE_DOM_TEXT"}
                else len(proxy_ranked)
            ),
            "candidate_method": selected.get("candidate_key", "").split(":", 1)[0],
            "candidate_fragment_count": selected.get("candidate_fragment_count", 0),
            "candidate_run_count": selected.get("candidate_run_count", len(run_indices)),
            "association_kind": association_kind,
            "role_signatures": selected.get("role_signatures", []),
            "component_signatures": selected.get("component_signatures", []),
            "vertical_alignment_offset_px": selected.get("vertical_alignment_offset_px", 0.0),
            "proxy_horizontal_ocr_coverage": selected.get("proxy_horizontal_ocr_coverage"),
            "proxy_horizontal_dom_coverage": selected.get("proxy_horizontal_dom_coverage"),
            "proxy_vertical_coverage": selected.get("proxy_vertical_coverage"),
            "proxy_vertical_gap_px": selected.get("proxy_vertical_gap_px"),
            "proxy_left_edge_delta_px": selected.get("proxy_left_edge_delta_px"),
            "proxy_geometry_mode": selected.get("proxy_geometry_mode", ""),
            "dom_geometry_mode": selected.get("geometry_mode", ""),
            "dom_multiline_subspan_match": bool(selected.get("multiline_subspan_match", False)),
            "dom_multiline_line_vertical_gap_px": selected.get("multiline_line_vertical_gap_px"),
            "dom_multiline_horizontal_coverage": selected.get("multiline_horizontal_coverage"),
            "dom_multiline_left_edge_delta_px": selected.get("multiline_left_edge_delta_px"),
        }
        matches.append(item)

    stats["matched_total"] = stats["matched_normal"] + stats["matched_large"] + stats["matched_unknown"]
    stats.update(alignment_info)
    return matches, stats


def has_reliable_dom_typography(typography: Optional[dict[str, Any]]) -> bool:
    """True per matching testuale o proxy di componente con classe WCAG univoca."""
    if not isinstance(typography, dict):
        return False
    status = typography.get("status")
    size_class = typography.get("size_class")
    return (
        (status in {"MATCHED_NORMAL", "MATCHED_STYLE_NORMAL"} and size_class == "NORMAL")
        or (status in {"MATCHED_LARGE", "MATCHED_STYLE_LARGE"} and size_class == "LARGE")
    )


def diagnostic_review_flags(
    classification: str,
    typography: Optional[dict[str, Any]],
) -> dict[str, bool]:
    """Definisce la revisione manuale e il bordo verde delle violazioni.

    ``needs_manual_review`` è True per ogni violazione sotto soglia (grave/rossa
    oppure base/arancione) che non dispone di una classe tipografica DOM affidabile.
    ``green_border`` è mantenuto come alias compatibile e pilota il contorno grafico.
    La verifica manuale della dimensione tipografica resta invece necessaria soltanto
    per i casi arancioni non associati: per CR < 3:1 la criticità permane anche per
    il testo grande.
    """
    dom_matched = has_reliable_dom_typography(typography)
    under_threshold = classification in {"grave", "base"}
    needs_manual_review = bool((not dom_matched) and under_threshold)
    manual_typography_review = bool(
        (not dom_matched) and classification == "base"
    )
    return {
        "dom_association_resolved": dom_matched,
        "needs_manual_review": needs_manual_review,
        "green_border": needs_manual_review,
        "manual_typography_review": manual_typography_review,
    }


def classify_measured_region(
    contrast_ratio: Optional[float],
    contrast_status: str,
    typography: Optional[dict[str, Any]],
    severe_threshold: float,
    base_threshold: float,
) -> str:
    """Classificazione conservativa con doppio percorso DOM/non-DOM.

    - CR < 3:1: rosso indipendentemente dalla dimensione; bordo verde se DOM
      non associato/ambiguo.
    - 3:1 <= CR < 4.5:1 e DOM=TESTO NORMALE: arancione senza bordo verde.
    - 3:1 <= CR < 4.5:1 e DOM=TESTO GRANDE: nessuna segnalazione.
    - 3:1 <= CR < 4.5:1 e DOM non associato/ambiguo: arancione provvisorio
      con bordo verde, da verificare manualmente per la dimensione.
    """
    if contrast_status != "MEASURABLE" or contrast_ratio is None:
        return "non_misurabile"
    if contrast_ratio < severe_threshold:
        return "grave"
    if contrast_ratio < base_threshold:
        if has_reliable_dom_typography(typography):
            if typography.get("size_class") == "NORMAL":
                return "base"
            if typography.get("size_class") == "LARGE":
                return "conforme"
        # Il livello di contrasto è sotto 4.5:1 ma non si dispone di una classe
        # tipografica DOM affidabile: si mostra l'avviso arancione con bordo verde.
        return "base"
    return "conforme"


def write_region_details(
    path: Path,
    row: dict[str, str],
    ocr_stats: dict[str, Any],
    region_details: list[dict[str, Any]],
    errors: Optional[list[str]] = None,
    original_sha256: str = "",
    filtered_regions: Optional[list[dict[str, Any]]] = None,
    dom_metadata_info: Optional[dict[str, Any]] = None,
) -> None:
    """Scrive dettagli OCR, contrasto e provenienza dei metadati DOM/CSS."""
    payload = {
        "Numero": row["Numero"],
        "Ateneo": row["Nome"],
        "File_Originale": row["File"],
        "SHA256_Originale": original_sha256,
        "statistiche_ocr": ocr_stats,
        "metadati_dom_css": dom_metadata_info or {},
        "numero_regioni": len(region_details),
        "numero_regioni_scartate_anti_icone": len(filtered_regions or []),
        "regioni_scartate_anti_icone": filtered_regions or [],
        "errori": errors or [],
        "regioni": region_details,
    }
    atomic_write_text(path, json.dumps(json_safe(payload), ensure_ascii=False, indent=2))


def analyze_condition(
    image: Image.Image,
    regions: list[OCRRegion],
    severe_threshold: float,
    base_threshold: float,
    typography_matches: Optional[list[dict[str, Any]]] = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Misura il contrasto e applica la classificazione integrata OCR + DOM/CSS."""
    outcomes: list[dict[str, Any]] = []
    counts = {
        "grave": 0,
        "base": 0,
        "conforme": 0,
        "tipografia_non_risolta": 0,
        "grave_dom": 0,
        "grave_non_dom": 0,
        "base_dom": 0,
        "base_non_dom": 0,
        "green_border": 0,
        "manual_typography_review": 0,
        "non_misurabile": 0,
        "ambiguous": 0,
    }
    for index, region in enumerate(regions):
        estimate = estimate_local_contrast(image, region.polygon)
        typography = (
            typography_matches[index]
            if typography_matches is not None and index < len(typography_matches)
            else None
        )
        classification = classify_measured_region(
            estimate.contrast_ratio,
            estimate.status,
            typography,
            severe_threshold,
            base_threshold,
        )

        review_flags = diagnostic_review_flags(classification, typography)
        if estimate.status == "MEASURABLE":
            counts[classification] += 1
            if classification == "grave":
                counts["grave_dom" if review_flags["dom_association_resolved"] else "grave_non_dom"] += 1
            elif classification == "base":
                counts["base_dom" if review_flags["dom_association_resolved"] else "base_non_dom"] += 1
            if review_flags["needs_manual_review"]:
                counts["green_border"] += 1
            if review_flags["manual_typography_review"]:
                counts["manual_typography_review"] += 1
                counts["tipografia_non_risolta"] += 1
        elif estimate.status == "AMBIGUOUS":
            counts["ambiguous"] += 1
        else:
            counts["non_misurabile"] += 1

        outcomes.append({
            "status": estimate.status,
            "classification": classification,
            **review_flags,
            "contrast_band": estimate.classification(severe_threshold, base_threshold),
            "contrast_ratio": estimate.contrast_ratio,
            "contrast_median": estimate.contrast_median,
            "contrast_p10": estimate.contrast_p10,
            "contrast_p90": estimate.contrast_p90,
            "contrast_lower_tail_below_severe": bool(
                estimate.contrast_p10 is not None
                and estimate.contrast_median is not None
                and estimate.contrast_p10 < severe_threshold <= estimate.contrast_median
            ),
            "contrast_spread_p90_minus_p10": (
                estimate.contrast_p90 - estimate.contrast_p10
                if estimate.contrast_p90 is not None and estimate.contrast_p10 is not None
                else None
            ),
            "typography_match_status": (typography or {}).get("status", "NOT_AVAILABLE"),
            "typography_size_class": (typography or {}).get("size_class", "UNKNOWN"),
            "font_size_css_px": (typography or {}).get("font_size_css_px"),
            "font_weight": (typography or {}).get("font_weight"),
            "required_contrast_ratio_wcag_143": (typography or {}).get("required_contrast_ratio"),
            "dom_tag_name": (typography or {}).get("tag_name", ""),
            "dom_selector_path": (typography or {}).get("selector_path", ""),
            "dom_match_score": (typography or {}).get("match_score"),
            "dom_vertical_alignment_offset_px": (typography or {}).get("vertical_alignment_offset_px"),
            "foreground_luminance": estimate.foreground_luminance,
            "background_luminance": estimate.background_luminance,
            "polarity": estimate.polarity,
            "core_pixels": estimate.core_pixels,
            "core_fraction": estimate.core_fraction,
            "note": estimate.note,
        })
    return outcomes, counts


# -----------------------------------------------------------------------------
# Elaborazione di una homepage
# -----------------------------------------------------------------------------
def condition_image_path(
    condition: str,
    file_name: str,
    input_dir: Path,
    simulation_dir: Path,
) -> Path:
    """Restituisce il percorso del file immagine per la condizione richiesta."""
    if condition == "tricromia":
        return input_dir / file_name
    return simulation_dir / condition / file_name



def empty_condition_counts(region_count: int = 0) -> dict[str, int]:
    """Conteggi iniziali coerenti per condizioni CVD mancanti o fallite."""
    return {
        "grave": 0, "base": 0, "conforme": 0,
        "tipografia_non_risolta": 0,
        "grave_dom": 0, "grave_non_dom": 0,
        "base_dom": 0, "base_non_dom": 0,
        "green_border": 0, "manual_typography_review": 0,
        "non_misurabile": int(region_count), "ambiguous": 0,
    }

def process_university(
    row: dict[str, str],
    args: argparse.Namespace,
    ocr: PaddleOCRAdapter,
    simulation_status: Optional[dict[str, dict[str, str]]] = None,
) -> UniversityResult:
    """Esegue l'intera analisi di contrasto su una singola homepage universitaria.

    Coordina la verifica di integrità e allineamento delle immagini (originale e
    simulazioni CVD Machado), la rilevazione OCR con filtro anti-icone, la stima
    del contrasto su ciascuna condizione e il salvataggio delle diagnostiche e del
    JSON dettagliato per ateneo.
    """
    started = time.perf_counter()
    result = UniversityResult(
        numero=row["Numero"],
        nome=row["Nome"],
        file_name=row["File"],
        acquisition_status=row["Esito"],
    )
    for condition in CONDITIONS:
        result.measurable[condition] = 0
        result.ambiguous[condition] = 0
        result.grave[condition] = 0
        result.base[condition] = 0
        result.typography_unresolved[condition] = 0

    if row["Esito"] != "SUCCESS":
        result.status = "ACQUISITION_NOT_SUCCESS"
        result.errors.append(f"Esito acquisizione: {row['Esito']}")
        result.elapsed_seconds = round(time.perf_counter() - started, 3)
        return result

    original_path = args.input_dir / row["File"]
    if not original_path.is_file():
        result.status = "ORIGINAL_IMAGE_MISSING"
        result.errors.append(f"Screenshot originale non trovato: {original_path}")
        result.elapsed_seconds = round(time.perf_counter() - started, 3)
        return result

    # Tutti gli output CVD devono esistere e avere la stessa geometria dell'originale.
    # La dimensione si legge dall'header PNG: non serve decodificare 50.000 righe
    # di pixel solo per verificare l'allineamento geometrico.
    original_size = image_dimensions(original_path)
    original_sha256 = sha256_file(original_path)

    dom_json_path = args.text_metadata_dir / f"{Path(row['File']).stem}.json"
    dom_index, dom_metadata_status, dom_metadata_info = load_dom_typography(
        metadata_path=dom_json_path,
        screenshot_path=original_path,
        expected_file_name=row["File"],
        expected_sha256=original_sha256,
        expected_dimensions=original_size,
    )
    result.dom_metadata_status = dom_metadata_status
    result.dom_text_runs_truncated = bool(dom_metadata_info.get("text_runs_truncated", False))
    if result.dom_text_runs_truncated:
        truncation_warning = (
            "ATTENZIONE: metadati DOM troncati al limite MAX_TEXT_RUNS. "
            "Alcune regioni OCR non associate potrebbero corrispondere a testi DOM "
            "presenti nella pagina ma non inclusi nel JSON dei metadati; "
            "le statistiche di copertura DOM di questo ateneo vanno interpretate con cautela."
        )
        result.warnings.append(truncation_warning)
        LOG.warning("[%s] %s", result.nome, truncation_warning)
    elif not dom_metadata_info.get("text_runs_truncated_field_present", True):
        truncation_warning = str(dom_metadata_info.get("avviso_troncamento", ""))
        if truncation_warning:
            result.warnings.append(truncation_warning)
            LOG.warning("[%s] %s", result.nome, truncation_warning)

    if dom_metadata_status not in {"VALID", "VALID_EMPTY", "VALID_HEIGHT_MISMATCH", "VALID_HEIGHT_MISMATCH_EMPTY"}:
        result.warnings.append(
            f"Metadati DOM/CSS non utilizzabili ({dom_metadata_status}): "
            f"{dom_metadata_info.get('motivo', 'motivo non specificato')}"
        )
    elif dom_metadata_status in {"VALID_HEIGHT_MISMATCH", "VALID_HEIGHT_MISMATCH_EMPTY"}:
        result.warnings.append(
            "Metadati DOM/CSS caricati nonostante la differenza di altezza totale. "
            "I frammenti sotto il bordo dello screenshot sono conservati entro l'altezza "
            "documentata e possono essere riallineati tramite ancore testuali esatte. "
            + str(dom_metadata_info.get("avviso_altezza", ""))
        )
    elif dom_metadata_status == "VALID_EMPTY":
        result.warnings.append("Il JSON DOM/CSS è valido ma non contiene frammenti testuali associabili.")

    image_paths: dict[str, Path] = {"tricromia": original_path}
    for condition in SIMULATED_CONDITIONS:
        if simulation_status is not None:
            manifest_row = simulation_status.get(row["File"], {})
            manifest_status = manifest_row.get(condition, "")
            if manifest_status != "SUCCESS":
                result.warnings.append(
                    f"Manifesto Machado: stato {condition}={manifest_status or 'ASSENTE'}; "
                    "condizione esclusa dall'analisi."
                )
                continue
            manifest_hash = manifest_row.get("sha256", "")
            if manifest_hash and manifest_hash != original_sha256.lower():
                result.warnings.append(
                    f"Hash screenshot non coerente con il manifesto Machado ({condition}); "
                    "condizione esclusa dall'analisi."
                )
                continue
        path = args.simulation_dir / condition / row["File"]
        if not path.is_file():
            result.warnings.append(f"Immagine simulata mancante ({condition}): {path}")
            continue
        try:
            simulated_size = image_dimensions(path)
            if simulated_size != original_size:
                result.warnings.append(
                    f"Dimensioni non allineate ({condition}): {simulated_size} != {original_size}"
                )
                continue
            image_paths[condition] = path
        except Exception as exc:
            result.warnings.append(
                f"Immagine simulata non leggibile ({condition}): {type(exc).__name__}: {exc}"
            )

    try:
        regions, ocr_stats, filtered_icon_regions = detect_text_regions(
            image_path=original_path,
            ocr=ocr,
            min_confidence=args.min_conf,
            vertical_scan=args.vertical_scan,
            vertical_edge_ratio=args.vertical_edge_ratio,
            max_side=args.ocr_max_side,
            tile_height=args.ocr_tile_height,
            tile_overlap=args.ocr_tile_overlap,
            ocr_preprocess=args.ocr_preprocess,
            clahe_clip_limit=args.clahe_clip_limit,
            clahe_grid_size=args.clahe_grid_size,
            min_detector_confidence=args.min_detector_conf,
            include_detection_only=args.include_unrecognized_boxes,
            icon_filter_enabled=args.icon_filter,
            icon_max_size=args.icon_max_size,
            icon_max_area=args.icon_max_area,
            icon_aspect_min=args.icon_aspect_min,
            icon_aspect_max=args.icon_aspect_max,
            icon_text_max_size=args.icon_text_max_size,
            icon_single_letter_min_size=args.icon_single_letter_min_size,
        )
    except Exception as exc:
        result.status = "OCR_FAILED"
        result.errors.append(f"OCR: {type(exc).__name__}: {exc}")
        # Le diagnostiche esistono anche in caso di errore OCR, ma restano copie
        # non annotate: non si simulano risultati quando la rilevazione non è riuscita.
        try:
            copy_unannotated_diagnostics(image_paths, args.output_dir, row["File"])
        except Exception as copy_exc:
            result.errors.append(f"Copia diagnostiche non annotate: {copy_exc}")
        result.elapsed_seconds = round(time.perf_counter() - started, 3)
        return result

    result.ocr_region_count = len(regions)
    result.ocr_stats = ocr_stats
    typography_matches, dom_match_stats = associate_ocr_regions_with_dom(
        regions=regions,
        dom_index=dom_index,
        metadata_status=dom_metadata_status,
    )
    result.dom_matched = int(
        dom_match_stats.get("matched_normal", 0) + dom_match_stats.get("matched_large", 0)
    )
    result.dom_style_proxy = int(dom_match_stats.get("matched_style_proxy", 0))
    result.dom_ambiguous = int(dom_match_stats.get("ambiguous", 0))
    result.dom_unmatched = int(
        dom_match_stats.get("unmatched", 0)
        + dom_match_stats.get("metadata_unavailable", 0)
        + dom_match_stats.get("matched_unknown", 0)
    )
    result.ocr_stats["dom_typography_matching"] = dom_match_stats
    result.dom_alignment_anchors = int(dom_match_stats.get("alignment_anchors_used", 0))
    result.dom_alignment_offset_median_px = float(dom_match_stats.get("alignment_offset_median_px", 0.0) or 0.0)
    result.dom_alignment_offset_max_abs_px = max(
        abs(float(dom_match_stats.get("alignment_offset_min_px", 0.0) or 0.0)),
        abs(float(dom_match_stats.get("alignment_offset_max_px", 0.0) or 0.0)),
    )
    LOG.info(
        "    Associazione DOM: associate=%d (proxy=%d) | ambigue=%d | non associate=%d | metadati=%s",
        result.dom_matched, result.dom_style_proxy, result.dom_ambiguous, result.dom_unmatched, dom_metadata_status,
    )
    LOG.info(
        "    Filtro anti-icone: mantenute=%d | scartate geometria=%d | scartate token=%d",
        len(regions),
        int(ocr_stats.get("regions_filtered_as_icons_geometry", 0)),
        int(ocr_stats.get("regions_filtered_as_icon_text", 0)),
    )
    region_details_path = (
        args.output_dir / "_regioni_json" / f"{Path(row['File']).stem}.json"
    )
    result.region_details_file = str(region_details_path)
    result.warnings.append(LOGO_TEXT_NOTE)
    if args.save_ocr_review and (regions or (args.show_filtered_icons_in_review and filtered_icon_regions)):
        try:
            save_ocr_review(
                original_path,
                args.output_dir / "_ocr_review" / row["File"],
                regions,
                rejected_regions=filtered_icon_regions,
                show_filtered_icons=args.show_filtered_icons_in_review,
            )
        except Exception as exc:
            result.warnings.append(f"Salvataggio OCR review fallito: {exc}")
    if not regions:
        result.status = "NO_TEXT_REGIONS_DETECTED"
        result.warnings.append(
            "Nessuna regione OCR superava i filtri. I conteggi CSV saranno vuoti, non zero."
        )
        copy_unannotated_diagnostics(image_paths, args.output_dir, row["File"])
        write_region_details(
            region_details_path, row, ocr_stats, [], result.errors, original_sha256,
            filtered_regions=filtered_icon_regions,
            dom_metadata_info=dom_metadata_info,
        )
        result.elapsed_seconds = round(time.perf_counter() - started, 3)
        return result

    region_details: list[dict[str, Any]] = []
    # Misura una condizione per volta: si tiene in RAM una sola immagine diagnostica.
    condition_counts: dict[str, dict[str, int]] = {}
    for condition in CONDITIONS:
        image_path = image_paths.get(condition)
        if image_path is None:
            condition_counts[condition] = empty_condition_counts(len(regions))
            continue

        try:
            # Si decodifica una sola volta l'immagine della condizione; la stessa
            # istanza serve per il calcolo e per il salvataggio della diagnostica.
            with load_rgb_image(image_path) as condition_image:
                outcomes, counts = analyze_condition(
                    condition_image,
                    regions,
                    args.severe_threshold,
                    args.base_threshold,
                    typography_matches=typography_matches,
                )
                condition_counts[condition] = counts
                for i, outcome in enumerate(outcomes):
                    if len(region_details) <= i:
                        region = regions[i]
                        region_details.append({
                            "region_id": region.index,
                            "text": region.text,
                            "ocr_confidence": round(region.confidence, 5),
                            "source": region.source,
                            "preprocessing_variant": region.preprocess_variant,
                            "text_recognized": region.recognized,
                            "bbox_xyxy": list(region.bbox),
                            "polygon": [[round(float(x), 2), round(float(y), 2)] for x, y in region.polygon],
                            "dom_typography": typography_matches[i],
                            "conditions": {},
                        })
                    region_details[i]["conditions"][condition] = outcome

                output_path = args.output_dir / condition / row["File"]
                draw_diagnostic(
                    condition_image,
                    output_path,
                    [
                        {
                            "polygon": regions[i].polygon,
                            "conditions": {condition: outcomes[i]},
                        }
                        for i in range(len(regions))
                    ],
                    condition,
                    args.alpha,
                )
        except Exception as exc:
            condition_counts[condition] = empty_condition_counts(len(regions))
            result.errors.append(
                f"Analisi/salvataggio {condition} fallito: {type(exc).__name__}: {exc}"
            )
            continue

    # Se la prima condizione ha popolato i dettagli, tutte le condizioni successive
    # sono state aggiunte nello stesso ordine. Normalizza i conteggi finali.
    for condition in CONDITIONS:
        counts = condition_counts[condition]
        result.grave[condition] = int(counts["grave"])
        result.base[condition] = int(counts["base"])
        result.typography_unresolved[condition] = int(counts["manual_typography_review"])
        result.green_border[condition] = int(counts["green_border"])
        result.grave_dom[condition] = int(counts["grave_dom"])
        result.grave_non_dom[condition] = int(counts["grave_non_dom"])
        result.base_dom[condition] = int(counts["base_dom"])
        result.base_non_dom[condition] = int(counts["base_non_dom"])
        result.measurable[condition] = int(
            counts["grave"] + counts["base"] + counts["conforme"]
        )
        result.ambiguous[condition] = int(counts["ambiguous"] + counts["non_misurabile"])

    # Le statistiche OCR restano nei metadati insieme alle misure per regione.
    write_region_details(
        region_details_path, row, ocr_stats, region_details, result.errors, original_sha256,
        filtered_regions=filtered_icon_regions,
        dom_metadata_info=dom_metadata_info,
    )
    result.status = "SUCCESS" if any(result.measurable.values()) else "NO_MEASURABLE_REGIONS"
    result.warnings.append(f"Dettagli per regione salvati in: {region_details_path}")
    result.elapsed_seconds = round(time.perf_counter() - started, 3)
    return result


# -----------------------------------------------------------------------------
# Report sintetico e metadati
# -----------------------------------------------------------------------------
def summary_row(result: UniversityResult) -> dict[str, Any]:
    """Riepilogo: violazioni aggregate e sottoinsiemi DOM/non-DOM per condizione."""
    row: dict[str, Any] = {
        "Numero": result.numero,
        "Ateneo": result.nome,
        "DOM_Metadata_Status": result.dom_metadata_status,
        "DOM_Associate": result.dom_matched,
        "DOM_Ambigue": result.dom_ambiguous,
        "DOM_Non_Associate": result.dom_unmatched,
        "DOM_Ancore_Allineamento": result.dom_alignment_anchors,
        "DOM_StyleProxy": result.dom_style_proxy,
        "DOM_Offset_Mediano_px": round(result.dom_alignment_offset_median_px, 2),
        "DOM_Offset_Max_Assoluto_px": round(result.dom_alignment_offset_max_abs_px, 2),
    }
    for condition in CONDITIONS:
        has_valid_data = result.measurable.get(condition, 0) > 0
        suffix = condition.capitalize()
        for label, source in (
            (f"Gravi_{suffix}", result.grave),
            (f"Base_{suffix}", result.base),
            (f"Gravi_DOM_{suffix}", result.grave_dom),
            (f"Gravi_SenzaDOM_{suffix}", result.grave_non_dom),
            (f"Base_DOM_{suffix}", result.base_dom),
            (f"Base_SenzaDOM_{suffix}", result.base_non_dom),
            (f"BordoVerde_{suffix}", result.green_border),
            (f"TipografiaNonRisolta_{suffix}", result.typography_unresolved),
        ):
            row[label] = source.get(condition, 0) if has_valid_data else ""
    return row


def write_summary(results: list[UniversityResult], path: Path) -> None:
    """Scrive il CSV distinguendo violazioni automatiche e casi non associati al DOM."""
    columns = [
        "Numero", "Ateneo", "DOM_Metadata_Status", "DOM_Associate", "DOM_Ambigue", "DOM_Non_Associate",
        "DOM_Ancore_Allineamento", "DOM_StyleProxy", "DOM_Offset_Mediano_px", "DOM_Offset_Max_Assoluto_px",
    ]
    for condition in CONDITIONS:
        suffix = condition.capitalize()
        columns.extend([
            f"Gravi_{suffix}", f"Base_{suffix}",
            f"Gravi_DOM_{suffix}", f"Gravi_SenzaDOM_{suffix}",
            f"Base_DOM_{suffix}", f"Base_SenzaDOM_{suffix}",
            f"BordoVerde_{suffix}", f"TipografiaNonRisolta_{suffix}",
        ])
    frame = pd.DataFrame([summary_row(item) for item in results], columns=columns)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        frame.to_csv(temp, sep=CSV_SEPARATOR, index=False, encoding="utf-8-sig")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_metadata(
    path: Path,
    results: list[UniversityResult],
    args: argparse.Namespace,
    ocr: PaddleOCRAdapter,
    started: datetime,
    finished: datetime,
    batch_info: Optional[dict[str, Any]] = None,
) -> None:
    """Scrive in modo atomico il file JSON di tracciabilità metodologica e ambientale."""
    payload = {
        "modulo": "analisi_contrasto_wcag.py",
        "metodo": {
            "rilevamento": "PaddleOCR 3.x / PP-OCRv6",
            "modello": ocr.model,
            "lingua": args.lang,
            "coordinate": "rilevate una sola volta sugli screenshot originali a tasselli e riutilizzate sulle CVD",
            "strategia_tasselli": "segmentazione verticale con overlap; la risoluzione orizzontale nativa viene mantenuta",
            "vertical_scan": args.vertical_scan,
            "vertical_edge_ratio": args.vertical_edge_ratio,
            "preprocessing_ocr": args.ocr_preprocess,
            "preprocessing_ocr_nota": (
                "Le varianti original/CLAHE LAB/negative/CLAHE per-canale sono usate solo per detection e recognition. "
                "Le coordinate sono rimappate all'immagine sorgente; misure WCAG e overlay usano "
                "esclusivamente screenshot originali e immagini CVD non alterate."
            ),
            "filtro_anti_icone": {
                "enabled": args.icon_filter,
                "max_size_px": args.icon_max_size,
                "max_polygon_area_px2": args.icon_max_area,
                "aspect_ratio_min": args.icon_aspect_min,
                "aspect_ratio_max": args.icon_aspect_max,
                "text_max_size_px": args.icon_text_max_size,
                "single_letter_min_size_px": args.icon_single_letter_min_size,
                "protezione_acronimi": "regioni riconosciute con token alfabetico maiuscolo di 1-6 caratteri e confidenza >= 0.72, esclusi ICON_LIKE_TOKENS",
                "precedenza": "regioni con bbox verticale e acronimi riconosciuti; la sola scansione ruotata non protegge box quadrati",
                "review_scarts": args.show_filtered_icons_in_review,
                "counter_names": [
                    "regions_filtered_as_icons_geometry",
                    "regions_filtered_as_icon_text",
                ],
            },
            "clahe_clip_limit": args.clahe_clip_limit,
            "clahe_grid_size": args.clahe_grid_size,
            "text_detector_threshold": args.det_thresh,
            "text_detector_box_threshold": args.det_box_thresh,
            "min_detector_confidence": args.min_detector_conf,
            "detector_only_policy": (
                "I box dt_polys senza trascrizione possono essere misurati e contati se abilitati; "
                "sono contrassegnati come non riconosciuti e richiedono controllo in _ocr_review."
            ),
            "include_detection_only_boxes": args.include_unrecognized_boxes,
            "unita_conteggio": (
                "una regione candidata testuale misurabile (non caratteri o parole individuali); "
                "può provenire da una trascrizione OCR oppure, se abilitato, da un box "
                "dt_polys non trascritto, esplicitamente marcato come non riconosciuto"
            ),
            "associazione_dom_css": {
                "input": str(args.text_metadata_dir),
                "fonte": "JSON DOM/CSS prodotti da acquisizione_screenshot_metadati.py nella stessa sessione Playwright dello screenshot; snapshot DOM eseguito immediatamente dopo il completamento del PNG",
                "controllo_completezza": "il campo text_runs_truncated viene letto da statistiche.text_runs_truncated (con compatibilità per extraction.text_runs_truncated); se True viene emesso un warning e il flag è conservato nei dettagli regionali e nel manifest generale",
                "criterio": "matching testuale/geometrico esatto o parziale, seguito da proxy tipografico basato su ruolo CSS e sovrapposizione locale quando il contenuto cambia nell'intervallo tra screenshot e snapshot DOM della stessa sessione",
                "supporto_testuale": "le ancore di registrazione usano solo testi normalizzati esatti; i proxy strutturali sono registrati separatamente e non dichiarano equivalenza del contenuto testuale",
                "gestione_ambiguita": "tutte le violazioni sotto soglia senza associazione tipografica DOM affidabile o ambigue ricevono il bordo verde di revisione manuale: CR <3.0 resta rosso; 3.0<=CR<4.5 è arancione provvisorio; la verifica manuale della dimensione è necessaria solo per l'arancione; il testo DOM NORMAL in fascia arancione non riceve bordo verde e il testo DOM LARGE è conforme da 3.0 in su; matching composto supportato per più Text node nell’elemento o contenitore immediato",
                "soglia_testo_grande": "font-size >= 24 CSS px oppure >= 18.6667 CSS px con font-weight >= 700",
                "score_minimo_associazione": DOM_MATCH_MIN_SCORE,
                "tolleranza_candidati_concorrenti": DOM_MATCH_NEAR_TIE,
                "priorita_text_node_esatto": (
                    "Unico text node DOM con testo normalizzato identico all'intera regione OCR "
                    "prevale su candidati aggregati MIXED soltanto con classe univoca e "
                    f"copertura geometrica >= {DOM_EXACT_RUN_MIN_GEOMETRY:.2f}; duplicati o "
                    "geometria debole restano AMBIGUOUS."
                ),
                "cella_indice_spaziale_css_px": DOM_SPATIAL_CELL_PX,
                "tolleranza_ricerca_verticale_locale_px": DOM_MULTILINE_QUERY_PAD_PX,
                "matching_multilinea": {
                    "enabled": True,
                    "scope": "solo Text node DOM con almeno due getClientRects()",
                    "method": "sottosequenza contigua di token OCR rispetto al testo completo del run; verifica geometrica sulla singola riga",
                    "min_text_score": DOM_MULTILINE_MIN_TEXT_SCORE,
                    "min_horizontal_coverage": DOM_MULTILINE_MIN_HORIZONTAL_COVERAGE,
                    "max_vertical_gap_px": DOM_MULTILINE_MAX_VERTICAL_GAP_PX,
                    "max_left_edge_delta_px": DOM_MULTILINE_MAX_LEFT_EDGE_DELTA_PX,
                    "single_line_nodes_unchanged": True,
                },
                "proxy_adiacenza": "ammesso solo con distanza verticale <=24 px, allineamento del bordo sinistro e copertura orizzontale elevata; il punteggio minimo è rilassato soltanto quando copertura OCR >=0.90 e delta bordo sinistro <=8 px",
                "proxy_stile_componente": "trasferisce soltanto la classe WCAG da un ruolo CSS omogeneo quando il testo della seconda acquisizione è cambiato; non inventa font-size/font-weight del testo OCR",
                "colori": "rosso per CR < 3.0 indipendentemente dalla classe; arancione per testo DOM normale o non associato con 3.0 <= CR < 4.5; testo DOM grande tra 3.0 e 4.5 senza overlay; bordo verde per tutte le violazioni rosse o arancioni prive di associazione tipografica DOM affidabile o ambigue",
                "altezza_documento": "una differenza nell'altezza totale non invalida globalmente i metadati; i frammenti entro l'altezza del documento vengono conservati e registrati localmente tramite ancore esatte, anche se inizialmente oltre il bordo dello screenshot",
            "registrazione_coordinate": "offset verticali locali stimati da ancore OCR-DOM testualmente esatte e geometricamente coerenti; nessuno shift globale; in caso di altezza diversa la ricerca ammette ancore esatte con dy fino a min(900 px, |altezza DOM - altezza screenshot| + 180 px)",
            "tolleranza_ancore_height_mismatch_px": DOM_ALIGNMENT_MAX_HEIGHT_MISMATCH_ANCHOR_DY_PX,
            },
            "contrasto": ("stima raster su luminanza lineare sRGB; polarità stimata dalle code p2/p50/p98 "
                          "della luminanza nella regione OCR; foreground stimato sul nucleo dei tratti; "
                          "sfondo locale ricostruito con inpainting Telea; classificazione sulla mediana "
                          "dei rapporti locali; p10/p90 conservati come descrittori di variabilità"),
            "threshold_severe": args.severe_threshold,
            "threshold_base": args.base_threshold,
            "alpha_overlay": args.alpha,
            "dettagli_regione": "salvati in JSON separati per ateneo nella sottocartella _regioni_json, per contenere la RAM del batch",
            "integrita_input": "SHA256 dello screenshot confrontato con SHA256_Originale nel manifesto Machado, se disponibile",
            "nota_wcag": (
                "WCAG 1.4.3 richiede 4.5:1 per testo normale e 3:1 per testo grande. "
                "CR < 3:1 è rosso indipendentemente dalla dimensione; se l'associazione "
                "tipografica DOM è assente o ambigua, il riquadro rosso riceve anche il "
                "bordo verde e richiede revisione manuale dell'associazione, non della dimensione. "
                "Per CR 3:1-<4.5:1, il testo DOM normale è arancione senza bordo verde, "
                "il testo DOM grande non è evidenziato, mentre il testo senza associazione "
                "tipografica DOM affidabile è arancione provvisorio con bordo verde e richiede "
                "verifica manuale della dimensione. Il bordo verde segnala quindi tutte le "
                "violazioni sotto soglia non associate in modo affidabile al DOM. "
                "Logotipi, immagini di testo, pseudo-elementi, canvas e testo decorativo "
                "richiedono valutazione specifica."
            ),
        },
        "input": {
            "report_acquisizione": str(args.report),
            "cartella_originali": str(args.input_dir),
            "cartella_simulazioni": str(args.simulation_dir),
            "manifesto_simulazioni": str(args.simulation_manifest),
            "verifica_manifesto_simulazioni": args.simulation_manifest_used,
            "cartella_metadati_dom_css": str(args.text_metadata_dir),
            "numero_record": len(results),
            "filtro_ateneo": args.filter_ateneo,
        },
        "parametri": {
            "min_confidence_ocr": args.min_conf,
            "ocr_max_side_px": args.ocr_max_side,
            "ocr_tile_height_px": args.ocr_tile_height,
            "ocr_tile_overlap_px": args.ocr_tile_overlap,
            "ocr_tier": args.ocr_tier,
            "device": args.device,
            "enable_mkldnn": ocr.enable_mkldnn,
            "enable_mkldnn_richiesto": args.enable_mkldnn,
            "cpu_threads": args.cpu_threads,
            "recognition_batch_size": args.rec_batch_size,
            "min_recognition_confidence": args.min_conf,
            "icon_filter_enabled": args.icon_filter,
            "icon_max_size_px": args.icon_max_size,
            "icon_max_area_px2": args.icon_max_area,
            "icon_aspect_ratio_min": args.icon_aspect_min,
            "icon_aspect_ratio_max": args.icon_aspect_max,
            "icon_text_max_size_px": args.icon_text_max_size,
            "icon_single_letter_min_size_px": args.icon_single_letter_min_size,
            "show_filtered_icons_in_review": args.show_filtered_icons_in_review,
        },
        "timestamp": {"inizio": started.isoformat(), "fine": finished.isoformat()},
        "batch": batch_info or {},
        "durata_totale_secondi": round((finished - started).total_seconds(), 3),
        "versioni": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
            "pillow": package_version("Pillow"),
            "opencv": cv2.__version__,
            "paddleocr": package_version("paddleocr"),
            "paddlepaddle": ocr.paddlepaddle_version,
        },
        "riepilogo_esiti": {
            "SUCCESS": sum(1 for item in results if item.status == "SUCCESS"),
            "NO_TEXT_REGIONS_DETECTED": sum(1 for item in results if item.status == "NO_TEXT_REGIONS_DETECTED"),
            "NO_MEASURABLE_REGIONS": sum(1 for item in results if item.status == "NO_MEASURABLE_REGIONS"),
            "OCR_FAILED": sum(1 for item in results if item.status == "OCR_FAILED"),
            "UNIVERSITY_FAILED": sum(1 for item in results if item.status == "UNIVERSITY_FAILED"),
            "universita_con_errori_per_condizione": sum(1 for item in results if item.errors),
            "other": sum(1 for item in results if item.status not in {
                "SUCCESS", "NO_TEXT_REGIONS_DETECTED", "NO_MEASURABLE_REGIONS", "OCR_FAILED", "UNIVERSITY_FAILED"
            }),
        },
        "universita": [asdict(item) for item in results],
    }
    atomic_write_text(path, json.dumps(json_safe(payload), ensure_ascii=False, indent=2))


# -----------------------------------------------------------------------------
# Checkpoint e ripresa del batch
# -----------------------------------------------------------------------------
def _batch_signature(args: argparse.Namespace, rows: list[dict[str, str]]) -> str:
    """Firma le impostazioni che influenzano i risultati, per impedire resume incoerenti."""
    names = (
        "report", "input_dir", "simulation_dir", "simulation_manifest", "text_metadata_dir", "sep",
        "min_conf", "min_detector_conf", "det_thresh", "det_box_thresh",
        "ocr_preprocess", "clahe_clip_limit", "clahe_grid_size",
        "ocr_tier", "lang", "device", "enable_mkldnn", "cpu_threads", "rec_batch_size",
        "ocr_max_side", "ocr_tile_height", "ocr_tile_overlap", "vertical_scan",
        "vertical_edge_ratio", "icon_filter", "icon_max_size", "icon_max_area",
        "icon_aspect_min", "icon_aspect_max", "icon_text_max_size",
        "icon_single_letter_min_size", "include_unrecognized_boxes",
        "save_ocr_review", "show_filtered_icons_in_review",
        "severe_threshold", "base_threshold", "alpha",
    )
    parameters: dict[str, Any] = {}
    for name in names:
        value = getattr(args, name, None)
        parameters[name] = str(value) if isinstance(value, Path) else value
    parameters["dom_spatial_cell_px"] = DOM_SPATIAL_CELL_PX
    parameters["dom_match_min_score"] = DOM_MATCH_MIN_SCORE
    parameters["dom_match_min_text_similarity"] = DOM_MATCH_MIN_TEXT_SIMILARITY
    parameters["dom_match_near_tie"] = DOM_MATCH_NEAR_TIE
    parameters["dom_exact_run_min_geometry"] = DOM_EXACT_RUN_MIN_GEOMETRY
    parameters["dom_alignment_max_delta_px"] = DOM_ALIGNMENT_MAX_DELTA_PX
    parameters["dom_alignment_local_radius_px"] = DOM_ALIGNMENT_LOCAL_RADIUS_PX
    parameters["dom_alignment_fallback_radius_px"] = DOM_ALIGNMENT_FALLBACK_RADIUS_PX
    parameters["dom_alignment_min_anchors"] = DOM_ALIGNMENT_MIN_ANCHORS
    parameters["dom_alignment_min_text_score"] = DOM_ALIGNMENT_MIN_TEXT_SCORE
    parameters["dom_alignment_min_horizontal_overlap"] = DOM_ALIGNMENT_MIN_HORIZONTAL_OVERLAP
    parameters["dom_alignment_min_anchor_margin"] = DOM_ALIGNMENT_MIN_ANCHOR_MARGIN
    # Impedisce di riutilizzare checkpoint prodotti con la precedente politica
    # che sopprimeva gli avvisi senza DOM e scartava globalmente HEIGHT_MISMATCH.
    parameters["classification_policy"] = "dom-truncation-warning-and-tricromia-condition-labels"
    parameters["dom_matching_policy"] = (
        "unique_exact_dom_text_run_priority_then_text_geometry_and_semantic_component_style_proxy"
    )
    parameters["dom_adjacent_y_tolerance_px"] = 24
    parameters["dom_adjacent_proxy_gate"] = "gap<=24px, horizontal_coverage>=0.90, left_edge_delta<=8px for score floor 0.70"
    parameters["height_mismatch_policy"] = "advisory_keep_document_overflow_exact_anchor_registration"

    def file_state(path: Path) -> list[Any]:
        try:
            stat = path.stat()
            return [str(path), int(stat.st_size), int(stat.st_mtime_ns)]
        except OSError:
            return [str(path), None, None]

    # La firma comprende anche dimensione e data di modifica degli input: riprendere
    # un batch dopo aver sostituito uno screenshot non deve mescolare versioni diverse.
    input_files: list[list[Any]] = [
        file_state(args.report),
        file_state(args.simulation_manifest),
    ]
    for row in rows:
        file_name = row["File"]
        input_files.append(file_state(args.input_dir / file_name))
        input_files.append(file_state(args.text_metadata_dir / f"{Path(file_name).stem}.json"))
        for condition in SIMULATED_CONDITIONS:
            input_files.append(file_state(args.simulation_dir / condition / file_name))

    payload = {
        "parameters": parameters,
        "rows": rows,
        "input_files": input_files,
        "runtime_versions": {
            "paddleocr": package_version("paddleocr"),
            "paddlepaddle": package_version("paddlepaddle"),
            "opencv": cv2.__version__,
        },
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _university_result_from_dict(payload: dict[str, Any]) -> UniversityResult:
    """Ricostruisce un risultato salvato nel checkpoint JSON."""
    return UniversityResult(
        numero=str(payload.get("numero", "")),
        nome=str(payload.get("nome", "")),
        file_name=str(payload.get("file_name", "")),
        acquisition_status=str(payload.get("acquisition_status", "")),
        status=str(payload.get("status", "PENDING")),
        elapsed_seconds=float(payload.get("elapsed_seconds", 0.0) or 0.0),
        ocr_region_count=int(payload.get("ocr_region_count", 0) or 0),
        measurable={str(k): int(v) for k, v in (payload.get("measurable") or {}).items()},
        ambiguous={str(k): int(v) for k, v in (payload.get("ambiguous") or {}).items()},
        grave={str(k): int(v) for k, v in (payload.get("grave") or {}).items()},
        base={str(k): int(v) for k, v in (payload.get("base") or {}).items()},
        typography_unresolved={str(k): int(v) for k, v in (payload.get("typography_unresolved") or {}).items()},
        green_border={str(k): int(v) for k, v in (payload.get("green_border") or {}).items()},
        grave_dom={str(k): int(v) for k, v in (payload.get("grave_dom") or {}).items()},
        grave_non_dom={str(k): int(v) for k, v in (payload.get("grave_non_dom") or {}).items()},
        base_dom={str(k): int(v) for k, v in (payload.get("base_dom") or {}).items()},
        base_non_dom={str(k): int(v) for k, v in (payload.get("base_non_dom") or {}).items()},
        dom_matched=int(payload.get("dom_matched", 0) or 0),
        dom_ambiguous=int(payload.get("dom_ambiguous", 0) or 0),
        dom_unmatched=int(payload.get("dom_unmatched", 0) or 0),
        dom_metadata_status=str(payload.get("dom_metadata_status", "NOT_CHECKED")),
        dom_text_runs_truncated=bool(payload.get("dom_text_runs_truncated", False)),
        dom_alignment_anchors=int(payload.get("dom_alignment_anchors", 0) or 0),
        dom_style_proxy=int(payload.get("dom_style_proxy", 0) or 0),
        dom_alignment_offset_median_px=float(payload.get("dom_alignment_offset_median_px", 0.0) or 0.0),
        dom_alignment_offset_max_abs_px=float(payload.get("dom_alignment_offset_max_abs_px", 0.0) or 0.0),
        errors=list(payload.get("errors") or []),
        warnings=list(payload.get("warnings") or []),
        ocr_stats=dict(payload.get("ocr_stats") or {}),
        region_details_file=str(payload.get("region_details_file", "")),
    )


def load_batch_checkpoint(path: Path, expected_signature: str) -> tuple[list[UniversityResult], Optional[datetime]]:
    """Carica risultati già completati e verifica che la configurazione sia identica."""
    if not path.is_file():
        raise InputDataError(
            f"Checkpoint non trovato: {path}. Avvia prima un'elaborazione senza --resume."
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputDataError(f"Checkpoint non leggibile ({path}): {exc}") from exc
    if payload.get("signature") != expected_signature:
        raise InputDataError(
            "Il checkpoint appartiene a un dataset o a parametri diversi. "
            "Per evitare di mescolare risultati non omogenei, riparti senza --resume "
            "utilizzando una nuova cartella --output-dir oppure svuotando quella precedente."
        )
    results = [
        _university_result_from_dict(item)
        for item in payload.get("results", [])
        if isinstance(item, dict)
    ]
    started_text = str(payload.get("started_at", "")).strip()
    started = None
    if started_text:
        try:
            started = datetime.fromisoformat(started_text)
        except ValueError:
            started = None
    return results, started


def write_batch_checkpoint(
    path: Path,
    signature: str,
    results: list[UniversityResult],
    started: datetime,
    batch_size: int,
    total_rows: int,
) -> None:
    """Salva lo stato incrementale del batch in modo atomico."""
    payload = {
        "signature": signature,
        "started_at": started.isoformat(),
        "batch_size": int(batch_size),
        "total_rows": int(total_rows),
        "completed_count": len(results),
        "results": [asdict(item) for item in results],
    }
    atomic_write_text(path, json.dumps(json_safe(payload), ensure_ascii=False, indent=2))


# -----------------------------------------------------------------------------
# Self-test sintetico (non richiede PaddleOCR)
# -----------------------------------------------------------------------------
def run_self_test() -> bool:
    """Test di luminanza, soglie, maschera OCR e stima su immagini sintetiche."""
    ok = True
    black = np.zeros((1, 1, 3), dtype=np.uint8)
    white = np.full((1, 1, 3), 255, dtype=np.uint8)
    y_black = float(rgb_to_linear_luminance(black)[0, 0])
    y_white = float(rgb_to_linear_luminance(white)[0, 0])
    cr_bw = (y_white + 0.05) / (y_black + 0.05)
    if not math.isclose(cr_bw, 21.0, rel_tol=0, abs_tol=1e-9):
        LOG.error("Self-test luminanza fallito: CR bianco/nero=%s", cr_bw)
        ok = False

    # Il preprocessing OCR deve restituire varianti BGR indipendenti e non alterare
    # l'array sorgente (che rappresenta i pixel reali usati per il contrasto).
    low_contrast = np.full((96, 320, 3), (145, 170, 185), dtype=np.uint8)
    cv2.putText(low_contrast, "SU SM SF", (12, 60), cv2.FONT_HERSHEY_SIMPLEX,
                1.15, (125, 150, 165), 2, cv2.LINE_AA)
    original_copy = low_contrast.copy()
    variants = build_ocr_preprocessing_variants(low_contrast, "multi", 2.5, 8)
    expected_names = {"original", "clahe_lab", "light_text_inverted_clahe", "clahe_per_channel"}
    if {name for name, _ in variants} != expected_names:
        LOG.error("Self-test preprocessing: set varianti inatteso")
        ok = False
    if not np.array_equal(low_contrast, original_copy):
        LOG.error("Self-test preprocessing: l'input originale è stato modificato")
        ok = False
    for name, array in variants:
        if array.shape != low_contrast.shape or array.dtype != np.uint8:
            LOG.error("Self-test preprocessing: output non valido per %s", name)
            ok = False

    # PaddleOCR può restituire dt_polys non trascritti: il parser deve conservarli
    # come candidati distinti, senza simulare una lettura del testo.
    rec_poly = [[10, 10], [70, 10], [70, 35], [10, 35]]
    det_only_poly = [[105, 10], [155, 10], [155, 35], [105, 35]]
    parsed = parse_ocr_payload({
        "rec_texts": ["SU"],
        "rec_scores": [0.72],
        "rec_polys": [rec_poly],
        "dt_polys": [rec_poly, det_only_poly],
        "dt_scores": [0.91, 0.81],
    }, include_detection_only=True)
    if len(parsed) != 2 or not parsed[0][3] or parsed[1][3] or parsed[1][0] != "[non_riconosciuto]":
        LOG.error("Self-test parsing dt_polys: candidati non riconosciuti non preservati")
        ok = False
    if len(deduplicate_regions([
        OCRRegion(0, "[non_riconosciuto]", 0.95, det_only_poly, recognized=False),
        OCRRegion(0, "SU", 0.62, det_only_poly, recognized=True),
    ])) != 1:
        LOG.error("Self-test deduplicazione: priorità del recognizer fallita")
        ok = False

    # Filtro anti-icone: protegge acronimi maiuscoli riconosciuti e geometrie
    # verticali, ma rimuove token iconici e box geometricamente ambigui.
    def _rect(x0: int, y0: int, width: int, height: int) -> list[list[float]]:
        return [
            [x0, y0], [x0 + width, y0],
            [x0 + width, y0 + height], [x0, y0 + height],
        ]

    icon_filter_inputs = [
        OCRRegion(0, "ABC", 0.84, _rect(10, 10, 21, 20), source="normal"),
        OCRRegion(0, "SPTM", 0.78, _rect(40, 10, 25, 22), source="normal"),
        OCRRegion(0, "XYZ", 0.71, _rect(75, 10, 18, 18), source="normal"),
        OCRRegion(0, "S", 0.89, _rect(110, 10, 18, 18), source="normal_ccw"),
        OCRRegion(0, "O", 0.93, _rect(150, 10, 18, 18), source="normal"),
        OCRRegion(0, "in", 0.91, _rect(180, 10, 22, 21), source="normal"),
        OCRRegion(0, "fb", 0.91, _rect(210, 10, 22, 22), source="normal"),
        OCRRegion(0, "yt", 0.87, _rect(240, 10, 19, 20), source="normal"),
        OCRRegion(0, "[non_riconosciuto]", 0.82, _rect(270, 10, 16, 16), recognized=False),
        OCRRegion(0, "Titolo lungo", 0.90, _rect(310, 10, 90, 24), source="normal"),
    ]
    icon_kept, icon_rejected, icon_stats = filter_icon_regions(icon_filter_inputs)
    kept_texts = {region.text for region in icon_kept}
    rejected_texts = {item["text"] for item in icon_rejected}
    if not {"ABC", "SPTM", "Titolo lungo"}.issubset(kept_texts):
        LOG.error("Self-test anti-icone: acronimi o testo normale rimossi: %s", kept_texts)
        ok = False
    if not {"XYZ", "O", "in", "fb", "yt", "[non_riconosciuto]"}.issubset(rejected_texts):
        LOG.error("Self-test anti-icone: piccoli token/box iconici non filtrati: %s", rejected_texts)
        ok = False
    if icon_stats["regions_protected_acronyms"] != 3:
        LOG.error("Self-test anti-icone: conteggio acronimi protetti inatteso: %s", icon_stats)
        ok = False
    if icon_stats["regions_filtered_as_icon_text"] != 4 or icon_stats["regions_filtered_as_icons_geometry"] != 2:
        LOG.error("Self-test anti-icone: conteggi regole inattesi: %s", icon_stats)
        ok = False

    # La provenienza da scansione ruotata non salva un piccolo box quadrato:
    # un'icona rilevata nella scansione verticale deve passare comunque il filtro.
    vertical_square_icon = OCRRegion(
        0, "O", 0.90, _rect(10, 10, 18, 18), source="full_ccw"
    )
    vertical_kept, vertical_rejected, _ = filter_icon_regions([vertical_square_icon])
    if vertical_kept or len(vertical_rejected) != 1:
        LOG.error("Self-test anti-icone: box quadrato della scansione ruotata non filtrato")
        ok = False

    # Una vera etichetta verticale rimappata come box alto e stretto resta protetta.
    vertical_letter = OCRRegion(
        0, "G", 0.78, _rect(10, 10, 12, 42), source="full_ccw"
    )
    vertical_kept, vertical_rejected, _ = filter_icon_regions([vertical_letter])
    if len(vertical_kept) != 1 or vertical_rejected:
        LOG.error("Self-test anti-icone: testo verticale allungato eliminato")
        ok = False

    disabled_kept, disabled_rejected, disabled_stats = filter_icon_regions(
        icon_filter_inputs, enabled=False
    )
    if len(disabled_kept) != len(icon_filter_inputs) or disabled_rejected or disabled_stats["regions_filtered_as_icons_total"] != 0:
        LOG.error("Self-test anti-icone: --no-icon-filter non disattiva il filtro")
        ok = False

    # Il matching DOM usa semantica HTML e keyword universali, non template di ateneo.
    if _dom_role_for_values("h2", "section.news-item h2.title", []) != "news_title":
        LOG.error("Self-test DOM role: heading/news non riconosciuto")
        ok = False
    if _dom_role_for_values("p", "article.event p.summary", []) != "summary":
        LOG.error("Self-test DOM role: summary non riconosciuto")
        ok = False
    if _dom_component_for_values("article.card-item", "card_title") != "card":
        LOG.error("Self-test DOM component: card non riconosciuto")
        ok = False

    canvas = Image.new("RGB", (420, 100), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    # Font di default: test geometrico, non test del motore OCR.
    draw.text((30, 30), "WCAG TEST", fill=(0, 0, 0))
    poly = [[25, 25], [145, 25], [145, 53], [25, 53]]
    estimate = estimate_local_contrast(canvas, poly)
    canvas.close()
    if estimate.status != "MEASURABLE" or (estimate.contrast_ratio or 0) < 3.0:
        LOG.error("Self-test contrasto testo nero su bianco fallito: %s", estimate)
        ok = False

    # Test contrasto su fondo con gradiente lieve e un elemento scuro vicino ma
    # esterno al poligono: il campione di sfondo deve restare locale al testo.
    gradient = np.tile(np.linspace(178, 192, 360, dtype=np.uint8), (90, 1))
    gradient_rgb = np.stack([gradient, gradient, gradient], axis=2)
    gradient_image = Image.fromarray(gradient_rgb, mode="RGB")
    gradient_draw = ImageDraw.Draw(gradient_image)
    gradient_draw.text((105, 28), "TEST", fill=(105, 105, 105))
    gradient_draw.rectangle((75, 20, 90, 72), fill=(35, 35, 35))
    gradient_poly = [[100, 24], [155, 24], [155, 55], [100, 55]]
    gradient_estimate = estimate_local_contrast(gradient_image, gradient_poly)
    gradient_image.close()
    if gradient_estimate.status != "MEASURABLE" or not (1.8 < (gradient_estimate.contrast_ratio or 0) < 4.5):
        LOG.error("Self-test contrasto locale su gradiente fallito: %s", gradient_estimate)
        ok = False

    # Secondo controllo: testo ruotato di 90°, con kernel morfologico adattato
    # all'orientamento verticale del poligono.
    horizontal = Image.new("RGB", (180, 34), "white")
    ImageDraw.Draw(horizontal).text((3, 3), "VERTICAL", fill="black")
    vertical = horizontal.rotate(90, expand=True)
    vertical_canvas = Image.new("RGB", (300, 300), "white")
    vertical_canvas.paste(vertical, (120, 70))
    vertical_box = [
        [115, 65], [120 + vertical.width + 5, 65],
        [120 + vertical.width + 5, 70 + vertical.height + 5],
        [115, 70 + vertical.height + 5],
    ]
    vertical_estimate = estimate_local_contrast(vertical_canvas, vertical_box)
    horizontal.close()
    vertical.close()
    vertical_canvas.close()
    if (vertical_estimate.status != "MEASURABLE"
            or (vertical_estimate.contrast_ratio or 0) < 3.0):
        LOG.error("Self-test contrasto testo verticale fallito: %s", vertical_estimate)
        ok = False

    # Test di regressione: testo scuro su fondo chiaro colorato, simile al riquadro
    # azzurro osservato nel test reale del Politecnico di Bari. Verifica soprattutto
    # che la polarità non venga invertita e che il CR non diventi artificialmente basso.
    pale = Image.new("RGB", (360, 90), (210, 240, 240))
    pale_draw = ImageDraw.Draw(pale)
    pale_draw.text((12, 28), "TESTO SCURO", fill=(0, 75, 75))
    pale_box = [[8, 22], [210, 22], [210, 53], [8, 53]]
    pale_estimate = estimate_local_contrast(pale, pale_box)
    pale.close()
    if (pale_estimate.status != "MEASURABLE"
            or pale_estimate.polarity != "testo_scuro"
            or (pale_estimate.contrast_ratio or 0.0) < 4.5):
        LOG.error("Self-test contrasto/polarità testo scuro su fondo colorato fallito: %s", pale_estimate)
        ok = False

    dark_canvas = Image.new("RGB", (360, 90), (20, 50, 50))
    dark_draw = ImageDraw.Draw(dark_canvas)
    dark_draw.text((12, 28), "TESTO CHIARO", fill=(245, 245, 245))
    dark_box = [[8, 22], [230, 22], [230, 53], [8, 53]]
    light_estimate = estimate_local_contrast(dark_canvas, dark_box)
    dark_canvas.close()
    if (light_estimate.status != "MEASURABLE"
            or light_estimate.polarity != "testo_chiaro"
            or (light_estimate.contrast_ratio or 0.0) < 4.5):
        LOG.error("Self-test contrasto/polarità testo chiaro su fondo scuro fallito: %s", light_estimate)
        ok = False

    test = ContrastEstimate(status="MEASURABLE", contrast_ratio=2.99)
    if test.classification(3.0, 4.5) != "grave":
        ok = False
    test = ContrastEstimate(status="MEASURABLE", contrast_ratio=3.0)
    if test.classification(3.0, 4.5) != "base":
        ok = False
    test = ContrastEstimate(status="MEASURABLE", contrast_ratio=4.5)
    if test.classification(3.0, 4.5) != "conforme_soglia_operativa":
        ok = False

    # La fascia usa la mediana: un p10 locale sotto 3:1 segnala variabilità,
    # ma non trasforma automaticamente in grave una regione con mediana >= 3:1.
    test = ContrastEstimate(
        status="MEASURABLE", contrast_ratio=3.2, contrast_median=3.2,
        contrast_p10=2.7, contrast_p90=4.1,
    )
    if test.classification(3.0, 4.5) != "base":
        LOG.error("Self-test fascia mediana/p10 fallito")
        ok = False

    # Test della classificazione DOM/non-DOM: tutte le violazioni senza
    # associazione tipografica DOM affidabile ricevono il bordo verde, sia rosse
    # (<3:1) sia arancioni (3:1-<4.5:1). La verifica della dimensione resta
    # necessaria soltanto per i casi arancioni non associati.
    if classify_measured_region(2.9, "MEASURABLE", {"size_class": "LARGE"}, 3.0, 4.5) != "grave":
        LOG.error("Self-test classificazione DOM: CR < 3:1 non classificato grave")
        ok = False
    if classify_measured_region(3.8, "MEASURABLE", {"status": "MATCHED_NORMAL", "size_class": "NORMAL"}, 3.0, 4.5) != "base":
        LOG.error("Self-test classificazione DOM: testo normale 3.0-<4.5 non classificato base")
        ok = False
    if classify_measured_region(3.8, "MEASURABLE", {"status": "MATCHED_LARGE", "size_class": "LARGE"}, 3.0, 4.5) != "conforme":
        LOG.error("Self-test classificazione DOM: testo grande sopra 3:1 non classificato conforme")
        ok = False
    unknown_typography = {"status": "UNMATCHED", "size_class": "UNKNOWN"}
    if classify_measured_region(3.8, "MEASURABLE", unknown_typography, 3.0, 4.5) != "base":
        LOG.error("Self-test classificazione non-DOM: fascia intermedia non resa arancione")
        ok = False
    unknown_flags = diagnostic_review_flags("base", unknown_typography)
    if (not unknown_flags["needs_manual_review"]
            or not unknown_flags["green_border"]
            or not unknown_flags["manual_typography_review"]):
        LOG.error("Self-test bordo verde/revisione manuale arancione non superato: %s", unknown_flags)
        ok = False

    red_unknown_flags = diagnostic_review_flags("grave", unknown_typography)
    if not red_unknown_flags["needs_manual_review"] or not red_unknown_flags["green_border"]:
        LOG.error("Self-test: il rosso non-DOM deve richiedere revisione e bordo verde: %s", red_unknown_flags)
        ok = False
    if red_unknown_flags["manual_typography_review"]:
        LOG.error("Self-test: il rosso non-DOM non richiede verifica manuale della dimensione")
        ok = False

    # Una violazione associata a tipografia DOM affidabile non deve avere bordo verde.
    matched_normal_typography = {"status": "MATCHED_NORMAL", "size_class": "NORMAL"}
    matched_red_flags = diagnostic_review_flags("grave", matched_normal_typography)
    matched_orange_flags = diagnostic_review_flags("base", matched_normal_typography)
    if matched_red_flags["needs_manual_review"] or matched_red_flags["green_border"]:
        LOG.error("Self-test: rosso associato al DOM non deve avere bordo verde: %s", matched_red_flags)
        ok = False
    if matched_orange_flags["needs_manual_review"] or matched_orange_flags["green_border"]:
        LOG.error("Self-test: arancione associato al DOM normale non deve avere bordo verde: %s", matched_orange_flags)
        ok = False

    # Verifica i contatori: un rosso non-DOM e un arancione non-DOM devono
    # incrementare entrambi BordoVerde; il caso DOM normale no.
    try:
        from unittest.mock import patch
        synthetic_regions_for_counts = [
            OCRRegion(1, "Rosso non DOM", 0.99, [[2, 2], [20, 2], [20, 12], [2, 12]]),
            OCRRegion(2, "Arancione non DOM", 0.99, [[2, 18], [24, 18], [24, 28], [2, 28]]),
            OCRRegion(3, "Arancione DOM", 0.99, [[2, 34], [24, 34], [24, 44], [2, 44]]),
        ]
        synthetic_estimates = [
            ContrastEstimate(status="MEASURABLE", contrast_ratio=2.7),
            ContrastEstimate(status="MEASURABLE", contrast_ratio=3.8),
            ContrastEstimate(status="MEASURABLE", contrast_ratio=3.8),
        ]
        with patch(__name__ + ".estimate_local_contrast", side_effect=synthetic_estimates):
            _, review_counts = analyze_condition(
                image=None,
                regions=synthetic_regions_for_counts,
                severe_threshold=3.0,
                base_threshold=4.5,
                typography_matches=[None, unknown_typography, matched_normal_typography],
            )
        if review_counts["green_border"] != 2:
            LOG.error("Self-test contatore BordoVerde: attese 2 violazioni non-DOM, ottenuto %s", review_counts)
            ok = False
        if review_counts["grave_non_dom"] != 1 or review_counts["base_non_dom"] != 1:
            LOG.error("Self-test conteggi rosso/arancione non-DOM fallito: %s", review_counts)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test contatori bordo verde fallito: %s", exc)
        ok = False

    # Verifica grafica del contorno verde su entrambi i riempimenti: rosso e arancione.
    try:
        with tempfile.TemporaryDirectory(prefix="wcag_overlay_selftest_") as temp_dir:
            for severity, expected_fill in (("base", OVERLAY_COLORS["base"]), ("grave", OVERLAY_COLORS["grave"])):
                overlay_path = Path(temp_dir) / f"overlay_{severity}.png"
                overlay_image = Image.new("RGB", (32, 32), "white")
                draw_diagnostic(
                    overlay_image,
                    overlay_path,
                    [{
                        "polygon": [[3, 3], [28, 3], [28, 28], [3, 28]],
                        "conditions": {"deuteranopia": {
                            "classification": severity,
                            "needs_manual_review": True,
                        }},
                    }],
                    "deuteranopia",
                    105,
                )
                with Image.open(overlay_path) as check_image:
                    rgb_image = check_image.convert("RGB")
                    border_pixel = rgb_image.getpixel((3, 15))
                    fill_pixel = rgb_image.getpixel((15, 15))
                if border_pixel[:3] != GREEN_REVIEW_OUTLINE[:3]:
                    LOG.error("Self-test overlay %s: bordo verde non visibile (%s)", severity, border_pixel)
                    ok = False
                # Controllo cromatico del riempimento: il rosso deve restare rosso,
                # l'arancione deve restare arancione anche con bordo verde.
                if severity == "grave" and not (fill_pixel[0] > fill_pixel[1] and fill_pixel[0] > fill_pixel[2]):
                    LOG.error("Self-test overlay rosso: riempimento rosso alterato (%s)", fill_pixel)
                    ok = False
                if severity == "base" and not (fill_pixel[0] > fill_pixel[1] > fill_pixel[2]):
                    LOG.error("Self-test overlay arancione: riempimento arancione alterato (%s)", fill_pixel)
                    ok = False
    except Exception as exc:
        LOG.exception("Self-test overlay bordo verde/riempimenti fallito: %s", exc)
        ok = False

    # Test sintetico dell'associazione: un box OCR coincidente con un frammento
    # DOM riconosciuto deve recuperare la classe tipografica del nodo.
    synthetic_region = OCRRegion(
        index=1, text="Benvenuti", confidence=0.99,
        polygon=[[10, 10], [110, 10], [110, 35], [10, 35]],
    )
    synthetic_fragment = DOMTextFragment(
        run_index=7, text="Benvenuti all'Università", normalized_text="benvenuti all universita",
        x0=8, y0=8, x1=250, y1=38, size_class="NORMAL",
        font_size_css_px=16.0, font_weight=400.0,
        tag_name="p", selector_path="main > p",
    )
    synthetic_matches, synthetic_stats = associate_ocr_regions_with_dom(
        [synthetic_region], DOMTypographyIndex([synthetic_fragment]), "VALID"
    )
    if not synthetic_matches or synthetic_matches[0]["size_class"] != "NORMAL":
        LOG.error("Self-test associazione OCR-DOM fallito: %s", synthetic_matches)
        ok = False

    # Test composto: una frase OCR può corrispondere a più Text node in span
    # fratelli dello stesso titolo, ciascuno con una geometria parziale.
    composite_region = OCRRegion(
        index=2, text="UNITO IN CIFRE", confidence=0.99,
        polygon=[[10, 50], [210, 50], [210, 75], [10, 75]],
    )
    composite_fragments = [
        DOMTextFragment(
            run_index=21, text="UNITO ", normalized_text="unito",
            x0=10, y0=50, x1=75, y1=75, size_class="NORMAL",
            font_size_css_px=16.0, font_weight=400.0,
            tag_name="span", selector_path="main > h2 > span:nth-of-type(1)",
        ),
        DOMTextFragment(
            run_index=22, text="IN CIFRE", normalized_text="in cifre",
            x0=78, y0=50, x1=210, y1=75, size_class="NORMAL",
            font_size_css_px=16.0, font_weight=400.0,
            tag_name="span", selector_path="main > h2 > span:nth-of-type(2)",
        ),
    ]
    composite_matches, composite_stats = associate_ocr_regions_with_dom(
        [composite_region], DOMTypographyIndex(composite_fragments), "VALID"
    )
    if (
        not composite_matches
        or composite_matches[0]["status"] != "MATCHED_NORMAL"
        or composite_matches[0].get("candidate_method") != "parent"
    ):
        LOG.error("Self-test matching composto multi-TextNode fallito: %s stats=%s", composite_matches, composite_stats)
        ok = False

    # Test regressione: l'altezza totale del documento può differire, ma i
    # frammenti DOM che intersecano lo screenshot restano utilizzabili e vengono
    # sottoposti al matching locale OCR/testo/geometria.
    try:
        with tempfile.TemporaryDirectory(prefix="wcag_dom_selftest_") as temp_dir:
            temp_root = Path(temp_dir)
            screenshot_test = temp_root / "test.png"
            screenshot_test.write_bytes(b"synthetic screenshot identity")
            test_hash = hashlib.sha256(screenshot_test.read_bytes()).hexdigest()
            metadata_test = temp_root / "test.json"
            metadata_payload = {
                "acquisizione": {
                    "file_screenshot": "test.png",
                    "sha256_screenshot": test_hash,
                    "dimensioni_screenshot_px": {"width": 200, "height": 100},
                    "metodo_screenshot": "FULL_PAGE",
                    "screenshot_troncato": "NO",
                },
                "pagina_dom": {
                    "device_pixel_ratio": 1,
                    "viewport_width_css_px": 200,
                    "document_height_css_px": 160,
                },
                "text_runs": [{
                    "node_index": 1,
                    "text": "UNITO IN CIFRE",
                    "text_normalized": "UNITO IN CIFRE",
                    "tag_name": "h2",
                    "selector_path": "main > h2",
                    "font": {"font_size_css_px": 16, "font_weight": 400},
                    "appearance": {"visibility": "visible", "opacity_effective": 1},
                    "geometry_document_css_px": {
                        "rects": [{"x": 10, "y": 20, "width": 100, "height": 18}]
                    },
                }],
            }
            metadata_test.write_text(json.dumps(metadata_payload), encoding="utf-8")
            test_index, test_status, test_info = load_dom_typography(
                metadata_test, screenshot_test, "test.png", test_hash, (200, 100)
            )
            test_region = OCRRegion(
                index=1, text="UNITO IN CIFRE", confidence=0.99,
                polygon=[[10, 20], [110, 20], [110, 38], [10, 38]],
            )
            test_matches, _ = associate_ocr_regions_with_dom([test_region], test_index, test_status)
            if test_status != "VALID_HEIGHT_MISMATCH" or not test_matches or test_matches[0]["status"] != "MATCHED_NORMAL":
                LOG.error("Self-test HEIGHT_MISMATCH non bloccante fallito: status=%s match=%s info=%s", test_status, test_matches, test_info)
                ok = False
    except Exception as exc:
        LOG.exception("Self-test loader DOM con height mismatch fallito: %s", exc)
        ok = False

    # Test v5: un frammento DOM oltre il bordo inferiore può essere recuperato
    # con un'ancora testuale esatta senza scartare tutto il documento.
    try:
        with tempfile.TemporaryDirectory(prefix="wcag_dom_overflow_selftest_") as temp_dir:
            temp_root = Path(temp_dir)
            screenshot_test = temp_root / "overflow.png"
            screenshot_test.write_bytes(b"synthetic overflow screenshot")
            test_hash = hashlib.sha256(screenshot_test.read_bytes()).hexdigest()
            metadata_test = temp_root / "overflow.json"
            metadata_payload = {
                "acquisizione": {
                    "file_screenshot": "overflow.png",
                    "sha256_screenshot": test_hash,
                    "dimensioni_screenshot_px": {"width": 200, "height": 100},
                    "metodo_screenshot": "FULL_PAGE",
                    "screenshot_troncato": "NO",
                },
                "pagina_dom": {
                    "device_pixel_ratio": 1,
                    "viewport_width_css_px": 200,
                    "document_height_css_px": 200,
                },
                "text_runs": [
                    {
                        "node_index": 1, "text": "Footer univoco", "text_normalized": "Footer univoco",
                        "tag_name": "a", "selector_path": "footer > a",
                        "font": {"font_size_css_px": 16, "font_weight": 400},
                        "appearance": {"visibility": "visible", "opacity_effective": 1},
                        "geometry_document_css_px": {"rects": [{"x": 20, "y": 150, "width": 100, "height": 18}]},
                    },
                    {
                        "node_index": 2, "text": "Ancora", "text_normalized": "Ancora",
                        "tag_name": "h2", "selector_path": "main > h2",
                        "font": {"font_size_css_px": 16, "font_weight": 400},
                        "appearance": {"visibility": "visible", "opacity_effective": 1},
                        "geometry_document_css_px": {"rects": [{"x": 20, "y": 50, "width": 60, "height": 18}]},
                    },
                ],
            }
            metadata_test.write_text(json.dumps(metadata_payload), encoding="utf-8")
            test_index, test_status, test_info = load_dom_typography(
                metadata_test, screenshot_test, "overflow.png", test_hash, (200, 100)
            )
            if not test_index or not any(fragment.y0 >= 100 for fragment in test_index.fragments):
                LOG.error("Self-test DOM overflow: il frammento oltre screenshot è stato scartato")
                ok = False
            overflow_regions = [
                OCRRegion(index=1, text="Footer univoco", confidence=0.99,
                          polygon=[[20, 50], [120, 50], [120, 68], [20, 68]]),
                OCRRegion(index=2, text="Ancora", confidence=0.99,
                          polygon=[[20, 50], [80, 50], [80, 68], [20, 68]]),
            ]
            overflow_matches, _ = associate_ocr_regions_with_dom(overflow_regions, test_index, test_status)
            if not overflow_matches or overflow_matches[0]["size_class"] != "NORMAL":
                LOG.error("Self-test DOM overflow exact anchor fallito: %s info=%s", overflow_matches, test_info)
                ok = False
    except Exception as exc:
        LOG.exception("Self-test DOM overflow fallito: %s", exc)
        ok = False

    # Test v5: un proxy di componente con ruolo e geometria coerenti può
    # recuperare la classe WCAG senza fingere di conoscere il testo originale.
    try:
        proxy_region = OCRRegion(
            index=3, text="Titolo aggiornato", confidence=0.99,
            polygon=[[10, 90], [150, 90], [150, 115], [10, 115]],
        )
        proxy_fragment = DOMTextFragment(
            run_index=31, text="Titolo precedente", normalized_text="titolo precedente",
            x0=10, y0=90, x1=150, y1=115, size_class="NORMAL",
            font_size_css_px=16.0, font_weight=600.0,
            tag_name="span", selector_path="article.node--type-avviso > h3.node__title > span",
            role_signature="avviso_title", component_signature="avvisi",
            parent_signature="article.node--type-avviso > h3.node__title",
        )
        proxy_matches, proxy_stats = associate_ocr_regions_with_dom(
            [proxy_region], DOMTypographyIndex([proxy_fragment]), "VALID"
        )
        if not proxy_matches or proxy_matches[0]["status"] != "MATCHED_STYLE_NORMAL":
            LOG.error("Self-test proxy stile componente fallito: %s stats=%s", proxy_matches, proxy_stats)
            ok = False
        elif diagnostic_review_flags("base", proxy_matches[0])["green_border"]:
            LOG.error("Self-test proxy stile: una classe tipografica risolta non deve avere bordo verde")
            ok = False
    except Exception as exc:
        LOG.exception("Self-test proxy stile componente fallito: %s", exc)
        ok = False

    # Test Nota: tolleranza locale per frammenti DOM adiacenti al box OCR.
    # adiacenti per meno di 1 px e il testo OCR è contenuto nella riga DOM.
    try:
        adjacent_region = OCRRegion(
            index=4, text="Frase aggiornata", confidence=0.98,
            polygon=[[120, 51], [250, 51], [250, 70], [120, 70]],
        )
        adjacent_fragment = DOMTextFragment(
            run_index=41, text="Frase precedente molto più lunga", normalized_text="frase precedente molto piu lunga",
            x0=118, y0=30, x1=270, y1=50.5, size_class="NORMAL",
            font_size_css_px=16.0, font_weight=400.0,
            tag_name="p", selector_path="main > p.card-subtitle",
            role_signature="paragraph", component_signature="general_content",
        )
        adjacent_matches, _ = associate_ocr_regions_with_dom(
            [adjacent_region], DOMTypographyIndex([adjacent_fragment]), "VALID"
        )
        if not adjacent_matches or adjacent_matches[0]["status"] not in {"MATCHED_STYLE_NORMAL", "MATCHED_NORMAL"}:
            LOG.error("Self-test proxy geometria adiacente fallito: %s", adjacent_matches)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test proxy geometria adiacente fallito: %s", exc)
        ok = False

    # Test Nota: un'etichetta evento aggiornata può usare il template CSS del
    # medesimo ruolo se si trova nell'area del componente eventi.
    try:
        template_region = OCRRegion(
            index=5, text="INIZIA", confidence=0.99,
            polygon=[[760, 150], [810, 150], [810, 170], [760, 170]],
        )
        template_fragments = [
            DOMTextFragment(
                run_index=51, text="Inizia", normalized_text="inizia", x0=350, y0=150,
                x1=390, y1=170, size_class="NORMAL", font_size_css_px=14.0,
                font_weight=600.0, tag_name="div", selector_path="ul.events > li > .card-data > .fw-semibold.fs-14",
                role_signature="event_status", component_signature="eventi",
            ),
            DOMTextFragment(
                run_index=52, text="18 Nov", normalized_text="18 nov", x0=760, y0=150,
                x1=810, y1=173, size_class="NORMAL", font_size_css_px=18.0,
                font_weight=700.0, tag_name="div", selector_path="ul.events > li > .card-data > .fw-bold",
                role_signature="event_date", component_signature="eventi",
            ),
        ]
        template_matches, _ = associate_ocr_regions_with_dom(
            [template_region], DOMTypographyIndex(template_fragments), "VALID"
        )
        if not template_matches or template_matches[0]["status"] != "MATCHED_STYLE_NORMAL" or template_matches[0].get("association_kind") != "GLOBAL_ROLE_STYLE_TEMPLATE":
            LOG.error("Self-test template globale ruolo evento fallito: %s", template_matches)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test template globale ruolo evento fallito: %s", exc)
        ok = False

    # Test Nota: testo descrittivo di un avviso dinamico; il DOM della seconda
    # visita conserva ruolo e stile, ma il rettangolo della riga OCR è adiacente
    # (non sovrapposto) al fragment originale.
    try:
        avviso_region = OCRRegion(
            index=6, text="didattiche a seguito della temporanea", confidence=0.99,
            polygon=[[369, 3160], [628, 3160], [628, 3179], [369, 3179]],
        )
        avviso_fragment = DOMTextFragment(
            run_index=61, text="Scadenza: ore 12 del 17 dicembre 2026",
            normalized_text="scadenza ore 12 del 17 dicembre 2026",
            x0=373, y0=3116, x1=598, y1=3140,
            size_class="NORMAL", font_size_css_px=16.0, font_weight=400.0,
            tag_name="p", selector_path="article.node--type-avviso > p.fs-16.mb-2",
            role_signature="avviso_body", component_signature="avvisi",
        )
        avviso_matches, _ = associate_ocr_regions_with_dom(
            [avviso_region], DOMTypographyIndex([avviso_fragment]), "VALID"
        )
        if not avviso_matches or avviso_matches[0]["status"] != "MATCHED_STYLE_NORMAL":
            LOG.error("Self-test proxy avviso adiacente fallito: %s", avviso_matches)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test proxy avviso adiacente fallito: %s", exc)
        ok = False

    # Test Nota: titolo di un evento aggiornato tra screenshot e snapshot DOM.
    # La posizione orizzontale è quasi coincidente e il gap verticale resta entro 24 px.
    try:
        event_region = OCRRegion(
            index=7, text="universitaria", confidence=0.99,
            polygon=[[429, 3682], [519, 3682], [519, 3698], [429, 3698]],
        )
        event_fragment = DOMTextFragment(
            run_index=71, text="It's not only rock 'n roll",
            normalized_text="its not only rock n roll",
            x0=432, y0=3636.5, x1=586.7, y1=3660.5,
            size_class="NORMAL", font_size_css_px=16.0, font_weight=600.0,
            tag_name="span", selector_path="article.node--type-evento > h3.node__title",
            role_signature="card_title", component_signature="eventi",
        )
        event_matches, _ = associate_ocr_regions_with_dom(
            [event_region], DOMTypographyIndex([event_fragment]), "VALID"
        )
        if (
            not event_matches
            or event_matches[0]["status"] != "MATCHED_STYLE_NORMAL"
            or event_matches[0].get("association_kind") != "COMPONENT_STYLE_PROXY"
        ):
            LOG.error("Self-test proxy titolo evento adiacente fallito: %s", event_matches)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test proxy titolo evento adiacente fallito: %s", exc)
        ok = False

    # Test Nota: un unico Text node DOM esatto e ben sovrapposto deve prevalere
    # su un candidato aggregato MIXED generato da un nodo decorativo/frammento
    # adiacente. Riproduce il falso bordo verde osservato su UniMi per la frase
    # "La qualità di sempre, ora anche online".
    try:
        exact_text = "La qualità di sempre, ora anche online"
        exact_normalized = _normalize_match_text(exact_text)
        exact_region = OCRRegion(
            index=54, text=exact_text, confidence=0.999,
            polygon=[[100, 200], [470, 200], [470, 229], [100, 229]],
        )
        exact_fragments = [
            DOMTextFragment(
                run_index=736, text=exact_text, normalized_text=exact_normalized,
                x0=102, y0=201, x1=468, y1=228, size_class="NORMAL",
                font_size_css_px=21.6, font_weight=500.0, tag_name="div",
                selector_path="main > div.hero > div.bp-subtitle",
            ),
            DOMTextFragment(
                run_index=737, text="!!!", normalized_text="",
                x0=100, y0=200, x1=470, y1=229, size_class="LARGE",
                font_size_css_px=26.0, font_weight=700.0, tag_name="span",
                selector_path="main > div.hero > span.decorative",
            ),
        ]
        exact_matches, exact_stats = associate_ocr_regions_with_dom(
            [exact_region], DOMTypographyIndex(exact_fragments), "VALID"
        )
        if (
            not exact_matches
            or exact_matches[0]["status"] != "MATCHED_NORMAL"
            or exact_matches[0].get("association_kind") != "EXACT_UNIQUE_DOM_TEXT"
            or exact_matches[0].get("dom_run_index") != 736
        ):
            LOG.error("Self-test priorità Text node esatto fallito: %s stats=%s", exact_matches, exact_stats)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test priorità Text node esatto fallito: %s", exc)
        ok = False

    # Test Nota: OCR per singola riga su Text node DOM multilinei, con offset
    # verticale condiviso stimato da ancore testuali ESATTE adiacenti (come nella
    # sezione del Politecnico: le card a una riga ancorano la fascia delle card multilinea).
    try:
        alignment_delta = -34.58
        anchor_regions: list[OCRRegion] = []
        anchor_fragments: list[DOMTextFragment] = []
        for anchor_id, anchor_text, anchor_x in [
            (1901, "Ancora card sinistra", 417.59),
            (1902, "Ancora card centrale", 1024.0),
            (1903, "Ancora card destra", 1446.97),
        ]:
            anchor_y = 5431.578
            anchor_regions.append(OCRRegion(
                index=anchor_id, text=anchor_text, confidence=0.99,
                polygon=[[anchor_x - 50, anchor_y + alignment_delta - 11],
                         [anchor_x + 50, anchor_y + alignment_delta - 11],
                         [anchor_x + 50, anchor_y + alignment_delta + 11],
                         [anchor_x - 50, anchor_y + alignment_delta + 11]],
            ))
            anchor_fragments.append(DOMTextFragment(
                run_index=anchor_id, text=anchor_text,
                normalized_text=_normalize_match_text(anchor_text),
                x0=anchor_x - 50, y0=anchor_y - 11,
                x1=anchor_x + 50, y1=anchor_y + 11,
                size_class="NORMAL", font_size_css_px=16.0, font_weight=400.0,
                tag_name="p", selector_path=f"section.cards > p:nth-of-type({anchor_id})",
            ))

        multiline_specs = [
            (1957, "Laureate e laureati",
             [(777.188, 5420.578, 102.266, 22.0), (777.188, 5442.578, 82.813, 22.0)],
             ["LAUREATE E", "LAUREATI"]),
            (1986, "Dottorande e dottorandi",
             [(978.188, 5420.578, 130.891, 22.0), (978.188, 5442.578, 111.438, 22.0)],
             ["DOTTORANDE E", "DOTTORANDI"]),
            (2015, "Personale docente e di ricerca",
             [(1179.188, 5420.578, 101.578, 22.0), (1179.188, 5442.578, 115.781, 22.0),
              (1179.188, 5464.578, 74.109, 22.0)],
             ["PERSONALE", "DOCENTE E DI", "RICERCA"]),
        ]
        multi_fragments: list[DOMTextFragment] = list(anchor_fragments)
        multi_regions: list[OCRRegion] = list(anchor_regions)
        for run_id, full_text, rect_specs, line_texts in multiline_specs:
            normalized = _normalize_match_text(full_text)
            for rx, ry, rw, rh in rect_specs:
                multi_fragments.append(DOMTextFragment(
                    run_index=run_id, text=full_text, normalized_text=normalized,
                    x0=rx, y0=ry, x1=rx + rw, y1=ry + rh,
                    size_class="NORMAL", font_size_css_px=18.0, font_weight=700.0,
                    tag_name="span", selector_path=f"article.persona > h3:nth-of-type({run_id})",
                ))
            for line_index, line_text in enumerate(line_texts):
                rx, ry, rw, rh = rect_specs[line_index]
                ocr_y = ry + alignment_delta
                multi_regions.append(OCRRegion(
                    index=run_id + line_index,
                    text=line_text,
                    confidence=0.99,
                    polygon=[[rx, ocr_y], [rx + rw, ocr_y],
                             [rx + rw, ocr_y + rh], [rx, ocr_y + rh]],
                ))

        multi_index = DOMTypographyIndex(
            multi_fragments, screenshot_width=1920,
            screenshot_height=9000, document_height=9269,
        )
        multi_matches, multi_stats = associate_ocr_regions_with_dom(
            multi_regions, multi_index, "VALID_HEIGHT_MISMATCH"
        )
        line_matches = multi_matches[len(anchor_regions):]
        if (
            len(line_matches) != 7
            or any(
                item.get("status") != "MATCHED_NORMAL"
                or item.get("size_class") != "NORMAL"
                or item.get("dom_run_index") not in {1957, 1986, 2015}
                or item.get("association_kind") != "MULTILINE_RUN_SUBSPAN"
                for item in line_matches
            )
            or multi_stats.get("alignment_anchors_used", 0) < 3
            or abs(multi_stats.get("alignment_offset_median_px", 0.0) - alignment_delta) > 5.0
            or multi_stats.get("matched_multiline_subspan", 0) < 7
        ):
            LOG.error(
                "Self-test DOM multiline/subspan fallito: matches=%s stats=%s",
                line_matches, {k: v for k, v in multi_stats.items() if k != "alignment_anchors"},
            )
            ok = False
        else:
            LOG.info(
                "Self-test DOM multiline/subspan superato: 7 righe associate, offset=%s px",
                multi_stats.get("alignment_offset_median_px"),
            )
    except Exception as exc:
        LOG.exception("Self-test DOM multiline/subspan fallito: %s", exc)
        ok = False

    # Test di prossimità: se il box OCR è separato dal rect DOM da un piccolo
    # gap, il matching multilinea può recuperarlo solo con forte allineamento X.
    try:
        near_fragment = DOMTextFragment(
            run_index=3010, text="Laureate e laureati", normalized_text="laureate e laureati",
            x0=777.188, y0=5420.0, x1=879.454, y1=5442.0, size_class="NORMAL",
            font_size_css_px=18.0, font_weight=700.0, tag_name="span",
            selector_path="article.persona > h3 > span",
        )
        near_region_box = (777, 5447, 879, 5469)  # gap verticale 5 px
        near_candidate = _build_dom_candidate(
            [near_fragment], near_region_box, "laureate e", True,
            candidate_key="run:3010", allow_multiline_subspan=True,
        )
        if not near_candidate or not near_candidate.get("multiline_subspan_match"):
            LOG.error("Self-test prossimità rect multilinea fallito: %s", near_candidate)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test prossimità rect multilinea fallito: %s", exc)
        ok = False

    # Il recupero per sottosequenza non deve essere applicato a un nodo singolo
    # a riga unica: mantiene la policy conservativa generale.
    try:
        single_line_fragment = DOMTextFragment(
            run_index=2999, text="Laureate e laureati", normalized_text="laureate e laureati",
            x0=777, y0=5420, x1=880, y1=5442, size_class="NORMAL",
            font_size_css_px=18.0, font_weight=700.0, tag_name="span",
            selector_path="article.persona > h3",
        )
        single_line_region = OCRRegion(
            index=2999, text="LAUREATE E", confidence=0.99,
            polygon=[[777, 5420], [879, 5420], [879, 5442], [777, 5442]],
        )
        single_line_matches, _ = associate_ocr_regions_with_dom(
            [single_line_region], DOMTypographyIndex([single_line_fragment]), "VALID"
        )
        if not single_line_matches or single_line_matches[0].get("status") == "MATCHED_NORMAL":
            LOG.error("Self-test Nota: sottostringa accettata impropriamente su nodo DOM monoriga: %s", single_line_matches)
            ok = False
    except Exception as exc:
        LOG.exception("Self-test precedente nodo monoriga fallito: %s", exc)
        ok = False

    # Due candidati con classi diverse e stessa posizione devono produrre
    # AMBIGUOUS, non una classificazione tipografica arbitraria.
    conflicting_fragment = DOMTextFragment(
        run_index=8, text="Benvenuti", normalized_text="benvenuti",
        x0=8, y0=8, x1=250, y1=38, size_class="LARGE",
        font_size_css_px=26.0, font_weight=700.0,
        tag_name="h1", selector_path="main > h1",
    )
    ambiguous_matches, _ = associate_ocr_regions_with_dom(
        [synthetic_region], DOMTypographyIndex([synthetic_fragment, conflicting_fragment]), "VALID"
    )
    if not ambiguous_matches or ambiguous_matches[0]["status"] != "AMBIGUOUS":
        LOG.error("Self-test associazione OCR-DOM: conflitto tipografico non rilevato: %s", ambiguous_matches)
        ok = False

    # Test regressione: drift verticale locale non uniforme tra screenshot e DOM.
    # Tre ancore con delta +60 px devono riallineare una quarta regione; non viene
    # applicato un offset unico al documento, ma una stima locale dalle ancore vicine.
    try:
        anchor_specs = [
            (11, "Ancora alfa", 200.0),
            (12, "Ancora bravo", 300.0),
            (13, "Ancora charlie", 400.0),
        ]
        anchor_regions: list[OCRRegion] = []
        anchor_fragments: list[DOMTextFragment] = []
        for run_id, text_value, dom_y in anchor_specs:
            anchor_regions.append(OCRRegion(
                index=run_id, text=text_value, confidence=0.99,
                polygon=[[10, dom_y + 60], [160, dom_y + 60], [160, dom_y + 84], [10, dom_y + 84]],
            ))
            normalized = _normalize_match_text(text_value)
            anchor_fragments.append(DOMTextFragment(
                run_index=run_id, text=text_value, normalized_text=normalized,
                x0=10, y0=dom_y, x1=160, y1=dom_y + 24,
                size_class="NORMAL", font_size_css_px=16.0, font_weight=400.0,
                tag_name="p", selector_path=f"main > p:nth-of-type({run_id - 10})",
            ))
        anchor_regions.append(OCRRegion(
            index=14, text="UNITO IN CIFRE", confidence=0.99,
            polygon=[[10, 560], [160, 560], [160, 584], [10, 584]],
        ))
        anchor_fragments.append(DOMTextFragment(
            run_index=14, text="UNITO IN CIFRE", normalized_text="unito in cifre",
            x0=10, y0=500, x1=160, y1=524, size_class="NORMAL",
            font_size_css_px=16.0, font_weight=700.0,
            tag_name="span", selector_path="main > a > span",
        ))
        aligned_matches, aligned_stats = associate_ocr_regions_with_dom(
            anchor_regions, DOMTypographyIndex(anchor_fragments), "VALID_HEIGHT_MISMATCH"
        )
        target_match = aligned_matches[-1]
        if (
            aligned_stats.get("alignment_anchors_used", 0) < 3
            or target_match.get("status") != "MATCHED_NORMAL"
            or abs(float(target_match.get("vertical_alignment_offset_px", 0.0)) - 60.0) > 5.0
        ):
            LOG.error(
                "Self-test registrazione DOM locale fallito: stats=%s target=%s",
                {k: v for k, v in aligned_stats.items() if k != "alignment_anchors"},
                target_match,
            )
            ok = False
    except Exception as exc:
        LOG.exception("Self-test registrazione DOM locale fallito: %s", exc)
        ok = False

    # Test Nota: un'ancora testuale esatta può avere uno scarto verticale pari
    # al mismatch documentale senza essere esclusa dal raggio locale (caso Polito).
    try:
        mismatch_anchor_region = OCRRegion(
            index=21, text="Biblioteche", confidence=0.99,
            polygon=[[180, 6789], [303, 6789], [303, 6814], [180, 6814]],
        )
        mismatch_anchor_fragment = DOMTextFragment(
            run_index=21, text="Biblioteche", normalized_text="biblioteche",
            x0=181, y0=7364, x1=304, y1=7389, size_class="NORMAL",
            font_size_css_px=18.0, font_weight=600.0, tag_name="span",
            selector_path="main > a.btn-service > span",
        )
        mismatch_index = DOMTypographyIndex(
            [mismatch_anchor_fragment], screenshot_width=1920,
            screenshot_height=8694, document_height=9269,
        )
        mismatch_anchors = _build_dom_alignment_anchors([mismatch_anchor_region], mismatch_index)
        if not mismatch_anchors or mismatch_anchors[0]["anchor_kind"] != "exact_height_mismatch":
            LOG.error("Self-test ancore height mismatch fallito: %s", mismatch_anchors)
            ok = False
        else:
            LOG.info("Self-test ancore height mismatch superato: delta=%s", mismatch_anchors[0]["delta_y_px"])
    except Exception as exc:
        LOG.exception("Self-test ancore height mismatch fallito: %s", exc)
        ok = False

    # Test regressione: una buona sovrapposizione geometrica non deve associare
    # testo semanticamente diverso (caso riscontrato in alcune regioni UniTo).
    weak_text_region = OCRRegion(
        index=15, text="iniziative di UniTo", confidence=0.99,
        polygon=[[10, 10], [180, 10], [180, 34], [10, 34]],
    )
    unrelated_dom_fragment = DOMTextFragment(
        run_index=15, text="Orientamento 2026-2027", normalized_text="orientamento 2026 2027",
        x0=10, y0=10, x1=180, y1=34, size_class="NORMAL",
        font_size_css_px=16.0, font_weight=400.0,
        tag_name="h3", selector_path="main > h3",
    )
    weak_matches, _ = associate_ocr_regions_with_dom(
        [weak_text_region], DOMTypographyIndex([unrelated_dom_fragment]), "VALID"
    )
    if not weak_matches or weak_matches[0].get("status") != "UNMATCHED":
        LOG.error("Self-test anti-falso-matching testuale fallito: %s", weak_matches)
        ok = False

    LOG.info("Self-test %s", "SUPERATO" if ok else "FALLITO")
    return ok


# -----------------------------------------------------------------------------
# Argparse e main
# -----------------------------------------------------------------------------
def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Analizza e valida i parametri da riga di comando per l'analisi batch."""
    parser = argparse.ArgumentParser(
        description="Analisi raster del contrasto e associazione tipografica DOM/CSS per WCAG 1.4.3."
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--simulation-dir", type=Path, default=DEFAULT_SIMULATION_DIR)
    parser.add_argument("--simulation-manifest", type=Path, default=DEFAULT_SIMULATION_MANIFEST,
                        help="Manifesto Machado per verificare Stato_* prima dell'uso delle immagini")
    parser.add_argument("--text-metadata-dir", type=Path, default=DEFAULT_TEXT_METADATA_DIR,
                        help="Cartella dei JSON generati da acquisizione_screenshot_metadati.py")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--summary-csv", type=Path, default=DEFAULT_SUMMARY)
    parser.add_argument("--metadata-json", type=Path, default=DEFAULT_METADATA)
    parser.add_argument("--sep", default=None, help="Separatore CSV; default: rilevamento automatico")
    parser.add_argument("--limit", type=int, default=None, help="Elabora solo le prime N righe selezionate")
    parser.add_argument("--batch-size", type=int, default=5,
                        help="Numero di atenei per gruppo; report e checkpoint vengono aggiornati dopo ogni gruppo (default 5)")
    parser.add_argument("--resume", action="store_true",
                        help="Riprende dall'ultimo gruppo salvato in output-dir/_batch_state.json")
    parser.add_argument("--filter-ateneo", default=None,
                        help="Elabora solo gli atenei il cui Nome contiene questa stringa (case-insensitive)")
    parser.add_argument("--min-conf", type=float, default=0.40, help="Confidenza recognition minima [0-1]; default 0.40 per recuperare trascrizioni deboli verificabili via DOM")
    parser.add_argument("--min-detector-conf", type=float, default=0.32,
                        help="Confidenza minima per box rilevati ma non trascritti [0-1]")
    parser.add_argument("--det-thresh", type=float, default=0.25,
                        help="Soglia pixel del detector PaddleOCR; valori inferiori aumentano la sensibilità")
    parser.add_argument("--det-box-thresh", type=float, default=0.45,
                        help="Soglia media del box detector; valori inferiori aumentano i candidati")
    parser.add_argument("--ocr-preprocess", choices=("off", "clahe", "dual", "multi"), default="dual",
                        help="off=originale; clahe=aggiunge CLAHE LAB; dual=aggiunge inversione; multi=aggiunge CLAHE per canale BGR")
    parser.add_argument("--clahe-clip-limit", type=float, default=2.5,
                        help="Clip limit CLAHE (default 2.5)")
    parser.add_argument("--clahe-grid-size", type=int, default=8,
                        help="Griglia CLAHE N x N (default 8)")
    parser.add_argument("--include-detection-only-boxes", dest="include_unrecognized_boxes", action="store_true",
                        help="Include i box dt_polys senza trascrizione: utili per revisione visiva, non per ancore testuali DOM")
    parser.add_argument("--no-unrecognized-boxes", dest="include_unrecognized_boxes", action="store_false",
                        help="Esclude i dt_polys non trascritti dal recognizer")
    parser.set_defaults(include_unrecognized_boxes=False)
    parser.add_argument("--ocr-tier", choices=("small", "medium"), default="small",
                        help="small = compromesso CPU; medium = priorità alla qualità")
    parser.add_argument("--lang", default="it", help="Lingua OCR PaddleOCR (default: it)")
    parser.add_argument("--device", choices=("cpu", "gpu"), default="cpu")
    parser.add_argument(
        "--no-mkldnn",
        dest="enable_mkldnn",
        action="store_false",
        help="Disattiva MKL-DNN per PaddleOCR (attivo per default, salvo PaddlePaddle >= 3.3)",
    )
    parser.set_defaults(enable_mkldnn=True)
    parser.add_argument("--cpu-threads", type=int, default=4)
    parser.add_argument("--rec-batch-size", type=int, default=2)
    parser.add_argument("--ocr-max-side", type=int, default=2400,
                        help="Lato massimo del singolo tassello OCR (default 2400 px)")
    parser.add_argument("--ocr-tile-height", type=int, default=3200,
                        help="Altezza dei tasselli OCR, senza ridurre l'intera homepage")
    parser.add_argument("--ocr-tile-overlap", type=int, default=200,
                        help="Sovrapposizione verticale tra tasselli per non perdere righe ai bordi")
    parser.add_argument("--ocr-engine", choices=("paddleocr",), default="paddleocr")
    parser.add_argument("--vertical-scan", "--vertical-strategy", dest="vertical_scan",
                        choices=("edges", "full", "off"), default="full",
                        help="Scansione aggiuntiva delle fasce laterali per testo ruotato 90/270")
    parser.add_argument("--save-ocr-review", action="store_true", default=True,
                        help="Salva i poligoni OCR sull'originale: blu=trascritti, magenta=non trascritti")
    parser.add_argument("--vertical-edge-ratio", type=float, default=0.18,
                        help="Frazione della larghezza analizzata su ciascun margine")
    parser.add_argument("--no-icon-filter", dest="icon_filter", action="store_false",
                        help="Disattiva il filtro post-OCR anti-icone (attivo per default)")
    parser.set_defaults(icon_filter=True)
    parser.add_argument("--icon-max-size", type=int, default=28,
                        help="Lato massimo in px per il filtro geometrico dei piccoli box quasi quadrati")
    parser.add_argument("--icon-max-area", type=float, default=450.0,
                        help="Area poligonale massima in px² per il filtro geometrico dei box quasi quadrati")
    parser.add_argument("--icon-aspect-min", type=float, default=0.65,
                        help="Limite inferiore w/h per considerare un box quasi quadrato")
    parser.add_argument("--icon-aspect-max", type=float, default=1.55,
                        help="Limite superiore w/h per considerare un box quasi quadrato")
    parser.add_argument("--icon-text-max-size", type=int, default=44,
                        help="Lato massimo entro cui token brevi ambigui sono considerati iconici")
    parser.add_argument("--icon-single-letter-min-size", type=int, default=16,
                        help="Dimensione minima per proteggere una singola maiuscola non ambigua")
    parser.add_argument("--show-filtered-icons-in-review", action="store_true", default=True,
                        help="Disegna in giallo tratteggiato le regioni escluse dal filtro anti-icone")
    parser.add_argument("--severe-threshold", type=float, default=3.0)
    parser.add_argument("--base-threshold", type=float, default=4.5)
    parser.add_argument("--alpha", type=int, default=105,
                        help="Opacità overlay 0-255 (default 105, circa 41%%)")
    parser.add_argument("--self-test", action="store_true", help="Esegue i test sintetici senza caricare PaddleOCR")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    # Validazione esplicita dei vincoli sui parametri per intercettare subito
    # configurazioni incoerenti prima di caricare il motore OCR.
    if args.limit is not None and args.limit < 1:
        parser.error("--limit deve essere >= 1")
    if args.batch_size < 1:
        parser.error("--batch-size deve essere >= 1")
    if not 0.0 <= args.min_conf <= 1.0:
        parser.error("--min-conf deve essere compreso tra 0 e 1")
    if not 0.0 <= args.min_detector_conf <= 1.0:
        parser.error("--min-detector-conf deve essere compreso tra 0 e 1")
    if not 0.0 < args.det_thresh <= 1.0 or not 0.0 < args.det_box_thresh <= 1.0:
        parser.error("--det-thresh e --det-box-thresh devono essere in (0, 1]")
    if args.clahe_clip_limit <= 0:
        parser.error("--clahe-clip-limit deve essere > 0")
    if not 2 <= args.clahe_grid_size <= 32:
        parser.error("--clahe-grid-size deve essere compreso tra 2 e 32")
    if args.cpu_threads < 1 or args.rec_batch_size < 1:
        parser.error("--cpu-threads e --rec-batch-size devono essere >= 1")
    if not 500 <= args.ocr_max_side <= 10000:
        parser.error("--ocr-max-side deve essere compreso tra 500 e 10000")
    if not 500 <= args.ocr_tile_height <= 10000:
        parser.error("--ocr-tile-height deve essere compreso tra 500 e 10000")
    if args.ocr_tile_overlap < 0 or args.ocr_tile_overlap >= args.ocr_tile_height // 2:
        parser.error("--ocr-tile-overlap deve essere >= 0 e inferiore a metà --ocr-tile-height")
    if not 0.05 <= args.vertical_edge_ratio <= 0.33:
        parser.error("--vertical-edge-ratio deve essere tra 0.05 e 0.33")
    if args.icon_max_size < 1 or args.icon_text_max_size < 1 or args.icon_single_letter_min_size < 1:
        parser.error("--icon-max-size, --icon-text-max-size e --icon-single-letter-min-size devono essere >= 1")
    if args.icon_max_area <= 0:
        parser.error("--icon-max-area deve essere > 0")
    if not 0 < args.icon_aspect_min < args.icon_aspect_max:
        parser.error("Le soglie --icon-aspect-min/max devono rispettare 0 < min < max")
    if not 0.0 <= args.severe_threshold < args.base_threshold:
        parser.error("Le soglie devono rispettare 0 <= severe < base")
    if not 0 <= args.alpha <= 255:
        parser.error("--alpha deve essere compreso tra 0 e 255")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Punto d'ingresso del modulo: gestisce self-test, checkpoint e batch incrementali."""
    args = parse_args(argv)
    configure_logging(args.verbose)

    if args.self_test:
        return 0 if run_self_test() else 1

    if args.ocr_tier == "medium" and args.device == "cpu":
        LOG.warning("PP-OCRv6 medium su CPU può richiedere più tempo; provare small per il batch completo.")

    try:
        frame = read_acquisition_report(args.report, args.sep)
        rows = build_rows(frame, args.limit, args.filter_ateneo)
    except (InputDataError, ValueError) as exc:
        LOG.error("%s", exc)
        return 1

    if not rows:
        LOG.error("Nessun ateneo corrisponde al report/filtro selezionato.")
        return 1

    try:
        simulation_status = read_simulation_manifest(args.simulation_manifest, args.sep)
    except InputDataError as exc:
        LOG.error("%s", exc)
        return 1
    args.simulation_manifest_used = simulation_status is not None

    signature = _batch_signature(args, rows)
    checkpoint_path = args.output_dir / "_batch_state.json"
    results: list[UniversityResult] = []
    started_dt = datetime.now(timezone.utc)

    if args.resume:
        try:
            results, saved_started = load_batch_checkpoint(checkpoint_path, signature)
        except InputDataError as exc:
            LOG.error("%s", exc)
            return 1
        if saved_started is not None:
            started_dt = saved_started
        LOG.info("Ripresa checkpoint: %d/%d atenei già completati.", len(results), len(rows))

    completed_keys = {(item.numero, item.file_name) for item in results}
    pending_rows = [
        row for row in rows
        if (row["Numero"], row["File"]) not in completed_keys
    ]

    if not pending_rows:
        LOG.info("Tutti gli atenei selezionati risultano già elaborati. Riscrivo il report cumulativo.")
        try:
            write_summary(results, args.summary_csv)
        except Exception as exc:
            LOG.exception("Errore scrittura report: %s", exc)
            return 2
        LOG.info("CSV sintetico: %s", args.summary_csv.resolve())
        LOG.info("Checkpoint:    %s", checkpoint_path.resolve())
        return 0

    try:
        ocr = PaddleOCRAdapter(
            tier=args.ocr_tier,
            language=args.lang,
            device=args.device,
            cpu_threads=args.cpu_threads,
            rec_batch_size=args.rec_batch_size,
            max_side=args.ocr_max_side,
            min_confidence=args.min_conf,
            det_thresh=args.det_thresh,
            det_box_thresh=args.det_box_thresh,
            enable_mkldnn=args.enable_mkldnn,
        )
    except OCRUnavailableError as exc:
        LOG.error("%s", exc)
        return 1

    started_perf = time.perf_counter()
    total_batches = math.ceil(len(pending_rows) / args.batch_size)
    LOG.info(
        "Avvio: %d atenei selezionati | %d già completati | %d rimanenti | gruppi da %d | OCR=%s | device=%s | vertical=%s | preprocess=%s",
        len(rows), len(results), len(pending_rows), args.batch_size,
        ocr.model, args.device, args.vertical_scan, args.ocr_preprocess,
    )

    for batch_index, start_index in enumerate(range(0, len(pending_rows), args.batch_size), start=1):
        batch_rows = pending_rows[start_index:start_index + args.batch_size]
        LOG.info("=" * 72)
        LOG.info(
            "GRUPPO %d/%d — %d atenei (completati in precedenza: %d)",
            batch_index, total_batches, len(batch_rows), len(results),
        )

        for row in batch_rows:
            LOG.info("[%s] %s", row["Numero"], row["Nome"])
            try:
                result = process_university(row, args, ocr, simulation_status)
            except Exception as exc:  # isolamento completo per singolo ateneo
                result = UniversityResult(
                    numero=row["Numero"],
                    nome=row["Nome"],
                    file_name=row["File"],
                    acquisition_status=row["Esito"],
                    status="UNIVERSITY_FAILED",
                    elapsed_seconds=0.0,
                )
                for condition in CONDITIONS:
                    result.measurable[condition] = 0
                    result.ambiguous[condition] = 0
                    result.grave[condition] = 0
                    result.base[condition] = 0
                    result.typography_unresolved[condition] = 0
                result.errors.append(f"Errore non gestito: {type(exc).__name__}: {exc}")
            results.append(result)
            LOG.info(
                "    %s | OCR=%d | gravi tricromia=%s | base tricromia=%s | %.1fs",
                result.status,
                result.ocr_region_count,
                result.grave.get("tricromia", 0),
                result.base.get("tricromia", 0),
                result.elapsed_seconds,
            )
            if result.errors:
                for error in result.errors:
                    LOG.error("    %s", error)
            if result.warnings and args.verbose:
                for warning in result.warnings:
                    LOG.warning("    %s", warning)

        # Ordina sempre secondo l'ordine del report di acquisizione, anche quando si
        # riprende da checkpoint, e aggiorna i file cumulativi dopo ogni gruppo.
        order = {(row["Numero"], row["File"]): i for i, row in enumerate(rows)}
        results.sort(key=lambda item: order.get((item.numero, item.file_name), len(order)))
        finished_dt = datetime.now(timezone.utc)
        batch_info = {
            "dimensione_gruppo": args.batch_size,
            "gruppi_elaborati_in_questa_esecuzione": batch_index,
            "gruppi_da_elaborare_in_questa_esecuzione": total_batches,
            "atenei_completati": len(results),
            "atenei_totali_selezionati": len(rows),
            "atenei_rimanenti": max(0, len(rows) - len(results)),
            "checkpoint": str(checkpoint_path),
        }
        try:
            write_summary(results, args.summary_csv)
            write_metadata(args.metadata_json, results, args, ocr, started_dt, finished_dt, batch_info)
            write_batch_checkpoint(
                checkpoint_path, signature, results, started_dt,
                args.batch_size, len(rows),
            )
        except Exception as exc:
            LOG.exception("Errore nel salvataggio incrementale del gruppo %d: %s", batch_index, exc)
            return 2

        LOG.info(
            "Gruppo %d salvato: %d/%d atenei. CSV aggiornato: %s",
            batch_index, len(results), len(rows), args.summary_csv.resolve(),
        )

    total_seconds = time.perf_counter() - started_perf
    success = sum(1 for item in results if item.status == "SUCCESS")
    failures = len(results) - success
    LOG.info("=" * 72)
    LOG.info(
        "Completato: %d/%d atenei con regioni misurabili; %d con esito diverso da SUCCESS",
        success, len(results), failures,
    )
    LOG.info("CSV sintetico: %s", args.summary_csv.resolve())
    LOG.info("Metadati:      %s", args.metadata_json.resolve())
    LOG.info("Diagnostiche:  %s", args.output_dir.resolve())
    LOG.info("Checkpoint:    %s", checkpoint_path.resolve())
    LOG.info("Tempo di questa esecuzione: %.1f secondi (%.1f minuti)", total_seconds, total_seconds / 60.0)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
