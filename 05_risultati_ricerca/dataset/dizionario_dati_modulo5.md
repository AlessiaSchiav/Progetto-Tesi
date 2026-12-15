# Dizionario dati – Modulo 5

## Unità di analisi

L'unità conteggiata è la **regione OCR** conservata dopo il filtro anti-icone del Modulo 4. Non equivale necessariamente a una parola, a un carattere o a un nodo HTML: una frase può occupare una sola regione OCR o più regioni.

## Classificazioni

- **Rosso**: `classification = grave`, rapporto di contrasto inferiore a 3:1. Il conteggio è distinto tra associazione DOM affidabile e assenza di associazione DOM affidabile.
- **Arancione DOM**: `classification = base` e `dom_association_resolved = true`; il Modulo 4 ha classificato il testo come normale.
- **Arancione senza DOM affidabile**: `classification = base` e `dom_association_resolved = false`; la dimensione non è risolta e il caso resta da verificare manualmente.
- **DOM affidabile**: flag `dom_association_resolved` del JSON regionale; comprende associazioni testuali e proxy che il Modulo 4 ha già giudicato affidabili.
- **Senza DOM affidabile**: l'associazione tipografica non è stata risolta. Non significa necessariamente che il testo sia assente dal DOM.

## Denominatori e blocchi

- **Blocco 1**: conteggi assoluti nella sola tricromia; si considerano le regioni con `conditions.tricromia.status = MEASURABLE`.
- **Blocchi 2 e 3**: conteggi calcolati soltanto sull'intersezione delle regioni il cui contrasto è `MEASURABLE` in tutte e quattro le condizioni.
- **Copertura comune**: `N_Comuni_4_Condizioni / N_Regioni_OCR × 100`.
- **Percentuali Blocco 3**: numero di segnalazioni diviso `N_Comuni_4_Condizioni`, moltiplicato per 100.
- **Stabilità heatmap**: differenza assoluta di conteggio entro ±3 occorrenze rispetto alla tricromia; è una regola descrittiva di visualizzazione, non una soglia di significatività statistica.

## Controlli di integrità

Ogni università viene confrontata tra i report di acquisizione, simulazione e contrasto attraverso ID, nome file e hash SHA-256. I dati con hash non coincidenti sono esclusi per default da tutti i blocchi. `VALID_HEIGHT_MISMATCH` è registrato come avviso, non come errore di integrità. I conteggi derivati dai JSON regionali vengono riconciliati con il CSV riepilogativo del Modulo 4.

## Interpretazione

Le segnalazioni arancioni senza DOM affidabile sono **potenziali criticità da verificare**, non violazioni WCAG confermate. Tutti i risultati sono screening automatici e non certificazioni di conformità; eventuali eccezioni normative (ad esempio logotipi) richiedono revisione. Le percentuali rappresentano quote di regioni OCR, non quote di parole o di contenuto testuale totale della homepage.
