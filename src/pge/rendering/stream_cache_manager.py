# src/rendering/stream_cache_manager.py
"""
StreamCacheManager

Gestisce il caching incrementale degli stream granulari.

Responsabilita':
- Calcolare il fingerprint SHA-256 del dict YAML di ogni stream, escludendo
  le chiavi non-audio (solo/mute, vedi FINGERPRINT_IGNORE_KEYS), insieme a
  cio' da cui lo stem dipende e che lo stream non dice (FINGERPRINT_AXES)
- Persistere il manifest {stream_id: fingerprint} su disco come JSON
- Decidere quali stream sono dirty (fingerprint cambiato o .aif assente)
- Aggiornare il manifest dopo una build riuscita

Un stream e' dirty se:
  1. Il suo stream_id non e' nel manifest, oppure
  2. Il fingerprint corrente non corrisponde a quello salvato, oppure
  3. Il file .aif di output non esiste sul disco (con aif_path fornito)
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict
from typing import Dict, List, Optional

from pge.core.stream_config import stream_duration_is_implicit
from pge.rendering.audio_format import AudioFormat, DEFAULT_FORMAT


# Chiavi escluse dal fingerprint: cambiano QUALI stream vengono renderizzati
# (vedi pge.engine.solo_mute.filter_solo_mute), non il contenuto audio del
# singolo stem.
# Includerle marcherebbe lo stem dirty a ogni toggle, forzando re-render inutili.
# Allineato al lato JS di PGE-ui (backend.js FP_IGNORE). Issue #108.
# NOTA: 'onset' resta volutamente FUORI da questo set — l'engine lo include
# nell'hash (divergenza nota e accettata rispetto al JS, PGE-ui #39).
FINGERPRINT_IGNORE_KEYS = frozenset({"solo", "mute"})

# Versione della semantica di variazione del motore.
#
# Il fingerprint di uno stem non puo' essere solo il testo YAML: se il MOTORE
# cambia il significato di una chiave a YAML invariato, l'hash resta identico,
# lo stem resta marcato 'clean' e si continua ad ascoltare l'audio vecchio
# senza nessun errore. Il manifest su disco non porta traccia della versione
# del motore, quindi la traccia va messa qui.
#
# Bumpare a ogni modifica che cambia i VALORI prodotti a parita' di YAML:
# formule delle distribuzioni, delle VariationStrategy, derivazione degli RNG.
# Un bump marca dirty ogni stream di ogni progetto: un re-render completo al
# primo run, poi la cache incrementale riparte normalmente.
#
# 1 -> semantica storica (uniform ±range/2, gaussian con range = sigma)
# 2 -> range e' sempre la larghezza della banda; gaussian troncata con
#      sigma = larghezza/6; introdotta l'ancora range_anchor
# 3 -> loop_unit non eredita piu' da time_mode (issue #222): su uno stream
#      'normalized' senza loop_unit, pointer.start e i parametri di loop
#      restano in secondi invece di essere scalati per sample_dur_sec
VARIATION_SEMANTICS_VERSION = 3

# Gli assi del fingerprint: le chiavi che il payload di `compute_fingerprint`
# puo' contenere, cioe' tutto cio' da cui il motore dichiara che uno stem
# dipende. `stream` e' il testo dello stream; gli altri sono le dipendenze che
# quel testo non dice -- la semantica, il backend, la durata del sample quando
# `duration` manca (#205), il seed di testa quando il documento ne dichiara
# uno (#297), il formato audio quando non e' l'aif (#321).
#
# Esiste per chi legge il motore senza importarlo: il bridge di PGE-ui legge
# il sorgente per AST (`engine_introspect.py`), e deve poter sapere se su
# QUESTO motore un cambio di seed rifa' gli stem, o se un render incrementale
# rispondera' `clean` su stem vecchi (PGE-ui#207). Per questo e' una tupla
# letterale di stringhe, che `ast.literal_eval` legge senza risolvere nomi.
# Che dica il vero lo pretendono i test, nelle due direzioni: nessuna chiave
# del payload fuori dall'elenco, nessuna voce che nessun payload contenga.
FINGERPRINT_AXES = ('semantics', 'stream', 'renderer', 'sample_dur_sec',
                    'seed', 'audio_format')


class StreamCacheManager:
    """
    Gestore del cache incrementale per gli stream granulari.

    Args:
        cache_path: path del file manifest JSON su disco
        samples_dir: directory dei sample audio, usata solo per risolvere la
            durata di uno stream che non dichiara `duration` (issue #205).
            None -> fallback su PATHSAMPLES, come nel resto del motore.
        renderer_type: backend che produce gli stem ('numpy' | 'csound' |
            'supercollider'). Entra nel fingerprint: lo stesso YAML reso da
            due backend diversi da' due file diversi (issue #228).
        seed: il seed di testa che il documento DICHIARA, o None se non ne
            dichiara uno (issue #297). Entra nel fingerprint: ogni RNG del
            motore deriva da `(seed, rng_group o stream_id, componente)`,
            quindi lo stesso stream con un altro seed e' un altro stem. Non
            il seed di sessione che il Generator pesca quando il documento
            tace: cambia a ogni run, e nell'hash invaliderebbe ogni stem a
            ogni render (vedi `Generator.declared_seed`).
        audio_format: il formato in cui si scrivono gli stem (issue #321).
            Entra nel fingerprint quando non e' l'aif: il manifest ha una
            riga per stream, e senza non sa per quale file l'ha scritta.
    """

    def __init__(self, cache_path: str, samples_dir: Optional[str] = None,
                 renderer_type: Optional[str] = None, seed=None,
                 audio_format: AudioFormat = DEFAULT_FORMAT):
        self.cache_path = cache_path
        self.samples_dir = samples_dir
        self.renderer_type = renderer_type
        self.seed = seed
        self.audio_format = audio_format

    def _sample_dur_sec(self, sample) -> Optional[float]:
        """Durata del sample, o None se non risolvibile.

        Non solleva: un sample introvabile fara' fallire il render con il suo
        errore, e non e' compito del fingerprint anticiparlo — qui produrrebbe
        solo un crash prima del messaggio giusto.
        """
        if not isinstance(sample, str) or not sample:
            return None
        from pge.shared.utils import get_sample_duration
        try:
            return get_sample_duration(sample, base_path=self.samples_dir)
        except Exception:
            return None

    # =========================================================================
    # FINGERPRINT
    # =========================================================================

    def compute_fingerprint(self, stream_dict: dict) -> str:
        """
        Calcola il fingerprint SHA-256 del dict YAML raw di uno stream.

        La serializzazione usa sort_keys=True per garantire stabilita'
        indipendentemente dall'ordine delle chiavi nel dict.

        Le chiavi in FINGERPRINT_IGNORE_KEYS (solo/mute) vengono escluse: non
        influenzano l'audio del singolo stem, solo quali stream renderizzare.

        Nell'hash entra anche VARIATION_SEMANTICS_VERSION: lo stem dipende dal
        testo YAML E dalla semantica con cui il motore lo interpreta, e la
        seconda puo' cambiare a YAML fermo. Le altre dipendenze di questo
        genere sono elencate in FINGERPRINT_AXES.

        Args:
            stream_dict: dict parametri dello stream dallo YAML

        Returns:
            Stringa esadecimale SHA-256 di 64 caratteri
        """
        serialized = json.dumps(self._payload(stream_dict), sort_keys=True)
        return hashlib.sha256(serialized.encode('utf-8')).hexdigest()

    def _payload(self, stream_dict: dict) -> dict:
        """Il dict che `compute_fingerprint` hasha. Le sue chiavi stanno in
        FINGERPRINT_AXES, ed e' quello che i test confrontano con l'elenco."""
        filtered = {
            k: v for k, v in stream_dict.items()
            if k not in FINGERPRINT_IGNORE_KEYS
        }
        payload = {
            'semantics': VARIATION_SEMANTICS_VERSION,
            'stream': filtered,
            # Il backend sta accanto a VARIATION_SEMANTICS_VERSION perche' e'
            # la stessa classe di dipendenza: qualcosa da cui lo stem dipende
            # e che il testo YAML non dice. Senza, rendere con un backend e
            # rilanciare con un altro lascia ogni stream `clean` -- e in
            # output l'audio del primo, annunciato come del secondo. Il
            # confronto A/B fra backend, che #228 esiste per rendere
            # possibile, era esattamente lo scenario rotto.
            'renderer': self.renderer_type,
        }
        # `duration` omessa (issue #205): la lunghezza dello stem viene dal file
        # audio, e il contenuto del file non e' mai stato nell'hash. Entra qui la
        # sola durata risolta — l'unica dipendenza che il default introduce —
        # cosi' sostituire il sample con uno piu' lungo non lascia montato uno
        # stem della lunghezza vecchia. Il contenuto resta fuori: hashare i
        # campioni costerebbe quanto rirenderizzare.
        #
        # Il predicato e' quello del motore, importato e non riscritto: se il
        # default cambiasse (es. anche `0` trattato come assente) le due letture
        # divergerebbero, e uno stream con durata ereditata resterebbe clean al
        # cambiare del sample.
        #
        # La chiave si aggiunge SOLO quando `duration` manca: uno stream che la
        # dichiara produce il payload identico a prima, quindi nessuno stem gia'
        # renderizzato viene invalidato da questa modifica.
        if stream_duration_is_implicit(stream_dict):
            sample_dur = self._sample_dur_sec(stream_dict.get('sample'))
            if sample_dur is not None:
                payload['sample_dur_sec'] = sample_dur
        # Il seed di testa (issue #297), con la regola di `sample_dur_sec`: la
        # chiave entra solo quando il documento dichiara un seed. Un progetto
        # senza seed produce il payload di prima e nessuno stem si invalida
        # -- senza seed la realizzazione non e' riproducibile comunque.
        #
        # Il seed entra come lo legge la derivazione degli RNG, che lo scrive
        # in una stringa (`f"{seed}:{stream_id}:..."`, shared/seeding.py):
        # due seed sono lo stesso seed quando quella stringa coincide.
        # `1441` e `'1441'` danno gli stessi grani e lo stesso fingerprint,
        # `1441` e `1441.0` no. Il JSON del valore nudo distinguerebbe il
        # primo caso (un re-render per niente) e morirebbe su una data, che
        # e' cio' che `yaml.safe_load` fa di `seed: 2026-10-10`.
        if self.seed is not None:
            payload['seed'] = f"{self.seed}"
        # Il formato audio (issue #321). Aif e wav dello stesso stream sono
        # due file con una riga sola nel manifest: un render wav la aggiornava,
        # e al ritorno all'aif la riga coincideva e il file c'era -- quello di
        # una versione precedente del documento. Con il formato nell'hash la
        # riga vale per l'ultimo formato reso, e cambiarlo rifa' lo stem.
        #
        # Ancora la regola del seed: con il formato di default la chiave non
        # c'e', e gli stem aif gia' resi restano validi. Entra il formato
        # intero e non la sola etichetta, perche' l'API accetta un
        # `AudioFormat` del chiamante: due codifiche diverse possono chiamarsi
        # `wav` tutte e due.
        if self.audio_format != DEFAULT_FORMAT:
            payload['audio_format'] = asdict(self.audio_format)
        return payload

    # =========================================================================
    # PERSISTENZA
    # =========================================================================

    def load(self) -> Dict[str, str]:
        """
        Carica il manifest dal disco.

        Returns:
            Dict {stream_id: fingerprint}, vuoto se il file non esiste
            o e' malformato.
        """
        if not os.path.exists(self.cache_path):
            return {}
        try:
            with open(self.cache_path, 'r') as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}

    def save(self, manifest: Dict[str, str]) -> None:
        """
        Salva il manifest su disco.

        Crea la directory genitore se non esiste.

        Args:
            manifest: dict {stream_id: fingerprint} da persistere
        """
        os.makedirs(os.path.dirname(self.cache_path) or '.', exist_ok=True)
        with open(self.cache_path, 'w') as f:
            json.dump(manifest, f, indent=2)

    # =========================================================================
    # DIRTY DETECTION
    # =========================================================================

    def is_dirty(self, stream_dict: dict, aif_path: Optional[str]) -> bool:
        if 'stream_id' not in stream_dict:
            raise ValueError(
                "stream_dict deve contenere 'stream_id' per il lookup nel manifest"
            )

        stream_id = stream_dict['stream_id']
        manifest = self.load()
        
        current_fp = self.compute_fingerprint(stream_dict)

        if stream_id not in manifest:
            return True

        if manifest[stream_id] != current_fp:
            return True

        if aif_path is not None and not os.path.exists(aif_path):
            return True

        return False

    def get_dirty_stream_dicts(
        self,
        stream_dicts: List[dict],
        aif_dir: Optional[str],
        aif_prefix: Optional[str] = None,
        ext: str = '.aif',
    ) -> List[dict]:
        dirty = []
        for d in stream_dicts:
            stream_id = d.get('stream_id', '')
            if aif_dir is not None:
                filename = f"{aif_prefix}__{stream_id}{ext}" if aif_prefix else f"{stream_id}{ext}"
                aif_path = os.path.join(aif_dir, filename)
            else:
                aif_path = None

            dirty_flag = self.is_dirty(d, aif_path=aif_path)
            status = "DIRTY" if dirty_flag else "clean"
            print(f"[CACHE] {stream_id}: {status}", flush=True)

            if dirty_flag:
                dirty.append(d)

        print(f"[CACHE] {len(dirty)}/{len(stream_dicts)} stream da ricompilare", flush=True)
        return dirty

    # =========================================================================
    # AGGIORNAMENTO POST-BUILD
    # =========================================================================

    def garbage_collect(
        self,
        current_stream_ids: List[str],
        aif_dir: Optional[str] = None,
        aif_prefix: Optional[str] = None,
        ext: str = '.aif',
    ) -> List[str]:
        """
        Rimuove dal manifest le entry di stream non piu' presenti nel YAML corrente.
        Cancella i file .aif orfani se aif_dir e' specificato.

        Args:
            current_stream_ids: lista degli stream_id attualmente nel YAML
            aif_dir: directory dove cercare i file .aif (None = non toccare filesystem)
            aif_prefix: prefisso del nome file (es. 'PGE_test' → 'PGE_test__{sid}.aif')

        Returns:
            Lista degli stream_id rimossi (orfani)
        """
        manifest = self.load()
        current_ids = set(current_stream_ids)
        stale_ids = [sid for sid in manifest if sid not in current_ids]

        for sid in stale_ids:
            if aif_dir is not None:
                filename = f"{aif_prefix}__{sid}{ext}" if aif_prefix else f"{sid}{ext}"
                aif_path = os.path.join(aif_dir, filename)
                if os.path.exists(aif_path):
                    os.unlink(aif_path)
            del manifest[sid]

        if stale_ids:
            self.save(manifest)

        return stale_ids

    def update_after_build(self, stream_dicts: List[dict]) -> None:
        """
        Aggiorna il manifest con i fingerprint correnti degli stream buildati.

        Preserva le entry gia' presenti per gli stream non toccati.

        Args:
            stream_dicts: lista dei stream dict appena compilati
        """
        manifest = self.load()
        for d in stream_dicts:
            stream_id = d['stream_id']
            manifest[stream_id] = self.compute_fingerprint(d)
        self.save(manifest)
