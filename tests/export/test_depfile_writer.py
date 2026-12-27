# tests/export/test_depfile_writer.py
"""
La depfile di make (issue #290): il render dipende dal master e da ogni file
che il master importa con `file:`.

Con `make all STEMS=false` la regola `$(SFDIR)/%.aif: $(YMLDIR)/%.yml` vede
solo il master: modificare soltanto un file importato lasciava l'audio di
prima, con un «nothing to be done». La depfile e' la soluzione di gcc
(`-MD -MP`): il motore, che sa quali file ha letto, li scrive in un frammento
di Makefile che il Makefile include.

Il testo si verifica due volte: per forma, e facendolo leggere a un make vero
(`make -q`), perche' l'escaping e' la parte che si sbaglia in silenzio -- un
path con uno spazio diventa due prerequisiti, nessuno dei quali esiste.
"""
import os
import shutil
import subprocess

import pytest

from pge.export.depfile_writer import make_depfile, write_depfile


# =============================================================================
# La forma
# =============================================================================

def test_il_target_dipende_dal_master_e_dai_file_importati():
    testo = make_depfile('output/brano.aif', [
        'configs/brano.yml', 'configs/streams/risacca.yml'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe[0] == ('output/brano.aif: configs/brano.yml '
                        'configs/streams/risacca.yml')


def test_ogni_file_importato_ha_una_regola_vuota():
    """La `-MP` di gcc: un file importato che sparisce non ferma make con
    «No rule to make target», ma rifa' il render -- che e' il posto dove
    il file mancante ha il suo messaggio (`ConfigFileNotFoundError`)."""
    testo = make_depfile('out.aif', ['m.yml', 'a.yml', 'b.yml'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe[1:] == ['a.yml:', 'b.yml:']


def test_il_master_non_ha_la_regola_vuota():
    """Il master e' il prerequisito della regola a pattern: se sparisce,
    l'errore giusto e' quello di make, non un render rifatto."""
    testo = make_depfile('out.aif', ['m.yml'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe == ['out.aif: m.yml']


def test_un_file_importato_due_volte_compare_una_volta():
    testo = make_depfile('out.aif', ['m.yml', 'a.yml', 'b.yml', 'a.yml'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe == ['out.aif: m.yml a.yml b.yml', 'a.yml:', 'b.yml:']


@pytest.mark.parametrize('path, atteso', [
    ('streams/nuovo stream.yml', r'streams/nuovo\ stream.yml'),
    ('streams/a#b.yml', r'streams/a\#b.yml'),
    ('streams/c$d.yml', 'streams/c$$d.yml'),
    # `%` e' letterale fra i prerequisiti: e' nel *target* che fa di una
    # regola una regola a pattern (vedi sotto).
    ('streams/e%f.yml', 'streams/e%f.yml'),
    # Separano o interpretano come lo spazio, e sono legali in un nome di file
    # POSIX: nudi, `|` manda make a cercare `streams/i`.
    ('streams/i|j.yml', r'streams/i\|j.yml'),
    ('streams/k\tl.yml', 'streams/k\\\tl.yml'),
    # Fra i prerequisiti `=` e' letterale: make legge l'intera riga come un
    # assegnamento solo quando sta in testa (vedi sotto).
    ('streams/m=n.yml', 'streams/m=n.yml'),
    # `:` nudo da' «multiple target patterns», e col backslash make 3.81 -- il
    # make di sistema di macOS -- cerca un file che ha il backslash nel nome
    # (issue #323). Il pattern `?` trova il file su ogni make.
    ('streams/g:h.yml', 'streams/g?h.yml'),
    # I caratteri glob: stessa storia, ma su macOS il backslash non li
    # salvava nemmeno con make 4.4.1. Anche `]`, che senza la sua `[` sarebbe
    # letterale, si scrive come gli altri.
    ('streams/w*x.yml', 'streams/w?x.yml'),
    ('streams/y?z.yml', 'streams/y?z.yml'),
    ('streams/b[c].yml', 'streams/b?c?.yml'),
    # Il backslash del nome: scritto `?` non puo' piu' scappare il carattere
    # che lo segue, quindi non c'e' niente da raddoppiare.
    ('streams/a\\b.yml', 'streams/a?b.yml'),
    ('streams/s\\:t.yml', 'streams/s??t.yml'),
    ('streams/u\\\\:v.yml', 'streams/u???v.yml'),
    ('streams/d\\[e].yml', 'streams/d??e?.yml'),
    # Le due famiglie nello stesso nome.
    ('streams/risacca [v2].yml', r'streams/risacca\ ?v2?.yml'),
    ('streams/o\\ p.yml', r'streams/o?\ p.yml'),
    ('streams/q\\#r.yml', r'streams/q?\#r.yml'),
    ('streams/c$[1].yml', 'streams/c$$?1?.yml'),
], ids=['spazio', 'cancelletto', 'dollaro', 'percento', 'pipe', 'tab',
        'uguale', 'due_punti', 'asterisco', 'punto_interrogativo',
        'parentesi_quadre', 'backslash', 'backslash_due_punti',
        'due_backslash_due_punti', 'backslash_parentesi_quadra',
        'spazio_parentesi_quadre', 'backslash_spazio',
        'backslash_cancelletto', 'dollaro_parentesi_quadre'])
def test_escaping_dei_prerequisiti(path, atteso):
    testo = make_depfile('out.aif', ['m.yml', path])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe[0] == f'out.aif: m.yml {atteso}'


def test_il_percento_si_scappa_solo_dove_e_un_target():
    """`a%b.yml:` sarebbe una regola a pattern, e un file importato che
    sparisce fermerebbe make. `\\%` fra i prerequisiti invece resta
    letterale, backslash compreso: lo stesso carattere vuole due grafie."""
    testo = make_depfile('out/p%q.aif', ['m.yml', 'e%f.yml'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe == [r'out/p\%q.aif: m.yml e%f.yml', r'e\%f.yml:']


def test_i_caratteri_scomodi_sono_pattern_anche_in_posizione_di_target():
    """Un file importato sparito non si espande: il prerequisito e la regola
    vuota della `-MP` si riconoscono solo se sono scritti uguali."""
    testo = make_depfile('out/m[1].aif', ['m.yml', 'a*b.yml', 'c:d.yml',
                                          'e\\f.yml'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe == ['out/m?1?.aif: m.yml a?b.yml c?d.yml e?f.yml',
                     'a?b.yml:', 'c?d.yml:', 'e?f.yml:']


def test_un_path_con_un_a_capo_non_si_puo_scrivere():
    """Make non ha una grafia per l'a capo, e la depfile e' inclusa da ogni
    `make`: una riga spezzata li fermerebbe tutti, non solo questo render."""
    with pytest.raises(ValueError, match='a capo'):
        make_depfile('out.aif', ['m.yml', 'stra\nno.yml'])


@pytest.mark.parametrize('prerequisiti', [
    ['stra;no.yml'],
    ['m.yml', 'stra;no.yml'],
], ids=['master', 'importato'])
def test_un_punto_e_virgola_non_si_puo_scrivere(prerequisiti):
    """Il `;` apre la ricetta, e il backslash non lo salva: fra i
    prerequisiti make cerca una regola per la meta' sinistra del nome, in
    testa a una riga da' «missing separator». Stessa ragione dell'a capo:
    fermerebbe ogni `make` dopo, non questo render."""
    with pytest.raises(ValueError, match='punto e virgola'):
        make_depfile('out.aif', prerequisiti)


def test_un_backslash_in_fondo_al_nome_non_continua_la_riga():
    """In fondo a una riga il backslash e' la continuazione, e finche' si
    scriveva backslash quel nome si rifiutava. Scritto `?` non lo e' piu'."""
    testo = make_depfile('out.aif', ['m.yml', 'stra\\'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe == ['out.aif: m.yml stra?', 'stra?:']


@pytest.mark.parametrize('target, atteso', [
    ('out/a=b.aif', 'uguale'),
    ('out/a|b.aif', 'barra verticale'),
    ('out/a\tb.aif', 'tab'),
], ids=['uguale', 'pipe', 'tab'])
def test_un_target_che_make_non_registra_non_si_puo_scrivere(target, atteso):
    """La prima riga *e'* la depfile: se make non ne registra il target, la
    dipendenza non esiste, e in silenzio.

    `=` glielo impedisce leggendo l'intera riga come un assegnamento di
    variabile (`out/a = b.aif: m.yml`); `|` e il tab, pur col backslash,
    valgono fra i prerequisiti ma non in testa a una riga.
    """
    with pytest.raises(ValueError, match=atteso):
        make_depfile(target, ['m.yml'])


@pytest.mark.parametrize('nome', ['p%[1]', 'p%:q', 'p\\%q'])
def test_un_target_col_percento_e_un_pattern_non_si_puo_scrivere(nome):
    """Make espande il pattern nel nome vero, e li' ritrova un `%` che nessun
    backslash puo' piu' coprire: la regola diventa una regola a pattern senza
    ricetta, e le dipendenze si perdono in silenzio. Fra i file importati lo
    stesso nome si scrive: a perdersi sarebbe la regola vuota di un file che
    c'e', che non serve."""
    with pytest.raises(ValueError, match='percento'):
        make_depfile(f'out/{nome}.aif', ['m.yml'])

    make_depfile('out.aif', ['m.yml', f'{nome}.yml'])


@pytest.mark.parametrize('nome', ['a=b.yml', 'a|b.yml', 'a\tb.yml'],
                         ids=['uguale', 'pipe', 'tab'])
def test_un_file_cosi_costa_la_sua_regola_vuota_non_la_depfile(nome):
    """La `-MP` e' un'aggiunta, la prima riga e' la dipendenza.

    Fra i prerequisiti quei tre caratteri si scrivono, quindi la dipendenza
    c'e'; la regola vuota no, e si omette invece di far fallire tutta la
    depfile. Il prezzo e' quello che la `-MP` evita: se quel file sparisce,
    make si ferma invece di rifare il render.
    """
    testo = make_depfile('out.aif', ['m.yml', nome, 'c.yml'])

    righe = [r for r in testo.splitlines() if r and not r.startswith('#')]
    assert righe[1:] == ['c.yml:'], "la regola vuota di 'nome' non si scrive"
    assert righe[0].startswith('out.aif: m.yml '), righe[0]
    assert righe[0].endswith(' c.yml'), righe[0]


# =============================================================================
# Make la legge come la scriviamo
# =============================================================================

_MAKEFILE = """\
out/%.aif: src/%.yml
\t@mkdir -p out; touch '$@'
-include dep.d
"""


@pytest.fixture
def progetto(tmp_path):
    """Un mini-progetto make: `out/m.aif` da `src/m.yml`, piu' `dep.d`."""
    if shutil.which('make') is None:
        pytest.skip('make non disponibile')
    (tmp_path / 'src').mkdir()
    (tmp_path / 'Makefile').write_text(_MAKEFILE, encoding='utf-8')

    def scrivi(nome):
        path = tmp_path / 'src' / nome
        path.write_text('x', encoding='utf-8')
        return path

    def make_q():
        """`make -q`: 0 se aggiornato, 1 se va rifatto, 2 se make si ferma."""
        return subprocess.run(['make', '-q', 'out/m.aif'], cwd=tmp_path,
                              capture_output=True, text=True).returncode

    def build():
        subprocess.run(['make', 'out/m.aif'], cwd=tmp_path, check=True,
                       capture_output=True, text=True)
        return tmp_path / 'out' / 'm.aif'

    class Progetto:
        root = tmp_path
    p = Progetto()
    p.scrivi, p.make_q, p.build = scrivi, make_q, build
    return p


def _nel_futuro(path, rispetto_a):
    t = os.path.getmtime(rispetto_a) + 10
    os.utime(path, (t, t))


#: Nomi con i caratteri che si scrivono `?`, da soli e insieme a quelli che
#: si scrivono col backslash: le due grafie nella stessa parola.
_NOMI_PATTERN = [
    'g:h.yml', 'a*b.yml', 'c?d.yml', 'b[1].yml', 'a\\b.yml', 's\\:t.yml',
    'u\\\\:v.yml', 'd\\[e].yml', 'stra\\', 'o\\ p.yml', 'q\\#r.yml',
    'y\\%z.yml', 'risacca [v2].yml', 'a#[1].yml', 'c$[1].yml', 'e%[1].yml',
    ':[*?]\\.yml']


@pytest.mark.parametrize('nome', [
    'risacca.yml', 'nuovo stream.yml', 'a#b.yml', 'c$d.yml', 'e%f.yml',
    'i|j.yml', 'k\tl.yml', 'm=n.yml', 'w\\|x.yml', 'i|[1].yml',
    'k\t[1].yml', 'm=[1].yml', *_NOMI_PATTERN])
def test_make_rifa_il_target_quando_cambia_un_file_importato(progetto, nome):
    progetto.scrivi('m.yml')
    importato = progetto.scrivi(nome)
    write_depfile(str(progetto.root / 'dep.d'), 'out/m.aif',
                  ['src/m.yml', f'src/{nome}'])
    aif = progetto.build()

    assert progetto.make_q() == 0, "appena costruito, make lo rifarebbe"

    _nel_futuro(importato, aif)

    assert progetto.make_q() == 1, (
        f"make non vede il file importato '{nome}': l'escaping non e' "
        f"quello che make legge")


@pytest.mark.parametrize('nome', ['risacca.yml', 'nuovo stream.yml',
                                  'a#b.yml', 'c$d.yml', 'e%f.yml',
                                  *_NOMI_PATTERN])
def test_un_file_importato_sparito_non_ferma_make(progetto, nome):
    progetto.scrivi('m.yml')
    importato = progetto.scrivi(nome)
    write_depfile(str(progetto.root / 'dep.d'), 'out/m.aif',
                  ['src/m.yml', f'src/{nome}'])
    progetto.build()

    importato.unlink()

    assert progetto.make_q() == 1, (
        "un file importato sparito deve rifare il render (2 = make si e' "
        "fermato con «No rule to make target»)")


#: Un nome che si scrive come pattern, e un file che il pattern trova insieme
#: a lui. Nel primo il somigliante e' anche quello che il glob *nudo*
#: troverebbe al posto del file vero: `[v2]` sarebbe una classe di caratteri.
_NOMI_E_SOMIGLIANTI = [
    ('risacca [v2].yml', 'risacca 2.yml'),
    ('b[1].yml', 'b(1).yml'),
    ('a*b.yml', 'axb.yml'),
    ('c?d.yml', 'cxd.yml'),
    ('g:h.yml', 'gxh.yml'),
    ('q\\[x].yml', 'qq(x).yml'),
    # Il somigliante ha un `%`: espanso in testa alla regola vuota, make lo
    # legge come una regola a pattern accanto a un target normale.
    ('g:h.yml', 'g%h.yml'),
]
_ID_SOMIGLIANTI = ['classe_di_caratteri', 'parentesi_quadre', 'asterisco',
                   'punto_interrogativo', 'due_punti',
                   'backslash_parentesi_quadra', 'percento_nel_simile']


@pytest.mark.parametrize('nome, somigliante', _NOMI_E_SOMIGLIANTI,
                         ids=_ID_SOMIGLIANTI)
def test_accanto_a_un_nome_simile_il_file_vero_resta_una_dipendenza(
        progetto, nome, somigliante):
    """Il pattern puo' trovare un file in piu', mai uno in meno: se cambia il
    file vero il render si rifa'. Che si rifaccia anche per il somigliante e'
    ammesso (issue #323), quindi qui non si vieta."""
    progetto.scrivi('m.yml')
    importato = progetto.scrivi(nome)
    progetto.scrivi(somigliante)
    write_depfile(str(progetto.root / 'dep.d'), 'out/m.aif',
                  ['src/m.yml', f'src/{nome}'])
    aif = progetto.build()

    assert progetto.make_q() == 0, "appena costruito, make lo rifarebbe"

    _nel_futuro(importato, aif)

    assert progetto.make_q() == 1, (
        f"make non vede il file importato '{nome}' accanto a "
        f"'{somigliante}'")


@pytest.mark.parametrize('nome, somigliante', _NOMI_E_SOMIGLIANTI,
                         ids=_ID_SOMIGLIANTI)
def test_un_file_sparito_accanto_a_un_nome_simile_non_ferma_make(
        progetto, nome, somigliante):
    """Il limite accettato dalla issue #323: sparito il file vero, il pattern
    puo' trovare l'altro, e make non rifa' il render. Quel che resta
    garantito e' che nessun `make` si fermi (2)."""
    progetto.scrivi('m.yml')
    importato = progetto.scrivi(nome)
    progetto.scrivi(somigliante)
    write_depfile(str(progetto.root / 'dep.d'), 'out/m.aif',
                  ['src/m.yml', f'src/{nome}'])
    progetto.build()

    importato.unlink()

    assert progetto.make_q() in (0, 1)


@pytest.mark.parametrize('brano, somigliante', [
    ('m[1]', 'm1'), ('m[1]', 'm(1)'), ('m:n', 'mxn'), ('m*n', 'mxn'),
    ('m\\n', 'mxn')])
def test_un_target_scritto_come_pattern_ha_le_sue_dipendenze(
        progetto, brano, somigliante):
    """Anche il target si espande, e le dipendenze devono arrivare al render
    vero, con o senza un render dal nome simile accanto."""
    progetto.scrivi(f'{brano}.yml')
    importato = progetto.scrivi('a.yml')
    target = f'out/{brano}.aif'
    write_depfile(str(progetto.root / 'dep.d'), target,
                  [f'src/{brano}.yml', 'src/a.yml'])

    def make(*args):
        return subprocess.run(['make', *args, target],
                              cwd=progetto.root, capture_output=True,
                              text=True).returncode

    assert make() == 0
    aif = progetto.root / target
    assert aif.exists()
    altro = progetto.root / 'out' / f'{somigliante}.aif'
    altro.write_bytes(b'')
    _nel_futuro(altro, aif)

    assert make('-q') == 0, "appena costruito, make lo rifarebbe"

    _nel_futuro(importato, altro)

    assert make('-q') == 1, (
        f"le dipendenze di '{target}' non sono arrivate a lui")


# =============================================================================
# La scrittura
# =============================================================================

def test_la_scrittura_crea_la_cartella(tmp_path):
    path = tmp_path / 'generated' / 'brano.aif.d'

    write_depfile(str(path), 'out.aif', ['m.yml'])

    assert path.read_text(encoding='utf-8') == make_depfile(
        'out.aif', ['m.yml'])


def test_la_scrittura_non_lascia_file_temporanei(tmp_path):
    """La depfile e' inclusa da ogni `make`: si sostituisce con
    `os.replace`, mai si scrive a meta' sul posto."""
    path = tmp_path / 'brano.aif.d'
    path.write_text('vecchia', encoding='utf-8')

    write_depfile(str(path), 'out.aif', ['m.yml', 'a.yml'])

    assert sorted(p.name for p in tmp_path.iterdir()) == ['brano.aif.d']
    assert 'vecchia' not in path.read_text(encoding='utf-8')
