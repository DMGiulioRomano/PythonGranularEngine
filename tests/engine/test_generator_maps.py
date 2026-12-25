"""
Il caricamento di uno YAML con mappe ed espressioni (issue #308, mappe
caotiche 1/7), dall'interfaccia pubblica del Generator su file veri.

Oggi `Generator._eval_math_expressions` valuta al caricamento ogni `( ... )`
in una costante, con `eval`. Un'espressione che nomina una mappa non e' una
costante: si valuta a ogni grano. Va lasciata com'e' — e senza la riga
`impossibile valutare` su stdout, che e' un contratto e che PGE-ui legge.
"""
import numpy as np
import pytest
import soundfile as sf
import yaml

from pge.engine.generator import Generator
from pge.rendering.stream_cache_manager import StreamCacheManager

SAMPLE = 'tono.wav'
ESPRESSIONE = '(0.02 + 0.08*m1)'


def _stream(**extra):
    stream = {
        'stream_id': 's1',
        'onset': 0.0,
        'duration': 3.0,
        'sample': SAMPLE,
        'maps': {'m1': {'type': 'logistic', 'r': 3.5}},
        'grain': {'duration': ESPRESSIONE},
    }
    stream.update(extra)
    return stream


@pytest.fixture
def carica(tmp_path):
    refs = tmp_path / 'refs'
    refs.mkdir()
    sf.write(str(refs / SAMPLE), np.zeros(48000, dtype='float32'), 48000)

    def _carica(*streams, testo=None):
        path = tmp_path / 'brano.yml'
        if testo is None:
            testo = yaml.safe_dump(
                {'seed': 1441, 'streams': list(streams)}, sort_keys=False)
        path.write_text(testo, encoding='utf-8')
        generator = Generator(str(path), samples_dir=str(refs))
        generator.load_yaml()
        return generator
    return _carica


def _fingerprint(stream_dict):
    return StreamCacheManager(
        cache_path='inutile.json', renderer_type='numpy', seed=1441,
    ).compute_fingerprint(stream_dict)


class TestIlCaricamentoLasciaLEspressioneComE:

    def test_niente_impossibile_valutare_su_stdout(self, carica, capsys):
        carica(_stream())
        uscita = capsys.readouterr()
        assert 'impossibile valutare' not in uscita.out
        assert 'impossibile valutare' not in uscita.err
        assert uscita.out == ''

    def test_l_espressione_arriva_allo_stream_com_e_scritta(self, carica):
        generator = carica(_stream())
        assert generator.data['streams'][0]['grain']['duration'] == ESPRESSIONE

    def test_scritta_nello_yaml_senza_virgolette(self, carica, capsys):
        """Come nella issue: `duration: (0.02 + 0.08*m1)` e' uno scalare
        YAML, una stringa."""
        generator = carica(testo=(
            "seed: 1441\n"
            "streams:\n"
            "  - stream_id: s1\n"
            f"    sample: {SAMPLE}\n"
            "    duration: 3\n"
            "    maps:\n"
            "      m1: {type: logistic, r: 3.5}\n"
            "    grain:\n"
            "      duration: (0.02 + 0.08*m1)\n"))
        assert 'impossibile valutare' not in capsys.readouterr().out
        assert generator.data['streams'][0]['grain']['duration'] == ESPRESSIONE

    def test_le_costanti_dentro_l_espressione_restano_a_lei(self, carica, capsys):
        """`(0.02 + (8/100)*m1)`: il pezzo `(8/100)` da solo sarebbe una
        costante, ma l'espressione e' una sola e la compila l'interprete."""
        generator = carica(_stream(grain={'duration': '(0.02 + (8/100)*m1)'}))
        assert 'impossibile valutare' not in capsys.readouterr().out
        assert (generator.data['streams'][0]['grain']['duration']
                == '(0.02 + (8/100)*m1)')

    def test_un_espressione_con_la_virgola_resta_al_riparo(self, carica,
                                                           capsys):
        """Dalla #309 il regex del caricamento ammette la virgola, e
        `(clip(m1, 0, 1))` gli somiglia: resta al riparo, non riscritta e
        senza avvisi, perche' nomina una mappa."""
        scritto = '(0.02 + 0.08*clip(m1, 0, (1/2)))'
        generator = carica(_stream(grain={'duration': scritto}))
        assert 'impossibile valutare' not in capsys.readouterr().out
        assert generator.data['streams'][0]['grain']['duration'] == scritto

    def test_un_espressione_sul_solo_tempo_non_avvisa(self, carica, capsys):
        generator = carica(_stream(grain={'duration': '(0.02 + 0.01*t)'}))
        assert 'impossibile valutare' not in capsys.readouterr().out
        assert (generator.data['streams'][0]['grain']['duration']
                == '(0.02 + 0.01*t)')

    def test_le_espressioni_di_oggi_si_valutano_come_oggi(self, carica):
        """Il resto dello stream non cambia: `(1 + 1)` e' ancora 2, anche
        dentro `maps:`."""
        generator = carica(_stream(
            onset='(1 + 1)', volume='(-3 * 2)',
            maps={'m1': {'type': 'logistic', 'r': '(7 / 2)'}}))
        stream = generator.data['streams'][0]
        assert stream['onset'] == 2
        assert stream['volume'] == -6
        assert stream['maps']['m1']['r'] == 3.5

    def test_uno_stream_senza_mappe_non_e_toccato(self, carica, capsys):
        """Una stringa fra parentesi che il math-eval di oggi non sa
        valutare resta com'e', col suo avviso: senza `maps:` niente la
        nomina, e il riparo non la riguarda."""
        stream = _stream(grain={'duration': 0.05}, nota='(boh + 1)')
        del stream['maps']
        generator = carica(stream)
        assert generator.data['streams'][0]['nota'] == '(boh + 1)'
        assert 'impossibile valutare' in capsys.readouterr().out


class TestLeEquazioniDiUnaMappaCustom:
    """`maps.<nome>.x` e `.y` di una mappa `type: custom` (issue #313) sono
    equazioni nel linguaggio delle espressioni, e si scrivono senza le
    parentesi esterne. La valutazione al caricamento non le deve toccare:
    ci vedrebbe un `(r*x)` da valutare (avviso su stdout) o un `(1+2)` da
    riscrivere (un testo diverso da quello dello YAML)."""

    def _custom(self, **equazioni):
        return _stream(maps={'m1': {'type': 'custom', 'r': 3, **equazioni}},
                       grain={'duration': '(0.03 + 0.01*m1)'})

    @pytest.mark.parametrize('equazione', [
        'sin(r*x)*cos(x)',
        '(r*x)*(1-x)',
        '(1+2)*x/4',
        '(1+1)/4',
        '1 - r*x*x',
    ])
    def test_l_equazione_arriva_com_e_scritta(self, carica, capsys,
                                              equazione):
        generator = carica(self._custom(x=equazione))
        assert 'impossibile valutare' not in capsys.readouterr().out
        assert generator.data['streams'][0]['maps']['m1']['x'] == equazione

    def test_anche_la_seconda(self, carica, capsys):
        generator = carica(self._custom(x='1 - r*x*x + y', y='(3/10)*x'))
        assert 'impossibile valutare' not in capsys.readouterr().out
        assert generator.data['streams'][0]['maps']['m1']['y'] == '(3/10)*x'

    def test_il_resto_della_mappa_si_valuta_come_prima(self, carica):
        stream = self._custom(x='r*x*(1-x)')
        stream['maps']['m1']['r'] = '(7/2)'
        generator = carica(stream)
        assert generator.data['streams'][0]['maps']['m1']['r'] == 3.5

    def test_il_brano_rende(self, carica):
        generator = carica(self._custom(x='r*x*(1-x)'))
        generator.data['streams'][0]['maps']['m1']['r'] = 3.5
        prodotto, = generator.create_elements()
        assert len(prodotto.voices[0]) > 10

    def test_una_x_fuori_da_maps_non_e_un_equazione(self, carica):
        """Il riparo vale per `maps.<nome>.x`, non per una chiave `x`
        qualunque."""
        stream = _stream(nota={'x': '(1+2)'})
        assert carica(stream).data['streams'][0]['nota']['x'] == 3


class TestICampiAEspressione:
    """Nei campi in cui un'espressione vale (`EXPRESSION_FIELDS`) il criterio
    del plan e' «nessuna riga nuova su stdout al caricamento di
    un'espressione valida», anche quando l'espressione non nomina una mappa.

    `(0.02 + 0.08*sqrt(0.25))` e' una costante, ma `sqrt` la valutazione al
    caricamento non la conosce (ha `abs int float min max pow pi e`):
    avvisava `impossibile valutare` su stdout, e poi l'interprete la
    compilava lo stesso. Va al riparo, come un'espressione su una mappa. Una
    costante che la valutazione sa fare resta sua, e diventa un numero: e' il
    numero che la partitura disegna e che i bounds controllano al parse.
    """

    @pytest.mark.parametrize('campo, espressione', [
        ('duration', '(0.02 + 0.08*sqrt(0.25))'),
        ('duration', '(0.05 * abs(sin(1)))'),
        ('duration', '(0.02 + clip(0.3, (1/2), 1)*0.08)'),
        ('iot', '(0.1 + 0.05*frac(1.3))'),
    ])
    def test_una_costante_del_linguaggio_nuovo_non_avvisa(
            self, carica, capsys, campo, espressione):
        stream = _stream(grain={campo: espressione})
        del stream['maps']
        generator = carica(stream)
        assert 'impossibile valutare' not in capsys.readouterr().out
        assert generator.data['streams'][0]['grain'][campo] == espressione
        prodotto, = generator.create_elements()
        assert prodotto.voices[0]

    def test_un_nome_sbagliato_lo_dice_l_interprete_e_basta(self, carica,
                                                            capsys):
        """Prima: l'avviso della valutazione (`name 'pii' is not defined`)
        e poi l'errore dell'interprete. Ora l'errore solo, che dice anche
        quali nomi ci sono."""
        from pge.shared.exceptions import ExpressionError
        generator = carica(_stream(grain={'duration': '(0.02 * pii)'}))
        assert 'impossibile valutare' not in capsys.readouterr().out
        with pytest.raises(ExpressionError) as exc:
            generator.create_elements()
        assert 'pii' in exc.value.reason
        assert exc.value.field == 'grain.duration'

    @pytest.mark.parametrize('scritto, numero', [
        ('(0.05 * abs(-1))', 0.05),
        ('(int(3.7)/100)', 0.03),
        ('(max(0.01*2, 0.01)*1)', 0.02),
        ('(max(0.02, 0.05))', 0.05),
    ])
    def test_una_costante_che_la_valutazione_sa_fare_resta_sua(
            self, carica, scritto, numero):
        """Il riparo non si allarga alle costanti di oggi: `abs`, `int`,
        `max` li valuta il caricamento — `max` anche con la virgola, dalla
        #309 — e ne esce un numero."""
        generator = carica(_stream(grain={'duration': scritto}))
        valore = generator.data['streams'][0]['grain']['duration']
        assert valore == pytest.approx(numero)

    def test_fuori_dai_campi_a_espressione_l_avviso_resta(self, carica,
                                                          capsys):
        """Su una banda un'espressione non vale (dalla #313 vale sui valori
        base, `volume` compreso): li' l'avviso della valutazione e' l'unica
        spiegazione di `sqrt`, e resta."""
        stream = _stream(volume_range='(sqrt(4))')
        del stream['maps']
        generator = carica(stream)
        assert 'impossibile valutare' in capsys.readouterr().out
        assert generator.data['streams'][0]['volume_range'] == '(sqrt(4))'

    def test_su_volume_dalla_313_non_avvisa_piu(self, carica, capsys):
        stream = _stream(volume='(0 - sqrt(4))', grain={'duration': 0.05})
        del stream['maps']
        generator = carica(stream)
        assert 'impossibile valutare' not in capsys.readouterr().out
        prodotto, = generator.create_elements()
        assert prodotto.voices[0][0].volume == -2.0

    @pytest.mark.parametrize('scritto, valore, avvisa', [
        ('(10*10)', 100.0, False),
        ('(sqrt(10000))', 100.0, False),
        ('(1/0)', float('inf'), True),
    ])
    def test_una_costante_fuori_limite_e_un_errore_comunque_si_calcoli(
            self, carica, capsys, scritto, valore, avvisa):
        """Chi la calcola — la valutazione al caricamento o l'interprete —
        non cambia l'esito (issue #319). Su `(1/0)` l'avviso della
        valutazione resta, e dice la causa; l'errore dice il campo."""
        from pge.shared.exceptions import ParameterBoundError
        stream = _stream(volume=scritto, grain={'duration': 0.05})
        del stream['maps']
        generator = carica(stream)
        assert ('impossibile valutare' in capsys.readouterr().out) is avvisa
        with pytest.raises(ParameterBoundError) as exc:
            generator.create_elements()
        assert exc.value.param_name == 'volume'
        assert exc.value.stream_id == 's1'
        assert exc.value.value == valore

    def test_i_nomi_della_valutazione_sono_quelli_del_generator(self):
        """Il riparo sa quali nomi la valutazione al caricamento conosce:
        sono le chiavi del `safe_dict` di `_eval_math_expressions`, lette
        qui dal sorgente. Se la #309 le cambia, questo lo dice."""
        import ast
        import inspect
        import textwrap
        from pge.engine.expression_shelter import LOAD_TIME_NAMES
        albero = ast.parse(textwrap.dedent(
            inspect.getsource(Generator._eval_math_expressions)))
        dizionari = [
            nodo.value for nodo in ast.walk(albero)
            if isinstance(nodo, ast.Assign)
            and any(isinstance(b, ast.Name) and b.id == 'safe_dict'
                    for b in nodo.targets)
            and isinstance(nodo.value, ast.Dict)]
        assert len(dizionari) == 1, "safe_dict non e' piu' un dict letterale"
        chiavi = {k.value for k in dizionari[0].keys}
        assert LOAD_TIME_NAMES == frozenset(chiavi)


class TestDalFileAiGrani:

    def test_il_brano_rende_e_le_durate_percorrono_il_ciclo(self, carica):
        generator = carica(_stream())
        stream, = generator.create_elements()
        durate = [round(g.duration * 1000) for g in stream.voices[0]]
        ciclo = [86, 60, 90, 51]
        assert durate[:4] in [ciclo[k:] + ciclo[:k] for k in range(4)]
        assert durate[4:8] == durate[:4]

    def test_due_stream_hanno_ognuno_le_sue_mappe(self, carica):
        """`maps:` sta dentro lo stream: lo stesso nome in due stream sono
        due mappe."""
        generator = carica(
            _stream(),
            _stream(stream_id='s2',
                    maps={'m1': {'type': 'logistic', 'r': 3.2}}))
        primo, secondo = generator.create_elements()
        assert len({round(g.duration, 4) for g in primo.voices[0]}) == 4
        assert len({round(g.duration, 4) for g in secondo.voices[0]}) == 2

    def test_un_errore_nell_espressione_nomina_il_file(self, carica):
        from pge.shared.exceptions import ExpressionError
        generator = carica(_stream(grain={'duration': '(0.02 + 0.08*m9)'}))
        with pytest.raises(ExpressionError) as exc:
            generator.create_elements()
        assert exc.value.field == 'grain.duration'
        assert exc.value.stream_id == 's1'


class TestFingerprint:
    """La cache hasha il dict dello stream: le chiavi nuove entrano da
    sole. Qui lo si misura, perche' un'espressione valutata al caricamento
    in una costante, o un `maps:` scartato, lo smentirebbero in silenzio."""

    def _fp(self, carica, **extra):
        return _fingerprint(carica(_stream(**extra)).data['streams'][0])

    def test_cambia_al_cambiare_di_r(self, carica):
        assert self._fp(carica) != self._fp(
            carica, maps={'m1': {'type': 'logistic', 'r': 3.6}})

    def test_cambia_al_cambiare_dell_espressione(self, carica):
        assert self._fp(carica) != self._fp(
            carica, grain={'duration': '(0.02 + 0.09*m1)'})

    def test_cambia_al_cambiare_di_x0_e_del_transitorio(self, carica):
        base = self._fp(carica)
        assert base != self._fp(
            carica, maps={'m1': {'type': 'logistic', 'r': 3.5, 'x0': 0.2}})
        assert base != self._fp(carica, maps={
            'm1': {'type': 'logistic', 'r': 3.5, 'transient': 0}})

    def test_e_stabile_fra_due_caricamenti(self, carica):
        assert self._fp(carica) == self._fp(carica)
