---
slug: caching
type: explanation
status: stable
tags: [caching, rendering, csound, supercollider]
sources:
  - src/pge/rendering/stream_cache_manager.py
  - src/pge/rendering/audio_format.py
  - src/pge/engine/generator.py
  - src/pge/api.py
  - src/pge/cli.py
last_synced_commit: c6682c4
---

# Stream Cache Manager — caching incrementale

**Documenti collegati:** [[INDEX]] · [[architecture]] · [[yaml]] · [[reaper]]

---

## Problema

Re-rendering completo di una composizione granulare è costoso: ogni stream può richiedere minuti di sintesi Csound. Modificare un singolo stream e dover rifare tutta la sessione è friction inaccettabile durante composizione iterativa.

## Modello

Caching per-stream con fingerprint contenuto. Attivo con `STEMS=true CACHE=true` su tutti e tre i backend (`csound`, `numpy`, `supercollider`); il mix non ne beneficia perché è atomico, senza granularità per-stream.

**Componente:** `StreamCacheManager`.

**Manifest:** `cache/{yaml_basename}.json` — dict `{stream_id: sha256_fingerprint}`. Uno per progetto, non per backend né per formato audio: la separazione sta nel fingerprint, così il GC continua a vedere tutti gli stem e il path resta quello che PGE-ui già legge. La riga di uno stream vale quindi per l'ultimo backend e l'ultimo formato con cui è stato reso.

**API:**

- `compute_fingerprint(stream_dict)` — SHA-256 del dict YAML dello stream, escluse le chiavi non-audio in `FINGERPRINT_IGNORE_KEYS` (`solo`, `mute`): toggle di solo/mute cambia *quali* stream renderizzare, non il contenuto del singolo stem, quindi non deve marcarlo dirty (issue #108). `onset` resta invece incluso (divergenza nota col lato JS, PGE-ui #39). Nel payload entrano anche `VARIATION_SEMANTICS_VERSION` e `renderer` (issue #228): sono dipendenze dello stem che il testo YAML non dichiara — la semantica con cui il motore lo interpreta, e il backend che lo rende. Senza `renderer`, rendere con un backend e rilanciare con un altro lascerebbe ogni stream `clean`, con in output l'audio del primo annunciato come del secondo. Della stessa classe è il **seed** di testa (issue #297): ogni RNG del motore deriva da `(seed, rng_group o stream_id, componente)`, quindi lo stesso stream con un altro seed è un altro stem. Entra come `sample_dur_sec`, solo quando serve: solo se il documento **dichiara** un seed (`Generator.declared_seed`, non il seed di sessione che il Generator pesca quando il documento tace — diverso a ogni run, invaliderebbe ogni stem a ogni render), e come lo legge la derivazione, cioè come stringa (`1441` e `'1441'` sono lo stesso seed, `1441.0` no). Un progetto senza seed produce il payload di prima: nessuno stem si invalida. Con la stessa regola entra il **formato audio** (issue #321), solo quando non è l'aif: vedi sotto
- `FINGERPRINT_AXES` — le chiavi che il payload può contenere (`semantics`, `stream`, `renderer`, `sample_dur_sec`, `seed`, `audio_format`), come tupla letterale: chi legge il motore per AST senza importarlo (il bridge di PGE-ui, PGE-ui#207) ne ricava da cosa dipende uno stem su *quel* motore — per esempio se un cambio di seed rifà gli stem o se un render incrementale risponde `clean` su stem vecchi. I test la tengono vera nelle due direzioni (nessuna chiave del payload fuori dall'elenco, nessuna voce che nessun payload contenga), e il registro della superficie (`tests/test_downstream_surface.py`) ne pretende la leggibilità per AST
- `is_dirty(stream_dict, aif_path)` — True se stream_id assente, fingerprint cambiato, o file .aif assente

**Il formato audio** (issue #321). Aif, wav e flac dello stesso stream sono
file diversi con una riga sola nel manifest, e `is_dirty` chiede soltanto che
il fingerprint coincida e che il file esista. Senza il formato nell'hash, un
documento reso in aif, modificato e reso in wav, e poi reso di nuovo in aif
dava `clean`: il giro wav aveva aggiornato la riga, e l'`.aif` c'era, ma era
quello del documento di prima. Ora:

- cambiare `--format` rifà tutti gli stem, anche quando si torna a un formato
  già reso e il documento non è cambiato. È il prezzo di avere una riga sola:
  il manifest non sa se il file dell'altro formato è ancora buono;
- con l'aif, il formato di default, la chiave `audio_format` non c'è e il
  payload è quello di prima: gli stem aif già resi restano validi. Quelli wav e
  flac si rifanno una volta, al primo render dopo l'aggiornamento;
- vale per tutti i backend, e conta il formato intero (estensione, contenitore,
  codifica), non la sua etichetta: l'API accetta anche un `AudioFormat`
  costruito dal chiamante.

**Stream importati con `file:`** (issue #290): il cache manager non li vede
come tali. La risoluzione avviene in `Generator.load_yaml`, e quello che arriva
al fingerprint e al GC è lo stream già risolto — lo stesso dict dello stream
scritto per intero nel master. Ne seguono tre cose, misurate da
`TestStreamFile` (`tests/e2e/test_cache_e2e.py`, csound via `make`) e dal
gemello numpy in `tests/engine/test_stream_files.py`: modificare il file
importato marca dirty quello stream e nessun altro; spostare uno stream dal
master a un file non lo marca dirty; i top-level del file importato (`seed`,
`duration`, `bpm`), che lo stream risolto non porta, non toccano il
fingerprint. Il seed che conta è quello del master (issue #297): è l'unico con
cui il motore rende, quindi cambiarlo rifà tutti gli stem, importati compresi,
mentre cambiare quello del file importato non rifà niente — nemmeno quando il
master non ne dichiara uno, e il brano si rende col seed di sessione. Il GC
legge gli id da `generator.data`, cioè dal documento risolto: una voce `file:`
non risolta non avrebbe `stream_id`, e il suo stem verrebbe cancellato come
orfano a ogni render.
- `update_after_build(stream_dicts)` — aggiorna manifest con fingerprint correnti
- `garbage_collect(current_stream_ids, aif_dir, aif_prefix)` — rimuove dal manifest gli stream non più nel YAML; cancella `.aif` orfani

**Flusso build:**

```
1. GC: rimuove entry manifest + .aif orfani per stream rimossi dal YAML
2. Per ogni stream: is_dirty(...) → False → skip; True → render + update_after_build
3. update_after_build aggiorna fingerprint
```

## Trade-off

| Scelta | Alternativa | Perché questa |
|--------|-------------|---------------|
| Fingerprint SHA-256 dict raw | Hash file `.csd` generato | Fingerprint sopra YAML è insensibile a riformatazioni del `.csd`; più stabile |
| Cache solo per Csound stems | Cache anche NumPy/mix | NumPy già veloce; mix è atomico (no granularità per-stream) |
| Manifest JSON sul filesystem | DB embedded (sqlite) | JSON è ispezionabile a mano, diff-friendly, no dipendenze extra |
| Formato audio nel fingerprint | Una riga per stream e formato | Il manifest non cambia forma e quelli esistenti restano leggibili; in cambio, chi alterna due formati rifà gli stem a ogni cambio (issue #321) |
| GC implicito a ogni build | GC manuale via comando | UX: l'utente non deve ricordare di pulire |

## Implicazioni codice

- `src/pge/rendering/stream_cache_manager.py` — implementazione
- `src/pge/engine/generator.py` — `Generator.declared_seed`, il seed che entra nel fingerprint (issue #297)
- `src/pge/api.py` — `_make_cache_manager`, che passa al cache manager backend, `samples_dir`, seed dichiarato e formato audio
- `src/pge/rendering/rendering_engine.py` — orchestrazione (GC + dirty check + update)
- `src/pge/rendering/csound_renderer.py` — usa cache via `render_single_stream`
- `src/pge/rendering/audio_format.py` — `AudioFormat` e `DEFAULT_FORMAT`, l'aif: il formato che non aggiunge la chiave (issue #321)
- `tests/rendering/test_cache_formato.py` — i tre giri aif, wav, aif, sul render vero (issue #321)
- `tests/e2e/test_cache_e2e.py` — copertura E2E (15 test): first build, incremental, partial rebuild, GC

**Trappola:** il DSP scritto a mano — `csound/main.orc`, `supercollider/pge_grain.scd` — non entra nel fingerprint. Modificarlo lascia tutti gli stem `clean`: il fingerprint sa *quale* backend, non *quale versione* del suo DSP. Rimedio: `make clean-file FILE=<nome>`.

**Trappola:** cambi di sample/audio sorgente NON sono coperti dal fingerprint del dict YAML. Se il file `.wav` referenziato cambia ma il YAML no, lo stream resta `clean`. Workaround: cambia un campo dummy (es. commento o flag) per forzare dirty.

**Trappola:** un manifest scritto prima della #321 non dice in che formato sono gli stem. Se l'ultimo render prima dell'aggiornamento era wav o flac, e sul disco c'è un `.aif` più vecchio, il primo render aif dopo l'aggiornamento può ancora dare `clean` su quel file. Capita solo lì: al primo render in wav o flac la riga prende il formato. Rimedio: cancellare `cache/{yaml_basename}.json`.

## Vedi anche

- [[architecture]] — contesto rendering pipeline
- [[yaml]] — input YAML su cui si computa il fingerprint
- [[reaper]] — workflow consumo file `.aif` post-cache
