#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Preparazione dei dataset scientifici per l'analisi finale della tesi.

Legge gli output dei Moduli 2, 3 e 4 e genera dataset distinti per i tre blocchi:
1. Tricromia: criticità (testi con associazione DOM affidabile) vs segnalazioni con bordo verde (testi senza associazione DOM affidabile).
2. Confronto intra-ateneo: conteggi sulle stesse regioni misurabili nelle 4 condizioni.
3. Confronto inter-ateneo: percentuali normalizzate sul denominatore comune.

Il modulo non ricalcola OCR, simulazioni o rapporti di contrasto: aggrega esclusivamente
le classificazioni già presenti nei JSON regionali del Modulo 4.

Dipendenze:
    pip install pandas

Esecuzione tipica da PowerShell, nella cartella principale del progetto:
    python prepara_dataset_ricerca.py

Percorsi predefiniti:
    02_acquisizione/report_acquisizione_unificata.csv
    03_simulazione/report_simulazione.csv
    04_analisi_contrasto/report_contrasto.csv
    04_analisi_contrasto/report_contrasto.meta.json (facoltativo ma consigliato)
    04_analisi_contrasto/_regioni_json/*.json
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import math
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

LOG = logging.getLogger("prepara_dataset_ricerca")

CONDITIONS = ("tricromia", "protanopia", "deuteranopia", "tritanopia")
CONDITION_LABELS = {
    "tricromia": "Tricromia",
    "protanopia": "Protanopia",
    "deuteranopia": "Deuteranopia",
    "tritanopia": "Tritanopia",
}
DOM_MATCHED_STATUSES = {
    "MATCHED_NORMAL",
    "MATCHED_LARGE",
    "MATCHED_STYLE_NORMAL",
    "MATCHED_STYLE_LARGE",
}
DOM_AMBIGUOUS_STATUSES = {"AMBIGUOUS"}
DOM_UNMATCHED_STATUSES = {
    "UNMATCHED",
    "METADATA_UNAVAILABLE",
    "MATCHED_UNKNOWN",
    "MATCHED_STYLE_UNKNOWN",
    "NOT_AVAILABLE",
    "UNKNOWN",
    "",
}
ACCEPTED_DOM_METADATA_STATUSES = {"VALID", "VALID_HEIGHT_MISMATCH"}
# Indicatori inclusi nella selezione automatica dei casi studio.
CASE_INDICATORS = ("Rosso", "Arancione", "Totale")
CASE_SIMULATIONS = ("protanopia", "deuteranopia", "tritanopia")
CASE_STABILITY_BAND_OCCURRENCES = 3


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text.zfill(2) if text.isdigit() else text


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "y", "si", "sì"}


def as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def read_csv_semicolon(path: Path, required: Iterable[str], label: str) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"{label}: file non trovato: {path}")
    df = pd.read_csv(path, sep=";", dtype=str, encoding="utf-8-sig", keep_default_na=False)
    missing = set(required) - set(df.columns)
    if missing:
        raise ValueError(f"{label}: colonne mancanti in {path.name}: {sorted(missing)}")
    if "Numero" in df.columns:
        df["Numero"] = df["Numero"].map(normalize_id)
    return df


def check_unique_ids(df: pd.DataFrame, label: str) -> list[str]:
    duplicates = sorted(df.loc[df["Numero"].duplicated(keep=False), "Numero"].unique())
    if duplicates:
        LOG.error("%s: ID duplicati: %s", label, ", ".join(duplicates))
    return duplicates


def load_contrast_meta(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None or not path.exists():
        LOG.warning("Manifest report_contrasto.meta.json non trovato: il controllo OCR_COUNT viene saltato.")
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("universita", [])
    result: dict[str, dict[str, Any]] = {}
    for item in entries:
        key = normalize_id(item.get("numero"))
        if key:
            result[key] = item
    return result


def load_region_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("regioni"), list):
        raise ValueError(f"Struttura JSON regionale non valida: {path}")
    return data


def dom_status_for_region(region: dict[str, Any]) -> str:
    dom = region.get("dom_typography") or {}
    return str(dom.get("status") or "UNKNOWN").strip().upper()


def dom_resolved_for_region(region: dict[str, Any], condition_data: dict[str, Any]) -> bool:
    # Il flag per-condizione del Modulo 4 è la fonte primaria. Il fallback
    # sullo status DOM mantiene la compatibilità con JSON della stessa famiglia.
    if isinstance(condition_data.get("dom_association_resolved"), bool):
        return condition_data["dom_association_resolved"]
    return dom_status_for_region(region) in DOM_MATCHED_STATUSES


def measured(condition_data: dict[str, Any]) -> bool:
    return str(condition_data.get("status", "")).upper() == "MEASURABLE"


def classify_region(region: dict[str, Any], condition: str) -> dict[str, Any]:
    condition_data = (region.get("conditions") or {}).get(condition) or {}
    dom_resolved = dom_resolved_for_region(region, condition_data)
    classification = str(condition_data.get("classification") or "").lower()
    status = str(condition_data.get("status") or "").upper()
    return {
        "measurable": status == "MEASURABLE",
        "classification": classification,
        "dom_resolved": dom_resolved,
        "red": status == "MEASURABLE" and classification == "grave",
        "orange": status == "MEASURABLE" and classification == "base",
        "green_border": as_bool(condition_data.get("green_border")),
        "manual_review": as_bool(condition_data.get("manual_typography_review")),
        "contrast_ratio": condition_data.get("contrast_ratio"),
    }


def check_summary_consistency(
    numero: str,
    regions: list[dict[str, Any]],
    summary_row: dict[str, str],
) -> list[str]:
    """Confronta i conteggi del CSV tecnico con le singole regioni JSON."""
    issues: list[str] = []
    status_counts = Counter(dom_status_for_region(r) for r in regions)
    matched = sum(status_counts[s] for s in DOM_MATCHED_STATUSES)
    ambiguous = sum(status_counts[s] for s in DOM_AMBIGUOUS_STATUSES)
    unmatched = len(regions) - matched - ambiguous
    checks = {
        "DOM_Associate": matched,
        "DOM_Ambigue": ambiguous,
        "DOM_Non_Associate": unmatched,
    }
    for col, expected in checks.items():
        actual = as_int(summary_row.get(col), -1)
        if actual != expected:
            issues.append(f"{col}: CSV={actual}, JSON={expected}")

    for condition in CONDITIONS:
        suffix = CONDITION_LABELS[condition]
        derived = Counter()
        for region in regions:
            info = classify_region(region, condition)
            if not info["measurable"]:
                continue
            if info["red"]:
                derived["Gravi"] += 1
                derived["Gravi_DOM" if info["dom_resolved"] else "Gravi_SenzaDOM"] += 1
            elif info["orange"]:
                derived["Base"] += 1
                derived["Base_DOM" if info["dom_resolved"] else "Base_SenzaDOM"] += 1
            if info["green_border"]:
                derived["BordoVerde"] += 1
            if info["manual_review"]:
                derived["TipografiaNonRisolta"] += 1
        for base_col in ("Gravi", "Base", "Gravi_DOM", "Gravi_SenzaDOM", "Base_DOM", "Base_SenzaDOM", "BordoVerde", "TipografiaNonRisolta"):
            col = f"{base_col}_{suffix}"
            actual = as_int(summary_row.get(col), -1)
            expected = derived[base_col]
            if actual != expected:
                issues.append(f"{col}: CSV={actual}, JSON={expected}")
    return issues


def region_condition_counts(regions: list[dict[str, Any]], condition: str, selected_ids: set[Any] | None = None) -> dict[str, int]:
    counts = Counter()
    for region in regions:
        if selected_ids is not None and region.get("region_id") not in selected_ids:
            continue
        info = classify_region(region, condition)
        if not info["measurable"]:
            continue
        if info["red"]:
            counts["Rosso"] += 1
            counts["Rosso_DOM" if info["dom_resolved"] else "Rosso_SenzaDOM"] += 1
        elif info["orange"]:
            counts["Arancione"] += 1
            counts["Arancione_DOM" if info["dom_resolved"] else "Arancione_SenzaDOM"] += 1
        else:
            counts["Conforme"] += 1
    return dict(counts)


def _case_id_sort_key(numero: str) -> tuple[int, Any]:
    """Ordina gli ID numerici in ordine numerico e gli eventuali ID alfanumerici dopo."""
    text = normalize_id(numero)
    return (0, int(text)) if text.isdigit() else (1, text.casefold())


def _case_indicator_observations(
    university_data_b23: dict[str, dict[str, Any]],
    indicator: str,
) -> list[dict[str, Any]]:
    """Calcola conteggi e percentuali per indicatore e condizione sul denominatore comune."""
    observations: list[dict[str, Any]] = []
    for numero in sorted(university_data_b23, key=_case_id_sort_key):
        item = university_data_b23[numero]
        denominator = len(item.get("common_ids", set()))
        if denominator <= 0:
            continue

        by_condition: dict[str, dict[str, float | int]] = {}
        for condition in CONDITIONS:
            counts = region_condition_counts(
                item["regions"], condition, selected_ids=item.get("common_ids", set())
            )
            if indicator == "Rosso":
                count = counts.get("Rosso", 0)
            elif indicator == "Arancione":
                count = counts.get("Arancione", 0)
            else:
                count = counts.get("Rosso", 0) + counts.get("Arancione", 0)
            by_condition[condition] = {
                "count": int(count),
                "pct": float(count) / denominator * 100.0,
            }

        tri_count = int(by_condition["tricromia"]["count"])
        tri_pct = float(by_condition["tricromia"]["pct"])
        all_values = [float(by_condition[condition]["pct"]) for condition in CONDITIONS]
        max_abs_delta_count = max(
            abs(int(by_condition[condition]["count"]) - tri_count)
            for condition in CASE_SIMULATIONS
        )
        excursion_count = max(int(by_condition[c]["count"]) for c in CONDITIONS) - min(
            int(by_condition[c]["count"]) for c in CONDITIONS
        )

        worsening = {
            condition: {
                "delta_pct": float(by_condition[condition]["pct"]) - tri_pct,
                "delta_count": int(by_condition[condition]["count"]) - tri_count,
            }
            for condition in CASE_SIMULATIONS
        }
        improving = {
            condition: {
                "delta_pct": tri_pct - float(by_condition[condition]["pct"]),
                "delta_count": tri_count - int(by_condition[condition]["count"]),
            }
            for condition in CASE_SIMULATIONS
        }
        max_worsening_pct = max(v["delta_pct"] for v in worsening.values())
        max_worsening_count = max(v["delta_count"] for v in worsening.values())
        max_improving_pct = max(v["delta_pct"] for v in improving.values())
        max_improving_count = max(v["delta_count"] for v in improving.values())

        def selected_condition(deltas: dict[str, dict[str, float | int]]) -> str:
            # In caso di parità percentuale, privilegia il delta assoluto più ampio;
            # l'ordine CASE_SIMULATIONS costituisce l'ultimo tie-break deterministico.
            return max(
                CASE_SIMULATIONS,
                key=lambda condition: (
                    float(deltas[condition]["delta_pct"]),
                    int(deltas[condition]["delta_count"]),
                    -CASE_SIMULATIONS.index(condition),
                ),
            )

        observations.append({
            "numero": normalize_id(numero),
            "nome": str(item.get("nome", "")),
            "denominator": denominator,
            "by_condition": by_condition,
            "tri_count": tri_count,
            "tri_pct": tri_pct,
            "max_pct": max(all_values),
            "min_pct": min(all_values),
            "excursion_pct": max(all_values) - min(all_values),
            "max_abs_delta_count": max_abs_delta_count,
            "excursion_count": excursion_count,
            "max_worsening_pct": max_worsening_pct,
            "max_worsening_count": max_worsening_count,
            "worsening_condition": selected_condition(worsening),
            "max_improving_pct": max_improving_pct,
            "max_improving_count": max_improving_count,
            "improving_condition": selected_condition(improving),
        })
    return observations


def build_case_studies(
    university_data_b23: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Seleziona automaticamente e deterministicamente i casi A–D per i tre indicatori.

    Tutte le percentuali sono calcolate sul denominatore comune
    ``N_Comuni_4_Condizioni``. Le selezioni sono distinte all'interno di ciascun
    indicatore; lo stesso ateneo può quindi essere selezionato per indicatori
    diversi, ma non può ricoprire due casi dello stesso indicatore.
    """
    result: list[dict[str, Any]] = []
    for indicator in CASE_INDICATORS:
        observations = _case_indicator_observations(university_data_b23, indicator)
        if len(observations) < 4:
            raise ValueError(
                f"Selezione casi studio {indicator}: servono almeno 4 atenei distinti "
                f"con denominatore comune positivo; disponibili {len(observations)}."
            )
        selected: dict[str, dict[str, Any]] = {}

        # Caso A: minimo del massimo osservato, poi minima escursione,
        # minima percentuale in tricromia e ID crescente.
        case_a = min(
            observations,
            key=lambda row: (
                row["max_pct"], row["excursion_pct"], row["tri_pct"],
                _case_id_sort_key(row["numero"]),
            ),
        )
        selected["A"] = case_a

        remaining = [row for row in observations if row["numero"] not in {case_a["numero"]}]
        stable = [
            row for row in remaining
            if row["max_abs_delta_count"] <= CASE_STABILITY_BAND_OCCURRENCES
        ]
        if stable:
            b_pool = stable
            b_selection_note = (
                f"criterio di stabilità: variazione massima assoluta ≤{CASE_STABILITY_BAND_OCCURRENCES} occorrenze"
            )
        else:
            minimum_excursion = min(row["max_abs_delta_count"] for row in remaining)
            b_pool = [row for row in remaining if row["max_abs_delta_count"] == minimum_excursion]
            b_selection_note = (
                "nessun ateneo rientra nella fascia ±"
                f"{CASE_STABILITY_BAND_OCCURRENCES}; applicata la minima variazione assoluta massima "
                f"rispetto alla tricromia ({minimum_excursion} occorrenze)"
            )
        case_b = min(
            b_pool,
            key=lambda row: (
                -row["tri_pct"], -row["tri_count"], _case_id_sort_key(row["numero"])
            ),
        )
        selected["B"] = case_b

        remaining = [row for row in observations if row["numero"] not in {case_a["numero"], case_b["numero"]}]
        case_c = min(
            remaining,
            key=lambda row: (
                -row["max_worsening_pct"], -row["max_worsening_count"],
                _case_id_sort_key(row["numero"]),
            ),
        )
        selected["C"] = case_c

        remaining = [row for row in remaining if row["numero"] != case_c["numero"]]
        case_d = min(
            remaining,
            key=lambda row: (
                -row["max_improving_pct"], -row["max_improving_count"],
                _case_id_sort_key(row["numero"]),
            ),
        )
        selected["D"] = case_d

        # Razionali autoesplicativi: riportano baseline, simulazione, percentuali,
        # delta assoluti e, per il caso B, il criterio effettivamente applicato.
        for case_id in ("A", "B", "C", "D"):
            row = selected[case_id]
            fmt = lambda value: f"{float(value):.2f}".replace(".", ",")
            tri = row["by_condition"]["tricromia"]
            if case_id == "A":
                max_conditions = [
                    CONDITION_LABELS[c] for c in CONDITIONS
                    if math.isclose(float(row["by_condition"][c]["pct"]), row["max_pct"], abs_tol=1e-10)
                ]
                rationale = (
                    "Stabilità ottimale (benchmark positivo): percentuale massima di criticità nelle quattro condizioni "
                    f"{fmt(row['max_pct'])}% ({' / '.join(max_conditions)}); escursione "
                    f"{fmt(row['excursion_pct'])} punti percentuali; tricromia "
                    f"{fmt(row['tri_pct'])}%."
                )
            elif case_id == "B":
                rationale = (
                    "Criticità strutturale nativa: incidenza di criticità in tricromia "
                    f"{fmt(row['tri_pct'])}% ({row['tri_count']} occorrenze); "
                    f"variazione massima assoluta nelle simulazioni {row['max_abs_delta_count']} occorrenze; "
                    f"selezione effettuata con {b_selection_note}."
                )
            elif case_id == "C":
                condition = row["worsening_condition"]
                sim = row["by_condition"][condition]
                delta_count = int(sim["count"]) - int(tri["count"])
                delta_pct = float(sim["pct"]) - float(tri["pct"])
                if delta_pct > 0:
                    rationale = (
                        f"Degrado indotto dalla simulazione: peggioramento massimo delle criticità in {CONDITION_LABELS[condition]} "
                        f"da {fmt(tri['pct'])}% a {fmt(sim['pct'])}% "
                        f"(+{delta_count} occorrenze; +{fmt(delta_pct)} punti percentuali)."
                    )
                else:
                    rationale = (
                        "Degrado relativo massimo delle criticità tra gli atenei rimanenti: nessuna simulazione aumenta "
                        f"l'indicatore rispetto alla tricromia; variazione massima in {CONDITION_LABELS[condition]} "
                        f"da {fmt(tri['pct'])}% a {fmt(sim['pct'])}% ({delta_count:+d} occorrenze)."
                    )
            else:
                condition = row["improving_condition"]
                sim = row["by_condition"][condition]
                delta_count = int(sim["count"]) - int(tri["count"])
                delta_pct = float(tri["pct"]) - float(sim["pct"])
                if delta_pct > 0:
                    rationale = (
                        f"Miglioramento apparente in {CONDITION_LABELS[condition]}: riduzione massima delle criticità da "
                        f"{fmt(tri['pct'])}% a {fmt(sim['pct'])}% "
                        f"(-{abs(delta_count)} occorrenze; -{fmt(delta_pct)} punti percentuali)."
                    )
                else:
                    rationale = (
                        "Miglioramento relativo massimo delle criticità tra gli atenei rimanenti: nessuna simulazione riduce "
                        f"l'indicatore rispetto alla tricromia; variazione in {CONDITION_LABELS[condition]} "
                        f"da {fmt(tri['pct'])}% a {fmt(sim['pct'])}% ({delta_count:+d} occorrenze)."
                    )

            result.append({
                "Indicatore": indicator,
                "Caso": case_id,
                "Numero": row["numero"],
                "Ateneo": row["nome"],
                "Razionale": rationale,
            })

    return result


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows and columns is None:
        raise ValueError(f"Nessuna riga e nessuno schema per {path.name}")
    if columns is None:
        columns = list(rows[0].keys()) if rows else []
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in columns})


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def process_dataset(args: argparse.Namespace) -> int:
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)

    acquisition = read_csv_semicolon(args.acquisition_report, {"Numero", "Nome", "Sito_Web", "File", "Esito", "Stato_Metadata", "SHA256_Screenshot"}, "Report acquisizione")
    simulation = read_csv_semicolon(args.simulation_report, {"Numero", "File_Originale", "SHA256_Originale", "Esito_Acquisizione", "Stato_Input", "Stato_Protanopia", "Stato_Deuteranopia", "Stato_Tritanopia"}, "Report simulazione")
    contrast = read_csv_semicolon(args.contrast_report, {"Numero", "Ateneo", "DOM_Metadata_Status", "DOM_Associate", "DOM_Ambigue", "DOM_Non_Associate"}, "Report contrasto")

    duplicates = {
        "acquisizione": check_unique_ids(acquisition, "Acquisizione"),
        "simulazione": check_unique_ids(simulation, "Simulazione"),
        "contrasto": check_unique_ids(contrast, "Contrasto"),
    }
    if any(duplicates.values()):
        raise ValueError("Sono presenti ID duplicati nei report di input.")

    acq_map = acquisition.set_index("Numero").to_dict("index")
    sim_map = simulation.set_index("Numero").to_dict("index")
    contrast_map = contrast.set_index("Numero").to_dict("index")
    contrast_meta = load_contrast_meta(args.contrast_meta if args.contrast_meta.exists() else None)
    region_files = {normalize_id(p.stem.split("_", 1)[0]): p for p in args.regions_dir.glob("*.json")}

    all_ids = sorted(set(acq_map) | set(sim_map) | set(contrast_map) | set(region_files), key=lambda x: int(x) if x.isdigit() else x)
    validation_rows: list[dict[str, Any]] = []
    university_data_b23: dict[str, dict[str, Any]] = {}
    university_data_b1: dict[str, dict[str, Any]] = {}

    for numero in all_ids:
        acq = acq_map.get(numero)
        sim = sim_map.get(numero)
        con = contrast_map.get(numero)
        region_path = region_files.get(numero)
        reasons: list[str] = []
        warnings: list[str] = []
        regions_data: dict[str, Any] | None = None
        regions: list[dict[str, Any]] = []

        if not acq:
            reasons.append("REPORT_ACQUISIZIONE_MANCANTE")
        if not sim:
            reasons.append("REPORT_SIMULAZIONE_MANCANTE")
        if not con:
            reasons.append("REPORT_CONTRASTO_MANCANTE")
        if not region_path:
            reasons.append("JSON_REGIONI_MANCANTE")

        if acq and str(acq.get("Esito", "")).upper() != "SUCCESS":
            reasons.append(f"ACQUISIZIONE_{acq.get('Esito') or 'SENZA_ESITO'}")
        if acq and str(acq.get("Stato_Metadata", "")).upper() != "SUCCESS":
            warnings.append(f"METADATI_ACQUISIZIONE_{acq.get('Stato_Metadata') or 'NON_DISPONIBILI'}")
        if acq and as_bool(acq.get("Metadati_DOM_Troncati")):
            warnings.append("METADATI_DOM_TRONCATI")
        if acq and as_bool(acq.get("Screenshot_Troncato")):
            warnings.append("SCREENSHOT_TRONCATO")
        if sim:
            for col in ("Stato_Protanopia", "Stato_Deuteranopia", "Stato_Tritanopia"):
                if str(sim.get(col, "")).upper() != "SUCCESS":
                    reasons.append(f"SIMULAZIONE_{col.upper()}_{sim.get(col) or 'SENZA_ESITO'}")
            if str(sim.get("Esito_Acquisizione", "")).upper() not in {"SUCCESS", "OK"}:
                reasons.append(f"SIMULAZIONE_INPUT_{sim.get('Esito_Acquisizione')}")
            if str(sim.get("Stato_Input", "")).upper() not in {"SUCCESS", "OK"}:
                reasons.append(f"SIMULAZIONE_STATO_INPUT_{sim.get('Stato_Input')}")

        sha_acq = str((acq or {}).get("SHA256_Screenshot", "")).lower()
        sha_sim = str((sim or {}).get("SHA256_Originale", "")).lower()
        if sha_acq and sha_sim and sha_acq != sha_sim:
            reasons.append("HASH_ACQUISIZIONE_DIVERSO_DA_SIMULAZIONE")
        acquisition_file = Path(str((acq or {}).get("File", ""))).name
        simulation_file = Path(str((sim or {}).get("File_Originale", ""))).name
        if acquisition_file and simulation_file and acquisition_file != simulation_file:
            reasons.append("NOME_SCREENSHOT_DIVERSO_TRA_ACQUISIZIONE_E_SIMULAZIONE")

        if region_path:
            try:
                regions_data = load_region_json(region_path)
                regions = regions_data.get("regioni", [])
            except Exception as exc:
                reasons.append(f"JSON_REGIONI_NON_LEGGIBILE:{exc}")

        sha_region = str((regions_data or {}).get("SHA256_Originale", "")).lower()
        if sha_sim and sha_region and sha_sim != sha_region:
            reasons.append("HASH_REGIONI_DIVERSO_DA_SIMULAZIONE")
        if sha_acq and sha_region and sha_acq != sha_region:
            reasons.append("HASH_ACQUISIZIONE_DIVERSO_DA_JSON_REGIONI")

        dom_status = str((con or {}).get("DOM_Metadata_Status", "")).upper()
        if dom_status == "HASH_MISMATCH":
            reasons.append("DOM_METADATA_HASH_MISMATCH")
        elif dom_status and dom_status not in ACCEPTED_DOM_METADATA_STATUSES:
            warnings.append(f"DOM_METADATA_STATUS_{dom_status}")
        if dom_status == "VALID_HEIGHT_MISMATCH":
            warnings.append("DOM_HEIGHT_MISMATCH_GESTITO_DAL_MATCHING_LOCALE")

        if regions_data is not None:
            rid = normalize_id(regions_data.get("Numero"))
            if rid != numero:
                reasons.append("ID_JSON_REGIONI_NON_COINCIDENTE")
            if acq and str(regions_data.get("File_Originale", "")) != str(acq.get("File", "")):
                warnings.append("NOME_FILE_JSON_REGIONI_DIVERSO_DA_ACQUISIZIONE")
            if regions_data.get("numero_regioni") is not None and as_int(regions_data.get("numero_regioni"), -1) != len(regions):
                reasons.append("NUMERO_REGIONI_JSON_INCOERENTE")
            meta_entry = contrast_meta.get(numero)
            if meta_entry and as_int(meta_entry.get("ocr_region_count"), len(regions)) != len(regions):
                reasons.append("OCR_REGION_COUNT_DIVERSO_DA_META_CONTRASTO")
            if con:
                count_issues = check_summary_consistency(numero, regions, con)
                if count_issues:
                    reasons.extend("CONTEGGI_CSV_JSON_NON_COINCIDENTI:" + issue for issue in count_issues)

        # Verifica che le 4 condizioni abbiano ID regionali identici e determina
        # l'intersezione delle regioni effettivamente misurabili in tutti gli scenari.
        region_ids = [r.get("region_id") for r in regions]
        if len(region_ids) != len(set(region_ids)):
            reasons.append("REGION_ID_DUPLICATI")
        sets_by_condition = {
            c: {r.get("region_id") for r in regions if measured((r.get("conditions") or {}).get(c) or {})}
            for c in CONDITIONS
        }
        common_ids = set.intersection(*(sets_by_condition[c] for c in CONDITIONS)) if regions else set()
        if regions and contrast_meta.get(numero):
            meta_measurable = contrast_meta[numero].get("measurable") or {}
            for condition in CONDITIONS:
                if condition in meta_measurable and as_int(meta_measurable.get(condition), -1) != len(sets_by_condition[condition]):
                    reasons.append(
                        f"MEASURABILI_{condition.upper()}_DIVERSI_DA_META_CONTRASTO"
                    )
        if regions and not common_ids:
            reasons.append("NESSUNA_REGIONE_COMUNE_MISURABILE")

        # Se il Modulo 2 segnala troncamento DOM, la parte raster resta utilizzabile,
        # ma la separazione DOM/non-DOM del Blocco 1 non è completa.
        b23_reasons = list(reasons)
        b1_reasons = list(reasons)
        if acq and as_bool(acq.get("Metadati_DOM_Troncati")):
            b1_reasons.append("DOM_TRONCATO_NON_USABILE_PER_BLOCCO1")
        if (dom_status and dom_status not in ACCEPTED_DOM_METADATA_STATUSES) or (acq and str(acq.get("Stato_Metadata", "")).upper() != "SUCCESS"):
            b1_reasons.append("METADATI_DOM_NON_AFFIDABILI_PER_BLOCCO1")

        include_b23 = not b23_reasons
        include_b1 = not b1_reasons
        if args.include_inconsistent:
            # Opzione esplicita solo per analisi diagnostiche: il dataset mantiene
            # comunque i flag di incoerenza e non deve essere presentato come finale.
            include_b23 = bool(regions)
            include_b1 = bool(regions) and not (acq and as_bool(acq.get("Metadati_DOM_Troncati")))
            if reasons:
                warnings.append("INCLUSIONE_FORZATA_DI_DATI_INCOERENTI_SOLO_PER_DIAGNOSTICA")

        name = str((acq or {}).get("Nome") or (con or {}).get("Ateneo") or (regions_data or {}).get("Ateneo") or "")
        n_ocr = len(regions)
        n_common = len(common_ids)
        measured_by_condition = {c: len(sets_by_condition[c]) for c in CONDITIONS}
        row_validation = {
            "Numero": numero,
            "Ateneo": name,
            "Incluso_Blocchi_2_3": "SI" if include_b23 else "NO",
            "Incluso_Blocco_1": "SI" if include_b1 else "NO",
            "N_Regioni_OCR": n_ocr,
            "N_Comuni_4_Condizioni": n_common,
            "N_Misurabili_Tricromia": measured_by_condition["tricromia"],
            "N_Misurabili_Protanopia": measured_by_condition["protanopia"],
            "N_Misurabili_Deuteranopia": measured_by_condition["deuteranopia"],
            "N_Misurabili_Tritanopia": measured_by_condition["tritanopia"],
            "Copertura_Comune_OCR_pct": round(n_common / n_ocr * 100, 4) if n_ocr else "",
            "DOM_Metadata_Status": dom_status,
            "SHA256_Acquisizione": sha_acq,
            "SHA256_Simulazione": sha_sim,
            "SHA256_JSON_Regioni": sha_region,
            "Motivi_Esclusione": " | ".join(dict.fromkeys(b23_reasons)),
            "Motivi_Esclusione_Blocco1": " | ".join(dict.fromkeys(b1_reasons)),
            "Avvisi": " | ".join(dict.fromkeys(warnings)),
        }
        validation_rows.append(row_validation)

        if include_b23 and regions_data is not None:
            university_data_b23[numero] = {
                "numero": numero,
                "nome": name,
                "url": str((acq or {}).get("Sito_Web", "")),
                "file": str((acq or {}).get("File", "")),
                "regions": regions,
                "n_ocr": n_ocr,
                "common_ids": common_ids,
                "measurable_by_condition": measured_by_condition,
                "dom_status": dom_status,
                "dom_truncated": as_bool((acq or {}).get("Metadati_DOM_Troncati")),
                "validation_warnings": warnings,
            }
        if include_b1 and regions_data is not None:
            university_data_b1[numero] = {
                "numero": numero,
                "nome": name,
                "url": str((acq or {}).get("Sito_Web", "")),
                "file": str((acq or {}).get("File", "")),
                "regions": regions,
                "n_ocr": n_ocr,
                "common_ids": common_ids,
                "measurable_by_condition": measured_by_condition,
                "dom_status": dom_status,
                "dom_truncated": as_bool((acq or {}).get("Metadati_DOM_Troncati")),
                "validation_warnings": warnings,
            }

    # CSV di qualità e controlli globali.
    validation_columns = list(validation_rows[0].keys()) if validation_rows else []
    write_csv(output / "00_validazione_dataset.csv", validation_rows, validation_columns)

    expected_count = args.expected_universities
    n_acq = len(acquisition)
    global_issues = []
    if expected_count and n_acq != expected_count:
        global_issues.append(f"NUMERO_ATENEI_ACQUISIZIONE_{n_acq}_ATTESO_{expected_count}")
    id_sets = {"acquisizione": set(acq_map), "simulazione": set(sim_map), "contrasto": set(contrast_map), "regioni": set(region_files)}
    for label, ids in id_sets.items():
        if ids != set(acq_map):
            global_issues.append(f"ID_NON_ALLINEATI_{label.upper()}")
    if contrast_meta and set(contrast_meta) != set(contrast_map):
        global_issues.append("ID_META_CONTRASTO_NON_ALLINEATI_AL_REPORT_CONTRASTO")
    included_b23 = sum(1 for r in validation_rows if r["Incluso_Blocchi_2_3"] == "SI")
    included_b1 = sum(1 for r in validation_rows if r["Incluso_Blocco_1"] == "SI")
    excluded = [r for r in validation_rows if r["Incluso_Blocchi_2_3"] != "SI"]
    global_report = {
        "timestamp_generazione_utc": datetime.now(timezone.utc).isoformat(),
        "file_input": {
            "acquisizione": str(args.acquisition_report),
            "simulazione": str(args.simulation_report),
            "contrasto": str(args.contrast_report),
            "meta_contrasto": str(args.contrast_meta) if args.contrast_meta.exists() else None,
            "cartella_regioni": str(args.regions_dir),
        },
        "atenei_report_acquisizione": n_acq,
        "atenei_report_simulazione": len(simulation),
        "atenei_report_contrasto": len(contrast),
        "json_regionali": len(region_files),
        "atenei_inclusi_blocco1": included_b1,
        "atenei_inclusi_blocchi2_3": included_b23,
        "atenei_esclusi_blocchi2_3": [
            {"Numero": r["Numero"], "Ateneo": r["Ateneo"], "Motivi": r["Motivi_Esclusione"]}
            for r in excluded
        ],
        "problemi_globali": global_issues,
        "inclusione_forzata_dati_incoerenti": bool(args.include_inconsistent),
        "valutazione": "OK" if not global_issues and not excluded else "ATTENZIONE: verificare gli atenei esclusi e i problemi globali.",
    }
    write_json(output / "00_validazione_dataset.json", global_report)

    # Dataset Blocco 1: tutti gli atenei presenti nel registro, ma i valori sono
    # vuoti quando il blocco non è metodologicamente applicabile.
    b1_rows: list[dict[str, Any]] = []
    b1_valid_ids: set[str] = set(university_data_b1)
    for numero in all_ids:
        val = next((r for r in validation_rows if r["Numero"] == numero), {})
        if val.get("Incluso_Blocco_1") != "SI" or numero not in university_data_b1:
            b1_rows.append({
                "Numero": numero, "Ateneo": val.get("Ateneo", ""),
                "Incluso_Analisi": "NO", "Motivo_Esclusione": val.get("Motivi_Esclusione", ""),
                "N_Regioni_OCR": val.get("N_Regioni_OCR", ""),
                "N_Misurabili_Tricromia": val.get("N_Misurabili_Tricromia", ""),
                "Rosso_DOM": "", "Arancione_DOM": "", "Rosso_SenzaDOM": "", "Arancione_SenzaDOM": "",
            })
            continue
        item = university_data_b1[numero]
        counts = region_condition_counts(item["regions"], "tricromia")
        b1_rows.append({
            "Numero": numero, "Ateneo": item["nome"], "Incluso_Analisi": "SI", "Motivo_Esclusione": "",
            "N_Regioni_OCR": item["n_ocr"],
            "N_Misurabili_Tricromia": item["measurable_by_condition"]["tricromia"],
            "Rosso_DOM": counts.get("Rosso_DOM", 0),
            "Arancione_DOM": counts.get("Arancione_DOM", 0),
            "Rosso_SenzaDOM": counts.get("Rosso_SenzaDOM", 0),
            "Arancione_SenzaDOM": counts.get("Arancione_SenzaDOM", 0),
        })
    b1_cols = ["Numero", "Ateneo", "Incluso_Analisi", "Motivo_Esclusione", "N_Regioni_OCR", "N_Misurabili_Tricromia", "Rosso_DOM", "Arancione_DOM", "Rosso_SenzaDOM", "Arancione_SenzaDOM"]
    write_csv(output / "B1_dom_non_dom_tricromia.csv", b1_rows, b1_cols)

    def aggregate_b1(dom_kind: str) -> list[dict[str, Any]]:
        if dom_kind == "DOM":
            cols = {"Rosso": "Rosso_DOM", "Arancione": "Arancione_DOM"}
        else:
            cols = {"Rosso": "Rosso_SenzaDOM", "Arancione": "Arancione_SenzaDOM"}
        result = []
        for category, col in cols.items():
            values = [as_int(r.get(col), 0) for r in b1_rows if r.get("Incluso_Analisi") == "SI"]
            result.append({
                "Categoria": category,
                "Numero_Occorrenze_Totali": sum(values),
                "Numero_Universita_Interessate": sum(1 for value in values if value > 0),
                "Universita_Incluse": len(b1_valid_ids),
            })
        return result

    write_csv(output / "B1_tabella_DOM.csv", aggregate_b1("DOM"))
    write_csv(output / "B1_tabella_senza_DOM.csv", aggregate_b1("SENZA_DOM"))

    # Dataset Blocco 2: per ogni ateneo e condizione, conteggi sulle regioni
    # misurabili in TUTTE le quattro condizioni (confronto appaiato).
    b2_rows: list[dict[str, Any]] = []
    heatmap_values: dict[str, dict[str, dict[str, int]]] = {"Rosso": {}, "Arancione": {}, "Totale": {}}
    condition_long: dict[str, dict[str, Any]] = {}
    for numero in sorted(university_data_b23, key=lambda x: int(x) if x.isdigit() else x):
        item = university_data_b23[numero]
        common_ids = item["common_ids"]
        heatmap_values["Rosso"][numero] = {}
        heatmap_values["Arancione"][numero] = {}
        heatmap_values["Totale"][numero] = {}
        local_counts: dict[str, dict[str, int]] = {}
        for condition in CONDITIONS:
            counts = region_condition_counts(item["regions"], condition, selected_ids=common_ids)
            red = counts.get("Rosso", 0)
            orange = counts.get("Arancione", 0)
            total = red + orange
            local_counts[condition] = {"Rosso": red, "Arancione": orange, "Totale": total}
            heatmap_values["Rosso"][numero][condition] = red
            heatmap_values["Arancione"][numero][condition] = orange
            heatmap_values["Totale"][numero][condition] = total
            b2_rows.append({
                "Numero": numero,
                "Ateneo": item["nome"],
                "Condizione": CONDITION_LABELS[condition],
                "N_Regioni_OCR": item["n_ocr"],
                "N_Misurabili_Condizione": item["measurable_by_condition"][condition],
                "N_Comuni_4_Condizioni": len(common_ids),
                "N_Regioni_Non_Comuni_4_Condizioni": item["n_ocr"] - len(common_ids),
                "Rosso": red,
                "Arancione": orange,
                "Totale_Criticita": total,
                "Percentuale_Rosso": round(red / len(common_ids) * 100, 4) if common_ids else "",
                "Percentuale_Arancione": round(orange / len(common_ids) * 100, 4) if common_ids else "",
                "Percentuale_Totale": round(total / len(common_ids) * 100, 4) if common_ids else "",
            })
        base = local_counts["tricromia"]
        for condition in CONDITIONS:
            deltas = {key: local_counts[condition][key] - base[key] for key in ("Rosso", "Arancione", "Totale")}
            condition_long.setdefault(numero, {})[condition] = deltas

    write_csv(output / "B2_condizioni_visive.csv", b2_rows)

    # Tre tabelle wide per le heatmap e un CSV long delle differenze.
    for measure, values in heatmap_values.items():
        rows = []
        for numero in sorted(values, key=lambda x: int(x) if x.isdigit() else x):
            rows.append({
                "Numero": numero,
                "Ateneo": university_data_b23[numero]["nome"],
                **{CONDITION_LABELS[c]: values[numero][c] for c in CONDITIONS},
            })
        write_csv(output / f"B2_heatmap_{measure.lower()}.csv", rows)

    delta_rows = []
    for numero in sorted(condition_long, key=lambda x: int(x) if x.isdigit() else x):
        for condition in CONDITIONS:
            if condition == "tricromia":
                continue
            for measure in ("Rosso", "Arancione", "Totale"):
                delta = condition_long[numero][condition][measure]
                if delta > 3:
                    status = "PEGGIORAMENTO"
                elif delta < -3:
                    status = "MIGLIORAMENTO"
                else:
                    status = "STABILE"
                delta_rows.append({
                    "Numero": numero,
                    "Ateneo": university_data_b23[numero]["nome"],
                    "Condizione": CONDITION_LABELS[condition],
                    "Indicatore": measure,
                    "Conteggio_Tricromia": heatmap_values[measure][numero]["tricromia"],
                    "Conteggio_Simulazione": heatmap_values[measure][numero][condition],
                    "Delta_Occorrenze": delta,
                    "Esito_Descrittivo": status,
                    "Soglia_Stabilita_Occorrenze": 3,
                })
    write_csv(output / "B2_differenze_heatmap.csv", delta_rows)

    # Casi studio selezionati automaticamente e in modo deterministico per
    # ciascun indicatore; le selezioni sono documentate in B2_casi_studio.csv.
    case_path = output / "B2_casi_studio.csv"
    cases = build_case_studies(university_data_b23)
    case_columns = ["Indicatore", "Caso", "Numero", "Ateneo", "Razionale"]
    write_csv(case_path, cases, case_columns)

    # Dataset Blocco 3: percentuali normalizzate sul medesimo insieme regionale
    # misurabile nelle quattro condizioni.
    b3_rows: list[dict[str, Any]] = []
    b3_long_rows: list[dict[str, Any]] = []
    for numero in sorted(university_data_b23, key=lambda x: int(x) if x.isdigit() else x):
        item = university_data_b23[numero]
        rec: dict[str, Any] = {
            "Numero": numero,
            "Ateneo": item["nome"],
            "URL": item["url"],
            "N_Regioni_OCR": item["n_ocr"],
            "N_Comuni_4_Condizioni": len(item["common_ids"]),
            "Copertura_Comune_su_OCR_pct": round(len(item["common_ids"]) / item["n_ocr"] * 100, 4) if item["n_ocr"] else "",
        }
        per_condition = {}
        for condition in CONDITIONS:
            vals = heatmap_values["Rosso"][numero][condition], heatmap_values["Arancione"][numero][condition], heatmap_values["Totale"][numero][condition]
            red, orange, total = vals
            denom = len(item["common_ids"])
            p_red = red / denom * 100 if denom else math.nan
            p_orange = orange / denom * 100 if denom else math.nan
            p_total = total / denom * 100 if denom else math.nan
            label = CONDITION_LABELS[condition]
            rec[f"Rosso_{label}_n"] = red
            rec[f"Arancione_{label}_n"] = orange
            rec[f"Totale_{label}_n"] = total
            rec[f"Rosso_{label}_pct"] = round(p_red, 4) if math.isfinite(p_red) else ""
            rec[f"Arancione_{label}_pct"] = round(p_orange, 4) if math.isfinite(p_orange) else ""
            rec[f"Totale_{label}_pct"] = round(p_total, 4) if math.isfinite(p_total) else ""
            per_condition[condition] = {"rosso": p_red, "arancione": p_orange, "totale": p_total}
            b3_long_rows.append({
                "Numero": numero, "Ateneo": item["nome"], "Condizione": label,
                "N_Regioni_OCR": item["n_ocr"], "N_Comuni_4_Condizioni": denom,
                "Rosso": red, "Arancione": orange, "Totale_Criticita": total,
                "Percentuale_Rosso": round(p_red, 4) if math.isfinite(p_red) else "",
                "Percentuale_Arancione": round(p_orange, 4) if math.isfinite(p_orange) else "",
                "Percentuale_Totale": round(p_total, 4) if math.isfinite(p_total) else "",
            })
        condition_codes = {"tricromia": "C", "protanopia": "P", "deuteranopia": "D", "tritanopia": "T"}
        for metric, output_prefix in (("rosso", "Rosso_Peggiore"), ("arancione", "Arancione_Peggiore"), ("totale", "Totale_Peggiore")):
            maximum = max(per_condition[c][metric] for c in CONDITIONS)
            tied_conditions = [
                c for c in CONDITIONS
                if math.isclose(per_condition[c][metric], maximum, rel_tol=0.0, abs_tol=1e-10)
            ]
            rec[f"{output_prefix}_pct"] = round(maximum, 4)
            rec[f"{output_prefix}_condizione"] = (
                CONDITION_LABELS[tied_conditions[0]] if len(tied_conditions) == 1
                else "Pari merito: " + " / ".join(CONDITION_LABELS[c] for c in tied_conditions)
            )
            rec[f"{output_prefix}_sigla"] = "/".join(condition_codes[c] for c in tied_conditions)
            rec[f"{output_prefix}_n_condizioni_pari_merito"] = len(tied_conditions)
        b3_rows.append(rec)

    write_csv(output / "B3_confronto_atenei.csv", b3_rows)
    write_csv(output / "B3_confronto_atenei_long.csv", b3_long_rows)

    # Legenda stabile degli ID: include anche gli atenei esclusi, con motivazione.
    validation_by_id = {r["Numero"]: r for r in validation_rows}
    legend_rows = []
    for numero in sorted(acq_map, key=lambda x: int(x) if x.isdigit() else x):
        row = acq_map[numero]
        val = validation_by_id.get(numero, {})
        legend_rows.append({
            "Numero": numero,
            "Ateneo": row.get("Nome", ""),
            "URL": row.get("Sito_Web", ""),
            "Incluso_Blocchi_2_3": val.get("Incluso_Blocchi_2_3", "NO"),
            "Incluso_Blocco_1": val.get("Incluso_Blocco_1", "NO"),
            "Motivo_Esclusione": val.get("Motivi_Esclusione", ""),
        })
    write_csv(output / "legenda_atenei.csv", legend_rows)

    # Dizionario dati scritto insieme ai CSV per mantenere le definizioni tracciabili.
    dictionary = """# Dizionario dati – Modulo 5

## Unità di analisi

L'unità conteggiata è la **regione OCR** conservata dopo il filtro anti-icone del Modulo 4. Non equivale necessariamente a una parola, a un carattere o a un nodo HTML: una frase può occupare una sola regione OCR o più regioni.

## Classificazioni

- **Criticità**: nel Blocco 1, violazioni sotto soglia confermate da un'associazione tipografica DOM affidabile e quindi prive di bordo verde.
- **Segnalazioni**: violazioni sotto soglia — rosse o arancioni — prive di un'associazione tipografica DOM affidabile. Sono evidenziate con bordo verde e soggette a revisione manuale.
- **Rosso**: `classification = grave`, rapporto di contrasto inferiore a 3:1. Nel Blocco 1 è distinto tra criticità (DOM affidabile) e segnalazioni con bordo verde (senza DOM affidabile).
- **Arancione DOM**: `classification = base` e `dom_association_resolved = true`; il testo è associato in modo affidabile al DOM e classificato come testo normale secondo la soglia operativa applicata.
- **Arancione senza DOM affidabile**: `classification = base` e `dom_association_resolved = false`; la tipografia non è risolta e la regione è una segnalazione con bordo verde da verificare manualmente.
- **DOM affidabile**: flag `dom_association_resolved` del JSON regionale; comprende associazioni testuali e proxy che il Modulo 4 ha già giudicato affidabili.
- **Senza DOM affidabile**: l'associazione tipografica non è stata risolta. Non significa necessariamente che il testo sia assente dal DOM.

## Denominatori e blocchi

- **Blocco 1**: conteggi assoluti nella sola tricromia; si considerano le regioni con `conditions.tricromia.status = MEASURABLE`. Le colonne `Rosso_DOM`, `Arancione_DOM`, `Rosso_SenzaDOM` e `Arancione_SenzaDOM` mantengono separati i due livelli di evidenza.
- **Blocchi 2 e 3**: conteggi calcolati soltanto sull'intersezione delle regioni il cui contrasto è `MEASURABLE` in tutte e quattro le condizioni. In questi blocchi la denominazione **criticità** indica la misura aggregata di criticità DOM e segnalazioni con bordo verde.
- **Copertura comune**: `N_Comuni_4_Condizioni / N_Regioni_OCR × 100`.
- **Percentuali Blocco 3**: numero di criticità (`Totale_Criticita`, aggregate DOM + non-DOM) diviso `N_Comuni_4_Condizioni`, moltiplicato per 100.
- **Stabilità heatmap**: differenza assoluta di conteggio entro ±3 occorrenze rispetto alla tricromia; è una regola descrittiva di visualizzazione, non una soglia di significatività statistica.

## Controlli di integrità

Ogni università viene confrontata tra i report di acquisizione, simulazione e contrasto attraverso ID, nome file e hash SHA-256. I dati con hash non coincidenti sono esclusi per default da tutti i blocchi. `VALID_HEIGHT_MISMATCH` è registrato come avviso, non come errore di integrità. I conteggi derivati dai JSON regionali vengono riconciliati con il CSV riepilogativo del Modulo 4.

## Interpretazione

Nel **Blocco 1**, le segnalazioni con bordo verde (sia rosse sia arancioni senza DOM) richiedono verifica manuale per escludere eventuali eccezioni normative, come logotipi o immagini di testo, oppure per verificare la dimensione tipografica nei casi arancioni. Nei **Blocchi 2 e 3**, le segnalazioni con bordo verde vengono aggregate alle criticità DOM nella misura complessiva denominata **criticità**: l'etichetta descrive quindi un indicatore aggregato e non implica che ogni singola regione sia associata al DOM. Tutti i risultati sono screening automatici e non certificazioni di conformità. Le percentuali rappresentano quote di regioni OCR, non quote di parole o di contenuto testuale totale della homepage.
"""
    (output / "dizionario_dati_modulo5.md").write_text(dictionary, encoding="utf-8")

    manifest = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "valid_atenei_blocco1": len(b1_valid_ids),
        "valid_atenei_blocchi2_3": len(university_data_b23),
        "atenei_esclusi_blocchi2_3": len(excluded),
        "expected_atenei": expected_count,
        "files": {},
        "notes": [
            "I CSV derivano dai JSON regionali del Modulo 4; il CSV riepilogativo è usato per riconciliazione.",
            "Il Blocco 1 distingue criticità DOM affidabili e segnalazioni con bordo verde senza DOM affidabile.",
            "I Blocchi 2 e 3 aggregano criticità DOM e segnalazioni con bordo verde nella misura complessiva denominata criticità.",
            "I confronti tra condizioni usano le stesse regioni misurabili in tutti e quattro gli scenari.",
        ],
    }
    for p in sorted(output.iterdir()):
        if p.is_file():
            manifest["files"][p.name] = {"sha256": sha256_file(p), "bytes": p.stat().st_size}
    write_json(output / "manifest_dataset_ricerca.json", manifest)

    LOG.info("Dataset generati in: %s", output.resolve())
    LOG.info("Atenei inclusi Blocco 1: %d", len(b1_valid_ids))
    LOG.info("Atenei inclusi Blocchi 2-3: %d", len(university_data_b23))
    if excluded:
        LOG.warning("Atenei esclusi dai confronti per incoerenze: %s", ", ".join(f"{r['Numero']} {r['Ateneo']}" for r in excluded))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepara i dataset dei tre blocchi di analisi della tesi.")
    parser.add_argument("--acquisition-report", type=Path, default=Path("02_acquisizione/report_acquisizione_unificata.csv"))
    parser.add_argument("--simulation-report", type=Path, default=Path("03_simulazione/report_simulazione.csv"))
    parser.add_argument("--contrast-report", type=Path, default=Path("04_analisi_contrasto/report_contrasto.csv"))
    parser.add_argument("--contrast-meta", type=Path, default=Path("04_analisi_contrasto/report_contrasto.meta.json"))
    parser.add_argument("--regions-dir", type=Path, default=Path("04_analisi_contrasto/_regioni_json"))
    parser.add_argument("--output-dir", type=Path, default=Path("05_risultati_ricerca/dataset"))
    parser.add_argument("--expected-universities", type=int, default=0, help="Numero atteso di atenei; 0 disattiva il controllo numerico.")
    parser.add_argument("--include-inconsistent", action="store_true", help="SOLO diagnostica: include anche atenei con input/hash incoerenti. Non usare per i risultati finali.")
    return parser


def main() -> int:
    configure_logging()
    args = build_parser().parse_args()
    try:
        return process_dataset(args)
    except Exception as exc:
        LOG.exception("Preparazione dataset non completata: %s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
