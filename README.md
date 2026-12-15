# Progetto di tesi – Accessibilità cromatica delle homepage delle università statali italiane

## Titolo della ricerca

**Analisi dei criteri progettuali e normativi sull'accessibilità per utenti daltonici dei siti web delle università italiane**

Il progetto analizza le homepage dei siti istituzionali delle università statali italiane attraverso un flusso automatizzato e riproducibile. L'obiettivo è studiare il contrasto cromatico del testo così come viene effettivamente visualizzato nello screenshot, confrontando la condizione di tricromia con le simulazioni di protanopia, deuteranopia e tritanopia.

La pipeline combina due livelli di osservazione complementari:

- **Analisi visiva raster:** individua le regioni testuali tramite OCR e stima il contrasto sui pixel dello screenshot. Questo consente di includere anche testi su fotografie, gradienti, banner e altri sfondi non uniformi.
- **Analisi strutturale DOM/CSS:** recupera, durante la stessa acquisizione, le informazioni disponibili sui testi della pagina (coordinate, dimensioni, peso tipografico, colore e altri metadati). Le informazioni vengono associate alle regioni OCR quando il testo e la geometria consentono un collegamento sufficientemente affidabile.

L'unità di analisi utilizzata nei report è la **regione OCR**: una regione candidata testuale individuata dal sistema, non necessariamente una singola parola, un carattere o un nodo HTML. Una frase può essere contenuta in una regione oppure essere suddivisa in più regioni.

Il progetto è organizzato in cinque moduli, realizzati attraverso sei script Python. I moduli 1–4 costruiscono i dati e le diagnostiche; il Modulo 5 prepara i dataset di ricerca e genera le figure dei tre blocchi di analisi.

---

## Struttura del repository

Tutti i comandi riportati in questo README devono essere eseguiti dalla **cartella principale del progetto**, cioè quella che contiene i sei script Python.

```text
Progetto_Tesi/
│
├── 01_estrazione/
│   └── elenco_universita_statali.csv
│
├── 02_acquisizione/
│   ├── screenshot_universita/
│   ├── metadati_testo_dom_css/
│   ├── report_acquisizione_unificata.csv
│   └── report_acquisizione_unificata.meta.json
│
├── 03_simulazione/
│   ├── simulazione_vista_daltonismo/
│   │   ├── protanopia/
│   │   ├── deuteranopia/
│   │   └── tritanopia/
│   ├── report_simulazione.csv
│   └── report_simulazione.meta.json
│
├── 04_analisi_contrasto/
│   ├── tricromia/
│   ├── protanopia/
│   ├── deuteranopia/
│   ├── tritanopia/
│   ├── _regioni_json/
│   ├── _ocr_review/
│   ├── report_contrasto.csv
│   └── report_contrasto.meta.json
│
├── 05_risultati_ricerca/
│   ├── dataset/
│   └── grafici/
│       ├── blocco_1/
│       ├── blocco_2/
│       └── blocco_3/
│
├── estrai_universita_statali.py
├── acquisizione_screenshot_metadati.py
├── simulazione_vista_daltonismo.py
├── analisi_contrasto_wcag.py
├── prepara_dataset_ricerca.py
├── genera_grafici_tesi.py
└── README.md
```

La struttura numerata riflette l'ordine logico della ricerca. I file grezzi, i registri operativi, le diagnostiche e i risultati statistici restano separati, così da rendere più semplice la consultazione e la riproducibilità.

---

# Modulo 1 – Estrazione del campione universitario

**Script:** `estrai_universita_statali.py`

### Obiettivo

Definire il perimetro del campione attraverso l'estrazione dell'elenco delle università statali italiane e dei relativi siti istituzionali. Il Ministero dell'Università e della Ricerca (MUR) costituisce la fonte primaria per individuare gli atenei; il portale CRUI viene utilizzato come fonte complementare per integrare le informazioni mancanti, in particolare gli indirizzi.

Lo script normalizza le denominazioni e gli URL, elimina i duplicati sulla base del dominio identificativo e applica le correzioni previste dal progetto. L'ordinamento e la numerazione che verrà attribuita agli atenei nei moduli successivi dipendono dall'ordine del CSV prodotto.

### Input

Non sono richiesti file locali. Lo script consulta le pagine istituzionali MUR e CRUI.

### Output

```text
01_estrazione/
└── elenco_universita_statali.csv
```

Il CSV contiene le colonne:

- `Nome`: denominazione dell'ateneo;
- `Indirizzo`: indirizzo postale;
- `Sito_Web`: URL istituzionale utilizzato per l'acquisizione.

### Librerie principali

- `requests`: richieste HTTP;
- `BeautifulSoup` (`beautifulsoup4`): parsing delle pagine HTML;
- `pandas`: organizzazione, ordinamento ed esportazione dei dati.

### Esecuzione

```powershell
python .\estrai_universita_statali.py
```

---

# Modulo 2 – Acquisizione simultanea degli screenshot e dei metadati DOM/CSS

**Script:** `acquisizione_screenshot_metadati.py`

### Obiettivo

Acquisire per ogni ateneo sia la prova visiva della homepage sia le informazioni strutturali sui testi presenti nella pagina. Screenshot e metadati vengono raccolti durante la stessa sessione di navigazione automatizzata, così da ridurre le differenze temporali che potrebbero verificarsi visitando il sito in due momenti distinti.

Il browser viene controllato tramite Playwright/Chromium. La procedura gestisce il caricamento della pagina, i banner cookie e i contenuti dinamici, quindi salva lo screenshot e raccoglie i metadati testuali accessibili dal DOM/CSS. Nei metadati sono documentati, tra gli altri elementi, contenuto testuale, coordinate, dimensioni e peso del carattere, colori e informazioni relative agli elementi Shadow DOM accessibili.

La larghezza di acquisizione è impostata a 1920 pixel per mantenere una base visiva comune tra gli atenei. La procedura di screenshot può utilizzare le strategie di acquisizione e ricomposizione previste dal modulo, con verifiche sulla completezza della pagina.

**Caso specifico – Università degli Studi di Salerno (ID 48).** Per questo ateneo è integrata una procedura dedicata che attiva lo scorrimento effettivo della pagina, la cattura di viewport sovrapposte e la ricomposizione dei tasselli. La procedura verifica la copertura verticale e la presenza del footer. È attivata esclusivamente per l'ID 48/dominio `unisa.it`; per gli altri atenei resta attivo il percorso di acquisizione standard.

### Input

```text
01_estrazione/elenco_universita_statali.csv
```

### Output

```text
02_acquisizione/
├── screenshot_universita/
│   └── <NN>_<slug>.png
├── metadati_testo_dom_css/
│   └── <NN>_<slug>.json
├── report_acquisizione_unificata.csv
└── report_acquisizione_unificata.meta.json
```

- Gli screenshot PNG sono i dati visivi di partenza per la simulazione e per l'analisi raster.
- I JSON individuali conservano i metadati testuali e geometrici recuperati dal DOM/CSS.
- `report_acquisizione_unificata.csv` è l'unico registro tabellare del modulo: documenta esiti, tempi, dimensioni, file e informazioni operative per ciascun ateneo.
- `report_acquisizione_unificata.meta.json` è il manifest dell'esecuzione: raccoglie parametri, versioni software, timestamp, totali e informazioni utili alla riproducibilità.

Il modulo non produce report CSV separati per screenshot e metadati: i relativi dati sono raccolti nel report unificato.

### Librerie principali

- `playwright`: automazione di Chromium e interrogazione del DOM;
- `pandas`: gestione del registro CSV;
- `Pillow`: gestione, ricomposizione e salvataggio degli screenshot;
- librerie standard Python per JSON, hash, timestamp e tracciabilità.

### Esecuzione

```powershell
python .\acquisizione_screenshot_metadati.py
```

Per il recupero incrementale del solo ID 48, quando il CSV master completo è già presente, è disponibile la modalità dedicata del modulo:

```powershell
python .\acquisizione_screenshot_metadati.py --filter-ateneo "Università degli Studi di Salerno" --merge-existing-report
```

La modalità incrementale aggiorna il record di Salerno senza sostituire le righe degli altri atenei. Prima di utilizzarla, è opportuno conservare una copia di sicurezza del CSV e del manifest esistenti.

---

# Modulo 3 – Simulazione delle condizioni di deficit della visione dei colori

**Script:** `simulazione_vista_daltonismo.py`

### Obiettivo

Generare, a partire dagli screenshot originali, tre versioni simulate delle homepage, corrispondenti a protanopia, deuteranopia e tritanopia. La condizione originale viene indicata come **tricromia** e costituisce il riferimento per i confronti successivi.

La simulazione utilizza il modello di Machado, Oliveira e Fernandes (2009), implementato attraverso la libreria `daltonlens`, con supporto NumPy previsto dal codice. Le trasformazioni sono applicate in modo coerente alle immagini di partenza. Per contenere l'utilizzo della memoria, le immagini possono essere elaborate a porzioni.

Le immagini simulate sono utilizzate dal Modulo 4 per ripetere la misurazione del contrasto sulle stesse coordinate OCR individuate nell'immagine originale.

### Input

- `02_acquisizione/report_acquisizione_unificata.csv`;
- immagini PNG in `02_acquisizione/screenshot_universita/`.

### Output

```text
03_simulazione/
├── simulazione_vista_daltonismo/
│   ├── protanopia/
│   ├── deuteranopia/
│   └── tritanopia/
├── report_simulazione.csv
└── report_simulazione.meta.json
```

Il report CSV documenta l'esito della simulazione per ciascun ateneo e per ciascuna condizione. Il manifest JSON conserva i parametri del modello, la severità, le versioni software, i timestamp e le informazioni di integrità dei file.

### Librerie principali

- `daltonlens`: modello di simulazione;
- `numpy`: elaborazione numerica e trasformazioni dei pixel;
- `Pillow`: lettura e scrittura delle immagini;
- `pandas`: report tabellari.

### Esecuzione

```powershell
python .\simulazione_vista_daltonismo.py
```

---

# Modulo 4 – Rilevazione OCR, associazione DOM/CSS e stima del contrasto WCAG

**Script:** `analisi_contrasto_wcag.py`

### Obiettivo

Il Modulo 4 costituisce il nucleo diagnostico della pipeline. Individua le regioni testuali negli screenshot, stima il rapporto di contrasto tra testo e sfondo e classifica le segnalazioni per ciascuna delle quattro condizioni visive: tricromia, protanopia, deuteranopia e tritanopia.

Il testo viene individuato tramite PaddleOCR. Le coordinate delle regioni rilevate sull'immagine originale vengono riutilizzate sulle tre immagini simulate: in questo modo il confronto tra condizioni visive riguarda le stesse regioni e non dipende da una nuova localizzazione OCR su ciascuna immagine.

Successivamente, le regioni OCR vengono associate ai metadati raccolti dal Modulo 2. Quando l'associazione testuale e geometrica è sufficientemente affidabile, il modulo recupera le informazioni tipografiche per distinguere testo normale e testo grande secondo le soglie WCAG 1.4.3. Le associazioni dirette e quelle tramite proxy tipografici giudicati affidabili confluiscono nella categoria DOM associata.

### Come viene stimato il contrasto su sfondi non uniformi

Quando il testo si trova sopra fotografie, gradienti o texture, il codice non calcola la luminanza media dell'intera area e non usa il minimo assoluto del contrasto. Per ogni regione OCR:

1. delimita un ritaglio locale attorno al testo e converte i valori sRGB in luminanza relativa lineare;
2. stima la polarità del testo (più scuro o più chiaro dello sfondo) attraverso la distribuzione delle luminanze nella regione;
3. individua il nucleo dei tratti del carattere con operatori morfologici;
4. stima il foreground con un percentile del nucleo dei tratti (10° percentile per testo scuro, 90° per testo chiaro);
5. ricostruisce localmente lo sfondo sottostante ai tratti tramite inpainting Telea, con un fallback morfologico se necessario;
6. calcola i rapporti di contrasto locali e assume la **mediana dei rapporti locali** come valore principale usato per la classificazione.

I percentili 10 e 90 dei rapporti locali vengono conservati come indicatori della variabilità interna della regione. La mediana è quindi il valore principale del sistema; non corrisponde né a una media globale né al minimo assoluto. Nei casi in cui i tratti non siano distinguibili con sufficiente affidabilità o la regione risulti troppo testurizzata, il modulo può classificare la misura come ambigua o non misurabile.

Questa è una stima raster operativa per lo screening delle homepage: non equivale a una certificazione automatica di conformità WCAG, soprattutto nei casi con sfondi molto complessi o testo non associato al DOM.

### Classificazione e rappresentazione visiva

Il criterio di riferimento è WCAG 2.1 – Success Criterion 1.4.3 (Contrasto minimo):

- **Rosso – CR < 3:1:** segnalazione severa, indipendente dalla distinzione tra testo normale e grande. La natura del contenuto rilevato e l'eventuale applicabilità delle eccezioni normative richiedono comunque interpretazione.
- **Arancione – 3:1 ≤ CR < 4,5:1:** per il testo associato al DOM e classificato come normale costituisce una criticità rispetto alla soglia 4,5:1. Il testo grande può rispettare la soglia 3:1 e non viene segnalato come testo normale.
- **Bordo verde:** indica che la regione OCR non ha ottenuto un'associazione DOM/CSS sufficientemente affidabile. In questo caso la dimensione tipografica non è nota con certezza; l'arancione è una segnalazione potenziale da verificare manualmente. Anche una regione rossa senza associazione va interpretata tenendo conto della possibilità di falsi positivi OCR o di contenuti non soggetti al requisito.

La classificazione del testo grande segue la regola tipografica: dimensione almeno 24 CSS px, oppure almeno 18,67 CSS px con peso tipografico bold (corrispondenti a 18 pt oppure 14 pt in grassetto).

### Input

- `02_acquisizione/report_acquisizione_unificata.csv`;
- screenshot originali in `02_acquisizione/screenshot_universita/`;
- metadati DOM/CSS in `02_acquisizione/metadati_testo_dom_css/`;
- simulazioni in `03_simulazione/simulazione_vista_daltonismo/`;
- `03_simulazione/report_simulazione.csv`.

### Output

```text
04_analisi_contrasto/
├── tricromia/
├── protanopia/
├── deuteranopia/
├── tritanopia/
├── _regioni_json/
│   └── <dettaglio_per_ateneo>.json
├── _ocr_review/
│   └── <immagini_di_revisione>.png
├── report_contrasto.csv
└── report_contrasto.meta.json
```

Le quattro cartelle contengono le immagini diagnostiche con gli overlay. `_regioni_json/` conserva i dettagli regione per regione, inclusi esito OCR, associazione DOM, stima del contrasto e classificazione. `_ocr_review/` contiene immagini utili alla revisione dei risultati OCR. Il CSV riassume i conteggi per ateneo e condizione; il JSON descrive parametri, versioni, esiti e informazioni di batch.

### Librerie principali

- `paddleocr` e `paddlepaddle`: rilevazione e riconoscimento del testo;
- `opencv-python-headless` (`cv2`): operazioni morfologiche e inpainting locale;
- `numpy`: calcolo della luminanza e dei rapporti di contrasto;
- `Pillow`: lettura delle immagini e applicazione degli overlay;
- `pandas`: report tabellari.

### Esecuzione

```powershell
python .\analisi_contrasto_wcag.py
```

Per un controllo sintetico del funzionamento delle principali procedure, il modulo mette a disposizione il self-test:

```powershell
python .\analisi_contrasto_wcag.py --self-test
```

---

# Modulo 5 – Preparazione dei dataset e generazione dei grafici

Il Modulo 5 è suddiviso in due script, per separare la preparazione dei dati dalla loro rappresentazione grafica.

## Modulo 5A – Preparazione dei dataset di ricerca

**Script:** `prepara_dataset_ricerca.py`

### Obiettivo

Leggere i report dei Moduli 2, 3 e 4 e i JSON granulari del Modulo 4, verificare la coerenza degli input e aggregare le informazioni necessarie per i tre blocchi di ricerca. Non esegue nuovamente OCR, simulazioni o calcoli del contrasto: rielabora i risultati già prodotti.

Il modulo distingue i dati validi per il Blocco 1 da quelli utilizzabili nei confronti tra condizioni visive. Per i Blocchi 2 e 3 utilizza le regioni OCR misurabili in tutte e quattro le condizioni, così il confronto intra-ateneo non cambia base di osservazione tra una condizione e l'altra.

### Input

- `02_acquisizione/report_acquisizione_unificata.csv`;
- `03_simulazione/report_simulazione.csv`;
- `04_analisi_contrasto/report_contrasto.csv` e `report_contrasto.meta.json`;
- JSON individuali in `04_analisi_contrasto/_regioni_json/`.

Il modulo controlla la coerenza tra atenei, nomi file e hash SHA-256 dei diversi passaggi. Gli input incoerenti vengono esclusi dai dataset finali per impostazione predefinita e documentati nel report di validazione.

### Output principali

```text
05_risultati_ricerca/dataset/
├── 00_validazione_dataset.csv
├── 00_validazione_dataset.json
├── B1_dom_non_dom_tricromia.csv
├── B1_tabella_DOM.csv
├── B1_tabella_senza_DOM.csv
├── B2_condizioni_visive.csv
├── B2_heatmap_rosso.csv
├── B2_heatmap_arancione.csv
├── B2_heatmap_totale.csv
├── B2_differenze_heatmap.csv
├── B2_casi_studio.csv
├── B3_confronto_atenei.csv
├── B3_confronto_atenei_long.csv
├── legenda_atenei.csv
├── dizionario_dati_modulo5.md
└── manifest_dataset_ricerca.json
```

I file CSV sono organizzati per blocco. `legenda_atenei.csv` è il riferimento da utilizzare per associare gli ID dei grafici ai nomi degli atenei; `00_validazione_dataset.csv` e il relativo JSON documentano inclusioni ed esclusioni; `dizionario_dati_modulo5.md` descrive unità di conteggio, indicatori e denominatori.

### Selezione dei casi studio per le slope chart

La selezione dei casi A, B e C è definita manualmente nel codice attraverso la costante `CASE_STUDY_SELECTION`. Per ciascun indicatore vengono scelti tre atenei distinti:

- Rosso: ID 61, 54 e 31;
- Arancione: ID 42, 27 e 03;
- Totale (rosso + arancione): ID 42, 27 e 03.

La selezione degli ID è una scelta metodologica della ricerca. I valori mostrati dalle slope chart vengono letti dinamicamente dai dataset correnti: non vengono imposti conteggi attesi che possano interrompere future elaborazioni se i risultati cambiano.

### Librerie principali

- `pandas`: lettura, aggregazione e scrittura dei dataset CSV;
- librerie standard Python (`json`, `hashlib`, `pathlib`, `datetime`, ecc.): lettura dei JSON, controlli di integrità e manifest.

### Esecuzione

```powershell
python .\prepara_dataset_ricerca.py
```

## Modulo 5B – Generazione delle figure

**Script:** `genera_grafici_tesi.py`

### Obiettivo

Leggere i CSV prodotti dal Modulo 5A e generare automaticamente le tabelle e i grafici dei tre blocchi. La separazione consente di aggiornare le figure senza ripetere l'analisi dei dati, oppure di generare un singolo blocco quando necessario.

### Input

CSV in `05_risultati_ricerca/dataset/`.

### Output

```text
05_risultati_ricerca/grafici/
├── blocco_1/
├── blocco_2/
└── blocco_3/
```

Ogni figura viene esportata in tre formati: PNG a 300 DPI per l'inserimento rapido in documenti e presentazioni, SVG per la modifica vettoriale e PDF per la stampa.

### Figure generate

**Blocco 1 – Tricromia e associazione DOM/CSS**

- tabelle riepilogative delle criticità dei testi con associazione DOM affidabile e senza associazione DOM affidabile;
- grafici a barre per segnalazioni rosse e arancioni, separando i due gruppi.

**Blocco 2 – Confronto intra-ateneo**

- heatmap delle segnalazioni rosse, arancioni e complessive;
- slope chart delle segnalazioni rosse, arancioni e complessive, con tre selezioni A/B/C autonome per ciascun indicatore.

**Blocco 3 – Confronto inter-ateneo**

- quattro grafici a barre verticali, uno per ciascuna condizione: tricromia, protanopia, deuteranopia e tritanopia;
- tre grafici a barre orizzontali che mostrano la condizione peggiore per ciascun ateneo: totale, solo rosso e solo arancione. In caso di pari merito, il contributo viene ripartito equamente tra le condizioni interessate.

### Librerie principali

- `pandas` e `numpy`: gestione dei dati e calcoli;
- `matplotlib`: tabelle e grafici, esportati in PNG, SVG e PDF.

### Esecuzione

```powershell
# Tutti i blocchi
python .\genera_grafici_tesi.py --blocco tutti

# Un solo blocco
python .\genera_grafici_tesi.py --blocco 1
python .\genera_grafici_tesi.py --blocco 2
python .\genera_grafici_tesi.py --blocco 3
```

---

# Logica dei tre blocchi di analisi

## Blocco 1 – Criticità nella tricromia e associazione DOM/CSS

Il primo blocco considera la sola condizione di tricromia e distingue le regioni OCR con associazione DOM/CSS affidabile da quelle senza associazione affidabile.

- **Rosso:** regioni con rapporto di contrasto inferiore a 3:1. Il valore è inferiore alla soglia prevista anche per il testo grande; resta comunque necessario verificare che la regione individuata sia effettivamente testo soggetto al criterio.
- **Arancione DOM:** regioni nella fascia 3:1–4,5:1 associate a testo classificato come normale, per il quale è richiesta la soglia 4,5:1.
- **Arancione senza DOM affidabile:** segnalazioni potenziali; la dimensione tipografica non è risolta e deve essere verificata manualmente.

Le tabelle riportano il numero totale di regioni segnalate e il numero di atenei interessati. I grafici mostrano la distribuzione per ID universitario.

## Blocco 2 – Confronto intra-ateneo nelle quattro condizioni

Il secondo blocco confronta, all'interno di ciascun ateneo, le regioni OCR comuni e misurabili in tricromia, protanopia, deuteranopia e tritanopia.

- Le heatmap mostrano i conteggi assoluti. Per le celle delle simulazioni, la differenza rispetto alla tricromia viene rappresentata con una tolleranza descrittiva di ±3 occorrenze: grigio per variazioni contenute, rosso per aumenti superiori a 3 e blu per diminuzioni inferiori a −3. Questa è una convenzione di visualizzazione, non un test statistico.
- Le slope chart dei tre indicatori (rosso, arancione e totale) rappresentano le percentuali sulle regioni comuni misurabili dell'ateneo. I casi A/B/C sono selezionati separatamente per ciascun indicatore.

## Blocco 3 – Confronto inter-ateneo normalizzato

Il terzo blocco confronta le università tramite percentuali calcolate dividendo le regioni segnalate per il numero di regioni OCR comuni e misurabili in tutte e quattro le condizioni. La normalizzazione riduce l'effetto della diversa quantità di regioni testuali rilevate nelle homepage, rendendo il confronto più comparabile; non elimina tutte le differenze di struttura o contenuto tra i siti.

I quattro grafici verticali confrontano gli atenei all'interno di ciascuna condizione visiva. I tre grafici orizzontali sintetizzano, per ciascun indicatore (totale, rosso, arancione), quale condizione presenta la percentuale più alta per ogni ateneo. Il numero rappresentato nelle barre è il numero di atenei attribuiti alla condizione, con ripartizione frazionaria dei pari merito: non è il numero di violazioni.

---

# Note metodologiche e limiti di interpretazione

1. **Screening, non certificazione:** il progetto misura e segnala criticità di contrasto sulle homepage acquisite, ma non costituisce una certificazione automatica di conformità WCAG né una valutazione completa di tutti i criteri di accessibilità.
2. **OCR:** l'OCR può produrre falsi positivi o non riconoscere alcune regioni. Il filtro anti-icone riduce il rumore ma non garantisce una classificazione perfetta di ogni elemento.
3. **Associazione DOM:** “senza DOM affidabile” significa che l'associazione tipografica non è stata risolta con sufficiente affidabilità; non dimostra che il testo sia assente dal DOM.
4. **Testo non-DOM e arancione:** le regioni arancioni senza associazione DOM affidabile richiedono un controllo manuale della dimensione e della natura del contenuto. Loghi, testi decorativi e altri casi esclusi dal criterio vanno interpretati separatamente.
5. **Sfondi non uniformi:** la mediana dei rapporti locali è la stima principale utilizzata dal codice. I percentili 10 e 90 descrivono la variabilità; la stima può essere meno affidabile in aree fortemente testurizzate o con sfondi molto complessi.
6. **Simulazioni:** le trasformazioni di Machado sono simulazioni modellistiche delle condizioni di deficit della visione dei colori; non rappresentano integralmente la variabilità dell'esperienza individuale.
7. **Denominatori:** i confronti dei Blocchi 2 e 3 utilizzano le regioni OCR misurabili in tutte e quattro le condizioni, così da mantenere una base comune. Le percentuali rappresentano incidenza di regioni OCR, non percentuale di parole, caratteri o di tutto il contenuto testuale del sito.
8. **Eccezioni WCAG:** la presenza di una regione con contrasto insufficiente non basta, da sola, a stabilire una violazione normativa: occorre considerare la natura e la funzione del contenuto, oltre alle eccezioni previste dal criterio.

---

# Ambiente Python e dipendenze

Le librerie sono indicate anche all'interno dei singoli moduli. Per predisporre un ambiente completo, installare le dipendenze utilizzate dalla pipeline:

```powershell
python -m pip install pandas requests beautifulsoup4 playwright pillow numpy daltonlens opencv-python-headless paddleocr matplotlib
python -m pip install paddlepaddle
python -m playwright install chromium
```

La distribuzione di `paddlepaddle` deve essere compatibile con il sistema operativo e con l'eventuale accelerazione hardware disponibile. Per un ambiente GPU, utilizzare la build PaddlePaddle compatibile con la propria versione CUDA; per un'esecuzione CPU, installare la build CPU.

# Riproducibilità e ordine di esecuzione

Per eseguire l'intera pipeline dalla cartella principale:

```powershell
python .\estrai_universita_statali.py
python .\acquisizione_screenshot_metadati.py
python .\simulazione_vista_daltonismo.py
python .\analisi_contrasto_wcag.py
python .\prepara_dataset_ricerca.py
python .\genera_grafici_tesi.py --blocco tutti
```

I Moduli 2–5 utilizzano i percorsi predefiniti della struttura numerata. Se gli output sono già presenti e validati, non è necessario rieseguire l'intera pipeline per aggiornare i risultati del Modulo 5: è possibile rilanciare soltanto `prepara_dataset_ricerca.py` e `genera_grafici_tesi.py`, dopo aver verificato che gli input dei Moduli 2, 3 e 4 siano quelli desiderati.

Per conservare la tracciabilità scientifica, si raccomanda di archiviare insieme ai risultati i report CSV, i manifest JSON, il dizionario dei dati, gli hash e le versioni software registrate dai moduli.

---
