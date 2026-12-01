# Progetto-Tesi
## Titolo
Analisi dei criteri progettuali e normativi sull'accessibilità per utenti daltonici dei siti web delle università italiane.

## Sviluppo
La tesi si concentra sull'analisi dell'accessibilità visiva e del contrasto cromatico (WCAG 2.1 SC 1.4.3) sui siti delle università statali italiane, superando i limiti dei soli controlli statici sul DOM/CSS quando i contenuti testuali sono riportati su immagini/canvas. In particolare, uno studio tramite DOM non è in grado di analizzare come un testo appare su un'immagine, portando ad ottenere dei "falsi PASS". 

Analizzando, quindi, tale limite ho elaborato uno studio legato ai pixel. Si tratta di un approccio differente dal primo che permette di calcolare il contrasto tra testo e qualsiasi sfondo (colori a tinta unita, sfumature o immagini).
Ho suddiviso lo sviluppo del progetto in più fasi, e per permettere la riproducibilità del test ho automatizzato ogni step. 

## Fase 1 - Estrazione elenco università 
```text
estrai_universita_statali.py
     └──► elenco_universita_statali.csv
```
In questa prima fase viene costruito il perimetro della ricerca raccogliendo in modo automatico e verificabile l'elenco delle università statali italiane.

Come funziona: lo script interroga la pagina ufficiale del MUR (Ministero dell'Università e della Ricerca) per ricavare i nomi degli atenei e i relativi siti web istituzionali, integrando le informazioni con i dati del portale CRUI e con una mappatura certificata degli indirizzi. Vengono esclusi collegamenti non pertinenti (portali ministeriali, social network, pagine amministrative) e i record vengono deduplicati per dominio e ordinati alfabeticamente.

* Input: pagine web istituzionali MUR e CRUI.

* Output: elenco_universita_statali.csv, una tabella ordinata con nome dell'ateneo, indirizzo e URL della homepage.

* Strumenti Python utilizzati: **requests** e **BeautifulSoup** per il recupero e la lettura delle pagine HTML; **pandas** per la strutturazione dei dati e l'esportazione in CSV.

## Fase 2 - Scelta criterio di studio WCAG 
Scelta del criterio **1.4.3 - Contrasto minimo**. Il seguente criterio stabilisce: Il testo (e le immagini di testo) deve avere un rapporto di contrasto di almeno 4.5:1 per testo normale e 3:1 per testo grande (almeno 18pt o 14pt in grassetto). <br>
È di grande rilevanza per la leggibilità generale e punto di partenza per controllare se un sito è accessibile a livello di contrasto per persone daltoniche. 

## Fase 3 - Acquisizione Screenshot full-page delle homepage universitarie 
```text
screenshot_universita.py
     ├──▶ screenshot_universita/*.png          
     └──▶ report_download_screenshot.csv
```
Per confrontare i siti in condizioni uniformi, è necessario fotografarne l'aspetto reale così come appare a un utente su schermo desktop.

Come funziona: tramite automazione browser con Playwright (Chromium headless), lo script visita ogni homepage impostando una larghezza fissa di 1920 pixel e cattura uno screenshot a pagina intera (full-page).

* Input: elenco_universita_statali.csv.

* Output:
  * la cartella screenshot_universita/ con le immagini PNG numerate di tutte le homepage acquisite;
  * report_download_screenshot.csv, che documenta per ogni ateneo l'esito, i tentativi effettuati, l'eventuale gestione del banner cookie, lo sblocco del layout e le dimensioni finali.

* Strumenti Python utilizzati: **playwright** per il controllo del browser e del DOM; **Pillow** (PIL) per la gestione e l'eventuale ricomposizione delle immagini; **pandas** per il tracciamento nel report.

## Fase 4 - Simulazione della visione daltonica (Machado)
```text
simulazione_vista_daltonismo.py
     ├──▶ simulazione_vista_daltonismo/{protanopia,deuteranopia,tritanopia}/*.png
     ├──▶ report_simulazione.csv
     └──▶ report_simulazione.meta.json
```
A partire dagli screenshot della visione normale, questo modulo genera le versioni delle stesse pagine così come vengono percepite da persone con deficit nella visione dei colori.

* Come funziona: lo script legge gli screenshot validi del passo precedente e applica la simulazione per protanopia (assenza dei coni L, sensibili al rosso), deuteranopia (assenza dei coni M, sensibili al verde) e tritanopia (assenza dei coni S, sensibili al blu). Per gestire pagine web molto lunghe senza saturare la memoria, l'elaborazione avviene a strisce orizzontali.

* Scelta dell'algoritmo (Machado et al., 2009): è stato adottato il modello di **Machado, Oliveira e Fernandes (2009)** (tramite libreria daltonlens, affiancata da un'implementazione di verifica in NumPy per dicromazia completa). Questo modello traduce l'intera catena percettiva — dalla risposta dei fotorecettori ai canali opponenti — in trasformazioni matriciali 3x3 applicate nello spazio RGB lineare (dopo decodifica della curva gamma sRGB standard). Ciò garantisce coerenza colorimetrica con il successivo calcolo del contrasto.

* Input: report_download_screenshot.csv e gli screenshot in screenshot_universita/.

* Output:
  * le sottocartelle protanopia/, deuteranopia/ e tritanopia/ con gli screenshot simulati (arricchiti con metadati interni sul modello utilizzato);
  * report_simulazione.csv e report_simulazione.meta.json, con hash SHA-256 dei file originali, tempi di calcolo e indicatori di variazione cromatica.

* Strumenti Python utilizzati: **daltonlens** e **numpy** per la linearizzazione sRGB e le trasformazioni matriciali; **Pillow** per la gestione dei profili colore e il salvataggio PNG; **pandas** e **hashlib** per i report e la tracciabilità.

## Fase 5 - Rilevazione del testo, stima del contrasto e diagnostica visiva 
```text

analisi_contrasto_wcag.py
     ├──▶ analisi_contrasto_wcag/{normale,protanopia,deuteranopia,tritanopia}/*.png
     ├──▶ analisi_contrasto_wcag/_regioni_json/*.json
     ├──▶ analisi_contrasto_wcag/_ocr_review/*.png   (opzionale)
     ├──▶ report_contrasto.csv
     └──▶ report_contrasto.meta.json
```
L'ultimo modulo rappresenta il cuore diagnostico del progetto: individua dove si trova il testo nella pagina e misura se il suo contrasto rispetto allo sfondo è sufficiente in tutte e quattro le condizioni visive.

* Come funziona:
  1. Rilevazione OCR delle regioni testuali: sull'immagine originale viene eseguito PaddleOCR (PP-OCRv6) a tasselli verticali sovrapposti, integrando anche scansioni per il testo verticale, varianti di miglioramento solo per il riconoscimento (es. CLAHE e inversione per testi chiari) e un filtro dedicato per escludere piccole icone o simboli grafici.
  2. Misurazione del contrasto sui pixel reali: le coordinate delle regioni testuali vengono riutilizzate in modo identico su normale, protanopia, deuteranopia e tritanopia, analizzando esclusivamente i pixel originali non alterati. I valori RGB a 8 bit vengono prima linearizzati (secondo lo standard IEC 61966-2-1) e pesati per ottenere la luminanza relativa (indicata come $Y$ in colorimetria e come $L$ nelle linee guida WCAG: $L = 0.2126 R_{\text{lin}} + 0.7152 G_{\text{lin}} + 0.0722 B_{\text{lin}}$). Dopo aver determinato se il testo è più scuro o più chiaro dello sfondo tramite la distribuzione dei pixel, si isolano i tratti del carattere, si ricostruisce localmente lo sfondo sottostante con inpainting (algoritmo Telea) e si calcola il rapporto di contrasto $\frac{L_{\text{chiaro}} + 0.05}{L_{\text{scuro}} + 0.05}$.
  3. Classificazione e visualizzazione: le regioni vengono classificate rispetto alle soglie WCAG 2.1 SC 1.4.3 (criticità Grave sotto 3.0:1, criticità Base tra 3.0:1 e 4.5:1) e evidenziate visivamente con poligoni semitrasparenti rossi e arancioni direttamente sugli screenshot.

* Input: report_download_screenshot.csv, gli screenshot originali, le simulazioni CVD e (opzionalmente) report_simulazione.csv.

* Output:
  * la cartella analisi_contrasto_wcag/ suddivisa nelle quattro condizioni (normale, protanopia, deuteranopia, tritanopia) con le immagini annotate dagli overlay diagnostici + i dettagli granulari regione per regione in _regioni_json/ e le immagini di verifica OCR in _ocr_review/.
  * report_contrasto.csv e report_contrasto.meta.json, che riassumono il numero di criticità gravi e base per ogni ateneo e condizione.

* Strumenti Python utilizzati: **paddleocr** per la localizzazione del testo; **opencv** (cv2) per le operazioni morfologiche e l'inpainting dello sfondo; **numpy** per il calcolo vettoriale della luminanza e dei rapporti di contrasto; **Pillow** per il disegno degli overlay diagnostici.

## Fase 6 - Analisi risultati e conclusione 
1.	Confronto intra-ateneo. Osservo come cambia il numero di violazioni tra normale, protanopia, deuteranopia e tritanopia all'interno dello stesso ateneo. 

_Premessa: lo studio è stato fatto su immagini, di conseguenza estrapolazione di tutto il testo in modo preciso ha riportato certe volte la selezione di anche loghi o zone che il programma ha riconosciuto falsamente come testo. Ho approfondito questo fattore e ho stabilito un livello di precisione minimo tale da garantirmi di selezionare tutto il testo reale (dal più grande al più piccolo). Di conseguenza eventuali evidenziature non su testo è un rischio noto e che non verrà poi eventualmente preso in considerazione dal programmatore in fase di miglioramento cromatico della pagina. La seguente analisi studierà il report sul contrasto che contiene il numero di violazioni gravi e base sulle 4 versioni, di conseguenza è importante sapere che il numero indicato non è il valore definitivo ma è affidabile per una prima valutazione._  

  Suddivisione in 3 casi: 

    A. Buoni livelli di contrasto nelle quattro condizioni:  
    Candidato: Università per Stranieri di Siena  
    Secondo il report, contiene 0 violazioni gravi (sotto la soglia 3.0) in tutte le 4 versioni di vista; mentre per le violazioni base (tra 3.0 e 4.5) ne ha solo tra 2 e 6.  
    --> Cosa evidenziare: Una progettazione cromatica attenta alla radice garantisce la stabilità dell'accessibilità. Il numero di criticità gravi rimane azzerato anche quando i colori vengono trasformati dall'algoritmo di simulazione 
    
    B. Criticità già presenti nella visione normale:  
    Candidato: Università di Trieste  
    Secondo il report, nelle violazioni gravi ci sono già 40 nella vista normale e 40-44 nelle altre 3 viste.  
    --> Cosa evidenziare: Il problema non nasce con il daltonismo: la pagina presenta già carenze strutturali di contrasto per gli utenti normovedenti, che permangono in modo omogeneo attraverso le diverse simulazioni. 
    
    C. Peggioramento evidente in una o più simulazioni:  
    Candidato: Università di Genova  
    Secondo il report, i casi gravi passano da 22 in normale a 76 in protanopia e tritanopia.  
    --> Cosa evidenziare: È il caso rappresentativo dell'impatto del daltonismo sull'accessibilità web: accostamenti cromatici apparentemente tollerabili in visione standard perdono drasticamente leggibilità quando specifici coni della vista (come i coni L per la protanopia) vengono simulati. 

2. Vantaggi e limiti
   
   Limiti  
   * Senza accesso al codice HTML/CSS, il sistema non distingue automaticamente tra testo normale (soglia 4.5:1) e testo grande (soglia 3.0:1), e non riconosce alcune eccezioni da non selezionare (come logotipi, marchi o testo puramente decorativo). Per questi motivi, il tool nasce come strumento di screening e diagnostica visiva a supporto dell'analisi, non come certificazione legale automatica.
     Controllo manuale: Dato le selezioni di contrasto tra 3.0 e 4.5 (arancio), è necessario che il progettista controlli di persona se il testo selezionato è di grandi dimensioni (non necessita di modifiche) oppure se è di dimensioni normali (richiede un intervento di cambio cromatico tra testo e/o sfondo). 
     
   Vantaggi  
   * Valuta ciò che l'utente vede realmente a schermo, includendo testi sovrapposti a fotografie, sfondi sfumati, banner, elementi grafici complessi e stati resi visibili dopo il caricamento.  
   * Permette di applicare in modo diretto e uniforme la simulazione del daltonismo all'intera pagina renderizzata e di confrontare visivamente i risultati tramite overlay immediati.  
   
