# tests/rendering/test_cache_formato.py
"""
La cache per stream vede il formato audio (issue #321).

Il manifest ha una riga per `stream_id`, e `is_dirty` chiede due cose: che il
fingerprint coincida e che il file esista. Aif e wav sono due file diversi per
la stessa riga: un render wav aggiornava il fingerprint, e al ritorno all'aif
la riga coincideva e il file c'era -- quello di una versione precedente del
documento, annunciato `clean`.

Qui si misura sul render vero (numpy, un secondo di audio): che cosa dice la
cache e che cosa c'e' sul disco. Le regole della chiave nel payload stanno in
`test_stream_cache_manager.py`.
"""

import numpy as np
import pytest
import soundfile as sf
import yaml

from pge import api

SR = 48000


@pytest.fixture
def progetto(tmp_path):
    """Una cartella con un sample e una cache, e il modo di renderizzarci."""
    samples = tmp_path / 'refs'
    samples.mkdir()
    t = np.arange(SR) / SR
    sf.write(str(samples / 'tono.wav'),
             (0.5 * np.sin(2 * np.pi * 220 * t)).astype('float32'), SR)
    return _Progetto(tmp_path, samples)


class _Progetto:
    def __init__(self, root, samples):
        self.root = root
        self.samples = samples

    def scrivi(self, density):
        # Il seed e' dichiarato: due render dello stesso documento danno gli
        # stessi campioni, e quello con la cache si confronta con uno senza.
        documento = {
            'seed': 1441,
            'streams': [{
                'stream_id': 'a', 'onset': 0.0, 'duration': 1.0,
                'sample': 'tono.wav', 'density': density,
                'grain': {'duration': 0.02},
            }],
        }
        (self.root / 'brano.yml').write_text(yaml.safe_dump(documento))

    def rendi(self, formato, cartella='output', cache=True):
        est = api.FORMATS[formato].extension
        (self.root / cartella).mkdir(exist_ok=True)
        api.render_file(
            str(self.root / 'brano.yml'),
            str(self.root / cartella / f'brano{est}'),
            renderer='numpy', per_stream=True, audio_format=formato,
            samples_dir=str(self.samples),
            cache_manifest_path=(str(self.root / 'cache' / 'brano.json')
                                 if cache else None))
        return self.root / cartella / f'brano__a{est}'


def _stato(capsys):
    """DIRTY o clean: cio' che la cache ha detto dello stream `a`."""
    righe = [r for r in capsys.readouterr().out.splitlines()
             if r.startswith('[CACHE] a: ')]
    assert len(righe) == 1, righe
    return righe[0].split(': ')[1]


def _campioni(path):
    return sf.read(str(path), dtype='float32')[0]


def test_tornando_a_un_formato_lo_stem_e_quello_del_documento_di_adesso(
        progetto, capsys):
    """I tre giri della #321."""
    progetto.scrivi(density=20)
    progetto.rendi('aif')
    assert _stato(capsys) == 'DIRTY'

    progetto.scrivi(density=40)
    progetto.rendi('wav')
    assert _stato(capsys) == 'DIRTY'

    aif = progetto.rendi('aif')
    assert _stato(capsys) == 'DIRTY'

    atteso = progetto.rendi('aif', cartella='senza_cache', cache=False)
    np.testing.assert_array_equal(_campioni(aif), _campioni(atteso))


@pytest.mark.parametrize('formato', ['aif', 'wav', 'flac'])
def test_lo_stesso_formato_resta_clean(progetto, capsys, formato):
    """Il formato nel fingerprint non toglie la cache a chi non lo cambia."""
    progetto.scrivi(density=20)
    progetto.rendi(formato)
    assert _stato(capsys) == 'DIRTY'
    progetto.rendi(formato)
    assert _stato(capsys) == 'clean'
