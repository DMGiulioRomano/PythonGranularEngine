# tests/rendering/test_stream_cache_manager.py
"""
test_stream_cache_manager.py

Suite completa di test per il modulo stream_cache_manager.py.

Coverage target: 100%

Sezioni:
1.  TestFingerprintComputation   - calcolo hash SHA-256 da dict YAML
2.  TestCachePersistence         - load/save del manifest JSON su disco
3.  TestDirtyDetection           - logica dirty: hash cambiato o .aif assente
4.  TestDirtyStreamFiltering     - get_dirty_stream_dicts() su lista mista
5.  TestCacheUpdate              - aggiornamento manifest dopo build

Strategia:
- tmp_path (pytest) per tutti i file su disco: nessun side effect.
- os.path.exists mockato dove serve isolare il check del .aif.
- Nessuna dipendenza da Generator, Stream o Csound.
  StreamCacheManager e' un modulo autonomo.
"""

import datetime
import itertools
import json
import os
import pytest
from unittest.mock import patch

from pge.rendering import stream_cache_manager as scm
from pge.rendering.audio_format import AudioFormat, FORMATS
from pge.rendering.stream_cache_manager import StreamCacheManager


# =============================================================================
# FIXTURES
# =============================================================================

@pytest.fixture
def cache_path(tmp_path):
    """Path del manifest JSON in una directory temporanea."""
    return str(tmp_path / "test_cache.json")


@pytest.fixture
def manager(cache_path):
    """StreamCacheManager fresco, nessun manifest su disco."""
    return StreamCacheManager(cache_path=cache_path)


@pytest.fixture
def simple_stream_dict():
    """Dict YAML minimale per un singolo stream."""
    return {
        'stream_id': 's1',
        'onset': 0.0,
        'duration': 10.0,
        'sample': 'piano.wav',
        'volume': -6.0,
        'pitch': {'ratio': 1.0},
    }


@pytest.fixture
def two_stream_dicts():
    """Lista di due stream dict distinti."""
    return [
        {
            'stream_id': 's1',
            'onset': 0.0,
            'duration': 10.0,
            'sample': 'piano.wav',
        },
        {
            'stream_id': 's2',
            'onset': 10.0,
            'duration': 5.0,
            'sample': 'strings.wav',
        },
    ]


# =============================================================================
# 1. FINGERPRINT COMPUTATION
# =============================================================================

class TestFingerprintComputation:
    """Test calcolo fingerprint SHA-256 da dict YAML raw."""

    def test_same_dict_produces_same_fingerprint(self, manager, simple_stream_dict):
        """Lo stesso dict produce sempre lo stesso hash."""
        fp1 = manager.compute_fingerprint(simple_stream_dict)
        fp2 = manager.compute_fingerprint(simple_stream_dict)
        assert fp1 == fp2

    def test_different_dicts_produce_different_fingerprints(self, manager):
        """Dict con valori diversi producono hash diversi."""
        d1 = {'stream_id': 's1', 'volume': -6.0}
        d2 = {'stream_id': 's1', 'volume': -12.0}
        assert manager.compute_fingerprint(d1) != manager.compute_fingerprint(d2)

    def test_key_order_does_not_affect_fingerprint(self, manager):
        """L'ordine delle chiavi nel dict non cambia il fingerprint."""
        d1 = {'stream_id': 's1', 'onset': 0.0, 'sample': 'a.wav'}
        d2 = {'sample': 'a.wav', 'stream_id': 's1', 'onset': 0.0}
        assert manager.compute_fingerprint(d1) == manager.compute_fingerprint(d2)

    def test_fingerprint_is_string(self, manager, simple_stream_dict):
        """Il fingerprint e' una stringa esadecimale."""
        fp = manager.compute_fingerprint(simple_stream_dict)
        assert isinstance(fp, str)
        assert len(fp) == 64  # SHA-256 hex digest

    def test_nested_dict_included_in_fingerprint(self, manager):
        """Strutture annidate (envelope, pitch) sono incluse nell'hash."""
        d1 = {'stream_id': 's1', 'pitch': {'ratio': 1.0}}
        d2 = {'stream_id': 's1', 'pitch': {'ratio': 2.0}}
        assert manager.compute_fingerprint(d1) != manager.compute_fingerprint(d2)

    def test_empty_dict_has_stable_fingerprint(self, manager):
        """Dict vuoto produce un fingerprint stabile."""
        fp1 = manager.compute_fingerprint({})
        fp2 = manager.compute_fingerprint({})
        assert fp1 == fp2

    def test_list_values_included_in_fingerprint(self, manager):
        """Valori lista (envelope breakpoints) sono inclusi nell'hash."""
        d1 = {'stream_id': 's1', 'volume': [0.0, 1.0, 0.5]}
        d2 = {'stream_id': 's1', 'volume': [0.0, 1.0, 0.9]}
        assert manager.compute_fingerprint(d1) != manager.compute_fingerprint(d2)


# =============================================================================
# 1b. FINGERPRINT — ESCLUSIONE CHIAVI NON-AUDIO (issue #108)
# =============================================================================

class TestFingerprintIgnoresMuteSolo:
    """
    mute/solo cambiano QUALI stream vengono renderizzati (filter_solo_mute),
    non il contenuto audio del singolo stem: non devono entrare nel fingerprint.
    Altrimenti il toggle del flag marca lo stem dirty e forza un re-render inutile.

    Diventato osservabile da quando PGE-ui serializza mute/solo nello YAML
    (PGE-ui #63). Riallinea l'engine al lato JS (backend.js FP_IGNORE). Issue #108.

    onset resta FUORI scope: l'engine lo include nell'hash (divergenza nota e
    accettata, PGE-ui #39).
    """

    def test_solo_presence_does_not_change_fingerprint(self, manager):
        """Aggiungere solo:true non cambia il fingerprint dello stream."""
        base = {'stream_id': 's1', 'volume': -6.0, 'sample': 'a.wav'}
        with_solo = {**base, 'solo': True}
        assert (
            manager.compute_fingerprint(base)
            == manager.compute_fingerprint(with_solo)
        )

    def test_mute_presence_does_not_change_fingerprint(self, manager):
        """Aggiungere mute:true non cambia il fingerprint dello stream."""
        base = {'stream_id': 's1', 'volume': -6.0, 'sample': 'a.wav'}
        with_mute = {**base, 'mute': True}
        assert (
            manager.compute_fingerprint(base)
            == manager.compute_fingerprint(with_mute)
        )

    def test_mute_and_solo_together_do_not_change_fingerprint(self, manager):
        """mute e solo presenti insieme: nessun impatto sul fingerprint."""
        base = {'stream_id': 's1', 'volume': -6.0}
        flagged = {**base, 'mute': True, 'solo': True}
        assert (
            manager.compute_fingerprint(base)
            == manager.compute_fingerprint(flagged)
        )

    def test_audio_field_change_still_changes_fingerprint(self, manager):
        """Guardia anti-regressione: un campo audio (volume) cambia comunque
        l'hash, anche con mute presente in entrambi i dict."""
        d1 = {'stream_id': 's1', 'volume': -6.0, 'mute': True}
        d2 = {'stream_id': 's1', 'volume': -12.0, 'mute': True}
        assert manager.compute_fingerprint(d1) != manager.compute_fingerprint(d2)

    def test_rng_group_changes_fingerprint(self, manager):
        """rng_group NON e' un flag non-audio: cambia l'identita' di
        derivazione RNG, quindi i valori pescati e l'audio dello stem
        (issue #169). Deve entrare nel fingerprint — mai aggiungerlo a
        FINGERPRINT_IGNORE_KEYS, o gli stem restano stantii in silenzio."""
        base = {'stream_id': 's1', 'volume': -6.0, 'sample': 'a.wav'}
        grouped = {**base, 'rng_group': 'cugini'}
        assert (
            manager.compute_fingerprint(base)
            != manager.compute_fingerprint(grouped)
        )

    def test_different_rng_group_changes_fingerprint(self, manager):
        """Anche cambiare gruppo (non solo aggiungerlo) marca lo stem dirty."""
        d1 = {'stream_id': 's1', 'volume': -6.0, 'rng_group': 'gruppo_a'}
        d2 = {'stream_id': 's1', 'volume': -6.0, 'rng_group': 'gruppo_b'}
        assert manager.compute_fingerprint(d1) != manager.compute_fingerprint(d2)

    def test_range_anchor_changes_fingerprint(self, manager):
        """range_anchor cambia la banda dei _range, quindi i valori pescati
        e l'audio dello stem. Deve entrare nel fingerprint — mai aggiungerlo
        a FINGERPRINT_IGNORE_KEYS."""
        base = {'stream_id': 's1', 'volume': -6.0, 'volume_range': 8.0}
        anchored = {**base, 'range_anchor': 'min'}
        assert (
            manager.compute_fingerprint(base)
            != manager.compute_fingerprint(anchored)
        )

    def test_different_range_anchor_changes_fingerprint(self, manager):
        d1 = {'stream_id': 's1', 'volume_range': 8.0, 'range_anchor': 'center'}
        d2 = {'stream_id': 's1', 'volume_range': 8.0, 'range_anchor': 'min'}
        assert manager.compute_fingerprint(d1) != manager.compute_fingerprint(d2)

    def test_semantics_version_participates_in_fingerprint(self, manager):
        """Il fingerprint copre anche la semantica del motore, non solo il testo
        YAML. Senza, un cambio di significato a YAML invariato (es. `range` che
        da sigma diventa larghezza della banda per la gaussiana) lascerebbe ogni
        stem gia' renderizzato marcato 'clean': audio vecchio, nessun errore."""
        d = {'stream_id': 's1', 'volume': -6.0}
        before = manager.compute_fingerprint(d)

        with patch.object(scm, 'VARIATION_SEMANTICS_VERSION',
                          scm.VARIATION_SEMANTICS_VERSION + 1):
            after = manager.compute_fingerprint(d)

        assert before != after

    def test_semantics_bump_marks_existing_stems_dirty(self, manager, tmp_path):
        """End-to-end: un manifest scritto con la semantica precedente marca
        dirty, anche con lo YAML identico e il .aif presente sul disco."""
        aif = str(tmp_path / 's1.aif')
        open(aif, 'w').close()
        d = {'stream_id': 's1', 'volume': -6.0}
        manager.save({'s1': manager.compute_fingerprint(d)})

        assert manager.is_dirty(d, aif_path=aif) is False

        with patch.object(scm, 'VARIATION_SEMANTICS_VERSION',
                          scm.VARIATION_SEMANTICS_VERSION + 1):
            assert manager.is_dirty(d, aif_path=aif) is True

    def test_toggling_mute_does_not_mark_stream_dirty(self, manager, tmp_path):
        """Dirty-check end-to-end: aggiungere mute non marca lo stem dirty se
        il fingerprint precedente (senza mute) e' nel manifest e il .aif esiste.
        Questo e' il sintomo esatto della issue #108."""
        aif = str(tmp_path / 's1.aif')
        open(aif, 'w').close()
        original = {'stream_id': 's1', 'volume': -6.0}
        # manifest salvato dal render precedente (prima del toggle)
        manager.save({'s1': manager.compute_fingerprint(original)})
        # ora l'utente attiva mute: lo YAML su disco contiene mute:true
        toggled = {**original, 'mute': True}
        assert manager.is_dirty(toggled, aif_path=aif) is False


class TestFingerprintImplicitDuration:
    """Con `duration` omessa (issue #205) la lunghezza dello stem viene dal file
    audio, che il fingerprint non osserva: sostituire il sample con uno di
    durata diversa, a YAML fermo, lascerebbe montato uno stem lungo un'altra
    cosa. Entra nell'hash la durata risolta del sample — non il suo contenuto,
    che resta fuori come e' sempre stato."""

    @staticmethod
    def _write_wav(directory, name, seconds):
        import numpy as np
        import soundfile as sf
        sf.write(str(directory / name),
                 np.zeros(int(48000 * seconds), dtype='float32'), 48000)

    def _manager(self, cache_path, samples_dir):
        return StreamCacheManager(cache_path=cache_path, samples_dir=str(samples_dir))

    def test_sample_length_change_marks_the_stem_dirty(self, cache_path, tmp_path):
        d = {'stream_id': 's1', 'onset': 0.0, 'sample': 'tono.wav'}

        self._write_wav(tmp_path, 'tono.wav', 2.0)
        before = self._manager(cache_path, tmp_path).compute_fingerprint(d)

        # stesso YAML, altro file audio sotto lo stesso nome
        self._write_wav(tmp_path, 'tono.wav', 5.0)
        after = self._manager(cache_path, tmp_path).compute_fingerprint(d)

        assert before != after

    def test_same_sample_length_keeps_the_fingerprint(self, cache_path, tmp_path):
        d = {'stream_id': 's1', 'onset': 0.0, 'sample': 'tono.wav'}
        self._write_wav(tmp_path, 'tono.wav', 2.0)
        mgr = self._manager(cache_path, tmp_path)

        assert mgr.compute_fingerprint(d) == mgr.compute_fingerprint(d)

    def test_explicit_duration_ignores_the_sample_length(self, cache_path, tmp_path):
        """Con `duration` dichiarata la durata del sample non c'entra nulla:
        cambiarla non deve marcare dirty uno stem che suona identico."""
        d = {'stream_id': 's1', 'onset': 0.0, 'duration': 3.0, 'sample': 'tono.wav'}

        self._write_wav(tmp_path, 'tono.wav', 2.0)
        before = self._manager(cache_path, tmp_path).compute_fingerprint(d)
        self._write_wav(tmp_path, 'tono.wav', 5.0)
        after = self._manager(cache_path, tmp_path).compute_fingerprint(d)

        assert before == after

    def test_explicit_duration_payload_is_unchanged(self, cache_path, tmp_path):
        """Uno stream con `duration` esplicita non aggiunge chiavi al payload:
        e' quello che #205 doveva garantire, e resta vero.

        Il riferimento include `renderer`, che #228 ha aggiunto per tutti e
        tre i backend (lo stem dipende da chi lo rende, e il testo YAML non lo
        dice): quella e' l'unica invalidazione, ed e' una volta sola."""
        import hashlib
        d = {'stream_id': 's1', 'onset': 0.0, 'duration': 3.0, 'sample': 'tono.wav'}
        self._write_wav(tmp_path, 'tono.wav', 2.0)

        legacy_payload = {
            'semantics': scm.VARIATION_SEMANTICS_VERSION,
            'stream': d,
            'renderer': None,
        }
        legacy = hashlib.sha256(
            json.dumps(legacy_payload, sort_keys=True).encode('utf-8')).hexdigest()

        assert self._manager(cache_path, tmp_path).compute_fingerprint(d) == legacy

    def test_unresolvable_sample_does_not_raise(self, cache_path, tmp_path):
        """Un sample introvabile non deve far esplodere il fingerprint: il
        render fallira' da solo, con il suo errore, piu' avanti."""
        d = {'stream_id': 's1', 'onset': 0.0, 'sample': 'inesistente.wav'}

        fp = self._manager(cache_path, tmp_path).compute_fingerprint(d)

        assert isinstance(fp, str) and len(fp) == 64

    def test_is_dirty_computes_the_fingerprint_once(self, cache_path, tmp_path):
        """Il fingerprint di uno stream senza `duration` legge l'header del
        sample: calcolarlo due volte per ogni is_dirty raddoppia l'I/O senza
        cambiare la risposta."""
        d = {'stream_id': 's1', 'onset': 0.0, 'sample': 'tono.wav'}
        self._write_wav(tmp_path, 'tono.wav', 2.0)
        mgr = self._manager(cache_path, tmp_path)
        mgr.update_after_build([d])

        calls = []
        real = mgr.compute_fingerprint

        def counting(stream_dict):
            calls.append(stream_dict)
            return real(stream_dict)

        mgr.compute_fingerprint = counting
        mgr.is_dirty(d, aif_path=None)

        assert len(calls) == 1

    def test_null_duration_counts_as_absent(self, cache_path, tmp_path):
        """`duration: null` e' la chiave assente anche per il fingerprint:
        stessa regola di resolve_stream_duration, o il motore userebbe la
        durata del sample mentre l'hash non la registra."""
        implicit = {'stream_id': 's1', 'onset': 0.0, 'sample': 'tono.wav'}
        explicit_null = {**implicit, 'duration': None}

        self._write_wav(tmp_path, 'tono.wav', 2.0)
        before = self._manager(cache_path, tmp_path).compute_fingerprint(explicit_null)
        self._write_wav(tmp_path, 'tono.wav', 5.0)
        after = self._manager(cache_path, tmp_path).compute_fingerprint(explicit_null)

        assert before != after

    def test_without_samples_dir_the_fingerprint_still_works(self, manager):
        """Manager costruito senza samples_dir (cache disattiva sul path di
        default): nessuna risoluzione, nessun crash."""
        d = {'stream_id': 's1', 'onset': 0.0, 'sample': 'tono.wav'}

        fp = manager.compute_fingerprint(d)

        assert isinstance(fp, str) and len(fp) == 64


# =============================================================================
# 2. CACHE PERSISTENCE
# =============================================================================

class TestCachePersistence:
    """Test load/save del manifest JSON su disco."""

    def test_load_returns_empty_dict_when_file_absent(self, manager):
        """Se il file manifest non esiste, load() ritorna dict vuoto."""
        result = manager.load()
        assert result == {}

    def test_save_creates_file(self, manager, cache_path):
        """save() crea il file manifest su disco."""
        manager.save({'s1': 'abc123'})
        assert os.path.exists(cache_path)

    def test_round_trip_save_load(self, manager):
        """Dati salvati e ricaricati sono identici."""
        data = {'s1': 'fingerprint_a', 's2': 'fingerprint_b'}
        manager.save(data)
        loaded = manager.load()
        assert loaded == data

    def test_save_overwrites_existing(self, manager):
        """save() sovrascrive un manifest gia' esistente."""
        manager.save({'s1': 'old'})
        manager.save({'s1': 'new', 's2': 'extra'})
        loaded = manager.load()
        assert loaded == {'s1': 'new', 's2': 'extra'}

    def test_load_malformed_json_returns_empty_dict(self, cache_path, manager):
        """File manifest malformato: load() ritorna dict vuoto senza crash."""
        with open(cache_path, 'w') as f:
            f.write("{ this is not valid json }")
        result = manager.load()
        assert result == {}

    def test_save_creates_parent_directory_if_missing(self, tmp_path):
        """save() crea la directory genitore se non esiste."""
        deep_path = str(tmp_path / 'subdir' / 'cache.json')
        mgr = StreamCacheManager(cache_path=deep_path)
        mgr.save({'s1': 'fp'})
        assert os.path.exists(deep_path)

    def test_load_returns_dict_type(self, manager):
        """load() ritorna sempre un dict, mai None."""
        result = manager.load()
        assert isinstance(result, dict)


# =============================================================================
# 3. DIRTY DETECTION
# =============================================================================

class TestDirtyDetection:
    """Test logica is_dirty: fingerprint + presenza .aif su disco."""

    def test_new_stream_is_dirty(self, manager, simple_stream_dict):
        """Uno stream mai visto (non nel manifest) e' sempre dirty."""
        assert manager.is_dirty(simple_stream_dict, aif_path=None) is True

    def test_unchanged_stream_with_existing_aif_is_clean(
        self, manager, simple_stream_dict, tmp_path
    ):
        """Fingerprint invariato + .aif esistente = clean."""
        aif = str(tmp_path / 's1.aif')
        open(aif, 'w').close()  # crea file vuoto

        fp = manager.compute_fingerprint(simple_stream_dict)
        manager.save({'s1': fp})

        assert manager.is_dirty(simple_stream_dict, aif_path=aif) is False

    def test_changed_fingerprint_is_dirty(
        self, manager, simple_stream_dict, tmp_path
    ):
        """Fingerprint cambiato = dirty, anche se .aif esiste."""
        aif = str(tmp_path / 's1.aif')
        open(aif, 'w').close()

        manager.save({'s1': 'old_fingerprint_that_does_not_match'})

        assert manager.is_dirty(simple_stream_dict, aif_path=aif) is True

    def test_missing_aif_is_dirty_even_if_fingerprint_matches(
        self, manager, simple_stream_dict, tmp_path
    ):
        """Fingerprint invariato ma .aif assente = dirty."""
        aif = str(tmp_path / 's1.aif')
        # NON creiamo il file

        fp = manager.compute_fingerprint(simple_stream_dict)
        manager.save({'s1': fp})

        assert manager.is_dirty(simple_stream_dict, aif_path=aif) is True

    def test_aif_path_none_skips_file_check(
        self, manager, simple_stream_dict
    ):
        """Con aif_path=None il check sul file viene ignorato.
        Lo stream e' dirty solo se il fingerprint non corrisponde."""
        fp = manager.compute_fingerprint(simple_stream_dict)
        manager.save({'s1': fp})

        assert manager.is_dirty(simple_stream_dict, aif_path=None) is False

    def test_stream_id_key_used_for_manifest_lookup(self, manager):
        """Il lookup nel manifest usa stream_id come chiave."""
        d = {'stream_id': 'my_stream', 'volume': -6.0}
        fp = manager.compute_fingerprint(d)
        manager.save({'my_stream': fp})

        assert manager.is_dirty(d, aif_path=None) is False

    def test_stream_without_stream_id_raises(self, manager):
        """Dict senza stream_id solleva ValueError."""
        with pytest.raises(ValueError):
            manager.is_dirty({'volume': -6.0}, aif_path=None)


# =============================================================================
# 4. DIRTY STREAM FILTERING
# =============================================================================

class TestDirtyStreamFiltering:
    """Test get_dirty_stream_dicts() su una lista mista di stream."""

    def test_all_new_streams_are_dirty(self, manager, two_stream_dicts):
        """Con manifest vuoto, tutti gli stream sono dirty."""
        result = manager.get_dirty_stream_dicts(two_stream_dicts, aif_dir=None)
        assert result == two_stream_dicts

    def test_all_clean_streams_are_filtered_out(
        self, manager, two_stream_dicts, tmp_path
    ):
        """Con fingerprint identici e .aif esistenti, nessuno stream e' dirty."""
        manifest = {}
        for d in two_stream_dicts:
            sid = d['stream_id']
            fp = manager.compute_fingerprint(d)
            manifest[sid] = fp
            open(str(tmp_path / f"{sid}.aif"), 'w').close()
        manager.save(manifest)

        result = manager.get_dirty_stream_dicts(
            two_stream_dicts, aif_dir=str(tmp_path)
        )
        assert result == []

    def test_mixed_list_returns_only_dirty(
        self, manager, two_stream_dicts, tmp_path
    ):
        """Lista mista: solo gli stream dirty vengono restituiti."""
        s1, s2 = two_stream_dicts

        # s1 clean: fingerprint salvato + .aif presente
        fp1 = manager.compute_fingerprint(s1)
        manager.save({'s1': fp1})
        open(str(tmp_path / 's1.aif'), 'w').close()

        # s2 dirty: non nel manifest

        result = manager.get_dirty_stream_dicts(
            two_stream_dicts, aif_dir=str(tmp_path)
        )
        assert result == [s2]

    def test_empty_input_returns_empty_list(self, manager):
        """Lista vuota in input, lista vuota in output."""
        result = manager.get_dirty_stream_dicts([], aif_dir=None)
        assert result == []

    def test_aif_dir_none_skips_file_existence_check(
        self, manager, two_stream_dicts
    ):
        """Con aif_dir=None il check sul .aif e' ignorato per tutti gli stream."""
        manifest = {}
        for d in two_stream_dicts:
            manifest[d['stream_id']] = manager.compute_fingerprint(d)
        manager.save(manifest)

        result = manager.get_dirty_stream_dicts(two_stream_dicts, aif_dir=None)
        assert result == []

    def test_aif_filename_derived_from_stream_id(
        self, manager, tmp_path
    ):
        """Il nome del .aif cercato e' {stream_id}.aif dentro aif_dir."""
        d = {'stream_id': 'my_stream', 'onset': 0.0}
        fp = manager.compute_fingerprint(d)
        manager.save({'my_stream': fp})

        # Creiamo il file con il nome atteso
        open(str(tmp_path / 'my_stream.aif'), 'w').close()

        result = manager.get_dirty_stream_dicts([d], aif_dir=str(tmp_path))
        assert result == []

    def test_stampa_la_riga_di_protocollo_per_ogni_stream(
        self, manager, two_stream_dicts, tmp_path, capsys
    ):
        """`[CACHE] <id>: DIRTY|clean` su stdout, uno per stream (issue #187).

        Non e' una riga di servizio: ha la forma da cui `parse_render_line`
        di PGE-ui ricava `stream-start` e `stream-done`, e qui esce prima che
        un renderer esista.

        Con un'avvertenza che la #178 ha accertato e che conviene tenere
        insieme all'asserzione: l'unico chiamante di questo metodo in
        `src/pge/` e' `Generator.generate_score_files_per_stream`, che a sua
        volta non ha chiamanti. Nessun render passa di qui, e infatti
        `tests/test_api_stdout.py` lo elenca fra gli irraggiungibili. La riga
        resta protocollo *per forma* — il giorno che qualcuno ricollega quel
        percorso, arriva al parser dell'editor senza doverlo decidere di
        nuovo — e questa asserzione e' cio' che la tiene tale.
        Senza questa asserzione una conversione al logger non farebbe fallire
        niente, e la barra di avanzamento dell'editor resterebbe ferma a zero
        per tutto il rendering. Vedi `docs/explanation/contratto-stdout.md` e
        la guardia statica in `tests/shared/test_stdout_contract.py`.
        """
        s1, s2 = two_stream_dicts

        # s1 clean: fingerprint nel manifest + .aif presente. s2 dirty.
        manager.save({'s1': manager.compute_fingerprint(s1)})
        open(str(tmp_path / 's1.aif'), 'w').close()

        manager.get_dirty_stream_dicts(two_stream_dicts, aif_dir=str(tmp_path))

        righe = capsys.readouterr().out.splitlines()
        assert '[CACHE] s1: clean' in righe
        assert '[CACHE] s2: DIRTY' in righe


# =============================================================================
# 5. CACHE UPDATE
# =============================================================================

class TestCacheUpdate:
    """Test update_after_build(): aggiorna il manifest con i fingerprint correnti."""

    def test_update_adds_new_entry(self, manager, simple_stream_dict):
        """update_after_build() aggiunge stream_id -> fingerprint al manifest."""
        manager.update_after_build([simple_stream_dict])
        loaded = manager.load()
        expected_fp = manager.compute_fingerprint(simple_stream_dict)
        assert loaded.get('s1') == expected_fp

    def test_update_overwrites_existing_entry(self, manager, simple_stream_dict):
        """update_after_build() aggiorna un fingerprint gia' presente."""
        manager.save({'s1': 'stale_fingerprint'})
        manager.update_after_build([simple_stream_dict])
        loaded = manager.load()
        expected_fp = manager.compute_fingerprint(simple_stream_dict)
        assert loaded['s1'] == expected_fp

    def test_update_preserves_other_entries(self, manager, two_stream_dicts):
        """update_after_build() non cancella gli altri stream nel manifest."""
        s1, s2 = two_stream_dicts
        fp2 = manager.compute_fingerprint(s2)
        manager.save({'s2': fp2})

        manager.update_after_build([s1])
        loaded = manager.load()

        assert 's2' in loaded
        assert loaded['s2'] == fp2

    def test_update_empty_list_does_not_corrupt_manifest(self, manager):
        """update_after_build([]) non altera un manifest gia' presente."""
        manager.save({'s1': 'existing_fp'})
        manager.update_after_build([])
        loaded = manager.load()
        assert loaded == {'s1': 'existing_fp'}

    def test_update_multiple_streams(self, manager, two_stream_dicts):
        """update_after_build() gestisce piu' stream in una sola chiamata."""
        manager.update_after_build(two_stream_dicts)
        loaded = manager.load()
        assert 's1' in loaded
        assert 's2' in loaded
        for d in two_stream_dicts:
            assert loaded[d['stream_id']] == manager.compute_fingerprint(d)


# =============================================================================
# 6. GARBAGE COLLECTION
# =============================================================================

class TestGarbageCollection:
    """
    Test garbage_collect(): rimuove dal manifest le entry di stream non piu'
    presenti nel YAML corrente, e cancella i file .aif orfani.

    Casi estremi coperti:
    - Stream rimosso dal YAML (entry stale + .aif orfano)
    - Stream rinominato (vecchio id orfano, nuovo id non tocca)
    - Nessun orfano: nessuna modifica
    - aif_dir=None: rimuove entry manifest ma NON tocca il filesystem
    - Prefisso FILE nei nomi .aif (es. PGE_test__stream1.aif)
    - Manifest vuoto: noop silenzioso
    - Tutti gli stream rimossi: manifest azzerato, tutti .aif cancellati
    """

    def test_gc_removes_stale_manifest_entry(self, manager, two_stream_dicts):
        """Stream non piu' presente nel YAML corrente: entry rimossa dal manifest."""
        s1, s2 = two_stream_dicts
        manager.update_after_build(two_stream_dicts)

        # Ora il YAML ha solo s1
        removed = manager.garbage_collect(current_stream_ids=['s1'], aif_dir=None)

        loaded = manager.load()
        assert 's2' not in loaded
        assert 's1' in loaded
        assert removed == ['s2']

    def test_gc_no_orphans_leaves_manifest_intact(self, manager, two_stream_dicts):
        """Nessun orfano: manifest invariato, ritorna lista vuota."""
        manager.update_after_build(two_stream_dicts)

        removed = manager.garbage_collect(
            current_stream_ids=['s1', 's2'], aif_dir=None
        )

        loaded = manager.load()
        assert 's1' in loaded
        assert 's2' in loaded
        assert removed == []

    def test_gc_deletes_orphan_aif_file(self, manager, two_stream_dicts, tmp_path):
        """File .aif orfano viene cancellato dal filesystem."""
        s1, s2 = two_stream_dicts
        manager.update_after_build(two_stream_dicts)

        # Crea i .aif in output
        aif_s1 = tmp_path / 's1.aif'
        aif_s2 = tmp_path / 's2.aif'
        aif_s1.touch()
        aif_s2.touch()

        manager.garbage_collect(current_stream_ids=['s1'], aif_dir=str(tmp_path))

        assert aif_s1.exists()   # s1 corrente: non toccato
        assert not aif_s2.exists()  # s2 orfano: cancellato

    def test_gc_aif_dir_none_does_not_touch_filesystem(
        self, manager, two_stream_dicts, tmp_path
    ):
        """Con aif_dir=None, i file .aif NON vengono cancellati anche se orfani."""
        manager.update_after_build(two_stream_dicts)

        aif_s2 = tmp_path / 's2.aif'
        aif_s2.touch()

        manager.garbage_collect(current_stream_ids=['s1'], aif_dir=None)

        assert aif_s2.exists()  # non tocca il filesystem

    def test_gc_with_aif_prefix(self, manager, two_stream_dicts, tmp_path):
        """Con aif_prefix='PGE_test', cancella PGE_test__s2.aif (non s2.aif)."""
        manager.update_after_build(two_stream_dicts)

        aif_prefixed = tmp_path / 'PGE_test__s2.aif'
        aif_plain = tmp_path / 's2.aif'
        aif_prefixed.touch()
        aif_plain.touch()

        manager.garbage_collect(
            current_stream_ids=['s1'],
            aif_dir=str(tmp_path),
            aif_prefix='PGE_test',
        )

        assert not aif_prefixed.exists()  # questo viene cancellato
        assert aif_plain.exists()         # naming senza prefisso non tocca

    def test_gc_empty_manifest_is_noop(self, manager):
        """Manifest vuoto: nessun orfano, ritorna lista vuota."""
        removed = manager.garbage_collect(
            current_stream_ids=['s1', 's2'], aif_dir=None
        )
        assert removed == []

    def test_gc_all_streams_removed(self, manager, two_stream_dicts, tmp_path):
        """Tutti gli stream rimossi: manifest azzerato, tutti i .aif cancellati."""
        manager.update_after_build(two_stream_dicts)

        for sid in ['s1', 's2']:
            (tmp_path / f'{sid}.aif').touch()

        removed = manager.garbage_collect(
            current_stream_ids=[], aif_dir=str(tmp_path)
        )

        assert manager.load() == {}
        assert not (tmp_path / 's1.aif').exists()
        assert not (tmp_path / 's2.aif').exists()
        assert set(removed) == {'s1', 's2'}

    def test_gc_renamed_stream_removes_old_id(self, manager, tmp_path):
        """stream_id rinominato: il vecchio id viene rimosso, il nuovo non e' toccato."""
        old = {'stream_id': 'stream_old', 'sample': 'a.wav'}
        manager.update_after_build([old])

        aif_old = tmp_path / 'stream_old.aif'
        aif_old.touch()

        # Ora il YAML ha 'stream_new' invece di 'stream_old'
        removed = manager.garbage_collect(
            current_stream_ids=['stream_new'], aif_dir=str(tmp_path)
        )

        assert not aif_old.exists()
        assert removed == ['stream_old']
        assert 'stream_old' not in manager.load()

    def test_gc_missing_aif_does_not_raise(self, manager, two_stream_dicts, tmp_path):
        """Orfano senza .aif su disco: nessun errore, entry rimossa dal manifest."""
        manager.update_after_build(two_stream_dicts)
        # NON creiamo s2.aif

        removed = manager.garbage_collect(
            current_stream_ids=['s1'], aif_dir=str(tmp_path)
        )

        assert removed == ['s2']
        assert 's2' not in manager.load()


# =============================================================================
# 7. NAMING SEPARATOR (issue #56)
# =============================================================================

class TestDoubleUnderscoreSeparator:
    """
    Il separatore tra aif_prefix e stream_id nei nomi file e' '__' (doppio
    underscore), per allinearsi al protocollo del server PGE-ui.

    Vedi issue #56: il server PGE-ui usa glob('{basename}__*.aif') e il
    client browser fetcha {basename}__{stream_id}.aif. L'engine deve
    produrre/cercare lo stesso pattern.
    """

    def test_dirty_detection_uses_double_underscore_filename(
        self, manager, tmp_path
    ):
        """get_dirty_stream_dicts cerca <prefix>__<sid>.aif (non <prefix>_<sid>.aif)."""
        stream_dict = {'stream_id': 's1', 'sample': 'a.wav'}
        manager.update_after_build([stream_dict])

        # File presente con il NUOVO naming (doppio underscore)
        (tmp_path / 'PGE_test__s1.aif').touch()

        dirty = manager.get_dirty_stream_dicts(
            [stream_dict],
            aif_dir=str(tmp_path),
            aif_prefix='PGE_test',
        )

        # Fingerprint matcha e il file con il nuovo naming esiste → clean
        assert dirty == []

    def test_dirty_detection_ignores_old_single_underscore_file(
        self, manager, tmp_path
    ):
        """File con vecchio naming (singolo underscore) e' invisibile al cache manager."""
        stream_dict = {'stream_id': 's1', 'sample': 'a.wav'}
        manager.update_after_build([stream_dict])

        # File presente solo col VECCHIO naming
        (tmp_path / 'PGE_test_s1.aif').touch()

        dirty = manager.get_dirty_stream_dicts(
            [stream_dict],
            aif_dir=str(tmp_path),
            aif_prefix='PGE_test',
        )

        # Il file con doppio underscore non esiste → DIRTY
        assert dirty == [stream_dict]

    def test_gc_with_double_underscore_prefix(
        self, manager, two_stream_dicts, tmp_path
    ):
        """Con aif_prefix='PGE_test', cancella PGE_test__s2.aif (doppio underscore)."""
        manager.update_after_build(two_stream_dicts)

        aif = tmp_path / 'PGE_test__s2.aif'
        aif.touch()

        manager.garbage_collect(
            current_stream_ids=['s1'],
            aif_dir=str(tmp_path),
            aif_prefix='PGE_test',
        )

        assert not aif.exists()


# =============================================================================
# 8. ESTENSIONE CONFIGURABILE (issue #75)
# =============================================================================

class TestConfigurableExtension:
    """
    get_dirty_stream_dicts e garbage_collect accettano parametro ext
    per supportare formati audio diversi da .aif (WAV, FLAC).
    """

    def test_dirty_detection_uses_wav_ext(self, manager, tmp_path):
        """ext='.wav': il cache manager cerca <prefix>__<sid>.wav."""
        stream_dict = {'stream_id': 's1', 'sample': 'a.wav'}
        manager.update_after_build([stream_dict])

        (tmp_path / 'PGE_test__s1.wav').touch()

        dirty = manager.get_dirty_stream_dicts(
            [stream_dict],
            aif_dir=str(tmp_path),
            aif_prefix='PGE_test',
            ext='.wav',
        )

        assert dirty == []

    def test_dirty_detection_wav_file_missing(self, manager, tmp_path):
        """ext='.wav': file .wav assente → stream DIRTY."""
        stream_dict = {'stream_id': 's1', 'sample': 'a.wav'}
        manager.update_after_build([stream_dict])

        # Solo .aif presente, non .wav
        (tmp_path / 'PGE_test__s1.aif').touch()

        dirty = manager.get_dirty_stream_dicts(
            [stream_dict],
            aif_dir=str(tmp_path),
            aif_prefix='PGE_test',
            ext='.wav',
        )

        assert dirty == [stream_dict]

    def test_gc_deletes_wav_orphan(self, manager, two_stream_dicts, tmp_path):
        """ext='.wav': garbage_collect cancella file .wav orfano."""
        manager.update_after_build(two_stream_dicts)

        wav_s2 = tmp_path / 'PGE_test__s2.wav'
        wav_s2.touch()

        manager.garbage_collect(
            current_stream_ids=['s1'],
            aif_dir=str(tmp_path),
            aif_prefix='PGE_test',
            ext='.wav',
        )

        assert not wav_s2.exists()

class TestFingerprintRenderer:
    """Il backend entra nel fingerprint (#228).

    Lo stem dipende da chi lo rende, e il testo YAML non lo dice: e' la
    stessa classe di dipendenza per cui esiste VARIATION_SEMANTICS_VERSION.
    Senza, rendere con un backend e rilanciare con un altro sullo stesso YAML
    lascia ogni stream `clean` e in output l'audio del primo, annunciato come
    del secondo -- cioe' proprio il confronto A/B fra backend.
    """

    STREAM = {'stream_id': 's1', 'onset': 0.0, 'duration': 3.0}

    def _fp(self, cache_path, renderer):
        return StreamCacheManager(
            cache_path=cache_path, renderer_type=renderer
        ).compute_fingerprint(self.STREAM)

    def test_backend_diversi_danno_fingerprint_diversi(self, cache_path):
        fps = {self._fp(cache_path, r)
               for r in ('numpy', 'csound', 'supercollider')}
        assert len(fps) == 3

    def test_lo_stesso_backend_da_lo_stesso_fingerprint(self, cache_path):
        assert self._fp(cache_path, 'numpy') == self._fp(cache_path, 'numpy')

    def test_uno_stem_reso_da_un_altro_backend_e_dirty(self, cache_path,
                                                       tmp_path):
        """L'invariante vera: non l'hash, ma che lo stem venga rirenderizzato."""
        aif = tmp_path / 'PGE_test__s1.aif'
        aif.touch()
        numpy_mgr = StreamCacheManager(cache_path=cache_path,
                                       renderer_type='numpy')
        numpy_mgr.update_after_build([self.STREAM])

        sc_mgr = StreamCacheManager(cache_path=cache_path,
                                    renderer_type='supercollider')
        assert sc_mgr.is_dirty(self.STREAM, str(aif))
        assert not numpy_mgr.is_dirty(self.STREAM, str(aif))


class TestFingerprintSeed:
    """Il seed di testa entra nel fingerprint (#297).

    Ogni RNG del motore e' `(seed, rng_group o stream_id, componente)`
    (`shared/seeding.py`): lo stesso stream con un altro seed e' un'altra
    realizzazione, e il testo dello stream non lo dice. E' la classe di
    dipendenza di semantica e backend. Senza, dopo un cambio di seed ogni
    stream restava `clean` e in output la realizzazione del seed di prima,
    annunciata come buona.

    Come `sample_dur_sec`, la chiave entra solo quando il documento dichiara
    un seed: un progetto senza seed produce il payload di prima, e nessuno
    stem gia' reso si invalida.
    """

    STREAM = {'stream_id': 's1', 'onset': 0.0, 'duration': 3.0}

    def _fp(self, cache_path, seed):
        return StreamCacheManager(
            cache_path=cache_path, renderer_type='numpy', seed=seed,
        ).compute_fingerprint(self.STREAM)

    def test_seed_diversi_danno_fingerprint_diversi(self, cache_path):
        assert self._fp(cache_path, 1441) != self._fp(cache_path, 7)

    def test_lo_stesso_seed_da_lo_stesso_fingerprint(self, cache_path):
        assert self._fp(cache_path, 1441) == self._fp(cache_path, 1441)

    def test_senza_seed_il_payload_e_quello_di_prima(self, cache_path):
        """Un documento senza seed non paga niente: il payload e' quello di
        prima della #297, chiave per chiave, quindi i manifest gia' scritti
        restano validi. Senza seed la realizzazione non e' riproducibile
        comunque (il Generator ne pesca uno di sessione a ogni run)."""
        import hashlib
        prima = {
            'semantics': scm.VARIATION_SEMANTICS_VERSION,
            'stream': self.STREAM,
            'renderer': 'numpy',
        }
        atteso = hashlib.sha256(
            json.dumps(prima, sort_keys=True).encode('utf-8')).hexdigest()

        assert self._fp(cache_path, None) == atteso

    def test_seed_zero_e_un_seed(self, cache_path):
        """`seed: 0` e' un seed come gli altri (la derivazione e' sha256, non
        un test di verita'): non e' l'assenza del seed."""
        assert self._fp(cache_path, 0) != self._fp(cache_path, None)

    @pytest.mark.parametrize('uno,altro,stessa_realizzazione', [
        (1441, '1441', True),
        (1441, 1441.0, False),
        (datetime.date(2026, 10, 10), '2026-10-10', True),
    ], ids=['int-e-stringa', 'int-e-float', 'data-yaml'])
    def test_il_seed_si_legge_come_lo_legge_la_derivazione(
            self, cache_path, uno, altro, stessa_realizzazione):
        """Due seed sono lo stesso seed quando derivano gli stessi RNG, e la
        derivazione scrive il seed in una stringa (`f"{seed}:{stream_id}:..."`).

        La premessa e' chiesta alla derivazione vera, non trascritta: se un
        giorno `component_rng` leggesse il seed in un altro modo, questo test
        direbbe che il fingerprint non lo segue piu'. La data e' cio' che
        `yaml.safe_load` fa di `seed: 2026-10-10`: un fingerprint che la
        serializzasse in JSON morirebbe li', prima del render."""
        from pge.shared.seeding import component_rng
        premessa = (component_rng(uno, 's1', 'grain_duration').random()
                    == component_rng(altro, 's1', 'grain_duration').random())
        assert premessa is stessa_realizzazione

        uguali = self._fp(cache_path, uno) == self._fp(cache_path, altro)
        assert uguali is stessa_realizzazione

    def test_uno_stem_reso_con_un_altro_seed_e_dirty(self, cache_path,
                                                     tmp_path):
        """L'invariante vera: non l'hash, ma che lo stem venga rirenderizzato."""
        aif = tmp_path / 's1.aif'
        aif.touch()
        StreamCacheManager(cache_path=cache_path, renderer_type='numpy',
                           seed=1441).update_after_build([self.STREAM])

        stesso = StreamCacheManager(cache_path=cache_path,
                                    renderer_type='numpy', seed=1441)
        altro = StreamCacheManager(cache_path=cache_path,
                                   renderer_type='numpy', seed=7)
        assert not stesso.is_dirty(self.STREAM, str(aif))
        assert altro.is_dirty(self.STREAM, str(aif))


class TestFingerprintFormato:
    """Il formato audio entra nel fingerprint (#321).

    Il manifest ha una riga per stream, non per file: aif e wav la
    condividono. Senza il formato nell'hash un render wav la aggiornava, e al
    ritorno all'aif la riga coincideva e il file c'era -- quello di prima.

    Come `seed`, la chiave entra solo quando serve: con l'aif, il formato di
    default, il payload e' quello di prima e nessuno stem aif si invalida.
    """

    STREAM = {'stream_id': 's1', 'onset': 0.0, 'duration': 3.0}

    def _fp(self, cache_path, **kwargs):
        return StreamCacheManager(
            cache_path=cache_path, renderer_type='numpy', **kwargs,
        ).compute_fingerprint(self.STREAM)

    def test_formati_diversi_danno_fingerprint_diversi(self, cache_path):
        fps = {self._fp(cache_path, audio_format=FORMATS[f])
               for f in ('aiff', 'wav', 'flac')}
        assert len(fps) == 3

    @pytest.mark.parametrize('kwargs', [
        {}, {'audio_format': FORMATS['aif']}, {'audio_format': FORMATS['aiff']},
    ], ids=['non-detto', 'aif', 'aiff'])
    def test_con_l_aif_il_payload_e_quello_di_prima(self, cache_path, kwargs):
        """Chiave per chiave quello di prima della #321: i manifest gia'
        scritti con l'aif restano validi."""
        import hashlib
        prima = {
            'semantics': scm.VARIATION_SEMANTICS_VERSION,
            'stream': self.STREAM,
            'renderer': 'numpy',
        }
        atteso = hashlib.sha256(
            json.dumps(prima, sort_keys=True).encode('utf-8')).hexdigest()

        assert self._fp(cache_path, **kwargs) == atteso

    @pytest.mark.parametrize('altro', [
        AudioFormat('wav', '.wav', 'WAV', 'PCM_16'),
        AudioFormat('wav', '.wave', 'WAV', 'FLOAT'),
    ], ids=['altra-codifica', 'altra-estensione'])
    def test_conta_il_file_e_non_il_nome_del_formato(self, cache_path, altro):
        """L'API accetta un `AudioFormat` costruito dal chiamante: due formati
        che si chiamano `wav` e scrivono file diversi sono due formati."""
        assert (self._fp(cache_path, audio_format=altro)
                != self._fp(cache_path, audio_format=FORMATS['wav']))


class TestFingerprintAxes:
    """`FINGERPRINT_AXES` dichiara le chiavi del payload del fingerprint (#297).

    Chi legge il motore senza importarlo (il bridge di PGE-ui, per AST) deve
    poter sapere da cosa dipende uno stem su *quel* motore: se il seed non c'e',
    un render incrementale dopo un cambio di seed risponde `clean` su stem
    vecchi. Che la costante si legga per AST lo pretende il registro della
    superficie (`tests/test_downstream_surface.py`); qui si pretende che dica
    il vero, nelle due direzioni: nessuna chiave del payload fuori dall'elenco,
    nessuna voce dell'elenco che nessun payload contenga.
    """

    @staticmethod
    def _write_wav(directory, name, seconds):
        import numpy as np
        import soundfile as sf
        sf.write(str(directory / name),
                 np.zeros(int(48000 * seconds), dtype='float32'), 48000)

    def _payloads(self, cache_path, tmp_path):
        """Il payload di ogni configurazione che cambia le chiavi: con e senza
        seed, con l'aif e con un altro formato, con `duration` dichiarata e
        con la durata del sample."""
        self._write_wav(tmp_path, 'tono.wav', 1.0)
        esplicita = {'stream_id': 's1', 'duration': 3.0, 'sample': 'tono.wav'}
        implicita = {'stream_id': 's1', 'sample': 'tono.wav'}
        payloads = []
        for seed, formato in itertools.product((None, 1441), ('aiff', 'wav')):
            mgr = StreamCacheManager(cache_path=cache_path,
                                     samples_dir=str(tmp_path),
                                     renderer_type='numpy', seed=seed,
                                     audio_format=FORMATS[formato])
            for stream in (esplicita, implicita):
                payloads.append(mgr._payload(stream))
        return payloads

    def test_e_una_tupla_di_stringhe_senza_doppioni(self):
        assert isinstance(scm.FINGERPRINT_AXES, tuple)
        assert all(isinstance(a, str) for a in scm.FINGERPRINT_AXES)
        assert len(set(scm.FINGERPRINT_AXES)) == len(scm.FINGERPRINT_AXES)

    def test_il_seed_e_un_asse(self):
        assert 'seed' in scm.FINGERPRINT_AXES

    def test_il_formato_e_un_asse(self):
        assert 'audio_format' in scm.FINGERPRINT_AXES

    def test_nessuna_chiave_del_payload_fuori_dall_elenco(self, cache_path,
                                                          tmp_path):
        for payload in self._payloads(cache_path, tmp_path):
            assert set(payload) <= set(scm.FINGERPRINT_AXES), payload

    def test_ogni_asse_dichiarato_entra_in_qualche_payload(self, cache_path,
                                                           tmp_path):
        visti = set()
        for payload in self._payloads(cache_path, tmp_path):
            visti |= set(payload)
        assert visti == set(scm.FINGERPRINT_AXES)

    def test_il_fingerprint_e_l_hash_del_payload(self, cache_path, tmp_path):
        """Il payload che questi test guardano e' quello che si hasha davvero:
        se `compute_fingerprint` costruisse il suo per conto proprio, i test
        qui sopra misurerebbero un dict che nessuno usa."""
        import hashlib
        mgr = StreamCacheManager(cache_path=cache_path,
                                 renderer_type='numpy', seed=1441)
        stream = {'stream_id': 's1', 'duration': 3.0}
        atteso = hashlib.sha256(json.dumps(
            mgr._payload(stream), sort_keys=True).encode('utf-8')).hexdigest()
        assert mgr.compute_fingerprint(stream) == atteso
