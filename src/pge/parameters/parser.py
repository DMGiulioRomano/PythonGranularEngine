"""
parser.py

Modulo Factory/Builder per la creazione di oggetti Parameter.
Agisce come un ponte tra i dati grezzi (YAML) e il modello a oggetti (Parameter).

Responsabilità:
1. Validazione statica: Controlla che il parametro esista nel Registry.
2. Conversione Tipi: Trasforma liste/dict in oggetti Envelope.
3. Normalizzazione Temporale: Scala i tempi degli envelope se richiesto (normalized -> absolute).
4. Iniezione delle Dipendenze: Assembla l'oggetto Parameter con i suoi Bounds.
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from typing import Union, Optional, List, Any, Iterator
from pge.parameters.parameter import Parameter, ParamInput
from pge.envelopes.envelope import Envelope, create_scaled_envelope
from pge.expressions.expression import (
    Expression,
    ExpressionSource,
    compile_expression,
    outer_parenthesized,
)
from pge.parameters.parameter_definitions import (
    RANGE_UNIT_DEFAULT,
    NAN_TO_MAX_PARAMETERS,
    get_parameter_definition,
    parameter_wraps,
    range_unit_is_relative,
    relative_band_width,
    relative_range_bounds,
    validate_range_unit,
)
from pge.shared.distribution_strategy import (
    ANCHOR_CENTER,
    ANCHOR_MIN,
    validate_range_anchor,
)
from pge.shared.exceptions import (
    ConfigError,
    ExpressionError,
    InvalidFieldValueError,
    InvalidParameterError,
    ParameterBoundError,
)
from pge.shared.logger import violated_bound
from pge.shared.seeding import component_rng


def _clip_to_band(value: float, min_bound: float,
                  max_bound: Optional[float]) -> float:
    """Il valore richiuso nella banda. Un non-finito la viola sempre.

    Finche' ogni parametro aveva un tetto finito, `inf` e `nan` li fermava il
    confronto stesso: `min(4000, inf)` e `min(4000, nan)` danno tutti e due
    4000, cioe' un clip, cioe' l'errore al parse. Da quando `density` non ha
    piu' un tetto (issue #272) quel confronto non c'e' piu', e i due passano
    in due modi entrambi peggiori dell'errore che sostituiscono:

    - `.inf` viene *accettato*, e `avg_iot = 1.0 / density` diventa zero:
      il cursore di `generate_grains` non avanza affatto, cioe' un render
      che non finisce e che dopo la prima riga `[DENSITY_HIGH]` non dice
      piu' niente. E' esattamente l'invariante che il pavimento dichiara di
      garantire, sfondata dall'altro capo;
    - `.nan` resta una violazione, ma non essendo ne' sopra ne' sotto manda
      chi la racconta su `max_bound`, che e' None, e muore di TypeError
      sullo stdout — dove gli errori di configurazione promettono una riga
      pulita, e dove la suite e2e verifica che non ci sia un Traceback.

    Richiudere il non-finito su un bound li rimette com'erano: un valore
    fuori banda, rifiutato al parse — un bound e' finito e un non-finito non
    gli e' mai uguale, `nan` compreso, quindi il confronto che solleva scatta
    sempre.

    SU QUALE bound lo decide `violated_bound`, non una riga sua. Le due
    risposte sono meta' della stessa: questa dice dove cade il valore, quella
    quale bound viene poi nominato, e in permissive mode escono affiancate
    sulla stessa riga (`raw=... -> clip=... | MAX=...`). Scritte separate
    discordavano subito — un `+inf` sotto un tetto finito cadeva sul
    PAVIMENTO ed era raccontato come MAX: la riga diceva «sopra il massimo» e
    scriveva il minimo. Passando di li' il caso col tetto torna anche a fare
    quello che ha sempre fatto, cioe' `min(4000, inf)` = il tetto: dove il
    tetto e' finito non cambia niente davvero, non solo nell'esito.
    """
    if not math.isfinite(value):
        return violated_bound(value, min_bound, max_bound)[1]
    if max_bound is None:
        return max(min_bound, value)
    return max(min_bound, min(max_bound, value))


class GranularParser:
    """
    Factory contestuale per la creazione di parametri.
    Mantiene lo stato dello Stream (durata, id) per configurare correttamente
    gli Envelope e i log.
    """

    def __init__(self, config):
        """
        Inizializza il parser con il contesto dello Stream.

        Args:
            stream_id: ID dello stream (usato per i log del parametro).
            duration: Durata totale dello stream (usata per time_scale).
            time_mode: 'absolute' (sec) o 'normalized' (0-1). Default per gli envelope.
        """
        self.stream_id = config.context.stream_id
        # Identità di derivazione RNG (issue #169): rng_group se dichiarato,
        # altrimenti stream_id. Accesso diretto come negli altri call site
        # della derivazione: la property esiste sempre sulla dataclass.
        # stream_id resta l'identità di log/errori.
        self.rng_id = config.context.rng_id
        self.duration = config.context.duration
        self.sample_dur_sec = config.context.sample_dur_sec
        # Sample rate di output: bound minimo dinamico di grain_duration
        # (1 campione). getattr difensivo per i context parziali dei test.
        self.output_sr = getattr(config.context, 'output_sr', None)
        self.time_mode = config.time_mode
        self.distribution_mode = config.distribution_mode
        # Ancora dei range dichiarati (center | min). getattr difensivo come
        # per `seed`: i config parziali dei test possono non averla.
        # Validata qui e non solo a valle nella DistributionFactory: qui si
        # conosce lo stream_id, quindi un typo dice QUALE stream lo contiene
        # invece del solo valore incriminato.
        self.range_anchor = self._validated_anchor(
            getattr(config, 'range_anchor', ANCHOR_CENTER)
        )
        # Seed effettivo del run (issue #154): deriva l'RNG per-parametro.
        # getattr difensivo: i config parziali dei test possono non averlo.
        self.seed = getattr(config, 'seed', None)
        # Le mappe dello stream (issue #308): danno a un'espressione i nomi
        # che puo' leggere e, a ogni grano, i loro valori. getattr difensivo
        # come per `seed`; un config parziale dei test ha qui un Mock, e
        # un'espressione senza mappe legge il solo tempo.
        self._map_set = getattr(config, 'map_set', None)

    def parse_parameter(
        self,
        name: str,
        value_raw: Any,
        range_raw: Any = None,
        prob_raw: Any = None,
        bounds_override: Any = None,
        range_unit: Any = None,
        value_field: Optional[str] = None,
        range_field: Optional[str] = None,
    ) -> Parameter:
        """
        Metodo Factory principale. Crea un oggetto Parameter pronto all'uso.

        Args:
            name: Nome del parametro (deve esistere in parameter_definitions.py).
            value_raw: Valore base dal YAML (numero, lista breakpoints, dict envelope).
            range_raw: Valore range/randomness dal YAML (opzionale).
            prob_raw: Valore probabilità/deviation_probability dal YAML (opzionale).
            bounds_override: ParameterBounds espliciti. Se forniti, bypassano il
                Registry — usati per parametri con bounds dinamici (es. pitch,
                i cui bounds derivano dall'unità di misura, non dal nome).
            range_unit: unità del `_range` dichiarato (issue #267): 'absolute'
                (default, la larghezza è il numero scritto) o 'relative' (il
                numero è una frazione del valore base). None → default.
            value_field, range_field: i path YAML da cui vengono valore e range
                (`grain.duration`, `grain.duration_range`), per gli errori di
                forma di un envelope (issue #211). Il parser conosce solo il
                nome del parametro (`grain_duration`), che non e' come si
                scrive nel file: il path lo passa chi lo YAML lo legge.

        Returns:
            Un'istanza configurata di Parameter.
        """
        # 1. Recupera la definizione (Bounds & Rules) dal Registry, salvo override.
        # Per loop_dur/loop_start/loop_end il bound massimo è la durata del file
        # audio; per grain_duration il bound minimo è 1 campione (1/output_sr).
        bounds = (bounds_override if bounds_override is not None
                  else get_parameter_definition(name,
                                                sample_dur_sec=self.sample_dur_sec,
                                                output_sr=self.output_sr))

        # 1-bis. Unita' del range (issue #267). La sostituzione del dominio si
        # applica DOPO i bounds, override compreso: e' un fatto della modalita',
        # non del parametro, e vale su qualunque provenienza dei bounds.
        unit = self._validated_range_unit(range_unit)
        is_relative = range_unit_is_relative(unit)
        if is_relative:
            bounds = relative_range_bounds(bounds)

        # 2. Converte i dati grezzi in formati utilizzabili (float o Envelope)
        # Qui avviene la normalizzazione temporale se necessaria
        clean_value = self._parse_input(value_raw, f"{name}.value", value_field)
        clean_range = self._parse_input(range_raw, f"{name}.range", range_field)
        clean_prob = self._parse_input(prob_raw, f"{name}.probability")


        # 3. VALIDAZIONE E CLIPPING (NUOVO!)
        # Un parametro che rientra a capo (WRAPPING_PARAMETERS, issue #312)
        # non ha un «fuori bounds» da rifiutare al parse: 1.25 e' 0.25, e lo
        # dice il Parameter a ogni grano.
        wraps = parameter_wraps(name)
        with self._naming_expression(value_raw):
            if wraps:
                self._reject_non_finite(clean_value, bounds, name)
            validated_value = clean_value if wraps else self._validate_and_clip(
                clean_value,
                bounds.min_val,
                bounds.max_val,
                name,
                value_type='value'
            )
        
        validated_range = self._validate_and_clip(
            clean_range,
            bounds.min_range,
            bounds.max_range,
            name,
            value_type='range'
        ) if clean_range is not None else None
        
        # Probability ha bounds fissi [0, 100]
        validated_prob = self._validate_and_clip(
            clean_prob,
            0.0,
            100.0,
            name,
            value_type='probability'
        ) if clean_prob is not None else None

        # 3-bis. Tetto della banda sotto ancora `min` (vedi _validate_band_ceiling).
        with self._naming_expression(value_raw):
            self._validate_band_ceiling(validated_value, validated_range,
                                        bounds, name, is_relative=is_relative)

        # 4. Assembla e restituisce l'oggetto Smart Parameter.
        # RNG per-componente (issue #154): ogni parametro pesca dal proprio
        # stream derivato da (seed, rng_id, nome) — i draw di un parametro
        # non shiftano quelli degli altri (solo/mute e cache invarianti).
        # rng_id = stream_id, o rng_group se condiviso (issue #169);
        # owner_id resta lo stream_id (identità di log, non di derivazione).
        return Parameter(
            name=name,
            value=validated_value,
            bounds=bounds,
            mod_range=validated_range,
            owner_id=self.stream_id,
            distribution_mode=self.distribution_mode,
            range_anchor=self.range_anchor,
            rng=component_rng(self.seed, self.rng_id, name),
            range_relative=is_relative,
            wraps=wraps,
            nan_to_max=name in NAN_TO_MAX_PARAMETERS,
        )

    # =========================================================================
    # INTERNAL HELPER METHODS
    # =========================================================================

    def _parse_input(
        self,
        raw_data: Any,
        context_info: str,
        field: Optional[str] = None,
    ) -> Optional[ParamInput]:
        """
        Analizza un input grezzo e restituisce float, Envelope, Expression o
        None. Gestisce la logica di scaling temporale per gli Envelope.

        `field` e' il path YAML dell'input, che gli errori di forma
        dell'envelope nominano (issue #211); None se il chiamante non lo sa.
        """
        # Caso 0: Dato mancante
        if raw_data is None:
            return None

        # Caso 1: Numero semplice (int/float)
        if isinstance(raw_data, (int, float)):
            return float(raw_data)

        # Caso 2: Struttura complessa (Lista o Dict) -> Envelope
        if isinstance(raw_data, (list, dict)):
            # La costruzione dell'envelope ha errori suoi (bounds del formato
            # compatto, overflow delle potenze): nascono dove lo stream non si
            # conosce, e vanno attribuiti qui come ogni altro errore del parser.
            try:
                return create_scaled_envelope(
                    raw_data, self.duration, self.time_mode, field=field
                )
            except ConfigError as err:
                err.stream_id = self.stream_id
                raise
        # Caso 3: Espressione (issue #308). Arriva gia' riconosciuta: la
        # impacchetta chi legge lo YAML, e solo per i campi in cui vale. Una
        # stringa nuda resta il caso d'errore qui sotto.
        if isinstance(raw_data, ExpressionSource):
            return self._compile_expression(raw_data)

        # Caso 4: un'espressione dove non vale (issue #313). Una stringa
        # tutta fra parentesi e' scritta come un'espressione: qui arriva
        # nuda, cioe' da un campo in cui chi legge lo YAML non la riconosce.
        # Lo dice col path del campo e con dove invece vale.
        if isinstance(raw_data, str) and outer_parenthesized(raw_data):
            from pge.expressions.fields import (
                EXPRESSION_FIELDS, EXPRESSION_REFUSALS)
            err = ExpressionError(
                raw_data,
                "qui un'espressione non vale: il campo vuole un numero o "
                "un envelope",
                field=field or context_info,
                hint=EXPRESSION_REFUSALS.get(
                    field,
                    "un'espressione vale sul valore base di: "
                    + ", ".join(EXPRESSION_FIELDS)),
            )
            err.stream_id = self.stream_id
            raise err

        # Caso Errore: Tipo non supportato
        hint = "atteso numero, lista di punti, o dict envelope"
        if isinstance(raw_data, str):
            from pge.expressions.fields import EXPRESSION_FIELDS
            hint += ("; un'espressione fra parentesi vale su: "
                     + ", ".join(EXPRESSION_FIELDS))
        err = InvalidParameterError(
            param_name=context_info,
            value=raw_data,
            hint=hint,
        )
        err.stream_id = self.stream_id
        raise err

    def _compile_expression(
            self, source: ExpressionSource) -> Union[float, Expression]:
        """Compila un'espressione sui nomi che lo stream le mette a
        disposizione: le sue mappe, e `t`.

        Se ne legge almeno uno, qui non si valida nessun valore: al parse si
        sa solo che e' scritta bene. I bounds li applica il clamp del
        Parameter a ogni grano, con la sua riga sul clip log.

        Se non ne legge nessuno vale sempre lo stesso numero (issue #319), e
        torna quel numero: da li' in poi e' un numero scritto a mano, coi
        suoi controlli. Lasciarla al clamp trasformava lo stesso errore in un
        suono sbagliato: `volume: (1/0)` rendeva tutti i grani a 12 dB.
        """
        from pge.maps.map_set import MapSet

        mappe = self._map_set if isinstance(self._map_set, MapSet) else MapSet()
        try:
            # Prima la sintassi: una parentesi che manca e' un errore piu'
            # preciso di «si scrive fra parentesi», e copre lo stesso testo.
            compilata = compile_expression(
                source.text, mappe.variables, field=source.field)
            if not outer_parenthesized(source.text):
                raise ExpressionError(
                    source.text,
                    "un'espressione si scrive fra parentesi",
                    field=source.field,
                    hint=f"es. ({source.text.strip()})",
                )
        except ExpressionError as err:
            err.stream_id = self.stream_id
            raise
        if not compilata.names:
            return compilata({}) * source.scale
        return Expression(compilata, reader=mappe.environment,
                          scale=source.scale)

    @staticmethod
    @contextmanager
    def _naming_expression(value_raw: Any) -> Iterator[None]:
        """Un `ParameterBoundError` sul valore base nomina l'espressione
        costante da cui il valore viene (issue #319).

        Chi valida riceve un numero, e l'errore ne stampa solo il risultato:
        `value: inf` non dice che si e' scritto `(1/0)`. Un suggerimento che
        l'errore ha gia' (`pointer.position`) resta, e questo lo precede.
        """
        try:
            yield
        except ParameterBoundError as err:
            if isinstance(value_raw, ExpressionSource):
                campo = f" di {value_raw.field}" if value_raw.field else ""
                nota = (f"il valore base{campo} e' l'espressione costante "
                        f"{value_raw.text.strip()}: non legge nessuna mappa "
                        "ne' t, quindi si controlla al caricamento, come un "
                        "numero")
                err.hint = f"{nota}. {err.hint}" if err.hint else nota
            raise

    def _validated_anchor(self, anchor: str) -> str:
        """Valida `range_anchor` attribuendo l'errore allo stream."""
        try:
            return validate_range_anchor(anchor)
        except InvalidFieldValueError as err:
            err.stream_id = self.stream_id
            raise

    def _validated_range_unit(self, unit: Any) -> str:
        """Valida l'unita' del range attribuendo l'errore allo stream.

        `None` significa "unita' non dichiarata" e vale il default assoluto: e'
        il caso di ogni parametro che l'unita' non la prevede nemmeno, quindi
        qui non puo' essere un errore. Qui il parser riceve un *valore*, non
        una chiave, e non ha modo di distinguere una chiave assente da una
        scritta e lasciata vuota: quella distinzione la fa
        `ParameterOrchestrator._range_unit_from_spec`, che lo YAML lo legge, e
        una chiave vuota la rifiuta prima di arrivare fin qui.

        Il chiamante ordinario (ParameterOrchestrator) valida gia' la grafia
        col path YAML della chiave, e li' l'errore la nomina per esteso. Questo
        e' il presidio del parser per chi lo usa direttamente: gemello di
        _validated_anchor, e per la stessa ragione — qui si conosce lo
        stream_id, che il modulo dei bounds non conosce.
        """
        if unit is None:
            return RANGE_UNIT_DEFAULT
        try:
            return validate_range_unit(unit)
        except InvalidFieldValueError as err:
            err.stream_id = self.stream_id
            raise

    def _validate_band_ceiling(
        self,
        value: Optional[ParamInput],
        mod_range: Optional[ParamInput],
        bounds: Any,
        param_name: str,
        is_relative: bool = False,
    ) -> None:
        """Verifica che il tetto della banda stia sotto max_val.

        Il tetto dipende dall'unita' del range (issue #267): `base + range`
        quando il range e' assoluto, `base + range * |base|` quando e' una
        frazione. Sommare una frazione a una durata sommerebbe due grandezze
        diverse, e il controllo lascerebbe passare in silenzio proprio le bande
        larghe — con `base: 8` e frazione `0.5` la somma da' 8.5, la banda
        arriva a 12.

        La larghezza della banda relativa non si riscrive qui: la misura
        `relative_band_width`, la stessa funzione che `Parameter` chiama a ogni
        grano. Il tetto al parse e la banda a runtime sono due letture della
        stessa banda, e devono coincidere per costruzione — scritte
        separatamente divergevano gia' su una base negativa.

        Si applica SOLO con `range_anchor: min`. Sotto l'ancora `center` la
        banda arriva a `base + range/2` e resta gestita dal safety clamp a
        valle: e' il comportamento storico e non si tocca.

        Perche' al parse e non solo col clamp: la modalita' `min` promette una
        banda esatta. Se la banda non e' realizzabile, il clamp la schiaccia
        contro il tetto e produce un warning per grano — un sintomo rumoroso
        ma facile da non leggere, che lascia l'utente convinto di avere la
        banda che ha scritto. Meglio dirlo una volta, prima di renderizzare.

        Solo il tetto: il pavimento della banda e' `base`, gia' validato
        contro min_val da _validate_and_clip.

        Il controllo scatta solo quando il massimo e' calcolabile da un solo
        lato:

            base scalare + range scalare   -> base, range
            base envelope + range scalare  -> ogni base, range
            base scalare + range envelope  -> base, max(range)

        Con entrambi envelope il massimo della combinazione non e' la
        combinazione dei massimi (i due picchi possono cadere in istanti
        diversi): il controllo sarebbe conservativo e un falso positivo
        bloccherebbe un render valido. In quel caso resta il safety clamp.
        Vale per la somma come per il prodotto.

        Sulla base si valuta ogni breakpoint e non il solo massimo: la banda
        relativa e' monotona nella base solo finche' la frazione sta sotto 1,
        e farne un'assunzione legherebbe questo controllo al tetto di
        RELATIVE_RANGE_BOUNDS senza dirlo (vedi il commento al calcolo).

        Il picco di un envelope e' stimato dai suoi breakpoint. Con
        interpolazione cubica la curva puo' superare i breakpoint, quindi la
        stima puo' essere per difetto: il controllo puo' lasciar passare una
        banda che sfora di poco, mai bloccarne una valida. Il residuo lo
        prende il safety clamp — errore di sicurezza dalla parte giusta.
        """
        if self.range_anchor != ANCHOR_MIN:
            return
        if mod_range is None or bounds.max_val is None:
            return

        # Di un'espressione (issue #308) al parse non si conosce nessun
        # valore: come per i due envelope, resta il safety clamp.
        if isinstance(value, Expression) or isinstance(mod_range, Expression):
            return

        value_is_env = isinstance(value, Envelope)
        range_is_env = isinstance(mod_range, Envelope)
        if value_is_env and range_is_env:
            return

        # La combinazione e' monotona nel RANGE — la larghezza non e' mai
        # negativa (min_range >= 0) e cresce con la frazione — quindi il suo
        # picco basta. Nella BASE no, e assumerlo era una dipendenza
        # nascosta: sotto zero la banda relativa vale `base * (1 - r)`, che
        # cresce con la base solo finche' `r <= 1` e decresce appena `r` lo
        # supera. Reggeva percio' su RELATIVE_RANGE_BOUNDS[1] <= 1 — un
        # dominio che nessuno dichiara load-bearing e che allargare sarebbe
        # retrocompatibile ovunque tranne qui. Valutare la banda su OGNI base
        # candidata invece che sul solo picco toglie l'assunzione: costa un
        # max su breakpoint gia' letti, e il tetto resta quello di prima dove
        # la base e' positiva, cioe' sull'unico parametro cablato oggi.
        base_candidates = ([y for _, y in value.breakpoints]
                           if value_is_env else [float(value)])
        peak_range = (max(y for _, y in mod_range.breakpoints)
                      if range_is_env else float(mod_range))
        ceiling = max(
            base + (relative_band_width(peak_range, base)
                    if is_relative else peak_range)
            for base in base_candidates
        )

        if ceiling <= bounds.max_val:
            return

        formula = ('base + range * |base|' if is_relative else 'base + range')
        err = ParameterBoundError(
            param_name=param_name,
            value_type=f'{formula} (range_anchor: min)',
            value=ceiling,
            min_bound=bounds.min_val,
            max_bound=bounds.max_val,
        )
        err.stream_id = self.stream_id
        raise err

    def _reject_non_finite(self, param: Optional[ParamInput], bounds: Any,
                           param_name: str) -> None:
        """Il solo «fuori bounds» di un parametro che rientra a capo: un
        valore non finito scritto nello YAML, come numero o come punto di un
        envelope.

        Rientrare a capo vale per i valori finiti: `nan` e `inf` non hanno
        un capo da cui rientrare. Su ogni altro parametro li ferma
        `_validate_and_clip`, che qui non passa; senza questo controllo
        arrivavano al clamp del Parameter, una riga di clip log per grano.
        Un'espressione che legge una mappa o `t` non passa di qui: i suoi
        valori si conoscono grano per grano, e hanno il loro limite sul clip
        log. Una costante si', e' gia' un numero (issue #319).

        In modo permissivo non solleva, come `_validate_and_clip`: resta il
        clamp del Parameter.
        """
        from pge.shared.logger import CLIP_LOG_CONFIG

        if CLIP_LOG_CONFIG.get('validation_mode', 'strict') != 'strict':
            return
        hint = ("atteso un valore finito: una posizione rientra a capo "
                "fuori dai bounds, ma nan e inf non hanno un capo da cui "
                "rientrare")
        if isinstance(param, Envelope):
            non_finiti = [(t, y) for t, y in param.breakpoints
                          if not math.isfinite(y)]
            if not non_finiti:
                return
            err = ParameterBoundError(
                param_name=param_name, value_type='value',
                min_bound=bounds.min_val, max_bound=bounds.max_val,
                violations=non_finiti, hint=hint)
        elif isinstance(param, (int, float)) and not math.isfinite(param):
            err = ParameterBoundError(
                param_name=param_name, value_type='value',
                min_bound=bounds.min_val, max_bound=bounds.max_val,
                value=float(param), hint=hint)
        else:
            return
        err.stream_id = self.stream_id
        raise err

    def _validate_and_clip(
        self,
        param: Optional[ParamInput],
        min_bound: float,
        max_bound: Optional[float],
        param_name: str,
        value_type: str
    ) -> Optional[ParamInput]:
        """
        Valida parametro con policy configurabile:
        - STRICT: solleva ValueError se fuori bounds
        - PERMISSIVE: logga warning e clippa        
        Gestisce sia numeri che Envelope. Per Envelope, valida ogni breakpoint Y.
        
        Args:
            param: numero, Envelope, o None
            min_bound: limite minimo
            max_bound: limite massimo
            param_name: nome parametro (per logging)
            value_type: 'value', 'range', o 'probability'
            
        Returns:
            Parametro validato (clippato se necessario)
        """
        from pge.shared.logger import CLIP_LOG_CONFIG, log_config_warning
        
        if param is None:
            return None

        validation_mode = CLIP_LOG_CONFIG.get('validation_mode', 'strict')
    
        # Caso 1: Numero scalare
        if isinstance(param, (int, float)):
            clean = float(param)
            clipped = _clip_to_band(clean, min_bound, max_bound)

            if clipped != clean:
                # Calcola messaggio di errore
                bound_type, bound_value = violated_bound(
                    clean, min_bound, max_bound)
                deviation = clean - bound_value
                
                error_msg = (
                    f"Parametro '{param_name}' fuori bounds!\n"
                    f"  {value_type}: {clean:.2f}\n"
                    f"  {bound_type} consentito: {bound_value:.2f}\n"
                    f"  Deviazione: {deviation:+.2f}\n"
                    f"  Stream: {self.stream_id}\n"
                    f"  Bounds validi: [{min_bound}, {max_bound}]"
                )
                
                if validation_mode == 'strict':
                    err = ParameterBoundError(
                        param_name=param_name,
                        value_type=value_type,
                        value=clean,
                        min_bound=min_bound,
                        max_bound=max_bound,
                    )
                    err.stream_id = self.stream_id
                    raise err
                else:
                    # PERMISSIVE: logga e continua
                    log_config_warning(
                        stream_id=self.stream_id,
                        param_name=param_name,
                        raw_value=clean,
                        clipped_value=clipped,
                        min_val=min_bound,
                        max_val=max_bound,
                        value_type=value_type
                    )

            return clipped
        
        # Caso 2: Envelope
        if isinstance(param, Envelope):
            needs_fixing = False
            errors = []
            fixed_points = []
            
            for t, y in param.breakpoints:
                clipped_y = _clip_to_band(y, min_bound, max_bound)

                if clipped_y != y:
                    needs_fixing = True
                    bound_type, bound_value = violated_bound(
                        y, min_bound, max_bound)
                    deviation = y - bound_value
                    
                    errors.append(
                        f"  t={t:.2f}s: {value_type}={y:.2f} → {bound_type}={bound_value:.2f} (Δ{deviation:+.2f})"
                    )
                
                fixed_points.append([t, clipped_y])
            
            if needs_fixing:
                error_msg = (
                    f"Envelope '{param_name}' ha breakpoint fuori bounds!\n"
                    f"  Stream: {self.stream_id}\n"
                    f"  Bounds validi: [{min_bound}, {max_bound}]\n"
                    f"  Violazioni:\n" + "\n".join(errors)
                )
                
                if validation_mode == 'strict':
                    violations_list = []
                    for t, y in param.breakpoints:
                        clipped_y = _clip_to_band(y, min_bound, max_bound)
                        if clipped_y != y:
                            violations_list.append((t, y))
                    err = ParameterBoundError(
                        param_name=param_name,
                        value_type=value_type,
                        violations=violations_list,
                        min_bound=min_bound,
                        max_bound=max_bound,
                    )
                    err.stream_id = self.stream_id
                    raise err
                else:
                    # Log ogni violazione
                    for t, y in param.breakpoints:
                        clipped_y = _clip_to_band(y, min_bound, max_bound)
                        if clipped_y != y:
                            log_config_warning(
                                stream_id=self.stream_id,
                                param_name=f"{param_name}_ENV[t={t:.2f}]",
                                raw_value=y,
                                clipped_value=clipped_y,
                                min_val=min_bound,
                                max_val=max_bound,
                                value_type=value_type
                            )
                    return Envelope(fixed_points)
            
            return param
        
        # Caso 3: Espressione (issue #308). I suoi valori nascono grano per
        # grano: un envelope fuori bounds e' un errore al parse, lei no. Una
        # costante qui e' gia' un numero, il caso 1 (issue #319).
        if isinstance(param, Expression):
            return param

        raise TypeError(f"Cannot validate type {type(param)}")
