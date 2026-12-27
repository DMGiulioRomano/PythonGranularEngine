---
slug: cli
type: reference
status: stable
tags: [cli, flags, make, rendering, export]
sources:
  - src/main.py
  - src/pge/cli.py
  - src/pge/shared/logger.py
  - src/pge/rendering/grain_visuals.py
  - src/pge/rendering/csound_renderer.py
  - src/pge/rendering/supercollider_renderer.py
  - make/build.mk
  - src/pge/export/depfile_writer.py
last_synced_commit: 49f3834
entry_for: [cli-flags, build-flags]
---

# CLI — flag di `src/main.py` e mapping Make

Riferimento della superficie a riga di comando del motore: argomenti
posizionali, flag, default, vincoli tra flag e corrispondenza con le
variabili Make che le espongono (`make/build.mk`).

**Documenti collegati:** [[INDEX]] · [[architecture]] (renderer, render mode) ·
[[caching]] (`--cache`) · [[errors]] (uscite d'errore) · [[reaper]]
(`--reaper`) · [[supercollider-backend]] (flag `--sc-*`).

---

## Scope

Copre l'invocazione diretta `python src/main.py ...` e il livello Make che
la incapsula (variabili che accumulano flag in `PYFLAGS`). Non copre la
sintassi YAML (vedi [[yaml]]) né i target Make non legati al rendering.

## Sintassi

```
python src/main.py <file.yml> [output.aif] [flag...]
```

Il parsing è manuale su `sys.argv` (nessun argparse): **flag sconosciute
vengono ignorate in silenzio**, senza errore né warning.

### Argomenti posizionali

| Posizione | Obbligatorio | Default | Descrizione |
|-----------|--------------|---------|-------------|
| `<file.yml>` | sì | — | configurazione YAML della composizione |
| `[output]` | no | `output.aif` (estensione adattata a `--format`) | file audio di uscita; in `--per-stream` è il prefisso degli stem |

Senza argomenti: stampa usage ed esce con codice 1.

### Flag booleane

| Flag | Alias | Default | Variabile Make | Effetto |
|------|-------|---------|----------------|---------|
| `--visualize` | `-v` | off | `AUTOVISUAL` | esporta partitura grafica PDF accanto all'output |
| `--show-static` | `-s` | off | `SHOWSTATIC` | include i parametri statici nella partitura |
| `--show-voice-offsets` | — | off | `SHOWVOICEOFFSETS` | disegna gli offset per-voce nella partitura: una curva per voce per `voice_pitch_offset` e `voice_pointer_offset`, piu' la curva singola di `voice_pointer_range` (vedi [[yaml]] blocco `voices`) |
| `--magnify` | — | off | `MAGNIFY` | lente di ingrandimento automatica nella partitura: proietta un cerchio zoomato sul cluster di grani piu' denso di ogni pagina (vedi `--magnify-at` per il targeting esplicito) |
| `--bw` | — | off | `BW` | preset della partitura leggibile in stampa bianco e nero: mappa del pitch acromatica (`pitch_div_bw`), envelope neri distinti dal tratteggio invece che dalla tinta, alpha dei grani fissata. Vedi [[print-score-bw]] |
| `--per-stream` | `-p` | off | `STEMS` | un file audio per stream (stems) invece del mix singolo |
| `--cache` | — | off | `CACHE` | build incrementale per stream (richiede `--per-stream`, vedi [[caching]]) |
| `--reaper` | — | off | `REAPER` | esporta progetto Reaper `.rpp` (vedi [[reaper]]) |
| `--grain-json` | — | off | `GRAIN_JSON` | sidecar JSON dei grani per stream (richiede `--per-stream`) |
| `--keep-sco` | — | off | — | conserva i file `.sco` intermedi (solo renderer csound) |
| `--keep-osc` | — | off | `KEEP_OSC` | conserva gli score `.osc` intermedi (solo renderer supercollider) |

### Flag con valore

| Flag | Default | Variabile Make | Descrizione |
|------|---------|----------------|-------------|
| `--renderer csound\|numpy\|supercollider` | `csound` | `RENDERER` | motore di rendering; valore non valido solleva `InvalidRendererError`, che elenca i tipi validi chiedendoli a `RendererFactory.available_types()` |
| `--jobs N\|auto` | `auto` | `JOBS` | worker del rendering NumPy multi-processo. `auto` = core disponibili - 1 (min 1, via affinity dove disponibile); `1` = sequenziale, campioni bit-identici allo storico; `0`, negativi o non numerici: messaggio + exit 1. Ignorato con `--renderer csound` |
| `--format aiff\|wav\|flac` | `aiff` | `FORMAT` | formato audio; valore non valido: messaggio + exit 1 |
| `--cache-dir DIR` | `cache` | `CACHEDIR` | directory dei manifest di fingerprint |
| `--samples-dir DIR` | `./refs/` (globale `PATHSAMPLES`) | — | directory dei file audio sorgente, per **entrambi** i renderer. Vale per i tre posti da cui un run legge i sample: durata dello stream (`Stream` → `get_sample_duration`), lettura in render (`SampleRegistry` con numpy, SSDIR con csound) e waveform in partitura. Assente: comportamento storico, `./refs/` **relativo al cwd** del processo. Presente senza valore: messaggio + exit 1 (vedi Bounds) |
| `--log-dir DIR` | `logs` | `LOGDIR` | directory dei log di **tutto** il run, con qualunque renderer: logfile di Csound, log degli errori engine (`<basename>_engine.log`, quello che la riga `Dettagli:` indica) e log dei clip. È la cartella che `make setup` crea e `make clean` svuota come `LOGDIR`. Presente senza valore: messaggio + exit 1 (vedi Bounds) |
| `--depfile FILE` | — | — (lo passano le regole MIX di `make/build.mk`) | depfile di make del render (issue #290): il target — l'output, scritto come lo si è passato — dipende dal master e da ogni file che il master importa con `file:` (`Generator.source_files`), con una regola vuota per ogni file importato (la `-MP` di gcc: un file sparito rifà il render invece di fermare make). Scritta subito dopo il caricamento dello YAML, quindi anche da un render che muore più avanti; per sostituzione, mai a metà. Un path che make non sa leggere è un errore invece di una depfile rotta (vedi Bounds). Presente senza valore: messaggio + exit 1 (vedi Bounds) |
| `--orc-path PATH` | `csound/main.orc` | — | orchestra Csound |
| `--incdir DIR` | `src` | — | include dir per Csound |
| `--ssdir DIR` | `--samples-dir`, altrimenti `refs` | — | sample search dir di Csound (variabile d'ambiente SSDIR). Vince su `--samples-dir` quando è esplicito; **non basta da solo** (vedi Bounds) |
| `--sfdir DIR` | `output` | `SFDIR` | sound file dir di Csound |
| `--message-level N` | `134` | — | message level di Csound |
| `--sco-dir DIR` | `generated` | — | destinazione `.sco` (attivo solo con `--keep-sco`) |
| `--sc-synthdef-source PATH` | `supercollider/pge_grain.scd` | `SC_SYNTHDEF_SOURCE` | sorgente della SynthDef del grano (omologo di `--orc-path`) |
| `--sc-synthdef-dir DIR` | `supercollider` | `SC_SYNTHDEF_DIR` | dove sta (o viene scritto) il `.scsyndef` compilato. **Non** `generated/`: quella la svuota `make clean`, e con `CACHE=false` il clean è un prerequisito di `all` — un artefatto persistente lì dentro farebbe ripartire sclang a ogni build |
| `--sc-max-nodes N` | `32768` | `SC_MAX_NODES` | grani che scsynth ammette simultaneamente. Il default di scsynth è 1024: una densità alta con grani lunghi lo supera e il render muore a metà. `0`, negativi o non numerici: messaggio + exit 1 |
| `--sc-block-size N` | `1` | `SC_BLOCK_SIZE` | block size di scsynth. `1` = onset campione-accurati, come `ksmps=1` di `main.orc`; valori più alti accorciano il render e quantizzano gli onset a `N/sr` secondi. `0`, negativi o non numerici: messaggio + exit 1 |
| `--osc-dir DIR` | `generated` | `GENDIR` | destinazione `.osc` (attivo solo con `--keep-osc`) |
| `--reaper-path FILE` | `{yaml_basename}.rpp` | `REAPER_PATH` | percorso del progetto Reaper |
| `--plot-envelopes nomi` | tutti | `PLOT_ENVELOPES` | filtro selettivo degli envelope nella partitura: nomi comma-separated (es. `pitch,density,volume_prob`); nome non valido: messaggio con elenco dei validi + exit 1 |
| `--grain-height duration\|read-span` | `duration` | `GRAIN_HEIGHT` | che cosa misura l'**altezza** del grano sull'asse del buffer nella partitura: `duration` = la durata (la porzione che il grano percorrerebbe leggendo a velocità 1, geometria storica), `read-span` = la porzione che percorre davvero (`durata × |pitch_ratio|`). Valore fuori dai due: messaggio + exit 1 |
| `--magnify-at SPEC` | — | `MAGNIFY_AT` | lente/i di ingrandimento esplicite nella partitura. `SPEC` = target separati da `;`, ciascuno coppie `chiave=valore` separate da `,`. Chiave `t` (tempo s) obbligatoria; opzionali `y` (posizione di lettura), `zoom` (fattore), `out` (raggio cerchio di uscita, frazione figura), `src` (raggio cerchio di partenza, frazione figura; default `out/zoom`), `stream` (stream_id). SPEC malformato (`t` mancante, valore non numerico, chiave ignota): messaggio + exit 1 |

## Bounds

Vincoli tra flag e comportamento nelle combinazioni non valide:

- **`--grain-json` richiede `--per-stream`.** Vincolo di prodotto, non
  tecnico: i grani esistono anche in MIX mode, ma il sidecar
  `{basename}__{stream_id}__grains.json` è pensato per PGE-ui, che lo
  accoppia allo stem audio omonimo nella stessa directory; senza stems
  mancherebbe la controparte audio. Senza `--per-stream` la flag è
  ignorata con warning su stdout (`[grain-json] ignorato: richiede
  --per-stream`) ed **exit 0**: nessun errore rilevabile dal return code.
  Lato Make la combinazione non si forma: `GRAIN_JSON` accumula
  `--grain-json` solo nel ramo `STEMS=true` di `make/build.mk`.
- **`--cache` è effettivo solo con `--per-stream`**: la build incrementale
  esiste solo per stream, e vale per tutti e tre i renderer. Il manifest è
  `cache/{basename}.json`, **uno per progetto**: a separare i backend è il
  fingerprint, che include il `renderer` (issue #228). Senza, passare da un
  renderer all'altro lascerebbe ogni stream `clean` — nessun re-render e in
  `output/` l'audio del backend precedente. Lo stesso vale per il `seed` di
  testa (issue #297), quando il documento ne dichiara uno: cambiarlo rifà
  tutti gli stem, senza svuotare la cache a mano. E per `--format` (issue
  #321): cambiarlo rifà tutti gli stem, anche tornando a un formato già reso
  (vedi [[caching]]). Nota che il DSP non entra nel
  fingerprint: modificare `pge_grain.scd` o `main.orc` non invalida nulla. La
  garbage collection degli stream orfani scatta solo con entrambe attive.
- **`--keep-sco` / `--sco-dir`** hanno effetto solo con `--renderer csound`
  (gli altri renderer non producono `.sco`). Il backend richiede `csound` nel
  PATH: binario assente → `CsoundNotFoundError`, che nomina il rimedio
  (installare csound, oppure `--renderer numpy`; vedi [[errors]]). Fino alla
  issue #241 lo stesso caso usciva come «file YAML non trovato», perché la
  CLI intercettava il `FileNotFoundError` del subprocess con l'handler tenuto
  per il file di configurazione. Dalla #257 quell'handler non esiste più: lo
  YAML mancante ha un tipo suo (`ConfigFileNotFoundError`) e `main()` non
  intercetta nessun builtin lungo la pipeline, quindi il caso non si può
  riaprire aggiungendo una riga nel posto sbagliato.
  Senza `--keep-sco` lo score è un file
  temporaneo e **viene cancellato anche quando il render fallisce** — csound
  assente, exit code diverso da zero, o un errore mentre lo score si scrive:
  il `.sco` di un render fallito si ispeziona con `--keep-sco`, che è la
  modalità in cui quel file non è temporaneo. È anche quello che dice il
  messaggio d'errore, che altrimenti offrirebbe un `Comando:` da rieseguire
  nominando uno score che non c'è più (vedi [[errors]]).
- **Le depfile valgono in MIX (`STEMS=false`), non in STEMS.** In MIX la
  regola è `$(SFDIR)/%.aif: $(YMLDIR)/%.yml`, e make conosce il master e
  nient'altro: con lo stream come file (`file:`, issue #290) modificare
  soltanto uno stream importato lasciava l'audio di prima con un «nothing to
  be done». Le due ricette MIX passano `--depfile $(GENDIR)/<target>.d`
  (`$(notdir $@)`, una per target) e il ramo include
  `$(wildcard $(GENDIR)/*.d)`, come un progetto C fa con `gcc -MD -MP`. In
  STEMS il target è phony: il motore gira a ogni `make` e la cache per
  stream decide cosa rifare, quindi la depfile non serve. Una depfile rimasta
  da un altro target gli aggiunge prerequisiti e non tocca nessun altro;
  `make clean` le toglie con il resto di `$(GENDIR)`.
- **Un nome di file che make non sa leggere ferma il render, non i `make`
  dopo.** La depfile è inclusa da ogni `make`, quindi una sua riga illeggibile
  non costa il render che l'ha scritta: ferma ogni `make` successivo, `make
  clean` compreso — cioè il comando con cui se ne uscirebbe — e resta solo
  cancellarla a mano. `depfile_writer` scappa perciò tutto ciò che make sa
  leggere col backslash (`#`, lo spazio, il tab, `:`, `|`, i caratteri glob
  `*`, `?` e `[`, più `$` raddoppiato e `%` in posizione di target),
  raddoppiando i backslash del nome che
  precedono uno di quei caratteri — la regola di make: un carattere dietro
  2N+1 backslash è N backslash e il carattere letterale, quindi `q\#r.yml`
  scritto `q\\#r.yml` riaprirebbe il commento — e rifiuta il resto con un
  `ValueError` che nomina il file: `;`, l'a capo e un backslash in fondo al
  nome (in fondo a una riga è la continuazione), in ogni posizione; `=`, `|`
  e il tab come *target*, dove make non registrerebbe la regola — in
  silenzio per `=`, che legge l'intera riga come un assegnamento di
  variabile. Un file **importato**
  con uno di quei tre perde la propria regola vuota della `-MP` e tiene la
  dipendenza, che fra i prerequisiti si scrive: l'aggiunta costa l'aggiunta,
  non tutta la depfile.
- **Un nome con caratteri glob nomina quel file, non quelli che gli
  somigliano.** Make espande i target e i prerequisiti come la shell, e gcc
  quei caratteri non li scappa: nudo, `risacca [v2].yml` è una classe di
  caratteri che non trova il file che si chiama così, e con un
  `risacca 2.yml` accanto la dipendenza diventa lui — modificare il file vero
  lascia l'audio di prima, in silenzio. `*` e `?` trovano anche se stessi, e
  nudi rifanno il render per un file che con lo stream non c'entra. Col
  backslash il glob trova quel file e basta; se il file non c'è, make tiene
  la parola com'è scritta sia in testa alla regola vuota della `-MP` sia fra
  i prerequisiti, quindi un file sparito rifà ancora il render.
- **`--log-dir` non è un flag csound**, benché sia stato a lungo scritto in
  mezzo a loro: vale con qualunque renderer, perché i due log che scrive la
  fase di caricamento (errori engine e clip) esistono prima che si scelga un
  backend. Fino alla issue #251 i due logger avevano `./logs` scritto a
  mano: chi passava il flag si ritrovava i log divisi in due posti — quelli
  del renderer dove aveva chiesto, quelli di caricamento sempre nella
  `logs/` del cwd, dove `make clean` con `LOGDIR` diverso non li vedeva
  nemmeno. Anche il lato Make lo teneva fra i `CSOUND_FLAGS`: con il
  renderer di default (`numpy`) `make ... LOGDIR=<dir>` non passava proprio
  il flag, quindi la colonna «Variabile Make» qui sopra valeva solo per
  csound. Ora `--log-dir $(LOGDIR)` sta fra i `PYFLAGS` comuni: vale per
  tutti i renderer, backend nuovi compresi.
- **`--keep-osc` / `--osc-dir` / `--sc-*`** hanno effetto solo con
  `--renderer supercollider`. Il backend richiede `scsynth` nel PATH e,
  la prima volta, `sclang` per compilare la SynthDef: binario assente →
  `SuperColliderNotFoundError`, che nomina quale dei due manca (vedi
  [[errors]]). Dettagli e trade-off in [[supercollider-backend]].
- **`--jobs`** ha effetto solo con `--renderer numpy`. Sotto una soglia di
  grani per render (`PARALLEL_MIN_GRAINS`, `src/pge/rendering/numpy_parallel.py`)
  il path resta sequenziale anche con `--jobs > 1` (l'overhead del pool
  supererebbe il guadagno). Contratto di determinismo: a parità di valore di
  `--jobs` i **campioni** audio sono bit-identici tra run; tra valori diversi
  cambia solo l'ordine delle somme float64 dell'overlap-add (differenza < 1
  LSB a 24 bit, non udibile); `--jobs 1` riproduce esattamente, bit a bit, i
  campioni del rendering sequenziale storico. Nota: il file AIFF float non è
  byte-identico tra run perché libsndfile scrive un timestamp wall-clock nel
  PEAK chunk dell'header; confronta i campioni (`soundfile.read`), non i byte
  grezzi.
- **`--ssdir` non sostituisce `--samples-dir`, nemmeno con `--renderer
  csound`.** SSDIR dice a Csound dove cercare i soundfile *in fase di
  render*, ma la durata del sample la risolve `Stream.__init__` (via
  `get_sample_duration`) prima che esista un renderer, e quel passo legge
  `PATHSAMPLES`. Da un cwd senza `refs/`, `--ssdir /altrove` da solo muore
  con `SampleNotFoundError` esattamente come il renderer numpy — il path
  stampato è `./refs/…`, non SSDIR, e il render non è nemmeno iniziato. La
  precedenza fra i due, quando entrambi contano: `--ssdir` esplicito >
  `--samples-dir` > `refs`. Senza nessuno dei due, SSDIR resta `refs`.
- **`--samples-dir` non entra nel fingerprint della cache.** *Dove* stanno i
  sample non è un parametro dello stem: spostare la directory non marca
  dirty nulla (vedi [[caching]]). Ne consegue che due directory diverse con
  file omonimi possono condividere manifest e stem — ma la cecità non è
  totale, e il confine è la durata dichiarata. Per gli stream **senza**
  `duration` (issue #205) la durata risolta dal file audio *è* nell'hash
  (`StreamCacheManager.compute_fingerprint` aggiunge `sample_dur_sec` quando
  `stream_duration_is_implicit`), e quel valore lo risolve proprio
  `samples_dir`: puntare a un omonimo di lunghezza diversa marca quello
  stream dirty. Resta cieca su due casi: stream con `duration` esplicita, e
  omonimi di pari durata con contenuto diverso — quest'ultimo è la stessa
  proprietà per cui il contenuto del file audio non è mai stato nell'hash.
- **`--show-static`** ha effetto solo insieme a `--visualize`.
- **`--show-voice-offsets`** ha effetto solo insieme a `--visualize`. Gli
  offset per-voce vengono campionati dalle voice strategy
  (`VoiceManager.get_voice_config`) e disegnati come una curva per voce
  (voce 0 = riferimento, esclusa). Gating indipendente da `--show-static`.
- **`--plot-envelopes`** ha effetto solo insieme a `--visualize`; la
  validazione dei nomi avviene comunque (nome ignoto → exit 1 anche senza
  `--visualize`). Il filtro è ortogonale a `--show-static`: un parametro
  statico elencato nel filtro appare solo se c'è anche `--show-static`.
  Nomi validi = chiavi di `ENVELOPE_COLORS`
  (`src/pge/rendering/score_visualizer.py`, costante `PLOT_ENVELOPE_KEYS`).
  Non tutti i nomi sono parametri scrivibili nello YAML: `effective_density`
  è **derivato**, la densità reale in grani/secondo della voce 0
  (`fill_factor(t) / grain_duration(t)`), campionata da
  `DensityController.density_curve`. Appare in modalità `fill_factor` e con
  `grain.iot`, dove è la densità che emerge dai grani; in modalità `density`
  sarebbe la copia della curva `density`, già disegnata sotto il suo nome.
  `map` è il nome di **tutte le curve delle mappe** (`map__m1`, `map__m1.y`:
  il valore di ogni mappa dichiarata in `maps:`), e `grain_iot` la curva
  dell'attesa fra due grani. Il nome di un parametro seleziona anche i suoi
  valori realizzati, quando è scritto come espressione (issue #314).
- **`--magnify` / `--magnify-at`** hanno effetto solo insieme a
  `--visualize` (come `--show-static`); la validazione di `--magnify-at`
  avviene comunque (SPEC malformato → exit 1 anche senza `--visualize`). Le
  due si combinano: `--magnify` aggiunge la lente automatica (cluster più
  denso) e `--magnify-at` i target espliciti, che compaiono solo sulla
  pagina che contiene il loro `t`. I quattro controlli per target sono
  indipendenti: coordinate (`t`,`y`), `zoom`, cerchio di uscita (`out`),
  cerchio di partenza (`src`); con più lenti sulla stessa pagina la
  proiezione usa l'angolo configurato in `magnify_defaults['corner']` e può
  sovrapporsi (limite noto dell'MVP).
  Ogni lente proietta inoltre il proprio istante sulla corsia envelope del
  suo stream: verticale tratteggiata a `x = t` più un marker col valore
  reale su ogni curva che incrocia. Non ha una flag propria — è parte della
  lente — e si spegne dalla config del visualizer
  (`magnify_projection['enabled']`, con `linestyle`/`linewidth`/`alpha`/
  `markersize`/`labels` per lo stile). Niente da proiettare, niente
  disegnato: stream senza curve dinamiche, o istante fuori dall'estensione
  dello stream.
- **`--bw`** ha effetto solo insieme a `--visualize`. E' un interruttore,
  quindi non ha valore da validare: scritto senza `--visualize` non fa nulla e
  non e' un errore. Non e' un modo a parte ma un insieme di **default**
  diversi, tutti sovrascrivibili chiave per chiave dalla config del visualizer
  (`ScoreVisualizer(config=...)`, `api.export_score_pdf(config=...)`); i
  dizionari-dato (`envelope_colors`, `envelope_styles`) si fondono sul preset,
  non sui default cromatici. Si combina con gli altri flag della partitura:
  e' una tavolozza, non un modo di lettura. Un effetto va dichiarato perche'
  non e' gratuito: l'alpha dei grani viene **fissata**, quindi in `--bw` il
  volume non si legge piu' nel riempimento del grano — sul fondo bianco alpha
  e luminanza del grigio sono lo stesso canale, e lasciarla libera
  cancellerebbe il segno del detune che il preset esiste per salvare. Dettagli
  e come riaprirla: [[print-score-bw]].
- **`--grain-height`** ha effetto solo insieme a `--visualize`; la
  validazione del valore avviene comunque (valore ignoto → exit 1 anche
  senza `--visualize`), come per `--plot-envelopes`. Il valore è un modo di
  lettura dell'asse Y, non una correzione da applicare sempre: `read-span`
  cambia la geometria di **ogni** grano trasposto, quindi due partiture
  della stessa composizione nei due modi non sono confrontabili a occhio —
  per questo il modo attivo è scritto nell'etichetta dell'asse
  (`Read position (s)` / `(grain height = read span)`). Vale per entrambe
  le forme del grano (`grain_shape: arrow` e `window`) e per il contenuto
  della lente, che passa dallo stesso disegno. Con `read-span` un grano
  veloce vicino alla fine del sample supera `sample_duration` più spesso di
  prima e viene **tagliato** dal bordo del subplot: il renderer invece
  wrappa (`read_indices % n_source`), quindi lì la figura tace su una
  porzione che l'audio contiene (vedi issue #223, punto 2).
- Le flag con valore leggono il token successivo in `sys.argv`; se manca,
  la flag viene ignorata senza errore. **Tre eccezioni: `--samples-dir`,
  `--log-dir` e `--depfile`**, che con il valore mancante stampano un
  messaggio ed escono con 1. Il silenzio costa poco sugli altri flag, mentre
  qui ricadrebbe rispettivamente su `./refs/` e su `logs` — cioè proprio le
  directory da cui i due flag servono ad andarsene — e, per `--depfile`, su
  un render senza depfile, cioè su un make che continua a non vedere i file
  importati: in tutti e tre i casi il fallimento somiglierebbe al successo. Per `--log-dir` la deroga è arrivata con la issue #251: finché
  spostava solo il logfile di Csound il silenzio era innocuo, da quando
  governa anche il log degli errori engine manda a cercare quel log dove
  non è (la riga `Dettagli:` nomina la directory di default, non quella
  chiesta).

## Esempi

```bash
# Mix singolo, renderer numpy, formato wav
python src/main.py configs/brano.yml output/brano.wav --renderer numpy --format wav

# Stems + cache + sidecar JSON dei grani (pattern PGE-ui)
python src/main.py configs/brano.yml output/brano.aif \
  --renderer numpy --per-stream --cache --grain-json

# Equivalente via Make
make all FILE=brano STEMS=true CACHE=true GRAIN_JSON=true RENDERER=numpy

# Rendering sequenziale: campioni bit-identici allo storico (riproducibilita' esatta)
python src/main.py configs/brano.yml --renderer numpy --jobs 1

# Numero esplicito di worker via Make (vuoto = auto = core-1)
make all FILE=brano RENDERER=numpy JOBS=4

# Sample fuori dal checkout del motore: render da una directory di lavoro
# qualsiasi (nessun refs/ nel cwd), con entrambi i renderer
python src/main.py brano.yml output/brano.wav \
  --renderer numpy --format wav --samples-dir /media/wavs
python src/main.py brano.yml output/brano.aif \
  --renderer csound --samples-dir /media/wavs   # alimenta anche SSDIR

# Mix con le dipendenze per make: il master e i file importati con `file:`
# (e' cio' che fanno le regole MIX di make/build.mk)
python src/main.py configs/brano.yml output/brano.aif \
  --renderer numpy --depfile generated/brano.aif.d

# Debug csound: conserva gli .sco intermedi
python src/main.py configs/brano.yml --renderer csound --keep-sco --sco-dir generated

# SuperCollider (NRT), stems, score .osc conservati per ispezione
python src/main.py configs/brano.yml output/brano.aif \
  --renderer supercollider --per-stream --keep-osc

# SuperCollider più veloce, onset quantizzati a 64 campioni (1.33 ms a 48 kHz)
python src/main.py configs/brano.yml --renderer supercollider --sc-block-size 64

# Partitura con i soli envelope di pitch e density
python src/main.py configs/brano.yml --visualize --plot-envelopes pitch,density

# Equivalente via Make
make all FILE=brano AUTOVISUAL=true PLOT_ENVELOPES=pitch,density

# Partitura in cui l'altezza del grano e' la porzione di sample letta davvero
python src/main.py configs/brano.yml --visualize --grain-height read-span

# Equivalente via Make
make all FILE=brano AUTOVISUAL=true GRAIN_HEIGHT=read-span

# Partitura leggibile in stampa bianco e nero (figure di un paper)
python src/main.py configs/brano.yml --visualize --bw

# Equivalente via Make
make all FILE=brano AUTOVISUAL=true BW=true

# Partitura con lente automatica sul cluster piu' denso di ogni pagina
python src/main.py configs/brano.yml --visualize --magnify

# Lente esplicita (auto + un target a t=14s, posizione 2.7, zoom 10)
python src/main.py configs/brano.yml --visualize --magnify \
  --magnify-at "t=14,y=2.7,zoom=10,out=0.12,src=0.04"

# Due lenti esplicite via Make (target separati da ';')
make all FILE=brano AUTOVISUAL=true MAGNIFY_AT="t=5;t=14,zoom=12"
```

## Versionato da

- `src/main.py` — parsing `sys.argv` e default (funzione `main()`)
- `make/build.mk` — accumulo flag in `PYFLAGS` per ramo `STEMS`/`RENDERER`
- `Makefile` (root) — default delle variabili Make
- Ultimo allineamento: vedi `last_synced_commit` in frontmatter
