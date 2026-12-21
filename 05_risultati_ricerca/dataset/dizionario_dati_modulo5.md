# Dizionario dati – Modulo 5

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
