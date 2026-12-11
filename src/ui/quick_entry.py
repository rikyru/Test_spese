"""Pagina "Inserisci": inserimento veloce da PC di più spese in una tabella.

Si compila come un foglio (Tab/Invio tra le celle), le scorciatoie aggiungono
una riga già precompilata (categoria, tag, importo tipico) e "Salva" registra
tutto insieme. Categoria/tag/necessità mancanti li completano le regole.
"""
import datetime
import pandas as pd
import streamlit as st

COLS = ['Data', 'Importo', 'Tipo', 'Categoria', 'Tag', 'Descrizione', 'Conto']
TYPES = {'Spesa': 'Expense', 'Entrata': 'Income'}


def _empty():
    return pd.DataFrame({c: pd.Series(dtype='object') for c in COLS}).astype(
        {'Importo': float, 'Data': 'datetime64[ns]'})


def _row(account, category=None, tag=None, amount=None, date=None, ttype='Spesa', desc=''):
    return {'Data': pd.Timestamp(date or datetime.date.today()), 'Importo': amount, 'Tipo': ttype,
            'Categoria': category, 'Tag': tag, 'Descrizione': desc, 'Conto': account}


def prepare_rows(df, default_account, today=None):
    """Righe della tabella → (transazioni valide, errori). Le righe vuote (senza
    importo) si ignorano; importo negativo = valore assoluto."""
    txs, errors = [], []
    for i, r in df.reset_index(drop=True).iterrows():
        amt = r.get('Importo')
        if amt is None or pd.isna(amt) or float(amt) == 0:
            if any(isinstance(r.get(c), str) and r.get(c).strip() for c in ('Categoria', 'Tag', 'Descrizione')):
                errors.append(f"Riga {i + 1}: manca l'importo")
            continue
        d = r.get('Data')
        if d is None or pd.isna(d):
            d = today or datetime.date.today()   # riga aggiunta col "+": data di oggi
        tag = r.get('Tag')
        tags = [str(tag).strip().lstrip('#').lower()] if isinstance(tag, str) and tag.strip() else []
        cat = r.get('Categoria')
        txs.append({'date': pd.to_datetime(d).date(), 'amount': abs(float(amt)),
                    'ttype': TYPES.get(r.get('Tipo') or 'Spesa', 'Expense'),
                    'category': cat if isinstance(cat, str) and cat.strip() else None,
                    'account': r.get('Conto') if isinstance(r.get('Conto'), str) and r.get('Conto') else default_account,
                    'description': (r.get('Descrizione') or '') if isinstance(r.get('Descrizione'), str) else '',
                    'tags': tags})
    return txs, errors


def find_duplicates(txs, existing):
    """Indici delle transazioni che hanno già un movimento con stessa data, importo e conto."""
    if existing is None or existing.empty or not txs:
        return []
    e = existing.copy()
    e['_d'] = pd.to_datetime(e['date']).dt.date
    e['_a'] = e['amount'].round(2)
    keys = set(zip(e['_d'], e['_a'], e['account']))
    out = []
    for i, t in enumerate(txs):
        signed = -t['amount'] if t['ttype'] == 'Expense' else t['amount']
        if (t['date'], round(signed, 2), t['account']) in keys:
            out.append(i)
    return out


def render_quick_entry(dm):
    st.header("Inserisci movimenti")
    st.caption("Compila la tabella come un foglio di calcolo (Tab per spostarti, Invio per confermare la cella): "
               "una riga per spesa. Le scorciatoie aggiungono una riga già compilata. Categoria, tag e "
               "necessità lasciati vuoti li completano le regole; i tag esistenti scritti nella descrizione "
               "(es. 'regalo natale cri') e l'evento in corso si aggiungono da soli. Alla fine premi **Salva**.")

    accounts = dm.get_unique_accounts(include_archived=False)
    main = dm.get_main_wallet()
    default_acc = st.session_state.get('last_wallet') or main or (accounts[0] if accounts else 'Contanti')
    cats = dm.get_unique_categories()
    tags = dm.get_unique_tags()
    try:
        tags = sorted(set(tags) | {t['tag'] for t in dm.rules_engine.rules.get('tags', [])})
    except Exception:
        pass

    if 'qe_rows' not in st.session_state:
        st.session_state['qe_rows'] = pd.DataFrame([_row(default_acc)])
        st.session_state['qe_ver'] = 0

    chips_box = st.container()

    edited = st.data_editor(
        st.session_state['qe_rows'], key=f"qe_editor_{st.session_state['qe_ver']}",
        num_rows="dynamic", hide_index=True, width='stretch',
        column_config={
            'Data': st.column_config.DateColumn(format="DD/MM/YYYY", width="small"),
            'Importo': st.column_config.NumberColumn("Importo €", min_value=0.0, step=0.01, format="%.2f",
                                                     width="small"),
            'Tipo': st.column_config.SelectboxColumn(options=list(TYPES), width="small"),
            'Categoria': st.column_config.SelectboxColumn(options=cats, help="Vuota = la decidono le regole"),
            'Tag': st.column_config.SelectboxColumn(options=tags, help="Un tag nuovo si crea nella sezione Tag"),
            'Descrizione': st.column_config.TextColumn(width="large"),
            'Conto': st.column_config.SelectboxColumn(options=accounts),
        })

    def _set_rows(df):
        st.session_state['qe_rows'] = df.reset_index(drop=True)
        st.session_state['qe_ver'] += 1
        st.rerun()

    def _filled(df):
        return df[df['Importo'].notna() | df['Descrizione'].fillna('').astype(str).str.strip().ne('')]

    # Scorciatoie: aggiungono una riga precompilata (rimpiazzano la riga vuota iniziale)
    with chips_box:
        combos = dm.get_frequent_combos(12)
        if not combos.empty:
            st.caption("Scorciatoie (le combinazioni che usi di più ultimamente, con l'importo tipico):")
            cols = st.columns(6)
            for i, c in combos.reset_index(drop=True).iterrows():
                label = f"{c['category']} #{c['tag']} · €{float(c['amt'] or 0):,.0f}"
                if cols[i % 6].button(label, key=f"qe_chip_{i}", width='stretch'):
                    base = _filled(edited)
                    new = _row(default_acc, str(c['category']), str(c['tag']), round(float(c['amt'] or 0), 2))
                    _set_rows(pd.concat([base, pd.DataFrame([new])], ignore_index=True))

    txs, errors = prepare_rows(edited, default_acc)
    for e in errors:
        st.warning(e)
    existing = dm.get_transactions()
    dups = find_duplicates(txs, existing)
    if dups:
        st.warning("Già presente un movimento con stessa data, importo e conto per: " +
                   ", ".join(f"€{txs[i]['amount']:,.2f} del {txs[i]['date']:%d/%m}" for i in dups) +
                   ". Controlla di non inserirlo due volte.")

    c1, c2, c3 = st.columns([2, 1, 3])
    tot = sum(t['amount'] for t in txs if t['ttype'] == 'Expense')
    if c1.button(f"Salva {len(txs)} moviment{'o' if len(txs) == 1 else 'i'}" + (f" (spese €{tot:,.2f})" if tot else ""),
                 type="primary", disabled=not txs or bool(errors), width='stretch'):
        saved = 0
        from src.tag_suggest import suggest_from_text, with_active_event
        from src.tag_types import tag_types
        types = tag_types(dm.rules_engine.rules)
        for t in txs:
            # tag letti dalla descrizione + evento in corso
            t['tags'] = list(dict.fromkeys(t['tags'] + suggest_from_text(t['description'], tags, types)))
            t['tags'] = with_active_event(t['tags'], dm.rules_engine.rules, t['date'])
            dm.add_transaction(date=t['date'], amount=t['amount'], ttype=t['ttype'], category=t['category'] or 'Generale',
                               account=t['account'], description=t['description'], tags=t['tags'])
            saved += 1
        st.session_state['last_wallet'] = txs[-1]['account']
        st.session_state['qe_last_saved'] = saved
        st.session_state.pop('qe_rows', None)
        st.rerun()
    if c2.button("Svuota", width='stretch'):
        _set_rows(pd.DataFrame([_row(default_acc)]))

    if st.session_state.get('qe_last_saved'):
        n = st.session_state.pop('qe_last_saved')
        st.success(f"Salvat{'o' if n == 1 else 'i'} {n} moviment{'o' if n == 1 else 'i'}.")

    # Ultimi inseriti a mano, per controllo
    try:   # rowid = ordine di inserimento
        last = dm.con.execute("""
            SELECT date, amount, category, tags, description, account FROM transactions
            WHERE source_file IN ('manual_entry', 'quick_mobile') ORDER BY rowid DESC LIMIT 10
        """).df()
    except Exception:
        last = pd.DataFrame()
    if not last.empty:
        st.subheader("Ultimi inseriti a mano")
        last['tags'] = last['tags'].apply(lambda t: ' '.join(f"#{x}" for x in (list(t) if t is not None else [])))
        st.dataframe(last.rename(columns={'date': 'Data', 'amount': 'Importo', 'category': 'Categoria', 'tags': 'Tag',
                                          'description': 'Descrizione', 'account': 'Conto'}),
                     hide_index=True, width='stretch',
                     column_config={'Data': st.column_config.DateColumn(format="DD/MM/YYYY"),
                                    'Importo': st.column_config.NumberColumn(format="€ %.2f")})
