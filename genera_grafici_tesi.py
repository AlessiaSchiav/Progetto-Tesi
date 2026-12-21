#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generazione automatica delle figure scientifiche dei tre blocchi della tesi.

Input: CSV sintetici generati da prepara_dataset_ricerca.py.
Output: figure PNG (300 dpi), SVG e PDF, separate per blocco.

Dipendenze:
    pip install pandas matplotlib

Esempi:
    python genera_grafici_tesi.py --blocco 1
    python genera_grafici_tesi.py --blocco 2
    python genera_grafici_tesi.py --blocco 3
    python genera_grafici_tesi.py --blocco tutti
"""

from __future__ import annotations

import argparse
import logging
import math
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
import pandas as pd

LOG = logging.getLogger("genera_grafici_tesi")

CONDITIONS = ["Tricromia", "Protanopia", "Deuteranopia", "Tritanopia"]
CONDITION_LABELS = {condition.casefold(): condition for condition in CONDITIONS}
CONDITION_COLORS = {
    "Tricromia": "#666666",
    "Protanopia": "#D55E00",
    "Deuteranopia": "#009E73",
    "Tritanopia": "#0072B2",
}
SEVERITY_COLORS = {"Rosso": "#C43D40", "Arancione": "#E69F00"}
HEATMAP_COLORS = {"STABILE": "#E5E7EB", "PEGGIORAMENTO": "#D55E00", "MIGLIORAMENTO": "#0072B2"}
CASE_COLORS = {"A": "#009E73", "B": "#E69F00", "C": "#D55E00", "D": "#0072B2"}
CASE_MARKERS = {"A": "o", "B": "s", "C": "^", "D": "D"}


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    # Evita messaggi molto verbosi durante il sottoinsieme dei font nei PDF/SVG.
    logging.getLogger("fontTools").setLevel(logging.WARNING)
    logging.getLogger("matplotlib").setLevel(logging.WARNING)


def read_csv(path: Path, required: set[str]) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"CSV richiesto non trovato: {path}")
    df = pd.read_csv(path, sep=";", dtype=str, encoding="utf-8-sig", keep_default_na=False)
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Colonne mancanti in {path.name}: {sorted(missing)}")
    return df


def as_num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _finite_numeric_max(frames: list[pd.DataFrame], columns: list[str]) -> float:
    """Massimo finito condiviso tra più dataframe/colonne; restituisce zero se vuoti."""
    maxima: list[float] = []
    for frame in frames:
        for column in columns:
            if column not in frame.columns:
                continue
            values = pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)
            finite = values[np.isfinite(values)]
            if finite.size:
                maxima.append(float(finite.max()))
    return max(maxima, default=0.0)


def compute_global_percentage_scale(dataset_dir: Path) -> float:
    """Scala unica per tutte le percentuali di Blocco 2 (slope) e Blocco 3 (barre)."""
    percentage_columns = [
        "Percentuale_Rosso", "Percentuale_Arancione", "Percentuale_Totale"
    ]
    b2 = read_csv(dataset_dir / "B2_condizioni_visive.csv", {"Numero", *percentage_columns})
    b3_long = read_csv(dataset_dir / "B3_confronto_atenei_long.csv", {"Numero", *percentage_columns})
    maximum = _finite_numeric_max([b2, b3_long], percentage_columns)
    return max(1.0, maximum * 1.12)


def _worst_condition_contributions(df: pd.DataFrame, metric: str) -> tuple[dict[str, float], int]:
    """Contributi frazionari degli atenei alla condizione peggiore per una metrica."""
    metric_columns = {"totale": "Totale", "rosso": "Rosso", "arancione": "Arancione"}
    if metric not in metric_columns:
        raise ValueError(f"Metrica classifica non supportata: {metric!r}")
    prefix = metric_columns[metric]
    value_columns = {condition: f"{prefix}_{condition}_pct" for condition in CONDITIONS}
    missing = set(value_columns.values()) - set(df.columns)
    if missing:
        raise ValueError(f"Colonne necessarie alla classifica mancanti: {sorted(missing)}")

    contributions = {condition: 0.0 for condition in CONDITIONS}
    tie_count = 0
    for _, row in df.iterrows():
        values = {
            condition: as_num(row[column], math.nan)
            for condition, column in value_columns.items()
        }
        valid_values = {condition: value for condition, value in values.items() if math.isfinite(value)}
        if not valid_values:
            continue
        maximum = max(valid_values.values())
        winners = [
            condition for condition, value in valid_values.items()
            if math.isclose(value, maximum, rel_tol=0.0, abs_tol=1e-10)
        ]
        if len(winners) > 1:
            tie_count += 1
        share = 1.0 / len(winners)
        for condition in winners:
            contributions[condition] += share
    return contributions, tie_count


def compute_global_horizontal_scale(dataset_dir: Path) -> float:
    """Scala x unica per le tre classifiche delle condizioni del Blocco 3."""
    df = read_csv(dataset_dir / "B3_confronto_atenei.csv", {"Numero", "Ateneo"})
    maxima = []
    for metric in ("totale", "rosso", "arancione"):
        contributions, _ = _worst_condition_contributions(df, metric)
        maxima.append(max(contributions.values(), default=0.0))
    return max(1.0, max(maxima, default=0.0) * 1.20)


def prepare_style() -> None:
    plt.rcParams.update({
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "axes.edgecolor": "#333333",
        "axes.labelcolor": "#222222",
        "text.color": "#222222",
        "xtick.color": "#333333",
        "ytick.color": "#333333",
        "font.family": "DejaVu Sans",
        "font.size": 9,
        "axes.titlesize": 13,
        "axes.labelsize": 9,
        "legend.fontsize": 8,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        "savefig.facecolor": "white",
    })


def save_figure(fig: plt.Figure, out_dir: Path, stem: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for extension in ("png", "svg", "pdf"):
        kwargs = {"bbox_inches": "tight", "facecolor": "white"}
        if extension == "png":
            kwargs["dpi"] = 300
        fig.savefig(out_dir / f"{stem}.{extension}", **kwargs)
    plt.close(fig)
    LOG.info("Figura generata: %s", out_dir / stem)


def ordered_rows(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["_sort_id"] = pd.to_numeric(out["Numero"], errors="coerce")
    return out.sort_values(["_sort_id", "Numero"]).drop(columns="_sort_id")


def make_table_figure(df: pd.DataFrame, out_dir: Path, stem: str, title: str, note: str) -> None:
    display = df[["Categoria", "Numero_Occorrenze_Totali", "Numero_Universita_Interessate"]].copy()
    display.columns = ["Categoria", "Occorrenze totali", "Università interessate"]
    fig, ax = plt.subplots(figsize=(8.0, 2.5))
    ax.axis("off")
    ax.set_title(title, loc="left", pad=15, fontweight="bold")
    table = ax.table(
        cellText=display.values,
        colLabels=display.columns,
        cellLoc="center",
        colLoc="center",
        loc="center",
        colWidths=[0.35, 0.32, 0.33],
    )
    table.auto_set_font_size(False)
    table.set_fontsize(10)
    table.scale(1.0, 1.65)
    for (row, col), cell in table.get_celld().items():
        cell.set_edgecolor("#D0D0D0")
        if row == 0:
            cell.set_facecolor("#E8EDF2")
            cell.set_text_props(weight="bold", color="#1F2937")
        else:
            cell.set_facecolor("#FFFFFF" if row % 2 else "#F6F7F9")
            if col == 0:
                cell.set_text_props(weight="bold")
    fig.text(0.02, 0.035, note, ha="left", va="bottom", fontsize=8, color="#555555")
    save_figure(fig, out_dir, stem)


def plot_b1_bars(dataset_dir: Path, graph_dir: Path) -> None:
    df = read_csv(
        dataset_dir / "B1_dom_non_dom_tricromia.csv",
        {"Numero", "Ateneo", "Incluso_Analisi", "Rosso_DOM", "Arancione_DOM", "Rosso_SenzaDOM", "Arancione_SenzaDOM"},
    )
    df = ordered_rows(df[df["Incluso_Analisi"] == "SI"])
    if df.empty:
        raise ValueError("Blocco 1: nessun ateneo valido per la tricromia.")

    charts = [
        ("Rosso_DOM", "Criticità rosse – testi con associazione DOM affidabile", "B1_barre_DOM_rosse", SEVERITY_COLORS["Rosso"]),
        ("Arancione_DOM", "Criticità arancioni – testi con associazione DOM affidabile", "B1_barre_DOM_arancioni", SEVERITY_COLORS["Arancione"]),
        ("Rosso_SenzaDOM", "Segnalazioni rosse – testi senza associazione DOM affidabile", "B1_barre_senza_DOM_rosse", SEVERITY_COLORS["Rosso"]),
        ("Arancione_SenzaDOM", "Segnalazioni arancioni – testi senza associazione DOM affidabile", "B1_barre_senza_DOM_arancioni", SEVERITY_COLORS["Arancione"]),
    ]
    y_max_b1 = _finite_numeric_max([df], [chart[0] for chart in charts])
    shared_y_limit_b1 = max(1, int(y_max_b1 * 1.15) + 1)
    x = np.arange(len(df))
    labels = df["Numero"].tolist()
    for column, title, stem, color in charts:
        values = pd.to_numeric(df[column], errors="coerce").fillna(0).astype(int).to_numpy()
        fig, ax = plt.subplots(figsize=(max(18, len(df) * 0.34), 7.0))
        bars = ax.bar(x, values, color=color, edgecolor="#FFFFFF", linewidth=0.35, width=0.78)
        ax.bar_label(bars, labels=[str(v) for v in values], padding=2, fontsize=6.2, color="#333333")
        ax.set_title(title, loc="left", fontweight="bold", pad=14)
        ax.set_xlabel("Identificativo dell'ateneo")
        ax.set_ylabel("Numero di regioni OCR")
        ax.set_xticks(x, labels, rotation=90, fontsize=7)
        ax.set_ylim(0, shared_y_limit_b1)
        ax.grid(axis="y", color="#D9DDE2", linewidth=0.6, alpha=0.8)
        ax.set_axisbelow(True)
        ax.spines[["top", "right"]].set_visible(False)
        ax.text(0.995, 0.98, f"Atenei inclusi: {len(df)}", transform=ax.transAxes, ha="right", va="top", fontsize=8, color="#555555")
        save_figure(fig, graph_dir / "blocco_1", stem)

    dom = read_csv(dataset_dir / "B1_tabella_DOM.csv", {"Categoria", "Numero_Occorrenze_Totali", "Numero_Universita_Interessate"})
    non_dom = read_csv(dataset_dir / "B1_tabella_senza_DOM.csv", {"Categoria", "Numero_Occorrenze_Totali", "Numero_Universita_Interessate"})
    make_table_figure(dom, graph_dir / "blocco_1", "B1_tabella_DOM", "Tabella – criticità dei testi con associazione DOM affidabile", "Conteggi delle criticità confermate da associazione DOM affidabile nella condizione tricromatica.")
    make_table_figure(non_dom, graph_dir / "blocco_1", "B1_tabella_senza_DOM", "Tabella – segnalazioni dei testi senza associazione DOM affidabile", "Le segnalazioni (bordo verde) sono prive di associazione DOM affidabile e richiedono verifica manuale. Conteggio nella condizione tricromatica.")


def plot_heatmap(dataset_dir: Path, graph_dir: Path, measure_file: str, measure_name: str, stem: str) -> None:
    df = read_csv(dataset_dir / measure_file, {"Numero", "Ateneo", *CONDITIONS})
    df = ordered_rows(df)
    if df.empty:
        raise ValueError(f"Heatmap senza dati: {measure_file}")
    values = df[CONDITIONS].apply(pd.to_numeric, errors="coerce").fillna(0).astype(int).to_numpy()
    baseline = values[:, 0]
    categories = np.zeros_like(values, dtype=int)  # 0 stabile (grigio)
    for col in range(1, len(CONDITIONS)):
        delta = values[:, col] - baseline
        categories[:, col] = np.where(delta > 3, 1, np.where(delta < -3, 2, 0))
    color_map = {0: "#E5E7EB", 1: "#D55E00", 2: "#0072B2"}
    rgb = np.zeros((categories.shape[0], categories.shape[1], 3))
    for code, color in color_map.items():
        rgb[categories == code] = matplotlib.colors.to_rgb(color)

    fig_h = max(12.0, 0.28 * len(df))
    fig, ax = plt.subplots(figsize=(10.5, fig_h))
    ax.imshow(rgb, aspect="auto", interpolation="nearest")
    ax.set_title(f"Heatmap – {measure_name} nelle quattro condizioni visive", loc="left", fontweight="bold", pad=16)
    ax.set_xticks(np.arange(len(CONDITIONS)), CONDITIONS, fontsize=9)
    ylabels = [f"{n}" for n in df["Numero"]]
    ax.set_yticks(np.arange(len(df)), ylabels, fontsize=7.0)
    ax.set_xlabel("Condizione visiva")
    ax.set_ylabel("ID ateneo")
    ax.set_xticks(np.arange(-0.5, len(CONDITIONS), 1), minor=True)
    ax.set_yticks(np.arange(-0.5, len(df), 1), minor=True)
    ax.grid(which="minor", color="white", linewidth=1.2)
    ax.tick_params(which="minor", bottom=False, left=False)

    for row in range(len(df)):
        base = values[row, 0]
        for col in range(len(CONDITIONS)):
            count = values[row, col]
            if col == 0:
                annotation = str(count)
            else:
                delta = count - base
                annotation = f"{count}\n({delta:+d})"
            ax.text(col, row, annotation, ha="center", va="center", fontsize=6.2, color="#18212B", fontweight="medium")
    legend = [
        mpatches.Patch(color=color_map[0], label="Stabile: variazione da −3 a +3 occorrenze"),
        mpatches.Patch(color=color_map[1], label="Peggioramento: oltre +3 occorrenze"),
        mpatches.Patch(color=color_map[2], label="Miglioramento: meno di −3 occorrenze"),
    ]
    ax.legend(handles=legend, loc="upper center", bbox_to_anchor=(0.5, -0.045), ncol=1, frameon=False, fontsize=8)
    fig.subplots_adjust(bottom=0.15)
    fig.text(
        0.01, 0.012,
        "La soglia ±3 occorrenze è una fascia descrittiva intra-ateneo a parità di denominatore. "
        "Lo studio aggrega criticità DOM e senza associazione DOM affidabile.",
        ha="left", va="bottom", fontsize=7.5, color="#555555", wrap=True,
    )
    for spine in ax.spines.values():
        spine.set_visible(False)
    save_figure(fig, graph_dir / "blocco_2", stem)


def plot_slope_chart(dataset_dir: Path, graph_dir: Path, measure: str, title: str, stem: str, y_max_pct: float | None = None) -> None:
    """Disegna una slope chart con casi studio specifici per indicatore.

    B2_casi_studio.csv contiene tre insiemi indipendenti (Rosso, Arancione,
    Totale), ognuno con i propri casi A/B/C/D. Il grafico usa le percentuali
    normalizzate, lette dal dataset aggiornato. Non sono presenti controlli
    sui conteggi assoluti osservati al momento della selezione dei casi.
    """
    measure_columns = {
        "Rosso": ("Percentuale_Rosso", "Rosso"),
        "Arancione": ("Percentuale_Arancione", "Arancione"),
        "Totale": ("Percentuale_Totale", "Totale_Criticita"),
    }
    if measure not in measure_columns:
        raise ValueError(f"Indicatore slope chart non supportato: {measure!r}.")

    data = read_csv(
        dataset_dir / "B2_condizioni_visive.csv",
        {"Numero", "Ateneo", "Condizione", "Totale_Criticita", "Percentuale_Rosso", "Percentuale_Arancione", "Percentuale_Totale"},
    )
    data["Numero"] = data["Numero"].map(lambda value: str(value).strip().zfill(2))

    case_path = dataset_dir / "B2_casi_studio.csv"
    cases_all = read_csv(
        case_path,
        {"Indicatore", "Caso", "Numero", "Ateneo", "Razionale"},
    )
    cases = cases_all[cases_all["Indicatore"].str.strip().str.casefold() == measure.casefold()].copy()
    cases["Numero"] = cases["Numero"].map(lambda value: str(value).strip().zfill(2))

    expected_cases = {"A", "B", "C", "D"}
    if len(cases) != 4 or set(cases["Caso"]) != expected_cases or cases["Caso"].duplicated().any():
        raise ValueError(
            f"B2_casi_studio.csv: per {measure} devono essere presenti esattamente i quattro casi A, B, C e D."
        )

    metric_col, _ = measure_columns[measure]
    x = np.arange(4)
    fig, ax = plt.subplots(figsize=(10.5, 6.4))
    end_labels: list[tuple[str, float, str]] = []

    for case in sorted(cases.to_dict("records"), key=lambda row: row["Caso"]):
        number = case["Numero"]
        subset = data[data["Numero"] == number].copy()
        if len(subset) != 4 or set(subset["Condizione"]) != set(CONDITIONS):
            raise ValueError(f"Caso {case['Caso']} ID {number}: non sono presenti esattamente le quattro condizioni visive.")
        subset["_order"] = subset["Condizione"].map({name: index for index, name in enumerate(CONDITIONS)})
        subset = subset.sort_values("_order")

        y = pd.to_numeric(subset[metric_col], errors="coerce").to_numpy(dtype=float)
        if len(y) != 4 or not np.isfinite(y).all():
            raise ValueError(f"Percentuali mancanti/non valide per {measure}, caso {case['Caso']} ID {number}.")

        label = f"Caso {case['Caso']} · ID {number}"
        color = CASE_COLORS[case["Caso"]]
        marker = CASE_MARKERS[case["Caso"]]
        ax.plot(x, y, color=color, linewidth=2.4, marker=marker, markersize=8, label=label, zorder=3)
        end_labels.append((case["Caso"], float(y[-1]), color))

    # Spaziatura iterativa delle etichette a destra: impone almeno 1.2 punti
    # percentuali fra le posizioni finali quando la scala lo consente; la
    # conversione in coordinate display garantisce comunque separazione visiva.
    if y_max_pct is None:
        y_max_pct = compute_global_percentage_scale(dataset_dir)
    y_limit = max(1.0, float(y_max_pct))
    ax.set_ylim(0, y_limit)
    fig.canvas.draw()
    axis_box = ax.get_window_extent()
    min_gap_pp = 1.2
    px_per_pp = axis_box.height / y_limit if y_limit > 0 else 1.0
    min_gap_px = max(13.0, min_gap_pp * px_per_pp)
    label_items = sorted(end_labels, key=lambda item: (item[1], item[0]))
    display_positions = [float(ax.transData.transform((3.0, value))[1]) for _, value, _ in label_items]
    lower_bound = axis_box.y0 + 8.0
    upper_bound = axis_box.y1 - 8.0
    positions = []
    for display_y in display_positions:
        positions.append(max(display_y, positions[-1] + min_gap_px) if positions else max(display_y, lower_bound))
    if positions and positions[-1] > upper_bound:
        shift = positions[-1] - upper_bound
        positions = [value - shift for value in positions]
    for index in range(len(positions) - 2, -1, -1):
        positions[index] = min(positions[index], positions[index + 1] - min_gap_px)
    if positions and positions[0] < lower_bound:
        shift = lower_bound - positions[0]
        positions = [value + shift for value in positions]
    # Se quattro etichette non possono fisicamente rispettare 1.2 p.p. nella
    # scala condivisa, conserva comunque una distanza minima in pixel.
    if positions and positions[-1] > upper_bound:
        available = max(1.0, upper_bound - lower_bound)
        min_gap_px = min(min_gap_px, available / max(1, len(positions) - 1))
        positions = [lower_bound + i * min_gap_px for i in range(len(positions))]

    for (case_id, value, color), display_y in zip(label_items, positions):
        label_y = float(ax.transData.inverted().transform((axis_box.x1, display_y))[1])
        ax.annotate(
            f"{value:.1f}%", (3.0, value), xytext=(3.08, label_y), textcoords="data",
            va="center", ha="left", fontsize=8, color=color, fontweight="bold",
            arrowprops={"arrowstyle": "-", "color": color, "lw": 0.7, "alpha": 0.65},
            annotation_clip=False,
        )

    ax.set_xticks(x, CONDITIONS)
    ax.set_xlim(-0.15, 3.72)
    ax.set_ylabel("Regioni con criticità (% delle regioni comuni misurabili)")
    ax.set_xlabel("Condizione visiva")
    ax.set_title(title, loc="left", fontweight="bold", pad=14)
    ax.set_ylim(0, y_limit)
    ax.grid(axis="y", color="#D9DDE2", linewidth=0.7)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(loc="best", frameon=False)

    
    fig.text(0.01, 0.012,
                "Le criticità aggregate comprendono regioni con associazione DOM affidabile e regioni senza associazione DOM affidabile.",
                fontsize=8, color="#555555")
    save_figure(fig, graph_dir / "blocco_2", stem)


def plot_worst_horizontal(dataset_dir: Path, graph_dir: Path, metric: str, title: str, stem: str, x_max_horiz: float | None = None) -> None:
    """Classifica delle condizioni che risultano peggiori per ciascun ateneo.

    Ogni ateneo contribuisce complessivamente per una unità alla condizione
    (o alle condizioni) in cui raggiunge il massimo della metrica. In caso di
    pari merito, l'unità viene ripartita equamente tra le condizioni coinvolte:
    in questo modo il totale delle quattro barre coincide con il numero di
    atenei inclusi, senza introdurre una priorità arbitraria tra le visioni.
    """
    df = read_csv(dataset_dir / "B3_confronto_atenei.csv", {"Numero", "Ateneo"})
    if x_max_horiz is None:
        x_max_horiz = compute_global_horizontal_scale(dataset_dir)
    contributions, tie_count = _worst_condition_contributions(df, metric)

    values = np.array([contributions[c] for c in CONDITIONS], dtype=float)
    # Ordine decrescente per rendere immediatamente leggibile la classifica.
    order = np.argsort(values)

    labels = [
        CONDITION_LABELS.get(c.casefold(), c) if "CONDITION_LABELS" in globals() else c
        for c in CONDITIONS
    ]

    labels = [labels[i] for i in order]
    ordered_values = values[order]
    ordered_conditions = [CONDITIONS[i] for i in order]
    colors = [CONDITION_COLORS[c] for c in ordered_conditions]

    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    y = np.arange(len(ordered_conditions))
    bars = ax.barh(y, ordered_values, color=colors, edgecolor="white", linewidth=0.6, height=0.68)
    for bar, value in zip(bars, ordered_values):
        ax.text(value + max(0.12, len(df) * 0.006),
                bar.get_y() + bar.get_height() / 2,
                f"{value:.1f}", va="center", ha="left", fontsize=10, fontweight="bold")
    ax.set_yticks(y, labels, fontsize=10)
    ax.set_xlabel("Numero di atenei attribuiti alla condizione (contributi frazionari in caso di pari merito)")
    ax.set_ylabel("Condizione visiva con il valore più elevato")
    ax.set_title(title, loc="left", fontweight="bold", pad=14)
    ax.set_xlim(0, max(1.0, float(x_max_horiz)))
    ax.grid(axis="x", color="#D9DDE2", linewidth=0.7)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    note = (f"Atenei inclusi: {len(df)}. "
            f"Pari merito ripartiti equamente: {tie_count}. "
            "La somma delle quattro barre equivale al numero di atenei.")
    fig.subplots_adjust(bottom=0.18)
    fig.text(0.01, 0.01, note, ha="left", va="bottom", fontsize=8, color="#555555")
    save_figure(fig, graph_dir / "blocco_3", stem)



def plot_condition_vertical(dataset_dir: Path, graph_dir: Path, condition: str, y_max_pct: float | None = None) -> None:
    df = read_csv(dataset_dir / "B3_confronto_atenei_long.csv", {"Numero", "Ateneo", "Condizione", "Totale_Criticita", "Percentuale_Totale"})
    df = df[df["Condizione"] == condition].copy()
    df = ordered_rows(df)
    if df.empty:
        LOG.warning("Nessun dato per grafico verticale %s", condition)
        return
    values = pd.to_numeric(df["Percentuale_Totale"], errors="coerce").fillna(0).to_numpy()
    x = np.arange(len(df))
    fig, ax = plt.subplots(figsize=(max(18, len(df) * 0.34), 7.0))
    ax.bar(x, values, color=CONDITION_COLORS[condition], width=0.78, edgecolor="white", linewidth=0.35)
    ax.set_title(f"Confronto tra atenei – criticità complessive nella condizione {condition}", loc="left", fontweight="bold", pad=14)
    ax.set_xlabel("Identificativo dell'ateneo")
    ax.set_ylabel("Regioni con criticità (% delle regioni comuni misurabili)")
    ax.set_xticks(x, df["Numero"].tolist(), rotation=90, fontsize=7)
    if y_max_pct is None:
        y_max_pct = compute_global_percentage_scale(dataset_dir)
    ax.set_ylim(0, max(1.0, float(y_max_pct)))
    ax.grid(axis="y", color="#D9DDE2", linewidth=0.7)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    save_figure(fig, graph_dir / "blocco_3", f"B3_barre_verticali_{condition.lower()}")


def main() -> int:
    configure_logging()
    parser = argparse.ArgumentParser(description="Genera grafici e tabelle visive dei tre blocchi della tesi.")
    parser.add_argument("--dataset-dir", type=Path, default=Path("05_risultati_ricerca/dataset"))
    parser.add_argument("--output-dir", type=Path, default=Path("05_risultati_ricerca/grafici"))
    parser.add_argument("--blocco", choices=["1", "2", "3", "tutti"], default="tutti")
    args = parser.parse_args()
    prepare_style()
    try:
        blocks = {"1", "2", "3"} if args.blocco == "tutti" else {args.blocco}
        y_max_pct = compute_global_percentage_scale(args.dataset_dir) if blocks.intersection({"2", "3"}) else None
        x_max_horiz = compute_global_horizontal_scale(args.dataset_dir) if "3" in blocks else None
        if "1" in blocks:
            plot_b1_bars(args.dataset_dir, args.output_dir)
        if "2" in blocks:
            plot_heatmap(args.dataset_dir, args.output_dir, "B2_heatmap_rosso.csv", "criticità rosse", "B2_heatmap_rosse")
            plot_heatmap(args.dataset_dir, args.output_dir, "B2_heatmap_arancione.csv", "criticità arancioni", "B2_heatmap_arancioni")
            plot_heatmap(args.dataset_dir, args.output_dir, "B2_heatmap_totale.csv", "criticità complessive (rosso + arancione)", "B2_heatmap_totale")
            plot_slope_chart(args.dataset_dir, args.output_dir, "Rosso", "Slope chart – andamento delle criticità rosse nei quattro casi studio", "B2_slope_chart_rosse", y_max_pct)
            plot_slope_chart(args.dataset_dir, args.output_dir, "Arancione", "Slope chart – andamento delle criticità arancioni nei quattro casi studio", "B2_slope_chart_arancioni", y_max_pct)
            plot_slope_chart(args.dataset_dir, args.output_dir, "Totale", "Slope chart – andamento delle criticità complessive nei quattro casi studio", "B2_slope_chart_totale", y_max_pct)
        if "3" in blocks:
            plot_worst_horizontal(args.dataset_dir, args.output_dir, "totale", "Classifica delle condizioni visive con più criticità complessive", "B3_classifica_condizioni_totale", x_max_horiz)
            plot_worst_horizontal(args.dataset_dir, args.output_dir, "rosso", "Classifica delle condizioni visive con più criticità rosse", "B3_classifica_condizioni_rosso", x_max_horiz)
            plot_worst_horizontal(args.dataset_dir, args.output_dir, "arancione", "Classifica delle condizioni visive con più criticità arancioni", "B3_classifica_condizioni_arancione", x_max_horiz)
            for condition in CONDITIONS:
                plot_condition_vertical(args.dataset_dir, args.output_dir, condition, y_max_pct)
        LOG.info("Generazione grafici completata: %s", args.output_dir.resolve())
        return 0
    except Exception as exc:
        LOG.exception("Generazione grafici non completata: %s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
