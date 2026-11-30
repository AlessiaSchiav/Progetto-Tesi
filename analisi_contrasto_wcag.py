#!/usr/bin/env python3
# -*- coding: utf-8 -*-


"""

Modulo 4 — Analisi raster del contrasto per WCAG 2.1 SC 1.4.3
================================================================
Versione 4.5 — polarità robusta, contrasto raster calibrato e batch incrementali

Input previsti (coerenti con i tre moduli esistenti):
  - report_download_screenshot.csv
  - screenshot_universita/<File>                         (visione normale)
  - simulazione_vista_daltonismo/protanopia/<File>
  - simulazione_vista_daltonismo/deuteranopia/<File>
  - simulazione_vista_daltonismo/tritanopia/<File>

Output:
  - analisi_contrasto_wcag/{normale,protanopia,deuteranopia,tritanopia}/<File>
  - report_contrasto.csv
  - report_contrasto.meta.json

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

Limite scientifico fondamentale:
  Un'analisi di soli screenshot non può certificare automaticamente WCAG 1.4.3.
  Non può ricavare con certezza font-size CSS, font-weight effettivo, natura del
  logotipo/decorazione, ordine dei livelli grafici o colore CSS di origine.
  I rapporti ottenuti sono quindi stime raster di screening, da validare su un
  campione annotato. Le due fasce <3.0 e 3.0–<4.5 sono classi operative richieste
  dal protocollo, non una classificazione WCAG definitiva per ogni testo. La classe
  usa la mediana dei rapporti locali; p10 e p90 restano indicatori di variabilità.
  Il testo
  grande ha soglia 3:1, mentre il testo normale ha soglia 4.5:1.

Dipendenze:
  pip install numpy pandas pillow opencv-python-headless paddleocr paddlepaddle

Esempi:
  python analisi_contrasto_wcag.py --self-test
  python analisi_contrasto_wcag.py --limit 3 --batch-size 5 --save-ocr-review --ocr-preprocess clahe
  python analisi_contrasto_wcag.py --batch-size 5 --ocr-preprocess dual --vertical-scan full --no-unrecognized-boxes --min-conf 0.45
  python analisi_contrasto_wcag.py --batch-size 5 --ocr-preprocess dual --vertical-scan full --no-unrecognized-boxes --min-conf 0.45 --resume
  python analisi_contrasto_wcag.py --limit 3 --save-ocr-review --ocr-preprocess dual
  python analisi_contrasto_wcag.py --limit 1 --ocr-preprocess dual --vertical-scan full --show-filtered-icons-in-review
  python analisi_contrasto_wcag.py --ocr-tier small --limit 3 --vertical-scan edges
  python analisi_contrasto_wcag.py

L'API utilizzata è quella di PaddleOCR 3.x (PaddleOCR.predict). Il modulo inizializza
un solo motore OCR per l'intera esecuzione. I risultati vengono salvati cumulativamente
a gruppi di dimensione configurabile (default 5), con checkpoint per la ripresa. Le homepage sono analizzate a tasselli sovrapposti
per mantenere leggibili i caratteri senza ridurre tutta la pagina al lato massimo.
"""

from __future__ import annotations

import argparse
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
# Percorsi predefiniti allineati agli output dei moduli precedenti della pipeline
# di tesi (acquisizione screenshot, simulazione CVD Machado et al., report e
# cartelle di diagnostica visiva e tabellare).
DEFAULT_REPORT = Path("report_download_screenshot.csv")
DEFAULT_INPUT_DIR = Path("screenshot_universita")
DEFAULT_SIMULATION_DIR = Path("simulazione_vista_daltonismo")
DEFAULT_SIMULATION_MANIFEST = Path("report_simulazione.csv")
DEFAULT_OUTPUT_DIR = Path("analisi_contrasto_wcag")
DEFAULT_SUMMARY = Path("report_contrasto.csv")
DEFAULT_METADATA = Path("report_contrasto.meta.json")

CSV_SEPARATOR = ";"
SEPARATOR_CANDIDATES = (";", ",", "\t")
REQUIRED_REPORT_COLUMNS = {"Nome", "File", "Esito"}

# Condizioni visive confrontate: visione cromatica di riferimento ("normale") e
# simulazioni delle tre principali forme di deficit della visione dei colori.
CONDITIONS = ("normale", "protanopia", "deuteranopia", "tritanopia")
SIMULATED_CONDITIONS = ("protanopia", "deuteranopia", "tritanopia")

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

# Avvertenza metodologica standard allegata ai risultati per ricordare che il
# solo livello pixel/OCR non può certificare le eccezioni previste da WCAG 2.1
# (come logotipi, marchi o elementi puramente decorativi).
LOGO_TEXT_NOTE = (
    "Possibili logotipi, marchi, testo decorativo o testo raster in immagini: "
    "l'OCR non determina autonomamente le esclusioni WCAG. Verificare manualmente."
)

# Sigle composte osservate empiricamente nella griglia UNIMI e protette dal filtro.
# I singoli glifi non sono protetti globalmente: in box piccoli/quadrati possono essere
# icone interpretate come lettere. Le lettere in vere regioni verticali restano protette
# dalla geometria del box rimappato, non da una whitelist di singoli caratteri.
DEFAULT_PROTECTED_LABELS = frozenset({
    "SU", "SM", "SF", "MC", "MV", "SPES", "SAA", "ST", "SPTM", "SMLC",
})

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
    NORMALE = "normale"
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


# -----------------------------------------------------------------------------
# Utility di serializzazione, versioni e file atomici
# -----------------------------------------------------------------------------
def package_version(name: str) -> str:
    """Restituisce la versione installata del pacchetto Python o un segnaposto esplicito."""
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "non_installato"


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
    ) -> None:
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise OCRUnavailableError(
                "PaddleOCR 3.x non è installato. Installare paddleocr e paddlepaddle "
                "nell'ambiente Python usato per la tesi."
            ) from exc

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
            "enable_mkldnn": True,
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
    protected_labels: Optional[set[str]] = None,
) -> tuple[list[OCRRegion], list[dict[str, Any]], dict[str, Any]]:
    """Filtra piccoli box iconici dopo OCR/deduplicazione, proteggendo sigle verticali.

    Ordine delle decisioni:
      1. Sono protette le regioni con bbox realmente allungato in verticale e le
         sigle composte note. La scansione ruotata, da sola, non è una protezione.
      2. Token brevissimi tipici delle icone (o/0/i/l/x, in/ig/fb/...) sono scartati
         solo se il loro box è quasi quadrato e non supera text_max_size.
      3. Le singole maiuscole in piccoli box quadrati non vengono considerate testo
         certo: restano soggette al filtro geometrico e alla revisione OCR gialla.

    Le regioni escluse non vengono cancellate: sono restituite con motivo e geometria.
    """
    protected = {str(item).upper() for item in (protected_labels or set(DEFAULT_PROTECTED_LABELS))}
    accepted: list[OCRRegion] = []
    rejected: list[dict[str, Any]] = []
    geometry_count = 0
    text_count = 0
    vertical_protected_count = 0
    label_protected_count = 0

    for region in regions:
        if not enabled:
            accepted.append(region)
            continue

        geometry = _region_geometry(region)
        token = _normalized_region_token(region.text)
        ratio = geometry["width_height_ratio"]
        near_square = aspect_min <= ratio <= aspect_max
        vertical = _has_vertical_evidence(region, geometry)
        known_label = bool(token and token in protected)

        max_side = geometry["max_side_px"]

        # Una regione realmente allungata in verticale viene protetta prima delle
        # regole anti-icone: è il caso importante delle scritte UNIMI ruotate.
        # La provenienza da full_ccw/full_cw, da sola, non basta più.
        if vertical:
            vertical_protected_count += 1
            accepted.append(region)
            continue

        # Le sigle composte (SU, SPTM, ...) sono protette ovunque. Le sigle di un
        # solo carattere vengono protette in base alla geometria, non al solo token.
        if known_label and len(token) >= 2:
            label_protected_count += 1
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

        # Una singola maiuscola viene protetta se il box ha una forma chiaramente
        # non quadrata (oppure dimensioni superiori alla fascia tipica delle icone).
        # Le maiuscole in piccoli box quadrati restano candidate ambigue e vengono
        # sottoposte alla regola geometrica, anziché entrare automaticamente nei conteggi.
        if (region.recognized and len(token) == 1 and token.isalpha()
                and token.isupper() and max_side >= single_letter_min_size
                and (not near_square or max_side > text_max_size)):
            accepted.append(region)
            label_protected_count += 1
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
        "regions_protected_known_labels": label_protected_count,
        "icon_max_size_px": int(max_size),
        "icon_max_polygon_area_px2": float(max_area),
        "icon_aspect_ratio_min": float(aspect_min),
        "icon_aspect_ratio_max": float(aspect_max),
        "icon_text_max_size_px": int(text_max_size),
        "icon_single_letter_min_size_px": int(single_letter_min_size),
        "icon_protected_labels": sorted(protected),
        "icon_filter_rule_note": (
            "Filtro applicato dopo la deduplicazione OCR. Priorità di conservazione: "
            "regioni con bbox h/w>1.35 e sigle composte esplicitamente protette. "
            "La sola provenienza da scansione ruotata non protegge un box quadrato. "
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

    La versione precedente decideva la polarità confrontando direttamente le
    percentuali di risposta degli operatori morfologici close/open. In alcune regioni
    testuali su fondi uniformi o leggermente sfumati questa euristica poteva invertire
    testo scuro e testo chiaro: il foreground finiva per essere stimato dal fondo e il
    rapporto risultava artificialmente basso.

    Qui la polarità viene prima stimata dalla coda della distribuzione di luminanza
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

    # Il foreground viene stimato sul 10% più scuro/più chiaro del nucleo rilevato.
    # È meno sensibile ai bordi anti-aliased del percentile sull'intero box e resta
    # più robusto del minimo assoluto, che potrebbe essere un singolo pixel anomalo.
    fg_pixels = luminance[core].astype(np.float64)
    foreground_estimate = float(np.percentile(fg_pixels, 10 if dark_polarity else 90))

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
        outline = OUTLINE_COLORS[classification]
        draw.polygon(points, fill=fill, outline=outline)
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


def write_region_details(
    path: Path,
    row: dict[str, str],
    ocr_stats: dict[str, Any],
    region_details: list[dict[str, Any]],
    errors: Optional[list[str]] = None,
    original_sha256: str = "",
    filtered_regions: Optional[list[dict[str, Any]]] = None,
) -> None:
    """Scrive i dettagli per singolo ateneo, evitando di tenere 61 pagine in RAM."""
    payload = {
        "Numero": row["Numero"],
        "Ateneo": row["Nome"],
        "File_Originale": row["File"],
        "SHA256_Originale": original_sha256,
        "statistiche_ocr": ocr_stats,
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
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Analizza una condizione su un'immagine già aperta (una sola decodifica PNG)."""
    outcomes: list[dict[str, Any]] = []
    counts = {"grave": 0, "base": 0, "conforme": 0, "non_misurabile": 0, "ambiguous": 0}
    for region in regions:
        estimate = estimate_local_contrast(image, region.polygon)
        classification = estimate.classification(severe_threshold, base_threshold)
        if estimate.status == "MEASURABLE":
            if classification == "grave":
                counts["grave"] += 1
            elif classification == "base":
                counts["base"] += 1
            else:
                counts["conforme"] += 1
        elif estimate.status == "AMBIGUOUS":
            counts["ambiguous"] += 1
        else:
            counts["non_misurabile"] += 1
        outcomes.append({
            "status": estimate.status,
            "classification": classification,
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
    if condition == "normale":
        return input_dir / file_name
    return simulation_dir / condition / file_name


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
    image_paths: dict[str, Path] = {"normale": original_path}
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
        )
        result.elapsed_seconds = round(time.perf_counter() - started, 3)
        return result

    region_details: list[dict[str, Any]] = []
    # Misura una condizione per volta: si tiene in RAM una sola immagine diagnostica.
    condition_counts: dict[str, dict[str, int]] = {}
    for condition in CONDITIONS:
        image_path = image_paths.get(condition)
        if image_path is None:
            condition_counts[condition] = {
                "grave": 0, "base": 0, "conforme": 0,
                "non_misurabile": len(regions), "ambiguous": 0,
            }
            continue

        try:
            # Si decodifica una sola volta l'immagine della condizione; la stessa
            # istanza serve per il calcolo e per il salvataggio della diagnostica.
            with load_rgb_image(image_path) as condition_image:
                outcomes, counts = analyze_condition(
                    condition_image, regions, args.severe_threshold, args.base_threshold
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
            condition_counts[condition] = {
                "grave": 0, "base": 0, "conforme": 0,
                "non_misurabile": len(regions), "ambiguous": 0,
            }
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
        result.measurable[condition] = int(counts["grave"] + counts["base"] + counts["conforme"])
        result.ambiguous[condition] = int(counts["ambiguous"] + counts["non_misurabile"])

    # Le statistiche OCR restano nei metadati insieme alle misure per regione.
    write_region_details(
        region_details_path, row, ocr_stats, region_details, result.errors, original_sha256,
        filtered_regions=filtered_icon_regions,
    )
    result.status = "SUCCESS" if any(result.measurable.values()) else "NO_MEASURABLE_REGIONS"
    result.warnings.append(f"Dettagli per regione salvati in: {region_details_path}")
    result.elapsed_seconds = round(time.perf_counter() - started, 3)
    return result


# -----------------------------------------------------------------------------
# Report sintetico e metadati
# -----------------------------------------------------------------------------
def summary_row(result: UniversityResult) -> dict[str, Any]:
    """Formatta una riga del CSV sintetico distinguendo dato mancante ("") da zero ("0")."""
    row: dict[str, Any] = {"Numero": result.numero, "Ateneo": result.nome}
    for category in ("Gravi", "Base"):
        source = result.grave if category == "Gravi" else result.base
        for condition in CONDITIONS:
            # Se il dato non è stato elaborato o non esistono regioni misurabili,
            # la cella resta vuota. Zero significa invece analisi valida e zero casi.
            has_valid_data = result.measurable.get(condition, 0) > 0
            row[f"{category}_{condition.capitalize()}"] = (
                source.get(condition, 0) if has_valid_data else ""
            )
    return row


def write_summary(results: list[UniversityResult], path: Path) -> None:
    """Scrive in modo atomico il CSV cumulativo con i conteggi per ateneo e condizione."""
    columns = [
        "Numero", "Ateneo",
        "Gravi_Normale", "Gravi_Protanopia", "Gravi_Deuteranopia", "Gravi_Tritanopia",
        "Base_Normale", "Base_Protanopia", "Base_Deuteranopia", "Base_Tritanopia",
    ]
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
        "versione_modulo": "4.5",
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
                "protected_labels": sorted(DEFAULT_PROTECTED_LABELS),
                "precedenza": "regioni con bbox verticale alto/stretto e sigle composte protette; la sola scansione ruotata non protegge box quadrati",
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
            "contrasto": ("stima raster su luminanza lineare sRGB; polarità stimata dalle code p10/p50/p90 "
                          "della luminanza nella regione OCR; foreground stimato sul nucleo dei tratti; "
                          "sfondo locale ricostruito con inpainting Telea; classificazione sulla mediana "
                          "dei rapporti locali; p10/p90 conservati come descrittori di variabilità"),
            "threshold_severe": args.severe_threshold,
            "threshold_base": args.base_threshold,
            "alpha_overlay": args.alpha,
            "dettagli_regione": "salvati in JSON separati per ateneo nella sottocartella _regioni_json, per contenere la RAM del batch",
            "integrita_input": "SHA256 dello screenshot confrontato con SHA256_Originale nel manifesto Machado, se disponibile",
            "nota_wcag": (
                "Le soglie sono classi operative di screening. Senza DOM/CSS non si determina "
                "in modo affidabile il testo grande; WCAG 1.4.3 richiede 4.5:1 per testo normale "
                "e 3:1 per testo grande. Logotipi e testo decorativo richiedono revisione."
            ),
        },
        "input": {
            "report_acquisizione": str(args.report),
            "cartella_originali": str(args.input_dir),
            "cartella_simulazioni": str(args.simulation_dir),
            "manifesto_simulazioni": str(args.simulation_manifest),
            "verifica_manifesto_simulazioni": args.simulation_manifest_used,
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
            "paddlepaddle": package_version("paddlepaddle"),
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
        "report", "input_dir", "simulation_dir", "simulation_manifest", "sep",
        "min_conf", "min_detector_conf", "det_thresh", "det_box_thresh",
        "ocr_preprocess", "clahe_clip_limit", "clahe_grid_size",
        "ocr_tier", "lang", "device", "cpu_threads", "rec_batch_size",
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
        "versione_modulo": "4.5",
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

    # Filtro anti-icone: protegge le sigle UNIMI e le geometrie verticali,
    # ma rimuove token comuni delle icone e piccoli box geometricamente iconici.
    def _rect(x0: int, y0: int, width: int, height: int) -> list[list[float]]:
        return [
            [x0, y0], [x0 + width, y0],
            [x0 + width, y0 + height], [x0, y0 + height],
        ]

    icon_filter_inputs = [
        OCRRegion(0, "G", 0.81, _rect(10, 10, 18, 18), source="normal"),
        OCRRegion(0, "SU", 0.84, _rect(40, 10, 21, 20), source="normal"),
        OCRRegion(0, "SPTM", 0.78, _rect(70, 10, 25, 22), source="normal"),
        OCRRegion(0, "S", 0.89, _rect(110, 10, 18, 18), source="normal_ccw"),
        OCRRegion(0, "O", 0.93, _rect(150, 10, 18, 18), source="normal"),
        OCRRegion(0, "in", 0.91, _rect(180, 10, 22, 21), source="normal"),
        OCRRegion(0, "F", 0.91, _rect(210, 10, 22, 22), source="normal"),
        OCRRegion(0, "A", 0.87, _rect(240, 10, 19, 20), source="normal"),
        OCRRegion(0, "[non_riconosciuto]", 0.82, _rect(270, 10, 16, 16), recognized=False),
        OCRRegion(0, "Titolo", 0.90, _rect(310, 10, 90, 24), source="normal"),
    ]
    icon_kept, icon_rejected, icon_stats = filter_icon_regions(icon_filter_inputs)
    kept_texts = {region.text for region in icon_kept}
    rejected_texts = {item["text"] for item in icon_rejected}
    if not {"SU", "SPTM", "Titolo"}.issubset(kept_texts):
        LOG.error("Self-test anti-icone: sigle protette o testo normale rimossi: %s", kept_texts)
        ok = False
    if not {"G", "S", "O", "in", "F", "A", "[non_riconosciuto]"}.issubset(rejected_texts):
        LOG.error("Self-test anti-icone: piccoli token/box iconici non filtrati: %s", rejected_texts)
        ok = False
    if icon_stats["regions_filtered_as_icon_text"] != 3 or icon_stats["regions_filtered_as_icons_geometry"] != 4:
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

    LOG.info("Self-test %s", "SUPERATO" if ok else "FALLITO")
    return ok


# -----------------------------------------------------------------------------
# Argparse e main
# -----------------------------------------------------------------------------
def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Analizza e valida i parametri da riga di comando per l'analisi batch."""
    parser = argparse.ArgumentParser(
        description="Analisi raster del contrasto WCAG 1.4.3 sulle homepage universitarie."
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--simulation-dir", type=Path, default=DEFAULT_SIMULATION_DIR)
    parser.add_argument("--simulation-manifest", type=Path, default=DEFAULT_SIMULATION_MANIFEST,
                        help="Manifesto Machado per verificare Stato_* prima dell'uso delle immagini")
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
    parser.add_argument("--min-conf", type=float, default=0.45, help="Confidenza recognition minima [0-1]")
    parser.add_argument("--min-detector-conf", type=float, default=0.35,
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
    parser.add_argument("--no-unrecognized-boxes", dest="include_unrecognized_boxes", action="store_false",
                        help="Esclude i dt_polys non trascritti dal recognizer (riduce candidati/falsi positivi)")
    parser.set_defaults(include_unrecognized_boxes=False)
    parser.add_argument("--ocr-tier", choices=("small", "medium"), default="small",
                        help="small = compromesso CPU; medium = priorità alla qualità")
    parser.add_argument("--lang", default="it", help="Lingua OCR PaddleOCR (default: it)")
    parser.add_argument("--device", choices=("cpu", "gpu"), default="cpu")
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
                result.errors.append(f"Errore non gestito: {type(exc).__name__}: {exc}")
            results.append(result)
            LOG.info(
                "    %s | OCR=%d | gravi normale=%s | base normale=%s | %.1fs",
                result.status,
                result.ocr_region_count,
                result.grave.get("normale", 0),
                result.base.get("normale", 0),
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