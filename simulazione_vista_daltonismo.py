#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Modulo 3: Motore di simulazione dei deficit visivi cromatici (Machado et al., 2009).

Applica agli screenshot PNG delle homepage la simulazione fisiologica di
protanopia, deuteranopia e tritanopia in spazio RGB lineare tramite backend
`daltonlens` (predefinito) o `numpy` (solo severity = 1.0). Elabora le immagini
a strisce orizzontali per contenere la RAM e genera le immagini simulate, il
manifesto CSV ('03_simulazione/report_simulazione.csv') e i metadati JSON della run.

Input:
  - 02_acquisizione/report_acquisizione_unificata.csv : report master del Modulo 2; vengono elaborati i
    record con `Esito == SUCCESS` il cui file PNG esiste nella cartella degli
    screenshot.
  - 02_acquisizione/screenshot_universita/<File> (configurato in `DEFAULT_INPUT_DIR`, o
    passato con `--input-dir`) : screenshot PNG originali a pagina intera.

Output generati:
  - <output-dir>/<deficit>/<File> (la cartella principale è `03_simulazione/simulazione_vista_daltonismo`,
    con sottocartelle `protanopia/`, `deuteranopia/`, `tritanopia/`) :
    screenshot PNG simulati con metadati di provenienza incorporati nel PNG.
  - 03_simulazione/report_simulazione.csv : manifesto CSV (separatore ';') con hash SHA-256
    dell'originale, dimensioni, stato per ciascun deficit, tempo, delta medio
    assoluto e percentuale di pixel modificati.
  - 03_simulazione/report_simulazione.meta.json : file JSON di metadati di run con parametri,
    conteggi e versioni delle librerie.

Istruzioni dipendenze e import:
  1. Installazione dipendenze:
       pip install numpy pandas pillow daltonlens
  2. Import principali e relativo ruolo:
       - argparse, hashlib, io, json, logging, math, os, platform, sys, time,
         dataclasses, datetime, enum, importlib.metadata, pathlib, typing :
         CLI, hash SHA-256, I/O sicuro, log, strutture dati e metadati.
       - numpy, numpy.typing.NDArray : calcolo vettoriale, LUT sRGB -> lineare,
         prodotti matriciali 3x3 e metriche di variazione pixel.
       - pandas : lettura del report di acquisizione e scrittura del CSV manifesto.
       - PIL (Image, ImageCms) e PIL.PngImagePlugin.PngInfo : lettura PNG,
         gestione canale alpha e conversione profilo ICC verso sRGB, salvataggio
         atomico con metadati testuali.
       - daltonlens.simulate (importato in `DaltonLensBackend`) : motore di
         simulazione Machado et al. (2009).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import math
import os
import platform
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from importlib import metadata
from pathlib import Path
from typing import Dict, List, Optional, Protocol, Sequence, Tuple

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from PIL import Image, ImageCms
from PIL.PngImagePlugin import PngInfo

# Disattiva il limite decompression-bomb di Pillow per elaborare screenshot
# molto alti (es. 1920x50.000 px) generati dalla pipeline stessa.
Image.MAX_IMAGE_PIXELS = None

LOG = logging.getLogger("simulation_engine")

# ============================================================================
# CONFIGURAZIONE DI DEFAULT E DEFINIZIONE DEI DEFICIT
# ============================================================================
DEFAULT_REPORT = Path("02_acquisizione/report_acquisizione_unificata.csv")
DEFAULT_INPUT_DIR = Path("02_acquisizione/screenshot_universita")
DEFAULT_OUTPUT_DIR = Path("03_simulazione/simulazione_vista_daltonismo")
DEFAULT_MANIFEST = Path("03_simulazione/report_simulazione.csv")
DEFAULT_SEVERITY = 1.0            # 1.0 = dicromazia completa
DEFAULT_CHUNK_PIXELS = 2_000_000  # pixel per striscia (limita la RAM di picco)
PNG_COMPRESS_LEVEL = 6
SELF_TEST_TOLERANCE = 2           # livelli a 8 bit ammessi tra backend (arrotondamenti)
OUTPUT_CSV_SEPARATOR = ";"        # coerente con gli step precedenti della pipeline
SEPARATOR_CANDIDATES = (";", ",", "\t")
REQUIRED_REPORT_COLUMNS = {"Nome", "File", "Esito"}
SUPPORTED_PIL_MODES = {"RGB", "RGBA", "L", "LA", "P", "PA", "1"}


# Enum con base `str`: il valore (es. "protanopia") è direttamente utilizzabile
# come nome di cartella, argomento CLI e suffisso di colonna nel manifesto,
# evitando tabelle di conversione parallele. L'ordine di dichiarazione definisce
# l'ordine di elaborazione e delle colonne.
class Deficiency(str, Enum):
    """Deficit della visione dei colori simulati (dicromazie)."""
    PROTANOPIA = "protanopia"      # assenza dei coni L (lunghe lunghezze d'onda)
    DEUTERANOPIA = "deuteranopia"  # assenza dei coni M (medie lunghezze d'onda)
    TRITANOPIA = "tritanopia"      # assenza dei coni S (corte lunghezze d'onda)


# ============================================================================
# LINEARIZZAZIONE sRGB (IEC 61966-2-1) E MATRICI DI MACHADO ET AL. (2009)
# ============================================================================
def _srgb_to_linear(encoded: NDArray[np.float64]) -> NDArray[np.float64]:
    """Decodifica sRGB in intensità RGB lineare (IEC 61966-2-1).

    La linearizzazione è necessaria prima del prodotto matriciale perché le
    matrici di Machado operano su risposte dei coni additive in spazio lineare,
    non sui valori sRGB codificati con curva gamma."""
    return np.where(encoded <= 0.04045,
                    encoded / 12.92,
                    ((encoded + 0.055) / 1.055) ** 2.4)


# LUT precalcolata per i 256 valori uint8 possibili: evita di ricalcolare
# potenze in virgola mobile su decine di milioni di pixel.
SRGB_TO_LINEAR_LUT: NDArray[np.float64] = _srgb_to_linear(
    np.arange(256, dtype=np.float64) / 255.0
)


def linear_to_srgb_u8(linear: NDArray[np.float64]) -> NDArray[np.uint8]:
    """
    Codifica RGB lineare -> sRGB uint8 con clipping in [0,1].

    Satura i valori fuori gamut prima dell'elevazione a potenza frazionaria e
    arrotonda al livello intero più vicino (`np.rint`) per evitare bias sistematici.
    """
    clipped = np.clip(linear, 0.0, 1.0)
    encoded = np.where(clipped <= 0.0031308,
                       12.92 * clipped,
                       1.055 * np.power(clipped, 1.0 / 2.4) - 0.055)
    return np.rint(encoded * 255.0).astype(np.uint8)


# Matrici 3x3 tabulate da Machado, Oliveira & Fernandes (2009) per dicromazia
# (severity = 1.0), definite su primari sRGB con punto di bianco D65.
# Ogni riga somma a ~1.0, garantendo che i toni di grigio restino invariati.
MACHADO_2009_SEVERITY_1: Dict[Deficiency, NDArray[np.float64]] = {
    Deficiency.PROTANOPIA: np.array([
        [0.152286, 1.052583, -0.204868],
        [0.114503, 0.786281, 0.099216],
        [-0.003882, -0.048116, 1.051998],
    ], dtype=np.float64),
    Deficiency.DEUTERANOPIA: np.array([
        [0.367322, 0.860646, -0.227968],
        [0.280085, 0.672501, 0.047413],
        [-0.011820, 0.042940, 0.968881],
    ], dtype=np.float64),
    Deficiency.TRITANOPIA: np.array([
        [1.255528, -0.076749, -0.178779],
        [-0.078411, 0.930809, 0.147602],
        [0.004733, 0.691367, 0.303900],
    ], dtype=np.float64),
}


# ============================================================================
# BACKEND DI SIMULAZIONE (DALTONLENS E RIFERIMENTO NUMPY)
# ============================================================================
class BackendUnavailableError(RuntimeError):
    """Il backend richiesto non è utilizzabile (libreria assente o API diversa)."""

class CVDBackend(Protocol):
    """Interfaccia comune: trasformazione puntuale RGB uint8 -> RGB uint8."""

    name: str

    def simulate(self, rgb: NDArray[np.uint8], deficiency: Deficiency,
                 severity: float) -> NDArray[np.uint8]:
        """Applica la simulazione CVD a un array (H, W, 3) uint8 sRGB."""
        ...


class DaltonLensBackend:
    """Backend principale basato su `daltonlens.simulate.Simulator_Machado2009`.

    L'import è eseguito nel costruttore così da permettere l'uso del backend
    NumPy anche in ambienti in cui `daltonlens` non è installato.
    """

    name = "daltonlens"

    def __init__(self) -> None:
        try:
            from daltonlens import simulate  # import tardivo: dipendenza opzionale
        except ImportError as exc:
            raise BackendUnavailableError(
                "Libreria 'daltonlens' non installata: eseguire 'pip install daltonlens' "
                "oppure usare --backend numpy (solo severity = 1.0)."
            ) from exc
        try:
            self._simulator = simulate.Simulator_Machado2009()
            self._deficiency = {
                Deficiency.PROTANOPIA: simulate.Deficiency.PROTAN,
                Deficiency.DEUTERANOPIA: simulate.Deficiency.DEUTAN,
                Deficiency.TRITANOPIA: simulate.Deficiency.TRITAN,
            }
        except AttributeError as exc:
            raise BackendUnavailableError(
                "API di 'daltonlens' diversa da quella attesa "
                "(Simulator_Machado2009 / Deficiency.PROTAN|DEUTAN|TRITAN): "
                "verificare la versione installata."
            ) from exc

    def simulate(self, rgb: NDArray[np.uint8], deficiency: Deficiency,
                 severity: float) -> NDArray[np.uint8]:
        return self._simulator.simulate_cvd(rgb, self._deficiency[deficiency],
                                            severity=severity)


class NumpyMachadoBackend:
    """Implementazione esplicita con NumPy (solo severity = 1.0).

    Passi: (1) decodifica sRGB -> RGB lineare tramite LUT (IEC 61966-2-1);
    (2) prodotto matriciale 3x3 di Machado et al. (2009) in float64;
    (3) clipping in [0, 1]; (4) codifica lineare -> sRGB e arrotondamento a uint8.
    Usato come riferimento indipendente per il controllo incrociato.
    """

    name = "numpy"

    def simulate(self, rgb: NDArray[np.uint8], deficiency: Deficiency,
                 severity: float) -> NDArray[np.uint8]:
        if not math.isclose(severity, 1.0, abs_tol=1e-9):
            raise ValueError(
                "Il backend NumPy supporta solo severity = 1.0 (matrici tabulate "
                "di dicromazia); per severità intermedie usare --backend daltonlens."
            )
        height, width, _ = rgb.shape
        linear = SRGB_TO_LINEAR_LUT[rgb]                       # (H, W, 3) float64
        matrix = MACHADO_2009_SEVERITY_1[deficiency]
        transformed = linear.reshape(-1, 3) @ matrix.T         # v' = M v, per riga
        return linear_to_srgb_u8(transformed.reshape(height, width, 3))


def build_backend(name: str) -> CVDBackend:
    """Istanzia il backend richiesto (nessun fallback silenzioso: riproducibilità).

    Un fallback automatico (es. da daltonlens a numpy) produrrebbe set di
    immagini non omogenei tra esecuzioni; si preferisce fallire in modo esplicito.
    """
    if name == "daltonlens":
        return DaltonLensBackend()
    if name == "numpy":
        return NumpyMachadoBackend()
    raise ValueError(f"Backend sconosciuto: {name}")


def package_version(distribution: str) -> str:
    """Versione di un pacchetto installato ('n/d' se non rilevabile).

    Serve alla riproducibilità: la versione di `daltonlens` finisce nei metadati
    JSON e nel log di avvio.
    """
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return "n/d"


# ============================================================================
# STRUTTURE DATI E LETTURA DEL REPORT DI ACQUISIZIONE
# ============================================================================
@dataclass
class SimulationConfig:
    """Parametri di esecuzione (tutti registrati nel file di metadati).

    Raccogliere la configurazione in un unico oggetto evita variabili globali
    modificabili e consente di passarla in modo esplicito alle funzioni.
    """
    report_path: Path
    input_dir: Path
    output_dir: Path
    manifest_path: Path
    separator: Optional[str]
    severity: float
    backend_name: str
    deficiencies: Tuple[Deficiency, ...]
    skip_existing: bool
    chunk_pixels: int


@dataclass
class ReportRecord:
    """Riga del report di acquisizione, con stato di idoneità all'elaborazione."""
    numero: str
    nome: str
    file: str
    esito: str
    input_status: str  # OK | REPORT_NOT_SUCCESS | FILE_MISSING


@dataclass
class LoadedImage:
    """Immagine decodificata in RGB uint8 sRGB.

    `warnings` raccoglie le deviazioni dal caso nominale (alpha non opaco,
    profilo ICC convertito) e confluisce nella colonna `Avvisi` del manifesto.
    """
    rgb: NDArray[np.uint8]
    size: Tuple[int, int]  # (larghezza, altezza)
    original_mode: str
    warnings: List[str] = field(default_factory=list)


@dataclass
class DeficiencyResult:
    """Esito della simulazione di un singolo deficit su una singola immagine."""
    status: str = "SKIPPED"
    seconds: Optional[float] = None
    mean_abs_delta: Optional[float] = None    # differenza media assoluta (livelli 0-255)
    changed_pixels_pct: Optional[float] = None
    error: str = ""


@dataclass
class ImageResult:
    """Riga del manifesto: una immagine, tutti i deficit."""
    record: ReportRecord
    sha256: str = ""
    size: str = ""
    original_mode: str = ""
    load_seconds: Optional[float] = None
    warnings: List[str] = field(default_factory=list)
    results: Dict[Deficiency, DeficiencyResult] = field(default_factory=dict)


# ============================================================================
# LETTURA DEL REPORT DI ACQUISIZIONE E SELEZIONE DEI RECORD IDONEI
# ============================================================================
def read_report(path: Path, separator: Optional[str] = None) -> pd.DataFrame:
    """Legge il report di acquisizione.

    Se `separator` non è indicato, prova in sequenza ';', ',' e tabulazione e
    accetta il primo che produce le colonne richieste (REQUIRED_REPORT_COLUMNS).
    Tutti i campi sono letti come stringa.
    """
    if not path.exists():
        raise FileNotFoundError(f"Report non trovato: {path.resolve()}")

    candidates: Sequence[str] = (separator,) if separator else SEPARATOR_CANDIDATES
    last_error: Optional[Exception] = None
    for candidate in candidates:
        try:
            frame = pd.read_csv(path, sep=candidate, dtype=str, encoding="utf-8-sig",
                                keep_default_na=False)
        except (pd.errors.ParserError, UnicodeDecodeError, pd.errors.EmptyDataError) as exc:
            last_error = exc
            continue
        frame.columns = [str(column).strip() for column in frame.columns]
        if REQUIRED_REPORT_COLUMNS.issubset(frame.columns):
            LOG.info("Report letto con separatore %r: %d righe", candidate, len(frame))
            return frame
    raise ValueError(
        f"Impossibile interpretare {path.name}: colonne richieste "
        f"{sorted(REQUIRED_REPORT_COLUMNS)} non trovate con i separatori provati "
        f"{list(candidates)} ({last_error})"
    )


def build_records(frame: pd.DataFrame, input_dir: Path) -> List[ReportRecord]:
    """Classifica ogni riga del report: elaborabile solo se Esito == SUCCESS e se il
    PNG esiste davvero in `input_dir`.

    Il doppio controllo (esito dichiarato + esistenza fisica del file) protegge
    da report e cartella disallineati. Si conserva `Path(...).name` per usare
    solo il nome del file ed escludere percorsi relativi o di altre directory
    (che altrimenti permetterebbero di uscire da `input_dir`). Le righe non
    elaborabili restano nel manifesto con il relativo `Stato_Input`: nessun
    ateneo scompare silenziosamente dalla tracciabilità.
    """
    records: List[ReportRecord] = []
    for position, row in frame.iterrows():
        numero = str(row.get("Numero", position + 1)).strip()
        nome = str(row["Nome"]).strip()
        file_name = Path(str(row["File"]).strip()).name  # solo il nome: niente path relativi
        esito = str(row["Esito"]).strip().upper()
        if esito != "SUCCESS":
            status = "REPORT_NOT_SUCCESS"
        elif not file_name or not (input_dir / file_name).is_file():
            status = "FILE_MISSING"
        else:
            status = "OK"
        records.append(ReportRecord(numero, nome, file_name, esito, status))
    return records


# ============================================================================
# CARICAMENTO IMMAGINI, GESTIONE ALPHA E NORMALIZZAZIONE sRGB
# ============================================================================
class UnsupportedImageError(ValueError):
    """Modalità o contenuto dell'immagine non gestito in modo esplicito."""


def _composite_on_white(rgba: Image.Image) -> Image.Image:
    """Compone un'immagine RGBA su sfondo bianco opaco (tela predefinita di una
    pagina web) e restituisce un'immagine RGB.
    """
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(background, rgba).convert("RGB")


def _ensure_srgb(rgb_image: Image.Image, icc_profile: Optional[bytes],
                 warnings: List[str]) -> Image.Image:
    """Se l'immagine incorpora un profilo ICC diverso da sRGB lo converte in sRGB
    (intento percettivo). Senza profilo si assume sRGB (caso degli screenshot
    di Chromium).
    """
    if not icc_profile:
        return rgb_image
    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
        description = (ImageCms.getProfileDescription(source) or "").strip()
        if "srgb" in description.lower():
            return rgb_image
        target = ImageCms.createProfile("sRGB")
        converted = ImageCms.profileToProfile(rgb_image, source, target, outputMode="RGB")
        warnings.append(f"Profilo ICC '{description}' convertito in sRGB")
        return converted if converted is not None else rgb_image
    except (ImageCms.PyCMSError, OSError, ValueError) as exc:
        warnings.append(f"Profilo ICC non convertibile ({exc}): assunto sRGB")
        return rgb_image


def load_srgb_uint8(path: Path) -> LoadedImage:
    """Decodifica un PNG in un array (H, W, 3) uint8, sRGB, C-contiguo.

    Gestione esplicita dei canali:
      * RGB: nessuna conversione.
      * Con alpha (RGBA, LA, PA, palette con trasparenza): se l'alpha è sempre 255
        viene scartato senza effetti; altrimenti l'immagine è composta su bianco
        (con avviso).
      * Scala di grigi, palette, 1 bit: espansione esatta a RGB.
      * Altre modalità (16 bit, CMYK, float...): rifiutate (nessuna scorciatoia).
    """
    warnings: List[str] = []
    with Image.open(path) as image:
        image.load()
        mode = image.mode
        if mode not in SUPPORTED_PIL_MODES:
            raise UnsupportedImageError(f"Modalità Pillow non supportata: {mode}")
        icc_profile = image.info.get("icc_profile")

        has_alpha = ("A" in image.getbands()) or ("transparency" in image.info)
        if has_alpha:
            rgba = image.convert("RGBA")
            alpha_min = rgba.getchannel("A").getextrema()[0]
            if alpha_min < 255:
                warnings.append(f"Canale alpha non opaco (min={alpha_min}): "
                                "composto su sfondo bianco")
                rgb_image = _composite_on_white(rgba)
            else:
                rgb_image = rgba.convert("RGB")  # alpha ovunque opaco: scarto esatto
        else:
            rgb_image = image.convert("RGB")
        original_mode = mode

    rgb_image = _ensure_srgb(rgb_image, icc_profile, warnings)
    array = np.ascontiguousarray(np.asarray(rgb_image, dtype=np.uint8))
    if array.ndim != 3 or array.shape[2] != 3:
        raise UnsupportedImageError(f"Forma array inattesa: {array.shape}")
    height, width = array.shape[:2]
    return LoadedImage(rgb=array, size=(width, height), original_mode=original_mode,
                       warnings=warnings)


# ============================================================================
# SIMULAZIONE PER STRISCE ORIZZONTALI E METRICHE DI IMPATTO VISIVO
# ============================================================================
def simulate_chunked(rgb: NDArray[np.uint8], backend: CVDBackend,
                     deficiency: Deficiency, severity: float,
                     chunk_pixels: int) -> Tuple[NDArray[np.uint8], float, float]:
    """
    Applica la simulazione per strisce orizzontali e calcola i delta sui pixel.
   
    Essendo una trasformazione puntuale (pixel-wise), l'elaborazione a strisce
    produce lo stesso identico risultato dell'immagine intera ma evita picchi di
    RAM quando si convertono strisce in float64. Le differenze sono accumulate
    in int16/int64 per evitare overflow sui conteggi.
    """
    height, width, _ = rgb.shape
    output = np.empty_like(rgb)
    rows_per_chunk = max(1, chunk_pixels // max(1, width))
    abs_sum = 0
    changed_pixels = 0

    for y0 in range(0, height, rows_per_chunk):
        y1 = min(height, y0 + rows_per_chunk)
        source = rgb[y0:y1]
        result = np.asarray(backend.simulate(source.copy(), deficiency, severity))
        if result.shape != source.shape or result.dtype != np.uint8:
            raise RuntimeError(
                f"Output del backend non valido: shape={result.shape}, dtype={result.dtype} "
                f"(attesi {source.shape}, uint8)"
            )
        output[y0:y1] = result
        difference = np.abs(result.astype(np.int16) - source.astype(np.int16))
        abs_sum += int(difference.sum(dtype=np.int64))
        changed_pixels += int(np.count_nonzero(difference.any(axis=2)))

    mean_abs_delta = abs_sum / float(height * width * 3)
    changed_pct = 100.0 * changed_pixels / float(height * width)
    return output, mean_abs_delta, changed_pct


# ============================================================================
# SALVATAGGIO ATOMICO PNG, VERIFICA INTEGRITÀ E HASH SHA-256
# ============================================================================
def save_png_atomic(rgb: NDArray[np.uint8], path: Path, deficiency: Deficiency,
                    severity: float, backend_name: str) -> None:
    """Salva un PNG RGB scrivendo prima su file temporaneo e poi rinominando
    (nessun file parziale in caso di interruzione). Inserisce metadati di
    provenienza nei chunk testuali del PNG.

    `os.replace` è atomico sullo stesso filesystem (il temporaneo è nella stessa
    cartella di destinazione, proprio per questo). Il formato è passato in modo
    esplicito (`format="PNG"`) perché l'estensione ".tmp" non permette a Pillow
    di dedurlo. Il PNG è lossless: il valore di ogni pixel dell'immagine simulata
    è esattamente quello calcolato. Il blocco `finally` elimina il
    temporaneo anche in caso di errore.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    info = PngInfo()
    info.add_text("CVD_Model", "Machado, Oliveira & Fernandes (2009)")
    info.add_text("CVD_Deficiency", deficiency.value)
    info.add_text("CVD_Severity", f"{severity:.3f}")
    info.add_text("CVD_Backend", backend_name)
    try:
        Image.fromarray(rgb).save(temporary, format="PNG",
                                  compress_level=PNG_COMPRESS_LEVEL, pnginfo=info)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


def verify_saved_png(path: Path, expected_size: Tuple[int, int]) -> None:
    """Rilegge l'intestazione del PNG salvato e verifica dimensioni e modalità."""
    with Image.open(path) as image:
        if image.size != expected_size or image.mode != "RGB":
            raise RuntimeError(
                f"Verifica fallita su {path.name}: size={image.size}, mode={image.mode} "
                f"(attesi {expected_size}, RGB)"
            )


def sha256_of_file(path: Path) -> str:
    """SHA-256 dello screenshot originale (tracciabilità e riproducibilità).

    Lettura a blocchi da 1 MiB: l'hash è calcolato senza caricare in memoria
    l'intero file. Permette di dimostrare quale esatto screenshot ha prodotto
    ogni versione simulata e di accorgersi se l'acquisizione è stata rieseguita
    (il PNG cambierebbe anche per piccole variazioni dei contenuti dinamici).
    """
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ============================================================================
# ELABORAZIONE DI UN SINGOLO RECORD SUI DEFICIT RICHIESTI
# ============================================================================
def process_record(record: ReportRecord, config: SimulationConfig,
                   backend: CVDBackend) -> ImageResult:
    """Carica lo screenshot e simula ciascun deficit richiesto. Un errore su un
    deficit non interrompe gli altri; un errore di caricamento segna FAILED tutti.

    Ragionamento: l'immagine è decodificata UNA volta e riutilizzata per tutti i
    deficit (il costo dominante è decodifica + linearizzazione, non il prodotto
    matriciale); `del simulated` libera la striscia prima del deficit successivo.
    L'`except Exception` è intenzionale: in un batch di decine di siti nessun
    file corrotto deve fermare l'elaborazione, ma ogni errore è registrato nel
    manifesto. Nota: l'hash e il caricamento leggono il file in due passate;
    se il PNG cambiasse tra le due letture, l'hash non corrisponderebbe
    all'immagine elaborata (scenario improbabile in un'esecuzione sequenziale).
    Con `--skip-existing` l'output esistente è solo verificato per dimensioni:
    le metriche (delta medio, pixel alterati) restano `None`.
    """
    result = ImageResult(record=record)
    source_path = config.input_dir / record.file

    # 1) Hash e caricamento
    t_load = time.perf_counter()
    try:
        result.sha256 = sha256_of_file(source_path)
        loaded = load_srgb_uint8(source_path)
    except Exception as exc:  # noqa: BLE001 - nessun errore deve fermare la pipeline
        message = f"Caricamento fallito: {type(exc).__name__}: {exc}"
        LOG.error("    %s", message)
        for deficiency in config.deficiencies:
            result.results[deficiency] = DeficiencyResult(status="FAILED", error=message)
        return result
    result.load_seconds = time.perf_counter() - t_load
    result.size = f"{loaded.size[0]}x{loaded.size[1]}"
    result.original_mode = loaded.original_mode
    result.warnings.extend(loaded.warnings)
    for warning in loaded.warnings:
        LOG.warning("    %s", warning)

    # 2) Simulazione per ciascun deficit
    for deficiency in config.deficiencies:
        outcome = DeficiencyResult()
        output_path = config.output_dir / deficiency.value / record.file
        t_start = time.perf_counter()
        try:
            if config.skip_existing and output_path.is_file():
                verify_saved_png(output_path, loaded.size)
                outcome.status = "SUCCESS"
                result.warnings.append(f"{deficiency.value}: output già presente, non rigenerato")
            else:
                simulated, mean_delta, changed_pct = simulate_chunked(
                    loaded.rgb, backend, deficiency, config.severity, config.chunk_pixels)
                save_png_atomic(simulated, output_path, deficiency, config.severity,
                                backend.name)
                verify_saved_png(output_path, loaded.size)
                outcome.status = "SUCCESS"
                outcome.mean_abs_delta = round(mean_delta, 4)
                outcome.changed_pixels_pct = round(changed_pct, 4)
                del simulated
        except Exception as exc:  # noqa: BLE001
            outcome.status = "FAILED"
            outcome.error = f"{type(exc).__name__}: {exc}"
            LOG.error("    %-13s FAILED - %s", deficiency.value, outcome.error)
        outcome.seconds = round(time.perf_counter() - t_start, 3)
        if outcome.status == "SUCCESS":
            LOG.info("    %-13s SUCCESS (%.2fs, delta medio %s, pixel alterati %s%%)",
                     deficiency.value, outcome.seconds,
                     outcome.mean_abs_delta, outcome.changed_pixels_pct)
        result.results[deficiency] = outcome
    return result


# ============================================================================
# SCRITTURA MANIFESTO CSV E METADATI JSON DI ESECUZIONE
# ============================================================================
def result_to_row(result: ImageResult, config: SimulationConfig) -> Dict[str, object]:
    """Appiattisce un ImageResult in una riga del manifesto CSV.

    Le colonne per deficit sono generate iterando su tutti i `Deficiency` (non
    solo su quelli richiesti): lo schema del CSV resta identico tra esecuzioni
    parziali e complete, facilitando il confronto e l'unione dei manifesti.
    I campi non applicabili sono stringhe vuote (non 0), per non confondere
    "non misurato" con "misurato e pari a zero".
    """
    record = result.record
    row: Dict[str, object] = {
        "Numero": record.numero,
        "Nome": record.nome,
        "File_Originale": record.file,
        "Esito_Acquisizione": record.esito,
        "Stato_Input": record.input_status,
        "SHA256_Originale": result.sha256,
        "Dimensioni_Originali": result.size,
        "Modalita_Originale": result.original_mode,
        "Tempo_Caricamento_s": "" if result.load_seconds is None else round(result.load_seconds, 3),
        "Backend": config.backend_name,
        "Severita": config.severity,
    }
    errors: List[str] = []
    for deficiency in Deficiency:
        outcome = result.results.get(deficiency)
        prefix = deficiency.value.capitalize()
        if outcome is None:  # deficit non richiesto o record non elaborato
            outcome = DeficiencyResult()
        row[f"Stato_{prefix}"] = outcome.status
        row[f"Tempo_{prefix}_s"] = "" if outcome.seconds is None else outcome.seconds
        row[f"DeltaMedio_{prefix}"] = "" if outcome.mean_abs_delta is None else outcome.mean_abs_delta
        row[f"PixelAlterati_{prefix}_pct"] = ("" if outcome.changed_pixels_pct is None
                                              else outcome.changed_pixels_pct)
        if outcome.error:
            errors.append(f"{deficiency.value}: {outcome.error}")
    row["Avvisi"] = " | ".join(result.warnings)
    row["Errori"] = " | ".join(errors)
    return row


def write_manifest(results: Sequence[ImageResult], config: SimulationConfig) -> pd.DataFrame:
    """Scrive il manifesto CSV (separatore ';', UTF-8 con BOM per Excel).

    Include una riga per ogni record del report di acquisizione, anche per gli
    atenei non elaborati (stato in `Stato_Input`): il manifesto è l'elenco
    completo del campione e non solo dei successi.
    """
    frame = pd.DataFrame([result_to_row(result, config) for result in results])
    config.manifest_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(config.manifest_path, sep=OUTPUT_CSV_SEPARATOR, index=False,
                 encoding="utf-8-sig")
    return frame


def write_run_metadata(config: SimulationConfig, backend: CVDBackend,
                       frame: pd.DataFrame, started: datetime, finished: datetime) -> Path:
    """Scrive un JSON con parametri, versioni software e conteggi del run.

    Il file affianca il manifesto (stesso nome, suffisso `.meta.json`) e
    registra ciò che serve per replicare l'esperimento: modello, backend,
    severità, deficit, percorsi, finestra temporale, conteggi e versioni di
    Python, NumPy, pandas, Pillow e daltonlens. `ensure_ascii=False` mantiene
    leggibili i caratteri accentati. Non registra la versione di Chromium né
    l'hash degli screenshot (quest'ultimo è nel manifesto CSV).
    """
    path = config.manifest_path.with_suffix(".meta.json")
    counts = {
        deficiency.value: {
            "SUCCESS": int((frame[f"Stato_{deficiency.value.capitalize()}"] == "SUCCESS").sum()),
            "FAILED": int((frame[f"Stato_{deficiency.value.capitalize()}"] == "FAILED").sum()),
        }
        for deficiency in config.deficiencies
    }
    payload = {
        "modello": "Machado, Oliveira & Fernandes (2009)",
        "backend": backend.name,
        "severita": config.severity,
        "deficit": [d.value for d in config.deficiencies],
        "report_input": str(config.report_path),
        "cartella_input": str(config.input_dir),
        "cartella_output": str(config.output_dir),
        "avvio": started.isoformat(timespec="seconds"),
        "fine": finished.isoformat(timespec="seconds"),
        "record_nel_report": int(len(frame)),
        "record_elaborabili": int((frame["Stato_Input"] == "OK").sum()),
        "esiti": counts,
        "versioni": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
            "pillow": Image.__version__,
            "daltonlens": package_version("daltonlens"),
        },
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


# ============================================================================
# SELF-TEST SINTETICO (INVARIANTE ACROMATICO E CONFRONTO CON NUMPY)
# ============================================================================
def run_self_test(backend: CVDBackend, severity: float,
                  tolerance: int = SELF_TEST_TOLERANCE) -> bool:
    """Verifica sintetica del backend, senza accesso ai file del dataset.

    Controlli per ciascun deficit:
      (a) asse acromatico: la rampa di grigi 0..255 resta invariata (+-1 livello);
      (b) con severity = 1.0 e backend diverso da NumPy: massima differenza (in
          livelli a 8 bit) rispetto all'implementazione NumPy di riferimento su un
          cubo RGB 17x17x17 (4.913 colori); deve essere <= `tolerance`.

    Ragionamento: (a) è una proprietà teorica del modello (righe che sommano a
    1) e rivela errori grossolani di linearizzazione o di ordine dei canali;
    (b) rivela differenze numeriche tra implementazioni. Il campionamento a
    17 livelli per canale copre il gamut in modo uniforme, ma non è esaustivo
    (i colori possibili sono 16.777.216): la tolleranza vale sui punti
    campionati. Il test non utilizza i dati del dataset, quindi può essere
    eseguito prima di qualsiasi acquisizione. Per severità diverse da 1.0 non
    esiste un riferimento NumPy e resta solo il controllo (a).
    """
    LOG.info("Self-test del backend '%s' (severity=%.2f)", backend.name, severity)
    ramp = np.repeat(np.arange(256, dtype=np.uint8)[:, None, None], 3, axis=2)  # (256, 1, 3)
    grid = np.rint(np.linspace(0, 255, 17)).astype(np.uint8)
    r, g, b = np.meshgrid(grid, grid, grid, indexing="ij")
    cube = np.stack([r, g, b], axis=-1).reshape(-1, 1, 3)

    reference = NumpyMachadoBackend() if math.isclose(severity, 1.0, abs_tol=1e-9) else None
    all_ok = True
    for deficiency in Deficiency:
        out_ramp = np.asarray(backend.simulate(ramp.copy(), deficiency, severity))
        gray_dev = int(np.abs(out_ramp.astype(np.int16) - ramp.astype(np.int16)).max())
        ok_gray = gray_dev <= 1
        message = f"  {deficiency.value:<13} grigi: dev max {gray_dev} {'OK' if ok_gray else 'FAIL'}"

        ok_ref = True
        if reference is not None and backend.name != reference.name:
            out_cube = np.asarray(backend.simulate(cube.copy(), deficiency, severity))
            ref_cube = reference.simulate(cube.copy(), deficiency, severity)
            diff = np.abs(out_cube.astype(np.int16) - ref_cube.astype(np.int16))
            ok_ref = int(diff.max()) <= tolerance
            message += (f" | vs NumPy: dev max {int(diff.max())}, media {diff.mean():.3f} "
                        f"{'OK' if ok_ref else 'FAIL'}")
        (LOG.info if (ok_gray and ok_ref) else LOG.error)(message)
        all_ok = all_ok and ok_gray and ok_ref

    LOG.info("Self-test %s", "SUPERATO" if all_ok else "FALLITO")
    return all_ok


# ============================================================================
# PARSING ARGOMENTI CLI E MAIN
# ============================================================================
def configure_logging(verbose: bool, log_file: Optional[Path]) -> None:
    """Logging su terminale (e, opzionalmente, su file).

    `force=True` reimposta eventuali handler preesistenti, così la
    configurazione è deterministica anche se il modulo è importato da un altro
    script o da un notebook.
    """
    handlers: List[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s | %(levelname)-7s | %(message)s",
                        datefmt="%H:%M:%S", handlers=handlers, force=True)


# Interfaccia a riga di comando: ogni opzione ha un default coerente con le
# costanti del modulo (visibile con --help) e i valori fuori intervallo
# vengono rifiutati subito (severità in [0, 1], chunk >= 1). 
def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Modulo 3 - Simulazione CVD (Machado et al., 2009) sugli screenshot."
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT,
                        help="CSV di acquisizione (default: %(default)s)")
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR,
                        help="cartella degli screenshot (default: %(default)s)")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR,
                        help="cartella di output (default: %(default)s)")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST,
                        help="manifesto CSV (default: %(default)s)")
    parser.add_argument("--sep", default=None,
                        help="separatore del report; se omesso: rilevamento automatico")
    parser.add_argument("--severity", type=float, default=DEFAULT_SEVERITY,
                        help="severità in [0, 1]; 1.0 = dicromazia (default: %(default)s)")
    parser.add_argument("--backend", choices=("daltonlens", "numpy"), default="daltonlens",
                        help="backend di simulazione (default: %(default)s; 'numpy' solo severity=1.0)")
    parser.add_argument("--deficiencies", nargs="+", choices=[d.value for d in Deficiency],
                        default=[d.value for d in Deficiency], help="deficit da simulare")
    parser.add_argument("--skip-existing", action="store_true",
                        help="non rigenerare gli output già presenti")
    parser.add_argument("--chunk-pixels", type=int, default=DEFAULT_CHUNK_PIXELS,
                        help="pixel per striscia di elaborazione (default: %(default)s)")
    parser.add_argument("--self-test", action="store_true",
                        help="esegue solo la verifica sintetica del backend ed esce")
    parser.add_argument("--log-file", type=Path, default=None, help="file di log opzionale")
    parser.add_argument("--verbose", action="store_true", help="log di debug")
    args = parser.parse_args(argv)
    if not 0.0 <= args.severity <= 1.0:
        parser.error("--severity deve essere compreso tra 0.0 e 1.0")
    if args.chunk_pixels < 1:
        parser.error("--chunk-pixels deve essere >= 1")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Esegue la simulazione CVD sull'intero batch idoneo e salva manifesto/JSON.

    Codici di uscita: 0 = tutto riuscito; 1 = errore di configurazione/ambiente
    (backend mancante, report illeggibile, nessun record elaborabile, self-test
    fallito); 2 = batch completato con almeno un FAILED (utile in script di
    automazione per distinguere un fallimento parziale da uno totale).
    La modalità `--self-test` esce prima di leggere qualsiasi dato. Il
    manifesto è composto nell'ordine originale del report, comprese le righe
    non elaborate, e le metriche sono aggregate per deficit nel riepilogo
    finale.
    """
    args = parse_args(argv)
    configure_logging(args.verbose, args.log_file)

    config = SimulationConfig(
        report_path=args.report, input_dir=args.input_dir, output_dir=args.output_dir,
        manifest_path=args.manifest, separator=args.sep, severity=args.severity,
        backend_name=args.backend,
        deficiencies=tuple(Deficiency(value) for value in args.deficiencies),
        skip_existing=args.skip_existing, chunk_pixels=args.chunk_pixels,
    )

    try:
        backend = build_backend(config.backend_name)
    except BackendUnavailableError as exc:
        LOG.error("%s", exc)
        return 1
    LOG.info("Backend: %s | daltonlens %s | numpy %s | Pillow %s",
             backend.name, package_version("daltonlens"), np.__version__, Image.__version__)

    if args.self_test:
        try:
            return 0 if run_self_test(backend, config.severity) else 1
        except ValueError as exc:  # es. backend NumPy con severity != 1.0
            LOG.error("%s", exc)
            return 1

    if config.backend_name == "numpy" and not math.isclose(config.severity, 1.0, abs_tol=1e-9):
        LOG.error("Il backend NumPy supporta solo severity = 1.0")
        return 1

    # --- Selezione dei record ---------------------------------------------- #
    try:
        frame = read_report(config.report_path, config.separator)
    except (FileNotFoundError, ValueError) as exc:
        LOG.error("%s", exc)
        return 1
    records = build_records(frame, config.input_dir)
    eligible = [record for record in records if record.input_status == "OK"]
    skipped_report = sum(1 for r in records if r.input_status == "REPORT_NOT_SUCCESS")
    skipped_files = [r for r in records if r.input_status == "FILE_MISSING"]
    LOG.info("Record: %d nel report | %d elaborabili | %d non riusciti nel report | "
             "%d con file mancante", len(records), len(eligible), skipped_report,
             len(skipped_files))
    for record in skipped_files:
        LOG.warning("File mancante per %s (%s): %s", record.numero, record.nome, record.file)
    if not eligible:
        LOG.error("Nessun record elaborabile")
        return 1

    # --- Elaborazione --------------------------------------------------------- #
    started = datetime.now(timezone.utc)
    results_by_file: Dict[str, ImageResult] = {}
    for index, record in enumerate(eligible, start=1):
        LOG.info("[%d/%d] %s - %s", index, len(eligible), record.file, record.nome)
        results_by_file[record.file] = process_record(record, config, backend)

    # Manifesto: tutte le righe del report, nell'ordine originale
    all_results: List[ImageResult] = [
        results_by_file.get(record.file, ImageResult(record=record)) if record.input_status == "OK"
        else ImageResult(record=record)
        for record in records
    ]
    manifest = write_manifest(all_results, config)
    meta_path = write_run_metadata(config, backend, manifest, started, datetime.now(timezone.utc))

    # --- Riepilogo ------------------------------------------------------------ #
    LOG.info("=" * 70)
    total_failed = 0
    for deficiency in config.deficiencies:
        column = f"Stato_{deficiency.value.capitalize()}"
        ok = int((manifest[column] == "SUCCESS").sum())
        failed = int((manifest[column] == "FAILED").sum())
        total_failed += failed
        LOG.info("%-13s SUCCESS: %d | FAILED: %d", deficiency.value, ok, failed)
    LOG.info("Output:    %s", config.output_dir.resolve())
    LOG.info("Manifesto: %s", config.manifest_path.resolve())
    LOG.info("Metadati:  %s", meta_path.resolve())
    return 0 if total_failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())




