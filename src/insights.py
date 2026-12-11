"""
Logica (senza UI) per: rate attive, stagionalità delle spese e controlli di
qualità dei dati. Usata da Dashboard e Analisi.
"""
import pandas as pd

from src.data_manager import advance_date


# --------------------------------------------------------------------------
# RATE
# --------------------------------------------------------------------------
def installments_overview(rec_df, today=None):
    """Rate attive (ricorrenti con rate rimanenti). Ritorna (righe, piano mensile):
    righe = nome, importo, rimaste/totali, prossima e ultima scadenza, residuo;
    piano = Series mese → totale rate in uscita."""
    today = pd.Timestamp(today or pd.Timestamp.today()).normalize()
    if rec_df is None or rec_df.empty or 'remaining_installments' not in rec_df:
        return pd.DataFrame(), pd.Series(dtype=float)
    r = rec_df[rec_df['remaining_installments'].notna()].copy()
    if r.empty:
        return pd.DataFrame(), pd.Series(dtype=float)
    rows, plan = [], {}
    for _, x in r.iterrows():
        left = int(x['remaining_installments'])
        amt = abs(float(x['amount']))
        d = pd.to_datetime(x['next_date']).date()
        dates = []
        for _ in range(left):
            dates.append(d)
            d = advance_date(d, x['frequency'])
        for dd in dates:
            p = pd.Period(dd, freq='M')
            plan[p] = plan.get(p, 0.0) + amt
        total = x.get('installments_total')
        total = int(total) if pd.notna(total) else None
        rows.append({'nome': x['name'], 'importo': amt, 'rimaste': left, 'totali': total,
                     'prossima': dates[0], 'ultima': dates[-1], 'residuo': amt * left,
                     'nuova': total is not None and total - left <= 1})
    out = pd.DataFrame(rows).sort_values('ultima').reset_index(drop=True)
    return out, pd.Series(plan).sort_index()


# --------------------------------------------------------------------------
# STAGIONALITÀ
# --------------------------------------------------------------------------
def seasonal_index(monthly, min_years=2, shrink=0.5):
    """Indice stagionale per mese di calendario (1–12): rapporto tra la spesa del
    mese e la media dei 12 mesi centrati intorno, mediano sugli anni disponibili,
    'ristretto' verso 1 (shrink) per non inseguire eventi singoli. Ritorna
    DataFrame mese → indice, n_anni (indice 1 se meno di `min_years` anni)."""
    s = monthly.dropna()
    if len(s) < 24:
        return pd.DataFrame({'indice': [1.0] * 12, 'n_anni': [0] * 12}, index=range(1, 13))
    base = s.rolling(12, center=True, min_periods=12).mean()
    ratio = (s / base).dropna()
    rows = []
    for m in range(1, 13):
        r = ratio[[p.month == m for p in ratio.index]]
        if len(r) >= min_years:
            idx = 1 + (float(r.median()) - 1) * (1 - shrink)
        else:
            idx = 1.0
        rows.append({'indice': idx, 'n_anni': len(r)})
    return pd.DataFrame(rows, index=range(1, 13))


# --------------------------------------------------------------------------
# QUALITÀ DEI DATI
# --------------------------------------------------------------------------
TRANSFER_TYPES = {'Outgoing Transfer', 'Incoming Transfer'}


def unmatched_transfers(df, days=3):
    """Trasferimenti senza la 'gamba' opposta (stesso importo, entro `days` giorni,
    su un altro conto)."""
    t = df[df['type'].isin(TRANSFER_TYPES)].copy()
    if t.empty:
        return t
    t['date'] = pd.to_datetime(t['date'])
    t['abs'] = t['amount'].abs().round(2)
    out_ = t[t['type'] == 'Outgoing Transfer']
    in_ = t[t['type'] == 'Incoming Transfer']
    used = set()
    unmatched = []
    for i, r in out_.iterrows():
        cand = in_[(in_['abs'] == r['abs']) & (in_['account'] != r['account'])
                   & ((in_['date'] - r['date']).abs().dt.days <= days) & (~in_.index.isin(used))]
        if cand.empty:
            unmatched.append(i)
        else:
            used.add(cand.index[0])
    unmatched += [i for i in in_.index if i not in used]
    return t.loc[unmatched].sort_values('date')


def negative_accounts(df, virtual=()):
    """Conti reali con saldo attuale negativo: saldo, da quando è negativo e
    andamento annuo (utile a capire cosa manca)."""
    rows = []
    for acc, g in df[~df['account'].isin(virtual)].groupby('account'):
        g = g.sort_values('date')
        bal = float(g['amount'].sum())
        if bal >= -1:
            continue
        run = g['amount'].cumsum()
        pos = run[run >= 0]
        since = pd.to_datetime(g.loc[pos.index[-1], 'date']) if len(pos) else pd.to_datetime(g['date'].iloc[0])
        by_year = g.groupby(pd.to_datetime(g['date']).dt.year)['amount'].sum().round(0).to_dict()
        rows.append({'conto': acc, 'saldo': bal, 'negativo_dal': since, 'per_anno': by_year})
    return pd.DataFrame(rows)


def recurring_on_account(rec_df, account):
    """Ricorrenti addebitate su un conto (per spiegare un saldo che scende da solo)."""
    if rec_df is None or rec_df.empty:
        return pd.DataFrame()
    return rec_df[rec_df['account'] == account]


def stale_accounts(df, days=45, today=None, virtual=()):
    """Conti con saldo non nullo e nessun movimento da più di `days` giorni."""
    today = pd.Timestamp(today or pd.Timestamp.today()).normalize()
    rows = []
    for acc, g in df[~df['account'].isin(virtual)].groupby('account'):
        last = pd.to_datetime(g['date']).max()
        bal = float(g['amount'].sum())
        if (today - last).days > days and abs(bal) > 1:
            rows.append({'conto': acc, 'ultimo_movimento': last, 'saldo': bal})
    return pd.DataFrame(rows)


def possible_duplicates(df):
    """Spese con stessa data, importo, conto, descrizione, categoria e tag (escluse le ricorrenti)."""
    e = df[df['type'] == 'Expense'].copy()
    if 'source_file' in e:
        e = e[e['source_file'] != 'Recurring']
    e['description'] = e['description'].fillna('')
    # anche categoria e tag: due spese senza descrizione e con lo stesso importo
    # ma di categoria/tag diversi (es. pizza e cinesi) non sono doppioni
    e['_tags'] = e['tags'].apply(lambda t: ','.join(sorted(map(str, t.tolist() if hasattr(t, 'tolist') else (t or [])))))
    key = ['date', 'amount', 'account', 'description', 'category', '_tags']
    d = e[e.duplicated(key, keep=False)]
    return d.sort_values(key).drop(columns='_tags')


def untagged_or_unclassified(df):
    """Spese senza tag e spese senza classificazione Necessità/Desiderio."""
    e = df[df['type'] == 'Expense']

    def _no_tags(t):
        if hasattr(t, 'tolist'):
            t = t.tolist()
        return not (isinstance(t, list) and any(str(x) not in ('', 'Recurring', 'nan') for x in t))
    no_tags = e[e['tags'].apply(_no_tags)]
    no_nec = e[~e['necessity'].isin(['Need', 'Want'])] if 'necessity' in e else e.iloc[0:0]
    return no_tags, no_nec


# --------------------------------------------------------------------------
# IMPEGNI DEL MESE ("safe to spend")
# --------------------------------------------------------------------------
def month_commitments(dm, df, today=None):
    """Spese già note che devono ancora uscire entro fine mese: ricorrenti e rate
    non ancora addebitate, movimenti registrati con data futura (es. bollette
    importate con la scadenza) e spese in programma. Ritorna DataFrame
    voce, data, importo (positivo), tipo."""
    import calendar
    import datetime
    today = pd.Timestamp(today or datetime.date.today()).normalize()
    end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    rows = []
    try:
        pr = dm.get_projected_recurring(end.date())
        for _, r in pr.iterrows():
            if r['amount'] < 0:
                rows.append({'voce': r['name'], 'data': pd.to_datetime(r['date']), 'importo': abs(r['amount']),
                             'tipo': 'Ricorrente'})
    except Exception:
        pass
    d = pd.to_datetime(df['date'])
    fut = df[(d > today) & (d <= end) & (df['type'] == 'Expense')]
    for _, r in fut.iterrows():
        rows.append({'voce': r['description'] or r['category'], 'data': pd.to_datetime(r['date']),
                     'importo': abs(r['amount']), 'tipo': 'Già registrata (data futura)'})
    try:
        pl = dm.get_planned()
        pl = pl[(pd.to_datetime(pl['due_date']) > today) & (pd.to_datetime(pl['due_date']) <= end)]
        for _, r in pl.iterrows():
            rows.append({'voce': r['name'], 'data': pd.to_datetime(r['due_date']), 'importo': abs(r['amount']),
                         'tipo': 'In programma'})
    except Exception:
        pass
    out = pd.DataFrame(rows, columns=['voce', 'data', 'importo', 'tipo'])
    return out.sort_values('data').reset_index(drop=True)


def month_outlook(df, commitments, typical_variable, typical_salary, today=None, salary_category='Stipendio',
                  thirteenth=0.0):
    """Il mese in corso con gli impegni noti. Ritorna dict con:
    entrate, speso, impegni, stipendio_atteso (se lo stipendio non è ancora arrivato),
    disponibile (= entrate + stipendio atteso − speso − impegni),
    variabile_restante (spesa variabile tipica dei giorni che mancano a fine mese),
    variabile_speso (spesa non ricorrente già fatta nel mese) e
    risparmio_previsto (= disponibile − variabile_restante)."""
    import datetime
    from src.metrics import real_income, real_expenses
    today = pd.Timestamp(today or datetime.date.today()).normalize()
    d = pd.to_datetime(df['date'])
    month = df[(d.dt.to_period('M') == today.to_period('M')) & (d <= today)]
    inc = real_income(month)
    exp = real_expenses(month)
    entrate = float(inc['amount'].sum())
    speso = float(exp['amount'].abs().sum())
    stip_atteso = 0.0 if (inc['category'] == salary_category).any() else float(typical_salary or 0.0)
    # A dicembre arriva anche la tredicesima (di solito a metà mese, come secondo accredito
    # in categoria stipendio): finché non c'è, si conta come attesa
    tred_attesa = 0.0
    if today.month == 12 and thirteenth and (inc['category'] == salary_category).sum() < 2:
        tred_attesa = float(thirteenth)
    stip_atteso += tred_attesa
    impegni = float(commitments['importo'].sum()) if not commitments.empty else 0.0
    var_spent = float(exp[exp.get('source_file', pd.Series(index=exp.index, dtype=object)) != 'Recurring']['amount']
                      .abs().sum()) if not exp.empty else 0.0
    # Variabile ancora da spendere: ritmo giornaliero tipico × giorni che mancano
    # (scende ogni giorno che passa, a fine mese è zero → risparmio previsto = reale)
    days_in_month = today.days_in_month
    days_left = days_in_month - today.day
    var_rest = float(typical_variable or 0.0) * days_left / days_in_month
    disponibile = entrate + stip_atteso - speso - impegni
    return {'entrate': entrate, 'speso': speso, 'impegni': impegni, 'stipendio_atteso': stip_atteso,
            'tredicesima_attesa': tred_attesa,
            'disponibile': disponibile, 'variabile_restante': var_rest, 'variabile_speso': var_spent,
            'giorni_rimasti': days_left,
            'risparmio_previsto': disponibile - var_rest}


# --------------------------------------------------------------------------
# PROSSIMI MESI (stesso modello della Home)
# --------------------------------------------------------------------------
def forecast_months(df, dm, months=6, today=None, typical=None, income=None, thirteenth=0.0,
                    start_liquidity=0.0, current=None):
    """Mese per mese, da quello in corso per `months` mesi:
    entrate attese (entrata tipica, + tredicesima a dicembre), spese fisse note
    (ricorrenti e rate esatte + spese in programma), spese variabili tipiche
    (mediana, con intervallo basso–alto), risparmio previsto e liquidità a fine mese.
    `typical` = (mediana, basso, alto) della variabile; `current` = month_outlook del
    mese in corso (per il mese in corso si usa quello: stessi numeri della Home)."""
    import datetime
    today = pd.Timestamp(today or datetime.date.today()).normalize()
    med, low, high = typical or (0.0, 0.0, 0.0)
    first = today.to_period('M')
    last = first + (months - 1)
    end = last.to_timestamp(how='end').normalize()
    fixed = {}
    try:
        pr = dm.get_projected_recurring(end.date())
        pr = pr[(pr['amount'] < 0) & (pd.to_datetime(pr['date']) > today)]
        for _, r in pr.iterrows():
            p = pd.Timestamp(r['date']).to_period('M')
            fixed.setdefault(p, []).append((r['name'], abs(float(r['amount']))))
    except Exception:
        pass
    try:
        pl = dm.get_planned()
        pl = pl[(pd.to_datetime(pl['due_date']) > today) & (pd.to_datetime(pl['due_date']) <= end)]
        for _, r in pl.iterrows():
            p = pd.Timestamp(r['due_date']).to_period('M')
            fixed.setdefault(p, []).append((r['name'] + ' (in programma)', abs(float(r['amount']))))
    except Exception:
        pass
    rows, liq = [], float(start_liquidity)
    for i in range(months):
        p = first + i
        if i == 0 and current is not None:
            # resto del mese in corso, come in Home
            entr = current['stipendio_atteso']
            fix = current['impegni']
            share = current['variabile_restante'] / med if med else 0.0
            var, vlo, vhi = current['variabile_restante'], low * share, high * share
            voci = []
        else:
            entr = float(income or 0.0) + (thirteenth if p.month == 12 else 0.0)
            voci = fixed.get(p, [])
            fix = sum(a for _, a in voci)
            var, vlo, vhi = med, low, high
        net = entr - fix - var
        liq += net
        rows.append({'mese': p, 'entrate': entr, 'fisse': fix, 'variabili': var,
                     'risparmio': net, 'risparmio_min': entr - fix - vhi, 'risparmio_max': entr - fix - vlo,
                     'liquidita': liq, 'voci': voci, 'in_corso': i == 0 and current is not None})
    out = pd.DataFrame(rows)
    out['liquidita_min'] = start_liquidity + out['risparmio_min'].cumsum()
    out['liquidita_max'] = start_liquidity + out['risparmio_max'].cumsum()
    return out


def backtest_months(df, months=6, today=None, thirteenth=0.0):
    """Gli ultimi `months` mesi completi: cosa avrebbe previsto il modello delle
    Previsioni usando SOLO i dati fino al mese prima, e cosa è successo davvero.
    Le spese fisse (ricorrenti) si considerano note in anticipo, quindi lo scarto
    viene da entrate e spese variabili."""
    import datetime
    from src.metrics import real_income, real_expenses, typical_income, typical_variable
    today = pd.Timestamp(today or datetime.date.today()).normalize()
    d = pd.to_datetime(df['date'])
    last = today.to_period('M') - 1
    rows = []
    for i in range(months, 0, -1):
        p = last - i + 1
        start = p.to_timestamp()
        before = df[d < start]
        if before.empty:
            continue
        cutoff = start - pd.Timedelta(days=1)
        med, low, high = typical_variable(before, cutoff)
        inc_prev = typical_income(before) + (thirteenth if p.month == 12 else 0.0)
        m = df[d.dt.to_period('M') == p]
        exp = real_expenses(m)
        is_rec = exp['source_file'] == 'Recurring' if 'source_file' in exp else pd.Series(False, index=exp.index)
        fix = float(exp[is_rec]['amount'].abs().sum())
        var = float(exp[~is_rec]['amount'].abs().sum())
        inc = float(real_income(m)['amount'].sum())
        prev = inc_prev - fix - med
        real = inc - fix - var
        rows.append({'mese': p, 'entrate_prev': inc_prev, 'entrate': inc, 'fisse': fix,
                     'variabili_prev': med, 'variabili': var, 'variabili_low': low, 'variabili_high': high,
                     'risparmio_prev': prev, 'risparmio_min': inc_prev - fix - high,
                     'risparmio_max': inc_prev - fix - low, 'risparmio': real, 'scarto': real - prev})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# RECUPERO DEL DEFICIT DELL'ANNO
# --------------------------------------------------------------------------
DEFAULT_EVENT_TAGS = ['viaggiony', 'matrimonio', 'andalo']


def year_recovery(df, year=None, today=None, event_tags=None):
    """Risparmio cumulato dell'anno mese per mese, punto più basso e quanto ne hai
    recuperato; spese 'evento' = con uno dei `event_tags` (viaggi, matrimoni…),
    raggruppate per tag (ogni spesa conta una volta sola, sul primo tag evento).
    Ritorna dict o None se non ci sono dati."""
    import datetime
    from src.metrics import real_income, real_expenses
    today = pd.Timestamp(today or datetime.date.today()).normalize()
    year = year or today.year
    d = pd.to_datetime(df['date'])
    y = df[(d.dt.year == year) & (d <= today)]
    if y.empty:
        return None
    m = pd.to_datetime(y['date']).dt.month
    inc = real_income(y).groupby(m)['amount'].sum()
    exp = real_expenses(y).groupby(m)['amount'].sum()
    months = range(1, today.month + 1 if today.year == year else 13)
    net = (inc.reindex(months, fill_value=0) + exp.reindex(months, fill_value=0))
    cum = net.cumsum()
    low_m = int(cum.idxmin())
    low = float(min(cum.min(), 0.0))
    now = float(cum.iloc[-1])
    after = net.loc[low_m + 1:]
    # eventi: spese con un tag segnato come evento
    evset = [str(t).lower() for t in (event_tags if event_tags is not None else DEFAULT_EVENT_TAGS)]
    e = real_expenses(y).copy()

    def _ev(r):
        tags = [str(t).lower() for t in (r['tags'].tolist() if hasattr(r['tags'], 'tolist') else (r['tags'] or []))]
        return next((t for t in evset if t in tags), None)
    e['evento'] = e.apply(_ev, axis=1) if not e.empty else None
    ev = e[e['evento'].notna()]
    events = (ev.groupby('evento').agg(importo=('amount', lambda s: float(s.abs().sum())),
                                       da=('date', 'min'), a=('date', 'max'))
              .sort_values('importo', ascending=False).reset_index()) if not ev.empty else pd.DataFrame()
    ev_by_month = ev.groupby(pd.to_datetime(ev['date']).dt.month)['amount'].sum().abs() if not ev.empty else pd.Series(dtype=float)
    return {'year': year, 'net': net, 'cum': cum, 'low': low, 'low_month': low_m if low < 0 else None,
            'now': now, 'recovered': now - low if low < 0 else 0.0,
            'recovered_pct': min((now - low) / -low * 100, 100.0) if low < 0 else 100.0,
            'pace': float(after.mean()) if low < 0 and len(after) else None,
            'events': events, 'events_total': float(ev['amount'].abs().sum()) if not ev.empty else 0.0,
            'cum_no_events': (net + ev_by_month.reindex(net.index, fill_value=0)).cumsum()}


# --------------------------------------------------------------------------
# ANALISI PER TIPO DI TAG
# --------------------------------------------------------------------------
def tags_by_type(df, types, kind, today=None):
    """Spese reali per i tag di un tipo (es. 'negozio'). Ogni spesa conta in
    ciascuno dei suoi tag di quel tipo. Ritorna (riepilogo per tag, totali per anno):
    riepilogo = tag, totale, volte, media per volta, ultimi 12 mesi, volte/mese
    (ultimi 12 mesi), quota % sul totale del tipo, categoria principale, ultimo uso."""
    import datetime
    from src.metrics import real_expenses
    today = pd.Timestamp(today or datetime.date.today()).normalize()
    e = real_expenses(df).copy()
    if e.empty:
        return pd.DataFrame(), pd.DataFrame()
    e['date'] = pd.to_datetime(e['date'])
    e['abs'] = e['amount'].abs()
    x = e.explode('tags')
    x = x[x['tags'].notna()]
    x['tags'] = x['tags'].astype(str)
    x = x[x['tags'].map(lambda t: types.get(t, 'cosa')) == kind]
    if x.empty:
        return pd.DataFrame(), pd.DataFrame()
    last12 = x[x['date'] > today - pd.DateOffset(months=12)]
    g = x.groupby('tags')
    out = pd.DataFrame({
        'totale': g['abs'].sum(), 'volte': g.size(), 'media': g['abs'].mean(),
        'ultimi_12_mesi': last12.groupby('tags')['abs'].sum(),
        'volte_mese': last12.groupby('tags').size() / 12.0,
        'categoria': g['category'].agg(lambda s: s.value_counts().index[0]),
        'ultimo': g['date'].max()}).fillna({'ultimi_12_mesi': 0.0, 'volte_mese': 0.0})
    out['quota'] = out['ultimi_12_mesi'] / out['ultimi_12_mesi'].sum() * 100 if out['ultimi_12_mesi'].sum() else 0.0
    out = out.sort_values(['ultimi_12_mesi', 'totale'], ascending=False).reset_index().rename(columns={'tags': 'tag'})
    years = x.pivot_table(index='tags', columns=x['date'].dt.year, values='abs', aggfunc='sum', fill_value=0.0)
    return out, years


# --------------------------------------------------------------------------
# RICERCA LIBERA
# --------------------------------------------------------------------------
def search_mask(df, query):
    """Righe che contengono TUTTE le parole della ricerca in descrizione, descrizione
    originale, note, categoria o tag (maiuscole ignorate). Una parola che inizia con
    '-' esclude: "fiori -cri" = fiori ma non per Cri. Un tag si cerca anche con '#'."""
    words = [w for w in str(query or '').lower().split() if w.strip('-#')]
    if not words:
        return pd.Series(True, index=df.index)

    def _tags(t):
        return ' '.join('#' + str(x).lower() for x in (t.tolist() if hasattr(t, 'tolist') else (t or [])))
    text = pd.Series('', index=df.index)
    for c in ('description', 'original_description', 'notes', 'category'):
        if c in df:
            text = text + ' ' + df[c].fillna('').astype(str).str.lower()
    if 'tags' in df:
        text = text + ' ' + df['tags'].apply(_tags)
    mask = pd.Series(True, index=df.index)
    for w in words:
        neg = w.startswith('-')
        w = w.lstrip('-')
        hit = text.str.contains(w, regex=False)
        mask &= ~hit if neg else hit
    return mask
