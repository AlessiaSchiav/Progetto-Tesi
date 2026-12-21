# Progetto di tesi – Accessibilità cromatica delle homepage delle università statali italiane

## Titolo della ricerca

**Analisi dei criteri progettuali e normativi sull'accessibilità per utenti daltonici dei siti web delle università italiane**

Il progetto analizza le homepage dei siti istituzionali delle università statali italiane attraverso una pipeline automatizzata e riproducibile. L'obiettivo è studiare il contrasto cromatico del testo nella condizione di **tricromia** e nelle simulazioni di **protanopia**, **deuteranopia** e **tritanopia**.

La pipeline combina due livelli di osservazione complementari:

- **Analisi visiva raster:** individua le regioni testuali tramite OCR e stima il contrasto direttamente sui pixel degli screenshot. Consente di esaminare anche testo sovrapposto a fotografie, gradienti, banner e sfondi non uniformi.
- **Analisi strutturale DOM/CSS:** acquisisce durante la stessa sessione browser le informazioni disponibili sui testi della pagina, tra cui contenuto, coordinate, dimensioni, peso tipografico e colori. I metadati vengono associati alle regioni OCR quando la corrispondenza testuale e geometrica è sufficientemente affidabile.

L'unità di analisi è la **regione OCR**: una regione candidata testuale individuata dal sistema, non necessariamente coincidente con una parola, un carattere o un singolo nodo HTML. Una frase può essere contenuta in una regione oppure suddivisa in più regioni.

Il repository è organizzato in cinque moduli, realizzati tramite sei script Python. I Moduli 1–4 costruiscono il campione, acquisiscono e trasformano le immagini e producono le misure di contrasto; il Modulo 5 prepara i dataset di ricerca e genera le figure dei tre blocchi di analisi.

Repository: <https://github.com/AlessiaSchiav/Progetto-Tesi>

## Struttura del repository

Tutti i comandi riportati in questo documento devono essere eseguiti dalla **cartella principale del progetto**, cioè quella che contiene i sei script Python.

```text
Progetto_Tesi/
│
├── 01_estrazione/
│   ├── elenco_universita_statali.csv
│   └── report_fonti_estrazione.csv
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
│   ├── _batch_state.json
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

La numerazione degli atenei è assegnata dal Modulo 1 dopo l'ordinamento alfabetico dell'elenco MUR. Il campione è dinamico: non è imposto un numero fisso di università. I moduli successivi mantengono gli identificativi presenti nel CSV di estrazione.

## Requisiti principali e ordine di esecuzione

### Ambiente e dipendenze

È richiesto un ambiente Python compatibile con le versioni delle librerie utilizzate dagli script. Le dipendenze principali della pipeline sono:

- `requests`
- `beautifulsoup4`
- `playwright`
- `numpy`
- `pandas`
- `pillow`
- `opencv-python-headless`
- `paddleocr`
- `paddlepaddle>=3.2.0,<3.3.0`
- `matplotlib`

Installazione delle dipendenze principali:

```bash
python -m pip install requests beautifulsoup4 playwright numpy pandas pillow opencv-python-headless paddleocr "paddlepaddle>=3.2.0,<3.3.0" matplotlib
python -m playwright install chromium
```

Il Modulo 3 utilizza per impostazione predefinita il backend `daltonlens`. Per eseguire il modulo con tale backend, installare anche:

```bash
python -m pip install daltonlens
```

In alternativa è disponibile il backend `numpy`, selezionabile con `--backend numpy`; supporta esclusivamente `severity = 1.0`, valore predefinito della pipeline.

Il Modulo 4 è progettato per `paddlepaddle>=3.2.0,<3.3.0`. Se rileva una versione installata pari o superiore a `3.3.0`, disattiva automaticamente MKL-DNN (`enable_mkldnn=False`) per evitare anomalie numeriche. La configurazione effettiva viene registrata nel manifest; è inoltre disponibile il parametro `--no-mkldnn` per la disattivazione manuale.

### Ordine di esecuzione

L'intera pipeline viene eseguita dalla cartella principale del repository nel seguente ordine:

```bash
python estrai_universita_statali.py
python acquisizione_screenshot_metadati.py
python simulazione_vista_daltonismo.py
python analisi_contrasto_wcag.py
python prepara_dataset_ricerca.py
python genera_grafici_tesi.py 
```

I primi quattro moduli producono i dati e i report necessari alla ricerca. Il Modulo 5A prepara i dataset a partire dagli output già generati; il Modulo 5B crea le figure senza ripetere l'acquisizione, le simulazioni o l'analisi OCR.

---

# Modulo 1 – Estrazione del campione universitario

**Script:** `estrai_universita_statali.py`

### Obiettivo e logica operativa

Definire il perimetro del campione attraverso l'elenco delle università statali pubblicato dal Ministero dell'Università e della Ricerca (MUR). Il numero degli atenei viene determinato dinamicamente dai record univoci estratti a ogni esecuzione: non è applicato un vincolo numerico fisso.

Il MUR è la fonte primaria per stabilire l'appartenenza al campione. La CRUI è utilizzata come fonte complementare per recuperare, per gli atenei già individuati dal MUR, collegamenti istituzionali e indirizzi postali mancanti. I dizionari interni `INDIRIZZI_PULITI` e `SITI_PULITI` sono limitati alle università statali del perimetro MUR e non determinano l'inclusione di nuovi atenei.

Per l'URL istituzionale viene applicata una verifica a cascata: **MUR → CRUI_FALLBACK → OVERRIDE_MANUALE → MUR_NON_VERIFICATO**. Se i controlli HTTP non consentono di verificare un candidato, ad esempio in presenza di firewall o sistemi anti-bot, l'ateneo non viene escluso: viene conservato l'URL MUR originale e documentato come non verificato.

Per l'indirizzo postale la priorità è **LOOKUP_MANUALE → CRUI → MANCANTE**. La lookup manuale prevale perché fornisce indirizzi già normalizzati; la scheda CRUI costituisce il fallback quando il dato non è disponibile nella tabella interna.

### Flusso di lavoro

```text
1. RACCOLTA CAMPIONE DAL MUR (Fonte primaria)
   Legge la pagina MUR
   --> Filtra i link non pertinenti
   --> Pulisce i nomi e deduplica per dominio
   --> Campione dinamico, senza vincolo numerico fisso
          |
          v
2. RACCOLTA DATI COMPLEMENTARI DALLA CRUI (Fonte secondaria)
   Legge le schede CRUI (URL e indirizzi)
   --> Abbina agli atenei MUR per dominio o nome
          |
          v
3. SCELTA DELL'URL ISTITUZIONALE (Verifica a cascata)
   - 1° tentativo: link MUR --------> se funziona: fonte MUR
   - 2° tentativo: link CRUI -------> se funziona: fonte CRUI_FALLBACK
   - 3° tentativo: SITI_PULITI -----> se funziona: fonte OVERRIDE_MANUALE
   - 4° fallback: nessuno risponde -> conserva URL MUR: MUR_NON_VERIFICATO
          |
          v
4. SCELTA DELL'INDIRIZZO POSTALE
   - 1° tentativo: INDIRIZZI_PULITI -> se presente: LOOKUP_MANUALE
   - 2° tentativo: scheda CRUI ------> se presente: CRUI
   - 3° fallback: nessun dato -------> campo vuoto: MANCANTE
          |
          v
5. ORDINAMENTO E SALVATAGGIO OUTPUT
   Ordine alfabetico + assegnazione ID progressivi
   --> elenco_universita_statali.csv
   --> report_fonti_estrazione.csv
```

### Input

Non sono richiesti file locali. Lo script consulta le pagine istituzionali del MUR e della CRUI tramite richieste HTTP.

### Output

```text
01_estrazione/
├── elenco_universita_statali.csv
└── report_fonti_estrazione.csv
```

`elenco_universita_statali.csv` contiene le sole colonne `Nome`, `Indirizzo` e `Sito_Web` ed è utilizzato dai moduli successivi. `report_fonti_estrazione.csv` documenta per ogni ateneo la provenienza dell'URL finale, gli URL MUR e CRUI, gli esiti delle verifiche HTTP e la fonte dell'indirizzo postale.

### Esecuzione

```bash
python estrai_universita_statali.py
```

Per saltare le verifiche HTTP degli URL è disponibile `--skip-url-validation`; in questo caso il link MUR viene conservato e marcato `MUR_NON_VERIFICATO`.

---

# Modulo 2 – Acquisizione simultanea degli screenshot e dei metadati DOM/CSS

**Script:** `acquisizione_screenshot_metadati.py`

### Obiettivo e logica operativa

Acquisire per ogni ateneo lo screenshot full-page della homepage e i metadati strutturali dei testi durante la stessa sessione di navigazione Playwright/Chromium. La viewport desktop è impostata a 1920 × 1080 pixel. L'acquisizione simultanea riduce le differenze temporali che potrebbero verificarsi visitando la pagina in due sessioni distinte.

Le strategie di acquisizione sono universali e dipendono dallo stato effettivo della pagina: non sono presenti liste di domini o identificativi universitari per attivare eccezioni. La gestione dei cookie opera su due livelli. In primo luogo vengono individuati e azionati i controlli dei CMP e le etichette di consenso, rifiuto o selezione dei soli cookie tecnici; immediatamente prima dello screenshot vengono cercati e nascosti eventuali overlay residui `fixed` o `sticky`, proteggendo i contenitori strutturali `header`, `nav` e `main`.

Il modulo sblocca automaticamente i layout limitati a una singola schermata (`100vh`), forza il caricamento dei contenuti lazy e verifica le immagini ancora incomplete. Se `pending > 0` dopo il primo scroll, attiva un'attesa estesa per immagini HTML e sfondi CSS. Se rileva una fascia verticale vuota anomala superiore a 700 px, delimitata da contenuti visibili, esegue un'idratazione delle sezioni SPA tramite eventi nativi `page.mouse.wheel`: il passo è 500 px, la pausa tra i passaggi è 850 ms e le soste mirate durano 2.000 ms. L'idratazione è basata sulle fasce vuote e non sui contatori numerici.

La cattura segue una cascata di metodi standard. Dopo lo screenshot viene confrontata l'altezza del PNG con quella del documento DOM; se l'immagine risulta più corta oltre la tolleranza prevista di 16 px e non ha raggiunto il limite massimo di ricomposizione, viene attivato il fallback universale tramite viewport scrollate e stitching. I metadati DOM/CSS vengono estratti dopo la scelta dello screenshot definitivo, dalla stessa pagina browser.

### Flusso di lavoro

```text
1. APERTURA HOMEPAGE E GESTIONE INIZIALE COOKIE
   Avvio Chromium (1920x1080)
   --> Navigazione URL con retry e fallback HTTP/HTTPS
   --> Clic automatico sui CMP e sulle etichette di consenso/rifiuto tecnico
          |
          v
2. SCORRIMENTO E ADATTAMENTO AUTOMATICO DEL LAYOUT
   Primo scroll graduale (attiva lazy loading e conta immagini incomplete)
   --> Sblocco automatico dei layout bloccati a singola schermata (100vh)
   --> Attivazione delle animazioni scroll-reveal e blocco larghezza a 1920 px
          |
          v
3. CONTROLLI ADATTIVI SUL CONTENUTO (basati sullo stato del DOM)
   - Se rileva fasce verticali vuote > 700 px --> idratazione SPA con rotella mouse
   - Se restano immagini incomplete (pending > 0) --> attesa estesa immagini e sfondi CSS
   - Prima dello scatto, su tutti i siti --> rimozione automatica overlay cookie residui
          |
          v
4. CATTURA SCREENSHOT E VERIFICA DI COMPLETEZZA
   Cascata standard: FULL_PAGE --> TILED --> CAPPED_VIEWPORT
   --> Se PNG < altezza DOM oltre tolleranza --> fallback a viewport scrollate
          |
          v
5. ESTRAZIONE METADATI E SALVATAGGIO OUTPUT (stessa sessione browser)
   Estrae testi e font dal DOM (inclusi Shadow DOM aperti e iframe same-origin)
   --> Calcola hash SHA-256 dello screenshot
   --> Salva PNG + JSON dei metadati per ateneo
   --> Aggiorna report_acquisizione_unificata.csv e relativo manifest JSON
```

### Input

- `01_estrazione/elenco_universita_statali.csv`.
- Homepage istituzionali raggiunte tramite il valore `Sito_Web` del CSV.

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

Il report CSV unificato registra gli esiti dell'acquisizione, i tempi, le dimensioni, i file prodotti e le informazioni operative, inclusi lo stato dei cookie, le immagini ancora incomplete e l'eventuale attivazione dei fallback. I JSON individuali conservano i testi e i metadati geometrici e tipografici DOM/CSS. Il manifest raccoglie parametri, versioni software, timestamp, totali e informazioni di integrità.

### Esecuzione

```bash
python acquisizione_screenshot_metadati.py
```

Per aggiornare un sottoinsieme del report master è possibile usare `--filter-ateneo` insieme a `--merge-existing-report`. La modalità incrementale è generica e non dipende da ID o denominazioni prestabilite; richiede il report master esistente.

---

# Modulo 3 – Simulazione delle condizioni di deficit della visione dei colori

**Script:** `simulazione_vista_daltonismo.py`

### Obiettivo e logica operativa

Generare, a partire dagli screenshot originali in tricromia, tre versioni simulate delle homepage: protanopia, deuteranopia e tritanopia. Il motore predefinito è `daltonlens`, che implementa il modello di Machado, Oliveira e Fernandes (2009); è disponibile anche un backend NumPy per la severità completa (`severity = 1.0`).

Prima dell'elaborazione il modulo verifica l'esito dell'acquisizione, l'esistenza del PNG e la sua integrità tramite SHA-256. Le immagini vengono decodificate, gestite rispetto all'eventuale trasparenza e normalizzate nello spazio colore sRGB. Le trasformazioni sono applicate in RGB lineare e l'elaborazione a strisce orizzontali limita l'uso della memoria per screenshot full-page di grandi dimensioni.

### Flusso di lavoro

```text
1. VERIFICA INPUT E INTEGRITÀ
   Legge report_acquisizione_unificata.csv
   --> Filtra gli screenshot con Esito == SUCCESS
   --> Verifica il PNG e calcola l'hash SHA-256 dell'originale
          |
          v
2. DECODIFICA E NORMALIZZAZIONE COLORE
   Carica lo screenshot PNG
   --> Gestisce l'eventuale trasparenza su sfondo bianco
   --> Normalizza il profilo colore nello spazio standard sRGB (8 bit)
          |
          v
3. SIMULAZIONE FISIOLOGICA (Machado et al., 2009)
   Elabora a strisce orizzontali per contenere l'uso di RAM
   --> Linearizza sRGB in RGB lineare
   --> Applica le matrici fisiologiche (severity = 1.0) per:
       - protanopia (assenza dei coni L)
       - deuteranopia (assenza dei coni M)
       - tritanopia (assenza dei coni S)
   --> Riconverte in sRGB e calcola metriche di variazione dei pixel
          |
          v
4. VERIFICA E SALVATAGGIO OUTPUT
   Controlla dimensioni e modalità dei PNG generati
   --> Salvataggio atomico e metadati interni
   --> report_simulazione.csv + report_simulazione.meta.json
```

### Input

- `02_acquisizione/report_acquisizione_unificata.csv`.
- Screenshot originali in `02_acquisizione/screenshot_universita/`.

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

Il CSV documenta l'esito per ateneo e per simulazione, gli hash, le dimensioni, i tempi e le metriche di variazione. Il manifest JSON conserva i parametri del modello, il backend utilizzato, le versioni software e i timestamp. Gli hash consentono ai moduli successivi di verificare la provenienza degli input.

### Esecuzione

```bash
python simulazione_vista_daltonismo.py
```

Per utilizzare esplicitamente il backend NumPy:

```bash
python simulazione_vista_daltonismo.py --backend numpy
```

Il backend NumPy supporta soltanto `severity = 1.0`; per severità intermedie utilizzare `daltonlens`.

---

# Modulo 4 – Rilevazione OCR, associazione DOM/CSS e stima del contrasto WCAG

**Script:** `analisi_contrasto_wcag.py`

### Obiettivo e logica operativa

Individuare le regioni testuali degli screenshot tramite PaddleOCR, associarle quando possibile ai metadati DOM/CSS e stimare il rapporto di contrasto secondo WCAG 2.1, Success Criterion 1.4.3. L'OCR viene eseguito una sola volta sullo screenshot originale in tricromia; le geometrie rilevate sono riutilizzate per misurare il contrasto nelle quattro condizioni visive.

Il modulo controlla l'integrità degli screenshot originali, delle simulazioni Machado e dei JSON DOM tramite hash e dimensioni. Il filtro anti-icone applica regole geometriche generali e protegge gli acronimi alfabetici maiuscoli riconosciuti, senza liste di sigle specifiche di singoli atenei.

L'associazione OCR-DOM recupera, quando è sufficientemente affidabile, dimensione e peso tipografico del testo. Per il testo grande la soglia operativa è 3:1; per il testo normale è 4,5:1. Le regioni sotto soglia prive di associazione DOM affidabile o ambigue ricevono il **bordo verde di revisione manuale**, sia nella fascia rossa (`CR < 3,0`) sia in quella arancione (`3,0 ≤ CR < 4,5`). Nel secondo caso la dimensione tipografica non è nota con certezza; nel primo la revisione riguarda soprattutto l'identificazione della regione e l'eventuale applicabilità di eccezioni normative.

Su sfondi non uniformi il contrasto è stimato localmente: il testo viene isolato, lo sfondo sottostante ricostruito tramite inpainting e vengono calcolati rapporti locali. La mediana dei rapporti locali è il valore principale utilizzato per la classificazione; i percentili 10 e 90 descrivono la variabilità interna della regione. La misura costituisce uno screening raster e non una certificazione automatica di conformità WCAG.

La compatibilità è documentata per `paddlepaddle>=3.2.0,<3.3.0`. Se viene rilevata una versione `>= 3.3.0`, MKL-DNN viene disattivato automaticamente per evitare anomalie numeriche; la configurazione effettiva è registrata nel manifest.

### Flusso di lavoro

```text
1. VERIFICA INPUT E COMPATIBILITÀ
   Controlla integrità SHA-256 e dimensioni tra originale, 3 simulazioni Machado e JSON DOM
   --> Verifica la versione PaddlePaddle
   --> Disattiva MKL-DNN automaticamente se la versione è >= 3.3.0
          |
          v
2. RILEVAMENTO TESTUALE OCR (sullo screenshot originale)
   Divide la pagina in tasselli sovrapposti
   --> Scansione orizzontale e verticale (0°, 90°, 270°)
   --> Deduplica i riquadri e filtra le icone UI, preservando testi verticali e acronimi
          |
          v
3. ASSOCIAZIONE TIPOGRAFICA DOM/CSS
   Riallinea le coordinate tramite ancore testuali
   --> Abbina ogni regione OCR ai metadati DOM
   --> Se associata: ricava font-size/weight e applica soglia 3.0:1 o 4.5:1
   --> Se non associata o ambigua: tipografia non risolta e revisione con bordo verde
          |
          v
4. MISURA RASTER DEL CONTRASTO (stesse geometrie sulle quattro visioni)
   Per Tricromia, Protanopia, Deuteranopia e Tritanopia:
   --> Isola i tratti del testo e ricostruisce lo sfondo locale (inpainting)
   --> Calcola la mediana dei rapporti di contrasto locali su luminanza lineare sRGB
          |
          v
5. CLASSIFICAZIONE E SALVATAGGIO OUTPUT
   - CR < 3.0 ----------------------> Rosso
   - 3.0 <= CR < 4.5 --------------> Arancione, se applicabile al testo normale
   - Violazione sotto soglia senza DOM affidabile --> colore Rosso/Arancione + bordo verde
   - CR conforme ------------------> Nessuna evidenziazione
   --> Immagini annotate + JSON regionali + report CSV e manifest JSON
```

### Input

- `02_acquisizione/report_acquisizione_unificata.csv`.
- Screenshot originali in `02_acquisizione/screenshot_universita/`.
- Metadati DOM/CSS in `02_acquisizione/metadati_testo_dom_css/`.
- Simulazioni in `03_simulazione/simulazione_vista_daltonismo/`.
- `03_simulazione/report_simulazione.csv` e relativo manifest.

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
├── _batch_state.json
├── report_contrasto.csv
└── report_contrasto.meta.json
```

Le quattro cartelle contengono le immagini diagnostiche annotate. `_regioni_json/` conserva i risultati a livello di regione, inclusi trascrizione OCR, associazione DOM, misura del contrasto, classificazione e flag `needs_manual_review`. `_ocr_review/` contiene immagini di supporto alla revisione OCR. Il CSV riassume i conteggi per ateneo e condizione; il manifest JSON registra parametri, versioni, esiti e informazioni di batch. `_batch_state.json` consente la ripresa del batch.

### Esecuzione

```bash
python analisi_contrasto_wcag.py
```

Per verificare le principali procedure senza eseguire l'intero batch OCR:

```bash
python analisi_contrasto_wcag.py --self-test
```

MKL-DNN può essere disattivato manualmente anche su versioni compatibili tramite `--no-mkldnn`.

---

# Modulo 5 – Preparazione dei dataset e generazione dei grafici

Il Modulo 5 è suddiviso in due script, così da separare la preparazione dei dataset dalla rappresentazione grafica. I due passaggi possono essere eseguiti nuovamente senza ripetere acquisizione, simulazione e analisi OCR, purché gli input dei Moduli 2–4 siano quelli desiderati.

## Modulo 5A – Preparazione dei dataset di ricerca

**Script:** `prepara_dataset_ricerca.py`

### Obiettivo e logica operativa

Leggere i report dei Moduli 2, 3 e 4 e i JSON regionali del Modulo 4, verificare la coerenza degli input e aggregare le informazioni per i tre blocchi di ricerca. Il modulo non esegue nuovamente OCR, simulazioni o misure del contrasto.

I controlli comprendono unicità degli ID, corrispondenza dei nomi file, integrità degli hash SHA-256 e riconciliazione dei conteggi tra CSV e JSON regionali. Gli input incoerenti vengono esclusi dai dataset finali per impostazione predefinita e documentati nel report di validazione. Non è previsto un numero fisso di atenei: `--expected-universities` è disattivato per impostazione predefinita (`0`).

La terminologia varia in base alla finalità del blocco:

- **Blocco 1:** *Criticità* indica le violazioni sotto soglia confermate da associazione tipografica DOM affidabile; *Segnalazioni* indica le violazioni rosse o arancioni senza associazione DOM affidabile, evidenziate con bordo verde e soggette a revisione manuale.
- **Blocchi 2 e 3:** *Criticità* è l'indicatore aggregato che comprende sia le criticità DOM sia le segnalazioni con bordo verde.

Per i confronti tra condizioni visive, il denominatore è costituito dall'intersezione delle regioni OCR misurabili in tutte e quattro le condizioni (`N_Comuni_4_Condizioni`).
Nei CSV `B2_condizioni_visive.csv` e `B3_confronto_atenei_long.csv`, la colonna `Totale_Criticita` contiene la somma delle criticità rosse e arancioni. Nei Blocchi 2 e 3 tale valore comprende sia le regioni con associazione DOM affidabile sia quelle senza associazione DOM affidabile, aggregate nella stessa misura.

La selezione dei casi studio è interamente automatica e deterministica. Per ciascun indicatore (`Rosso`, `Arancione`, `Totale`) vengono individuati quattro atenei distinti per i profili A, B, C e D. La selezione è calcolata sui dati normalizzati e documentata in `B2_casi_studio.csv` con un razionale numerico:

- **Caso A – Stabilità ottimale:** minima percentuale massima tra le quattro condizioni, con spareggi basati su escursione, percentuale in tricromia e ID.
- **Caso B – Criticità strutturale nativa:** tra gli atenei non ancora selezionati, massima incidenza in tricromia tra quelli stabili entro ±3 occorrenze; se non esistono candidati stabili, viene utilizzato il criterio di minima escursione assoluta.
- **Caso C – Peggioramento:** massimo incremento percentuale in almeno una simulazione rispetto alla tricromia, con spareggio sull'incremento assoluto.
- **Caso D – Miglioramento apparente:** massima riduzione percentuale in almeno una simulazione rispetto alla tricromia, con spareggio sulla riduzione assoluta.

### Flusso di lavoro

```text
1. CARICAMENTO REPORT E CONTROLLO DINAMICO DEL CAMPIONE
   Legge i report dei Moduli 2, 3 e 4 e i JSON regionali
   --> Verifica unicità degli ID, nomi file e integrità degli hash SHA-256
   --> Nessun vincolo numerico fisso sul numero di atenei
          |
          v
2. RICONCILIAZIONE E DEFINIZIONE DEL DENOMINATORE COMUNE
   Confronta i conteggi tra CSV e JSON regionali
   --> Individua le regioni misurabili in tutte e quattro le condizioni
   --> Calcola N_Comuni_4_Condizioni
          |
          v
3. GENERAZIONE DEI DATASET DEI TRE BLOCCHI ANALITICI
   - Blocco 1 (Tricromia): separa criticità rosse/arancioni DOM da segnalazioni senza DOM
   - Blocco 2 (Intra-ateneo): conteggi appaiati nelle 4 condizioni e delta dalla tricromia
   - Blocco 3 (Inter-ateneo): percentuali normalizzate sul denominatore comune
          |
          v
4. SELEZIONE AUTOMATICA DEI 4 CASI STUDIO (Rosso, Arancione e Totale)
   Nessun ID manuale o predefinito
   --> Caso A: stabilità ottimale
   --> Caso B: criticità strutturale nativa
   --> Caso C: peggioramento massimo
   --> Caso D: miglioramento apparente
          |
          v
5. ESPORTAZIONE DATASET E DOCUMENTAZIONE
   05_risultati_ricerca/dataset/
   --> CSV dei Blocchi 1, 2 e 3
   --> B2_casi_studio.csv + legenda_atenei.csv
   --> dizionario_dati_modulo5.md + manifest_dataset_ricerca.json
```

### Input

- `02_acquisizione/report_acquisizione_unificata.csv`.
- `03_simulazione/report_simulazione.csv`.
- `04_analisi_contrasto/report_contrasto.csv` e `report_contrasto.meta.json`.
- JSON individuali in `04_analisi_contrasto/_regioni_json/`.

### Output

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

`legenda_atenei.csv` associa gli ID utilizzati nei grafici ai nomi degli atenei. `00_validazione_dataset.csv` e il relativo JSON documentano inclusioni ed esclusioni. Il dizionario dati definisce unità di analisi, classificazioni, denominatori e interpretazione degli indicatori.
Nel Blocco 1, `B1_dom_non_dom_tricromia.csv` mantiene distinte le colonne `Rosso_DOM`, `Arancione_DOM`, `Rosso_SenzaDOM` e `Arancione_SenzaDOM`. Le tabelle `B1_tabella_DOM.csv` e `B1_tabella_senza_DOM.csv` usano `Categoria` per distinguere Rosso e Arancione e riportano occorrenze totali e numero di atenei interessati.

### Esecuzione

```bash
python prepara_dataset_ricerca.py
```

Per impostazione predefinita non viene verificato un numero atteso fisso di università. `--expected-universities` può essere utilizzato per un controllo esplicito, mentre `--include-inconsistent` è riservato alla diagnostica e non deve essere usato per produrre i risultati finali.

## Modulo 5B – Generazione delle figure

**Script:** `genera_grafici_tesi.py`

### Obiettivo e logica operativa

Leggere i CSV prodotti dal Modulo 5A e generare tabelle e grafici per i tre blocchi. Le figure sono organizzate per blocco e possono essere aggiornate singolarmente senza ripetere la preparazione dei dataset.

Il generatore applica scale globali condivise tra grafici omogenei, così che le differenze visive non dipendano da assi locali impostati separatamente. La scala percentuale è condivisa tra le tre slope chart del Blocco 2 e i quattro grafici a barre verticali del Blocco 3. Le classifiche orizzontali del Blocco 3 condividono a loro volta un'unica scala X.

Le slope chart rappresentano i quattro casi studio A, B, C e D per ciascun indicatore. Le palette e i marker sono coerenti con la codifica delle heatmap: A verde/circolo, B ambra/quadrato, C rosso-arancio/triangolo e D blu/rombo.

### Flusso di lavoro

```text
1. LETTURA DATASET E CALCOLO DELLE SCALE GLOBALI CONDIVISE
   Legge i CSV generati da prepara_dataset_ricerca.py
   --> Unifica le scale per unità di misura:
       - scala Y per i conteggi OCR assoluti (4 barre del Blocco 1)
       - scala Y per le percentuali (3 slope chart del Blocco 2 + 4 barre del Blocco 3)
       - scala X per il conteggio degli atenei (3 classifiche del Blocco 3)
          |
          v
2. GENERAZIONE FIGURE BLOCCO 1 (Tricromia: DOM vs senza DOM)
   --> 4 grafici a barre verticali con scala Y allineata
   --> 2 tabelle riepilogative di occorrenze e atenei
          |
          v
3. GENERAZIONE FIGURE BLOCCO 2 (Confronto intra-ateneo)
   --> 3 heatmap con soglia descrittiva ±3 occorrenze
   --> 3 slope chart a quattro curve (Casi A, B, C e D)
          |
          v
4. GENERAZIONE FIGURE BLOCCO 3 (Confronto inter-ateneo normalizzato)
   --> 3 classifiche a barre orizzontali con contributi frazionari in caso di pari merito
   --> 4 grafici a barre verticali percentuali, uno per condizione visiva
          |
          v
5. ESPORTAZIONE MULTI-FORMATO
   05_risultati_ricerca/grafici/{blocco_1,blocco_2,blocco_3}/
   --> PNG (300 dpi) per anteprima e presentazioni
   --> SVG e PDF vettoriali per impaginazione e stampa
```

### Input

I CSV presenti in `05_risultati_ricerca/dataset/`, generati dal Modulo 5A.

### Output

```text
05_risultati_ricerca/grafici/
├── blocco_1/
├── blocco_2/
└── blocco_3/
```

Ogni figura viene esportata in PNG a 300 DPI, SVG e PDF. Il PNG è adatto all'anteprima e alle presentazioni; SVG e PDF conservano la rappresentazione vettoriale per impaginazione e stampa.

### Esecuzione

```bash
# Tutti i blocchi
python genera_grafici_tesi.py 

# Un singolo blocco
python genera_grafici_tesi.py --blocco 1
python genera_grafici_tesi.py --blocco 2
python genera_grafici_tesi.py --blocco 3
```

---

# I tre blocchi di analisi e le scale dei grafici

## Blocco 1 – Tricromia: criticità DOM vs segnalazioni senza DOM

Il primo blocco considera esclusivamente la condizione di tricromia. Distingue le criticità confermate da un'associazione tipografica DOM affidabile dalle segnalazioni rosse o arancioni prive di associazione DOM affidabile, rappresentate con bordo verde e soggette a revisione manuale.

La tabella riepilogativa riporta occorrenze totali e numero di atenei interessati; quattro grafici a barre verticali mostrano la distribuzione degli stessi conteggi per ID universitario, mantenendo separate le componenti rosse e arancioni e i gruppi DOM e senza DOM.

## Blocco 2 – Confronto intra-ateneo nelle quattro condizioni

Il secondo blocco confronta, all'interno di ciascun ateneo, le regioni OCR misurabili in tutte e quattro le condizioni. Le tre heatmap (rosso, arancione e totale) mostrano i conteggi e le variazioni rispetto alla tricromia; la soglia ±3 occorrenze è una fascia descrittiva di stabilità, non un test statistico.

Le tre slope chart rappresentano l'andamento percentuale dei quattro casi studio A, B, C e D, selezionati automaticamente e separatamente per gli indicatori Rosso, Arancione e Totale.

## Blocco 3 – Confronto inter-ateneo normalizzato

Il terzo blocco confronta gli atenei attraverso percentuali calcolate sul denominatore comune `N_Comuni_4_Condizioni`, cioè le regioni OCR misurabili in tutte le quattro condizioni visive. La normalizzazione riduce l'effetto della diversa quantità di regioni testuali delle homepage.

Quattro grafici verticali confrontano l'incidenza delle criticità complessive in ciascuna condizione visiva. Tre classifiche orizzontali indicano quante università presentano il valore percentuale più elevato in ciascuna condizione, separatamente per Totale, Rosso e Arancione; in caso di pari merito, il contributo di un ateneo è ripartito equamente tra le condizioni interessate.

## Unità di misura e costruzione delle scale comuni

I grafici utilizzano tre unità di misura: conteggi assoluti di regioni OCR, percentuali e conteggi di atenei. La scala è condivisa soltanto tra grafici appartenenti alla stessa famiglia e alla stessa unità di misura. I tre passaggi descritti nella tabella corrispondono alla procedura implementata nel generatore.

| Gruppo di grafici | Unità di misura e motivazione | Tre passaggi per ottenere la scala comune |
|---|---|---|
| **Blocco 1 – 4 barre verticali** (DOM e senza DOM, rosse e arancioni) | **Numeri interi di regioni OCR.** Il Blocco 1 misura il numero assoluto di criticità o segnalazioni rilevate nella sola tricromia; non confronta percentuali tra homepage di diversa lunghezza. | **1.** Si considerano i valori di tutte e quattro le colonne (`Rosso_DOM`, `Arancione_DOM`, `Rosso_SenzaDOM`, `Arancione_SenzaDOM`) e si individua il massimo globale. **2.** Si aggiunge un margine superiore del 15% e si arrotonda al successivo intero utile: `max(1, int(y_max_b1 × 1,15) + 1)`. **3.** Si applica lo stesso limite Y, da zero al massimo calcolato, a tutti e quattro i grafici. |
| **Blocco 2 – 3 heatmap** (Rosso, Arancione, Totale) | **Numeri interi di occorrenze e differenze rispetto alla tricromia.** Il confronto è intra-ateneo e utilizza le stesse regioni misurabili nelle quattro condizioni; la differenza assoluta è quindi leggibile in unità di regione OCR. | **1.** Per ogni ateneo si prende il conteggio in tricromia come riferimento. **2.** Si calcola la differenza intera di ciascuna simulazione rispetto alla tricromia. **3.** Si applica la stessa codifica a tutte e tre le heatmap: grigio per variazioni comprese tra −3 e +3; rosso-arancio `#D55E00` per aumenti superiori a 3; blu `#0072B2` per diminuzioni inferiori a −3. |
| **Blocco 2 – 3 slope chart + Blocco 3 – 4 barre verticali** | **Percentuali (% delle regioni comuni misurabili).** Le homepage possono contenere quantità diverse di testo; la percentuale sul denominatore comune consente un confronto inter-ateneo più comparabile. La stessa unità permette di condividere la scala tra slope chart e barre verticali. | **1.** Si leggono tutte le percentuali (`Percentuale_Rosso`, `Percentuale_Arancione`, `Percentuale_Totale`) nei dataset B2 e B3 e si individua il massimo globale. **2.** Si aggiunge un margine superiore del 12%: `max(1,0; y_max_pct × 1,12)`. **3.** Si applica lo stesso limite Y alle tre slope chart del Blocco 2 e ai quattro grafici a barre verticali del Blocco 3. |
| **Blocco 3 – 3 classifiche a barre orizzontali** (Totale, Rosso, Arancione) | **Numero di atenei**, con contributi frazionari in caso di pari merito. Ogni ateneo contribuisce per un'unità complessiva alla condizione (o alle condizioni) in cui la percentuale raggiunge il massimo; in caso di parità l'unità è ripartita equamente. | **1.** Si calcolano i contributi delle quattro condizioni per ciascuna delle tre metriche. **2.** Si individua il massimo globale tra le tre classifiche e si aggiunge un margine del 20%: `max(1,0; x_max_horiz × 1,20)`. **3.** Si applica lo stesso limite X, da zero al massimo calcolato, a tutte e tre le classifiche. La somma dei contributi delle quattro condizioni corrisponde al numero di atenei inclusi nel confronto. |

Le scale comuni evitano che un grafico sembri mostrare valori relativamente più elevati soltanto perché utilizza un asse locale più ristretto. I conteggi assoluti restano confinati ai confronti per cui sono appropriati; le percentuali vengono utilizzate per confrontare homepage con quantità diverse di regioni OCR; il numero di atenei è utilizzato nelle classifiche delle condizioni peggiori e non rappresenta il numero di criticità.

---
